"""Attack Shark Macro - desktop window.

A small window on top of macro.py: shows whether the macro is armed,
lets you set pull strength, speed and jitter with sliders, and keeps the
F4-F12 hotkeys working. Settings live in per-game profiles and are saved
to settings.json next to this file (or next to the exe) automatically.
Hotkey changes are shown briefly on screen (HUD); Ctrl+Z undoes changes.

Only uses the Python standard library (tkinter), so PyInstaller builds it
without extra packages.
"""

import json
import math
import os
import random
import shutil
import sys
import threading
import time
import tkinter as tk
from tkinter import simpledialog

import macro as m
import tray as tray_mod

# ---------------------------------------------------------------- settings

if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(sys.executable)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))
SETTINGS_PATH = os.path.join(APP_DIR, "settings.json")

Y_MIN, Y_MAX = 0.0, 20.0
X_MIN, X_MAX = -10.0, 10.0
# Recoil curve: after `fade_ms` of pulling, the pull changes to `late_pct`
# percent over RAMP_MS (0 ms = no curve, a flat pull).
FADE_MIN, FADE_MAX, FADE_STEP = 0.0, 2000.0, 50.0
LATE_MIN, LATE_MAX, LATE_STEP = 0.0, 200.0, 5.0
RAMP_MS = 100.0
# Spray: no pull for the first `delay_ms` after you start firing, and none
# after `limit_ms` (0 = no limit), e.g. about when the magazine is empty.
DELAY_MIN, DELAY_MAX, DELAY_STEP = 0.0, 500.0, 10.0
LIMIT_MIN, LIMIT_MAX, LIMIT_STEP = 0.0, 5000.0, 100.0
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


def curve_scale(t_ms, fade_ms, late_pct):
    """How strong the pull is `t_ms` into a pull, as a factor of the
    sliders: 1 until `fade_ms`, then a straight ramp over RAMP_MS to
    `late_pct` percent. A `fade_ms` of 0 means no curve."""
    if fade_ms <= 0 or t_ms <= fade_ms:
        return 1.0
    late = late_pct / 100.0
    if t_ms >= fade_ms + RAMP_MS:
        return late
    return 1.0 + (late - 1.0) * (t_ms - fade_ms) / RAMP_MS


def spray_scale(t_ms, delay_ms, fade_ms, late_pct, limit_ms):
    """Pull factor `t_ms` after you started firing: 0 during the start
    delay and after the limit (if any), otherwise the curve."""
    if t_ms < delay_ms or (limit_ms > 0 and t_ms >= limit_ms):
        return 0.0
    return curve_scale(t_ms, fade_ms, late_pct)


def _spray_breaks(delay_ms, fade_ms, late_pct, limit_ms):
    """Times (ms into a pull) where spray_scale has a corner or a step.
    Between two of them it is a straight line."""
    breaks = []
    if delay_ms > 0:
        breaks.append(delay_ms)
    if fade_ms > 0 and late_pct != 100:
        breaks += [fade_ms, fade_ms + RAMP_MS]
    if limit_ms > 0:
        breaks.append(limit_ms)
    return breaks


def spray_average(t0_ms, t1_ms, delay_ms, fade_ms, late_pct, limit_ms):
    """Average of spray_scale from t0 to t1, exactly (it is straight lines
    between its corners). The loop moves by this over the time since its
    last pass, so a start, a stop or the curve's ramp falling inside that
    time is counted to the millisecond, not as if it happened at the end."""
    if t1_ms <= t0_ms:
        return spray_scale(t1_ms, delay_ms, fade_ms, late_pct, limit_ms)
    eps = 1e-9
    points = [t0_ms] + sorted(b for b in _spray_breaks(delay_ms, fade_ms, late_pct, limit_ms)
                              if t0_ms < b < t1_ms) + [t1_ms]
    area = 0.0
    for a, b in zip(points, points[1:]):
        fa = spray_scale(a + eps, delay_ms, fade_ms, late_pct, limit_ms)
        fb = spray_scale(b - eps, delay_ms, fade_ms, late_pct, limit_ms)
        area += (fa + fb) / 2.0 * (b - a)
    return area / (t1_ms - t0_ms)


def next_spray_change(t_ms, delay_ms, fade_ms, late_pct, limit_ms):
    """Milliseconds until the spray's strength next changes (0 while the
    curve is ramping, inf if it never will)."""
    if fade_ms > 0 and late_pct != 100 and fade_ms <= t_ms < fade_ms + RAMP_MS:
        return 0.0
    later = [b - t_ms for b in _spray_breaks(delay_ms, fade_ms, late_pct, limit_ms)
             if b > t_ms]
    return min(later) if later else float("inf")


def pull_tick(acc_x, acc_y, pull_x, pull_y, step_ms, dt_ms):
    """One pass of the pull loop: how far to move now.

    Adds (pull per step) x (time passed / step interval) to the leftover
    fractions and moves the nearest whole number of pixels (never more
    than the 3 px safety cap per move). Rounding to the nearest pixel,
    instead of cutting the fraction off, keeps the cursor within half a
    pixel of the ideal path instead of up to a whole pixel behind it.
    The rest is kept for next time, but never a backlog big enough to
    cause a jerk. Returns (dx, dy, acc_x, acc_y).
    The macro and the preview both use this, so the preview is exact.
    """
    acc_x += pull_x * dt_ms / step_ms
    acc_y += pull_y * dt_ms / step_ms
    sx = int(_clamp(math.floor(acc_x + 0.5), -m.MAX_STEP, m.MAX_STEP))
    sy = int(_clamp(math.floor(acc_y + 0.5), -m.MAX_STEP, m.MAX_STEP))
    limit = 2 * m.MAX_STEP
    return sx, sy, _clamp(acc_x - sx, -limit, limit), _clamp(acc_y - sy, -limit, limit)


# How often the macro thread looks at things (seconds).
KEY_POLL_S = 0.004       # hotkeys, arm key, auto switch: plenty for any key tap
ARMED_POLL_S = 0.001     # armed: both buttons, so a pull starts within 1 ms
STANDBY_POLL_S = 0.015   # not armed
MAX_PULL_WAIT_S = 0.005  # while pulling, wake at least this often
MIN_PULL_WAIT_S = 0.001  # ... and at most this often
WAKE_MARGIN_S = 0.00005  # wake just after a pixel is due, not just before


def next_pixel_wait(acc_x, acc_y, pull_x, pull_y, step_ms):
    """Milliseconds until pull_tick will next move a whole pixel (inf if
    it never will at these settings)."""
    best = float("inf")
    for acc, pull in ((acc_x, pull_x), (acc_y, pull_y)):
        rate = pull / step_ms  # px per ms
        if rate > 0:
            best = min(best, max(0.0, (0.5 - acc) / rate))
        elif rate < 0:
            best = min(best, max(0.0, (-0.5 - acc) / rate))
    return best


def spray_pixel_wait(acc_x, acc_y, pull_x, pull_y, step_ms, mult, t_ms, spray):
    """Like next_pixel_wait, for a pull `t_ms` into a spray whose strength
    may change before the next pixel (the start delay ending, the curve's
    ramp, a stop). Then it finds when the pixel is really due by halving
    the time range (the distance pulled only ever grows, so this is exact
    to ~0.01 ms in 10 steps). It looks a little past MAX_PULL_WAIT_S, so
    that pull_sleep never has to leave a sliver shorter than
    MIN_PULL_WAIT_S."""
    k_now = mult * spray_scale(t_ms, *spray)
    wait = next_pixel_wait(acc_x, acc_y, pull_x * k_now, pull_y * k_now, step_ms)
    if next_spray_change(t_ms, *spray) >= wait:
        return wait
    # Toward the pull: how close each axis is to its next whole pixel.
    axes = [(acc * (1 if pull > 0 else -1), abs(pull))
            for acc, pull in ((acc_x, pull_x), (acc_y, pull_y)) if pull]

    def due(tau):
        moved = mult * spray_average(t_ms, t_ms + tau, *spray) * tau / step_ms
        return any(acc + pull * moved >= 0.5 for acc, pull in axes)

    # The pixel can come later than `wait` too (the pull getting weaker).
    hi = (MAX_PULL_WAIT_S + MIN_PULL_WAIT_S) * 1000.0
    if not axes or not due(hi):
        return hi
    lo = 0.0
    for _ in range(10):
        mid = (lo + hi) / 2.0
        if due(mid):
            hi = mid
        else:
            lo = mid
    return hi


def pull_sleep(wait_s):
    """How long to sleep while pulling when the next pixel is due in
    `wait_s` seconds: until just after it is due, so every pixel goes out
    on time, one at a time (below 1000 px/s), with no wakeups in between.
    Never longer than MAX_PULL_WAIT_S (hotkeys keep working) and never so
    that a sliver shorter than MIN_PULL_WAIT_S is left over."""
    if wait_s <= MAX_PULL_WAIT_S:
        return max(MIN_PULL_WAIT_S, wait_s + WAKE_MARGIN_S)
    return min(MAX_PULL_WAIT_S, wait_s - MIN_PULL_WAIT_S)


def pull_path(pull_x, pull_y, step_ms, seconds=1.0, tick_ms=1.0, fade_ms=0.0,
              late_pct=100.0, delay_ms=0.0, limit_ms=0.0, mult=1.0):
    """Where the cursor goes during a pull of `seconds`, one point per tick,
    starting at (0, 0). Jitter is left out (it is random)."""
    x = y = 0
    acc_x = acc_y = 0.0
    t = 0.0
    points = [(0, 0)]
    for _ in range(int(round(seconds * 1000.0 / tick_ms))):
        t += tick_ms
        k = mult * spray_average(t - tick_ms, t, delay_ms, fade_ms, late_pct, limit_ms)
        dx, dy, acc_x, acc_y = pull_tick(acc_x, acc_y, pull_x * k, pull_y * k, step_ms,
                                         tick_ms)
        x += dx
        y += dy
        points.append((x, y))
    return points


def preview_seconds(fade_ms, limit_ms=0.0):
    """Long enough to show the whole spray: 1 s, or 0.5 s past the end of
    the curve's ramp or the spray limit, whichever is later."""
    end = max(fade_ms + RAMP_MS if fade_ms > 0 else 0.0, limit_ms)
    if end <= 0:
        return 1.0
    return max(1.0, math.ceil(end / 100.0) / 10.0 + 0.5)


FIELDS = ("pull_x", "pull_y", "step_ms", "jitter", "fade_ms", "late_pct", "delay_ms",
          "limit_ms")
MAX_PROFILES = 5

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
)
DEFAULT_KEYS = {a: vk for a, _, vk in ACTIONS}
# Hotkeys added after settings.json had hotkeys. If an older file already
# uses one's default key, it gets the first of SPARE_KEYS that is free.
NEWER_ACTIONS = ("scope",)
SPARE_KEYS = (0x72, 0x71, 0x70, 0x2D, 0x24, 0x21, 0x23, 0x22, 0x13)
LOCK_KEYS = (m.VK_CAPITAL, 0x90, 0x91)  # Caps, Num, Scroll Lock: armed while the light is on
VK_ESCAPE = 0x1B
# Keys that can't be hotkeys: left/right mouse (they pull), Shift/Ctrl/Alt
# (used with other keys), Windows keys, and Esc (cancels choosing a key).
NOT_HOTKEYS = {0x01, 0x02, 0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5,
               0x5B, 0x5C, VK_ESCAPE}
CAPTURE_KEYS = tuple(vk for vk in range(0x03, 0xFF) if vk not in NOT_HOTKEYS - {VK_ESCAPE})

_KEY_NAMES = {
    0x03: "Break", 0x04: "Middle mouse", 0x05: "Mouse 4", 0x06: "Mouse 5",
    0x08: "Backspace", 0x09: "Tab", 0x0D: "Enter", 0x13: "Pause", 0x14: "Caps Lock",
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


class Settings:
    """Shared between the UI thread and the macro thread.

    Plain attribute reads/writes are atomic under the GIL, which is all
    this needs; `version` goes up on every change so the UI knows when a
    hotkey changed something and it should redraw.

    Settings live in named profiles (one per game, say). Every change goes
    into the active profile and is saved to settings.json shortly after.
    """

    def __init__(self):
        self.version = 0
        self.enabled = True
        self.on_top = False
        self.hud = True          # show hotkey changes on screen while playing
        self.tray = True         # minimizing hides the window to the system tray
        self.active = "Default"
        self.profiles = {}
        self.links = {}          # profile name -> game exe ("game.exe"), for auto switch
        self.keys = dict(DEFAULT_KEYS)
        # For every profile: sensitivity multiplier, scope in use, and the
        # pull multiplier for each scope.
        self.sens = 1.0
        self.scope = 0
        self.scope_mult = [1.0] * len(SCOPES)
        # Choosing a new key: the window sets `capturing` to an action, the
        # macro thread puts the next key pressed in `captured`.
        self.capturing = None
        self.captured = None
        self._defaults()
        self.profiles[self.active] = self._snapshot()
        self.dirty = False
        # Undo: a checkpoint is taken once changes settle (see App._tick).
        self.history = []
        self.committed = self._state()
        self.load_error = ""
        # Last hotkey change, for the on-screen display: (counter, text).
        self.notice = (0, "")

    def _state(self):
        return (self.active, self._snapshot())

    def say(self, text):
        self.notice = (self.notice[0] + 1, text)

    # --- values
    def _defaults(self):
        self.pull_x = 0.0  # 0 = no sideways movement at all
        self.pull_y = m.DEFAULT_PULL_Y
        self.step_ms = m.DEFAULT_STEP_MS
        self.jitter = False
        self.fade_ms = 0.0     # 0 = no curve
        self.late_pct = 100.0
        self.delay_ms = 0.0    # 0 = pull right away
        self.limit_ms = 0.0    # 0 = no limit

    def _snapshot(self):
        return {k: getattr(self, k) for k in FIELDS}

    def _apply(self, data):
        self.pull_x = float(data.get("pull_x", self.pull_x))
        self.pull_y = float(data.get("pull_y", self.pull_y))
        self.step_ms = float(data.get("step_ms", self.step_ms))
        self.jitter = bool(data.get("jitter", self.jitter))
        self.fade_ms = float(data.get("fade_ms", self.fade_ms))
        self.late_pct = float(data.get("late_pct", self.late_pct))
        self.delay_ms = float(data.get("delay_ms", self.delay_ms))
        self.limit_ms = float(data.get("limit_ms", self.limit_ms))
        self._clamp_all()

    def _clamp_all(self):
        self.pull_y = round(_clamp(self.pull_y, Y_MIN, Y_MAX), 2)
        self.pull_x = round(_clamp(self.pull_x, X_MIN, X_MAX), 2)
        self.step_ms = round(_clamp(self.step_ms, m.MIN_STEP_MS, m.MAX_STEP_MS), 0)
        self.fade_ms = round(_clamp(self.fade_ms, FADE_MIN, FADE_MAX), 0)
        self.late_pct = round(_clamp(self.late_pct, LATE_MIN, LATE_MAX), 0)
        self.delay_ms = round(_clamp(self.delay_ms, DELAY_MIN, DELAY_MAX), 0)
        self.limit_ms = round(_clamp(self.limit_ms, LIMIT_MIN, LIMIT_MAX), 0)

    def bump(self):
        self.version += 1
        self.dirty = True

    def reset(self):
        self._defaults()
        self.profiles[self.active] = self._snapshot()
        self.bump()

    def set(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)
        self._clamp_all()
        self.profiles[self.active] = self._snapshot()
        self.bump()

    # --- profiles
    def names(self):
        return list(self.profiles.keys())

    def use(self, name):
        if name in self.profiles:
            self.active = name
            self._apply(self.profiles[name])
            self.bump()

    def next_profile(self, step=1):
        names = self.names()
        if len(names) > 1:
            self.use(names[(names.index(self.active) + step) % len(names)])

    # --- undo
    def checkpoint(self):
        cur = self._state()
        if cur != self.committed:
            self.history.append(self.committed)
            del self.history[:-40]
            self.committed = cur

    def undo(self):
        self.checkpoint()
        while self.history:
            name, vals = self.history.pop()
            if name in self.profiles:
                self.active = name
                self._apply(vals)
                self.profiles[name] = self._snapshot()
                self.committed = self._state()
                self.bump()
                return True
        return False

    def add(self, name):
        name = name.strip()[:16]
        if not name or name in self.profiles or len(self.profiles) >= MAX_PROFILES:
            return False
        self.profiles[name] = self._snapshot()  # starts as a copy of the current one
        self.active = name
        self.bump()
        return True

    def rename(self, old, new):
        new = new.strip()[:16]
        if not new or new in self.profiles or old not in self.profiles:
            return False
        self.profiles = {(new if k == old else k): v for k, v in self.profiles.items()}
        if old in self.links:
            self.links[new] = self.links.pop(old)
        if self.active == old:
            self.active = new
        self.bump()
        return True

    def delete(self, name):
        if name not in self.profiles or len(self.profiles) <= 1:
            return False
        del self.profiles[name]
        self.links.pop(name, None)
        if self.active == name:
            self.use(self.names()[0])
        self.bump()
        return True

    # --- hotkeys
    def set_key(self, action, vk):
        """Give `action` the key `vk`. If another action had that key, the
        two swap, so no key ever does two things."""
        if action not in self.keys or not isinstance(vk, int) or vk in NOT_HOTKEYS \
                or not 0x03 <= vk <= 0xFE:
            return False
        old = self.keys[action]
        for other, key in self.keys.items():
            if key == vk and other != action:
                self.keys[other] = old
        self.keys[action] = vk
        self.bump()
        return True

    # --- multipliers for every profile
    def mult(self):
        """Sensitivity x the scope in use: what every pull is scaled by."""
        return self.sens * self.scope_mult[self.scope]

    def set_sens(self, v):
        self.sens = round(_clamp(float(v), MULT_MIN, MULT_MAX), 2)
        self.bump()

    def set_scope_mult(self, i, v):
        self.scope_mult[i] = round(_clamp(float(v), MULT_MIN, MULT_MAX), 2)
        self.bump()

    def next_scope(self, step=1):
        self.scope = (self.scope + step) % len(SCOPES)
        self.bump()

    @staticmethod
    def _clean_mult(v):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            return 1.0
        return round(_clamp(float(v), MULT_MIN, MULT_MAX), 2)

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
        # A hotkey the file doesn't have yet (added in a newer version) gets
        # a free key, so the saved ones are kept.
        for action in NEWER_ACTIONS:
            if action not in data:
                taken = {vk for a, vk in keys.items() if a != action}
                if keys[action] in taken:
                    free = [vk for vk in SPARE_KEYS if vk not in taken]
                    if not free:
                        return dict(DEFAULT_KEYS)
                    keys[action] = free[0]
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

    def link(self, name, exe):
        """Link profile `name` to a game. A game links to one profile only."""
        exe = self._exe_name(exe)
        if name not in self.profiles or exe in ("", ".exe"):
            return False
        self.links = {k: v for k, v in self.links.items() if v != exe}
        self.links[name] = exe
        self.bump()
        return True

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
                "fade_ms": 0.0, "late_pct": 100.0, "delay_ms": 0.0, "limit_ms": 0.0}
        for k in vals:
            if k in data:
                vals[k] = float(data[k])
                if not math.isfinite(vals[k]):
                    raise ValueError(f"{k} is not a number")
        if "sway" in data:  # made with the old swing version: start centred
            vals["pull_x"] = 0.0
        return {
            "pull_x": round(_clamp(vals["pull_x"], X_MIN, X_MAX), 2),
            "pull_y": round(_clamp(vals["pull_y"], Y_MIN, Y_MAX), 2),
            "step_ms": round(_clamp(vals["step_ms"], m.MIN_STEP_MS, m.MAX_STEP_MS), 0),
            "jitter": bool(data.get("jitter", False)),
            "fade_ms": round(_clamp(vals["fade_ms"], FADE_MIN, FADE_MAX), 0),
            "late_pct": round(_clamp(vals["late_pct"], LATE_MIN, LATE_MAX), 0),
            "delay_ms": round(_clamp(vals["delay_ms"], DELAY_MIN, DELAY_MAX), 0),
            "limit_ms": round(_clamp(vals["limit_ms"], LIMIT_MIN, LIMIT_MAX), 0),
        }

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
        try:
            if "profiles" in data:
                profiles = {str(k)[:16]: self._clean(v) for k, v in data["profiles"].items()}
                on_top = bool(data.get("on_top", False))
                hud = bool(data.get("hud", True))
            else:  # settings.json from the first version: one flat set of values
                profiles = {"Default": self._clean(data)}
                on_top, hud = self.on_top, self.hud
            active = data.get("active")
        except (TypeError, ValueError, AttributeError):
            self._keep_bad_file()
            return
        if profiles:
            self.profiles = dict(list(profiles.items())[:MAX_PROFILES])
        self.on_top, self.hud = on_top, hud
        if isinstance(data, dict):
            self.tray = bool(data.get("tray", True))
        self.keys = self._clean_keys(data.get("keys") if isinstance(data, dict) else None)
        if isinstance(data, dict):
            self.sens = self._clean_mult(data.get("sens", 1.0))
            scopes = data.get("scopes")
            scopes = scopes if isinstance(scopes, dict) else {}
            self.scope_mult = [self._clean_mult(scopes.get(n, 1.0)) for n in SCOPES]
            scope = data.get("scope")
            self.scope = SCOPES.index(scope) if scope in SCOPES else 0
        self.links = {}
        links = data.get("links") if isinstance(data, dict) else None
        if isinstance(links, dict):
            for name, exe in links.items():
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
        self.dirty = False
        tmp = SETTINGS_PATH + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"active": self.active, "on_top": self.on_top, "hud": self.hud,
                           "tray": self.tray, "sens": self.sens,
                           "scope": SCOPES[self.scope],
                           "scopes": dict(zip(SCOPES, self.scope_mult)),
                           "profiles": self.profiles, "links": self.links,
                           "keys": self.keys}, f, indent=2)
            os.replace(tmp, SETTINGS_PATH)
        except OSError:
            pass


# ------------------------------------------------------------ macro thread

class MacroWorker(threading.Thread):
    """The macro, running beside the window and reading `Settings`."""

    def __init__(self, settings):
        super().__init__(daemon=True)
        self.s = settings
        self.stop_event = threading.Event()
        # Read by the UI: armed (named after Caps Lock, the default arm key).
        arm = settings.keys["arm"]
        self.caps = m.is_toggled(arm) if arm in LOCK_KEYS else False
        self.pulling = False
        self.error = ""
        self.last_exe = None   # program in front at the last auto-switch check
        self.next_exe_check = 0.0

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
        elif action in ("slower", "faster"):
            s.set(step_ms=s.step_ms + (MS_STEP if action == "slower" else -MS_STEP))
            s.say(f"Interval  {s.step_ms:.0f} ms")

    def _capture(self, held):
        """While the window is waiting for a new key: report the first key
        that goes down (keys already held when it started don't count)."""
        for vk in CAPTURE_KEYS:
            now = m.is_pressed(vk)
            if now and not held.get(vk, True):
                self.s.captured = vk
                held[vk] = now
                return
            held[vk] = now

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

    def _loop(self):
        """Main loop.

        While pulling, it moves by (pull per step) x (time passed / step
        interval), rounded to whole pixels, and sleeps until the next pixel
        is due. That keeps the average speed exact whatever the step
        interval is, sends each pixel on time, never loses the part of a
        move that is over the 3 px safety cap (it is carried to the next
        move), and never moves after a button is released (the buttons are
        read right before every move). Armed, it watches the buttons every
        millisecond; hotkeys are read every 4 ms, so no tap is missed.
        """
        down = {}
        held = None  # key states while choosing a new key
        acc_x = acc_y = 0.0
        last = None
        pull_ms = 0.0  # how long this pull has lasted, for the curve
        jitter_ms = 0.0
        next_jitter = 0.0
        blocked = False
        next_keys = 0.0
        while not self.stop_event.is_set():
            t = time.perf_counter()
            if t >= next_keys:
                next_keys = t + KEY_POLL_S
                held = self._poll_keys(down, held)
            active = (
                self.s.enabled
                and self.caps
                and m.is_pressed(m.VK_RBUTTON)
                and m.is_pressed(m.VK_LBUTTON)
            )
            self.pulling = active

            if not active:
                acc_x = acc_y = 0.0
                last = None
                pull_ms = 0.0
                jitter_ms = 0.0
                time.sleep(ARMED_POLL_S if self.caps else STANDBY_POLL_S)
                continue

            if last is None:  # just started pulling
                last = t
                next_jitter = self.s.step_ms * random.randint(5, 15)
            dt_ms = min((t - last) * 1000.0, 50.0)  # ignore stalls (sleep, lag)
            last = t

            step = self.s.step_ms
            pull_ms += dt_ms
            s = self.s
            spray = (s.delay_ms, s.fade_ms, s.late_pct, s.limit_ms)
            mult = s.mult()
            k = mult * spray_average(pull_ms - dt_ms, pull_ms, *spray)
            sx, sy, acc_x, acc_y = pull_tick(acc_x, acc_y, s.pull_x * k, s.pull_y * k,
                                             step, dt_ms)
            k_now = mult * spray_scale(pull_ms, *spray)  # strength from here on

            if self.s.jitter and k_now > 0:  # not during the start delay or after a stop
                jitter_ms += dt_ms
                if jitter_ms >= next_jitter:
                    jitter_ms = 0.0
                    next_jitter = step * random.randint(5, 15)
                    sx += random.choice((-1, 1))

            if sx or sy:
                try:
                    m.move_rel(sx, sy)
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
            wait = spray_pixel_wait(acc_x, acc_y, s.pull_x, s.pull_y, step, mult, pull_ms,
                                    spray)
            time.sleep(pull_sleep(wait / 1000.0))

    def _poll_keys(self, down, held):
        """Hotkeys, choosing a new key, auto switch and the arm key.
        Returns the key states kept while choosing a key (or None)."""
        keys = self.s.keys
        capturing = self.s.capturing is not None and self.s.captured is None
        if capturing:
            if held is None:
                held = {}
                for vk in CAPTURE_KEYS:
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

        H = 944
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

        # ---- profiles card
        py1, py2 = 224, 304
        card(c, x1, py1, x2, py2)
        c.create_text(x1 + 20, py1 + 16, text="Profiles", anchor="nw", fill=TEXT,
                      font=(FONT, 12, "bold"))
        self.hint_profiles = c.create_text(x2 - 20, py1 + 19, text="", anchor="ne",
                                           fill=MUTED, font=(FONT, 8))
        self.chip_area = (x1 + 18, py1 + 44, x2 - 18)

        # ---- pull settings card
        sy1 = py2 + 16
        sy2 = sy1 + 312
        card(c, x1, sy1, x2, sy2)
        c.create_text(x1 + 20, sy1 + 18, text="Pull settings", anchor="nw", fill=TEXT,
                      font=(FONT, 12, "bold"))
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
            ry += 64
        # ---- live preview of one second of pulling
        self.preview_title = c.create_text(x1 + 20, sy2 - 62, text="", anchor="w",
                                           fill=TEXT, font=(FONT, 9, "bold"))
        self.rate = c.create_text(x1 + 20, sy2 - 46, text="", anchor="nw", fill=MUTED,
                                  font=(FONT, 9))
        self.preview_box = (x2 - 20 - 150, sy2 - 76, x2 - 20, sy2 - 14)
        round_rect(c, *self.preview_box, 10, fill="#f6f7fb", outline=CARD_EDGE)

        # ---- spray card: start delay, curve, limit (two columns)
        cy1 = sy2 + 16
        cy2 = cy1 + 146
        card(c, x1, cy1, x2, cy2)
        c.create_text(x1 + 20, cy1 + 18, text="Spray", anchor="nw", fill=TEXT,
                      font=(FONT, 12, "bold"))
        c.create_text(x2 - 20, cy1 + 21, text="how the pull changes while you fire",
                      anchor="ne", fill=MUTED, font=(FONT, 8))
        spray = [
            ("Start delay", DELAY_MIN, DELAY_MAX, DELAY_STEP, self._on_delay),
            ("Stop after", LIMIT_MIN, LIMIT_MAX, LIMIT_STEP, self._on_limit),
            ("Change after", FADE_MIN, FADE_MAX, FADE_STEP, self._on_fade),
            ("Then pull at", LATE_MIN, LATE_MAX, LATE_STEP, self._on_late),
        ]
        mid = (x1 + x2) / 2
        cols = ((x1 + 20, mid - 10), (mid + 10, x2 - 20))
        for j, (label, lo, hi, res, cmd) in enumerate(spray):
            i = len(self.values)
            lx, rx = cols[j % 2]
            ry = cy1 + 54 + 52 * (j // 2)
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

    # --- profile chips
    def _draw_chips(self):
        c, s = self.c, self.s
        c.delete("chip")
        x0, y, xmax = self.chip_area
        names = s.names()
        show_add = len(names) < MAX_PROFILES
        for limit in (16, 14, 12, 10, 9, 8, 7, 6, 5):
            items = []
            x = x0
            for n in names:
                label = n if len(n) <= limit else n[:limit - 1] + "\u2026"
                t = c.create_text(0, 0, text=label, font=(FONT, 9, "bold"), tags="chip")
                w = c.bbox(t)[2] - c.bbox(t)[0] + 26 + (10 if n in s.links else 0)
                c.delete(t)
                items.append((n, label, x, w))
                x += w + 8
            if x + (34 if show_add else 0) <= xmax + 8:
                break
        for i, (n, label, x, w) in enumerate(items):
            tag = f"chip{i}"
            on = n == s.active
            round_rect(c, x, y, x + w, y + 28, 14, fill=ACCENT if on else "#f1f2f8",
                       outline="", tags=("chip", tag))
            tx = x + w / 2
            if n in s.links:  # green dot = switches by itself when its game is in front
                tx += 5
                c.create_oval(x + 11, y + 11, x + 17, y + 17, fill=GREEN, outline="",
                              tags=("chip", tag))
            c.create_text(tx, y + 14, text=label, fill="white" if on else TEXT,
                          font=(FONT, 9, "bold"), tags=("chip", tag))
            self._clickable(tag, lambda n=n: self.s.use(n))
            c.tag_bind(tag, "<Button-3>", lambda e, n=n: self._chip_menu(e, n))
        if show_add:
            x = items[-1][2] + items[-1][3] + 8 if items else x0
            round_rect(c, x, y, x + 28, y + 28, 14, fill=CARD, outline=ACCENT,
                       tags=("chip", "chipadd"))
            c.create_text(x + 14, y + 13, text="+", fill=ACCENT, font=(FONT, 12, "bold"),
                          tags=("chip", "chipadd"))
            self._clickable("chipadd", self._add_profile)

    def _ask(self, title, prompt, initial=""):
        return simpledialog.askstring(title, prompt, initialvalue=initial, parent=self.root)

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
        return (s.pull_y, s.pull_x, s.step_ms, s.delay_ms, s.limit_ms, s.fade_ms, s.late_pct)

    def _on_delay(self, v):
        self.s.set(delay_ms=v)

    def _on_limit(self, v):
        self.s.set(limit_ms=v)

    def _on_fade(self, v):
        self.s.set(fade_ms=v)

    def _on_late(self, v):
        self.s.set(late_pct=v)

    def _on_jitter(self, v):
        self.s.set(jitter=v)

    def _on_reset(self):
        self.s.reset()

    # --- live preview
    def _draw_preview(self):
        """Draw the path of a pull with the current values (1 s, or longer to
        show the whole curve), scaled to fit the box. Dots mark every 100 ms,
        so spacing shows the speed."""
        c, s = self.c, self.s
        c.delete("preview")
        bx1, by1, bx2, by2 = self.preview_box
        secs = preview_seconds(s.fade_ms, s.limit_ms)
        c.itemconfig(self.preview_title, text=f"Preview  \u00b7  {secs:g} s pull")
        pts = pull_path(s.pull_x, s.pull_y, s.step_ms, seconds=secs, fade_ms=s.fade_ms,
                        late_pct=s.late_pct, delay_ms=s.delay_ms, limit_ms=s.limit_ms,
                        mult=s.mult())
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        if w == 0 and h == 0:
            cx, cy = (bx1 + bx2) / 2, (by1 + by2) / 2
            c.create_oval(cx - 4, cy - 4, cx + 4, cy + 4, fill=MUTED, outline="", tags="preview")
            c.create_text(cx, by2 - 9, text="no movement", fill=MUTED, font=(FONT, 7),
                          tags="preview")
            return
        pad = 10
        scale = min((bx2 - bx1 - 2 * pad) / max(w, 1), (by2 - by1 - 2 * pad) / max(h, 1))
        ox = (bx1 + bx2) / 2 - (min(xs) + w / 2) * scale
        oy = (by1 + by2) / 2 - (min(ys) + h / 2) * scale

        def at(p):
            return ox + p[0] * scale, oy + p[1] * scale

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
        c.create_text(bx2 - 6, by1 + 4, text=f"{dist:.0f} px", anchor="ne", fill=MUTED,
                      font=(FONT, 7), tags="preview")

    # --- hotkeys shown in the window
    def _draw_key_hints(self):
        c, k = self.c, self.s.keys
        name = {a: key_name(vk) for a, vk in k.items()}
        c.itemconfig(self.hint_profiles,
                     text=f"{name['next_profile']} / Shift+{name['next_profile']}"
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

    # --- settings window (hotkeys)
    def _open_settings(self):
        if self.settings_win is not None and self.settings_win.winfo_exists():
            self.settings_win.lift()
            self.settings_win.focus_force()
            return
        d = self.settings_win = tk.Toplevel(self.root)
        d.title("Settings")
        d.configure(bg=CARD, padx=18, pady=14)
        d.resizable(False, False)
        d.transient(self.root)
        if self.s.on_top:
            d.attributes("-topmost", True)
        d.protocol("WM_DELETE_WINDOW", self._close_settings)
        d.bind("<Escape>", lambda e: self.s.capturing is None and self._close_settings())
        tk.Label(d, text="Hotkeys", bg=CARD, fg=TEXT, font=(FONT, 12, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w")
        tk.Label(d, text="Click a key, then press the new one (Esc cancels).\n"
                         "Mouse buttons 3, 4 and 5 work too. Picking a key that is\n"
                         "already used swaps the two.",
                 bg=CARD, fg=MUTED, font=(FONT, 8), justify="left").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(0, 8))
        self.key_buttons = {}
        for i, (action, label, _vk) in enumerate(ACTIONS):
            tk.Label(d, text=label, bg=CARD, fg=TEXT, font=(FONT, 10)).grid(
                row=i + 2, column=0, sticky="w", pady=2)
            b = tk.Button(d, width=16, font=(FONT, 9, "bold"), relief="groove",
                          command=lambda a=action: self._choose_key(a))
            b.grid(row=i + 2, column=1, sticky="e", padx=(16, 0), pady=2)
            self.key_buttons[action] = b
        self.settings_row = len(ACTIONS) + 2
        tk.Button(d, text="Reset hotkeys", command=self.s.reset_keys).grid(
            row=self.settings_row, column=0, sticky="w", pady=(10, 0))
        row = self.settings_row + 1
        tk.Label(d, text="Aim", bg=CARD, fg=TEXT, font=(FONT, 12, "bold")).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(16, 0))
        tk.Label(d, text="These scale the pull of every profile. Changed your in-game\n"
                         "sensitivity to half? Set the multiplier to 2. Scopes: the pull\n"
                         "for each zoom, switched with the scope hotkey.",
                 bg=CARD, fg=MUTED, font=(FONT, 8), justify="left").grid(
            row=row + 1, column=0, columnspan=2, sticky="w", pady=(0, 6))
        self.mult_boxes = []
        entries = [("Sensitivity multiplier", lambda: self.s.sens, self.s.set_sens)]
        for i, name in enumerate(SCOPES):
            entries.append((f"Scope {name}", lambda i=i: self.s.scope_mult[i],
                            lambda v, i=i: self.s.set_scope_mult(i, v)))
        for k, (label, get, put) in enumerate(entries):
            tk.Label(d, text=label, bg=CARD, fg=TEXT, font=(FONT, 10)).grid(
                row=row + 2 + k, column=0, sticky="w", pady=2)
            var = tk.StringVar(value=f"{get():.2f}")
            box = tk.Spinbox(d, from_=MULT_MIN, to=MULT_MAX, increment=MULT_STEP, width=8,
                             textvariable=var, font=(FONT, 10), justify="right",
                             format="%.2f")
            box.grid(row=row + 2 + k, column=1, sticky="e", padx=(16, 0), pady=2)
            apply = lambda e=None, var=var, get=get, put=put: self._apply_mult(var, get, put)
            box.config(command=apply)
            box.bind("<Return>", apply)
            box.bind("<FocusOut>", apply)
            self.mult_boxes.append((var, get, put))
        row += 2 + len(entries)
        tk.Label(d, text="Window", bg=CARD, fg=TEXT, font=(FONT, 12, "bold")).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(16, 4))
        self.tray_var = tk.BooleanVar(value=self.s.tray)
        tk.Checkbutton(d, text="Minimize to the system tray (click the tray icon to bring it back)",
                       variable=self.tray_var, command=self._on_tray_option, bg=CARD,
                       activebackground=CARD, font=(FONT, 9)).grid(
            row=row + 1, column=0, columnspan=2, sticky="w")
        self._refresh_settings()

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
            c.itemconfig(self.values[5], text=f"{s.fade_ms:.0f} ms" if s.fade_ms else "off")
            c.itemconfig(self.values[6], text=f"{s.late_pct:.0f}%")
            per_s = 1000.0 / s.step_ms * s.mult()
            c.itemconfig(self.rate, text=f"About {s.pull_y * per_s:.1f} px/s down\n"
                                         f"{_lr_rate(s.pull_x * per_s)}")
            self._draw_preview()
            self.jitter.set(s.jitter)
            self.enable.set(s.enabled)
            key = (tuple(s.names()), s.active, tuple(sorted(s.links.items())))
            if key != self.chip_key:
                self.chip_key = key
                self._draw_chips()
            c.itemconfig(self.hero_label, text=f"STATUS  \u00b7  {s.active.upper()}  \u00b7  "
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

        # Save (and take an undo checkpoint) shortly after the last change,
        # not on every slider pixel.
        if s.dirty and time.monotonic() - self.last_change > 0.8:
            s.checkpoint()
            s.save()

        if s.captured is not None:
            vk, action = s.captured, s.capturing
            s.captured = s.capturing = None
            if vk != VK_ESCAPE and action:
                s.set_key(action, vk)
            self._refresh_settings()

        n, text = s.notice
        if n != self.seen_notice:
            self.seen_notice = n
            if s.hud:
                self.hud.show(text)

        if not s.enabled:
            state = ("Off", "OFF", MUTED, "Macro is switched off")
        elif w.pulling:
            state = ("Pulling", "PULLING", GREEN, "Holding both buttons")
        elif w.caps:
            state = ("Armed", "ARMED", AMBER, "Hold right + left click to pull")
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
