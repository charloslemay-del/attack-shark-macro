"""Checks that need real Windows: skipped elsewhere."""

import sys
import time
import unittest

import winstub  # noqa: F401
import macro as m
import tray

ON_WINDOWS = sys.platform == "win32"


@unittest.skipUnless(ON_WINDOWS, "needs Windows")
class RealWindowsTest(unittest.TestCase):
    def test_tray_icon_appears_and_goes_away(self):
        t = tray.TrayIcon(None, "Attack Shark test", lambda: [])
        t.start()
        self.assertTrue(t.ready.wait(3))
        self.assertTrue(t.ok, t.error)
        t.set_tip("Attack Shark test 2")
        time.sleep(0.2)
        t.stop()
        self.assertFalse(t.is_alive())

    def test_open_windows_are_listed_by_exe(self):
        exes = m.open_window_exes()
        self.assertIsInstance(exes, list)
        self.assertTrue(exes, "no windows found")
        self.assertTrue(all(e.endswith(".exe") and e == e.lower() for e in exes), exes)

    def test_thread_priority_is_raised(self):
        import threading
        got = []

        def body():
            got.append(m.raise_thread_priority())
            got.append(m.kernel32.GetThreadPriority(m.kernel32.GetCurrentThread()))

        th = threading.Thread(target=body)
        th.start()
        th.join()
        self.assertEqual(got, [True, m.THREAD_PRIORITY_TIME_CRITICAL])

    def test_window_thread_priority_level(self):
        import threading
        got = []

        def body():
            got.append(m.raise_thread_priority(m.THREAD_PRIORITY_HIGHEST))
            got.append(m.kernel32.GetThreadPriority(m.kernel32.GetCurrentThread()))

        th = threading.Thread(target=body)
        th.start()
        th.join()
        self.assertEqual(got, [True, m.THREAD_PRIORITY_HIGHEST])

    def test_foreground_exe(self):
        exe = m.foreground_exe()
        self.assertIsInstance(exe, str)
        self.assertTrue(exe == "" or exe.endswith(".exe"), exe)


if __name__ == "__main__":
    unittest.main()
