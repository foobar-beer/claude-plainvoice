#!/usr/bin/env python3
"""Check that a repair round changed only the paragraphs its findings point at.

Usage: scope_check.py BEFORE_SEGMENT.json AFTER_SEGMENT.json FINDINGS.json
           [--stance PLAN DRAFT_BEFORE DRAFT_AFTER FACTS_ARTIFACT DROPPED]

BEFORE and AFTER are `pv segment --json` of the draft before and after the
writer's round. FINDINGS is the file the writer was given, either
`pv findings --json` or `pv check --json`; both hold a `findings` list whose
rows carry the `line` of the draft before the round.

A unit of the old draft that the round changed or deleted has to sit in a
paragraph that holds a finding. A unit the round added has to land in or
beside such a paragraph, unless a finding with no line (a missing must fact,
for example) gave the writer a reason to add text anywhere.

With --stance it also guards the author's own material. FACTS_ARTIFACT is a
copy of the stored facts artifact of the draft before the round, whose map
says which units carry a stance id. A unit that carries one may change only
when a finding sits on that unit itself. PLAN is the writer's plan file. Its
lines of the form

    keep: O1 | JUnit coverage | integration tests | LOT

list the exact strings of each stance item's concrete items and attitude
markers. A string the draft held before the round and lost in it fails the
round, unless DROPPED (one string per line, from the writer's return) names
it.

Prints one line per problem and exits 1 when there is any. Prints
"scope: every changed paragraph holds a finding" and exits 0 otherwise.
"""
import difflib
import json
import os
import sys


def load(path):
    with open(path) as fh:
        return json.load(fh)


def stance_problems(before, after, lines, plan, draft_before, draft_after, facts, dropped):
    out = []
    art = load(facts)
    stance_sha = {r.get("text_sha") for r in art.get("map", []) if any(str(i).startswith("O") for i in r.get("facts", []))}
    after_sha = {u["text_sha"] for u in after}
    for u in before:
        if u["text_sha"] in stance_sha and u["text_sha"] not in after_sha:
            hit = any(l is not None and u["line"] <= l <= u.get("end_line", u["line"]) for l in lines)
            if not hit:
                text = u["text"] if len(u["text"]) <= 100 else u["text"][:97] + "..."
                out.append("line %d carries a stance item and changed with no finding on it: %s" % (u["line"], text))
    keep = []
    for line in open(plan):
        if line.strip().lower().startswith("keep:"):
            parts = [p.strip() for p in line.split(":", 1)[1].split("|")]
            keep += [(parts[0], p) for p in parts[1:] if p]
    gone_ok = {l.strip() for l in open(dropped) if l.strip()} if os.path.exists(dropped) else set()
    old, new = open(draft_before).read(), open(draft_after).read()
    for sid, k in keep:
        if k in old and k not in new and k not in gone_ok:
            out.append("%s lost \"%s\" and the writer's return does not name it as dropped" % (sid, k))
    return out


def main(argv):
    stance = None
    if "--stance" in argv:
        i = argv.index("--stance")
        stance, argv = argv[i + 1:], argv[:i]
        if len(stance) != 5:
            sys.stderr.write(__doc__)
            return 2
    if len(argv) != 4:
        sys.stderr.write(__doc__)
        return 2
    before, after, found = load(argv[1]), load(argv[2]), load(argv[3])
    rows = found.get("findings", []) if isinstance(found, dict) else found
    lines = [r.get("line") for r in rows]
    lineless = any(l is None for l in lines)

    licensed = set()
    for unit in before:
        for l in lines:
            if l is not None and unit["line"] <= l <= unit.get("end_line", unit["line"]):
                licensed.add(unit["para"])

    def para_text(p):
        return " ".join(u["text"] for u in before if u["para"] == p)

    touched = {}
    sm = difflib.SequenceMatcher(a=[u["text_sha"] for u in before], b=[u["text_sha"] for u in after],
                                 autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            continue
        if op in ("replace", "delete"):
            for u in before[i1:i2]:
                if u["para"] not in licensed:
                    touched.setdefault(u["para"], "changed")
        if op == "insert" and not lineless:
            near = {before[k]["para"] for k in (i1 - 1, i1) if 0 <= k < len(before)}
            if near and not near & licensed:
                for p in sorted(near):
                    touched.setdefault(p, "text added beside it")

    extra = stance_problems(before, after, lines, *stance) if stance else []
    if not touched and not extra:
        print("scope: every changed paragraph holds a finding")
        return 0
    for line in extra:
        print(line)
    for p in sorted(touched):
        units = [u for u in before if u["para"] == p]
        text = para_text(p)
        print("paragraph %d (lines %d-%d), %s with no finding: %s" % (
            p, units[0]["line"], units[-1].get("end_line", units[-1]["line"]), touched[p],
            text if len(text) <= 100 else text[:97] + "..."))
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
