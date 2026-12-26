#!/usr/bin/env python3
"""Keep the rewrite loop's questions for the author across rounds.

The ledger is a JSON file in WORK. Entries are added as findings turn into
questions, carried from round to round under the new id each audit gives
the same finding and closed only once that finding is closed. A closed
question whose finding comes back is reopened with its wording and the
round it was first asked in. The ledger holds questions only. It never
stores, reads or interprets an answer of the author's. Answers go into the
brief as the author's own text through the brief skill.

  questions.py add LEDGER FINDINGS.json SEGMENT.json ROUND FROM GROUP ID QUESTION
      FROM is "sort" or "writer". GROUP is "fact", "decision" or "source".
      FINDINGS and SEGMENT are the findings file and `pv segment --json` of
      the draft the finding was raised on. An id the current audit already
      holds in the ledger is left as it is. A closed entry that asks about
      the same finding is reopened in place of a new one.

  questions.py ask LEDGER ROUND FROM GROUP KEY QUESTION
      A question with no finding behind it, such as a stated rule of the
      author against a corpus metric. KEY names it, as in metric:joiner-so.
      It stays open until the author answers it.

  questions.py update LEDGER FINDINGS.json SEGMENT.json ROUND
      FINDINGS and SEGMENT belong to the draft after ROUND. An entry
      follows an open finding of the same instrument and code that sits on
      the same unit text or quotes an overlapping excerpt, takes its id and
      keeps the round it first came from. Sharing a sentence does not make
      two findings ask the same thing, so every carried line is a proposal
      to check. An entry no finding follows that way is marked unmatched,
      since a fresh reader may raise the same thing on another sentence. A
      closed entry that a new finding follows the same way is reopened.
      Prints one line per carried, reopened and unmatched entry.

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
      Prints questions.md, grouped and numbered straight through, with near
      duplicates merged so the author answers each thing once. An entry
      merged into another (see merge) is shown inside that entry's item with
      its own wording. Two rules merge without being told. Two questions
      with the same words, case and white space aside, are one item. A
      question that names the term of exactly one term:<term> entry (the
      writer's question for a term the brief does not define) and asks
      nothing else, at most one word aside, joins that entry's item. A
      question that asks about nothing but the terms of term entries gets no
      item of its own. Each of those items says it answers it too. Terms
      match as whole words, singular and plural alike.

  questions.py merge LEDGER ID INTO_ID
      Records that the open entry ID asks the same thing as the open entry
      INTO_ID, so render shows both as one item and the author answers
      once. The merge follows INTO_ID through later rounds. Prints one line.

A malformed ledger, findings file or segment file, a missing file or a
ROUND that is no whole number prints one line and exits 2.
"""
import json
import os
import re
import sys

GROUPS = [("fact", "Facts only you can give"), ("decision", "Decisions"), ("source", "Sources to point to")]
SPACE = re.compile(r"\s+")
ENTRY_KEYS = ("id", "first_id", "round", "from", "group", "question")


class Bad(Exception):
    pass


def norm(s):
    return SPACE.sub(" ", (s or "").strip()).lower()


def read_json(path, what):
    if not os.path.isfile(path):
        raise Bad("no %s at %s" % (what, path))
    try:
        with open(path) as fh:
            return json.load(fh)
    except ValueError as e:
        raise Bad("the %s %s is not JSON (%s)" % (what, path, e))


def load_ledger(path, create=False):
    if create and not os.path.exists(path):
        return {"open": [], "closed": []}
    led = read_json(path, "ledger")
    ok = isinstance(led, dict) and all(isinstance(led.get(k), list) for k in ("open", "closed"))
    if ok:
        for e in led["open"] + led["closed"]:
            if not isinstance(e, dict) or any(k not in e for k in ENTRY_KEYS) or not isinstance(e["round"], int):
                ok = False
                break
    if not ok:
        raise Bad("the ledger %s is not a questions ledger: it needs open and closed lists whose entries hold %s"
                  % (path, ", ".join(ENTRY_KEYS)))
    return led


def save(path, data):
    with open(path, "w") as fh:
        json.dump(data, fh, indent=2)


def whole(rnd):
    try:
        return int(rnd)
    except ValueError:
        raise Bad("ROUND is %r, not a whole number" % rnd)


def rows(findings_path):
    d = read_json(findings_path, "findings file")
    out = d.get("findings") if isinstance(d, dict) else None
    if not isinstance(out, list) or not all(isinstance(r, dict) and "id" in r for r in out):
        raise Bad("the findings file %s is not pv findings output, an object whose findings list has ids"
                  % findings_path)
    return out


def segment(path):
    seg = read_json(path, "segment file")
    if not isinstance(seg, list) or not all(isinstance(u, dict) and "line" in u and "text" in u for u in seg):
        raise Bad("the segment file %s is not pv segment --json output, a list of units with line and text" % path)
    return seg


def unit_at(seg, line):
    if not isinstance(line, int):
        return None
    for u in seg:
        if u["line"] <= line <= u.get("end_line", u["line"]):
            return norm(u["text"])
    return None


def live(led, fid, but=None):
    """The open entry that holds fid for the current audit, if any.

    An unmatched entry keeps the id an earlier audit gave its finding. Every
    audit numbers its findings from 1 again, so that old id can be the id of
    a new finding that asks something else. It never blocks one."""
    return next((x for x in led["open"] if x["id"] == fid and "unmatched" not in x and x is not but), None)


def same(entry, row, seg):
    if row.get("instrument") != entry.get("instrument") or row.get("code") != entry.get("code"):
        return False
    if entry.get("unit") and unit_at(seg, row.get("line")) == entry["unit"]:
        return True
    a, b = norm(entry.get("excerpt")), norm(row.get("excerpt"))
    return bool(a and b) and (a in b or b in a)


def relink(e, row, seg):
    e["id"], e["excerpt"], e["code"] = row["id"], row.get("excerpt"), row.get("code")
    e["unit"] = unit_at(seg, row.get("line")) or e.get("unit")
    e.pop("unmatched", None)


def reopen(led, e, row, seg):
    led["closed"].remove(e)
    e.setdefault("before", []).append(e["id"])
    e.pop("closed_in_round", None)
    relink(e, row, seg)
    led["open"].append(e)


def cmd_add(a):
    ledger_path, findings, seg_path, rnd, src, group, fid, question = a
    rnd = whole(rnd)
    if src not in ("sort", "writer") or group not in dict(GROUPS):
        raise Bad("FROM is sort or writer, GROUP is fact, decision or source")
    led = load_ledger(ledger_path, create=True)
    if live(led, fid):
        print("already asked: %s" % fid)
        return 0
    row = next((r for r in rows(findings) if r.get("id") == fid), None)
    if row is None:
        raise Bad("no finding %s in %s" % (fid, findings))
    seg = segment(seg_path)
    back = next((e for e in led["closed"] if e.get("instrument") and same(e, row, seg)), None)
    if back is not None:
        reopen(led, back, row, seg)
        save(ledger_path, led)
        print("reopened: %s, first asked in round %d as %s" % (fid, back["round"], back["first_id"]))
        return 0
    led["open"].append({"id": fid, "first_id": fid, "round": rnd, "from": src, "group": group,
                        "question": question.strip(), "instrument": row.get("instrument"),
                        "code": row.get("code"), "excerpt": row.get("excerpt"),
                        "unit": unit_at(seg, row.get("line"))})
    save(ledger_path, led)
    print("asked: %s (round %s, from %s)" % (fid, rnd, src))
    return 0


def cmd_ask(a):
    ledger_path, rnd, src, group, key, question = a
    rnd = whole(rnd)
    if src not in ("sort", "writer") or group not in dict(GROUPS):
        raise Bad("FROM is sort or writer, GROUP is fact, decision or source")
    led = load_ledger(ledger_path, create=True)
    if any(e["id"] == key for e in led["open"]):
        print("already asked: %s" % key)
        return 0
    led["open"].append({"id": key, "first_id": key, "round": rnd, "from": src, "group": group,
                        "question": question.strip(), "instrument": None, "code": None, "excerpt": None,
                        "unit": None})
    save(ledger_path, led)
    print("asked: %s (round %s, from %s)" % (key, rnd, src))
    return 0


def cmd_update(a):
    ledger_path, findings, seg_path, rnd = a
    rnd = whole(rnd)
    led = load_ledger(ledger_path)
    seg, open_rows = segment(seg_path), [r for r in rows(findings) if r.get("status", "open") == "open"]
    taken = set()
    for e in led["open"]:
        if e.get("instrument") is None:
            continue
        row = next((r for r in open_rows if r["id"] not in taken and same(e, r, seg)), None)
        if row is None:
            e["unmatched"] = rnd
            print("unmatched: %s (asked in round %d)" % (e["id"], e["round"]))
            continue
        taken.add(row["id"])
        print("carried: %s is now %s, check that it asks the same thing" % (e["id"], row["id"]))
        e.setdefault("before", []).append(e["id"])
        relink(e, row, seg)
    for e in list(led["closed"]):
        if not e.get("instrument"):
            continue
        row = next((r for r in open_rows if r["id"] not in taken and same(e, r, seg)), None)
        if row is None:
            continue
        taken.add(row["id"])
        old = e["id"]
        reopen(led, e, row, seg)
        print("reopened: %s is now %s, first asked in round %d, check that it asks the same thing" % (
            old, row["id"], e["round"]))
    save(ledger_path, led)
    return 0


def cmd_same(a):
    ledger_path, old, new, findings, seg_path = a
    led = load_ledger(ledger_path)
    held = [x for x in led["open"] if x["id"] == old]
    e = next((x for x in held if "unmatched" in x), held[0] if held else None)
    row = next((r for r in rows(findings) if r.get("id") == new), None)
    if e is None or row is None:
        raise Bad("no open entry %s or no finding %s" % (old, new))
    if live(led, new, but=e):
        raise Bad("%s already has an entry" % new)
    relink(e, row, segment(seg_path))
    save(ledger_path, led)
    print("carried: %s is now %s" % (old, new))
    return 0


def cmd_unlink(a):
    ledger_path, fid = a
    led = load_ledger(ledger_path)
    e = live(led, fid)
    if e is None:
        raise Bad("no open entry %s" % fid)
    prev = e.get("before") or []
    if prev:
        e["id"] = prev.pop()
    e["unmatched"] = -1
    save(ledger_path, led)
    print("unmatched: %s (asked in round %d)" % (e["id"], e["round"]))
    return 0


def cmd_prune(a):
    ledger_path, rnd = a
    rnd = whole(rnd)
    led = load_ledger(ledger_path)
    kept = []
    for e in led["open"]:
        if "unmatched" in e:
            e["closed_in_round"] = rnd
            led["closed"].append(e)
            print("closed: %s (asked in round %d)" % (e["id"], e["round"]))
        else:
            kept.append(e)
    led["open"] = kept
    save(ledger_path, led)
    return 0


TOKEN = re.compile(r"[a-z0-9_]+")
BOILERPLATE = set("""a an the to in of for and or on at by with from as is are was be it its this that these those
what whats which who whom where when why how does do did doing can could would should will one line lines each
every mean means meaning your their they them reader readers you me my i word words never heard has have had
follow say tell told plain simple just only also so if than then there here into about step steps""".split())


def stem(w):
    if len(w) > 5 and w.endswith("ing"):
        w = w[:-3]
    if len(w) > 4 and w.endswith("ies"):
        w = w[:-3] + "y"
    elif len(w) > 3 and w.endswith("es") and not w.endswith("ses"):
        w = w[:-2]
    elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        w = w[:-1]
    if len(w) > 3 and w.endswith("e"):
        w = w[:-1]
    return w


def stems(text):
    return [stem(t) for t in TOKEN.findall((text or "").lower())]


QUIET = {stem(w) for w in BOILERPLATE} | BOILERPLATE


def term_spans(qs, terms):
    """The terms a question names, longest first, each matched on whole stemmed words that no longer term took."""
    taken, found = [False] * len(qs), []
    for key, ts in sorted(terms, key=lambda t: -len(t[1])):
        k = len(ts)
        for i in range(len(qs) - k + 1):
            if qs[i:i + k] == ts and not any(taken[i:i + k]):
                for j in range(i, i + k):
                    taken[j] = True
                found.append(key)
                break
    return found, [w for w, t in zip(qs, taken) if not t]


def items(entries):
    """Rendered items: [head entry, [entries merged into it], [ids it answers too]]."""
    terms = [(e["id"], stems(e["id"][5:])) for e in entries if e["id"].startswith("term:") and stems(e["id"][5:])]
    head = {e["id"]: [e, [], []] for e in entries}
    first = {e["first_id"]: e["id"] for e in entries}
    order, by_text = [], {}
    for e in entries:
        into = first.get(e.get("merged_into"))
        if into and into != e["id"] and not head[into][0].get("merged_into"):
            head[into][1].append(e)
            continue
        if e["id"].startswith("term:"):
            order.append(e["id"])
            continue
        named, rest = term_spans(stems(e["question"]), terms)
        left = [w for w in rest if w not in QUIET]
        if len(named) == 1 and len(left) <= 1:
            head[named[0]][1].append(e)
            continue
        if len(named) > 1 and not left:
            for key in named:
                head[key][2].append(e["id"])
            continue
        text = norm(e["question"])
        if text in by_text:
            head[by_text[text]][1].append(e)
            continue
        by_text[text] = e["id"]
        order.append(e["id"])
    return [head[k] for k in order]


def cmd_render(a):
    ledger_path, slug = a
    led = load_ledger(ledger_path)
    out = ["# Questions for the author, piece %s" % slug, "",
           "Answer each in one line. /plainvoice:brief %s takes the answers in this order." % slug]
    n = 0
    who = {"writer": "the writer", "sort": "the sort"}
    merged = items(led["open"])
    for key, title in GROUPS:
        group = [it for it in merged if it[0]["group"] == key]
        if not group:
            continue
        out += ["", "## " + title]
        for e, joined, also in group:
            n += 1
            first = "" if e["first_id"] == e["id"] else ", first raised as %s" % e["first_id"]
            line = "%d. %s (round %d, from %s%s). %s" % (n, e["id"], e["round"], who[e["from"]], first, e["question"])
            for j in joined:
                line += " Merged with %s (round %d, from %s), which asks: %s" % (
                    j["id"], j["round"], who[j["from"]], j["question"])
            if also:
                line += " Your answer answers %s too." % ", ".join(also)
            out.append(line)
    if n == 0:
        out += ["", "No question is open."]
    print("\n".join(out))
    return 0


def cmd_merge(a):
    ledger_path, fid, into = a
    led = load_ledger(ledger_path)
    e, h = live(led, fid), live(led, into)
    if e is None or h is None or e is h:
        raise Bad("merge needs two different open entries; %s or %s is not one" % (fid, into))
    if h.get("merged_into"):
        raise Bad("%s is itself merged into another entry; merge into that one" % into)
    for x in led["open"]:
        if x.get("merged_into") == e["first_id"]:
            x["merged_into"] = h["first_id"]
    e["merged_into"] = h["first_id"]
    save(ledger_path, led)
    print("merged: %s asks the same thing as %s" % (fid, into))
    return 0


def main(argv):
    cmds = {"merge": (cmd_merge, 3), "add": (cmd_add, 8), "ask": (cmd_ask, 6), "update": (cmd_update, 4), "same": (cmd_same, 5),
            "unlink": (cmd_unlink, 2), "prune": (cmd_prune, 2), "render": (cmd_render, 2)}
    if len(argv) < 2 or argv[1] not in cmds or len(argv) - 2 != cmds[argv[1]][1]:
        sys.stderr.write(__doc__)
        return 2
    try:
        return cmds[argv[1]][0](argv[2:])
    except Bad as e:
        print("questions.py: %s" % e)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
