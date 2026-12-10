# Attack Shark Macro

**Just double-click Attack Shark Macro.exe — no Python needed.**

A small Windows tool that pulls the mouse down (and optionally sideways) at a steady rate while you hold both mouse buttons. It runs in a console window and prints its current settings.

## ⚠️ Read this first: ban risk

This is a recoil-compensation ("anti-recoil") macro. Most online shooters forbid it in their terms of service, and anti-cheat systems (Vanguard, Easy Anti-Cheat, BattlEye, Ricochet and others) can detect injected input from `SendInput`. Using it in an online or ranked game can get your account **permanently banned**, and the jitter option does not make it safe. Only use it in single-player games, offline modes, or games that clearly allow macros. You use it at your own risk.

## How to run

**Option A, with Python (recommended):**
1. Install Python 3 from https://www.python.org/downloads/ (tick "Add python.exe to PATH").
2. Double-click `run_macro.bat`.

The launcher looks for Python in this order: a `.venv` folder next to the script, the `py` launcher, then `python` on PATH. If none is found, it falls back to `dist\AttackSharkMacro.exe`. No paths are hard-coded, so the folder can live anywhere.

**Option B, no Python:** run `dist\AttackSharkMacro.exe` directly.

## Admin rights

The launcher and the exe ask for Administrator rights (a UAC prompt). Windows blocks a normal program from sending input to a game that runs as admin, so without elevation the macro may do nothing. The console shows `Admin: YES` or `Admin: NO` at start. If you see `[ERROR] SendInput blocked`, close it and run it again as admin.

## Hotkeys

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

Defaults: X = -0.25, Y = 0.5, step = 100 ms (about 5 px per second down), jitter off. Each move is capped at 3 px for safety.

## Window (`run_ui.bat`)

- **Profiles**: one set of values per game. Click to switch, `+` to add, right-click to rename/delete, F4 / Shift+F4 or Ctrl+1-5 to switch. Everything is saved to `settings.json` automatically.
- **HUD** pill: when a hotkey changes something in game, the new value shows briefly at the top of the screen (windowed/borderless games only; it never takes focus).
- **On top** pill: keeps the window above other windows.
- Double-click a value to type an exact number; scroll on a slider for one fine step; **Ctrl+Z** undoes the last change (up to 40 steps).

To stop it, close the window or press Ctrl+C.

## Files

- `macro.py`: the macro (Python, no extra packages needed)
- `run_macro.bat`: portable launcher
- `AttackSharkMacro.spec`: PyInstaller build file (`pyinstaller AttackSharkMacro.spec` rebuilds `dist\AttackSharkMacro.exe`)
- `Program.cs`, `app.manifest`: C# version with the same behavior and hotkeys as `macro.py`. Double-click `build_cs.bat` to build `AttackSharkMacro-cs.exe` (about 11 KB, no Python needed, asks for admin) with the C# compiler built into Windows.
- `old/Program.cs.broken`: the earlier unfinished C# file, kept for reference

## Tests

`py -m unittest discover -s tests` runs the tests (standard library only, no extra packages). They never read your keys or move the mouse, and they also run on Linux/macOS, where the Windows calls are stubbed out.
