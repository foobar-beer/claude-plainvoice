#!/usr/bin/env python3
"""List the brief items that could answer each finding, for the rewrite sort.

Usage: fact_lookup.py BRIEF.json FACTS_ARTIFACT.json NOUNS.txt [NAMED.txt]

BRIEF is the piece's brief.json (`pv brief path --piece <slug>`). FACTS_ARTIFACT
is the stored facts artifact of the current draft, whose map says which ids
the draft carries. NOUNS has one line per finding:

    coldread:cr009 | credentials file; file shape

Each phrase after the bar is a key noun of what the finding asks for. A fact
or stance item matches a phrase when every word of the phrase starts a word
of its claim or quote, so "credential" matches "credentials". NAMED, when
given, holds one line per fact already named to the writer in an earlier
round, as "F23 | 1 | coldread:cr010".

Prints markdown, one section per finding with every match, its weight,
whether the draft carries it and the round it was named in. The last line
of each section is the sort: "writer" when some match was not yet named in
an earlier round, "author" when there is no match or every match was named
already.
"""
import json
import re
import sys

WORD = re.compile(r"[a-z0-9_]+")


def stem(w):
    for end in ("ies", "es", "s"):
        if len(w) > len(end) + 3 and w.endswith(end):
            return w[: -len(end)] + ("y" if end == "ies" else "")
    return w


def matches(phrase, text):
    words = WORD.findall(text.lower())
    want = [stem(w) for w in WORD.findall(phrase.lower())]
    return bool(want) and all(any(w.startswith(t) for w in words) for t in want)


def main(argv):
    if len(argv) not in (4, 5):
        sys.stderr.write(__doc__)
        return 2
    brief = json.load(open(argv[1]))
    art = json.load(open(argv[2]))
    carried = {i for row in art.get("map", []) for i in row.get("facts", [])}
    named = {}
    if len(argv) == 5:
        for line in open(argv[4]):
            parts = [p.strip() for p in line.split("|")]
            if len(parts) >= 2 and parts[0]:
                named.setdefault(parts[0], parts[1])
    items = []
    for f in brief.get("facts", []):
        items.append((f["id"], f.get("weight", "must"), f.get("claim", "") + " " + (f.get("source") or {}).get("quote", "")))
    for o in brief.get("stance", []):
        items.append((o["id"], "stance", o.get("claim", "") + " " + o.get("quote", "")))

    for line in open(argv[3]):
        if "|" not in line:
            continue
        fid, nouns = (p.strip() for p in line.split("|", 1))
        phrases = [p.strip() for p in nouns.split(";") if p.strip()]
        print("## %s" % fid)
        print("key nouns: %s" % "; ".join(phrases))
        hits = [(i, w) for i, w, text in items if any(matches(p, text) for p in phrases)]
        fresh = False
        for i, w in hits:
            state = "in the draft" if i in carried else "left out"
            was = named.get(i)
            if was is None:
                fresh = True
            print("- %s (%s, %s%s)" % (i, w, state, ", named in round %s" % was if was else ""))
        if not hits:
            print("- no fact or stance item matches")
        print("sort: %s" % ("writer" if fresh else "author"))
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
