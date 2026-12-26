#!/usr/bin/env python3
"""Sort coldread and requirements findings between the writer and the author.

The sort has two steps with a written record between them.

  fact_lookup.py candidates BRIEF.json FACTS_ARTIFACT.json TERMS.txt
      BRIEF is a copy of the piece's brief.json and FACTS_ARTIFACT a copy
      of the stored facts artifact of the current draft, whose map says
      which ids the draft carries. TERMS has one line per finding with at
      most three key terms, the specific things the finding asks about:

          coldread:cr005 | `FERRY_REMOTE`; remote

      A term in backticks is an identifier. It matches only as a whole
      token, so `cal` matches "run cal 10" and never "calibration" or
      "local". Any other term matches where each of its words is a word of
      the claim or quote in the same or the plural form, so "remote"
      matches "remotes", "battery" matches "batteries" and "box" matches
      "boxes". A plain term that matches more than a quarter of the brief's
      items says nothing specific and is ignored, with a note. An item is a
      candidate when it holds an identifier or every plain term. At most
      three are printed per finding. An item that holds an identifier
      always ranks ahead of one that does not, then items rank by the terms
      they hold (a term found as a phrase counts once more), then a fact
      the draft left out comes ahead of one it carries. Each comes with its
      claim so the answer can be checked.

  fact_lookup.py decide FINDINGS.json TERMS.txt VERDICTS.txt NAMED.json ROUND
      VERDICTS has one line per candidate the skill checked:

          coldread:cr005 | F12 | yes | gives the remote as a host and a path
          coldread:cr010 | F10 | no | calls the host an example, gives none
          coldread:cr001 | - | writing | asks for a shorter opening, no material

      The verdict is yes, no or writing, in any case and with a full stop
      allowed after it. "writing" marks a finding that asks only for a
      change to the writing, such as an order, a cut or a clearer sentence.
      It goes to the writer.

      A finding goes to the writer when a candidate answers it ("yes") and
      that fact was not named to the writer for the same concern in an
      earlier round. The same concern means the same instrument, the same
      code, the same label at the head of the message (such as "Missing
      step") and at least one key term in common, so two findings on one
      sentence that ask different things keep separate records. Every
      other finding goes to the author. NAMED keeps the pairs named in
      each round. Running decide again for the same ROUND replaces that
      round's pairs, so a second run prints the same sort and leaves NAMED
      as the first run left it.

Every malformed input (a missing file, JSON that does not parse, a
findings file that is not the object pv findings --json prints, a verdicts
file with no verdict line, a ROUND that is no whole number) prints one line
and exits 2.
"""
import json
import os
import re
import sys

WORD = re.compile(r"[a-z0-9_]+")
SPACE = re.compile(r"\s+")
IDENT = re.compile(r"^`([^`]+)`$")
LABEL = re.compile(r"^\s*([A-Za-z][A-Za-z -]{2,40}?)\.\s")
VERDICT = re.compile(r"^(yes|no|writing)\W*$")


class Bad(Exception):
    pass


def load(path, what):
    if not os.path.isfile(path):
        raise Bad("no %s at %s" % (what, path))
    try:
        with open(path) as fh:
            return json.load(fh)
    except ValueError as e:
        raise Bad("the %s %s is not JSON (%s)" % (what, path, e))


def findings_of(path):
    d = load(path, "findings file")
    rows = d.get("findings") if isinstance(d, dict) else None
    if not isinstance(rows, list) or not all(isinstance(r, dict) and "id" in r for r in rows):
        raise Bad("the findings file %s is not pv findings output, an object whose findings list has ids" % path)
    return rows


def lines_of(path, what):
    if not os.path.isfile(path):
        raise Bad("no %s at %s" % (what, path))
    with open(path) as fh:
        return [[p.strip() for p in line.split("|")] for line in fh if "|" in line]


def forms(w):
    """A word with every singular form its plural could come from."""
    out = {w}
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        out.add(w[:-1])
    if len(w) > 4 and w.endswith("es"):
        out.add(w[:-2])
    if len(w) > 4 and w.endswith("ies"):
        out.add(w[:-3] + "y")
    return out


def same_word(a, b):
    return bool(forms(a) & forms(b))


def holds(term, text):
    m = IDENT.match(term)
    if m:
        return re.search(r"(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])" % re.escape(m.group(1)), text) is not None
    have = WORD.findall(text.lower())
    want = WORD.findall(term.lower())
    return bool(want) and all(any(same_word(t, w) for w in have) for t in want)


def phrase(term, text):
    """True when the words of a plain term appear next to each other, in order."""
    if IDENT.match(term):
        return False
    have = WORD.findall(text.lower())
    want = WORD.findall(term.lower())
    n = len(want)
    return n > 1 and any(all(same_word(want[k], have[i + k]) for k in range(n)) for i in range(len(have) - n + 1))


def items_of(brief):
    if not isinstance(brief, dict):
        raise Bad("the brief is no JSON object")
    out = []
    for kind in ("facts", "stance"):
        for f in brief.get(kind, []) or []:
            if not isinstance(f, dict) or "id" not in f:
                raise Bad("an entry of %s in the brief has no id" % kind)
            quote = (f.get("source") or {}).get("quote") if kind == "facts" else f.get("quote")
            out.append((f["id"], f.get("weight", "must") if kind == "facts" else "stance",
                        f.get("claim", ""), (f.get("claim") or "") + " " + (quote or "")))
    return out


def terms_of(path):
    out = {}
    for parts in lines_of(path, "terms file"):
        out[parts[0]] = [t.strip() for t in "|".join(parts[1:]).split(";") if t.strip()]
    return out


def cmd_candidates(a):
    brief, art = load(a[0], "brief"), load(a[1], "facts artifact")
    carried = {i for row in (art.get("map", []) if isinstance(art, dict) else []) for i in row.get("facts", [])}
    items = items_of(brief)
    limit = max(3, len(items) // 4)
    for fid, terms in terms_of(a[2]).items():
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
                score = sum(1 for t in kept if holds(t, text)) + sum(1 for t in plain if phrase(t, text))
                found.append((not by_ident, -score, iid in carried, iid, weight, claim))
        found.sort(key=lambda x: x[:3])
        if not found:
            print("- no fact or stance item holds these terms")
        for _, _, inside, iid, weight, claim in found[:3]:
            short = claim if len(claim) <= 220 else claim[:217] + "..."
            print("- %s (%s, %s): %s" % (iid, weight, "in the draft" if inside else "left out", short))
        print()
    return 0


def label(message):
    m = LABEL.match(message or "")
    return m.group(1).strip().lower() if m and len(m.group(1).split()) <= 4 else ""


def term_key(t):
    m = IDENT.match(t)
    return ("ident", m.group(1)) if m else ("plain", tuple(WORD.findall(t.lower())))


def same_term(a, b):
    if a[0] != b[0]:
        return False
    if a[0] == "ident":
        return a[1] == b[1]
    return len(a[1]) == len(b[1]) and all(same_word(x, y) for x, y in zip(a[1], b[1]))


def same_concern(rec, row, keys):
    if rec.get("instrument") != row.get("instrument") or rec.get("code") != row.get("code"):
        return False
    if rec.get("label", "") != label(row.get("message")):
        return False
    old = [tuple(k) for k in rec.get("terms", [])]
    return any(same_term(x, y) for x in old for y in keys)


def cmd_decide(a):
    findings, terms_path, verdicts, named_path, rnd = a
    try:
        rnd = int(rnd)
    except ValueError:
        raise Bad("ROUND is %r, not a whole number" % rnd)
    rows = {r["id"]: r for r in findings_of(findings)}
    terms = terms_of(terms_path)
    named = load(named_path, "named file") if os.path.exists(named_path) else []
    if not isinstance(named, list) or not all(isinstance(n, dict) for n in named):
        raise Bad("the named file %s is no list of records" % named_path)
    earlier = [n for n in named if isinstance(n.get("round"), int) and n["round"] < rnd]
    later = [n for n in named if not (isinstance(n.get("round"), int) and n["round"] <= rnd)]
    yes, seen = {}, []
    for parts in lines_of(verdicts, "verdicts file"):
        if len(parts) < 3 or not parts[0]:
            continue
        fid, iid = parts[0], parts[1]
        m = VERDICT.match(parts[2].strip().lower())
        if not m:
            print("error: verdict %r for %s is not yes, no or writing" % (parts[2], fid))
            continue
        if fid not in seen:
            seen.append(fid)
        if m.group(1) == "yes":
            yes.setdefault(fid, []).append(iid)
        elif m.group(1) == "writing":
            yes.setdefault(fid, []).append("-")
    if not seen:
        raise Bad("the verdicts file %s holds no line of the form <finding> | <fact or -> | yes, no or writing | <reason>"
                  % verdicts)
    writer, author, lines, now = [], [], [], []
    for fid in seen:
        row = rows.get(fid)
        if row is None:
            print("error: no finding %s in %s" % (fid, findings))
            continue
        keys = [term_key(t) for t in terms.get(fid, [])]
        if "-" in yes.get(fid, []):
            writer.append(fid)
            continue
        fresh = [i for i in yes.get(fid, [])
                 if not any(n.get("fact") == i and same_concern(n, row, keys) for n in earlier)]
        if fresh:
            writer.append(fid)
            lines.append("%s %s %s." % (" and ".join(fresh), "answers" if len(fresh) == 1 else "answer", fid))
            for i in fresh:
                now.append({"fact": i, "finding": fid, "round": rnd, "instrument": row.get("instrument"),
                            "code": row.get("code"), "label": label(row.get("message")),
                            "terms": [list(k) for k in keys], "excerpt": row.get("excerpt")})
        else:
            author.append(fid)
            if yes.get(fid):
                print("note: %s was named for this concern in an earlier round and the reader still asks %s" % (
                    " and ".join(yes[fid]), fid))
    with open(named_path, "w") as fh:
        json.dump(earlier + now + later, fh, indent=2)
    print("writer: %s" % (" ".join(writer) or "(none)"))
    print("author: %s" % (" ".join(author) or "(none)"))
    for line in lines:
        print("prompt: %s" % line)
    return 0


def main(argv):
    cmds = {"candidates": (cmd_candidates, 3), "decide": (cmd_decide, 5)}
    if len(argv) < 2 or argv[1] not in cmds or len(argv) - 2 != cmds[argv[1]][1]:
        sys.stderr.write(__doc__)
        return 2
    try:
        return cmds[argv[1]][0](argv[2:])
    except Bad as e:
        print("fact_lookup.py: %s" % e)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
