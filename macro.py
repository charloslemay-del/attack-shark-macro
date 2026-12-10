"""Windows helpers used by the window (ui.py): key state, mouse moves, limits.

The old console version (main loop, F-key prints) was removed; ui.py runs
the pull loop itself.
"""

import ctypes
import threading
import time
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

# Most pixels per move at normal speeds. Fast pulls may move more at once
# (ui.move_cap: what the pull covers in a few ms), never more than MAX_MOVE.
MAX_STEP = 3
# Hard safety: never move more than this many pixels in a single move.
MAX_MOVE = 50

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
    dx = max(-MAX_MOVE, min(MAX_MOVE, dx))
    dy = max(-MAX_MOVE, min(MAX_MOVE, dy))
    _SINGLE_INPUT[0].type = INPUT_MOUSE
    _SINGLE_INPUT[0].union.mi.dx = dx
    _SINGLE_INPUT[0].union.mi.dy = dy
    _SINGLE_INPUT[0].union.mi.dwFlags = MOUSEEVENTF_MOVE
    ctypes.set_last_error(0)
    if user32.SendInput(1, _SINGLE_INPUT, _INPUT_SIZE) == 0:
        raise PermissionError(f"SendInput blocked (Windows error {ctypes.get_last_error()})")


try:
    import winsound
except ImportError:  # not Windows
    winsound = None


def beep(*tones) -> None:
    """Play (Hz, ms) tones one after another (Hz 0: a pause), on a thread
    of their own: you hear what the macro is doing while the game is in
    front."""
    if winsound is None or not tones:
        return

    def play():
        for hz, ms in tones:
            try:
                if hz:
                    winsound.Beep(hz, ms)
                else:
                    time.sleep(ms / 1000.0)
            except RuntimeError:
                pass

    threading.Thread(target=play, daemon=True).start()


def is_toggled(vk: int) -> bool:
    """On/off state of a lock key (Caps Lock, Num Lock, Scroll Lock)."""
    return bool(user32.GetKeyState(vk) & 0x0001)


# ------------------------------------------------ which program is in front

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetWindow.restype = wintypes.HWND
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

_ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def window_exe(hwnd) -> str:
    """File name (e.g. 'game.exe', lower case) of the program that owns a
    window, or '' if Windows won't say."""
    if not hwnd:
        return ""
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return ""
        return buf.value.replace("/", "\\").rsplit("\\", 1)[-1].lower()
    finally:
        kernel32.CloseHandle(handle)


def foreground_exe() -> str:
    """Program of the window you are using right now ('' if unknown)."""
    return window_exe(user32.GetForegroundWindow())


def foreground_is_own() -> bool:
    """True if the window in front is this program's own (its window, or a
    dialog of it), so a click there is meant for it, not the game."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return False
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value == kernel32.GetCurrentProcessId()


def open_window_exes() -> list:
    """Programs that have a visible, titled main window, sorted, no repeats."""
    found = set()
    GW_OWNER = 4

    def visit(hwnd, _lparam):
        if (user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0
                and not user32.GetWindow(hwnd, GW_OWNER)):
            name = window_exe(hwnd)
            if name:
                found.add(name)
        return True

    user32.EnumWindows(_ENUM_PROC(visit), 0)
    return sorted(found)


# ------------------------------------------------------------ scheduling

THREAD_PRIORITY_TIME_CRITICAL = 15
kernel32.GetCurrentThread.restype = wintypes.HANDLE
kernel32.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
kernel32.GetThreadPriority.argtypes = [wintypes.HANDLE]
kernel32.GetThreadPriority.restype = ctypes.c_int


def raise_thread_priority() -> bool:
    """Run the calling thread above every normal program's threads, so a
    game using all CPU cores can't make it wake up late. Safe because the
    pull loop sleeps between moves and uses about 1% of one core."""
    return bool(kernel32.SetThreadPriority(kernel32.GetCurrentThread(),
                                           THREAD_PRIORITY_TIME_CRITICAL))
