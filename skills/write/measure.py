#!/usr/bin/env python3
"""The writer's measurements before hand-over, with the reuse measure the voice reader shares.

  measure.py check DRAFT
      Runs `pv metrics --against-voice --json DRAFT` and holds the draft
      against the corpus. Prints the sentence lengths, the short share,
      the commas before "and", every device habit with its corpus rate,
      its draft rate and the lines that carry it, then the five largest
      gaps. A FAIL line is printed for each of these. The exit status is 1
      when there is one:
        - the draft's median sentence is longer than the corpus p75
        - the draft's short share is under half the corpus short share
        - the corpus has no comma before "and" and the draft has one
        - the corpus uses a device at 2 or more per 100 sentences and the
          draft has none

  measure.py reuse DRAFT
      Holds every prose paragraph of DRAFT against every paragraph of the
      confirmed corpus (`pv corpus list --json` in `pv voice path`). Words
      that sit inside a stance quote of the piece's brief are the author's
      own material and do not count. A paragraph is reused when at least
      two of its sentences and at least half of them follow a passage's
      sentences in order (half or more of a sentence's words in shared
      runs of three or more), or when half or more of its words sit in
      shared runs of eight or more. Prints one line per paragraph and
      exits 1 when any paragraph is reused.
"""
import difflib
import json
import os
import re
import subprocess
import sys

WORDS = re.compile(r"[a-z0-9']+")
SENT = re.compile(r"(?<=[.!?])\s+")
FENCE = re.compile(r"^\s*(```|~~~)")


def pv_command():
    """pv from PATH, else the copy that ships in this plugin's bin directory."""
    import shutil
    found = shutil.which("pv")
    if found:
        return [found]
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "bin", "pv")
    if os.path.exists(here):
        return [sys.executable, here] if not os.access(here, os.X_OK) else [here]
    sys.exit("measure.py: pv is not on PATH and not in this plugin's bin directory")


def pv(*args):
    out = subprocess.run(pv_command() + list(args), capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit("measure.py: pv %s failed: %s" % (" ".join(args), (out.stderr or out.stdout).strip()))
    return out.stdout


def words(t):
    return WORDS.findall(t.lower())


def prose_lines(path):
    """Line number and text of every line a reader reads as prose."""
    out, fenced, in_comment = [], False, False
    for n, line in enumerate(open(path), 1):
        if FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        s = line.strip()
        if in_comment or s.startswith("<!--"):
            in_comment = "-->" not in s
            continue
        if not s or s.startswith("|") or s.startswith("#"):
            continue
        out.append((n, re.sub(r"`[^`]*`", "code", line)))
    return out


def paragraphs(path):
    paras, cur, fenced = [], [], False
    for n, line in enumerate(open(path), 1):
        if FENCE.match(line):
            fenced = not fenced
            if cur:
                paras.append(cur)
                cur = []
            continue
        s = line.strip()
        if fenced or not s or s.startswith(("#", "|", "<!--", "![")):
            if cur:
                paras.append(cur)
                cur = []
            continue
        cur.append((n, s))
    if cur:
        paras.append(cur)
    return [(p[0][0], " ".join(t for _, t in p)) for p in paras]


DEVICES = [
    ("parentheticals", "parentheticals_per_100s", "per100s", re.compile(r"\([^)]{2,}\)")),
    ("ellipses", "ellipses_per_1000w", "per1000w", re.compile(r"\.\.\.|…")),
    ("spaced hyphens", "spaced_hyphens_per_1000w", "per1000w", re.compile(r"\s-\s")),
    ("questions", "questions_per_100s", "per100s", re.compile(r"\?")),
    ("'rather than'", "rather_than_per_1000w", "per1000w", re.compile(r"\brather than\b", re.I)),
    ("'instead of'", "instead_of_per_1000w", "per1000w", re.compile(r"\binstead of\b", re.I)),
]
GAP_KEYS = ("parentheticals_per_100s ellipses_per_1000w spaced_hyphens_per_1000w questions_per_100s "
            "first_person_share short_share long_share joiner_and joiner_so joiner_but joiner_because "
            "joiner_which joiner_that rather_than_per_1000w instead_of_per_1000w comma_before_and overt_that "
            "zero_relatives").split()


def per100s(m, key, unit):
    v = m.get(key) or 0
    if unit == "per100s":
        return v
    wps = (m.get("n_words") or 0) / max(m.get("n_sentences") or 1, 1)
    return v * wps / 10.0


def cmd_check(draft):
    m = json.loads(pv("metrics", "--against-voice", "--json", draft))
    d, v = m["draft"], m["voice"]
    fails = []
    print("sentences: draft %d, corpus %d%s" % (d["n_sentences"], v["n_sentences"],
                                               " (low confidence)" if m.get("low_confidence") else ""))
    print("median length: draft %.1f, corpus p50 %.1f, corpus p75 %.1f" % (d["len_p50"], v["len_p50"], v["len_p75"]))
    if d["len_p50"] > v["len_p75"]:
        fails.append("median sentence %.1f words is above the corpus p75 of %.1f. Split joined sentences at "
                     "'and', 'so' or 'which' where each half states a fact, an instruction or a turn"
                     % (d["len_p50"], v["len_p75"]))
    print("short share: draft %.3f, corpus %.3f" % (d["short_share"], v["short_share"]))
    if v["short_share"] > 0 and d["short_share"] < v["short_share"] / 2:
        fails.append("short share %.3f is under half the corpus share of %.3f. The corpus writes short "
                     "sentences that state a fact, an instruction or a turn" % (d["short_share"], v["short_share"]))
    lines = prose_lines(draft)
    comma = [(n, t.strip()) for n, t in lines if re.search(r",\s+and\b", t)]
    print("commas before 'and': draft %d, corpus %d" % (d["comma_before_and"], v["comma_before_and"]))
    for n, t in comma:
        print("  line %d: %s" % (n, t[:100]))
    if v["comma_before_and"] == 0 and comma:
        fails.append("%d comma%s before 'and', which the corpus never writes" % (len(comma), "" if len(comma) == 1 else "s"))
    print("habits (per 100 sentences):")
    for name, key, unit, rx in DEVICES:
        cr, dr = per100s(v, key, unit), per100s(d, key, unit)
        where = [n for n, t in lines if rx.search(t)]
        print("  %-15s corpus %6.2f  draft %6.2f  lines %s" % (name, cr, dr, ", ".join(map(str, where)) or "none"))
        if cr >= 2 and not where:
            fails.append("the corpus has %s at %.1f per 100 sentences and the draft has none" % (name, cr))
    per = lambda x, k: x[k] / max(x["n_sentences"], 1) if k in ("comma_before_and", "overt_that", "zero_relatives") else x[k]
    gaps = sorted(GAP_KEYS, key=lambda k: -abs(per(d, k) - per(v, k)) / max(per(d, k), per(v, k), 1e-9))
    print("five largest gaps:")
    for k in gaps[:5]:
        print("  %-26s draft %8.3f   corpus %8.3f" % (k, per(d, k), per(v, k)))
    for f in fails:
        print("FAIL " + f)
    print("check: %s" % ("fails on %d" % len(fails) if fails else "passes"))
    return 1 if fails else 0


def stance_quotes(draft):
    """The words of each stance quote of the brief of the piece that owns DRAFT."""
    found = subprocess.run(pv_command() + ["piece", "find", draft], capture_output=True, text=True)
    if found.returncode != 0 or not found.stdout.split():
        return []
    slug = found.stdout.split()[0]
    path = pv("brief", "path", "--piece", slug).strip()
    if not os.path.exists(path):
        return []
    brief = json.load(open(path))
    return [words(o.get("quote") or "") for o in brief.get("stance", [])]


def inside(seq, quotes):
    n = len(seq)
    return any(any(q[i:i + n] == seq for i in range(len(q) - n + 1)) for q in quotes if len(q) >= n)


def shared(a, b, k, quotes, stance=None):
    total = 0
    for m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
        if m.size < k:
            continue
        if inside(a[m.a:m.a + m.size], quotes):
            if stance is not None:
                stance[0] += m.size
            continue
        total += m.size
    return total


def cmd_reuse(draft):
    home = pv("voice", "path").strip()
    corpus = json.loads(pv("corpus", "list", "--json"))
    passages = []
    for f in corpus.get("files", []):
        if not f.get("confirmed", True):
            continue
        path = os.path.join(home, "corpus", f["file"])
        if os.path.exists(path):
            for _, text in paragraphs(path):
                if len(words(text)) >= 8:
                    passages.append((f["file"], text))
    quotes = stance_quotes(draft)
    reused = 0
    for line, para in paragraphs(draft):
        a = words(para)
        if len(a) < 8:
            continue
        ps = [x for x in SENT.split(para) if words(x)]
        best = (0, 0, "", "", 0)
        for name, text in passages:
            cs = [words(c) for c in SENT.split(text) if words(c)]
            follow, last = 0, -1
            for x in ps:
                w = words(x)
                j, share = max(((j, shared(w, c, 3, quotes) / len(w)) for j, c in enumerate(cs)),
                               key=lambda t: t[1], default=(-1, 0))
                if share >= 0.5 and j > last:
                    follow, last = follow + 1, j
            st = [0]
            long = shared(a, words(text), 8, quotes, st)
            if (follow, long) > best[:2] or (not best[2] and st[0]):
                best = (follow, long, name, " ".join(text.split()[:5]), st[0])
        follow, long, name, head, st = best
        is_reused = (follow >= 2 and 2 * follow >= len(ps)) or 2 * long >= len(a)
        reused += is_reused
        print("line %d: %d of %d sentences follow %s, %d of %d words in shared runs of 8 or more%s: %s" % (
            line, follow, len(ps), ("corpus:%s#%s" % (name, head)) if name else "no passage",
            long, len(a), (", %d more inside a stance quote" % st) if st else "",
            "reused" if is_reused else "not reused"))
    print("reuse: %d paragraph%s reused, stance quote words not counted (%d quotes)" % (
        reused, "" if reused == 1 else "s", len(quotes)))
    return 1 if reused else 0


def main(argv):
    if len(argv) != 3 or argv[1] not in ("check", "reuse"):
        sys.stderr.write(__doc__)
        return 2
    return cmd_check(argv[2]) if argv[1] == "check" else cmd_reuse(argv[2])


if __name__ == "__main__":
    sys.exit(main(sys.argv))
