"""The real mouse's movement (Windows raw input), for recording a pattern.

Games hide the cursor and keep it in the middle of the screen, so where
the cursor is says nothing. Raw input reports what the mouse itself sends,
in counts, even while the game is in front. Moves that programs make
(SendInput, this macro's pull) are left out, and so are absolute moves
(pen tablets, remote desktop).

A thread owns a hidden window that Windows sends the input to, and keeps
(time, dx, dy) for every report. Start it when recording is armed and stop
it when done: at 1000 reports a second it is not free.
"""

import collections
import ctypes
import threading
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WM_INPUT = 0x00FF
WM_QUIT = 0x0012
RID_INPUT = 0x10000003
RIM_TYPEMOUSE = 0
RIDEV_REMOVE = 0x00000001
RIDEV_INPUTSINK = 0x00000100   # also while another program is in front
MOUSE_MOVE_ABSOLUTE = 0x01
HID_USAGE_PAGE_GENERIC = 0x01
HID_USAGE_GENERIC_MOUSE = 0x02
MAX_SAMPLES = 60000            # 7.5 s at 8000 reports a second


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", ctypes.c_uint16), ("usUsage", ctypes.c_uint16),
                ("dwFlags", ctypes.c_uint32), ("hwndTarget", ctypes.c_void_p)]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [("dwType", ctypes.c_uint32), ("dwSize", ctypes.c_uint32),
                ("hDevice", ctypes.c_void_p), ("wParam", ctypes.c_size_t)]


class RAWMOUSE(ctypes.Structure):
    _fields_ = [("usFlags", ctypes.c_uint16),
                ("ulButtons", ctypes.c_uint32),   # union of buttons; 4-byte aligned
                ("ulRawButtons", ctypes.c_uint32),
                ("lLastX", ctypes.c_int32), ("lLastY", ctypes.c_int32),
                ("ulExtraInformation", ctypes.c_uint32)]


class RAWINPUT(ctypes.Structure):
    _fields_ = [("header", RAWINPUTHEADER), ("mouse", RAWMOUSE)]


user32.RegisterRawInputDevices.argtypes = [ctypes.POINTER(RAWINPUTDEVICE), wintypes.UINT,
                                           wintypes.UINT]
user32.RegisterRawInputDevices.restype = wintypes.BOOL
user32.GetRawInputData.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p,
                                   ctypes.POINTER(wintypes.UINT), wintypes.UINT]
user32.GetRawInputData.restype = wintypes.UINT
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                   wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                   wintypes.HINSTANCE, wintypes.LPVOID]
user32.CreateWindowExW.restype = wintypes.HWND
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT,
                               wintypes.UINT]
user32.GetMessageW.restype = wintypes.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM,
                                      wintypes.LPARAM]
user32.PostThreadMessageW.restype = wintypes.BOOL
kernel32.GetCurrentThreadId.restype = wintypes.DWORD


def _last_error():
    return ctypes.get_last_error() if hasattr(ctypes, "get_last_error") else 0


def mouse_move(raw):
    """(dx, dy) counts of one raw input report, or None if it isn't a move
    of a real mouse (a program's move, or an absolute position)."""
    if raw.header.dwType != RIM_TYPEMOUSE or not raw.header.hDevice:
        return None
    if raw.mouse.usFlags & MOUSE_MOVE_ABSOLUTE:
        return None
    if not raw.mouse.lLastX and not raw.mouse.lLastY:
        return None  # a button or the wheel
    return raw.mouse.lLastX, raw.mouse.lLastY


class RawMouse:
    """Keeps every move of the real mouse while running."""

    def __init__(self):
        self.lock = threading.Lock()
        self.samples = collections.deque(maxlen=MAX_SAMPLES)
        self.error = ""
        self._thread = None
        self._tid = 0
        self._ready = threading.Event()

    def start(self, timeout=1.0):
        """Start listening. False (and `error` says why) if Windows refused."""
        if self._thread is not None:
            return not self.error
        self.error = ""
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout):
            self.error = "raw input did not start"
        if self.error:
            self.stop()
            return False
        return True

    def stop(self):
        thread, self._thread = self._thread, None
        if thread is None:
            return
        if self._tid:
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
        thread.join(timeout=1.0)

    def clear(self):
        with self.lock:
            self.samples.clear()

    def since(self, t0, t1=float("inf")):
        """[(seconds after t0, dx, dy)] for every move from t0 to t1
        (time.perf_counter() times)."""
        with self.lock:
            return [(t - t0, dx, dy) for t, dx, dy in self.samples if t0 <= t < t1]

    def add(self, t, dx, dy):
        with self.lock:
            self.samples.append((t, dx, dy))

    def _run(self):
        self._tid = kernel32.GetCurrentThreadId()
        # A plain hidden window (never shown): Windows sends the input to it.
        hwnd = user32.CreateWindowExW(0, "STATIC", "Attack Shark raw mouse", 0, 0, 0, 0, 0,
                                      None, None, None, None)
        if not hwnd:
            self.error = f"no window for raw input (Windows error {_last_error()})"
            self._ready.set()
            return
        dev = RAWINPUTDEVICE(HID_USAGE_PAGE_GENERIC, HID_USAGE_GENERIC_MOUSE,
                             RIDEV_INPUTSINK, hwnd)
        if not user32.RegisterRawInputDevices(ctypes.byref(dev), 1, ctypes.sizeof(dev)):
            self.error = f"raw input refused (Windows error {_last_error()})"
            user32.DestroyWindow(hwnd)
            self._ready.set()
            return
        self._ready.set()
        raw = RAWINPUT()
        header = ctypes.sizeof(RAWINPUTHEADER)
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_INPUT:
                    t = time.perf_counter()
                    size = wintypes.UINT(ctypes.sizeof(raw))
                    got = user32.GetRawInputData(msg.lParam, RID_INPUT, ctypes.byref(raw),
                                                 ctypes.byref(size), header)
                    if got != 0xFFFFFFFF and got >= ctypes.sizeof(raw):
                        move = mouse_move(raw)
                        if move:
                            self.add(t, *move)
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))  # lets Windows free the input
        finally:
            dev = RAWINPUTDEVICE(HID_USAGE_PAGE_GENERIC, HID_USAGE_GENERIC_MOUSE,
                                 RIDEV_REMOVE, None)
            user32.RegisterRawInputDevices(ctypes.byref(dev), 1, ctypes.sizeof(dev))
            user32.DestroyWindow(hwnd)
            self._tid = 0
