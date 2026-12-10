"""Lets macro.py and ui.py be imported on a machine without Windows.

On Windows this does nothing and the real user32/kernel32 are used (the
tests still patch out anything that would read keys or move the mouse).
Elsewhere every Windows API call returns 0: no keys pressed, Caps Lock
off, not admin, no high-resolution timer.
"""

import ctypes
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class _Func:
    restype = None
    argtypes = None

    def __call__(self, *args):
        return 0


class _Dll:
    def __init__(self, *args, **kwargs):
        pass

    def __getattr__(self, name):
        f = _Func()
        setattr(self, name, f)
        return f


class _Loader:
    def __getattr__(self, name):
        d = _Dll()
        setattr(self, name, d)
        return d


if sys.platform != "win32" and not hasattr(ctypes, "WinDLL"):
    ctypes.WinDLL = _Dll
    ctypes.windll = _Loader()
    ctypes.WINFUNCTYPE = ctypes.CFUNCTYPE
