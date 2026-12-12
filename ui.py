"""Attack Shark Macro - desktop window.

A small window on top of macro.py: shows whether the macro is armed,
lets you set pull strength, speed and jitter with sliders, and keeps the
F4-F12 hotkeys working. Settings live in per-game profiles and are saved
to settings.json next to this file (or next to the exe) automatically.
Hotkey changes are shown briefly on screen (HUD); Ctrl+Z undoes changes.

Only uses the Python standard library (tkinter), so PyInstaller builds it
without extra packages.
"""

import bisect
import datetime
import functools
import json
import math
import os
import random
import shutil
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, simpledialog

import macro as m
import rawmouse
import screen
import tray as tray_mod

# ---------------------------------------------------------------- settings

if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(sys.executable)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))
SETTINGS_PATH = os.path.join(APP_DIR, "settings.json")
RECORD_LOG = os.path.join(APP_DIR, "recording.log")  # what the screen tracking saw, per recording
RECORD_LOG_MAX = 200_000

Y_MIN, Y_MAX = 0.0, 20.0
X_MIN, X_MAX = -10.0, 10.0
# Recoil pattern, per profile: two lists of (ms into the spray, value)
# points, joined by straight lines. Before the first point its value
# holds, after the last point the last value holds.
#   curve: pull strength in % of the sliders (100 = as set). () = 100%.
#   drift: sideways pull added to the Horizontal slider, in the same units
#          (px per step, negative = left). () = none.
PATTERN_T_MAX, PATTERN_T_STEP = 5000.0, 10.0
PATTERN_MAX_POINTS = 16
STRENGTH_MIN, STRENGTH_MAX, STRENGTH_STEP = 0.0, 200.0, 5.0
# Spray: no pull for the first `delay_ms` after you start firing, and none
# after `limit_ms` (0 = no limit), e.g. about when the magazine is empty.
DELAY_MIN, DELAY_MAX, DELAY_STEP = 0.0, 500.0, 10.0
LIMIT_MIN, LIMIT_MAX, LIMIT_STEP = 0.0, 5000.0, 100.0
# A move may cover what the pull does in this long (ms), at least 3 px: if
# Windows wakes the pull thread late, the next move catches up at once.
# The old fixed 3 px fell short above ~1000 px/s.
CATCH_UP_MS = 8.0
# Up to here (px/s) a late wakeup is caught up whatever the speed; faster
# than that, the 50 px hard cap per move can fall short.
SAFE_SPEED = m.MAX_MOVE / CATCH_UP_MS * 1000.0
# Multipliers for every profile: sensitivity, and one per scope zoom.
MULT_MIN, MULT_MAX, MULT_STEP = 0.25, 4.0, 0.05
SCOPES = ("1x", "2x", "3x", "4x", "6x")
PULL_STEP = 0.25
MS_STEP = 10.0
VK_F4 = 0x73
VK_MENU = 0x12  # Alt
VK_SHIFT = 0x10


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _lr(v):
    """Horizontal value as L 1.25 / R 1.25 / 0."""
    if abs(v) < 0.005:
        return "0"
    return f"{'L' if v < 0 else 'R'} {abs(v):.2f}"


def _lr_rate(v):
    if abs(v) < 0.05:
        return "no sideways movement"
    return f"{abs(v):.1f} px/s {'left' if v < 0 else 'right'}"


DRIFT_MIN, DRIFT_MAX, DRIFT_STEP = X_MIN, X_MAX, PULL_STEP


def move_cap(peak):
    """Most pixels per move for a pull that peaks at `peak` px/s: what it
    covers in CATCH_UP_MS, at least m.MAX_STEP, at most m.MAX_MOVE."""
    return int(_clamp(math.ceil(peak * CATCH_UP_MS / 1000.0), m.MAX_STEP, m.MAX_MOVE))


def pull_tick(acc_x, acc_y, pull_x, pull_y, step_ms, dt_ms, cap=m.MAX_STEP):
    """One pass of the pull loop: how far to move now.

    Adds (pull per step) x (time passed / step interval) to the leftover
    fractions and moves the nearest whole number of pixels (never more
    than `cap` per move, see move_cap). Rounding to the nearest pixel,
    instead of cutting the fraction off, keeps the cursor within half a
    pixel of the ideal path instead of up to a whole pixel behind it.
    The rest is kept for next time, but never a backlog big enough to
    cause a jerk (2 x cap). Returns (dx, dy, acc_x, acc_y).
    The macro and the preview both use this, so the preview is exact.
    """
    acc_x += pull_x * dt_ms / step_ms
    acc_y += pull_y * dt_ms / step_ms
    sx = int(_clamp(math.floor(acc_x + 0.5), -cap, cap))
    sy = int(_clamp(math.floor(acc_y + 0.5), -cap, cap))
    limit = 2 * cap
    return sx, sy, _clamp(acc_x - sx, -limit, limit), _clamp(acc_y - sy, -limit, limit)


# How often the macro thread looks at things (seconds).
KEY_POLL_S = 0.004       # hotkeys, arm key, auto switch: plenty for any key tap
ARMED_POLL_S = 0.001     # armed: both buttons, so a pull starts within 1 ms
STANDBY_POLL_S = 0.015   # not armed
MAX_PULL_WAIT_S = 0.005  # while pulling, wake at least this often
MIN_PULL_WAIT_S = 0.001  # ... and at most this often
WAKE_MARGIN_S = 0.00005  # wake just after a pixel is due, not just before
# How far ahead (ms) the loop looks for the next pixel. A pixel due later
# than this is found on a later pass; pull_sleep never leaves a sliver.
PIXEL_HORIZON_MS = (MAX_PULL_WAIT_S + MIN_PULL_WAIT_S) * 1000.0


def next_pixel_wait(acc_x, acc_y, pull_x, pull_y, step_ms):
    """Milliseconds until pull_tick will next move a whole pixel at a
    steady pull (inf if it never will at these settings)."""
    best = float("inf")
    for acc, pull in ((acc_x, pull_x), (acc_y, pull_y)):
        rate = pull / step_ms  # px per ms
        if rate > 0:
            best = min(best, max(0.0, (0.5 - acc) / rate))
        elif rate < 0:
            best = min(best, max(0.0, (-0.5 - acc) / rate))
    return best


def _cross(acc, v, slope, span):
    """First moment s (0..span ms) when acc + v*s + slope*s*s/2 gets to
    0.5 going up or to -0.5 going down: when pull_tick moves a pixel on
    an axis whose speed is v px/ms, changing by `slope` px/ms per ms.
    None if it doesn't within `span`."""
    best = None
    for target, sign in ((0.5, 1.0), (-0.5, -1.0)):
        c = acc - target
        if abs(slope) < 1e-12:
            roots = (-c / v,) if v * sign > 0 else ()
        else:
            disc = v * v - 2.0 * slope * c
            if disc < 0:
                continue
            r = math.sqrt(disc)
            roots = ((-v - r) / slope, (-v + r) / slope)
        for s in roots:
            # Only a crossing in the right direction counts (not a touch).
            if -1e-9 <= s <= span and (v + slope * s) * sign > 0:
                s = max(0.0, s)
                if best is None or s < best:
                    best = s
    return best


def curve_from_fade(fade_ms, late_pct, ramp_ms=100.0):
    """The recoil curve of older versions ("change after" `fade_ms`, "then
    pull at" `late_pct`, over a 100 ms ramp) as pattern points."""
    if fade_ms <= 0 or late_pct == 100:
        return ()
    fade_ms = float(fade_ms)
    return ((0.0, 100.0), (fade_ms, 100.0), (fade_ms + ramp_ms, float(late_pct)))


def _interp(points, times, t, default):
    """Value of a pattern (straight lines between points) at t ms."""
    if not points:
        return default
    i = bisect.bisect_right(times, t)
    if i == 0:
        return points[0][1]
    if i == len(points):
        return points[-1][1]
    (t0, v0), (t1, v1) = points[i - 1], points[i]
    return v0 + (v1 - v0) * (t - t0) / (t1 - t0)


class Spray:
    """The pull's speed at every moment of a spray, in px per ms on each
    axis: the sliders x the multiplier x the strength curve, plus the
    sideways drift; none before the start delay or after the stop.

    It is a straight line between `breaks` (the pattern's points, the
    delay and the stop), so the distance moved between any two moments
    is exact, and so is the moment the next whole pixel is due. The macro
    and the preview both use it, so the preview shows what the macro does.
    """

    def __init__(self, pull_x, pull_y, step_ms, mult=1.0, delay_ms=0.0, limit_ms=0.0,
                 curve=(), drift=()):
        k = mult / step_ms
        self.vx, self.vy, self.vd = pull_x * k, pull_y * k, k
        self.delay, self.limit = float(delay_ms), float(limit_ms)
        self.curve, self.drift = tuple(curve), tuple(drift)
        self._ct = [p[0] for p in self.curve]
        self._dt = [p[0] for p in self.drift]
        b = set(self._ct) | set(self._dt) | {self.delay, self.limit}
        self.breaks = sorted(x for x in b if x > 0)
        # No break at all: the same speed the whole time (the common case,
        # also a pattern of one point, say 80% from the start).
        self.steady = not self.breaks
        self.sx, self.sy = self.rate(0.0)
        self.cap = move_cap(self.peak())  # most pixels per move

    def is_open(self, t):
        """True between the start delay and the stop."""
        return t >= self.delay and not 0 < self.limit <= t

    def strength(self, t):
        return _interp(self.curve, self._ct, t, 100.0) / 100.0

    def side(self, t):
        return _interp(self.drift, self._dt, t, 0.0)

    def rate(self, t):
        """(x, y) speed in px per ms at t ms into the spray."""
        if not self.is_open(t):
            return 0.0, 0.0
        k = self.strength(t)
        return self.vx * k + self.vd * self.side(t), self.vy * k

    def _segments(self, t0, t1):
        """(a, b) pieces of t0..t1 without a break inside."""
        i = bisect.bisect_right(self.breaks, t0)
        a = t0
        while i < len(self.breaks) and self.breaks[i] < t1:
            yield a, self.breaks[i]
            a = self.breaks[i]
            i += 1
        yield a, t1

    def _line(self, a, b):
        """Speed at the start of a piece and how fast it changes, per axis:
        ((vx, slope_x), (vy, slope_y))."""
        h = (b - a) / 4.0
        x1, y1 = self.rate(a + h)
        x3, y3 = self.rate(b - h)
        sx, sy = (x3 - x1) / (2 * h), (y3 - y1) / (2 * h)
        return (x1 - sx * h, sx), (y1 - sy * h, sy)

    def moved(self, t0, t1):
        """How far (x, y px, unrounded) the pull goes from t0 to t1 ms."""
        if t1 <= t0:
            return 0.0, 0.0
        if self.steady:
            d = t1 - t0
            return self.sx * d, self.sy * d
        mx = my = 0.0
        for a, b in self._segments(t0, t1):
            rx, ry = self.rate((a + b) / 2.0)  # a straight line: the middle is the average
            mx += rx * (b - a)
            my += ry * (b - a)
        return mx, my

    def pixel_wait(self, acc_x, acc_y, t, horizon=PIXEL_HORIZON_MS):
        """Milliseconds until pull_tick will move a whole pixel, `t` ms into
        the spray with leftover fractions acc_x/acc_y. Exact even when the
        speed changes first (the delay ending, a ramp, a stop). inf if not
        within `horizon`."""
        if not -0.5 <= acc_x < 0.5 or not -0.5 <= acc_y < 0.5:
            return 0.0  # a backlog past the cap: due now
        if self.steady:
            w = next_pixel_wait(acc_x, acc_y, self.sx, self.sy, 1.0)
            return w if w <= horizon else float("inf")
        for a, b in self._segments(t, t + horizon):
            (vx, sx), (vy, sy) = self._line(a, b)
            span = b - a
            found = [s for s in (_cross(acc_x, vx, sx, span), _cross(acc_y, vy, sy, span))
                     if s is not None]
            if found:
                return a - t + min(found)
            acc_x += vx * span + sx * span * span / 2.0
            acc_y += vy * span + sy * span * span / 2.0
        return float("inf")

    def peak(self):
        """Fastest speed on either axis during the spray, in px per second."""
        best = 0.0
        for b in [0.0] + self.breaks:
            for t in (b - 1e-6, b):
                if t >= 0:
                    best = max(best, *(abs(v) for v in self.rate(t)))
        return best * 1000.0


def pull_sleep(wait_s):
    """How long to sleep while pulling when the next pixel is due in
    `wait_s` seconds: until just after it is due, so every pixel goes out
    on time, one at a time (below 1000 px/s), with no wakeups in between.
    Never longer than MAX_PULL_WAIT_S (hotkeys keep working) and never so
    that a sliver shorter than MIN_PULL_WAIT_S is left over."""
    if wait_s <= MAX_PULL_WAIT_S:
        return max(MIN_PULL_WAIT_S, wait_s + WAKE_MARGIN_S)
    return min(MAX_PULL_WAIT_S, wait_s - MIN_PULL_WAIT_S)


def pull_path(pull_x, pull_y, step_ms, seconds=1.0, tick_ms=1.0, mult=1.0, delay_ms=0.0,
              limit_ms=0.0, curve=(), drift=()):
    """Where the cursor goes during a pull of `seconds`, one point per tick,
    starting at (0, 0). Jitter is left out (it is random)."""
    spray = Spray(pull_x, pull_y, step_ms, mult, delay_ms, limit_ms, curve, drift)
    x = y = 0
    acc_x = acc_y = 0.0
    t = 0.0
    points = [(0, 0)]
    for _ in range(int(round(seconds * 1000.0 / tick_ms))):
        mx, my = spray.moved(t, t + tick_ms)
        t += tick_ms
        dx, dy, acc_x, acc_y = pull_tick(acc_x, acc_y, mx, my, 1.0, 1.0, spray.cap)
        x += dx
        y += dy
        points.append((x, y))
    return points


def preview_seconds(limit_ms=0.0, curve=(), drift=(), delay_ms=0.0):
    """Long enough to show the whole spray: 1 s, or 0.5 s past the last
    pattern point, the stop or the start delay, whichever is later."""
    end = max([limit_ms, delay_ms] + [p[0] for p in curve] + [p[0] for p in drift])
    if end <= 0:
        return 1.0
    return max(1.0, math.ceil(end / 100.0) / 10.0 + 0.5)


def clean_pattern(points, lo, hi, snap):
    """Pattern points as a sorted tuple of (ms, value) in range, at most
    PATTERN_MAX_POINTS, a point at 0 ms first, and none closer than
    PATTERN_T_STEP. Raises ValueError/TypeError on junk (text, NaN)."""
    if isinstance(points, (str, bytes, dict)):
        raise TypeError("a pattern is a list of [ms, value] points")
    found = {}
    for p in points:
        t, v = p
        if isinstance(t, bool) or isinstance(v, bool):
            raise TypeError("pattern point is not a number")
        t, v = float(t), float(v)
        if not (math.isfinite(t) and math.isfinite(v)):
            raise ValueError("pattern point is not a number")
        t = round(_clamp(t, 0.0, PATTERN_T_MAX) / PATTERN_T_STEP) * PATTERN_T_STEP
        found.setdefault(t, round(round(_clamp(v, lo, hi) / snap) * snap, 2))
    pts = sorted(found.items())
    if pts and pts[0][0] > 0:
        pts.insert(0, (0.0, pts[0][1]))
    return tuple(pts[:PATTERN_MAX_POINTS])


# ------------------------------------------------------ record a pattern
# You spray once and pull against the recoil by hand; the mouse's own
# movement (raw input) becomes the pull, the Strength curve and the
# Sideways pattern.
REC_BIN_MS = PATTERN_T_STEP   # moves are added up per 10 ms, the pattern's grid
REC_MIN_MS = 250.0            # shorter is a click, not a spray
REC_MIN_COUNTS = 5            # the mouse hardly moved: nothing to learn
REC_SMOOTH_DATA = 6           # bins each side: 130 ms, takes out most hand shake (8-12 Hz)
REC_SMOOTH = 8                # ... and 170 ms for where the lines miss most
REC_SMOOTH_RISING = 30        # 610 ms, down only, after taking out overshoots
REC_GAP = 5                   # bins between pattern points at least (50 ms)
REC_TOL_PCT = 4.0             # how close the Strength points follow what you did
REC_TOL_SIDE = 0.05           # ... and the Sideways points (px per step)
REC_TAKES = 3                 # sprays per recording (you can finish after fewer)
REC_SOURCES = ("mouse", "screen", "correct")
AIM_STILL_S = 0.5             # screen: held still this long (right click held) starts calibrating
AIM_STILL_COUNTS = 4          # ... moving less than this (counts) in that time
SCREEN_SETTLE_S = 0.08        # screen: wait this long past the input lag after a spray
HUD_TEACH_S = 0.6             # after picking a gun by hand, the game has switched by then
BEEP_START = ((700, 80),)                           # calibrating
BEEP_READY = ((1000, 70), (0, 60), (1000, 70))      # calibrated: fire now
BEEP_SAVED = ((1300, 110),)                         # a spray was saved
BEEP_FAIL = ((300, 300),)                           # try again
REC_SMOOTH_SCREEN = 3         # bins each side for a recording from the screen: no hand to catch up
REC_SMOOTH_SIDE_SCREEN = 20   # ... sideways: 410 ms, the screen's tracking noise shows most there
REC_NOISY_PX = 250            # sideways back-and-forth (px) that is more than noise-free tracking gives
REC_NOISY_RATIO = 1.5         # ... plus this much times the way down


def _smooth(values, radius=REC_SMOOTH, widths=None):
    """Moving average with triangle weights (1 2 .. radius+1 .. 2 1), each
    value also counting its bin's width (the first and last are short)."""
    n = len(values)
    out = []
    for i in range(n):
        tot = wsum = 0.0
        for j in range(max(0, i - radius), min(n, i + radius + 1)):
            w = (radius + 1 - abs(i - j)) * (widths[j] if widths else 1.0)
            tot += w * values[j]
            wsum += w
        out.append(tot / wsum)
    return out


def _line_fit(values, weights, knots):
    """Values at `knots` (indexes) for straight lines between them that
    fit `values` best (least squares, each value counting `weights`).
    The total (sum of value x weight) comes out the same, so a pull made
    from it covers the same ground."""
    m_ = len(knots)
    if m_ == 1:
        return [sum(v * w for v, w in zip(values, weights)) / sum(weights)]
    # Each value is shared by the two knots around it (hat functions):
    # the normal equations are tridiagonal.
    diag, off, rhs = [0.0] * m_, [0.0] * m_, [0.0] * m_
    for j in range(m_ - 1):
        a, b = knots[j], knots[j + 1]
        for i in range(a, b + (j == m_ - 2)):
            u = (i - a) / (b - a)
            w, v = weights[i], values[i]
            diag[j] += w * (1 - u) ** 2
            diag[j + 1] += w * u * u
            off[j] += w * u * (1 - u)
            rhs[j] += w * (1 - u) * v
            rhs[j + 1] += w * u * v
    # Thomas algorithm
    c, d = [0.0] * m_, [0.0] * m_
    for j in range(m_):
        den = diag[j] - (off[j - 1] * c[j - 1] if j else 0.0)
        c[j] = off[j] / den if j < m_ - 1 else 0.0
        d[j] = (rhs[j] - (off[j - 1] * d[j - 1] if j else 0.0)) / den
    out = [0.0] * m_
    for j in range(m_ - 1, -1, -1):
        out[j] = d[j] - (c[j] * out[j + 1] if j < m_ - 1 else 0.0)
    return out


def _fit_points(values, weights, tol, max_points=PATTERN_MAX_POINTS):
    """At most `max_points` (index, value) points that, joined by straight
    lines, follow `values` within `tol` (or as close as that many points
    get): each new point goes where the lines miss most, at least REC_GAP
    from the others, and the values are the lines' best fit."""
    n = len(values)
    if n == 1:
        return [(0, values[0])]
    knots = [0, n - 1]
    while True:
        fit = _line_fit(values, weights, knots)
        if len(knots) >= max_points:
            break
        # How far the lines are off, smoothed so hand shake doesn't count.
        miss = [0.0] * n
        for j in range(len(knots) - 1):
            a, b = knots[j], knots[j + 1]
            for i in range(a, b + 1):
                miss[i] = values[i] - (fit[j] + (fit[j + 1] - fit[j]) * (i - a) / (b - a))
        miss = _smooth(miss)
        worst, at = tol, None
        for j in range(len(knots) - 1):
            a, b = knots[j], knots[j + 1]
            for i in range(a + REC_GAP, b - REC_GAP + 1):
                if abs(miss[i]) > worst:
                    worst, at = abs(miss[i]), i
        if at is None:
            break
        bisect.insort(knots, at)
    return list(zip(knots, fit))


def _rising(values):
    """The closest series (least squares) that never goes back down: where
    the values dip, the dip and what came before it meet in the middle
    (pool adjacent violators)."""
    blocks = []  # [sum, count]
    for v in values:
        blocks.append([v, 1])
        while len(blocks) > 1 and blocks[-2][0] * blocks[-1][1] > blocks[-1][0] * blocks[-2][1]:
            total, count = blocks.pop()
            blocks[-1][0] += total
            blocks[-1][1] += count
    out = []
    for total, count in blocks:
        out += [total / count] * count
    return out


REC_ONSET_PX = 0.5            # down from the start (px) that counts as starting to pull


def _median(values):
    v = sorted(values)
    h = len(v) // 2
    return v[h] if len(v) % 2 else (v[h - 1] + v[h]) / 2.0


def _take_speeds(samples, take_ms, mult, ms, width):
    """One take's speed per bin (px per ms before the multiplier), smoothed,
    for the bins it covers whole (all of them if it lasted `ms` or more).
    Bin k is the speed around k*10 ms: from k*10-5 to k*10+5, cut to 0..ms."""
    n = len(width)
    covered = n if take_ms >= ms else max(0, int((take_ms + REC_BIN_MS / 2) // REC_BIN_MS))
    if covered == 0:
        return [], []
    bx, by = [0.0] * covered, [0.0] * covered
    for t, dx, dy in samples:
        if 0 <= t < ms:
            k = min(n - 1, int((t + REC_BIN_MS / 2) // REC_BIN_MS))
            if k < covered:
                bx[k] += dx
                by[k] += dy
    w = width[:covered]
    vx = _smooth([bx[k] / w[k] / mult for k in range(covered)], REC_SMOOTH_DATA, w)
    vy = _smooth([by[k] / w[k] / mult for k in range(covered)], REC_SMOOTH_DATA, w)
    return vx, vy


def _check_times(ms):
    """Every 10 ms from 0, and the end."""
    return [float(j) for j in range(0, int(math.ceil(ms)), int(REC_BIN_MS))] + [ms]


def _take_path(samples, mult, ms):
    """(x, y) at each of _check_times(ms): where the take's hand had moved,
    before the multiplier."""
    moves = sorted(p for p in samples if 0 <= p[0] < ms)
    out, x, y, i = [], 0.0, 0.0, 0
    for j in _check_times(ms):
        while i < len(moves) and (moves[i][0] < j or j == ms):
            x += moves[i][1] / mult
            y += moves[i][2] / mult
            i += 1
        out.append((x, y))
    return out


def pattern_from_recording(samples, ms, step_ms, mult=1.0):
    """pattern_from_takes for a single spray."""
    return pattern_from_takes([(samples, ms, mult)], step_ms)


def pattern_from_takes(takes, step_ms, smooth=REC_SMOOTH_RISING, side_smooth=0):
    """Pull values that redo sprays you countered by hand.

    `takes`: one (samples, ms, mult) per spray: (ms after you started
    firing, dx, dy) for every move of the mouse, how long you fired, and
    the multiplier in use (the pull gets it on top, so it is taken out).
    `step_ms`: your Step interval (kept unless the pull is too strong for
    the slider). `smooth`: bins each side the pull down is smoothed over
    (less for a recording from the screen, which has no hand catching up).
    `side_smooth`: the same for the sideways speed (0 = as recorded; the
    screen's tracking noise needs it).

    With several sprays, what they have in common counts: at every moment
    the middle one of their speeds (two: the average), so an aim move or a
    flick in one spray is left out. The pattern lasts as long as the middle
    spray (of two, the shorter), and the pull stops there (Stop after):
    past what you recorded nothing is known, and holding the last speed is
    what dragged aim into the floor.

    Vertical pull becomes the average speed (or half the fastest, so the
    curve stays within 200%), Strength the way the speed changed, and
    Sideways the left/right movement (Horizontal 0). Start delay goes to 0:
    the pattern starts when you did. Returns (values for Settings.set,
    info), or None if no spray was long enough or the mouse hardly moved.
    """
    good = []
    for smp, take_ms, mult in takes:
        take_ms, mult = min(float(take_ms), PATTERN_T_MAX), float(mult)
        moves = [p for p in smp if 0 <= p[0] < take_ms]
        if (take_ms >= REC_MIN_MS and mult > 0
                and sum(abs(dx) + abs(dy) for _t, dx, dy in moves) >= REC_MIN_COUNTS):
            good.append((moves, take_ms, mult))
    if not good:
        return None
    lengths = sorted(t[1] for t in good)
    ms = lengths[(len(lengths) - 1) // 2]  # the shorter middle: every take but the shortest covers it
    n = int(ms // REC_BIN_MS) + 1
    width = [min((k + 0.5) * REC_BIN_MS, ms) - max((k - 0.5) * REC_BIN_MS, 0.0)
             for k in range(n)]
    width[-1] = ms - max((n - 1.5) * REC_BIN_MS, 0.0)
    speeds = [_take_speeds(smp, take_ms, mult, ms, width) for smp, take_ms, mult in good]
    vx = [_median([sp[0][k] for sp in speeds if k < len(sp[0])]) for k in range(n)]
    vy = [_median([sp[1][k] for sp in speeds if k < len(sp[1])]) for k in range(n)]
    # Where that takes the hand (at the bins' edges), and the same never
    # going back up: recoil only ever kicks up, so moving the mouse up again
    # was fixing an overshoot. Keeping the overshoot without the fix made
    # the pull overshoot every time.
    travel_x = sum(abs(v) * w_ for v, w_ in zip(vx, width))  # px left and right, all told
    if side_smooth:
        vx = _smooth(vx, side_smooth, width)
    path_x, path_y = [0.0], [0.0]
    for k in range(n):
        path_x.append(path_x[-1] + vx[k] * width[k])
        path_y.append(path_y[-1] + vy[k] * width[k])
    low = min(range(n + 1), key=lambda j: path_y[j])
    down = _rising([path_y[low]] * low + path_y[low:])
    # Then smoothed a lot: a gun's pull down kicks in and then holds or
    # eases off, but a hand catching up with it goes strong, nothing,
    # strong, nothing, which played back shakes the aim up and down. Only
    # from where you started pulling, so the pull doesn't start before you.
    vy = [(down[k + 1] - down[k]) / width[k] for k in range(n)]
    start = next((k for k in range(n) if down[k + 1] - down[0] > REC_ONSET_PX), n)
    vy = [0.0] * start + _smooth(vy[start:], smooth, width[start:])
    goal_y = [0.0]  # the path the pull is made to follow
    for k in range(n):
        goal_y.append(goal_y[-1] + vy[k] * width[k])
    if goal_y[-1] > 0:
        goal_y = [y * (down[-1] - down[0]) / goal_y[-1] for y in goal_y]
    want_x, want_y = path_x[-1], down[-1] - down[0]
    # What each spray did, and the middle of them, for the report.
    paths = [_take_path(smp, mult, ms) for smp, take_ms, mult in good if take_ms >= ms]
    mine = [(_median([p[j][0] for p in paths]), _median([p[j][1] for p in paths]))
            for j in range(len(paths[0]))]
    spread = max(math.hypot(p[j][0] - mine[j][0], p[j][1] - mine[j][1])
                 for p in paths for j in range(len(mine)))

    step = float(round(_clamp(step_ms, m.MIN_STEP_MS, m.MAX_STEP_MS)))
    pull_y, curve = 0.0, ()
    mean_y, peak_y = want_y / ms, max(vy)
    if mean_y > 0 and peak_y > 0:
        base = max(mean_y, peak_y * 100.0 / STRENGTH_MAX)  # px per ms at 100%
        strength = [v / base * 100.0 for v in vy]
        curve = tuple((k * REC_BIN_MS, float(round(_clamp(v, STRENGTH_MIN, STRENGTH_MAX))))
                      for k, v in _fit_points(strength, width, REC_TOL_PCT))
        if all(abs(v - 100.0) <= REC_TOL_PCT for _t, v in curve):
            curve = ()
        # Straight lines between the points cover a bit more or less
        # ground than you did: the pull makes up for it.
        fitted = Spray(0.0, base, 1.0, curve=curve).moved(0.0, ms)[1]
        pull_y = base * step * want_y / fitted if fitted > 0 else base * step
    # Stronger than the sliders go (Vertical 20, Sideways 10 px per step):
    # a shorter step interval, so the same speed fits.
    shorter = step
    if pull_y > Y_MAX:
        shorter = math.floor(step * Y_MAX / pull_y)
    side_peak = max(abs(v) for v in vx)  # px per ms
    if side_peak * step > DRIFT_MAX:
        shorter = min(shorter, math.floor(DRIFT_MAX / side_peak))
    if shorter < step:
        shorter = max(m.MIN_STEP_MS, shorter)
        pull_y *= shorter / step
        step = float(shorter)
    too_fast = pull_y > Y_MAX or side_peak * step > DRIFT_MAX * 1.05
    pull_y = round(min(pull_y, Y_MAX), 2)

    side = [v * step for v in vx]  # px per step
    pts = _fit_points(side, width, REC_TOL_SIDE)
    # Same for sideways: the lines end up exactly as far left/right as you.
    got = Spray(0.0, 0.0, step, drift=tuple((k * REC_BIN_MS, v) for k, v in pts)).moved(0.0, ms)[0]
    shift = (want_x - got) * step / ms
    drift = tuple((k * REC_BIN_MS, round(_clamp(v + shift, DRIFT_MIN, DRIFT_MAX), 2))
                  for k, v in pts)
    if all(abs(v) < REC_TOL_SIDE for _t, v in drift):
        drift = ()
    limit = min(LIMIT_MAX, math.ceil(ms / LIMIT_STEP) * LIMIT_STEP)
    vals = {"pull_x": 0.0, "pull_y": pull_y, "step_ms": step, "curve": curve,
            "drift": drift, "delay_ms": 0.0, "limit_ms": limit}

    # How far the pull's path gets from what it was made to follow (your
    # sprays' path without the overshoots), checked every 10 ms; and how
    # much overshoot was taken out.
    path = pull_path(0.0, pull_y, step, ms / 1000.0, 1.0, 1.0, curve=curve, drift=drift)
    edges = [0.0]
    for w_ in width:
        edges.append(edges[-1] + w_)
    err = max(math.hypot(path[i][0] - path_x[k], path[i][1] - goal_y[k])
              for k in range(n + 1) for i in [min(len(path) - 1, int(round(edges[k])))])
    cleaned = 0.0
    for t, (_x, y) in zip(_check_times(ms), mine):
        k = min(n - 1, bisect.bisect_right(edges, t) - 1)
        f = (t - edges[k]) / width[k]
        cleaned = max(cleaned, abs(y - (goal_y[k] + (goal_y[k + 1] - goal_y[k]) * f)))
    mults = sorted({mult for _s, _t, mult in good})
    info = {"ms": ms, "limit_ms": limit, "right": round(want_x), "down": round(want_y),
            "error_px": err, "spread_px": spread, "cleaned_px": cleaned, "takes": len(good),
            "paths": [_take_path(smp, mult, take_ms) for smp, take_ms, mult in good],
            "mult": mults[0] if len(mults) == 1 else None,
            "points": (len(curve), len(drift)), "too_fast": too_fast,
            "travel_x": travel_x,
            "noisy": travel_x > REC_NOISY_PX + REC_NOISY_RATIO * abs(want_y)}
    return vals, info


SMOOTH_OUT = {"curve": REC_SMOOTH_RISING, "drift": 20}  # bins each side


def smooth_out(tab, points):
    """A pattern with the back-and-forth taken out ("Smooth out" in the
    graph's menu), e.g. one recorded before recordings were smoothed:
    strong, nothing, strong... shakes the aim. Same total pull up to the
    last point, then the same value held as before; Strength stays 0
    where it started at 0."""
    points = tuple(points)
    if len(points) < 3:
        return points
    ts = [p[0] for p in points]
    radius = SMOOTH_OUT[tab]
    # Past the last point the value holds: smooth into it, not into an edge.
    n = min(int(PATTERN_T_MAX // PATTERN_T_STEP), int(ts[-1] // PATTERN_T_STEP) + radius) + 1
    vals = [_interp(points, ts, k * PATTERN_T_STEP, 0.0) for k in range(n)]
    start = 0
    if tab == "curve":
        start = next((k for k, v in enumerate(vals) if v > 1.0), n)
    out = vals[:start] + _smooth(vals[start:], radius)
    if tab == "curve":
        got = sum(out)
        out = [v * sum(vals) / got for v in out] if got > 0 else out
        lo, hi, tol = STRENGTH_MIN, STRENGTH_MAX, REC_TOL_PCT
    else:
        out = [v + (sum(vals) - sum(out)) / n for v in out]
        lo, hi, tol = DRIFT_MIN, DRIFT_MAX, REC_TOL_SIDE
    if start > 1:  # no pull up to there: lines from a 0 point there
        pts = [(0, 0.0)] + [(k + start - 1, v) for k, v in
                            _fit_points(out[start - 1:], [1.0] * (n - start + 1), tol,
                                        PATTERN_MAX_POINTS - 1)]
        pts[1] = (pts[1][0], 0.0)
    else:
        pts = _fit_points(out, [1.0] * n, tol)
    if tab == "curve":
        return tuple((k * PATTERN_T_STEP, float(round(_clamp(v, lo, hi)))) for k, v in pts)
    return tuple((k * PATTERN_T_STEP, round(_clamp(v, lo, hi), 2)) for k, v in pts)


FIELDS = ("pull_x", "pull_y", "step_ms", "jitter", "curve", "drift", "delay_ms", "limit_ms")
MAX_PROFILES = 5
# Guns: inside each profile (one per game), one set of the values above per
# weapon, switched with the next-gun hotkey or the game's own weapon keys.
MAX_GUNS = 6
FIRST_GUN = "Gun 1"

# ---------------------------------------------------------------- hotkeys

# (action, what it does, default key)
ACTIONS = (
    ("arm", "Arm / standby", m.VK_CAPITAL),
    ("next_profile", "Next profile (with Shift: back)", VK_F4),
    ("reset", "Reset to defaults", m.VK_F5),
    ("jitter", "Jitter on / off", m.VK_F6),
    ("y_down", "Vertical weaker", m.VK_F7),
    ("y_up", "Vertical stronger", m.VK_F8),
    ("x_left", "Horizontal left", m.VK_F9),
    ("x_right", "Horizontal right", m.VK_F10),
    ("slower", "Slower (interval +10 ms)", m.VK_F11),
    ("faster", "Faster (interval -10 ms)", m.VK_F12),
    ("scope", "Next scope (with Shift: back)", 0x72),  # F3
    ("next_gun", "Next gun (with Shift: back)", 0x71),  # F2
    ("record", "Record a pattern / cancel", 0x2D),  # Insert
)
DEFAULT_KEYS = {a: vk for a, _, vk in ACTIONS}
# Hotkeys added after settings.json had hotkeys. If an older file already
# uses one's default key, it gets the first of SPARE_KEYS that is free.
NEWER_ACTIONS = ("scope", "next_gun", "record")
SPARE_KEYS = (0x72, 0x71, 0x70, 0x2D, 0x24, 0x21, 0x23, 0x22, 0x13)
LOCK_KEYS = (m.VK_CAPITAL, 0x90, 0x91)  # Caps, Num, Scroll Lock: armed while the light is on
VK_ESCAPE = 0x1B
# Keys that can't be hotkeys: left/right mouse (they pull), Shift/Ctrl/Alt
# (used with other keys), Windows keys, and Esc (cancels choosing a key).
NOT_HOTKEYS = {0x01, 0x02, 0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5,
               0x5B, 0x5C, VK_ESCAPE}
CAPTURE_KEYS = tuple(vk for vk in range(0x03, 0xFF) if vk not in NOT_HOTKEYS - {VK_ESCAPE})
# Crouch: a key you hold (or tap, if it toggles) in the game; Shift, Ctrl
# and Alt are fine here because it is read, not used as a hotkey.
VK_CONTROL = 0x11
NOT_CROUCH_KEYS = {0x01, 0x02, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C, VK_ESCAPE}
CROUCH_CAPTURE_KEYS = tuple(vk for vk in range(0x03, 0xFF)
                            if vk not in NOT_CROUCH_KEYS - {VK_ESCAPE})

_KEY_NAMES = {
    0x03: "Break", 0x04: "Middle mouse", 0x05: "Mouse 4", 0x06: "Mouse 5",
    0x08: "Backspace", 0x09: "Tab", 0x0D: "Enter", 0x10: "Shift", 0x11: "Ctrl", 0x12: "Alt",
    0x13: "Pause", 0x14: "Caps Lock",
    0x20: "Space", 0x21: "Page Up", 0x22: "Page Down", 0x23: "End", 0x24: "Home",
    0x25: "Left", 0x26: "Up", 0x27: "Right", 0x28: "Down", 0x2C: "Print Screen",
    0x2D: "Insert", 0x2E: "Delete", 0x5D: "Menu", 0x6A: "Num *", 0x6B: "Num +",
    0x6D: "Num -", 0x6E: "Num .", 0x6F: "Num /", 0x90: "Num Lock", 0x91: "Scroll Lock",
    0xBA: ";", 0xBB: "=", 0xBC: ",", 0xBD: "-", 0xBE: ".", 0xBF: "/", 0xC0: "`",
    0xDB: "[", 0xDC: "\\", 0xDD: "]", 0xDE: "'",
}


def key_name(vk):
    """Readable name of a Windows virtual-key code."""
    if vk in _KEY_NAMES:
        return _KEY_NAMES[vk]
    if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:
        return chr(vk)
    if 0x60 <= vk <= 0x69:
        return f"Num {vk - 0x60}"
    if 0x70 <= vk <= 0x87:
        return f"F{vk - 0x6F}"
    return f"Key {vk:#04x}"


def _locked(method):
    """Run a Settings method holding its lock (see Settings)."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)
    return wrapper


def _flag(v, default):
    """A true/false value from settings.json ("false" and "no" mean off)."""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return default


class Settings:
    """Shared between the UI thread and the macro thread.

    The macro thread reads plain attributes (atomic under the GIL, and
    every value it can see is already in range). Changes come from both
    threads (sliders on one, hotkeys and auto switch on the other), so
    every method that changes things holds `lock`: one thread can't write
    a profile's values into another profile half way through a switch.
    `version` goes up on every change so the UI knows when to redraw.

    Settings live in named profiles (one per game, say), each with one or
    more guns: every gun has its own pull values (FIELDS). `profiles[p]`
    is always the values of profile p's gun in use (`gun[p]`), and
    `guns[p]` holds every gun's. Every change goes into the gun in use
    and is saved to settings.json shortly after.
    """

    def __init__(self):
        self.lock = threading.RLock()
        self.version = 0
        self.enabled = True
        self.on_top = False
        self.hud = True          # show hotkey changes on screen while playing
        self.tray = True         # minimizing hides the window to the system tray
        self.active = "Default"
        self.profiles = {}
        self.links = {}          # profile name -> game exe ("game.exe"), for auto switch
        self.guns = {}           # profile -> {gun name: values}
        self.gun = {}            # profile -> gun in use
        self.gun_keys = {}       # profile -> {gun name: key that picks it}
        self.keys = dict(DEFAULT_KEYS)
        # For every profile: sensitivity multiplier, scope in use, and the
        # pull multiplier for each scope.
        self.sens = 1.0
        self.scope = 0
        self.scope_mult = [1.0] * len(SCOPES)
        # Crouching (key held, or tapped if it toggles) scales the pull by
        # crouch_mult; hip fire pulls on left click alone, scaled by hip_mult
        # instead of the scope's multiplier. 1.0 = no change.
        self.crouch_key = VK_CONTROL
        self.crouch_toggle = False
        self.crouch_mult = 1.0
        self.hip = False
        self.hip_mult = 1.0
        # Record from "mouse" (you pull against the recoil by hand) or
        # "screen" (the game's own recoil, seen on the screen).
        self.rec_source = "mouse"
        # Switch guns by the weapon on screen: off, or on with each gun's
        # look learned when you pick it by hand ({profile: {gun: text}}).
        self.auto_gun = False
        self.gun_icons = {}
        self._icon_cache = {}
        self.hud_box = screen.HUD_BOX
        # Choosing a new key: the window sets `capturing` to an action, the
        # macro thread puts the next key pressed in `captured`.
        self.capturing = None
        self.captured = None
        self._spray = (None, None)  # (what it was made from, Spray)
        # The sprays of the last recording, per (profile, gun): each one's
        # path every 10 ms before the multiplier, shown next to the
        # pattern's path. Kept until the app closes, never saved.
        self.recorded = {}
        self._defaults()
        self.gun[self.active] = FIRST_GUN
        self._store()
        self.dirty = False
        # Undo: a checkpoint is taken once changes settle (see App._tick).
        self.history = []
        self.committed = self._state()
        self.load_error = ""
        # Last hotkey change, for the on-screen display: (counter, text).
        self.notice = (0, "")

    def _state(self):
        return (self.active, self.gun.get(self.active), self._snapshot())

    def _store(self):
        """Put the current values into the profile and its gun in use."""
        vals = self._snapshot()
        self.profiles[self.active] = vals
        gun = self.gun.setdefault(self.active, FIRST_GUN)
        self.guns.setdefault(self.active, {})[gun] = vals
        self.gun_keys.setdefault(self.active, {})

    def say(self, text):
        self.notice = (self.notice[0] + 1, text)

    # --- values
    def _defaults(self):
        self._assign(self._clean({}))

    def _snapshot(self):
        # Patterns are tuples, so a snapshot never changes after the fact.
        return {k: getattr(self, k) for k in FIELDS}

    def _assign(self, vals):
        for k in FIELDS:
            setattr(self, k, vals[k])

    def _apply(self, data):
        vals = self._snapshot()
        vals.update(data)
        self._assign(self._in_range(vals))

    @staticmethod
    def _in_range(vals):
        """Every profile value clamped and rounded (they must be numbers)."""
        return {
            "pull_x": round(_clamp(float(vals["pull_x"]), X_MIN, X_MAX), 2),
            "pull_y": round(_clamp(float(vals["pull_y"]), Y_MIN, Y_MAX), 2),
            "step_ms": round(_clamp(float(vals["step_ms"]), m.MIN_STEP_MS, m.MAX_STEP_MS), 0),
            "jitter": bool(vals["jitter"]),
            "curve": clean_pattern(vals["curve"], STRENGTH_MIN, STRENGTH_MAX, 1.0),
            "drift": clean_pattern(vals["drift"], DRIFT_MIN, DRIFT_MAX, 0.01),
            "delay_ms": round(_clamp(float(vals["delay_ms"]), DELAY_MIN, DELAY_MAX), 0),
            "limit_ms": round(_clamp(float(vals["limit_ms"]), LIMIT_MIN, LIMIT_MAX), 0),
        }

    def spray(self, ads=True, crouch=False):
        """The Spray for the current values (made again only when they
        change), aiming down sights or from the hip, standing or crouched.
        The macro thread calls this on every pass."""
        key = (self.pull_x, self.pull_y, self.step_ms, self.mult(ads, crouch), self.delay_ms,
               self.limit_ms, self.curve, self.drift)
        made = self._spray
        if made[0] != key:
            made = (key, Spray(*key))
            self._spray = made
        return made[1]

    def bump(self):
        self.version += 1
        self.dirty = True

    @_locked
    def reset(self):
        self._defaults()
        self._store()
        self.bump()

    @_locked
    def set(self, **kw):
        vals = self._snapshot()
        vals.update(kw)
        self._assign(self._in_range(vals))
        self._store()
        self.bump()

    @_locked
    def set_recorded(self, first, paths=(), **kw):
        """Values from a recording. Every take of one recording updates the
        pattern, but Ctrl+Z goes back to before the recording in one step.
        `paths`: the sprays, for recorded_paths()."""
        self.recorded[(self.active, self.current_gun())] = tuple(tuple(p) for p in paths)
        self.checkpoint()  # changes made before stay their own step
        self.set(**kw)
        if first:
            self.checkpoint()
        else:
            self.committed = self._state()

    def recorded_paths(self):
        """The sprays recorded for the gun in use since the app started."""
        return self.recorded.get((self.active, self.current_gun()), ())

    # --- profiles
    def names(self):
        return list(self.profiles.keys())

    @_locked
    def use(self, name):
        if name in self.profiles:
            self.active = name
            self._apply(self.profiles[name])
            self.bump()

    @_locked
    def next_profile(self, step=1):
        names = self.names()
        if len(names) > 1:
            self.use(names[(names.index(self.active) + step) % len(names)])

    # --- undo
    @_locked
    def checkpoint(self):
        cur = self._state()
        if cur != self.committed:
            self.history.append(self.committed)
            del self.history[:-40]
            self.committed = cur

    @_locked
    def undo(self):
        self.checkpoint()
        while self.history:
            name, gun, vals = self.history.pop()
            if name in self.profiles and gun in self.guns.get(name, {}):
                self.active = name
                self.gun[name] = gun
                self._apply(vals)
                self._store()
                self.committed = self._state()
                self.bump()
                return True
        return False

    @_locked
    def add(self, name):
        """New profile, a copy of the current one (all its guns)."""
        name = name.strip()[:16]
        if not name or name in self.profiles or len(self.profiles) >= MAX_PROFILES:
            return False
        old = self.active
        self.guns[name] = dict(self.guns[old])
        self.gun[name] = self.gun[old]
        self.gun_keys[name] = dict(self.gun_keys.get(old, {}))
        self.gun_icons[name] = dict(self.gun_icons.get(old, {}))
        self.profiles[name] = self._snapshot()
        self.active = name
        self.bump()
        return True

    @_locked
    def rename(self, old, new):
        new = new.strip()[:16]
        if not new or new in self.profiles or old not in self.profiles:
            return False
        self.profiles = {(new if k == old else k): v for k, v in self.profiles.items()}
        for table in (self.links, self.guns, self.gun, self.gun_keys, self.gun_icons):
            if old in table:
                table[new] = table.pop(old)
        if self.active == old:
            self.active = new
        self.bump()
        return True

    @_locked
    def delete(self, name):
        if name not in self.profiles or len(self.profiles) <= 1:
            return False
        del self.profiles[name]
        for table in (self.links, self.guns, self.gun, self.gun_keys, self.gun_icons):
            table.pop(name, None)
        if self.active == name:
            self.use(self.names()[0])
        self.bump()
        return True

    # --- guns (in the profile in use)
    def gun_names(self):
        return list(self.guns.get(self.active, {FIRST_GUN: None}).keys())

    def current_gun(self):
        return self.gun.get(self.active, FIRST_GUN)

    @_locked
    def use_gun(self, name):
        """Switch to gun `name` of the profile in use."""
        guns = self.guns.get(self.active, {})
        if name not in guns:
            return False
        self._store()
        self.gun[self.active] = name
        self.profiles[self.active] = guns[name]
        self._apply(guns[name])
        self.bump()
        return True

    @_locked
    def next_gun(self, step=1):
        names = self.gun_names()
        if len(names) > 1:
            self.use_gun(names[(names.index(self.current_gun()) + step) % len(names)])

    # --- patterns to and from a file (back up, share)
    @_locked
    def export_patterns(self):
        """Every profile's guns and their values, for a backup file."""
        self._store()
        return {"attack_shark_patterns": 1,
                "profiles": {p: {"guns": {g: dict(v) for g, v in self.guns.get(p, {}).items()}}
                             for p in self.profiles}}

    @_locked
    def import_patterns(self, data):
        """Guns from a backup file: a gun with the same name in the same
        profile is replaced, others are added (a missing profile is made).
        What doesn't fit (MAX_PROFILES, MAX_GUNS) or can't be read is left
        out. Returns (added, replaced, left out)."""
        if not isinstance(data, dict) or not isinstance(data.get("profiles"), dict):
            raise ValueError("not a patterns file")
        self._store()
        added = replaced = left = 0
        for pname, pdata in data["profiles"].items():
            pname = str(pname).strip()[:16]
            raw = pdata.get("guns") if isinstance(pdata, dict) else None
            if not pname or not isinstance(raw, dict) or not raw:
                continue
            if pname not in self.profiles:
                if len(self.profiles) >= MAX_PROFILES:
                    left += len(raw)
                    continue
                self.guns[pname], self.gun[pname], self.gun_keys[pname] = {}, None, {}
            target = self.guns[pname]
            for g, gv in raw.items():
                g = str(g).strip()[:12]
                try:
                    vals = self._clean(gv)
                except (TypeError, ValueError, AttributeError):
                    left += 1
                    continue
                if not g:
                    left += 1
                elif g in target:  # in place: profiles[] may be this very dict
                    target[g].clear()
                    target[g].update(vals)
                    replaced += 1
                elif len(target) < MAX_GUNS:
                    target[g] = vals
                    added += 1
                else:
                    left += 1
            if not target:  # a new profile nothing could go into
                del self.guns[pname], self.gun[pname], self.gun_keys[pname]
                continue
            if self.gun.get(pname) not in target:
                self.gun[pname] = next(iter(target))
            self.profiles[pname] = target[self.gun[pname]]
        self._assign(self._in_range(self.profiles[self.active]))
        self._store()
        self.bump()
        return added, replaced, left

    @_locked
    def add_gun(self, name):
        """New gun in the profile in use, a copy of the gun in use."""
        name = str(name).strip()[:12]
        guns = self.guns.setdefault(self.active, {})
        if not name or name in guns or len(guns) >= MAX_GUNS:
            return False
        self._store()
        guns[name] = self._snapshot()
        self.gun[self.active] = name
        self.profiles[self.active] = guns[name]
        self.bump()
        return True

    @_locked
    def rename_gun(self, old, new):
        new = str(new).strip()[:12]
        guns = self.guns.get(self.active, {})
        if not new or new in guns or old not in guns:
            return False
        self.guns[self.active] = {(new if k == old else k): v for k, v in guns.items()}
        for table in (self.gun_keys.get(self.active, {}), self.gun_icons.get(self.active, {})):
            if old in table:
                table[new] = table.pop(old)
        if self.gun.get(self.active) == old:
            self.gun[self.active] = new
        self.bump()
        return True

    @_locked
    def delete_gun(self, name):
        guns = self.guns.get(self.active, {})
        if name not in guns or len(guns) <= 1:
            return False
        del guns[name]
        self.gun_keys.get(self.active, {}).pop(name, None)
        self.gun_icons.get(self.active, {}).pop(name, None)
        if self.current_gun() == name:
            first = next(iter(guns))
            self.gun[self.active] = first
            self.profiles[self.active] = guns[first]
            self._apply(guns[first])
        self.bump()
        return True

    # --- the weapon on screen picks the gun (auto_gun)
    @_locked
    def set_auto_gun(self, on):
        self.auto_gun = bool(on)
        self.bump()

    @_locked
    def set_gun_icon(self, gun, sig):
        """What `gun`'s weapon looks like on screen (None: forget it). Other
        guns of the profile with the same look lose it: one look, one gun."""
        icons = self.gun_icons.setdefault(self.active, {})
        if sig is None:
            icons.pop(gun, None)
        elif gun in self.guns.get(self.active, {}):
            for other, text in list(icons.items()):
                if other != gun and screen.similarity(sig, screen.unpack(text)) >= screen.HUD_MATCH:
                    del icons[other]
            icons[gun] = screen.pack(sig)
        self.bump()

    def icons(self):
        """{gun: signature} of the profile in use."""
        out = {}
        for gun, text in self.gun_icons.get(self.active, {}).items():
            cached = self._icon_cache.get(text)
            if cached is None:
                cached = self._icon_cache[text] = screen.unpack(text)
            out[gun] = cached
        return out

    def gun_key_ok(self, vk):
        """A key can pick a gun unless it can't be a hotkey at all, or it
        already is a hotkey or the crouch key (it would do two things)."""
        return (isinstance(vk, int) and not isinstance(vk, bool) and 0x03 <= vk <= 0xFE
                and vk not in NOT_HOTKEYS and vk not in self.keys.values()
                and vk != self.crouch_key)

    @_locked
    def set_gun_key(self, gun, vk):
        """The key that picks `gun` (your weapon key in the game, say 1),
        or None for none. A key picks one gun only."""
        keys = self.gun_keys.setdefault(self.active, {})
        if gun not in self.guns.get(self.active, {}):
            return False
        if vk is None:
            keys.pop(gun, None)
        elif not self.gun_key_ok(vk):
            return False
        else:
            for other in [g for g, k in keys.items() if k == vk]:
                del keys[other]
            keys[gun] = vk
        self.bump()
        return True

    # --- hotkeys
    @_locked
    def set_key(self, action, vk):
        """Give `action` the key `vk`. If another action had that key, the
        two swap, so no key ever does two things. A gun's key loses it (the
        hotkey wins); the crouch key can't be a hotkey."""
        if action not in self.keys or not isinstance(vk, int) or isinstance(vk, bool) \
                or vk in NOT_HOTKEYS or not 0x03 <= vk <= 0xFE or vk == self.crouch_key:
            return False
        old = self.keys[action]
        for other, key in self.keys.items():
            if key == vk and other != action:
                self.keys[other] = old
        self.keys[action] = vk
        for keys in self.gun_keys.values():
            for gun in [g for g, k in keys.items() if k == vk]:
                del keys[gun]
        self.bump()
        return True

    # --- crouch and hip fire (every profile)
    def crouch_key_ok(self, vk):
        return (isinstance(vk, int) and not isinstance(vk, bool) and 0x03 <= vk <= 0xFE
                and vk not in NOT_CROUCH_KEYS and vk not in self.keys.values())

    @_locked
    def set_crouch_key(self, vk):
        """The key you crouch with in the game. A gun's key loses it."""
        if not self.crouch_key_ok(vk):
            return False
        self.crouch_key = vk
        for keys in self.gun_keys.values():
            for gun in [g for g, k in keys.items() if k == vk]:
                del keys[gun]
        self.bump()
        return True

    @_locked
    def set_crouch(self, mult=None, toggle=None):
        if mult is not None:
            self.crouch_mult = round(_clamp(float(mult), MULT_MIN, MULT_MAX), 2)
        if toggle is not None:
            self.crouch_toggle = bool(toggle)
        self.bump()

    @_locked
    def set_hip(self, on=None, mult=None):
        if on is not None:
            self.hip = bool(on)
        if mult is not None:
            self.hip_mult = round(_clamp(float(mult), MULT_MIN, MULT_MAX), 2)
        self.bump()

    @_locked
    def set_rec_source(self, src):
        if src in REC_SOURCES and src != self.rec_source:
            self.rec_source = src
            self.bump()

    # --- multipliers for every profile
    def mult(self, ads=True, crouch=False):
        """What every pull is scaled by: sensitivity x the scope in use
        (aiming down sights) or the hip fire multiplier, x the crouch
        multiplier while crouched."""
        aim = self.scope_mult[self.scope] if ads else self.hip_mult
        return self.sens * aim * (self.crouch_mult if crouch else 1.0)

    @_locked
    def set_sens(self, v):
        self.sens = round(_clamp(float(v), MULT_MIN, MULT_MAX), 2)
        self.bump()

    @_locked
    def set_scope_mult(self, i, v):
        self.scope_mult[i] = round(_clamp(float(v), MULT_MIN, MULT_MAX), 2)
        self.bump()

    @_locked
    def next_scope(self, step=1):
        self.scope = (self.scope + step) % len(SCOPES)
        self.bump()

    @staticmethod
    def _clean_mult(v):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            return 1.0
        return round(_clamp(float(v), MULT_MIN, MULT_MAX), 2)

    @_locked
    def reset_keys(self):
        self.keys = dict(DEFAULT_KEYS)
        self.bump()

    @staticmethod
    def _clean_keys(data):
        """Hotkeys from settings.json, or the defaults if anything is off."""
        if not isinstance(data, dict):
            return dict(DEFAULT_KEYS)
        keys = dict(DEFAULT_KEYS)
        for action, vk in data.items():
            if action in keys:
                if (not isinstance(vk, int) or isinstance(vk, bool) or vk in NOT_HOTKEYS
                        or not 0x03 <= vk <= 0xFE):
                    return dict(DEFAULT_KEYS)
                keys[action] = vk
        # Hotkeys the file doesn't have yet (added in a newer version) get
        # their default key if it is free, else a free spare, so the saved
        # ones are kept. Older newer ones pick first.
        missing = [a for a in NEWER_ACTIONS if a not in data]
        fixed = {a: vk for a, vk in keys.items() if a not in missing}
        for action in missing:
            taken = set(fixed.values())
            if keys[action] in taken:
                free = [vk for vk in SPARE_KEYS if vk not in taken]
                if not free:
                    return dict(DEFAULT_KEYS)
                keys[action] = free[0]
            fixed[action] = keys[action]
        if len(set(keys.values())) != len(keys):
            return dict(DEFAULT_KEYS)
        return keys

    # --- auto switch: a profile can be linked to a game's exe
    @staticmethod
    def _exe_name(exe):
        exe = str(exe).strip().strip('"').replace("/", "\\").rsplit("\\", 1)[-1].lower()
        if exe and not exe.endswith(".exe"):
            exe += ".exe"
        return exe[:64]

    @_locked
    def link(self, name, exe):
        """Link profile `name` to a game. A game links to one profile only."""
        exe = self._exe_name(exe)
        if name not in self.profiles or exe in ("", ".exe"):
            return False
        self.links = {k: v for k, v in self.links.items() if v != exe}
        self.links[name] = exe
        self.bump()
        return True

    @_locked
    def unlink(self, name):
        if self.links.pop(name, None) is None:
            return False
        self.bump()
        return True

    def profile_for_exe(self, exe):
        exe = self._exe_name(exe) if exe else ""
        for name, linked in self.links.items():
            if linked == exe and name in self.profiles:
                return name
        return None

    # --- file
    @staticmethod
    def _clean(data):
        """One profile from settings.json as in-range values.

        Missing keys get the defaults (not the previous profile's values).
        Raises ValueError/TypeError on junk such as text or NaN.
        """
        data = dict(data)
        vals = {"pull_x": 0.0, "pull_y": m.DEFAULT_PULL_Y, "step_ms": m.DEFAULT_STEP_MS,
                "delay_ms": 0.0, "limit_ms": 0.0, "fade_ms": 0.0, "late_pct": 100.0}
        for k in vals:
            if k in data:
                if isinstance(data[k], bool):
                    raise TypeError(f"{k} is not a number")
                vals[k] = float(data[k])
                if not math.isfinite(vals[k]):
                    raise ValueError(f"{k} is not a number")
        if "sway" in data:  # made with the old swing version: start centred
            vals["pull_x"] = 0.0
        vals["jitter"] = _flag(data.get("jitter", False), False)
        vals["drift"] = data.get("drift", ())
        if "curve" in data:
            vals["curve"] = data["curve"]
        else:  # older versions: one change part way through, over 100 ms
            vals["curve"] = curve_from_fade(round(_clamp(vals["fade_ms"], 0.0, 2000.0)),
                                            round(_clamp(vals["late_pct"], 0.0, 200.0)))
        return Settings._in_range(vals)

    @staticmethod
    def _clean_guns(data, vals):
        """A profile's guns from settings.json: ({name: values}, gun in use,
        {name: key, not checked yet}). The profile's own values are the gun
        in use's (older versions and hand edits change those). A file from
        before guns gives one gun. Raises like _clean on junk values."""
        raw = data.get("guns")
        guns = {}
        if isinstance(raw, dict):
            for g, gv in raw.items():
                g = str(g).strip()[:12]
                if g and g not in guns and len(guns) < MAX_GUNS:
                    guns[g] = Settings._clean(gv)
        use = data.get("gun")
        use = str(use).strip()[:12] if isinstance(use, str) else ""
        if use not in guns:
            use = next(iter(guns), FIRST_GUN)
        guns[use] = vals
        keys = data.get("gun_keys")
        keys = {str(g).strip()[:12]: vk for g, vk in keys.items()} if isinstance(keys, dict) else {}
        return guns, use, keys

    @_locked
    def load(self):
        """Read settings.json. If it can't be read (say, a typo from editing
        it by hand), a copy is kept as settings.json.bad before the next
        auto-save replaces it, and the defaults are used."""
        self.load_error = ""
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
        except OSError:
            return
        except ValueError:
            self._keep_bad_file()
            return
        if not isinstance(data, dict):
            self._keep_bad_file()
            return
        try:
            guns = {}
            if "profiles" in data:
                profiles = {}
                for k, v in data["profiles"].items():
                    name = str(k).strip()[:16] or "Default"
                    if name not in profiles:  # two names cut to the same 16 letters: first wins
                        profiles[name] = self._clean(v)
                        guns[name] = self._clean_guns(v, profiles[name])
                on_top = _flag(data.get("on_top", False), False)
                hud = _flag(data.get("hud", True), True)
            else:  # settings.json from the first version: one flat set of values
                profiles = {"Default": self._clean(data)}
                guns["Default"] = self._clean_guns({}, profiles["Default"])
                on_top, hud = self.on_top, self.hud
        except (TypeError, ValueError, AttributeError):
            self._keep_bad_file()
            return
        active = data.get("active")
        active = str(active).strip()[:16] if isinstance(active, str) else None
        if profiles:
            self.profiles = dict(list(profiles.items())[:MAX_PROFILES])
            self.guns = {n: guns[n][0] for n in self.profiles}
            self.gun = {n: guns[n][1] for n in self.profiles}
            self.gun_keys = {n: guns[n][2] for n in self.profiles}
        self.on_top, self.hud = on_top, hud
        self.tray = _flag(data.get("tray", True), True)
        self.keys = self._clean_keys(data.get("keys"))
        crouch_key = data.get("crouch_key", VK_CONTROL)
        self.crouch_key = crouch_key if self.crouch_key_ok(crouch_key) else VK_CONTROL
        self.crouch_toggle = _flag(data.get("crouch_toggle", False), False)
        self.crouch_mult = self._clean_mult(data.get("crouch_mult", 1.0))
        self.hip = _flag(data.get("hip", False), False)
        self.hip_mult = self._clean_mult(data.get("hip_mult", 1.0))
        src = data.get("rec_source")
        self.rec_source = src if src in REC_SOURCES else "mouse"
        self.auto_gun = _flag(data.get("auto_gun", False), False)
        icons = data.get("gun_icons")
        self.gun_icons = {}
        if isinstance(icons, dict):
            for p, guns_ in icons.items():
                if p in self.profiles and isinstance(guns_, dict):
                    self.gun_icons[p] = {g: t for g, t in guns_.items()
                                         if g in self.guns[p] and isinstance(t, str)}
        box = data.get("hud_box")
        try:
            box = tuple(float(v) for v in box)
            ok = len(box) == 4 and 0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1
        except (TypeError, ValueError):
            ok = False
        self.hud_box = box if ok else screen.HUD_BOX
        # Gun keys last: one that is now a hotkey or the crouch key, or
        # picks two guns, is dropped.
        for name, keys in self.gun_keys.items():
            kept = {}
            for g, vk in keys.items():
                if g in self.guns[name] and self.gun_key_ok(vk) and vk not in kept.values():
                    kept[g] = vk
            self.gun_keys[name] = kept
        self.sens = self._clean_mult(data.get("sens", 1.0))
        scopes = data.get("scopes")
        scopes = scopes if isinstance(scopes, dict) else {}
        self.scope_mult = [self._clean_mult(scopes.get(n, 1.0)) for n in SCOPES]
        scope = data.get("scope")
        self.scope = SCOPES.index(scope) if isinstance(scope, str) and scope in SCOPES else 0
        self.links = {}
        links = data.get("links")
        if isinstance(links, dict):
            for name, exe in links.items():
                name = str(name).strip()[:16]
                if name in self.profiles and isinstance(exe, str):
                    self.link(name, exe)
        self.use(active if active in self.profiles else self.names()[0])
        self.dirty = False
        self.history = []
        self.committed = self._state()

    def _keep_bad_file(self):
        bad = SETTINGS_PATH + ".bad"
        try:
            shutil.copyfile(SETTINGS_PATH, bad)
        except OSError:
            pass
        self.load_error = (f"settings.json could not be read, so defaults are in use. "
                           f"Your old file was kept as {os.path.basename(bad)}.")

    def save(self):
        with self.lock:  # take a consistent copy, write it without the lock
            self.dirty = False
            # Each profile: the values of its gun in use (what older versions
            # read), then every gun's.
            profiles = {name: dict(vals, gun=self.gun.get(name, FIRST_GUN),
                                   guns=self.guns.get(name, {FIRST_GUN: vals}),
                                   gun_keys=self.gun_keys.get(name, {}))
                        for name, vals in self.profiles.items()}
            text = json.dumps({"active": self.active, "on_top": self.on_top, "hud": self.hud,
                               "tray": self.tray, "sens": self.sens,
                               "scope": SCOPES[self.scope],
                               "scopes": dict(zip(SCOPES, self.scope_mult)),
                               "crouch_key": self.crouch_key,
                               "crouch_toggle": self.crouch_toggle,
                               "crouch_mult": self.crouch_mult,
                               "hip": self.hip, "hip_mult": self.hip_mult,
                               "rec_source": self.rec_source,
                               "auto_gun": self.auto_gun, "gun_icons": self.gun_icons,
                               "hud_box": list(self.hud_box),
                               "profiles": profiles, "links": self.links,
                               "keys": self.keys}, indent=2)
        tmp = SETTINGS_PATH + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, SETTINGS_PATH)
        except OSError:
            pass


# ------------------------------------------------------------ macro thread

class MacroWorker(threading.Thread):
    """The macro, running beside the window and reading `Settings`."""

    raw_factory = rawmouse.RawMouse  # reads the real mouse while recording
    screen_factory = screen.Capture  # watches the screen while recording from it
    hud_factory = screen.HudWatcher  # reads the weapon on screen (auto_gun)

    def __init__(self, settings):
        super().__init__(daemon=True)
        self.s = settings
        self.stop_event = threading.Event()
        # Read by the UI: armed (named after Caps Lock, the default arm key).
        arm = settings.keys["arm"]
        self.caps = m.is_toggled(arm) if arm in LOCK_KEYS else False
        self.pulling = False
        self.ads = True        # aiming (right button held) or hip fire
        self.crouched = False
        self.spray_ms = -1.0   # how far into a spray the pull is (-1: not pulling)
        self.error = ""
        self.last_exe = None   # program in front at the last auto-switch check
        self.next_exe_check = 0.0
        self.held_before = False  # the buttons that start a pull, at the last pass
        self.skip_press = False   # ignore this press until it is let go
        # Recording a pattern: None, "armed" (waiting for you to fire) or
        # "recording". The window asks for it with `record_request`.
        self.record = None
        self.record_request = False
        self.record_note = (0, "")  # the last recording message, for the window
        self.raw = None
        self.rec_t0 = 0.0
        self.rec_mult = 1.0
        self.rec_takes = []    # (samples, ms, multiplier) of each spray so far
        self.rec_for = None    # (profile, gun) the sprays are for
        self.rec_saved = ""    # where the last spray went and its numbers, for the messages
        self.rec_step = 0.0
        self.rec_info = None
        # Recording from the screen: "aim" (waiting for you to hold still),
        # "calibrating", then "armed" and "recording" as above, and
        # "settling" (the screen is a bit behind: waiting for the spray's
        # last frames).
        self.rec_screen = False
        # Switching guns by the weapon on screen.
        self.hud = None
        self.next_hud = 0.0
        self.hud_seen = 0.0     # time of the last read looked at
        self.hud_pending = None  # a gun seen once; switched to when seen twice in a row
        self.teach_at = 0.0     # learn the look of the gun picked by hand at this time
        self.teach_gun = None
        self.rec_correct = False  # screen, with the macro pulling: fixes the pattern in use
        self.rec_sent = []     # the macro's moves during this spray: (time, dx, dy)
        self.rec_left = []     # correcting: how far the aim still moved, per spray (px)
        self.cap = None
        self.cal = None        # screen.Calibration
        self.cal_t0 = 0.0
        self.cal_end = 0.0
        self.cal_todo = []     # calibration moves still to send: (time, dx, dy)
        self.cal_sent = []     # ... and sent
        self.still_since = 0.0
        self.next_still = 0.0
        self.rec_end = 0.0
        self.rec_ms = 0.0

    def _auto_switch(self, now):
        """Twice a second: if you switched to a game linked to a profile, use
        that profile. Only when the program in front changes, so F4 still
        works inside the game."""
        if now < self.next_exe_check:
            return
        self.next_exe_check = now + 0.5
        exe = m.foreground_exe()
        if exe == self.last_exe:
            return
        self.last_exe = exe
        s = self.s
        name = s.profile_for_exe(exe) if s.links else None
        if name and name != s.active:
            s.use(name)
            s.say(f"Profile: {name} (auto)")

    def _hotkey(self, action):
        s = self.s
        if action == "arm":
            if s.keys["arm"] not in LOCK_KEYS:  # lock keys are read from their light
                self.caps = not self.caps
        elif action == "next_profile":
            if m.is_pressed(VK_MENU):  # Alt+F4 closes windows; leave it alone
                return
            s.next_profile(-1 if m.is_pressed(VK_SHIFT) else 1)
            s.say(f"Profile: {s.active}")
        elif action == "reset":
            s.reset()
            s.say("Reset to defaults")
        elif action == "jitter":
            s.set(jitter=not s.jitter)
            s.say("Jitter " + ("on" if s.jitter else "off"))
        elif action in ("y_down", "y_up"):
            s.set(pull_y=s.pull_y + (PULL_STEP if action == "y_up" else -PULL_STEP))
            s.say(f"Vertical  {s.pull_y:.2f}")
        elif action in ("x_left", "x_right"):
            s.set(pull_x=s.pull_x + (PULL_STEP if action == "x_right" else -PULL_STEP))
            s.say(f"Horizontal  {_lr(s.pull_x)}")
        elif action == "scope":
            s.next_scope(-1 if m.is_pressed(VK_SHIFT) else 1)
            s.say(f"Scope {SCOPES[s.scope]}  \u00b7  x{s.scope_mult[s.scope]:.2f}")
        elif action == "next_gun":
            s.next_gun(-1 if m.is_pressed(VK_SHIFT) else 1)
            s.say(f"Gun: {s.current_gun()}")
            self._picked_by_hand()
        elif action == "record":
            self._toggle_record()
        elif action in ("slower", "faster"):
            s.set(step_ms=s.step_ms + (MS_STEP if action == "slower" else -MS_STEP))
            s.say(f"Interval  {s.step_ms:.0f} ms")

    def _capture(self, held):
        """While the window is waiting for a new key: report the first key
        that goes down (keys already held when it started don't count)."""
        for vk in self._capture_keys():
            now = m.is_pressed(vk)
            if now and not held.get(vk, True):
                self.s.captured = vk
                held[vk] = now
                return
            held[vk] = now

    def _capture_keys(self):
        return CROUCH_CAPTURE_KEYS if self.s.capturing == "crouch" else CAPTURE_KEYS

    # --- the weapon on screen picks the gun
    def _picked_by_hand(self):
        """You picked a gun with F2 or its key: with auto_gun on, learn what
        it looks like on screen once the game has switched to it."""
        if self.s.auto_gun and not m.foreground_is_own():
            self.teach_at = time.perf_counter() + HUD_TEACH_S
            self.teach_gun = self.s.current_gun()

    def _stop_hud(self):
        hud, self.hud = self.hud, None
        if hud is not None:
            hud.stop()

    def _auto_gun(self, t):
        """A few times a second while armed: which weapon is on screen, and
        the gun for it. Nothing while pulling or recording."""
        s = self.s
        if not (s.auto_gun and self.caps and s.enabled and self.record is None):
            self._stop_hud()
            self.teach_at = 0.0
            return
        if self.hud is None:
            self.hud = self.hud_factory(s.hud_box)
            self.hud.start()
            self.hud_pending = None
        if self.pulling or t < self.next_hud:
            return
        self.next_hud = t + screen.HUD_EVERY_S
        seen, sig = self.hud.latest
        if sig is None or seen == self.hud_seen:
            return
        self.hud_seen = seen
        if self.teach_at and seen >= self.teach_at:
            gun, self.teach_at = self.teach_gun, 0.0
            if gun == s.current_gun():
                s.set_gun_icon(gun, sig)
                s.say(f"Learned what {gun} looks like")
            return
        if self.teach_at:
            return  # the game is still switching
        gun, _score = screen.best_match(sig, s.icons())
        if gun is None or gun == s.current_gun():
            self.hud_pending = None
        elif gun == self.hud_pending:
            self.hud_pending = None
            if s.use_gun(gun):
                s.say(f"Gun: {gun} (seen)")
        else:
            self.hud_pending = gun

    # --- recording a pattern
    def _record_said(self, text, short=None):
        """`text` on the HUD, `short` (or text) under the pattern graph."""
        if self.rec_saved and self.record is not None:
            text += ". " + self.rec_saved
        self.s.say(text)
        self.record_note = (self.record_note[0] + 1, short or text)

    def _toggle_record(self):
        """Arm recording; while armed, finish (if a spray was recorded) or
        cancel."""
        if self.record is not None:
            if self.rec_takes:
                self._finish_recording()
            else:
                self._stop_recording()
                self._record_said("Recording cancelled")
            return
        raw = self.raw_factory()
        if not raw.start():
            self._record_said(f"Can't record: {raw.error}")
            return
        self.raw = raw
        self.record = "armed"
        self.rec_takes = []
        self.rec_step = self.s.step_ms
        self.skip_press = self.held_before  # wait for a new press
        self.rec_screen = self.s.rec_source in ("screen", "correct")
        self.rec_correct = self.s.rec_source == "correct"
        self.rec_left = []
        if self.rec_correct and not (self.caps and self.s.enabled):
            self._stop_recording()
            m.beep(*BEEP_FAIL)
            arm = key_name(self.s.keys["arm"])
            self._record_said(f"Correcting needs the macro armed: turn on {arm} first",
                              f"Arm the macro ({arm}) to correct")
            return
        if self.rec_screen:
            cap = self.screen_factory()
            if not cap.start():
                self._stop_recording()
                m.beep(*BEEP_FAIL)
                self._record_said(f"Can't see the screen: {cap.error}")
                return
            self.cap, self.cal = cap, None
            self.record = "aim"
            self.still_since = self.next_still = time.perf_counter()
            aim = "" if self.s.hip else " and hold right click (aim down sights)"
            if self.rec_correct:
                self._record_said(f"Correct the pattern: aim at a wall{aim}, and hold still. "
                                  f"The macro moves your aim a bit to measure, then beeps "
                                  f"twice: spray without touching the mouse, the macro pulls",
                                  f"Aim at a wall{aim}, hold still, wait for two beeps")
                return
            self._record_said(f"Record from the screen: aim at a wall{aim}, and hold still. "
                              f"The macro moves your aim a bit to measure, then beeps twice: "
                              f"spray without touching the mouse",
                              f"Aim at a wall{aim}, hold still, wait for two beeps")
            return
        how = "left click" if self.s.hip else "right + left click"
        self._record_said(f"Record: spray ({how}), pulling against the recoil by hand. "
                          f"{REC_TAKES} sprays make it more accurate",
                          f"Spray 1 of {REC_TAKES}, pulling against the recoil by hand")

    def _stop_recording(self):
        if self.record == "calibrating":
            self._undo_calibration()
        raw, self.raw = self.raw, None
        cap, self.cap = self.cap, None
        self.record = None
        self.spray_ms = -1.0
        self.rec_takes = []
        self.rec_saved = ""
        if raw is not None:
            raw.stop()
        if cap is not None:
            cap.stop()

    # --- recording from the screen
    def _undo_calibration(self):
        """Put the aim back where it was if calibrating stopped half way."""
        x = -sum(dx for _t, dx, _dy in self.cal_sent)
        y = -sum(dy for _t, _dx, dy in self.cal_sent)
        self.cal_sent, self.cal_todo = [], []
        while x or y:
            sx, sy = (int(_clamp(x, -m.MAX_MOVE, m.MAX_MOVE)),
                      int(_clamp(y, -m.MAX_MOVE, m.MAX_MOVE)))
            m.move_rel(sx, sy)
            x, y = x - sx, y - sy

    def _calibrate_pass(self, t, pressed):
        """Waiting for you to hold still (aim), then moving your aim down,
        up, right and left a bit while the screen is watched (calibrating):
        how far the picture moves per count, and how late."""
        s = self.s
        ready = (s.hip or m.is_pressed(m.VK_RBUTTON)) and not m.is_pressed(m.VK_LBUTTON)
        if self.record == "aim":
            if pressed:  # fired before the beeps: not recorded
                self.skip_press = True
                self._record_said("Not yet: hold still until the two beeps",
                                  "Not yet: hold still until the two beeps")
                return
            if t < self.next_still:
                return
            self.next_still = t + 0.05
            moved = sum(abs(dx) + abs(dy) for _t, dx, dy in self.raw.since(t - AIM_STILL_S, t))
            if not ready or moved > AIM_STILL_COUNTS:
                self.still_since = t
            elif t - self.still_since >= AIM_STILL_S:
                moves, length = screen.calibration_moves()
                self.cal_t0, self.cal_end = t, t + length
                self.cal_todo = [(t + tm, dx, dy) for tm, dx, dy in moves]
                self.cal_sent = []
                self.record = "calibrating"
                m.beep(*BEEP_START)
                self._record_said("Calibrating: hold still\u2026", "Calibrating: hold still\u2026")
            return
        if pressed or not ready:
            self._undo_calibration()
            self.record = "aim"
            self.still_since = t
            m.beep(*BEEP_FAIL)
            self._record_said("Calibration stopped: hold still until the two beeps",
                              "Calibration stopped: hold still until the two beeps")
            return
        while self.cal_todo and self.cal_todo[0][0] <= t:
            _due, dx, dy = self.cal_todo.pop(0)
            m.move_rel(dx, dy)
            self.cal_sent.append((t, dx, dy))
        if self.cal_todo or t < self.cal_end + SCREEN_SETTLE_S:
            return
        frames = self.cap.since(self.cal_t0 - 0.2)
        user = [(self.cal_t0 + dt, dx, dy) for dt, dx, dy in self.raw.since(self.cal_t0, t)]
        cal, why = screen.calibrate(frames, self.cal_t0, self.cal_sent, user)
        self.cal_sent = []
        if cal is None:
            self.record = "aim"
            self.still_since = time.perf_counter()
            m.beep(*BEEP_FAIL)
            self._rec_log(f"calibration failed: {why} ({len(frames)} frames)")
            if why in (screen.WHY_NO_FRAMES, screen.WHY_BLACK):
                self._record_said(f"Calibration failed: {why}. Set the game to Borderless "
                                  f"while recording, then hold still to try again",
                                  "Can't see the game: set it to Borderless")
            else:
                self._record_said(f"Calibration failed: {why}. Hold still to try again",
                                  f"Calibration failed: {why}")
            return
        self.cal = cal
        self._rec_log(f"calibrated: px/count x {cal.px_per_count[0]:.3f} y {cal.px_per_count[1]:.3f}, "
                      f"lag {cal.lag * 1000:.0f} ms, patches used {list(cal.used)}, "
                      f"{len(frames)} frames")
        self.record = "armed"
        self.skip_press = self.held_before
        m.beep(*BEEP_READY)
        how = "left click" if s.hip else "right + left click"
        per_px = 1.0 / cal.px_per_count[1] if cal.px_per_count[1] else 0.0
        self._record_said(f"Calibrated ({per_px:.1f} counts per pixel, the screen is "
                          f"{cal.lag * 1000:.0f} ms behind). Spray now ({how}) without "
                          f"touching the mouse",
                          f"Spray now ({how}), don't touch the mouse")

    def _rec_log(self, text):
        """One line about a screen recording in recording.log (kept small)."""
        try:
            if os.path.exists(RECORD_LOG) and os.path.getsize(RECORD_LOG) > RECORD_LOG_MAX:
                os.replace(RECORD_LOG, RECORD_LOG + ".old")
            with open(RECORD_LOG, "a", encoding="utf-8") as f:
                f.write(datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
        except OSError:
            pass

    def _screen_take(self, t, pressed):
        """The spray's recoil, once the screen has shown all of it."""
        if t < self.rec_end + self.cal.lag + SCREEN_SETTLE_S:
            return None
        if pressed:  # already holding again: not a new spray
            self.skip_press = True
        self.record = "armed"
        t0 = self.rec_t0
        frames = self.cap.since(t0 + self.cal.lag - 0.2)
        user = [(t0 + dt, dx, dy) for dt, dx, dy in self.raw.since(t0, self.rec_end)]
        pos, breaks = screen.track(frames)
        view = screen.camera(frames, self.cal, pos, breaks)
        try:
            cal = self.cal
            n = len(frames)
            seen = sum(v is not None for v in view)
            lost = [sum(q[p] is None for q in pos) for p in range(len(pos[0]) if pos else 0)]
            rejoined = sum(sum(b) for b in breaks)
            span = (frames[-1][0] - frames[0][0]) if n > 1 else 0.0
            ux = sum(dx for _t, dx, _dy in user)
            uy = sum(dy for _t, _dx, dy in user)
            self._rec_log(
                f"take: {n} frames in {span:.2f} s ({n / span if span else 0:.0f} fps), camera known "
                f"{seen}/{n}, patch frames lost {lost}, found again {rejoined}, "
                f"px/count x {cal.px_per_count[0]:.3f} y {cal.px_per_count[1]:.3f}, lag "
                f"{cal.lag * 1000:.0f} ms, patches used {list(cal.used)}, your mouse {ux:.0f},{uy:.0f} "
                f"counts, scope {SCOPES[self.s.scope]}, profile {self.s.active}/{self.s.current_gun()}")
        except Exception as e:  # logging must never stop a recording
            self._rec_log(f"take: could not log ({e!r})")
        if self.rec_correct:
            # What the macro's pull left over, then the whole recoil: the
            # camera's moves minus yours and the macro's.
            left = screen.recoil_samples(frames, self.cal, t0, self.rec_end, user, view)
            self.rec_left.append(screen.furthest(left, self.cal))
            user = user + self.rec_sent
        samples = screen.recoil_samples(frames, self.cal, t0, self.rec_end, user, view)
        self._rec_log(f"recoil: {len(samples)} moves, {sum(a for _m, a, _b in samples):.0f} right, "
                      f"{sum(b for _m, _a, b in samples):.0f} down (counts), sprayed {self.rec_ms:.0f} ms")
        return samples, self.rec_ms, self.rec_mult

    def _finish_recording(self, why=""):
        info = self.rec_info
        n = len(self.rec_takes)
        saved, self.rec_saved = self.rec_saved, ""
        self._stop_recording()
        sprays = f"{n} spray" + ("s" if n > 1 else "")
        text = (f"Recorded {sprays}{why}, {info['ms'] / 1000:.1f} s: {info['down']} px down, "
                f"{abs(info['right'])} px {'right' if info['right'] >= 0 else 'left'}, "
                f"within {info['error_px']:.0f} px")
        if info["cleaned_px"] >= 3 and not self.rec_screen:
            text += f". Overshoots taken out: up to {info['cleaned_px']:.0f} px"
        if n > 1:
            text += f". Your sprays differed by up to {info['spread_px']:.0f} px"
        if self.rec_correct and self.rec_left:
            text += (f" (corrected from the screen: the aim still moved up to "
                     f"{self.rec_left[-1]:.0f} px with the pattern before)")
        elif self.rec_screen:
            text += " (from the screen)"
        stop = info["limit_ms"] / 1000  # the gun recorded for, maybe not the one in use now
        text += f". Stops after {stop:.1f} s, where you stopped"
        if info["mult"] not in (None, 1.0):
            text += f". Your x{info['mult']:.2f} multiplier was taken out"
        if info["too_fast"]:
            text += ". Faster than the pull goes: it falls short"
        if saved:
            text += ". " + saved
        self._record_said(text, f"Recorded {sprays}: within {info['error_px']:.0f} px, "
                                f"stops at {stop:.1f} s")

    def _record_pass(self, t, pressed):
        """While recording is on: each press records how you move the mouse
        until you let go (5 s at most), up to REC_TAKES sprays. After each
        one the pattern is made again from all of them. Nothing is pulled
        meanwhile."""
        s = self.s
        here = (s.active, s.current_gun())
        if self.record in ("aim", "calibrating"):
            self._calibrate_pass(t, pressed)
            return
        if self.record == "settling":
            take = self._screen_take(t, pressed)
            if take is not None:
                self._add_take(take, here)
            return
        if self.record == "armed":
            if self.rec_takes and here != self.rec_for:
                # Another gun or profile: the sprays so far were for the
                # one before (and are saved there).
                self._finish_recording(f" for {self.rec_for[1]}")
                return
            if pressed:
                if not self.rec_takes:
                    self.rec_for, self.rec_step = here, s.step_ms
                self.record = "recording"
                self.rec_t0 = t
                self.rec_sent = []
                self.rec_mult = s.mult(self.ads, self.crouched)
                self.spray_ms = 0.0
                self._record_said("Recording\u2026", "Recording\u2026 let go to finish")
            return
        ms = (t - self.rec_t0) * 1000.0
        if pressed and ms < PATTERN_T_MAX:
            self.spray_ms = ms
            return
        if pressed:  # the longest a pattern goes; this press doesn't pull either
            self.skip_press = True
        self.spray_ms = -1.0
        if self.rec_screen:  # the screen shows the end of it a bit later
            self.record = "settling"
            self.rec_end, self.rec_ms = t, ms
            return
        self.record = "armed"
        samples = [(dt * 1000.0, dx, dy) for dt, dx, dy in self.raw.since(self.rec_t0, t)]
        self._add_take((samples, ms, self.rec_mult), here)

    def _add_take(self, take, here):
        """A spray is done: make the pattern again with it."""
        s = self.s
        smooth = REC_SMOOTH_SCREEN if self.rec_screen else REC_SMOOTH_RISING
        side = REC_SMOOTH_SIDE_SCREEN if self.rec_screen else 0
        if here != self.rec_for:  # switched during the spray: not this gun's
            if self.rec_takes:
                self._finish_recording(f" for {self.rec_for[1]}")
            else:
                self._record_said("You switched guns: spray again",
                                  "Switched guns: spray again")
            return
        if pattern_from_takes([take], self.rec_step, smooth, side) is None:
            if self.rec_screen:
                m.beep(*BEEP_FAIL)
                self._record_said("Too short, or the view didn't move (lost the picture?): "
                                  "spray again at a wall with some detail",
                                  "Too short or the view didn't move: spray again")
                return
            self._record_said("Too short, or the mouse didn't move: spray again",
                              "Too short or no movement: spray again")
            return
        one = pattern_from_takes([take], self.rec_step, smooth, side)[1]
        if self.rec_screen and one["noisy"]:  # the picture wasn't tracked well: keep what we had
            m.beep(*BEEP_FAIL)
            self._record_said(f"Not saved: the aim jumped {one['travel_x']:.0f} px left and right "
                              f"while you sprayed, which the screen tracking got wrong (smoke, "
                              f"flashes, a plain wall?). Spray again at a wall with some detail",
                              "Not saved: tracking was noisy. Spray again at a wall with detail")
            return
        self.rec_takes.append(take)
        vals, self.rec_info = pattern_from_takes(self.rec_takes, self.rec_step, smooth, side)
        s.set_recorded(len(self.rec_takes) == 1, self.rec_info["paths"], **vals)
        self.rec_saved = (f"Saved to {here[0]} / {here[1]}: Vertical {vals['pull_y']:.2f}, "
                          f"Interval {vals['step_ms']:.0f} ms, Stop after {vals['limit_ms'] / 1000:.1f} s")
        n = len(self.rec_takes)
        if self.rec_screen:
            m.beep(*BEEP_SAVED)
        if n >= REC_TAKES:
            self._finish_recording()
            return
        key = key_name(s.keys["record"])
        if self.rec_correct:
            self._record_said(f"Pass {n} of {REC_TAKES} saved: the aim still moved up to "
                              f"{self.rec_left[-1]:.0f} px. Reload and spray again to check the "
                              f"new pattern, or press {key} to finish",
                              f"Pass {n}: aim moved up to {self.rec_left[-1]:.0f} px. "
                              f"Spray again, or Finish")
            return
        if self.rec_screen:
            self._record_said(f"Spray {n} of {REC_TAKES} saved. Reload, aim at a wall and spray "
                              f"again without touching the mouse, or press {key} to finish",
                              f"Spray {n} of {REC_TAKES} saved: spray again, or click Finish")
            return
        self._record_said(f"Spray {n} of {REC_TAKES} saved. Spray again to make it more "
                          f"accurate, or press {key} to finish",
                          f"Spray {n} of {REC_TAKES} saved: spray again, or click Finish")

    def run(self):
        m.raise_thread_priority()
        m.winmm.timeBeginPeriod(1)
        try:
            while not self.stop_event.is_set():
                try:
                    self._loop()
                except Exception as exc:  # never let the macro silently die
                    self.pulling = False
                    self.error = f"Macro error, restarting: {exc}"
                    time.sleep(0.5)
        finally:
            m.winmm.timeEndPeriod(1)
            self._stop_recording()
            self._stop_hud()

    def _loop(self):
        """Main loop.

        While pulling, it moves by how far the pull went since the last
        pass (Spray.moved: the sliders, multipliers, start delay, stop and
        recoil pattern), rounded to whole pixels, and sleeps until the next
        pixel is due. That keeps the average speed exact whatever the step
        interval is, sends each pixel on time, never loses the part of a
        move that is over the per-move cap (it is carried to the next
        move), and never moves after a button is released (the buttons are
        read right before every move). Armed, it watches the buttons every
        millisecond; hotkeys are read every 4 ms, so no tap is missed.
        """
        down = {}
        held = None  # key states while choosing a new key
        acc_x = acc_y = 0.0
        last = None
        pull_ms = 0.0  # how long this pull has lasted, for the pattern
        jitter_ms = 0.0
        next_jitter = 0.0
        blocked = False
        next_keys = 0.0
        while not self.stop_event.is_set():
            t = time.perf_counter()
            if t >= next_keys:
                next_keys = t + KEY_POLL_S
                held = self._poll_keys(down, held)
            # Right + left click pulls; with hip fire on, left click alone.
            # A press that starts with this window in front is a click on
            # the window, not firing.
            s = self.s
            left = m.is_pressed(m.VK_LBUTTON)
            self.ads = left and m.is_pressed(m.VK_RBUTTON)
            trigger = self.ads or (left and s.hip)
            if not trigger:
                self.skip_press = False
            elif not self.held_before:
                self.skip_press = self.skip_press or m.foreground_is_own()
            self.held_before = trigger
            fire = trigger and not self.skip_press
            if self.record is not None:
                self._record_pass(t, fire)
                # Correcting from the screen: the macro pulls while you spray.
                fire = fire and self.rec_correct and self.record == "recording"
            active = s.enabled and self.caps and fire
            self.pulling = active

            if not active:
                acc_x = acc_y = 0.0
                last = None
                pull_ms = 0.0
                if self.record != "recording":
                    self.spray_ms = -1.0
                jitter_ms = 0.0
                time.sleep(ARMED_POLL_S if self.caps or self.record else STANDBY_POLL_S)
                continue

            if last is None:  # just started pulling
                last = t
                next_jitter = self.s.step_ms * random.randint(5, 15)
            dt_ms = min((t - last) * 1000.0, 50.0)  # ignore stalls (sleep, lag)
            last = t

            step = s.step_ms
            spray = s.spray(self.ads, self.crouched)
            pull_ms += dt_ms
            self.spray_ms = pull_ms
            # Exactly how far the pull went since the last pass, even if
            # the start delay ended, the pattern turned or it stopped in
            # between; rounded to whole pixels, the rest carried over.
            mx, my = spray.moved(pull_ms - dt_ms, pull_ms)
            sx, sy, acc_x, acc_y = pull_tick(acc_x, acc_y, mx, my, 1.0, 1.0, spray.cap)

            # Wiggle only while the macro is pulling (not during the start
            # delay, after a stop, or while the curve is at 0%).
            if s.jitter and spray.is_open(pull_ms) and spray.strength(pull_ms) > 0:
                jitter_ms += dt_ms
                if jitter_ms >= next_jitter:
                    jitter_ms = 0.0
                    next_jitter = step * random.randint(5, 15)
                    sx += random.choice((-1, 1))

            if sx or sy:
                try:
                    m.move_rel(sx, sy)
                    if self.record == "recording":
                        self.rec_sent.append((t, sx, sy))
                    if blocked:
                        self.error = ""
                        blocked = False
                except PermissionError as exc:
                    if not blocked:
                        self.error = str(exc)
                        blocked = True
                    time.sleep(0.05)
                    continue
            elif self.error.startswith("Macro error"):
                self.error = ""
            wait = spray.pixel_wait(acc_x, acc_y, pull_ms)
            time.sleep(pull_sleep(wait / 1000.0))

    def _poll_keys(self, down, held):
        """Hotkeys, choosing a new key, auto switch and the arm key.
        Returns the key states kept while choosing a key (or None)."""
        keys = self.s.keys
        capturing = self.s.capturing is not None and self.s.captured is None
        if capturing:
            if held is None:
                held = {}
                for vk in self._capture_keys():
                    held[vk] = m.is_pressed(vk)
            else:
                self._capture(held)
        else:
            held = None
        for action, vk in keys.items():
            now = m.is_pressed(vk)
            # A key seen for the first time (just assigned) doesn't fire
            # until it is pressed again; while choosing a key, none do.
            if now and not down.get(vk, True) and self.s.capturing is None:
                self._hotkey(action)
            down[vk] = now
        if self.record_request:  # the window's Record button
            self.record_request = False
            self._toggle_record()
        self._auto_gun(time.perf_counter())

        s = self.s
        # Weapon keys: while armed, your key for a gun in the game (say 1)
        # picks it here too.
        for gun, vk in list(s.gun_keys.get(s.active, {}).items()):
            now = m.is_pressed(vk)
            if now and not down.get(vk, True) and self.caps and s.capturing is None:
                if gun != s.current_gun() and s.use_gun(gun):
                    s.say(f"Gun: {gun}")
                    self._picked_by_hand()
            down[vk] = now
        # Crouch: held, or (toggle) flipped by each tap while armed.
        vk = s.crouch_key
        now = m.is_pressed(vk)
        if not s.crouch_toggle:
            self.crouched = now
        elif now and not down.get(vk, True) and self.caps and s.capturing is None:
            self.crouched = not self.crouched
        down[vk] = now

        self._auto_switch(time.perf_counter())

        # No on-screen popup for arming: it fired on every Caps Lock
        # press, even while typing in chat. The window shows the state.
        if keys["arm"] in LOCK_KEYS:
            self.caps = m.is_toggled(keys["arm"])
        return held


# ---------------------------------------------------------------- the window
# Light "smart home dashboard" look: soft background, white rounded cards,
# a violet gradient status card, pill toggles and round slider knobs.
# Everything is drawn on one tkinter Canvas so corners can be rounded.

BG = "#eef0f8"
CARD = "#ffffff"
CARD_EDGE = "#e3e6f1"
TEXT = "#1e2240"
MUTED = "#8a90a8"
TRACK = "#e4e6f2"
TRACE = "#b9bdcf"  # your recorded sprays, under the pattern's path
ACCENT = "#6c5ce7"
GRAD_A = "#8e7cff"
GRAD_B = "#5a46d6"
GREEN = "#22c58b"
AMBER = "#ffb547"
RED = "#ff5c6c"
FONT = "Segoe UI"

W = 420          # window width
PAD = 20         # outer margin
R = 18           # card corner radius


def _hex(c):
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def _mix(a, b, t):
    a, b = _hex(a), _hex(b)
    return "#%02x%02x%02x" % tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def round_rect(c, x1, y1, x2, y2, r, **kw):
    r = min(r, (x2 - x1) / 2, (y2 - y1) / 2)
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return c.create_polygon(pts, smooth=True, **kw)


def card(c, x1, y1, x2, y2, tag=None):
    # soft shadow, then the card
    round_rect(c, x1, y1 + 3, x2, y2 + 3, R, fill="#e2e5f2", outline="", tags=tag)
    return round_rect(c, x1, y1, x2, y2, R, fill=CARD, outline=CARD_EDGE, tags=tag)


def gradient_card(c, x1, y1, x2, y2, r, a, b):
    """Rounded card filled with a left-to-right gradient, drawn column by column."""
    round_rect(c, x1, y1 + 4, x2, y2 + 4, r, fill="#d9d4fb", outline="")
    width = x2 - x1
    for i in range(int(width) + 1):
        x = x1 + i
        dx = min(i, width - i)
        off = 0.0
        if dx < r:
            off = r - (r * r - (r - dx) ** 2) ** 0.5
        c.create_line(x, y1 + off, x, y2 - off, fill=_mix(a, b, i / width))


class Toggle:
    """Pill switch drawn on a canvas."""

    def __init__(self, c, x, y, command, on="#ffffff", off="#d6d9e8",
                 knob_on=ACCENT, knob_off="#ffffff", w=46, h=26):
        self.c, self.cmd = c, command
        self.on, self.off, self.knob_on, self.knob_off = on, off, knob_on, knob_off
        self.x, self.y, self.w, self.h = x, y, w, h
        self.tag = f"tg{id(self)}"
        self.value = False
        self.track = round_rect(c, x, y, x + w, y + h, h / 2, fill=off, outline="", tags=self.tag)
        p = 3
        self.knob = c.create_oval(x + p, y + p, x + h - p, y + h - p, fill=knob_off,
                                  outline="", tags=self.tag)
        c.tag_bind(self.tag, "<Button-1>", self._click)
        c.tag_bind(self.tag, "<Enter>", lambda e: c.config(cursor="hand2"))
        c.tag_bind(self.tag, "<Leave>", lambda e: c.config(cursor=""))

    def _click(self, _e):
        self.set(not self.value)
        self.cmd(self.value)

    def set(self, value):
        if value == self.value:
            return
        self.value = value
        p, h = 3, self.h
        kx = self.x + (self.w - h if value else 0)
        self.c.coords(self.knob, kx + p, self.y + p, kx + h - p, self.y + h - p)
        self.c.itemconfig(self.track, fill=self.on if value else self.off)
        self.c.itemconfig(self.knob, fill=self.knob_on if value else self.knob_off)


class Slider:
    """Thin rounded track, violet fill and a round knob, with snapping."""

    def __init__(self, c, x, y, w, lo, hi, res, command, center_fill=False):
        self.c, self.x, self.y, self.w = c, x, y, w
        self.lo, self.hi, self.res, self.cmd = lo, hi, res, command
        self.center_fill = center_fill  # fill from 0 (for the -10..10 slider)
        self.tag = f"sl{id(self)}"
        self.value = lo
        c.create_rectangle(x - 10, y - 14, x + w + 10, y + 14, fill="", outline="", tags=self.tag)
        c.create_line(x, y, x + w, y, fill=TRACK, width=6, capstyle="round", tags=self.tag)
        self.fill = c.create_line(x, y, x, y, fill=ACCENT, width=6, capstyle="round", tags=self.tag)
        self.shadow = c.create_oval(0, 0, 0, 0, fill="#d9dcec", outline="", tags=self.tag)
        self.knob = c.create_oval(0, 0, 0, 0, fill=CARD, outline=ACCENT, width=3, tags=self.tag)
        c.tag_bind(self.tag, "<Button-1>", self._drag)
        c.tag_bind(self.tag, "<B1-Motion>", self._drag)
        c.tag_bind(self.tag, "<Enter>", lambda e: c.config(cursor="hand2"))
        c.tag_bind(self.tag, "<Leave>", lambda e: c.config(cursor=""))
        self._draw()

    def _to_x(self, v):
        return self.x + (v - self.lo) / (self.hi - self.lo) * self.w

    def _draw(self):
        kx = self._to_x(self.value)
        start = self._to_x(0) if self.center_fill else self.x
        self.c.coords(self.fill, start, self.y, kx, self.y)
        k = 9
        self.c.coords(self.shadow, kx - k, self.y - k + 2, kx + k, self.y + k + 2)
        self.c.coords(self.knob, kx - k, self.y - k, kx + k, self.y + k)

    def _drag(self, e):
        t = min(1.0, max(0.0, (e.x - self.x) / self.w))
        v = self.lo + t * (self.hi - self.lo)
        v = round(round(v / self.res) * self.res, 2)
        if v != self.value:
            self.value = v
            self._draw()
            self.cmd(v)

    def contains(self, x, y):
        return self.x - 12 <= x <= self.x + self.w + 12 and abs(y - self.y) <= 22

    def _nudge(self, direction):
        v = round(min(self.hi, max(self.lo, self.value + direction * self.res)), 2)
        if v != self.value:
            self.value = v
            self._draw()
            self.cmd(v)

    def set(self, v):
        self.value = v
        self._draw()


class Hud:
    """Small on-screen note at the top of the screen, shown when a hotkey
    changes something, so you can see the new value without alt-tabbing.

    The window stays mapped and is hidden with alpha 0; it is click-through
    and never takes focus from the game. (It shows over windowed and
    borderless games, not over exclusive fullscreen.)
    """

    def __init__(self, root):
        self.root = root
        self.after_id = None
        t = self.win = tk.Toplevel(root)
        t.overrideredirect(True)
        t.attributes("-topmost", True)
        t.attributes("-alpha", 0.0)
        t.configure(bg=TEXT)
        self.label = tk.Label(t, text="", fg="white", bg=TEXT, font=(FONT, 12, "bold"),
                              padx=18, pady=8)
        self.label.pack()
        t.update_idletasks()
        self.hwnd = None
        try:
            import ctypes
            self.u = ctypes.windll.user32
            self.hwnd = self.u.GetParent(t.winfo_id()) or t.winfo_id()
            GWL_EXSTYLE = -20
            style = self.u.GetWindowLongW(self.hwnd, GWL_EXSTYLE)
            # layered | click-through | tool window (no taskbar) | never activate
            self.u.SetWindowLongW(self.hwnd, GWL_EXSTYLE,
                                  style | 0x80000 | 0x20 | 0x80 | 0x08000000)
        except Exception:
            pass

    def show(self, text):
        t = self.win
        self.label.config(text=text)
        t.update_idletasks()
        w, h = t.winfo_reqwidth(), t.winfo_reqheight()
        x, y = (t.winfo_screenwidth() - w) // 2, 36
        t.geometry(f"{w}x{h}+{x}+{y}")
        t.update_idletasks()
        if self.hwnd:
            # Back on top of the game: HWND_TOPMOST with
            # SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE, so focus never moves.
            self.u.SetWindowPos(self.hwnd, -1, 0, 0, 0, 0, 0x0002 | 0x0001 | 0x0010)
        t.attributes("-alpha", 0.9)
        if self.after_id:
            self.root.after_cancel(self.after_id)
        self.after_id = self.root.after(1400, self.hide)

    def hide(self):
        self.after_id = None
        self.win.attributes("-alpha", 0.0)


# Presets in the pattern graph's right-click menu: (label, points).
PATTERN_HINT = "Drag \u00b7 double-click adds \u00b7 right-click for more"
REC_SOURCE_LABELS = {"mouse": "Record from your hand (you pull against the recoil)",
                     "screen": "Record from the screen (the game's own recoil)",
                     "correct": "Correct the pattern from the screen (the macro pulls)"}
REC_SOURCE_HINTS = {
    "mouse": "Record from your hand: spray and pull against the recoil",
    "screen": "From the screen: aim at a wall, hold still, then spray without touching "
              "the mouse",
    "correct": "Correct: like from the screen, but the macro pulls; what's left over fixes "
               "the pattern",
}

CURVE_PRESETS = (
    ("Flat: 100% the whole spray", ()),
    ("Hard first kick, then settle to 65%", ((0.0, 100.0), (250.0, 100.0), (450.0, 65.0))),
    ("Weak start, building to 120%", ((0.0, 70.0), (300.0, 100.0), (800.0, 120.0))),
    ("Fade out to nothing by 1 s", ((0.0, 100.0), (400.0, 100.0), (1000.0, 0.0))),
)
DRIFT_PRESETS = (
    ("No sideways pattern", ()),
    ("Right, then left", ((0.0, 0.0), (300.0, 1.5), (700.0, -1.0))),
    ("Left, then right", ((0.0, 0.0), (300.0, -1.5), (700.0, 1.0))),
    ("More and more to the right", ((0.0, 0.0), (1000.0, 2.0))),
)


class PatternGraph:
    """The recoil pattern, drawn and edited on the window's canvas.

    Time goes across (as long as the path preview), the value goes up: on
    the Strength tab the pull's strength in % of the sliders, on the
    Sideways tab the sideways pull added to the Horizontal slider. Shaded:
    before the start delay and after the stop (no pull there).

    Drag a point to move it (the first one stays at 0 ms). Double-click
    empty space to add a point, or a point to type its values. Right-click
    a point to remove it, or empty space for presets. Every change goes
    through Settings.set, so undo, auto-save and the macro pick it up.
    """

    TABS = (("curve", "Strength"), ("drift", "Sideways"))
    HIT = 9  # px from a point that still grabs it

    def __init__(self, app, box, tabs_right):
        self.app, self.c, self.s = app, app.c, app.s
        self.box = box
        x1, y1, x2, y2 = box
        self.plot = (x1 + 10, y1 + 20, x2 - 10, y2 - 16)
        self.tab = "curve"
        self.drag = None     # index of the point being dragged
        self.hover = None    # index of the point under the mouse
        self.frozen = None   # the scale, kept still while dragging
        self.spec = self._spec()
        c = self.c
        round_rect(c, x1, y1, x2, y2, 10, fill="#f6f7fb", outline=CARD_EDGE, tags=("pg",))
        self.tab_items = {}
        x, y = tabs_right
        for key, label in reversed(self.TABS):
            t = c.create_text(0, 0, text=label + " •", font=(FONT, 9, "bold"))
            w = c.bbox(t)[2] - c.bbox(t)[0] + 16
            c.delete(t)
            tag = f"pgtab_{key}"
            bg = round_rect(c, x - w, y, x, y + 26, 13, fill=TRACK, outline="", tags=tag)
            txt = c.create_text(x - w / 2, y + 13, text=label, fill=MUTED,
                                font=(FONT, 9, "bold"), tags=tag)
            self.tab_items[key] = (bg, txt, label)
            app._clickable(tag, lambda k=key: self.set_tab(k))
            x -= w + 6
        self.playhead = c.create_line(0, 0, 0, 0, fill=GREEN, width=2, state="hidden")
        for seq, fn in (("<Button-1>", self._press), ("<Double-Button-1>", self._double),
                        ("<Button-3>", self._right), ("<Motion>", self._hover),
                        ("<Leave>", self._leave)):
            c.tag_bind("pg", seq, fn)
        # Dragging redraws the point under the mouse, and Tk stops sending
        # a deleted item's events, so moves and the release are taken from
        # the whole canvas (they do nothing unless a point is being dragged).
        c.bind("<B1-Motion>", self._move, add="+")
        c.bind("<ButtonRelease-1>", self._release, add="+")

    # --- scale
    def _spec(self):
        """(span_ms, lo, hi, snap, default) of the tab shown."""
        if self.frozen:
            return self.frozen
        s = self.s
        span = preview_seconds(s.limit_ms, s.curve, s.drift, s.delay_ms) * 1000.0
        if self.tab == "curve":
            return span, STRENGTH_MIN, STRENGTH_MAX, STRENGTH_STEP, 100.0
        # Sideways: zoomed to fit (+-2, 5 or 10). Drag a point to the edge
        # and let go to zoom out.
        top = max([0.0] + [abs(v) for _, v in s.drift])
        r = next((r for r in (2.0, 5.0) if top < r), DRIFT_MAX)
        return span, -r, r, DRIFT_STEP, 0.0

    def points(self):
        """The shown pattern's points (an empty one shows as one point)."""
        return getattr(self.s, self.tab) or ((0.0, self._spec()[4]),)

    def xy(self, t, v, spec=None):
        span, lo, hi = (spec or self.spec)[:3]
        px1, py1, px2, py2 = self.plot
        x = px1 + _clamp(t, 0.0, span) / span * (px2 - px1)
        y = py2 - (_clamp(v, lo, hi) - lo) / (hi - lo) * (py2 - py1)
        return x, y

    def tv(self, x, y, spec=None):
        """Canvas position to a (ms, value) point, snapped."""
        span, lo, hi, snap = (spec or self.spec)[:4]
        px1, py1, px2, py2 = self.plot
        t = _clamp((x - px1) / (px2 - px1), 0.0, 1.0) * span
        v = lo + _clamp((py2 - y) / (py2 - py1), 0.0, 1.0) * (hi - lo)
        t = min(PATTERN_T_MAX, round(t / PATTERN_T_STEP) * PATTERN_T_STEP)
        return t, round(round(v / snap) * snap, 2)

    def describe(self, point):
        t, v = point
        value = f"{v:g}%" if self.tab == "curve" else _lr(v)
        return f"{t:.0f} ms  ·  {value}"

    # --- drawing
    def draw(self):
        c, s = self.c, self.s
        c.delete("pgd")
        spec = self.spec = self._spec()
        span, lo, hi = spec[:3]
        x1, y1, x2, y2 = self.box
        px1, py1, px2, py2 = self.plot
        tags = ("pg", "pgd")
        # No pull before the start delay or after the stop.
        for a, b in ((0.0, s.delay_ms), (s.limit_ms, span if s.limit_ms else 0.0)):
            if b > a:
                c.create_rectangle(self.xy(a, lo)[0], py1, self.xy(b, lo)[0], py2,
                                   fill="#e7e9f3", outline="", tags=tags)
        ref = 100.0 if self.tab == "curve" else 0.0
        ry = self.xy(0.0, ref)[1]
        c.create_line(px1, ry, px2, ry, fill="#c6cadf", dash=(3, 3), tags=tags)
        small = (FONT, 7)
        if self.tab == "curve":
            c.create_text(px2, ry - 2, text="100%", anchor="se", fill=MUTED, font=small, tags=tags)
        else:
            c.create_text(px2, py1, text=f"R {hi:g}", anchor="ne", fill=MUTED, font=small,
                          tags=tags)
            c.create_text(px2, py2, text=f"L {hi:g}", anchor="se", fill=MUTED, font=small,
                          tags=tags)
        c.create_text(px1, py2 + 2, text="0", anchor="nw", fill=MUTED, font=small, tags=tags)
        c.create_text(px2, py2 + 2, text=f"{span / 1000.0:g} s", anchor="ne", fill=MUTED,
                      font=small, tags=tags)
        # The pattern: level before the first point and after the last.
        pts = self.points()
        line = list(self.xy(0.0, pts[0][1]))
        for t, v in pts:
            line += self.xy(t, v)
        line += self.xy(span, pts[-1][1])
        c.create_line(*line, fill=ACCENT, width=2, tags=tags)
        for i, (t, v) in enumerate(pts):
            x, y = self.xy(t, v)
            big = i in (self.hover, self.drag)
            r = 5.5 if big else 4.0
            c.create_oval(x - r, y - r, x + r, y + r, fill=ACCENT if big else CARD,
                          outline=ACCENT, width=2, tags=tags)
        # Top line: the point under the mouse, or what the tab is.
        i = self.drag if self.drag is not None else self.hover
        if i is not None and i < len(pts):
            note, color = self.describe(pts[i]), TEXT
        elif self.tab == "curve":
            note, color = "Strength, % of the pull", MUTED
        else:
            note, color = "Sideways, added to Horizontal", MUTED
        c.create_text(x1 + 8, y1 + 5, text=note, anchor="nw", fill=color,
                      font=(FONT, 7, "bold"), tags=tags)
        if 0 < s.limit_ms <= s.delay_ms:
            c.create_text((px1 + px2) / 2, (py1 + py2) / 2, fill=RED, font=(FONT, 8),
                          justify="center", tags=tags,
                          text="Stop after ends before\nthe start delay: no pull")
        for key, (bg, txt, label) in self.tab_items.items():
            on = key == self.tab
            dot = " •" if getattr(s, key) and not on else ""
            c.itemconfig(bg, fill=ACCENT if on else TRACK)
            c.itemconfig(txt, text=label + dot, fill="white" if on else MUTED)
        c.tag_raise(self.playhead)

    def set_tab(self, tab):
        self.tab, self.hover, self.drag, self.frozen = tab, None, None, None
        self.draw()

    def set_playhead(self, t_ms):
        """Green line at `t_ms` into the spray (hidden if negative)."""
        c = self.c
        if t_ms < 0:
            if c.itemcget(self.playhead, "state") != "hidden":
                c.itemconfig(self.playhead, state="hidden")
            return
        x = self.xy(t_ms, 0.0)[0]
        c.coords(self.playhead, x, self.plot[1] - 4, x, self.plot[3] + 4)
        c.itemconfig(self.playhead, state="normal")
        c.tag_raise(self.playhead)

    # --- mouse
    def nearest(self, x, y):
        """Index of the point within HIT px of (x, y), or None."""
        best, dist = None, self.HIT
        for i, (t, v) in enumerate(self.points()):
            px, py = self.xy(t, v)
            d = math.hypot(px - x, py - y)
            if d <= dist:
                best, dist = i, d
        return best

    def _press(self, e):
        i = self.nearest(e.x, e.y)
        if i is not None:
            self.drag, self.frozen = i, self.spec
            self.draw()

    def move_point(self, i, t, v):
        """Put point i at (t ms, v), between its neighbours (the first one
        stays at 0 ms). Returns True if it changed."""
        pts = list(self.points())
        if i == 0:
            t = 0.0
        else:
            later = pts[i + 1][0] - PATTERN_T_STEP if i + 1 < len(pts) else PATTERN_T_MAX
            t = _clamp(t, pts[i - 1][0] + PATTERN_T_STEP, later)
        if (t, v) == tuple(pts[i]):
            return False
        pts[i] = (t, v)
        self.s.set(**{self.tab: tuple(pts)})
        return True

    def _move(self, e):
        if self.drag is not None and self.move_point(self.drag, *self.tv(e.x, e.y)):
            self.draw()

    def _release(self, e):
        if self.drag is not None:
            self.drag, self.frozen = None, None
            self.spec = self._spec()
            self.hover = self.nearest(e.x, e.y)
            self.draw()

    def add_point(self, t, v):
        """Add a point (not closer than PATTERN_T_STEP to another one)."""
        pts = list(self.points())
        if len(pts) >= PATTERN_MAX_POINTS or any(abs(t - p[0]) < PATTERN_T_STEP for p in pts):
            return False
        self.s.set(**{self.tab: tuple(sorted(pts + [(t, v)]))})
        return True

    def remove_point(self, i):
        pts = list(getattr(self.s, self.tab))
        if i <= 0 or i >= len(pts):
            return False  # the first point stays
        del pts[i]
        self.hover = None
        self.s.set(**{self.tab: tuple(pts)})
        return True

    def _double(self, e):
        self.drag, self.frozen = None, None
        i = self.nearest(e.x, e.y)
        if i is not None:
            self.app._edit_point(self.tab, i)
        else:
            self.add_point(*self.tv(e.x, e.y))

    def _right(self, e):
        i = self.nearest(e.x, e.y)
        if not (i and self.remove_point(i)):
            self.app._pattern_menu(e, self.tab)

    def _hover(self, e):
        if self.drag is None:
            i = self.nearest(e.x, e.y)
            if i != self.hover:
                self.hover = i
                self.draw()
            self.c.config(cursor="hand2" if i is not None else "crosshair")

    def _leave(self, e):
        # Redrawing swaps the items under the mouse, which Tk reports as
        # leaving; only a real move off the graph counts.
        x1, y1, x2, y2 = self.box
        if x1 <= e.x <= x2 and y1 <= e.y <= y2:
            return
        self.c.config(cursor="")
        if self.drag is None and self.hover is not None:
            self.hover = None
            self.draw()


class App:
    def __init__(self, root):
        self.root = root
        self.s = Settings()
        self.s.load()
        self.worker = MacroWorker(self.s)
        self.seen_version = -1
        self.admin = m.is_admin()
        self.last_state = None
        self.last_change = time.monotonic()
        self.chip_key = None

        root.title("Attack Shark Macro")
        root.configure(bg=BG)
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", self.close)

        H = 1000
        c = self.c = tk.Canvas(root, width=W, height=H, bg=BG, highlightthickness=0, bd=0)
        c.pack()
        x1, x2 = PAD, W - PAD

        # ---- header
        c.create_text(x1, 24, text="Attack Shark", anchor="nw", fill=TEXT, font=(FONT, 17, "bold"))
        c.create_text(x1, 52, text="Recoil control", anchor="nw", fill=MUTED, font=(FONT, 10))
        self.pill_bg = round_rect(c, x2 - 104, 26, x2, 54, 14, fill=TRACK, outline="")
        self.pill_dot = c.create_oval(x2 - 92, 36, x2 - 84, 44, fill=MUTED, outline="")
        self.pill_txt = c.create_text(x2 - 76, 40, text="", anchor="w", fill=TEXT,
                                      font=(FONT, 9, "bold"))
        self.pin_bg = round_rect(c, x2 - 172, 26, x2 - 112, 54, 14, fill=TRACK, outline="",
                                 tags="pin")
        self.pin_txt = c.create_text(x2 - 142, 40, text="On top", fill=MUTED,
                                     font=(FONT, 9, "bold"), tags="pin")
        self._clickable("pin", self._on_pin)
        self.hud_bg = round_rect(c, x2 - 224, 26, x2 - 180, 54, 14, fill=TRACK, outline="",
                                 tags="hudpill")
        self.hud_txt = c.create_text(x2 - 202, 40, text="HUD", fill=MUTED,
                                     font=(FONT, 9, "bold"), tags="hudpill")
        self._clickable("hudpill", self._on_hud)

        # ---- status hero card
        hy1, hy2 = 82, 206
        gradient_card(c, x1, hy1, x2, hy2, R, GRAD_A, GRAD_B)
        self.hero_label = c.create_text(x1 + 22, hy1 + 22, text="STATUS", anchor="nw",
                                        fill="#d8d2ff", font=(FONT, 9, "bold"))
        self.hero_title = c.create_text(x1 + 22, hy1 + 40, text="", anchor="nw", fill="white",
                                        font=(FONT, 24, "bold"))
        self.hero_sub = c.create_text(x1 + 22, hy1 + 84, text="", anchor="nw", fill="#ece9ff",
                                      font=(FONT, 9))
        c.create_text(x2 - 22, hy1 + 22, text="Macro", anchor="ne", fill="#d8d2ff",
                      font=(FONT, 9, "bold"))
        self.enable = Toggle(c, x2 - 22 - 52, hy1 + 44, self._on_enabled,
                             on="#ffffff", off="#7c6af0", knob_on=ACCENT, knob_off="#c9c1ff",
                             w=52, h=28)
        round_rect(c, x2 - 22 - 84, hy2 - 38, x2 - 22, hy2 - 12, 13, fill="#6d5ae0",
                   outline="", tags="gear")
        c.create_text(x2 - 22 - 42, hy2 - 25, text="\u2699  Settings", fill="white",
                      font=(FONT, 9, "bold"), tags="gear")
        self._clickable("gear", self._open_settings)
        self.settings_win = None
        self.keys_shown = None

        # ---- profiles card: a chip per profile, and under it a chip per
        # gun of the profile in use
        py1, py2 = 224, 344
        card(c, x1, py1, x2, py2)
        c.create_text(x1 + 20, py1 + 16, text="Profiles", anchor="nw", fill=TEXT,
                      font=(FONT, 12, "bold"))
        self.hint_profiles = c.create_text(x2 - 20, py1 + 19, text="", anchor="ne",
                                           fill=MUTED, font=(FONT, 8))
        self.chip_area = (x1 + 18, py1 + 44, x2 - 18)
        c.create_text(x1 + 20, py1 + 94, text="GUN", anchor="w", fill=MUTED,
                      font=(FONT, 8, "bold"))
        self.gun_area = (x1 + 56, py1 + 82, x2 - 18)

        # ---- pull settings card
        sy1 = py2 + 16
        sy2 = sy1 + 228
        card(c, x1, sy1, x2, sy2)
        c.create_text(x1 + 20, sy1 + 18, text="Pull settings", anchor="nw", fill=TEXT,
                      font=(FONT, 12, "bold"))
        self.rate = c.create_text(x2 - 20, sy1 + 21, text="", anchor="ne", fill=MUTED,
                                  font=(FONT, 8))
        rows = [
            ("Vertical pull", ("y_down", "y_up"), Y_MIN, Y_MAX, PULL_STEP, self._on_y, False),
            ("Horizontal", ("x_left", "x_right"), X_MIN, X_MAX, PULL_STEP, self._on_x, True),
            ("Step interval", ("slower", "faster"), m.MIN_STEP_MS, m.MAX_STEP_MS, MS_STEP,
             self._on_ms, False),
        ]
        self.sliders, self.values, self.key_chips = [], [], []
        ry = sy1 + 56
        for i, (label, keys, lo, hi, res, cmd, center) in enumerate(rows):
            t = c.create_text(x1 + 20, ry, text=label, anchor="w", fill=TEXT, font=(FONT, 10))
            bx = c.bbox(t)[2] + 8
            kb = c.create_text(bx + 7, ry, text="", anchor="w", fill=MUTED, font=(FONT, 8))
            chip = round_rect(c, bx, ry - 8, bx + 10, ry + 8, 8, fill="#f1f2f8", outline="")
            c.tag_raise(kb, chip)
            self.key_chips.append((kb, chip, keys))
            self.values.append(c.create_text(x2 - 20, ry, text="", anchor="e", fill=ACCENT,
                                             font=(FONT, 11, "bold"), tags=f"val{i}"))
            # Double-click the number to type an exact value.
            c.tag_bind(f"val{i}", "<Double-Button-1>",
                       lambda e, i=i, lab=label, lo=lo, hi=hi, cmd=cmd: self._type_value(i, lab, lo, hi, cmd))
            c.tag_bind(f"val{i}", "<Enter>", lambda e: c.config(cursor="xterm"))
            c.tag_bind(f"val{i}", "<Leave>", lambda e: c.config(cursor=""))
            self.sliders.append(Slider(c, x1 + 28, ry + 28, (x2 - x1) - 56, lo, hi, res, cmd,
                                       center_fill=center))
            ry += 60

        # ---- spray pattern card: the pattern graph, the path it makes, and
        # the start delay and stop (two columns)
        cy1 = sy2 + 16
        cy2 = cy1 + 246
        card(c, x1, cy1, x2, cy2)
        c.create_text(x1 + 20, cy1 + 18, text="Spray pattern", anchor="nw", fill=TEXT,
                      font=(FONT, 12, "bold"))
        gy1, gy2 = cy1 + 52, cy1 + 164
        self.preview_box = (x2 - 20 - 112, gy1, x2 - 20, gy2)
        self.graph = PatternGraph(self, (x1 + 20, gy1, x2 - 20 - 122, gy2), (x2 - 20, cy1 + 14))
        round_rect(c, *self.preview_box, 10, fill="#f6f7fb", outline=CARD_EDGE)
        c.create_text(self.preview_box[0] + 8, gy1 + 5, text="Path", anchor="nw", fill=MUTED,
                      font=(FONT, 7, "bold"))
        self.pattern_hint = c.create_text(x1 + 20, gy2 + 14, anchor="w", fill=MUTED,
                                          font=(FONT, 8), text=PATTERN_HINT, width=x2 - x1 - 124)
        self.hint_until = 0.0
        # Record: spray once countering the recoil by hand; the pattern is
        # made from how you moved the mouse.
        # Right-click: record from your hand or from the screen.
        self.rec_bg = round_rect(c, x2 - 20 - 88, gy2 + 3, x2 - 20, gy2 + 25, 11, fill=CARD,
                                 outline=RED, tags="rec")
        self.rec_txt = c.create_text(x2 - 20 - 44, gy2 + 14, text="", fill=RED,
                                     font=(FONT, 8, "bold"), tags="rec")
        self._clickable("rec", self._on_record)
        c.tag_bind("rec", "<Button-3>", self._record_menu)
        self.rec_shown = "?"  # drawn on the first tick
        self.seen_record = 0
        spray = [
            ("Start delay", DELAY_MIN, DELAY_MAX, DELAY_STEP, self._on_delay),
            ("Stop after", LIMIT_MIN, LIMIT_MAX, LIMIT_STEP, self._on_limit),
        ]
        mid = (x1 + x2) / 2
        cols = ((x1 + 20, mid - 10), (mid + 10, x2 - 20))
        for j, (label, lo, hi, res, cmd) in enumerate(spray):
            i = len(self.values)
            lx, rx = cols[j % 2]
            ry = gy2 + 42
            c.create_text(lx, ry, text=label, anchor="w", fill=TEXT, font=(FONT, 10))
            self.values.append(c.create_text(rx, ry, text="", anchor="e", fill=ACCENT,
                                             font=(FONT, 10, "bold"), tags=f"val{i}"))
            c.tag_bind(f"val{i}", "<Double-Button-1>",
                       lambda e, i=i, lab=label, lo=lo, hi=hi, cmd=cmd: self._type_value(i, lab, lo, hi, cmd))
            c.tag_bind(f"val{i}", "<Enter>", lambda e: c.config(cursor="xterm"))
            c.tag_bind(f"val{i}", "<Leave>", lambda e: c.config(cursor=""))
            self.sliders.append(Slider(c, lx + 8, ry + 24, (rx - lx) - 16, lo, hi, res, cmd))

        # ---- bottom row: jitter + reset
        by1, by2 = cy2 + 16, cy2 + 16 + 74
        mid = (x1 + x2) / 2
        card(c, x1, by1, mid - 6, by2)
        c.create_text(x1 + 18, by1 + 22, text="Jitter", anchor="nw", fill=TEXT,
                      font=(FONT, 11, "bold"))
        self.hint_jitter = c.create_text(x1 + 18, by1 + 44, text="", anchor="nw",
                                         fill=MUTED, font=(FONT, 8))
        self.jitter = Toggle(c, mid - 6 - 18 - 46, by1 + 24, self._on_jitter,
                             on=ACCENT, off="#d6d9e8", knob_on="#ffffff", knob_off="#ffffff")

        card(c, mid + 6, by1, x2, by2, tag="reset")
        c.create_oval(mid + 22, by1 + 19, mid + 58, by1 + 55, fill="#efedff", outline="",
                      tags="reset")
        c.create_text(mid + 40, by1 + 37, text="↺", fill=ACCENT, font=(FONT, 15, "bold"),
                      tags="reset")
        c.create_text(mid + 70, by1 + 22, text="Reset", anchor="nw", fill=TEXT,
                      font=(FONT, 11, "bold"), tags="reset")
        self.hint_reset = c.create_text(mid + 70, by1 + 44, text="", anchor="nw",
                                        fill=MUTED, font=(FONT, 8), tags="reset")
        self._clickable("reset", self._on_reset)

        # ---- footer
        c.create_text(W / 2, by2 + 22, text="Scroll = fine step  \u00b7  double-click a value to type  \u00b7  "
                                            "Ctrl+Z undo",
                      fill=MUTED, font=(FONT, 9))
        self.err = c.create_text(W / 2, by2 + 44, text="", fill=RED, font=(FONT, 9),
                                 width=W - 2 * PAD, justify="center")
        self.err_text = ""

        root.attributes("-topmost", self.s.on_top)
        self.hud = Hud(root)
        root.after(50, root.focus_force)  # the HUD window was created last; give focus back
        self.seen_notice = self.s.notice[0]
        root.bind("<Control-z>", lambda e: self.s.undo())
        root.bind("<Control-Z>", lambda e: self.s.undo())
        for n in range(1, MAX_PROFILES + 1):
            root.bind(f"<Control-Key-{n}>", lambda e, n=n: self._pick(n - 1))
        # Mouse wheel over a slider = one fine step (canvas items can't bind the wheel).
        c.bind("<MouseWheel>", lambda e: self._wheel(e, 1 if e.delta > 0 else -1))
        c.bind("<Button-4>", lambda e: self._wheel(e, 1))
        c.bind("<Button-5>", lambda e: self._wheel(e, -1))
        # System tray: minimize hides the window there (if turned on).
        self.tray = None
        self.hidden = False
        self.closed = False
        self.tray_tip = ""
        root.bind("<Unmap>", self._on_unmap)
        if self.s.tray:
            self._start_tray()
        self.worker.start()
        self._tick()

    def _wheel(self, e, direction):
        for sl in self.sliders:
            if sl.contains(e.x, e.y):
                sl._nudge(direction)

    def _clickable(self, tag, fn):
        c = self.c
        c.tag_bind(tag, "<Button-1>", lambda e: fn())
        c.tag_bind(tag, "<Enter>", lambda e: c.config(cursor="hand2"))
        c.tag_bind(tag, "<Leave>", lambda e: c.config(cursor=""))

    # --- profile and gun chips
    def _chips_key(self):
        s = self.s
        return (tuple(s.names()), s.active, tuple(sorted(s.links.items())),
                tuple(s.gun_names()), s.current_gun(),
                tuple(sorted(s.gun_keys.get(s.active, {}).items())))

    def _draw_chips(self):
        s = self.s
        self.c.delete("chip")
        x0, y, xmax = self.chip_area
        names = s.names()
        self._chip_row("p", [(n, n, n in s.links) for n in names], s.active, x0, y, xmax,
                       28, 9, len(names) < MAX_PROFILES, self._add_profile,
                       self.s.use, self._chip_menu)
        x0, y, xmax = self.gun_area
        keys = s.gun_keys.get(s.active, {})
        guns = s.gun_names()
        # A gun's weapon key is shown after its name ("AK  1").
        self._chip_row("g", [(g, g, False, key_name(keys[g]) if g in keys else "")
                             for g in guns], s.current_gun(), x0, y, xmax, 24, 8,
                       len(guns) < MAX_GUNS, self._add_gun, self.s.use_gun, self._gun_menu)

    def _chip_row(self, row, items, active, x0, y, xmax, h, size, show_add, add, pick, menu):
        """One row of chips: (name, label, green dot, key) per item; the
        labels get shorter until the row fits."""
        c = self.c
        font = (FONT, size, "bold")
        for limit in (16, 14, 12, 10, 9, 8, 7, 6, 5):
            placed = []
            x = x0
            for item in items:
                n, label, dot = item[:3]
                key = item[3] if len(item) > 3 else ""
                label = label if len(label) <= limit else label[:limit - 1] + "\u2026"
                text = f"{label}  {key}" if key else label
                t = c.create_text(0, 0, text=text, font=font, tags="chip")
                w = c.bbox(t)[2] - c.bbox(t)[0] + h - 2 + (10 if dot else 0)
                c.delete(t)
                placed.append((n, text, dot, x, w))
                x += w + 8
            if x + (h + 6 if show_add else 0) <= xmax + 8:
                break
        for i, (n, text, dot, x, w) in enumerate(placed):
            tag = f"chip{row}{i}"
            on = n == active
            round_rect(c, x, y, x + w, y + h, h / 2, fill=ACCENT if on else "#f1f2f8",
                       outline="", tags=("chip", tag))
            tx = x + w / 2
            if dot:  # green dot = switches by itself when its game is in front
                tx += 5
                c.create_oval(x + 11, y + h / 2 - 3, x + 17, y + h / 2 + 3, fill=GREEN,
                              outline="", tags=("chip", tag))
            c.create_text(tx, y + h / 2, text=text, fill="white" if on else TEXT, font=font,
                          tags=("chip", tag))
            self._clickable(tag, lambda n=n: pick(n))
            c.tag_bind(tag, "<Button-3>", lambda e, n=n: menu(e, n))
        if show_add:
            tag = f"chipadd{row}"
            x = placed[-1][3] + placed[-1][4] + 8 if placed else x0
            round_rect(c, x, y, x + h, y + h, h / 2, fill=CARD, outline=ACCENT,
                       tags=("chip", tag))
            c.create_text(x + h / 2, y + h / 2 - 1, text="+", fill=ACCENT,
                          font=(FONT, size + 3, "bold"), tags=("chip", tag))
            self._clickable(tag, add)

    def _add_gun(self):
        name = self._ask("New gun", "Name of the gun (say AK). It starts as a copy of the\n"
                         "gun in use; then set its pull and pattern:")
        if name:
            self.s.add_gun(name)

    def _gun_menu(self, e, gun):
        s = self.s
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="Rename", command=lambda: self._rename_gun(gun))
        menu.add_command(label="Delete", command=lambda: s.delete_gun(gun),
                         state="normal" if len(s.gun_names()) > 1 else "disabled")
        menu.add_separator()
        key = s.gun_keys.get(s.active, {}).get(gun)
        if key is not None:
            menu.add_command(label=f"Weapon key: {key_name(key)}", state="disabled")
        menu.add_command(label="Set weapon key\u2026" if key is None else "Change weapon key\u2026",
                         command=lambda: self._choose_gun_key(gun))
        if key is not None:
            menu.add_command(label="No weapon key", command=lambda: s.set_gun_key(gun, None))
        if s.auto_gun or gun in s.gun_icons.get(s.active, {}):
            menu.add_separator()
            if gun in s.gun_icons.get(s.active, {}):
                menu.add_command(label="Look on screen: learned", state="disabled")
                menu.add_command(label="Forget its look", command=lambda: s.set_gun_icon(gun, None))
            else:
                menu.add_command(label="Look on screen: not learned yet (pick it in game)",
                                 state="disabled")
        menu.tk_popup(e.x_root, e.y_root)
        return menu

    def _rename_gun(self, gun):
        new = self._ask("Rename gun", "New name:", gun)
        if new:
            self.s.rename_gun(gun, new)

    def _choose_gun_key(self, gun):
        """Wait for the key you pick this gun with in the game (say 1)."""
        s = self.s
        s.captured = None
        s.capturing = f"gun:{gun}"
        self.c.itemconfig(self.hint_profiles,
                          text=f"Press your key for {gun} in the game (Esc cancels)")

    # --- recording a pattern
    def _on_record(self):
        self.worker.record_request = True

    def _record_menu(self, e):
        """Right-click on Record: where recordings come from."""
        menu = tk.Menu(self.root, tearoff=0)
        self.rec_source_var = tk.StringVar(value=self.s.rec_source)
        state = "normal" if self.worker.record is None else "disabled"
        for src in REC_SOURCES:
            menu.add_radiobutton(label=REC_SOURCE_LABELS[src], value=src, state=state,
                                 variable=self.rec_source_var,
                                 command=lambda src=src: self._set_rec_source(src))
        menu.tk_popup(e.x_root, e.y_root)

    def _set_rec_source(self, src):
        s = self.s
        if self.worker.record is None:  # not in the middle of a recording
            s.set_rec_source(src)
            self.c.itemconfig(self.pattern_hint, text=REC_SOURCE_HINTS[s.rec_source], fill=TEXT)
            self.hint_until = time.monotonic() + 10.0
        self._refresh_settings()

    def _ask(self, title, prompt, initial=""):
        return simpledialog.askstring(title, prompt, initialvalue=initial, parent=self.root)

    def _show_record(self):
        """The Record button, and its messages in place of the graph hint."""
        c, w = self.c, self.worker
        state = w.record
        if state == "armed" and w.rec_takes:
            state = "finish"
        if (state, self.s.rec_source) != self.rec_shown:
            self.rec_shown = (state, self.s.rec_source)
            idle = {"screen": "\u25cf Rec screen", "correct": "\u25cf Correct"}.get(
                self.s.rec_source, "\u25cf Record")
            text = {"armed": "\u25cf Fire now", "recording": "\u25cf Recording",
                    "settling": "\u25cf Recording", "aim": "\u25cf Hold still",
                    "calibrating": "\u25cf Measuring",
                    "finish": "\u2713 Finish"}.get(state, idle)
            c.itemconfig(self.rec_bg, fill=CARD if state is None else RED)
            c.itemconfig(self.rec_txt, text=text, fill=RED if state is None else "white")
        n, text = w.record_note
        if n != self.seen_record:
            self.seen_record = n
            c.itemconfig(self.pattern_hint, text=text + "  \u00b7  Ctrl+Z undoes"
                         if text.startswith("Recorded") else text, fill=TEXT)
            self.hint_until = time.monotonic() + (12.0 if state is None else 1e9)
        elif state is None and self.hint_until and time.monotonic() > self.hint_until:
            self.hint_until = 0.0
            c.itemconfig(self.pattern_hint, text=PATTERN_HINT, fill=MUTED)

    def _add_profile(self):
        name = self._ask("New profile", "Name (for example the game). It starts as a copy\n"
                         "of the current settings:")
        if name:
            self.s.add(name)

    def _chip_menu(self, e, name):
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="Rename", command=lambda: self._rename(name))
        menu.add_command(label="Delete", command=lambda: self.s.delete(name),
                         state="normal" if len(self.s.profiles) > 1 else "disabled")
        menu.add_separator()
        linked = self.s.links.get(name)
        if linked:
            menu.add_command(label=f"Linked to {linked}", state="disabled")
            menu.add_command(label="Change game\u2026", command=lambda: self._link_dialog(name))
            menu.add_command(label="Unlink game", command=lambda: self.s.unlink(name))
        else:
            menu.add_command(label="Link to a game\u2026", command=lambda: self._link_dialog(name))
        menu.tk_popup(e.x_root, e.y_root)

    def _pattern_menu(self, e, tab):
        """Right-click on the pattern graph: presets for the tab shown."""
        s = self.s
        menu = tk.Menu(self.root, tearoff=0)
        for label, pts in (CURVE_PRESETS if tab == "curve" else DRIFT_PRESETS):
            menu.add_command(label=label, command=lambda p=pts: s.set(**{tab: p}))
        menu.add_separator()
        cur = s.curve if tab == "curve" else s.drift
        menu.add_command(label="Smooth out (less shaking)",
                         state="normal" if len(cur) >= 3 else "disabled",
                         command=lambda: s.set(**{tab: smooth_out(
                             tab, s.curve if tab == "curve" else s.drift)}))
        if tab == "drift":
            on = "normal" if s.drift else "disabled"
            menu.add_command(label="Mirror: swap left and right",
                             command=lambda: s.set(drift=tuple((t, -v) for t, v in s.drift)),
                             state=on)
            # Tune a recording that goes too far (or not far enough) sideways.
            for label, k in (("Sideways 10% weaker", 0.9), ("Sideways 10% stronger", 1.1)):
                menu.add_command(label=label, state=on, command=lambda k=k: s.set(
                    drift=tuple((t, round(v * k, 2)) for t, v in s.drift)))
        menu.tk_popup(e.x_root, e.y_root)
        return menu

    def _edit_point(self, tab, i):
        """Type a pattern point's time and value exactly."""
        g = self.graph
        pts = g.points()
        if i >= len(pts):
            return None
        t0, v0 = pts[i]
        curve = tab == "curve"
        d = tk.Toplevel(self.root)
        d.title("Pattern point")
        d.configure(bg=CARD, padx=16, pady=12)
        d.resizable(False, False)
        d.transient(self.root)
        if self.s.on_top:
            d.attributes("-topmost", True)
        rows = (("Time into the spray (ms)", f"{t0:g}"),
                ("Strength (% of the pull)" if curve else
                 "Sideways (px per step, minus = left)", f"{v0:g}"))
        entries = []
        for r, (label, value) in enumerate(rows):
            tk.Label(d, text=label, bg=CARD, fg=TEXT, font=(FONT, 10)).grid(
                row=r, column=0, sticky="w", pady=3)
            var = tk.StringVar(value=value)
            entry = tk.Entry(d, textvariable=var, width=8, font=(FONT, 10), justify="right")
            entry.grid(row=r, column=1, padx=(12, 0), pady=3)
            entries.append((var, entry))
        if i == 0:
            entries[0][1].config(state="disabled")  # the first point is the start
        lo, hi = (STRENGTH_MIN, STRENGTH_MAX) if curve else (DRIFT_MIN, DRIFT_MAX)
        tk.Label(d, text=f"{lo:g} to {hi:g}" + (" (100 = as the sliders are set)" if curve
                                                 else " (0 = only the Horizontal slider)"),
                 bg=CARD, fg=MUTED, font=(FONT, 8)).grid(row=2, column=0, columnspan=2,
                                                          sticky="w")

        def ok(_e=None):
            try:
                t = float(entries[0][0].get()) if i else 0.0
                v = float(entries[1][0].get())
                if not (math.isfinite(t) and math.isfinite(v)):
                    raise ValueError
            except ValueError:
                entries[1][1].focus_set()
                return
            g.move_point(i, round(t / PATTERN_T_STEP) * PATTERN_T_STEP,
                         round(_clamp(v, lo, hi), 2))
            d.destroy()

        def remove():
            g.remove_point(i)
            d.destroy()

        row = tk.Frame(d, bg=CARD)
        row.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        tk.Button(row, text="Cancel", command=d.destroy, width=8).pack(side="right")
        tk.Button(row, text="OK", command=ok, width=8).pack(side="right", padx=6)
        if i > 0:
            tk.Button(row, text="Remove", command=remove, width=8).pack(side="left")
        d.bind("<Return>", ok)
        d.bind("<Escape>", lambda e: d.destroy())
        entries[1][1].focus_set()
        entries[1][1].select_range(0, "end")
        return d

    def _link_dialog(self, name):
        """Pick the game this profile switches to on its own."""
        own = os.path.basename(sys.executable).lower()
        exes = [e for e in m.open_window_exes()
                if e != own and e not in ("explorer.exe", "python.exe", "pythonw.exe")]
        d = tk.Toplevel(self.root)
        d.title(f"Link {name} to a game")
        d.configure(bg=CARD, padx=16, pady=12)
        d.resizable(False, False)
        d.transient(self.root)
        if self.s.on_top:
            d.attributes("-topmost", True)
        tk.Label(d, text=f"When this game is in front, switch to \u201c{name}\u201d.\n"
                         "Start the game first, then pick it below, or type its .exe name.",
                 bg=CARD, fg=TEXT, font=(FONT, 9), justify="left").pack(anchor="w")
        lb = tk.Listbox(d, height=min(10, max(4, len(exes))), width=40, font=(FONT, 10),
                        activestyle="none", exportselection=False)
        for e in exes:
            lb.insert("end", e)
        lb.pack(fill="x", pady=8)
        var = tk.StringVar(value=self.s.links.get(name, ""))
        entry = tk.Entry(d, textvariable=var, font=(FONT, 10))
        entry.pack(fill="x")
        lb.bind("<<ListboxSelect>>",
                lambda e: lb.curselection() and var.set(lb.get(lb.curselection()[0])))

        def ok(_e=None):
            if self.s.link(name, var.get()):
                d.destroy()
            else:
                entry.focus_set()

        row = tk.Frame(d, bg=CARD)
        row.pack(fill="x", pady=(10, 0))
        tk.Button(row, text="Cancel", command=d.destroy, width=9).pack(side="right")
        tk.Button(row, text="Link", command=ok, width=9).pack(side="right", padx=6)
        lb.bind("<Double-Button-1>", ok)
        d.bind("<Return>", ok)
        d.bind("<Escape>", lambda e: d.destroy())
        entry.focus_set()
        return d

    def _rename(self, name):
        new = self._ask("Rename profile", "New name:", name)
        if new:
            self.s.rename(name, new)

    def _on_pin(self):
        self.s.on_top = not self.s.on_top
        self.root.attributes("-topmost", self.s.on_top)
        self.s.bump()

    def _on_hud(self):
        self.s.hud = not self.s.hud
        self.s.bump()
        if self.s.hud:
            self.hud.show("On-screen display on")

    def _pick(self, index):
        names = self.s.names()
        if index < len(names):
            self.s.use(names[index])

    def _type_value(self, i, label, lo, hi, cmd):
        cur = self._slider_values()[i]
        v = simpledialog.askfloat(label, f"{label} ({lo:g} to {hi:g}):", initialvalue=cur,
                                  minvalue=lo, maxvalue=hi, parent=self.root)
        if v is not None:
            cmd(v)

    # --- UI -> settings
    def _on_enabled(self, v):
        self.s.enabled = v
        self.s.bump()

    def _on_y(self, v):
        self.s.set(pull_y=v)

    def _on_x(self, v):
        self.s.set(pull_x=v)

    def _on_ms(self, v):
        self.s.set(step_ms=v)

    def _slider_values(self):
        s = self.s
        return (s.pull_y, s.pull_x, s.step_ms, s.delay_ms, s.limit_ms)

    def _on_delay(self, v):
        self.s.set(delay_ms=v)

    def _on_limit(self, v):
        self.s.set(limit_ms=v)

    def _on_jitter(self, v):
        self.s.set(jitter=v)

    def _on_reset(self):
        self.s.reset()

    # --- live preview
    def _draw_preview(self):
        """Draw the path of a pull with the current values (1 s, or longer to
        show the whole pattern), scaled to fit the box without stretching
        it. Dots mark every 100 ms, so spacing shows the speed."""
        c, s = self.c, self.s
        c.delete("preview")
        bx1, by1, bx2, by2 = self.preview_box
        secs = preview_seconds(s.limit_ms, s.curve, s.drift, s.delay_ms)
        pts = self.preview_pts = pull_path(
            s.pull_x, s.pull_y, s.step_ms, seconds=secs, mult=s.mult(), delay_ms=s.delay_ms,
            limit_ms=s.limit_ms, curve=s.curve, drift=s.drift)
        self.preview_at = None
        # Your recorded sprays (gray), at the multiplier in use like the pull.
        k = s.mult()
        mine = [[(x * k, y * k) for x, y in p] for p in s.recorded_paths() if len(p) > 1]
        xs = [p[0] for p in pts] + [q[0] for p in mine for q in p]
        ys = [p[1] for p in pts] + [q[1] for p in mine for q in p]
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        c.create_text(bx2 - 7, by2 - 5, text=f"{secs:g} s", anchor="se", fill=MUTED,
                      font=(FONT, 7), tags="preview")
        if w == 0 and h == 0:
            cx, cy = (bx1 + bx2) / 2, (by1 + by2) / 2
            c.create_oval(cx - 4, cy - 4, cx + 4, cy + 4, fill=MUTED, outline="", tags="preview")
            c.create_text(cx, cy + 16, text="no movement", fill=MUTED, font=(FONT, 7),
                          tags="preview")
            return
        pad, top = 12, 18
        scale = min((bx2 - bx1 - 2 * pad) / max(w, 1), (by2 - by1 - top - pad) / max(h, 1))
        ox = (bx1 + bx2) / 2 - (min(xs) + w / 2) * scale
        oy = (by1 + top + by2 - pad) / 2 - (min(ys) + h / 2) * scale

        def at(p):
            return ox + p[0] * scale, oy + p[1] * scale

        self.preview_at = at
        for path in mine:
            c.create_line(*[v for q in path for v in at(q)], fill=TRACE, width=1,
                          tags="preview")
        if mine:
            c.create_text(bx1 + 7, by1 + 19, text="gray: you", anchor="nw", fill=MUTED,
                          font=(FONT, 7), tags="preview")
        line = []
        for p in pts[::10]:
            line.extend(at(p))
        line.extend(at(pts[-1]))
        c.create_line(*line, fill=ACCENT, width=2, capstyle="round", tags="preview")
        every = 100 if secs <= 2 else 500
        for p in pts[every:-1:every]:
            x, y = at(p)
            c.create_oval(x - 2, y - 2, x + 2, y + 2, fill=ACCENT, outline="", tags="preview")
        x, y = at(pts[0])
        c.create_oval(x - 4, y - 4, x + 4, y + 4, fill=CARD, outline=ACCENT, width=2,
                      tags="preview")
        x, y = at(pts[-1])
        c.create_oval(x - 4, y - 4, x + 4, y + 4, fill=ACCENT, outline="", tags="preview")
        dist = (pts[-1][0] ** 2 + pts[-1][1] ** 2) ** 0.5
        c.create_text(bx2 - 7, by1 + 5, text=f"{dist:.0f} px", anchor="ne", fill=MUTED,
                      font=(FONT, 7), tags="preview")
        c.tag_raise("pathdot")

    def _draw_rate(self):
        """Speed at full strength next to "Pull settings", in red if the
        pattern ever asks for more than the safety cap can keep up with."""
        s = self.s
        per_s = 1000.0 / s.step_ms * s.mult()
        peak = s.spray().peak()
        if peak > SAFE_SPEED:
            text, color = f"Peaks at {peak:.0f} px/s: over ~{SAFE_SPEED:.0f} falls short", RED
        else:
            side = _lr_rate(s.pull_x * per_s).replace("no sideways movement", "no sideways")
            if any(v for _, v in s.drift):
                side = "sideways pattern" if side == "no sideways" else side + " + pattern"
            text, color = f"About {s.pull_y * per_s:.0f} px/s down \u00b7 {side}", MUTED
        self.c.itemconfig(self.rate, text=text, fill=color)

    def _show_playhead(self):
        """While pulling, mark how far into the spray it is, on the graph
        and on the path."""
        w, c = self.worker, self.c
        t = w.spray_ms if w.pulling else -1.0
        self.graph.set_playhead(t)
        pts, at = getattr(self, "preview_pts", None), getattr(self, "preview_at", None)
        if t < 0 or not pts or at is None:
            c.itemconfig("pathdot", state="hidden")
            return
        x, y = at(pts[min(len(pts) - 1, int(t))])
        if not c.find_withtag("pathdot"):
            c.create_oval(0, 0, 0, 0, fill=GREEN, outline=CARD, width=2, tags="pathdot")
        c.coords("pathdot", x - 5, y - 5, x + 5, y + 5)
        c.itemconfig("pathdot", state="normal")
        c.tag_raise("pathdot")

    # --- hotkeys shown in the window
    def _draw_key_hints(self):
        c, k = self.c, self.s.keys
        name = {a: key_name(vk) for a, vk in k.items()}
        c.itemconfig(self.hint_profiles,
                     text=f"{name['next_profile']} profile  \u00b7  {name['next_gun']} gun"
                          "  \u00b7  right-click to edit")
        c.itemconfig(self.hint_jitter, text=f"Wiggle  \u00b7  {name['jitter']}")
        c.itemconfig(self.hint_reset, text=f"Defaults  \u00b7  {name['reset']}")
        for kb, chip, (a, b) in self.key_chips:
            c.itemconfig(kb, text=f"{name[a]} / {name[b]}")
            x1, y1, x2, y2 = c.bbox(kb)
            r = 8
            pts = [x1 - 7 + r, y1 - 2, x2 + 7 - r, y1 - 2, x2 + 7, y1 - 2, x2 + 7, y1 - 2 + r,
                   x2 + 7, y2 + 2 - r, x2 + 7, y2 + 2, x2 + 7 - r, y2 + 2, x1 - 7 + r, y2 + 2,
                   x1 - 7, y2 + 2, x1 - 7, y2 + 2 - r, x1 - 7, y1 - 2 + r, x1 - 7, y1 - 2]
            c.coords(chip, *pts)

    # --- settings window: hotkeys on the left; aim, crouch, hip fire and
    # window options on the right
    def _open_settings(self):
        if self.settings_win is not None and self.settings_win.winfo_exists():
            self.settings_win.lift()
            self.settings_win.focus_force()
            return
        s = self.s
        d = self.settings_win = tk.Toplevel(self.root)
        d.title("Settings")
        d.configure(bg=CARD, padx=18, pady=14)
        d.resizable(False, False)
        d.transient(self.root)
        if s.on_top:
            d.attributes("-topmost", True)
        d.protocol("WM_DELETE_WINDOW", self._close_settings)
        d.bind("<Escape>", lambda e: s.capturing is None and self._close_settings())
        left = tk.Frame(d, bg=CARD)
        left.grid(row=0, column=0, sticky="n")
        right = tk.Frame(d, bg=CARD)
        right.grid(row=0, column=1, sticky="n", padx=(32, 0))

        def title(f, row, text, pad=0):
            tk.Label(f, text=text, bg=CARD, fg=TEXT, font=(FONT, 12, "bold")).grid(
                row=row, column=0, columnspan=2, sticky="w", pady=(pad, 0))

        def note(f, row, text):
            tk.Label(f, text=text, bg=CARD, fg=MUTED, font=(FONT, 8), justify="left").grid(
                row=row, column=0, columnspan=2, sticky="w", pady=(0, 6))

        def label(f, row, text):
            tk.Label(f, text=text, bg=CARD, fg=TEXT, font=(FONT, 10)).grid(
                row=row, column=0, sticky="w", pady=2)

        title(left, 0, "Hotkeys")
        note(left, 1, "Click a key, then press the new one (Esc cancels).\n"
                      "Mouse buttons 3, 4 and 5 work too. Picking a key that is\n"
                      "already used swaps the two.")
        self.key_buttons = {}
        for i, (action, text, _vk) in enumerate(ACTIONS):
            label(left, i + 2, text)
            b = tk.Button(left, width=16, font=(FONT, 9, "bold"), relief="groove",
                          command=lambda a=action: self._choose_key(a))
            b.grid(row=i + 2, column=1, sticky="e", padx=(16, 0), pady=2)
            self.key_buttons[action] = b
        self.settings_row = len(ACTIONS) + 2
        tk.Button(left, text="Reset hotkeys", command=s.reset_keys).grid(
            row=self.settings_row, column=0, sticky="w", pady=(10, 0))

        row = self.settings_row + 1
        title(left, row, "Recording", 14)
        note(left, row + 1, "Where Record gets the pattern from (also on a right-click\n"
                            "on Record). From the screen: aim at a wall, hold still while\n"
                            "the macro moves your aim a bit to measure, then spray\n"
                            "without touching the mouse. Records the main screen.\n"
                            "Correct: the same, but armed, with the macro pulling: what\n"
                            "the pull didn't hold is measured and the pattern fixed.")
        self.rec_source_box = tk.StringVar(value=s.rec_source)
        for i, src in enumerate(REC_SOURCES):
            tk.Radiobutton(left, text=REC_SOURCE_LABELS[src], value=src,
                           variable=self.rec_source_box, bg=CARD, activebackground=CARD,
                           font=(FONT, 9),
                           command=lambda src=src: self._set_rec_source(src)).grid(
                row=row + 2 + i, column=0, columnspan=2, sticky="w")

        row += 2 + len(REC_SOURCES)
        title(left, row, "Patterns file", 14)
        note(left, row + 1, "Back up every profile's guns to a file, or bring them back\n"
                            "(or someone else's): a gun with the same name is replaced.")
        buttons = tk.Frame(left, bg=CARD)
        buttons.grid(row=row + 2, column=0, columnspan=2, sticky="w")
        tk.Button(buttons, text="Back up to a file\u2026", command=self._export_patterns).pack(
            side="left")
        tk.Button(buttons, text="Import from a file\u2026", command=self._import_patterns).pack(
            side="left", padx=(8, 0))
        self.file_note = tk.Label(left, text="", bg=CARD, fg=MUTED, font=(FONT, 8),
                                  justify="left", wraplength=320)
        self.file_note.grid(row=row + 3, column=0, columnspan=2, sticky="w", pady=(4, 0))


        self.mult_boxes = []

        def mult_row(f, row, text, get, put):
            label(f, row, text)
            var = tk.StringVar(value=f"{get():.2f}")
            box = tk.Spinbox(f, from_=MULT_MIN, to=MULT_MAX, increment=MULT_STEP, width=8,
                             textvariable=var, font=(FONT, 10), justify="right",
                             format="%.2f")
            box.grid(row=row, column=1, sticky="e", padx=(16, 0), pady=2)
            apply = lambda e=None, var=var, get=get, put=put: self._apply_mult(var, get, put)
            box.config(command=apply)
            box.bind("<Return>", apply)
            box.bind("<FocusOut>", apply)
            self.mult_boxes.append((var, get, put))

        title(right, 0, "Aim")
        note(right, 1, "These scale the pull of every profile. Changed your in-game\n"
                       "sensitivity to half? Set the multiplier to 2. Scopes: the pull\n"
                       "for each zoom, switched with the scope hotkey.")
        row = 2
        mult_row(right, row, "Sensitivity multiplier", lambda: s.sens, s.set_sens)
        for i, name in enumerate(SCOPES):
            row += 1
            mult_row(right, row, f"Scope {name}", lambda i=i: s.scope_mult[i],
                     lambda v, i=i: s.set_scope_mult(i, v))

        row += 1
        title(right, row, "Crouch and hip fire", 14)
        note(right, row + 1, "Crouched, the pull is x the crouch multiplier (1.00 = same).\n"
                             "Hip fire: left click alone pulls too, x its own multiplier\n"
                             "instead of the scope's. Clicks in this app never pull.")
        row += 2
        label(right, row, "Crouch key")
        self.crouch_button = tk.Button(right, width=12, font=(FONT, 9, "bold"),
                                       relief="groove", command=lambda: self._choose_key("crouch"))
        self.crouch_button.grid(row=row, column=1, sticky="e", padx=(16, 0), pady=2)
        row += 1
        self.crouch_toggle_var = tk.BooleanVar(value=s.crouch_toggle)
        tk.Checkbutton(right, text="Tap to crouch (the key toggles it)",
                       variable=self.crouch_toggle_var, bg=CARD, activebackground=CARD,
                       font=(FONT, 9),
                       command=lambda: s.set_crouch(toggle=self.crouch_toggle_var.get())).grid(
            row=row, column=0, columnspan=2, sticky="w")
        row += 1
        mult_row(right, row, "Crouch multiplier", lambda: s.crouch_mult,
                 lambda v: s.set_crouch(mult=v))
        row += 1
        self.hip_var = tk.BooleanVar(value=s.hip)
        tk.Checkbutton(right, text="Hip fire: pull on left click alone", variable=self.hip_var,
                       bg=CARD, activebackground=CARD, font=(FONT, 9),
                       command=lambda: s.set_hip(on=self.hip_var.get())).grid(
            row=row, column=0, columnspan=2, sticky="w")
        row += 1
        mult_row(right, row, "Hip fire multiplier", lambda: s.hip_mult,
                 lambda v: s.set_hip(mult=v))

        row += 1
        title(right, row, "Weapon on screen", 14)
        note(right, row + 1, "While armed, the macro checks the weapon in the bottom right\n"
                            "corner 4 times a second and picks that gun. Teach it once:\n"
                            "in the game, holding the weapon, pick its gun with F2 or the\n"
                            "gun's key. Each gun's menu can forget what it learned.")
        self.auto_gun_var = tk.BooleanVar(value=s.auto_gun)
        tk.Checkbutton(right, text="Switch guns by the weapon on screen", variable=self.auto_gun_var,
                       bg=CARD, activebackground=CARD, font=(FONT, 9),
                       command=lambda: s.set_auto_gun(self.auto_gun_var.get())).grid(
            row=row + 2, column=0, columnspan=2, sticky="w")
        row += 3
        title(right, row, "Window", 14)
        self.tray_var = tk.BooleanVar(value=s.tray)
        tk.Checkbutton(right, text="Minimize to the system tray (click the tray icon to bring it back)",
                       variable=self.tray_var, command=self._on_tray_option, bg=CARD,
                       activebackground=CARD, font=(FONT, 9), wraplength=300,
                       justify="left").grid(row=row + 1, column=0, columnspan=2, sticky="w")
        self._refresh_settings()

    def _export_patterns(self, path=None):
        path = path or filedialog.asksaveasfilename(
            parent=self.settings_win, title="Back up patterns", defaultextension=".json",
            initialfile="attack shark patterns.json", filetypes=[("Patterns", "*.json")])
        if not path:
            return
        data = self.s.export_patterns()
        guns = sum(len(p["guns"]) for p in data["profiles"].values())
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
        except OSError as exc:
            self.file_note.config(text=f"Couldn't save: {exc}", fg=RED)
            return
        self.file_note.config(text=f"Saved {guns} guns to {os.path.basename(path)}", fg=MUTED)

    def _import_patterns(self, path=None):
        path = path or filedialog.askopenfilename(
            parent=self.settings_win, title="Import patterns",
            filetypes=[("Patterns", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and "attack_shark_patterns" not in data and "profiles" in data:
                # a settings.json works too: its profiles hold their guns
                data = {"profiles": {p: {"guns": v.get("guns") or {FIRST_GUN: v}}
                                     for p, v in data["profiles"].items() if isinstance(v, dict)}}
            # Keep the settings as they were, in case this isn't what you wanted.
            self.s.save()
            if os.path.exists(SETTINGS_PATH):
                shutil.copyfile(SETTINGS_PATH, SETTINGS_PATH + ".before-import")
            added, replaced, left = self.s.import_patterns(data)
        except (OSError, ValueError, AttributeError) as exc:
            self.file_note.config(text=f"Couldn't import: {exc}", fg=RED)
            return
        text = f"Imported: {added} new, {replaced} replaced"
        if left:
            text += f", {left} left out (too many guns or profiles)"
        self.file_note.config(text=text + ". The settings from before are in "
                                          "settings.json.before-import", fg=MUTED)

    def _apply_mult(self, var, get, put):
        """A multiplier typed or stepped in Settings: keep it in range, or
        put the old value back if it isn't a number."""
        try:
            put(float(var.get()))
        except ValueError:
            pass
        var.set(f"{get():.2f}")

    # --- system tray
    def _start_tray(self):
        icon = os.path.join(getattr(sys, "_MEIPASS", APP_DIR), "icon.ico")
        self.tray = tray_mod.TrayIcon(icon if os.path.exists(icon) else None,
                                      "Attack Shark Macro", self._tray_menu)
        self.tray_tip = ""
        self.tray.start()

    def _stop_tray(self):
        if self.tray is not None:
            self.tray.stop()
            self.tray = None
        if self.hidden:
            self._show()

    def _tray_ok(self):
        return self.tray is not None and self.tray.ok

    def _tray_menu(self):
        """Right-click menu. Runs on the tray thread: plain attributes only."""
        return [("show", "Hide window" if not self.hidden else "Show window", False),
                ("enable", "Macro on", self.s.enabled),
                None,
                ("quit", "Quit", False)]

    def _on_tray_option(self):
        self.s.tray = bool(self.tray_var.get())
        self.s.bump()
        if self.s.tray and self.tray is None:
            self._start_tray()
        elif not self.s.tray:
            self._stop_tray()

    def _on_unmap(self, e):
        if e.widget is self.root and self.s.tray and self._tray_ok() \
                and self.root.state() == "iconic":
            self.root.after(0, self._hide)

    def _hide(self):
        self.hidden = True
        self.root.withdraw()

    def _show(self):
        self.hidden = False
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.attributes("-topmost", self.s.on_top)
        self.root.focus_force()

    def _tray_events(self):
        while self.tray is not None:
            try:
                event = self.tray.events.get_nowait()
            except Exception:  # queue.Empty
                return
            if event in ("toggle", "show"):
                if self.hidden or self.root.state() == "iconic":
                    self._show()
                else:
                    self._hide()
            elif event == "enable":
                self.s.enabled = not self.s.enabled
                self.s.bump()
            elif event == "quit":
                self.close()
                return

    def _choose_key(self, action):
        s = self.s
        s.captured = None
        s.capturing = None if s.capturing == action else action
        self._refresh_settings()

    def _close_settings(self):
        for var, get, put in getattr(self, "mult_boxes", ()):
            self._apply_mult(var, get, put)  # a value typed without Enter
        self.mult_boxes = []
        self.s.capturing = None
        self.s.captured = None
        if self.settings_win is not None:
            self.settings_win.destroy()
        self.settings_win = None

    def _refresh_settings(self):
        if self.settings_win is None or not self.settings_win.winfo_exists():
            return
        for action, b in self.key_buttons.items():
            if self.s.capturing == action:
                b.config(text="Press a key\u2026", fg=ACCENT)
            else:
                b.config(text=key_name(self.s.keys[action]), fg=TEXT)
        if self.s.capturing == "crouch":
            self.crouch_button.config(text="Press a key\u2026", fg=ACCENT)
        else:
            self.crouch_button.config(text=key_name(self.s.crouch_key), fg=TEXT)
        self.rec_source_box.set(self.s.rec_source)

    # --- settings -> UI (also picks up hotkey changes)
    def _tick(self):
        s, c, w = self.s, self.c, self.worker
        if s.version != self.seen_version:
            self.seen_version = s.version
            for sl, v in zip(self.sliders, self._slider_values()):
                sl.set(v)
            c.itemconfig(self.values[0], text=f"{s.pull_y:.2f}")
            c.itemconfig(self.values[1], text=_lr(s.pull_x))
            c.itemconfig(self.values[2], text=f"{s.step_ms:.0f} ms")
            c.itemconfig(self.values[3], text=f"{s.delay_ms:.0f} ms" if s.delay_ms else "none")
            c.itemconfig(self.values[4], text=f"{s.limit_ms:.0f} ms" if s.limit_ms else "off")
            self._draw_rate()
            self.graph.draw()
            self._draw_preview()
            self.jitter.set(s.jitter)
            self.enable.set(s.enabled)
            key = self._chips_key()
            if key != self.chip_key:
                self.chip_key = key
                self._draw_chips()
            c.itemconfig(self.hero_label, text=f"STATUS  \u00b7  {s.active.upper()}  \u00b7  "
                                               f"{s.current_gun().upper()}  \u00b7  "
                                               f"SCOPE {SCOPES[s.scope]}")
            c.itemconfig(self.pin_bg, fill=ACCENT if s.on_top else TRACK)
            c.itemconfig(self.pin_txt, fill="white" if s.on_top else MUTED)
            c.itemconfig(self.hud_bg, fill=ACCENT if s.hud else TRACK)
            c.itemconfig(self.hud_txt, fill="white" if s.hud else MUTED)
            if s.keys != self.keys_shown:
                self.keys_shown = dict(s.keys)
                self._draw_key_hints()
                self._refresh_settings()
            self.last_change = time.monotonic()

        self._show_playhead()
        self._show_record()

        # Save (and take an undo checkpoint) shortly after the last change,
        # not on every slider pixel.
        if s.dirty and time.monotonic() - self.last_change > 0.8:
            s.checkpoint()
            s.save()

        if s.captured is not None:
            vk, action = s.captured, s.capturing
            s.captured = s.capturing = None
            if vk != VK_ESCAPE and action:
                if action.startswith("gun:"):
                    s.set_gun_key(action[4:], vk)
                elif action == "crouch":
                    s.set_crouch_key(vk)
                else:
                    s.set_key(action, vk)
            self._refresh_settings()
            self._draw_key_hints()

        n, text = s.notice
        if n != self.seen_notice:
            self.seen_notice = n
            if s.hud:
                self.hud.show(text)

        how = "left click (hip fire on)" if s.hip else "right + left click"
        crouch = "  \u00b7  crouched" if w.crouched and s.crouch_mult != 1.0 else ""
        if w.record in ("recording", "settling"):
            state = ("Recording", "REC", RED, "Don't touch the mouse, let go to finish"
                     if w.rec_screen else "Pull against the recoil, let go to finish")
        elif w.record == "aim":
            state = ("Record", "REC", RED, "Aim at a wall" + ("" if s.hip else ", hold right click")
                     + " and hold still")
        elif w.record == "calibrating":
            state = ("Record", "REC", RED, "Measuring: hold still")
        elif w.record and w.rec_takes:
            state = ("Record", "REC", RED, f"Spray again ({len(w.rec_takes) + 1} of {REC_TAKES}),"
                                           f" or click Finish")
        elif w.record:
            state = ("Record", "REC", RED, f"Spray ({how}) to record, 1 of {REC_TAKES}")
        elif not s.enabled:
            state = ("Off", "OFF", MUTED, "Macro is switched off")
        elif w.pulling:
            aim = "Aiming" if w.ads else "Hip fire"
            state = ("Pulling", "PULLING", GREEN, aim + crouch)
        elif w.caps:
            state = ("Armed", "ARMED", AMBER, f"Hold {how} to pull" + crouch)
        else:
            arm = s.keys["arm"]
            how = "Turn {} on to arm" if arm in LOCK_KEYS else "Press {} to arm"
            state = ("Standby", "STANDBY", MUTED, how.format(key_name(arm)))
        admin = "Admin: yes" if self.admin else "Admin: NO, may not work in games"
        key = state + (admin,)
        if key != self.last_state:
            self.last_state = key
            title, pill, dot, sub = state
            c.itemconfig(self.hero_title, text=title)
            c.itemconfig(self.hero_sub, text=f"{sub}\n{admin}")
            c.itemconfig(self.pill_txt, text=pill)
            c.itemconfig(self.pill_dot, fill=dot)

        if self._tray_ok():
            tip = f"Attack Shark Macro: {state[0]} ({s.active})"
            if tip != self.tray_tip:
                self.tray_tip = tip
                self.tray.set_tip(tip)
        if self.tray is not None:
            self._tray_events()
            if self.closed:
                return

        if w.error.startswith("SendInput"):
            err = f"{w.error}. Close and run again as administrator."
        else:
            err = w.error or s.load_error
        if err != self.err_text:
            self.err_text = err
            c.itemconfig(self.err, text=err)
        self.root.after(50, self._tick)

    def close(self):
        self.closed = True
        self.s.capturing = None
        self.worker.stop_event.set()
        self.worker.join(timeout=1.5)
        if self.tray is not None:
            self.tray.stop()
            self.tray = None
        self.s.save()
        self.root.destroy()


# ------------------------------------------------------------ start-up

def _relaunch_as_admin():
    """If not admin, restart this script elevated with pythonw (no console).

    Returns True if an elevated copy was started and this one should exit.
    If the user says No to the prompt, we carry on without admin.
    """
    if getattr(sys, "frozen", False) or m.is_admin() or "--no-elevate" in sys.argv:
        return False
    import ctypes
    exe = sys.executable
    pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.exists(pyw):
        exe = pyw
    script = os.path.abspath(__file__)
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, f'"{script}" --no-elevate',
                                             APP_DIR, 1)
    return rc > 32


def _hide_console():
    try:
        import ctypes
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)
    except Exception:
        pass


_INSTANCE_MUTEX = None


def _already_running():
    """True if another copy of the window is open (two copies = double pull)."""
    global _INSTANCE_MUTEX
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = ctypes.c_void_p
        _INSTANCE_MUTEX = k32.CreateMutexW(None, False, "Local\\AttackSharkMacroUI")
        return ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS
    except Exception:
        return False


def main():
    if _relaunch_as_admin():
        return
    if _already_running():
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, "Attack Shark Macro is already open.\n"
                                         "Check your taskbar.", "Attack Shark Macro", 0x40)
        return
    _hide_console()
    # Note: no DPI-awareness call on purpose. The layout is drawn in pixels,
    # so we let Windows scale the whole window on high-DPI screens.
    try:
        # Own taskbar icon instead of being grouped under Python's.
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AttackShark.Macro")
    except Exception:
        pass
    root = tk.Tk()
    icon = os.path.join(getattr(sys, "_MEIPASS", APP_DIR), "icon.ico")
    if os.path.exists(icon):
        try:
            root.iconbitmap(default=icon)
        except tk.TclError:
            pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
