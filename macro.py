"""Windows helpers used by the window (ui.py): key state, mouse moves, limits.

The old console version (main loop, F-key prints) was removed; ui.py runs
the pull loop itself.
"""

import ctypes
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
winmm = ctypes.WinDLL("winmm", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

VK_LBUTTON = 0x01
VK_RBUTTON = 0x02
VK_CAPITAL = 0x14
VK_F5 = 0x74
VK_F6 = 0x75
VK_F7 = 0x76
VK_F8 = 0x77
VK_F9 = 0x78
VK_F10 = 0x79
VK_F11 = 0x7A
VK_F12 = 0x7B

INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001

# Hard safety: never move more than this many pixels in a single step.
MAX_STEP = 3

# Defaults (tuned to be gentle: ~0.5px every 100ms = ~5px/sec).
DEFAULT_PULL_Y = 0.5
DEFAULT_STEP_MS = 100.0
MIN_STEP_MS = 10.0
MAX_STEP_MS = 1000.0


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUT_UNION),
    ]


_SINGLE_INPUT = (INPUT * 1)()
_INPUT_SIZE = ctypes.sizeof(INPUT)


def is_admin() -> bool:
    try:
        return bool(shell32.IsUserAnAdmin())
    except Exception:
        return False


def is_pressed(vk: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def is_capslock_on() -> bool:
    return bool(user32.GetKeyState(VK_CAPITAL) & 0x0001)


def move_rel(dx: int, dy: int) -> None:
    if dx == 0 and dy == 0:
        return
    # Safety clamp so a bug or bad setting can never fling the view.
    dx = max(-MAX_STEP, min(MAX_STEP, dx))
    dy = max(-MAX_STEP, min(MAX_STEP, dy))
    _SINGLE_INPUT[0].type = INPUT_MOUSE
    _SINGLE_INPUT[0].union.mi.dx = dx
    _SINGLE_INPUT[0].union.mi.dy = dy
    _SINGLE_INPUT[0].union.mi.dwFlags = MOUSEEVENTF_MOVE
    ctypes.set_last_error(0)
    if user32.SendInput(1, _SINGLE_INPUT, _INPUT_SIZE) == 0:
        raise PermissionError(f"SendInput blocked (Windows error {ctypes.get_last_error()})")
