"""Whether the author saw a decision pv is about to record (pv waive and pv brief approve).

A waiver or an approval is the author's own decision, so pv records one only
when it can tell the author saw that exact decision. Either of two things
counts.

The author's own terminal. stdin is a terminal and no process above pv
belongs to a Claude Code session: none is the claude program and none has
CLAUDECODE=1 in its environment. A Bash tool call has no terminal (its
stdin is /dev/null). A pseudo terminal it opens with script or a pty module
still has the session above it. Commands typed with the ! prefix in Claude
Code run like a Bash call with no hook seeing them, so they count as
neither.

A ticket from the guard. When the plainvoice PreToolUse hook puts a Bash
command that runs pv waive or pv brief approve to the author, it writes a
ticket into the plainvoice cache before it answers ask. The ticket holds
the command as the prompt showed it, the finding, piece, draft and quote
exactly as pv's own parser reads that command, the project and an expiry
TICKET_SECONDS ahead. pv takes a ticket only when the shell running it is
that command (a process above pv started after the ticket and its command
line holds the command text), every field equals what pv parsed now and the
project is the same. A decision with no ticket, or one whose fields differ,
is refused, so the value pv records is the value the author was shown.
Each ticket records one decision and is spent on use. A command the guard
could not read gets a ticket with no fields. The author then approves the
command as written and pv takes one decision from it.

What this does not promise. A ticket is an ordinary file the user's
processes can write. The process checks read /proc, which another
process of the same user can arrange. So this keeps a model from making a
decision by accident, through a shortcut (a python subprocess, xargs, a
variable, a trap) or after the author said no. It does not stop deliberate
forgery by something with a shell. That case is still visible: every
decision lands in log.jsonl, the gate binds every file to it and the hooks
report any change to a piece's record made by a command other than a
plain pv command. Off Linux there is no /proc, so the terminal test reads
pv's own environment only and a ticket is matched on its fields alone.

This module uses the standard library only, because the hook writes
tickets with it before the rest of the library is loaded.
"""

import contextlib
import io
import json
import os
import secrets
import time
from pathlib import Path

TICKET_SECONDS = 900
TICKET_DIR = "tickets"
TICKET_VERSION = 1
MAX_TICKETS = 200
MAX_ANCESTORS = 64
# A process start time from /proc is only as exact as the boot time, which /proc/stat gives in whole seconds.
START_SLACK = 2.0
DECISIONS = ("waive", "approve")


class Refused(Exception):
    """pv may not record this decision. The message says why and what to do."""


# Where tickets live ---------------------------------------------------------------

def cache_dir(env=None):
    """The plainvoice cache, resolved the way plainvoice.voice.cache_dir does it."""
    env = os.environ if env is None else env
    if env.get("PLAINVOICE_CACHE"):
        return Path(env["PLAINVOICE_CACHE"]).expanduser()
    base = env.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base).expanduser() / "plainvoice"


def tickets_dir(env=None):
    return cache_dir(env) / TICKET_DIR


def project_root(cwd=None, env=None):
    """The project a command runs in, the way plainvoice.voice.project_root finds it."""
    env = os.environ if env is None else env
    if env.get("CLAUDE_PROJECT_DIR"):
        return Path(env["CLAUDE_PROJECT_DIR"])
    p = Path(cwd or os.getcwd()).resolve()
    for d in [p] + list(p.parents):
        if (d / ".plainvoice").is_dir() or (d / ".git").exists():
            return d
    return None


def _project_key(root):
    if root is None:
        return None
    try:
        return str(Path(root).resolve())
    except (OSError, ValueError):
        return str(root)


# What a decision is ---------------------------------------------------------------

def fields_of(args):
    """(kind, fields) of a parsed pv command line, or None when it is not a decision."""
    func = getattr(args, "func", None)
    name = getattr(func, "__name__", "")
    if name == "cmd_waive":
        return "waive", {"finding": args.finding, "quote": args.quote, "draft": args.draft}
    if name == "cmd_brief_approve":
        return "approve", {"piece": args.piece, "quote": args.quote}
    return None


def parse_decision(argv):
    """(kind, fields) of the decision pv would record for this argv, as its own parser reads it.

    None when the argv is no decision (another command, --help). Raises
    ValueError with argparse's message when pv would reject the arguments
    before it records anything.
    """
    from .cli import build_parser  # the same parser pv runs, so prefixes and the last of a repeated option count
    parser = build_parser()
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            args = parser.parse_args([str(a) for a in argv])
    except SystemExit as e:
        if e.code in (0, None):
            return None  # --help or --version: argparse prints and stops
        lines = [ln for ln in err.getvalue().splitlines() if ln.strip()]
        raise ValueError(lines[-1] if lines else "pv rejects these arguments")
    return fields_of(args)


# Writing a ticket -----------------------------------------------------------------

def write_ticket(command, kind, fields, cwd=None, env=None, session=None, tool_use_id=None, now=None):
    """Store a ticket for one decision the author is about to be asked about. Returns its path.

    kind is waive, approve or raw. raw has no fields: the guard could not
    read the command, so the author approves it as written.
    """
    if kind not in DECISIONS + ("raw",):
        raise ValueError("unknown decision kind %r" % kind)
    d = tickets_dir(env)
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    prune(env, now)
    t = time.time() if now is None else now
    ticket = {"version": TICKET_VERSION, "kind": kind, "command": command, "fields": fields,
              "project": _project_key(project_root(cwd, env)), "created": t, "expires": t + TICKET_SECONDS,
              "session": session, "tool_use_id": tool_use_id}
    path = d / ("%d-%s.json" % (int(t * 1000), secrets.token_hex(6)))
    tmp = path.with_suffix(".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(ticket, fh, ensure_ascii=False)
    os.replace(tmp, path)
    return path


def prune(env=None, now=None):
    """Remove expired tickets and leftovers. At most MAX_TICKETS are kept. Never raises."""
    t = time.time() if now is None else now
    try:
        entries = sorted(tickets_dir(env).iterdir())
    except OSError:
        return
    live = []
    for p in entries:
        try:
            if p.suffix == ".json":
                tk = _load(p)
                if tk is None or tk.get("expires", 0) < t:
                    p.unlink()
                else:
                    live.append(p)
            elif p.stat().st_mtime < t - TICKET_SECONDS:
                p.unlink()  # a half written or claimed ticket left by a process that died
        except OSError:
            continue
    for p in live[:max(0, len(live) - MAX_TICKETS)]:
        try:
            p.unlink()
        except OSError:
            pass


def _load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            tk = json.load(fh)
    except (OSError, ValueError):
        return None
    return tk if isinstance(tk, dict) and tk.get("version") == TICKET_VERSION else None


# The processes above pv -----------------------------------------------------------

def _boot_time():
    try:
        with open("/proc/stat", "rb") as fh:
            for line in fh:
                if line.startswith(b"btime "):
                    return float(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def _stat(pid):
    """(parent pid, start time in seconds since boot) of a process, or None."""
    try:
        with open("/proc/%d/stat" % pid, "rb") as fh:
            raw = fh.read()
        rest = raw[raw.rindex(b")") + 2:].split()
        return int(rest[1]), int(rest[19]) / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        return None


def _read(path):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return b""


class Proc:
    __slots__ = ("pid", "started", "argv", "comm", "claude")

    def __init__(self, pid, started, argv, comm, claude):
        self.pid, self.started, self.argv, self.comm, self.claude = pid, started, argv, comm, claude


def ancestors():
    """The processes above this one, nearest first, as Proc. Empty off Linux."""
    out = []
    if not os.path.isdir("/proc/self"):
        return out
    boot = _boot_time() or 0.0
    pid = os.getppid()
    seen = set()
    while pid > 1 and pid not in seen and len(out) < MAX_ANCESTORS:
        seen.add(pid)
        st = _stat(pid)
        if st is None:
            break
        ppid, since_boot = st
        argv = [a.decode("utf-8", "surrogateescape") for a in _read("/proc/%d/cmdline" % pid).split(b"\0") if a]
        comm = _read("/proc/%d/comm" % pid).decode("utf-8", "replace").strip()
        environ = _read("/proc/%d/environ" % pid)
        claude = comm == "claude" or b"\0CLAUDECODE=1\0" in b"\0" + environ + b"\0"
        out.append(Proc(pid, boot + since_boot, argv, comm, claude))
        pid = ppid
    return out


def under_claude(procs=None, env=None):
    """True when pv runs inside a Claude Code session: its own environment or a process above it says so."""
    env = os.environ if env is None else env
    if env.get("CLAUDECODE") == "1":
        return True
    return any(p.claude for p in (ancestors() if procs is None else procs))


def author_terminal(procs=None, env=None, stdin=None):
    """True when pv runs at a terminal of the author's own, outside any Claude Code session."""
    try:
        tty = os.isatty(0 if stdin is None else stdin)
    except (OSError, ValueError):
        tty = False
    return tty and not under_claude(procs, env)


def shell_quoted(command):
    """command inside the single quotes Claude Code wraps a Bash call in (eval '...')."""
    return command.replace("'", "'\"'\"'")


def runs_command(procs, command, since):
    """True when a process above pv, started at or after since, has command in its command line."""
    if not command:
        return False
    forms = (command, shell_quoted(command))
    for p in procs:
        if p.started + START_SLACK < since:
            continue
        for arg in p.argv:
            if any(f in arg for f in forms):
                return True
    return False


# Taking a ticket ------------------------------------------------------------------

def _shown(v):
    return "none" if v is None else '"%s"' % v


def _differences(want, got):
    out = []
    for k in sorted(set(want) | set(got)):
        if want.get(k) != got.get(k):
            out.append("%s %s where the author was shown %s" % (k, _shown(got.get(k)), _shown(want.get(k))))
    return out


ASK_PLAINLY = ("Run it as a plain Bash command of its own, written out in full (for example pv waive voice:v001 "
               "--quote \"the author's words\"), so the plainvoice guard puts it to the author, or ask the author "
               "to run it in a terminal of their own.")


def require(kind, fields, cwd=None, env=None, procs=None, stdin=None, now=None):
    """Return how the author saw this decision ("terminal" or "ticket"), or raise Refused.

    A matching ticket is spent: it is removed before the decision is
    written, so two processes cannot both use it.
    """
    env = os.environ if env is None else env
    procs = ancestors() if procs is None else procs
    if author_terminal(procs, env, stdin):
        return "terminal"
    t = time.time() if now is None else now
    what = "pv waive" if kind == "waive" else "pv brief approve"
    project = _project_key(project_root(cwd, env))
    on_proc = bool(procs) or os.path.isdir("/proc/self")
    expired, differ, elsewhere = [], [], []
    try:
        paths = sorted(tickets_dir(env).glob("*.json"))
    except OSError:
        paths = []
    for path in paths:
        tk = _load(path)
        if tk is None or tk.get("kind") not in (kind, "raw"):
            continue
        if on_proc and not runs_command(procs, tk.get("command"), tk.get("created", 0)):
            if tk.get("kind") == kind and tk.get("fields") == fields:
                elsewhere.append(tk)
            continue
        if tk.get("expires", 0) < t:
            expired.append(tk)
            continue
        if tk.get("project") != project:
            differ.append(["the project %s where the author was asked about %s" % (project, tk.get("project"))])
            continue
        if tk.get("kind") == kind and tk.get("fields") != fields:
            differ.append(_differences(tk.get("fields") or {}, fields))
            continue
        claimed = path.with_suffix(".claimed")
        try:
            os.rename(path, claimed)  # only one process wins the rename
        except OSError:
            continue
        try:
            os.unlink(claimed)
        except OSError:
            pass
        return "ticket"
    head = "%s records a decision only the author makes" % what
    if differ:
        raise Refused("%s. It is not the decision the author was asked about: pv read %s. The value pv records "
                      "must be the one the prompt showed. %s" % (head, "; ".join(differ[0]), ASK_PLAINLY))
    if expired:
        raise Refused("%s. The author was asked about it more than %d minutes ago, so that answer has run out. "
                      "Run the command again so the author is asked again." % (head, TICKET_SECONDS // 60))
    if elsewhere:
        raise Refused("%s. The author was asked about this decision for the command %s. This pv does not run "
                      "inside that command. Run the command the author was asked about, as it was written."
                      % (head, json.dumps(elsewhere[0].get("command"), ensure_ascii=False)[:300]))
    raise Refused("%s. pv cannot tell that the author saw this one, since it has no terminal of the author's own "
                  "and no prompt from the plainvoice guard for it. %s" % (head, ASK_PLAINLY))


__all__ = ["Refused", "require", "write_ticket", "parse_decision", "fields_of", "author_terminal", "under_claude",
           "project_root", "cache_dir", "tickets_dir", "prune", "TICKET_SECONDS"]

