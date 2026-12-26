"""Run the detectors over a draft and produce findings.

check_text reads a draft in the calling process and has no time bound. A
backtracking regex engine cannot be proven linear by testing, so pv itself
never relies on that. check_text_bounded runs the same read in a child
process and stops it after limits.check_seconds; the CLI turns that on for
every check it runs (DEFAULT_BOUNDED), so a draft that cannot be read in
time gets one U-TIMEOUT block finding and can never pass.
"""

import bisect
import copy
import hashlib
import json
import mmap
import os
import pickle
import select
import signal
import struct
import time
import traceback

from . import detect
from . import segment as segment_mod
from .detect import SEV_RANK, Ctx, Hit, load_json, run_detectors
from .safetext import visible
from .segment import segment

EXCERPT_MAX = 90

# When True, check_with_voice and the voice store's own reads go through check_text_bounded. The pv
# CLI sets it at startup; library callers get plain check_text unless they ask for the bound.
DEFAULT_BOUNDED = False
CHECK_SECONDS = 20  # the shipped limits.check_seconds
CHECK_SECONDS_RANGE = (2, 120)
TIMEOUT_EXCERPT = 120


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


# The largest draft pv reads, in bytes. piece.MAX_FILE_BYTES holds briefs and artifacts to the same cap.
MAX_DRAFT_BYTES = 10 * 1024 * 1024


def read_draft(path):
    """Read a draft as UTF-8 with its line endings kept and a leading BOM dropped.

    Returns (text, sha256 of the file bytes). Keeping CRLF means every excerpt
    is a literal substring of the file. The hash is the file's own.
    """
    import stat
    from pathlib import Path
    from .voice import PvError
    p = Path(path)
    try:
        # A device, a FIFO or a file over the cap is refused before a byte is read, so /dev/zero cannot fill memory.
        st = p.stat()
        if stat.S_ISDIR(st.st_mode):
            raise IsADirectoryError(path)
        if not stat.S_ISREG(st.st_mode):
            raise PvError("cannot read %s (not a regular file)" % path)
        if st.st_size > MAX_DRAFT_BYTES:
            raise PvError("cannot read %s (it holds %d bytes, more than the %d MB pv reads)"
                          % (path, st.st_size, MAX_DRAFT_BYTES // (1024 * 1024)))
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
    """The findings of one read.

    doc is the segmented draft, or None when a bounded read ran out of time
    (timed_out is then True). warnings and units_read work either way.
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
    hits = apply_habits(group, doc, ctx, habits_for)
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
        # Offsets are into the normalized text; the finding reports the file's own.
        xs, xe = doc.to_orig(xs), doc.to_orig_end(xe)
        out.append(((h.start, h.code, h.end), h, {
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
            "start": doc.to_orig(h.start),
            "end": doc.to_orig_end(h.end),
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
               _on_doc=None, _on_part=None):
    """Check text and return a CheckResult. This read has no time bound (see check_text_bounded).

    dials are merged over the shipped defaults. rules default to the shipped
    universal rules when None. lines is an optional (first, last) filter.
    habits is a corpus profile from Store.habit_profile; with it the author's
    own habits are never reported above candidate. _on_doc and _on_part are
    for check_text_bounded, which streams the read from its child process.
    """
    doc = segment(text)
    if _on_doc is not None:
        _on_doc(doc)
    merged = deep_merge(default_dials(), dials or {})
    rules = default_rules() if rules is None else rules
    ctx = Ctx(doc, merged, lexicon, rules, voice_metrics, habits, include_quotes)
    parts = []

    def group_done(group):
        part = _group_findings(text, doc, ctx, group, lines, habits_for)
        parts.extend(part)
        if _on_part is not None and part:
            _on_part(part)
    run_detectors(ctx, only, on_group=group_done)
    kept, findings = _number(parts)
    return CheckResult(doc, findings, path, kept, source_sha)


def check_seconds(dials=None):
    """limits.check_seconds from dials over the shipped defaults, held to CHECK_SECONDS_RANGE."""
    v = (dials or {}).get("limits", {}).get("check_seconds") if isinstance(dials, dict) else None
    if v is None:
        v = default_dials().get("limits", {}).get("check_seconds", CHECK_SECONDS)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        v = CHECK_SECONDS
    lo, hi = CHECK_SECONDS_RANGE
    return min(max(float(v), lo), hi)


def _send(fd, obj):
    data = pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL)
    view = memoryview(struct.pack("!Q", len(data)) + data)
    while view:
        view = view[os.write(fd, view):]


def _child(fd, text, kw, progress):
    """The read in the child process. Never returns."""
    global DEFAULT_BOUNDED
    code = 0
    try:
        DEFAULT_BOUNDED = False
        segment_mod.PROGRESS = progress
        signal.signal(signal.SIGINT, signal.SIG_DFL)

        def on_doc(doc):
            _send(fd, ("doc", len(doc.units), list(doc.warnings)))
        res = check_text(text, _on_doc=on_doc, _on_part=lambda part: _send(fd, ("part", part)), **kw)
        _send(fd, ("done", res))
    except BaseException as e:  # noqa: BLE001, everything is reported to the parent
        code = 1
        try:
            try:
                _send(fd, ("raise", e))
            except Exception:  # noqa: BLE001, an exception that does not pickle
                _send(fd, ("error", traceback.format_exc()))
        except BaseException:  # noqa: BLE001
            pass
    finally:
        os._exit(code)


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


def _timeout_result(text, seconds, line, parts, units, warnings, path, source_sha):
    a, b = _line_span(text, max(1, line))
    e = min(b, a + TIMEOUT_EXCERPT)
    while e < b and e < a + TIMEOUT_EXCERPT + 30 and not text[e].isspace():
        e += 1
    msg = ("pv could not read this draft in %s seconds; the last unit it started was at line %d"
           % (("%g" % seconds), line))
    fix = "break that line up or fence it"
    h = Hit("U-TIMEOUT", "block", a, e, msg, fix, whole=True)
    f = {"id": None, "instrument": "check", "code": "U-TIMEOUT", "rule_id": None, "severity": "block",
         "line": line, "end_line": line, "excerpt": text[a:e], "message": msg, "fix_hint": fix,
         "start": a, "end": e}
    # Findings already complete are kept in draft order, keyed by their offsets in the file (the U-TIMEOUT
    # hit has no normalized offsets, since the segmented draft never reached this process).
    rows = [((f2["start"], f2["code"], f2["end"]), h2, f2) for _, h2, f2 in parts]
    rows.append(((a, "U-TIMEOUT", e), h, f))
    kept, findings = _number(rows)
    return CheckResult(None, findings, path, kept, source_sha, text=text, warnings=warnings,
                       units_read=units, timed_out=True)


def check_text_bounded(text, seconds=None, **kw):
    """check_text in a child process that is stopped after seconds of wall time.

    seconds defaults to limits.check_seconds of kw["dials"] over the shipped
    defaults. When the read finishes in time the result is the one check_text
    gives. When it does not, the child is killed and the result holds every
    finding of the detectors that had finished, plus one U-TIMEOUT block
    finding that names the line the reader had reached, so the draft fails.
    Where the platform cannot fork, the read runs in this process without a
    bound and the result carries a warning that says so.
    """
    if seconds is None:
        seconds = check_seconds(kw.get("dials"))
    # What every read loads once (the lexicon and its compiled patterns) is loaded here, before the fork,
    # so it stays loaded in this process and the next bounded read does not pay for it again.
    if kw.get("lexicon") is None:
        detect.load_lexicon()
    if not hasattr(os, "fork"):
        res = check_text(text, **kw)
        res.warnings.append("this platform cannot fork, so the read had no time bound")
        return res
    shared = mmap.mmap(-1, 8)
    progress = memoryview(shared).cast("i")
    progress[0] = 1
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(r)
        _child(w, text, kw, progress)
    os.close(w)
    deadline = time.monotonic() + seconds
    buf = bytearray()
    parts, units, warnings = [], 0, []
    result = None
    try:
        while result is None:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            ready, _, _ = select.select([r], [], [], left)
            if not ready:
                continue
            chunk = os.read(r, 1 << 20)
            if not chunk:
                break
            buf += chunk
            while len(buf) >= 8:
                (n,) = struct.unpack("!Q", buf[:8])
                if len(buf) < 8 + n:
                    break
                msg = pickle.loads(bytes(buf[8:8 + n]))
                del buf[:8 + n]
                kind = msg[0]
                if kind == "doc":
                    units, warnings = msg[1], msg[2]
                elif kind == "part":
                    parts.extend(msg[1])
                elif kind == "done":
                    result = msg[1]
                elif kind == "raise":
                    raise msg[1]
                else:
                    raise RuntimeError("the check failed in its child process:\n" + msg[1])
    finally:
        line = progress[0]
        if result is None:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        os.waitpid(pid, 0)
        os.close(r)
        progress.release()
        shared.close()
    if result is not None:
        return result
    return _timeout_result(text, seconds, line, parts, units, warnings, kw.get("path"), kw.get("source_sha"))


def check_with_voice(text, store=None, habits=True, voice_rules=True, bounded=None, **kw):
    """Check text against a voice store, or against the defaults when store is None.

    habits is True for the profile of the whole confirmed corpus, False for
    none, or a profile from Store.habit_profile (the eval passes one that
    leaves out the text under measurement). With no store and voice_rules
    False no rule applies at all, not even the shipped universal ones, so
    only the floor and the detectors at their shipped dials report.

    bounded runs the read through check_text_bounded with the store's
    limits.check_seconds. None means DEFAULT_BOUNDED, which the CLI sets.
    """
    run = check_text_bounded if (DEFAULT_BOUNDED if bounded is None else bounded) else check_text
    if store is None:
        return run(text, rules=None if voice_rules else [], **kw)
    prof = store.habit_profile() if habits is True else (habits or None)
    return run(text, dials=store.dials_override(), rules=store.rules(),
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
