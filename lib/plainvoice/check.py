"""Run the detectors over a draft and produce findings."""

import bisect
import copy
import hashlib
import json

from . import detect
from .detect import SEV_RANK, Ctx, load_json, run_detectors
from .segment import segment

EXCERPT_MAX = 90


def default_dials():
    return load_json(detect.DEFAULTS_DIR / "dials.json")


def default_rules():
    return load_json(detect.DEFAULTS_DIR / "rules.json")


def deep_merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _unit_at(doc, pos):
    starts = getattr(doc, "_unit_starts", None)
    if starts is None or len(starts) != len(doc.units):
        starts = doc._unit_starts = [u.start for u in doc.units]
    k = bisect.bisect_right(starts, pos) - 1
    if k >= 0 and doc.units[k].start <= pos < doc.units[k].end:
        return doc.units[k]
    return None


def excerpt_span(doc, h):
    """Pick a literal excerpt span for a hit.

    Short hits get widened to their sentence, or to a window of the sentence
    that still holds the hit, so a reader sees it in context.
    """
    if h.whole:
        return h.start, h.end
    u = _unit_at(doc, h.start)
    if u is None:
        ls = doc.source.rfind("\n", 0, h.start) + 1
        le = doc.source.find("\n", h.end)
        le = len(doc.source) if le < 0 else le
        a, b = ls, le
    else:
        a, b = u.start, max(u.end, h.end)
    if b - a <= EXCERPT_MAX:
        return a, b
    span = h.end - h.start
    pad = max(0, (EXCERPT_MAX - span) // 2)
    s = max(a, h.start - pad)
    e = min(b, max(h.end, s + EXCERPT_MAX))
    src = doc.source
    while s > a and not src[s - 1].isspace() and s > h.start - pad - 15:
        s -= 1
    while e < b and not src[e].isspace() and e < h.end + pad + 15:
        e += 1
    return s, e


def display_excerpt(excerpt):
    """A literal prefix of the excerpt for one output line, plus whether it was cut.

    The prefix stops at the first line break and at EXCERPT_MAX characters,
    on a word boundary, so what a reader sees can be found in the draft as is.
    """
    ex = excerpt.strip()
    cut = False
    nl = ex.find("\n")
    if nl >= 0:
        ex, cut = ex[:nl].rstrip(), True
    if len(ex) > EXCERPT_MAX:
        sp = ex.rfind(" ", 0, EXCERPT_MAX)
        ex, cut = ex[:sp if sp > EXCERPT_MAX // 2 else EXCERPT_MAX].rstrip(), True
    return ex, cut


def read_draft(path):
    """Read a draft as UTF-8 with its line endings kept and a leading BOM dropped.

    Returns (text, sha256 of the file bytes). Keeping CRLF means every excerpt
    is a literal substring of the file. The hash is the file's own.
    """
    from pathlib import Path
    from .voice import PvError
    p = Path(path)
    try:
        raw = p.read_bytes()
    except FileNotFoundError:
        raise PvError("no such file %s" % path)
    except IsADirectoryError:
        raise PvError("%s is a directory, not a file" % path)
    except PermissionError:
        raise PvError("cannot read %s (permission denied)" % path)
    except OSError as e:
        raise PvError("cannot read %s (%s)" % (path, e.strerror or e))
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise PvError("%s is not UTF-8 text" % path)
    if text.startswith("\ufeff"):
        text = text[1:]
    return text, hashlib.sha256(raw).hexdigest()


class CheckResult:
    def __init__(self, doc, findings, path=None, hits=None, source_sha=None):
        self.doc = doc
        self.findings = findings
        self.path = path
        self.hits = hits or []  # the Hit behind each finding, in the same order
        self.source_sha = source_sha  # sha256 of the file bytes when the text came from a file

    def counts(self):
        c = {"block": 0, "warn": 0, "candidate": 0}
        for f in self.findings:
            c[f["severity"]] += 1
        return c

    @property
    def exit_code(self):
        return 1 if any(f["severity"] == "block" for f in self.findings) else 0

    def to_json(self):
        return {
            "schema": "plainvoice.check.v1",
            "draft": self.path,
            "draft_sha256": self.source_sha or hashlib.sha256(self.doc.original.encode("utf-8")).hexdigest(),
            "warnings": list(self.doc.warnings),
            "units": len(self.doc.units),
            "counts": self.counts(),
            "findings": self.findings,
        }

    def render(self, explain=False, voice_note=None):
        """Findings first, then the voice line, then the counts, which always end the output."""
        lines = []
        for f in self.findings:
            ex, more = display_excerpt(f["excerpt"])
            rid = " [%s]" % f["rule_id"] if f.get("rule_id") else ""
            lines.append('L%d %s %s%s: "%s"%s - %s' % (f["line"], f["code"], f["severity"], rid, ex,
                                                      "..." if more else "", f["message"]))
            if f.get("fix_hint"):
                lines.append("    fix: %s" % f["fix_hint"])
            if explain and f["code"] in detect.CODES:
                lines.append("    looks for: %s" % detect.CODES[f["code"]].explain)
        c = self.counts()
        if lines:
            lines.append("")
        if voice_note:
            lines.append(voice_note)
        lines.append("%d block" % c["block"])
        lines.append("%d warn" % c["warn"])
        lines.append("%d candidate" % c["candidate"])
        lines.append("%d units read" % len(self.doc.units))
        return "\n".join(lines)


# Codes whose severity is the author's own decision or already measured
# against the voice. Corpus habits never lower them.
HABIT_EXEMPT = ("V-RULE", "R-SHARE", "L-TRIAD", "C-RATHER", "C-INSTEAD", "U-TOOLONG")


def apply_habits(hits, doc, ctx, habits_for=None):
    """Lower warn findings that are the author's own habit to candidate.

    A lexicon entry or signpost the corpus uses becomes a candidate that says
    how often the author uses it, unless the author set lexicon.machine_words
    or lexicon.signposts to block. Any other warn code is lowered only when
    the corpus is large enough to judge (at least HABIT_MIN_SENTENCES
    sentences), the corpus shows the code and the draft stays within its
    rate. The draft is above the rate when it has the code at least twice
    and above 1.5 times the corpus rate, so one instance never is. On a
    smaller corpus every other warn stays a warn. Floor codes, voice rules
    and codes bound to a rule are left alone, since those are settings the
    author chose.

    habits_for, when given, maps a hit to the profile that judges it. The
    eval uses it to judge each corpus paragraph by the rest of the corpus.
    """
    if habits_for is None:
        if not ctx.habits or not ctx.habits.get("words"):
            return hits

        def habits_for(h):
            return ctx.habits
    words = max(doc.word_count(), 1)
    per_code = {}
    for h in hits:
        per_code[h.code] = per_code.get(h.code, 0) + 1
    for h in hits:
        if h.rule_id or h.code.startswith("F-") or h.code in HABIT_EXEMPT or h.code in ctx.sev_over:
            continue
        prof = habits_for(h)
        if not prof or not prof.get("words"):
            continue
        if h.code in ("L-MACHINE", "L-SIGNPOST"):
            dial = "machine_words" if h.code == "L-MACHINE" else "signposts"
            if ctx.dial("lexicon", dial) == "block":
                continue
            n = prof["phrases"].get(h.code, {}).get(h.key, 0) if h.key else 0
            if n:
                h.message += "; the author uses this %d time%s in the corpus" % (n, "" if n == 1 else "s")
                h.severity = "candidate"
            continue
        if h.severity != "warn":
            continue
        n = prof["codes"].get(h.code, 0)
        if not n or prof.get("sentences", 0) < detect.HABIT_MIN_SENTENCES:
            continue
        own = n * 1000.0 / prof["words"]
        mine = per_code[h.code] * 1000.0 / words
        if per_code[h.code] >= 2 and mine > 1.5 * own:
            h.message += " (%.1f per 1000 words here against %.1f in the corpus)" % (mine, own)
            continue
        h.severity = "candidate"
        h.message += "; the author's corpus has this %d time%s (%.1f per 1000 words)" % (
            n, "" if n == 1 else "s", own)
    return hits


def unknown_codes(only):
    """The entries of an --only list that name no detector code or prefix."""
    bad = []
    for o in only or []:
        o = o.strip()
        if not o:
            continue
        if o.endswith("*") or o.endswith("-"):
            if not any(c.startswith(o.rstrip("*")) for c in detect.CODES):
                bad.append(o)
        elif o not in detect.CODES:
            bad.append(o)
    return bad


def check_text(text, dials=None, rules=None, voice_metrics=None, only=None, lines=None, path=None,
               lexicon=None, habits=None, include_quotes=False, habits_for=None, source_sha=None):
    """Check text and return a CheckResult.

    dials are merged over the shipped defaults. rules default to the shipped
    universal rules when None. lines is an optional (first, last) filter.
    habits is a corpus profile from Store.habit_profile; with it the author's
    own habits are never reported above candidate.
    """
    doc = segment(text)
    merged = deep_merge(default_dials(), dials or {})
    rules = default_rules() if rules is None else rules
    ctx = Ctx(doc, merged, lexicon, rules, voice_metrics, habits, include_quotes)
    hits = apply_habits(run_detectors(ctx, only), doc, ctx, habits_for)
    uniq = {}
    for h in hits:
        key = (h.code, h.start, h.end)
        if key not in uniq or SEV_RANK[h.severity] > SEV_RANK[uniq[key].severity]:
            uniq[key] = h
    ordered = sorted(uniq.values(), key=lambda h: (h.start, h.code, h.end))
    kept = []
    findings = []
    for h in ordered:
        line, end_line = doc.line_of(h.start), doc.line_of(max(h.start, h.end - 1))
        if lines and (end_line < lines[0] or line > lines[1]):
            continue
        xs, xe = excerpt_span(doc, h)
        kept.append(h)
        # Offsets are into the normalized text; the finding reports the file's own.
        xs, xe = doc.to_orig(xs), doc.to_orig_end(xe)
        findings.append({
            "id": "c%03d" % (len(findings) + 1),
            "instrument": "check",
            "code": h.code,
            "rule_id": h.rule_id,
            "severity": h.severity,
            "line": line,
            "end_line": end_line,
            "excerpt": text[xs:xe],
            "message": h.message,
            "fix_hint": h.fix_hint,
            "start": doc.to_orig(h.start),
            "end": doc.to_orig_end(h.end),
        })
    return CheckResult(doc, findings, path, kept, source_sha)


def check_with_voice(text, store=None, habits=True, voice_rules=True, **kw):
    """Check text against a voice store, or against the defaults when store is None.

    habits is True for the profile of the whole confirmed corpus, False for
    none, or a profile from Store.habit_profile (the eval passes one that
    leaves out the text under measurement). With no store and voice_rules
    False no rule applies at all, not even the shipped universal ones, so
    only the floor and the detectors at their shipped dials report.
    """
    if store is None:
        return check_text(text, rules=None if voice_rules else [], **kw)
    prof = store.habit_profile() if habits is True else (habits or None)
    return check_text(text, dials=store.dials_override(), rules=store.rules(),
                      voice_metrics=store.metrics_values(), habits=prof, **kw)


def explain(code=None):
    if code in (None, "all"):
        return "\n".join("%-13s %s" % (c, s.explain) for c, s in sorted(detect.CODES.items()))
    s = detect.CODES.get(code)
    if s is None:
        raise KeyError(code)
    out = "%s (%s)\n%s" % (s.code, s.family, s.explain)
    if not code.startswith("F-") and code not in HABIT_EXEMPT and code not in ("L-MACHINE", "L-SIGNPOST"):
        out += ("\nWith a voice whose confirmed corpus has at least %d sentences, a warn from this code "
                "drops to candidate when the corpus shows it too and the draft stays within 1.5 times "
                "the corpus rate (one instance always does)." % detect.HABIT_MIN_SENTENCES)
    return out


def dumps(obj):
    return json.dumps(obj, indent=2, ensure_ascii=False)
