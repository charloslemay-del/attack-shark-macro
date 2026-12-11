"""Recoil pattern: strength and sideways pull that change over a spray.

The macro and the preview both run on ui.Spray, so these check its math
against brute force, then the real loop against the preview and the
ideal path, pixel by pixel.
"""

import json
import os
import random
import shutil
import sys
import tempfile
import threading
import types
import unittest

import winstub  # noqa: F401  (must come before ui)
import ui
from fakes import patch

ZIGZAG = {"curve": ((0, 120), (120, 100), (300, 70), (500, 90), (800, 60)),
          "drift": ((0, 0), (200, 1.5), (450, -1.5), (700, 1.0))}


def brute_moved(sp, t0, t1, n=20000):
    """Distance from t0 to t1 by adding up tiny steps."""
    h = (t1 - t0) / n
    xs = ys = 0.0
    for i in range(n):
        x, y = sp.rate(t0 + (i + 0.5) * h)
        xs += x * h
        ys += y * h
    return xs, ys


class CleanPatternTest(unittest.TestCase):
    def clean(self, pts):
        return ui.clean_pattern(pts, ui.STRENGTH_MIN, ui.STRENGTH_MAX, 1.0)

    def test_sorted_snapped_and_clamped(self):
        self.assertEqual(self.clean([[500, 40.4], [0, 100], [123, 250], [9999, -3]]),
                         ((0.0, 100.0), (120.0, 200.0), (500.0, 40.0), (5000.0, 0.0)))

    def test_first_point_is_at_zero(self):
        self.assertEqual(self.clean([[300, 60]]), ((0.0, 60.0), (300.0, 60.0)))

    def test_same_time_twice_keeps_the_first(self):
        self.assertEqual(self.clean([[0, 100], [200, 50], [204, 80]]),
                         ((0.0, 100.0), (200.0, 50.0)))

    def test_at_most_max_points(self):
        pts = [[i * 100, 100] for i in range(30)]
        self.assertEqual(len(self.clean(pts)), ui.PATTERN_MAX_POINTS)

    def test_empty_means_no_pattern(self):
        self.assertEqual(self.clean([]), ())

    def test_junk_raises(self):
        for junk in ("abc", [[0, "x"]], [[0, float("nan")]], [[True, 3]], [[1, 2, 3]], [5],
                     {"0": 100}):
            with self.assertRaises((TypeError, ValueError), msg=junk):
                self.clean(junk)


class SprayMathTest(unittest.TestCase):
    def test_strength_and_side_between_points(self):
        sp = ui.Spray(0, 10, 10, curve=((0, 100), (200, 50)), drift=((0, 0), (100, 2)))
        self.assertAlmostEqual(sp.strength(100), 0.75)
        self.assertAlmostEqual(sp.side(50), 1.0)
        self.assertAlmostEqual(sp.side(5000), 2.0)        # last value holds
        self.assertEqual(sp.rate(100), (0.75 * 0 + 2.0 / 10, 0.75))

    def test_sideways_is_added_to_the_slider_and_scaled_by_the_multiplier(self):
        sp = ui.Spray(-1.0, 10, 50, mult=2.0, curve=((0, 50),), drift=((0, 3),))
        # x: (-1 x 50% + 3) x 2 / 50 ms; y: 10 x 50% x 2 / 50 ms
        x, y = sp.rate(10)
        self.assertAlmostEqual(x, 2.5 * 2 / 50)
        self.assertAlmostEqual(y, 5 * 2 / 50)

    def test_moved_is_exact(self):
        random.seed(3)
        for _ in range(20):
            sp = ui.Spray(random.uniform(-3, 3), random.uniform(0, 15), 50,
                          random.choice((1.0, 1.4)), random.choice((0, 37, 120)),
                          random.choice((0, 333, 900)), **ZIGZAG)
            t0 = random.uniform(0, 600)
            t1 = t0 + random.uniform(0.01, 400)
            got, want = sp.moved(t0, t1), brute_moved(sp, t0, t1)
            # (brute force itself is off by up to ~0.006 px at a start or stop)
            self.assertAlmostEqual(got[0], want[0], delta=0.01)
            self.assertAlmostEqual(got[1], want[1], delta=0.01)

    def test_pixel_wait_is_exact(self):
        # Waiting that long makes pull_tick move; a hair less doesn't.
        random.seed(4)
        checked = 0
        for _ in range(400):
            sp = ui.Spray(random.uniform(-3, 3), random.uniform(0, 15), 50,
                          delay_ms=random.choice((0, 40)),
                          limit_ms=random.choice((0, 700)), **ZIGZAG)
            t = random.uniform(0, 900)
            ax, ay = random.uniform(-0.5, 0.49), random.uniform(-0.5, 0.49)
            w = sp.pixel_wait(ax, ay, t)
            if w == float("inf"):
                mx, my = sp.moved(t, t + ui.PIXEL_HORIZON_MS)
                self.assertEqual(ui.pull_tick(ax, ay, mx, my, 1, 1)[:2], (0, 0))
                continue
            if w > 0.002:
                mx, my = sp.moved(t, t + w - 0.001)
                self.assertEqual(ui.pull_tick(ax, ay, mx, my, 1, 1)[:2], (0, 0))
            mx, my = sp.moved(t, t + w + 0.001)
            self.assertNotEqual(ui.pull_tick(ax, ay, mx, my, 1, 1)[:2], (0, 0))
            checked += 1
        self.assertGreater(checked, 200)

    def test_one_point_pattern_holds_the_whole_spray(self):
        # One point = that value from the start (e.g. the first point dragged
        # down to 50% after the others were removed).
        sp = ui.Spray(0, 10, 10, curve=((0, 50),), drift=((0, 3),))
        mx, my = sp.moved(0, 100)
        self.assertAlmostEqual(mx, 30.0)
        self.assertAlmostEqual(my, 50.0)
        self.assertAlmostEqual(sp.pixel_wait(0, 0, 0), 0.5 / 0.5)
        self.assertEqual(ui.pull_path(0, 10, 10, curve=((0, 50),))[-1], (0, 500))

    def test_steady_pull_matches_next_pixel_wait(self):
        sp = ui.Spray(0, 11.5, 50)
        self.assertTrue(sp.steady)
        self.assertAlmostEqual(sp.pixel_wait(0, 0, 123), ui.next_pixel_wait(0, 0, 0, 11.5, 50))

    def test_backlog_is_due_now(self):
        self.assertEqual(ui.Spray(0, 20, 10, **ZIGZAG).pixel_wait(0, 2.0, 50), 0.0)

    def test_peak_speed(self):
        # 10 px per 10 ms = 1000 px/s at 100%; the zigzag peaks at 120%.
        self.assertAlmostEqual(ui.Spray(0, 10, 10, **ZIGZAG).peak(), 1200, delta=1)
        self.assertAlmostEqual(ui.Spray(0, 10, 10).peak(), 1000)
        self.assertEqual(ui.Spray(0, 10, 10, limit_ms=50, delay_ms=50).peak(), 0)


class PatternPathTest(unittest.TestCase):
    def test_sideways_turns(self):
        # Right for the first 200 ms, then left.
        pts = ui.pull_path(0, 10, 50, seconds=0.8, drift=((0, 0), (200, 2), (400, -2)))
        xs = [p[0] for p in pts]
        self.assertEqual(max(xs), xs[300])
        self.assertGreater(xs[300], 4)
        self.assertLess(xs[-1], xs[300] - 4)

    def test_flat_pattern_is_the_flat_path(self):
        self.assertEqual(ui.pull_path(-1.25, 11.5, 50, curve=((0, 100),), drift=((0, 0),)),
                         ui.pull_path(-1.25, 11.5, 50))

    def test_preview_covers_the_pattern(self):
        self.assertEqual(ui.preview_seconds(drift=((0, 0), (1500, 1))), 2.0)


class PatternLoopTest(unittest.TestCase):
    def run_loop(self, seconds, overhead=0.0, sens=1.0, **kw):
        s = ui.Settings()
        s.set(**kw)
        s.set_sens(sens)
        worker, clock, inp = patch(self, s, seconds, overhead)
        inp.hold_buttons()
        worker._loop()
        return s, inp

    def test_loop_matches_the_preview(self):
        random.seed(7)
        for _ in range(40):
            kw = dict(pull_x=random.choice((0, -1.25, 2.5)), pull_y=random.uniform(0, 12),
                      step_ms=random.choice((20, 50, 100)), delay_ms=random.choice((0, 60)),
                      limit_ms=random.choice((0, 900)), **ZIGZAG)
            sens = random.choice((1.0, 1.4))
            if ui.Spray(kw["pull_x"], kw["pull_y"], kw["step_ms"], sens, kw["delay_ms"],
                        kw["limit_ms"], **ZIGZAG).peak() > ui.SAFE_SPEED:
                continue
            overhead = random.choice((0.0, 0.0003, 0.002))
            s, inp = self.run_loop(1.2, overhead, sens, **kw)
            end = ui.pull_path(s.pull_x, s.pull_y, s.step_ms, seconds=1.2, mult=s.mult(),
                               delay_ms=s.delay_ms, limit_ms=s.limit_ms, curve=s.curve,
                               drift=s.drift)[-1]
            got = inp.total()
            self.assertAlmostEqual(got[0], end[0], delta=1, msg=(kw, overhead))
            self.assertAlmostEqual(got[1], end[1], delta=1, msg=(kw, overhead))

    def test_every_pixel_on_time_on_both_axes(self):
        # Pixel n on an axis is due when the ideal path gets half way to it;
        # each one must go out within 0.2 ms after that, never before.
        s, inp = self.run_loop(1.0, pull_y=11.5, step_ms=50, delay_ms=30, **ZIGZAG)
        sp = s.spray()
        for axis in (0, 1):
            pos = 0
            for t, move in zip(inp.times, inp.moves):
                d = move[axis]
                if not d:
                    continue
                pos += d
                at = (t - 1000.0) * 1000.0
                # where the ideal path was just before and just after the move
                before = sp.moved(0, at - 0.2)[axis]
                after = sp.moved(0, at)[axis]
                self.assertLessEqual(abs(after - pos), 0.5 + 1e-6, (axis, at))
                self.assertGreater(abs(before - (pos - d)), 0.5 - 0.1 - 1e-6, (axis, at))
        self.assertLessEqual(max(max(abs(dx), abs(dy)) for dx, dy in inp.moves), 1)

    def test_stays_within_half_a_pixel_with_late_wakeups(self):
        s, inp = self.run_loop(1.0, overhead=0.0003, pull_y=11.5, step_ms=50, **ZIGZAG)
        sp = s.spray()
        x = y = 0
        for t, (dx, dy) in zip(inp.times, inp.moves):
            x, y = x + dx, y + dy
            ix, iy = sp.moved(0, (t - 1000.0) * 1000.0)
            self.assertLessEqual(abs(ix - x), 0.6)
            self.assertLessEqual(abs(iy - y), 0.6)

    def test_no_jitter_while_the_curve_is_at_zero(self):
        s = ui.Settings()
        s.set(pull_y=0, pull_x=0, step_ms=10, jitter=True,
              curve=((0, 100), (300, 100), (310, 0)))
        worker, clock, inp = patch(self, s, 1.0)
        inp.hold_buttons()
        worker._loop()
        times = [(t - 1000.0) for t, (dx, _) in zip(inp.times, inp.moves) if dx]
        self.assertTrue(times)
        self.assertLess(max(times), 0.311)

    def test_marker_follows_the_spray(self):
        s = ui.Settings()
        s.set(pull_y=5)
        worker, clock, inp = patch(self, s, 0.6)
        seen = []
        clock.at(0.1, inp.hold_buttons)
        clock.at(0.35, lambda: seen.append(worker.spray_ms))
        clock.at(0.4, inp.release_buttons)
        clock.at(0.45, lambda: seen.append(worker.spray_ms))
        worker._loop()
        self.assertAlmostEqual(seen[0], 250, delta=6)
        self.assertEqual(seen[1], -1.0)


class PatternSettingsTest(unittest.TestCase):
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

    def test_round_trip_per_profile(self):
        s = ui.Settings()
        s.set(**ZIGZAG)
        s.add("Smg")
        s.set(curve=(), drift=((0, -1),))
        s.save()
        t = ui.Settings()
        t.load()
        self.assertEqual((t.curve, t.drift), ((), ((0.0, -1.0),)))
        t.use("Default")
        self.assertEqual(t.drift, ui.clean_pattern(ZIGZAG["drift"], -10, 10, 0.01))
        self.assertEqual(t.curve[0], (0.0, 120.0))

    def test_reset_and_undo(self):
        s = ui.Settings()
        s.set(**ZIGZAG)
        s.checkpoint()
        s.reset()
        self.assertEqual((s.curve, s.drift), ((), ()))
        self.assertTrue(s.undo())
        self.assertEqual(len(s.drift), 4)

    def test_snapshots_never_change_afterwards(self):
        s = ui.Settings()
        s.set(curve=[[0, 100], [300, 50]])
        snap = s._snapshot()
        self.assertIsInstance(s.curve, tuple)
        s.set(curve=((0, 80),))
        self.assertEqual(snap["curve"], ((0.0, 100.0), (300.0, 50.0)))

    def test_junk_pattern_keeps_the_file(self):
        self.write({"active": "A", "profiles": {"A": {"pull_y": 3, "drift": [[0, "left"]]}}})
        s = ui.Settings()
        s.load()
        self.assertTrue(os.path.exists(self.path + ".bad"))
        self.assertTrue(s.load_error)

    def test_spray_is_made_again_only_on_change(self):
        s = ui.Settings()
        a = s.spray()
        self.assertIs(s.spray(), a)
        s.set(pull_y=3)
        self.assertIsNot(s.spray(), a)
        b = s.spray()
        s.set_sens(2)
        self.assertIsNot(s.spray(), b)


class LoadFixesTest(unittest.TestCase):
    """Hand-edited settings.json files that used to break things."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "settings.json")
        self._old_path = ui.SETTINGS_PATH
        ui.SETTINGS_PATH = self.path

    def tearDown(self):
        ui.SETTINGS_PATH = self._old_path
        shutil.rmtree(self.dir)

    def load(self, data):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        s = ui.Settings()
        s.load()
        return s

    def test_active_that_is_not_text_does_not_crash(self):
        # Used to raise TypeError (unhashable list) and stop the app opening.
        for active in (["A"], {"A": 1}, 5, None):
            s = self.load({"active": active, "profiles": {"A": {"pull_y": 3}}})
            self.assertEqual(s.active, "A")

    def test_false_written_as_text_is_off(self):
        s = self.load({"on_top": "false", "hud": "no", "tray": "0",
                       "profiles": {"A": {"jitter": "false"}}})
        self.assertEqual((s.on_top, s.hud, s.tray, s.jitter), (False, False, False, False))
        s = self.load({"on_top": "true", "profiles": {"A": {"jitter": 1}}})
        self.assertEqual((s.on_top, s.jitter), (True, True))

    def test_names_cut_to_16_letters_keep_the_first(self):
        s = self.load({"active": "B", "profiles": {"a" * 20: {"pull_y": 3},
                                                   "a" * 18: {"pull_y": 7}}})
        self.assertEqual(s.names(), ["a" * 16])
        self.assertEqual(s.pull_y, 3)

    def test_not_a_dict_keeps_the_file(self):
        for junk in ([], "x", 5):
            s = self.load(junk)
            self.assertTrue(s.load_error)


class ThreadSafetyTest(unittest.TestCase):
    def test_switching_profiles_while_changing_values(self):
        # The macro thread switches profiles (hotkey, auto switch) while the
        # window changes a value. A profile must never get the other
        # profile's values.
        s = ui.Settings()
        s.set(step_ms=10)
        s.add("B")
        s.set(step_ms=500)
        old = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        self.addCleanup(sys.setswitchinterval, old)
        stop = threading.Event()

        def switcher():
            while not stop.is_set():
                s.use("Default")
                s.use("B")

        th = threading.Thread(target=switcher)
        th.start()
        try:
            for i in range(20000):
                s.set(pull_y=(i % 40) / 4)
        finally:
            stop.set()
            th.join()
        self.assertEqual(s.profiles["Default"]["step_ms"], 10)
        self.assertEqual(s.profiles["B"]["step_ms"], 500)


try:
    import tkinter as tk
    _root = tk.Tk()
    _root.destroy()
    HAVE_TK = True
except Exception:  # no display
    HAVE_TK = False


@unittest.skipUnless(HAVE_TK, "needs a display")
class PatternGraphTest(unittest.TestCase):
    """The graph in the real window (hidden; the macro thread isn't run)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self._old_path = ui.SETTINGS_PATH
        ui.SETTINGS_PATH = os.path.join(self.dir, "settings.json")
        with open(ui.SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump({"tray": False, "hud": False,
                       "profiles": {"Default": {"pull_y": 11.5, "step_ms": 50}}}, f)
        self._start = ui.MacroWorker.start
        ui.MacroWorker.start = lambda self: None  # never read keys or move the mouse
        # On Windows a posted menu waits for a click: build menus, don't show them.
        self._popup = tk.Menu.tk_popup
        tk.Menu.tk_popup = lambda self, *a, **k: None
        self.root = tk.Tk()
        # Shown (so real mouse events reach the canvas) but off screen,
        # see-through and without a taskbar button.
        self.root.overrideredirect(True)
        self.root.geometry("+-6000+-6000")
        try:
            self.root.attributes("-alpha", 0.0)
        except tk.TclError:
            pass
        self.errors = []
        self.root.report_callback_exception = lambda *a: self.errors.append(a)
        self.app = ui.App(self.root)
        self.g = self.app.graph
        self.cancel_timers()  # the tests tick the window themselves; no focus grab
        self.root.update()

    def cancel_timers(self):
        for pending in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(pending)

    def tearDown(self):
        ui.MacroWorker.start = self._start
        tk.Menu.tk_popup = self._popup
        self.app.closed = True
        self.cancel_timers()
        self.root.destroy()
        ui.SETTINGS_PATH = self._old_path
        shutil.rmtree(self.dir)
        self.assertEqual(self.errors, [])

    def mouse(self, handler, x, y):
        # The graph's own handlers, with the position a click would have
        # (Tk can't send a double-click, and the hidden window gets no clicks).
        getattr(self.g, handler)(types.SimpleNamespace(x=x, y=y, x_root=0, y_root=0))

    def tick(self):
        self.app._tick()
        self.root.update()

    def drag(self, start, end):
        self.mouse("_hover", *start)
        self.mouse("_press", *start)
        self.mouse("_move", *end)
        self.mouse("_release", *end)
        self.tick()

    def test_double_click_adds_and_drag_moves(self):
        s, g = self.app.s, self.g
        self.mouse("_double", *g.xy(400, 50))
        self.tick()
        self.assertEqual(s.curve, ((0.0, 100.0), (400.0, 50.0)))
        self.drag(g.xy(400, 50), g.xy(600, 30))
        self.assertEqual(s.curve, ((0.0, 100.0), (600.0, 30.0)))
        self.drag(g.xy(0, 100), g.xy(300, 150))  # the first point only goes up/down
        self.assertEqual(s.curve[0], (0.0, 150.0))

    def test_real_mouse_drag(self):
        # Through Tk's own event handling: the point under the mouse is
        # redrawn while dragging, which used to stop the drag dead.
        c, s, g = self.app.c, self.app.s, self.g
        s.set(curve=((0, 100), (300, 80)))
        self.tick()

        def ev(seq, t, v, **kw):
            x, y = g.xy(t, v)
            c.event_generate(seq, x=int(round(x)), y=int(round(y)), **kw)
            self.root.update()

        ev("<Motion>", 300, 80)
        ev("<Button-1>", 300, 80)
        for t, v in ((330, 70), (370, 60), (400, 50)):
            ev("<B1-Motion>", t, v, state=0x100)
        ev("<ButtonRelease-1>", 400, 50)
        self.assertIsNone(g.drag)
        self.assertEqual(s.curve[1][0], 400.0)
        self.assertAlmostEqual(s.curve[1][1], 50.0, delta=5)
        ev("<Motion>", 400, s.curve[1][1])
        ev("<Button-3>", 400, s.curve[1][1])
        self.assertEqual(s.curve, ((0.0, 100.0),))

    def test_points_keep_their_order(self):
        s, g = self.app.s, self.g
        s.set(curve=((0, 100), (300, 80), (600, 60)))
        self.tick()
        self.drag(g.xy(600, 60), g.xy(100, 60))
        self.assertEqual(s.curve[2], (310.0, 60.0))

    def test_right_click_removes_a_point(self):
        s, g = self.app.s, self.g
        s.set(curve=((0, 100), (300, 80), (600, 60)))
        self.tick()
        self.mouse("_right", *g.xy(300, 80))
        self.assertEqual(s.curve, ((0.0, 100.0), (600.0, 60.0)))

    def test_sideways_tab(self):
        s, g = self.app.s, self.g
        g.set_tab("drift")
        self.mouse("_double", *g.xy(300, 1.5))
        self.tick()
        self.assertEqual(s.drift, ((0.0, 0.0), (300.0, 1.5)))
        self.assertEqual(s.curve, ())
        # Dragged to the edge (+-2) and let go: the scale zooms out to +-5.
        self.drag(g.xy(300, 1.5), g.xy(300, 9))
        self.assertEqual(s.drift[1], (300.0, 2.0))
        self.assertEqual(g.spec[2], 5.0)

    def test_preset_and_mirror(self):
        s = self.app.s
        e = type("E", (), {"x_root": 0, "y_root": 0})()
        menu = self.app._pattern_menu(e, "drift")
        menu.unpost()
        menu.invoke(1)  # Right, then left
        self.assertEqual(s.drift, ui.DRIFT_PRESETS[1][1])
        menu = self.app._pattern_menu(e, "drift")
        menu.unpost()
        menu.invoke(menu.index("Mirror: swap left and right"))
        self.assertEqual(s.drift[1], (300.0, -1.5))
        menu = self.app._pattern_menu(e, "drift")
        menu.unpost()
        menu.invoke(menu.index("Sideways 10% weaker"))
        self.assertEqual(s.drift[1], (300.0, -1.35))
        menu = self.app._pattern_menu(e, "drift")
        menu.unpost()
        menu.invoke(menu.index("Sideways 10% stronger"))
        self.assertEqual(s.drift[1], (300.0, -1.49))
        menu = self.app._pattern_menu(e, "curve")
        menu.unpost()
        menu.invoke(1)  # Hard first kick, then settle
        self.assertEqual(s.curve, ui.CURVE_PRESETS[1][1])
        shaky = ((0.0, 0.0), (100.0, 150.0), (250.0, 10.0), (400.0, 160.0), (550.0, 0.0),
                 (700.0, 150.0))
        s.set(curve=shaky)
        menu = self.app._pattern_menu(e, "curve")
        menu.unpost()
        menu.invoke(menu.index("Smooth out (less shaking)"))
        self.assertEqual(s.curve, ui.smooth_out("curve", shaky))
        self.assertNotEqual(s.curve, shaky)

    def test_recorded_sprays_show_next_to_the_path(self):
        c, s = self.app.c, self.app.s
        spray = [(0.0, k * 2.0) for k in range(101)]  # every 10 ms: 200 px down in 1 s
        s.set_recorded(True, [spray, spray], pull_y=10.0, step_ms=50.0, limit_ms=1000.0)
        self.tick()

        def gray():
            return [i for i in c.find_withtag("preview")
                    if c.type(i) == "line" and c.itemcget(i, "fill") == ui.TRACE]
        self.assertEqual(len(gray()), 2)
        texts = [c.itemcget(i, "text") for i in c.find_withtag("preview") if c.type(i) == "text"]
        self.assertIn("gray: you", texts)
        s.set_sens(2.0)  # drawn at the multiplier in use, like the pull
        self.tick()
        self.assertEqual(len(gray()), 2)
        s.add_gun("SMG")  # another gun: its own recording (none yet)
        self.tick()
        self.assertEqual(gray(), [])
        s.use_gun(ui.FIRST_GUN)
        self.tick()
        self.assertEqual(len(gray()), 2)

    def test_type_a_point(self):
        s = self.app.s
        s.set(curve=((0, 100), (300, 80)))
        self.tick()
        d = self.app._edit_point("curve", 1)
        entries = [w for w in d.winfo_children() if isinstance(w, tk.Entry)]
        entries[0].delete(0, "end")
        entries[0].insert(0, "455")
        entries[1].delete(0, "end")
        entries[1].insert(0, "42.4")  # whole percent
        self.button(d, "OK").invoke()
        self.assertEqual(s.curve, ((0.0, 100.0), (460.0, 42.0)))
        self.assertFalse(d.winfo_exists())
        d = self.app._edit_point("curve", 1)
        self.button(d, "Remove").invoke()
        self.assertEqual(s.curve, ((0.0, 100.0),))
        d = self.app._edit_point("curve", 0)  # the start: no Remove, time fixed
        self.assertIsNone(self.button(d, "Remove"))
        d.destroy()

    def button(self, widget, text):
        for w in widget.winfo_children():
            if isinstance(w, tk.Button) and w.cget("text") == text:
                return w
            found = self.button(w, text)
            if found is not None:
                return found
        return None

    def test_preview_and_graph_follow_the_settings(self):
        s = self.app.s
        s.set(curve=ui.curve_from_fade(400, 40))
        self.tick()
        self.assertEqual(self.app.preview_pts[-1], ui.pull_path(
            0, 11.5, 50, curve=s.curve)[-1])
        self.assertEqual(self.g.spec[0], 1000.0)
        s.set(limit_ms=2000)
        self.tick()
        self.assertEqual(self.g.spec[0], 2500.0)

    def test_marker_shows_while_pulling(self):
        c, w = self.app.c, self.app.worker
        w.pulling, w.spray_ms = True, 500.0
        self.tick()
        self.assertEqual(c.itemcget(self.g.playhead, "state"), "normal")
        self.assertAlmostEqual(c.coords(self.g.playhead)[0], self.g.xy(500, 0)[0])
        self.assertEqual(c.itemcget("pathdot", "state"), "normal")
        w.pulling, w.spray_ms = False, -1.0
        self.tick()
        self.assertEqual(c.itemcget(self.g.playhead, "state"), "hidden")
        self.assertEqual(c.itemcget("pathdot", "state"), "hidden")

    def test_speed_note_turns_red_when_too_fast(self):
        c, s = self.app.c, self.app.s
        self.tick()
        self.assertIn("230 px/s down", c.itemcget(self.app.rate, "text"))
        s.set(curve=((0, 100), (500, 200)), pull_y=11.5, step_ms=20)  # 1150 px/s at 200%
        self.tick()  # fine now: a move can cover 8 ms of pull (it was 3 px)
        self.assertNotEqual(c.itemcget(self.app.rate, "fill"), ui.RED)
        s.set(curve=((0, 100), (500, 200)), pull_y=20, step_ms=10)
        s.set_sens(2.0)  # 8000 px/s at 200%
        self.tick()
        self.assertEqual(c.itemcget(self.app.rate, "fill"), ui.RED)
        self.assertIn("8000", c.itemcget(self.app.rate, "text"))

    def test_stop_before_the_delay_is_flagged(self):
        s = self.app.s
        s.set(delay_ms=300, limit_ms=200)
        self.tick()
        texts = [self.app.c.itemcget(i, "text") for i in self.app.c.find_withtag("pgd")
                 if self.app.c.type(i) == "text"]
        self.assertTrue(any("no pull" in t for t in texts))


    def test_record_from_the_screen(self):
        app, s = self.app, self.app.s
        app._record_menu(types.SimpleNamespace(x_root=0, y_root=0))  # a right-click on Record
        app._set_rec_source("screen")
        self.assertEqual(s.rec_source, "screen")
        app._show_record()
        self.assertEqual(app.c.itemcget(app.rec_txt, "text"), "\u25cf Rec screen")
        self.assertIn("From the screen", app.c.itemcget(app.pattern_hint, "text"))
        app._open_settings()
        self.assertEqual(app.rec_source_box.get(), "screen")
        app.worker.record = "aim"  # no switching in the middle of a recording
        app._set_rec_source("mouse")
        self.assertEqual((s.rec_source, app.rec_source_box.get()), ("screen", "screen"))
        app._show_record()
        self.assertEqual(app.c.itemcget(app.rec_txt, "text"), "\u25cf Hold still")
        app.worker.record = None
        app._set_rec_source("mouse")
        app._show_record()
        self.assertEqual(app.c.itemcget(app.rec_txt, "text"), "\u25cf Record")
        self.assertEqual(app.rec_source_box.get(), "mouse")
        app._close_settings()

if __name__ == "__main__":
    unittest.main()


class ScreenNoiseTest(unittest.TestCase):
    """A recording from the screen with tracking noise must not become a pattern that sprays everywhere."""

    def take(self, zigzag):
        smp = []
        for k in range(140):
            dx = (zigzag if k % 2 else -zigzag) * 1.0
            smp.append((k * 10.0, dx, 1.0))
        return smp, 1400.0, 1.0

    def test_clean_take_is_not_noisy(self):
        _vals, info = ui.pattern_from_takes([self.take(0.0)], 10.0, ui.REC_SMOOTH_SCREEN,
                                            ui.REC_SMOOTH_SIDE_SCREEN)
        self.assertFalse(info["noisy"])

    def test_back_and_forth_take_is_noisy_and_sideways_is_smoothed(self):
        # a take whose sideways speed swings hard every ~100 ms
        smp = [(k * 10.0, (8.0 if (k // 10) % 2 else -8.0), 1.0) for k in range(140)]
        vals, info = ui.pattern_from_takes([(smp, 1400.0, 1.0)], 10.0, ui.REC_SMOOTH_SCREEN,
                                           ui.REC_SMOOTH_SIDE_SCREEN)
        self.assertTrue(info["noisy"])
        raw, _ = ui.pattern_from_takes([(smp, 1400.0, 1.0)], 10.0, ui.REC_SMOOTH_SCREEN)
        self.assertLess(max(abs(v) for _t, v in vals["drift"]),
                        max(abs(v) for _t, v in raw["drift"]))
