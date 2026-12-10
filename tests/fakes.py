"""A fake clock and fake keyboard/mouse for driving MacroWorker._loop."""

import macro as m
import ui


class FakeTime:
    """Stands in for the `time` module inside ui.py.

    sleep() moves the clock forward instead of waiting, plus `overhead`
    seconds to model a real OS waking the thread a bit late. When the clock
    passes `until`, it sets the worker's stop event so the loop exits.
    """

    def __init__(self, worker, until, overhead=0.0):
        self.now = 1000.0
        self.worker = worker
        self.until = self.now + until
        self.overhead = overhead
        self.hooks = []  # (time, fn): run once when the clock reaches time
        self.sleeps = 0

    def perf_counter(self):
        return self.now

    monotonic = perf_counter

    def at(self, seconds, fn):
        self.hooks.append((self.now + seconds, fn))

    def sleep(self, seconds):
        self.sleeps += 1
        self.now += seconds + self.overhead
        for item in list(self.hooks):
            if self.now >= item[0]:
                self.hooks.remove(item)
                item[1]()
        if self.now >= self.until:
            self.worker.stop_event.set()


class FakeInput:
    """Keys held down, Caps Lock state, and every mouse move sent."""

    def __init__(self):
        self.held = set()
        self.caps = True
        self.moves = []
        self.times = []   # clock time of each move (when a clock is attached)
        self.clock = None
        self.blocked = False
        self.front = ""  # exe of the window in front
        self.own = False  # the macro's own window is in front

    def is_pressed(self, vk):
        return vk in self.held

    def is_capslock_on(self):
        return self.caps

    def is_toggled(self, vk):
        return self.caps if vk == m.VK_CAPITAL else False

    def foreground_exe(self):
        return self.front

    def foreground_is_own(self):
        return self.own

    def move_rel(self, dx, dy):
        if self.blocked:
            raise PermissionError("SendInput blocked (Windows error 5)")
        self.moves.append((dx, dy))
        if self.clock is not None:
            self.times.append(self.clock.now)

    def hold_buttons(self):
        self.held |= {m.VK_LBUTTON, m.VK_RBUTTON}

    def release_buttons(self):
        self.held -= {m.VK_LBUTTON, m.VK_RBUTTON}

    def total(self):
        return (sum(d[0] for d in self.moves), sum(d[1] for d in self.moves))


def patch(testcase, settings, seconds, overhead=0.0):
    """Wire a MacroWorker to fakes. Returns (worker, clock, inputs)."""
    inp = FakeInput()
    saved = (ui.time, m.is_pressed, m.is_capslock_on, m.move_rel, m.foreground_exe, m.is_toggled,
             m.foreground_is_own)
    m.is_pressed, m.is_capslock_on, m.move_rel = inp.is_pressed, inp.is_capslock_on, inp.move_rel
    m.foreground_exe, m.is_toggled = inp.foreground_exe, inp.is_toggled
    m.foreground_is_own = inp.foreground_is_own
    worker = ui.MacroWorker(settings)
    clock = FakeTime(worker, seconds, overhead)
    inp.clock = clock
    ui.time = clock

    def restore():
        (ui.time, m.is_pressed, m.is_capslock_on, m.move_rel, m.foreground_exe,
         m.is_toggled, m.foreground_is_own) = saved

    testcase.addCleanup(restore)
    return worker, clock, inp
