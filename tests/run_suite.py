"""Run every test module of this directory in its own process, several at a time. This is how the suite is run.

python3 -m unittest discover -s tests runs the modules one after another. This runner gives the same tests the
same environment, one process per module, so a slow module no longer waits for the others. It prints each
module's result as it finishes, then one line with the totals, the wall time and the CPU time the modules used.
It exits 1 when any module failed.

    python3 tests/run_suite.py [-j N] [module ...]

-j defaults to 4 workers. PV_TEST_FULL and the other switches of piecekit pass through the environment as they
do for unittest discover. tests/README.md has the hermetic command and the CI recipe.
"""

import argparse
import os
import re
import resource
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

HERE = os.path.dirname(os.path.abspath(__file__))
RE_RAN = re.compile(r"^Ran (\d+) tests? in ([\d.]+)s$", re.M)
RE_RESULT = re.compile(r"^(OK|FAILED)\b(.*)$", re.M)


def modules():
    return sorted(f[:-3] for f in os.listdir(HERE) if f.startswith("test_") and f.endswith(".py"))


def run(module):
    t = time.monotonic()
    r = subprocess.run([sys.executable, "-m", "unittest", module], cwd=HERE, capture_output=True, text=True)
    took = time.monotonic() - t
    ran = RE_RAN.findall(r.stderr)
    res = RE_RESULT.findall(r.stderr)
    n = int(ran[-1][0]) if ran else 0
    ok = r.returncode == 0 and bool(res) and res[-1][0] == "OK"
    return module, ok, n, took, (res[-1][0] + res[-1][1]) if res else "no unittest summary", r.stderr


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("-j", type=int, default=4)
    ap.add_argument("modules", nargs="*")
    args = ap.parse_args(argv)
    todo = args.modules or modules()
    t = time.monotonic()
    failed, total = [], 0
    with ThreadPoolExecutor(args.j) as ex:
        for fut in as_completed([ex.submit(run, m) for m in todo]):
            module, ok, n, took, summary, err = fut.result()
            total += n
            print("%-28s %4d tests %7.1fs  %s" % (module, n, took, summary), flush=True)
            if not ok:
                failed.append(module)
                sys.stderr.write(err)
    ru = resource.getrusage(resource.RUSAGE_CHILDREN)
    print("Ran %d tests in %d modules in %.1fs with %d workers, CPU %.0fs (user %.0fs, sys %.0fs), load %s: %s" % (
        total, len(todo), time.monotonic() - t, args.j, ru.ru_utime + ru.ru_stime, ru.ru_utime, ru.ru_stime,
        "%.1f" % os.getloadavg()[0], "OK" if not failed else "FAILED (%s)" % ", ".join(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
