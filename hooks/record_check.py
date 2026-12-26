#!/usr/bin/env python3
"""PostToolUse and PostToolUseFailure check of a Bash call: did the .plainvoice tree change outside pv?

The floor guard stored a snapshot of every watched tree before the call
(recordwatch.begin_call). This hook takes the snapshot after it and reports
every change pv did not make, to the model as context and to the author as
a system message: the files, the command, whether they now match the last
commit and what the gate says now. A plain pv command the guard read and
allowed passes without a word when its changes are ones pv makes. A
change made between two calls (a background process, another shell) is
reported here too, at the first call after it.

The comparison runs before the hook forks (see pvhook), so it is done and
stored whatever happens next. Reading the gate needs the library and may
take long on a big draft. When it does not finish, the report still goes
out with a line saying the gate was not read.
"""

import time

START = time.monotonic()  # the limits count from here, before the imports

import pvhook
import recordwatch

EVENTS = ("PostToolUse", "PostToolUseFailure")
CAP = 4000
NOTICE_CAP = 600
GATE_UNREAD = "The gate was not read in time; run pv gate --draft <the draft> for each piece named above."
ONLY_PV = ("Only pv writes a piece's record (pv audit ingest, pv waive, pv external run). The gate honors only "
           "files whose bytes match what pv recorded, so a record changed any other way fails the gate. Tell the "
           "author what changed and do not repair the record by hand.")


def _cmd(text, limit=200):
    text = pvhook.visible(" ".join((text or "").split()))
    return text if len(text) <= limit else text[:limit - 3] + "..."


def explain(report):
    """The words for one tree's changes, without the gate. Returns (context lines, notice) or None."""
    lines, short = [], []
    during = report.unexplained
    if during:
        record = [c for c in during if c.record]
        what = "record of a plainvoice piece" if record else "plainvoice tree"
        why = ("pv ran, yet these are not changes pv makes" if report.pv_only else
               "The command is not a plain pv command the guard read and allowed")
        lines.append("plainvoice: the %s changed while this Bash command ran. %s. Command: `%s`. Changed: %s." % (
            what, why, _cmd(report.command), recordwatch.describe(during)))
        sha, match = recordwatch.head_match(report.root, during, report.after)
        if match:
            lines.append("Every changed file now matches the last commit (%s), as after a branch switch, a checkout "
                         "or a reset, so the change may be intended." % sha)
        short.append("changed by `%s`: %s" % (_cmd(report.command, 80), recordwatch.describe(during, 3)))
    if report.between:
        pv_like = all(recordwatch.pv_could_make(c) for c in report.between)
        lines.append("plainvoice: the record of a plainvoice piece changed between two Bash calls, so something "
                     "outside them changed it (pv in a terminal, another session, a background process, git): "
                     "%s.%s" % (recordwatch.describe(report.between),
                                " pv makes changes of this kind itself, as when the author runs pv in a terminal. "
                                "The hooks cannot tell who made them." if pv_like else ""))
        short.append("changed outside the session's calls: %s" % recordwatch.describe(report.between, 3))
    if not lines:
        return None
    return lines, short


def gate_lines(report):
    """What the gate says now for every piece the report names."""
    from plainvoice import piece as PC
    from session_context import gate_line
    store = pvhook.resolve_voice(report.root)
    changes = report.unexplained + report.between
    out = []
    if recordwatch.all_pieces_gone(changes):
        out.append("The .plainvoice tree or its pieces directory is gone, so pv has no record of any piece here.")
    for slug in recordwatch.pieces_of(changes):
        p = PC.Piece(report.root, slug)
        if not p.exists():
            out.append("Piece %s no longer exists, so pv has no record of it." % slug)
            continue
        try:
            out.append("The gate for piece %s now says: %s." % (slug, gate_line(p, store)))
        except Exception as exc:  # noqa: BLE001 (the line says what pv said)
            out.append("The gate for piece %s could not be read (%s). Run pv gate --draft %s." % (
                slug, " ".join(str(exc).split())[:160], getattr(p, "draft_rel", "<the draft>")))
    return out


def compose(parts, gates):
    """The context and the author's notice from (report, (lines, short)) parts and the gate lines."""
    lines, short = [], []
    for _, (ls, sh) in parts:
        lines += ls
        short += sh
    lines += gates
    lines.append(ONLY_PV)
    text = "\n".join(lines)
    if len(text) > CAP:
        text = text[:CAP - 3] + "..."
    note = "plainvoice: " + "; ".join(short)
    if len(note) > NOTICE_CAP:
        note = note[:NOTICE_CAP - 3] + "..."
    return text, note


def end_call(data):
    """Runs before the fork: the comparison of every watched tree, stored as the new last snapshot."""
    if data.get("tool_name") != "Bash":
        return []
    tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    cmd = tin.get("command") if isinstance(tin.get("command"), str) else ""
    parts = []
    for root in recordwatch.watched_roots(data.get("cwd") if isinstance(data.get("cwd"), str) else None):
        report = recordwatch.end_call(root, data.get("tool_use_id"), cmd)
        words = None if report.empty() else explain(report)
        if words:
            parts.append((report, words))
    return parts


def event_of(data):
    ev = data.get("hook_event_name")
    return ev if ev in EVENTS else "PostToolUse"


def main():
    data = pvhook.read_input()
    parts = pvhook.prepared() or []
    if not parts:
        return
    gates = []
    for report, _ in parts:
        gates += gate_lines(report)
    text, note = compose(parts, gates)
    pvhook.emit_context(event_of(data), text, note)


def fallback(data, why):
    parts = pvhook.prepared() or []
    if not parts:
        return None
    text, note = compose(parts, [GATE_UNREAD])
    return pvhook.context_object(event_of(data), text, note)


DEADLINE = 16  # seconds of wall time, against the 20 the harness gives the hook in hooks.json
CPU = 8


if __name__ == "__main__":
    pvhook.run("record_check", main, deadline=DEADLINE, cpu=CPU, started=START, fallback=fallback, prepare=end_call)
