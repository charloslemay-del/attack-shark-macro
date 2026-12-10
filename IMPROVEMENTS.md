# Improvements log

How to check: `py -m unittest discover -s tests` (on Windows) or
`python3 -m unittest discover -s tests` anywhere. Tests never touch the
real mouse or keyboard.

## Cycle 1: test suite for Settings
- **Found:** no tests at all.
- **Did:** added `tests/` (stdlib `unittest`, no new dependency) with 18 tests
  for clamping, profiles (add/rename/delete/switch), undo and save/load.
  `tests/winstub.py` stubs the Windows DLLs so the suite runs on Linux too.

## Cycle 2: unreadable settings.json wiped all profiles (bug)
- **Found:** a typo in settings.json (e.g. a hand edit) made the window load
  defaults silently, and the next auto-save overwrote every profile. A profile
  with a junk value half-loaded and could not be selected; F4 onto it caused
  "Macro error, restarting". A profile missing a key inherited the previous
  profile's value. Every worker error got the "run as administrator" hint,
  even ones that had nothing to do with admin.
- **Did:** load validates the whole file first. On any problem it keeps a copy
  as `settings.json.bad`, uses clean defaults and shows a message in the window.
  6 new tests (all failed before the fix). Checked the real settings.json from
  the PC still loads unchanged.

## Cycle 3: tests for the pull loop
- **Found:** the pull loop and hotkeys (the core of the app) had no tests.
- **Did:** `tests/fakes.py` drives `MacroWorker._loop` with a fake clock and
  fake keys/mouse. 20 tests: exact speed (incl. the user's 11.5 / 50 ms
  profile = 230 px/s), late OS wake-ups, 3 px cap, stall without a jerk, both
  buttons + Caps Lock + master switch required, instant stop on release, no
  leftover fraction between pulls, every hotkey, held key counts once, Alt+F4
  ignored, blocked SendInput reported then cleared, crash auto-restart, jitter.
  Mutation check: breaking release-reset, key edge-detection, the Alt check or
  the per-move cap each makes tests fail.
- **Measured:** above ~1000 px/s the 3 px per-move cap limits speed if Windows
  wakes the thread late (asked 2000 px/s: 1999 at 1 ms ticks, 1500 at 2 ms,
  999 at 3 ms). Everything at or under 1000 px/s is exact. Not changed: it is
  the safety cap, and real settings are far below it (230 px/s).

## Cycle 4: console version kept moving after you let go (bug)
- **Found:** `macro.py` slept a whole step, then moved without re-checking the
  buttons. With a 1000 ms step that is one more move up to a second after
  release. Same bug in `Program.cs`.
- **Did:** re-check both buttons after the wait; skip the move if either was
  released. 4 tests for `macro.main()` (speed, release, Caps Lock, hotkeys);
  the release test failed before (3 moves, expected 2). `Program.cs` still
  compiles (mono `mcs -langversion:5`); not run on Windows.

## Cycle 5: console version burned a CPU core on slow steps (performance)
- **Found:** `precise_sleep` waited on the timer for at most 100 ms, then
  busy-spun the rest of the step.
- **Did:** wait for the timer itself (timeout = step + 100 ms). Same in
  `Program.cs`. Added `tests/bench_sleep_cpu.py`.
- **Measured on the user's PC** (Windows, Python 3.14.7, 3 sleeps each, 2 runs):

  | Step | Old CPU | New CPU | Wall time (both) |
  |---|---|---|---|
  | 300 ms | 62-66% of a core | ~0% | 300.0 ms |
  | 1000 ms | 88% of a core | ~0% | 1000.0-1000.2 ms |

  (The odd 5.2 ms reading in the new runs is one 15.6 ms Windows clock tick
  over 3 sleeps, i.e. noise.) The full suite (48 tests) also passes on Windows.

## Cleanup: console and C# versions removed (owner's decision)
- Removed `Program.cs`, `app.manifest`, `build_cs.bat`, `run_macro.bat`,
  `AttackSharkMacro.spec`, the console `main()` and its timer code. `macro.py`
  now only holds the Windows helpers `ui.py` imports. The fixes from cycles 4
  and 5 went away with that code. 44 tests remain, all passing.

## Caps Lock popup removed (owner asked)
- The HUD showed "Armed"/"Standby" on every Caps Lock press, even while
  typing in chat. Removed; the window still shows the state and the HUD still
  shows hotkey changes. New test (fails on the old code).

## Features the owner asked for (2026-12-10)
- **Auto profile switch:** link a profile to a game exe (right-click chip).
  The macro checks the program in front twice a second and switches only when
  it changes, so F4 inside the game still sticks. 14 tests.
- **Custom hotkeys:** Settings window to rebind every action and the arm key
  (mouse buttons 3-5 allowed, duplicates swap). Non-lock arm keys toggle.
  A key held while being assigned does not fire. 20 tests.
- **Tray mode:** `tray.py`, a standard-library tray icon on its own thread;
  clicks become queue events read by the window's timer, so tkinter is only
  touched on its own thread. 13 tests plus 3 Windows-only checks (real tray
  icon, window list, foreground exe).
- No new dependencies: tray done with ctypes instead of pystray + Pillow,
  which would have added ~5 MB to the exe.

## Live pull preview (owner asked)
- The pull math moved out of the loop into `pull_tick()`; `pull_path()` runs it
  at 1 ms ticks to draw a 1 s path in the window. The loop now calls the same
  function, so the preview can't drift from what the macro does. A test
  checks the preview's end point against the real loop on a fake clock.
  1000 ticks take ~1.4 ms, so redrawing on every slider move is fine.
  Window is 20 px taller; the two footer hint lines became one.

## Ideas for next cycles (ranked)
1. Speeds above ~1000 px/s fall short when Windows wakes the thread late
   (3 px per-move cap). Fixing it means loosening the safety cap. Owner's call.
