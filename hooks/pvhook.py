"""Plumbing shared by the plainvoice hooks.

A hook reads one JSON object on stdin and prints at most one JSON object on
stdout. One line about any internal error goes to hook-errors.log in the
plainvoice cache so a silent failure can still be found.

Every hook has a hard deadline of its own, well under the timeout the
harness gives it. The work runs in a forked child. When the child does not
finish in time, or fails, the parent kills it and prints the hook's
fallback decision instead. The fallback is worked out before the fork from
the raw input with plain string tests, so nothing the child gets stuck on
can stop it. A harness timeout would let the tool call go ahead unguarded.
The deadline is what turns a slow or broken check into the fallback. It
counts from the moment the process started, as /proc gives it, so the
interpreter start and the imports count against it too.

    hook             deadline   harness timeout   fallback
    floor_guard      5 s        20 s              deny a Bash command whose text names .plainvoice or
                                                  that runs inside it; ask about one that names pv with
                                                  waive or approve; deny a Write or Edit of a piece's
                                                  audit record; allow the rest
    draft_check      45 s       60 s              no context
    session_context  20 s       30 s              no context
"""

import datetime
import json
import os
import select
import signal
import sys
import time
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


_RAW = [None]  # stdin as read by run, so the child reads the same bytes


def read_raw():
    if _RAW[0] is None:
        _RAW[0] = sys.stdin.buffer.read()
    return _RAW[0]


def parse_input(raw):
    """The hook input object from raw bytes. Raises ValueError when it is not a JSON object."""
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("hook input is not a JSON object")
    return data


def read_input():
    """The hook input object from stdin. Raises ValueError when it is not a JSON object."""
    raw = read_raw().decode("utf-8")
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


DEADLINE_ENV = "PLAINVOICE_HOOK_DEADLINE"


def shorter_deadline(deadline, env=None):
    """The deadline, or the one in PLAINVOICE_HOOK_DEADLINE when that is shorter. It can never grow."""
    env = os.environ if env is None else env
    try:
        v = float(env.get(DEADLINE_ENV, ""))
    except ValueError:
        return deadline
    if deadline is None or not v > 0:
        return deadline
    return min(deadline, v)


class Expired(Exception):
    """The hook did not finish within its deadline."""


def process_started():
    """The time.monotonic() at which this process started, from /proc/self/stat, or None off Linux."""
    try:
        with open("/proc/self/stat", "rb") as fh:
            stat = fh.read()
        ticks = int(stat[stat.rindex(b")") + 2:].split()[19])  # field 22, starttime, counted after comm
        age = time.clock_gettime(time.CLOCK_BOOTTIME) - ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, AttributeError):
        return None
    return time.monotonic() - age if 0 <= age < 600 else None


def _fallback_text(fallback, data, why):
    if fallback is None or data is None:
        return None
    try:
        obj = fallback(data, why)
    except Exception as exc:  # noqa: BLE001 (a broken fallback prints nothing, like the old fail open)
        log_error("fallback", exc)
        return None
    return None if obj is None else json.dumps(obj)


def run(hook, main, deadline=None, fallback=None, started=None):
    """Run main() under a hard deadline and exit 0 whatever happens.

    fallback(data, why) returns the object to print when main() fails or
    runs past deadline seconds, or None to print nothing. why is "timeout"
    or "error". It must be cheap and use only the standard library.
    started is the time.monotonic() the hook script began at. The earlier
    of it and process_started() is used, so the interpreter start and the
    imports count against the deadline too. The parent leaves with
    os._exit once its answer is written, so tearing the interpreter down
    costs nothing on the way out.
    """
    try:
        raw = read_raw()
        try:
            data = parse_input(raw)
        except ValueError:
            data = None
        deadline = shorter_deadline(deadline)
        if deadline is None or not hasattr(os, "fork"):
            _run_here(hook, main)
            sys.exit(0)
        began = [t for t in (started, process_started()) if t is not None]
        left = deadline - (time.monotonic() - min(began)) if began else deadline
        out, status = _run_child(hook, main, max(left, 0.05))
        if status == "ok":
            if out:
                sys.stdout.buffer.write(out)
                sys.stdout.flush()
        else:
            if status == "timeout":
                log_error(hook, Expired("no answer within %g seconds" % deadline))
            text = _fallback_text(fallback, data, status)
            if text:
                sys.stdout.write(text)
                sys.stdout.flush()
    except SystemExit:
        pass
    except BaseException as exc:  # noqa: B036 (fail open on anything, KeyboardInterrupt included)
        log_error(hook, exc)
    try:
        sys.stdout.flush()
    except BaseException:  # noqa: B036
        pass
    os._exit(0)


def _run_here(hook, main):
    try:
        main()
    except SystemExit:
        pass
    except BaseException as exc:  # noqa: B036
        log_error(hook, exc)


def _run_child(hook, main, deadline):
    """(what the child printed, "ok", "error" or "timeout")."""
    end = time.monotonic() + deadline
    sys.stdout.flush()
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:  # the child
        code = 0
        try:
            os.close(r)
            os.dup2(w, 1)
            os.close(w)
            main()
            sys.stdout.flush()
        except SystemExit as e:
            code = 0 if e.code in (None, 0) else 3
        except BaseException as exc:  # noqa: B036
            log_error(hook, exc)
            code = 3
        finally:
            try:
                sys.stdout.flush()
            except BaseException:  # noqa: B036
                code = 3
            os._exit(code)
    os.close(w)
    chunks = []
    timed_out = False
    try:
        while True:
            left = end - time.monotonic()
            if left <= 0:
                timed_out = True
                break
            ready, _, _ = select.select([r], [], [], left)
            if not ready:
                timed_out = True
                break
            b = os.read(r, 65536)
            if not b:
                break
            chunks.append(b)
    finally:
        os.close(r)
    if timed_out:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
        os.waitpid(pid, 0)
        return b"", "timeout"
    left = max(0.0, end - time.monotonic())
    # The child closed its output. It has little left to do, but bound the wait anyway.
    while True:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done:
            break
        if time.monotonic() > end:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            return b"", "timeout"
        time.sleep(min(0.005, left or 0.005))
    ok = os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0
    return b"".join(chunks), "ok" if ok else "error"
