"""pv's work directory and the --out option.

A skill asks pv for a pack or a listing and gives it to a reader as a file. pv writes that file itself, so no
shell redirect is needed. Packs, listings and the artifacts readers write back live in a work directory pv owns
inside the project, .plainvoice/work/<slug>-<UTC timestamp>/. pv work new makes one and prints its path, pv
work list shows them and pv work prune removes the old ones.

--out takes a path under .plainvoice/work or anywhere outside .plainvoice. The rest of .plainvoice holds what pv
records (briefs, artifacts, logs, the voice), which nothing but pv writes.
"""

import argparse
import datetime
import io
import os
import re
import shutil
import sys
from pathlib import Path

from .safetext import printable
from .voice import PvError, atomic_write

# Every command that prints a pack or a listing takes --out.
OUT_COMMANDS = (
    ("voice", "show"), ("voice", "metrics"), ("corpus", "list"), ("rule", "list"), ("dials", "show"), ("segment",), ("metrics",),
    ("check",), ("piece", "list"), ("piece", "length"), ("brief", "render"),
    ("brief", "show"), ("audit", "status"), ("findings",), ("gate",), ("pack", "writer"), ("pack", "reader"),
    ("work", "list"),
)
RE_WORK_NAME = re.compile(r"(?P<slug>[a-z0-9][a-z0-9-]*)-(?P<at>\d{8}T\d{6}Z)(?:-(?P<n>\d+))?")
STAMP = "%Y%m%dT%H%M%SZ"


def project():
    from . import piece as PC
    return Path(PC.project_dir())


def plainvoice_dir(root=None):
    return Path(root or project()) / ".plainvoice"


def work_root(root=None):
    return plainvoice_dir(root) / "work"


def out_path(value, root=None):
    """The --out path, resolved, or PvError when pv may not write it: inside .plainvoice but outside its work
    directory, a directory, or under a directory that does not exist."""
    root = Path(root or project()).resolve()
    pvdir, work = plainvoice_dir(root).resolve(), work_root(root).resolve()
    p = Path(value)
    p = (p if p.is_absolute() else Path.cwd() / p)
    try:
        parent = p.parent.resolve(strict=True)
    except (OSError, RuntimeError):
        raise PvError("--out %s names a directory that does not exist; pv work new --piece <slug> makes one "
                      "under %s" % (printable(value), work))
    target = parent / p.name
    if target.is_dir():
        raise PvError("--out %s is a directory; give a file name" % printable(value))
    if target.is_symlink():
        raise PvError("--out %s is a symlink; give the path of the file itself" % printable(value))
    inside = lambda d: target == d or d in target.parents
    if inside(pvdir) and not inside(work):
        raise PvError("--out %s is inside %s, which holds what pv records. pv writes a pack or a listing under %s "
                      "or outside .plainvoice" % (printable(value), pvdir, work))
    return target


def add_out_options(parser):
    """--out PATH on every command of OUT_COMMANDS."""
    for path in OUT_COMMANDS:
        sp = _subparser(parser, path)
        if sp is not None and not any("--out" in a.option_strings for a in sp._actions):
            sp.add_argument("--out", metavar="PATH", help="write the output to this file instead of stdout; a path "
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
    target = out_path(args.out)
    real, buf = sys.stdout, io.StringIO()
    sys.stdout = buf
    try:
        code = func(args) or 0
    finally:
        sys.stdout = real
    text = buf.getvalue()
    try:
        atomic_write(target, text.encode("utf-8", "surrogatepass"))
    except OSError as e:
        raise PvError("cannot write %s (%s)" % (target, e.strerror or e))
    real.write("wrote %s (%d lines)\n" % (target, text.count("\n")))
    return code


# pv work --------------------------------------------------------------------------------------------------

def work_dirs(root=None):
    """(path, slug, created) for each directory of the work root that pv named, oldest first."""
    base = work_root(root)
    out = []
    if not base.is_dir():
        return out
    for d in base.iterdir():
        m = RE_WORK_NAME.fullmatch(d.name)
        if not m or d.is_symlink() or not d.is_dir():
            continue
        at = datetime.datetime.strptime(m.group("at"), STAMP).replace(tzinfo=datetime.timezone.utc)
        out.append((d, m.group("slug"), at))
    return sorted(out, key=lambda x: (x[2], x[0].name))


def cmd_work_new(args):
    from . import piece as PC
    piece = PC.get_piece(args.piece)
    base = work_root(piece.root)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime(STAMP)
    base.mkdir(parents=True, exist_ok=True)
    for n in range(1, 1000):
        d = base / ("%s-%s%s" % (piece.slug, stamp, "" if n == 1 else "-%d" % n))
        try:
            d.mkdir()
        except FileExistsError:
            continue
        print(d)
        return 0
    raise PvError("cannot make a work directory for %s under %s" % (piece.slug, base))


def cmd_work_list(args):
    now = datetime.datetime.now(datetime.timezone.utc)
    rows = work_dirs()
    for d, slug, at in rows:
        files = sum(1 for _ in d.rglob("*") if _.is_file())
        age = (now - at).total_seconds() / 86400
        print("%s  piece %s, %.1f days old, %d file%s" % (d, slug, age, files, "" if files == 1 else "s"))
    print("%d work director%s under %s" % (len(rows), "y" if len(rows) == 1 else "ies", work_root()))
    return 0


def cmd_work_prune(args):
    if args.older_than < 0:
        raise PvError("--older-than takes a number of days, 0 or more")
    now = datetime.datetime.now(datetime.timezone.utc)
    gone = []
    for d, slug, at in work_dirs():
        if (now - at).total_seconds() >= args.older_than * 86400:
            shutil.rmtree(d)
            gone.append(d)
    for d in gone:
        print("removed %s" % d)
    print("removed %d work director%s older than %g days; %d left" % (
        len(gone), "y" if len(gone) == 1 else "ies", args.older_than, len(work_dirs())))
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
    a.add_argument("--older-than", required=True, type=float, metavar="DAYS")
    a.set_defaults(func=cmd_work_prune)
