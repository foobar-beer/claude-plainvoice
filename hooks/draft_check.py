#!/usr/bin/env python3
"""PostToolUse check of a managed draft (Write and Edit).

When the file just written is the draft of a plainvoice piece, the full
deterministic check runs with the resolved voice and its findings go back
to the model as context: every block and warn finding with its fix, the
candidate count and the codes that recur most. Any other file gets nothing.

The check covers the whole file, as the spec asks. After an Edit, the
findings on the lines the edit touched come first and are marked with *, so
the model sees what its own edit did before the findings that were already
there.

Text in a > blockquote is exempt from the floor by design, here and in the
floor guard. The spec says no detector fires inside quoted source blocks
marked with >. The library reads such a block as someone else's words
(segment.Doc.prose_units). The cost of that
rule is that prose put in a blockquote is not checked. The voice reader is
where a misused quote gets caught.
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


def finding_entry(f):
    from plainvoice.check import display_excerpt
    ex, cut = display_excerpt(f["excerpt"])
    rid = " [%s]" % f["rule_id"] if f.get("rule_id") else ""
    entry = 'L%d %s%s: "%s%s" - %s' % (f["line"], f["code"], rid, ex, "..." if cut else "", f["message"])
    if f.get("fix_hint"):
        entry += "\n    fix: %s" % f["fix_hint"]
    return entry


def touched_lines(text, tin):
    """The lines an Edit's new text sits on in the file after the edit, or an empty set.

    A Write rewrites the whole file, so nothing is singled out. A deletion
    leaves no new text to find.
    """
    new = tin.get("new_string")
    if not isinstance(new, str) or not new.strip():
        return set()
    if new not in text and "\r\n" in text:
        new = new.replace("\r\n", "\n").replace("\n", "\r\n")
    out, start = set(), 0
    while True:
        k = text.find(new, start)
        if k < 0:
            return out
        first = text.count("\n", 0, k) + 1
        out.update(range(first, first + new.count("\n") + 1))
        start = k + max(1, len(new))


def _on(f, lines):
    return any(n in lines for n in range(f["line"], f.get("end_line", f["line"]) + 1))


def render(display, slug, voice_note, res, touched=frozenset()):
    counts = res.counts()
    acted = [f for f in res.findings if f["severity"] in ("block", "warn")]
    mine = [f for f in acted if touched and _on(f, touched)]
    mine.sort(key=lambda f: (f["severity"] != "block", f["line"]))
    blocks = [f for f in acted if f["severity"] == "block" and f not in mine]
    warns = [f for f in acted if f["severity"] == "warn" and f not in mine]
    cands = [f for f in res.findings if f["severity"] == "candidate"]
    head = "plainvoice check of %s (piece %s, %s): %d block, %d warn, %d candidate, %d units read." % (
        display, slug, voice_note, counts["block"], counts["warn"], counts["candidate"], res.units_read)
    if not blocks and not warns:
        return "%s No block or warn findings. %s" % (head, candidate_line(cands))
    tail = [candidate_line(cands), CLOSING]
    shown, body = 0, []
    total = mine + blocks + warns
    # Room for the head, the tail and a worst-case "more" line.
    budget = CAP - len(head) - sum(len(t) + 1 for t in tail) - 200
    used, full = 0, False
    groups = (("Findings on the lines this edit touched (marked *):", mine, True),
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
        rest = total[shown:]
        nb = sum(1 for f in rest if f["severity"] == "block")
        lines.append("%d more not shown here (%d block, %d warn); run pv check %s for the full list." % (
            len(rest), nb, len(rest) - nb, display))
    return "\n".join(lines + tail)


DEADLINE = 45  # seconds, against the 60 the harness gives the hook in hooks.json. Past it, no context.
READ_SECONDS = 30  # the most the check itself may take, leaving room for the voice to load


def main():
    data = pvhook.read_input()
    if data.get("tool_name") not in ("Write", "Edit"):
        return
    tin = data.get("tool_input") or {}
    path = tin.get("file_path") if isinstance(tin, dict) else None
    if not isinstance(path, str) or not path:
        return
    cwd = pvhook.enter_cwd(data)
    from plainvoice.piece import find_piece
    piece = find_piece(path)
    if piece is None:
        return
    p = Path(path)
    if not p.is_file():
        return
    from plainvoice.check import check_seconds, check_with_voice, read_draft
    # pv check reads the draft this way too, line endings kept, so lines and excerpts match it.
    text, _ = read_draft(p)
    store = pvhook.resolve_voice(cwd)
    try:
        display = piece.draft_rel
    except Exception:
        display = path
    # The read runs in a child process the core stops after limits.check_seconds. It reports a
    # U-TIMEOUT block finding then, so a draft too slow to read fails rather than passing unread.
    # The budget is held under this hook's own deadline (see pvhook), so the finding gets back.
    seconds = min(check_seconds(store.dials_override() if store else None), READ_SECONDS)
    res = check_with_voice(text, store, path=display, bounded=True, seconds=seconds)
    note = "voice %s" % store.voice().get("name", store.path) if store else "no voice, shipped defaults"
    touched = touched_lines(text, tin) if data.get("tool_name") == "Edit" else set()
    pvhook.emit_context(EVENT, render(display, piece.slug, note, res, touched))


if __name__ == "__main__":
    pvhook.run("draft_check", main, deadline=DEADLINE, started=START)
