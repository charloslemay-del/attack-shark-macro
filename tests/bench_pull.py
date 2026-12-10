"""Measure how precisely, smoothly and cheaply the real pull loop runs.

Runs ui.MacroWorker the way the app does (its own thread, with the app's
thread and timer settings, next to a hidden tkinter window), but with
fake mouse buttons and a recorder in place of SendInput, so nothing on
screen moves. The buttons are "held" for 397 ms and "released" for
113 ms, over and over; every press is one sample.

    py tests\\bench_pull.py               (idle, then with every CPU core busy)
    py tests\\bench_pull.py --seconds 3 --only idle
    py tests\\bench_pull.py --app --seconds 60 --only load
    py tests\\bench_pull.py --spray      (with the spray features on, see SPRAY)
    py tests\\bench_pull.py --pattern    (a busy recoil pattern, see PATTERN; 1 s presses)
    py tests\\bench_pull.py --fast       (a recorded pattern peaking at 1214 px/s, see FAST)

--app runs the whole window (hidden, no tray icon, no HUD) instead of the
macro thread alone, so the window's own timer and threads are measured
too. It uses a temporary settings file, never the real one.

Meant for Windows. It also runs elsewhere (Windows calls stubbed), which
is only good for checking the script itself.

Results, per condition (pull = 11.5 px every 50 ms = 230 px/s):
  first px     ms from pressing to the first pixel. Best possible: 2.2 ms,
               or as printed with --spray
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
import shutil
import statistics
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

PULL_Y, STEP_MS = 11.5, 50.0     # the owner's profile
RATE = PULL_Y / STEP_MS          # px per ms
RELEASE_S, HOLD_S = 0.113, 0.397
CYCLE_S = RELEASE_S + HOLD_S
START_DELAY = 0.25
# --spray: every spray feature on at once, all inside one 397 ms press:
# 60 ms start delay, curve to 60% after 150 ms, stop after 350 ms, and a
# 1.4x multiplier (sensitivity 1.4).
SPRAY = {"delay_ms": 60.0, "limit_ms": 350.0,
         "curve": ((0.0, 100.0), (150.0, 100.0), (250.0, 60.0))}
SPRAY_SENS = 1.4
# --pattern: a recoil pattern that never stays the same for long: strength
# up and down and a sideways part that turns twice, over a 1 s spray.
PATTERN = {"delay_ms": 30.0, "limit_ms": 1000.0,
           "curve": ((0.0, 120.0), (120.0, 100.0), (300.0, 70.0), (500.0, 90.0),
                     (800.0, 60.0)),
           "drift": ((0.0, 0.0), (200.0, 1.5), (450.0, -1.5), (700.0, 1.0))}
# --fast: the owner's recorded pattern that showed "Peaks at 1214 px/s":
# 18.81 every 31 ms, 200% at the start. Above ~1000 px/s the old 3 px per
# move cap fell short whenever Windows woke the thread late.
FAST_PULL_Y, FAST_STEP_MS = 18.81, 31.0
FAST = {"limit_ms": 1000.0, "curve": ((0.0, 200.0), (300.0, 120.0), (800.0, 60.0))}


def ideal_path(spray, axis=1):
    """Ideal (unrounded) position every 0.01 ms of a press, in px, on one
    axis (1 = down, 0 = sideways)."""
    import winstub  # noqa: F401
    import ui
    mult = SPRAY_SENS if spray else 1.0
    sp = ui.Spray(0.0, PULL_Y, STEP_MS, mult, **(spray or {}))
    pos, out = 0.0, [0.0]
    for i in range(1, int(HOLD_S * 100000) + 400):
        pos += sp.moved((i - 1) / 100.0, i / 100.0)[axis]
        out.append(pos)
    return out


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


def run_condition(seconds, load, app_mode=False, spray=None):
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

    rec = SleepRecorder()
    moves = []
    clock = {"t0": float("inf")}  # set once everything is running
    real_pressed = m.is_pressed

    def held():
        t = time.perf_counter() - clock["t0"]
        return t >= 0 and (t % CYCLE_S) >= RELEASE_S

    def is_pressed(vk):
        real_pressed(vk)  # keep the real cost of reading a key
        return held() if vk in (m.VK_LBUTTON, m.VK_RBUTTON) else False

    def move_rel(dx, dy):
        moves.append((time.perf_counter(), dx, dy))

    saved = (ui.time, m.is_pressed, m.is_toggled, m.move_rel, ui.SETTINGS_PATH,
             m.foreground_is_own)
    ui.time, m.is_pressed, m.move_rel = rec, is_pressed, move_rel
    m.is_toggled = lambda vk: True  # armed
    m.foreground_is_own = lambda: False  # the console in front is not "the game"
    tmp = tempfile.mkdtemp()
    try:
        root = tk.Tk()
        if app_mode:
            ui.SETTINGS_PATH = os.path.join(tmp, "settings.json")
            with open(ui.SETTINGS_PATH, "w", encoding="utf-8") as f:
                profile = {"pull_x": 0.0, "pull_y": PULL_Y, "step_ms": STEP_MS,
                           "jitter": False}
                profile.update(spray or {})
                json.dump({"active": "Bench", "hud": False, "tray": False,
                           "sens": SPRAY_SENS if spray else 1.0,
                           "profiles": {"Bench": profile}}, f)
            app = ui.App(root)  # starts its own macro thread
            worker = app.worker
        else:
            s = ui.Settings()
            s.set(pull_x=0.0, pull_y=PULL_Y, step_ms=STEP_MS, jitter=False, **(spray or {}))
            if spray:
                s.set_sens(SPRAY_SENS)
            worker = ui.MacroWorker(s)
            worker.start()
        root.withdraw()  # like the app hidden in the tray / behind the game
        root.update()
        clock["t0"] = time.perf_counter() + START_DELAY
        c0, w0 = time.process_time(), time.perf_counter()
        root.after(int((START_DELAY + seconds) * 1000), root.quit)
        root.mainloop()
        cpu = (time.process_time() - c0) / (time.perf_counter() - w0)
        if app_mode:
            for pending in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(pending)  # the window's timer, so it can't fire later
            app.close()  # stops the thread, saves to the temporary file
        else:
            worker.stop_event.set()
            worker.join(2.0)
            root.destroy()
    finally:
        (ui.time, m.is_pressed, m.is_toggled, m.move_rel, ui.SETTINGS_PATH,
         m.foreground_is_own) = saved
        for p in procs:
            p.terminate()
        shutil.rmtree(tmp, ignore_errors=True)
    return analyze(moves, rec.sleeps, clock["t0"], seconds, cpu, spray)


def analyze(moves, sleeps, t0, seconds, cpu, spray=None):
    import bisect
    ideal = ideal_path(spray)  # px at every 0.01 ms
    ideal_x = ideal_path(spray, axis=0) if spray and spray.get("drift") else None

    def due_ms(n):  # when the ideal path reaches pixel n - 0.5
        return bisect.bisect_left(ideal, n - 0.5) / 100.0

    def ideal_at(ms):
        return ideal[min(len(ideal) - 1, int(ms * 100))]
    first, late, err_mean, err_max, speed = [], [], [], [], []
    xerr_mean, xerr_max = [], []
    hold_sleeps = []
    for k in range(int(seconds / CYCLE_S)):
        ts = t0 + k * CYCLE_S + RELEASE_S
        te = ts + HOLD_S
        seg = [(t, dy) for t, _dx, dy in moves if ts <= t < te + 0.002]
        if ideal_x is not None:
            xs = [(t, dx) for t, dx, _dy in moves if ts <= t < te + 0.002]
            samples, idx, pos, t = [], 0, 0, ts
            while t < te:
                while idx < len(xs) and xs[idx][0] <= t:
                    pos += xs[idx][1]
                    idx += 1
                samples.append(abs(pos - ideal_x[min(len(ideal_x) - 1,
                                                     int((t - ts) * 100000))]))
                t += 0.00025
            if samples:
                xerr_mean.append(statistics.fmean(samples))
                xerr_max.append(max(samples))
        hold_sleeps += [sl for sl in sleeps if ts <= sl[0] < te]
        if not seg:
            continue
        first.append((seg[0][0] - ts) * 1000.0)
        pos = 0
        for t, dy in seg:
            for _ in range(dy):
                pos += 1
                late.append((t - ts) * 1000.0 - due_ms(pos))
        speed.append(pos / ideal_at(HOLD_S * 1000.0))
        samples, idx, pos, t = [], 0, 0, ts
        while t < te:
            while idx < len(seg) and seg[idx][0] <= t:
                pos += seg[idx][1]
                idx += 1
            samples.append(abs(pos - ideal_at((t - ts) * 1000.0)))
            t += 0.00025
        err_mean.append(statistics.fmean(samples))
        err_max.append(max(samples))
    over = [(actual - asked) * 1000.0 for _t, asked, actual in hold_sleeps]
    hold_time = int(seconds / CYCLE_S) * HOLD_S
    return {
        "first_px_ms": [statistics.fmean(first), _pct(first, 100)] if first else None,
        "first_best_ms": due_ms(1),
        "late_ms": [statistics.fmean(late), _pct(late, 99), max(late)] if late else None,
        "pos_err_px": [statistics.fmean(err_mean), max(err_max)] if err_mean else None,
        "side_err_px": [statistics.fmean(xerr_mean), max(xerr_max)] if xerr_mean else None,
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
            f"pos err {f(pe[0])}/{f(pe[1])} px | "
            + (f"side err {f(r['side_err_px'][0])}/{f(r['side_err_px'][1])} px | "
               if r.get("side_err_px") else "")
            + f"speed {f(r['speed_pct'], 1)}% | "
            f"overshoot {f(ov[0])}/{f(ov[1])}/{f(ov[2])} ms | "
            f"wakes/s {f(r['wakes_per_s'], 0)} | cpu {f(r['cpu_pct'], 1)}% | "
            f"{r['presses']} presses")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=6.0)
    ap.add_argument("--only", choices=("idle", "load"), help="run one condition")
    ap.add_argument("--app", action="store_true", help="run the whole (hidden) window")
    ap.add_argument("--json", action="store_true", help="also print raw numbers")
    ap.add_argument("--spray", action="store_true", help="turn every spray feature on")
    ap.add_argument("--pattern", action="store_true",
                    help="a busy recoil pattern with a sideways part, 1 s presses")
    ap.add_argument("--fast", action="store_true",
                    help="a recorded pattern peaking at 1214 px/s, 1 s presses")
    args = ap.parse_args()
    spray = dict(SPRAY) if args.spray else None
    global HOLD_S, CYCLE_S, PULL_Y, STEP_MS, SPRAY_SENS
    if args.pattern:
        spray, HOLD_S = dict(PATTERN), 1.1
        CYCLE_S = RELEASE_S + HOLD_S
    if args.fast:
        spray, HOLD_S, SPRAY_SENS = dict(FAST), 1.1, 1.0
        PULL_Y, STEP_MS = FAST_PULL_Y, FAST_STEP_MS
        CYCLE_S = RELEASE_S + HOLD_S
    results = {}
    if args.only != "load":
        results["idle"] = run_condition(args.seconds, False, args.app, spray)
    if args.only != "idle":
        results["all cores busy"] = run_condition(args.seconds, True, args.app, spray)
    if results:
        print(f"first px best possible: {next(iter(results.values()))['first_best_ms']:.2f} ms")
    for name, r in results.items():
        print(f"{name:>15}: {_fmt(r)}")
    if args.json:
        print(json.dumps(results))


if __name__ == "__main__":
    main()
