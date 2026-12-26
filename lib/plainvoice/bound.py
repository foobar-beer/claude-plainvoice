"""Time limits for everything pv reads and the worker process that holds them.

pv cannot prove that every pattern it runs is linear. Some are not even
pv's own (a voice rule is the author's regular expression), so the pv
command line never does its work in the process the user started. What the limits guarantee:

1. Every pv command runs in a worker process. The process the user started
   watches it and stops it limits.command_seconds (default 60) after the
   pv launcher began, plus GRACE seconds for the worker to finish its own
   report. pv then prints one line naming what was being read (with the
   file and the line when they are known). It exits 1 for a check-like
   command (pv check, pv voice validate) once it had read the file it
   checks. It exits 2 for any other or when it never got that file. A command
   never exits 0 after the read of its own input (the draft, the file it
   was given) ran out of time or failed. A corpus file of the voice is
   different (point 2). It is left out with a warning and the command
   keeps the exit code of what it did read, so pv check can exit 0.
2. Each read inside a command (a draft, a corpus file, an eval item) may take
   limits.check_seconds (default 20) or what is left of the command, if that
   is less. At that point the worker interrupts itself and keeps what the
   read had finished: a draft gets a U-TIMEOUT block finding with the
   findings of the detectors that were done, a corpus file is left out of
   the habits with a note. A command that reads a list of corpus files
   gives each one what read_budget allows and leaves the rest out with a
   note once the command is nearly spent, so it still finishes in time.
   The interrupt lands when the interpreter next checks for signals. The
   regex engine checks every few thousand steps and Python code between
   bytecodes, but a long C call that never checks would not see it, so the
   watching process also stops the worker GRACE seconds after any read's
   limit. The report then comes from the watching process and holds the
   findings the worker had sent.
3. The worker dies with the process that started it. On Linux the kernel
   kills it when that process dies (PR_SET_PDEATHSIG). Where there is no
   such link but there is fork (macOS, the BSDs), the worker forks a small
   sentinel process that kills it as soon as the pipe from its parent
   closes, so a worker inside a long C call dies with its parent there too.
   On every platform the worker looks at its parent at least once every
   TICK seconds, ends when the pipe from its parent closes and stops itself
   2 * GRACE seconds after its whole budget no matter what it is doing
   (faulthandler's watchdog, which needs no interpreter lock). On Windows,
   which has neither the link nor fork, a worker that holds the interpreter
   in one C call when its parent is killed outright therefore runs on until
   limits.command_seconds plus 2 * GRACE seconds. A parent that is told to
   stop (Ctrl-C, a terminate signal) still ends its worker at once.
4. Outside the command line, check.check_text_bounded runs a read in a
   worker of its own under the same rules, so a library caller gets the
   bound too.

The worker is a fork of this process where the platform can fork and this
process runs no other thread, else a fresh interpreter started as
"python -m plainvoice._worker". Either way it takes its job as one JSON line
and answers in JSON lines. PV_WORKER=subprocess forces the second kind.
PV_WORKER=subprocess,thread-timer,no-pdeathsig also swaps the signal timer
for a thread and leaves out the kernel link, so a test can run the paths
other platforms take on this machine (the sentinel of point 3 included).
Adding no-sentinel leaves the sentinel out too, as on Windows.
"""

import faulthandler
import gc
import json
import mmap
import os
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

GRACE = 1.0
TICK = 1.0
COMMAND_SECONDS = 60
COMMAND_SECONDS_RANGE = (5, 600)
MAX_MESSAGE = 8 << 20  # the longest JSON line the watching process accepts
OUT_CHUNK = 1 << 16  # the worker sends standard output in pieces of about this size
EXIT_ORPHAN = 70  # the worker found its parent gone
EXIT_CRASH = 71  # the worker's own code failed outside any command
RECORD_SIZE = 64

LIB = str(Path(__file__).resolve().parents[1])


def flags():
    return {f.strip() for f in os.environ.get("PV_WORKER", "").split(",") if f.strip()}


class Stopped(BaseException):
    """A limit ran out.

    A BaseException, so an `except Exception` in reading code cannot swallow
    it. kind is "read" for one read's own limit and "command" for the
    command's. line is the line the reader had reached, 0 when unknown.
    """

    kind = "stopped"

    def __init__(self, seconds, label=None, line=0, token=None):
        super().__init__(seconds, label, line)
        self.seconds = seconds
        self.label = label
        self.line = line
        self.token = token

    def where(self):
        return describe(self.label, self.line)

    def message(self):
        if self.kind == "command":
            return "the command ran out of its %s seconds (limits.command_seconds)%s" % (
                _num(self.seconds), (" while reading " + self.where()) if self.label else "")
        return "could not read %s in %s seconds (limits.check_seconds)" % (self.where(), _num(self.seconds))


class ReadTimeout(Stopped):
    kind = "read"


class CommandTimeout(Stopped):
    kind = "command"


def _num(x):
    return "%g" % x


def describe(label, line=0):
    """The thing being read, with its line when known."""
    if not label:
        return "the input"
    return "%s at line %d" % (label, line) if line else label


# The worker side --------------------------------------------------------

_W = None  # the worker's state, set only inside a worker process


def in_worker():
    return _W is not None


def _deadline(job):
    """This worker's deadline on its own clock.

    The job carries the deadline and the moment it was sent on the watching
    process's monotonic clock. A fork shares that clock. So does a fresh
    interpreter on Linux, macOS and Windows, so the deadline is used as it
    is and the worker's own start-up counts against the command. On a
    clock that turns out to differ the worker counts from now instead.
    """
    now = time.monotonic()
    sent, at = job.get("sent"), job.get("deadline")
    if sent is not None and at is not None and sent <= now <= sent + 30:
        return at
    return now + job["seconds"] - (job.get("spent") or 0)


class _State:
    def __init__(self, emit, seconds, check_seconds, parent, record, timer, deadline=None):
        self.emit = emit
        self.started = time.monotonic()
        self.seconds = seconds
        self.deadline = self.started + seconds if deadline is None else deadline
        self.check_seconds = check_seconds
        self.parent = parent
        self.record = record
        self.stack = []  # (token, deadline, seconds, label) of the reads in progress, outermost first
        self.quiet = 0
        self.expired = False
        self.failures = []
        self.left_out = []
        self.timer = timer

    def next_fire(self, now):
        at = min([self.deadline, now + TICK] + [d for _, d, _, _ in self.stack])
        # A limit that already fired is not fired again at once, so the exception can unwind first.
        return max(at - now, 0.25 if at <= now else 0.001)

    def arm(self):
        self.timer.set(self.next_fire(time.monotonic()))


def line_now():
    from . import segment
    p = segment.PROGRESS
    return p[0] if p is not None else 0


def _set_line(n):
    from . import segment
    if segment.PROGRESS is not None:
        segment.PROGRESS[0] = n


class quiet:
    """A stretch the timer must not interrupt, such as writing one message to the parent."""

    def __enter__(self):
        if _W is not None:
            _W.quiet += 1

    def __exit__(self, *exc):
        if _W is not None:
            _W.quiet -= 1
        return False


def _fire():
    w = _W
    if w is None:
        return
    if hasattr(os, "getppid") and os.name == "posix" and os.getppid() != w.parent:
        os._exit(EXIT_ORPHAN)
    if w.quiet:
        w.timer.set(0.005)
        return
    now = time.monotonic()
    label = w.stack[-1][3] if w.stack else None
    if now >= w.deadline:
        w.expired = True
        w.timer.set(TICK)
        raise CommandTimeout(w.seconds, label, line_now() if w.stack else 0)
    for tok, d, sec, lab in w.stack:
        if now >= d:
            w.timer.set(0.25)
            raise ReadTimeout(sec, lab, line_now(), tok)
    w.arm()


class _SignalTimer:
    """ITIMER_REAL, whose handler runs in the main thread wherever the interpreter next checks for signals."""

    def __init__(self):
        signal.signal(signal.SIGALRM, lambda s, f: _fire())

    def set(self, delay):
        signal.setitimer(signal.ITIMER_REAL, delay)


class _ThreadTimer:
    """A thread that interrupts the main thread, for a platform without setitimer.

    The thread needs the interpreter lock to fire, which a regular
    expression holds until it returns, so a stuck regex is left to the
    watching process. Python code is interrupted as with the signal timer.
    """

    def __init__(self):
        import _thread
        self._interrupt = _thread.interrupt_main
        self.cv = threading.Condition()
        self.at = None
        self.fired = False
        signal.signal(signal.SIGINT, self._on_sigint)
        threading.Thread(target=self._run, name="pv-timer", daemon=True).start()

    def _on_sigint(self, signum, frame):
        if not self.fired:
            raise KeyboardInterrupt
        self.fired = False
        _fire()

    def set(self, delay):
        with self.cv:
            self.at = time.monotonic() + delay
            self.cv.notify()

    def _run(self):
        while True:
            with self.cv:
                while True:
                    left = None if self.at is None else self.at - time.monotonic()
                    if left is not None and left <= 0:
                        break
                    self.cv.wait(left)
                self.at = None
            self.fired = True
            self._interrupt(signal.SIGINT)


class Read:
    """One read under its limit.

    with Read("corpus file a.md") as r: ...  runs the body under
    limits.check_seconds (or seconds) and what is left of the command. When
    the read's own limit runs out the body stops, the with block ends
    normally and r.timed_out is True, with r.line the line the reader had
    reached. The command's limit is not caught here; it stops the command.
    Outside a worker a Read does nothing (check.check_text_bounded gives a
    library caller a worker of its own).

    mark is a path for the watching process to write when this read cannot
    be stopped and the worker has to be killed for it (see write_mark), so
    the next command can leave the input out instead of dying on it again.
    """

    def __init__(self, label, seconds=None, mark=None):
        self.label = label
        self.seconds = seconds
        self.mark = mark
        self.timed_out = False
        self.line = 0
        self.token = None

    def __enter__(self):
        w = _W
        if w is None:
            return self
        with quiet():
            if self.seconds is None:
                self.seconds = w.check_seconds
            if w.expired:
                raise CommandTimeout(w.seconds, self.label, 0)
            self.token = object()
            w.stack.append((self.token, time.monotonic() + self.seconds, self.seconds, self.label))
            _set_line(0)
            msg = {"t": "read", "label": self.label, "seconds": self.seconds, "at": time.monotonic()}
            if self.mark:
                msg["mark"] = str(self.mark)
            w.emit(msg)
            w.arm()
        return self

    def within(self):
        """'in N seconds', or 'in the N seconds the command had left' for a read cut short by the command."""
        w = _W
        if w is not None and self.seconds < w.check_seconds:
            return "in the %.1f seconds the command had left" % self.seconds
        return "in %s seconds" % _num(self.seconds)

    def __exit__(self, et, ev, tb):
        w = _W
        if w is None or self.token is None:
            return False
        with quiet():
            line = line_now()
            while w.stack and w.stack[-1][0] is not self.token:
                w.stack.pop()
            if w.stack:
                w.stack.pop()
            w.emit({"t": "read-end"})
            if not w.expired:
                w.arm()
        if isinstance(ev, ReadTimeout) and ev.token is self.token:
            self.timed_out = True
            self.line = ev.line or line
            return True
        if isinstance(ev, MemoryError) and not hasattr(ev, "pv_label"):
            # The innermost read names what pv was reading when memory ran out (see cli.dispatch).
            try:
                ev.pv_label, ev.pv_line = self.label, line
            except AttributeError:
                pass
        return False

    def stop_message(self):
        return "could not read %s in %s seconds" % (describe(self.label, self.line), _num(self.seconds))


def run_read(label, fn, *args, **kw):
    """fn(*args, **kw) as one read. When the read runs out of time the command stops with a ReadTimeout."""
    r = Read(label)
    with r:
        return fn(*args, **kw)
    raise ReadTimeout(r.seconds, r.label, r.line)


def read_budget(reserve=None):
    """The seconds the next of several reads may take, or None outside a worker.

    That is limits.check_seconds, or less when the command is nearly spent.
    reserve seconds of the command are kept back for what it does after its
    reads, by default a quarter of limits.command_seconds and never more
    than limits.check_seconds. 0 means the reads must stop here; a command
    that reads a list of corpus files leaves the rest out and says so.
    """
    w = _W
    if w is None:
        return None
    if reserve is None:
        reserve = min(w.check_seconds, w.seconds / 4)
    left = w.deadline - time.monotonic() - reserve
    return max(0.0, min(w.check_seconds, left))


def command_seconds():
    """limits.command_seconds of the command this worker runs, or None outside a worker."""
    return _W.seconds if _W is not None else None


def check_limit():
    """limits.check_seconds of the command this worker runs, or None outside a worker."""
    return _W.check_seconds if _W is not None else None


def emit(message):
    """Send one message to the watching process. Outside a worker it goes nowhere."""
    if _W is not None:
        _W.emit(message)


def note_failure(message):
    """Record that a read in this command ran out of time or failed, so the command cannot exit 0."""
    if _W is not None:
        _W.failures.append(message)


def failures():
    return list(_W.failures) if _W is not None else []


def note_left_out(message):
    """Record that the command left an input out (a corpus file it could not read), said once as a warning.

    Unlike note_failure this does not change the exit code. What the command
    reports holds for what it did read. The warning says what it left out.
    """
    if _W is not None and message not in _W.left_out:
        _W.left_out.append(message)


def left_out():
    return list(_W.left_out) if _W is not None else []


MARK_DAYS = 1


def write_mark(path, label, seconds):
    """Record at path that the read of label could not be stopped in seconds and its worker was killed."""
    tmp = "%s.%d.tmp" % (path, os.getpid())
    try:
        os.makedirs(os.path.dirname(str(path)) or ".", exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"label": label, "seconds": seconds, "at": time.time()}, fh)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def read_mark(path):
    """The record write_mark left at path when it is less than MARK_DAYS old, else None."""
    try:
        with open(path, encoding="utf-8") as fh:
            m = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(m, dict) or not isinstance(m.get("at"), (int, float)) or isinstance(m["at"], bool):
        return None
    # A mark from the future (a clock set back, a copied home directory) is as stale as an old one.
    return m if 0 <= time.time() - m["at"] < MARK_DAYS * 86400 else None


def _die_with_parent(parent, fl):
    """Ask the kernel to kill this process when its parent dies (Linux), then check the parent is still there.

    Returns True when the kernel took the request.
    """
    linked = False
    if sys.platform.startswith("linux") and "no-pdeathsig" not in fl:
        try:
            import ctypes
            libc = ctypes.CDLL(None, use_errno=True)
            linked = libc.prctl(1, signal.SIGKILL, 0, 0, 0) == 0  # PR_SET_PDEATHSIG
        except (OSError, AttributeError):
            pass
    if os.name == "posix" and os.getppid() != parent:
        os._exit(EXIT_ORPHAN)
    return linked


_SENTINEL = []  # the write end of the pipe the sentinel watches, held open until this worker ends


def _sentinel(life_fd, out_fd):
    """Fork a process that kills this worker when the pipe from its parent closes, where fork exists.

    It stands in for the kernel link on a system without one (see point 3
    of this module's docstring). The worker's own lifeline is a thread, which
    cannot run while a long C call holds the interpreter. The sentinel is a
    process of its own and never needs that lock. It ends as soon as the
    worker does, because then the pipe from the worker closes too. Call it
    while this process runs no other thread.
    """
    if not hasattr(os, "fork") or life_fd is None:
        return
    r, w = os.pipe()
    worker = os.getpid()
    try:
        pid = os.fork()
    except OSError:
        os.close(r)
        os.close(w)
        return
    if pid:
        os.close(r)
        _SENTINEL.append(w)
        return
    try:
        import select
        signal.signal(signal.SIGINT, signal.SIG_IGN)  # it lives exactly as long as the worker
        os.close(w)
        os.close(out_fd)  # the watching process must see the worker's output end when the worker ends
        while True:
            ready = select.select([life_fd, r], [], [])[0]
            if r in ready:
                break  # the worker ended
            if not os.read(life_fd, 4096):
                if os.getppid() == worker:
                    os.kill(worker, signal.SIGKILL)
                break
    except BaseException:  # noqa: BLE001, the sentinel never runs anything of the worker's
        pass
    finally:
        os._exit(0)


def _lifeline(fd):
    """End the worker when the pipe from its parent closes."""
    def run():
        try:
            while os.read(fd, 4096):
                pass
        except OSError:
            pass
        os._exit(EXIT_ORPHAN)
    threading.Thread(target=run, name="pv-lifeline", daemon=True).start()


def _emitter(fd):
    lock = threading.Lock()

    def emit(obj):
        data = (json.dumps(obj, separators=(",", ":")) + "\n").encode("ascii")
        with quiet(), lock:
            view = memoryview(data)
            try:
                while view:
                    view = view[os.write(fd, view):]
            except OSError:
                os._exit(EXIT_ORPHAN)
    return emit


class _Stream:
    """sys.stdout or sys.stderr inside a worker, which sends its text to the parent as messages."""

    encoding = "utf-8"
    errors = "strict"

    def __init__(self, emit, kind, buffered):
        self.emit = emit
        self.kind = kind
        self.buffered = buffered
        self.parts = []
        self.size = 0

    def write(self, s):
        if not isinstance(s, str):
            raise TypeError("write() argument must be str, not %s" % type(s).__name__)
        self.parts.append(s)
        self.size += len(s)
        if not self.buffered or self.size >= OUT_CHUNK:
            self.flush()
        return len(s)

    def flush(self):
        if not self.parts:
            return
        text = "".join(self.parts)
        self.parts, self.size = [], 0
        for k in range(0, len(text), OUT_CHUNK):
            self.emit({"t": self.kind, "s": text[k:k + OUT_CHUNK]})

    def isatty(self):
        return False

    def writable(self):
        return True


def serve(job, out_fd, life_fd, record=None):
    """Run one job in this worker process and end it. Never returns."""
    global _W
    code = EXIT_CRASH
    try:
        fl = set(job.get("flags") or ())
        if not _die_with_parent(job["parent"], fl) and "no-sentinel" not in fl:
            _sentinel(life_fd, out_fd)
        devnull = open(os.devnull, "w")
        deadline = _deadline(job)
        faulthandler.dump_traceback_later(max(0.0, deadline - time.monotonic()) + 2 * GRACE, exit=True,
                                          file=devnull)
        if life_fd is not None:
            _lifeline(life_fd)
        emit = _emitter(out_fd)
        if hasattr(signal, "SIGINT") and "thread-timer" not in fl:
            signal.signal(signal.SIGINT, signal.SIG_DFL)
        use_thread = "thread-timer" in fl or not hasattr(signal, "setitimer")
        timer = _ThreadTimer() if use_thread else _SignalTimer()
        from . import check, segment
        if record is None and job.get("record_fd") is not None:
            record = _open_record_fd(job["record_fd"])
        elif record is None and job.get("record"):
            record = _open_record(job["record"])
        if record is not None:
            segment.PROGRESS = memoryview(record).cast("i")
        check.DEFAULT_BOUNDED = True
        _W = _State(emit, job["seconds"], job["check_seconds"], job["parent"], record, timer, deadline)
        out = _Stream(emit, "out", True)
        sys.stdout, sys.stderr = out, _Stream(emit, "err", False)
        _W.arm()
        try:
            if job["kind"] == "command":
                from . import cli
                result = cli.run_in_worker(job)
            elif job["kind"] == "check":
                result = check.serve_check(job, emit)
            else:
                raise ValueError("unknown job kind %r" % job["kind"])
        except Stopped as s:
            # A limit that reached the top of a job with no handler of its own.
            with quiet():
                emit({"t": "stopped", "kind": s.kind, "message": s.message(), "label": s.label, "line": s.line,
                      "seconds": s.seconds})
            result = 2
        except BaseException:  # noqa: BLE001, reported to the parent, never raised past this point
            with quiet():
                emit({"t": "crash", "trace": traceback.format_exc()})
            result = 2
        with quiet():
            out.flush()
            emit({"t": "exit", "code": result})
        code = 0
    except BaseException:  # noqa: BLE001
        code = EXIT_CRASH
    finally:
        os._exit(code)


def _open_record(path):
    with open(path, "r+b") as fh:
        return mmap.mmap(fh.fileno(), RECORD_SIZE)


def _open_record_fd(fd):
    try:
        return mmap.mmap(fd, RECORD_SIZE)
    finally:
        os.close(fd)


RECORD_PREFIX = "pv-read-"
RECORD_DAYS = 1


def _make_record(fork):
    """(record, path, fd): the memory the reader writes its line into, shared with the watching process.

    A fork shares anonymous memory, so no file is made. A fresh interpreter
    on a POSIX system gets the descriptor of a file that is unlinked at once,
    so nothing is left behind however pv ends. Elsewhere the reader opens
    the file by name. The watching process removes it when the command ends
    and sweep_records removes the ones a killed pv left.
    """
    sweep_records()
    if fork:
        return mmap.mmap(-1, RECORD_SIZE), None, None
    fd, path = tempfile.mkstemp(prefix=RECORD_PREFIX)
    try:
        os.write(fd, b"\0" * RECORD_SIZE)
        record = mmap.mmap(fd, RECORD_SIZE)
    except BaseException:
        os.close(fd)
        os.unlink(path)
        raise
    if os.name == "posix":
        os.unlink(path)
        return record, None, fd
    os.close(fd)
    return record, path, None


def sweep_records(now=None, force=False):
    """Remove this user's record files more than RECORD_DAYS old, which only a killed pv left.

    The temporary directory can hold many thousands of entries, so the sweep
    runs once a day, as the time of a stamp file beside them says.
    """
    now = time.time() if now is None else now
    cutoff = now - RECORD_DAYS * 86400
    stamp = os.path.join(tempfile.gettempdir(), "pv-reads-swept-%s" % (os.getuid() if hasattr(os, "getuid") else 0))
    try:
        if not force and os.stat(stamp).st_mtime >= cutoff:
            return
    except OSError:
        pass
    try:
        with open(stamp, "a"):
            pass
        os.utime(stamp, (now, now))
    except OSError:
        pass
    try:
        with os.scandir(tempfile.gettempdir()) as it:
            for e in it:
                if e.name.startswith(RECORD_PREFIX):
                    try:
                        st = e.stat(follow_symlinks=False)
                        mine = not hasattr(os, "getuid") or st.st_uid == os.getuid()
                        if st.st_mtime < cutoff and mine and e.is_file(follow_symlinks=False):
                            os.unlink(e.path)
                    except OSError:
                        pass
    except OSError:
        pass


# The watching side -------------------------------------------------------

class Outcome:
    """How a worker ended.

    how is "exit" (it sent its exit message), "timeout" (it was stopped at a
    limit), "crash" (it died or ended without a result) or "flood" (it sent
    more than the watching process accepts). For "timeout", stop holds the
    Stopped that describes the limit. signal is the signal that ended the
    process, or None.
    """

    def __init__(self):
        self.how = None
        self.code = None
        self.stop = None
        self.signal = None
        self.status = None
        self.label = None
        self.line = 0
        self.trace = None
        self.stopped_msg = None

    def crash_message(self):
        what = ("signal %d" % self.signal) if self.signal else ("exit status %s" % self.status)
        where = (" while reading " + describe(self.label, self.line)) if self.label else ""
        return "pv's reader stopped unexpectedly (%s)%s" % (what, where)


class _Signalled(BaseException):
    def __init__(self, signum):
        super().__init__(signum)
        self.signum = signum


def forks():
    """True when the next worker is a fork of this process rather than a fresh interpreter."""
    return hasattr(os, "fork") and "subprocess" not in flags() and threading.active_count() == 1


class _Child:
    def __init__(self, job, record_path, record, record_fd=None, fork=None):
        self.pid = None
        self.proc = None
        self.returncode = None
        if forks() if fork is None else fork:
            self._fork(job, record)
        else:
            self._spawn(job, record_path, record_fd)

    def _fork(self, job, record):
        r, w = os.pipe()
        life_r, life_w = os.pipe()
        for s in (sys.stdout, sys.stderr):
            try:
                s.flush()
            except (OSError, ValueError, AttributeError):
                pass
        # Frozen objects are left alone by the collector, so the child neither walks nor copies this
        # process's heap when it collects.
        frozen = hasattr(gc, "freeze")
        if frozen:
            gc.freeze()
        try:
            pid = os.fork()
        except BaseException:
            if frozen:
                gc.unfreeze()
            raise
        if pid == 0:
            try:
                os.close(r)
                os.close(life_w)
                serve(job, w, life_r, record)
            finally:
                os._exit(EXIT_CRASH)
        if frozen:
            gc.unfreeze()
        os.close(w)
        os.close(life_r)
        self.pid, self.out_fd, self.life_fd = pid, r, life_w

    def _spawn(self, job, record_path, record_fd=None):
        if not sys.executable:
            raise RuntimeError("pv cannot find its Python interpreter to start a reader")
        env = dict(os.environ)
        env["PYTHONPATH"] = LIB + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        wire = dict(job)
        wire.pop("args", None)
        if record_fd is not None:
            wire["record_fd"] = record_fd
        else:
            wire["record"] = record_path
        self.proc = subprocess.Popen([sys.executable, "-m", "plainvoice._worker"], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, env=env, close_fds=True,
                                     pass_fds=(record_fd,) if record_fd is not None else ())
        self.out_fd = self.proc.stdout.fileno()
        try:
            self.proc.stdin.write((json.dumps(wire) + "\n").encode("ascii"))
            self.proc.stdin.flush()
        except OSError:
            pass  # it died at once; its exit status says how
        self.life_fd = None

    def kill(self):
        try:
            if self.proc is not None:
                self.proc.kill()
            else:
                os.kill(self.pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass

    def wait(self, timeout=None):
        """(signal, exit status) once the process has ended, or None if it is still running after timeout."""
        if self.returncode is not None:
            return self.returncode
        if self.proc is not None:
            try:
                rc = self.proc.wait(timeout)
            except subprocess.TimeoutExpired:
                return None
            self.returncode = (-rc, None) if rc < 0 else (None, rc)
            return self.returncode
        end = None if timeout is None else time.monotonic() + timeout
        while True:
            pid, status = os.waitpid(self.pid, 0 if end is None else os.WNOHANG)
            if pid:
                if os.WIFSIGNALED(status):
                    self.returncode = (os.WTERMSIG(status), None)
                else:
                    self.returncode = (None, os.WEXITSTATUS(status) if os.WIFEXITED(status) else status)
                return self.returncode
            if time.monotonic() >= end:
                return None
            time.sleep(0.005)

    def close(self):
        for fd in (self.life_fd,) if self.proc is None else ():
            try:
                os.close(fd)
            except OSError:
                pass
        if self.proc is None:
            try:
                os.close(self.out_fd)
            except OSError:
                pass
        else:
            for f in (self.proc.stdin, self.proc.stdout):
                try:
                    f.close()
                except OSError:
                    pass


def _reader(fd, q):
    try:
        while True:
            chunk = os.read(fd, 1 << 16)
            q.put(chunk)
            if not chunk:
                return
    except OSError:
        q.put(b"")


def run_job(job, on_message, seconds, check_seconds, signals=False, started=None):
    """Run job in a worker and watch it. Returns an Outcome.

    on_message(msg) gets every message other than the ones that run the
    watch (read, read-end, stopped, crash, exit). seconds is the job's whole
    budget, counted from started (time.monotonic(), now by default; the pv
    launcher passes the moment it began, so the interpreter's start-up
    counts too). signals installs handlers that stop the worker when this
    process gets SIGTERM or SIGHUP, then lets the signal end this process as
    usual; the CLI asks for that, a library caller does not.
    """
    job = dict(job)
    if started is None:
        started = time.monotonic()
    job.update(seconds=seconds, check_seconds=check_seconds, parent=os.getpid(), flags=sorted(flags()),
               deadline=started + seconds, sent=time.monotonic(), spent=time.monotonic() - started)
    fork = forks()
    record, record_path, record_fd = _make_record(fork)
    view = memoryview(record).cast("i")
    out = Outcome()
    old = {}
    child = None
    try:
        if signals and threading.current_thread() is threading.main_thread():
            for name in ("SIGTERM", "SIGHUP"):
                s = getattr(signal, name, None)
                if s is not None:
                    old[s] = signal.signal(s, _raise_signalled)
        child = _Child(job, record_path, record, record_fd, fork)
        if record_fd is not None:
            os.close(record_fd)  # the reader has its own copy now
            record_fd = None
        q = queue.Queue()
        t = threading.Thread(target=_reader, args=(child.out_fd, q), name="pv-watch", daemon=True)
        t.start()
        _watch(child, q, on_message, out, started + seconds, seconds, view)
        if out.how in ("timeout", "flood"):
            child.kill()
            ended = child.wait()
        else:
            ended = child.wait(GRACE)
            if ended is None:
                child.kill()
                ended = child.wait()
            if out.how is None:
                out.how = "crash"
        out.signal, out.status = ended
        t.join(GRACE)
        if out.how == "crash" and not out.line:
            out.line = view[0]
        return out
    except _Signalled as s:
        if child is not None:
            child.kill()
            child.wait()
        for k, v in old.items():
            signal.signal(k, v)
        old = {}
        signal.signal(s.signum, signal.SIG_DFL)
        os.kill(os.getpid(), s.signum)
        raise SystemExit(128 + s.signum)
    finally:
        if child is not None:
            if child.wait(0) is None:
                child.kill()
                child.wait()
            child.close()
        for k, v in old.items():
            signal.signal(k, v)
        view.release()
        record.close()
        if record_fd is not None:
            os.close(record_fd)
        if record_path is not None:
            try:
                os.unlink(record_path)
            except OSError:
                pass


def _raise_signalled(signum, frame):
    raise _Signalled(signum)


def _watch(child, q, on_message, out, deadline, seconds, view):
    reads = []  # (label, seconds, started) of the reads the worker has open
    buf = bytearray()
    while True:
        now = time.monotonic()
        limit = deadline + GRACE
        for _, sec, st, _ in reads:
            limit = min(limit, st + sec + GRACE)
        if now >= limit:
            late = [r for r in reads if r[2] + r[1] + GRACE <= now]
            if now >= deadline + GRACE or not late:
                out.stop = CommandTimeout(seconds, reads[-1][0] if reads else None, view[0] if reads else 0)
            else:
                out.stop = ReadTimeout(late[0][1], late[0][0], view[0])
                if late[0][3]:
                    # The worker could not stop this read itself, so it is killed. The mark comes first.
                    write_mark(late[0][3], late[0][0], late[0][1])
            out.how = "timeout"
            out.label, out.line = out.stop.label, out.stop.line
            return
        try:
            chunk = q.get(timeout=limit - now)
        except queue.Empty:
            continue
        if not chunk:
            return
        buf += chunk
        start = 0
        while True:
            nl = buf.find(b"\n", start)
            if nl < 0:
                break
            msg = json.loads(bytes(buf[start:nl]))
            start = nl + 1
            t = msg.get("t")
            if t == "read":
                # The worker's own clock says when the read began, unless that clock is not this one.
                got = time.monotonic()
                at = msg.get("at")
                reads.append((msg["label"], msg["seconds"], at if at is not None and got - 30 <= at <= got else got,
                              msg.get("mark")))
                out.label, out.line = msg["label"], 0
            elif t == "read-end":
                if reads:
                    reads.pop()
                out.label = reads[-1][0] if reads else None
            elif t == "exit":
                out.how, out.code = "exit", msg["code"]
                return
            elif t == "stopped":
                out.stopped_msg = msg
            elif t == "crash":
                out.trace = msg["trace"]
            else:
                on_message(msg)
        del buf[:start]
        if len(buf) > MAX_MESSAGE:
            out.how = "flood"
            return
