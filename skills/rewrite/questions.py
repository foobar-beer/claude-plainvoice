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

  questions.py ask LEDGER ROUND FROM GROUP KEY QUESTION
      A question with no finding behind it, such as a stated rule of the
      author against a corpus metric. KEY names it, as in metric:short-share.
      It stays open until the author answers it.

  questions.py update LEDGER FINDINGS.json SEGMENT.json ROUND
      FINDINGS and SEGMENT belong to the draft after ROUND. An entry
      follows an open finding of the same instrument and code that sits on
      the same unit text or quotes an overlapping excerpt, takes its id and
      keeps the round it first came from. Sharing a sentence does not make
      two findings ask the same thing, so every carried line is a proposal
      to check. An entry no finding follows that way is marked unmatched,
      since a fresh reader may raise the same thing on another sentence.
      Prints one line per carried and per unmatched entry.

  questions.py unlink LEDGER ID
      Undoes a carry whose new finding asks something else. The entry is
      marked unmatched again.

  questions.py same LEDGER OLD_ID NEW_ID FINDINGS.json SEGMENT.json
      Links an unmatched entry to the new finding that asks the same thing.
      An unmatched entry still holding NEW_ID from an earlier audit does
      not block the link, since its id belongs to that audit's numbering.

  questions.py prune LEDGER ROUND
      Closes every entry still unmatched, moving it to the "closed" list
      with ROUND. Prints one line per closed entry.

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


def live(led, fid, but=None):
    """The open entry that holds fid for the current audit, if any.

    An unmatched entry keeps the id an earlier audit gave its finding. Every
    audit numbers its findings from 1 again, so that old id can be the id of
    a new finding that asks something else. It never blocks one."""
    return next((x for x in led["open"] if x["id"] == fid and "unmatched" not in x and x is not but), None)


def same(entry, row, segment):
    if row.get("instrument") != entry["instrument"] or row.get("code") != entry.get("code"):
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
    if live(led, fid):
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


def cmd_ask(a):
    ledger_path, rnd, src, group, key, question = a
    if src not in ("sort", "writer") or group not in dict(GROUPS):
        sys.exit("questions.py: FROM is sort or writer, GROUP is fact, decision or source")
    led = load(ledger_path, {"open": [], "closed": []})
    if any(e["id"] == key for e in led["open"]):
        print("already asked: %s" % key)
        return 0
    led["open"].append({"id": key, "first_id": key, "round": int(rnd), "from": src, "group": group,
                        "question": question.strip(), "instrument": None, "code": None, "excerpt": None,
                        "unit": None})
    save(ledger_path, led)
    print("asked: %s (round %s, from %s)" % (key, rnd, src))
    return 0


def cmd_update(a):
    ledger_path, findings, segment, rnd = a
    led = load(ledger_path, {"open": [], "closed": []})
    seg, open_rows = load(segment), [r for r in rows(findings) if r.get("status", "open") == "open"]
    taken = set()
    for e in led["open"]:
        if e.get("instrument") is None:
            continue
        row = next((r for r in open_rows if r["id"] not in taken and same(e, r, seg)), None)
        if row is None:
            e["unmatched"] = int(rnd)
            print("unmatched: %s (asked in round %d)" % (e["id"], e["round"]))
            continue
        taken.add(row["id"])
        print("carried: %s is now %s, check that it asks the same thing" % (e["id"], row["id"]))
        e.setdefault("before", []).append(e["id"])
        relink(e, row, seg)
    save(ledger_path, led)
    return 0


def relink(e, row, seg):
    e["id"], e["excerpt"], e["code"] = row["id"], row.get("excerpt"), row.get("code")
    e["unit"] = unit_at(seg, row.get("line")) or e.get("unit")
    e.pop("unmatched", None)


def cmd_same(a):
    ledger_path, old, new, findings, segment = a
    led = load(ledger_path, {"open": [], "closed": []})
    held = [x for x in led["open"] if x["id"] == old]
    e = next((x for x in held if "unmatched" in x), held[0] if held else None)
    row = next((r for r in rows(findings) if r.get("id") == new), None)
    if e is None or row is None:
        sys.exit("questions.py: no open entry %s or no finding %s" % (old, new))
    if live(led, new, but=e):
        sys.exit("questions.py: %s already has an entry" % new)
    relink(e, row, load(segment))
    save(ledger_path, led)
    print("carried: %s is now %s" % (old, new))
    return 0


def cmd_unlink(a):
    ledger_path, fid = a
    led = load(ledger_path, {"open": [], "closed": []})
    e = live(led, fid)
    if e is None:
        sys.exit("questions.py: no open entry %s" % fid)
    prev = e.get("before") or []
    if prev:
        e["id"] = prev.pop()
    e["unmatched"] = -1
    save(ledger_path, led)
    print("unmatched: %s (asked in round %d)" % (e["id"], e["round"]))
    return 0


def cmd_prune(a):
    ledger_path, rnd = a
    led = load(ledger_path, {"open": [], "closed": []})
    kept = []
    for e in led["open"]:
        if "unmatched" in e:
            e["closed_in_round"] = int(rnd)
            led["closed"].append(e)
            print("closed: %s (asked in round %d)" % (e["id"], e["round"]))
        else:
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
    cmds = {"add": (cmd_add, 8), "ask": (cmd_ask, 6), "update": (cmd_update, 4), "same": (cmd_same, 5), "unlink": (cmd_unlink, 2),
            "prune": (cmd_prune, 2),
            "render": (cmd_render, 2)}
    if len(argv) < 2 or argv[1] not in cmds or len(argv) - 2 != cmds[argv[1]][1]:
        sys.stderr.write(__doc__)
        return 2
    return cmds[argv[1]][0](argv[2:])


if __name__ == "__main__":
    sys.exit(main(sys.argv))
