#!/usr/bin/env python3
"""Check that a repair round changed only the paragraphs its findings point at.

Usage: scope_check.py BEFORE_SEGMENT.json AFTER_SEGMENT.json FINDINGS.json

BEFORE and AFTER are `pv segment --json` of the draft before and after the
writer's round. FINDINGS is the file the writer was given, either
`pv findings --json` or `pv check --json`; both hold a `findings` list whose
rows carry the `line` of the draft before the round.

A unit of the old draft that the round changed or deleted has to sit in a
paragraph that holds a finding. A unit the round added has to land in or
beside such a paragraph, unless a finding with no line (a missing must fact,
for example) gave the writer a reason to add text anywhere.

Prints one line per paragraph the round touched without a finding and exits
1 when there is any. Prints "scope: every changed paragraph holds a finding"
and exits 0 otherwise.
"""
import difflib
import json
import sys


def load(path):
    with open(path) as fh:
        return json.load(fh)


def main(argv):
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

    if not touched:
        print("scope: every changed paragraph holds a finding")
        return 0
    for p in sorted(touched):
        units = [u for u in before if u["para"] == p]
        text = para_text(p)
        print("paragraph %d (lines %d-%d), %s with no finding: %s" % (
            p, units[0]["line"], units[-1].get("end_line", units[-1]["line"]), touched[p],
            text if len(text) <= 100 else text[:97] + "..."))
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
