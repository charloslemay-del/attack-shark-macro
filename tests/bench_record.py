"""How close a recorded pattern gets to the recoil it was recorded on.

A simulated player sprays against a known recoil, pulling down by hand:
they see the crosshair 150 ms late and correct a bit at a time, know part
of the pattern by heart, shake (9 Hz) and finish an aim move in the first
80 ms. Their mouse moves become a pattern (ui.pattern_from_takes), and the
pattern is then played on the same recoil with nobody touching the mouse.
What counts is how far the crosshair ends up from the target.

    py tests\\bench_record.py               (1 and 3 sprays, everything below)
    py tests\\bench_record.py --takes 1

Rows (2 guns x 8 players; recordings 1.7-1.9 s):
  within       played as long as the recordings (1.7 s)
  longer       played for 2.5 s, longer than recorded
  flick        one recording has a 40 px aim flick in it (played 1.7 s)
Columns: mean distance from the target in the first 0.5 s and after
(px), the worst, and the mean vertical miss (+ = pulled too far down).
"the player by hand" is the player's own aim while recording.

Runs anywhere (no Windows calls).
"""

import argparse
import math
import os
import random
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import winstub  # noqa: F401,E402  (must come before ui)
import ui  # noqa: E402

GUNS = ("rifle", "smg")
PLAYERS = range(8)
RECORD_MS = 1800


def need(t, gun):
    """px/ms the mouse must move (down +, right +) to stay on target."""
    if gun == "rifle":  # hard kick, then settles; sideways right then left
        ny = 0.0 if t < 80 else 0.45 if t < 400 else 0.2 if t < 1000 else 0.08
        nx = 0.0 if t < 500 else 0.12 if t < 900 else -0.15 if t < 1600 else 0.1
    else:  # mostly vertical, steady, a slow sideways sway
        ny = 0.0 if t < 60 else 0.25 if t < 600 else 0.15
        nx = 0.03 * math.sin(t / 250.0)
    return nx, ny


def player(gun, ms, seed, flick=False, lag=150, gain=0.012, known=0.6, tremor=0.08,
           noise=0.15, settle=10.0):
    """(ms, dx, dy) mouse reports of one spray, and the aim error by hand."""
    rnd = random.Random(seed)
    hist = []  # (hand x, hand y, need x, need y) per ms
    hx = hy = nx_sum = ny_sum = 0.0
    ang = rnd.uniform(0, 2 * math.pi)
    settle_px = rnd.uniform(0.3, 1.0) * settle
    phase = rnd.uniform(0, 6.28)
    acc_x = acc_y = 0.0
    samples = []
    for t in range(int(ms)):
        nx, ny = need(t, gun)
        nx_sum += nx
        ny_sum += ny
        ex = ey = 0.0
        if t >= lag:
            ex, ey = hist[t - lag][0] - hist[t - lag][2], hist[t - lag][1] - hist[t - lag][3]
        vx = known * nx - gain * ex
        vy = known * ny - gain * ey
        if t < 80:  # finishing the aim move onto the target
            vx += settle_px / 80 * math.cos(ang)
            vy += settle_px / 80 * math.sin(ang)
        shake = tremor * math.sin(2 * math.pi * 9 * t / 1000 + phase)
        vx += shake + rnd.uniform(-noise, noise)
        vy += shake + rnd.uniform(-noise, noise)
        hx += vx
        hy += vy
        hist.append((hx, hy, nx_sum, ny_sum))
        acc_x += vx
        acc_y += vy
        dx, dy = round(acc_x), round(acc_y)
        acc_x -= dx
        acc_y -= dy
        if dx or dy:
            samples.append((t + 0.5, dx, dy))
    if flick:
        at = random.Random(seed + 99).uniform(300, 1200)
        way = random.Random(seed + 7).choice((-1, 1))
        samples = sorted(samples + [(at + i, 4 * way, 1) for i in range(10)])
    return samples, [(h[0] - h[2], h[1] - h[3]) for h in hist]


def played(vals, gun, ms):
    """Crosshair error every ms when the pattern plays on the recoil."""
    path = ui.pull_path(vals["pull_x"], vals["pull_y"], vals["step_ms"], ms / 1000.0, 1.0, 1.0,
                        vals["delay_ms"], vals["limit_ms"], vals["curve"], vals["drift"])
    nx_sum = ny_sum = 0.0
    errs = []
    for t in range(int(ms)):
        nx, ny = need(t, gun)
        nx_sum += nx
        ny_sum += ny
        errs.append((path[t + 1][0] - nx_sum, path[t + 1][1] - ny_sum))
    return errs


def summary(errs):
    dist = [math.hypot(*e) for e in errs]
    return (statistics.mean(dist[:500]), statistics.mean(dist[500:]), max(dist),
            statistics.mean(e[1] for e in errs))


def row(label, rows):
    early, late, worst, down = (statistics.mean(r[i] for r in rows) for i in range(4))
    print(f"{label:30} early {early:5.1f}  late {late:5.1f}  worst {worst:5.1f}  "
          f"down {down:+6.1f} px")


def run(label, takes, play_ms, flick=False):
    rows = []
    for gun in GUNS:
        for p in PLAYERS:
            recs = []
            for i in range(takes):
                ms = RECORD_MS + 100 * ((p + i) % 3 - 1)
                smp, _err = player(gun, ms, seed=p * 10 + i, flick=flick and i == 0)
                recs.append((smp, ms, 1.0))
            vals, _info = ui.pattern_from_takes(recs, 50.0)
            rows.append(summary(played(vals, gun, play_ms)))
    row(label, rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--takes", type=int, choices=(1, 2, 3), nargs="*", default=[1, 3])
    args = ap.parse_args()
    row("the player by hand", [summary(player(g, RECORD_MS, seed=p * 10)[1])
                               for g in GUNS for p in PLAYERS])
    for n in args.takes:
        sprays = f"{n} spray" + ("s" if n > 1 else "")
        run(f"{sprays}, within", n, 1700)
        run(f"{sprays}, longer", n, 2500)
        run(f"{sprays}, flick", n, 1700, flick=True)


if __name__ == "__main__":
    main()
