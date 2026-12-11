"""Switching guns by the weapon on screen: what a gun looks like is learned
when you pick it by hand, then seeing it picks the gun."""

import random
import unittest

import winstub  # noqa: F401  (must come before ui)
import macro as m
import screen
import ui
from fakes import patch

VK_F2 = 0x71


def icon(seed, w=60, h=30, light=0):
    """Green bytes of a made-up weapon icon, w x h."""
    rnd = random.Random(seed)
    return bytes(min(255, rnd.randrange(40, 200) + light) for _ in range(w * h))


def sig(seed, light=0, noise=0, w=60, h=30):
    g = bytearray(icon(seed, w, h, light))
    rnd = random.Random(seed + 99)
    for i in range(0, len(g), 7):
        g[i] = max(0, min(255, g[i] + rnd.randint(-noise, noise)))
    return screen.signature(bytes(g), w, w, h)


class SignatureTest(unittest.TestCase):
    def test_same_icon_matches_in_any_light(self):
        a, b = sig(1), sig(1, light=30, noise=10)
        self.assertGreater(screen.similarity(a, b), 0.9)
        self.assertLess(abs(screen.similarity(a, sig(2))), 0.3)

    def test_best_match_needs_a_clear_winner(self):
        icons = {"A": sig(1), "B": sig(2)}
        self.assertEqual(screen.best_match(sig(1, noise=8), icons)[0], "A")
        self.assertIsNone(screen.best_match(sig(3), icons)[0])
        self.assertIsNone(screen.best_match(sig(1), {"A": sig(1), "A2": sig(1)})[0])
        self.assertEqual(screen.best_match(sig(1), {}), (None, 0.0))

    def test_saved_as_text_and_back(self):
        a = sig(5)
        self.assertGreater(screen.similarity(a, screen.unpack(screen.pack(a))), 0.99)
        self.assertEqual(screen.unpack("zz"), [])

    def test_hud_box_in_pixels(self):
        rects, w, h = screen.hud_layout_for(screen.HUD_BOX)(1920, 1080)
        x, y = rects[0]
        self.assertTrue(x + w <= 1920 and y + h <= 1080)
        self.assertGreater(x, 1400)
        self.assertGreater(y, 900)


class FakeHud:
    instances = []

    def __init__(self, box):
        self.box = box
        self.latest = (0.0, None)
        self.running = False
        FakeHud.instances.append(self)

    def start(self):
        self.running = True

    def stop(self):
        self.running = False


class AutoGunTest(unittest.TestCase):
    def setUp(self):
        FakeHud.instances = []
        self._saved = (ui.MacroWorker.hud_factory, m.beep)
        ui.MacroWorker.hud_factory = FakeHud
        m.beep = lambda *tones: None

    def tearDown(self):
        ui.MacroWorker.hud_factory, m.beep = self._saved

    def start(self, seconds):
        s = ui.Settings()
        s.add_gun("R4-C")
        s.add_gun("SMG")
        s.use_gun(ui.FIRST_GUN)
        s.set_auto_gun(True)
        worker, clock, inp = patch(self, s, seconds)
        self.showing = None
        self.clock, self.inp = clock, inp
        return s, worker, clock, inp

    def show(self, at, seed):
        def go():
            self.showing = sig(seed)
            FakeHud.instances[-1].latest = (self.clock.now, self.showing)
        self.clock.at(at, go)
        # A new read every 0.25 s, like the real one.
        for k in range(1, 12):
            self.clock.at(at + k * 0.25, lambda: setattr(FakeHud.instances[-1], "latest",
                                                         (self.clock.now, self.showing)))

    def press(self, at, vk, keys=()):
        self.clock.at(at, lambda: self.inp.held.update({vk, *keys}))
        self.clock.at(at + 0.03, lambda: self.inp.held.difference_update({vk, *keys}))

    def test_learns_then_switches_by_itself(self):
        s, worker, clock, inp = self.start(seconds=9.0)
        self.show(0.1, 1)                  # holding the first gun
        self.press(0.2, VK_F2)             # F2 to R4-C...
        self.press(0.3, VK_F2, {ui.VK_SHIFT})  # ...and back to Gun 1: learned after 0.6 s
        self.show(1.5, 2)                  # the game shows the R4-C now
        self.press(1.6, VK_F2)             # pick R4-C by hand: learned
        seen = []
        clock.at(2.8, lambda: seen.append(s.current_gun()))
        self.show(3.0, 1)                  # back to the first weapon in the game
        clock.at(4.0, lambda: seen.append((s.current_gun(), s.notice[1])))
        self.show(5.0, 2)
        clock.at(6.0, lambda: seen.append(s.current_gun()))
        self.show(6.5, 7)                  # something never learned: stays
        clock.at(8.0, lambda: seen.append(s.current_gun()))
        worker._loop()
        self.assertEqual(sorted(s.gun_icons[s.active]), ["Gun 1", "R4-C"])
        self.assertEqual(seen[0], "R4-C")
        self.assertEqual(seen[1], ("Gun 1", "Gun: Gun 1 (seen)"))
        self.assertEqual(seen[2], "R4-C")
        self.assertEqual(seen[3], "R4-C")

    def test_no_switch_while_pulling_and_off_when_not_armed(self):
        s, worker, clock, inp = self.start(seconds=3.0)
        s.gun_icons[s.active] = {"R4-C": screen.pack(sig(2))}
        clock.at(0.1, inp.hold_buttons)
        self.show(0.2, 2)
        clock.at(1.5, lambda: inp.release_buttons())
        seen = []
        clock.at(1.4, lambda: seen.append(s.current_gun()))
        clock.at(2.2, lambda: seen.append(s.current_gun()))
        clock.at(2.5, lambda: setattr(inp, "caps", False))
        worker._loop()
        self.assertEqual(seen, [ui.FIRST_GUN, "R4-C"])
        self.assertFalse(FakeHud.instances[-1].running)

    def test_one_look_one_gun_and_forgetting(self):
        s = ui.Settings()
        s.add_gun("R4-C")
        s.set_gun_icon("Gun 1", sig(1))
        s.set_gun_icon("R4-C", sig(1, noise=5))  # the same weapon: Gun 1 loses it
        self.assertEqual(list(s.gun_icons[s.active]), ["R4-C"])
        s.rename_gun("R4-C", "R4")
        self.assertIn("R4", s.icons())
        s.set_gun_icon("R4", None)
        self.assertEqual(s.icons(), {})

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
        s.set_auto_gun(True)
        s.set_gun_icon(ui.FIRST_GUN, sig(3))
        s.save()
        t = ui.Settings()
        t.load()
        self.assertTrue(t.auto_gun)
        self.assertGreater(screen.similarity(t.icons()[ui.FIRST_GUN], sig(3)), 0.99)
        with open(ui.SETTINGS_PATH, "w") as f:
            json.dump({"hud_box": [0.9, 0.1, 0.5, 2], "gun_icons": {"Nope": {}},
                       "profiles": {"A": {}}}, f)
        t.load()
        self.assertEqual((t.hud_box, t.gun_icons), (screen.HUD_BOX, {}))


if __name__ == "__main__":
    unittest.main()
