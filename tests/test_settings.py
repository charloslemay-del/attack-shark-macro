"""Settings: profiles, clamping, undo, and settings.json load/save."""

import json
import os
import shutil
import tempfile
import unittest

import winstub  # noqa: F401  (must come before ui)
import macro as m
import ui


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "settings.json")
        self._old_path = ui.SETTINGS_PATH
        ui.SETTINGS_PATH = self.path

    def tearDown(self):
        ui.SETTINGS_PATH = self._old_path
        shutil.rmtree(self.dir)

    def write(self, text):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)

    def read(self):
        with open(self.path, encoding="utf-8") as f:
            return f.read()

    # --- values
    def test_defaults(self):
        s = ui.Settings()
        self.assertEqual(s.names(), ["Default"])
        self.assertEqual((s.pull_x, s.pull_y, s.step_ms, s.jitter),
                         (0.0, m.DEFAULT_PULL_Y, m.DEFAULT_STEP_MS, False))

    def test_set_clamps_and_rounds(self):
        s = ui.Settings()
        s.set(pull_y=99, pull_x=-99, step_ms=1)
        self.assertEqual((s.pull_y, s.pull_x, s.step_ms), (ui.Y_MAX, ui.X_MIN, m.MIN_STEP_MS))
        s.set(pull_y=-1, pull_x=99, step_ms=5000)
        self.assertEqual((s.pull_y, s.pull_x, s.step_ms), (ui.Y_MIN, ui.X_MAX, m.MAX_STEP_MS))
        s.set(pull_y=1.23456)
        self.assertEqual(s.pull_y, 1.23)
        self.assertEqual(s.profiles["Default"]["pull_y"], 1.23)

    def test_reset_only_touches_active_profile(self):
        s = ui.Settings()
        s.set(pull_y=4)
        s.add("Other")
        s.set(pull_y=7)
        s.reset()
        self.assertEqual(s.pull_y, m.DEFAULT_PULL_Y)
        self.assertEqual(s.profiles["Default"]["pull_y"], 4)

    # --- profiles
    def test_add_copies_current_and_limits(self):
        s = ui.Settings()
        s.set(pull_y=3)
        self.assertTrue(s.add("  Game  "))
        self.assertEqual(s.active, "Game")
        self.assertEqual(s.profiles["Game"]["pull_y"], 3)
        self.assertFalse(s.add("Game"))       # duplicate
        self.assertFalse(s.add("   "))        # blank
        for n in ("a", "b", "c"):
            self.assertTrue(s.add(n))
        self.assertFalse(s.add("sixth"))      # MAX_PROFILES
        self.assertEqual(len(s.names()), ui.MAX_PROFILES)

    def test_name_is_cut_to_16(self):
        s = ui.Settings()
        s.add("A" * 30)
        self.assertEqual(s.active, "A" * 16)

    def test_rename_keeps_order_and_active(self):
        s = ui.Settings()
        s.add("B")
        s.add("C")
        s.use("B")
        self.assertTrue(s.rename("B", "Bee"))
        self.assertEqual(s.names(), ["Default", "Bee", "C"])
        self.assertEqual(s.active, "Bee")
        self.assertFalse(s.rename("Bee", "C"))
        self.assertFalse(s.rename("nope", "Z"))

    def test_delete(self):
        s = ui.Settings()
        self.assertFalse(s.delete("Default"))  # never delete the last one
        s.set(pull_y=2)
        s.add("B")
        s.set(pull_y=9)
        self.assertTrue(s.delete("B"))
        self.assertEqual(s.active, "Default")
        self.assertEqual(s.pull_y, 2)

    def test_next_profile_wraps_both_ways(self):
        s = ui.Settings()
        s.add("B")
        s.add("C")
        s.use("Default")
        s.next_profile()
        self.assertEqual(s.active, "B")
        s.next_profile(-1)
        s.next_profile(-1)
        self.assertEqual(s.active, "C")

    def test_switching_profiles_loads_their_values(self):
        s = ui.Settings()
        s.set(pull_y=1, step_ms=50)
        s.add("B")
        s.set(pull_y=6, jitter=True)
        s.use("Default")
        self.assertEqual((s.pull_y, s.step_ms, s.jitter), (1, 50, False))
        s.use("B")
        self.assertEqual((s.pull_y, s.step_ms, s.jitter), (6, 50, True))

    # --- undo
    def test_undo_steps_back_through_checkpoints(self):
        s = ui.Settings()
        s.set(pull_y=1)
        s.checkpoint()
        s.set(pull_y=2)
        s.checkpoint()
        s.set(pull_y=3)  # not checkpointed yet: undo still returns to 2
        self.assertTrue(s.undo())
        self.assertEqual(s.pull_y, 2)
        self.assertTrue(s.undo())
        self.assertEqual(s.pull_y, 1)
        self.assertTrue(s.undo())
        self.assertEqual(s.pull_y, m.DEFAULT_PULL_Y)
        self.assertFalse(s.undo())

    def test_undo_history_is_capped(self):
        s = ui.Settings()
        for i in range(60):
            s.set(pull_y=i % 20 + 0.25)
            s.checkpoint()
        self.assertEqual(len(s.history), 40)

    # --- file
    def test_save_then_load_round_trip(self):
        s = ui.Settings()
        s.set(pull_y=2.5, pull_x=-1.25, step_ms=40, jitter=True)
        s.add("Apex")
        s.set(pull_y=7)
        s.on_top = True
        s.hud = False
        s.save()
        t = ui.Settings()
        t.load()
        self.assertEqual(t.names(), ["Default", "Apex"])
        self.assertEqual(t.active, "Apex")
        self.assertEqual((t.pull_y, t.pull_x, t.step_ms, t.jitter), (7, -1.25, 40, True))
        self.assertEqual(t.profiles["Default"]["pull_y"], 2.5)
        self.assertTrue(t.on_top)
        self.assertFalse(t.hud)
        self.assertFalse(t.dirty)
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_missing_file_gives_defaults(self):
        s = ui.Settings()
        s.load()
        self.assertEqual(s.names(), ["Default"])
        self.assertFalse(s.dirty)

    def test_old_flat_format_migrates(self):
        self.write(json.dumps({"pull_x": -0.5, "pull_y": 1.5, "step_ms": 80, "jitter": True}))
        s = ui.Settings()
        s.load()
        self.assertEqual(s.names(), ["Default"])
        self.assertEqual((s.pull_x, s.pull_y, s.step_ms, s.jitter), (-0.5, 1.5, 80, True))

    def test_sway_profile_starts_centred(self):
        self.write(json.dumps({"active": "A", "profiles": {"A": {"pull_x": 4, "sway": 3}}}))
        s = ui.Settings()
        s.load()
        self.assertEqual(s.pull_x, 0.0)

    def test_out_of_range_values_are_clamped_on_load(self):
        self.write(json.dumps({"active": "A", "profiles": {
            "A": {"pull_x": 50, "pull_y": -3, "step_ms": 0, "jitter": 1}}}))
        s = ui.Settings()
        s.load()
        self.assertEqual((s.pull_x, s.pull_y, s.step_ms, s.jitter),
                         (ui.X_MAX, ui.Y_MIN, m.MIN_STEP_MS, True))

    def test_unknown_active_falls_back_to_first(self):
        self.write(json.dumps({"active": "gone", "profiles": {"A": {"pull_y": 2}, "B": {}}}))
        s = ui.Settings()
        s.load()
        self.assertEqual(s.active, "A")

    def test_more_than_five_profiles_are_cut(self):
        self.write(json.dumps({"profiles": {str(i): {} for i in range(8)}}))
        s = ui.Settings()
        s.load()
        self.assertEqual(len(s.names()), ui.MAX_PROFILES)

    def test_missing_keys_use_defaults_not_the_previous_profile(self):
        self.write(json.dumps({"active": "B", "profiles": {
            "A": {"pull_y": 9, "step_ms": 30, "jitter": True}, "B": {}}}))
        s = ui.Settings()
        s.load()
        s.use("A")
        s.use("B")
        self.assertEqual((s.pull_y, s.step_ms, s.jitter),
                         (m.DEFAULT_PULL_Y, m.DEFAULT_STEP_MS, False))

    def test_unreadable_file_is_kept_not_overwritten(self):
        broken = '{"active": "A", "profiles": {"A": {"pull_y": 3},}}'  # trailing comma
        self.write(broken)
        s = ui.Settings()
        s.load()
        s.set(pull_y=1)
        s.save()
        with open(self.path + ".bad", encoding="utf-8") as f:
            self.assertEqual(f.read(), broken)
        self.assertTrue(s.load_error)

    def test_junk_values_keep_the_file_and_leave_clean_defaults(self):
        broken = json.dumps({"active": "B", "profiles": {"A": {"pull_y": 2},
                                                          "B": {"pull_y": "lots"}}})
        self.write(broken)
        s = ui.Settings()
        s.load()
        self.assertEqual(s.names(), ["Default"])
        self.assertEqual(s.pull_y, m.DEFAULT_PULL_Y)
        with open(self.path + ".bad", encoding="utf-8") as f:
            self.assertEqual(f.read(), broken)

    def test_nan_is_rejected(self):
        self.write('{"profiles": {"A": {"pull_y": NaN}}}')
        s = ui.Settings()
        s.load()
        self.assertEqual(s.pull_y, m.DEFAULT_PULL_Y)
        s.save()
        self.assertNotIn("NaN", self.read())

    def test_non_object_json_is_kept(self):
        for text in ('[["pull_y", 2]]', '5', '"hello"', 'null'):
            self.write(text)
            s = ui.Settings()
            s.load()
            self.assertEqual(s.names(), ["Default"], text)
            self.assertTrue(s.load_error, text)

    def test_good_file_leaves_no_bad_copy(self):
        ui.Settings().save()
        s = ui.Settings()
        s.load()
        self.assertFalse(os.path.exists(self.path + ".bad"))
        self.assertEqual(s.load_error, "")


if __name__ == "__main__":
    unittest.main()
