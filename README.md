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
| **Right Click + Left Click** (held) | Pulls the mouse while Caps Lock is on (with hip fire on, Left Click alone pulls too) |
| **F4 / Shift+F4** | Next / previous profile (window only) |
| **F5** | Reset all settings to defaults |
| **F6** | Toggle small random horizontal jitter on/off |
| **F7 / F8** | Vertical pull weaker / stronger (0.25 steps, 0 to 20) |
| **F9 / F10** | Horizontal pull left / right (0.25 steps, -10 to 10) |
| **F11 / F12** | Pull slower / faster (step interval +/- 10 ms, 10 to 1000 ms) |
| **F3 / Shift+F3** | Next / previous scope (1x, 2x, 3x, 4x, 6x), each with its own pull multiplier |
| **F2 / Shift+F2** | Next / previous gun of the profile |
| **Insert** | Record a pattern (press again to finish, or to cancel before the first spray) |
| Your weapon keys (say **1**, **2**) | Pick that gun, while armed, if you set them (see Guns) |
| **Ctrl** (held) | Crouch: the pull is x the crouch multiplier (1.00 = no change; key and tap-to-toggle in Settings) |

Defaults: horizontal 0, vertical 0.5, step = 100 ms (about 5 px per second down), jitter off. Each move is capped at 3 px at normal speeds; fast pulls may move up to what they cover in 8 ms at once (50 px at most), so a late wakeup is caught up right away.

## Window (`run_ui.bat`)

- **Profiles**: one set of values per game. Click to switch, `+` to add, right-click to rename/delete, F4 / Shift+F4 or Ctrl+1-5 to switch. Everything is saved to `settings.json` automatically.
- **Guns** (the row under the profiles): each profile holds up to 6 guns, and every gun keeps its own pull settings and spray pattern. Click a gun to use it, `+` to add one (a copy of the gun in use), right-click to rename or delete it. F2 / Shift+F2 goes through them. Right-click a gun, **Set weapon key…**, and press the key you pick that gun with in the game (say 1): while the macro is armed, pressing it switches here too, so the pattern follows your weapon. Switching with the mouse wheel isn't picked up (only keys and buttons can be read). A file from before guns loads as one gun, `Gun 1`.
- **Pull settings**: vertical pull, horizontal pull and how often it moves. The note next to the title shows the speed at full strength; it turns red only past ~6000 px/s, where the 50 px per move hard cap can fall short (before, anything over ~1000 px/s fell short).
- **Spray pattern** card (saved per profile). Everything here starts over each time you fire.
  - The **graph** is the recoil pattern: time goes across, and the line shows how the pull changes during a spray. Two tabs:
    - *Strength*: the pull as a percentage of the sliders (100% = as set, 40% = weaker, 150% = stronger). Most guns kick hardest at the start of a spray, then settle, so a line that starts at 100% and drops later works for most.
    - *Sideways*: extra left/right pull on top of the Horizontal slider, in the same units (up = right, down = left). Use it for guns that drift one way, then the other, part way through a spray.
  - Drag a point to move it, double-click empty space to add one (up to 16), double-click a point to type its exact time and value, right-click a point to remove it. Right-click empty space for presets and *Smooth out (less shaking)*, which takes the back-and-forth out of a pattern (strong, nothing, strong...) while keeping how far it pulls; on the Sideways tab also *Mirror*, and *10% weaker / stronger* to tune a recorded pattern that goes too far sideways or not far enough. The first point always stays at the start. A dot on a tab means that tab has a pattern.
  - Grey areas are the *Start delay* and *Stop after* below the graph, where the macro doesn't pull.
  - **Path**: the box next to the graph draws where the cursor goes during the spray (dots every 100 ms, so tighter dots mean slower; distance in the corner). It runs the same math as the macro, so it's exact (jitter left out).
  - While you pull, a green line moves across the graph and a green dot along the path, so you can see where in the pattern you are.
  - *Start delay*: no pull for the first few ms after you fire, since most guns don't kick until the second shot.
  - *Stop after*: stop pulling after this long (off = never), about when the magazine runs out, so holding the buttons doesn't drag your aim into the floor.
  - Profiles made with the older *Change after* / *Then pull at* sliders load as the same pattern (three points), so they pull exactly as before.
  - **● Record** makes the pattern for you. Click it (or press Insert in the game), then spray while pulling against the recoil by hand, like you would without the macro. When you let go, the macro turns how your mouse moved into *Vertical pull*, the *Strength* curve and the *Sideways* pattern (Horizontal goes to 0, Start delay to 0; up to 5 s), and *Stop after* to how long you sprayed: past that it knows nothing, so it stops instead of guessing. Record a full spray if you want the whole magazine covered.
    - Spray **3 times** for the best result: at every moment the pattern takes the middle of your 3 sprays, so a flick or a slip in one of them is left out. After 1 or 2 sprays you can click **✓ Finish** (or press Insert) to keep what you have. Each spray updates the pattern right away, and Ctrl+Z puts the old one back in one step.
    - Recoil only kicks up, so moving the mouse back up during a spray was fixing an overshoot: the pattern follows what you meant, not the overshoot. Moving up before you started pulling down counts as aiming and is left out.
    - The pull down is smoothed a lot (about half a second), from where you started pulling: a hand catching up with recoil goes strong, nothing, strong, nothing, and played back that shook the aim up and down. Very sharp changes (a kick that settles within 0.3 s) come out a bit rounded. Patterns recorded before this can be fixed with *Smooth out*.
    - Your sprays show in gray next to the pattern's path (the Path box), at the multiplier in use, until you close the app: you see what the pattern follows and what it left out. The message says how close the pattern follows your sprays without their overshoots, how much overshoot was taken out, and how much your sprays differed. Sideways faster than the Sideways pattern goes (10 px per step) makes the step interval shorter instead of being cut off.
    - It doesn't pull while recording, and you don't have to arm it first. It reads the real mouse (raw input), only the one that moved most, so your own movement counts and the macro's doesn't; the multiplier in use (scope, hip fire, crouch) is taken out. Switching guns finishes the recording for the gun you started with.
    - **Record from the screen** (right-click Record, or in Settings): the game's own recoil instead of your hand. The button reads **● Rec screen**. Press Insert in the game, aim down sights at a wall (or anything that isn't one flat colour) and hold still. After half a second you hear a beep and the macro moves your aim a little down, up, right and left (about 1.5 s): it watches how far the picture moves, which tells it how many mouse counts make one pixel at your sensitivity and scope, and how far behind the screen is (input lag). Two beeps: spray without touching the mouse. The view kicking up and sideways becomes the pattern, the same way as above (3 sprays, Finish, Ctrl+Z, one high beep per spray saved, a low beep if something failed).
      - It only looks at the screen, like a screen recorder (Desktop Duplication, the same thing OBS uses; works with the game in fullscreen and with HDR on). Nothing is read from the game. It watches six small patches around the middle of the main screen, away from the sight, the gun and the HUD, and follows the picture in each to a fraction of a pixel; the middle of the six counts, so smoke or a flash in one doesn't matter.
      - **Correct the pattern from the screen** (the third choice on the right-click menu; the button reads **● Correct**): the same steps, but with the macro armed it pulls with the gun's pattern while you spray. The screen shows what the pull didn't hold; that plus what the macro sent is the gun's real recoil, and the pattern is made again from it. The message says how far the aim still moved with the pattern before (in screen pixels), so a second pass should show a smaller number. Handy at 2.5x: with the pull on, the picture moves less and is easier to follow.
      - If your hand did move, that is taken out. Firing before the two beeps isn't recorded; letting go of right click while it measures stops it and puts your aim back.
      - If it says the screen is black, set the game to Borderless just while recording. Aim at something with detail: a plain wall or the sky gives it nothing to follow. At 60 fps with a high zoom scope the picture can jump too far between frames to follow; 100+ fps is fine.
- **Weapon on screen** (Settings window, off by default): while armed, the macro looks at the weapon in the bottom right corner of the screen 4 times a second and switches to the gun you taught for it (seen twice in a row, so a flicker doesn't switch). Teach each gun once: in the game, holding that weapon, pick its gun with F2 or the gun's key; 0.6 s later the macro learns what it looks like ("Learned what R4-C looks like"). One look belongs to one gun. A gun's right-click menu shows whether it learned and can forget it. It reads only the column of weapon icons (about 60 x 95 px at 1280x960; the ammo count is left out because it changes), every 3rd pixel, and nothing while pulling or recording. Measured in R6 on a 1280x960 game: 0.43 ms per read, 0.16% of one CPU core. The box is `hud_box` in settings.json (left, top, right, bottom as fractions of the screen) if your HUD is elsewhere.
- **Patterns file** (Settings window): *Back up to a file* saves every profile's guns and patterns to a .json file; *Import from a file* brings them back (a backup, someone else's, or a settings.json): a gun with the same name in the same profile is replaced, others are added. Your settings from just before are kept as settings.json.before-import.
- **Aim** (Settings window, for every profile): a *sensitivity multiplier* (changed your in-game sens to half? set 2) and a pull multiplier per *scope*. Switch scopes with F3; the current one shows in the status card.
- **Crouch and hip fire** (Settings window, for every profile):
  - *Crouch key* (Ctrl by default; Shift, Alt, C and so on work) and *Crouch multiplier*: while crouched the pull is multiplied by it, since most guns kick less crouched (try 0.70). *Tap to crouch* is for games where the key toggles crouching. A toggle can get out of step if the game stands you up (jumping, sprinting): tap twice to fix it.
  - *Hip fire*: Left Click alone pulls too, multiplied by the *Hip fire multiplier* instead of the scope's. Aim in the middle of a spray and it switches to the scope's multiplier.
  - A click that starts with the macro's own window in front never pulls, so with hip fire on you can still use the sliders while armed.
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
- `rawmouse.py`: reads the real mouse's movement for recording a pattern
- `screen.py`: records the recoil from the screen (capture, following the picture, calibration)
- `tests/probe_screen.py`: checks the screen capture on a real PC (a small window scrolls; it must be followed)
- `Attack Shark Macro.pyw`, `run_ui.bat`: start it without a console
- `AttackSharkMacroUI.spec`: build file. `py -m PyInstaller --clean AttackSharkMacroUI.spec` makes `dist\AttackSharkMacroUI.exe`, which is copied to `Attack Shark Macro.exe`.
- `IMPROVEMENTS.md`: log of fixes and measurements

## Tests

`py -m unittest discover -s tests` runs the tests (standard library only, no extra packages). They never read your keys or move the mouse, and they also run on Linux/macOS, where the Windows calls are stubbed out.
