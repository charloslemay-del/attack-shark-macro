"""Backing patterns up to a file and importing them back."""

import json
import os
import shutil
import tempfile
import unittest

import winstub  # noqa: F401  (must come before ui)
import ui

ZIG = ((0.0, 100.0), (300.0, 140.0), (800.0, 60.0))


class PatternsFileTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self._old = ui.SETTINGS_PATH
        ui.SETTINGS_PATH = os.path.join(self.dir, "settings.json")

    def tearDown(self):
        ui.SETTINGS_PATH = self._old
        shutil.rmtree(self.dir)

    def made(self):
        s = ui.Settings()
        s.set(pull_y=7.5, curve=ZIG)
        s.add_gun("R4-C")
        s.set(pull_y=12.0, drift=((0.0, 1.5),))
        s.add("Other")
        return s

    def test_round_trip_through_a_file(self):
        s = self.made()
        data = json.loads(json.dumps(s.export_patterns()))
        t = ui.Settings()
        added, replaced, left = t.import_patterns(data)
        self.assertEqual((added, replaced, left), (3, 1, 0))  # Default's Gun 1 replaced
        t.use("Default")
        self.assertEqual(sorted(t.gun_names()), ["Gun 1", "R4-C"])
        t.use_gun("Gun 1")
        self.assertEqual((t.pull_y, t.curve), (7.5, ZIG))
        t.use_gun("R4-C")
        self.assertEqual((t.pull_y, t.drift), (12.0, ((0.0, 1.5),)))
        self.assertIn("Other", t.names())

    def test_replacing_the_gun_in_use_changes_what_pulls(self):
        s = self.made()
        data = s.export_patterns()
        t = ui.Settings()
        t.add_gun("R4-C")
        t.set(pull_y=1.0)
        v = t.version
        t.import_patterns(data)
        self.assertEqual(t.current_gun(), "R4-C")
        self.assertEqual(t.pull_y, 12.0)
        self.assertGreater(t.version, v)
        self.assertIs(t.profiles["Default"], t.guns["Default"]["R4-C"])

    def test_too_many_and_junk_are_left_out(self):
        t = ui.Settings()
        guns = {f"G{i}": {"pull_y": 2} for i in range(ui.MAX_GUNS + 2)}
        guns["bad"] = {"pull_y": "lots"}
        added, replaced, left = t.import_patterns({"profiles": {"Default": {"guns": guns}}})
        self.assertEqual(len(t.gun_names()), ui.MAX_GUNS)
        self.assertEqual(left, 4)  # Gun 1 was there already: 5 fit, 3 too many, 1 junk
        with self.assertRaises(ValueError):
            t.import_patterns(["nope"])

    def test_buttons_in_settings(self):
        import tkinter as tk
        from test_pattern import PatternGraphTest
        case = PatternGraphTest("test_record_from_the_screen")
        case.setUp()
        try:
            app = case.app
            app._open_settings()
            app.s.set(pull_y=9.25)
            path = os.path.join(self.dir, "backup.json")
            app._export_patterns(path)
            self.assertIn("Saved 1 guns", app.file_note.cget("text"))
            app.s.set(pull_y=1.0)
            app._import_patterns(path)
            self.assertEqual(app.s.pull_y, 9.25)
            self.assertTrue(os.path.exists(ui.SETTINGS_PATH + ".before-import"))
            self.assertIn("1 replaced", app.file_note.cget("text"))
            with open(path, "w") as f:
                f.write("{broken")
            app._import_patterns(path)
            self.assertIn("Couldn't import", app.file_note.cget("text"))
            app._close_settings()
        finally:
            case.tearDown()
        self.assertIsNotNone(tk)


if __name__ == "__main__":
    unittest.main()
