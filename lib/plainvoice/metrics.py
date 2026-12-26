"""Stylometric measurements over sentence units.

Percentiles use linear interpolation between closest ranks. The standard
deviation is the population one, the same measure R-UNIFORM uses.
"""

import math
import re
import statistics

from .detect import RE_TOK, load_lexicon, metric_sentences, overt_relatives, zero_relatives
from .segment import segment

LOW_CONFIDENCE_SENTENCES = 60
JOINERS = ("and", "so", "but", "because", "which", "that")
RE_ELLIPSIS = re.compile(r"\.\.\.|\u2026")
RE_SPACED_HYPHEN = re.compile(r"(?<=\S) - (?=\S)")
RE_RATHER = re.compile(r"\brather\s+than\b", re.I)
RE_INSTEAD = re.compile(r"\binstead\s+of\b", re.I)
RE_NUMBER = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)*(?![\w])")
RE_COMMA_AND = re.compile(r",\s*and\b", re.I)
FIRST_PERSON = re.compile(r"(?<![\w'-])(?:I|I'm|I've|I'd|I'll|my|My|me|Me|we|We|our|Our|we're|We're|"
                          r"we've|We've)(?![\w'-])")

# Order and labels for printing.
FIELDS = [
    ("n_sentences", "sentences"),
    ("n_words", "words in sentences"),
    ("len_p10", "length p10"),
    ("len_p25", "length p25"),
    ("len_p50", "length p50"),
    ("len_p75", "length p75"),
    ("len_p90", "length p90"),
    ("len_mean", "length mean"),
    ("len_stdev", "length stdev"),
    ("short_share", "short share"),
    ("long_share", "long share (30+ words)"),
    ("max_short_run", "longest short run"),
    ("para_sentences_mean", "sentences per paragraph"),
    ("parentheticals_per_100s", "parentheticals per 100 sentences"),
    ("ellipses_per_1000w", "ellipses per 1000 words"),
    ("spaced_hyphens_per_1000w", "spaced hyphens per 1000 words"),
    ("questions_per_100s", "questions per 100 sentences"),
    ("joiner_and", "'and' per sentence"),
    ("joiner_so", "'so' per sentence"),
    ("joiner_but", "'but' per sentence"),
    ("joiner_because", "'because' per sentence"),
    ("joiner_which", "'which' per sentence"),
    ("joiner_that", "'that' per sentence"),
    ("rather_than_per_1000w", "'rather than' per 1000 words"),
    ("instead_of_per_1000w", "'instead of' per 1000 words"),
    ("first_person_share", "first-person share of sentences"),
    ("numerals", "numerals"),
    ("spelled_numbers", "spelled-out numbers"),
    ("numeral_ratio", "numeral ratio"),
    ("overt_that", "overt relative 'that'"),
    ("zero_relatives", "zero-relative candidates"),
    ("comma_before_and", "comma before 'and'"),
]


def percentile(sorted_vals, q):
    if not sorted_vals:
        return None
    pos = (len(sorted_vals) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def _per(n, d, scale):
    return round(n * scale / d, 4) if d else None


def compute_units(doc, short_words=8):
    """Compute the metrics for one segmented Doc."""
    ss = metric_sentences(doc)
    return _compute([(doc, ss)], short_words)


def compute_docs(docs, short_words=8):
    return finish([gather(d, short_words) for d in docs], short_words)


def _compute(pairs, short_words):
    return finish([gather(doc, short_words, ss) for doc, ss in pairs], short_words)


def gather(doc, short_words=8, ss=None):
    """What the metrics count in one segmented Doc. finish turns a list of these into the metrics.

    A command that measures many files gathers each one under a read of
    its own, so a file that is slow to measure is named by its read.
    """
    lex = load_lexicon()
    ss = metric_sentences(doc) if ss is None else ss
    lens = []
    para_counts = []
    runs_max = 0
    counts = dict(paren=0, ell=0, hyph=0, q=0, rather=0, instead=0, fp=0, num=0, spelled=0,
                  overt=0, zero=0, comma_and=0)
    joiners = {j: 0 for j in JOINERS}
    run = 0
    prev = None
    flow = {u.n: brk for u, brk in doc.flow()}
    per_para = {}
    for u in ss:
        mt = doc.masked[u.start:u.end]
        lens.append(u.words)
        per_para[u.para] = per_para.get(u.para, 0) + 1
        # Units of one block continue each other; otherwise the flow decides.
        brk = False if prev is not None and u.block == prev.block else flow.get(u.n, True)
        if brk and prev is not None:
            run = 0
        if u.words <= short_words:
            run += 1
            runs_max = max(runs_max, run)
        else:
            run = 0
        prev = u
        depth_pairs = 0
        stack = 0
        for c in mt:
            if c == "(":
                stack += 1
            elif c == ")" and stack:
                stack -= 1
                depth_pairs += 1
        counts["paren"] += depth_pairs
        counts["ell"] += len(RE_ELLIPSIS.findall(mt))
        counts["hyph"] += len(RE_SPACED_HYPHEN.findall(mt))
        if u.text.rstrip("*_)\"' ").endswith("?"):
            counts["q"] += 1
        counts["rather"] += len(RE_RATHER.findall(mt))
        counts["instead"] += len(RE_INSTEAD.findall(mt))
        if FIRST_PERSON.search(mt):
            counts["fp"] += 1
        toks = [t.lower() for t in RE_TOK.findall(mt)]
        for j in JOINERS:
            joiners[j] += toks.count(j)
        counts["num"] += len(RE_NUMBER.findall(mt))
        counts["spelled"] += sum(1 for t in toks if t in lex.number_words
                                 or (("-" in t) and all(p in lex.number_words or p == "one"
                                                        for p in t.split("-"))))
        counts["overt"] += overt_relatives(mt)
        counts["zero"] += len(zero_relatives(mt))
        counts["comma_and"] += len(RE_COMMA_AND.findall(mt))
    para_counts.extend(per_para.values())
    return {"lens": lens, "paras": para_counts, "runs_max": runs_max, "counts": counts, "joiners": joiners}


def finish(parts, short_words=8):
    """The metrics of the Docs gathered into parts (see gather), with short_words as gather had it."""
    lens, para_counts, runs_max = [], [], 0
    counts = dict(paren=0, ell=0, hyph=0, q=0, rather=0, instead=0, fp=0, num=0, spelled=0,
                  overt=0, zero=0, comma_and=0)
    joiners = {j: 0 for j in JOINERS}
    for g in parts:
        lens.extend(g["lens"])
        para_counts.extend(g["paras"])
        runs_max = max(runs_max, g["runs_max"])
        for k, v in g["counts"].items():
            counts[k] += v
        for k, v in g["joiners"].items():
            joiners[k] += v
    n = len(lens)
    words = sum(lens)
    srt = sorted(lens)
    out = {
        "n_sentences": n,
        "n_words": words,
        "len_p10": percentile(srt, 0.10),
        "len_p25": percentile(srt, 0.25),
        "len_p50": percentile(srt, 0.50),
        "len_p75": percentile(srt, 0.75),
        "len_p90": percentile(srt, 0.90),
        "len_mean": round(statistics.fmean(lens), 4) if lens else None,
        "len_stdev": round(statistics.pstdev(lens), 4) if lens else None,
        "short_share": round(sum(1 for x in lens if x <= short_words) / n, 4) if n else None,
        "long_share": round(sum(1 for x in lens if x >= 30) / n, 4) if n else None,
        "max_short_run": runs_max,
        "para_sentences_mean": round(statistics.fmean(para_counts), 4) if para_counts else None,
        "parentheticals_per_100s": _per(counts["paren"], n, 100),
        "ellipses_per_1000w": _per(counts["ell"], words, 1000),
        "spaced_hyphens_per_1000w": _per(counts["hyph"], words, 1000),
        "questions_per_100s": _per(counts["q"], n, 100),
        "rather_than_per_1000w": _per(counts["rather"], words, 1000),
        "instead_of_per_1000w": _per(counts["instead"], words, 1000),
        "first_person_share": round(counts["fp"] / n, 4) if n else None,
        "numerals": counts["num"],
        "spelled_numbers": counts["spelled"],
        "numeral_ratio": round(counts["num"] / (counts["num"] + counts["spelled"]), 4)
        if counts["num"] + counts["spelled"] else None,
        "overt_that": counts["overt"],
        "zero_relatives": counts["zero"],
        "comma_before_and": counts["comma_and"],
    }
    for j in JOINERS:
        out["joiner_" + j] = round(joiners[j] / n, 4) if n else None
    return out


def compute_text(text, short_words=8):
    return compute_units(segment(text), short_words)


def _fmt(v):
    if v is None:
        return "-"
    if isinstance(v, float):
        return ("%.3f" % v).rstrip("0").rstrip(".") if v != int(v) else str(int(v))
    return str(v)


def render(values, against=None, voice_sentences=None):
    lines = []
    low = against is not None and (voice_sentences or 0) < LOW_CONFIDENCE_SENTENCES
    if against is None:
        for key, label in FIELDS:
            lines.append("%-34s %s" % (label, _fmt(values.get(key))))
        return "\n".join(lines)
    lines.append("%-34s %10s %10s" % ("", "draft", "voice"))
    for key, label in FIELDS:
        tag = "  low-confidence" if low else ""
        lines.append("%-34s %10s %10s%s" % (label, _fmt(values.get(key)), _fmt(against.get(key)), tag))
    if low:
        lines.append("")
        lines.append("Low confidence. The voice corpus has %d sentences, fewer than %d. "
                     "Every comparison above can move a lot with more samples."
                     % (voice_sentences or 0, LOW_CONFIDENCE_SENTENCES))
    return "\n".join(lines)
