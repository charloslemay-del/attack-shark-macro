"""The window's gun chips, Record button, and crouch / hip fire settings
(the real window, hidden; the macro thread isn't run)."""

import json
import os
import shutil
import tempfile
import types
import unittest

import winstub  # noqa: F401  (must come before ui)
import ui

try:
    import tkinter as tk
    _root = tk.Tk()
    _root.destroy()
    HAVE_TK = True
except Exception:  # no display
    HAVE_TK = False

VK_1, VK_C = 0x31, 0x43


@unittest.skipUnless(HAVE_TK, "needs a display")
class WindowTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self._old_path = ui.SETTINGS_PATH
        ui.SETTINGS_PATH = os.path.join(self.dir, "settings.json")
        with open(ui.SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump({"tray": False, "hud": False,
                       "profiles": {"Default": {"pull_y": 11.5, "step_ms": 50}}}, f)
        self._start = ui.MacroWorker.start
        ui.MacroWorker.start = lambda self: None  # never read keys or move the mouse
        self._popup = tk.Menu.tk_popup  # on Windows a posted menu waits for a click
        tk.Menu.tk_popup = lambda self, *a, **k: None
        self.root = tk.Tk()
        self.root.overrideredirect(True)
        self.root.geometry("+-6000+-6000")
        try:
            self.root.attributes("-alpha", 0.0)
        except tk.TclError:
            pass
        self.errors = []
        self.root.report_callback_exception = lambda *a: self.errors.append(a)
        self.app = ui.App(self.root)
        self.s = self.app.s
        self.cancel_timers()
        self.root.update()

    def cancel_timers(self):
        for pending in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(pending)

    def tearDown(self):
        ui.MacroWorker.start = self._start
        tk.Menu.tk_popup = self._popup
        self.app.closed = True
        if self.app.settings_win is not None:
            self.app._close_settings()
        self.cancel_timers()
        self.root.destroy()
        ui.SETTINGS_PATH = self._old_path
        shutil.rmtree(self.dir)
        self.assertEqual(self.errors, [])

    def tick(self):
        self.app._tick()
        self.root.update()

    def texts(self, tag):
        c = self.app.c
        return [c.itemcget(i, "text") for i in c.find_withtag(tag) if c.type(i) == "text"]

    def click(self, tag):
        c = self.app.c
        item = c.find_withtag(tag)[0]
        x1, y1, x2, y2 = c.bbox(item)
        x, y = (x1 + x2) // 2, (y1 + y2) // 2
        c.event_generate("<Motion>", x=x, y=y)
        c.event_generate("<Button-1>", x=x, y=y)
        c.event_generate("<ButtonRelease-1>", x=x, y=y)
        self.root.update()

    def test_gun_chips_follow_the_profile(self):
        s = self.s
        self.tick()
        self.assertEqual(self.texts("chipg0"), [ui.FIRST_GUN])
        s.rename_gun(ui.FIRST_GUN, "AK")
        s.add_gun("M4")
        s.set_gun_key("AK", VK_1)
        self.tick()
        self.assertEqual(self.texts("chipg0") + self.texts("chipg1"), ["AK  1", "M4"])
        hero = self.app.c.itemcget(self.app.hero_label, "text")
        self.assertIn("M4", hero)
        s.add("Other")
        s.add_gun("Pistol")
        self.tick()
        self.assertEqual(self.texts("chipg2"), ["Pistol"])
        s.use("Default")
        self.tick()
        self.assertEqual(self.app.c.find_withtag("chipg2"), ())

    def test_new_gun_and_click_to_switch(self):
        s = self.s
        self.app._ask = lambda *a, **k: "AK"
        self.app._add_gun()
        self.tick()
        self.assertEqual((s.gun_names(), s.current_gun()), ([ui.FIRST_GUN, "AK"], "AK"))
        s.set(pull_y=3.0)
        self.tick()
        self.click("chipg0")
        self.tick()
        self.assertEqual((s.current_gun(), s.pull_y), (ui.FIRST_GUN, 11.5))
        self.assertEqual(self.app.c.itemcget(self.app.values[0], "text"), "11.50")
        self.click("chipaddg")  # the + chip asks for a name
        self.assertEqual(s.gun_names(), [ui.FIRST_GUN, "AK"])  # "AK" is taken

    def test_gun_menu_weapon_key(self):
        s = self.s
        e = types.SimpleNamespace(x_root=0, y_root=0)
        menu = self.app._gun_menu(e, ui.FIRST_GUN)
        labels = [menu.entrycget(i, "label") for i in range(menu.index("end") + 1)
                  if menu.type(i) == "command"]
        self.assertIn("Set weapon key…", labels)
        menu.invoke(labels.index("Set weapon key…") + 1)  # + the separator
        self.assertEqual(s.capturing, f"gun:{ui.FIRST_GUN}")
        self.assertIn("Press your key", self.app.c.itemcget(self.app.hint_profiles, "text"))
        s.captured = VK_1  # what the macro thread reports
        self.tick()
        self.assertEqual(s.gun_keys["Default"], {ui.FIRST_GUN: VK_1})
        self.assertIsNone(s.capturing)
        self.assertNotIn("Press your key", self.app.c.itemcget(self.app.hint_profiles, "text"))
        menu = self.app._gun_menu(e, ui.FIRST_GUN)
        menu.invoke(menu.index("end"))  # No weapon key
        self.assertEqual(s.gun_keys["Default"], {})

    def test_escape_cancels_choosing_a_weapon_key(self):
        s = self.s
        self.app._choose_gun_key(ui.FIRST_GUN)
        s.captured = ui.VK_ESCAPE
        self.tick()
        self.assertEqual(s.gun_keys["Default"], {})

    def test_record_button_and_messages(self):
        w = self.app.worker
        self.tick()
        self.assertEqual(self.texts("rec"), ["● Record"])
        self.app._on_record()
        self.assertTrue(w.record_request)
        w.record = "armed"
        w.record_note = (1, "Spray 1 of 3, pulling against the recoil by hand")
        self.tick()
        self.assertEqual(self.texts("rec"), ["● Fire now"])
        self.assertEqual(self.app.c.itemcget(self.app.hero_title, "text"), "Record")
        self.assertIn("Spray 1 of 3", self.app.c.itemcget(self.app.pattern_hint, "text"))
        w.rec_takes = [([], 1000.0, 1.0)]  # one spray saved: the button finishes
        w.record_note = (2, "Spray 1 of 3 saved: spray again, or click Finish")
        self.tick()
        self.assertEqual(self.texts("rec"), ["✓ Finish"])
        self.assertIn("2 of 3", self.app.c.itemcget(self.app.hero_sub, "text"))
        self.assertIn("click Finish", self.app.c.itemcget(self.app.pattern_hint, "text"))
        w.rec_takes = []
        w.record = None
        w.record_note = (3, "Recorded 1 spray: within 2 px, stops at 1.2 s")
        self.tick()
        self.assertEqual(self.texts("rec"), ["● Record"])
        self.assertIn("Ctrl+Z", self.app.c.itemcget(self.app.pattern_hint, "text"))
        self.app.hint_until = 1.0  # time's up: the usual hint comes back
        self.tick()
        self.assertEqual(self.app.c.itemcget(self.app.pattern_hint, "text"), ui.PATTERN_HINT)

    def test_hero_shows_hip_fire_and_crouch(self):
        s, w = self.s, self.app.worker
        s.set_hip(on=True)
        s.set_crouch(mult=0.7)
        w.caps = True
        w.crouched = True
        self.tick()
        sub = self.app.c.itemcget(self.app.hero_sub, "text")
        self.assertIn("left click (hip fire on)", sub)
        self.assertIn("crouched", sub)
        w.pulling, w.ads = True, False
        self.tick()
        self.assertIn("Hip fire", self.app.c.itemcget(self.app.hero_sub, "text"))

    def test_settings_window_crouch_and_hip(self):
        s = self.s
        self.app._open_settings()
        self.root.update()
        self.assertEqual(self.app.crouch_button.cget("text"), "Ctrl")
        self.app.crouch_button.invoke()
        self.assertEqual(s.capturing, "crouch")
        self.assertEqual(self.app.crouch_button.cget("text"), "Press a key…")
        s.captured = VK_C
        self.tick()
        self.assertEqual(s.crouch_key, VK_C)
        self.assertEqual(self.app.crouch_button.cget("text"), "C")
        self.app.hip_var.set(True)
        self.app.crouch_toggle_var.set(True)
        for w in self.app.settings_win.winfo_children():
            for child in w.winfo_children():
                if isinstance(child, tk.Checkbutton) and "Hip" in child.cget("text"):
                    child.invoke()  # flips the box back off and tells Settings
                    child.invoke()
        self.assertTrue(s.hip)
        boxes = {label: (var, get, put) for (var, get, put), label in
                 zip(self.app.mult_boxes, ["sens"] + list(ui.SCOPES) + ["crouch", "hip"])}
        var, get, put = boxes["crouch"]
        var.set("0.65")
        self.app._apply_mult(var, get, put)
        self.assertEqual(s.crouch_mult, 0.65)
        var, get, put = boxes["hip"]
        var.set("junk")
        self.app._apply_mult(var, get, put)
        self.assertEqual((s.hip_mult, var.get()), (1.0, "1.00"))


if __name__ == "__main__":
    unittest.main()
