import ctypes
import random
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
winmm = ctypes.WinDLL("winmm", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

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

CREATE_WAITABLE_TIMER_MANUAL_RESET = 0x00000001
CREATE_WAITABLE_TIMER_HIGH_RESOLUTION = 0x00000002
TIMER_ALL_ACCESS = 0x1F0003

# Hard safety: never move more than this many pixels in a single step.
MAX_STEP = 3

# Defaults (tuned to be gentle: ~0.5px every 100ms = ~5px/sec).
DEFAULT_PULL_X = -0.25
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


kernel32.CreateWaitableTimerExW.restype = wintypes.HANDLE
kernel32.CreateWaitableTimerExW.argtypes = [
    wintypes.LPVOID,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
]
kernel32.SetWaitableTimer.restype = wintypes.BOOL
kernel32.SetWaitableTimer.argtypes = [
    wintypes.HANDLE,
    ctypes.POINTER(ctypes.c_longlong),
    wintypes.LONG,
    wintypes.LPVOID,
    wintypes.LPVOID,
    wintypes.BOOL,
]
kernel32.WaitForSingleObject.restype = wintypes.DWORD
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

_SINGLE_INPUT = (INPUT * 1)()
_INPUT_SIZE = ctypes.sizeof(INPUT)
_HIGH_RES_TIMER = kernel32.CreateWaitableTimerExW(
    None,
    None,
    CREATE_WAITABLE_TIMER_MANUAL_RESET | CREATE_WAITABLE_TIMER_HIGH_RESOLUTION,
    TIMER_ALL_ACCESS,
)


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


def precise_sleep(ms: float) -> None:
    """Sleep for the given number of MILLISECONDS (not seconds)."""
    target = time.perf_counter() + (ms / 1000.0)
    if _HIGH_RES_TIMER and ms >= 2.0:
        due = ctypes.c_longlong(-int((ms - 0.6) * 10000))
        if due.value < 0 and kernel32.SetWaitableTimer(_HIGH_RES_TIMER, ctypes.byref(due), 0, None, None, False):
            # Wait for the timer itself; a short timeout here meant spinning
            # the CPU for the rest of any step longer than 100 ms.
            kernel32.WaitForSingleObject(_HIGH_RES_TIMER, int(ms) + 100)
    while time.perf_counter() < target:
        pass


def print_settings(pull_x: float, pull_y: float, jitter: bool, step_ms: float) -> None:
    rate_x = pull_x * (1000.0 / step_ms)
    rate_y = pull_y * (1000.0 / step_ms)
    print(
        f"[Settings: X={pull_x:+.2f} | Y={pull_y:.2f} | Step={step_ms:.0f}ms "
        f"| ~{rate_x:+.1f}/{rate_y:+.1f} px/s | Jitter={'ON' if jitter else 'OFF'}]"
    )


def main() -> None:
    winmm.timeBeginPeriod(1)
    pull_x = DEFAULT_PULL_X
    pull_y = DEFAULT_PULL_Y
    step_ms = DEFAULT_STEP_MS
    jitter = False
    acc_x = 0.0
    acc_y = 0.0
    jitter_ticks = 0

    (
        f5_down,
        f6_down,
        f7_down,
        f8_down,
        f9_down,
        f10_down,
        f11_down,
        f12_down,
    ) = (False,) * 8
    last_caps = None
    warned = False

    print(f"Attack Shark Macro active | Admin: {'YES' if is_admin() else 'NO'}")
    print("Toggle Caps Lock ON, then hold Right Click + Left Click.")
    print("Controls:")
    print("  F7 / F8   = Vertical pull weaker / stronger (Y, 0.25 steps)")
    print("  F9 / F10  = Horizontal pull left / right (X, 0.25 steps)")
    print("  F11 / F12 = Pull slower / faster (step interval, 10ms steps)")
    print("  F6        = Toggle horizontal jitter ON/OFF")
    print("  F5        = Reset to defaults")
    print_settings(pull_x, pull_y, jitter, step_ms)
    print("Close this window or press Ctrl+C to stop.\n")

    try:
        while True:
            f5 = is_pressed(VK_F5)
            if f5 and not f5_down:
                pull_x, pull_y, step_ms, jitter = (
                    DEFAULT_PULL_X,
                    DEFAULT_PULL_Y,
                    DEFAULT_STEP_MS,
                    False,
                )
                acc_x = acc_y = 0.0
                print_settings(pull_x, pull_y, jitter, step_ms)
            f5_down = f5

            f6 = is_pressed(VK_F6)
            if f6 and not f6_down:
                jitter = not jitter
                print_settings(pull_x, pull_y, jitter, step_ms)
            f6_down = f6

            f7 = is_pressed(VK_F7)
            if f7 and not f7_down and pull_y > 0:
                pull_y = round(max(0.0, pull_y - 0.25), 2)
                print_settings(pull_x, pull_y, jitter, step_ms)
            f7_down = f7

            f8 = is_pressed(VK_F8)
            if f8 and not f8_down and pull_y < 10:
                pull_y = round(min(10.0, pull_y + 0.25), 2)
                print_settings(pull_x, pull_y, jitter, step_ms)
            f8_down = f8

            f9 = is_pressed(VK_F9)
            if f9 and not f9_down and pull_x > -10:
                pull_x = round(max(-10.0, pull_x - 0.25), 2)
                print_settings(pull_x, pull_y, jitter, step_ms)
            f9_down = f9

            f10 = is_pressed(VK_F10)
            if f10 and not f10_down and pull_x < 10:
                pull_x = round(min(10.0, pull_x + 0.25), 2)
                print_settings(pull_x, pull_y, jitter, step_ms)
            f10_down = f10

            f11 = is_pressed(VK_F11)
            if f11 and not f11_down and step_ms < MAX_STEP_MS:
                step_ms = round(min(MAX_STEP_MS, step_ms + 10.0), 0)
                print_settings(pull_x, pull_y, jitter, step_ms)
            f11_down = f11

            f12 = is_pressed(VK_F12)
            if f12 and not f12_down and step_ms > MIN_STEP_MS:
                step_ms = round(max(MIN_STEP_MS, step_ms - 10.0), 0)
                print_settings(pull_x, pull_y, jitter, step_ms)
            f12_down = f12

            caps = is_capslock_on()
            if caps != last_caps:
                print(f"[Caps Lock: {'ON - Armed' if caps else 'OFF - Standby'}]")
                last_caps = caps
                warned = False

            if caps and is_pressed(VK_RBUTTON) and is_pressed(VK_LBUTTON):
                try:
                    precise_sleep(step_ms)
                    # Let go during the wait? Then don't move (up to a whole
                    # step after release, which is a full second at 1000 ms).
                    if not (is_pressed(VK_RBUTTON) and is_pressed(VK_LBUTTON)):
                        continue
                    # Accumulate fractional pull so sub-1 strengths still work.
                    acc_x += pull_x
                    acc_y += pull_y
                    sx = int(acc_x)
                    sy = int(acc_y)
                    acc_x -= sx
                    acc_y -= sy
                    if jitter:
                        jitter_ticks += 1
                        if jitter_ticks >= random.randint(5, 15):
                            jitter_ticks = 0
                            sx += random.choice((-1, 1))
                    move_rel(sx, sy)
                    warned = False
                except PermissionError as exc:
                    if not warned:
                        print(f"[ERROR] {exc}")
                        warned = True
                    time.sleep(0.05)
            else:
                acc_x = acc_y = 0.0
                jitter_ticks = 0
                time.sleep(0.004 if caps else 0.015)
    except KeyboardInterrupt:
        print("\nMacro stopped.")
    finally:
        if _HIGH_RES_TIMER:
            kernel32.CloseHandle(_HIGH_RES_TIMER)
        winmm.timeEndPeriod(1)


if __name__ == "__main__":
    main()
