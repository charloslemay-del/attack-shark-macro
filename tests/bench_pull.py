"""Measure how precisely, smoothly and cheaply the real pull loop runs.

Runs ui.MacroWorker the way the app does (its own thread, with the app's
thread and timer settings, next to a hidden tkinter window), but with
fake mouse buttons and a recorder in place of SendInput, so nothing on
screen moves. The buttons are "held" for 397 ms and "released" for
113 ms, over and over; every press is one sample.

    py tests\\bench_pull.py               (idle, then with every CPU core busy)
    py tests\\bench_pull.py --seconds 3 --no-load

Meant for Windows. It also runs elsewhere (Windows calls stubbed), which
is only good for checking the script itself.

Results, per condition (pull = 11.5 px every 50 ms = 230 px/s):
  first px     ms from pressing to the first pixel. Best possible: 2.2 ms
               (the ideal path reaches half a pixel after 2.2 ms).
  late         ms each pixel comes after the ideal moment (pixel n is due
               when the ideal path reaches n - 0.5 px): mean / p99 / max.
  pos err      px between the cursor and the ideal path: mean / max.
  speed        pixels moved / pixels due, %.
  overshoot    ms each sleep ran past what was asked: mean / p99 / max.
  wakes/s      loop passes per second while pulling.
  cpu          CPU used by this process, % of one core.
"""

import argparse
import json
import multiprocessing
import os
import statistics
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

PULL_Y, STEP_MS = 11.5, 50.0     # the owner's profile
RATE = PULL_Y / STEP_MS          # px per ms
RELEASE_S, HOLD_S = 0.113, 0.397
CYCLE_S = RELEASE_S + HOLD_S
START_DELAY = 0.25


def _burn(stop_at):
    """Keeps one CPU core at 100%, like a game that uses every core."""
    while time.time() < stop_at:
        pass


class SleepRecorder:
    """Stands in for the time module inside ui.py and records every sleep."""

    def __init__(self):
        self.perf_counter = time.perf_counter
        self.monotonic = time.monotonic
        self.sleeps = []  # (start, asked, actual) in seconds

    def sleep(self, seconds):
        t = time.perf_counter()
        time.sleep(seconds)
        self.sleeps.append((t, seconds, time.perf_counter() - t))


def _pct(values, p):
    if not values:
        return float("nan")
    values = sorted(values)
    return values[min(len(values) - 1, int(round(p / 100.0 * (len(values) - 1))))]


def run_condition(seconds, load):
    import tkinter as tk
    import winstub  # noqa: F401  (does nothing on Windows)
    import macro as m
    import ui

    procs = []
    if load:
        stop_at = time.time() + seconds + 4
        procs = [multiprocessing.Process(target=_burn, args=(stop_at,), daemon=True)
                 for _ in range(os.cpu_count() or 4)]
        for p in procs:
            p.start()
        time.sleep(1.0)  # let them get going

    s = ui.Settings()
    s.set(pull_x=0.0, pull_y=PULL_Y, step_ms=STEP_MS, jitter=False)
    rec = SleepRecorder()
    moves = []
    t0 = time.perf_counter() + START_DELAY
    real_pressed = m.is_pressed

    def held():
        t = time.perf_counter() - t0
        return t >= 0 and (t % CYCLE_S) >= RELEASE_S

    def is_pressed(vk):
        real_pressed(vk)  # keep the real cost of reading a key
        return held() if vk in (m.VK_LBUTTON, m.VK_RBUTTON) else False

    def move_rel(dx, dy):
        moves.append((time.perf_counter(), dx, dy))

    saved = (ui.time, m.is_pressed, m.is_toggled, m.move_rel)
    ui.time, m.is_pressed, m.move_rel = rec, is_pressed, move_rel
    m.is_toggled = lambda vk: True  # armed
    try:
        root = tk.Tk()
        root.withdraw()  # like the app hidden in the tray / behind the game
        worker = ui.MacroWorker(s)
        c0, w0 = time.process_time(), time.perf_counter()
        worker.start()
        root.after(int((START_DELAY + seconds) * 1000), root.quit)
        root.mainloop()
        worker.stop_event.set()
        worker.join(2.0)
        cpu = (time.process_time() - c0) / (time.perf_counter() - w0)
        root.destroy()
    finally:
        ui.time, m.is_pressed, m.is_toggled, m.move_rel = saved
        for p in procs:
            p.terminate()
    return analyze(moves, rec.sleeps, t0, seconds, cpu)


def analyze(moves, sleeps, t0, seconds, cpu):
    first, late, err_mean, err_max, speed = [], [], [], [], []
    hold_sleeps = []
    for k in range(int(seconds / CYCLE_S)):
        ts = t0 + k * CYCLE_S + RELEASE_S
        te = ts + HOLD_S
        seg = [(t, dy) for t, _dx, dy in moves if ts <= t < te + 0.002]
        hold_sleeps += [sl for sl in sleeps if ts <= sl[0] < te]
        if not seg:
            continue
        first.append((seg[0][0] - ts) * 1000.0)
        pos = 0
        for t, dy in seg:
            for _ in range(dy):
                pos += 1
                late.append((t - ts) * 1000.0 - (pos - 0.5) / RATE)
        speed.append(pos / (RATE * HOLD_S * 1000.0))
        samples, idx, pos, t = [], 0, 0, ts
        while t < te:
            while idx < len(seg) and seg[idx][0] <= t:
                pos += seg[idx][1]
                idx += 1
            samples.append(abs(pos - RATE * (t - ts) * 1000.0))
            t += 0.00025
        err_mean.append(statistics.fmean(samples))
        err_max.append(max(samples))
    over = [(actual - asked) * 1000.0 for _t, asked, actual in hold_sleeps]
    hold_time = int(seconds / CYCLE_S) * HOLD_S
    return {
        "first_px_ms": [statistics.fmean(first), _pct(first, 100)] if first else None,
        "late_ms": [statistics.fmean(late), _pct(late, 99), max(late)] if late else None,
        "pos_err_px": [statistics.fmean(err_mean), max(err_max)] if err_mean else None,
        "speed_pct": statistics.fmean(speed) * 100.0 if speed else None,
        "overshoot_ms": [statistics.fmean(over), _pct(over, 99), max(over)] if over else None,
        "wakes_per_s": len(hold_sleeps) / hold_time if hold_time else None,
        "cpu_pct": cpu * 100.0,
        "presses": len(first),
    }


def _fmt(r):
    def f(v, n=2):
        return "-" if v is None else f"{v:.{n}f}"
    fp, lt, pe, ov = r["first_px_ms"], r["late_ms"], r["pos_err_px"], r["overshoot_ms"]
    return (f"first px {f(fp[0])} (max {f(fp[1])}) ms | "
            f"late {f(lt[0])}/{f(lt[1])}/{f(lt[2])} ms | "
            f"pos err {f(pe[0])}/{f(pe[1])} px | speed {f(r['speed_pct'], 1)}% | "
            f"overshoot {f(ov[0])}/{f(ov[1])}/{f(ov[2])} ms | "
            f"wakes/s {f(r['wakes_per_s'], 0)} | cpu {f(r['cpu_pct'], 1)}% | "
            f"{r['presses']} presses")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=6.0)
    ap.add_argument("--no-load", action="store_true", help="skip the busy-CPU run")
    ap.add_argument("--json", action="store_true", help="also print raw numbers")
    args = ap.parse_args()
    results = {"idle": run_condition(args.seconds, load=False)}
    if not args.no_load:
        results["all cores busy"] = run_condition(args.seconds, load=True)
    for name, r in results.items():
        print(f"{name:>15}: {_fmt(r)}")
    if args.json:
        print(json.dumps(results))


if __name__ == "__main__":
    main()
