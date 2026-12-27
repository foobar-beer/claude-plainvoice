"""Shared test helpers."""

import atexit
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
PV = ROOT / "bin" / "pv"
sys.path.insert(0, str(ROOT / "lib"))

# The suite is hermetic. Every location plainvoice could resolve points into one
# throwaway directory that is removed when the run ends, so no test reads or
# writes a real voice, cache, config or home.
SANDBOX = Path(tempfile.mkdtemp(prefix="pv-test-"))
atexit.register(shutil.rmtree, str(SANDBOX), True)
HERMETIC_ENV = {
    "PLAINVOICE_HOME": str(SANDBOX / "voice"),
    "PLAINVOICE_CACHE": str(SANDBOX / "cache"),
    "XDG_CONFIG_HOME": str(SANDBOX / "config"),
    "XDG_CACHE_HOME": str(SANDBOX / "xdg-cache"),
    "HOME": str(SANDBOX / "home"),
}
(SANDBOX / "home").mkdir()
os.environ.pop("CLAUDE_PROJECT_DIR", None)
os.environ.update(HERMETIC_ENV)

L = "We moved the parser into its own module last spring because the old layout kept breaking the release build."
L2 = "The new layout puts every format behind one small interface, which made the tests far easier to read and run."
FILL = " ".join([L, L2] * 8)
# One unit just over and one just under the 20,000 character limit a prose detector reads.
_RUN = "the parser reads every line and writes "
HUGE = (_RUN * 520)[:20500].rstrip() + "."
BIG = (_RUN * 520)[:19900].rstrip() + "."


def expand(text):
    return (text.replace("{L2}", L2).replace("{L}", L).replace("{FILL}", FILL)
            .replace("{HUGE}", HUGE).replace("{BIG}", BIG))


def load_cases():
    with open(FIXTURES / "detector_cases.json", encoding="utf-8") as fh:
        return json.load(fh)["cases"]


def run_pv(*args, env=None, cwd=None, input=None):
    """Run bin/pv with the hermetic environment plus the overrides in env (None removes a key)."""
    e = dict(os.environ)
    e.pop("CLAUDE_PROJECT_DIR", None)
    e.update(HERMETIC_ENV)
    for k, v in (env or {}).items():
        if v is None:
            e.pop(k, None)
        else:
            e[k] = v
    return subprocess.run(as_author([str(a) for a in args], e, cwd), capture_output=True, text=True, env=e, cwd=cwd,
                          input=input, timeout=120)


def as_author(args, env, cwd):
    """The argv that runs pv with args. A pv waive or pv brief approve gets the guard's ticket first (see
    consent_ticket) and runs inside the very command the ticket names, the way a Bash call the author approved
    does. env is the whole environment pv runs with."""
    argv = [sys.executable, str(PV)] + [str(a) for a in args]
    if consent_ticket(args, argv, env, None if cwd is None else str(cwd)):
        return ["/bin/sh", "-c", shlex.join(argv) + "\nexit $?"]
    return argv


def slack():
    """Seconds a wall-clock bound may add on top of the limit it checks, from a calibration run now.

    A test of a time limit has to read the wall clock, since the limit is
    one. What every timed path also pays at the current load (a fresh
    interpreter, importing plainvoice, one bounded read in a worker) is
    measured here, in the same test, twice. The bound grows by three times
    the slower of the two, since the load can rise between the calibration
    and the run it covers. On an idle machine that is about a second. A run
    at a load of 50 gets the room it needs. A limit that is not kept at all
    still fails by the whole of the limit.
    """
    import time
    code = ("import sys; sys.path.insert(0, %r); from plainvoice import cli; "
            "from plainvoice.check import check_text_bounded; check_text_bounded('Fine.', seconds=30)"
            % str(ROOT / "lib"))
    took = []
    for _ in range(2):
        started = time.monotonic()
        subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=120)
        took.append(time.monotonic() - started)
    return 3 * max(took)



def consent_ticket(args, argv, env, cwd):
    """Write the guard's ticket for a pv waive or pv brief approve call, as if the author approved its prompt.

    pv refuses a decision the author did not see (plainvoice.consent). The
    tests stand in for the author here. A call pv rejects before it records
    anything gets no ticket. Returns True when a ticket was written.
    """
    from plainvoice import consent
    try:
        found = consent.parse_decision(args)
    except ValueError:
        return False
    if found is None:
        return False
    kind, fields = found
    consent.write_ticket(shlex.join(argv), kind, fields, cwd=cwd, env=env)
    return True
