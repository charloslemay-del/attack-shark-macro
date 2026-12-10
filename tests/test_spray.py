"""Start delay, spray limit, sensitivity multiplier and scope multipliers."""

import json
import os
import shutil
import tempfile
import unittest

import winstub  # noqa: F401  (must come before ui)
import macro as m
import ui
from fakes import patch


class SprayGateTest(unittest.TestCase):
    """No pull during the start delay or after the stop."""

    def scale(self, t, delay_ms=0, limit_ms=0, curve=()):
        return ui.Spray(0, 10, 10, delay_ms=delay_ms, limit_ms=limit_ms,
                        curve=curve).rate(t)[1]

    def test_nothing_during_the_start_delay(self):
        self.assertEqual(self.scale(0, delay_ms=80), 0.0)
        self.assertEqual(self.scale(79.9, delay_ms=80), 0.0)
        self.assertEqual(self.scale(80, delay_ms=80), 1.0)

    def test_nothing_after_the_limit(self):
        self.assertEqual(self.scale(1999, limit_ms=2000), 1.0)
        self.assertEqual(self.scale(2000, limit_ms=2000), 0.0)
        self.assertEqual(self.scale(99999), 1.0)  # 0 = no limit

    def test_curve_still_applies_in_between(self):
        self.assertAlmostEqual(
            self.scale(900, delay_ms=50, limit_ms=2000, curve=ui.curve_from_fade(300, 40)), 0.4)


class SprayPathTest(unittest.TestCase):
    def test_delay_holds_the_start(self):
        # 200 px/s: nothing for 100 ms, then the same speed.
        pts = ui.pull_path(0, 10, 50, delay_ms=100)
        self.assertEqual(pts[100], (0, 0))
        self.assertAlmostEqual(pts[-1][1], 180, delta=1)

    def test_limit_stops_the_pull(self):
        pts = ui.pull_path(0, 10, 50, seconds=1.5, limit_ms=600)
        self.assertAlmostEqual(pts[600][1], 120, delta=1)
        self.assertEqual(pts[600], pts[-1])

    def test_multiplier_scales_everything(self):
        flat = ui.pull_path(-1, 10, 50)[-1]
        double = ui.pull_path(-1, 10, 50, mult=2.0)[-1]
        self.assertAlmostEqual(double[0], 2 * flat[0], delta=1)
        self.assertAlmostEqual(double[1], 2 * flat[1], delta=1)

    def test_defaults_match_the_old_path(self):
        self.assertEqual(ui.pull_path(-1.25, 11.5, 50, delay_ms=0, limit_ms=0, mult=1.0),
                         ui.pull_path(-1.25, 11.5, 50))

    def test_preview_covers_the_limit(self):
        self.assertEqual(ui.preview_seconds(0), 1.0)
        self.assertEqual(ui.preview_seconds(600), 1.1)
        self.assertEqual(ui.preview_seconds(3000), 3.5)
        self.assertEqual(ui.preview_seconds(600, ui.curve_from_fade(1000, 40)), 1.6)


class SprayLoopTest(unittest.TestCase):
    def run_loop(self, seconds, setup=None, overhead=0.0, **kw):
        s = ui.Settings()
        s.set(**kw)
        if setup:
            setup(s)
        worker, clock, inp = patch(self, s, seconds, overhead)
        inp.hold_buttons()
        worker._loop()
        return s, inp, clock

    def test_loop_matches_the_preview(self):
        def scoped(s):
            s.set_sens(1.5)
            s.set_scope_mult(2, 1.2)
            s.next_scope(2)
        for kw in (dict(pull_x=-1.25, pull_y=11.5, step_ms=50, delay_ms=80, limit_ms=900),
                   dict(pull_x=0, pull_y=5, step_ms=50, delay_ms=0, limit_ms=0,
                        curve=ui.curve_from_fade(300, 60))):
            s, inp, _ = self.run_loop(1.5, scoped, **kw)
            end = ui.pull_path(kw["pull_x"], kw["pull_y"], 50, seconds=1.5, curve=s.curve,
                               delay_ms=s.delay_ms, limit_ms=s.limit_ms, mult=s.mult())[-1]
            got = inp.total()
            self.assertAlmostEqual(s.mult(), 1.8)
            self.assertAlmostEqual(got[0], end[0], delta=1, msg=kw)
            self.assertAlmostEqual(got[1], end[1], delta=1, msg=kw)

    def test_first_pixel_waits_for_the_delay(self):
        _, inp, clock = self.run_loop(0.5, pull_y=10, step_ms=50, delay_ms=150)
        first = inp.times[0] - 1000.0
        # 150 ms delay, then half a pixel at 200 px/s = 2.5 ms.
        self.assertGreater(first, 0.150)
        self.assertLess(first, 0.155)

    def test_delay_and_limit_restart_on_each_pull(self):
        s = ui.Settings()
        s.set(pull_y=10, step_ms=50, delay_ms=100, limit_ms=300)
        worker, clock, inp = patch(self, s, 1.3)
        inp.hold_buttons()
        clock.at(0.5, inp.release_buttons)
        clock.at(0.6, inp.hold_buttons)
        worker._loop()
        # Each pull moves 100-300 ms in at 200 px/s = 40 px, twice.
        self.assertAlmostEqual(inp.total()[1], 80, delta=2)

    def test_scope_hotkey_cycles_and_shift_goes_back(self):
        s = ui.Settings()
        worker, clock, inp = patch(self, s, 0.2)
        presses = []
        clock.at(0.02, lambda: inp.held.add(0x72))
        clock.at(0.04, lambda: inp.held.discard(0x72))
        clock.at(0.06, lambda: inp.held.add(0x72))
        clock.at(0.08, lambda: inp.held.discard(0x72))
        clock.at(0.09, lambda: presses.append(s.scope))
        clock.at(0.10, lambda: inp.held.update({0x72, ui.VK_SHIFT}))
        clock.at(0.12, lambda: inp.held.difference_update({0x72, ui.VK_SHIFT}))
        clock.at(0.13, lambda: presses.append(s.scope))
        worker._loop()
        self.assertEqual(presses, [2, 1])
        self.assertIn("Scope 2x", s.notice[1])


class AimSettingsTest(unittest.TestCase):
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

    def test_defaults_change_nothing(self):
        s = ui.Settings()
        self.assertEqual((s.delay_ms, s.limit_ms, s.sens, s.scope), (0, 0, 1.0, 0))
        self.assertEqual(s.mult(), 1.0)

    def test_values_are_clamped(self):
        s = ui.Settings()
        s.set(delay_ms=9999, limit_ms=-5)
        s.set_sens(99)
        s.set_scope_mult(4, 0)
        self.assertEqual((s.delay_ms, s.limit_ms), (ui.DELAY_MAX, ui.LIMIT_MIN))
        self.assertEqual((s.sens, s.scope_mult[4]), (ui.MULT_MAX, ui.MULT_MIN))

    def test_round_trip(self):
        s = ui.Settings()
        s.set(delay_ms=60, limit_ms=2500)
        s.set_sens(1.25)
        s.set_scope_mult(3, 1.8)
        s.next_scope(3)
        s.save()
        t = ui.Settings()
        t.load()
        self.assertEqual((t.delay_ms, t.limit_ms), (60, 2500))
        self.assertEqual((t.sens, t.scope, t.scope_mult[3]), (1.25, 3, 1.8))
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["scope"], "4x")

    def test_old_file_loads_unchanged(self):
        self.write({"active": "NEEGY", "profiles": {
            "NEEGY": {"pull_x": 0, "pull_y": 11.5, "step_ms": 50, "jitter": False}}})
        s = ui.Settings()
        s.load()
        self.assertEqual(s.load_error, "")
        self.assertEqual((s.pull_y, s.delay_ms, s.limit_ms, s.mult()), (11.5, 0, 0, 1.0))

    def test_junk_multipliers_fall_back_to_one(self):
        self.write({"active": "A", "profiles": {"A": {}}, "sens": "fast",
                    "scopes": {"2x": float("nan"), "3x": True, "4x": 2.5}, "scope": "9x"})
        s = ui.Settings()
        s.load()
        self.assertEqual(s.load_error, "")
        self.assertEqual((s.sens, s.scope), (1.0, 0))
        self.assertEqual(s.scope_mult, [1.0, 1.0, 1.0, 2.5, 1.0])

    def test_older_hotkeys_keep_their_keys_when_f3_is_taken(self):
        keys = dict(ui.DEFAULT_KEYS)
        for newer in ("scope", "next_gun", "record"):  # a file from before them
            del keys[newer]
        keys["reset"] = 0x72  # the owner had put Reset on F3
        self.write({"active": "A", "profiles": {"A": {}}, "keys": keys})
        s = ui.Settings()
        s.load()
        self.assertEqual(s.keys["reset"], 0x72)
        self.assertEqual(s.keys["scope"], 0x71)  # F2, the next free spare
        self.assertEqual(s.keys["next_gun"], 0x70)  # its F2 went to scope: F1
        self.assertEqual(s.keys["record"], 0x2D)  # Insert was free
        self.assertEqual(len(set(s.keys.values())), len(s.keys))


class SprayPrecisionTest(unittest.TestCase):
    """Every pixel on time through the whole spray, also where it starts,
    ramps and stops between two passes of the loop."""

    def test_distance_is_exact_across_corners(self):
        def moved(t0, t1, **kw):
            return ui.Spray(0, 1, 1, **kw).moved(t0, t1)[1]
        # Half of 0..10 ms is start delay: 5 px at 1 px/ms.
        self.assertAlmostEqual(moved(0, 10, delay_ms=5), 5.0)
        # Stop at 8 ms: 3 of the 5 ms pull.
        self.assertAlmostEqual(moved(5, 10, limit_ms=8), 3.0)
        # Whole ramp from 1 to 0.5 over 100 ms: 75 px.
        self.assertAlmostEqual(moved(100, 200, curve=ui.curve_from_fade(100, 50)), 75.0)
        self.assertEqual(moved(7, 7, delay_ms=5), 0.0)

    def run_spray(self, overhead=0.0):
        import bisect
        import bench_pull as b
        s = ui.Settings()
        s.set(pull_y=b.PULL_Y, step_ms=b.STEP_MS, **b.SPRAY)
        s.set_sens(b.SPRAY_SENS)
        worker, clock, inp = patch(self, s, b.HOLD_S, overhead)
        inp.hold_buttons()
        worker._loop()
        ideal = b.ideal_path(b.SPRAY)
        late, pos = [], 0
        for t, (dx, dy) in zip(inp.times, inp.moves):
            for _ in range(dy):
                pos += 1
                due = bisect.bisect_left(ideal, pos - 0.5) / 100.0
                late.append((t - 1000.0) * 1000.0 - due)
        return inp, late, ideal

    def test_every_pixel_on_time(self):
        inp, late, ideal = self.run_spray()
        self.assertEqual(max(abs(dy) for _, dy in inp.moves), 1)  # no jumps
        self.assertLess(max(late), 0.2)
        self.assertGreater(min(late), 0.0)
        self.assertAlmostEqual(len(late), ideal[-400], delta=1)

    def test_first_pixel_after_the_delay_with_a_limit_set(self):
        # Used to wake 5 ms at a time during the delay when a limit was set,
        # so the first pixels came 3.5 ms late and two at once.
        inp, late, _ = self.run_spray()
        self.assertLess(late[0], 0.2)
        self.assertEqual(inp.moves[0], (0, 1))

    def test_on_time_with_late_os_wakeups(self):
        _, late, _ = self.run_spray(overhead=0.0003)
        self.assertLess(max(late), 0.5)

    def test_no_jitter_outside_the_spray(self):
        s = ui.Settings()
        s.set(pull_y=0, pull_x=0, step_ms=10, jitter=True, delay_ms=200, limit_ms=800)
        worker, clock, inp = patch(self, s, 1.0)
        inp.hold_buttons()
        worker._loop()
        times = [(t - 1000.0) for t, (dx, _) in zip(inp.times, inp.moves) if dx]
        self.assertTrue(times)  # it does wiggle inside the spray
        for t in times:
            self.assertTrue(0.2 <= t <= 0.801, t)


if __name__ == "__main__":
    unittest.main()
