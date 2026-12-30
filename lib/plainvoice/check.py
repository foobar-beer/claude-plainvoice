"""Run the detectors over a draft and produce findings.

check_text reads a draft in the calling process and has no time bound. A
backtracking regex engine cannot be proven linear by testing, so pv itself
never relies on that. check_text_bounded reads under limits.check_seconds.
Every read a pv command makes goes through it or through bound.Read
(bound describes exactly what the limits guarantee). A draft that cannot be
read in time gets one U-TIMEOUT block finding and cannot pass.
"""

import bisect
import copy
import hashlib
import json
import traceback

from . import bound, detect
from .detect import SEV_RANK, Ctx, Hit, load_json, run_detectors
from .safetext import visible
from .segment import segment

EXCERPT_MAX = 90

# When True, check_with_voice goes through check_text_bounded. Every pv worker sets it (see bound);
# library callers get plain check_text unless they ask for the bound.
DEFAULT_BOUNDED = False
CHECK_SECONDS = 20  # the shipped limits.check_seconds
CHECK_SECONDS_RANGE = (2, 120)
TIMEOUT_EXCERPT = 120
MAX_FINDINGS = 20000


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
        # The hit's own lines, found by bisection, so many hits on one long line stay linear.
        starts = doc.line_starts
        first = doc.line_of(h.start) - 1
        last = doc.line_of(max(h.start, h.end - 1)) - 1
        a = starts[first] if 0 <= first < len(starts) else 0
        b = starts[last + 1] - 1 if last + 1 < len(starts) else len(doc.source)
        b = max(b, h.end)
    else:
        a, b = u.start, max(u.end, h.end)
    # doc is the reading view (see segment.ReadingDoc), where a wrapped block is the block on one line, so
    # the window is the same at any width.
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
    # A bidi control or an invisible character is shown as <U+XXXX>, never raw, so the line reads as the file is.
    return visible(ex), cut


MAX_DRAFT_BYTES = 64 << 20  # far past any draft; a larger file or an endless device is no draft


def read_draft(path, limit=MAX_DRAFT_BYTES):
    """Read a draft as UTF-8 with its line endings kept and a leading BOM dropped.

    Returns (text, sha256 of the file bytes). Keeping CRLF means every excerpt
    is a literal substring of the file. The hash is the file's own. At most
    limit bytes are read, so a named pipe or a device such as /dev/zero
    costs at most that much memory; a longer input is refused. Opening a
    named pipe waits for its writer, so a pv command reads a draft under its
    time limits (see bound.run_read).
    """
    import os
    import stat
    from .voice import PvError
    try:
        st = os.stat(path)
        if stat.S_ISDIR(st.st_mode):
            raise PvError("%s is a directory, not a file" % path)
        if stat.S_ISREG(st.st_mode) and st.st_size > limit:
            raise PvError("%s is %d bytes; pv reads a draft of at most %d bytes" % (path, st.st_size, limit))
        with open(path, "rb") as fh:
            raw = fh.read(limit + 1)
    except FileNotFoundError:
        raise PvError("no such file %s" % path)
    except IsADirectoryError:
        raise PvError("%s is a directory, not a file" % path)
    except PermissionError:
        raise PvError("cannot read %s (permission denied)" % path)
    except OSError as e:
        raise PvError("cannot read %s (%s)" % (path, e.strerror or e))
    if len(raw) > limit:
        raise PvError("%s holds more than %d bytes; pv reads a draft of at most that" % (path, limit))
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise PvError("%s is not UTF-8 text" % path)
    if text.startswith("\ufeff"):
        text = text[1:]
    return text, hashlib.sha256(raw).hexdigest()


class CheckResult:
    """The findings of one read.

    doc is the segmented draft, or None when the read ran in a worker of its
    own or did not finish (timed_out is then True). warnings and units_read
    work either way.
    """

    def __init__(self, doc, findings, path=None, hits=None, source_sha=None, text=None, warnings=None,
                 units_read=None, timed_out=False):
        self.doc = doc
        self.findings = findings
        self.path = path
        self.hits = hits or []  # the Hit behind each finding, in the same order
        self.source_sha = source_sha  # sha256 of the file bytes when the text came from a file
        self.text = doc.original if doc is not None else text
        self.warnings = list(doc.warnings) if doc is not None else list(warnings or [])
        self.units_read = len(doc.units) if doc is not None else (units_read or 0)
        self.timed_out = timed_out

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
            "draft_sha256": self.source_sha or hashlib.sha256((self.text or "").encode("utf-8")).hexdigest(),
            "warnings": list(self.warnings),
            "units": self.units_read,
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
        lines.append("%d units read" % self.units_read)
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


def fold_phrase(text):
    """A phrase as lexicon.own_phrases compares it: lower case, one space between words, no punctuation around it."""
    return " ".join(str(text).lower().split()).strip(" ,.;:!?\"'()")


def drop_own_phrases(hits, text, doc, ctx):
    """Leave out every L- hit whose matched words are a phrase the author approved (lexicon.own_phrases).

    The lexicon holds what generated prose leans on. An author who really writes one of its phrases lists it,
    as pv check prints it, and no phrase detector reports it again. Floor codes and voice rules are other
    codes, so a phrase the author banned stays banned.
    """
    own = ctx.dial("lexicon", "own_phrases", default=[])
    own = {fold_phrase(x) for x in own if isinstance(x, str)} if isinstance(own, list) else set()
    own.discard("")
    if not own:
        return hits
    return [h for h in hits if not (h.code.startswith("L-") and not h.rule_id
            and fold_phrase(text[doc.to_orig(h.start):doc.to_orig_end(h.end)]) in own)]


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


def _group_findings(text, doc, ctx, group, lines, habits_for):
    """(sort key, hit, finding) for the hits of one detector, ready to be numbered.

    No two detectors share a code, so corpus habits and duplicates are
    settled within one detector's hits exactly as over all of them.
    """
    hits = apply_habits(drop_own_phrases(group, text, doc, ctx), doc, ctx, habits_for)
    uniq = {}
    for h in hits:
        key = (h.code, h.start, h.end)
        if key not in uniq or SEV_RANK[h.severity] > SEV_RANK[uniq[key].severity]:
            uniq[key] = h
    out = []
    for h in uniq.values():
        line, end_line = doc.line_of(h.start), doc.line_of(max(h.start, h.end - 1))
        if lines and (end_line < lines[0] or line > lines[1]):
            continue
        xs, xe = excerpt_span(doc, h)
        # Offsets are into the reading view; the finding reports the file's own.
        xs, xe = doc.to_orig(xs), doc.to_orig_end(xe)
        start, end = doc.to_orig(h.start), doc.to_orig_end(h.end)
        key = (h.start, h.code, h.end)
        # The hit itself goes back to the segmented draft, which is the doc a CheckResult holds.
        h.start, h.end = doc.to_src(h.start), max(doc.to_src(h.start), doc.to_src_end(h.end))
        out.append((key, h, {
            "id": None,
            "instrument": "check",
            "code": h.code,
            "rule_id": h.rule_id,
            "severity": h.severity,
            "line": line,
            "end_line": end_line,
            "excerpt": text[xs:xe],
            "message": h.message,
            "fix_hint": h.fix_hint,
            "start": start,
            "end": end,
        }))
    return out


def _number(parts):
    """The hits and findings of parts in draft order, with their ids."""
    parts = sorted(parts, key=lambda p: p[0])
    findings = []
    for n, (_, _, f) in enumerate(parts, 1):
        f["id"] = "c%03d" % n
        findings.append(f)
    return [h for _, h, _ in parts], findings


def check_text(text, dials=None, rules=None, voice_metrics=None, only=None, lines=None, path=None,
               lexicon=None, habits=None, include_quotes=False, habits_for=None, source_sha=None,
               max_findings=None, quotes_as_prose=None, _on_doc=None, _on_part=None):
    """Check text and return a CheckResult. This read has no time bound of its own (see check_text_bounded).

    dials are merged over the shipped defaults. rules default to the shipped
    universal rules when None. lines is an optional (first, last) filter.
    habits is a corpus profile from Store.habit_profile; with it the author's
    own habits are never reported above candidate. max_findings (default
    MAX_FINDINGS) caps the findings; past it the rest are counted and one
    U-FLOOD block finding says where the read stopped. quotes_as_prose names
    blockquotes to read as the draft's own prose (see segment.segment). _on_doc
    and _on_part let a bounded read stream what it has finished.
    """
    doc = segment(text, quotes_as_prose=quotes_as_prose)
    if _on_doc is not None:
        _on_doc(doc)
    merged = deep_merge(default_dials(), dials or {})
    rules = default_rules() if rules is None else rules
    ctx = Ctx(doc, merged, lexicon, rules, voice_metrics, habits, include_quotes)
    view = ctx.full  # the reading view, which every hit's offsets are into
    parts = []

    def group_done(group):
        part = _group_findings(text, view, ctx, group, lines, habits_for)
        parts.extend(part)
        if _on_part is not None and part:
            _on_part(part)
    cap = MAX_FINDINGS if max_findings is None else max_findings
    flood = run_detectors(ctx, only, on_group=group_done, limit=cap)
    if flood.dropped:
        line = view.line_of(flood.first_dropped)
        a, b = _line_span(text, line)
        msg = ("pv kept %s findings and stopped reading at the next one, at line %d; the draft may hold many "
               "more" % (format(cap, ","), line))
        part = [_stop_row(text, "U-FLOOD", msg, "fix the findings pv listed and check again", line, a, b)]
        parts.extend(part)
        if _on_part is not None:
            _on_part(part)
    kept, findings = _number(parts)
    return CheckResult(doc, findings, path, kept, source_sha)


def check_seconds(dials=None):
    """limits.check_seconds from dials over the shipped defaults, held to CHECK_SECONDS_RANGE."""
    return _limit(dials, "check_seconds", CHECK_SECONDS, CHECK_SECONDS_RANGE)


def command_seconds(dials=None):
    """limits.command_seconds from dials over the shipped defaults, held to COMMAND_SECONDS_RANGE."""
    return _limit(dials, "command_seconds", bound.COMMAND_SECONDS, bound.COMMAND_SECONDS_RANGE)


def _limit(dials, key, fallback, rng):
    lim = dials.get("limits") if isinstance(dials, dict) else None
    v = lim.get(key) if isinstance(lim, dict) else None
    if v is None:
        v = default_dials().get("limits", {}).get(key, fallback)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        v = fallback
    lo, hi = rng
    return min(max(float(v), lo), hi)


def _line_span(text, line):
    """(start, end) in text of line number line, without its line break."""
    a = 0
    for _ in range(line - 1):
        nl = text.find("\n", a)
        if nl < 0:
            break
        a = nl + 1
    b = text.find("\n", a)
    b = len(text) if b < 0 else b
    if b > a and text[b - 1] == "\r":
        b -= 1
    return a, b


def _stop_row(text, code, msg, fix, line, a, b):
    """The (sort key, hit, finding) of a finding about the read itself, at line, cut to TIMEOUT_EXCERPT."""
    e = min(b, a + TIMEOUT_EXCERPT)
    while e < b and e < a + TIMEOUT_EXCERPT + 30 and not text[e].isspace():
        e += 1
    h = Hit(code, "block", a, e, msg, fix, whole=True)
    f = {"id": None, "instrument": "check", "code": code, "rule_id": None, "severity": "block",
         "line": line, "end_line": line, "excerpt": text[a:e], "message": msg, "fix_hint": fix,
         "start": a, "end": e}
    return (a, code, e), h, f


def stopped_result(text, code, msg, fix, line, rows=(), units=0, warnings=(), path=None, source_sha=None,
                   timed_out=True):
    """A CheckResult for a read that did not finish, with the findings in rows and one block finding of code.

    rows are (sort key, hit, finding) of the detectors that had finished,
    keyed by offsets in text. The new finding sits at line (line 1 when 0).
    """
    line = max(1, line)
    a, b = _line_span(text, line)
    rows = list(rows) + [_stop_row(text, code, msg, fix, line, a, b)]
    kept, findings = _number(rows)
    return CheckResult(None, findings, path, kept, source_sha, text=text, warnings=list(warnings),
                       units_read=units, timed_out=timed_out)


def timeout_message(seconds, line):
    return ("pv could not read this draft in %s seconds; the last unit it started was at line %d"
            % (("%g" % seconds), max(1, line)))


TIMEOUT_FIX = "break that line up or fence it"


def check_text_bounded(text, seconds=None, label=None, **kw):
    """check_text with a time limit of seconds (limits.check_seconds of kw["dials"] by default).

    When the read finishes in time the findings are the ones check_text
    gives. When it does not, the result holds the findings of every detector
    that had finished, plus one U-TIMEOUT block finding that names the line
    the reader had reached, so the draft cannot pass; timed_out is then
    True and doc None.

    Inside a pv worker (every pv command runs in one, see bound) the read
    runs in that worker and doc is the segmented draft. Anywhere else the
    read runs in a worker of its own, which is stopped GRACE seconds after
    the limit if it has not stopped itself. doc is None then. A worker that
    dies without a result gives one U-ERROR block finding instead.
    label names the text in a message about the read (the path by default).
    """
    if seconds is None:
        seconds = check_seconds(kw.get("dials"))
    label = label or kw.get("path") or "the draft"
    share = kw.pop("_share", False)
    quotes = kw.get("quotes_as_prose")
    if quotes and quotes is not True:
        kw["quotes_as_prose"] = [[int(lo), int(hi)] for lo, hi in quotes]  # a worker gets kw as JSON
    if bound.in_worker():
        return _read_here(text, seconds, label, kw, share)
    return _read_in_worker(text, seconds, label, kw)


def _read_here(text, seconds, label, kw, share):
    parts, info = [], {"units": 0, "warnings": []}

    def on_doc(doc):
        info["units"], info["warnings"] = len(doc.units), list(doc.warnings)

    def on_part(part):
        parts.extend(part)
        if share:
            _send_rows(bound.emit, part)
    r = bound.Read(label, seconds)
    with r:
        return check_text(text, _on_doc=on_doc, _on_part=on_part, **kw)
    bound.note_failure(r.stop_message())
    return stopped_result(text, "U-TIMEOUT", timeout_message(seconds, r.line), TIMEOUT_FIX, r.line, parts,
                          info["units"], info["warnings"], kw.get("path"), kw.get("source_sha"))


ROWS_PER_MESSAGE = 500


# The fields a Hit shares with its finding, which a row sends once.
SHARED = ("code", "severity", "message", "fix_hint", "rule_id")


def _row(key, h, f):
    if all(getattr(h, k) == f[k] for k in SHARED):
        return [list(key), [h.start, h.end, h.whole, h.key], f]
    return [list(key), vars(h), f]


def _send_rows(emit, part):
    """The finished findings of one detector, sent to the watching process so a stop can keep them."""
    for k in range(0, len(part), ROWS_PER_MESSAGE):
        emit({"t": "part", "rows": [_row(*row) for row in part[k:k + ROWS_PER_MESSAGE]]})


def rows_from(message, into, cap=MAX_FINDINGS + 1):
    """Add the rows of a part message to into, as (sort key, Hit, finding), up to cap plus the read codes."""
    for key, hd, f in message["rows"]:
        if len(into) < cap or f["code"] in detect.READ_CODES:
            if isinstance(hd, list):
                h = Hit(f["code"], f["severity"], hd[0], hd[1], f["message"], f["fix_hint"], f["rule_id"], hd[2],
                        hd[3])
            else:
                h = Hit(**hd)
            into.append((tuple(key), h, f))


def serve_check(job, emit):
    """The read of a library check_text_bounded call, inside its worker (see bound.serve)."""
    kw = dict(job["kw"])
    if kw.get("lines") is not None:
        kw["lines"] = tuple(kw["lines"])

    def on_doc(doc):
        emit({"t": "doc", "units": len(doc.units), "warnings": list(doc.warnings)})

    def on_part(part):
        _send_rows(emit, part)
    r = bound.Read(job["label"], job["read_seconds"])
    try:
        with r:
            check_text(job["text"], _on_doc=on_doc, _on_part=on_part, **kw)
    except Exception as e:  # noqa: BLE001, sent to the caller, which raises it again
        emit({"t": "raise", "type": type(e).__name__, "module": type(e).__module__, "message": str(e),
              "trace": traceback.format_exc()})
        return 1
    emit({"t": "timeout", "line": r.line} if r.timed_out else {"t": "done"})
    return 0


def _raise_again(msg):
    import builtins
    from .voice import PvError
    cls = PvError if msg["type"] == "PvError" else getattr(builtins, msg["type"], None)
    exc = None
    if isinstance(cls, type) and issubclass(cls, Exception):
        try:
            exc = cls(msg["message"])
        except TypeError:  # an exception class that wants other arguments
            exc = None
    if exc is not None:
        raise exc
    raise RuntimeError("the check failed in its worker:\n" + msg["trace"])


def _read_in_worker(text, seconds, label, kw):
    if kw.get("lexicon") is None:
        # Loaded here, so a forked worker starts with it and the next read does not load it again.
        detect.load_lexicon()
    if not bound.forks():
        if kw.get("habits_for") is not None or kw.get("lexicon") not in (None, detect.load_lexicon()):
            raise TypeError("habits_for and a lexicon of your own need a reader that can fork")
        kw = {k: v for k, v in kw.items() if k != "lexicon"}
    rows, info, tail = [], {"units": 0, "warnings": []}, {}
    cap = (MAX_FINDINGS if kw.get("max_findings") is None else kw["max_findings"]) + 1

    def on_message(m):
        t = m["t"]
        if t == "doc":
            info["units"], info["warnings"] = m["units"], m["warnings"]
        elif t == "part":
            rows_from(m, rows, cap)
        else:
            tail[t] = m
    job = {"kind": "check", "text": text, "kw": kw, "label": label, "read_seconds": seconds}
    out = bound.run_job(job, on_message, seconds + bound.GRACE, seconds)
    if "raise" in tail:
        _raise_again(tail["raise"])
    path, sha = kw.get("path"), kw.get("source_sha")
    if "done" in tail:
        kept, findings = _number(rows)
        return CheckResult(None, findings, path, kept, sha, text=text, warnings=info["warnings"],
                           units_read=info["units"])
    # A reader that starts late (a fresh interpreter on a busy machine) can meet the job's deadline before its
    # read's own limit. It says so ("stopped") and exits. That too is this read running out of time.
    stopped = out.how == "exit" and out.stopped_msg is not None
    if "timeout" in tail or out.how == "timeout" or stopped:
        if "timeout" in tail:
            line = tail["timeout"]["line"]
        else:
            line = (out.stopped_msg.get("line") if stopped else out.line) or 0
        return stopped_result(text, "U-TIMEOUT", timeout_message(seconds, line), TIMEOUT_FIX, line, rows,
                              info["units"], info["warnings"], path, sha)
    msg = "pv's reader sent more than pv accepts" if out.how == "flood" else out.crash_message()
    return stopped_result(text, "U-ERROR", msg, "check again; if it stops again, report the draft", out.line,
                          rows, info["units"], info["warnings"], path, sha)


def check_with_voice(text, store=None, habits=True, voice_rules=True, bounded=None, **kw):
    """Check text against a voice store, or against the defaults when store is None.

    habits is True for the profile of the whole confirmed corpus, False for
    none, or a profile from Store.habit_profile (the eval passes one that
    leaves out the text under measurement). With no store and voice_rules
    False no rule applies at all, not even the shipped universal ones, so
    only the floor and the detectors at their shipped dials report.

    bounded runs the read through check_text_bounded with the store's
    limits.check_seconds. None means DEFAULT_BOUNDED, which every pv worker
    sets. With habits True, a corpus file left out of the habits (it could
    not be read in time, or its read failed) is named in the warnings.
    """
    run = check_text_bounded if (DEFAULT_BOUNDED if bounded is None else bounded) else check_text
    if run is check_text:
        kw.pop("_share", None)
    if store is None:
        return run(text, rules=None if voice_rules else [], **kw)
    prof = store.habit_profile() if habits is True else (habits or None)
    res = run(text, dials=store.dials_override(), rules=store.rules(),
              voice_metrics=store.metrics_values(), habits=prof, **kw)
    if habits is True:
        res.warnings.extend(store.habit_notes())
    return res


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
