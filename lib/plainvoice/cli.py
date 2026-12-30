"""The pv command line.

Each command group is a function that adds its subparsers. Later modules
(pieces, packs, the external reader) add their own groups by defining
register_cli(subparsers) and appearing in EXTENSIONS, so this file does not
need rewriting to grow.

Exit codes: 0 success, 1 a check found a block finding (or voice validate
found the store invalid), 2 a usage or runtime error. Every expected failure
is caught at this boundary and reported in one line; set PV_DEBUG=1 for the
traceback of an unexpected one.

Every command runs in a worker process under limits.command_seconds. Each
read in it runs under limits.check_seconds (see bound for exactly what that
guarantees). A command that runs out of time, or whose own input (the
draft, the file it was given) could not be read in time, never exits 0.
When the file itself could not be opened or read (a missing file, a named
pipe nothing writes to) every command exits 2. When the file was read but
reading through its text ran out of time, check-like commands (pv check, pv
voice validate) exit 1 with a U-TIMEOUT finding and the others 2. A
corpus file of the voice that cannot be read in time is left out of the
habits with a warning that names it; the command keeps the exit code of
what it did read.
"""

import argparse
import hashlib
import importlib
import json
import os
import sys
from pathlib import Path

from . import bound
from . import check as C
from . import evalx, metrics as M
from .bound import run_read
from .safetext import json_safe, printable, shown_path, visible
from .segment import segment
from .voice import PROVENANCES, FIDELITY, PvError, Store, project_root, read_utf8, resolve_path, unread_html_note

EXTENSIONS = ("piece", "pack", "external", "work")
REGISTRARS = []


ERR_LIMIT = 4000


def command(fn):
    REGISTRARS.append(fn)
    return fn


def out(text=""):
    sys.stdout.write(json_safe(text) + "\n")


def err(text):
    """One line on stderr. Errors interpolate brief values, paths and argv, so the line goes through printable."""
    sys.stderr.write(printable(text, ERR_LIMIT) + "\n")


_WARNED = set()


def warn(note):
    """Print 'pv: warning: note' on stderr, once per command."""
    if note not in _WARNED:
        _WARNED.add(note)
        err("pv: warning: %s" % note)


def _warn_left_out():
    for note in bound.left_out():
        warn(note)


def _read(path):
    """A text file as UTF-8, line endings kept, BOM dropped, read under limits.check_seconds.

    A named pipe with no writer or a device that never ends stops the read in
    time, never the command (see check.read_draft).
    """
    return run_read(path, C.read_draft, path)[0]


_DRAFTS = {}  # path: (text, sha) of each draft this worker has read, for the report of a stopped check


def _read_draft(path):
    """(text, sha) of the draft of pv check, read once under limits.check_seconds.

    The watching process hears that the read finished and the file's sha, so
    a report it writes after a stop (see _reread) never reads a pipe or a
    device again.
    """
    text, sha = run_read(path, C.read_draft, path)
    _DRAFTS[path] = (text, sha)
    bound.emit({"t": "draft", "path": path, "sha": sha})
    return text, sha


def store_for(args, must_exist=True):
    """The voice store named by --voice, or the resolved one."""
    path = Path(args.voice) if getattr(args, "voice", None) else resolve_path()
    s = Store(path)
    if must_exist and not s.exists():
        raise PvError("no voice at %s; run pv voice init or pass --voice" % shown_path(path))
    if must_exist and not s.is_v2():
        raise PvError("%s does not hold a plainvoice 2 voice (voice.json schema %s)" % (
            shown_path(path), "plainvoice.voice.v1"))
    return s


def _require_valid(s):
    errors, _ = s.validate()
    if errors:
        more = " and %d more" % (len(errors) - 1) if len(errors) > 1 else ""
        raise PvError("the voice at %s is invalid (%s%s); run pv voice validate" % (
            shown_path(s.path), errors[0], more))
    return s


def check_store(args):
    """The store a check should use, or None for shipped defaults, with a note for the reader.

    A store that resolves but does not validate stops the check, because its
    rules and dials cannot be trusted.
    """
    if getattr(args, "no_voice", False):
        return None, "voice none (--no-voice, so the floor and the detectors at shipped dials, no voice rules)"
    if getattr(args, "voice", None):
        return _require_valid(store_for(args)), "voice %s" % args.voice
    path = resolve_path()
    s = Store(path)
    if s.is_v2():
        return _require_valid(s), "voice %s" % path
    if s.exists():
        return None, "voice none (ignored %s, not a plainvoice 2 voice; shipped defaults only)" % path
    return None, "voice none (shipped defaults only)"


def _voice_opt(p):
    p.add_argument("--voice", metavar="PATH", help="voice store directory (defaults to the resolved path)")


# voice -----------------------------------------------------------------

@command
def reg_voice(sub):
    p = sub.add_parser("voice", help="the voice store")
    vs = p.add_subparsers(dest="voice_cmd", metavar="<subcommand>")
    vs.required = True

    a = vs.add_parser("path", help="print where the voice resolves")
    _voice_opt(a)
    a.set_defaults(func=cmd_voice_path)

    a = vs.add_parser("init", help="create an empty voice")
    _voice_opt(a)
    a.add_argument("--project", action="store_true",
                   help="create it in <project>/.plainvoice/voice/ instead of the personal home")
    a.add_argument("--name", required=True)
    a.add_argument("--language", default="en-US")
    a.add_argument("--summary", default="")
    a.add_argument("--smoothing", default="")
    a.add_argument("--register", action="append", default=[], metavar="NAME=LINE")
    a.set_defaults(func=cmd_voice_init)

    a = vs.add_parser("validate", help="validate the whole store")
    _voice_opt(a)
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_voice_validate)

    a = vs.add_parser("metrics", help="compute corpus metrics into metrics.json")
    _voice_opt(a)
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_voice_metrics)

    a = vs.add_parser("show", help="summarize the voice")
    _voice_opt(a)
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_voice_show)

    a = vs.add_parser("import-source", help="import own-hand, pairs and flags from a directory")
    _voice_opt(a)
    a.add_argument("dir")
    a.add_argument("--register", default="general")
    a.set_defaults(func=cmd_voice_import)


def cmd_voice_path(args):
    out(str(Path(args.voice) if args.voice else resolve_path()))
    return 0


def cmd_voice_init(args):
    regs = {}
    for r in args.register:
        if "=" not in r:
            raise PvError("--register takes NAME=one line description")
        k, v = r.split("=", 1)
        regs[k.strip()] = v.strip()
    if args.project and not args.voice:
        root = project_root() or Path.cwd()
        s = Store(root / ".plainvoice" / "voice")
    else:
        s = store_for(args, must_exist=False)
    s.init(args.name, args.language, args.summary, regs, args.smoothing)
    out("created voice %s at %s" % (args.name, s.path))
    return 0


def cmd_voice_validate(args):
    s = store_for(args, must_exist=False)
    errors, warnings = s.validate()
    if args.json:
        out(json.dumps({"path": str(s.path), "valid": not errors, "errors": errors, "warnings": warnings},
                       indent=2))
    else:
        for e in errors:
            out("error: " + e)
        for w in warnings:
            out("warning: " + w)
        out("%s: %s (%d errors, %d warnings)" % (s.path, "valid" if not errors else "invalid",
                                                 len(errors), len(warnings)))
    return 1 if errors else 0


def cmd_voice_metrics(args):
    s = store_for(args)
    m = s.compute_metrics()
    # The metrics measure every confirmed file; the habits can leave one out. Say which, so the two agree.
    left = sorted(s.habit_left_out())
    if args.json:
        out(json.dumps(dict(m, habits_left_out=left), indent=2))
        return 0
    out("corpus %d files, sha %s; the metrics count every file" % (m["n_files"], m["corpus_sha"][:12]))
    if left:
        out("the habits leave out %s (pv voice show says why)" % ", ".join(left))
    out(M.render(m["metrics"]))
    if (m["metrics"]["n_sentences"] or 0) < M.LOW_CONFIDENCE_SENTENCES:
        out("")
        out("Low confidence. The corpus has %d sentences, fewer than %d."
            % (m["metrics"]["n_sentences"], M.LOW_CONFIDENCE_SENTENCES))
    out("wrote %s" % s.metrics_file)
    return 0


def cmd_voice_show(args):
    s = store_for(args)
    v = s.voice()
    items = s.items()
    held = sum(1 for i in items if i.get("split") == "heldout")
    counts, left_out = corpus_words(s)
    words = sum(n for n in counts.values() if n is not None)
    m = s.metrics()
    stale = m is not None and m.get("corpus_sha") != s.corpus_sha()
    d = s.dials()
    info = {"path": str(s.path), "name": v.get("name"), "language": v.get("language"),
            "summary": v.get("summary"), "registers": v.get("registers", {}),
            "corpus_files": len(s.eligible_corpus()), "corpus_words": words,
            "pairs": sum(1 for i in items if i["_kind"] == "pair"),
            "flags": sum(1 for i in items if i["_kind"] == "flag"), "heldout": held,
            "rules": [r["id"] for r in s.rules()],
            "metrics": "missing" if m is None else ("stale" if stale else "current"),
            "metrics_files": m.get("n_files") if isinstance(m, dict) else None,
            "floor": d["floor"], "left_out": [{"file": f, "note": n} for f, n in sorted(left_out.items())]}
    for f, n in sorted(left_out.items()):
        warn(n)
    if args.json:
        out(json.dumps(info, indent=2, ensure_ascii=False))
        return 0
    out("%s (%s) at %s" % (info["name"], info["language"], info["path"]))
    if info["summary"]:
        out("summary: %s" % info["summary"])
    for k, line in info["registers"].items():
        out("register %s: %s" % (k, line))
    out("corpus: %d confirmed files, %d words" % (info["corpus_files"], words))
    for f, n in sorted(left_out.items()):
        out("left out: %s" % n)
    out("teach: %d pairs, %d flags, %d held-out" % (info["pairs"], info["flags"], held))
    out("rules: %d (%s)" % (len(info["rules"]), ", ".join(info["rules"])))
    if info["metrics_files"] is not None:
        out("metrics: %s, from %d files%s" % (info["metrics"], info["metrics_files"],
                                             ", the files left out of the habits too" if left_out else ""))
    else:
        out("metrics: %s" % info["metrics"])
    fl = d["floor"]
    out("floor: long_dash %s, attribution %s, comma_before_and %s, colon_as_dash %s, spelling %s"
        % tuple(json.dumps(fl[k]) for k in ("long_dash", "attribution", "comma_before_and", "colon_as_dash",
                                              "spelling")))
    return 0


def cmd_voice_import(args):
    s = store_for(args)
    r = s.import_source(args.dir, args.register)
    for w in r["warnings"]:
        out("warning: " + w)
    out("imported %d corpus files, %d pairs, %d flags, %d rules; %d already present"
        % (r["corpus"], r["pairs"], r["flags"], r["rules"], r["skipped"]))
    return 0


# corpus ----------------------------------------------------------------

@command
def reg_corpus(sub):
    p = sub.add_parser("corpus", help="the author's own text")
    cs = p.add_subparsers(dest="corpus_cmd", metavar="<subcommand>")
    cs.required = True
    a = cs.add_parser("add", help="add a file verbatim to the corpus")
    _voice_opt(a)
    a.add_argument("file")
    a.add_argument("--provenance", required=True, choices=PROVENANCES)
    a.add_argument("--register", required=True)
    a.add_argument("--note", default="")
    a.add_argument("--date")
    a.add_argument("--unconfirmed", action="store_true", help="record it without counting it yet")
    a.set_defaults(func=cmd_corpus_add)
    a = cs.add_parser("list", help="list the corpus files")
    _voice_opt(a)
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_corpus_list)
    a = cs.add_parser("remove", help="take a file out of the corpus (it moves to corpus/removed/)")
    _voice_opt(a)
    a.add_argument("file", help="the corpus file name, as pv corpus list shows it")
    a.set_defaults(func=cmd_corpus_remove)


def cmd_corpus_add(args):
    s = store_for(args)
    name, added = s.corpus_add(args.file, args.provenance, args.register, args.note, args.date,
                               not args.unconfirmed)
    out(("added corpus/%s" if added else "already in the corpus as %s") % name)
    if added:
        note = unread_html_note(args.file, "corpus/%s" % name)
        if note:
            warn(note)
        out(corpus_metrics_line(s))
    return 0


def corpus_metrics_line(s):
    """After the corpus changed: the metrics recomputed and stored, in one line, so no check reads stale ones."""
    m = s.compute_metrics()
    return "recomputed the voice metrics over %d confirmed file%s (corpus sha %s); pv voice metrics shows them" % (
        m["n_files"], "" if m["n_files"] == 1 else "s", m["corpus_sha"][:12])


def cmd_corpus_list(args):
    s = store_for(args)
    s._require()
    idx = s.index()
    if args.json:
        left_out = s.habit_left_out()
        files = [dict(e, left_out=left_out[e["file"]]) if e["file"] in left_out else e for e in idx]
        out(json.dumps({"schema": "plainvoice.corpus.v1", "files": files}, indent=2, ensure_ascii=False))
        return 0
    counts, left_out = corpus_words(s, idx)
    for e in idx:
        words = counts.get(e["file"], 0)
        tags = [e.get("provenance", "?"), e.get("register", "?"),
                "? words" if words is None else "%d word%s" % (words, "" if words == 1 else "s")]
        if not e.get("confirmed"):
            tags.append("unconfirmed")
        if e.get("from_pair"):
            tags.append("own side of pair %s" % e["from_pair"])
        if e["file"] in left_out:
            tags.append("left out of the habits")
        out("%s  %s" % (e["file"], ", ".join(tags)))
    for f, n in sorted(left_out.items()):
        warn(n)
    n_pair = sum(1 for e in idx if e.get("from_pair"))
    out("%d file%s, %d of them the own side of a pair" % (len(idx), "" if len(idx) == 1 else "s", n_pair))
    return 0


def corpus_words(s, idx=None):
    """({file: words}, {file: note}) for the corpus files in idx (the confirmed ones by default).

    Each file is one read. A file the last read of the habits left out is
    named with its note. A file that cannot be counted in time counts as
    None words and is named too, with a warning (bound.note_left_out); the
    command still exits 0, since the rest of what it shows holds. A count
    that could not be stopped leaves a mark like a habits read does (see
    voice.Store.habit_parts), so the next command does not die on it.
    """
    left_out = s.habit_left_out()
    counts = {}
    for e in (s.eligible_corpus() if idx is None else idx):
        p = s.corpus_dir / e["file"]
        if not p.is_file():
            counts[e["file"]] = 0
            continue
        counts[e["file"]] = None
        text = read_utf8(p)
        mark = s.count_mark(text)
        killed = bound.read_mark(mark)
        budget = bound.read_budget()
        if killed:
            note = ("corpus file %s was not counted: counting it could not be stopped in %g seconds and ended a "
                    "command, so pv skips it until it changes, or for a day" % (e["file"], killed.get("seconds") or 0))
        elif budget == 0:
            note = "corpus file %s was not counted because the command's %g seconds (limits.command_seconds) " \
                   "were nearly spent" % (e["file"], bound.command_seconds())
        else:
            r = bound.Read("corpus file %s" % e["file"], budget, mark=mark)
            with r:
                counts[e["file"]] = segment(text).word_count()
            if not r.timed_out:
                continue
            note = "corpus file %s could not be counted %s" % (e["file"], r.within())
        left_out.setdefault(e["file"], note)
        bound.note_left_out(note)
    return counts, left_out


def cmd_corpus_remove(args):
    s = store_for(args)
    s._require()
    name = Path(args.file).name
    pair = next((e.get("from_pair") for e in s.index() if e.get("file") == name), None)
    moved = s.corpus_remove(args.file)
    if moved:
        out("removed %s from the corpus; the file is kept at %s" % (args.file, moved))
    else:
        out("removed %s from the corpus index; there was no file to keep" % args.file)
    out(corpus_metrics_line(s))
    if pair:
        out("note: it was the own side of pair %s, which stays in pairs.jsonl; the pair still teaches "
            "and still reaches packs" % pair)
    return 0


# rule ------------------------------------------------------------------

def _rule_fields(a, required):
    a.add_argument("--title", required=required)
    a.add_argument("--statement", required=required)
    a.add_argument("--kind", choices=("ban", "require", "prefer"))
    a.add_argument("--severity", choices=("block", "warn", "candidate"))
    a.add_argument("--scope", choices=("sentence", "paragraph", "piece"))
    a.add_argument("--detector", help="bind a built-in detector code to this rule")
    a.add_argument("--flags", default="i", help="regex flags for --pattern (default i)")
    a.add_argument("--bad", action="append", default=None, help="example of the bad form")
    a.add_argument("--good", action="append", default=None, help="example of the good form")
    a.add_argument("--origin", choices=("author", "default"))


@command
def reg_rule(sub):
    p = sub.add_parser("rule", help="voice rules")
    rs = p.add_subparsers(dest="rule_cmd", metavar="<subcommand>")
    rs.required = True
    a = rs.add_parser("add", help="add a rule")
    _voice_opt(a)
    a.add_argument("--id", required=True, help="rule id such as r-no-colon-reveal")
    _rule_fields(a, True)
    a.add_argument("--pattern", action="append", default=[], metavar="REGEX")
    a.set_defaults(func=cmd_rule_add)
    a = rs.add_parser("update", help="change a rule")
    _voice_opt(a)
    a.add_argument("id")
    _rule_fields(a, False)
    a.add_argument("--add-pattern", "--pattern", dest="pattern", action="append", default=[], metavar="REGEX",
                   help="append a pattern")
    a.add_argument("--add-bad", action="append", default=[], metavar="TEXT", help="append a bad example")
    a.add_argument("--add-good", action="append", default=[], metavar="TEXT", help="append a good example")
    a.add_argument("--clear-patterns", action="store_true")
    a.set_defaults(func=cmd_rule_update)
    a = rs.add_parser("list", help="list rules")
    _voice_opt(a)
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_rule_list)


def cmd_rule_add(args):
    s = store_for(args)
    r = s.rule_add({"id": args.id, "title": args.title, "statement": args.statement, "kind": args.kind,
                    "severity": args.severity, "scope": args.scope, "detector": args.detector,
                    "patterns": [{"regex": p, "flags": args.flags, "note": ""} for p in args.pattern],
                    "examples_bad": args.bad or [], "examples_good": args.good or [],
                    "origin": args.origin or "author"})
    out("added rule %s" % r["id"])
    return 0


def cmd_rule_update(args):
    s = store_for(args)
    changes = {"title": args.title, "statement": args.statement, "kind": args.kind, "severity": args.severity,
               "scope": args.scope, "detector": args.detector, "examples_bad": args.bad,
               "examples_good": args.good, "origin": args.origin}
    r = s.rule_update(args.id, changes,
                      [{"regex": p, "flags": args.flags, "note": ""} for p in args.pattern],
                      args.clear_patterns, add_bad=args.add_bad, add_good=args.add_good)
    out("updated rule %s" % r["id"])
    return 0


def cmd_rule_list(args):
    s = store_for(args)
    rules = s.rules()
    if args.json:
        out(json.dumps(rules, indent=2, ensure_ascii=False))
        return 0
    for r in rules:
        bind = " detector %s" % r["detector"] if r.get("detector") else ""
        out("%s %s %s %s%s, %d patterns: %s" % (r["id"], r["kind"], r["severity"], r["scope"], bind,
                                               len(r.get("patterns") or []), r["title"]))
    return 0


# teach -----------------------------------------------------------------

@command
def reg_teach(sub):
    p = sub.add_parser("teach", help="record an author correction")
    ts = p.add_subparsers(dest="teach_cmd", metavar="<subcommand>")
    ts.required = True
    a = ts.add_parser("add", help="record a flagged line, or a pair when --rewrite is given")
    _voice_opt(a)
    a.add_argument("--text", required=True, help="the line the author flagged")
    a.add_argument("--rewrite", help="the author's own version")
    a.add_argument("--comment", default="")
    a.add_argument("--label", action="append", default=[])
    a.add_argument("--rule", action="append", default=[], metavar="ID")
    a.add_argument("--draft", metavar="PATH", help="the draft the line came from")
    a.add_argument("--source")
    a.add_argument("--fidelity", choices=FIDELITY, default="verbatim")
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_teach_add)
    a = ts.add_parser("link", help="link a stored flag or pair to a rule")
    _voice_opt(a)
    a.add_argument("id")
    a.add_argument("--rule", action="append", required=True, metavar="ID")
    a.set_defaults(func=cmd_teach_link)


def cmd_teach_add(args):
    s = store_for(args)
    it = s.teach_add(args.text, args.rewrite, args.comment, args.label, args.rule, args.draft, args.source,
                     args.fidelity)
    if args.json:
        out(json.dumps(it, indent=2, ensure_ascii=False))
        return 0
    cap = it["capture"]
    out(it["id"])
    out("recorded %s as a %s in %s" % (it["id"], "pair" if it["id"].startswith("p") else "flag", it["split"]))
    out("at capture pv check %s%s [%s]" % ("caught it" if cap["check_caught"] else "missed it",
                                           (" with " + ", ".join(cap["check_codes"])) if cap["check_codes"] else "",
                                           cap["mode"]))
    return 0


def cmd_teach_link(args):
    s = store_for(args)
    it = s.teach_link(args.id, args.rule)
    out("linked %s to %s" % (it["id"], ", ".join(it["rule_ids"])))
    return 0


# dials -----------------------------------------------------------------

@command
def reg_dials(sub):
    p = sub.add_parser("dials", help="the voice's dials")
    ds = p.add_subparsers(dest="dials_cmd", metavar="<subcommand>")
    ds.required = True
    a = ds.add_parser("show", help="print the merged dials")
    _voice_opt(a)
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_dials_show)
    a = ds.add_parser("get", help="print one dial by dotted key, such as rhythm.short_words")
    _voice_opt(a)
    a.add_argument("key")
    a.set_defaults(func=cmd_dials_get)
    a = ds.add_parser("set", help="set one dial to a JSON value, such as floor.spelling '\"us\"'")
    _voice_opt(a)
    a.add_argument("key")
    a.add_argument("value", help="a JSON value; bare words are taken as strings")
    a.set_defaults(func=cmd_dials_set)
    for verb, text in (("add", "add one entry to a list dial, such as lexicon.own_phrases \"with that in mind\""),
                       ("remove", "take one entry out of a list dial")):
        a = ds.add_parser(verb, help=text)
        _voice_opt(a)
        a.add_argument("key")
        a.add_argument("entry")
        a.set_defaults(func=cmd_dials_list, remove=verb == "remove")


def cmd_dials_show(args):
    s = store_for(args)
    d = s.dials()
    if args.json:
        out(json.dumps(d, indent=2, ensure_ascii=False))
        return 0
    over = s.dials_override()
    for sec in d:
        if sec == "schema" or not isinstance(d[sec], dict):
            continue
        for k, v in d[sec].items():
            mark = "  (voice)" if isinstance(over.get(sec), dict) and k in over[sec] else ""
            out("%s.%s = %s%s" % (sec, k, json.dumps(v, ensure_ascii=False), mark))
    return 0


def cmd_dials_get(args):
    s = store_for(args)
    out(json.dumps(s.dial_get(args.key), ensure_ascii=False))
    return 0


def cmd_dials_list(args):
    s = store_for(args)
    new = s.dial_list_change(args.key, args.entry, remove=args.remove)
    out("%s = %s" % (args.key, json.dumps(new, ensure_ascii=False)))
    return 0


def cmd_dials_set(args):
    s = store_for(args)
    try:
        value = json.loads(args.value)
    except ValueError:
        value = args.value
    s.dial_set(args.key, value)
    out("%s = %s" % (args.key, json.dumps(value, ensure_ascii=False)))
    if args.key.startswith("severity.") and value is not None:
        code = args.key.split(".", 1)[1]
        rule = next((r for r in s.rules() if r.get("detector") == code and r.get("origin") != "default"), None)
        if rule:
            out("note: author rule %s is bound to %s and decides its severity (%s) ahead of this dial"
                % (rule["id"], code, rule.get("severity")))
    return 0


# segment, metrics, check -----------------------------------------------

@command
def reg_segment(sub):
    a = sub.add_parser("segment", help="print the units of a markdown file")
    a.add_argument("file")
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_segment)


def cmd_segment(args):
    doc = run_read(args.file, segment, _read(args.file))
    if args.json:
        units = []
        for u in doc.units:
            d = u.to_dict()
            d["text_sha"] = hashlib.sha256(u.text.encode("utf-8")).hexdigest()
            units.append(d)
        out(json.dumps(units, indent=2, ensure_ascii=False))
        return 0
    for u in doc.units:
        span = "L%d" % u.line if u.line == u.end_line else "L%d-%d" % (u.line, u.end_line)
        out("%3d %-12s %-8s p%-3d w%-3d %s" % (u.n, u.kind, span, u.para, u.words, visible(u.text)))
    return 0


@command
def reg_metrics(sub):
    a = sub.add_parser("metrics", help="stylometric measurements of a draft")
    a.add_argument("file")
    _voice_opt(a)
    a.add_argument("--against-voice", action="store_true")
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_metrics)


def cmd_metrics(args):
    text = _read(args.file)
    against, vn, sw = None, None, 8
    if args.against_voice:
        s = store_for(args)
        sw = s.dials()["rhythm"]["short_words"]
        m = s.metrics()
        if m is None or m.get("corpus_sha") != s.corpus_sha():
            m = s.compute_metrics(write=False)
            err("voice metrics missing or stale, computed in memory; run pv voice metrics to store them")
        against = m["metrics"]
        vn = against.get("n_sentences") or 0
    values = run_read(args.file, M.compute_text, text, sw)
    if args.json:
        payload = {"draft": values}
        if against is not None:
            payload.update({"voice": against, "low_confidence": vn < M.LOW_CONFIDENCE_SENTENCES})
        out(json.dumps(payload, indent=2))
        return 0
    out(M.render(values, against, vn))
    return 0


def _lines(spec):
    try:
        a, _, b = spec.partition("-")
        a = int(a)
        b = int(b) if b else a
    except ValueError:
        raise PvError("--lines takes A-B, for example 10-40")
    return (min(a, b), max(a, b))


@command
def reg_check(sub):
    a = sub.add_parser("check", help="run the deterministic detectors over a draft")
    a.add_argument("draft", nargs="?")
    a.add_argument("--json", action="store_true")
    _voice_opt(a)
    a.add_argument("--no-voice", action="store_true",
                   help="check with the floor and the detectors at their shipped dials, leaving out the voice")
    a.add_argument("--only", metavar="CODES", help="comma-separated codes or prefixes such as R- or L-*")
    a.add_argument("--lines", metavar="A-B")
    a.add_argument("--explain", metavar="CODE", nargs="?", const="all",
                   help="print what a detector looks for (all codes when no code is given)")
    a.set_defaults(func=cmd_check)


def cmd_check(args):
    if args.explain:
        try:
            out(C.explain(args.explain))
        except KeyError:
            raise PvError("unknown code %s; pv check --explain lists them" % args.explain)
        if not args.draft:
            return 0
        out("")
    if not args.draft:
        raise PvError("pv check needs a draft path")
    only = [o for o in (args.only or "").split(",") if o.strip()] or None
    bad = C.unknown_codes(only)
    if bad:
        raise PvError("unknown code %s for --only; pv check --explain lists them" % ", ".join(bad))
    lines = _lines(args.lines) if args.lines else None
    store, note = check_store(args)
    from . import piece as PC
    # A piece draft is read as the gate reads it, any other file as it is.
    res = PC.check_for_cli(args.draft, store, only=only, lines=lines,
                           voice_rules=not getattr(args, "no_voice", False), _share=True)
    if res is None:
        # Any other file is read once under the time limit, as the core reads it, so a stopped command never
        # reads a pipe or a device again.
        text, sha = _read_draft(args.draft)
        res = C.check_with_voice(text, store, only=only, lines=lines, path=args.draft, source_sha=sha,
                                 voice_rules=not getattr(args, "no_voice", False), _share=True)
    fresh = bound.failures()  # printed once, at the end of the command
    for w in res.warnings:
        if w not in fresh:
            warn(w)
    if args.json:
        payload = res.to_json()
        payload["voice"] = str(store.path) if store else None
        out(C.dumps(payload))
    else:
        out(res.render(voice_note=note))
        if lines and res.doc is not None:
            inside = [u for u in res.doc.units if u.end_line >= lines[0] and u.line <= lines[1]]
            out("%d units in lines %d to %d" % (len(inside), lines[0], lines[1]))
        length = _piece_length_line(args.draft)
        if length:
            out(length)
    return res.exit_code


def _piece_length_line(draft):
    """The gate's word count line when the draft belongs to a piece, or None."""
    try:
        from . import piece as PC
        p = PC.piece_for_draft(draft)
    except (PvError, OSError, ValueError):
        return None
    return PC.length_report(p)["line"]


# eval ------------------------------------------------------------------

@command
def reg_eval(sub):
    p = sub.add_parser("eval", help="measure the instruments on held-out labeled lines")
    _voice_opt(p)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_eval)
    es = p.add_subparsers(dest="eval_cmd", metavar="<subcommand>")
    a = es.add_parser("reader-doc", help="build a blind test document and its key")
    # SUPPRESS keeps 'pv eval --voice X reader-doc' from being reset by the subparser default.
    a.add_argument("--voice", metavar="PATH", default=argparse.SUPPRESS)
    a.add_argument("--out", required=True)
    a.add_argument("--key", required=True)
    a.add_argument("--seed", type=int, default=1729)
    a.add_argument("--fill", type=int, help="corpus sentences to mix in")
    a.set_defaults(func=cmd_reader_doc)
    a = es.add_parser("score-reader", help="score a reader artifact against a key")
    a.add_argument("--key", required=True)
    a.add_argument("--artifact", required=True)
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_score_reader)


def cmd_eval(args):
    s = store_for(args)
    rep = evalx.report(s)
    out(evalx.dumps(rep) if args.json else evalx.render(rep))
    return 0


def cmd_reader_doc(args):
    s = store_for(args)
    doc, key = evalx.reader_doc(s, args.seed, args.fill)
    from .voice import atomic_write
    atomic_write(args.out, doc)
    atomic_write(args.key, evalx.dumps(key) + "\n")
    sh = key.get("shape") or {}
    out("wrote %s (%d planted, %d corpus passages) and key %s" % (args.out, key["planted"], key["corpus"],
                                                                  args.key))
    out("mean words planted %s, corpus %s; mean sentences planted %s, corpus %s"
        % (sh.get("planted_mean_words"), sh.get("corpus_mean_words"), sh.get("planted_mean_sentences"),
           sh.get("corpus_mean_sentences")))
    return 0


def cmd_score_reader(args):
    try:
        key = json.loads(_read(args.key))
        art = json.loads(_read(args.artifact))
    except ValueError as e:
        raise PvError("not valid JSON: %s" % e)
    sc = evalx.score_reader(key, art)
    out(evalx.dumps(sc) if args.json else evalx.render_score(sc))
    return 0


# entry -----------------------------------------------------------------

def _load_extensions(sub):
    for name in EXTENSIONS:
        try:
            mod = importlib.import_module("." + name, __package__)
        except ModuleNotFoundError as e:
            if e.name == "%s.%s" % (__package__, name):
                continue
            raise
        reg = getattr(mod, "register_cli", None)
        if reg:
            reg(sub)


def build_parser():
    p = argparse.ArgumentParser(prog="pv", description="plainvoice: voice store, checks and eval")
    sub = p.add_subparsers(dest="cmd", metavar="<command>")
    for reg in REGISTRARS:
        reg(sub)
    _load_extensions(sub)
    from . import work
    work.add_out_options(p)
    return p


def check_like(args):
    """True for the commands whose exit 1 means the input failed a check."""
    return getattr(args, "func", None) in (cmd_check, cmd_voice_validate)


def _stop_code(args):
    return 1 if check_like(args) else 2


def _limits(args):
    """(limits.check_seconds, limits.command_seconds) of the voice the command will use."""
    dials = None
    if not getattr(args, "no_voice", False):
        try:
            s = Store(Path(args.voice) if getattr(args, "voice", None) else resolve_path())
            if s.is_v2():
                dials = s.dials_override()
        except (PvError, OSError, ValueError):
            dials = None
    return C.check_seconds(dials), C.command_seconds(dials)


def _stopped_check(args, code, message, label, line, rows=(), draft=None):
    """The report of a pv check stopped before its own.

    It holds the findings in rows and one block finding about the read.
    draft is (text, sha) of the draft when it was read, or None; this never
    reads the draft itself, so a pipe or a device it came from is not read
    a second time without a limit. Without the text the finding has no
    excerpt.
    """
    text, sha = draft or ("", None)
    if label != args.draft:
        line = 1
    fix = TIMEOUT_FIX_COMMAND if code == "U-TIMEOUT" else "check again; if it stops again, report the draft"
    if code == "U-TIMEOUT" and label == args.draft and message.startswith("pv could not read"):
        fix = C.TIMEOUT_FIX
    elif code == "U-TIMEOUT" and label and label.startswith("corpus file "):
        from .voice import FAIL_HINT
        fix = FAIL_HINT
    res = C.stopped_result(text, code, message, fix, line, rows, path=args.draft, source_sha=sha)
    if args.json:
        payload = res.to_json()
        payload["voice"] = None
        out(C.dumps(payload))
    else:
        out(res.render())


def _stop_finding(args, stop):
    """The message of the U-TIMEOUT finding of a pv check that stop ended, after its draft file was read.

    It names what pv was reading when the limit came, the draft or a corpus
    file of the voice, so the fix goes to the right file.
    """
    if stop.label and stop.label != args.draft:
        if stop.kind == "command":
            return ("pv ran out of the %s seconds this command may take (limits.command_seconds) while reading "
                    "%s, so the draft was not checked" % (bound._num(stop.seconds), bound.describe(stop.label, stop.line)))
        return "pv could not read %s in %s seconds, so the draft was not checked" % (
            bound.describe(stop.label, stop.line), bound._num(stop.seconds))
    if stop.kind == "command":
        return _command_finding(stop)
    return C.timeout_message(stop.seconds, stop.line)


def _reread(path, sha):
    """(text, sha) of a draft the worker read before it was stopped, read again here, or None.

    Only a regular file is read again, only when it still has the sha the
    worker read, so a named pipe or a device is never read twice.
    """
    import stat
    if sha is None:
        return None
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            return None
        text, now = C.read_draft(path)
    except (PvError, OSError, MemoryError):
        return None
    return (text, now) if now == sha else None


TIMEOUT_FIX_COMMAND = "raise limits.command_seconds, or check a shorter draft"


def _command_finding(stop):
    """The U-TIMEOUT message for a check whose command ran out of time."""
    return ("pv ran out of the %s seconds this command may take (limits.command_seconds); the last unit it "
            "started was at line %d" % (bound._num(stop.seconds), max(1, stop.line))) if stop.label else (
        "pv ran out of the %s seconds this command may take (limits.command_seconds)" % bound._num(stop.seconds))


def main(argv=None, started=None):
    """Parse argv and run the command in a worker process under its time limits.

    The worker's standard output and error come back here as they are
    written. started is the time.monotonic() the command's limit counts
    from, now by default. Returns the exit code.
    """
    argv = [str(a) for a in (sys.argv[1:] if argv is None else argv)]
    p = build_parser()
    args = p.parse_args(argv)
    if not getattr(args, "func", None):
        p.print_help(sys.stderr)  # a usage error, so on standard error like argparse's own
        return 2
    if bound.in_worker():
        return dispatch(args)
    check_s, command_s = _limits(args)
    printed = []
    rows = []  # the finished findings of pv check, kept for a report if the worker is stopped
    drafts = {}  # path: sha of each draft the worker finished reading
    closed = []  # set once the reader of standard output has gone, as in 'pv check d.md | head -1'

    def write_out(text):
        if closed:
            return
        try:
            sys.stdout.write(text)
        except BrokenPipeError:
            _drop_stdout(closed)

    def relay(m):
        if m["t"] == "out":
            printed.append(True)
            write_out(m["s"])
        elif m["t"] == "err":
            sys.stderr.write(m["s"])
        elif m["t"] == "part":
            C.rows_from(m, rows)
        elif m["t"] == "draft":
            drafts[m["path"]] = m["sha"]
    try:
        o = bound.run_job({"kind": "command", "argv": argv, "args": args}, relay, command_s, check_s,
                          signals=True, started=started)
        if not closed:
            try:
                sys.stdout.flush()
            except BrokenPipeError:
                _drop_stdout(closed)
    except KeyboardInterrupt:
        err("pv: interrupted")
        return 130
    except OSError as e:
        err("pv: cannot start pv's reader (%s)" % (e.strerror or e))
        return 2
    if o.trace:
        err(o.trace.rstrip())
    if o.how == "exit" and not (o.code and o.stopped_msg):
        return o.code
    if o.how == "exit":
        # A limit reached the top of the worker with no handler of its own. It said so before it exited,
        # and that line is the one the command ends with.
        sm = o.stopped_msg
        cls = bound.CommandTimeout if sm.get("kind") == "command" else bound.ReadTimeout
        o.stop = cls(sm.get("seconds") or 0, sm.get("label"), sm.get("line") or 0)
        o.label, o.line = o.stop.label, o.stop.line
        msg, code = sm.get("message") or o.stop.message(), "U-TIMEOUT"
    elif o.how == "timeout":
        msg, code = o.stop.message(), "U-TIMEOUT"
    elif o.how == "flood":
        msg, code = "pv's reader sent more than pv accepts in one message", "U-ERROR"
    else:
        msg, code = o.crash_message(), "U-ERROR"
    err("pv: " + msg)
    if args.func is cmd_check and args.draft and args.draft not in drafts:
        return 2  # the draft file itself could not be read, as when it is missing (see _read_draft)
    if args.func is cmd_check and args.draft and not printed:
        draft = _reread(args.draft, drafts.get(args.draft))
        if code == "U-TIMEOUT":
            msg = _stop_finding(args, o.stop)
        _stopped_check(args, code, msg, o.label, o.line, rows if o.label == args.draft and draft else (), draft)
    return _stop_code(args)


def _drop_stdout(closed):
    """Point standard output at the null device once its reader has gone, so the command still ends with its
    own exit code (pv check: by its findings) and Python's last flush at exit does not fail."""
    closed.append(True)
    try:
        fd = os.open(os.devnull, os.O_WRONLY)
        os.dup2(fd, sys.stdout.fileno())
        os.close(fd)
    except (OSError, ValueError, AttributeError):
        pass


def run_in_worker(job):
    """The command of job, inside its worker (see bound.serve)."""
    args = job.get("args")
    if args is None:
        args = build_parser().parse_args(job["argv"])
    return dispatch(args)


def dispatch(args):
    """Run the command args names and turn every expected failure into one line and an exit code."""
    try:
        if getattr(args, "_pv_out", False) and getattr(args, "out", None) is not None:
            from . import work
            code = work.run_with_out(args.func, args) or 0
        else:
            code = args.func(args) or 0
    except bound.Stopped as s:
        for note in bound.failures():
            err("pv: %s" % note)
        _warn_left_out()
        err("pv: " + s.message())
        if args.func is cmd_check and args.draft:
            draft = _DRAFTS.get(args.draft)
            if draft is None:
                return 2  # the draft file itself could not be read, as when it is missing
            _stopped_check(args, "U-TIMEOUT", _stop_finding(args, s), s.label, s.line, draft=draft)
        return _stop_code(args)
    except MemoryError as e:
        # Like any other crash of the reader. The command says so in one line; pv check also gives a U-ERROR
        # block finding.
        label, line = getattr(e, "pv_label", None), getattr(e, "pv_line", 0)
        msg = "pv's reader ran out of memory%s" % ((" while reading " + bound.describe(label, line)) if label else "")
        for note in bound.failures():
            err("pv: %s" % note)
        _warn_left_out()
        err("pv: " + msg)
        if args.func is cmd_check and args.draft:
            if args.draft not in _DRAFTS:
                return 2
            _stopped_check(args, "U-ERROR", msg, label, line, draft=_DRAFTS.get(args.draft))
        return _stop_code(args)
    except PvError as e:
        # One line of stderr, or one per error when a brief does not pass validation, which exits 1.
        for line in getattr(e, "lines", None) or [str(e)]:
            err("pv: %s" % line)
        return getattr(e, "exit_code", 2)
    except PermissionError as e:
        where = e.filename or ""
        if where and Path(where).name.startswith(".") and where.endswith(".tmp"):
            where = str(Path(where).parent)  # the temp file of an atomic write; name its directory
        err("pv: permission denied%s" % (" for %s" % where if where else ""))
        return 2
    except OSError as e:
        err("pv: %s%s" % (e.strerror or e, " (%s)" % shown_path(e.filename) if e.filename else ""))
        return 2
    except ValueError as e:
        # JSON that does not parse, a regex that does not compile, a value out of range.
        err("pv: %s" % str(e).splitlines()[0] if str(e) else "pv: invalid value")
        return 2
    except Exception as e:  # noqa: BLE001, the boundary must never exit 1 by accident
        if os.environ.get("PV_DEBUG"):
            raise
        err("pv: internal error %s (%s); set PV_DEBUG=1 for the traceback" % (type(e).__name__, e))
        return 2
    for note in bound.failures():
        err("pv: %s" % note)
    _warn_left_out()
    if code == 0 and bound.failures():
        return _stop_code(args)
    return code


if __name__ == "__main__":
    sys.exit(main())
