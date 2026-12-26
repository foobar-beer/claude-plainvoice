"""Time limits for tests on a machine that may be busy.

A test that checks that pv stops a slow read asks whether the read ended near its limit. On a loaded machine
every process gets a share of a core, so the same run takes longer by wall clock while its CPU time stays the
same. deadline() scales an idle-machine bound by load_factor(), which measures that share right now: a fixed
busy loop is timed by wall clock and by CPU time. The ratio is how much slower wall-clock work runs. A
ceiling keeps the bound below the time a hang would take, so a read that never stops still fails.
"""

import time

MAX_FACTOR = 8.0


def load_factor(samples=3):
    """How many times slower wall-clock work runs than CPU work right now, from 1 to MAX_FACTOR."""
    worst = 1.0
    for _ in range(samples):
        w0, c0 = time.perf_counter(), time.process_time()
        n = 0
        while time.process_time() - c0 < 0.03:
            n += 1
        wall, cpu = time.perf_counter() - w0, time.process_time() - c0
        worst = max(worst, wall / cpu if cpu > 0 else 1.0)
    return min(worst, MAX_FACTOR)


def deadline(seconds, ceiling=None):
    """seconds, the bound on an idle machine, scaled by load_factor() and held below ceiling."""
    d = seconds * load_factor()
    return min(d, ceiling) if ceiling is not None else d
