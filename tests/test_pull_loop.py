"""The pull loop in ui.MacroWorker, driven by a fake clock and fake input.

Nothing here touches the real mouse or keyboard.
"""

import random
import unittest

import winstub  # noqa: F401  (must come before ui)
import macro as m
import ui
from fakes import patch


def settings(**kw):
    s = ui.Settings()
    if kw:
        s.set(**kw)
    return s


class PullSpeedTest(unittest.TestCase):
    def run_for(self, s, seconds, overhead=0.0, hold=True):
        worker, clock, inp = patch(self, s, seconds, overhead)
        if hold:
            inp.hold_buttons()
        worker._loop()
        return worker, clock, inp

    def test_default_speed_is_exact(self):
        # 0.5 px every 100 ms = 5 px/s
        _, _, inp = self.run_for(settings(), 2.0)
        self.assertEqual(inp.total()[0], 0)
        self.assertAlmostEqual(inp.total()[1], 10, delta=1)  # float rounding at the edge

    def test_users_profile_speed(self):
        # 11.5 px per 50 ms = 230 px/s, never more than 3 px per move
        _, _, inp = self.run_for(settings(pull_y=11.5, step_ms=50), 1.0)
        self.assertAlmostEqual(inp.total()[1], 230, delta=1)
        self.assertTrue(all(abs(dx) <= m.MAX_STEP and abs(dy) <= m.MAX_STEP
                            for dx, dy in inp.moves))

    def test_speed_holds_when_the_os_wakes_late(self):
        # Windows often sleeps 1.5-2 ms when asked for 1 ms.
        for overhead in (0.0005, 0.001):
            _, _, inp = self.run_for(settings(pull_y=4, step_ms=50), 1.0, overhead)
            self.assertAlmostEqual(inp.total()[1], 80, delta=1, msg=f"overhead {overhead}")

    def test_horizontal_left_and_right(self):
        _, _, inp = self.run_for(settings(pull_x=-1.0, pull_y=0, step_ms=100), 1.0)
        self.assertAlmostEqual(inp.total()[0], -10, delta=1)
        self.assertEqual(inp.total()[1], 0)
        _, _, inp = self.run_for(settings(pull_x=2.5, pull_y=0, step_ms=100), 1.0)
        self.assertAlmostEqual(inp.total()[0], 25, delta=1)
        self.assertEqual(inp.total()[1], 0)

    def test_zero_pull_never_moves(self):
        _, _, inp = self.run_for(settings(pull_x=0, pull_y=0), 1.0)
        self.assertEqual(inp.moves, [])

    def test_long_stall_does_not_cause_a_jerk(self):
        # A 2 s freeze (alt-tab, lag spike) must not be paid back in one go.
        s = settings(pull_y=20, step_ms=10)
        worker, clock, inp = patch(self, s, 1.0)
        inp.hold_buttons()
        clock.at(0.1, lambda: setattr(clock, "now", clock.now + 2.0))
        clock.until += 2.0
        worker._loop()
        cap = s.spray().cap  # 16 px: what 2000 px/s covers in 8 ms
        self.assertEqual(cap, 16)
        self.assertTrue(all(abs(dy) <= cap for _, dy in inp.moves))
        # Paid back: one move and the 2 x cap backlog, not the 4000 px of 2 s.
        self.assertLessEqual(inp.total()[1], 2000 + 3 * cap)

    def test_fast_pull_keeps_up_when_windows_wakes_it_late(self):
        # Before, a move was 3 px at most: 1200 px/s fell short (600 of 1200
        # px) when every wakeup was 4 ms late.
        for overhead in (0.0, 0.001, 0.002, 0.004):
            s = settings(pull_y=12, step_ms=10)
            worker, clock, inp = patch(self, s, 1.0, overhead)
            inp.hold_buttons()
            worker._loop()
            self.assertAlmostEqual(inp.total()[1], 1200, delta=2, msg=overhead)

    def test_slow_pull_still_moves_a_pixel_or_so_at_a_time(self):
        _, _, inp = self.run_for(settings(pull_y=11.5, step_ms=50), 1.0, 0.004)
        self.assertLessEqual(max(abs(dy) for _, dy in inp.moves), m.MAX_STEP)


class WhenItPullsTest(unittest.TestCase):
    def test_needs_both_buttons(self):
        for held in ({m.VK_LBUTTON}, {m.VK_RBUTTON}):
            worker, _, inp = patch(self, settings(pull_y=5), 0.5)
            inp.held = set(held)
            worker._loop()
            self.assertEqual(inp.moves, [], held)

    def test_needs_caps_lock(self):
        worker, _, inp = patch(self, settings(pull_y=5), 0.5)
        inp.caps = False
        inp.hold_buttons()
        worker._loop()
        self.assertEqual(inp.moves, [])

    def test_master_switch_off(self):
        s = settings(pull_y=5)
        s.enabled = False
        worker, _, inp = patch(self, s, 0.5)
        inp.hold_buttons()
        worker._loop()
        self.assertEqual(inp.moves, [])
        self.assertFalse(worker.pulling)

    def test_stops_on_release(self):
        worker, clock, inp = patch(self, settings(pull_y=10, step_ms=10), 1.0)
        inp.hold_buttons()
        clock.at(0.3, lambda: (inp.release_buttons(), setattr(clock, "release", len(inp.moves))))
        worker._loop()
        self.assertGreater(clock.release, 0)
        self.assertEqual(len(inp.moves), clock.release)
        self.assertFalse(worker.pulling)

    def test_no_leftover_from_a_previous_pull(self):
        # 0.5 px per step: a short pull leaves a fraction; it must not carry over.
        worker, clock, inp = patch(self, settings(pull_y=0.5, step_ms=100), 3.0)
        inp.hold_buttons()
        clock.at(0.09, inp.release_buttons)    # 0.45 px built up, nothing moved
        clock.at(1.0, inp.hold_buttons)
        clock.at(1.07, inp.release_buttons)    # 0.35 px: 0.8 (1 px) if carried
        worker._loop()
        self.assertEqual(inp.moves, [])


class HotkeyTest(unittest.TestCase):
    def tap(self, keys, s=None, hold_for=0.2):
        s = s or settings()
        worker, clock, inp = patch(self, s, 0.5)
        clock.at(0.05, lambda: inp.held.update(keys))
        clock.at(0.05 + hold_for, lambda: inp.held.difference_update(keys))
        worker._loop()
        return s

    def test_holding_a_key_counts_once(self):
        s = self.tap({m.VK_F8})
        self.assertEqual(s.pull_y, m.DEFAULT_PULL_Y + ui.PULL_STEP)

    def test_each_hotkey(self):
        base = settings(pull_y=5, pull_x=0, step_ms=100)
        cases = {
            m.VK_F7: ("pull_y", 4.75), m.VK_F8: ("pull_y", 5.25),
            m.VK_F9: ("pull_x", -0.25), m.VK_F10: ("pull_x", 0.25),
            m.VK_F11: ("step_ms", 110), m.VK_F12: ("step_ms", 90),
            m.VK_F6: ("jitter", True),
        }
        for vk, (field, want) in cases.items():
            s = settings(**base._snapshot())
            self.tap({vk}, s)
            self.assertEqual(getattr(s, field), want, hex(vk))

    def test_f5_resets(self):
        s = self.tap({m.VK_F5}, settings(pull_y=9, step_ms=30))
        self.assertEqual((s.pull_y, s.step_ms), (m.DEFAULT_PULL_Y, m.DEFAULT_STEP_MS))

    def test_f4_and_shift_f4_switch_profile(self):
        s = settings()
        s.add("B")
        s.add("C")
        s.use("Default")
        self.tap({ui.VK_F4}, s)
        self.assertEqual(s.active, "B")
        self.tap({ui.VK_F4, ui.VK_SHIFT}, s)
        self.assertEqual(s.active, "Default")
        self.assertEqual(s.notice[1], "Profile: Default")

    def test_alt_f4_is_left_alone(self):
        s = settings()
        s.add("B")
        s.use("Default")
        self.tap({ui.VK_F4, ui.VK_MENU}, s)
        self.assertEqual(s.active, "Default")

    def test_hotkeys_work_while_pulling(self):
        s = settings(pull_y=2)
        worker, clock, inp = patch(self, s, 0.5)
        inp.hold_buttons()
        clock.at(0.1, lambda: inp.held.add(m.VK_F8))
        clock.at(0.12, lambda: inp.held.discard(m.VK_F8))
        worker._loop()
        self.assertEqual(s.pull_y, 2.25)


class CapsLockTest(unittest.TestCase):
    def test_caps_lock_shows_no_popup_but_updates_status(self):
        s = settings()
        worker, clock, inp = patch(self, s, 0.5)
        inp.caps = False
        worker.caps = False
        clock.at(0.1, lambda: setattr(inp, "caps", True))
        clock.at(0.2, lambda: setattr(inp, "caps", False))
        clock.at(0.3, lambda: setattr(inp, "caps", True))
        worker._loop()
        self.assertEqual(s.notice, (0, ""))
        self.assertTrue(worker.caps)


class ErrorTest(unittest.TestCase):
    def test_blocked_input_is_reported_then_cleared(self):
        worker, clock, inp = patch(self, settings(pull_y=10, step_ms=10), 1.0)
        inp.hold_buttons()
        inp.blocked = True
        seen = []
        clock.at(0.3, lambda: (seen.append(worker.error), setattr(inp, "blocked", False)))
        worker._loop()
        self.assertTrue(seen[0].startswith("SendInput blocked"))
        self.assertEqual(worker.error, "")
        self.assertTrue(inp.moves)

    def test_crash_in_loop_restarts_it(self):
        s = settings(pull_y=5)
        worker, clock, inp = patch(self, s, 2.0)
        inp.hold_buttons()
        calls = []
        real_loop = worker._loop

        def flaky():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("boom")
            real_loop()

        worker._loop = flaky
        worker.run()
        self.assertEqual(len(calls), 2)
        self.assertTrue(inp.moves)


class JitterTest(unittest.TestCase):
    def test_jitter_adds_single_pixel_sideways_moves(self):
        random.seed(1)
        worker, _, inp = patch(self, settings(pull_x=0, pull_y=1, step_ms=10, jitter=True), 2.0)
        inp.hold_buttons()
        worker._loop()
        side = [dx for dx, _ in inp.moves if dx]
        self.assertTrue(side)
        self.assertTrue(all(dx in (-1, 1) for dx in side))
        self.assertAlmostEqual(inp.total()[1], 200, delta=1)


if __name__ == "__main__":
    unittest.main()
