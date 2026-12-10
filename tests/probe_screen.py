"""Check the screen recording on a real Windows PC.

    py tests\\probe_screen.py            # scroll test: a window scrolls a picture, the capture must see it
    py tests\\probe_screen.py --watch 5  # just capture whatever is on screen for 5 s and report

The scroll test opens a small window over the first patch for 3 seconds
and scrolls a random picture down 3 px and right 1 px per frame; tracking
must find that.
"""

import argparse
import ctypes
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import screen  # noqa: E402


def report(cap, seconds, t_start):
    frames = cap.since(t_start)
    print(f"method: {cap.method}  error: {cap.error or '-'}")
    if not frames:
        print("no frames")
        return frames
    ts = [f[0] for f in frames]
    gaps = sorted((b - a) * 1000 for a, b in zip(ts, ts[1:]))
    print(f"frames: {len(frames)} in {seconds:.1f} s ({len(frames) / seconds:.0f} fps); "
          f"gap median {gaps[len(gaps) // 2] if gaps else 0:.1f} ms, max {gaps[-1] if gaps else 0:.1f} ms")
    print(f"last frame time vs now: {(time.perf_counter() - ts[-1]) * 1000:.0f} ms ago")
    black = sum(1 for f in frames if all(not any(r) for r in f[1]))
    print(f"black frames: {black}")
    t0 = time.perf_counter()
    for _ in range(50):
        g = bytes(random.getrandbits(8) for _ in range(screen.PATCH_W * 6 * screen.PATCH_H))
        for i in range(6):
            screen.profiles(g, screen.PATCH_W * 6, i * screen.PATCH_W)
    print(f"profiles per frame: {(time.perf_counter() - t0) / 50 * 1000:.2f} ms")
    t0 = time.perf_counter()
    pos, _brk = screen.track(frames)
    print(f"track: {(time.perf_counter() - t0) * 1000 / max(1, len(frames)):.2f} ms per frame")
    return frames, pos


def scroll_test():
    import tkinter as tk
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass
    cap = screen.Capture()
    if not cap.start():
        print("capture failed:", cap.error)
        return
    w = ctypes.windll.user32.GetSystemMetrics(0)
    h = ctypes.windll.user32.GetSystemMetrics(1)
    x0, y0 = screen.patch_rects(w, h)[0]
    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    W, H = screen.PATCH_W + 80, screen.PATCH_H + 80
    root.geometry(f"{W}x{H}+{x0 - 40}+{y0 - 40}")
    c = tk.Canvas(root, width=W, height=H, highlightthickness=0, bg="#808080")
    c.pack()
    rnd = random.Random(1)
    big = 2000
    for _ in range(1500):
        x, y = rnd.uniform(-big, W), rnd.uniform(-big, H)
        s = rnd.uniform(4, 30)
        g = rnd.randint(0, 255)
        c.create_rectangle(x, y, x + s, y + s * rnd.uniform(0.5, 2), fill=f"#{g:02x}{g:02x}{g:02x}",
                           outline="")
    moved = [0]
    t_start = time.perf_counter()

    def tick():
        c.move("all", 1, 3)
        moved[0] += 1
        if time.perf_counter() - t_start < 3.0:
            root.after(16, tick)
        else:
            root.destroy()

    root.after(300, tick)
    root.mainloop()
    secs = time.perf_counter() - t_start
    cap.stop()
    got = report(cap, secs, t_start)
    if got and got[1]:
        frames, pos = got
        p0 = [q[0] for q in pos if q[0] is not None]
        print(f"window moved {moved[0]} times (x {moved[0]}, y {3 * moved[0]} px); "
              f"patch 0 tracked to x {p0[-1][0]:.1f}, y {p0[-1][1]:.1f} px; lost {sum(1 for q in pos if q[0] is None)} frames")


def watch(seconds):
    cap = screen.Capture()
    if not cap.start():
        print("capture failed:", cap.error)
        return
    t_start = time.perf_counter()
    time.sleep(seconds)
    cap.stop()
    report(cap, seconds, t_start)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--watch", type=float, default=0)
    a = ap.parse_args()
    if a.watch:
        watch(a.watch)
    else:
        scroll_test()
