"""pv's work directory and the --out option.

A skill asks pv for a pack or a listing and gives it to a reader as a file. pv writes that file itself, so no
shell redirect is needed. Packs, listings and the artifacts readers write back live in a work directory pv owns
inside the project, .plainvoice/work/<slug>-<UTC timestamp>/. pv work new makes one, writes its marker file and
prints its path. pv work list shows them and pv work prune removes the old ones pv made.

--out never writes over a file, except inside a work directory pv made. It refuses a path inside any .plainvoice
directory other than this project's work directory. It also refuses a voice home, a .git directory and a work
directory reached through a symlink.
"""

import argparse
import datetime
import io
import json
import math
import os
import re
import shutil
import stat
import sys
from pathlib import Path

from .safetext import RE_UNPRINTABLE, printable
from .voice import PvError, resolve_path

# Every command that prints a pack or a listing takes --out.
OUT_COMMANDS = (
    ("voice", "show"), ("voice", "metrics"), ("corpus", "list"), ("rule", "list"), ("dials", "show"), ("segment",),
    ("metrics",), ("check",), ("piece", "list"), ("piece", "length"), ("brief", "render"), ("brief", "show"),
    ("audit", "status"), ("findings",), ("gate",), ("pack", "writer"), ("pack", "reader"), ("work", "list"),
)
RE_WORK_NAME = re.compile(r"(?P<slug>[a-z0-9][a-z0-9-]*?)-(?P<at>\d{8}T\d{6}Z)(?:-(?P<n>\d+))?")
STAMP = "%Y%m%dT%H%M%SZ"
# The file pv work new writes in each directory it makes. pv work prune removes only a directory holding it.
MARKER = ".pv-work.json"
SCHEMA_MARKER = "plainvoice.work.v1"


def project():
    from . import piece as PC
    return Path(PC.project_dir())


def plainvoice_dir(root=None):
    return Path(root or project()) / ".plainvoice"


def work_root(root=None):
    return plainvoice_dir(root) / "work"


def escaped(text):
    """A path for one line of output: each control or invisible character written as <U+XXXX>."""
    return RE_UNPRINTABLE.sub(lambda m: "<U+%04X>" % ord(m.group(0)), str(text))


def _inside(path, base):
    return path == base or base in path.parents


def _stamp(text):
    try:
        return datetime.datetime.strptime(text, STAMP).replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return None


def work_root_problem(root=None):
    """Why pv does not use the work root of a project, or None. A symlinked .plainvoice or work directory could
    lead anywhere, so pv neither writes into it nor removes from it."""
    pv, base = plainvoice_dir(root), work_root(root)
    for d in (pv, base):
        if os.path.islink(d):
            return "%s is a symlink, which pv does not follow" % escaped(d)
    return None


def named_dir(d, root=None):
    """(slug, created) when d is a directory pv work new made in this project's work root, else (None, why)."""
    from . import piece as PC
    d = Path(d)
    m = RE_WORK_NAME.fullmatch(d.name)
    if not m:
        return None, "its name is not <piece>-<UTC time>"
    at = _stamp(m.group("at"))
    if at is None:
        return None, "its name holds no valid UTC time"
    try:
        st = os.lstat(d)
    except OSError:
        return None, "it does not exist"
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return None, "it is a symlink or not a directory"
    if not PC.Piece(Path(root or project()), m.group("slug")).exists():
        return None, "no piece %s exists" % m.group("slug")
    mk = d / MARKER
    try:
        mst = os.lstat(mk)
        doc = json.loads(mk.read_text(encoding="utf-8")) if stat.S_ISREG(mst.st_mode) else None
    except (OSError, ValueError):
        doc = None
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_MARKER or doc.get("piece") != m.group("slug"):
        return None, "pv work new did not make it (it holds no %s)" % MARKER
    return (m.group("slug"), at), None


def work_dir_of(path, root=None):
    """The pv-made work directory a path lies in, by its lexical and its real location, or None."""
    root = Path(root or project())
    if work_root_problem(root):
        return None
    base = Path(os.path.abspath(work_root(root)))
    p = Path(os.path.abspath(path))
    if not _inside(p, base) or p == base:
        return None
    rel = p.relative_to(base).parts
    # No component from the work root down to the path may be a symlink.
    cur = base
    for part in rel[:-1]:
        cur = cur / part
        if os.path.islink(cur):
            return None
    d = base / rel[0]
    if len(rel) < 2 or named_dir(d, root)[0] is None:
        return None
    if not _inside(Path(os.path.realpath(p.parent)), Path(os.path.realpath(d))):
        return None
    return d


def voice_homes():
    """Every place a voice may live for this session: PLAINVOICE_HOME, the resolved voice and the default."""
    out = []
    for p in (os.environ.get("PLAINVOICE_HOME"), resolve_path(),
              Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "plainvoice"):
        if p:
            out.append(Path(os.path.realpath(os.path.expanduser(str(p)))))
    return out


def out_path(value, root=None):
    """(target, replace) for --out, or PvError when pv may not write there. replace is True only inside a work
    directory pv made, where a file pv wrote before may be written again."""
    if not isinstance(value, str) or not value.strip():
        raise PvError("--out takes a file path; it is empty")
    root = Path(root or project())
    work = Path(os.path.realpath(work_root(root)))
    p = Path(os.path.abspath(value))
    if p.name in ("", ".", ".."):
        raise PvError("--out %s names a directory; give a file name" % escaped(value))
    parent = Path(os.path.realpath(p.parent))
    if not parent.is_dir():
        raise PvError("--out %s names a directory that does not exist; pv work new --piece <slug> makes one "
                      "under %s" % (escaped(value), escaped(work_root(root))))
    target = parent / p.name
    lexical_in_work = _inside(p, Path(os.path.abspath(work_root(root))))
    why = work_root_problem(root)
    if why and (lexical_in_work or _inside(parent, work)):
        raise PvError("--out %s: %s" % (escaped(value), why))
    if lexical_in_work:
        cur = Path(os.path.abspath(work_root(root)))
        for part in p.parent.relative_to(cur).parts if p.parent != cur else ():
            cur = cur / part
            if os.path.islink(cur):
                raise PvError("--out %s passes through %s, a symlink inside the work directory, which pv does not "
                              "follow" % (escaped(value), escaped(cur)))
    in_work = _inside(parent, work) and not why
    if ".plainvoice" in parent.parts and not in_work:
        raise PvError("--out %s is inside a .plainvoice directory, which holds what pv records. pv writes a pack or a "
                      "listing under %s or outside .plainvoice" % (escaped(value), escaped(work_root(root))))
    if ".git" in parent.parts:
        raise PvError("--out %s is inside a .git directory; give a path outside it" % escaped(value))
    for home in voice_homes():
        if _inside(parent, home) or _inside(target, home):
            raise PvError("--out %s is inside the voice at %s, which only pv voice commands change"
                          % (escaped(value), escaped(home)))
    replace = in_work and work_dir_of(target, root) is not None
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        st = None
    if st is not None:
        if stat.S_ISDIR(st.st_mode):
            raise PvError("--out %s is a directory; give a file name" % escaped(value))
        if stat.S_ISLNK(st.st_mode):
            raise PvError("--out %s is a symlink; give the path of a new file" % escaped(value))
        if not replace:
            raise PvError("--out %s already exists; pv writes over a file only inside a work directory it made "
                          "(pv work new), so give a new name" % escaped(value))
        if not stat.S_ISREG(st.st_mode):
            raise PvError("--out %s is not a regular file" % escaped(value))
    return target, replace


def write_out(target, data, replace):
    """Write data to a new file, never following a symlink. Inside a work directory pv made, an existing file is
    replaced through a new file and a rename, so a reader never sees half of it."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    path = target
    if replace and os.path.lexists(target):
        path = target.with_name(".%s.%d.tmp" % (target.name, os.getpid()))
    try:
        fd = os.open(path, flags, 0o644)
    except FileExistsError:
        raise PvError("--out %s already exists; give a new name" % escaped(target))
    except OSError as e:
        raise PvError("cannot write %s (%s)" % (escaped(target), e.strerror or e))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if path != target:
            os.replace(path, target)
    except BaseException:
        if path != target and os.path.lexists(path):
            os.unlink(path)
        raise


def add_out_options(parser):
    """--out PATH on every command of OUT_COMMANDS."""
    for path in OUT_COMMANDS:
        sp = _subparser(parser, path)
        if sp is not None and not any("--out" in a.option_strings for a in sp._actions):
            sp.add_argument("--out", metavar="PATH", help="write the output to a new file instead of stdout; a path "
                                                          "under .plainvoice/work or outside .plainvoice")
            sp.set_defaults(_pv_out=True)


def _subparser(parser, path):
    for name in path:
        sub = next((a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)
        if sub is None or name not in sub.choices:
            return None
        parser = sub.choices[name]
    return parser


def run_with_out(func, args):
    """Run a command with its stdout captured into the --out file. The file is written when the command returns,
    whatever its exit code (a failed gate is a listing too); on an error nothing is written."""
    target, replace = out_path(args.out)
    real, buf = sys.stdout, io.StringIO()
    sys.stdout = buf
    try:
        code = func(args) or 0
    finally:
        sys.stdout = real
    text = buf.getvalue()
    write_out(target, text.encode("utf-8", "surrogatepass"), replace)
    real.write("wrote %s (%d lines)\n" % (escaped(target), text.count("\n")))
    return code


# pv work --------------------------------------------------------------------------------------------------

def scan_work(root=None):
    """(made, other, bad_time): the directories pv work new made, oldest first, as (path, slug, created); the
    names of the other directories; the names of those named like a work directory whose time does not parse."""
    base = work_root(root)
    made, other, bad = [], [], []
    if work_root_problem(root) or not base.is_dir():
        return made, other, bad
    for d in sorted(base.iterdir()):
        got, why = named_dir(d, root)
        if got:
            made.append((d, got[0], got[1]))
        elif why == "its name holds no valid UTC time":
            bad.append(d.name)
        elif d.is_dir() or d.is_symlink():
            other.append(d.name)
    made.sort(key=lambda x: (x[2], x[0].name))
    return made, other, bad


def _skipped_lines(other, bad):
    out = []
    if bad:
        out.append("skipped %d director%s whose name holds no valid UTC time: %s" % (
            len(bad), "y" if len(bad) == 1 else "ies", ", ".join(escaped(x) for x in bad[:6])
            + (" and more" if len(bad) > 6 else "")))
    if other:
        out.append("left alone %d entr%s pv work new did not make: %s" % (
            len(other), "y" if len(other) == 1 else "ies", ", ".join(escaped(x) for x in other[:6])
            + (" and more" if len(other) > 6 else "")))
    return out


def cmd_work_new(args):
    from . import piece as PC
    piece = PC.get_piece(args.piece)
    why = work_root_problem(piece.root)
    if why:
        raise PvError("cannot make a work directory: %s" % why)
    base = work_root(piece.root)
    now = datetime.datetime.now(datetime.timezone.utc)
    stamp = now.strftime(STAMP)
    base.mkdir(parents=True, exist_ok=True)
    for n in range(1, 1000):
        d = base / ("%s-%s%s" % (piece.slug, stamp, "" if n == 1 else "-%d" % n))
        try:
            d.mkdir()
        except FileExistsError:
            continue
        write_out(d / MARKER, (json.dumps({"schema": SCHEMA_MARKER, "piece": piece.slug,
                                           "created": now.strftime("%Y-%m-%dT%H:%M:%SZ")}) + "\n").encode(), False)
        print(escaped(d))
        return 0
    raise PvError("cannot make a work directory for %s under %s" % (piece.slug, escaped(base)))


def cmd_work_list(args):
    why = work_root_problem()
    if why:
        print("pv lists no work directory: %s" % why)
        return 0
    now = datetime.datetime.now(datetime.timezone.utc)
    made, other, bad = scan_work()
    for d, slug, at in made:
        files = sum(1 for f in d.rglob("*") if f.is_file() and f.name != MARKER)
        age = (now - at).total_seconds() / 86400
        print("%s  piece %s, %.1f days old, %d file%s" % (escaped(d), slug, age, files, "" if files == 1 else "s"))
    for line in _skipped_lines(other, bad):
        print(line)
    print("%d work director%s under %s" % (len(made), "y" if len(made) == 1 else "ies", escaped(work_root())))
    return 0


def days(value):
    """--older-than: a finite number of days, 0 or more."""
    try:
        v = float(value)
    except ValueError:
        v = float("nan")
    if not math.isfinite(v) or v < 0:
        raise argparse.ArgumentTypeError("takes a number of days, 0 or more (not %s)" % printable(value, 40))
    return v


def cmd_work_prune(args):
    why = work_root_problem()
    if why:
        raise PvError("pv prunes no work directory: %s" % why)
    now = datetime.datetime.now(datetime.timezone.utc)
    made, other, bad = scan_work()
    gone = []
    for d, slug, at in made:
        if (now - at).total_seconds() >= args.older_than * 86400:
            shutil.rmtree(d)
            gone.append(d)
    for d in gone:
        print("removed %s" % escaped(d))
    for line in _skipped_lines(other, bad):
        print(line)
    print("removed %d work director%s older than %g day%s; %d left" % (
        len(gone), "y" if len(gone) == 1 else "ies", args.older_than, "" if args.older_than == 1 else "s",
        len(made) - len(gone)))
    return 0


def register_cli(sub):
    p = sub.add_parser("work", help="pv's work directory for packs, listings and reader artifacts")
    ws = p.add_subparsers(dest="work_cmd", metavar="<subcommand>")
    ws.required = True
    a = ws.add_parser("new", help="make a work directory for a piece and print its path")
    a.add_argument("--piece", required=True, metavar="SLUG")
    a.set_defaults(func=cmd_work_new)
    a = ws.add_parser("list", help="the work directories, oldest first")
    a.set_defaults(func=cmd_work_list)
    a = ws.add_parser("prune", help="remove the work directories older than a number of days")
    a.add_argument("--older-than", required=True, type=days, metavar="DAYS")
    a.set_defaults(func=cmd_work_prune)
