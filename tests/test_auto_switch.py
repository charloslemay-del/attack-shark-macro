"""Auto profile switch: a profile linked to a game's exe is used when that
game's window comes to the front."""

import json
import os
import shutil
import tempfile
import unittest

import winstub  # noqa: F401  (must come before ui)
import ui
from fakes import patch


def three_profiles():
    s = ui.Settings()
    s.set(pull_y=1)
    s.add("Apex")
    s.set(pull_y=8)
    s.add("CS")
    s.set(pull_y=4)
    s.use("Default")
    return s


class LinkTest(unittest.TestCase):
    def test_exe_name_is_normalised(self):
        s = three_profiles()
        self.assertTrue(s.link("Apex", '  "C:\\Games\\Apex\\R5Apex.EXE" '))
        self.assertEqual(s.links["Apex"], "r5apex.exe")
        self.assertTrue(s.link("CS", "cs2"))
        self.assertEqual(s.links["CS"], "cs2.exe")

    def test_bad_links_are_refused(self):
        s = three_profiles()
        self.assertFalse(s.link("Nope", "game.exe"))
        self.assertFalse(s.link("Apex", "   "))
        self.assertFalse(s.link("Apex", ".exe"))
        self.assertEqual(s.links, {})

    def test_a_game_links_to_one_profile(self):
        s = three_profiles()
        s.link("Apex", "game.exe")
        s.link("CS", "game.exe")
        self.assertEqual(s.links, {"CS": "game.exe"})

    def test_lookup(self):
        s = three_profiles()
        s.link("Apex", "r5apex.exe")
        self.assertEqual(s.profile_for_exe("R5Apex.exe"), "Apex")
        self.assertIsNone(s.profile_for_exe("notepad.exe"))
        self.assertIsNone(s.profile_for_exe(""))

    def test_rename_and_delete_keep_links_right(self):
        s = three_profiles()
        s.link("Apex", "r5apex.exe")
        s.rename("Apex", "Apex Legends")
        self.assertEqual(s.links, {"Apex Legends": "r5apex.exe"})
        s.delete("Apex Legends")
        self.assertEqual(s.links, {})

    def test_unlink(self):
        s = three_profiles()
        s.link("Apex", "r5apex.exe")
        self.assertTrue(s.unlink("Apex"))
        self.assertFalse(s.unlink("Apex"))
        self.assertIsNone(s.profile_for_exe("r5apex.exe"))


class LinkFileTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self._old = ui.SETTINGS_PATH
        ui.SETTINGS_PATH = os.path.join(self.dir, "settings.json")

    def tearDown(self):
        ui.SETTINGS_PATH = self._old
        shutil.rmtree(self.dir)

    def test_links_survive_save_and_load(self):
        s = three_profiles()
        s.link("Apex", "r5apex.exe")
        s.save()
        t = ui.Settings()
        t.load()
        self.assertEqual(t.links, {"Apex": "r5apex.exe"})
        self.assertFalse(t.dirty)

    def test_junk_links_are_dropped_without_losing_profiles(self):
        with open(ui.SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump({"active": "A", "profiles": {"A": {"pull_y": 3}},
                       "links": {"A": 5, "Gone": "x.exe"}}, f)
        s = ui.Settings()
        s.load()
        self.assertEqual(s.links, {})
        self.assertEqual(s.pull_y, 3)
        self.assertEqual(s.load_error, "")

    def test_old_file_without_links_loads(self):
        with open(ui.SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump({"active": "A", "profiles": {"A": {"pull_y": 3}}}, f)
        s = ui.Settings()
        s.load()
        self.assertEqual(s.links, {})


class AutoSwitchLoopTest(unittest.TestCase):
    def test_switches_when_the_game_comes_to_front(self):
        s = three_profiles()
        s.link("Apex", "r5apex.exe")
        worker, clock, inp = patch(self, s, 3.0)
        inp.front = "explorer.exe"
        clock.at(1.0, lambda: setattr(inp, "front", "r5apex.exe"))
        worker._loop()
        self.assertEqual(s.active, "Apex")
        self.assertEqual(s.pull_y, 8)
        self.assertEqual(s.notice[1], "Profile: Apex (auto)")

    def test_switch_happens_within_half_a_second(self):
        s = three_profiles()
        s.link("CS", "cs2.exe")
        worker, clock, inp = patch(self, s, 1.56)
        clock.at(1.0, lambda: setattr(inp, "front", "cs2.exe"))
        worker._loop()
        self.assertEqual(s.active, "CS")

    def test_f4_inside_the_game_is_not_undone(self):
        s = three_profiles()
        s.link("Apex", "r5apex.exe")
        worker, clock, inp = patch(self, s, 4.0)
        inp.front = "r5apex.exe"
        clock.at(1.0, lambda: inp.held.add(ui.VK_F4))
        clock.at(1.1, lambda: inp.held.discard(ui.VK_F4))
        worker._loop()
        self.assertEqual(s.active, "CS")  # F4 from Apex -> CS, and it stays

    def test_unlinked_program_changes_nothing(self):
        s = three_profiles()
        s.link("Apex", "r5apex.exe")
        s.use("CS")
        worker, clock, inp = patch(self, s, 2.0)
        clock.at(0.5, lambda: setattr(inp, "front", "chrome.exe"))
        worker._loop()
        self.assertEqual(s.active, "CS")

    def test_no_links_no_change(self):
        s = three_profiles()
        worker, clock, inp = patch(self, s, 2.0)
        inp.front = "r5apex.exe"
        worker._loop()
        self.assertEqual(s.active, "Default")


if __name__ == "__main__":
    unittest.main()
