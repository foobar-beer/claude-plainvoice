#!/usr/bin/env python3
"""Sort coldread and requirements findings between the writer and the author.

The sort has two steps with a written record between them.

  fact_lookup.py candidates BRIEF.json FACTS_ARTIFACT.json TERMS.txt
      BRIEF is a copy of the piece's brief.json and FACTS_ARTIFACT a copy
      of the stored facts artifact of the current draft, whose map says
      which ids the draft carries. TERMS has one line per finding with at
      most three key terms, the specific things the finding asks about:

          coldread:cr005 | `VP_CREDENTIALS_FILE`; credentials file

      A term in backticks is an identifier and matches only where its
      exact text appears. Any other term matches where every one of its
      words starts a word of the claim or quote, so "credential" matches
      "credentials". A term that matches more than a quarter of the brief's
      items says nothing specific and is ignored, with a note. An item is a
      candidate when it holds the exact identifier or every other term.
      At most three candidates are printed per finding, ranked by the terms
      they hold (an identifier counts twice, a term found as a phrase once
      more), then a fact the draft left out ahead of one it carries. Each
      comes with its claim so the answer can be checked.

  fact_lookup.py decide FINDINGS.json SEGMENT.json VERDICTS.txt NAMED.json ROUND
      VERDICTS has one line per candidate the skill checked:

          coldread:cr005 | F41 | yes | gives the file's shape keyed by name
          coldread:cr010 | F10 | no | calls the name a placeholder, gives none
          coldread:cr001 | - | writing | asks for a shorter opening, no material

      "writing" marks a finding that asks only for a change to the writing,
      such as an order, a cut or a clearer sentence. It goes to the writer.

      A finding goes to the writer when a candidate answers it ("yes") and
      that fact was not already named to the writer for the same finding
      in an earlier round. The same finding means the same instrument on
      the same sentence or with an overlapping excerpt, since every audit
      renumbers its findings. Every other finding goes to the author.
      NAMED is updated with each pair named this round. Prints the writer
      share, the author share and one prompt line per writer finding.

  fact_lookup.py follow NAMED.json SEG_BEFORE.json SEG_AFTER.json
      Run after the writer's round. A sentence the writer rewrote is still
      the same finding's sentence, so each named pair learns the text of
      the units that replaced its unit.
"""
import difflib
import json
import os
import re
import sys

WORD = re.compile(r"[a-z0-9_]+")
SPACE = re.compile(r"\s+")
IDENT = re.compile(r"^`([^`]+)`$")


def stem(w):
    for end in ("ies", "es", "s"):
        if len(w) > len(end) + 3 and w.endswith(end):
            return w[: -len(end)] + ("y" if end == "ies" else "")
    return w


def holds(term, text):
    m = IDENT.match(term)
    if m:
        return m.group(1) in text
    words = WORD.findall(text.lower())
    want = [stem(w) for w in WORD.findall(term.lower())]
    return bool(want) and all(any(w.startswith(t) for w in words) for t in want)


def phrase(term, text):
    """True when the words of a plain term appear next to each other, in order."""
    if IDENT.match(term):
        return False
    words = WORD.findall(text.lower())
    want = [stem(w) for w in WORD.findall(term.lower())]
    n = len(want)
    return n > 1 and any(all(words[i + k].startswith(want[k]) for k in range(n)) for i in range(len(words) - n + 1))


def items_of(brief):
    out = []
    for f in brief.get("facts", []):
        out.append((f["id"], f.get("weight", "must"), f.get("claim", ""),
                    f.get("claim", "") + " " + ((f.get("source") or {}).get("quote") or "")))
    for o in brief.get("stance", []):
        out.append((o["id"], "stance", o.get("claim", ""), o.get("claim", "") + " " + (o.get("quote") or "")))
    return out


def read_lines(path):
    rows = []
    for line in open(path):
        if "|" in line:
            rows.append([p.strip() for p in line.split("|")])
    return rows


def cmd_candidates(a):
    brief, art, terms_path = json.load(open(a[0])), json.load(open(a[1])), a[2]
    carried = {i for row in art.get("map", []) for i in row.get("facts", [])}
    items = items_of(brief)
    limit = max(3, len(items) // 4)
    for parts in read_lines(terms_path):
        fid, terms = parts[0], [t.strip() for t in "|".join(parts[1:]).split(";") if t.strip()]
        print("## %s" % fid)
        if len(terms) > 3:
            print("error: %d key terms, at most 3. Name the three most specific ones." % len(terms))
            print()
            continue
        kept = []
        for t in terms:
            n = sum(1 for _, _, _, text in items if holds(t, text))
            if not IDENT.match(t) and n > limit:
                print("note: '%s' is in %d of %d items, too common to say anything, ignored" % (t, n, len(items)))
            else:
                kept.append(t)
        print("key terms: %s" % ("; ".join(kept) or "(none left)"))
        idents = [t for t in kept if IDENT.match(t)]
        plain = [t for t in kept if not IDENT.match(t)]
        found = []
        for iid, weight, claim, text in items:
            by_ident = any(holds(t, text) for t in idents)
            by_all = bool(plain) and all(holds(t, text) for t in plain)
            if by_ident or by_all:
                score = sum(2 if IDENT.match(t) else 1 for t in kept if holds(t, text))
                score += sum(1 for t in plain if phrase(t, text))
                found.append((score, iid not in carried, iid, weight, claim))
        found.sort(key=lambda x: (-x[0], not x[1]))
        if not found:
            print("- no fact or stance item holds these terms")
        for score, _, iid, weight, claim in found[:3]:
            state = "in the draft" if iid in carried else "left out"
            short = claim if len(claim) <= 220 else claim[:217] + "..."
            print("- %s (%s, %s): %s" % (iid, weight, state, short))
        print()
    return 0


def norm(s):
    return SPACE.sub(" ", (s or "").strip()).lower()


def unit_at(segment, line):
    if line is None:
        return None
    for u in segment:
        if u["line"] <= line <= u.get("end_line", u["line"]):
            return norm(u["text"])
    return None


def same_lineage(rec, row, unit):
    if rec["instrument"] != row.get("instrument"):
        return False
    if unit and (unit == rec.get("unit") or unit in rec.get("units", [])):
        return True
    x, y = norm(rec.get("excerpt")), norm(row.get("excerpt"))
    return bool(x and y) and (x in y or y in x)


def cmd_decide(a):
    findings, segment, verdicts, named_path, rnd = a
    rows = {r["id"]: r for r in json.load(open(findings))["findings"]}
    seg = json.load(open(segment))
    named = json.load(open(named_path)) if os.path.exists(named_path) else []
    yes, seen = {}, []
    for parts in read_lines(verdicts):
        if len(parts) < 3:
            continue
        fid, iid, answer = parts[0], parts[1], parts[2].lower()
        if fid not in seen:
            seen.append(fid)
        if answer == "yes":
            yes.setdefault(fid, []).append(iid)
        if answer == "writing":
            yes.setdefault(fid, []).append("-")
    writer, author, lines = [], [], []
    for fid in seen:
        row = rows.get(fid)
        if row is None:
            print("error: no finding %s in %s" % (fid, findings))
            continue
        unit = unit_at(seg, row.get("line"))
        if "-" in yes.get(fid, []):
            writer.append(fid)
            continue
        fresh = [i for i in yes.get(fid, [])
                 if not any(n["fact"] == i and same_lineage(n, row, unit) for n in named)]
        if fresh:
            writer.append(fid)
            lines.append("%s %s %s." % (" and ".join(fresh), "answers" if len(fresh) == 1 else "answer", fid))
            for i in fresh:
                named.append({"fact": i, "finding": fid, "round": int(rnd), "instrument": row.get("instrument"),
                              "excerpt": row.get("excerpt"), "unit": unit})
        else:
            author.append(fid)
            again = [i for i in yes.get(fid, [])]
            if again:
                print("note: %s was named for %s in an earlier round and the reader still asks" % (
                    " and ".join(again), fid))
    with open(named_path, "w") as fh:
        json.dump(named, fh, indent=2)
    print("writer: %s" % (" ".join(writer) or "(none)"))
    print("author: %s" % (" ".join(author) or "(none)"))
    for line in lines:
        print("prompt: %s" % line)
    return 0


def cmd_follow(a):
    named_path, before_path, after_path = a
    named = json.load(open(named_path)) if os.path.exists(named_path) else []
    before, after = json.load(open(before_path)), json.load(open(after_path))
    succ = {}
    sm = difflib.SequenceMatcher(a=[u["text_sha"] for u in before], b=[u["text_sha"] for u in after], autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "replace":
            new = [norm(u["text"]) for u in after[j1:j2]]
            for u in before[i1:i2]:
                succ.setdefault(norm(u["text"]), []).extend(new)
    moved = 0
    for rec in named:
        known = [rec.get("unit")] + rec.get("units", [])
        add = [t for k in known if k for t in succ.get(k, []) if t not in known]
        if add:
            rec["units"] = rec.get("units", []) + add
            moved += 1
    with open(named_path, "w") as fh:
        json.dump(named, fh, indent=2)
    print("follow: %d named pairs moved to rewritten sentences" % moved)
    return 0


def main(argv):
    cmds = {"candidates": (cmd_candidates, 3), "decide": (cmd_decide, 5), "follow": (cmd_follow, 3)}
    if len(argv) < 2 or argv[1] not in cmds or len(argv) - 2 != cmds[argv[1]][1]:
        sys.stderr.write(__doc__)
        return 2
    return cmds[argv[1]][0](argv[2:])


if __name__ == "__main__":
    sys.exit(main(sys.argv))
