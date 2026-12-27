"""Plumbing shared by the plainvoice hooks.

A hook reads one JSON object on stdin and prints at most one JSON object on
stdout. One line about any internal error goes to hook-errors.log in the
plainvoice cache so a silent failure can still be found.

Every hook has a hard limit of its own, well under the timeout the harness
gives it. The work runs in a forked child. The child may spend CPU seconds
of compute and the whole hook WALL seconds of wall time, counted from the
moment the process started as /proc gives it, so the interpreter start and
the imports count too. When the child goes over either limit, or fails,
the parent kills it and prints the hook's fallback instead. The fallback is
worked out from the raw input with plain string tests, so nothing the child
gets stuck on can stop it. Its words say that the check did not run.
A harness timeout would let the tool call go ahead unguarded.

Why two limits. A check costs about the same CPU at any load, while its
wall time grows with the load of the machine (at a load of 60 on 14 cores a
tenth of a second of CPU can take two seconds). A wall limit alone either
refuses honest commands on a busy machine or waits too long on an idle one.
The CPU limit stops a check that is really stuck. The wall limit only keeps
the answer inside the harness timeout.

    hook             CPU    wall   harness   fallback
    floor_guard      6 s    16 s   20 s      deny a Bash command whose text names .plainvoice or that
                                             runs inside it; ask about one that names pv with waive or
                                             approve; deny a Write or Edit of a piece's audit record or
                                             of new text the floor screen cannot clear; otherwise say the
                                             check did not finish
    record_check     8 s    16 s   20 s      the record report without the gate's answer
    draft_check      50 s   55 s   60 s      say the check of the draft did not finish
    session_context  15 s   25 s   30 s      say the note could not be built, with any record report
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


def visible(text):
    """text with every character that does not print written as its escape. A newline stays."""
    if text.isprintable():
        return text
    return "".join(c if c.isprintable() or c == "\n" else c.encode("unicode_escape").decode("ascii") for c in text)


def emit(obj):
    sys.stdout.write(json.dumps(obj))
    sys.stdout.flush()


def emit_context(event, text, notice=None):
    """Context for the model. notice, when given, is shown to the author too (systemMessage)."""
    obj = {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}
    if notice:
        obj["systemMessage"] = notice
    emit(obj)


def context_object(event, text, notice=None):
    obj = {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}
    if notice:
        obj["systemMessage"] = notice
    return obj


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


def child_cpu(pid):
    """CPU seconds a process has used so far (user and system), from /proc, or None off Linux."""
    try:
        with open("/proc/%d/stat" % pid, "rb") as fh:
            raw = fh.read()
        rest = raw[raw.rindex(b")") + 2:].split()
        return (int(rest[11]) + int(rest[12])) / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        return None


_PREPARED = [None]  # what prepare returned, for main in the child and for the fallback


def prepared():
    return _PREPARED[0]


def _fallback_text(fallback, data, why):
    if fallback is None:
        return None
    try:
        obj = fallback(data, why)
    except Exception as exc:  # noqa: BLE001 (a broken fallback prints nothing, like the old fail open)
        log_error("fallback", exc)
        return None
    return None if obj is None else json.dumps(obj)


def run(hook, main, deadline=None, fallback=None, started=None, cpu=None, prepare=None):
    """Run main() under hard limits and exit 0 whatever happens.

    deadline is the wall limit in seconds for the whole hook and cpu the CPU
    limit for main, which runs in a forked child. fallback(data, why)
    returns the object to print when main() fails or goes over a limit, or
    None to print nothing. why is "timeout" or "error". It must be cheap
    and use only the standard library. prepare(data), when given, runs in
    the parent before the fork, so its work is done whatever happens to the
    child. What it returns is prepared(). started is the time.monotonic()
    the hook script began at. The earlier of it and process_started() is
    used, so the interpreter start and the imports count against the wall
    limit too. The parent leaves with os._exit once its answer is written,
    so tearing the interpreter down costs nothing on the way out.
    """
    try:
        # Input that is not a JSON object ends here: logged below, nothing printed, exit 0.
        data = parse_input(read_raw())
        deadline = shorter_deadline(deadline)
        cpu = shorter_deadline(cpu)
        if prepare is not None:
            try:
                _PREPARED[0] = prepare(data)
            except Exception as exc:  # noqa: BLE001 (the check itself still runs)
                log_error(hook, exc)
        if deadline is None or not hasattr(os, "fork"):
            _run_here(hook, main)
            sys.exit(0)
        began = [t for t in (started, process_started()) if t is not None]
        left = deadline - (time.monotonic() - min(began)) if began else deadline
        out, status = _run_child(hook, main, max(left, 0.05), cpu)
        if status == "ok":
            if out:
                sys.stdout.buffer.write(out)
                sys.stdout.flush()
        else:
            if status == "timeout":
                log_error(hook, Expired("no answer within %g seconds of CPU or %g of wall time" % (
                    cpu if cpu is not None else deadline, deadline)))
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


POLL = 0.05  # how often the parent looks at the child's CPU time


def _run_child(hook, main, deadline, cpu=None):
    """(what the child printed, "ok", "error" or "timeout").

    The child is stopped after deadline seconds of wall time or cpu seconds
    of its own CPU time, whichever comes first.
    """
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
            ready, _, _ = select.select([r], [], [], min(left, POLL) if cpu is not None else left)
            if not ready:
                used = child_cpu(pid) if cpu is not None else None
                if used is not None and used > cpu:
                    timed_out = True
                    break
                continue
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
