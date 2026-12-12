"""Recording the recoil from the screen: following the picture, calibrating
by moving the mouse a known amount, and the macro's steps (hold still,
measure, spray)."""

import math
import random
import os
import unittest
from array import array

import winstub  # noqa: F401  (must come before ui)
import macro as m
import screen
import ui
from fakes import patch
from test_record import BOTH, FakeRaw


def _texture(rnd, n):
    """Smooth random values with detail at several sizes (0..1)."""
    out = [0.0] * n
    for size, amp in ((40, 0.5), (9, 0.3), (3, 0.2)):
        knots = [rnd.random() for _ in range(n // size + 2)]
        for i in range(n):
            k, f = divmod(i / size, 1.0)
            k = int(k)
            out[i] += amp * (knots[k] * (1 - f) + knots[k + 1] * f)
    return out


class FakeView:
    """Patches looking at a made-up wall. Each patch's picture is
    40 + 80 A(x) + 60 B(y) + 70 C(x) D(y): not the same along every row (a
    real picture isn't), but its row and column sums are quick to work out
    for any slide, fractions of a pixel included."""

    SIZE = 3000

    def __init__(self, seed=1, patches=len(screen.PATCHES)):
        rnd = random.Random(seed)
        self.tex = []
        for _ in range(patches):
            a, b, c, d = (_texture(rnd, self.SIZE) for _ in range(4))
            pre = []
            for v in (a, c):
                acc = [0.0]
                for x in v:
                    acc.append(acc[-1] + x)
                pre.append(acc)
            self.tex.append((a, b, c, d, pre[0], pre[1]))

    @staticmethod
    def _at(v, x):
        i, f = divmod(x, 1.0)
        i = int(i)
        return v[i] * (1 - f) + v[i + 1] * f

    @staticmethod
    def _window(pre, x, w):
        """Sum of v(x + i), i = 0 .. w-1, v between whole pixels in a line."""
        i, f = divmod(x, 1.0)
        i = int(i)
        return (1 - f) * (pre[i + w] - pre[i]) + f * (pre[i + 1 + w] - pre[i + 1])

    def frame(self, t, shifts, gain=1.0):
        """(t, rows, cols) with each patch's picture slid by (dx, dy) px
        (right, down)."""
        W, H = screen.PATCH_W, screen.PATCH_H
        rows, cols = [], []
        for (a, b, c, d, pa, pc), (dx, dy) in zip(self.tex, shifts):
            x0, y0 = 1500 - dx, 1500 - dy
            sa, sc = self._window(pa, x0, W), self._window(pc, x0, W)
            bs = [self._at(b, y0 + r) for r in range(H)]
            ds = [self._at(d, y0 + r) for r in range(H)]
            sb, sd = sum(bs), sum(ds)
            rows.append(array("H", [int(round(gain * (40 * W + 80 * sa + 60 * W * bv + 70 * dv * sc)))
                                    for bv, dv in zip(bs, ds)]))
            cols.append(array("H", [int(round(gain * (40 * H + 80 * H * self._at(a, x0 + i)
                                                      + 60 * sb + 70 * self._at(c, x0 + i) * sd)))
                                    for i in range(W)]))
        return t, rows, cols


# How the picture in each patch slides for a camera move of (x, y) counts:
# a bit different per patch (the picture is flat, the view is round), and
# a sideways move slides off-centre patches up or down a little too.
K = 3.0  # counts per pixel in the middle


def slides(cx, cy, k=K):
    out = []
    for px, py in screen.PATCHES:
        u, v = (px - 0.5) * 2.4, (py - 0.5) * 1.4
        yaw, pitch = cx / k, cy / k
        out.append((-((1 + u * u) * yaw + u * v * pitch), -(u * v * yaw + (1 + v * v) * pitch)))
    return out


class Camera:
    """Where the camera points (counts): moves at times, seen `lag` late."""

    def __init__(self, lag=0.03, fps=120.0, seed=1):
        self.moves = []  # (time, dx, dy)
        self.lag, self.fps = lag, fps
        self.view = FakeView(seed)

    def at(self, t):
        x = y = 0.0
        for tm, dx, dy in self.moves:
            if tm <= t:
                x += dx
                y += dy
        return x, y

    def frames(self, t0, t1, still=False, black=False):
        out = []
        n = int(math.ceil(t0 * self.fps))
        while n / self.fps < t1:
            t = n / self.fps
            c = (0.0, 0.0) if still else self.at(t - self.lag)
            f = self.view.frame(t, slides(*c))
            if black:
                f = (t, [array("H", [0] * len(r)) for r in f[1]],
                     [array("H", [0] * len(c_)) for c_ in f[2]])
            out.append(f)
            n += 1
        return out


def recoil(t0, ms, up=1.0, side=lambda t: 0.0):
    """Camera moves (time, dx, dy) every ms of a spray kicking up `up`
    counts per ms (stronger at first) and sideways side(t) counts per ms."""
    out = []
    for i in range(int(ms)):
        kick = up * (1.6 if i < 300 else 1.0)
        out.append((t0 + (i + 0.5) / 1000.0, side(i), -kick))
    return out


def comp_total(samples):
    return sum(s[1] for s in samples), sum(s[2] for s in samples)


class ProfileTest(unittest.TestCase):
    def test_finds_a_slide_to_a_fraction_of_a_pixel(self):
        v = FakeView(3, patches=1)
        _t, r0, c0 = v.frame(0, [(0.0, 0.0)])
        for dx, dy in ((0.0, 3.4), (-7.25, 11.8), (2.5, -0.6)):
            _t, r1, c1 = v.frame(0, [(dx, dy)])
            sy, scy = screen.best_shift(screen.prep(r0[0]), screen.prep(r1[0]), -15, 15)
            sx, scx = screen.best_shift(screen.prep(c0[0]), screen.prep(c1[0]), -15, 15)
            self.assertAlmostEqual(sy, dy, delta=0.15)
            self.assertAlmostEqual(sx, dx, delta=0.15)
            self.assertGreater(min(scx, scy), 0.9)

    def test_a_flash_doesnt_move_the_picture(self):
        v = FakeView(4, patches=1)
        _t, r0, _c = v.frame(0, [(0.0, 0.0)])
        _t, r1, _c = v.frame(0, [(0.0, 0.0)], gain=1.5)
        s, sc = screen.best_shift(screen.prep(r0[0]), screen.prep(r1[0]), -10, 10)
        self.assertAlmostEqual(s, 0.0, delta=0.05)
        self.assertGreater(sc, 0.99)

    def test_profiles_are_row_and_column_sums(self):
        W, H = screen.PATCH_W, screen.PATCH_H
        pitch = 2 * W + 5
        green = bytes((x * 7 + y * 3) % 256 for y in range(H) for x in range(pitch))
        rows, cols = screen.profiles(green, pitch, 2)
        self.assertEqual(rows[1][2], sum(green[2 * pitch + W:2 * pitch + 2 * W]))
        self.assertEqual(cols[1][5], sum(green[y * pitch + W + 5] for y in range(H)))
        self.assertEqual(cols[0][0], sum(green[y * pitch] for y in range(H)))
        self.assertEqual((len(rows[0]), len(cols[0]), len(rows)), (H, W, 2))

    def test_nothing_to_compare(self):
        self.assertEqual(screen.best_shift([1.0] * 10, [1.0] * 9, -2, 2), (None, 0.0))
        self.assertEqual(screen.best_shift([0.0] * 50, [0.0] * 50, 60, 70), (None, 0.0))


class TrackTest(unittest.TestCase):
    def test_follows_the_picture_far_and_fast(self):
        cam = Camera(lag=0.0)
        # 400 px down and 90 right in 2 s, then back up a bit.
        for i in range(2000):
            cam.moves.append(((i + 0.5) / 1000.0, -0.135 * K, -0.6 * K if i < 1500 else 0.6 * K))
        frames = cam.frames(0.0, 2.0)
        pos, breaks = screen.track(frames)
        self.assertFalse(any(any(b) for b in breaks))
        worst = 0.0
        for f, q in zip(frames, pos):
            true = slides(*cam.at(f[0]))
            for p, (x, y) in enumerate(true):
                worst = max(worst, abs(q[p][0] - x), abs(q[p][1] - y))
        self.assertLess(worst, 1.5)

    def test_a_patch_that_loses_the_picture_starts_again(self):
        cam = Camera(lag=0.0)
        frames = cam.frames(0.0, 0.3)
        rnd = random.Random(5)
        junk = array("H", [rnd.randrange(60000) for _ in range(screen.PATCH_H)])
        for i in range(10, 20):  # patch 0 covered by something else for 10 frames
            frames[i][1][0] = junk
        pos, breaks = screen.track(frames)
        self.assertTrue(any(q[0] is None for q in pos[10:20]))
        self.assertTrue(any(b[0] for b in breaks[15:]))
        self.assertEqual(pos[-1][0], (0.0, 0.0))
        self.assertTrue(all(q[1] is not None for q in pos))


class CalibrateTest(unittest.TestCase):
    def calibrated(self, lag=0.03, fps=120.0, user=(), k=K, still=False, black=False):
        cam = Camera(lag=lag, fps=fps)
        moves, length = screen.calibration_moves()
        t0 = 10.0
        sent = [(t0 + t, dx, dy) for t, dx, dy in moves]
        cam.moves = sent + list(user)
        if k != K:
            cam.view_k = k
        frames = cam.frames(t0 - 0.2, t0 + length + 0.05, still=still, black=black)
        return screen.calibrate(frames, t0, sent, user)

    def test_counts_per_pixel_and_lag(self):
        cal, why = self.calibrated()
        self.assertEqual(why, "")
        self.assertEqual(len(cal.used), len(screen.PATCHES))
        self.assertAlmostEqual(cal.lag, 0.03, delta=0.004)
        # Back to counts: each patch's slide for a move of (20, -50) counts.
        for p in cal.used:
            got = screen._apply(cal.to_counts[p], slides(20, -50)[p])
            self.assertAlmostEqual(got[0], 20, delta=0.6)
            self.assertAlmostEqual(got[1], -50, delta=0.6)

    def test_your_own_hand_counts_too(self):
        user = [(10.05 + i * 0.01, 1, 0) for i in range(30)]  # drifted 30 counts right meanwhile
        cal, why = self.calibrated(user=user)
        self.assertEqual(why, "")
        got = screen._apply(cal.to_counts[0], slides(40, 0)[0])
        self.assertAlmostEqual(got[0], 40, delta=1.0)

    def test_60_fps(self):
        cal, why = self.calibrated(lag=0.05, fps=60.0)
        self.assertEqual(why, "")
        self.assertAlmostEqual(cal.lag, 0.05, delta=0.008)

    def test_black_or_still_screen(self):
        self.assertEqual(self.calibrated(black=True), (None, screen.WHY_BLACK))
        self.assertEqual(self.calibrated(still=True), (None, screen.WHY_STILL))
        self.assertEqual(screen.calibrate([], 0.0, []), (None, screen.WHY_NO_FRAMES))


class RecoilSamplesTest(unittest.TestCase):
    def test_the_moves_that_hold_the_aim_still(self):
        cam = Camera(lag=0.03)
        moves, length = screen.calibration_moves()
        sent = [(10.0 + t, dx, dy) for t, dx, dy in moves]
        cam.moves = list(sent)
        cal, _ = screen.calibrate(cam.frames(9.8, 10.0 + length + 0.05), 10.0, sent)
        press, ms = 13.0, 1500
        cam.moves += recoil(press, ms, side=lambda t: 0.3 if t < 700 else -0.2)
        # Your hand moved 25 counts left during the spray: not recoil.
        hand = [(press + 0.4 + i * 0.01, -1, 0) for i in range(25)]
        cam.moves += hand
        frames = cam.frames(press + cal.lag - 0.2, press + ms / 1000 + cal.lag + 0.08)
        smp = screen.recoil_samples(frames, cal, press, press + ms / 1000, hand)
        self.assertTrue(all(0 < s[0] <= ms for s in smp))
        x, y = comp_total(smp)
        true_x, true_y = -(0.3 * 700 - 0.2 * 800), 1.6 * 300 + 1200
        self.assertAlmostEqual(y, true_y, delta=true_y * 0.01)
        self.assertAlmostEqual(x, true_x, delta=4)
        # On time: half way down by the time the camera went half way up.
        half = next(s[0] for i, s in enumerate(smp) if sum(v[2] for v in smp[:i + 1]) >= true_y / 2)
        true_half = next(i for i in range(ms) if 1.6 * min(i, 300) + max(0, i - 300) >= true_y / 2)
        self.assertAlmostEqual(half, true_half, delta=12)

    def test_made_into_a_pattern(self):
        cam = Camera(lag=0.03)
        moves, length = screen.calibration_moves()
        sent = [(10.0 + t, dx, dy) for t, dx, dy in moves]
        cam.moves = list(sent)
        cal, _ = screen.calibrate(cam.frames(9.8, 10.0 + length + 0.05), 10.0, sent)
        press, ms = 13.0, 1200
        cam.moves += recoil(press, ms, up=0.5)
        frames = cam.frames(press + cal.lag - 0.2, press + ms / 1000 + cal.lag + 0.08)
        smp = screen.recoil_samples(frames, cal, press, press + ms / 1000)
        vals, info = ui.pattern_from_takes([(smp, ms, 1.0)], 20.0, ui.REC_SMOOTH_SCREEN)
        path = ui.pull_path(0.0, vals["pull_y"], vals["step_ms"], ms / 1000, 1.0, 1.0,
                            curve=vals["curve"], drift=vals["drift"])
        for t in range(0, ms, 50):
            want = 0.5 * (1.6 * min(t, 300) + max(0, t - 300))
            self.assertAlmostEqual(path[t][1], want, delta=12, msg=t)
        self.assertAlmostEqual(path[-1][1], 0.5 * (480 + 900), delta=8)


class FakeCapture:
    """Stands in for screen.Capture: frames of the test's camera, made when
    asked for, up to the clock's time."""
    instances = []
    fail = False

    def __init__(self, cam, clock):
        self.cam, self.clock = cam, clock
        self.running = False
        self.error = ""
        FakeCapture.instances.append(self)

    def start(self):
        if FakeCapture.fail:
            self.error = "Desktop Duplication refused (0x887a0004)"
            return False
        self.running = True
        return True

    def stop(self):
        self.running = False

    def since(self, t0, t1=float("inf")):
        return self.cam.frames(t0, min(t1, self.clock.now))


class ScreenLoopTest(unittest.TestCase):
    """The macro's steps with a fake clock, mouse, screen and game camera:
    the camera turns with every move the macro sends and with the recoil."""

    def setUp(self):
        FakeRaw.instances, FakeRaw.fail = [], False
        FakeCapture.instances, FakeCapture.fail = [], False
        self._saved = (ui.MacroWorker.raw_factory, ui.MacroWorker.screen_factory, m.beep)
        ui.MacroWorker.raw_factory = FakeRaw
        self._log = ui.RECORD_LOG
        ui.RECORD_LOG = os.devnull
        self.beeps = []
        m.beep = lambda *tones: self.beeps.append(tones)

    def tearDown(self):
        ui.MacroWorker.raw_factory, ui.MacroWorker.screen_factory, m.beep = self._saved
        ui.RECORD_LOG = self._log

    def start(self, seconds):
        s = ui.Settings()
        s.set(pull_y=1.0, step_ms=50.0)
        s.set_rec_source("screen")
        worker, clock, inp = patch(self, s, seconds)
        cam = Camera(lag=0.03)
        self.cam, self.inp, self.clock = cam, inp, clock
        worker.screen_factory = lambda: FakeCapture(cam, clock)
        # Every move the macro sends turns the camera.
        sent = inp.move_rel

        def move(dx, dy):
            sent(dx, dy)
            cam.moves.append((clock.now, dx, dy))
        m.move_rel = move
        return s, worker, clock, inp

    def spray(self, at, ms, up=0.6):
        def go():
            self.inp.held.update(BOTH)
            self.cam.moves.extend(recoil(self.clock.now, ms, up=up))
        self.clock.at(at, go)
        self.clock.at(at + ms / 1000.0, lambda: self.inp.held.difference_update({m.VK_LBUTTON}))

    def test_hold_still_measure_then_spray(self):
        s, worker, clock, inp = self.start(seconds=5.0)
        seen = []
        clock.at(0.1, lambda: setattr(worker, "record_request", True))
        clock.at(0.2, lambda: inp.held.add(m.VK_RBUTTON))     # aim down sights, hold still
        clock.at(0.5, lambda: seen.append(worker.record))
        clock.at(1.0, lambda: seen.append(worker.record))
        clock.at(2.9, lambda: seen.append((worker.record, worker.record_note[1])))
        self.spray(3.0, 1200)
        clock.at(4.5, lambda: inp.held.clear())
        clock.at(4.6, lambda: setattr(worker, "record_request", True))  # finish
        worker._loop()
        self.assertEqual(seen[0], "aim")
        self.assertEqual(seen[1], "calibrating")
        self.assertEqual(seen[2][0], "armed")
        self.assertTrue(seen[2][1].startswith("Spray now"), seen[2][1])
        self.assertEqual(inp.total(), (0, 0))      # calibrating put the aim back
        self.assertIsNone(worker.record)
        self.assertFalse(FakeCapture.instances[-1].running)
        self.assertEqual(self.beeps[:2], [ui.BEEP_START, ui.BEEP_READY])
        self.assertIn(ui.BEEP_SAVED, self.beeps)
        # The pull redoes the recoil: 1.6x for 300 ms, then 1x, 0.6 counts per ms.
        path = ui.pull_path(0.0, s.pull_y, s.step_ms, 1.2, 1.0, 1.0, curve=s.curve, drift=s.drift)
        self.assertAlmostEqual(path[-1][1], 0.6 * (480 + 900), delta=10)
        self.assertAlmostEqual(path[300][1], 0.6 * 480, delta=15)
        self.assertEqual(s.limit_ms, 1200.0)
        self.assertTrue(s.notice[1].startswith("Recorded 1 spray"), s.notice[1])
        self.assertIn("from the screen", s.notice[1])
        self.assertIn(f"Saved to {s.active} / {s.current_gun()}: Vertical ", s.notice[1])
        self.assertIn("Interval ", s.notice[1])

    def test_correcting_fixes_the_pattern_while_it_pulls(self):
        s, worker, clock, inp = self.start(seconds=5.0)
        s.set_rec_source("correct")
        s.set(pull_y=4.0, step_ms=10.0)  # pulls 0.4 counts per ms: too little
        clock.at(0.1, lambda: setattr(worker, "record_request", True))
        clock.at(0.2, lambda: inp.held.add(m.VK_RBUTTON))
        self.spray(3.0, 1200)
        seen = []
        clock.at(4.4, lambda: seen.append((list(inp.moves), worker.record_note[1])))
        clock.at(4.5, lambda: inp.held.clear())
        clock.at(4.6, lambda: setattr(worker, "record_request", True))  # finish
        worker._loop()
        moves, note = seen[0]
        pulled = sum(dy for dx, dy in moves)  # calibration's moves add up to 0
        self.assertAlmostEqual(pulled, 0.4 * 1200, delta=15)  # the old pattern pulled
        self.assertTrue(note.startswith("Pass 1: aim moved up to"), note)
        left = worker.rec_left[0]
        # Recoil 1.6 x 300 + 900 = 1380 x 0.6 = 828 counts, pulled 480: ~350
        # counts left, 3 counts per pixel in the middle.
        self.assertGreater(left, 80)
        path = ui.pull_path(0.0, s.pull_y, s.step_ms, 1.2, 1.0, 1.0, curve=s.curve, drift=s.drift)
        self.assertAlmostEqual(path[-1][1], 0.6 * (480 + 900), delta=12)
        self.assertIn("corrected from the screen", s.notice[1])

    def test_correcting_needs_the_macro_armed(self):
        s, worker, clock, inp = self.start(seconds=0.2)
        s.set_rec_source("correct")
        inp.caps = False
        worker.caps = False
        worker.record_request = True
        worker._loop()
        self.assertIsNone(worker.record)
        self.assertIn("Arm the macro", worker.record_note[1])

    def test_firing_before_the_beeps_is_not_recorded(self):
        s, worker, clock, inp = self.start(seconds=1.0)
        worker.record_request = True
        clock.at(0.1, lambda: inp.held.update(BOTH))
        worker._loop()
        self.assertEqual(worker.record, "aim")
        self.assertTrue(worker.record_note[1].startswith("Not yet"), worker.record_note[1])
        self.assertEqual(inp.moves, [])

    def test_letting_go_while_measuring_puts_the_aim_back(self):
        s, worker, clock, inp = self.start(seconds=1.5)
        worker.record_request = True
        clock.at(0.05, lambda: inp.held.add(m.VK_RBUTTON))
        clock.at(0.95, lambda: inp.held.clear())  # half way through measuring
        worker._loop()
        self.assertTrue(inp.moves)
        self.assertEqual(inp.total(), (0, 0))
        self.assertEqual(worker.record, "aim")
        self.assertIn(ui.BEEP_FAIL, self.beeps)

    def test_moving_the_mouse_waits(self):
        s, worker, clock, inp = self.start(seconds=1.5)
        worker.record_request = True
        clock.at(0.05, lambda: inp.held.add(m.VK_RBUTTON))

        def wiggle():
            raw = FakeRaw.instances[-1]
            for i in range(100):
                raw.moves.append((clock.now + i * 0.01, 1, 0))
        clock.at(0.1, wiggle)  # moving for a second
        worker._loop()
        self.assertEqual(worker.record, "aim")
        self.assertEqual(inp.moves, [])

    def test_black_screen_says_borderless(self):
        s, worker, clock, inp = self.start(seconds=2.5)
        cap_frames = Camera.frames
        self.addCleanup(setattr, Camera, "frames", cap_frames)
        Camera.frames = lambda self, t0, t1, **kw: cap_frames(self, t0, t1, black=True)
        worker.record_request = True
        clock.at(0.05, lambda: inp.held.add(m.VK_RBUTTON))
        worker._loop()
        self.assertIn("Borderless", worker.record_note[1])
        self.assertIn("Borderless", s.notice[1])
        self.assertEqual(worker.record, "aim")
        self.assertEqual(inp.total(), (0, 0))

    def test_no_screen_capture(self):
        FakeCapture.fail = True
        s, worker, clock, inp = self.start(seconds=0.2)
        worker.record_request = True
        worker._loop()
        self.assertIsNone(worker.record)
        self.assertTrue(worker.record_note[1].startswith("Can't see the screen"))
        self.assertFalse(FakeRaw.instances[-1].running)


class SourceSettingTest(unittest.TestCase):
    def test_saved_and_loaded(self):
        import json
        import os
        import shutil
        import tempfile
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        old = ui.SETTINGS_PATH
        ui.SETTINGS_PATH = os.path.join(d, "settings.json")
        self.addCleanup(setattr, ui, "SETTINGS_PATH", old)
        s = ui.Settings()
        self.assertEqual(s.rec_source, "mouse")
        s.set_rec_source("screen")
        s.set_rec_source("nonsense")
        s.save()
        t = ui.Settings()
        t.load()
        self.assertEqual(t.rec_source, "screen")
        with open(ui.SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump({"rec_source": 5, "profiles": {"A": {}}}, f)
        t.load()
        self.assertEqual(t.rec_source, "mouse")


if __name__ == "__main__":
    unittest.main()
