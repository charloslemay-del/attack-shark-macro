# Attack Shark Macro

**Just double-click Attack Shark Macro.exe — no Python needed.**

A small Windows tool that pulls the mouse down (and optionally sideways) at a steady rate while you hold both mouse buttons. It has a window with sliders and per-game profiles, and the F-key hotkeys work while you play.

## ⚠️ Read this first: ban risk

This is a recoil-compensation ("anti-recoil") macro. Most online shooters forbid it in their terms of service, and anti-cheat systems (Vanguard, Easy Anti-Cheat, BattlEye, Ricochet and others) can detect injected input from `SendInput`. Using it in an online or ranked game can get your account **permanently banned**, and the jitter option does not make it safe. Only use it in single-player games, offline modes, or games that clearly allow macros. You use it at your own risk.

## How to run

Double-click `Attack Shark Macro.exe` (or the Desktop shortcut). `run_ui.bat` does the same. If the exe is missing, it falls back to Python 3 with `ui.py`.

## Admin rights

The exe asks for Administrator rights (a UAC prompt). Windows blocks a normal program from sending input to a game that runs as admin, so without elevation the macro may do nothing. The window shows `Admin: yes` or `Admin: NO`. If you see `SendInput blocked`, close it and run it again as admin.

## Hotkeys

These are the defaults. To change any of them (the arm key too), click **⚙ Settings** in the window, click a key and press the new one. Mouse buttons 3, 4 and 5 work. If the arm key is Caps Lock, Num Lock or Scroll Lock, the macro is armed while its light is on; any other key toggles armed/standby with each press.

| Key | What it does |
|---|---|
| **Caps Lock** (on) | Arms the macro. Off means standby. |
| **Right Click + Left Click** (held) | Pulls the mouse while Caps Lock is on |
| **F4 / Shift+F4** | Next / previous profile (window only) |
| **F5** | Reset all settings to defaults |
| **F6** | Toggle small random horizontal jitter on/off |
| **F7 / F8** | Vertical pull weaker / stronger (0.25 steps, 0 to 10) |
| **F9 / F10** | Horizontal pull left / right (0.25 steps, -10 to 10) |
| **F11 / F12** | Pull slower / faster (step interval +/- 10 ms, 10 to 1000 ms) |
| **F3 / Shift+F3** | Next / previous scope (1x, 2x, 3x, 4x, 6x), each with its own pull multiplier |

Defaults: horizontal 0, vertical 0.5, step = 100 ms (about 5 px per second down), jitter off. Each move is capped at 3 px for safety.

## Window (`run_ui.bat`)

- **Profiles**: one set of values per game. Click to switch, `+` to add, right-click to rename/delete, F4 / Shift+F4 or Ctrl+1-5 to switch. Everything is saved to `settings.json` automatically.
- **Preview**: the box under the sliders draws where the cursor goes during one second of pulling with the current values (dots every 100 ms, distance in the corner). It uses the same math as the macro, so it updates live and is exact (jitter left out).
- **Spray** card (saved per profile, all shown in the preview):
  - *Start delay*: no pull for the first few ms after you fire, since most guns don't kick until the second shot.
  - *Stop after*: stop pulling after this long (off = never), about when the magazine runs out, so holding the buttons doesn't drag your aim into the floor.
  - *Change after* / *Then pull at*: the recoil curve. Most guns kick hardest at the start of a spray, then settle. *Change after* sets when the pull changes (off = flat) and *Then pull at* how strong it is from then on, as a percentage of the sliders (40% = weaker, 150% = stronger). Smoothed over 100 ms.
  - All of these start over each time you fire.
- **Aim** (Settings window, for every profile): a *sensitivity multiplier* (changed your in-game sens to half? set 2) and a pull multiplier per *scope*. Switch scopes with F3; the current one shows in the status card.
- **Auto switch**: right-click a profile, **Link to a game…**, and pick the game (start it first) or type its .exe name. When that game comes to the front, the profile switches by itself (green dot on the chip). F4 still works inside the game.
- **Tray**: minimizing hides the window to the system tray (next to the clock). Click the tray icon to bring it back; right-click it to switch the macro on/off or quit. Turn this off in **⚙ Settings**.
- **HUD** pill: when a hotkey changes something in game, the new value shows briefly at the top of the screen (windowed/borderless games only; it never takes focus).
- **On top** pill: keeps the window above other windows.
- Double-click a value to type an exact number; scroll on a slider for one fine step; **Ctrl+Z** undoes the last change (up to 40 steps).

To stop it, close the window.

## Files

- `ui.py`: the window and the pull loop
- `macro.py`: Windows helpers it uses (keys, mouse moves, limits, which program is in front)
- `tray.py`: the system tray icon
- `Attack Shark Macro.pyw`, `run_ui.bat`: start it without a console
- `AttackSharkMacroUI.spec`: build file. `py -m PyInstaller --clean AttackSharkMacroUI.spec` makes `dist\AttackSharkMacroUI.exe`, which is copied to `Attack Shark Macro.exe`.
- `IMPROVEMENTS.md`: log of fixes and measurements

## Tests

`py -m unittest discover -s tests` runs the tests (standard library only, no extra packages). They never read your keys or move the mouse, and they also run on Linux/macOS, where the Windows calls are stubbed out.
