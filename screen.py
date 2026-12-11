"""Recording a gun's recoil from the screen instead of from your hand.

You spray at a wall without touching the mouse. The game's camera kicks
up (and a bit sideways), so the picture slides down: this module watches
small patches of the screen, finds how far the picture moved between
frames, and turns that into the mouse counts that would have held the aim
still. Nothing is read from the game itself: only what is on the screen,
the same as a screen recorder.

Three parts:

- Capture: a thread that grabs the patches every frame (Desktop
  Duplication, like OBS; GDI if that isn't available) and keeps each
  patch's row sums and column sums with the frame's time. Sums are cheap
  to keep and enough to find a slide up/down (rows) or left/right
  (columns).
- track(): how far each patch's picture moved, frame by frame (best match
  of the sums, to a fraction of a pixel).
- Calibration: the macro moves the mouse a known amount (down, up, right,
  left) while you hold still, and sees how far the picture moves. That
  gives counts per pixel for each patch and how late the screen shows a
  move (input lag), with no need to know your sensitivity or FOV.
"""

import bisect
import collections
import math
import operator
import sys
import threading
import time
from array import array

# Patches: centres as a fraction of the screen, around the middle but away
# from it (the sight, muzzle flash, bullet holes, the gun) and from the
# HUD at the top and bottom.
PATCHES = ((0.20, 0.26), (0.80, 0.26), (0.20, 0.46), (0.80, 0.46), (0.37, 0.19), (0.63, 0.19))
PATCH_W = 160
PATCH_H = 120
KEEP_S = 15.0           # frames kept this long (aim, calibrate, spray, a bit more)

# Tracking
REACH = 12              # px searched around where the picture should be by now
MIN_OVERLAP = 0.5       # of the patch that must still overlap to compare
REKEY = 24              # px: compare with a newer frame once moved this far
GOOD = 0.45            # match score (correlation) that counts as found
LOST = 0.25            # below this the patch lost the picture (smoke, flash)
WEAK_FRAMES = 4         # frames in a row not found before it counts as lost

# Calibration: ramps of CAL_COUNTS down, up, right, left; each over
# CAL_RAMP_S, then still for CAL_REST_S (the screen catches up, then the
# last CAL_MEASURE_S of the rest is where the picture is measured).
CAL_COUNTS = 40
CAL_STEPS = 10
CAL_LEAD_S = 0.25
CAL_RAMP_S = 0.10
CAL_REST_S = 0.30
CAL_MEASURE_S = 0.10
CAL_DIRS = ((0, 1), (0, -1), (1, 0), (-1, 0))
MAX_LAG_S = 0.20        # input lag searched up to this
CAL_MIN_PX = 1.5        # the picture must move at least this far per ramp
CAL_MAX_MISS = 0.25     # ... and match a straight counts-to-pixels rule this well
WHY_NO_FRAMES = "no picture from the screen"
WHY_BLACK = "the screen capture is black"
WHY_STILL = "the picture didn't move when the mouse did"
WHY_LOST = "couldn't follow the picture (aim at something with detail)"


# ------------------------------------------------------------ profiles
def profiles(green, pitch, count):
    """Row sums and column sums of `count` PATCH_W x PATCH_H patches side
    by side in a strip of green bytes, `pitch` bytes per row: ([rows per
    patch], [cols per patch])."""
    rows = [array("H", [sum(green[r * pitch + x0:r * pitch + x0 + PATCH_W])
                        for r in range(PATCH_H)])
            for x0 in range(0, count * PATCH_W, PATCH_W)]
    # Columns: every row as one big number with a 16 bit lane per pixel,
    # added up (a column's sum fits in its lane: 120 x 255 < 65536).
    lanes = bytearray(2 * pitch * PATCH_H)
    lanes[0::2] = green[:pitch * PATCH_H]
    total = 0
    step = 2 * pitch
    for r in range(PATCH_H):
        total += int.from_bytes(lanes[r * step:(r + 1) * step], "little")
    sums = array("H")
    sums.frombytes(total.to_bytes(step, "little"))
    if sys.byteorder != "little":
        sums.byteswap()
    cols = [sums[x0:x0 + PATCH_W] for x0 in range(0, count * PATCH_W, PATCH_W)]
    return rows, cols


PREP_WIDTH = 20         # px each side: slow changes (smoke, a flash fading) are left out


def prep(sums):
    """Edges of a profile, blurred a little and minus how they run nearby:
    a flash that brightens everything or smoke drifting over the patch
    doesn't change where the edges are, and neither does the game drawing
    fine detail a bit differently when the view moves by part of a pixel."""
    n = len(sums)
    if n < 5:
        return [0.0] * max(0, n - 2)
    b = [float(sums[i] + 4 * sums[i + 1] + 6 * sums[i + 2] + 4 * sums[i + 3] + sums[i + 4]) / 16.0
         for i in range(n - 4)]
    d = [b[i + 2] - b[i] for i in range(len(b) - 2)]
    n = len(d)
    acc = [0.0]
    for v in d:
        acc.append(acc[-1] + v)
    out = []
    for i in range(n):
        a, b_ = max(0, i - PREP_WIDTH), min(n, i + PREP_WIDTH + 1)
        out.append(d[i] - (acc[b_] - acc[a]) / (b_ - a))
    return out


def _prefix_sq(v):
    out = [0.0]
    for x in v:
        out.append(out[-1] + x * x)
    return out


def best_shift(ref, cur, lo, hi, ref_sq=None, cur_sq=None):
    """How far `cur` is `ref` slid along (cur[i] = ref[i - s]), searched
    from lo to hi (whole px, then to a fraction by a parabola through the
    best and its neighbours). Returns (shift, score), score the
    correlation (1 = same picture), or (None, 0.0) if nothing overlapped."""
    n = len(ref)
    if n != len(cur) or n < 4:
        return None, 0.0
    need = max(2, int(n * MIN_OVERLAP))
    lo, hi = max(lo, need - n), min(hi, n - need)
    if lo > hi:
        return None, 0.0
    ref_sq = ref_sq or _prefix_sq(ref)
    cur_sq = cur_sq or _prefix_sq(cur)
    scores = {}
    mul = operator.mul
    for s in range(lo - 1, hi + 2):
        a, b = max(0, s), min(n, n + s)
        if b - a < need:
            continue
        e = (cur_sq[b] - cur_sq[a]) * (ref_sq[b - s] - ref_sq[a - s])
        dot = sum(map(mul, cur[a:b], ref[a - s:b - s]))
        scores[s] = dot / math.sqrt(e) if e > 0 else 0.0
    best = max((s for s in scores if lo <= s <= hi), key=scores.get, default=None)
    if best is None:
        return None, 0.0
    sc = scores[best]
    a, c = scores.get(best - 1), scores.get(best + 1)
    frac = 0.0
    if a is not None and c is not None:
        den = a - 2 * sc + c
        if den < 0:
            frac = max(-0.5, min(0.5, 0.5 * (a - c) / den))
    return best + frac, sc


def _near(ref, cur, guess, ref_sq, cur_sq):
    """best_shift within REACH of `guess`; if that finds nothing clear (a
    sudden kick), within 3 x REACH."""
    s, sc = best_shift(ref, cur, guess - REACH, guess + REACH, ref_sq, cur_sq)
    if s is None or sc < GOOD or abs(s - guess) > REACH - 1:
        s2, sc2 = best_shift(ref, cur, guess - 3 * REACH, guess + 3 * REACH, ref_sq, cur_sq)
        if s2 is not None and sc2 >= GOOD and sc2 > sc:
            return s2, sc2
    return s, sc


class _Patch:
    """One patch's picture, followed frame by frame."""

    def __init__(self):
        self.key = None   # (rows, rows_sq, cols, cols_sq) compared against
        self.key_pos = (0.0, 0.0)
        self.last = (0.0, 0.0)  # shift from key at the last frame
        self.vel = (0.0, 0.0)
        self.weak = 0     # frames in a row the picture wasn't clear

    def step(self, rows, cols):
        """Where the picture is now ((x, y) px, the same scale as before),
        or None if it wasn't clear this frame (a flash, smoke). After
        WEAK_FRAMES of those in a row the patch lost the picture and starts
        again from the next frame (`key` None)."""
        r, c = prep(rows), prep(cols)
        r_sq, c_sq = _prefix_sq(r), _prefix_sq(c)
        if self.key is None:
            self.key, self.last, self.vel = (r, r_sq, c, c_sq), (0.0, 0.0), (0.0, 0.0)
            self.weak = 0
            return self.key_pos
        kr, kr_sq, kc, kc_sq = self.key
        # Only near where the picture should be by now: further out, a
        # repeating pattern (bricks, tiles) matches too.
        gy = int(round(self.last[1] + self.vel[1] * (self.weak + 1)))
        gx = int(round(self.last[0] + self.vel[0] * (self.weak + 1)))
        sy, scy = _near(kr, r, gy, kr_sq, r_sq)
        sx, scx = _near(kc, c, gx, kc_sq, c_sq)
        if sx is None or sy is None or min(scx, scy) < GOOD:
            self.weak += 1
            if self.weak > WEAK_FRAMES or sx is None or sy is None or min(scx, scy) < LOST:
                self.key = None
            return None
        self.vel = ((sx - self.last[0]) / (self.weak + 1), (sy - self.last[1]) / (self.weak + 1))
        self.weak = 0
        self.last = (sx, sy)
        pos = (self.key_pos[0] + sx, self.key_pos[1] + sy)
        if abs(sx) > REKEY or abs(sy) > REKEY:
            self.key, self.key_pos, self.last = (r, r_sq, c, c_sq), pos, (0.0, 0.0)
        return pos


def track(frames):
    """For frames [(t, rows per patch, cols per patch)]: each patch's
    picture position ((x, y) px: how far what was there at the first frame
    slid right and down) per frame, None where it was lost. When a patch
    finds the picture again its positions go on from 0 (`breaks` marks
    those frames)."""
    if not frames:
        return [], []
    n = len(frames[0][1])
    tracks = [_Patch() for _ in range(n)]
    out, breaks = [], []
    for _t, rows, cols in frames:
        pos, brk = [], []
        for p in range(n):
            again = bool(out) and tracks[p].key is None
            if again:
                tracks[p].key_pos = (0.0, 0.0)
            got = tracks[p].step(rows[p], cols[p])
            brk.append(again)
            pos.append(got)
        out.append(pos)
        breaks.append(brk)
    return out, breaks


# ------------------------------------------------------------ calibration
def calibration_moves(counts=CAL_COUNTS):
    """The calibration's mouse moves: [(seconds after the start, dx, dy)],
    and how long it lasts in all."""
    moves, t = [], CAL_LEAD_S
    for dx, dy in CAL_DIRS:
        for i in range(CAL_STEPS):
            q = counts * (i + 1) // CAL_STEPS - counts * i // CAL_STEPS
            moves.append((t + i * CAL_RAMP_S / CAL_STEPS, dx * q, dy * q))
        t += CAL_RAMP_S + CAL_REST_S
    return moves, t


def furthest(samples, cal):
    """How far (screen px) the moves `samples` [(ms, dx, dy)] in counts get
    from where they started, at most."""
    x = y = worst = 0.0
    for _ms, dx, dy in samples:
        x += dx
        y += dy
        worst = max(worst, math.hypot(x * cal.px_per_count[0], y * cal.px_per_count[1]))
    return worst


class _Counts:
    """Where moves [(t, dx, dy)] took the mouse by any time."""

    def __init__(self, moves):
        moves = sorted(moves)
        self.times = [p[0] for p in moves]
        self.x, self.y = [0.0], [0.0]
        for _t, dx, dy in moves:
            self.x.append(self.x[-1] + dx)
            self.y.append(self.y[-1] + dy)

    def at(self, t):
        """(x, y) counts of the moves before t."""
        i = bisect.bisect_left(self.times, t)
        return self.x[i], self.y[i]


def _solve2(a, b):
    """x with a x = b for 2x2 a, or None."""
    det = a[0][0] * a[1][1] - a[0][1] * a[1][0]
    if abs(det) < 1e-12:
        return None
    return ((a[1][1] * b[0] - a[0][1] * b[1]) / det, (a[0][0] * b[1] - a[1][0] * b[0]) / det)


def _inverse(mx):
    det = mx[0][0] * mx[1][1] - mx[0][1] * mx[1][0]
    if abs(det) < 1e-12:
        return None
    return ((mx[1][1] / det, -mx[0][1] / det), (-mx[1][0] / det, mx[0][0] / det))


def _apply(mx, v):
    return (mx[0][0] * v[0] + mx[0][1] * v[1], mx[1][0] * v[0] + mx[1][1] * v[1])


class Calibration:
    """Per patch: pixels to counts (a 2x2 matrix, or None if the patch
    couldn't be used), and the input lag (s)."""

    def __init__(self, to_counts, lag, px_per_count, used):
        self.to_counts = to_counts
        self.lag = lag
        self.px_per_count = px_per_count  # (x, y): how far the picture moves per count
        self.used = used                  # patches that could be used


def _window_mean(times, track_p, a, b):
    pts = [track_p[i] for i, t in enumerate(times) if a <= t < b and track_p[i] is not None]
    if not pts:
        return None
    return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))


def _fit(times, pos, breaks, both, windows, lag):
    """Per patch: counts to pixels (2x2, least squares over the ramps) from
    where the picture rested between them, the mouse counted `lag` before
    each frame. Returns (to_counts, px per count per patch, used)."""
    n = len(pos[0])
    counts = []
    for a, b in windows:
        here = [both.at(t - lag) for t in times if a <= t < b]
        counts.append((sum(c[0] for c in here) / len(here), sum(c[1] for c in here) / len(here))
                      if here else None)
    to_counts, ppc, used = [None] * n, [], []
    if any(c is None for c in counts):
        return to_counts, ppc, used
    for p in range(n):
        track_p = [q[p] for q in pos]
        # A patch that lost the picture or started again moved by an
        # unknown amount: no use.
        if any(q is None for q in track_p) or any(b[p] for b in breaks):
            continue
        rest = [_window_mean(times, track_p, a, b) for a, b in windows]
        if any(r is None for r in rest):
            continue
        dp = [(rest[i + 1][0] - rest[i][0], rest[i + 1][1] - rest[i][1]) for i in range(4)]
        dc = [(counts[i + 1][0] - counts[i][0], counts[i + 1][1] - counts[i][1])
              for i in range(4)]
        if min(math.hypot(*d) for d in dp) < CAL_MIN_PX:
            continue
        # Least squares: picture move = M x counts.
        cc = [[sum(c[i] * c[j] for c in dc) for j in range(2)] for i in range(2)]
        rows_ = []
        for k in range(2):
            pc = (sum(d[k] * c[0] for d, c in zip(dp, dc)), sum(d[k] * c[1] for d, c in zip(dp, dc)))
            sol = _solve2(cc, pc)
            if sol is None:
                break
            rows_.append(sol)
        if len(rows_) < 2:
            continue
        mx = (tuple(rows_[0]), tuple(rows_[1]))
        miss = max(math.hypot(*(d[k] - _apply(mx, c)[k] for k in range(2))) / math.hypot(*d)
                   for d, c in zip(dp, dc))
        inv = _inverse(mx)
        if miss > CAL_MAX_MISS or inv is None:
            continue
        to_counts[p] = inv
        used.append(p)
        ppc.append((math.hypot(mx[0][0], mx[1][0]), math.hypot(mx[0][1], mx[1][1])))
    return to_counts, ppc, used


def _lag(frames, t0, both, cal, pos, breaks):
    """How late the picture follows the mouse (s): the delay that lines
    the camera's path up best with the counts sent."""
    view = camera(frames, cal, pos, breaks)
    best, lag = None, 0.0
    for ms in range(0, int(MAX_LAG_S * 1000) + 1):
        lag_s = ms / 1000.0
        err = 0.0
        for f, v in zip(frames, view):
            if v is None or f[0] < t0:
                continue
            c = both.at(f[0] - lag_s)
            err += (v[0] - c[0]) ** 2 + (v[1] - c[1]) ** 2
        if best is None or err < best:
            best, lag = err, lag_s
    return lag


def calibrate(frames, t0, moves, user=()):
    """Calibration from the frames seen while `moves` [(t, dx, dy)]
    (absolute times) were sent, starting at t0, and your own mouse moves
    `user` [(t, dx, dy)] meanwhile. Returns (Calibration, "") or
    (None, why not)."""
    if len(frames) < 10:
        return None, WHY_NO_FRAMES
    first = frames[0][1]
    if all(not any(r) for r in first):
        return None, WHY_BLACK
    times = [f[0] for f in frames]
    pos, breaks = track(frames)
    n = len(first)
    # Where each patch's picture rested before and after each ramp.
    edges = [t0 + CAL_LEAD_S]
    for _ in CAL_DIRS:
        edges.append(edges[-1] + CAL_RAMP_S + CAL_REST_S)
    windows = [(e - CAL_MEASURE_S, e) for e in edges]
    both = _Counts(list(moves) + list(user))
    # The input lag isn't known yet: a guess, then again with the lag found
    # (it matters when your hand moved meanwhile).
    lag, cal = MAX_LAG_S / 4, None
    for _ in range(2):
        to_counts, ppc, used = _fit(times, pos, breaks, both, windows, lag)
        if len(used) < 2:
            break
        px_per_count = (_median([v[0] for v in ppc]), _median([v[1] for v in ppc]))
        cal = Calibration(to_counts, 0.0, px_per_count, used)
        lag = _lag(frames, t0, both, cal, pos, breaks)
        cal.lag = lag
    if cal is None:
        if all(max(abs(v[0]) + abs(v[1]) for v in (q[p] for q in pos if q[p])) < CAL_MIN_PX
               for p in range(n) if any(q[p] for q in pos)):
            return None, WHY_STILL
        return None, WHY_LOST
    return cal, ""


def _median(values):
    v = sorted(values)
    h = len(v) // 2
    return v[h] if len(v) % 2 else (v[h - 1] + v[h]) / 2.0


def camera(frames, cal, pos=None, breaks=None):
    """Where the camera pointed at each frame, in mouse counts from the
    first frame ((x, y), right and down), the middle of what the patches
    say; None where no patch could tell. A patch that lost the picture and
    found it again joins back in at the others' value."""
    if pos is None:
        pos, breaks = track(frames)
    offset = {}
    out = []
    for q, brk in zip(pos, breaks):
        here = {}
        for p in cal.used:
            if brk[p]:
                offset.pop(p, None)
            if q[p] is None:
                continue
            here[p] = _apply(cal.to_counts[p], q[p])
        steady = [p for p in here if p in offset]
        if steady:
            mid = (_median([here[p][0] + offset[p][0] for p in steady]),
                   _median([here[p][1] + offset[p][1] for p in steady]))
        elif not out:
            mid = (0.0, 0.0)
        else:
            mid = next((v for v in reversed(out) if v is not None), (0.0, 0.0))
        for p in here:
            if p not in offset:
                offset[p] = (mid[0] - here[p][0], mid[1] - here[p][1])
        out.append(mid if here else None)
    return out


def recoil_samples(frames, cal, t_press, t_release, user=(), view=None):
    """The moves that would have held the aim still during a spray from
    t_press to t_release (absolute times): [(ms after t_press, dx, dy)],
    one per frame, in mouse counts. The screen shows things `cal.lag`
    late, so each frame counts for that much earlier; your own mouse
    moves `user` [(t, dx, dy)] are taken out (they moved the camera,
    not the recoil), and so are the macro's own if you pass them in
    `user` too. `view`: camera(frames, cal), if already worked out."""
    if view is None:
        view = camera(frames, cal)
    pts = [(f[0] - cal.lag, v) for f, v in zip(frames, view) if v is not None]
    if len(pts) < 2:
        return []
    def at(t):  # camera at input time t, between frames
        if t <= pts[0][0]:
            return pts[0][1]
        for (ta, va), (tb, vb) in zip(pts, pts[1:]):
            if ta <= t <= tb:
                f = (t - ta) / (tb - ta) if tb > ta else 0.0
                return (va[0] + (vb[0] - va[0]) * f, va[1] + (vb[1] - va[1]) * f)
        return pts[-1][1]

    start = at(t_press)
    hand = _Counts([u for u in user if u[0] >= t_press])
    out, last = [], (0.0, 0.0)
    for t, v in pts:
        if not (t_press < t <= t_release):
            continue
        ux, uy = hand.at(t)
        rx, ry = v[0] - start[0] - ux, v[1] - start[1] - uy  # what the recoil did
        out.append(((t - t_press) * 1000.0, -(rx - last[0]), -(ry - last[1])))
        last = (rx, ry)
    return out


# ------------------------------------------------------------ capture
if sys.platform == "win32":  # pragma: no cover - Windows only
    import ctypes
    import uuid
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
else:
    ctypes = None

S_OK = 0
DXGI_ERROR_NOT_FOUND = 0x887A0002
DXGI_ERROR_ACCESS_LOST = 0x887A0026
DXGI_ERROR_WAIT_TIMEOUT = 0x887A0027
D3D11_USAGE_STAGING = 3
FORMATS_8BIT = (87, 88, 91, 28, 29)  # BGRA, BGRX, BGRA sRGB, RGBA, RGBA sRGB: green is byte 1
D3D11_CPU_ACCESS_READ = 0x20000
D3D11_MAP_READ = 1
D3D11_SDK_VERSION = 7
D3D_DRIVER_TYPE_UNKNOWN = 0
SRCCOPY = 0x00CC0020
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4


def patch_layout(width, height):
    """The tracking patches: (top left corners, width, height)."""
    return patch_rects(width, height), PATCH_W, PATCH_H


def patch_rects(width, height):
    """(x, y) of each patch's top left corner on a width x height screen."""
    out = []
    for cx, cy in PATCHES:
        x = int(round(cx * width - PATCH_W / 2))
        y = int(round(cy * height - PATCH_H / 2))
        out.append((max(0, min(width - PATCH_W, x)), max(0, min(height - PATCH_H, y))))
    return out


class CaptureError(Exception):
    pass


class AccessLost(Exception):
    """The picture changed mode (the game went fullscreen, a UAC prompt):
    start the duplication again."""


if ctypes is not None and sys.platform == "win32":  # pragma: no cover - Windows only
    class GUID(ctypes.Structure):
        _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                    ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]

        def __init__(self, text):
            u = uuid.UUID(text)
            super().__init__(u.time_low, u.time_mid, u.time_hi_version,
                             (ctypes.c_ubyte * 8)(*u.bytes[8:]))

    IID_IDXGIFactory1 = GUID("770aae78-f26f-4dba-a829-253c83d1b387")
    IID_IDXGIOutput1 = GUID("00cddea8-939b-4b83-a340-a685226666cc")
    IID_ID3D11Texture2D = GUID("6f15aaf2-d208-4e89-9ab4-489535d34f9c")

    class DXGI_OUTPUT_DESC(ctypes.Structure):
        _fields_ = [("DeviceName", ctypes.c_wchar * 32), ("DesktopCoordinates", wintypes.RECT),
                    ("AttachedToDesktop", wintypes.BOOL), ("Rotation", ctypes.c_uint),
                    ("Monitor", ctypes.c_void_p)]

    class DXGI_OUTDUPL_DESC(ctypes.Structure):
        _fields_ = [("Width", ctypes.c_uint), ("Height", ctypes.c_uint),
                    ("RefreshNum", ctypes.c_uint), ("RefreshDen", ctypes.c_uint),
                    ("Format", ctypes.c_uint), ("ScanlineOrdering", ctypes.c_uint),
                    ("Scaling", ctypes.c_uint), ("Rotation", ctypes.c_uint),
                    ("DesktopImageInSystemMemory", wintypes.BOOL)]

    class DXGI_OUTDUPL_FRAME_INFO(ctypes.Structure):
        _fields_ = [("LastPresentTime", ctypes.c_int64), ("LastMouseUpdateTime", ctypes.c_int64),
                    ("AccumulatedFrames", ctypes.c_uint), ("RectsCoalesced", wintypes.BOOL),
                    ("ProtectedContentMaskedOut", wintypes.BOOL),
                    ("PointerX", ctypes.c_long), ("PointerY", ctypes.c_long),
                    ("PointerVisible", wintypes.BOOL),
                    ("TotalMetadataBufferSize", ctypes.c_uint),
                    ("PointerShapeBufferSize", ctypes.c_uint)]

    class D3D11_TEXTURE2D_DESC(ctypes.Structure):
        _fields_ = [("Width", ctypes.c_uint), ("Height", ctypes.c_uint),
                    ("MipLevels", ctypes.c_uint), ("ArraySize", ctypes.c_uint),
                    ("Format", ctypes.c_uint), ("SampleCount", ctypes.c_uint),
                    ("SampleQuality", ctypes.c_uint), ("Usage", ctypes.c_uint),
                    ("BindFlags", ctypes.c_uint), ("CPUAccessFlags", ctypes.c_uint),
                    ("MiscFlags", ctypes.c_uint)]

    class D3D11_BOX(ctypes.Structure):
        _fields_ = [("left", ctypes.c_uint), ("top", ctypes.c_uint), ("front", ctypes.c_uint),
                    ("right", ctypes.c_uint), ("bottom", ctypes.c_uint), ("back", ctypes.c_uint)]

    class D3D11_MAPPED_SUBRESOURCE(ctypes.Structure):
        _fields_ = [("pData", ctypes.c_void_p), ("RowPitch", ctypes.c_uint),
                    ("DepthPitch", ctypes.c_uint)]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                    ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                    ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    _dxgi = ctypes.WinDLL("dxgi")
    _d3d11 = ctypes.WinDLL("d3d11")
    _dxgi.CreateDXGIFactory1.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _dxgi.CreateDXGIFactory1.restype = ctypes.c_long
    _d3d11.D3D11CreateDevice.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p,
                                         ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
                                         ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p,
                                         ctypes.c_void_p]
    _d3d11.D3D11CreateDevice.restype = ctypes.c_long
    _user32.GetDC.argtypes = [wintypes.HWND]
    _user32.GetDC.restype = wintypes.HDC
    _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    _gdi32.CreateCompatibleDC.restype = wintypes.HDC
    _gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p, ctypes.c_uint,
                                        ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE,
                                        wintypes.DWORD]
    _gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    _gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    _gdi32.SelectObject.restype = wintypes.HGDIOBJ
    _gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int, wintypes.HDC, ctypes.c_int, ctypes.c_int,
                              wintypes.DWORD]
    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _gdi32.DeleteDC.argtypes = [wintypes.HDC]

    def _hr(code):
        return code & 0xFFFFFFFF

    def _com(obj, index, *args, restype=ctypes.c_long):
        """Call method `index` of COM object `obj` (a c_void_p): c_uint
        arguments as such, everything else (objects, byref) as pointers."""
        vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        types = [ctypes.c_uint if isinstance(a, ctypes.c_uint) else ctypes.c_void_p for a in args]
        proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *types)
        return proto(vtbl[index])(obj, *args)

    def _release(obj):
        if obj and obj.value:
            _com(obj, 2, restype=ctypes.c_ulong)
            obj.value = None

    class Duplication:
        """Desktop Duplication: the picture Windows sends to the screen,
        games in fullscreen included, with the time each frame was shown."""

        name = "Desktop Duplication"

        def __init__(self, layout=patch_layout):
            self.layout = layout
            self.factory, self.adapter, self.output = (ctypes.c_void_p() for _ in range(3))
            self.output1, self.device, self.context = (ctypes.c_void_p() for _ in range(3))
            self.dupl, self.staging = ctypes.c_void_p(), ctypes.c_void_p()
            self.freq = wintypes.LARGE_INTEGER()
            _kernel32.QueryPerformanceFrequency(ctypes.byref(self.freq))
            try:
                self._open()
            except Exception:
                self.close()
                raise

        def _open(self):
            hr = _dxgi.CreateDXGIFactory1(ctypes.byref(IID_IDXGIFactory1),
                                          ctypes.byref(self.factory))
            if hr < 0:
                raise CaptureError(f"no DXGI ({_hr(hr):#x})")
            # The adapter and output showing the main screen (top left 0, 0).
            i = 0
            while not self.output.value:
                adapter = ctypes.c_void_p()
                hr = _com(self.factory, 12, ctypes.c_uint(i), ctypes.byref(adapter))
                if _hr(hr) == DXGI_ERROR_NOT_FOUND:
                    break
                i += 1
                if hr < 0:
                    continue
                j = 0
                while True:
                    out = ctypes.c_void_p()
                    hr = _com(adapter, 7, ctypes.c_uint(j), ctypes.byref(out))
                    if hr < 0:
                        break
                    j += 1
                    desc = DXGI_OUTPUT_DESC()
                    _com(out, 7, ctypes.byref(desc))
                    rc = desc.DesktopCoordinates
                    if desc.AttachedToDesktop and rc.left == 0 and rc.top == 0:
                        self.adapter, self.output = adapter, out
                        break
                    _release(out)
                if self.adapter is not adapter:
                    _release(adapter)
            if not self.output.value:
                raise CaptureError("no screen found")
            level = ctypes.c_uint()
            hr = _d3d11.D3D11CreateDevice(self.adapter, D3D_DRIVER_TYPE_UNKNOWN, None, 0, None, 0,
                                          D3D11_SDK_VERSION, ctypes.byref(self.device),
                                          ctypes.byref(level), ctypes.byref(self.context))
            if hr < 0:
                raise CaptureError(f"no Direct3D 11 ({_hr(hr):#x})")
            hr = _com(self.output, 0, ctypes.byref(IID_IDXGIOutput1), ctypes.byref(self.output1))
            if hr < 0:
                raise CaptureError(f"Windows too old for Desktop Duplication ({_hr(hr):#x})")
            self._duplicate()

        def _duplicate(self):
            _release(self.dupl)
            _release(self.staging)
            hr = _com(self.output1, 22, self.device, ctypes.byref(self.dupl))
            if hr < 0:
                raise CaptureError(f"Desktop Duplication refused ({_hr(hr):#x})")
            desc = DXGI_OUTDUPL_DESC()
            _com(self.dupl, 7, ctypes.byref(desc), restype=None)
            self.width, self.height = desc.Width, desc.Height
            self.rects, self.pw, self.ph = self.layout(self.width, self.height)
            self.format = None  # the staging texture is made for the first frame's format

        def _staging(self, fmt):
            """A texture the patches are copied to and read from, in the
            frame's own format (with HDR on, the duplication's description
            says 16 bit float, but the frames come as 8 bit BGRA: a copy
            between formats silently does nothing)."""
            if fmt == self.format:
                return
            if fmt not in FORMATS_8BIT:
                raise CaptureError(f"screen format {fmt} not supported")
            _release(self.staging)
            self.format = None
            tex = D3D11_TEXTURE2D_DESC(self.pw * len(self.rects), self.ph, 1, 1, fmt, 1, 0,
                                       D3D11_USAGE_STAGING, 0, D3D11_CPU_ACCESS_READ, 0)
            hr = _com(self.device, 5, ctypes.byref(tex), ctypes.c_void_p(), ctypes.byref(self.staging))
            if hr < 0:
                raise CaptureError(f"no texture ({_hr(hr):#x})")
            self.format = fmt

        def reopen(self):
            _release(self.dupl)  # grab() starts it again

        def grab(self, timeout_ms=50):
            """(time, green bytes, pixels per row) of the patches side by
            side, or None if no new frame came. AccessLost while the
            screen is changing mode (a game going fullscreen at another
            resolution): try again a bit later."""
            if not self.dupl.value:  # lost at the last mode change: start again
                try:
                    self._duplicate()
                except CaptureError:
                    raise AccessLost()
            info = DXGI_OUTDUPL_FRAME_INFO()
            res = ctypes.c_void_p()
            hr = _com(self.dupl, 8, ctypes.c_uint(timeout_ms), ctypes.byref(info), ctypes.byref(res))
            if _hr(hr) == DXGI_ERROR_WAIT_TIMEOUT:
                return None
            if _hr(hr) == DXGI_ERROR_ACCESS_LOST:
                _release(self.dupl)
                raise AccessLost()
            if hr < 0:
                raise CaptureError(f"no frame ({_hr(hr):#x})")
            try:
                if not info.LastPresentTime:  # only the cursor moved
                    return None
                tex = ctypes.c_void_p()
                if _com(res, 0, ctypes.byref(IID_ID3D11Texture2D), ctypes.byref(tex)) < 0:
                    return None
                try:
                    desc = D3D11_TEXTURE2D_DESC()
                    _com(tex, 10, ctypes.byref(desc), restype=None)
                    self._staging(desc.Format)
                    for i, (x, y) in enumerate(self.rects):
                        box = D3D11_BOX(x, y, 0, x + self.pw, y + self.ph, 1)
                        _com(self.context, 46, self.staging, ctypes.c_uint(0),
                             ctypes.c_uint(i * self.pw), ctypes.c_uint(0), ctypes.c_uint(0), tex,
                             ctypes.c_uint(0), ctypes.byref(box), restype=None)
                finally:
                    _release(tex)
            finally:
                _release(res)
                _com(self.dupl, 14)
            mapped = D3D11_MAPPED_SUBRESOURCE()
            hr = _com(self.context, 14, self.staging, ctypes.c_uint(0), ctypes.c_uint(D3D11_MAP_READ),
                      ctypes.c_uint(0), ctypes.byref(mapped))
            if hr < 0:
                raise CaptureError(f"can't read the frame ({_hr(hr):#x})")
            try:
                data = ctypes.string_at(mapped.pData, mapped.RowPitch * self.ph)
            finally:
                _com(self.context, 15, self.staging, ctypes.c_uint(0), restype=None)
            return info.LastPresentTime / self.freq.value, data[1::4], mapped.RowPitch // 4

        def close(self):
            for name in ("staging", "dupl", "output1", "context", "device", "output", "adapter",
                         "factory"):
                _release(getattr(self, name))

    class Gdi:
        """The screen read through GDI: slower, and often black or frozen
        with a game in exclusive fullscreen, but works where Desktop
        Duplication doesn't (remote desktop, old drivers)."""

        name = "GDI"

        def __init__(self, layout=patch_layout):
            self.width = _user32.GetSystemMetrics(0)
            self.height = _user32.GetSystemMetrics(1)
            self.rects, self.pw, self.ph = layout(self.width, self.height)
            self.screen = _user32.GetDC(None)
            self.mem = _gdi32.CreateCompatibleDC(self.screen)
            w = self.pw * len(self.rects)
            bmi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -self.ph, 1, 32, 0,
                                   0, 0, 0, 0, 0)
            self.bits = ctypes.c_void_p()
            self.bmp = _gdi32.CreateDIBSection(self.mem, ctypes.byref(bmi), 0,
                                               ctypes.byref(self.bits), None, 0)
            if not self.bmp:
                self.close()
                raise CaptureError("GDI capture failed")
            self.old = _gdi32.SelectObject(self.mem, self.bmp)
            self.pitch = w
            self.last = None

        def reopen(self):
            pass

        def grab(self, timeout_ms=50):
            t = time.perf_counter()
            for i, (x, y) in enumerate(self.rects):
                _gdi32.BitBlt(self.mem, i * self.pw, 0, self.pw, self.ph, self.screen, x, y, SRCCOPY)
            _gdi32.GdiFlush()
            data = ctypes.string_at(self.bits, self.pitch * 4 * self.ph)[1::4]
            if data == self.last:  # no new frame yet
                time.sleep(0.002)
                return None
            self.last = data
            return t, data, self.pitch

        def close(self):
            if getattr(self, "bmp", None):
                _gdi32.SelectObject(self.mem, self.old)
                _gdi32.DeleteObject(self.bmp)
                self.bmp = None
            if getattr(self, "mem", None):
                _gdi32.DeleteDC(self.mem)
                self.mem = None
            if getattr(self, "screen", None):
                _user32.ReleaseDC(None, self.screen)
                self.screen = None

    GRABBERS = (Duplication, Gdi)
else:
    GRABBERS = ()


class Capture:
    """Grabs the patches every frame on its own thread and keeps (time,
    row sums per patch, column sums per patch) for the last KEEP_S
    seconds. Start it when recording is armed and stop it when done."""

    grabbers = GRABBERS

    def __init__(self):
        self.lock = threading.Lock()
        self.frames = collections.deque()
        self.error = ""
        self.method = ""
        self.count = 0
        self._thread = None
        self._stop = threading.Event()
        self._ready = threading.Event()

    def start(self, timeout=3.0):
        """Start grabbing. False (and `error` says why) if no way to see
        the screen worked."""
        if self._thread is not None:
            return not self.error
        self.error = ""
        self._stop.clear()
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout):
            self.error = "the screen capture did not start"
        if self.error:
            self.stop()
            return False
        return True

    def stop(self):
        thread, self._thread = self._thread, None
        if thread is None:
            return
        self._stop.set()
        thread.join(timeout=1.0)

    def since(self, t0, t1=float("inf")):
        """[(time, rows, cols)] of the frames from t0 to t1."""
        with self.lock:
            return [f for f in self.frames if t0 <= f[0] < t1]

    def add(self, t, rows, cols):
        with self.lock:
            self.frames.append((t, rows, cols))
            self.count += 1
            while self.frames and self.frames[0][0] < t - KEEP_S:
                self.frames.popleft()

    def _open(self):
        errors = []
        for g in self.grabbers:
            try:
                return g()
            except Exception as exc:
                errors.append(f"{g.name}: {exc}")
        raise CaptureError("; ".join(errors) or "no screen capture on this system")

    def _run(self):
        try:
            _user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2))
        except Exception:
            pass
        try:
            grab = self._open()
        except Exception as exc:
            self.error = str(exc)
            self._ready.set()
            return
        self.method = grab.name
        self._ready.set()
        fails = 0
        try:
            while not self._stop.is_set():
                try:
                    got = grab.grab(50)
                    fails = 0
                except AccessLost:  # grab() tries again next time
                    fails += 1
                    if fails > 200:  # 10 s
                        raise CaptureError("the screen stayed unavailable")
                    time.sleep(0.05)
                    continue
                if got is None:
                    continue
                t, green, pitch = got
                rows, cols = profiles(green, pitch, len(grab.rects))
                self.add(t, rows, cols)
        except Exception as exc:
            self.error = f"screen capture stopped: {exc}"
        finally:
            grab.close()


# ------------------------------------------------------------ weapon on screen
# Which gun you hold, from the weapon icon in the game's HUD (bottom right
# in R6), so the macro can switch to that gun's pattern by itself. Only a
# small box is read, a few times a second, every 3rd pixel each way.
# R6 (seen on the owner's PC at 1280x960): the weapon icons, one row per
# weapon, the one in hand on a light panel. Just the icon column: the ammo
# count next to it changes as you fire, and would make the match worse.
HUD_BOX = (0.806, 0.858, 0.852, 0.956)  # left, top, right, bottom (fractions of the screen)
HUD_STEP = 3            # px: keep every 3rd pixel each way
HUD_EVERY_S = 0.25      # how often the box is read
HUD_MATCH = 0.85        # correlation that counts as the same icon
HUD_MARGIN = 0.04       # ... and this much better than the next best


def hud_layout_for(box):
    def layout(width, height):
        x0, y0 = int(box[0] * width), int(box[1] * height)
        w = max(HUD_STEP * 4, int((box[2] - box[0]) * width))
        h = max(HUD_STEP * 4, int((box[3] - box[1]) * height))
        return [(min(x0, width - w), min(y0, height - h))], w, h
    return layout


def signature(green, pitch, w, h):
    """The box as a short list of numbers (every HUD_STEP-th pixel), without
    its average brightness and contrast: the same icon matches when the
    scene behind it is lighter or darker."""
    vals = []
    for r in range(0, h, HUD_STEP):
        vals.extend(green[r * pitch:r * pitch + w:HUD_STEP])
    mean = sum(vals) / len(vals)
    dev = [v - mean for v in vals]
    norm = math.sqrt(sum(d * d for d in dev)) or 1.0
    return [d / norm for d in dev]


def similarity(a, b):
    """1 for the same picture, about 0 for unrelated ones."""
    if not a or len(a) != len(b):
        return 0.0
    return sum(map(operator.mul, a, b))


def best_match(sig, icons):
    """The name in `icons` {name: signature} that `sig` is, or None if none
    is clearly it. Returns (name or None, score)."""
    scores = sorted(((similarity(sig, v), k) for k, v in icons.items()), reverse=True)
    if not scores:
        return None, 0.0
    best, name = scores[0]
    second = scores[1][0] if len(scores) > 1 else -1.0
    if best >= HUD_MATCH and best - second >= HUD_MARGIN:
        return name, best
    return None, best


def pack(sig):
    """A signature as short text for settings.json (one byte per value)."""
    return bytes(max(0, min(255, int(round(v * 1000)) + 128)) for v in sig).hex()


def unpack(text):
    try:
        vals = [b - 128 for b in bytes.fromhex(text)]
    except (TypeError, ValueError):
        return []
    norm = math.sqrt(sum(v * v for v in vals)) or 1.0
    mean = sum(vals) / len(vals) if vals else 0.0
    return [(v - mean) / norm for v in vals]


class HudWatcher:
    """Reads the HUD box every HUD_EVERY_S on its own thread; `latest` is
    (time, signature) of the last read. Start it while it's wanted (auto
    gun switching on and the macro armed), stop it otherwise."""

    grabbers = GRABBERS

    def __init__(self, box=HUD_BOX):
        self.box = box
        self.latest = (0.0, None)
        self.error = ""
        self.cpu_s = 0.0     # CPU time this thread used, for the report
        self.reads = 0
        self._thread = None
        self._stop = threading.Event()

    def start(self):
        if self._thread is not None:
            return
        self.error = ""
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        thread, self._thread = self._thread, None
        if thread is not None:
            self._stop.set()
            thread.join(timeout=1.0)

    @property
    def running(self):
        return self._thread is not None

    def _run(self):
        try:
            _user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2))
        except Exception:
            pass
        grab, errors = None, []
        for g in self.grabbers:
            try:
                grab = g(hud_layout_for(self.box))
                break
            except Exception as exc:
                errors.append(f"{g.name}: {exc}")
        if grab is None:
            self.error = "; ".join(errors) or "no screen capture on this system"
            return
        try:
            while not self._stop.wait(HUD_EVERY_S):
                c0 = time.thread_time()
                try:
                    got = grab.grab(20)
                except AccessLost:  # the next read tries again
                    self.cpu_s += time.thread_time() - c0
                    continue
                if got is not None:
                    t, green, pitch = got
                    self.latest = (t, signature(green, pitch, grab.pw, grab.ph))
                    self.reads += 1
                self.cpu_s += time.thread_time() - c0
        except Exception as exc:
            self.error = f"weapon check stopped: {exc}"
        finally:
            grab.close()
