#!/usr/bin/env python3
"""PostToolUse check of a managed draft (Write and Edit).

When the file just written is the draft of a plainvoice piece, the full
deterministic check runs with the resolved voice and its findings go back
to the model as context: every block and warn finding with its fix, the
candidate count and the codes that recur most. Any other file gets nothing.
"""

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


def render(display, slug, voice_note, res):
    counts = res.counts()
    blocks = [f for f in res.findings if f["severity"] == "block"]
    warns = [f for f in res.findings if f["severity"] == "warn"]
    cands = [f for f in res.findings if f["severity"] == "candidate"]
    head = "plainvoice check of %s (piece %s, %s): %d block, %d warn, %d candidate, %d units read." % (
        display, slug, voice_note, counts["block"], counts["warn"], counts["candidate"], len(res.doc.units))
    if not blocks and not warns:
        return "%s No block or warn findings. %s" % (head, candidate_line(cands))
    tail = [candidate_line(cands), CLOSING]
    shown, body = 0, []
    total = blocks + warns
    # Room for the head, the tail and a worst-case "more" line.
    budget = CAP - len(head) - sum(len(t) + 1 for t in tail) - 200
    used, full = 0, False
    for label, group in (("Block findings:", blocks), ("Warn findings:", warns)):
        if full or not group:
            continue
        body.append(label)
        used += len(label) + 1
        for f in group:
            entry = finding_entry(f)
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
    from plainvoice.check import check_with_voice, read_draft
    # pv check reads the draft this way too, line endings kept, so lines and excerpts match it.
    text, _ = read_draft(p)
    store = pvhook.resolve_voice(cwd)
    try:
        display = piece.draft_rel
    except Exception:
        display = path
    res = check_with_voice(text, store, path=display)
    note = "voice %s" % store.voice().get("name", store.path) if store else "no voice, shipped defaults"
    pvhook.emit_context(EVENT, render(display, piece.slug, note, res))


if __name__ == "__main__":
    pvhook.run("draft_check", main)
