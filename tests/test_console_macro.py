"""The console version, macro.main(), driven by a fake clock and fake input."""

import contextlib
import io
import unittest

import winstub  # noqa: F401  (must come before macro)
import macro as m
from fakes import FakeInput


class Clock:
    """Replaces time.sleep / precise_sleep in macro.py; ends main() by
    raising KeyboardInterrupt (like Ctrl+C) once `until` seconds pass."""

    def __init__(self, until):
        self.now = 0.0
        self.until = until
        self.hooks = []

    def at(self, t, fn):
        self.hooks.append((t, fn))

    def advance(self, seconds):
        self.now += seconds
        for item in list(self.hooks):
            if self.now >= item[0]:
                self.hooks.remove(item)
                item[1]()
        if self.now >= self.until:
            raise KeyboardInterrupt

    def sleep(self, seconds):
        self.advance(seconds)

    def precise_sleep(self, ms):
        self.advance(ms / 1000.0)


class FakeTimeModule:
    def __init__(self, clock):
        self.sleep = clock.sleep
        self.perf_counter = lambda: clock.now


class ConsoleMacroTest(unittest.TestCase):
    def run_main(self, seconds, setup):
        clock = Clock(seconds)
        inp = FakeInput()
        saved = (m.time, m.precise_sleep, m.is_pressed, m.is_capslock_on, m.move_rel)
        m.time = FakeTimeModule(clock)
        m.precise_sleep = clock.precise_sleep
        m.is_pressed, m.is_capslock_on, m.move_rel = inp.is_pressed, inp.is_capslock_on, inp.move_rel
        try:
            setup(clock, inp)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                m.main()
        finally:
            m.time, m.precise_sleep, m.is_pressed, m.is_capslock_on, m.move_rel = saved
        return clock, inp, out.getvalue()

    def test_default_speed(self):
        _, inp, out = self.run_main(2.05, lambda c, i: i.hold_buttons())
        self.assertEqual(inp.total(), (-5, 10))  # X -0.25, Y 0.5 per 100 ms
        self.assertIn("Macro stopped.", out)

    def test_no_move_after_release(self):
        # Slow interval: 1 s per step. Let go 0.25 s into a step: nothing
        # may move after that.
        def setup(clock, inp):
            inp.hold_buttons()
            clock.at(2.25, lambda: setattr(clock, "released_at", len(inp.moves)))
            clock.at(2.25, inp.release_buttons)

        saved = m.DEFAULT_STEP_MS
        m.DEFAULT_STEP_MS = 1000.0
        try:
            clock, inp, _ = self.run_main(4.0, setup)
        finally:
            m.DEFAULT_STEP_MS = saved
        self.assertEqual(len(inp.moves), clock.released_at)

    def test_caps_off_never_moves(self):
        def setup(clock, inp):
            inp.caps = False
            inp.hold_buttons()
        _, inp, out = self.run_main(1.0, setup)
        self.assertEqual(inp.moves, [])
        self.assertIn("OFF - Standby", out)

    def test_hotkey_changes_print_settings(self):
        def setup(clock, inp):
            clock.at(0.1, lambda: inp.held.add(m.VK_F8))
            clock.at(0.3, lambda: inp.held.discard(m.VK_F8))
        _, _, out = self.run_main(0.5, setup)
        self.assertIn("Y=0.75", out)
        self.assertEqual(out.count("Y=0.75"), 1)  # held key counts once


if __name__ == "__main__":
    unittest.main()
