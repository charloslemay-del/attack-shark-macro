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

## Ideas for next cycles (ranked)
1. macro.py: `precise_sleep` waits at most 100 ms on the timer, then
   busy-spins the rest, so step intervals above 100 ms burn a full CPU core.
2. ui.py: Caps Lock "Armed/Standby" HUD pops up every time Caps Lock is
   toggled, even while typing in chat. Possible UX friction (check with user).
3. Program.cs (C# port) has no tests and has never run on Windows.
