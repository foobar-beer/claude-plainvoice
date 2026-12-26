#!/usr/bin/env python3
"""The writer's measurements before hand-over.

  measure.py check DRAFT
      Holds the draft against the author's floor and the corpus. A FAIL line
      is printed for each of these. The exit status is 1 when there is one:
        - the corpus has no comma before "and" and the draft has one, in a
          sentence, a heading or a table cell
        - the corpus has no long dash and the draft has one
        - a sentence of the draft carries a whole corpus sentence of 8 words
          or more, outside the words of a stance quote
      Then it prints every device habit (parentheses, ellipses, spaced
      hyphens, questions, "rather than", "instead of") with its corpus rate,
      its draft rate and the lines that carry it. That listing is
      information. It never fails and never sets the exit status, because a
      device goes where a sentence wants it and is never added to move a
      number. Sentence length is not measured here at all.

  measure.py reuse DRAFT
      Holds every prose paragraph of DRAFT against every paragraph of the
      confirmed corpus (`pv corpus list --json` in `pv voice path`). The
      words of a stance quote of the piece's brief are taken out of the
      paragraph first, so a quote kept whole stays the author's own material
      even with new words around it. What is left is measured. A paragraph
      of two sentences or more is reused when at least two of its sentences
      and at least half of them follow a passage's sentences in order (half
      or more of a sentence's words in shared runs of three or more). A
      paragraph of one sentence is reused when half or more of its words sit
      in shared runs of three or more with one corpus sentence. Any
      paragraph is reused when half or more of its words sit in shared runs
      of eight or more. Prints one line per paragraph and exits 1 when any
      paragraph is reused.

A missing draft, a draft with no prose sentence, a pv command that fails or
an unreadable corpus prints one line and exits 2.
"""
import difflib
import json
import os
import re
import shutil
import subprocess
import sys

WORDS = re.compile(r"[a-z0-9']+")
SENT = re.compile(r"(?<=[.!?])\s+")
FENCE = re.compile(r"^\s{0,3}(```|~~~)")
CODE_SPAN = re.compile(r"`[^`]*`")
LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
HEADING = re.compile(r"^\s{0,3}#{1,6}\s+")
TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")
LONG_DASH = re.compile("[\u2013\u2014]")
COMMA_AND = re.compile(r",\s+and\b", re.I)


class Stop(Exception):
    pass


def pv_command():
    """pv from PATH, else the copy that ships in this plugin's bin directory."""
    found = shutil.which("pv")
    if found:
        return [found]
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "bin", "pv")
    if os.path.exists(here):
        return [here] if os.access(here, os.X_OK) else [sys.executable, here]
    raise Stop("pv is not on PATH and not in this plugin's bin directory")


def pv(*args):
    out = subprocess.run(pv_command() + list(args), capture_output=True, text=True)
    if out.returncode != 0:
        raise Stop("pv %s failed: %s" % (" ".join(args), " ".join((out.stderr or out.stdout).strip().splitlines()[-1:])))
    return out.stdout


def words(t):
    return WORDS.findall(t.lower())


def read(path):
    if not os.path.isfile(path):
        raise Stop("no file at %s" % path)
    with open(path) as fh:
        return fh.readlines()


def reader_lines(path):
    """(line number, text, kind) for every line a reader reads: prose, list items, headings and table cells.

    Code blocks, HTML comments and table rules are left out. Code spans become the word "code" and a
    link or an image becomes its text, so neither counts as a parenthesis."""
    out, fenced, in_comment = [], False, False
    for n, line in enumerate(read(path), 1):
        if FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        s = line.strip()
        if in_comment or s.startswith("<!--"):
            in_comment = "-->" not in s
            continue
        if not s or TABLE_RULE.match(s):
            continue
        text = LINK.sub(lambda m: m.group(1), CODE_SPAN.sub("code", s))
        if HEADING.match(text):
            out.append((n, HEADING.sub("", text), "heading"))
        elif text.startswith("|"):
            for cell in text.strip("|").split("|"):
                if cell.strip():
                    out.append((n, cell.strip(), "cell"))
        elif BULLET.match(text):
            out.append((n, BULLET.sub("", text), "item"))
        else:
            out.append((n, text, "prose"))
    return out


def paragraphs(path):
    """(first line, text) of every prose paragraph, list items included, headings and tables left out."""
    paras, cur, fenced, in_comment = [], [], False, False
    for n, line in enumerate(read(path), 1):
        s = line.strip()
        if FENCE.match(line):
            fenced = not fenced
            if cur:
                paras.append(cur)
                cur = []
            continue
        if in_comment or s.startswith("<!--"):
            in_comment = "-->" not in s
            if cur:
                paras.append(cur)
                cur = []
            continue
        if fenced or not s or s.startswith(("#", "|", "![")):
            if cur:
                paras.append(cur)
                cur = []
            continue
        cur.append((n, LINK.sub(lambda m: m.group(1), BULLET.sub("", s))))
    if cur:
        paras.append(cur)
    return [(p[0][0], " ".join(t for _, t in p)) for p in paras]


DEVICES = [
    ("parentheses", "parentheticals_per_100s", "per100s", re.compile(r"\([^)]{2,}\)")),
    ("ellipses", "ellipses_per_1000w", "per1000w", re.compile(r"\.\.\.|…")),
    ("spaced hyphens", "spaced_hyphens_per_1000w", "per1000w", re.compile(r"\s-\s")),
    ("questions", "questions_per_100s", "per100s", re.compile(r"\?")),
    ("'rather than'", "rather_than_per_1000w", "per1000w", re.compile(r"\brather than\b", re.I)),
    ("'instead of'", "instead_of_per_1000w", "per1000w", re.compile(r"\binstead of\b", re.I)),
]


def per100s(m, key, unit):
    v = m.get(key) or 0
    if unit == "per100s":
        return v
    wps = (m.get("n_words") or 0) / max(m.get("n_sentences") or 1, 1)
    return v * wps / 10.0


def corpus_paragraphs():
    home = pv("voice", "path").strip()
    try:
        corpus = json.loads(pv("corpus", "list", "--json"))
    except ValueError:
        raise Stop("pv corpus list printed no JSON")
    out = []
    for f in corpus.get("files", []):
        if not f.get("confirmed", True):
            continue
        path = os.path.join(home, "corpus", f["file"])
        if os.path.isfile(path):
            out += [(f["file"], text) for _, text in paragraphs(path)]
    return home, corpus, out


def stance_quotes(draft):
    """The words of each stance quote of the brief of the piece that owns DRAFT."""
    found = subprocess.run(pv_command() + ["piece", "find", draft], capture_output=True, text=True)
    if found.returncode != 0 or not found.stdout.split():
        return []
    slug = found.stdout.split()[0]
    path = pv("brief", "path", "--piece", slug).strip()
    if not os.path.isfile(path):
        return []
    try:
        brief = json.load(open(path))
    except ValueError:
        raise Stop("the brief at %s is not readable JSON" % path)
    return [words(o.get("quote") or "") for o in brief.get("stance", []) if words(o.get("quote") or "")]


def without_stance(a, quotes):
    """The words of a with every run of 4 or more words shared with a stance quote taken out.

    Each removed run leaves a marker behind, so a shared run with the corpus never bridges it.
    Returns the words and how many were taken out."""
    gone = [False] * len(a)
    for q in quotes:
        for m in difflib.SequenceMatcher(None, a, q, autojunk=False).get_matching_blocks():
            if m.size >= 4 or (m.size and m.size == len(q)):
                for k in range(m.a, m.a + m.size):
                    gone[k] = True
    out, taken = [], 0
    for k, w in enumerate(a):
        if gone[k]:
            taken += 1
            if not out or out[-1] != "\x00":
                out.append("\x00")
        else:
            out.append(w)
    return out, taken


def shared(a, b, k):
    return sum(m.size for m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
               if m.size >= k and "\x00" not in a[m.a:m.a + m.size])


def counted(a):
    return sum(1 for w in a if w != "\x00")


def cmd_check(draft):
    lines = reader_lines(draft)
    if not any(kind in ("prose", "item") and words(t) for _, t, kind in lines):
        raise Stop("%s holds no prose sentence to measure" % draft)
    try:
        m = json.loads(pv("metrics", "--against-voice", "--json", draft))
    except ValueError:
        raise Stop("pv metrics printed no JSON")
    d, v = m["draft"], m["voice"]
    _, _, corpus = corpus_paragraphs()
    fails = []
    print("sentences: draft %d, corpus %d%s" % (d["n_sentences"], v["n_sentences"],
                                               " (low confidence)" if m.get("low_confidence") else ""))
    comma = [(n, t, kind) for n, t, kind in lines if COMMA_AND.search(t)]
    print("commas before 'and': draft %d, corpus %d" % (len(comma), v["comma_before_and"]))
    for n, t, kind in comma:
        print("  line %d (%s): %s" % (n, kind, t[:100]))
    if v["comma_before_and"] == 0 and comma:
        fails.append("%d comma%s before 'and', which the corpus never writes" % (len(comma), "" if len(comma) == 1 else "s"))
    dashes = [(n, t) for n, t, _ in lines if LONG_DASH.search(t)]
    corpus_dashes = sum(len(LONG_DASH.findall(text)) for _, text in corpus)
    print("long dashes: draft %d, corpus %d" % (len(dashes), corpus_dashes))
    for n, t in dashes:
        print("  line %d: %s" % (n, t[:100]))
    if corpus_dashes == 0 and dashes:
        fails.append("%d long dash%s, which the corpus never writes" % (len(dashes), "" if len(dashes) == 1 else "es"))
    quotes = stance_quotes(draft)
    corpus_sents = [(name, words(s)) for name, text in corpus for s in SENT.split(text) if len(words(s)) >= 8]
    for line, para in paragraphs(draft):
        for s in SENT.split(para):
            a, _ = without_stance(words(s), quotes)
            for name, c in corpus_sents:
                if len(c) <= counted(a) and shared(a, c, len(c)) >= len(c):
                    fails.append("line %d carries a whole corpus sentence of corpus:%s#%s" % (
                        line, name, " ".join(c[:6])))
                    break
    print("habits per 100 sentences, information only (a device goes where the sentence wants it):")
    prose = [(n, t) for n, t, kind in lines if kind in ("prose", "item", "cell")]
    for name, key, unit, rx in DEVICES:
        where = [n for n, t in prose if rx.search(t)]
        print("  %-15s corpus %6.2f  draft %6.2f  lines %s" % (
            name, per100s(v, key, unit), per100s(d, key, unit), ", ".join(map(str, where)) or "none"))
    for f in fails:
        print("FAIL " + f)
    print("check: %s" % ("fails on %d" % len(fails) if fails else "passes"))
    return 1 if fails else 0


def cmd_reuse(draft):
    paras = paragraphs(draft)
    if not any(len(words(p)) >= 1 for _, p in paras):
        raise Stop("%s holds no prose paragraph to measure" % draft)
    _, _, corpus = corpus_paragraphs()
    passages = [(name, text) for name, text in corpus if len(words(text)) >= 8]
    quotes = stance_quotes(draft)
    reused = 0
    for line, para in paras:
        whole, taken = without_stance(words(para), quotes)
        n_words = counted(whole)
        if n_words < 8:
            print("line %d: %d words outside stance quotes, too few to measure: not reused" % (line, n_words))
            continue
        ps = [x for x in SENT.split(para) if words(x)]
        best = (0, 0, 0, "", "")
        for name, text in passages:
            cs = [words(c) for c in SENT.split(text) if words(c)]
            follow, last, single = 0, -1, 0
            for x in ps:
                w, _ = without_stance(words(x), quotes)
                if not counted(w):
                    continue
                j, share = max(((j, shared(w, c, 3) / counted(w)) for j, c in enumerate(cs)),
                               key=lambda t: t[1], default=(-1, 0))
                single = max(single, share)
                if share >= 0.5 and j > last:
                    follow, last = follow + 1, j
            long = shared(whole, words(text), 8)
            key = (follow, long, single)
            if key > best[:3]:
                best = (follow, long, single, name, " ".join(text.split()[:5]))
        follow, long, single, name, head = best
        if len(ps) >= 2:
            is_reused = (follow >= 2 and 2 * follow >= len(ps)) or 2 * long >= n_words
            how = "%d of %d sentences follow" % (follow, len(ps))
        else:
            is_reused = single >= 0.5 or 2 * long >= n_words
            how = "its one sentence shares %d%% of its words in runs of 3 or more with" % round(100 * single)
        reused += is_reused
        print("line %d: %s %s, %d of %d words in shared runs of 8 or more%s: %s" % (
            line, how, ("corpus:%s#%s" % (name, head)) if name else "no passage", long, n_words,
            (", %d words of a stance quote not counted" % taken) if taken else "",
            "reused" if is_reused else "not reused"))
    print("reuse: %d paragraph%s reused (%d stance quotes taken out first)" % (
        reused, "" if reused == 1 else "s", len(quotes)))
    return 1 if reused else 0


def main(argv):
    if len(argv) != 3 or argv[1] not in ("check", "reuse"):
        sys.stderr.write(__doc__)
        return 2
    try:
        return cmd_check(argv[2]) if argv[1] == "check" else cmd_reuse(argv[2])
    except Stop as e:
        print("measure.py: %s" % e)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
