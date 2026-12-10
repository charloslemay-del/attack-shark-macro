"""Tray mode: the tray icon's click handling and the window's reaction.

The real tray icon needs Windows; here its message handler is called
directly and the window is driven with a stand-in tray object.
"""

import os
import queue
import shutil
import sys
import tempfile
import unittest

import winstub  # noqa: F401  (must come before ui)
import tray
import ui


class WndProcTest(unittest.TestCase):
    def setUp(self):
        self.t = tray.TrayIcon(None, "tip", lambda: [])

    def test_left_click_toggles(self):
        self.assertEqual(self.t._wndproc(1, tray.WM_TRAY, 1, tray.WM_LBUTTONUP), 0)
        self.assertEqual(self.t.events.get_nowait(), "toggle")

    def test_right_click_menu_choice_becomes_an_event(self):
        self.t._menu = lambda hwnd: "quit"
        self.t._wndproc(1, tray.WM_TRAY, 1, tray.WM_RBUTTONUP)
        self.assertEqual(self.t.events.get_nowait(), "quit")

    def test_menu_dismissed_sends_nothing(self):
        self.t._menu = lambda hwnd: None
        self.t._wndproc(1, tray.WM_TRAY, 1, tray.WM_RBUTTONUP)
        self.assertTrue(self.t.events.empty())

    def test_mouse_move_over_icon_is_ignored(self):
        self.t._wndproc(1, tray.WM_TRAY, 1, 0x0200)  # WM_MOUSEMOVE
        self.assertTrue(self.t.events.empty())

    def test_every_menu_event_has_a_command_id(self):
        for event in ("show", "enable", "quit"):
            self.assertIn(event, tray.COMMANDS.values())

    def test_failure_is_reported_not_raised(self):
        # Off Windows (stubbed calls return 0) creating the window fails.
        if sys.platform == "win32":
            self.skipTest("real tray available")
        self.t.start()
        self.assertTrue(self.t.ready.wait(2))
        self.assertFalse(self.t.ok)
        self.assertTrue(self.t.error)


class FakeTray:
    ok = True

    def __init__(self):
        self.events = queue.Queue()
        self.tips = []
        self.stopped = False

    def set_tip(self, text):
        self.tips.append(text)

    def stop(self):
        self.stopped = True


class FakeRoot:
    def __init__(self):
        self.calls = []
        self._state = "normal"

    def state(self):
        return self._state

    def withdraw(self):
        self._state = "withdrawn"

    def deiconify(self):
        self._state = "normal"

    def lift(self):
        pass

    def attributes(self, *a):
        pass

    def focus_force(self):
        pass


class WindowTrayTest(unittest.TestCase):
    """App's tray methods, without building the whole window."""

    def make(self):
        app = ui.App.__new__(ui.App)
        app.s = ui.Settings()
        app.root = FakeRoot()
        app.tray = FakeTray()
        app.hidden = False
        app.closed = False
        app.close = lambda: setattr(app, "closed", True)
        return app

    def test_toggle_hides_then_shows(self):
        app = self.make()
        app.tray.events.put("toggle")
        app._tray_events()
        self.assertTrue(app.hidden)
        self.assertEqual(app.root.state(), "withdrawn")
        app.tray.events.put("toggle")
        app._tray_events()
        self.assertFalse(app.hidden)
        self.assertEqual(app.root.state(), "normal")

    def test_toggle_brings_back_a_minimized_window(self):
        app = self.make()
        app.root._state = "iconic"
        app.tray.events.put("toggle")
        app._tray_events()
        self.assertEqual(app.root.state(), "normal")

    def test_enable_flips_the_master_switch(self):
        app = self.make()
        app.tray.events.put("enable")
        app._tray_events()
        self.assertFalse(app.s.enabled)
        app.tray.events.put("enable")
        app._tray_events()
        self.assertTrue(app.s.enabled)

    def test_quit(self):
        app = self.make()
        app.tray.events.put("quit")
        app.tray.events.put("toggle")  # ignored once quitting
        app._tray_events()
        self.assertTrue(app.closed)
        self.assertFalse(app.hidden)

    def test_menu_reflects_state(self):
        app = self.make()
        items = app._tray_menu()
        self.assertEqual(items[0][1], "Hide window")
        self.assertTrue(items[1][2])
        app.hidden = True
        app.s.enabled = False
        items = app._tray_menu()
        self.assertEqual(items[0][1], "Show window")
        self.assertFalse(items[1][2])

    def test_turning_tray_off_brings_the_window_back(self):
        app = self.make()
        app._hide()
        fake = app.tray
        app._stop_tray()
        self.assertTrue(fake.stopped)
        self.assertIsNone(app.tray)
        self.assertFalse(app.hidden)


class TraySettingTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self._old = ui.SETTINGS_PATH
        ui.SETTINGS_PATH = os.path.join(self.dir, "settings.json")

    def tearDown(self):
        ui.SETTINGS_PATH = self._old
        shutil.rmtree(self.dir)

    def test_default_on_and_saved(self):
        s = ui.Settings()
        self.assertTrue(s.tray)
        s.tray = False
        s.save()
        t = ui.Settings()
        t.load()
        self.assertFalse(t.tray)


if __name__ == "__main__":
    unittest.main()
