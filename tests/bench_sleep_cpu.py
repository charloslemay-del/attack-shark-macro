"""Windows only: CPU time macro.precise_sleep uses at several step sizes.

    py tests\\bench_sleep_cpu.py

Not part of the unit tests (it needs the real Windows timer).
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import macro as m  # noqa: E402

m.winmm.timeBeginPeriod(1)
try:
    for ms in (50, 100, 300, 1000):
        c0, w0 = time.process_time(), time.perf_counter()
        for _ in range(3):
            m.precise_sleep(ms)
        c1, w1 = time.process_time(), time.perf_counter()
        print(f"step {ms:5d} ms: wall {(w1 - w0) / 3 * 1000:7.1f} ms, "
              f"CPU {(c1 - c0) / 3 * 1000:7.1f} ms per sleep "
              f"({(c1 - c0) / (w1 - w0) * 100:5.1f}% of a core)")
finally:
    m.winmm.timeEndPeriod(1)
