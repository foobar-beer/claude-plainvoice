#!/usr/bin/env python3
"""PostToolUse check of a managed draft (Write and Edit).

When the file just written is the draft of a plainvoice piece, the full
deterministic check runs with the resolved voice and its findings go back
to the model as context: every block and warn finding with its fix, the
candidate count and the codes that recur most. Any other file gets nothing.

The check covers the whole file, as the spec asks, with the bounded read
the gate runs (a draft too slow to read gets a U-TIMEOUT block finding,
always listed first). After an Edit, the findings on the lines the edit
touched come next and are marked with *, so the model sees what its own
edit did before the findings that were already there. When the edit's
place cannot be told, nothing is marked. Each entry is cut to a few hundred
characters, so one long finding cannot push the others out of the context.
A draft that is not UTF-8 gets a line saying so. When the hook cannot
finish within its limits, the context says the edit was not checked.

The findings are the ones pv check reports for the same draft, because the
hook makes the call pv check makes (piece.check_for_cli). A > blockquote is
read the way that call reads it. One that holds a verified quotation of the
brief stays someone else's words and no detector fires in it. Any other
blockquote is the writer's prose and every detector reads it. A piece whose
brief does not pass validation gets the refusal pv check prints.
"""

import time

START = time.monotonic()  # the deadline counts from here, before the imports

from collections import Counter
from pathlib import Path

import pvhook

EVENT = "PostToolUse"
CAP = 9000  # characters, under the 10,000 a hook may return before it is cut
CLOSING = ("Repair every block finding before you write more. A repair joins or rewrites the sentences "
           "and keeps every fact.")


def _plural(n, word):
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def candidate_line(cands):
    if not cands:
        return "0 candidates."
    top = Counter(f["code"] for f in cands).most_common(3)
    return "%s for the voice reader to disposition, most often %s." % (
        _plural(len(cands), "candidate"), ", ".join("%s (%d)" % kv for kv in top))


ENTRY_MESSAGE = 300  # characters of one finding's message and of its fix in the context
TIMEOUT_CODE = "U-TIMEOUT"


def _clip(text, limit):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def finding_entry(f):
    from plainvoice.check import display_excerpt
    ex, cut = display_excerpt(f["excerpt"])
    rid = " [%s]" % f["rule_id"] if f.get("rule_id") else ""
    entry = 'L%d %s%s: "%s%s" - %s' % (f["line"], f["code"], rid, ex, "..." if cut else "",
                                       _clip(f["message"], ENTRY_MESSAGE))
    if f.get("fix_hint"):
        entry += "\n    fix: %s" % _clip(f["fix_hint"], ENTRY_MESSAGE)
    return entry


def touched_lines(text, tin):
    """The lines an Edit's new text sits on in the file after the edit, or an empty set.

    A Write rewrites the whole file, so nothing is singled out. A deletion
    leaves no new text to find. new_string may be found in more places than
    the edit put it (a single letter is found almost everywhere). With
    replace_all every place counts. Without it the edit replaced the one
    place old_string held, so a place counts only when putting old_string
    back there leaves it once in the file. When no single place passes,
    nothing is singled out and every finding is listed under its own
    heading.
    """
    new = tin.get("new_string")
    if not isinstance(new, str) or not new.strip():
        return set()
    old = tin.get("old_string") if isinstance(tin.get("old_string"), str) else ""
    if new not in text and "\r\n" in text:
        new = new.replace("\r\n", "\n").replace("\n", "\r\n")
        old = old.replace("\r\n", "\n").replace("\n", "\r\n")
    spots, start = [], 0
    while len(spots) <= MAX_SPOTS:
        k = text.find(new, start)
        if k < 0:
            break
        spots.append(k)
        start = k + max(1, len(new))
    if not spots or len(spots) > MAX_SPOTS:
        return set()
    if len(spots) > 1 and not tin.get("replace_all"):
        if not old or len(text) > MAX_PLACE_TEXT:
            return set()
        fits = [k for k in spots if (text[:k] + old + text[k + len(new):]).count(old) == 1]
        if len(fits) != 1:
            return set()
        spots = fits
    out = set()
    for k in spots:
        first = text.count("\n", 0, k) + 1
        out.update(range(first, first + new.count("\n") + 1))
    return out


MAX_SPOTS = 200  # places new_string may be found before the edit's place counts as unknown
MAX_PLACE_TEXT = 400000  # characters, the largest draft whose edit place is worked out


def _on(f, lines):
    return any(n in lines for n in range(f["line"], f.get("end_line", f["line"]) + 1))


def render(display, slug, voice_note, res, touched=frozenset(), limit_note=""):
    counts = res.counts()
    acted = [f for f in res.findings if f["severity"] in ("block", "warn")]
    timeouts = [f for f in acted if f["code"] == TIMEOUT_CODE]
    rest = [f for f in acted if f["code"] != TIMEOUT_CODE]
    mine = [f for f in rest if touched and _on(f, touched)]
    mine.sort(key=lambda f: (f["severity"] != "block", f["line"]))
    blocks = [f for f in rest if f["severity"] == "block" and f not in mine]
    warns = [f for f in rest if f["severity"] == "warn" and f not in mine]
    cands = [f for f in res.findings if f["severity"] == "candidate"]
    head = "plainvoice check of %s (piece %s, %s): %d block, %d warn, %d candidate, %d units read.%s" % (
        display, slug, voice_note, counts["block"], counts["warn"], counts["candidate"], res.units_read, limit_note)
    if not acted:
        return "%s No block or warn findings. %s" % (head, candidate_line(cands))
    tail = [candidate_line(cands), CLOSING]
    shown, body = 0, []
    total = timeouts + mine + blocks + warns
    # Room for the head, the tail and a worst-case "more" line.
    budget = CAP - len(head) - sum(len(t) + 1 for t in tail) - 200
    used, full = 0, False
    groups = (("The check stopped before the end of the draft:", timeouts, False),
              ("Findings on the lines this edit touched (marked *):", mine, True),
              ("Other block findings:" if mine else "Block findings:", blocks, False),
              ("Other warn findings:" if mine else "Warn findings:", warns, False))
    for label, group, marked in groups:
        if full or not group:
            continue
        body.append(label)
        used += len(label) + 1
        for f in group:
            entry = finding_entry(f)
            if marked:
                entry = "* %s %s" % (f["severity"], entry)
            if used + len(entry) + 1 > budget:
                full = True
                break
            body.append(entry)
            used += len(entry) + 1
            shown += 1
    lines = [head] + body
    if shown < len(total):
        left = total[shown:]
        nb = sum(1 for f in left if f["severity"] == "block")
        lines.append("%d more not shown here (%d block, %d warn); run pv check %s for the full list." % (
            len(left), nb, len(left) - nb, display))
    return "\n".join(lines + tail)


DEADLINE = 55  # seconds of wall time, against the 60 the harness gives the hook in hooks.json
CPU = 50
READ_SECONDS = 30  # the most the check itself may take, leaving room for the voice to load
NOT_RUN = ("plainvoice could not finish the check of %s within its limit (%s), so this %s was not checked. Run pv "
           "check %s for the findings.")
NOT_UTF8 = ("plainvoice could not check %s (piece %s): the file is not UTF-8 text, so pv check and the gate refuse "
            "it too. Write the draft as UTF-8.")
BRIEF_INVALID = ("plainvoice did not check %s (piece %s), since pv check refuses a piece whose brief does not pass "
                 "validation:\n%s")


def main():
    data = pvhook.read_input()
    if data.get("tool_name") not in ("Write", "Edit"):
        return
    tin = data.get("tool_input") or {}
    path = tin.get("file_path") if isinstance(tin, dict) else None
    if not isinstance(path, str) or not path:
        return
    cwd = pvhook.enter_cwd(data)
    from plainvoice import piece as PC
    from plainvoice.voice import PvError
    piece = PC.find_piece(path)
    if piece is None:
        return
    p = Path(path)
    if not p.is_file():
        return
    try:
        display = piece.draft_rel
    except Exception:
        display = path
    try:
        draft = PC.Draft(p)
    except PvError:
        pvhook.emit_context(EVENT, NOT_UTF8 % (display, piece.slug))
        return
    from plainvoice.check import check_seconds
    store = pvhook.resolve_voice(cwd)
    # The call pv check makes for a piece draft (piece.check_for_cli, which runs piece.piece_check like the
    # gate). It reads a quoted block that is no verified quotation of the brief as the writer's prose and
    # turns a finding inside a reproduced stance quote into a candidate, so the hook and pv check cannot
    # disagree on the same draft. The read is bounded: a child process the core stops after
    # limits.check_seconds, with a U-TIMEOUT block finding then, so a draft too slow to read fails rather
    # than passing unread. Here the limit is held under this hook's own (see pvhook).
    allowed = check_seconds(store.dials_override() if store else None)
    seconds = min(allowed, READ_SECONDS)
    try:
        res = PC.check_for_cli(str(p), store, seconds=seconds)
    except PC.BriefInvalid as e:
        pvhook.emit_context(EVENT, BRIEF_INVALID % (display, piece.slug, "\n".join(e.lines)))
        return
    if res is None:
        return
    limit_note = (" This hook reads for at most %g s, pv check and the gate for %g s." % (seconds, allowed)
                  if res.timed_out and seconds < allowed else "")
    note = "voice %s" % store.voice().get("name", store.path) if store else "no voice, shipped defaults"
    touched = touched_lines(draft.text, tin) if data.get("tool_name") == "Edit" else set()
    pvhook.emit_context(EVENT, render(display, piece.slug, note, res, touched, limit_note))


def _managed_draft(data, path):
    """The piece slug and draft path when path is a piece's draft, read from piece.json files only."""
    import json
    import os
    env_root = os.environ.get("CLAUDE_PROJECT_DIR")
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else os.getcwd()
    roots = [env_root] if env_root else []
    d = os.path.realpath(cwd)
    while True:
        if os.path.isdir(os.path.join(d, ".plainvoice")):
            roots.append(d)
            break
        if os.path.dirname(d) == d:
            break
        d = os.path.dirname(d)
    target = os.path.realpath(os.path.join(cwd, path))
    for root in roots:
        base = os.path.join(root, ".plainvoice", "pieces")
        try:
            slugs = sorted(os.listdir(base))
        except OSError:
            continue
        for slug in slugs:
            try:
                with open(os.path.join(base, slug, "piece.json"), encoding="utf-8") as fh:
                    rel = json.load(fh).get("draft")
            except (OSError, ValueError, AttributeError):
                continue
            if isinstance(rel, str) and os.path.realpath(os.path.join(root, rel)) == target:
                return slug, rel
    return None


def fallback(data, why):
    tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    path = tin.get("file_path")
    if data.get("tool_name") not in ("Write", "Edit") or not isinstance(path, str) or not path:
        return None
    try:
        found = _managed_draft(data, path)
    except (OSError, ValueError):
        found = None
    if found is None:
        return None
    limit = ("%g s of CPU, %g s of wall time" % (pvhook.shorter_deadline(CPU), pvhook.shorter_deadline(DEADLINE))
             if why == "timeout" else "it failed; the error is in hook-errors.log in the plainvoice cache")
    text = NOT_RUN % (found[1], limit, "edit" if data.get("tool_name") == "Edit" else "write", found[1])
    return pvhook.context_object(EVENT, text, text)


if __name__ == "__main__":
    pvhook.run("draft_check", main, deadline=DEADLINE, cpu=CPU, started=START, fallback=fallback)
