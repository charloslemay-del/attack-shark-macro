"""Pull timing: each pixel goes out when it is due, a pull starts within
1 ms of pressing, and the loop doesn't wake up more than it needs to."""

import unittest

import winstub  # noqa: F401  (must come before ui)
import macro as m
import ui
from fakes import patch


def settings(**kw):
    s = ui.Settings()
    s.set(**kw)
    return s


class NextPixelWaitTest(unittest.TestCase):
    def test_time_to_half_a_pixel(self):
        # 230 px/s = 0.23 px/ms: from 0, the path is half a pixel on at 2.17 ms
        self.assertAlmostEqual(ui.next_pixel_wait(0, 0, 0, 11.5, 50), 0.5 / 0.23)
        self.assertAlmostEqual(ui.next_pixel_wait(0, -0.4, 0, 11.5, 50), 0.9 / 0.23)

    def test_negative_and_both_axes(self):
        self.assertAlmostEqual(ui.next_pixel_wait(0, 0, -1, 0, 10), 5.0)
        # x due in 5 ms, y in 1 ms: the sooner wins
        self.assertAlmostEqual(ui.next_pixel_wait(0, 0, 1, 5, 10), 1.0)

    def test_never(self):
        self.assertEqual(ui.next_pixel_wait(0.3, -0.2, 0, 0, 100), float("inf"))

    def test_already_due(self):
        self.assertEqual(ui.next_pixel_wait(0, 2.0, 0, 20, 10), 0.0)  # backlog past the cap

    def test_matches_pull_tick(self):
        # Waiting exactly that long makes pull_tick move; a hair less doesn't.
        for px, py, ms, ax, ay in ((0, 11.5, 50, 0, 0), (-3, 0.5, 100, -0.2, 0.1),
                                   (1.25, 0, 30, 0.45, 0)):
            w = ui.next_pixel_wait(ax, ay, px, py, ms)
            self.assertEqual(ui.pull_tick(ax, ay, px, py, ms, w * 0.999)[:2], (0, 0))
            self.assertNotEqual(ui.pull_tick(ax, ay, px, py, ms, w * 1.001)[:2], (0, 0))


class PullSleepTest(unittest.TestCase):
    def test_wakes_just_after_the_pixel(self):
        self.assertAlmostEqual(ui.pull_sleep(0.00217), 0.00217 + ui.WAKE_MARGIN_S)

    def test_long_waits_are_split_without_a_tiny_last_piece(self):
        self.assertEqual(ui.pull_sleep(0.200), ui.MAX_PULL_WAIT_S)
        self.assertAlmostEqual(ui.pull_sleep(0.0052), 0.0042)  # leaves 1 ms, not 0.2 ms
        self.assertEqual(ui.pull_sleep(float("inf")), ui.MAX_PULL_WAIT_S)

    def test_fast_pulls_wake_every_millisecond(self):
        self.assertEqual(ui.pull_sleep(0.0), ui.MIN_PULL_WAIT_S)
        self.assertEqual(ui.pull_sleep(0.0003), ui.MIN_PULL_WAIT_S)


class LoopTimingTest(unittest.TestCase):
    def pull(self, seconds=1.0, press_at=0.1003, **kw):
        s = settings(**kw)
        worker, clock, inp = patch(self, s, press_at + seconds)
        start = clock.now
        clock.at(press_at, inp.hold_buttons)
        worker._loop()
        return worker, clock, inp, start + press_at

    def test_every_pixel_on_time(self):
        # 230 px/s, pressed between two polls: every pixel within 1.2 ms of
        # the moment the ideal path is half way to it (1 ms to see the
        # press, plus the small wake margin), never early.
        _, _, inp, pressed = self.pull(pull_y=11.5, step_ms=50)
        rate = 11.5 / 50
        pos = 0
        for (dx, dy), t in zip(inp.moves, inp.times):
            pos += dy
            late_ms = (t - pressed) * 1000 - (pos - 0.5) / rate
            self.assertGreaterEqual(late_ms, -0.01)
            self.assertLessEqual(late_ms, 1.2)
        self.assertAlmostEqual(pos, 230, delta=1)

    def test_one_pixel_per_move_below_1000_px_per_s(self):
        for kw in (dict(pull_y=11.5, step_ms=50), dict(pull_y=9.5, pull_x=-3, step_ms=10),
                   dict(pull_y=0.5, step_ms=100)):
            _, _, inp, _ = self.pull(**kw)
            self.assertTrue(inp.moves, kw)
            self.assertTrue(all(abs(dx) <= 1 and abs(dy) <= 1 for dx, dy in inp.moves), kw)

    def test_fewer_wakeups_while_pulling(self):
        # The old loop woke 1000 times a second. Now: about once per pixel,
        # and at least every 5 ms.
        _, clock, inp, _ = self.pull(seconds=2.0, press_at=0.0, pull_y=11.5, step_ms=50)
        self.assertLessEqual(clock.sleeps / 2.0, 260)
        _, clock, _, _ = self.pull(seconds=2.0, press_at=0.0, pull_y=0.5, step_ms=100)
        self.assertLessEqual(clock.sleeps / 2.0, 205)

    def test_press_seen_within_a_millisecond(self):
        for press_at in (0.1, 0.1003, 0.1007, 0.25):
            worker, clock, inp = patch(self, settings(pull_y=5), press_at + 0.01)
            seen = []
            start = clock.now
            clock.at(press_at, inp.hold_buttons)

            def watch(real=clock.sleep):
                def sleep(s):
                    if worker.pulling and not seen:
                        seen.append(clock.now - start)
                    real(s)
                return sleep

            clock.sleep = watch()
            worker._loop()
            self.assertTrue(seen)
            self.assertLessEqual(seen[0] - press_at, ui.ARMED_POLL_S + 1e-9, press_at)

    def test_hotkeys_still_caught_while_pulling_slowly(self):
        s = settings(pull_y=0.5, step_ms=1000)  # a pixel only every 2 s
        worker, clock, inp = patch(self, s, 1.0)
        inp.hold_buttons()
        clock.at(0.3, lambda: inp.held.add(m.VK_F8))
        clock.at(0.33, lambda: inp.held.discard(m.VK_F8))  # a 30 ms tap
        worker._loop()
        self.assertEqual(s.pull_y, 0.75)


if __name__ == "__main__":
    unittest.main()
