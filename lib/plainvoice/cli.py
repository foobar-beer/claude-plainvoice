"""The pv command line.

Each command group is a function that adds its subparsers. Later modules
(pieces, packs, the external reader) add their own groups by defining
register_cli(subparsers) and appearing in EXTENSIONS, so this file does not
need rewriting to grow.

Exit codes: 0 success, 1 a check found a block finding (or voice validate
found the store invalid), 2 a usage or runtime error. Every expected failure
is caught at this boundary and reported in one line; set PV_DEBUG=1 for the
traceback of an unexpected one.
"""

import argparse
import hashlib
import importlib
import json
import os
import sys
from pathlib import Path

from . import check as C
from . import evalx, metrics as M
from .safetext import json_safe, printable, shown_path, visible
from .segment import segment
from .voice import PROVENANCES, FIDELITY, PvError, Store, project_root, read_utf8, resolve_path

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


def _read(path):
    """A text file as UTF-8, line endings kept, BOM dropped."""
    return C.read_draft(path)[0]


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
    if args.json:
        out(json.dumps(m, indent=2))
        return 0
    out("corpus %d files, sha %s" % (m["n_files"], m["corpus_sha"][:12]))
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
    words = sum(segment(t).word_count() for _, t in s.corpus_texts())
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
            "floor": d["floor"]}
    if args.json:
        out(json.dumps(info, indent=2, ensure_ascii=False))
        return 0
    out("%s (%s) at %s" % (info["name"], info["language"], info["path"]))
    if info["summary"]:
        out("summary: %s" % info["summary"])
    for k, line in info["registers"].items():
        out("register %s: %s" % (k, line))
    out("corpus: %d confirmed files, %d words" % (info["corpus_files"], words))
    out("teach: %d pairs, %d flags, %d held-out" % (info["pairs"], info["flags"], held))
    out("rules: %d (%s)" % (len(info["rules"]), ", ".join(info["rules"])))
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
        out(json.dumps({"schema": "plainvoice.corpus.v1", "files": idx}, indent=2, ensure_ascii=False))
        return 0
    for e in idx:
        p = s.corpus_dir / e["file"]
        words = segment(read_utf8(p)).word_count() if p.is_file() else 0
        tags = [e.get("provenance", "?"), e.get("register", "?"), "%d word%s" % (words, "" if words == 1 else "s")]
        if not e.get("confirmed"):
            tags.append("unconfirmed")
        if e.get("from_pair"):
            tags.append("own side of pair %s" % e["from_pair"])
        out("%s  %s" % (e["file"], ", ".join(tags)))
    n_pair = sum(1 for e in idx if e.get("from_pair"))
    out("%d file%s, %d of them the own side of a pair" % (len(idx), "" if len(idx) == 1 else "s", n_pair))
    return 0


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
    doc = segment(_read(args.file))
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
    values = M.compute_text(text, sw)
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
                           voice_rules=not getattr(args, "no_voice", False))
    if res is None:
        text, sha = C.read_draft(args.draft)
        res = C.check_with_voice(text, store, only=only, lines=lines, path=args.draft, source_sha=sha,
                                 voice_rules=not getattr(args, "no_voice", False))
    for w in res.warnings:
        err("pv: warning: %s" % w)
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


def main(argv=None):
    p = build_parser()
    args = p.parse_args(argv)
    if not getattr(args, "func", None):
        p.print_help()
        return 2
    # Every read pv runs from here on has a time bound (check.check_text_bounded).
    was_bounded, C.DEFAULT_BOUNDED = C.DEFAULT_BOUNDED, True
    try:
        if getattr(args, "_pv_out", False) and getattr(args, "out", None) is not None:
            from . import work
            return work.run_with_out(args.func, args)
        return args.func(args) or 0
    except PvError as e:
        # One line of stderr, or one per error when a brief does not pass validation, which exits 1.
        for line in getattr(e, "lines", None) or [str(e)]:
            err("pv: %s" % line)
        return getattr(e, "exit_code", 2)
    except BrokenPipeError:
        try:
            sys.stdout.close()
        except OSError:
            pass
        return 0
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
    finally:
        C.DEFAULT_BOUNDED = was_bounded


if __name__ == "__main__":
    sys.exit(main())
