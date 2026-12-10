"""Crouch multiplier, hip fire, and clicks in the macro's own window."""

import json
import os
import shutil
import tempfile
import unittest

import winstub  # noqa: F401  (must come before ui)
import macro as m
import ui
from fakes import patch

VK_C, VK_G = 0x43, 0x47
LEFT = {m.VK_LBUTTON}
BOTH = {m.VK_LBUTTON, m.VK_RBUTTON}


def steady(pull_y=2.0, **kw):
    """200 px/s down, no pattern: easy to count."""
    s = ui.Settings()
    s.set(pull_y=pull_y, step_ms=10.0, curve=(), drift=(), jitter=False)
    for k, v in kw.items():
        setattr(s, k, v)
    return s


class MultTest(unittest.TestCase):
    def test_mult_aiming_hip_and_crouched(self):
        s = ui.Settings()
        s.set_sens(2.0)
        s.set_scope_mult(0, 1.5)
        s.set_hip(mult=0.5)
        s.set_crouch(mult=0.8)
        self.assertAlmostEqual(s.mult(), 3.0)
        self.assertAlmostEqual(s.mult(ads=False), 1.0)
        self.assertAlmostEqual(s.mult(crouch=True), 2.4)
        self.assertAlmostEqual(s.mult(ads=False, crouch=True), 0.8)

    def test_spray_uses_them(self):
        s = steady()
        s.set_crouch(mult=0.5)
        self.assertAlmostEqual(s.spray().moved(0, 100)[1], 20.0)
        self.assertAlmostEqual(s.spray(crouch=True).moved(0, 100)[1], 10.0)

    def test_ranges(self):
        s = ui.Settings()
        s.set_crouch(mult=99, toggle=1)
        s.set_hip(on="yes", mult=0)
        self.assertEqual((s.crouch_mult, s.crouch_toggle), (ui.MULT_MAX, True))
        self.assertEqual((s.hip, s.hip_mult), (True, ui.MULT_MIN))

    def test_crouch_key(self):
        s = ui.Settings()
        self.assertEqual(s.crouch_key, ui.VK_CONTROL)
        for vk in (0x10, 0x12, VK_C, 0x05):  # Shift, Alt, C, Mouse 4
            self.assertTrue(s.set_crouch_key(vk), vk)
        for vk in (0x01, 0x02, 0x1B, 0xA2, m.VK_F5, s.keys["arm"], None, True, 0x100):
            self.assertFalse(s.set_crouch_key(vk), vk)
        self.assertEqual(s.crouch_key, 0x05)

    def test_crouch_key_cannot_become_a_hotkey(self):
        s = ui.Settings()
        s.set_crouch_key(VK_C)
        self.assertFalse(s.set_key("jitter", VK_C))
        self.assertEqual(s.keys["jitter"], m.VK_F6)


class CrouchHipFileTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self._old = ui.SETTINGS_PATH
        ui.SETTINGS_PATH = os.path.join(self.dir, "settings.json")

    def tearDown(self):
        ui.SETTINGS_PATH = self._old
        shutil.rmtree(self.dir)

    def test_round_trip(self):
        s = ui.Settings()
        s.set_crouch_key(VK_C)
        s.set_crouch(mult=0.7, toggle=True)
        s.set_hip(on=True, mult=0.6)
        s.save()
        t = ui.Settings()
        t.load()
        self.assertEqual((t.crouch_key, t.crouch_mult, t.crouch_toggle, t.hip, t.hip_mult),
                         (VK_C, 0.7, True, True, 0.6))

    def test_junk_falls_back_to_off(self):
        with open(ui.SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump({"profiles": {"A": {}}, "crouch_key": m.VK_F5, "crouch_mult": "x",
                       "crouch_toggle": "no", "hip": "false", "hip_mult": float("inf")}, f)
        t = ui.Settings()
        t.load()
        self.assertEqual(t.load_error, "")
        self.assertEqual((t.crouch_key, t.crouch_mult, t.crouch_toggle, t.hip, t.hip_mult),
                         (ui.VK_CONTROL, 1.0, False, False, 1.0))


class HipFireLoopTest(unittest.TestCase):
    def run_with(self, s, buttons, seconds=0.5, own=False, extra=()):
        worker, clock, inp = patch(self, s, seconds)
        inp.own = own
        inp.held |= set(buttons)
        for t, fn in extra:
            clock.at(t, lambda fn=fn: fn(inp))
        worker._loop()
        return worker, inp

    def test_left_click_alone_does_nothing_without_hip_fire(self):
        _w, inp = self.run_with(steady(), LEFT)
        self.assertEqual(inp.moves, [])

    def test_hip_fire_pulls_on_left_click_with_its_multiplier(self):
        s = steady()
        s.set_hip(on=True, mult=0.5)
        s.set_scope_mult(0, 3.0)  # not used from the hip
        worker, inp = self.run_with(s, LEFT)
        self.assertAlmostEqual(inp.total()[1], 50, delta=2)  # 200 px/s x 0.5 x 0.5 s
        self.assertFalse(worker.ads)

    def test_hip_fire_on_still_uses_the_scope_when_aiming(self):
        s = steady()
        s.set_hip(on=True, mult=0.5)
        s.set_scope_mult(0, 2.0)
        worker, inp = self.run_with(s, BOTH)
        self.assertAlmostEqual(inp.total()[1], 200, delta=2)
        self.assertTrue(worker.ads)

    def test_aiming_in_mid_spray_switches_multiplier(self):
        s = steady()
        s.set_hip(on=True, mult=0.5)
        _w, inp = self.run_with(s, LEFT, 1.0,
                                extra=[(0.5, lambda i: i.held.add(m.VK_RBUTTON))])
        self.assertAlmostEqual(inp.total()[1], 50 + 100, delta=3)

    def test_click_in_own_window_never_pulls(self):
        s = steady()
        s.set_hip(on=True)
        _w, inp = self.run_with(s, LEFT, own=True)
        self.assertEqual(inp.moves, [])
        _w, inp = self.run_with(s, BOTH, own=True)
        self.assertEqual(inp.moves, [])

    def test_own_window_check_is_per_press(self):
        # A press that starts in the game keeps pulling if the window comes
        # to the front; the next press in the window doesn't pull.
        s = steady()

        def window_in_front(i):
            i.own = True

        _w, inp = self.run_with(s, BOTH, 1.0, extra=[
            (0.2, window_in_front), (0.5, lambda i: i.held.clear()),
            (0.7, lambda i: i.held.update(BOTH))])
        self.assertAlmostEqual(inp.total()[1], 100, delta=2)


class CrouchLoopTest(unittest.TestCase):
    def test_holding_crouch_scales_the_pull(self):
        s = steady()
        s.set_crouch(mult=0.5)
        worker, clock, inp = patch(self, s, 1.0)
        inp.held |= BOTH
        clock.at(0.5, lambda: inp.held.add(ui.VK_CONTROL))
        worker._loop()
        self.assertAlmostEqual(inp.total()[1], 100 + 50, delta=3)
        self.assertTrue(worker.crouched)

    def test_toggle_crouch_flips_on_each_tap(self):
        s = steady()
        s.set_crouch_key(VK_C)
        s.set_crouch(mult=0.5, toggle=True)
        worker, clock, inp = patch(self, s, 1.5)
        inp.held |= BOTH
        clock.at(0.5, lambda: inp.held.add(VK_C))
        clock.at(0.55, lambda: inp.held.discard(VK_C))
        clock.at(1.0, lambda: inp.held.add(VK_C))
        clock.at(1.05, lambda: inp.held.discard(VK_C))
        worker._loop()
        # 0.5 s standing, 0.5 s crouched, 0.5 s standing again
        self.assertAlmostEqual(inp.total()[1], 100 + 50 + 100, delta=3)
        self.assertFalse(worker.crouched)

    def test_crouch_at_one_changes_nothing(self):
        s = steady()
        worker, clock, inp = patch(self, s, 0.5)
        inp.held |= BOTH | {ui.VK_CONTROL}
        worker._loop()
        self.assertAlmostEqual(inp.total()[1], 100, delta=2)

    def test_crouch_key_can_be_captured_with_ctrl(self):
        s = steady()
        s.capturing = "crouch"
        worker, clock, inp = patch(self, s, 0.3)
        clock.at(0.1, lambda: inp.held.add(ui.VK_CONTROL))
        worker._loop()
        self.assertEqual(s.captured, ui.VK_CONTROL)

    def test_hotkey_capture_still_skips_ctrl(self):
        s = steady()
        s.capturing = "jitter"
        worker, clock, inp = patch(self, s, 0.3)
        clock.at(0.1, lambda: inp.held.add(ui.VK_CONTROL))
        worker._loop()
        self.assertIsNone(s.captured)


if __name__ == "__main__":
    unittest.main()
