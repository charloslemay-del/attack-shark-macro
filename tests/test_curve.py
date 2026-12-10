"""Recoil curve: the pull changes strength part way through a spray.

The curve is the Strength part of the recoil pattern. These tests use the
shape of the older two-slider curve ("change after", "then pull at", over
100 ms), which settings files from older versions are turned into.
"""

import json
import os
import shutil
import tempfile
import unittest

import winstub  # noqa: F401  (must come before ui)
import ui
from fakes import patch

fade = ui.curve_from_fade


class CurveStrengthTest(unittest.TestCase):
    def strength(self, t, fade_ms, late_pct):
        return ui.Spray(0, 10, 50, curve=fade(fade_ms, late_pct)).strength(t)

    def test_off_is_flat(self):
        self.assertEqual(fade(0, 40), ())
        self.assertEqual(fade(300, 100), ())
        for t in (0, 50, 500, 5000):
            self.assertEqual(ui.Spray(0, 10, 50).strength(t), 1.0)

    def test_full_strength_until_the_change(self):
        self.assertEqual(self.strength(0, 300, 40), 1.0)
        self.assertEqual(self.strength(300, 300, 40), 1.0)

    def test_ramps_in_a_straight_line(self):
        self.assertAlmostEqual(self.strength(350, 300, 40), 0.7)
        self.assertAlmostEqual(self.strength(350, 300, 200), 1.5)

    def test_holds_the_late_strength(self):
        self.assertAlmostEqual(self.strength(400, 300, 40), 0.4)
        self.assertAlmostEqual(self.strength(9000, 300, 0), 0.0)


class CurvePathTest(unittest.TestCase):
    def test_off_matches_the_flat_path(self):
        self.assertEqual(ui.pull_path(-1.25, 11.5, 50, curve=fade(0, 30)),
                         ui.pull_path(-1.25, 11.5, 50))
        self.assertEqual(ui.pull_path(0, 11.5, 50, curve=((0, 100), (400, 100))),
                         ui.pull_path(0, 11.5, 50))

    def test_same_as_flat_before_the_change(self):
        flat = ui.pull_path(0, 10, 50)
        curved = ui.pull_path(0, 10, 50, curve=fade(400, 50))
        self.assertEqual(curved[:401], flat[:401])

    def test_late_speed_follows_the_percentage(self):
        # 10 px per 50 ms = 200 px/s, then 50% = 100 px/s after the ramp.
        pts = ui.pull_path(0, 10, 50, seconds=1.5, curve=fade(400, 50))
        late = pts[1500][1] - pts[500][1]
        self.assertAlmostEqual(late, 100, delta=1)
        # 0.4 s at 200 + 0.1 s ramp at ~150 + 1 s at 100 = 195 px.
        self.assertAlmostEqual(pts[-1][1], 195, delta=1)

    def test_curve_can_stop_the_pull(self):
        pts = ui.pull_path(0, 10, 50, seconds=1.5, curve=fade(200, 0))
        self.assertEqual(pts[400], pts[-1])

    def test_preview_shows_the_whole_curve(self):
        self.assertEqual(ui.preview_seconds(), 1.0)
        self.assertEqual(ui.preview_seconds(curve=fade(300, 40)), 1.0)
        self.assertEqual(ui.preview_seconds(curve=fade(1000, 40)), 1.6)
        self.assertEqual(ui.preview_seconds(curve=fade(2000, 40)), 2.6)


class CurveLoopTest(unittest.TestCase):
    def run_loop(self, seconds, overhead=0.0, **kw):
        s = ui.Settings()
        s.set(**kw)
        worker, clock, inp = patch(self, s, seconds, overhead)
        inp.hold_buttons()
        worker._loop()
        return inp, clock

    def test_loop_matches_the_preview(self):
        for kw in (dict(pull_x=-1.25, pull_y=11.5, step_ms=50, curve=fade(300, 40)),
                   dict(pull_x=0, pull_y=5, step_ms=50, curve=fade(200, 180)),
                   dict(pull_x=0.5, pull_y=10, step_ms=50, curve=fade(500, 0))):
            inp, _ = self.run_loop(1.5, **kw)
            end = ui.pull_path(kw["pull_x"], kw["pull_y"], kw["step_ms"], seconds=1.5,
                               curve=kw["curve"])[-1]
            got = inp.total()
            self.assertAlmostEqual(got[0], end[0], delta=1, msg=kw)
            self.assertAlmostEqual(got[1], end[1], delta=1, msg=kw)

    def test_late_wakeups_still_follow_the_curve(self):
        inp, _ = self.run_loop(1.5, overhead=0.0008, pull_y=10, step_ms=50,
                               curve=fade(400, 50))
        self.assertAlmostEqual(inp.total()[1], 195, delta=2)

    def test_curve_starts_over_on_each_pull(self):
        s = ui.Settings()
        s.set(pull_y=10, step_ms=50, curve=fade(200, 0))
        worker, clock, inp = patch(self, s, 1.3)
        inp.hold_buttons()
        clock.at(0.5, inp.release_buttons)
        clock.at(0.6, inp.hold_buttons)
        worker._loop()
        # Each pull moves only during its first 300 ms: 200 ms at 200 px/s
        # plus the 100 ms ramp down at half that = 50 px, twice.
        self.assertAlmostEqual(inp.total()[1], 100, delta=2)


class CurveSettingsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "settings.json")
        self._old_path = ui.SETTINGS_PATH
        ui.SETTINGS_PATH = self.path

    def tearDown(self):
        ui.SETTINGS_PATH = self._old_path
        shutil.rmtree(self.dir)

    def write(self, data):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def test_default_is_off(self):
        self.assertEqual(ui.Settings().curve, ())

    def test_clamped_and_rounded(self):
        s = ui.Settings()
        s.set(curve=((0, 999), (99999, -5)))
        self.assertEqual(s.curve, ((0.0, ui.STRENGTH_MAX), (ui.PATTERN_T_MAX, ui.STRENGTH_MIN)))

    def test_saved_per_profile(self):
        s = ui.Settings()
        s.set(curve=fade(300, 40))
        s.add("Smg")
        s.set(curve=())
        s.save()
        t = ui.Settings()
        t.load()
        self.assertEqual(t.curve, ())
        t.use("Default")
        self.assertEqual(t.curve, fade(300, 40))

    def test_old_profiles_load_with_the_curve_off(self):
        self.write({"active": "NEEGY", "profiles": {
            "NEEGY": {"pull_x": 0, "pull_y": 11.5, "step_ms": 50, "jitter": False}}})
        s = ui.Settings()
        s.load()
        self.assertEqual(s.load_error, "")
        self.assertEqual((s.pull_y, s.curve, s.drift), (11.5, (), ()))

    def test_two_slider_curve_becomes_the_same_pattern(self):
        # A profile saved by the version with "Change after" / "Then pull at".
        self.write({"active": "NEEGY", "profiles": {"NEEGY": {
            "pull_x": 0, "pull_y": 11.5, "step_ms": 50, "jitter": False,
            "fade_ms": 400, "late_pct": 40, "delay_ms": 0, "limit_ms": 0}}})
        s = ui.Settings()
        s.load()
        self.assertEqual(s.load_error, "")
        self.assertEqual(s.curve, ((0.0, 100.0), (400.0, 100.0), (500.0, 40.0)))
        s.save()
        with open(self.path, encoding="utf-8") as f:
            saved = json.load(f)["profiles"]["NEEGY"]
        self.assertEqual(saved["curve"], [[0.0, 100.0], [400.0, 100.0], [500.0, 40.0]])
        self.assertNotIn("fade_ms", saved)

    def test_junk_curve_value_keeps_the_file(self):
        self.write({"active": "A", "profiles": {"A": {"pull_y": 3, "fade_ms": "x"}}})
        s = ui.Settings()
        s.load()
        self.assertTrue(os.path.exists(self.path + ".bad"))


if __name__ == "__main__":
    unittest.main()
