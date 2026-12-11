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

## Pull timing optimized (owner asked)
- **Found:** `tests/bench_pull.py` runs the real loop (or, with `--app`, the
  whole hidden window) against fake buttons held 397 ms, released 113 ms, at
  the owner's 11.5 / 50 ms profile (230 px/s), and records when every pixel
  goes out. The old loop woke ~655 times a second, cut fractions off (so the
  cursor trailed the ideal path by ~1 px), and when a game kept every core
  busy the pull thread could starve: in one run pixels came up to 55 ms late
  and 5% of the distance was lost.
- **Kept (each measured better on the owner's PC):**
  1. Round to the nearest pixel instead of cutting the fraction off.
  2. Sleep until the next pixel is due instead of waking every tick, but
     never longer than 5 ms, so hotkeys still work during slow pulls. Armed,
     the buttons are checked every 1 ms (15 ms in standby), so a pull starts
     fast.
  3. The pull thread runs at time-critical priority. It sleeps between moves
     and uses ~2% of one core, so games lose nothing.
- **Tried and reverted (no measurable gain):** opting out of Windows power
  throttling; running the window's thread at 'highest' priority.
- **Measured on the owner's PC** (Ryzen 5 3600X, Windows 11, Python 3.14.7,
  `py tests\bench_pull.py --app`, whole window running):

  | | Before (main) | After |
  |---|---|---|
  | First pixel after pressing (best possible 2.2 ms) | 6.7 ms | 3.3 ms |
  | Pixel lateness, average / worst | 4.7 / 8.3 ms | 1.1 / 2.4 ms |
  | Distance from the ideal path, average / worst | 1.08 / 2.38 px | 0.33 / 1.03 px |
  | Wake-ups per second while pulling | 655 | 232 |
  | CPU, % of one core | 4.3% | 2.4% |
  | Every core busy: lateness average / worst | 4.7 / 8.5 ms | 1.3 / 3.2 ms |

  Every-core-busy runs of the loop alone: before, 1 of 2 runs fell apart
  (55 ms late, 95% speed); with only changes 1 and 2, both runs did (up to
  127 ms); with 3 added, every run stayed at ~1.2 ms and 99.7% speed.
- **Where the floor is:** the ~1.1 ms left is ~0.5 ms to notice the press
  (1 ms checks) plus ~0.3 ms that Windows adds to each sleep. Going lower
  means busy-waiting, which burns a whole core. Not worth it: a 1000 Hz mouse
  reports every 1 ms and one frame at 240 fps is 4.2 ms.

## Recoil curve (owner asked, inspired by other recoil scripts)
- Public recoil scripts mostly add per-gun patterns, a start delay and a
  sensitivity multiplier. The owner picked the curve first.
- Each profile has *Change after* (0-2000 ms, 0 = off) and *Then pull at*
  (0-200%). `curve_scale()` gives the factor (straight 100 ms ramp); the
  loop and `pull_path()` both use it, so the preview stays exact and grows
  to show the whole curve. Old settings files load with the curve off.
- 17 tests: scale, path, loop vs preview (also with late wake-ups), curve
  restarts on every pull (checked it fails if the reset is removed),
  settings round trip, clamping, junk values. Window is 162 px taller.

## Start delay, spray limit, sensitivity and scopes (owner picked 1, 2, 3, 5)
- From a second look at other scripts (Soldier76 and others). Skipped on
  purpose: rapid fire, auto loot, "humanize" (anti-cheat evasion).
- Per profile: *Start delay* (0-500 ms) and *Stop after* (0 = off, up to
  5 s), folded with the curve into `spray_scale()`. For every profile:
  sensitivity multiplier and one multiplier per scope (1x-6x), cycled with
  F3 / Shift+F3; `Settings.mult()` is what every pull is scaled by. The
  loop and the preview use the same functions, so the preview stays exact.
- Old settings.json files load with everything off and x1. If an older file
  already uses F3, the scope hotkey takes the next free spare key instead of
  resetting all hotkeys.
- 18 tests (checked the loop/preview one fails if the loop ignores the
  multiplier). The curve card became a two-column "Spray" card, so the
  window kept its height.

## Spray features made to work at their best (owner asked)
- **Found** (`bench_pull.py --spray`: 60 ms delay, curve to 60% after
  150 ms, stop at 350 ms, sensitivity 1.4): with a delay and a stop both
  set, the loop slept 5 ms at a time through the delay, so the first pixels
  came ~3.5 ms late and two at once. Strength was applied as if it changed
  at the end of each pass, so pixels came early or late around every change
  (up to 5 ms early with a busy CPU) and 1.3% too much was pulled. Jitter
  wiggled during the delay and after the stop. A multiplier typed in
  Settings was lost if the window closed without Enter.
- **Did:** `spray_average()` moves by the exact average strength since the
  last pass; `spray_pixel_wait()` finds when the next pixel is really due
  when the strength changes first (halving the range, 10 checks). Jitter
  only while pulling; typed multipliers kept on close. 6 tests (fail on
  the old code).
- **Measured on the owner's PC** (`--app --spray`, 20 s, 2 runs each):

  | | Before | After |
  |---|---|---|
  | Path error, average (every core busy) | 0.98 px | 0.28 px |
  | Path error, worst | 2.02 px | 1.21 px |
  | Pull sent vs due | 101.3% | 99.9% |
  | Pixel timing (every core busy), mean | 5.2 ms early | 1.2 ms late |
  | CPU, % of one core | 1.9-3.2% | 2.2-2.6% |

  Pulling with the spray off is unchanged (same numbers as before). The
  first version of the fix stepped 0.05 ms at a time and used 3.8-4.9% CPU;
  halving brought it back to 2.2-2.6% with slightly better timing.

## Recoil pattern, bug hunt (owner asked: "the curve isn't updated")
- **Checked first:** the pull loop *did* follow the curve (the owner's
  11.5 / 50 ms profile with "400 ms, then 40%": 57 px per quarter second,
  then 23, exactly 40%, same total as the preview). The preview did not
  *show* it: the curve only changed speed, so the path was the same
  straight line, only the "px" number changed, and the "About 230 px/s"
  text ignored the curve. From the window it looked like nothing happened.
- **Bugs found and fixed** (each has a test that fails on the old code):
  1. A settings.json whose "active" isn't text (say a list) crashed the
     app at start-up (unhashable type), so the window never opened.
  2. "false" / "no" / "0" written as text in settings.json turned jitter,
     On top, HUD and tray **on**.
  3. Thread race: the macro thread (hotkeys, auto switch) and the window
     (sliders) both change settings. A profile switch landing in the middle
     of a slider change could write one profile's values into the other.
     Settings now holds a lock for every change; a stress test switching
     profiles while changing values fails 3 of 3 runs without it.
  4. A value set to out of range was visible to the macro thread for a
     moment before it was clamped; values are now clamped before they are
     stored.
  5. Two profile names that are the same once cut to 16 letters: the
     second silently replaced the first. Now the first is kept.
  6. README said vertical pull goes 0 to 10; it goes to 20.
  7. "Stop after" set before the "Start delay" ends means the macro never
     pulls, with no hint why. The graph now says so in red.
  8. Settings above ~1000 px/s (possible with sensitivity and scope
     multipliers) fall short because of the 3 px per move cap, but the
     preview promised the full speed. The speed note now turns red.
- **Upgrade: recoil pattern.** The two curve sliders became a graph with
  two tabs, *Strength* (% of the pull, 0-200) and *Sideways* (added to the
  Horizontal slider, so the pull can drift right, then left). Up to 12
  points per tab, joined by straight lines; drag, double-click to add or
  type, right-click to remove or pick a preset. A green line on the graph
  and a dot on the path show where a pull is while you hold the buttons.
  Old two-slider curves load as the same three points; same-length previews
  match the old engine to within 1 px over 400 random settings.
- **Engine:** `Spray` replaces `spray_scale` / `spray_average` /
  `spray_pixel_wait`. The pull is a straight line between breaks (pattern
  points, delay, stop), so the distance moved between two passes is exact
  (middle of each piece), and the next pixel's time is solved exactly
  (a quadratic per piece) instead of 10 halvings. The macro and the
  preview both use it. Steady pulls take a shortcut (no pattern math).
- **Also found while testing the graph:** dragging a point redraws it,
  and Tk stops sending a deleted item's events, so the first version's drag
  stopped dead after one move. Moves and the release now come from the
  whole canvas. A test drives a real Tk drag and fails on the first version.
- **Measured** (`bench_pull.py`, Linux container, 4 cores: noisier than
  Windows and without TIME_CRITICAL, so only good for before/after here;
  the owner's PC numbers are above):

  | | main | this branch |
  |---|---|---|
  | Plain pull: lateness mean / p99 | 0.91 / 3.31 ms | 0.70 / 1.76 ms |
  | Plain pull: CPU | 2.5% | 2.2% |
  | `--spray`, 3 runs: lateness mean | 0.81-1.15 ms | 0.71-0.93 ms |
  | `--spray`, 3 runs: worst path error | 1.50-6.05 px | 0.94-1.29 px |
  | `--spray`, 3 runs: CPU | 2.6-2.8% | 2.3-2.4% |
  | `--pattern` (new), 2 runs: down / sideways error mean | - | 0.28 / 0.24 px |
  | `--pattern`: CPU | - | 2.4% |

  Timing is the same within noise, CPU is a little lower, and the busiest
  pattern costs no more CPU than a plain pull. Tests: 203 (43 more than before).

## Guns, crouch, hip fire, record a pattern (owner: "do the 3 first")
- **Guns:** every profile holds up to 6 guns, each with its own pull
  settings and pattern (a row of chips under the profiles). F2 / Shift+F2
  goes through them, and a gun can have a weapon key (your key for it in
  the game, say 1) that picks it while armed, so the pattern follows the
  weapon in your hands. settings.json keeps the gun in use's values at the
  top of each profile, where older versions read them, plus every gun's;
  older files load as one gun. A weapon key that is also a hotkey or the
  crouch key is dropped on load (the hotkey wins).
- **Crouch and hip fire** (Settings window, now two columns): a crouch key
  (held, or tap to toggle) multiplies the pull while crouched; hip fire
  pulls on left click alone with its own multiplier instead of the
  scope's, and aiming in mid-spray switches to the scope's. A click that
  starts with the macro's own window in front never pulls (with hip fire
  on, every slider click would have pulled the mouse down).
- **Record a pattern:** `rawmouse.py` reads the real mouse with Windows raw
  input (works while the game is in front; the macro's own SendInput moves
  and absolute moves are left out). Click Record or press Insert, spray
  once countering the recoil by hand; on release the moves are added up
  per 10 ms, smoothed (130 ms triangle, weighted by bin width, which takes
  out most 8-12 Hz hand shake), and fitted with up to 12 points per tab:
  each new point goes where the lines miss a 170 ms-smoothed copy most,
  at least 50 ms from the others, and the values are a least-squares fit
  (which keeps the total distance). Vertical pull is the average speed,
  raised if the curve would need more than 200%; the step interval gets
  shorter if the pull would pass 20. The multiplier in use while recording
  is taken out. The result is applied as one change, so Ctrl+Z undoes it.
- **How close a recording gets** (synthetic hands in `test_record.py` and
  a scratch script: kick-then-settle, late start, step, left/right zigzag;
  worst distance between the new pattern's path and the recorded path):

  | hand | worst miss |
  |---|---|
  | steady, no shake | 2-3 px |
  | 9 Hz shake (about 2 px) | 3.6-5.8 px |
  | heavy noise + shake | 6.4-8.6 px (the recording wanders that much itself) |

  Tried and dropped: points on the raw values (they landed on shake peaks:
  10-15 px misses), a least-squares fit on positions (no better), and
  nudging points left/right after placing them (better on clean input,
  worse on shaky input).
- **Found while testing:**
  1. On Windows `test_preset_and_mirror` hung forever: a posted Tk menu
     waits for a click there. GUI tests now build menus without posting.
  2. Newer hotkeys picked their spare key counting the defaults of the
     other newer hotkeys as taken, so a file from before F3 got F1 for the
     scope instead of F2. Older newer hotkeys pick first now.
- **Measured** (`bench_pull.py --app --only idle`, Linux container, 2 runs
  each): lateness mean 0.80 / 0.88 ms (main) vs 0.86 / 0.75 ms (branch),
  CPU 3.2% vs 3.3-3.4%. Same within noise; the extra key reads (gun keys,
  crouch key, left click for hip fire) cost about 0.1% at most.
- Tests: 287 (84 more).

## Recording accuracy (owner: "sometimes it pulls too much down or to the side")
Owner's answers: almost every recording, early and late in the spray,
"medium" off (not double), and no pulling by hand while testing.
- **Found:**
  1. Past the end of the recording the pattern held its last speed for as
     long as you fired. The last 100 ms of a spray are often a catch-up
     pull, so a longer spray than the recorded one went into the floor.
     The pattern now stops where the recording did (Stop after = its
     length, rounded up to 0.1 s).
  2. Strength can't go below 0%, so moving the mouse back up (fixing an
     overshoot) was cut to 0 while the overshoot itself stayed in, and the
     whole pull was scaled to the total. Now the vertical path is made
     never to go back up first (least-squares, pool adjacent violators):
     an overshoot and its fix meet in the middle. Moving up before you
     start pulling down is aiming and is left out.
  3. One spray carries every slip and flick. Recording now takes up to 3
     sprays (Finish after 1 or 2 keeps what you have) and uses the middle
     of their speeds at every moment, so a flick in one spray is gone. The
     pattern lasts as long as the shorter middle spray.
  4. Raw input counted every mouse device; a touchpad brushed or a mouse
     that shows up twice added movement. Only the device that moved most
     counts now. The raw input thread runs at high priority so moves are
     stamped when they come.
  5. Each spray updates the pattern, but the whole recording is one undo
     step. Switching guns mid-recording finishes it for the gun you started
     with (before, the next spray would have gone to the new gun).
- **Measured** (`tests/bench_record.py`: a simulated player with 150 ms
  reaction lag, partial muscle memory, 9 Hz shake and an aim move at the
  start, 2 guns x 8 players; px between crosshair and target when the
  pattern plays):

  | | first 0.5 s | after | worst | down |
  |---|---|---|---|---|
  | the player by hand | 15.5 | 26.7 | 52.5 | -4.5 |
  | before, played as long as recorded | 25.3 | 33.1 | 55.1 | -24.0 |
  | now, 1 spray | 15.0 | 19.7 | 48.2 | -8.0 |
  | now, 3 sprays | 16.0 | 18.9 | 48.7 | -9.2 |
  | before, played longer than recorded | 25.3 | 64.8 | 210.3 | +1.6 |
  | now, 1 spray, longer | 15.0 | 30.0 | 87.2 | -6.0 |
  | now, holding the last speed instead of stopping | 15.1 | 61.8 | 233.2 | +19.3 |
  | before, a flick in the spray | 24.4 | 35.0 | 63.7 | -17.9 |
  | now, 3 sprays, a flick in one | 15.5 | 20.2 | 51.5 | -7.4 |

  The pattern now beats the player's own aim after the first 0.5 s (the
  shake is gone); in the first 0.5 s both are limited by the reaction lag
  that is in the recording. 3 sprays only help when a spray has a slip in
  it; the simulated player makes the same mistakes every time.
  Tried and dropped: the lower envelope of the path instead of the
  least-squares one (pulls short: -14.8 px), half way between the upper
  and lower envelopes (same as least squares), and telling a duplicate
  mouse from one that takes turns between two connections by timing (the
  two look the same when the copies come half a report late).
- Tests: 300 (13 more).

## Fast pulls fall short, recording upgraded (owner: screenshot of "Peaks at 1214 px/s: over ~1000 falls short")
- **Found:** a recorded pattern (18.81 every 31 ms, 200% at the start)
  peaked at 1214 px/s. A move was 3 px at most and the backlog 6 px, so
  whenever Windows woke the pull thread more than ~2.5 ms after the last
  move, pixels were dropped for good. Fake clock, every wakeup late by:

  | pull | 0 ms | 1 ms | 2 ms | 4 ms |
  |---|---|---|---|---|
  | 1214 px/s pattern, before | 637/637 | 637 | 628 | 519 |
  | 1214 px/s pattern, now | 637 | 637 | 636 | 637 |
  | 2000 px/s, before | 2000/2000 | 1500 | 999 | 600 |
  | 2000 px/s, now | 2000 | 2000 | 1998 | 2000 |
  | 1200 px/s, before | 1200/1200 | 1200 | 999 | 600 |
  | 1200 px/s, now | 1200 | 1200 | 1199 | 1200 |

- **Fixed:** a move may now cover what the pull does in 8 ms (`move_cap`:
  at least 3 px, at most 50; the backlog 2 x that). Under ~375 px/s
  nothing changes (still 3 px, which a normal pull never reaches). A long
  stall (alt-tab) still can't be paid back in one jerk: at most one move
  plus the backlog. `macro.move_rel`'s hard cap went from 3 to 50 px.
  The speed note now turns red past 6250 px/s (50 px / 8 ms), which takes
  a 2x multiplier on top of the strongest settings.
- `bench_pull.py --fast` measures that pattern on the real loop.
- **Recording:**
  1. Your sprays show in gray next to the pattern's path, at the
     multiplier in use (kept per gun until the app closes, never saved).
  2. Sideways faster than the Sideways pattern goes (10 px per step) was
     cut off at 10; now the step interval gets shorter, like for Vertical.
     bench_record: late error 19.7 -> 17.0 px (1 spray), worst 48 -> 40.
     With one spray an aim flick sideways now comes through in full
     (late 25 -> 38 px): spray 3 times and it is left out.
  3. 16 pattern points instead of 12: the pattern follows your sprays
     within 7.7 px on average instead of 12.6 (bench players).
  4. "Within N px" now means: of your sprays' path without the
     overshoots (what the pattern was made to follow). It used to count
     the overshoots taken out as misses (54 px for a sim player whose
     pattern was fine). How much overshoot was taken out is said
     separately.
  5. Sideways 10% weaker / stronger in the graph's right-click menu, to
     tune a recording without redoing it.
- **Tried on the simulated player and dropped** (no better, or better
  only in the model): starting the pattern 40-160 ms earlier to undo the
  reaction lag (first 0.5 s 15.0 -> 9.6 px at 40 ms, but worst 48 -> 59 px,
  and the best lead depends on the player), more or less smoothing (3 to
  8 bins: within 1 px), lining the sprays up in time before taking the
  middle (same, even with reaction times varying 110-190 ms), and
  "refine": spraying with the pattern on while you correct what's left
  (first 0.5 s 15 -> 9 px, but late 20 -> 26-50 px).
- Tests: 305 (5 more).

## Recorded patterns shook the aim up and down (owner: "now it pulls up and down too much", "it shakes fast")
- **Found:** the owner's Gun 1 pattern (recorded before this fix) goes
  134% -> 11% -> 154% -> 0% -> 200% -> 0% -> 36% -> 200% -> 0% every
  100-200 ms; F2 the same. That is a hand catching up with recoil (pull,
  see, pull), and the recording kept it 1:1. Until PR 12 the 3 px per
  move cap couldn't reach the 200% spikes (1214 px/s), which hid most of
  it; now they land and the aim shakes. On the bench players recordings
  swung 4.7x as much as the recoil they were made on.
- **Fixed:** the pull down is smoothed over ~0.6 s (triangle, 30 bins
  each side) after taking out overshoots, starting where you started
  pulling (so it never pulls before you did). Sideways is unchanged
  (real patterns do swing sideways). "Smooth out (less shaking)" in the
  graph's menu does the same to a pattern you already have: same
  distance up to its last point (within 1%), 0% at the start stays 0%.
  The owner's Gun 1: swing 8.4 -> 1.2, peak 1214 -> 649 px/s.
- **Measured** (`bench_record.py`, plus swing = how much the pull's speed
  changes over the spray, vs the recoil's):

  | | first 0.5 s | after | worst | swing down |
  |---|---|---|---|---|
  | before, 3 sprays | 15.2 | 16.1 | 40.1 | 4.7x |
  | now, 3 sprays | 10.1 | 11.7 | 29.5 | 2.1x |
  | before, 1 spray | 14.8 | 17.0 | 41.1 | 4.9x |
  | now, 1 spray | 9.3 | 12.5 | 34.1 | 2.3x |

  Smoother is also closer to the recoil here: the shaking was the hand's,
  not the gun's. The cost: a sharp change comes out rounded (synthetic
  kick that settles in 0.3 s: 7.6 px off instead of under 4; a step from
  0 to full at 200 ms: 9 px).
- Tried and dropped: forcing the pull down to rise once and then only
  ease off (no shaking at all, 1.2x, but 21 px late error instead of 16:
  a catch-up at the end of a spray got spread over the whole tail),
  smoothing every spray before taking the middle (pulled before the
  start), spreading each taken-out overshoot evenly (no change).
- Tests: 310 (5 more).

## Record from the screen (owner: "not based on me moving my mouse but the recoil of the game", R6, fullscreen, 120 Hz)
- **Why:** recording from the hand copies the hand: reaction lag, catching
  up, overshoots. The game's recoil is what the pull should undo, and it
  is on the screen: the view kicks up and the picture slides down.
- **How:** `screen.py`. Desktop Duplication (ctypes, no packages) copies
  six 160x120 patches around the middle of the screen every frame; each
  becomes a row sum and a column sum (1 ms a frame on the owner's PC).
  Each patch's picture is followed by matching those sums (edges, blurred
  a little, slow changes taken out, so a flash or smoke drifting by
  doesn't count; searched near where it should be, to a fraction of a
  pixel). Calibration: with you holding still, the macro sends 40 counts
  down, up, right, left (ramps over 100 ms, then 300 ms still) and fits
  a 2x2 counts-to-pixels matrix per patch (each patch slides a bit
  differently, and sideways moves slide the corners up or down a bit),
  then the input lag (the delay that lines the picture up with the counts
  sent best, 1 ms steps, done twice). The spray's camera path (middle of
  the patches, in counts), shifted earlier by the lag, minus your own
  mouse moves, becomes the samples `pattern_from_takes` already uses,
  smoothed less (3 bins each side instead of 30: no hand to catch up).
- **Found on the owner's PC:** frames were all black. With HDR / advanced
  colour on, the duplication says 16 bit float but sends 8 bit BGRA, and
  a copy between formats silently does nothing. The copy target now takes
  the frame's own format. Then: 92 fps, a window scrolled 112 x 336 px was
  followed to 110 x 333, 4 ms a frame to follow.
- **Measured** (simulated: 6 patches of a made-up wall, 2.2 s spray at
  800 rpm with per-shot kicks, 1240 counts up, 35 ms lag, 120 fps):

  | case | counts per px found | lag found | total off | worst off |
  |---|---|---|---|---|
  | detailed wall | 3.08 (3.5 middle, less at the sides) | 35 ms | 2 of 1240 | 6 counts |
  | bricks (repeating) | 3.08 | 35 ms | 7 | 8 |
  | low contrast | 3.09 | 35 ms | 4 | 5 |
  | 60 fps | 3.09 | 34 ms | 7 | 7 |
  | 2.5x scope (0.8 counts per px) | 0.71 | 35 ms | 2 | 2 |
  | heavy flash + smoke + noise | 3.08 | 35 ms | 9 | 10 |
  | 2.5x scope at 60 fps | | | 214 | 214: jumps too far between frames |

  Made into a pattern, the pull is within 25 counts of the per-shot kicks
  at worst (a smooth pull can't do a 40 count kick in 25 ms; about half a
  kick is the floor) and 8-12 on average; smoothing 0-3 bins is best (30
  would be 31-38 worst).
- Tried and dropped: searching the whole patch when the nearby search is
  unsure (a repeating pattern then matched the wrong brick: 29 counts
  sideways off on bricks, hundreds on a low-contrast wall); edges without
  blurring (scores fell to 0.5 during kicks: the game drawing detail a bit
  differently at part-pixel moves), counting the lag as fixed while
  fitting (5% off when the hand drifted during calibration).
- Not done: reading the game's memory or hooking it (that is a cheat,
  and anti-cheat looks for exactly that). The screen is all it uses.
- Tests: 330 (20 more: following the picture, calibration incl. black and
  frozen screens, the recoil's samples, the macro's steps with a fake
  screen whose camera turns with every move sent, the switch).

## Correct a pattern from the screen, patterns file (owner: "do 1-4": 1 and 4 first)
- **Correct pass:** screen recording with the macro armed and pulling.
  The camera = recoil + the macro's moves + your hand, so recoil = camera
  minus the moves the macro sent (logged with their times during the
  spray) minus your hand. That goes through the same pattern making as
  a screen recording; the camera minus only your hand is what the pull
  left over, reported as "the aim still moved up to N px". Sim (test):
  a pattern pulling 480 of 828 counts, one pass gives the right 828
  within 12 counts. Needs the macro armed (says so otherwise).
- **Patterns file:** Settings > Patterns file: back up every profile's
  guns to .json, import (same profile + gun name replaces, in place so
  the gun in use pulls the new values at once; otherwise added up to 5
  profiles / 6 guns; junk entries left out and counted). A settings.json
  imports too. settings.json.before-import keeps the state before.
- Tests: 336 (6 more).

## Switch guns by the weapon on screen (owner: "do the one but I don't want it to take a lot of performance")
- Optional (Settings > Weapon on screen). A thread reads one box at the
  bottom right (HUD_BOX, about 370 x 110 px at 1080p) every 0.25 s with
  Desktop Duplication, keeps every 3rd pixel each way (~4,400 values),
  takes out brightness and contrast, and compares with each taught gun
  (correlation >= 0.85 and 0.04 ahead of the next; seen twice in a row
  before switching). Only while armed, not while pulling or recording.
- Teaching: picking a gun by hand (F2 or its key) while armed, with the
  game in front, stores the look 0.6 s later; a look already stored for
  another gun moves to this one.
- Cost, measured in R6 on the owner's PC (tests/probe_hud.py, the
  first, wider box): 36 reads in 10 s, 0.43 ms each, 0.16% of one core.
- Seen there: the game runs 1280x960 (exclusive fullscreen, desktop
  1920x1080); the HUD has one row per weapon, the one in hand on a light
  panel, icons only (no names), ammo next to them. The box is now just
  the icon column (the ammo count changes as you fire).
- Found there: alt-tab changes the screen mode, Desktop Duplication drops
  (AccessLost) and starting it again can fail while the mode changes;
  that left it empty and the reader died ("NULL pointer access"). Now a
  read with nothing open tries to open it again and says AccessLost if it
  can't yet; both the recorder and the reader keep trying.
- Tests: 344 (8 more).

## Ideas for next cycles (ranked)
1. Copy a pattern from one gun or profile to another; import/export a
   pattern as text to share it.
2. Record: trim a late start automatically (the graph shows it now, and you
   can drag it).
3. Switch guns with the mouse wheel (needs a low-level mouse hook).
