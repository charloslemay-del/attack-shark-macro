"""The live pull preview: pull_path must match what the macro really does."""

import unittest

import winstub  # noqa: F401  (must come before ui)
import macro as m
import ui
from fakes import patch


class PullPathTest(unittest.TestCase):
    def test_distance_matches_the_speed(self):
        cases = [(0, 0.5, 100, 0, 5), (0, 11.5, 50, 0, 230), (-3, 5, 100, -30, 50),
                 (2.5, 0, 100, 25, 0), (0, 20, 10, 0, 2000)]
        for px, py, ms, want_x, want_y in cases:
            end = ui.pull_path(px, py, ms)[-1]
            self.assertAlmostEqual(end[0], want_x, delta=1, msg=(px, py, ms))
            self.assertAlmostEqual(end[1], want_y, delta=1, msg=(px, py, ms))

    def test_one_point_per_tick_starting_at_zero(self):
        pts = ui.pull_path(0, 1, 100, seconds=0.5)
        self.assertEqual(len(pts), 501)
        self.assertEqual(pts[0], (0, 0))

    def test_no_move_bigger_than_the_cap(self):
        pts = ui.pull_path(-10, 20, 10)
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            self.assertLessEqual(abs(x1 - x0), m.MAX_STEP)
            self.assertLessEqual(abs(y1 - y0), m.MAX_STEP)

    def test_zero_pull_stays_put(self):
        self.assertEqual(set(ui.pull_path(0, 0, 100)), {(0, 0)})

    def test_slow_pull_moves_in_whole_pixels(self):
        # 0.5 px per 100 ms: one pixel every 200 ms, each one when the ideal
        # path is half way to it (100 ms, 300 ms, ...), nothing in between.
        pts = ui.pull_path(0, 0.5, 100)
        ys = [y for _, y in pts]
        self.assertEqual(ys[99], 0)
        self.assertEqual(ys[101], 1)
        self.assertEqual(ys[299], 1)
        self.assertEqual(ys[301], 2)
        self.assertEqual(ys[-1], 5)

    def test_never_more_than_half_a_pixel_off_the_ideal_path(self):
        for px, py, ms in ((0, 11.5, 50), (-1.25, 0.5, 100), (3.75, 7, 30), (0, 2, 10)):
            pts = ui.pull_path(px, py, ms)
            for t, (x, y) in enumerate(pts):
                self.assertLessEqual(abs(x - px * t / ms), 0.5 + 1e-9, (px, py, ms, t))
                self.assertLessEqual(abs(y - py * t / ms), 0.5 + 1e-9, (px, py, ms, t))

    def test_matches_the_real_loop(self):
        # Same settings through MacroWorker._loop with a fake 1 ms clock:
        # the moves must add up to the same place as the preview.
        for kw in (dict(pull_x=-1.25, pull_y=11.5, step_ms=50),
                   dict(pull_x=0.25, pull_y=0.5, step_ms=100),
                   dict(pull_x=0, pull_y=20, step_ms=10)):
            s = ui.Settings()
            s.set(**kw)
            worker, clock, inp = patch(self, s, 1.0)
            inp.hold_buttons()
            worker._loop()
            end = ui.pull_path(kw["pull_x"], kw["pull_y"], kw["step_ms"])[-1]
            got = inp.total()
            self.assertAlmostEqual(got[0], end[0], delta=1, msg=kw)
            self.assertAlmostEqual(got[1], end[1], delta=1, msg=kw)


class PullTickTest(unittest.TestCase):
    def test_rounds_to_the_nearest_pixel_and_carries_the_rest(self):
        dx, dy, ax, ay = ui.pull_tick(0.0, 0.0, 0.3, 0.6, 1.0, 1.0)
        self.assertEqual((dx, dy), (0, 1))      # 0.6 rounds up, 0.3 down
        self.assertAlmostEqual(ay, -0.4)        # now 0.4 px ahead of the path
        dx, dy, ax, ay = ui.pull_tick(ax, ay, 0.3, 0.6, 1.0, 1.0)
        self.assertEqual((dx, dy), (1, 0))      # x reaches 0.6, y only 0.2
        self.assertAlmostEqual(ax, -0.4)
        self.assertAlmostEqual(ay, 0.2)

    def test_backlog_is_limited(self):
        dx, dy, ax, ay = ui.pull_tick(0.0, 0.0, 0, 20, 10, 50)  # 100 px due at once
        self.assertEqual(dy, m.MAX_STEP)
        self.assertEqual(ay, 2 * m.MAX_STEP)

    def test_negative_is_symmetric(self):
        self.assertEqual(ui.pull_tick(0.0, 0.0, -0.6, 0, 1, 2)[0], -1)


if __name__ == "__main__":
    unittest.main()
