"""Recording a pattern: you spray (up to 3 times) countering the recoil by
hand, and the mouse's movement becomes the pull, Strength curve and
Sideways pattern."""

import ctypes
import math
import random
import sys
import unittest

import winstub  # noqa: F401  (must come before ui)
import macro as m
import rawmouse
import ui
from fakes import patch

BOTH = {m.VK_LBUTTON, m.VK_RBUTTON}
VK_INSERT = 0x2D


def hand(speed, ms, noise=0.0, tremor=0.0, seed=1):
    """Mouse reports (ms, dx, dy) of a hand moving at speed(t) px/ms, as
    whole counts once a millisecond, with optional shake."""
    rnd = random.Random(seed)
    acc_x = acc_y = 0.0
    out = []
    for t in range(int(ms)):
        vx, vy = speed(t + 0.5)
        shake = tremor * math.sin(2 * math.pi * 9 * t / 1000.0)
        acc_x += vx + rnd.uniform(-noise, noise) + shake
        acc_y += vy + rnd.uniform(-noise, noise) + shake
        dx, dy = round(acc_x), round(acc_y)
        acc_x -= dx
        acc_y -= dy
        if dx or dy:
            out.append((t + 0.5, dx, dy))
    return out


def true_path(speed, ms):
    x = y = 0.0
    pts = [(0.0, 0.0)]
    for t in range(int(ms)):
        vx, vy = speed(t + 0.5)
        x += vx
        y += vy
        pts.append((x, y))
    return pts


def replay(vals, ms, mult=1.0, limit=False):
    return ui.pull_path(vals["pull_x"], vals["pull_y"], vals["step_ms"], ms / 1000.0, 1.0, mult,
                        vals["delay_ms"], vals["limit_ms"] if limit else 0.0,
                        vals["curve"], vals["drift"])


def worst_miss(vals, speed, ms, mult=1.0):
    path, want = replay(vals, ms, mult), true_path(speed, ms)
    return max(math.hypot(path[j][0] - want[j][0], path[j][1] - want[j][1])
               for j in range(0, len(path), 10))


class FromRecordingTest(unittest.TestCase):
    def test_too_short_or_no_movement_gives_nothing(self):
        self.assertIsNone(ui.pattern_from_recording(hand(lambda t: (0, 0.3), 200), 200, 50))
        self.assertIsNone(ui.pattern_from_recording([(10, 1, 1), (20, 0, 1)], 800, 50))
        self.assertIsNone(ui.pattern_from_recording([], 800, 50))

    def test_steady_pull_is_the_slider_with_no_curve(self):
        vals, info = ui.pattern_from_recording(hand(lambda t: (0, 0.2), 1000), 1000, 50)
        self.assertEqual(vals["curve"], ())
        self.assertEqual(vals["drift"], ())
        self.assertAlmostEqual(vals["pull_y"], 10.0, delta=0.1)  # 0.2 px/ms x 50 ms
        self.assertEqual((vals["pull_x"], vals["step_ms"], vals["delay_ms"]), (0.0, 50.0, 0.0))
        self.assertEqual(info["down"], 200)
        self.assertLessEqual(info["error_px"], 1.5)

    def test_multiplier_in_use_is_taken_out(self):
        # Recorded with a 2x multiplier: the pull that, x2, does the same.
        vals, _info = ui.pattern_from_recording(hand(lambda t: (0, 0.2), 1000), 1000, 50, 2.0)
        self.assertAlmostEqual(vals["pull_y"], 5.0, delta=0.05)
        path = replay(vals, 1000, 2.0)
        self.assertAlmostEqual(path[-1][1], 200, delta=1)

    def test_odd_length_is_still_steady(self):
        for ms in (1003, 1007, 1009):
            vals, _info = ui.pattern_from_recording(hand(lambda t: (0, 0.2), ms), ms, 50)
            self.assertEqual(vals["curve"], (), ms)

    def test_moving_up_before_pulling_down_is_left_out(self):
        # Recoil only kicks up: moving up first was aiming, not recoil. The
        # pull starts when you started pulling down, and covers what you
        # pulled down from there (300 px, not 280; the smoothing that takes
        # out hand shake rounds the turn a little).
        def speed(t):
            return 0.0, (-0.1 if t < 200 else 0.3)
        vals, _info = ui.pattern_from_recording(hand(speed, 1200), 1200, 50)
        path = replay(vals, 1200)
        self.assertLessEqual(path[150][1], 3)
        self.assertAlmostEqual(path[-1][1], 300, delta=5)

    def test_pulling_too_far_then_back_up_is_not_pulled(self):
        # The recoil needs 0.4 px/ms for 250 ms, then 0.15. Your hand went
        # 30 px too far and came back up. The pull follows the recoil, not
        # the overshoot, and never pulls up.
        def need(t):
            return 0.0, (0.4 if t < 250 else 0.15)

        def speed(t):
            x, y = need(t)
            return x, y + (0.2 if 100 <= t < 250 else -0.3 if 250 <= t < 350 else 0.0)
        vals, info = ui.pattern_from_recording(hand(speed, 1200), 1200, 50)
        path = replay(vals, 1200)
        self.assertTrue(all(b[1] >= a[1] for a, b in zip(path, path[1:])))
        self.assertAlmostEqual(path[-1][1], 242.5, delta=1.5)  # where you ended
        self.assertLessEqual(worst_miss(vals, need, 1200), 20.0)  # your hand: 30
        self.assertIn(info["down"], (242, 243))
        self.assertGreater(info["cleaned_px"], 7)  # reported: overshoot taken out
        self.assertLessEqual(info["error_px"], 4)    # ... and the rest followed closely

    def test_fast_sideways_gets_a_shorter_interval(self):
        # 0.3 px/ms sideways is 15 px per 50 ms step, past the 10 the
        # Sideways pattern goes to: the interval gets shorter instead of
        # the pattern being cut off.
        def speed(t):
            return (0.3 if t < 500 else -0.1), 0.1
        vals, info = ui.pattern_from_recording(hand(speed, 1000), 1000, 50)
        self.assertLess(vals["step_ms"], 50)
        self.assertLessEqual(max(abs(v) for _t, v in vals["drift"]), ui.DRIFT_MAX)
        self.assertFalse(info["too_fast"])
        self.assertLessEqual(worst_miss(vals, speed, 1000), 6.0)  # the sharp turn, rounded

    def test_stops_where_you_stopped(self):
        # Past the end of the recording nothing is known: holding the last
        # speed pulled into the floor. Stop after = the recording, rounded up.
        for ms, limit in ((1000, 1000.0), (1430, 1500.0), (4980, 5000.0)):
            vals, _info = ui.pattern_from_recording(hand(lambda t: (0.02, 0.2), ms), ms, 50)
            self.assertEqual(vals["limit_ms"], limit)
            path = replay(vals, ms + 800, limit=True)
            self.assertEqual(path[-1], path[int(limit)])

    def test_kick_then_settle(self):
        def speed(t):
            return 0.0, 0.4 * math.exp(-t / 300.0) + 0.1
        vals, info = ui.pattern_from_recording(hand(speed, 1500), 1500, 50)
        curve = vals["curve"]
        self.assertGreater(curve[0][1], 150)          # strong at the start
        self.assertLess(curve[-1][1], 100)            # weaker at the end
        self.assertLessEqual(max(v for _t, v in curve), ui.STRENGTH_MAX)
        # The pull down is smoothed a lot (so a hand catching up doesn't
        # make it shake): a fast change like this kick is rounded off.
        self.assertLessEqual(worst_miss(vals, speed, 1500), 8.0)
        self.assertLessEqual(info["error_px"], 4.0)

    def test_a_hand_catching_up_does_not_make_it_shake(self):
        # Strong, nothing, strong, nothing every 150 ms (what a hand
        # catching up with recoil does): played back, that shook the aim
        # up and down. The pattern pulls evenly instead, the same distance.
        def speed(t):
            return 0.0, (0.5 if (t // 150) % 2 == 0 else 0.0)
        vals, _info = ui.pattern_from_recording(hand(speed, 1500), 1500, 50)
        sp = ui.Spray(0, vals["pull_y"], vals["step_ms"], curve=vals["curve"])
        rates = [sp.rate(t)[1] for t in range(300, 1200, 10)]
        self.assertLess(max(rates) - min(rates), 0.1)  # was 0.5 to 0 and back
        self.assertAlmostEqual(replay(vals, 1500)[-1][1], 375, delta=3)

    def test_sideways_becomes_the_sideways_pattern(self):
        def speed(t):
            return (0.08 if (t // 400) % 2 else -0.08), 0.2
        vals, info = ui.pattern_from_recording(hand(speed, 1600), 1600, 50)
        self.assertEqual(vals["pull_x"], 0.0)
        self.assertTrue(vals["drift"])
        self.assertLess(min(v for _t, v in vals["drift"]), -2.5)   # -0.08 px/ms = -4 px/step
        self.assertGreater(max(v for _t, v in vals["drift"]), 2.5)
        self.assertLessEqual(worst_miss(vals, speed, 1600), 4.0)

    def test_sideways_only(self):
        vals, _info = ui.pattern_from_recording(hand(lambda t: (0.1, 0.0), 800), 800, 50)
        self.assertEqual((vals["pull_y"], vals["curve"]), (0.0, ()))
        mid = ui._interp(vals["drift"], [p[0] for p in vals["drift"]], 400.0, 0.0)
        self.assertAlmostEqual(mid, 5.0, delta=0.2)  # 0.1 px/ms x 50 ms, in px per step
        self.assertAlmostEqual(replay(vals, 800)[-1][0], 80, delta=1)

    def test_late_start_is_kept(self):
        def speed(t):
            return 0.0, (0.0 if t < 200 else 0.25)
        vals, _info = ui.pattern_from_recording(hand(speed, 1200), 1200, 50)
        self.assertLess(vals["curve"][0][1], 20)
        self.assertLessEqual(replay(vals, 1200)[140][1], 1)  # not before you
        self.assertLessEqual(worst_miss(vals, speed, 1200), 10.0)  # the corner, rounded

    def test_fast_peak_raises_the_pull_so_the_curve_fits(self):
        # Peak 5x the average: the curve would need 500%; the pull goes up.
        def speed(t):
            return 0.0, (0.5 if t < 100 else 0.05)
        vals, _info = ui.pattern_from_recording(hand(speed, 1500), 1500, 50)
        self.assertLessEqual(max(v for _t, v in vals["curve"]), ui.STRENGTH_MAX)
        self.assertAlmostEqual(replay(vals, 1500)[-1][1], 50 + 70, delta=2)

    def test_too_strong_for_the_slider_shortens_the_interval(self):
        # 0.8 px/ms at a 50 ms interval would be 40 px per step (max 20).
        vals, info = ui.pattern_from_recording(hand(lambda t: (0, 0.8), 600), 600, 50)
        self.assertLessEqual(vals["pull_y"], ui.Y_MAX)
        self.assertLess(vals["step_ms"], 50)
        self.assertFalse(info["too_fast"])
        self.assertAlmostEqual(replay(vals, 600)[-1][1], 480, delta=2)

    def test_faster_than_the_pull_can_go_says_so(self):
        vals, info = ui.pattern_from_recording(hand(lambda t: (0, 3.0), 400), 400, 50)
        self.assertTrue(info["too_fast"])
        self.assertEqual((vals["pull_y"], vals["step_ms"]), (ui.Y_MAX, m.MIN_STEP_MS))

    def test_shaky_hand_still_follows_the_path(self):
        def speed(t):
            return 0.03 * math.sin(t / 300.0), 0.3 * math.exp(-t / 500.0) + 0.1
        smp = hand(speed, 2000, noise=0.2, tremor=0.1)
        vals, info = ui.pattern_from_recording(smp, 2000, 50)
        self.assertLessEqual(info["error_px"], 8.0)
        # A pattern, not hand shake: the curve isn't jumping around.
        values = [v for _t, v in vals["curve"]]
        jumps = sum(1 for a, b, c in zip(values, values[1:], values[2:])
                    if (b - a) * (c - b) < 0 and min(abs(b - a), abs(c - b)) > 40)
        self.assertLessEqual(jumps, 2)

    def test_points_are_valid_pattern_points(self):
        smp = hand(lambda t: (0.05 * math.sin(t / 150.0), 0.2 + 0.1 * math.sin(t / 200.0)),
                   3000, noise=0.3, tremor=0.2)
        vals, _info = ui.pattern_from_recording(smp, 3000, 50)
        for key, lo, hi in (("curve", ui.STRENGTH_MIN, ui.STRENGTH_MAX),
                            ("drift", ui.DRIFT_MIN, ui.DRIFT_MAX)):
            pts = vals[key]
            self.assertLessEqual(len(pts), ui.PATTERN_MAX_POINTS)
            self.assertEqual(pts[0][0], 0.0)
            self.assertEqual(ui.clean_pattern(pts, lo, hi, 0.01), pts)
            self.assertTrue(all(b[0] - a[0] >= ui.REC_GAP * ui.REC_BIN_MS
                                for a, b in zip(pts, pts[1:])))

    def test_longer_than_a_pattern_is_cut_to_five_seconds(self):
        smp = hand(lambda t: (0, 0.1), 7000)
        vals, info = ui.pattern_from_recording(smp, 7000, 50)
        self.assertEqual(info["ms"], ui.PATTERN_T_MAX)
        self.assertEqual(info["down"], 500)

    def test_moves_outside_the_recording_are_ignored(self):
        smp = [(-5.0, 0, 50)] + hand(lambda t: (0, 0.2), 500) + [(500.0, 0, 50)]
        _vals, info = ui.pattern_from_recording(smp, 500, 50)
        self.assertEqual(info["down"], 100)


class SmoothOutTest(unittest.TestCase):
    # Gun 1 on the owner's PC, recorded before recordings were smoothed.
    CURVE = ((0.0, 4.0), (610.0, 134.0), (660.0, 145.0), (800.0, 11.0), (1000.0, 154.0),
             (1190.0, 0.0), (1370.0, 200.0), (1580.0, 0.0), (1690.0, 36.0), (1790.0, 200.0),
             (1900.0, 0.0), (2020.0, 19.0))
    DRIFT = ((0.0, -1.91), (320.0, 0.54), (620.0, -4.1), (670.0, -2.9), (1310.0, 0.28),
             (1360.0, -4.56), (1410.0, -6.48), (1570.0, 1.25), (1740.0, -5.07), (1790.0, -10.0),
             (1840.0, -4.87), (2020.0, 1.53))

    def swing(self, sp, axis, end):
        rates = [sp.rate(t)[axis] for t in range(0, end, 10)]
        return sum(abs(b - a) for a, b in zip(rates, rates[1:]))

    def test_the_shaking_pattern_pulls_evenly_and_as_far(self):
        before = ui.Spray(0, 18.81, 31, curve=self.CURVE)
        after = ui.Spray(0, 18.81, 31, curve=ui.smooth_out("curve", self.CURVE))
        self.assertLess(self.swing(after, 1, 2300), self.swing(before, 1, 2300) / 5)
        self.assertLess(after.peak(), 700)  # was 1214 px/s
        for end in (1000, 2020, 3000):
            self.assertAlmostEqual(after.moved(0, end)[1], before.moved(0, end)[1],
                                   delta=0.03 * before.moved(0, end)[1])
        pts = ui.smooth_out("curve", self.CURVE)
        self.assertEqual(pts, ui.clean_pattern(pts, ui.STRENGTH_MIN, ui.STRENGTH_MAX, 1.0))

    def test_sideways_too(self):
        before = ui.Spray(0, 0, 31, drift=self.DRIFT)
        after = ui.Spray(0, 0, 31, drift=ui.smooth_out("drift", self.DRIFT))
        self.assertLess(self.swing(after, 0, 2300), self.swing(before, 0, 2300) / 2)
        self.assertAlmostEqual(after.moved(0, 2020)[0], before.moved(0, 2020)[0], delta=3)

    def test_no_pull_at_the_start_stays(self):
        curve = ((0.0, 0.0), (200.0, 0.0), (210.0, 150.0), (400.0, 20.0), (600.0, 150.0))
        smooth = ui.Spray(0, 10, 50, curve=ui.smooth_out("curve", curve))
        self.assertEqual(smooth.moved(0, 200)[1], 0.0)

    def test_short_patterns_stay(self):
        self.assertEqual(ui.smooth_out("curve", ((0.0, 80.0), (300.0, 60.0))),
                         ((0.0, 80.0), (300.0, 60.0)))


class FromTakesTest(unittest.TestCase):
    def test_what_the_sprays_share_counts(self):
        # The same pull three times, one with a 60 px flick down at 400 ms:
        # one spray alone would pull the flick, three leave it out.
        def flick(t):
            return 0.0, (6.0 if 400 <= t < 410 else 0.2)
        steady = hand(lambda t: (0.0, 0.2), 1000)
        flicked = hand(flick, 1000)
        one, _ = ui.pattern_from_takes([(flicked, 1000, 1.0)], 50)
        three, info = ui.pattern_from_takes(
            [(steady, 1000, 1.0), (flicked, 1000, 1.0), (hand(lambda t: (0, 0.2), 1000, seed=2),
                                                         1000, 1.0)], 50)
        self.assertGreater(worst_miss(one, lambda t: (0, 0.2), 1000), 25)
        self.assertLessEqual(worst_miss(three, lambda t: (0, 0.2), 1000), 3)
        self.assertEqual((three["curve"], info["takes"]), ((), 3))
        self.assertGreater(info["spread_px"], 40)  # the flicked spray was that far off

    def test_two_sprays_meet_in_the_middle(self):
        vals, _info = ui.pattern_from_takes([(hand(lambda t: (0, 0.2), 1000), 1000, 1.0),
                                             (hand(lambda t: (0, 0.3), 1000), 1000, 1.0)], 50)
        self.assertAlmostEqual(vals["pull_y"], 12.5, delta=0.2)

    def test_length_is_the_shorter_middle_spray(self):
        takes = [(hand(lambda t: (0, 0.2), ms), ms, 1.0) for ms in (800, 1300, 1000)]
        vals, info = ui.pattern_from_takes(takes, 50)
        self.assertEqual(info["ms"], 1000)
        self.assertEqual(vals["limit_ms"], 1000.0)
        self.assertAlmostEqual(vals["pull_y"], 10.0, delta=0.2)

    def test_too_short_sprays_are_left_out(self):
        takes = [(hand(lambda t: (0, 0.2), 1000), 1000, 1.0),
                 (hand(lambda t: (0, 0.9), 150), 150, 1.0),
                 ([], 1000, 1.0)]
        vals, info = ui.pattern_from_takes(takes, 50)
        self.assertEqual(info["takes"], 1)
        self.assertAlmostEqual(vals["pull_y"], 10.0, delta=0.2)
        self.assertIsNone(ui.pattern_from_takes(takes[1:], 50))

    def test_each_multiplier_is_taken_out(self):
        takes = [(hand(lambda t: (0, 0.2), 1000), 1000, 1.0),
                 (hand(lambda t: (0, 0.4), 1000), 1000, 2.0),
                 (hand(lambda t: (0, 0.1), 1000), 1000, 0.5)]
        vals, info = ui.pattern_from_takes(takes, 50)
        self.assertAlmostEqual(vals["pull_y"], 10.0, delta=0.2)
        self.assertIsNone(info["mult"])  # not one multiplier: not reported


class FakeRaw:
    """Stands in for rawmouse.RawMouse: moves come from the test."""
    instances = []
    fail = False

    def __init__(self):
        self.moves = []       # (clock time, dx, dy)
        self.running = False
        self.error = ""
        FakeRaw.instances.append(self)

    def start(self):
        if FakeRaw.fail:
            self.error = "raw input refused (Windows error 5)"
            return False
        self.running = True
        return True

    def stop(self):
        self.running = False

    def since(self, t0, t1=float("inf")):
        return [(t - t0, dx, dy) for t, dx, dy in self.moves if t0 <= t < t1]


class RecordLoopTest(unittest.TestCase):
    def setUp(self):
        FakeRaw.instances = []
        FakeRaw.fail = False
        self._factory = ui.MacroWorker.raw_factory
        ui.MacroWorker.raw_factory = FakeRaw

    def tearDown(self):
        ui.MacroWorker.raw_factory = self._factory

    def start(self, s=None, seconds=3.0, caps=True):
        s = s or ui.Settings()
        s.set(pull_y=1.0, step_ms=50.0, curve=((0, 100), (300, 50)), drift=((0, 1),),
              delay_ms=30)
        worker, clock, inp = patch(self, s, seconds)
        inp.caps = caps
        return s, worker, clock, inp

    def tap(self, clock, inp, at, keys):
        clock.at(at, lambda: inp.held.update(keys))
        clock.at(at + 0.03, lambda: inp.held.difference_update(keys))

    def spray(self, clock, inp, start, ms, speed, keys=BOTH):
        """Hold the buttons from `start` for `ms`, the hand moving at speed(t)."""
        clock.at(start, lambda: self._begin(clock, inp, start, ms, speed, keys))
        clock.at(start + ms / 1000.0, lambda: inp.held.difference_update(keys))

    def _begin(self, clock, inp, start, ms, speed, keys):
        inp.held.update(keys)
        raw = FakeRaw.instances[-1]
        for t, dx, dy in hand(speed, ms):
            raw.moves.append((clock.now + t / 1000.0, dx, dy))

    def test_record_with_the_hotkey(self):
        s, worker, clock, inp = self.start()
        self.tap(clock, inp, 0.1, {VK_INSERT})
        self.spray(clock, inp, 0.5, 1000, lambda t: (0.0, 0.2))
        seen = []
        clock.at(1.6, lambda: seen.append((worker.record, worker.record_note[1], s.pull_y)))
        self.tap(clock, inp, 1.7, {VK_INSERT})  # finish after one spray
        worker._loop()
        self.assertEqual(inp.moves, [])  # no pull while recording
        # Saved after the first spray, waiting for another.
        self.assertEqual(seen[0][0], "armed")
        self.assertTrue(seen[0][1].startswith("Spray 1 of 3 saved"), seen[0][1])
        self.assertAlmostEqual(seen[0][2], 10.0, delta=0.2)
        self.assertIsNone(worker.record)
        self.assertFalse(FakeRaw.instances[-1].running)
        self.assertAlmostEqual(s.pull_y, 10.0, delta=0.2)
        self.assertEqual((s.curve, s.drift, s.delay_ms, s.step_ms, s.limit_ms),
                         ((), (), 0.0, 50.0, 1000.0))
        self.assertTrue(s.notice[1].startswith("Recorded 1 spray, 1.0 s: 200 px down"),
                        s.notice[1])
        self.assertIn("Stops after 1.0 s", s.notice[1])
        self.assertTrue(worker.record_note[1].startswith("Recorded 1 spray"))

    def test_three_sprays_finish_by_themselves_and_a_flick_is_left_out(self):
        s, worker, clock, inp = self.start(seconds=5.6)
        worker.record_request = True

        def flick(t):  # an aim flick 40 px right in the second spray only
            return (4.0 if 500 <= t < 510 else 0.0), 0.2
        self.spray(clock, inp, 0.3, 1000, lambda t: (0.0, 0.2))
        self.spray(clock, inp, 1.6, 1100, flick)
        self.spray(clock, inp, 3.0, 950, lambda t: (0.0, 0.2))
        clock.at(4.3, lambda: inp.held.update(BOTH))  # back to pulling, for 1.3 s
        worker._loop()
        self.assertIsNone(worker.record)
        self.assertAlmostEqual(s.pull_y, 10.0, delta=0.2)
        self.assertEqual(s.drift, ())             # the flick is gone
        self.assertEqual(s.limit_ms, 1000.0)       # the middle length
        self.assertTrue(s.notice[1].startswith("Recorded 3 sprays, 1.0 s"), s.notice[1])
        self.assertAlmostEqual(inp.total()[1], 200, delta=3)
        self.assertEqual(inp.total()[0], 0)

    def test_the_sprays_are_kept_for_the_preview(self):
        s, worker, clock, inp = self.start(seconds=2.0)
        worker.record_request = True
        self.spray(clock, inp, 0.3, 1000, lambda t: (0.0, 0.2))
        worker._loop()
        paths = s.recorded_paths()
        self.assertEqual(len(paths), 1)
        self.assertAlmostEqual(paths[0][-1][1], 200, delta=1)

    def test_one_undo_step_for_all_the_sprays(self):
        s, worker, clock, inp = self.start(seconds=4.0)
        s.checkpoint()
        before = s._snapshot()
        worker.record_request = True
        self.spray(clock, inp, 0.3, 1000, lambda t: (0.0, 0.2))
        self.spray(clock, inp, 1.5, 900, lambda t: (0.0, 0.3))
        self.spray(clock, inp, 2.6, 1000, lambda t: (0.0, 0.25))
        worker._loop()
        self.assertIsNone(worker.record)
        self.assertNotEqual(s._snapshot(), before)
        s.checkpoint()
        self.assertTrue(s.undo())
        self.assertEqual(s._snapshot(), before)

    def test_switching_guns_between_sprays_finishes_the_recording(self):
        s = ui.Settings()
        s.add_gun("SMG")
        smg = s._snapshot()
        s.use_gun(ui.FIRST_GUN)
        s, worker, clock, inp = self.start(s, seconds=3.0)
        worker.record_request = True
        self.spray(clock, inp, 0.3, 1000, lambda t: (0.0, 0.2))
        clock.at(1.5, lambda: s.use_gun("SMG"))
        self.spray(clock, inp, 1.8, 1000, lambda t: (0.0, 0.6))
        worker._loop()
        self.assertIsNone(worker.record)
        self.assertIn("for Gun 1", s.notice[1])
        self.assertIn("Stops after 1.0 s", s.notice[1])  # Gun 1's, not the SMG's
        self.assertEqual(s._snapshot(), smg)  # the SMG is as it was
        s.use_gun(ui.FIRST_GUN)
        self.assertAlmostEqual(s.pull_y, 10.0, delta=0.2)

    def test_record_from_the_window_and_undo(self):
        s, worker, clock, inp = self.start()
        s.checkpoint()
        before = s._snapshot()
        worker.record_request = True
        self.spray(clock, inp, 0.5, 800, lambda t: (0.05, 0.3))
        worker._loop()
        self.assertNotEqual(s._snapshot(), before)
        s.checkpoint()
        self.assertTrue(s.undo())
        self.assertEqual(s._snapshot(), before)

    def test_records_without_arming_and_uses_hip_fire(self):
        s = ui.Settings()
        s.set_hip(on=True, mult=0.8)
        s, worker, clock, inp = self.start(s, caps=False)
        worker.record_request = True
        self.spray(clock, inp, 0.5, 1000, lambda t: (0.0, 0.2), keys={m.VK_LBUTTON})
        worker._loop()
        # Recorded from the hip at x0.8: the pull that, x0.8, does what the hand did.
        self.assertAlmostEqual(s.pull_y, 12.5, delta=0.2)

    def test_too_short_stays_ready_for_another_try(self):
        s, worker, clock, inp = self.start()
        worker.record_request = True
        self.spray(clock, inp, 0.3, 120, lambda t: (0.0, 0.3))
        self.spray(clock, inp, 1.0, 900, lambda t: (0.0, 0.2))
        clock.at(0.6, lambda: self.assertEqual(worker.record, "armed"))
        clock.at(0.6, lambda: self.assertEqual(worker.rec_takes, []))
        self.tap(clock, inp, 2.1, {VK_INSERT})
        worker._loop()
        self.assertIsNone(worker.record)
        self.assertAlmostEqual(s.pull_y, 10.0, delta=0.2)

    def test_cancel_with_the_hotkey_changes_nothing(self):
        s, worker, clock, inp = self.start()
        before = s._snapshot()
        self.tap(clock, inp, 0.1, {VK_INSERT})
        self.tap(clock, inp, 0.4, {VK_INSERT})
        worker._loop()
        self.assertIsNone(worker.record)
        self.assertEqual(s._snapshot(), before)
        self.assertEqual(s.notice[1], "Recording cancelled")
        self.assertFalse(FakeRaw.instances[-1].running)

    def test_after_recording_the_next_press_pulls_again(self):
        s, worker, clock, inp = self.start()
        worker.record_request = True
        self.spray(clock, inp, 0.2, 1000, lambda t: (0.0, 0.2))
        clock.at(1.2, lambda: self.tap(clock, inp, 0.0, {VK_INSERT}))  # finish after 1 take
        clock.at(1.6, lambda: inp.held.update(BOTH))
        worker._loop()
        # held 1.4 s, but the pull stops where the recording did (1.0 s)
        self.assertAlmostEqual(inp.total()[1], 200, delta=3)

    def test_press_already_held_when_armed_is_not_recorded(self):
        s, worker, clock, inp = self.start()
        inp.held |= BOTH
        clock.at(0.2, lambda: setattr(worker, "record_request", True))

        def moving():  # the hand moves; a recording of it would work
            raw = FakeRaw.instances[-1]
            raw.moves += [(clock.now + t / 1000.0, dx, dy)
                          for t, dx, dy in hand(lambda t: (0, 0.2), 340)]

        clock.at(0.25, moving)
        clock.at(0.6, lambda: inp.held.difference_update(BOTH))
        worker._loop()
        self.assertEqual(worker.record, "armed")
        self.assertLessEqual(inp.total()[1], 0.02 * 220)  # pulled only before arming

    def test_five_seconds_at_most_and_the_rest_of_the_press_does_not_pull(self):
        s, worker, clock, inp = self.start(seconds=8.0)
        worker.record_request = True
        self.spray(clock, inp, 0.2, 6000, lambda t: (0.0, 0.1))
        self.tap(clock, inp, 6.5, {VK_INSERT})
        worker._loop()
        self.assertIsNone(worker.record)
        self.assertEqual(inp.moves, [])
        self.assertIn("Recorded 1 spray, 5.0 s", s.notice[1])
        self.assertEqual(s.limit_ms, 5000.0)

    def test_raw_input_refused_is_reported(self):
        FakeRaw.fail = True
        s, worker, clock, inp = self.start(seconds=0.3)
        worker.record_request = True
        worker._loop()
        self.assertIsNone(worker.record)
        self.assertIn("Can't record", worker.record_note[1])

    def test_playhead_runs_while_recording(self):
        s, worker, clock, inp = self.start(seconds=1.0)
        worker.record_request = True
        self.spray(clock, inp, 0.2, 2000, lambda t: (0.0, 0.2))
        seen = []
        clock.at(0.7, lambda: seen.append((worker.record, worker.spray_ms)))
        worker._loop()
        self.assertEqual(seen[0][0], "recording")
        self.assertAlmostEqual(seen[0][1], 500, delta=5)


class RawMouseTest(unittest.TestCase):
    def raw(self, device=1, flags=0, dx=3, dy=-2, kind=rawmouse.RIM_TYPEMOUSE):
        r = rawmouse.RAWINPUT()
        r.header.dwType = kind
        r.header.hDevice = device
        r.mouse.usFlags = flags
        r.mouse.lLastX, r.mouse.lLastY = dx, dy
        return r

    def test_real_mouse_moves_only(self):
        self.assertEqual(rawmouse.mouse_move(self.raw()), (3, -2))
        self.assertIsNone(rawmouse.mouse_move(self.raw(device=0)))  # SendInput: our own pull
        self.assertIsNone(rawmouse.mouse_move(self.raw(flags=rawmouse.MOUSE_MOVE_ABSOLUTE)))
        self.assertIsNone(rawmouse.mouse_move(self.raw(dx=0, dy=0)))  # a button
        self.assertIsNone(rawmouse.mouse_move(self.raw(kind=1)))      # keyboard

    def test_layout_matches_windows(self):
        ptr = ctypes.sizeof(ctypes.c_void_p)
        self.assertEqual(ctypes.sizeof(rawmouse.RAWMOUSE), 24)
        self.assertEqual(rawmouse.RAWMOUSE.lLastX.offset, 12)
        self.assertEqual(ctypes.sizeof(rawmouse.RAWINPUTHEADER), 8 + 2 * ptr)
        self.assertEqual(ctypes.sizeof(rawmouse.RAWINPUT), 8 + 2 * ptr + 24)

    def test_samples_between_times(self):
        r = rawmouse.RawMouse()
        for t in (1.0, 1.5, 2.0, 2.5):
            r.add(t, 1, 2)
        self.assertEqual(r.since(1.5, 2.5), [(0.0, 1, 2), (0.5, 1, 2)])
        r.clear()
        self.assertEqual(r.since(0.0), [])

    def moves(self, device, start=0.0, n=200, dy=1, every=0.001, late=0.0):
        return [(start + i * every + late, 0, dy, device) for i in range(n)]

    def test_a_mouse_seen_twice_counts_once(self):
        # One mouse showing up as two devices: every move comes on both.
        main = self.moves(7, n=201)
        copy = self.moves(9, late=0.0004)
        kept = rawmouse.main_moves(sorted(main + copy))
        self.assertEqual(sum(p[2] for p in kept), 201)
        self.assertEqual({p[3] for p in kept}, {7})

    def test_a_device_that_hardly_moved_is_left_out(self):
        main = self.moves(7)
        pad = self.moves(3, start=0.0005, n=20)  # a touchpad brushed
        kept = rawmouse.main_moves(sorted(main + pad))
        self.assertEqual({p[3] for p in kept}, {7})

    def test_since_keeps_the_main_mouse(self):
        r = rawmouse.RawMouse()
        for t, dx, dy, dev in sorted(self.moves(7) + self.moves(9, late=0.0002, n=150)):
            r.add(t, dx, dy, dev)
        self.assertEqual(sum(p[2] for p in r.since(0.0)), 200)
        self.assertEqual(r.devices, {7: 200, 9: 150})

    @unittest.skipIf(sys.platform == "win32", "Windows really starts it")
    def test_start_fails_cleanly_without_windows(self):
        r = rawmouse.RawMouse()
        self.assertFalse(r.start())
        self.assertTrue(r.error)
        r.stop()


if __name__ == "__main__":
    unittest.main()
