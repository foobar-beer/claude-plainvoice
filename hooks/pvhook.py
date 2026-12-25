"""Plumbing shared by the plainvoice hooks.

A hook reads one JSON object on stdin and prints at most one JSON object on
stdout. Any internal error is swallowed so the tool call goes ahead (fail
open). One line about it goes to hook-errors.log in the plainvoice cache so
a silent failure can still be found.
"""

import datetime
import json
import os
import sys
import traceback
from pathlib import Path

HOOKS_DIR = Path(__file__).resolve().parent
LIB_DIR = HOOKS_DIR.parent / "lib"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

ERROR_LOG = "hook-errors.log"


def cache_dir(env=None):
    """The plainvoice cache directory, resolved without importing the library.

    Same order as plainvoice.voice.cache_dir, kept separate so an import
    failure in the library can still be logged.
    """
    env = os.environ if env is None else env
    if env.get("PLAINVOICE_CACHE"):
        return Path(env["PLAINVOICE_CACHE"]).expanduser()
    base = env.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base).expanduser() / "plainvoice"


def log_error(hook, exc):
    """Append one line about an internal error. Never raises."""
    try:
        where = ""
        tb = traceback.extract_tb(exc.__traceback__) if exc.__traceback__ else []
        if tb:
            last = tb[-1]
            where = " at %s:%d" % (Path(last.filename).name, last.lineno)
        msg = " ".join(("%s: %s" % (type(exc).__name__, exc)).split())[:400]
        stamp = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
        d = cache_dir()
        d.mkdir(parents=True, exist_ok=True)
        with open(d / ERROR_LOG, "a", encoding="utf-8") as fh:
            fh.write("%s %s %s%s\n" % (stamp, hook, msg, where))
    except Exception:
        pass


def read_input():
    """The hook input object from stdin. Raises ValueError when it is not a JSON object."""
    raw = sys.stdin.buffer.read().decode("utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("hook input is not a JSON object")
    return data


def emit(obj):
    sys.stdout.write(json.dumps(obj))
    sys.stdout.flush()


def emit_context(event, text):
    emit({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}})


def enter_cwd(data):
    """Run from the session's working directory, so project lookups see what pv would see there."""
    cwd = data.get("cwd")
    if isinstance(cwd, str) and cwd and os.path.isdir(cwd):
        os.chdir(cwd)
        return cwd
    return os.getcwd()


def resolve_voice(cwd=None):
    """The resolved plainvoice 2 voice store, or None. Same resolution as pv voice path."""
    from plainvoice.voice import Store, resolve_path
    store = Store(resolve_path(cwd=cwd))
    return store if store.is_v2() else None


def run(hook, main):
    """Call main() and exit 0 whatever happens. Errors are logged, nothing is printed for them."""
    try:
        main()
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: B036 (fail open on anything, KeyboardInterrupt included)
        log_error(hook, exc)
    sys.exit(0)
