"""Check the weapon-on-screen reader on a real PC, in the game.

    py tests\\probe_hud.py            # waits for End (press it in game), reads 10 s
    py tests\\probe_hud.py --now 10   # starts right away

Prints how often the box was read and the CPU it took, and saves the box
as hud_box.png (what it sees) to check it covers the weapon icon.
"""

import argparse
import ctypes
import os
import struct
import sys
import time
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import screen  # noqa: E402


def save_png(path, green, pitch, w, h):
    raw = b"".join(b"\x00" + bytes(green[r * pitch:r * pitch + w]) for r in range(h))

    def chunk(kind, data):
        c = kind + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    with open(path, "wb") as f:
        f.write(png)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--now", type=float, default=0)
    a = ap.parse_args()
    seconds = a.now or 10.0
    if not a.now:
        print("press End in the game (waiting up to 5 minutes)", flush=True)
        end = time.time() + 300
        while not ctypes.windll.user32.GetAsyncKeyState(0x23) & 0x8000:
            if time.time() > end:
                print("no End press")
                return
            time.sleep(0.05)
    hud = screen.HudWatcher()
    t0, c0 = time.perf_counter(), time.process_time()
    hud.start()
    time.sleep(seconds)
    hud.stop()
    wall = time.perf_counter() - t0
    print(f"error: {hud.error or '-'}")
    print(f"reads: {hud.reads} in {wall:.1f} s; reader thread CPU {hud.cpu_s * 1000:.1f} ms "
          f"= {hud.cpu_s / wall * 100:.3f}% of one core; per read {hud.cpu_s / max(1, hud.reads) * 1000:.2f} ms")
    print(f"whole process CPU meanwhile: {(time.process_time() - c0) / wall * 100:.2f}% of one core")
    # One more read to save what the box sees.
    g = screen.GRABBERS[0](screen.hud_layout_for(screen.HUD_BOX))
    got = None
    for _ in range(40):
        got = g.grab(50)
        if got:
            break
    if got:
        _t, green, pitch = got
        save_png("hud_box.png", green, pitch, g.pw, g.ph)
        print(f"saved hud_box.png ({g.pw}x{g.ph} px at {g.rects[0]})")
    else:
        print("no frame to save")
    g.close()


if __name__ == "__main__":
    main()
