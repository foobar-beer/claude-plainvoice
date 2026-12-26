#!/usr/bin/env python3
"""SessionStart context: which voice is active and what it binds.

When a plainvoice 2 voice resolves, the model gets a short note at the start
of the session: the voice, its rules, the floor dials that block, the open
pieces with their gate state and the standing order to run the teach skill
on every correction.

It also compares each watched .plainvoice tree with the last snapshot the
hooks took (recordwatch.compare_last), so a change made while no session
watched (another shell, a background process, a branch switch, pv in a
terminal) is reported at the start of the next session, to the model and to
the author. With no voice and no change there is no output.
"""

import time

START = time.monotonic()  # the deadline counts from here, before the imports

import pvhook
import recordwatch

EVENT = "SessionStart"
CAP = 1500
MAX_PIECES = 6
TEACH = ("Whenever the author rejects, rewrites or complains about a line of prose, run the plainvoice:teach "
         "skill in that same turn, before anything else.")


def floor_summary(store):
    """The floor dials that block, as short labels."""
    from floor_guard import blocking_floor
    dials = store.dials()
    floor = dials.get("floor", {})
    names = {"F-DASH": "long dash", "F-ATTR": "AI attribution", "F-COMMA-AND": "comma before and",
             "F-AND-NEG": "and with a negation", "F-COLON-DASH": "colon as a dash",
             "F-BANNED": "%d banned phrase%s" % (len(floor.get("banned_phrases") or []),
                                                 "" if len(floor.get("banned_phrases") or []) == 1 else "s"),
             "F-SPELL": "spelling", "F-NUM": "numerals"}
    out = [names[c] for c in blocking_floor(dials, store.rules())]
    reach = [w for w, on in (("code comments", floor.get("code_comments")),
                             ("commit and gh messages", floor.get("commit_messages"))) if on]
    line = "Floor that blocks writes: %s." % ", ".join(out)
    if reach:
        line += " The guard also reads %s." % " and ".join(reach)
    return line


def _plural(n, word):
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def gate_line(piece, store):
    """How the gate stands for one piece, in the words pv gate uses.

    A pass that rests on author waivers says how many, as pv piece list
    does. A fail names the first conditions that fail, so the model knows
    what is missing (a voice reader verdict, a must fact the draft dropped).
    """
    from plainvoice import piece as PC
    try:
        Draft, load_artifacts, readers, evaluate = PC.Draft, PC.load_artifacts, PC.READERS, PC.evaluate
    except AttributeError:
        if hasattr(PC, "gate_summary"):
            state, waivers = PC.gate_summary(piece, store)
        else:
            state, waivers = PC.gate_state(piece, store), 0
        return {"no audit": "no audit yet", "pass": "gate passes", "fail": "gate fails"}.get(state, state) + (
            " with %s" % _plural(waivers, "author waiver") if waivers else "")
    draft = Draft(piece.draft_path)
    if not draft.exists or not any(i in load_artifacts(piece, draft.sha) for i in readers):
        return "no audit yet"
    res = evaluate(piece, store)
    failing = [c.name for c in res.conds if not c.ok]
    if failing:
        shown = "; ".join(failing[:2])
        more = "; %d more" % (len(failing) - 2) if len(failing) > 2 else ""
        return "gate fails on %s: %s%s" % (_plural(len(failing), "condition"), shown, more)
    if res.waivers:
        return "gate passes with %s" % _plural(len(res.waivers), "author waiver")
    return "gate passes"


def pieces_summary(store, cwd):
    from plainvoice.piece import all_pieces
    from plainvoice.voice import project_root
    root = project_root(cwd=cwd)
    if root is None:
        return None
    pieces = all_pieces(root)
    if not pieces:
        return None
    parts = []
    for p in pieces[:MAX_PIECES]:
        try:
            parts.append("%s (%s, %s)" % (p.slug, p.draft_rel, gate_line(p, store)))
        except Exception:
            parts.append("%s (gate unreadable, run pv gate --piece %s)" % (p.slug, p.slug))
    line = "Pieces: %s" % "; ".join(parts)
    if len(pieces) > MAX_PIECES:
        line += "; %d more (pv piece list)" % (len(pieces) - MAX_PIECES)
    return line + "."


def rules_line(rules, budget):
    """Rule titles within budget characters, cut with a count of the rest."""
    titles = [str(r.get("title") or r.get("id")) for r in rules if isinstance(r, dict)]
    if not titles:
        return "Rules: none yet."
    head = "Rules (%d): " % len(titles)
    shown = []
    for k, t in enumerate(titles):
        rest = len(titles) - k - 1
        more = "; %d more (pv rule list)." % rest if rest else "."
        cand = head + "; ".join(shown + [t]) + more
        if len(cand) > budget:
            break
        shown.append(t)
    if not shown:
        return ("%sall %d listed by pv rule list." % (head, len(titles)))[:budget]
    rest = len(titles) - len(shown)
    return head + "; ".join(shown) + ("; %d more (pv rule list)." % rest if rest else ".")


def build(store, cwd):
    v = store.voice()
    first = 'plainvoice voice "%s" is active, stored at %s.' % (v.get("name") or "unnamed", store.path)
    floor = floor_summary(store)
    pieces = pieces_summary(store, cwd)
    fixed = [first, floor] + ([pieces] if pieces else []) + [TEACH]
    room = CAP - 1 - sum(len(x) + 1 for x in fixed)
    if pieces and room < 80:
        # Pieces give way first, rules keep a short line.
        fixed.remove(pieces)
        room = CAP - 1 - sum(len(x) + 1 for x in fixed)
    lines = fixed[:2] + [rules_line(store.rules(), max(room, 40))] + fixed[2:]
    text = "\n".join(lines)
    return text if len(text) < CAP else text[:CAP - 4].rstrip() + "..."


DEADLINE = 25  # seconds of wall time, against the 30 the harness gives the hook in hooks.json
CPU = 15
RECORD_CAP = 2000  # characters of the record report, after the note of at most CAP
NOT_BUILT = ("plainvoice could not build its session note within its limit (%s). Run pv voice show and pv piece "
             "list to see the voice and the pieces.")


def record_changes(data):
    """Runs before the fork: what changed in each watched tree since the hooks last looked."""
    out = []
    for root in recordwatch.watched_roots(data.get("cwd") if isinstance(data.get("cwd"), str) else None):
        changes, _ = recordwatch.compare_last(root)
        if changes:
            out.append((root, changes))
    return out


def record_text(found):
    """(context, notice) for the changes record_changes found, or (None, None)."""
    if not found:
        return None, None
    lines, short = [], []
    for root, changes in found:
        pv_like = all(recordwatch.pv_could_make(c) for c in changes)
        lines.append("plainvoice: the .plainvoice tree of %s changed since the hooks last looked, while no Bash call "
                     "of a session was running (pv in a terminal, another session, a background process, git): %s.%s"
                     % (root, recordwatch.describe(changes),
                        " pv makes changes of this kind itself, so they may be the author's own pv runs. The "
                        "hooks cannot tell who made them. Mention them to the author." if pv_like else
                        " Some of them are not changes pv makes. The gate fails on a record pv did not write, so "
                        "tell the author before anything else."))
        short.append(recordwatch.describe(changes, 3))
    note = "plainvoice: changed since the last session: " + "; ".join(short)
    text = "\n".join(lines)
    if len(text) > RECORD_CAP:
        text = text[:RECORD_CAP - 3].rstrip() + "..."
    return text, (note if len(note) <= 600 else note[:597] + "...")


def main():
    data = pvhook.read_input()
    cwd = pvhook.enter_cwd(data)
    rec, note = record_text(pvhook.prepared())
    store = pvhook.resolve_voice(cwd)
    if store is None:
        if rec:
            pvhook.emit_context(EVENT, rec, note)
        return
    text = build(store, cwd)
    pvhook.emit_context(EVENT, text + ("\n" + rec if rec else ""), note)


def fallback(data, why):
    rec, note = record_text(pvhook.prepared())
    limit = ("%g s of CPU, %g s of wall time" % (pvhook.shorter_deadline(CPU), pvhook.shorter_deadline(DEADLINE))
             if why == "timeout" else "it failed; the error is in hook-errors.log in the plainvoice cache")
    text = NOT_BUILT % limit
    return pvhook.context_object(EVENT, text + ("\n" + rec if rec else ""), note or text)


if __name__ == "__main__":
    pvhook.run("session_context", main, deadline=DEADLINE, cpu=CPU, started=START, fallback=fallback,
               prepare=record_changes)
