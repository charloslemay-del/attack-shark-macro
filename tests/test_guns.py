"""Guns: one set of pull values and pattern per weapon inside a profile,
picked with the next-gun hotkey or the game's own weapon keys."""

import json
import os
import shutil
import tempfile
import unittest

import winstub  # noqa: F401  (must come before ui)
import macro as m
import ui
from fakes import patch

VK_1, VK_2, VK_3, VK_G = 0x31, 0x32, 0x33, 0x47
AK = {"pull_y": 11.5, "step_ms": 50.0, "curve": ((0.0, 160.0), (300.0, 90.0)),
      "drift": ((0.0, 0.0), (400.0, 1.5))}
M4 = {"pull_y": 6.0, "step_ms": 40.0, "curve": (), "drift": ((0.0, -0.5),)}


def two_guns():
    s = ui.Settings()
    s.set(**AK)
    s.rename_gun(ui.FIRST_GUN, "AK")
    s.add_gun("M4")
    s.set(**M4)
    return s


class GunModelTest(unittest.TestCase):
    def test_new_settings_have_one_gun(self):
        s = ui.Settings()
        self.assertEqual(s.gun_names(), [ui.FIRST_GUN])
        self.assertEqual(s.current_gun(), ui.FIRST_GUN)
        self.assertEqual(s.guns["Default"][ui.FIRST_GUN], s.profiles["Default"])

    def test_each_gun_keeps_its_own_values(self):
        s = two_guns()
        self.assertEqual(s.current_gun(), "M4")
        self.assertEqual((s.pull_y, s.drift), (6.0, ((0.0, -0.5),)))
        self.assertTrue(s.use_gun("AK"))
        self.assertEqual((s.pull_y, s.step_ms, s.curve, s.drift),
                         (11.5, 50.0, AK["curve"], AK["drift"]))
        s.set(pull_y=12.0)  # changes the AK only
        s.use_gun("M4")
        self.assertEqual(s.pull_y, 6.0)
        s.use_gun("AK")
        self.assertEqual(s.pull_y, 12.0)

    def test_profile_values_are_the_gun_in_use(self):
        s = two_guns()
        self.assertIs(s.profiles["Default"], s.guns["Default"]["M4"])
        s.use_gun("AK")
        self.assertIs(s.profiles["Default"], s.guns["Default"]["AK"])

    def test_new_gun_copies_the_gun_in_use(self):
        s = two_guns()
        s.use_gun("AK")
        self.assertTrue(s.add_gun("  AK copy  "))
        self.assertEqual(s.current_gun(), "AK copy")
        self.assertEqual(s.pull_y, 11.5)

    def test_names_limits_and_refusals(self):
        s = ui.Settings()
        self.assertFalse(s.add_gun(""))
        self.assertFalse(s.add_gun(ui.FIRST_GUN))  # taken
        self.assertTrue(s.add_gun("A very long gun name"))
        self.assertIn("A very long ", s.gun_names())  # cut to 12
        for i in range(ui.MAX_GUNS - 2):
            self.assertTrue(s.add_gun(f"G{i}"))
        self.assertFalse(s.add_gun("one too many"))
        self.assertEqual(len(s.gun_names()), ui.MAX_GUNS)
        self.assertFalse(s.use_gun("nope"))

    def test_next_gun_wraps_both_ways(self):
        s = two_guns()
        s.add_gun("SMG")
        s.next_gun()
        self.assertEqual(s.current_gun(), "AK")
        s.next_gun(-1)
        self.assertEqual(s.current_gun(), "SMG")

    def test_rename_and_delete(self):
        s = two_guns()
        s.set_gun_key("M4", VK_2)
        self.assertTrue(s.rename_gun("M4", "M4A1"))
        self.assertEqual(s.current_gun(), "M4A1")
        self.assertEqual(s.gun_keys["Default"], {"M4A1": VK_2})
        self.assertFalse(s.rename_gun("M4A1", "AK"))  # taken
        self.assertTrue(s.delete_gun("M4A1"))
        self.assertEqual((s.gun_names(), s.current_gun(), s.pull_y), (["AK"], "AK", 11.5))
        self.assertEqual(s.gun_keys["Default"], {})
        self.assertFalse(s.delete_gun("AK"))  # the last one stays

    def test_guns_are_per_profile(self):
        s = two_guns()
        s.add("Other")  # copies every gun of the profile in use
        self.assertEqual(s.gun_names(), ["AK", "M4"])
        s.add_gun("Pistol")
        s.use("Default")
        self.assertEqual(s.gun_names(), ["AK", "M4"])
        self.assertEqual(s.current_gun(), "M4")
        s.rename("Other", "Game 2")
        s.use("Game 2")
        self.assertEqual(s.current_gun(), "Pistol")
        s.delete("Game 2")
        self.assertNotIn("Game 2", s.guns)

    def test_undo_goes_back_to_the_gun(self):
        s = two_guns()
        s.checkpoint()
        s.use_gun("AK")
        s.checkpoint()  # the window takes one once changes settle
        s.set(pull_y=3.0)
        s.checkpoint()
        self.assertTrue(s.undo())
        self.assertEqual((s.current_gun(), s.pull_y), ("AK", 11.5))
        self.assertTrue(s.undo())
        self.assertEqual((s.current_gun(), s.pull_y), ("M4", 6.0))

    def test_reset_resets_the_gun_in_use_only(self):
        s = two_guns()
        s.reset()
        self.assertEqual(s.pull_y, m.DEFAULT_PULL_Y)
        s.use_gun("AK")
        self.assertEqual(s.pull_y, 11.5)


class GunKeyTest(unittest.TestCase):
    def test_a_key_picks_one_gun(self):
        s = two_guns()
        self.assertTrue(s.set_gun_key("AK", VK_1))
        self.assertTrue(s.set_gun_key("M4", VK_1))  # moves to the M4
        self.assertEqual(s.gun_keys["Default"], {"M4": VK_1})
        self.assertTrue(s.set_gun_key("M4", None))
        self.assertEqual(s.gun_keys["Default"], {})

    def test_hotkeys_and_crouch_are_not_gun_keys(self):
        s = two_guns()
        for vk in (m.VK_F5, s.keys["arm"], s.crouch_key, 0x01, 0x02, 0x1B, 0, "1", True):
            self.assertFalse(s.set_gun_key("AK", vk), vk)
        self.assertFalse(s.set_gun_key("nope", VK_1))

    def test_a_new_hotkey_takes_the_key_from_a_gun(self):
        s = two_guns()
        s.set_gun_key("AK", VK_G)
        self.assertTrue(s.set_key("jitter", VK_G))
        self.assertEqual(s.gun_keys["Default"], {})

    def test_crouch_key_takes_the_key_from_a_gun(self):
        s = two_guns()
        s.set_gun_key("AK", VK_G)
        self.assertTrue(s.set_crouch_key(VK_G))
        self.assertEqual(s.gun_keys["Default"], {})


class GunFileTest(unittest.TestCase):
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

    def load(self, data=None):
        if data is not None:
            self.write(data)
        s = ui.Settings()
        s.load()
        return s

    def test_round_trip(self):
        s = two_guns()
        s.set_gun_key("AK", VK_1)
        s.set_gun_key("M4", VK_2)
        s.add("Other")
        s.add_gun("Pistol")
        s.use("Default")
        s.use_gun("AK")
        s.save()
        t = self.load()
        self.assertEqual(t.load_error, "")
        self.assertEqual((t.active, t.current_gun(), t.pull_y, t.curve), ("Default", "AK", 11.5,
                                                                          AK["curve"]))
        self.assertEqual(t.gun_names(), ["AK", "M4"])
        self.assertEqual(t.gun_keys["Default"], {"AK": VK_1, "M4": VK_2})
        self.assertEqual(t.guns["Default"], s.guns["Default"])
        self.assertEqual(t.guns["Other"], s.guns["Other"])
        self.assertEqual(t.gun["Other"], "Pistol")

    def test_older_file_has_one_gun_and_older_versions_still_read_ours(self):
        s = self.load({"active": "A", "profiles": {"A": {"pull_y": 7, "step_ms": 20}}})
        self.assertEqual((s.gun_names(), s.pull_y), ([ui.FIRST_GUN], 7.0))
        s.save()
        with open(ui.SETTINGS_PATH, encoding="utf-8") as f:
            saved = json.load(f)["profiles"]["A"]
        # The gun in use's values stay at the top, where older versions read them.
        self.assertEqual((saved["pull_y"], saved["step_ms"]), (7.0, 20.0))
        self.assertEqual(saved["gun"], ui.FIRST_GUN)

    def test_first_version_flat_file(self):
        s = self.load({"pull_y": 3.0, "step_ms": 30})
        self.assertEqual((s.active, s.gun_names(), s.pull_y), ("Default", [ui.FIRST_GUN], 3.0))

    def test_hand_edited_top_values_win_for_the_gun_in_use(self):
        s = two_guns()
        s.save()
        with open(ui.SETTINGS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        data["profiles"]["Default"]["pull_y"] = 9.25  # the M4 is in use
        t = self.load(data)
        self.assertEqual(t.pull_y, 9.25)
        self.assertEqual(t.guns["Default"]["M4"]["pull_y"], 9.25)
        t.use_gun("AK")
        self.assertEqual(t.pull_y, 11.5)

    def test_bad_gun_bits_are_dropped_not_the_file(self):
        prof = {"pull_y": 5, "gun": "Missing",
                "guns": {"AK": {"pull_y": 11}, "  ": {"pull_y": 1}, "M4": {"pull_y": 6}},
                "gun_keys": {"AK": VK_1, "M4": VK_1, "Ghost": VK_2, "X": "1"}}
        s = self.load({"active": "A", "profiles": {"A": prof},
                       "keys": {"jitter": VK_3}})
        self.assertEqual(s.load_error, "")
        self.assertEqual(s.gun_names(), ["AK", "M4"])
        self.assertEqual(s.current_gun(), "AK")  # unknown gun in use: the first
        self.assertEqual(s.pull_y, 5.0)  # the profile's own values go to it
        self.assertEqual(s.gun_keys["A"], {"AK": VK_1})  # one gun per key, known guns

    def test_gun_key_that_is_now_a_hotkey_is_dropped(self):
        prof = {"guns": {"AK": {}}, "gun": "AK", "gun_keys": {"AK": VK_G}}
        s = self.load({"active": "A", "profiles": {"A": prof}, "keys": {"jitter": VK_G}})
        self.assertEqual(s.gun_keys["A"], {})

    def test_too_many_guns_are_cut(self):
        guns = {f"G{i}": {"pull_y": i} for i in range(ui.MAX_GUNS + 3)}
        s = self.load({"active": "A", "profiles": {"A": {"guns": guns, "gun": "G0"}}})
        self.assertEqual(len(s.gun_names()), ui.MAX_GUNS)

    def test_junk_gun_values_keep_the_file_as_bad(self):
        s = self.load({"active": "A", "profiles": {"A": {"guns": {"AK": {"pull_y": "x"}}}}})
        self.assertIn("could not be read", s.load_error)
        self.assertTrue(os.path.exists(ui.SETTINGS_PATH + ".bad"))


class GunHotkeyLoopTest(unittest.TestCase):
    def run_keys(self, s, steps, seconds=1.0, caps=True):
        """steps: (time, keys to hold until the next step)."""
        worker, clock, inp = patch(self, s, seconds)
        inp.caps = caps
        for t, keys in steps:
            clock.at(t, lambda keys=keys: (inp.held.clear(), inp.held.update(keys)))
        worker._loop()
        return worker, inp

    def test_next_gun_hotkey_and_shift_back(self):
        s = two_guns()
        s.add_gun("SMG")
        self.run_keys(s, [(0.05, {0x71}), (0.1, set())])
        self.assertEqual(s.current_gun(), "AK")
        self.assertEqual(s.notice[1], "Gun: AK")
        self.run_keys(s, [(0.05, {0x71, ui.VK_SHIFT}), (0.1, set())])
        self.assertEqual(s.current_gun(), "SMG")

    def test_weapon_keys_pick_guns_while_armed(self):
        s = two_guns()
        s.set_gun_key("AK", VK_1)
        s.set_gun_key("M4", VK_2)
        self.run_keys(s, [(0.05, {VK_1}), (0.1, set())])
        self.assertEqual(s.current_gun(), "AK")
        self.assertEqual(s.notice[1], "Gun: AK")
        n = s.notice[0]
        self.run_keys(s, [(0.05, {VK_1}), (0.1, set())])  # already the AK: no message
        self.assertEqual(s.notice[0], n)
        self.run_keys(s, [(0.05, {VK_2}), (0.1, set())])
        self.assertEqual(s.current_gun(), "M4")

    def test_weapon_keys_do_nothing_in_standby(self):
        # Typing "1" in a chat with the macro off doesn't switch guns.
        s = two_guns()
        s.set_gun_key("AK", VK_1)
        self.run_keys(s, [(0.05, {VK_1}), (0.1, set())], caps=False)
        self.assertEqual(s.current_gun(), "M4")

    def test_switching_gun_mid_spray_changes_the_pull(self):
        s = two_guns()
        s.set(curve=(), drift=(), step_ms=10.0, pull_y=1.0)   # M4: 100 px/s
        s.set_gun_key("AK", VK_1)
        s.use_gun("AK")
        s.set(curve=(), drift=(), step_ms=10.0, pull_y=3.0)   # AK: 300 px/s
        s.use_gun("M4")
        buttons = {m.VK_LBUTTON, m.VK_RBUTTON}
        worker, inp = self.run_keys(s, [(0.0, buttons), (0.5, buttons | {VK_1}),
                                        (0.52, buttons)], seconds=1.0)
        self.assertEqual(s.current_gun(), "AK")
        self.assertAlmostEqual(inp.total()[1], 50 + 150, delta=4)


if __name__ == "__main__":
    unittest.main()
