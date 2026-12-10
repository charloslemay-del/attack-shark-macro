"""Recording a pattern: you spray once countering the recoil by hand, and
the mouse's movement becomes the pull, Strength curve and Sideways pattern."""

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


def replay(vals, ms, mult=1.0):
    return ui.pull_path(vals["pull_x"], vals["pull_y"], vals["step_ms"], ms / 1000.0, 1.0, mult,
                        vals["delay_ms"], 0.0, vals["curve"], vals["drift"])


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

    def test_up_at_first_still_covers_the_same_ground(self):
        # Strength can't go below 0%: the moving-up part is left out, and
        # the pull still ends where you did.
        def speed(t):
            return 0.0, (-0.1 if t < 200 else 0.3)
        vals, _info = ui.pattern_from_recording(hand(speed, 1200), 1200, 50)
        self.assertAlmostEqual(replay(vals, 1200)[-1][1], 280, delta=1.5)

    def test_kick_then_settle(self):
        def speed(t):
            return 0.0, 0.4 * math.exp(-t / 300.0) + 0.1
        vals, info = ui.pattern_from_recording(hand(speed, 1500), 1500, 50)
        curve = vals["curve"]
        self.assertGreater(curve[0][1], 150)          # strong at the start
        self.assertLess(curve[-1][1], 100)            # weaker at the end
        self.assertLessEqual(max(v for _t, v in curve), ui.STRENGTH_MAX)
        self.assertLessEqual(worst_miss(vals, speed, 1500), 4.0)
        self.assertLessEqual(info["error_px"], 4.0)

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
        self.assertLessEqual(worst_miss(vals, speed, 1200), 4.0)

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
        worker._loop()
        self.assertEqual(inp.moves, [])  # no pull while recording
        self.assertIsNone(worker.record)
        self.assertFalse(FakeRaw.instances[-1].running)
        self.assertAlmostEqual(s.pull_y, 10.0, delta=0.2)
        self.assertEqual((s.curve, s.drift, s.delay_ms, s.step_ms), ((), (), 0.0, 50.0))
        self.assertTrue(s.notice[1].startswith("Recorded 1.0 s: 200 px down"), s.notice[1])
        self.assertTrue(worker.record_note[1].startswith("Recorded 1.0 s"))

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
        clock.at(1.6, lambda: inp.held.update(BOTH))
        worker._loop()
        self.assertAlmostEqual(inp.total()[1], 0.2 * 1400, delta=3)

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
        worker._loop()
        self.assertIsNone(worker.record)
        self.assertEqual(inp.moves, [])
        self.assertIn("Recorded 5.0 s", s.notice[1])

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

    @unittest.skipIf(sys.platform == "win32", "Windows really starts it")
    def test_start_fails_cleanly_without_windows(self):
        r = rawmouse.RawMouse()
        self.assertFalse(r.start())
        self.assertTrue(r.error)
        r.stop()


if __name__ == "__main__":
    unittest.main()
