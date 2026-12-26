"""Seeing every change to the .plainvoice tree that pv did not make, however the command was spelled.

The record guard in bashguard reads a command before it runs and refuses
the writes it can see. No reading of shell text can see them all (zsh
forms, globs, names built at run time, scripts, whole-tree git commands).
So the outcome is watched as well.

Before every Bash call the PreToolUse hook takes a snapshot of each watched
.plainvoice tree and stores it outside the project, in the plainvoice cache,
under the call's tool_use_id (begin_call). After the call the PostToolUse
hook takes another and compares the two (end_call). A change is reported to
the model and to the author. It names the files that changed, the command
that ran and what the gate says now. Nothing is restored, since a branch switch or a
checkout changes a tracked record legitimately. The report says so when
every changed file now matches the last commit. The one call whose changes
pass without a word is a plain pv command the guard read and allowed. Even
then it passes only when the change is one pv makes (log.jsonl grows by appending, audit
artifacts and waivers.json are written, no record file goes away).

Every snapshot is also stored as the last one this machine saw. A change
between two calls (a background process, another shell, pv run by the
author in a terminal) is reported at the next Bash call and at the start
of the next session (compare_last).

A snapshot lists every entry of the tree with its type, mode, size, times
and inode. Each file also gets a sha256. A hash is reused while the stat
fields stay the same, so a steady tree costs one stat per entry. Past
HASH_BUDGET bytes hashed in one snapshot a file keeps its stat fields only.
Any stat change then counts as a change. The walk takes the pieces
before the voice and stops at MAX_ENTRIES entries, so a tree larger than
that is watched only in part (the snapshot says it is not complete). A file
whose bytes stay the same is not a change, so touch and a rewrite of the
same content are not reported.

What this does not promise. A command that changes the tree and puts it
back before the snapshot after it is not seen. Neither is a change to the
watch files in the cache themselves. A tree outside the session's project
and the working directory is not watched. The gate is what binds the
record. It honors only files whose bytes match what pv recorded in
log.jsonl, so a damaged record fails the gate whether or not it is
reported. This module only makes sure the author hears of it at once.

Standard library only, so the hooks can run it before anything else loads.
"""

import hashlib
import json
import os
import re
import stat
import subprocess
import time
from pathlib import Path

WATCH_DIR = "watch"
TREE = ".plainvoice"
MAX_ENTRIES = 20000
HASH_BUDGET = 64 * 1024 * 1024
RECORD_NAMES = ("audits", "log.jsonl", "waivers.json")
CALL_SECONDS = 24 * 3600  # call files older than this are left by a call that never finished
GIT_SECONDS = 3
MAX_LISTED = 8
SNAPSHOT_VERSION = 1


# Where the watch lives --------------------------------------------------------------

def cache_dir(env=None):
    env = os.environ if env is None else env
    if env.get("PLAINVOICE_CACHE"):
        return Path(env["PLAINVOICE_CACHE"]).expanduser()
    base = env.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base).expanduser() / "plainvoice"


def watched_roots(cwd=None, env=None):
    """The project directories whose .plainvoice tree is watched: the session's project and the one cwd is in."""
    env = os.environ if env is None else env
    out = []
    starts = []
    if env.get("CLAUDE_PROJECT_DIR"):
        starts.append((env["CLAUDE_PROJECT_DIR"], False))
    if isinstance(cwd, str) and cwd:
        starts.append((cwd, True))
    for start, walk_up in starts:
        try:
            d = os.path.realpath(start)
        except (OSError, ValueError):
            continue
        while True:
            # A tree that is gone still counts while the watch remembers it, so its removal is reported.
            if os.path.lexists(os.path.join(d, TREE)) or _state_file(d, env).exists():
                if d not in out:
                    out.append(d)
                break
            parent = os.path.dirname(d)
            if not walk_up or parent == d:
                break
            d = parent
    return out


def _key(root):
    return hashlib.sha256(root.encode("utf-8", "surrogateescape")).hexdigest()[:20]


def _state_dir(root, env=None):
    return cache_dir(env) / WATCH_DIR / _key(root)


def _state_file(root, env=None):
    return _state_dir(root, env) / "last.json"


def _call_file(root, call_id, env=None):
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(call_id or "none"))[:120]
    return _state_dir(root, env) / "calls" / (safe + ".json")


# Snapshots -------------------------------------------------------------------------

def snapshot(root, prev=None):
    """Every entry of root/.plainvoice as rel path -> [kind, mode, size, mtime_ns, ctime_ns, inode, digest].

    kind is f, d, l (its digest is the link target) or o for anything else.
    prev is an earlier snapshot whose digests are reused for unchanged stats.
    """
    old = (prev or {}).get("entries") or {}
    entries, complete, budget = {}, True, [HASH_BUDGET]
    stack = [TREE]
    while stack:
        rel = stack.pop()
        full = os.path.join(root, rel)
        try:
            st = os.lstat(full)
        except OSError:
            continue
        if len(entries) >= MAX_ENTRIES:
            complete = False
            break
        mode = stat.S_IMODE(st.st_mode)
        sig = [st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino]
        if stat.S_ISDIR(st.st_mode):
            entries[rel] = ["d", mode, 0, 0, 0, st.st_ino, None]
            try:
                names = sorted(os.listdir(full), reverse=True)
            except OSError:
                entries[rel][6] = "unreadable"
                continue
            stack.extend(rel + "/" + n for n in names)
        elif stat.S_ISLNK(st.st_mode):
            try:
                target = os.readlink(full)
            except OSError:
                target = None
            entries[rel] = ["l", mode] + sig + [target]
        elif stat.S_ISREG(st.st_mode):
            digest = None
            was = old.get(rel)
            if was and was[0] == "f" and was[2:6] == sig and was[6]:
                digest = was[6]
            elif st.st_size <= budget[0]:
                digest = _sha256(full)
                budget[0] -= st.st_size
            else:
                complete = False
            entries[rel] = ["f", mode] + sig + [digest]
        else:
            entries[rel] = ["o", mode] + sig + [None]
    return {"version": SNAPSHOT_VERSION, "root": root, "taken": time.time(), "complete": complete,
            "entries": entries}


def _sha256(path):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                h.update(block)
    except OSError:
        return None
    return h.hexdigest()


def _prefix_sha256(path, size):
    h = hashlib.sha256()
    left = size
    try:
        with open(path, "rb") as fh:
            while left > 0:
                block = fh.read(min(1 << 20, left))
                if not block:
                    return None
                h.update(block)
                left -= len(block)
    except OSError:
        return None
    return h.hexdigest()


# Comparing ------------------------------------------------------------------------

class Change:
    """One entry that differs between two snapshots. what is added, removed, appended, changed or mode."""

    __slots__ = ("rel", "what", "kind", "detail")

    def __init__(self, rel, what, kind, detail=""):
        self.rel, self.what, self.kind, self.detail = rel, what, kind, detail

    @property
    def piece(self):
        parts = self.rel.split("/")
        return parts[2] if len(parts) >= 3 and parts[1] == "pieces" else None

    @property
    def record(self):
        """True for the audit record of a piece (audits/, log.jsonl, a waivers.json), a piece or the tree."""
        parts = self.rel.split("/")
        if len(parts) <= 2:
            return parts[-1] in (TREE, "pieces")  # the tree itself, or the directory of every piece
        if parts[1] != "pieces":
            return False
        rest = parts[3:]
        if not rest:
            return self.what == "removed"  # a whole piece gone
        return rest[0] in RECORD_NAMES or rest[-1] == "waivers.json"

    def to_json(self):
        return [self.rel, self.what, self.kind, self.detail]

    @classmethod
    def from_json(cls, row):
        return cls(*row)


def compare(before, after, root=None):
    """The changes from snapshot before to snapshot after, in path order."""
    a = (before or {}).get("entries") or {}
    b = (after or {}).get("entries") or {}
    out = []
    for rel in sorted(set(a) | set(b)):
        x, y = a.get(rel), b.get(rel)
        if x is None:
            out.append(Change(rel, "added", y[0]))
            continue
        if y is None:
            out.append(Change(rel, "removed", x[0]))
            continue
        if x[0] != y[0]:
            out.append(Change(rel, "changed", y[0], "was a %s" % _KIND.get(x[0], "file")))
            continue
        kind = y[0]
        if kind == "d":
            if x[1] != y[1]:
                out.append(Change(rel, "mode", kind, "%o to %o" % (x[1], y[1])))
            continue
        if kind == "l":
            if x[6] != y[6]:
                out.append(Change(rel, "changed", kind, "now points to %s" % y[6]))
            continue
        same_stat = x[2:6] == y[2:6]
        if x[6] and y[6]:
            if x[6] != y[6]:
                out.append(_content_change(rel, x, y, root))
            elif x[1] != y[1]:
                out.append(Change(rel, "mode", kind, "%o to %o" % (x[1], y[1])))
        elif not same_stat or x[1] != y[1]:
            out.append(Change(rel, "changed", kind, "not compared byte for byte"))
    return out


_KIND = {"f": "file", "d": "directory", "l": "symlink", "o": "special file"}


def _content_change(rel, x, y, root):
    if root and y[2] > x[2] and rel.endswith(".jsonl"):
        if _prefix_sha256(os.path.join(root, rel), x[2]) == x[6]:
            return Change(rel, "appended", "f")
    return Change(rel, "changed", "f")


PV_SCRATCH = re.compile(r"(^|/)\.[^/]+\.tmp$")


def pv_could_make(c):
    """True for a change pv itself makes: a log appended, an artifact, waivers.json, a brief, a voice file."""
    parts = c.rel.split("/")
    if PV_SCRATCH.search(c.rel):
        return True  # an atomic write caught half way
    if len(parts) >= 2 and parts[1] == "voice":
        return True
    if len(parts) <= 3:
        return c.what == "added"  # the tree, pieces/ or a piece directory created by pv piece new
    if parts[1] != "pieces":
        return False
    rest = parts[3:]
    if rest == ["log.jsonl"]:
        return c.what in ("added", "appended")
    if c.what in ("removed", "mode"):
        return False
    return rest[0] in ("audits", "waivers.json", "brief.json", "piece.json") or rest[-1] == "waivers.json"


# Git --------------------------------------------------------------------------------

def head_match(root, changes, after):
    """(short HEAD sha, True) when every changed file now matches the last commit, else (sha or None, False)."""
    rels = [c.rel for c in changes if c.kind in ("f", "l")]
    if not rels or len(rels) != len(changes):
        return None, False
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    try:
        head = subprocess.run(["git", "-C", root, "rev-parse", "--verify", "-q", "HEAD"], capture_output=True,
                              timeout=GIT_SECONDS, env=env, stdin=subprocess.DEVNULL)
        if head.returncode != 0:
            return None, False
        tree = subprocess.run(["git", "-C", root, "ls-tree", "-r", "-z", "HEAD", "--", TREE], capture_output=True,
                              timeout=GIT_SECONDS, env=env, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None, False
    sha = head.stdout.decode("ascii", "replace").strip()[:7]
    if tree.returncode != 0:
        return sha, False
    blobs = {}
    for row in tree.stdout.split(b"\0"):
        if b"\t" in row:
            meta, path = row.split(b"\t", 1)
            blobs[path.decode("utf-8", "surrogateescape")] = meta.split()[2].decode("ascii")
    entries = (after or {}).get("entries") or {}
    for c in changes:
        now = entries.get(c.rel)
        if now is None:
            if c.rel in blobs:
                return sha, False
            continue
        want = blobs.get(c.rel)
        if want is None:
            return sha, False
        full = os.path.join(root, c.rel)
        try:
            data = os.readlink(full).encode("utf-8", "surrogateescape") if now[0] == "l" else Path(full).read_bytes()
        except OSError:
            return sha, False
        if hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() != want:
            return sha, False
    return sha, True


# State on disk ---------------------------------------------------------------------

def _write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(".%s.%d.tmp" % (path.name, os.getpid()))
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            obj = json.load(fh)
    except (OSError, ValueError):
        return None
    return obj if isinstance(obj, dict) else None


def load_last(root, env=None):
    snap = _read_json(_state_file(root, env))
    return snap if snap and snap.get("version") == SNAPSHOT_VERSION else None


def save_last(root, snap, env=None):
    _write_json(_state_file(root, env), snap)


def _prune_calls(root, env=None):
    d = _state_dir(root, env) / "calls"
    cut = time.time() - CALL_SECONDS
    try:
        for p in d.iterdir():
            try:
                if p.stat().st_mtime < cut:
                    p.unlink()
            except OSError:
                pass
    except OSError:
        pass


# The three moments ------------------------------------------------------------------

def compare_last(root, env=None):
    """(changes since the last snapshot, the new snapshot). The new snapshot becomes the last one."""
    last = load_last(root, env)
    snap = snapshot(root, last)
    changes = compare(last, snap, root) if last else []
    save_last(root, snap, env)
    return changes, snap


def begin_call(root, call_id, command, env=None):
    """Before a Bash call: snapshot the tree, note what changed since the last snapshot, store both."""
    last = load_last(root, env)
    snap = snapshot(root, last)
    between = [c for c in compare(last, snap, root) if c.record] if last else []
    _prune_calls(root, env)
    _write_json(_call_file(root, call_id, env), {"version": SNAPSHOT_VERSION, "id": call_id, "command": command,
                                                 "started": time.time(), "pv_only": False, "before": snap,
                                                 "between": [c.to_json() for c in between]})
    return between


def mark_plain_pv(root, call_id, env=None):
    """Note that the guard read this call as a plain pv command and allowed it."""
    path = _call_file(root, call_id, env)
    call = _read_json(path)
    if call is not None:
        call["pv_only"] = True
        _write_json(path, call)


class CallReport:
    """What one Bash call changed in one tree, for the PostToolUse hook."""

    def __init__(self, root, command, during, between, pv_only, after, known):
        self.root, self.command, self.during, self.between = root, command, during, between
        self.pv_only, self.after, self.known = pv_only, after, known

    @property
    def unexplained(self):
        if self.pv_only:
            return [c for c in self.during if not pv_could_make(c)]
        return list(self.during)

    def empty(self):
        return not self.unexplained and not self.between


def end_call(root, call_id, command=None, env=None):
    """After a Bash call: compare with the snapshot before it. The snapshot after becomes the last one."""
    path = _call_file(root, call_id, env)
    call = _read_json(path)
    known = call is not None and call.get("version") == SNAPSHOT_VERSION
    before = call["before"] if known else load_last(root, env)
    after = snapshot(root, before)
    during = compare(before, after, root) if before else []
    between = [Change.from_json(r) for r in call.get("between") or []] if known else []
    save_last(root, after, env)
    try:
        path.unlink()
    except OSError:
        pass
    return CallReport(root, (call or {}).get("command") or command, during, between,
                      bool(known and call.get("pv_only")), after, known)


# Words -------------------------------------------------------------------------------

_WHAT = {"added": "added", "removed": "removed", "changed": "changed", "mode": "permissions changed",
         "appended": "grew by appended lines, the earlier ones kept"}


def short_rel(rel, piece):
    if piece:
        pre = "%s/pieces/%s/" % (TREE, piece)
        if rel.startswith(pre):
            return rel[len(pre):]
    return rel


def describe(changes, limit=MAX_LISTED):
    """One phrase per change, grouped by piece: 'piece field-notes: log.jsonl removed, ...'."""
    groups = {}
    for c in changes:
        groups.setdefault(c.piece, []).append(c)
    parts = []
    for piece in sorted(groups, key=lambda p: (p is None, p or "")):
        items = groups[piece]
        shown = ["%s %s%s" % (short_rel(c.rel, piece), _WHAT.get(c.what, c.what),
                              (" (%s)" % c.detail) if c.detail else "") for c in items[:limit]]
        if len(items) > limit:
            shown.append("%d more" % (len(items) - limit))
        label = ("piece %s" % piece) if piece else "the .plainvoice tree"
        parts.append("%s: %s" % (label, ", ".join(shown)))
    return "; ".join(parts)


def pieces_of(changes):
    return sorted({c.piece for c in changes if c.piece})


def all_pieces_gone(changes):
    return any(c.rel in (TREE, TREE + "/pieces") and c.what == "removed" for c in changes)
