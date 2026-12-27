#!/usr/bin/env python3
"""The writer's measurements before hand-over.

  measure.py check DRAFT
      Holds the draft against the author's floor. A FAIL line is printed for
      each of these. The exit status is 1 when there is one:
        - the corpus has no comma before "and" and the draft has one, in a
          sentence, a heading or a table cell
        - the corpus has no long dash and the draft has one
      Then it prints every device habit (parentheses, ellipses, spaced
      hyphens, questions, "rather than", "instead of") with its corpus rate,
      its draft rate and the lines that carry it. That listing is
      information. It never fails and never sets the exit status, because a
      device goes where a sentence wants it and is never added to move a
      number. Sentence length is not measured here at all.

  measure.py reuse DRAFT [--piece SLUG]
      Prints pv's own section "What the paragraphs share with the corpus"
      from the voice pack of the piece (pv pack reader --for voice). pv
      lists the runs of 8 or more words each prose paragraph shares with a
      corpus file, leaves the words of the brief's stance quotes out and
      marks the paragraphs that follow the corpus. This script computes
      nothing of its own. It exits 1 when pv marks a paragraph. The slug is
      found with pv piece find when it is not given.

A missing draft, a draft with no prose sentence, a draft no piece owns for
reuse, a pv command that fails or an unreadable corpus prints one line and
exits 2.
"""
import json
import os
import re
import shutil
import subprocess
import sys

WORDS = re.compile(r"[a-z0-9']+")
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


SHARE_HEAD = "## What the paragraphs share with the corpus"
MARKED = re.compile(r"^- para (\d+), line (\d+): follows the corpus\b")


def piece_of(draft):
    found = subprocess.run(pv_command() + ["piece", "find", draft], capture_output=True, text=True)
    if found.returncode != 0 or not found.stdout.split():
        raise Stop("no piece owns %s, so pv has no stance and no shared runs for it; give --piece" % draft)
    return found.stdout.split()[0]


def cmd_reuse(draft, slug):
    read(draft)
    if not any(len(words(p)) >= 1 for _, p in paragraphs(draft)):
        raise Stop("%s holds no prose paragraph to measure" % draft)
    pack = pv("pack", "reader", "--piece", slug or piece_of(draft), "--draft", draft, "--for", "voice")
    lines = pack.splitlines()
    if SHARE_HEAD not in lines:
        raise Stop("the voice pack pv printed has no section \"%s\"" % SHARE_HEAD[3:])
    start = lines.index(SHARE_HEAD)
    end = next((k for k in range(start + 1, len(lines)) if lines[k].startswith("## ")), len(lines))
    section = lines[start:end]
    while section and not section[-1].strip():
        section.pop()
    print("\n".join(section))
    marked = [m.group(1) for m in (MARKED.match(x) for x in section) if m]
    print("")
    print("reuse: %d paragraph%s pv marks as following the corpus%s" % (
        len(marked), "" if len(marked) == 1 else "s", (" (para %s)" % ", ".join(marked)) if marked else ""))
    return 1 if marked else 0


def main(argv):
    args = argv[1:]
    slug = None
    if len(args) == 4 and args[0] == "reuse" and args[2] == "--piece":
        slug, args = args[3], args[:2]
    if len(args) != 2 or args[0] not in ("check", "reuse"):
        sys.stderr.write(__doc__)
        return 2
    try:
        return cmd_check(args[1]) if args[0] == "check" else cmd_reuse(args[1], slug)
    except Stop as e:
        print("measure.py: %s" % e)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
