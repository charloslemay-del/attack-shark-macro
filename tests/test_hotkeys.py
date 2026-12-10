"""Custom hotkeys: choosing keys, saving them, and the macro using them."""

import json
import os
import shutil
import tempfile
import unittest

import winstub  # noqa: F401  (must come before ui)
import macro as m
import ui
from fakes import patch

VK_G, VK_H, VK_MOUSE4, VK_NUMLOCK = 0x47, 0x48, 0x05, 0x90


class KeyNameTest(unittest.TestCase):
    def test_names(self):
        cases = {0x14: "Caps Lock", 0x73: "F4", 0x87: "F24", 0x41: "A", 0x39: "9",
                 0x61: "Num 1", 0x05: "Mouse 4", 0x04: "Middle mouse", 0xFE: "Key 0xfe"}
        for vk, name in cases.items():
            self.assertEqual(ui.key_name(vk), name)

    def test_every_default_has_a_real_name(self):
        for vk in ui.DEFAULT_KEYS.values():
            self.assertFalse(ui.key_name(vk).startswith("Key "))


class SetKeyTest(unittest.TestCase):
    def test_set_and_swap(self):
        s = ui.Settings()
        self.assertTrue(s.set_key("y_up", VK_G))
        self.assertEqual(s.keys["y_up"], VK_G)
        self.assertTrue(s.set_key("y_down", VK_G))  # G was y_up's: they swap
        self.assertEqual(s.keys["y_down"], VK_G)
        self.assertEqual(s.keys["y_up"], m.VK_F7)
        self.assertEqual(len(set(s.keys.values())), len(s.keys))

    def test_refused_keys(self):
        s = ui.Settings()
        for vk in (0x01, 0x02, 0x10, 0x11, 0x12, 0xA0, 0x1B, 0x5B, 0, 0xFF, "F8", None):
            self.assertFalse(s.set_key("y_up", vk), vk)
        self.assertFalse(s.set_key("no_such_action", VK_G))
        self.assertEqual(s.keys, ui.DEFAULT_KEYS)

    def test_reset_keys(self):
        s = ui.Settings()
        s.set_key("arm", VK_MOUSE4)
        s.reset_keys()
        self.assertEqual(s.keys, ui.DEFAULT_KEYS)

    def test_keys_are_not_per_profile(self):
        s = ui.Settings()
        s.set_key("jitter", VK_G)
        s.add("B")
        s.use("Default")
        self.assertEqual(s.keys["jitter"], VK_G)


class KeyFileTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self._old = ui.SETTINGS_PATH
        ui.SETTINGS_PATH = os.path.join(self.dir, "settings.json")

    def tearDown(self):
        ui.SETTINGS_PATH = self._old
        shutil.rmtree(self.dir)

    def write(self, data):
        with open(ui.SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def test_round_trip(self):
        s = ui.Settings()
        s.set_key("arm", VK_MOUSE4)
        s.set_key("next_profile", VK_G)
        s.save()
        t = ui.Settings()
        t.load()
        self.assertEqual(t.keys, s.keys)

    def test_old_file_gets_default_keys(self):
        self.write({"active": "A", "profiles": {"A": {}}})
        s = ui.Settings()
        s.load()
        self.assertEqual(s.keys, ui.DEFAULT_KEYS)

    def test_partial_keys_fill_in_defaults(self):
        self.write({"profiles": {"A": {}}, "keys": {"jitter": VK_G}})
        s = ui.Settings()
        s.load()
        self.assertEqual(s.keys["jitter"], VK_G)
        self.assertEqual(s.keys["reset"], m.VK_F5)

    def test_bad_keys_fall_back_to_defaults_and_keep_profiles(self):
        for keys in ({"jitter": "G"}, {"jitter": 1}, {"jitter": True},
                     {"jitter": m.VK_F5}, ["nope"]):  # bad, left click, bool, duplicate, list
            self.write({"profiles": {"A": {"pull_y": 3}}, "keys": keys})
            s = ui.Settings()
            s.load()
            self.assertEqual(s.keys, ui.DEFAULT_KEYS, keys)
            self.assertEqual(s.pull_y, 3)
            self.assertEqual(s.load_error, "")


class CustomKeyLoopTest(unittest.TestCase):
    def tap(self, s, keys, at=0.05, hold=0.1, seconds=0.5, setup=None):
        worker, clock, inp = patch(self, s, seconds)
        if setup:
            setup(worker, inp)
        clock.at(at, lambda: inp.held.update(keys))
        clock.at(at + hold, lambda: inp.held.difference_update(keys))
        worker._loop()
        return worker, inp

    def test_new_key_works_and_old_one_does_not(self):
        s = ui.Settings()
        s.set_key("y_up", VK_G)
        self.tap(s, {m.VK_F8})
        self.assertEqual(s.pull_y, m.DEFAULT_PULL_Y)
        self.tap(s, {VK_G})
        self.assertEqual(s.pull_y, m.DEFAULT_PULL_Y + ui.PULL_STEP)

    def test_mouse_button_as_hotkey(self):
        s = ui.Settings()
        s.set_key("jitter", VK_MOUSE4)
        self.tap(s, {VK_MOUSE4})
        self.assertTrue(s.jitter)

    def test_plain_key_arms_and_disarms_and_pulls(self):
        s = ui.Settings()
        s.set(pull_y=10, step_ms=10)
        s.set_key("arm", VK_H)
        worker, clock, inp = patch(self, s, 2.0)
        inp.caps = True  # Caps Lock no longer matters
        inp.hold_buttons()
        self.assertFalse(worker.caps)
        clock.at(0.5, lambda: inp.held.add(VK_H))
        clock.at(0.6, lambda: inp.held.discard(VK_H))
        clock.at(1.0, lambda: setattr(clock, "before", len(inp.moves)))
        clock.at(1.2, lambda: inp.held.add(VK_H))
        clock.at(1.3, lambda: inp.held.discard(VK_H))
        clock.at(1.4, lambda: setattr(clock, "after_off", len(inp.moves)))
        clock.at(0.45, lambda: setattr(clock, "unarmed", len(inp.moves)))
        worker._loop()
        self.assertEqual(clock.unarmed, 0)            # nothing before arming
        self.assertGreater(clock.before, 0)           # pulled once armed
        self.assertEqual(len(inp.moves), clock.after_off)  # nothing after disarming
        self.assertFalse(worker.caps)

    def test_num_lock_as_arm_key_reads_its_light(self):
        s = ui.Settings()
        s.set(pull_y=10, step_ms=10)
        s.set_key("arm", VK_NUMLOCK)
        worker, clock, inp = patch(self, s, 0.5)
        inp.caps = True  # Caps Lock on, Num Lock off: not armed
        inp.hold_buttons()
        worker._loop()
        self.assertEqual(inp.moves, [])
        worker, clock, inp = patch(self, s, 0.5)
        m.is_toggled = lambda vk: vk == VK_NUMLOCK  # Num Lock light on
        inp.hold_buttons()
        worker._loop()
        self.assertTrue(inp.moves)


class CaptureTest(unittest.TestCase):
    def test_first_new_key_is_captured(self):
        s = ui.Settings()
        s.capturing = "y_up"
        worker, clock, inp = patch(self, s, 0.5)
        clock.at(0.1, lambda: inp.held.add(VK_MOUSE4))
        worker._loop()
        self.assertEqual(s.captured, VK_MOUSE4)

    def test_key_already_held_is_ignored(self):
        s = ui.Settings()
        s.capturing = "y_up"
        worker, clock, inp = patch(self, s, 0.5)
        inp.held.add(VK_G)  # e.g. still holding something when the capture starts
        clock.at(0.2, lambda: inp.held.add(VK_H))
        worker._loop()
        self.assertEqual(s.captured, VK_H)

    def test_escape_is_reported_so_the_window_can_cancel(self):
        s = ui.Settings()
        s.capturing = "y_up"
        worker, clock, inp = patch(self, s, 0.3)
        clock.at(0.1, lambda: inp.held.add(ui.VK_ESCAPE))
        worker._loop()
        self.assertEqual(s.captured, ui.VK_ESCAPE)

    def test_left_right_mouse_and_shift_are_never_captured(self):
        s = ui.Settings()
        s.capturing = "y_up"
        worker, clock, inp = patch(self, s, 0.3)
        clock.at(0.1, lambda: inp.held.update({0x01, 0x02, 0x10, 0xA0}))
        worker._loop()
        self.assertIsNone(s.captured)

    def test_hotkeys_do_nothing_while_choosing(self):
        s = ui.Settings()
        s.capturing = "jitter"
        worker, clock, inp = patch(self, s, 0.5)
        clock.at(0.1, lambda: inp.held.add(m.VK_F8))
        worker._loop()
        self.assertEqual(s.pull_y, m.DEFAULT_PULL_Y)
        self.assertEqual(s.captured, m.VK_F8)

    def test_held_new_key_does_not_fire_right_after_assigning(self):
        # Press G to assign it to y_up, keep holding it while the window
        # applies the change: it must not also raise the pull.
        s = ui.Settings()
        s.capturing = "y_up"
        worker, clock, inp = patch(self, s, 1.0)

        def apply():
            s.set_key(s.capturing, s.captured)
            s.capturing = s.captured = None

        clock.at(0.1, lambda: inp.held.add(VK_G))
        clock.at(0.15, apply)
        clock.at(0.4, lambda: inp.held.discard(VK_G))
        worker._loop()
        self.assertEqual(s.keys["y_up"], VK_G)
        self.assertEqual(s.pull_y, m.DEFAULT_PULL_Y)


if __name__ == "__main__":
    unittest.main()
