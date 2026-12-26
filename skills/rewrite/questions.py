#!/usr/bin/env python3
"""Keep the rewrite loop's questions for the author across rounds.

The ledger is a JSON file in WORK. Entries are added as findings turn into
questions, carried from round to round under the new id each audit gives
the same finding and dropped only once that finding is closed.

  questions.py add LEDGER FINDINGS.json SEGMENT.json ROUND FROM GROUP ID QUESTION
      FROM is "sort" or "writer". GROUP is "fact", "decision" or "source".
      FINDINGS and SEGMENT are the findings file and `pv segment --json` of
      the draft the finding was raised on. An id already in the ledger is
      left as it is.

  questions.py update LEDGER FINDINGS.json SEGMENT.json ROUND
      FINDINGS and SEGMENT belong to the draft after ROUND. An entry stays
      when an open finding of the same instrument sits on the same unit
      text or quotes an overlapping excerpt. It then takes that finding's
      id and keeps the round it first came from. Every other entry is
      closed and moves to the ledger's "closed" list with the round.
      Prints one line per carried and per closed entry.

  questions.py render LEDGER SLUG
      Prints questions.md, grouped and numbered straight through.
"""
import json
import os
import re
import sys

GROUPS = [("fact", "Facts only you can give"), ("decision", "Decisions"), ("source", "Sources to point to")]
SPACE = re.compile(r"\s+")


def norm(s):
    return SPACE.sub(" ", (s or "").strip()).lower()


def load(path, default=None):
    if default is not None and not os.path.exists(path):
        return default
    with open(path) as fh:
        return json.load(fh)


def save(path, data):
    with open(path, "w") as fh:
        json.dump(data, fh, indent=2)


def unit_at(segment, line):
    if line is None:
        return None
    for u in segment:
        if u["line"] <= line <= u.get("end_line", u["line"]):
            return norm(u["text"])
    return None


def rows(findings_path):
    d = load(findings_path)
    return d.get("findings", []) if isinstance(d, dict) else d


def same(entry, row, segment):
    if row.get("instrument") != entry["instrument"]:
        return False
    if entry.get("unit") and unit_at(segment, row.get("line")) == entry["unit"]:
        return True
    a, b = norm(entry.get("excerpt")), norm(row.get("excerpt"))
    return bool(a and b) and (a in b or b in a)


def cmd_add(a):
    ledger_path, findings, segment, rnd, src, group, fid, question = a
    if src not in ("sort", "writer") or group not in dict(GROUPS):
        sys.exit("questions.py: FROM is sort or writer, GROUP is fact, decision or source")
    led = load(ledger_path, {"open": [], "closed": []})
    if any(e["id"] == fid for e in led["open"]):
        print("already asked: %s" % fid)
        return 0
    row = next((r for r in rows(findings) if r.get("id") == fid), None)
    if row is None:
        sys.exit("questions.py: no finding %s in %s" % (fid, findings))
    led["open"].append({"id": fid, "first_id": fid, "round": int(rnd), "from": src, "group": group,
                        "question": question.strip(), "instrument": row.get("instrument"),
                        "code": row.get("code"), "excerpt": row.get("excerpt"),
                        "unit": unit_at(load(segment), row.get("line"))})
    save(ledger_path, led)
    print("asked: %s (round %s, from %s)" % (fid, rnd, src))
    return 0


def cmd_update(a):
    ledger_path, findings, segment, rnd = a
    led = load(ledger_path, {"open": [], "closed": []})
    seg, open_rows = load(segment), [r for r in rows(findings) if r.get("status", "open") == "open"]
    taken, kept = set(), []
    for e in led["open"]:
        row = next((r for r in open_rows if r["id"] not in taken and same(e, r, seg)), None)
        if row is None:
            e["closed_in_round"] = int(rnd)
            led["closed"].append(e)
            print("closed: %s (asked in round %d)" % (e["id"], e["round"]))
            continue
        taken.add(row["id"])
        if row["id"] != e["id"]:
            print("carried: %s is now %s" % (e["id"], row["id"]))
        e["id"], e["excerpt"] = row["id"], row.get("excerpt")
        e["unit"] = unit_at(seg, row.get("line")) or e.get("unit")
        kept.append(e)
    led["open"] = kept
    save(ledger_path, led)
    return 0


def cmd_render(a):
    ledger_path, slug = a
    led = load(ledger_path, {"open": [], "closed": []})
    out = ["# Questions for the author, piece %s" % slug, "",
           "Answer each in one line. /plainvoice:brief %s takes the answers in this order." % slug]
    n = 0
    for key, title in GROUPS:
        group = [e for e in led["open"] if e["group"] == key]
        if not group:
            continue
        out += ["", "## " + title]
        for e in group:
            n += 1
            first = "" if e["first_id"] == e["id"] else ", first raised as %s" % e["first_id"]
            who = "the writer" if e["from"] == "writer" else "the sort"
            out.append("%d. %s (round %d, from %s%s). %s" % (n, e["id"], e["round"], who, first, e["question"]))
    if n == 0:
        out += ["", "No question is open."]
    print("\n".join(out))
    return 0


def main(argv):
    cmds = {"add": (cmd_add, 8), "update": (cmd_update, 4), "render": (cmd_render, 2)}
    if len(argv) < 2 or argv[1] not in cmds or len(argv) - 2 != cmds[argv[1]][1]:
        sys.stderr.write(__doc__)
        return 2
    return cmds[argv[1]][0](argv[2:])


if __name__ == "__main__":
    sys.exit(main(sys.argv))
