"""Deterministic detectors.

Each detector is written from a general definition of a machine-prose habit
and tuned for recall. When a hit is uncertain it is emitted as a candidate,
which an independent reader then accepts or rejects one by one. A detector
never stays quiet just to avoid a false alarm.

Detectors read the masked view of a segmented Doc, so code, inline code,
URLs and tokens longer than segment.MAX_TOKEN never match. The floor rules
(the F- codes) read the floor view instead, in which a long token is plain
text, so nothing can hide a dash or an attribution from them. Quoted blocks
are skipped because they hold someone else's words.

Three bounds hold whatever a pattern does. The segmenter collapses every
run of more than segment.MAX_SPACE_RUN blanks inside a line (see segment).
A unit longer than segment.MAX_UNIT characters is not read by any prose
detector. It gets one U-TOOLONG finding, while the floor rules and the
author's ban rules still scan it (the ban rules window by window). And
every pv command runs under time limits (see bound), so a pattern that
turns out slow stops its read at the limit instead of hanging pv.

The test suite also runs every pattern in the library and the lexicon
against inputs built from the pattern's own parse tree (tests/test_linear.py)
and fails on any that is slow. Sampling cannot prove a pattern linear, which
is why the time limit exists.
"""

import bisect
import copy
import json
import re
import statistics
from dataclasses import dataclass
from dataclasses import replace as dc_replace
from pathlib import Path

from . import segment as _segment
from .segment import CJK, MAX_UNIT, PLACEHOLDERS, Squeeze
from .segment import _sentence_spans as seg_sentence_spans
from .segment import count_words as seg_count_words

# Small patterns the detectors share. Every pattern lives at module level, where the regex audit in the
# test suite finds it.
RE_BY_END = re.compile(r"\bby\s+$")
RE_RATHER = re.compile(r"\brather\s+than\b", re.I)
RE_INSTEAD = re.compile(r"\binstead\s+of\b", re.I)
RE_NONSPACE = re.compile(r"\S")
RE_DIGIT = re.compile(r"\d")
RE_CVC_END = re.compile(r"[^aeiou][aeiou][bdgmnpt]$")
RE_TEMPER_COMPOUND = re.compile(r"-(?:tempered|minded|hearted|natured|spirited|willed)$")

SEVERITIES = ("block", "warn", "candidate")
# Below this many corpus sentences a measured voice rate is too thin to judge against.
HABIT_MIN_SENTENCES = 60
SEV_RANK = {"off": -1, "candidate": 0, "warn": 1, "block": 2}
# dials.severity may set a code to any of these; off drops its findings.
OVERRIDE_SEVERITIES = ("block", "warn", "candidate", "off")
# Codes whose findings are always block, whatever a dial or rule says.
LOCKED_BLOCK = ("F-DASH", "F-ATTR", "U-TIMEOUT", "U-ERROR", "U-FLOOD")
# Findings about the read itself. They fail a draft, but they never count as catching a flagged line.
READ_CODES = ("U-TIMEOUT", "U-ERROR", "U-TOOLONG", "U-FLOOD")
DEFAULTS_DIR = Path(__file__).resolve().parents[2] / "defaults"

# A word, or a single CJK character, which counts as a word of its own.
RE_TOK = re.compile("[" + CJK + "]|[^\\W_" + CJK + "](?:(?:[^\\W" + CJK + "]|['-])*[^\\W_" + CJK + "])?")
DASHES = "\u2012\u2013\u2014\u2015\u2e3a\u2e3b\ufe58\ufe31\ufe32"
RE_DASH = re.compile("[" + DASHES + "]")

STOP = set("""
a an the this that these those there here it its it's itself i me my mine we us our ours you your yours
he him his she her hers they them their theirs what which who whom whose where when why how
is are was were be been being am do does did done has have had having will would shall should can could
may might must 's 're 've 'd 'll not no nor never n't don't doesn't didn't isn't aren't wasn't weren't
won't can't cannot couldn't shouldn't wouldn't hasn't haven't hadn't and or but so yet if then than
because as of in on at to for from by with about into onto over under up down out off again just really
very too also only even still now all any each every both either neither some such same other another
own one ones more most much many lot lots quite rather pretty almost already always ever often
""".split())

PERSON_PRONOUNS = {"i", "you", "we", "he", "she", "they", "who", "someone", "somebody", "people",
                   "everyone", "everybody", "anyone", "anybody", "nobody", "me", "us", "him",
                   "her", "them", "whoever", "y'all", "ya", "i'm", "you're", "we're", "they're",
                   "he's", "she's", "i've", "you've", "we've", "they've", "i'd", "you'd", "we'd",
                   "they'd", "i'll", "you'll", "we'll", "they'll"}

AUX_SKIP = {"do", "does", "did", "doesn't", "don't", "didn't", "won't", "will", "would", "wouldn't",
            "can", "can't", "cannot", "could", "couldn't", "should", "shouldn't", "may", "might",
            "must", "never", "always", "really", "actually", "just", "still", "also", "not",
            "already", "often", "sometimes", "finally", "usually", "simply", "clearly", "barely",
            "only", "even", "truly", "genuinely", "somehow", "apparently", "seemingly", "rarely",
            "seldom", "hardly", "quietly", "certainly", "definitely", "probably", "has", "have",
            "had", "now", "then", "sure", "all", "both", "each", "almost", "nearly", "secretly",
            "desperately", "badly", "kind", "of", "sort", "honestly", "literally",
            # Catenative verbs before 'to': 'it seems to know', 'I want to know'.
            "seems", "seem", "seemed", "appears", "appear", "appeared", "wants", "want",
            "wanted", "needs", "need", "needed", "tries", "try", "tried", "used", "starts",
            "started", "begins", "began", "manages", "managed", "fails", "failed", "ought",
            "going", "gonna", "wanna", "is", "are", "was", "were", "be", "get", "gets", "got"}

CLAUSE_WORDS = {"and", "but", "or", "nor", "so", "because", "when", "while", "if", "although",
                "though", "since", "until", "unless", "where", "as", "once", "whether", "before",
                "after"}

DETS = {"the", "a", "an", "this", "that", "these", "those", "every", "each", "any", "some", "no",
        "my", "your", "our", "their", "his", "her", "its", "one", "another", "all"}
SUBJ_PRON = {"i", "you", "we", "they", "he", "she", "it"}
SUBJ_DET = {"my", "your", "our", "their", "the", "a", "an", "his", "her", "its", "this"}
CONTRACTED_SUBJ = {"i'm", "you're", "we're", "they're", "he's", "she's", "it's", "i've", "you've",
                   "we've", "they've", "i'd", "you'd", "we'd", "they'd", "he'd", "she'd", "i'll",
                   "you'll", "we'll", "they'll", "he'll", "she'll", "it'll"}
MODALS_AUX = {"can", "could", "will", "would", "should", "must", "may", "might", "shall", "am",
              "is", "are", "was", "were", "have", "has", "had", "do", "does", "did", "can't",
              "won't", "don't", "doesn't", "didn't", "couldn't", "wouldn't", "shouldn't",
              "never", "always", "just", "really", "still", "already", "keep", "kept"}
IRREG_PAST = set("""
built made wrote written saw seen got gotten ran took taken gave given found kept left put set sent
spent told said thought bought brought caught taught fought held meant met paid sold stood understood
chose chosen drove driven ate began begun broke broken came did drew drawn fell felt flew forgot
forgotten grew grown knew known lost rode rose sang spoke spoken stole swam threw thrown woke wore won
read led fed hit cut shut let quit split spread hurt cost bet heard learnt dreamt burnt sat slept swept
wept shot lit hid hidden bit bitten dug hung struck stuck stung swung spun sprang shrank sank stank
became forgave mistook overheard rewrote undid upheld withdrew wound
""".split())
BASE_VERBS = set("""
need want use like know see get make write run build ship find read say think call keep take give try
love hate mean expect own pick choose trust fear miss lose win pay buy sell send spend tell show teach
learn hear meet face fix break test deploy debug review check push pull merge release install configure
write wrote rely depend prefer recommend suggest describe explain mention remember forget imagine
remove add change move delete open close start stop ask answer watch follow lead hold drop measure track
""".split())
PREPS = {"in", "on", "at", "of", "for", "to", "from", "with", "by", "about", "into", "over", "under",
         "after", "before", "during", "through", "between", "without", "within", "as", "like",
         "than", "via", "per", "across", "behind", "beyond", "near", "since", "until", "upon",
         "onto", "off", "out", "up", "down", "around", "against", "toward", "towards"}
RELS = {"that", "which", "who", "whom", "whose", "where", "when", "why", "how", "what"}
NEGATIONS = {"not", "no", "never", "nothing", "none", "neither", "nor", "nobody", "nowhere",
             "without", "n't", "isn't", "aren't", "wasn't", "weren't", "don't", "doesn't",
             "didn't", "won't", "can't", "cannot", "couldn't", "shouldn't", "wouldn't",
             "hasn't", "haven't", "hadn't", "ain't"}
MINOR = {"a", "an", "the", "and", "or", "but", "nor", "of", "in", "on", "at", "to", "for", "by",
         "with", "from", "vs", "as", "so", "yet", "via", "per", "into", "onto", "over", "up"}
KEY_LABELS = {"note", "notes", "warning", "caution", "tip", "tips", "important", "status",
              "default", "defaults", "type", "version", "owner", "date", "author", "source",
              "input", "output", "example", "usage", "see", "ref", "todo", "fixme", "update",
              "edit", "q", "a", "re", "subject", "from", "to", "cc", "tl;dr", "tldr", "ps",
              "p.s", "nb", "hint", "info", "error", "summary", "context", "goal", "scope",
              "requires", "returns", "args", "params", "license", "platform", "price", "cost",
              "time", "duration", "location", "when", "where", "who", "why", "how", "answer",
              "question", "step", "pros", "cons"}
EMOJI_RANGES = ((0x1F000, 0x1FAFF), (0x2600, 0x27BF), (0x2B00, 0x2BFF), (0x2300, 0x23FF),
                (0x1F900, 0x1F9FF), (0x3030, 0x3030), (0x303D, 0x303D), (0x3297, 0x3299),
                (0x203C, 0x203C), (0x2049, 0x2049), (0x2122, 0x2122), (0x2139, 0x2139),
                (0x24C2, 0x24C2), (0x25AA, 0x25FE))


@dataclass
class Hit:
    code: str
    severity: str
    start: int
    end: int
    message: str
    fix_hint: str
    rule_id: str = None
    whole: bool = False  # the excerpt is the whole span, not a window around it
    key: str = None  # the lexicon entry behind a lexicon finding, for corpus habits


@dataclass
class Spec:
    code: str
    family: str
    explain: str


CODES = {}
FUNCS = []


def detector(*specs):
    """Register a function that may emit any of the given codes."""
    def deco(f):
        for code, family, explain in specs:
            CODES[code] = Spec(code, family, explain)
        FUNCS.append(([s[0] for s in specs], f))
        return f
    return deco


def is_emoji(ch):
    cp = ord(ch)
    return any(a <= cp <= b for a, b in EMOJI_RANGES)


def load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


_LEX_CACHE = {}


def load_lexicon(path=None):
    path = Path(path) if path else DEFAULTS_DIR / "lexicon.json"
    key = str(path)
    if key not in _LEX_CACHE:
        _LEX_CACHE[key] = Lexicon(load_json(path))
    return _LEX_CACHE[key]


def _space_at(src, i, verbose):
    """The length of a literal space written at src[i] (' ' or an escaped one), or 0."""
    if src[i] == " " and not verbose:
        return 1
    if src.startswith("\\ ", i):
        return 2
    return 0


RE_COUNTED_QUANT = re.compile(r"\{\d*(?:,\d*)?\}")


def _quantified(src, i):
    """True when a quantifier starts at src[i]."""
    return i < len(src) and (src[i] in "?*+" or bool(RE_COUNTED_QUANT.match(src, i)))


def _class_end(src, i):
    """The offset just past the character class that opens at src[i], or -1 when it never closes."""
    j = i + 1
    if src.startswith("^", j):
        j += 1
    if src.startswith("]", j):
        j += 1
    while j < len(src):
        if src[j] == "\\":
            j += 2
            continue
        if src[j] == "]":
            return j + 1
        j += 1
    return -1


def _flex_class(body, negated, quantified):
    """A character class body with its literal space made to read any blank, or None to keep the class.

    A class repeated by a quantifier takes \\s in place of the space, so a
    run of blanks is read one character at a time. A class read once becomes
    an alternation with \\s+, so one class still reads a whole run. A class
    whose space is an end of a range is kept as it is.
    """
    atoms, j = [], 0
    while j < len(body):
        step = 2 if body[j] == "\\" else 1
        atoms.append(body[j:j + step])
        j += step
    spaces = [k for k, a in enumerate(atoms) if a in (" ", "\\ ")]
    if not spaces:
        return None
    for k in spaces:
        if (k + 1 < len(atoms) - 1 and atoms[k + 1] == "-") or (k >= 2 and atoms[k - 1] == "-"):
            return None
    rest = "".join(a for k, a in enumerate(atoms) if k not in spaces)
    if rest[:1] == "]":
        rest = "\\" + rest
    if negated or quantified:
        return "[" + ("^" if negated else "") + "\\s" + rest + "]"
    if rest[:1] == "^":
        rest = "\\" + rest
    return "(?:[" + rest + "]|\\s+)" if rest else "\\s+"


def flex_spaces(src, verbose=False):
    """The pattern src with every literal space made to read any run of blanks.

    A pattern for prose writes a space where words meet. Wrapped text meets
    them across a line break, a tab or an indent, so 'a testament to' read
    over 'a testament' at a line end and 'to' on the next line has to match
    the same. A run of literal spaces becomes \\s+, a space with a quantifier
    of its own becomes (?:\\s+) with that quantifier and a class holding a
    space gets \\s (see _flex_class). Inside a lookbehind nothing changes,
    since a lookbehind must keep a fixed width. In verbose mode only an
    escaped space is literal, so only that one changes.
    """
    out, i, n = [], 0, len(src)
    behind = []  # one flag per open group, True for a lookbehind
    while i < n:
        c = src[i]
        if c == "[":
            j = _class_end(src, i)
            if j < 0:
                out.append(src[i:])
                break
            negated = src.startswith("^", i + 1)
            body = src[i + 1 + negated:j - 1]
            new = None if any(behind) else _flex_class(body, negated, _quantified(src, j))
            out.append(src[i:j] if new is None else new)
            i = j
            continue
        k = _space_at(src, i, verbose)
        if k and not any(behind):
            run = 0
            while i < n and _space_at(src, i, verbose):
                i += _space_at(src, i, verbose)
                run += 1
            if _quantified(src, i):
                out.append("\\s+" if run > 1 and src[i] in "?*" else "(?:\\s+)")
                if run > 1 and src[i] in "?*":
                    i += 1
                    while i < n and src[i] in "?+":
                        i += 1
            else:
                out.append("\\s+")
            continue
        if c == "\\":
            out.append(src[i:i + 2])
            i += 2
            continue
        if c == "(":
            behind.append(src.startswith("(?<=", i) or src.startswith("(?<!", i))
        elif c == ")" and behind:
            behind.pop()
        out.append(c)
        i += 1
    return "".join(out)


def flex_compile(src, flags=0):
    """re.compile of flex_spaces(src)."""
    return re.compile(flex_spaces(src, bool(flags & re.X)), flags)


def _wb_source(frag, flex=True):
    """A lexicon fragment with word boundaries, as the source of a case-blind pattern.

    The fragment's spaces read any run of blanks (see flex_spaces). With
    flex False they stay single spaces, which is the form literal_window
    measures.
    """
    if flex:
        frag = flex_spaces(frag)
    if frag.startswith("^"):
        return r"^[\s\"'(\[]*(" + frag[1:] + r")(?![\w'-])"
    return r"(?<![\w'\ue000\ue001-])(" + frag + r")(?![\w'-])"


def _wb(frag):
    """Compile a lexicon fragment with word boundaries."""
    return re.compile(_wb_source(frag), re.I)


def required_literal(pattern):
    """The longest run of letters every match of pattern must contain, lowercased, or "".

    Only the top level of the pattern counts. Groups, classes and escapes break
    a run, a letter made optional by ?, * or {0, is dropped and a top-level
    alternation means nothing is required. A detector can then skip a pattern
    whose literal is absent from the text without running it.
    """
    runs, cur, depth, i, n = [], "", 0, 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "\\":
            if cur:
                runs.append(cur)
            cur = ""
            i += 2
            continue
        if c == "[":
            j = pattern.find("]", i + 2)
            if cur:
                runs.append(cur)
            cur = ""
            i = n if j == -1 else j + 1
            continue
        if c == "(":
            depth += 1
            if cur:
                runs.append(cur)
            cur = ""
        elif c == ")":
            depth -= 1
        elif depth == 0 and c == "|":
            return ""
        elif depth == 0 and c in "?*" or (depth == 0 and c == "{" and pattern[i + 1:i + 3] in ("0,", "0}")):
            cur = cur[:-1]
            if cur:
                runs.append(cur)
            cur = ""
        elif depth == 0 and c.isalpha():
            cur += c
        else:
            if cur:
                runs.append(cur)
            cur = ""
        i += 1
    if cur:
        runs.append(cur)
    best = max(runs, key=len) if runs else ""
    return best.lower() if len(best) >= 3 else ""


try:
    from re import _parser as _sre_parse
except ImportError:  # Python 3.10
    import sre_parse as _sre_parse

# The widest match a literal-window scan accepts. A lookaround next to it may read no further either.
WINDOW_WIDTH = 400


def _assert_width(tree):
    """The widest text any lookaround or anchor in a parsed pattern reads, or None when it has no bound."""
    widest = 0
    for op, av in tree:
        name = str(op)
        if name in ("ASSERT", "ASSERT_NOT"):
            hi = av[1].getwidth()[1]
            if hi > WINDOW_WIDTH:
                return None
            widest = max(widest, hi, _assert_width(av[1]) or 0)
        elif name == "AT":
            widest = max(widest, 1)
        subs = []
        if name in ("SUBPATTERN",):
            subs = [av[-1]]
        elif name in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"):
            subs = [av[2]]
        elif name == "BRANCH":
            subs = av[1]
        elif name == "GROUPREF_EXISTS":
            subs = [x for x in av[1:] if x is not None]
        elif name == "ATOMIC_GROUP":
            subs = [av]
        for sub in subs:
            w = _assert_width(sub)
            if w is None:
                return None
            widest = max(widest, w)
    return widest


_REPEAT_OPS = ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT")


def _is_blank_run(op, av):
    """True for the parsed form of \\s+, which flex_spaces writes where a pattern has a space."""
    if str(op) != "MAX_REPEAT" or av[0] != 1 or av[1] != _sre_parse.MAXREPEAT or len(av[2]) != 1:
        return False
    iop, iav = av[2][0]
    return str(iop) == "IN" and len(iav) == 1 and str(iav[0][0]) == "CATEGORY" and str(iav[0][1]) == "CATEGORY_SPACE"


def _needed(tree):
    """A set of literals one of which every match of a parsed pattern contains, or None.

    Each literal is lowercased. A run of plain characters is a set of one, an
    alternation is the union of what each branch needs and a repeat that must
    run at least once needs what its body needs. Of the sets found in a
    sequence the one whose shortest literal is longest wins.
    """
    found, run = [], ""
    for op, av in tree:
        name = str(op)
        if name == "LITERAL":
            c = chr(av).lower()
            if len(c) == 1:
                run += c
                continue
        if _is_blank_run(op, av):
            # \s+ reads as one space in the squeezed text a literal is looked for in (see Squeezed).
            run += " "
            continue
        if run:
            found.append((run,))
            run = ""
        need = None
        if name == "SUBPATTERN":
            need = _needed(av[-1])
        elif name == "ATOMIC_GROUP":
            need = _needed(av)
        elif name == "BRANCH":
            alts = [_needed(alt) for alt in av[1]]
            if all(alts):
                need = tuple(sorted(set().union(*alts)))
        elif name in _REPEAT_OPS and av[0] >= 1:
            need = _needed(av[2])
        if need:
            found.append(need)
    if run:
        found.append((run,))
    if not found:
        return None
    return max(found, key=lambda lits: (min(len(x) for x in lits), -len(lits)))


def _parse(pattern, flags):
    try:
        return _sre_parse.parse(pattern, flags)
    except Exception:
        return None


def required_any(pattern, flags=0, tree=None):
    """Lowercase literals one of which every match of pattern contains, or () when none is three letters long."""
    tree = tree or _parse(pattern, flags)
    try:
        need = _needed(tree) if tree else None
    except Exception:
        return ()
    if not need or min(len(x) for x in need) < 3:
        return ()
    return need


def literal_window(pattern, flags, tree=None):
    """(width, ahead) for a pattern whose matches are at most width long, or None.

    ahead is the most text past a match that a lookaround or anchor reads. A
    pattern with an unbounded repeat, a backreference or a lookaround wider
    than WINDOW_WIDTH gets None. Such a pattern is scanned over the whole text.
    """
    tree = tree or _parse(pattern, flags)
    if tree is None:
        return None
    try:
        hi = tree.getwidth()[1]
        ahead = _assert_width(tree)
    except Exception:
        return None
    if hi > WINDOW_WIDTH or ahead is None or "GROUPREF" in repr(tree):
        return None
    return hi, ahead + 1


# The characters a case-blind regex matches to an ASCII letter while str.lower() maps them elsewhere.
CASE_ODD = ("\u0130", "\u0131", "\u017f")


def plain_lower(text, lower):
    """True when lower, text.lower(), finds every place a case-blind regex would match a lowercase literal."""
    return lower is not None and len(lower) == len(text) and not any(c in text for c in CASE_ODD)


def _copies(text, lower, lit):
    """The start offsets of lit in text, compared without case the way re.I compares, in order.

    lower is text.lower() when plain_lower holds for it, or None.
    """
    if lower is not None:
        out, p = [], lower.find(lit)
        while p >= 0:
            out.append(p)
            p = lower.find(lit, p + 1)
        return out
    return [o.start() for o in re.finditer(re.escape(lit), text, re.I)]


def has_any(text, lower, lits):
    """True when text holds one of lits, compared the way _copies compares."""
    if lower is not None:
        return any(x in lower for x in lits)
    return any(re.search(re.escape(x), text, re.I) for x in lits)


def windowed_finditer(rx, text, lits, window, squeezed=None):
    """The matches of rx in text, the same as rx.finditer(text), read only near each copy of a literal.

    squeezed is Squeezed(text) when the caller has it. See Squeezed.finditer.
    """
    return (squeezed or Squeezed(text)).finditer(rx, lits, window)


RE_ANY_BLANKS = re.compile(r"\s+")


class Squeezed:
    """A text with every run of blanks read as one space, for looking up the literals of patterns.

    flat is text with each run of blanks (one or more) replaced by one space,
    so an offset in flat is the squeezed offset of Squeeze. A pattern whose
    spaces read any run (see flex_spaces) has literals with single spaces,
    and flat holds a copy of such a literal wherever text holds a match.
    """

    def __init__(self, text):
        self.text = text
        self.flat = RE_ANY_BLANKS.sub(" ", text)
        low = self.flat.lower()
        self.lower = low if plain_lower(self.flat, low) else None
        self.sq = Squeeze(text)

    def has_any(self, lits):
        return has_any(self.flat, self.lower, lits)

    def finditer(self, rx, lits, window):
        """The matches of rx in text, the same as rx.finditer(text), read only near each copy of a literal.

        lits are lowercase literals one of which every match contains (see
        required_any), found in flat. width and ahead come from
        literal_window, measured with each run of blanks as one character, as
        flat measures. A match is at most width long there and contains a copy
        of a literal, so it lies inside the window of width characters on each
        side of that copy. Windows that overlap are merged. Inside a window rx
        sees the same text as in the whole string: a lookbehind reads before
        the start position and the scan stops ahead characters past the
        window, which is as far as any lookaround or anchor reads. A match
        that starts in one window always ends in it, so the scan of the
        windows in order finds exactly the matches of one scan over the whole
        text.
        """
        width, ahead = window
        if isinstance(lits, str):
            lits = (lits,)
        copies = sorted((p, p + len(x)) for x in lits for p in _copies(self.flat, self.lower, x))
        sq, text = self.sq, self.text
        n = len(text)
        spans = []
        for p, q in copies:
            a, b = sq.lo(p - width), sq.hi(q + width)
            if spans and a <= spans[-1][1]:
                if b > spans[-1][1]:
                    spans[-1][1] = b
            else:
                spans.append([a, b])
        for a, b in spans:
            for m in rx.finditer(text, a, min(n, sq.hi(sq.at(b) + ahead))):
                if m.start() >= b:
                    break
                yield m


class Lexicon:
    def __init__(self, data):
        self.data = data
        # The machine entries are compiled when a draft first needs one (see machine_rx). Compiling all
        # of them up front cost more than reading a short draft.
        self.machine_src = []
        self.machine_raw = []  # each entry with single spaces, which is what literal_window measures
        self.machine_sev = []
        self.machine_lit = []
        self._machine_rx = {}
        self._windows = {}
        self.prefilter = True  # the literal prefilter of d_machine; a test turns it off to compare
        for e in data.get("machine", []):
            frag = e["re"] if isinstance(e, dict) else e
            self.machine_src.append(_wb_source(frag))
            self.machine_raw.append(_wb_source(frag, flex=False))
            self.machine_sev.append(e.get("severity") if isinstance(e, dict) else None)
            self.machine_lit.append(required_literal(frag.lstrip("^")))
        sp = sorted(data.get("signposts", []), key=len, reverse=True)
        self.signpost = flex_compile(r"^[\s\"'(\[]*(" + "|".join(re.escape(s) for s in sp)
                                     + r")(?![\w'-])", re.I)
        # Every entry opens with a letter. The lookahead turns every other position away at once.
        self.animate = flex_compile(r"(?=[^\W\d_])(?<![\w'\ue000\ue001-])(" + "|".join(data.get("animate", []))
                                    + r")(?![\w'-])", re.I)
        base = "|".join(data.get("animate_after_aux", []))
        self.animate_aux = flex_compile(
            r"(?=[^\W\d_])(?<![\w'\ue000\ue001-])(?:do|does|did|doesn't|don't|didn't|won't|will|would|wouldn't|can|can't|"
            r"cannot|could|couldn't|should|shouldn't|may|might|must|never|always|really|actually|"
            r"still|also|just|to)\s+(?:not\s+|really\s+|actually\s+|even\s+|truly\s+){0,4}(" + base
            + r")(?![\w'-])", re.I)
        self.persons = set(data.get("person_nouns", []))
        self.abstractions = set(data.get("abstractions", []))
        self.verdicts = [flex_compile(r"(?=[^\W\d_])(?<![\w'\ue000\ue001-])(" + v + r")[\s\"')\]*_.!?]*$", re.I)
                         for v in data.get("verdicts", [])]
        self.number_words = set(data.get("number_words", []))
        spell = data.get("spelling", {})
        uk = dict(spell.get("uk_to_us", {}))
        for stem in spell.get("ise_stems", []):
            for suf in spell.get("ise_suffixes", []):
                uk.setdefault(stem + suf, stem + suf.replace("is", "iz", 1))
        uk.pop("analyses", None)
        self.uk_to_us = uk
        self.us_to_uk = {v: k for k, v in uk.items()}

    def machine_rx(self, order):
        """The compiled pattern of machine entry order."""
        rx = self._machine_rx.get(order)
        if rx is None:
            rx = self._machine_rx[order] = re.compile(self.machine_src[order], re.I)
        return rx

    @property
    def machine(self):
        """[(pattern, severity)] for every machine entry, all of them compiled."""
        return [(self.machine_rx(k), sev) for k, sev in enumerate(self.machine_sev)]

    def machine_need(self, order):
        """(literals, window) for machine entry order, worked out the first time it is asked for.

        literals is required_any of the entry's pattern, or its required_literal
        when that finds none. window is literal_window, or None when the entry
        is scanned over the whole text.
        """
        if order not in self._windows:
            src = self.machine_src[order]
            tree = _parse(src, re.I)
            lits = required_any(src, re.I, tree)
            if not lits and self.machine_lit[order]:
                lits = (self.machine_lit[order],)
            window = None
            if lits and not src.startswith("^"):
                window = literal_window(self.machine_raw[order], re.I)
            self._windows[order] = (lits, window)
        return self._windows[order]


def is_person(word, persons, before=""):
    """True for a personal pronoun, a role noun from persons, or a name after 'by'."""
    persons = persons.persons if isinstance(persons, Lexicon) else persons
    w = word.lower()
    if w in PERSON_PRONOUNS:
        return True
    for cand in (w, w[:-1] if w.endswith("s") else w, w[:-2] if w.endswith("es") else w):
        if cand in persons:
            return True
    if word[:1].isupper() and RE_BY_END.search(before):
        return True
    return False


class Toks:
    """The tokens of one text, found once and indexed by offset.

    Detectors that look back from a match to its subject, or count the words
    before it, ask this index instead of slicing and tokenizing the prefix
    again, which kept them linear in the length of a sentence.
    """

    __slots__ = ("text", "m", "low", "starts", "ends")

    def __init__(self, text):
        self.text = text
        self.m = list(RE_TOK.finditer(text))
        self.low = [t.group(0).lower() for t in self.m]
        self.starts = [t.start() for t in self.m]
        self.ends = [t.end() for t in self.m]

    def __len__(self):
        return len(self.m)

    def before(self, x):
        """How many tokens end at or before offset x."""
        return bisect.bisect_right(self.ends, x)

    def at_or_after(self, x):
        """The index of the first token that starts at or after offset x."""
        return bisect.bisect_left(self.starts, x)


def tokens(text, base=0):
    return [(m.group(0), base + m.start(), base + m.end()) for m in RE_TOK.finditer(text)]


def content_words(text):
    return [t.lower() for t, _, _ in tokens(text) if t.lower() not in STOP
            and not t.isdigit()]


RE_SENTENCE_END = re.compile(r"[.?!\u2026][\"')\]*_]*$")


RE_WHOLE_QUOTE = re.compile(r"^[*_]*([\"\u201c'\u2018])[\s\S]*[.?!\u2026]([\"\u201d'\u2019])[*_]*$")
QUOTE_PAIRS = {"\"": "\"", "\u201c": "\u201d", "'": "'", "\u2018": "\u2019"}


def _split_quoted(doc, u):
    """Split a unit that is one quotation holding several sentences.

    The segmenter keeps a quotation whole, which is right for reading. For
    measuring, '"I wrote it down. It still holds."' is two sentences.
    """
    text = doc.struct[u.start:u.end]
    m = RE_WHOLE_QUOTE.match(text)
    if not m or QUOTE_PAIRS.get(m.group(1)) != m.group(2):
        return [u]
    a, b = u.start + m.end(1), u.start + m.start(2)
    spans = seg_sentence_spans(doc.masked, doc.struct, a, b)
    if len(spans) < 2:
        return [u]
    out = []
    for s, e in spans:
        out.append(dc_replace(u, kind="sentence", text=doc.struct[s:e], start=s, end=e,
                              line=doc.line_of(s), end_line=doc.line_of(max(s, e - 1)),
                              words=seg_count_words(doc.masked[s:e])))
    return out


def metric_sentences(doc):
    """The units measured as sentences.

    Plain sentences, plus list items and quoted units that end with sentence
    punctuation, since an author who writes in quoted lists still writes
    sentences. A unit that is one quotation of several sentences counts each.
    """
    out = []
    for u in doc.units:
        if u.kind == "sentence" or (u.kind in ("list-item", "blockquote")
                                    and RE_SENTENCE_END.search(u.text)):
            out.extend(_split_quoted(doc, u))
    return out


# The required literal of each pattern the prose detectors scan (see Ctx.scan).
_LITERALS = {}
_KEEP = []  # holds every pattern in _LITERALS alive, so its id is never reused


def literal_of(regex):
    # The cache is keyed by id, because hashing a compiled pattern rehashes its source every time.
    lit = _LITERALS.get(id(regex))
    if lit is None:
        lit = _LITERALS[id(regex)] = (required_literal(regex.pattern), regex)[0]
        _KEEP.append(regex)
    return lit


def literals_of(regexes):
    """[(regex, literal_of(regex))] for a fixed list of patterns, built once per list."""
    pairs = _LITERALS.get(id(regexes))
    if pairs is None or len(pairs) != len(regexes):
        pairs = _LITERALS[id(regexes)] = [(rx, literal_of(rx)) for rx in regexes]
        _KEEP.append(regexes)
    return pairs


def prose_view(doc):
    """doc as the prose detectors see it, without units longer than MAX_UNIT.

    A block holding such a unit becomes a break, so it also ends a run of
    short sentences. The doc itself is returned when nothing is that long.
    """
    if not any(u.end - u.start > MAX_UNIT for u in doc.units):
        return doc
    view = copy.copy(doc)
    view.units = [u for u in doc.units if u.end - u.start <= MAX_UNIT]
    blocks = []
    for b in doc.blocks:
        if any(u.end - u.start > MAX_UNIT for u in b.units):
            b = dc_replace(b, kind="break", units=[])
        blocks.append(b)
    view.blocks = blocks
    return view


class Ctx:
    """Everything a detector needs: the doc, merged dials, lexicon, rules and voice data.

    doc is the prose view (see prose_view) and full the whole document. The
    floor rules read full through funits and fm, every other detector reads
    doc through units and m.

    The habits argument is the profile of the author's own confirmed corpus
    (see voice.Store.habit_profile), or None. With include_quotes the
    detectors read quoted units too, which is right only for that corpus.
    """

    def __init__(self, doc, dials, lexicon=None, rules=(), voice_metrics=None, habits=None,
                 include_quotes=False):
        self.full = doc
        self.doc = prose_view(doc)
        self.dials = dials
        self.lex = lexicon or load_lexicon()
        self.rules = list(rules or [])
        self.voice_metrics = voice_metrics
        self.habits = habits
        over = (dials or {}).get("severity", {})
        self.sev_over = {k: v for k, v in over.items() if v in OVERRIDE_SEVERITIES} if isinstance(over, dict) else {}
        # The rule that decides a code's severity. An author rule beats dials.severity, which beats a
        # shipped default rule, so a default rule only binds a code the author did not set.
        self.bound = {}
        for r in sorted((r for r in self.rules if r.get("detector")), key=lambda r: r.get("origin") == "default"):
            code = r["detector"]
            if r.get("origin") == "default" and code in self.sev_over:
                continue
            self.bound.setdefault(code, r)
        self.units = list(self.doc.units) if include_quotes else self.doc.prose_units()
        self.funits = list(doc.units) if include_quotes else doc.prose_units()
        extra = self.dial("personification", "person_nouns", default=[]) or []
        self.persons = set(self.lex.persons) | {str(x).lower() for x in extra}
        self._m = {}
        self._fm = {}
        self._low = {}
        self._tk = {}

    def habit_rate(self, code):
        """The corpus rate of a code per 1000 words, or None without a corpus."""
        h = self.habits
        if not h or not h.get("words"):
            return None
        return h.get("codes", {}).get(code, 0) * 1000.0 / h["words"]

    def habits_reliable(self):
        """True when the corpus has enough sentences to judge a rate against."""
        return (self.habits or {}).get("sentences", 0) >= HABIT_MIN_SENTENCES

    def dial(self, *path, default=None):
        d = self.dials
        for p in path:
            if not isinstance(d, dict) or p not in d:
                return default
            d = d[p]
        return d

    def long_units(self):
        """(start, end) of every unit the prose detectors skip because it is longer than MAX_UNIT."""
        return [(u.start, u.end) for u in self.funits if u.end - u.start > MAX_UNIT]

    def severity(self, code, default):
        """The severity a code reports at.

        An author rule bound to the code decides first, then dials.severity,
        then a shipped default rule, then the detector's own default. F-DASH
        and F-ATTR are always block.
        """
        r = self.bound.get(code)
        if r:
            sev = r["severity"]
        elif code in self.sev_over:
            sev = self.sev_over[code]
        else:
            sev = default
        if code in LOCKED_BLOCK:
            sev = "block"
        return sev

    def m(self, u):
        # Curly apostrophes read as straight ones; the length is the same, so offsets hold.
        if _segment.PROGRESS is not None:
            _segment.PROGRESS[0] = u.line
        key = (u.start, u.end)
        t = self._m.get(key)
        if t is None:
            t = self._m[key] = self.doc.masked[u.start:u.end].replace("\u2019", "'").replace("\u2018", "'")
        return t

    def fm(self, u):
        """A unit's floor view. It is masked like m(u), except that long tokens stay plain text."""
        if _segment.PROGRESS is not None:
            _segment.PROGRESS[0] = u.line
        key = (u.start, u.end)
        t = self._fm.get(key)
        if t is None:
            t = self._fm[key] = self.full.floor[u.start:u.end].replace("\u2019", "'").replace("\u2018", "'")
        return t

    def tk(self, u):
        """The token index of a unit's masked text, built once per unit."""
        key = (u.start, u.end)
        t = self._tk.get(key)
        if t is None:
            t = self._tk[key] = Toks(self.m(u))
        return t

    def hit(self, code, sev, s, e, message, fix, whole=False, key=None):
        r = self.bound.get(code)
        return Hit(code, sev, s, e, message, fix, r["id"] if r else None, whole, key)

    def low(self, u):
        """A unit's masked text in lowercase, for the literal prefilter in scan."""
        key = (u.start, u.end)
        t = self._low.get(key)
        if t is None:
            t = self._low[key] = self.m(u).lower()
        return t

    def scan(self, regex, u):
        """regex.finditer over a unit's masked text, skipped when a letter run every match needs is absent."""
        lit = literal_of(regex)
        if lit and lit not in self.low(u):
            return ()
        return regex.finditer(self.m(u))

    def scan_all(self, regexes, u):
        """(regex, match) for every regex in regexes over one unit, with the same prefilter as scan."""
        low, mt = self.low(u), self.m(u)
        for rx, lit in literals_of(regexes):
            if lit and lit not in low:
                continue
            for m in rx.finditer(mt):
                yield rx, m

    def finditer(self, regex, units=None):
        for u in (self.units if units is None else units):
            for m in self.scan(regex, u):
                yield u, m

    def ffinditer(self, regex):
        """finditer for the floor rules: every unit, read in the floor view."""
        for u in self.funits:
            for m in regex.finditer(self.fm(u)):
                yield u, m


def _words(n):
    return "%d word%s" % (n, "" if n == 1 else "s")


def _sev_ok(sev):
    return sev in SEVERITIES


# Floor ---------------------------------------------------------------

RE_ATTR = [flex_compile(p, re.I) for p in (
    # A trailer is one short line; the bound keeps a line of repeated trailers linear.
    r"co-authored-by:[^\n]{0,200}?\b(?:claude|anthropic|gpt|openai|copilot|gemini|grok|chatgpt|llm|ai)\b",
    r"\bgenerated\s+(?:with|by|using|via)\s+\W*(?:claude|chatgpt|gpt[-\w.]*|openai|copilot|gemini|grok|"
    r"an?\s+(?:ai|llm|language model)|ai|llm|bard|llama|mistral)\b",
    r"\b(?:written|drafted|created|produced|composed|authored|edited|assisted|made|built|polished|"
    r"generated|crafted)\s+(?:with|by|using|via)\s+(?:the\s+help\s+of\s+|help\s+from\s+|assistance\s+"
    r"from\s+)?\W*(?:claude|chatgpt|gpt[-\w.]*|openai|copilot|gemini|grok|an?\s+(?:ai|llm)|ai|llm|"
    r"bard|llama|mistral)\b",
    r"\bwith\s+(?:the\s+)?help\s+(?:of|from)\s+(?:claude|chatgpt|gpt[-\w.]*|copilot|gemini|grok|an?\s+ai|"
    r"ai|an?\s+llm)\b",
    r"\bai[- ](?:generated|assisted|written|authored|drafted)\b",
    r"\bas\s+an\s+ai(?:\s+(?:language\s+)?model)?\b",
    r"\bi(?:'m|\s+am)\s+(?:just\s+)?an\s+ai\b",
    r"\bnoreply@anthropic\.com\b",
    r"\bclaude\.(?:ai|com)/(?:code|claude-code)\b",
    r"\b(?:signed|cheers|best|regards|sincerely|yours),?\s+(?:claude|chatgpt|your\s+(?:ai|friendly)\s+"
    r"assistant)\b",
    r"^\W*(?:claude|chatgpt|gpt-?\d[\w.]*|your\s+(?:ai|friendly)\s+assistant)\W*$",
    "\U0001F916",
)]


@detector(("F-DASH", "floor",
           "An em dash or en dash (or another long dash) anywhere in prose, headings, tables or "
           "front matter values. Code, inline code, URLs and quoted blocks are exempt. Always block."))
def d_dash(ctx):
    sev = ctx.severity("F-DASH", ctx.dial("floor", "long_dash", default="block"))
    msg = "long dash in prose"
    fix = "use a spaced hyphen, a comma, a parenthesis or two sentences (use 'to' for a range)"
    for u, m in ctx.ffinditer(RE_DASH):
        yield ctx.hit("F-DASH", sev, u.start + m.start(), u.start + m.end(), msg, fix)
    fm = ctx.full.front_matter
    if fm:
        for m in RE_DASH.finditer(ctx.full.source, fm[0], fm[1]):
            yield ctx.hit("F-DASH", sev, m.start(), m.end(), msg + " (front matter)", fix)


@detector(("F-ATTR", "floor",
           "AI attribution, such as co-author trailers naming a model, 'generated with' or 'written by' an AI "
           "tool, 'as an AI', assistant signatures, the robot emoji. Also read inside HTML comments, "
           "link targets and front matter. Always block."))
def d_attr(ctx):
    sev = ctx.severity("F-ATTR", "block")
    msg = "AI attribution"
    fix = "remove it; the text is published under the author's name alone"
    seen = set()
    regions = [(u.start, u.end, ctx.fm(u)) for u in ctx.funits]
    full = ctx.full
    src = full.source
    regions += [(a, b, src[a:b]) for a, b in full.comments]
    regions += [(a, b, src[a:b]) for a, b in full.url_spans]
    if full.front_matter:
        a, b = full.front_matter
        regions.append((a, b, src[a:b]))
    for b in full.blocks:
        if b.kind in ("html",):
            for ln, cs, _ in b.lines:
                ls = full.line_starts[ln - 1]
                le = src.find("\n", ls)
                le = len(src) if le < 0 else le
                regions.append((ls, le, src[ls:le]))
    for a, _, text in regions:
        for rx in RE_ATTR:
            for m in rx.finditer(text):
                key = (a + m.start(), a + m.end())
                if key not in seen:
                    seen.add(key)
                    yield ctx.hit("F-ATTR", sev, key[0], key[1], msg, fix)


RE_COMMA_AND = re.compile(r",[ \t\n]*(?=and\b)", re.I)
RE_AND_NEG = re.compile(r"\band\s+(?:not|no|never|nothing|none|neither|nor|nobody|nowhere)\b", re.I)
RE_DIGIT_UNDER_TEN = re.compile(r"(?<![\w.,:/#-])[0-9](?![\w.,:/%-]|\.\d)")


@detector(("F-COMMA-AND", "floor",
           "A comma directly before the word 'and', in a list or joining two clauses. Severity from "
           "floor.comma_before_and (off by default)."))
def d_comma_and(ctx):
    sev = ctx.severity("F-COMMA-AND", ctx.dial("floor", "comma_before_and", default="off"))
    if not _sev_ok(sev):
        return
    for u, m in ctx.ffinditer(RE_COMMA_AND):
        yield ctx.hit("F-COMMA-AND", sev, u.start + m.start(), u.start + m.end() + 3,
                      "comma before 'and'",
                      "drop the comma, or split the sentence in two")


@detector(("F-AND-NEG", "floor",
           "'and' followed by a negation such as 'and not', 'and never', 'and nothing' or 'and "
           "neither'. Severity from floor.and_negation (off by default)."))
def d_and_neg(ctx):
    sev = ctx.severity("F-AND-NEG", ctx.dial("floor", "and_negation", default="off"))
    if not _sev_ok(sev):
        return
    for u, m in ctx.ffinditer(RE_AND_NEG):
        yield ctx.hit("F-AND-NEG", sev, u.start + m.start(), u.start + m.end(),
                      "'and' joined to a negation",
                      "say the positive thing, or make the negation its own plain sentence")


# A determiner or question word that opens a label, as in 'The fix:' or 'What changed:'. Quotes and markup
# before it are skipped in Python by _det_start, so the pattern never runs a class over a blank run.
RE_DET_WORD = re.compile(r"(?:the|a|an|my|our|your|his|her|their|its|this|that|one|"
                         r"another|every|each|here's|here\s+is|what|why|how)\b", re.I)
DET_LEAD = " \t\n\r\f\v\"'(*_"
# Words that introduce a list when they come right before a colon: 'the steps:', 'as follows:'.
LIST_TAIL_WORDS = {"following", "these", "those", "include", "includes", "including", "namely", "example",
                   "examples", "e.g", "i.e", "steps", "options", "parts", "things", "reasons", "ways", "kinds",
                   "types", "rules", "ones", "two", "three", "four", "five", "six", "several", "both", "list",
                   "items", "fields", "values", "flags", "commands"}
LIST_TAIL_PAIRS = {("as", "follows"), ("such", "as")}


RE_COLON = re.compile(r":(?=[ \t\n]+\S)")
RE_LIST_SEP = re.compile(r"[,;]|(?<!\s)\s+(?:and|or)\s+")
RE_CHUNK = re.compile(r"\S+")
LABEL_STRIP = " \t\n*_\"'"
# How far back from a colon the label and list-tail checks look. A key label is a word or two,
# and the longest list tail is 'as follows'.
LABEL_REACH = 64
TAIL_REACH = 40


def _det_start(mt, a, b):
    """True when mt[a:b] opens with a determiner (RE_DET_WORD) after any quotes, markup or blanks."""
    while a < b and (mt[a] in DET_LEAD or mt[a].isspace()):
        a += 1
    return RE_DET_WORD.match(mt, a, b) is not None


def _word_run_before(mt, end):
    """The start of the run of word characters and periods that ends at end."""
    k = end
    while k > 0 and end - k < TAIL_REACH and (mt[k - 1].isalnum() or mt[k - 1] in "._"):
        k -= 1
    return k


def _list_tail(mt, end):
    """True when the words that end at end introduce a list (see LIST_TAIL_WORDS)."""
    k = _word_run_before(mt, end)
    run = mt[k:end].lower()
    # A word starts at the run start or right after a period inside it: 'see.e.g' ends with 'e.g'.
    cands = [run] + [run[p + 1:] for p in range(len(run)) if run[p] == "."]
    if any(c in LIST_TAIL_WORDS for c in cands if c):
        return True
    if run in ("follows", "as"):
        g = k
        while g > 0 and k - g < TAIL_REACH and mt[g - 1].isspace():
            g -= 1
        if g < k:
            prev = mt[_word_run_before(mt, g):g].lower()
            return (prev.rsplit(".", 1)[-1], run) in LIST_TAIL_PAIRS
    return False


class _ColonIndex:
    """What F-COLON-DASH needs to know about one unit, found in one pass.

    Every question about a colon (how many words come before it, whether the
    rest of the unit after it reads as a list) is then answered with a
    bisect, so a unit with thousands of colons still costs one pass.
    """

    def __init__(self, mt):
        self.mt = mt
        chunks = [(m.start(), m.end()) for m in RE_CHUNK.finditer(mt)]
        self.cstarts = [a for a, _ in chunks]
        self.cends = [b for _, b in chunks]
        lead = 0
        while lead < len(mt) and mt[lead] in LABEL_STRIP:
            lead += 1
        self.lead = lead
        # The list after a colon ends before trailing whitespace and sentence punctuation.
        e = len(mt)
        while e > 0 and mt[e - 1].isspace():
            e -= 1
        while e > 0 and mt[e - 1] in ".!?":
            e -= 1
        self.rest_end = e
        seps = [(m.start(), m.end()) for m in RE_LIST_SEP.finditer(mt) if m.end() <= e]
        self.sstarts = [a for a, _ in seps]
        n = len(seps)
        # cnt[j] counts the non-empty items after separator j. ok[j] says whether every one of them
        # has at most four words.
        self.cnt = [0] * (n + 1)
        self.ok = [True] * (n + 1)
        for j in range(n - 1, -1, -1):
            a = seps[j][1]
            b = seps[j + 1][0] if j + 1 < n else e
            w = self.words(a, b)
            self.cnt[j] = self.cnt[j + 1] + (1 if w else 0)
            self.ok[j] = self.ok[j + 1] and w <= 4

    def words(self, a, b):
        """Whitespace-separated words in mt[a:b], as len(mt[a:b].split()) counts them."""
        if b <= a:
            return 0
        return bisect.bisect_left(self.cstarts, b) - bisect.bisect_right(self.cends, a)

    def looks_like_list(self, r0):
        """True when the rest of the unit from r0 is a list of three or more short items."""
        e = self.rest_end
        if r0 >= e:
            return False
        j0 = bisect.bisect_left(self.sstarts, r0)
        b = self.sstarts[j0] if j0 < len(self.sstarts) else e
        w0 = self.words(r0, b)
        return (1 if w0 else 0) + self.cnt[j0] >= 3 and w0 <= 4 and self.ok[j0]


@detector(("F-COLON-DASH", "floor",
           "A colon standing in for a dash, which is a colon mid-sentence followed by a lowercase clause, "
           "or a short noun phrase such as 'The fix:' or 'My take:' followed by a reveal. A list "
           "introduction, a time, a URL, a key-value label or a quote after the colon is exempt. "
           "Severity from floor.colon_as_dash."))
def d_colon_dash(ctx):
    sev = ctx.severity("F-COLON-DASH", ctx.dial("floor", "colon_as_dash", default="candidate"))
    if not _sev_ok(sev):
        return
    for u in ctx.funits:
        if u.kind == "code-lead-in":
            continue
        mt = ctx.fm(u)
        idx = None
        for m in RE_COLON.finditer(mt):
            x = m.start()
            j = x - 1
            while j >= 0 and mt[j].isspace():
                j -= 1
            if j < 0:
                continue
            last = mt[j]
            if not (last.isalnum() or last in "\"')*_"):
                continue
            r0 = m.end()
            while mt[r0].isspace():
                r0 += 1
            first = mt[r0]
            if first in PLACEHOLDERS or first in "\"'`([" or first.isdigit():
                continue
            if idx is None:
                idx = _ColonIndex(mt)
            lead = idx.lead
            # The label is the text before the colon with markup and quotes stripped from both ends.
            end = x
            while end > lead and end > x - LABEL_REACH and mt[end - 1] in LABEL_STRIP:
                end -= 1
            if end > lead and mt[end - 1] in LABEL_STRIP:
                nlabel = 99  # a label that long is no label
            else:
                nlabel = idx.words(lead, end)
            if end - lead <= LABEL_REACH and mt[lead:end].lower() in KEY_LABELS:
                continue
            det = nlabel <= 5 and _det_start(mt, lead, end)
            if u.kind in ("list-item", "table-cell") and nlabel <= 3 and not det:
                continue
            if _list_tail(mt, j + 1) or idx.looks_like_list(r0):
                continue
            s = u.start + x
            if first.islower():
                yield ctx.hit("F-COLON-DASH", sev, s, s + 1, "colon used as a dash before a clause",
                              "use a period, a comma or 'because'; or rewrite as one plain sentence")
            elif det:
                yield ctx.hit("F-COLON-DASH", sev, s, s + 1, "colon reveal after a short noun phrase",
                              "say it as a plain sentence, for example 'The fix is to ...'")


_BANNED_CACHE = {}


def banned_pattern(phrase):
    """The pattern for one floor.banned_phrases entry, or None for an empty one."""
    p = str(phrase)
    if p not in _BANNED_CACHE:
        words = [re.escape(w) for w in p.split()]
        _BANNED_CACHE[p] = re.compile(r"(?<![\w'\ue000\ue001-])" + r"\s+".join(words) + r"(?![\w'-])",
                                      re.I) if words else None
    return _BANNED_CACHE[p]


@detector(("F-BANNED", "floor",
           "Any phrase listed in floor.banned_phrases, case-insensitive, on word boundaries. Block."))
def d_banned(ctx):
    phrases = ctx.dial("floor", "banned_phrases", default=[]) or []
    sev = ctx.severity("F-BANNED", "block")
    for p in phrases:
        rx = banned_pattern(p)
        if rx is None:
            continue
        for u, m in ctx.ffinditer(rx):
            yield ctx.hit("F-BANNED", sev, u.start + m.start(), u.start + m.end(),
                          "banned phrase '%s'" % p, "remove it or say the plain thing it replaces")


@detector(("F-SPELL", "floor",
           "UK spellings when floor.spelling is 'us' (colour, organise, travelled, centre ...) and "
           "US spellings when it is 'uk'. Off when the dial is null. Warn."))
def d_spell(ctx):
    mode = ctx.dial("floor", "spelling")
    if mode not in ("us", "uk"):
        return
    table = ctx.lex.uk_to_us if mode == "us" else ctx.lex.us_to_uk
    sev = ctx.severity("F-SPELL", "warn")
    for u in ctx.funits:
        for t, s, e in tokens(ctx.fm(u), u.start):
            alt = table.get(t.lower())
            if alt:
                yield ctx.hit("F-SPELL", sev, s, e, "%s spelling '%s'" % ("UK" if mode == "us" else "US", t),
                              "write '%s'" % alt)


@detector(("F-NUM", "floor",
           "floor.numerals 'digits' flags a spelled-out number (two to ninety-nine, hundred, "
           "thousand ...) except at sentence start. 'words-under-ten' flags a bare digit 0 to 9. "
           "Off by default. Warn."))
def d_num(ctx):
    mode = ctx.dial("floor", "numerals", default="off")
    sev = ctx.severity("F-NUM", "warn")
    if mode == "digits":
        nw = ctx.lex.number_words
        for u in ctx.funits:
            toks = tokens(ctx.fm(u), u.start)
            for i, (t, s, e) in enumerate(toks):
                parts = t.lower().split("-")
                if all(p in nw or p == "one" for p in parts) and any(p in nw for p in parts) and i > 0:
                    yield ctx.hit("F-NUM", sev, s, e, "spelled-out number '%s'" % t, "use numerals")
    elif mode == "words-under-ten":
        for u, m in ctx.ffinditer(RE_DIGIT_UNDER_TEN):
            yield ctx.hit("F-NUM", sev, u.start + m.start(), u.start + m.end(),
                          "digit under ten", "spell it out")


# Units too long to read ---------------------------------------------

# Sentence punctuation, then blanks, then a letter. Inside a unit the segmenter could not split it means
# prose glued together; a unit without it is data.
RE_GLUED = re.compile(r"[.?!\u2026][\"')\]]*\s+[^\W\d_]")


@detector(("U-TOOLONG", "unit",
           "A sentence, list item or cell longer than %d characters that the segmenter could not split. "
           "No prose detector reads it; the floor rules and the author's ban rules still do. Block when "
           "it holds sentence punctuation followed by a space and a letter (prose glued together), warn "
           "when it holds none (data)." % MAX_UNIT))
def d_toolong(ctx):
    full = ctx.full
    for u in ctx.funits:
        if u.end - u.start > MAX_UNIT:
            glued = RE_GLUED.search(full.masked, u.start, u.end) is not None
            sev = ctx.severity("U-TOOLONG", "block" if glued else "warn")
            if not _sev_ok(sev):
                continue
            n = full.to_orig_end(u.end) - full.to_orig(u.start)
            # The finding marks how the unit opens, so its excerpt stays short.
            e = min(u.end, u.start + 60)
            while e < u.end and e < u.start + 120 and not full.source[e].isspace():
                e += 1
            where = "line %d" % u.line if u.line == u.end_line else "lines %d to %d" % (u.line, u.end_line)
            if glued:
                msg = "%d characters of prose run together as one unit (%s) cannot be read" % (n, where)
                fix = "break it into sentences and paragraphs the segmenter can find"
            else:
                msg = "%d characters without a sentence break (%s) cannot be read as prose" % (n, where)
                fix = "break it up, or fence it as code if it is data"
            yield ctx.hit("U-TOOLONG", sev, u.start, e, msg, fix, whole=True)


# Rhythm --------------------------------------------------------------

def _runs(ctx):
    sw = ctx.dial("rhythm", "short_words", default=8)
    runs, cur = [], []
    for u, brk in ctx.doc.flow():
        if brk and cur:
            runs.append(cur)
            cur = []
        if u.words <= sw:
            cur.append(u)
        else:
            if cur:
                runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    return runs


@detector(("R-SHORT", "rhythm",
           "A single short sentence (at most rhythm.short_words words) standing alone between longer "
           "ones. The question is whether it lands a point or belongs joined to its neighbor. "
           "Severity from rhythm.short_single."),
          ("R-RUN2", "rhythm",
           "Two short sentences in a row (rhythm.short_run_warn). Warn."),
          ("R-RUN3", "rhythm",
           "Three or more short sentences in a row (rhythm.short_run_block). Runs may cross blank "
           "lines between paragraphs; a heading, list, table or code block breaks them. Block."))
def d_runs(ctx):
    single = ctx.severity("R-SHORT", ctx.dial("rhythm", "short_single", default="candidate"))
    nwarn = ctx.dial("rhythm", "short_run_warn", default=2)
    nblock = ctx.dial("rhythm", "short_run_block", default=3)
    for run in _runs(ctx):
        counts = ", ".join(str(u.words) for u in run)
        if len(run) >= nblock:
            sev = ctx.severity("R-RUN3", "block")
            if _sev_ok(sev):
                yield ctx.hit("R-RUN3", sev, run[0].start, run[-1].end,
                              "%d short sentences in a row (%s words)" % (len(run), counts),
                              "join at least two of them into one sentence that carries the reason",
                              whole=True)
        elif len(run) >= nwarn:
            sev = ctx.severity("R-RUN2", "warn")
            if _sev_ok(sev):
                yield ctx.hit("R-RUN2", sev, run[0].start, run[-1].end,
                              "two short sentences in a row (%s words)" % counts,
                              "join them, or make sure each pause earns its place", whole=True)
        elif _sev_ok(single):
            u = run[0]
            yield ctx.hit("R-SHORT", single, u.start, u.end,
                          "short sentence (%s)" % _words(u.words),
                          "does it land a point, or does it belong joined to its neighbor?",
                          whole=True)


RE_SPLIT_OPEN = flex_compile(r"^[\s\"'(*_]*(?:It|That|This|They|These|Those|Neither|Both|Each|Such|"
                           r"The same)(?![\w-])")


def _last_head(text):
    cw = [t for t, _, _ in tokens(text) if t.lower() not in STOP and t[0].isalpha()]
    return cw[-1].lower() if cw else None


@detector(("R-SPLIT", "rhythm",
           "A sentence of at most rhythm.split_candidate_words words right after another sentence in "
           "the same paragraph that opens with It, That, This, They, These, Those, Neither, Both, "
           "Each, Such or The same, or that repeats the head noun the previous sentence ended on. "
           "Candidate, because these often read better as one joined sentence."))
def d_split(ctx):
    sev = ctx.severity("R-SPLIT", "candidate")
    limit = ctx.dial("rhythm", "split_candidate_words", default=12)
    in_run = set()
    for run in _runs(ctx):
        if len(run) >= 2:
            in_run.update(u.n for u in run)
    prev = None
    for u, brk in ctx.doc.flow():
        # A short run is already reported as a whole and the fix is the same.
        if u.n in in_run and prev is not None and prev.n in in_run:
            prev = u
            continue
        if prev is not None and not brk and prev.para == u.para and u.words <= limit:
            mt = ctx.m(u)
            why = None
            if RE_SPLIT_OPEN.match(mt):
                why = "opens with a pointer back to the previous sentence"
            else:
                head = _last_head(ctx.m(prev))
                first = [t.lower() for t, _, _ in tokens(mt)[:3]]
                if head and len(head) > 2 and any(w in (head, head + "s", head.rstrip("s")) for w in first):
                    why = "repeats '%s' from the end of the previous sentence" % head
            if why:
                yield ctx.hit("R-SPLIT", sev, u.start, u.end, why,
                              "try joining it to the sentence before", whole=True)
        prev = u


@detector(("R-UNIFORM", "rhythm",
           "A paragraph of at least rhythm.uniform_min_sentences sentences whose lengths have a "
           "standard deviation below rhythm.uniform_stdev words. Candidate."))
def d_uniform(ctx):
    sev = ctx.severity("R-UNIFORM", "candidate")
    nmin = ctx.dial("rhythm", "uniform_min_sentences", default=4)
    limit = ctx.dial("rhythm", "uniform_stdev", default=3.0)
    for b in ctx.doc.blocks:
        if b.kind != "paragraph":
            continue
        ss = [u for u in b.units if u.kind == "sentence"]
        if len(ss) >= nmin:
            sd = statistics.pstdev([u.words for u in ss])
            if sd < limit:
                yield ctx.hit("R-UNIFORM", sev, ss[0].start, ss[-1].end,
                              "%d sentences of near equal length (stdev %.1f words)" % (len(ss), sd),
                              "vary the length by merging two or letting one run long", whole=True)


@detector(("R-ONELINE", "rhythm",
           "A paragraph that is a single sentence of at most rhythm.one_line_paragraph_words words. "
           "Candidate."))
def d_oneline(ctx):
    sev = ctx.severity("R-ONELINE", "candidate")
    limit = ctx.dial("rhythm", "one_line_paragraph_words", default=10)
    for b in ctx.doc.blocks:
        if b.kind == "paragraph" and len(b.units) == 1 and b.units[0].kind == "sentence":
            u = b.units[0]
            if u.words <= limit:
                yield ctx.hit("R-ONELINE", sev, u.start, u.end,
                              "one-line paragraph (%s)" % _words(u.words),
                              "fold it into the paragraph it belongs to", whole=True)


@detector(("R-BUTTON", "rhythm",
           "A button line is a short paragraph-final sentence whose only content words are "
           "abstractions or pronouns ('That is the point.', 'And that matters.'), or a short "
           "sentence anywhere that ends on a verdict predicate ('Reordering them changes nothing.', "
           "'This changes everything.', 'Speed matters.'). Candidate."))
def d_button(ctx):
    sev = ctx.severity("R-BUTTON", "candidate")
    sw = ctx.dial("rhythm", "short_words", default=8)
    limit = ctx.dial("rhythm", "split_candidate_words", default=12)
    done = set()
    for b in ctx.doc.blocks:
        if b.kind != "paragraph" or not b.units:
            continue
        u = b.units[-1]
        if u.kind == "sentence" and u.words <= sw:
            cw = content_words(ctx.m(u))
            if all(w in ctx.lex.abstractions for w in cw):
                done.add(u.n)
                yield ctx.hit("R-BUTTON", sev, u.start, u.end,
                              "paragraph ends on an abstract button line",
                              "end on the concrete fact, or cut the line", whole=True)
    for u in ctx.units:
        if u.n in done or u.kind not in ("sentence", "list-item") or u.words > limit:
            continue
        mt = ctx.m(u)
        for rx in ctx.lex.verdicts:
            if rx.search(mt):
                yield ctx.hit("R-BUTTON", sev, u.start, u.end,
                              "short sentence that ends on a verdict",
                              "show what changed instead of announcing that it did", whole=True)
                break


RE_SO_START = re.compile(r"^[\s\"'(*_]*So(?![\w'-])(?!\s+(?:much|many|far|long|-called)\b)")
RE_SO_MID = re.compile(r"(?<=[\s,;])so(?=\s+(?:I\b|(?i:you|we|they|he|she|it|the|this|that|there|our|"
                       r"my|your|their|its|a|an|now|if|when|every|no|nothing|people|everything|"
                       r"nobody|one|any|some)\b))")


@detector(("R-SOCHAIN", "rhythm",
           "rhythm.so_chain or more clause joins with 'so' in one paragraph (sentence-initial So, "
           "or ', so we ...'). Candidate."))
def d_sochain(ctx):
    sev = ctx.severity("R-SOCHAIN", "candidate")
    limit = ctx.dial("rhythm", "so_chain", default=3)
    for b in ctx.doc.blocks:
        if b.kind not in ("paragraph", "list-item"):
            continue
        hits = []
        for u in b.units:
            mt = ctx.m(u)
            n = (1 if RE_SO_START.match(mt) else 0) + len(RE_SO_MID.findall(mt))
            hits.extend([u] * n)
        if len(hits) >= limit:
            yield ctx.hit("R-SOCHAIN", sev, hits[0].start, hits[-1].end,
                          "%d 'so' joins in one paragraph" % len(hits),
                          "keep the one that carries the cause; restate the rest", whole=True)


# Below this a piece-level share swings on a single sentence.
SHARE_MIN_SENTENCES = 20


@detector(("R-SHARE", "rhythm",
           "The share of short sentences in the whole piece is far above the voice's own share "
           "(at least 1.5 times and 10 points higher). A share needs a piece of at least 20 "
           "sentences, so shorter text never draws it. Needs voice "
           "metrics. Warn, with both numbers."))
def d_share(ctx):
    vm = ctx.voice_metrics or {}
    vshare = vm.get("short_share")
    if vshare is None:
        return
    sw = ctx.dial("rhythm", "short_words", default=8)
    ss = metric_sentences(ctx.doc)
    if len(ss) < SHARE_MIN_SENTENCES:
        return
    short = [u for u in ss if u.words <= sw]
    share = len(short) / len(ss)
    if share >= vshare * 1.5 and share - vshare >= 0.10 and short:
        yield ctx.hit("R-SHARE", ctx.severity("R-SHARE", "warn"), short[0].start, short[0].end,
                      "short sentences are %.0f%% of this piece against %.0f%% in the voice"
                      % (share * 100, vshare * 100),
                      "join short sentences until the share comes down", whole=True)


# Contrast ------------------------------------------------------------

# A negated first half: 'isn't', 'is not', 'it's not', 'they're not', 'didn't', 'is never'.
_NEG1 = (r"(?:\b(?:is|are|was|were|does|do|did|has|have|had|wo|ca|could|would|should)n't|"
         r"\b(?:is|are|was|were|does|do|did)\s+(?:not|never)|"
         r"\b(?:it|this|that|they|he|she|we|you|i)(?:'s|'re|'m)\s+(?:not|never)|\bhardly|\bfar\s+from)\b")
# A second half that affirms with any verb: ', it is', '; we removed', ', they ship'.
_AFFIRM2 = (r"[,;]\s*(?:and\s+)?(?:it|they|this|that|he|she|we|you|i)(?:'s|'re|'m|'ve|\s+(?!(?:think|thought|"
            r"said|say|says|guess|know|knew|hope|believe|suppose|mean|feel|felt|might|may|could|would|should|"
            r"can|will|told|tell|hear|heard|reckon|bet|wonder|admit|agree|see)\b)[a-z]+)\b")
RE_NOTBUT_STRONG = [re.compile(p, re.I) for p in (
    r"\bnot\b[^.?!;,]{1,60}?\s+but\s+(?!also\b)",
    # 'We didn't add features, we removed them.', 'It's not a cache; it is a database.'
    _NEG1 + r"(?!\s+(?:sure|only|just|even)\b)[^.?!;]{1,80}?(?<!\bif)" + _AFFIRM2,
    # 'It doesn't just store rows, it indexes them.'
    r"\b(?:does|do|did|is|are|was|were|wo)n't\s+(?:just|only|merely|simply)\b[^.?!;]{1,80}?" + _AFFIRM2,
    # 'Forget the benchmarks for a moment.' An imperative that waves one thing away.
    r"^[\s\"'(*_]*(?:forget|ignore|never\s+mind|set\s+aside)\s+(?:about\s+)?(?:the|your|all|those|that|this|"
    r"these|any|what|whatever|everything|our|my|its)\b",
    # 'It would be a mistake to see X as Y', 'It is tempting to think of X as Y'.
    r"\b(?:it\s+would\s+be|it(?:'s|\s+is)|it\s+was|that\s+would\s+be)\s+(?:a\s+(?:mistake|error)|wrong|"
    r"tempting|easy|natural)\s+to\s+(?:see|think|treat|read|call|view|dismiss|assume|believe|regard|mistake|"
    r"write\s+off|frame|confuse|blame|picture)\b",
    # 'less about X and more about Y', 'less a X than a Y'.
    # The lookahead ends the first gap where the words start, so a long run of spaces is read once.
    r"\bless\s+(?:about\s+|of\s+)?(?=[\w'-])[\w' -]{1,40}?\s+and\s+more\s+(?:about\s+|of\s+)?\w+",
    # 'X when in reality Y', 'In reality, it is ...'
    r"\b(?:when|while|but|whereas)\s+in\s+(?:reality|truth|fact)\b",
    # 'The code was never the problem; the process was.'
    r"\b(?:was|is|were|are)\s+never\s+(?:the|a|an|about)\b[^.?!;]{1,60}?[;,]\s*[\w' -]{1,30}?\s(?:was|is|were|are)"
    r"[\s\"')*_]*(?:[.!][\s\"')*_]*)?$",
    # 'It is no longer a question of X but of Y.'
    r"\bno\s+longer\s+(?:a\s+(?:question|matter)\s+of|about)\b",
    # 'Far from slowing us down, the audit sped things up.' 'Far from X, Y' opens on what it is not.
    r"^[\s\"'(*_]*far\s+from\b[^.?!;]{1,80}?,",
    # 'The rollout was anything but smooth.'
    r"\banything\s+but\b",
    r"\b(?:is|are|was|were|does|do|did|has|have)n't\b[^.?!;]{1,80}?[,;]\s*(?:it|they|this|that|he|she|"
    r"we|you)(?:'s|'re|\s+is|\s+are|\s+was|\s+were)\b",
    r"\b(?:is|are|was|were)\s+not\b[^.?!;]{1,80}?[,;]\s*(?:it|they|this|that|he|she|we|you)(?:'s|'re|"
    r"\s+is|\s+are|\s+was|\s+were)\b",
    r"\b(?:it|this|that)(?:'s|\s+is)\s+not\s+(?:that|because)\b[^.?!;]{1,80}?[,;]\s*(?:it|this|that)"
    r"(?:'s|\s+is)\b",
    # 'Speed isn't the feature; reliability is.'
    r"\b(?:is|are|was|were|does|do)(?:n't|\s+not)\b[^.?!;]{1,60}?[;,]\s*[\w' -]{1,30}?\s(?:is|are|was|were|does|do)"
    r"[\s\"')*_]*(?:[.!][\s\"')*_]*)?$",
)]
RE_NOTBUT_WEAK = [re.compile(p, re.I) for p in (
    r"\bnot\b[^.?!;]{1,60}?,\s*but\b",
    r"\bnot\s+(?:just|only|merely|simply|so\s+much)\b",
    r"\bmore\s+than\s+(?:just|merely|simply)\b",
    r"\b(?:is|are|was|it's|that's|they're)\s+more\s+than\s+(?:a|an|the)\b(?!\s+(?:dozen|few|hundred|"
    r"thousand|million|year|month|week|day|hour|decade|minute|second|third|half|quarter|bit|handful|mile|meter|"
    r"metre|foot|inch|gigabyte|megabyte|terabyte|percent)\b)",
    r"\bless\s+(?:about\s+)?(?!than\b)\w+(?:\s+\w+){0,4}?\s+than\b",
    r"\bin\s+reality\b",
    r"\bwhereas\b",
    r"\b(?:a\s+)?distant\s+second\b",
    r"\b(?:comes?|came|coming)\s+second\b",
    r"\btakes?\s+a\s+back\s+seat\b",
    r"\b(?:is|was|are|were)\s+far\s+from\b",
    r"\b(?:is|was|are|were)\s+hardly\b",
    r"\bnever\s+(?:the|a)\s+(?:problem|issue|point|bottleneck|question|goal|hard\s+part)\b",
)]
RE_NEG_ASSERT = re.compile(r"\b(?:(?:is|are|was|were|does|do|did)(?:n't|\s+not|\s+never)|(?:it|this|that|they|he|"
                           r"she)(?:'s|'re|\s+is|\s+are|\s+was)\s+not|not\s+about|never\s+about|"
                           r"not\s+(?:a|an|the)\b|(?:is|was|are|were)\s+(?:hardly|far\s+from)\b)", re.I)
RE_AFFIRM_START = re.compile(r"^[\s\"'(*_]*(?:(?:it|this|that|they|he|she)(?:'s|'re|\s+is|\s+are|\s+was|"
                             r"\s+were)\b|instead\b|rather\b|what\s+(?:it|this|that)\s+(?:is|does)\b|"
                             r"(?:the\s+)?real\b|but\b)", re.I)


@detector(("C-NOTBUT", "contrast",
           "Antithesis: 'not X but Y', 'isn't X, it's Y' (any negation, contracted or not, with a "
           "comma or a semicolon and any verb in the second half: 'We didn't add features, we removed "
           "them.'), 'doesn't just X, it Y', 'hardly X, it is Y', 'forget X', 'it would be a mistake to "
           "see X as Y', 'less X and more Y', 'when in reality', 'X was never the problem; Y was', 'no "
           "longer a question of', 'far from X, Y', 'anything but' or a negated sentence followed by one "
           "that reasserts ('It's not about speed. It's about trust.'). The weaker 'not just', 'not "
           "only', 'more than just', 'is more than a', 'less X than Y', 'in reality', 'whereas', 'is far "
           "from', 'hardly', 'a distant second', 'comes second' and 'never the problem' are reported "
           "only when contrast.candidates is on. All of them are candidates, since a contrast can be "
           "honest, above all when it carries a reason; a voice rule bound to C-NOTBUT or "
           "dials.severity raises them."))
def d_notbut(ctx):
    strong = ctx.severity("C-NOTBUT", "candidate")
    weak = ctx.severity("C-NOTBUT", "candidate") if ctx.dial("contrast", "candidates", default=True) else None
    fix = "say the positive claim once; drop the thing it is not"
    spans = []
    for u in ctx.units:
        for _, m in ctx.scan_all(RE_NOTBUT_STRONG, u):
            spans.append((u.start + m.start(), u.start + m.end(), strong, "not X but Y"))
        if weak:
            for _, m in ctx.scan_all(RE_NOTBUT_WEAK, u):
                spans.append((u.start + m.start(), u.start + m.end(), weak, "contrast frame"))
    prev = None
    for u, brk in ctx.doc.flow():
        if prev is not None and RE_NEG_ASSERT.search(ctx.m(prev)):
            first_p = [t.lower() for t, _, _ in tokens(ctx.m(prev))[:1]]
            toks_u = [t.lower() for t, _, _ in tokens(ctx.m(u))]
            # In 'We didn't add features. We removed them.' the same subject is now affirmed.
            same_subject = (first_p and toks_u and toks_u[0] == first_p[0]
                            and not any(t in NEGATIONS or t.endswith("n't") for t in toks_u))
            if RE_AFFIRM_START.match(ctx.m(u)) or same_subject:
                spans.append((prev.start, u.end, strong, "negation then reassertion across two sentences"))
        prev = u
    reach = -1
    for s, e, sev, msg in sorted(spans, key=lambda x: (x[0], -SEV_RANK[x[2]])):
        # Spans come in start order, so one overlaps an earlier one exactly when it starts before the furthest end.
        if s < reach:
            continue
        reach = e
        yield ctx.hit("C-NOTBUT", sev, s, e, msg, fix)


DENSITY_MIN_HITS = 3


def _density_hits(ctx, code, phrase_rx, dial_key, label):
    hits = list(ctx.finditer(phrase_rx))
    if not hits:
        return
    words = max(ctx.doc.word_count(), 1)
    per = ctx.dial("contrast", dial_key, default=2.0)
    own = ctx.habit_rate(code)
    if own:
        # The author's own measured rate is never a defect.
        per = max(per, 1.5 * own)
    allowed = max(1.0, per * words / 1000.0)
    # A block needs at least DENSITY_MIN_HITS uses as well as the density. Two honest uses in a short note stay
    # candidates.
    base = "candidate" if len(hits) < DENSITY_MIN_HITS or len(hits) <= allowed else "block"
    sev = ctx.severity(code, base) if code in ctx.bound and base == "candidate" else base
    note = "" if base == "candidate" else " (%d in %d words, limit %.1f per 1000)" % (len(hits), words, per)
    for u, m in hits:
        yield ctx.hit(code, sev, u.start + m.start(), u.start + m.end(), "'%s'%s" % (label, note),
                      "state what is done; the rejected option rarely needs naming")


@detector(("C-RATHER", "contrast",
           "Every 'rather than'. Candidate each. They block when the piece has at least three and the "
           "count exceeds contrast.rather_than_per_1000 per 1000 words, or 1.5 times the author's own "
           "corpus rate when that is higher."))
def d_rather(ctx):
    yield from _density_hits(ctx, "C-RATHER", RE_RATHER,
                             "rather_than_per_1000", "rather than")


@detector(("C-INSTEAD", "contrast",
           "Every 'instead of'. Candidate each. They block when the piece has at least three and the "
           "count exceeds contrast.instead_of_per_1000 per 1000 words, or 1.5 times the author's own "
           "corpus rate when that is higher."))
def d_instead(ctx):
    yield from _density_hits(ctx, "C-INSTEAD", RE_INSTEAD,
                             "instead_of_per_1000", "instead of")


RE_NEVER_TAIL = re.compile(r"(?:,|;|\s-)\s+(?:never|not)\b(?!\s+(?:only|just|merely|even|least|to\s+mention|"
                           r"that\s+it\s+matters)\b)", re.I)
RE_NO_FRAGMENT = re.compile(r"^[\s\"'(*_]*(?:Not|No|Never|Nothing|None|Nobody|Zero)(?![\w'-])")


@detector(("C-NEVER", "contrast",
           "A negation hung on the end of a clause (', not the symptom', ', never the cause', "
           "' - not later'), or a short sentence that opens with Not, No, Never, Nothing, None, "
           "Nobody or Zero ('Not even close.', 'No magic.'). Candidate."))
def d_never(ctx):
    sev = ctx.severity("C-NEVER", "candidate")
    sw = ctx.dial("rhythm", "short_words", default=8)
    for u, m in ctx.finditer(RE_NEVER_TAIL):
        yield ctx.hit("C-NEVER", sev, u.start + m.start(), u.start + m.end(),
                      "negation hung on the end of a clause", "state only what is true")
    for u in ctx.units:
        if u.kind in ("sentence", "list-item", "caption") and u.words <= sw and RE_NO_FRAGMENT.match(ctx.m(u)):
            yield ctx.hit("C-NEVER", sev, u.start, u.end, "sentence fragment that opens with a negation",
                          "fold it into the sentence it answers", whole=True)


@detector(("C-NEG2", "contrast",
           "A short sentence that only negates the one before it. It carries a negation and adds at "
           "most one content word ('It looks simple. It isn't.', 'This is a cache. It is not a "
           "database.'). Candidate."))
def d_neg2(ctx):
    sev = ctx.severity("C-NEG2", "candidate")
    sw = ctx.dial("rhythm", "short_words", default=8)
    prev = None
    for u, brk in ctx.doc.flow():
        if prev is not None and u.words <= sw:
            toks = [t.lower() for t, _, _ in tokens(ctx.m(u))]
            if any(t in NEGATIONS or t.endswith("n't") for t in toks):
                new = set(content_words(ctx.m(u))) - set(content_words(ctx.m(prev))) - NEGATIONS
                if len(new) <= 1:
                    yield ctx.hit("C-NEG2", sev, prev.start, u.end,
                                  "sentence that only negates the one before",
                                  "say the true thing in the first sentence", whole=True)
        prev = u


# Personification -----------------------------------------------------

# How far back the subject search walks. A subject further away than this is no longer in reach.
SUBJECT_REACH = 60


def _subject_before(tk, x):
    """Find the subject head of the clause that ends at offset x of tk's text.

    Returns (word, offset of the word) or (None, None) when there is no
    subject, as with an imperative.
    """
    text, toks, low = tk.text, tk.m, tk.low
    n = tk.before(x)
    lo = max(-1, n - 1 - SUBJECT_REACH)
    i = n - 1
    crossed = False
    while i > lo:
        t = toks[i]
        gap = text[t.end():toks[i + 1].start()] if i + 1 < n else text[t.end():x]
        if RE_SUBJ_GAP.search(gap):
            break
        w = low[i]
        if w in ("and", "but", "or", "nor"):
            crossed = True
            break
        if w in CLAUSE_WORDS:
            break
        if w in AUX_SKIP:
            i -= 1
            continue
        if w in ("that", "which") and i > 0:
            return toks[i - 1].group(0), toks[i - 1].start()
        return t.group(0), t.start()
    if crossed:
        # With a shared subject, take the head of the clause before the conjunction.
        start = lo + 1
        for j in range(i - 1, lo, -1):
            gap = text[toks[j].end():toks[j + 1].start()]
            if RE_SUBJ_GAP.search(gap) or low[j] in CLAUSE_WORDS:
                start = j + 1
                break
        for k in range(start + 1, i):
            w = low[k]
            if (w in MODALS_AUX or w in IRREG_PAST or RE_S_ED.search(w)) and low[k - 1] not in DETS:
                return toks[k - 1].group(0), toks[k - 1].start()
        if i > start:
            return toks[i - 1].group(0), toks[i - 1].start()
    return None, None


RE_SUBJ_GAP = re.compile(r"[,;:()\"]")
RE_S_ED = re.compile(r"(?:s|ed)$")


def _before_window(text, at):
    """The few characters before offset at, enough to see 'by ' in front of a name."""
    return text[max(0, at - 16):at]


NOUN_CUE = {"is", "are", "was", "were", "be", "been", "being", "am", "the", "a", "an", "my", "your",
            "our", "their", "its", "his", "her", "this", "these", "those", "of", "in", "for", "with",
            "no", "any", "some", "every", "each", "and", "or", "own", "more", "less", "real", "false",
            "blind", "full", "mutual", "zero", "little", "much", "self"}


# Lexicon words that also stand as nouns, so 'an implied thought' is no predicate.
NOUNABLE = {"thought", "thoughts", "trust", "hope", "hopes", "love", "care", "cares", "fear", "fears",
            "lie", "lies", "struggle", "struggles", "promise", "promises", "demand", "demands", "dream",
            "dreams", "guess", "judge", "smile", "smiles", "laugh", "laughs", "sigh", "sighs", "shrug",
            "wink", "cries", "insists", "want", "wants", "like", "likes", "forgets", "breathes", "sleep",
            "sleeps", "choice", "learn", "feel", "feels", "doubt"}
RE_ADJ_SHAPE = re.compile(r"(?:ed|en|ing|al|ive|ful|ous|ic|able|ible|less|ent|ant|ary|ish|ly)$|-")
RE_PARTICIPLE = re.compile(r"(?:ed|en|wn|ght|ood|ost|elt|eft)$")


RE_PUNCT_AHEAD = re.compile(r"(?<!\s)\s*[,;:.!?]")


def _not_a_predicate(tk, vs, ve):
    """True when the lexicon word at tk.text[vs:ve] is used as a noun or an adjective.

    In 'was trust' or 'a hope' the determiner or copula right before the word
    makes it a noun. In 'an implied thought' adjectives sit between the
    determiner and the word. In 'the expected result' or 'use trusted keys' a
    participle modifies the noun right after it, so it is no predicate.
    """
    mt = tk.text
    word = mt[vs:ve].strip().lower()
    if word.startswith(("is ", "are ", "was ", "were ")):
        return False
    n = tk.before(vs)
    before = tk.low[max(0, n - 5):n]
    if before and before[-1] in NOUN_CUE:
        return True
    k = len(before) - 1
    steps = 0
    while word in NOUNABLE and k >= 0 and steps < 3 and RE_ADJ_SHAPE.search(before[k]) \
            and before[k] not in AUX_SKIP:
        k -= 1
        steps += 1
    if steps and k >= 0 and before[k] in NOUN_CUE:
        return True
    if " " not in word and RE_PARTICIPLE.search(word):
        j = tk.at_or_after(ve)
        nxt = tk.low[j] if j < len(tk) else ""
        noun_next = (bool(nxt) and nxt.isalpha() and nxt not in STOP and nxt not in PREPS
                     and nxt not in PERSON_PRONOUNS and nxt not in AUX_SKIP and not nxt.endswith("ly")
                     and not RE_PUNCT_AHEAD.match(mt, ve))
        if noun_next and (not before or before[-1] in PREPS or before[-1] in BASE_VERBS
                          or before[-1] in CLAUSE_WORDS):
            return True
    return False


@detector(("P-ANIM", "personification",
           "A thing given a mind, meaning a non-person subject with a verb or predicate from the animate "
           "lexicon (wants, knows, decides, cares, refuses, insists, hopes, tries to, expects, "
           "remembers, is happy, earns its keep, tells you, does the heavy lifting and kin). A "
           "subject is a person when it is a personal pronoun, who, someone, people, a name after "
           "'by', a role noun from the lexicon, or a noun the voice adds in "
           "personification.person_nouns. A participle that modifies the noun after it ('the expected "
           "result', 'an implied thought') is no predicate. A thing that owns a human trait ('the "
           "router has a short temper', 'a cache with a long memory', 'holds a grudge', 'its moods') "
           "counts too. So does a thing given a mood or temperament by a linking verb and an "
           "adjective of emotion ('the scheduler gets grumpy under load', 'the parser is fussy about "
           "whitespace', 'a short-tempered proxy'). Greedy, lazy, eager and kin count only with a "
           "complement ('eager to retry'), since bare they are technical terms. "
           "Candidate."))
def d_anim(ctx):
    sev = ctx.severity("P-ANIM", "candidate")
    seen = set()
    for u in ctx.units:
        if u.kind == "heading":
            continue
        mt = ctx.m(u)
        found = [(m.start(1), m.end(1), m.start(0)) for m in ctx.lex.animate.finditer(mt)]
        found += [(m.start(1), m.end(1), m.start(0)) for m in ctx.lex.animate_aux.finditer(mt)]
        tk = ctx.tk(u) if found else None
        for vs, ve, ms in found:
            if ms == vs and _not_a_predicate(tk, vs, ve):
                continue
            subj, at = _subject_before(tk, ms if ms < vs else vs)
            if subj is None:
                continue
            if subj.lower() in DETS or subj.lower() in PREPS or subj.lower() in RELS:
                continue
            if is_person(subj, ctx.persons, _before_window(mt, at)):
                continue
            s, e = u.start + vs, u.start + ve
            key = (u.n, at)
            if key in seen:
                continue
            seen.add(key)
            yield ctx.hit("P-ANIM", sev, s, e,
                          "'%s' %s gives a thing a mind" % (subj, mt[vs:ve].strip()),
                          "say what the thing does mechanically, or name the person who does it")
        for s, e, subj in trait_hits(ctx, u):
            key = (u.n, "trait", s)
            if key in seen:
                continue
            seen.add(key)
            yield ctx.hit("P-ANIM", sev, u.start + s, u.start + e,
                          "a thing given a human trait: '%s'" % " ".join(mt[s:e].split()),
                          "say what the thing does mechanically")


# Grammar habits ------------------------------------------------------

BE_HAVE = {"is", "are", "was", "were", "am", "has", "had", "have"}
COMMON_PAST = {"went", "came", "ran", "won", "did", "got", "sat", "stood", "fell", "grew", "rose", "drew",
               "ended", "landed", "settled"}


def verb_form(w):
    """The finite form a word can take: past, aux, s, base or None.

    This is the one finite-verb test every detector shares. past covers
    irregular pasts and -ed words that are not nouns; aux covers modals,
    be, have and their negations; s is a third-person -s form; base is a
    plain verb from BASE_VERBS.
    """
    w = w.lower()
    if w in DETS or w in PREPS or w in RELS or w in CLAUSE_WORDS:
        return None
    if w in MODALS_AUX or w in BE_HAVE or w in _NEG_AUX:
        return "aux"
    if w in IRREG_PAST or w in COMMON_PAST or (len(w) > 3 and w.endswith("ed") and w not in NOUNS_ED_ING):
        return "past"
    if len(w) > 2 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        return "s"
    if w in BASE_VERBS:
        return "base"
    return None


def is_finite(w, subj="noun", strict=False):
    """True when w can be the finite verb of a clause whose subject is subj.

    subj is a pronoun (he, she, it, i, you, we, they) or "noun", which agrees
    with both the -s form and the base form. strict asks for a word that is
    hard to read as anything else, so it drops base forms and short -s words.
    """
    f = verb_form(w)
    if f in ("past", "aux"):
        return True
    if f == "s":
        return subj in ("he", "she", "it", "noun") and (not strict or (len(w) > 3 and w.lower() not in STOP))
    if f == "base":
        return not strict and subj in ("i", "you", "we", "they", "noun")
    return False


def finite_in(words):
    """True when a run of lowercase words holds a finite verb: 'we moved the parser'."""
    for k, w in enumerate(words):
        f = verb_form(w)
        if f == "aux" or (f == "past" and (k > 0 or w in IRREG_PAST or w in COMMON_PAST)):
            return True
        if f == "s" and k > 0 and len(w) > 3 and words[k - 1] not in DETS and words[k - 1] not in PREPS:
            return True
    return False


# Subjects that agree like a pronoun: 'the sort of thing nobody writes down'.
QUANT_SUBJ = {"nobody": "he", "everyone": "he", "everybody": "he", "someone": "he", "somebody": "he",
              "anyone": "he", "anybody": "he", "people": "they", "few": "they", "many": "they", "most": "they"}
IDIOM_HEADS = {"end", "meantime", "moment", "past", "morning", "evening", "afternoon", "beginning", "interim",
               "first", "last", "start", "long"}
SORT_NOUNS = {"sort", "kind", "type", "class", "variety", "breed", "category"}
# Heads with no determiner that take a zero relative: 'everything you need'.
ZR_HEADS = {"everything", "anything", "something", "nothing", "everyone", "anyone", "someone", "nobody",
            "everybody", "anybody", "somebody"}
ADVERB_GAP = {"never", "always", "really", "actually", "just", "still", "also", "already", "often",
              "sometimes", "usually", "simply", "only", "even", "rarely", "seldom", "hardly", "now",
              "then", "almost", "nearly", "finally", "quietly", "barely", "not", "ever", "first", "later",
              "eventually", "probably", "certainly"}


def _plural_noun(w):
    """A bare plural noun that can open a clause: users, servers, customers."""
    return (w.isalpha() and len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is"))
            and w not in STOP and w not in PREPS and w not in DETS and w not in CLAUSE_WORDS)


def _plain_verb(w):
    """A word that can only be a verb after I, you, we or they: 'the problem you notice'."""
    return (w.isalpha() and len(w) > 2 and w not in STOP and w not in PREPS and w not in DETS
            and w not in CLAUSE_WORDS and w not in RELS and not w.endswith("ly"))


def zero_relatives(text, base=0):
    """Spans of zero-relative candidates: 'the tool I built', 'a bug we found'."""
    toks = list(RE_TOK.finditer(text))
    low = [t.group(0).lower() for t in toks]
    out = []

    def clean_gap(a, b):
        return not RE_NONSPACE.search(text, toks[a].end(), toks[b].start())

    for i, w in enumerate(low):
        if w in ZR_HEADS and i + 1 < len(toks) and clean_gap(i, i + 1):
            # 'everything you need', 'anything we ship'
            j = i + 1
            if low[j] in SUBJ_PRON and low[j] != "it":
                v = j + 1
                while v < len(low) and low[v] in ADVERB_GAP and clean_gap(v - 1, v):
                    v += 1
                if v < len(low) and clean_gap(v - 1, v) and is_finite(low[v], low[j]):
                    out.append((base + toks[i].start(), base + toks[v].end()))
            continue
        if w not in DETS:
            continue
        # 'In the end we shipped' is an idiom, not a head with a relative clause.
        if i + 1 < len(low) and low[i + 1] in IDIOM_HEADS and i > 0 and low[i - 1] in PREPS:
            continue
        # 'after the second cache we decided' opens a clause, it is no relative.
        if i > 0 and low[i - 1] in ("after", "before", "since", "until", "once", "when", "while", "if",
                                    "because", "unless", "although", "though"):
            continue
        for k in (1, 2, 3):
            j = i + k
            if j + 1 >= len(toks) or not clean_gap(j - 1, j) or not clean_gap(j, j + 1):
                break
            mid = low[i + 1:j + 1]
            # 'the sort of problem', 'the kind of bug': 'of' belongs to the head here.
            mid_check = [x for k2, x in enumerate(mid) if not (x == "of" and k2 > 0 and mid[k2 - 1] in SORT_NOUNS)]
            if any(x in RELS or x in DETS or x in PREPS or x in CLAUSE_WORDS or x in NEGATIONS
                   or x in MODALS_AUX or x in IRREG_PAST for x in mid_check):
                break
            # A word before the head that ends in s is more likely a verb ('the cache wants').
            if any(x.endswith("s") and not x.endswith("ss") for x in mid[:-1]):
                break
            # 'the morning reading the tickets' is a participle phrase, not a head.
            if any(x.endswith("ing") and len(x) > 4 and x not in NOUNS_ED_ING for x in mid):
                break
            subj = low[j + 1]
            end = None
            if subj in CONTRACTED_SUBJ:
                end = j + 1
            elif (subj in SUBJ_PRON or subj in QUANT_SUBJ) and j + 2 < len(toks) and clean_gap(j + 1, j + 2):
                v = j + 2
                # In 'the sort of problem you only notice' an adverb sits before the verb.
                while v + 1 < len(toks) and low[v] in ADVERB_GAP and clean_gap(v, v + 1):
                    v += 1
                agree = QUANT_SUBJ.get(subj, subj)
                if is_finite(low[v], agree) or (agree in ("i", "you", "we", "they") and _plain_verb(low[v])):
                    end = v
            elif (low[j].endswith("s") and not low[j].endswith("ss") and low[j] not in STOP
                  and _plural_noun(subj) and j + 2 < len(toks) and clean_gap(j + 1, j + 2)):
                # In 'the errors users see' a plural head, a bare plural subject and a plural verb make the
                # clause. A singular head ('the team members review') reads as a compound noun.
                v = j + 2
                while v + 1 < len(toks) and low[v] in ADVERB_GAP and clean_gap(v, v + 1):
                    v += 1
                if is_finite(low[v], "they") or (verb_form(low[v]) is None and _plain_verb(low[v])
                                                 and not low[v].endswith("s")):
                    end = v
            elif subj in SUBJ_DET and j + 3 < len(toks) and clean_gap(j + 1, j + 2) and clean_gap(j + 2, j + 3):
                noun = low[j + 2]
                verb = low[j + 3]
                if noun not in DETS and noun not in PREPS and noun not in RELS and noun not in STOP:
                    if verb in BASE_VERBS and verb not in IRREG_PAST and not noun.endswith("s"):
                        pass
                    elif is_finite(verb, "noun"):
                        end = j + 3
            if end is not None:
                out.append((base + toks[i].start(), base + toks[end].end()))
                break
    return out


# Verbs that take a 'that' clause as their object: 'I think that it works'.
_COMPLEMENT_BASE = """
say know think believe mean show suggest prove note admit claim ensure imply hope realize realise notice
decide find feel guess agree argue assume expect learn see hear read tell insist mention remember forget
understand explain confirm report state warn write promise doubt fear figure discover check verify
demonstrate indicate reveal require recommend ask wish pretend seem appear worry complain add reply answer
conclude assert maintain predict recall sense suspect swear teach prefer accept deny emphasize stress
""".split()


def _verb_forms(base):
    forms = {base}
    stem = base[:-1] if base.endswith("e") else base
    forms.update({base + "s", base + "es", stem + "ed", base + "d", stem + "ing", base + "ing"})
    if base.endswith("y") and base[-2:-1] not in "aeiou":
        forms.update({base[:-1] + "ies", base[:-1] + "ied"})
    return forms


COMPLEMENT_VERBS = set().union(*(_verb_forms(b) for b in _COMPLEMENT_BASE)) | IRREG_PAST
# Nouns whose 'that' usually opens a complement ('the fact that we shipped').
COMPLEMENT_NOUNS = {"fact", "idea", "chance", "hope", "belief", "sense", "claim", "news", "sign", "proof",
                    "evidence", "feeling", "notion", "possibility", "assumption", "impression", "risk",
                    "danger", "rumor", "worry", "fear", "suspicion", "conviction", "view", "thought",
                    "argument", "promise", "guarantee", "point", "reason", "hint", "lesson", "suggestion"}
# Words that make 'that' a conjunction or a pointer, never a relative pronoun.
NOT_BEFORE_REL = {"so", "such", "now", "given", "except", "provided", "assuming", "sure", "glad", "aware",
                  "clear", "true", "possible", "likely", "certain", "obvious", "afraid", "convinced", "proud",
                  "happy", "sad", "sorry", "lucky", "odd", "strange", "funny", "good", "bad", "important",
                  "unlikely", "means", "how", "much", "far", "long", "like", "just", "only", "even", "seeing"}
# Words ending in -ed or -ing that are nouns all the same.
NOUNS_ED_ING = {"need", "needs", "speed", "seed", "bed", "feed", "shed", "deed", "creed", "greed", "breed",
                "weed", "red", "sled", "shred", "thing", "things", "string", "strings", "building",
                "buildings", "meeting", "meetings", "setting", "settings", "morning", "mornings", "evening",
                "spring", "ring", "wing", "ceiling", "warning", "warnings", "wedding", "sibling", "opening",
                "heading", "headings", "ending", "listing", "mapping", "binding", "bindings", "painting",
                "drawing", "recording", "offering", "posting", "ping", "king", "nothing", "something",
                "anything", "everything"}
_NEG_AUX = {"doesn't", "don't", "didn't", "won't", "isn't", "aren't", "wasn't", "weren't", "can't",
            "couldn't", "wouldn't", "shouldn't", "hasn't", "haven't", "hadn't", "cannot"}
PRONOUN_HEADS = {"anything", "something", "everything", "nothing", "one", "ones", "those"}


def _noun_before_that(low, i):
    """True when low[i - 1] reads as the noun a relative 'that' attaches to."""
    w = low[i - 1]
    if w in PRONOUN_HEADS:
        return True
    if (w in STOP or w in DETS or w in PREPS or w in CLAUSE_WORDS or w in MODALS_AUX or w in NOT_BEFORE_REL
            or w in SUBJ_PRON or w.endswith("ly") or not w.isalpha() and "'" not in w and "-" not in w):
        return False
    # In 'the report that', 'keep notes that' or 'of tests that' the word is a noun after all.
    two = low[i - 2] if i >= 2 else ""
    determined = (any(x in DETS or x in SUBJ_DET for x in low[max(0, i - 3):i - 1])
                  or (two not in SUBJ_PRON and (two in BASE_VERBS or two in IRREG_PAST or two in PREPS
                                                or (len(two) > 3 and two.endswith("ed")))))
    if w in NOUNS_ED_ING:
        return True
    if (w.endswith("ed") and len(w) > 3) or (w.endswith("ing") and len(w) > 4):
        return False
    if w in COMPLEMENT_VERBS or w in BASE_VERBS:
        return determined
    return True


def overt_relatives(text):
    """Count overt relative 'that', the counterpart of a zero relative.

    A relative 'that' follows the noun it modifies and opens a clause with a
    gap in it. It is followed by a verb when it is the subject ('tests that
    assert against it', 'the code that will ship') and by a subject and a verb
    when it is the object ('a problem that I run into', 'the bug that the
    parser found'). 'that' as a conjunction ('I found out that the build
    failed', 'so that', 'now that'), as a pointer ('that build') or after a
    complement noun with a full clause ('the fact that we shipped') is not
    counted.
    """
    toks = list(RE_TOK.finditer(text))
    low = [t.group(0).lower().replace("\u2019", "'") for t in toks]
    n = 0
    for i, w in enumerate(low):
        if w != "that" or i < 1:
            continue
        if text[toks[i - 1].end():toks[i].start()].strip():
            continue
        if not _noun_before_that(low, i):
            continue
        # A result clause: 'so slow that', 'such a mess that'.
        if low[i - 2:i - 1] in (["so"], ["such"]) or low[i - 3:i - 2] == ["such"]:
            continue
        j = i + 1
        while j < len(low) and low[j] in ADVERB_GAP:
            j += 1
        if j >= len(low):
            continue
        nxt = low[j]
        if nxt in SUBJ_PRON or nxt in CONTRACTED_SUBJ:
            # Object relative unless the noun takes a complement clause.
            if low[i - 1] not in COMPLEMENT_NOUNS:
                n += 1
            continue
        if nxt in SUBJ_DET and nxt != "a" and j + 2 < len(low):
            if low[i - 1] not in COMPLEMENT_NOUNS and low[j + 1] not in STOP and is_finite(low[j + 2]):
                n += 1
            continue
        plural = (low[i - 1].endswith("s") and not low[i - 1].endswith("ss")) or low[i - 1] in (
            "people", "those", "ones", "children", "men", "women", "data")
        if is_finite(nxt, "noun" if plural else "he"):
            n += 1
        elif plural and nxt.isalpha() and nxt not in STOP and nxt not in PREPS and nxt not in CLAUSE_WORDS \
                and not nxt.endswith("ly"):
            # After a plural head the next word is a plural verb: 'tests that assert'.
            n += 1
    return n


@detector(("T-ZEROREL", "grammar",
           "A zero-relative clause is a determiner, up to three words, then a subject (I, you, we, "
           "they, he, she, it, or my/your/our/their/the/a and a noun) and a finite verb or modal, "
           "with no that, which or who between ('the tool I built', 'a bug the team found'). An "
           "adverb may sit before the verb ('the sort of problem you only notice'). The head may be "
           "'the sort of', 'the kind of' and kin, or a pronoun such as everything or anyone "
           "('everything you need'). "
           "Candidate, since whether it is a defect depends on the voice."))
def d_zerorel(ctx):
    sev = ctx.severity("T-ZEROREL", "candidate")
    for u in ctx.units:
        for s, e in zero_relatives(ctx.m(u), u.start):
            yield ctx.hit("T-ZEROREL", sev, s, e, "zero relative (no 'that')",
                          "check the voice and add 'that' if the author writes it")


RE_APPOS = re.compile(r",\s+(?:exactly|precisely|just|simply)\s+(?:the|a|an|this|that|these|those|what|how|"
                      r"one|my|your|our|their|his|her|its|like)\b", re.I)


RE_APPOS_BARE = re.compile(r"(?<=[\w'\")]),[ \t]+(?:a|an|the)[ \t]+[^,;:.!?()]+?(?=[ \t]*(?:[,;:.!?)\"]|$))", re.I)
SUBORDINATORS = {"when", "if", "because", "after", "before", "while", "once", "although", "though", "since",
                 "as", "until", "unless", "whenever", "wherever", "whether"}
APPOS_PREV_STOP = {"however", "though", "too", "yes", "no", "well", "now", "then", "so", "also", "first",
                   "second", "finally", "today", "yesterday", "instead", "still", "again", "later", "anyway",
                   "indeed", "meanwhile", "otherwise", "said", "says", "asked", "wrote", "replied"}


RE_CLAUSE_PUNCT = re.compile(r"[,;]")
RE_AND_OR = re.compile(r"\b(?:and|or)\b", re.I)
RE_END_PUNCT = re.compile(r"[.!?]")
RE_AND_OR_DET = re.compile(r"\b(?:and|or)\s+(?:a|an|the)\b", re.I)
RE_COMMA_AHEAD = re.compile(r"(?<![ \t])[ \t]*,")


def _next_at(positions, x):
    """The first position at or after x, or None."""
    i = bisect.bisect_left(positions, x)
    return positions[i] if i < len(positions) else None


def bare_appositives(mt, tk=None):
    """Spans of ', the X ...' that renames the noun before the comma.

    The phrase runs from the comma to the end of the sentence or the next
    comma. It is no appositive when the text before the comma has no main
    verb ('In the end, the tests pass'), opens with a subordinator ('When it
    failed, the team rolled back'), when the phrase is itself a clause (det,
    noun, finite verb) or when it is one item of a list. Every position is
    found once up front, so the cost grows in step with the length of the
    text.
    """
    tk = tk or Toks(mt)
    punct = [m.start() for m in RE_CLAUSE_PUNCT.finditer(mt)]
    andor = [m.start() for m in RE_AND_OR.finditer(mt)]
    ends = [m.start() for m in RE_END_PUNCT.finditer(mt)]
    out = []
    for m in RE_APPOS_BARE.finditer(mt):
        i = bisect.bisect_left(punct, m.start())
        clause_start = punct[i - 1] if i else -1
        lo, hi = tk.at_or_after(clause_start + 1), tk.before(m.start())
        head = tk.low[lo:hi]
        if not head or head[0] in SUBORDINATORS or head[-1] in APPOS_PREV_STOP or head[-1] in STOP \
                or head[-1].endswith("ly") or head[-1].isdigit():
            continue
        c = RE_COMMA_AHEAD.match(mt, m.end())
        after = tk.at_or_after(c.end()) if c else len(tk)
        # In 'The fix, a one-line patch, landed' an aside between commas follows the subject and its verb follows the aside.
        subject_slot = (clause_start == -1 and c is not None and after < len(tk) and len(head) <= 4
                        and (head[0] in DETS or tk.m[tk.at_or_after(0)].group(0)[:1].isupper())
                        and is_finite(tk.low[after], "noun", strict=True))
        if clause_start == -1 and not finite_in(head) and not subject_slot:
            continue
        phrase = tk.low[tk.at_or_after(m.start()):tk.before(m.end())]
        if len(phrase) < 2:
            continue
        # det noun verb: 'the tests passed' is a clause, not a name.
        k = 1
        while k < len(phrase) - 1 and RE_ADJ_SHAPE.search(phrase[k]) and phrase[k] not in STOP:
            k += 1
        nxt = phrase[k + 1] if k + 1 < len(phrase) else ""
        if nxt and is_finite(nxt, "noun", strict=True):
            continue
        # A list such as 'apples, the pears and a melon' is no appositive.
        if c and not subject_slot:
            ao, stop = _next_at(andor, c.end()), _next_at(ends, c.end())
            if ao is not None and (stop is None or ao < stop):
                continue
        if RE_AND_OR_DET.search(m.group(0)):
            continue
        if clause_start != -1 and head[-1] in ("and", "or"):
            continue
        out.append((m.start(), m.end()))
    return out


@detector(("A-APPOS", "grammar",
           "A bare appositive. One form is a comma followed by exactly, precisely, just or simply and a "
           "determiner (', exactly the kind of thing'). The other is a comma, then a, an or the and a "
           "noun phrase that renames the noun before the comma and runs to the end of the sentence or "
           "the next comma ('We moved to Redis, the store everyone already ran.'). Lists, clauses "
           "after an introductory phrase and det-noun-verb clauses are not counted. Candidate."))
def d_appos(ctx):
    sev = ctx.severity("A-APPOS", "candidate")
    seen = set()
    for u, m in ctx.finditer(RE_APPOS):
        seen.add(u.start + m.start())
        yield ctx.hit("A-APPOS", sev, u.start + m.start(), u.start + m.end(), "bare appositive",
                      "make it a full clause or cut it")
    for u in ctx.units:
        if u.kind == "heading":
            continue
        for s, e in bare_appositives(ctx.m(u), ctx.tk(u)):
            if u.start + s in seen:
                continue
            yield ctx.hit("A-APPOS", sev, u.start + s, u.start + e, "bare appositive that renames the noun before it",
                          "give it its own sentence with a verb, or cut it")


# Lexicon and layout --------------------------------------------------

@detector(("L-MACHINE", "lexicon",
           "Words and phrases typical of generated prose, from defaults/lexicon.json (delve, "
           "tapestry, seamless, robust, leverage, crucial, navigate the, at its core, the real X, "
           "here's the thing, think of it as, under the hood, the result?, let's dive and about 240 "
           "more). Severity from lexicon.machine_words or per entry. With a voice, an entry the "
           "author's confirmed corpus uses is a candidate that says how often."))
def d_machine(ctx):
    default = ctx.dial("lexicon", "machine_words", default="warn")
    # Unanchored entries run once over all units joined, which is far cheaper than once per unit.
    # Anchored entries ('^...') only ever match at a unit's start.
    sep = "\n\n"
    texts, starts, pos = [], [], 0
    for u in ctx.units:
        starts.append(pos)
        texts.append(ctx.m(u))
        pos += len(texts[-1]) + len(sep)
    joined = sep.join(texts)
    covered = bytearray(len(ctx.doc.masked) + 1)
    found = []
    squeezed = Squeezed(joined)
    lex = ctx.lex
    for order, own in enumerate(lex.machine_sev):
        lits, window = (), None
        if ctx.lex.prefilter:
            lit = ctx.lex.machine_lit[order]
            if lit and not squeezed.has_any((lit,)):
                continue  # the entry cannot match without its literal
            lits, window = ctx.lex.machine_need(order)
            if not lit and lits and not squeezed.has_any(lits):
                continue
        sev = ctx.severity("L-MACHINE", own or default)
        if not _sev_ok(sev):
            continue
        rx = lex.machine_rx(order)
        if rx.pattern.startswith("^"):
            hits = [(k, m) for k, mt in enumerate(texts) for m in [rx.match(mt)] if m]
        else:
            hits = []
            scan = squeezed.finditer(rx, lits, window) if window else rx.finditer(joined)
            for m in scan:
                k = bisect.bisect_right(starts, m.start(1)) - 1
                if m.end(1) <= starts[k] + len(texts[k]):
                    hits.append((k, m))
        for k, m in hits:
            off = ctx.units[k].start - starts[k] if not rx.pattern.startswith("^") else ctx.units[k].start
            a, b = off + m.start(1), off + m.end(1)
            if any(covered[a:b]):
                continue
            covered[a:b] = b"\x01" * (b - a)
            found.append((a, b, sev, m.group(1).strip(), rx.pattern))
    for a, b, sev, phrase, pat in sorted(found):
        yield ctx.hit("L-MACHINE", sev, a, b, "machine-prose phrase '%s'" % phrase,
                      "say the concrete thing this phrase stands in for, or cut it", key=pat)


@detector(("L-SIGNPOST", "lexicon",
           "A sentence that opens with a signpost: Moreover, Furthermore, Additionally, Importantly, "
           "In conclusion, Ultimately, In summary, Overall and kin. Severity from lexicon.signposts. "
           "With a voice, a signpost the author's confirmed corpus uses is a candidate that says how often."))
def d_signpost(ctx):
    sev = ctx.severity("L-SIGNPOST", ctx.dial("lexicon", "signposts", default="warn"))
    if not _sev_ok(sev):
        return
    for u in ctx.units:
        if u.kind == "heading":
            continue
        m = ctx.lex.signpost.match(ctx.m(u))
        if m:
            yield ctx.hit("L-SIGNPOST", sev, u.start + m.start(1), u.start + m.end(1),
                          "signpost opener '%s'" % m.group(1), "cut it; the order already shows the link",
                          key=" ".join(m.group(1).lower().split()))


@detector(("L-QA", "layout",
           "A short question the text answers itself in the next sentence ('The result? A faster "
           "build.', 'Why does it matter? Because ...'). Candidate."))
def d_qa(ctx):
    sev = ctx.severity("L-QA", "candidate")
    sw = ctx.dial("rhythm", "short_words", default=8)
    prev = None
    for u, brk in ctx.doc.flow():
        if prev is not None and not brk and prev.para == u.para and prev.words <= sw:
            if prev.text.rstrip("*_)\"' ").endswith("?") and not u.text.rstrip("*_)\"' ").endswith("?"):
                yield ctx.hit("L-QA", sev, prev.start, u.end, "question asked and answered by the writer",
                              "state the answer directly", whole=True)
        prev = u


RE_STEP_START = re.compile(r"^[\s\"'(*_]*(first(?:ly)?|second(?:ly)?|third(?:ly)?|then|next|after\s+that|"
                           r"afterwards?|finally|lastly|last|to\s+(?:start|begin)(?:\s+with)?|"
                           r"(?:(?:you|we|i)\s+(?:can\s+|should\s+|will\s+|'ll\s+)?)?(?:start|begin)(?:\s+off)?\s+"
                           r"(?:by|with))\b(?!\s+(?:time|of|one|week|year|month|day|night|thing|step)\b)", re.I)
RE_STEP_MID = re.compile(r"(?:[,;]\s+|\band\s+|\s-\s+)(then|next|after\s+that|afterwards?|finally|lastly|"
                         r"(?:move|go)\s+on\s+to|(?:end|finish|wrap\s+up)\s+(?:by|with)|"
                         r"once\s+(?:that|this|it)(?:'s|\s+is)\s+(?:done|in\s+place|finished)|"
                         r"when\s+(?:that|this|it)(?:'s|\s+is)\s+done)\b"
                         r"|\bstep\s+(?:\d+|one|two|three|four)\b|(?<![\w(])\(?\d\)(?=\s)", re.I)


@detector(("L-STEPS", "layout",
           "Three or more sequential steps written inside one prose paragraph, marked by sequence words "
           "(first, start by, begin with, then, next, after that, move on to, end with, finally, once that "
           "is done, step 2, (3) ...). One sentence can hold all three ('Begin with the tests, move on to "
           "the docs and end with the changelog.'). A candidate, since a numbered list or a table may "
           "serve the reader better."))
def d_steps(ctx):
    sev = ctx.severity("L-STEPS", "candidate")
    for b in ctx.doc.blocks:
        if b.kind != "paragraph":
            continue
        marks = []
        for u in b.units:
            mt = ctx.m(u)
            if RE_STEP_START.match(mt):
                marks.append(u)
            marks.extend([u] * len(RE_STEP_MID.findall(mt)))
        if len(marks) >= 3:
            yield ctx.hit("L-STEPS", sev, marks[0].start, marks[-1].end,
                          "%d sequential steps inside one paragraph" % len(marks),
                          "consider a numbered list", whole=True)


@detector(("L-TITLECASE", "layout",
           "A heading in title case, meaning two or more major words are capitalized, a minor word such "
           "as of, the or with is, or the one major word after the first is. All-caps words and words "
           "with inner capitals are ignored. Candidate, since names and product titles are capitalized "
           "too."))
def d_titlecase(ctx):
    for u in ctx.units:
        if u.kind != "heading":
            continue
        toks = [t for t in tokens(ctx.m(u)) if t[0][0].isalpha()]
        if len(toks) < 2:
            continue
        rest = toks[1:]
        minor_cap = [t for t in rest if t[0].lower() in MINOR and t[0][0].isupper() and not t[0].isupper()]
        major = [t for t in rest if t[0].lower() not in MINOR and not t[0].isupper()
                 and not any(c.isupper() for c in t[0][1:])]
        if not (minor_cap or (len(major) >= 2 and all(t[0][0].isupper() for t in major))
                or (len(major) == 1 and major[0][0][0].isupper())):
            continue
        # Names and product titles are capitalized in honest headings too, so this stays a candidate.
        yield ctx.hit("L-TITLECASE", ctx.severity("L-TITLECASE", "candidate"), u.start, u.end,
                      "title-case heading", "use sentence case", whole=True)


RE_BOLDLEAD = re.compile("^(?:[-*+]|\\d{1,9}[.)])[ \\t]+(?:\\[[ xX]\\][ \\t]+)?((?:\\*\\*|__)[^*_\\n]{1,80}?"
                         "(?:(?:\\*\\*|__)[ \\t]*[:\\-\u2013\u2014]|:[ \\t]*(?:\\*\\*|__)))")


@detector(("L-BOLDLEAD", "layout",
           "A bullet that opens with a bold label and a colon ('- **Speed**: ...' or "
           "'- **Speed:** ...') or a bold label and a dash. Candidate."))
def d_boldlead(ctx):
    sev = ctx.severity("L-BOLDLEAD", "candidate")
    src = ctx.doc.source
    for b in ctx.doc.blocks:
        if b.kind != "list-item" or b.raw_start < 0:
            continue
        le = src.find("\n", b.raw_start)
        le = len(src) if le < 0 else le
        m = RE_BOLDLEAD.match(src[b.raw_start:le])
        if m:
            yield ctx.hit("L-BOLDLEAD", sev, b.raw_start + m.start(1), b.raw_start + m.end(1),
                          "bullet opens with a bold label", "write the item as a plain sentence",
                          whole=True)


@detector(("L-EMOJI", "layout",
           "An emoji used as a bullet (a list item or paragraph line that starts with one) or an "
           "emoji anywhere in a heading. Candidate."))
def d_emoji(ctx):
    sev = ctx.severity("L-EMOJI", "candidate")
    msk = ctx.doc.masked
    for b in ctx.doc.blocks:
        if b.kind == "heading" and b.units:
            u = b.units[0]
            for i in range(u.start, u.end):
                if is_emoji(msk[i]):
                    yield ctx.hit("L-EMOJI", sev, i, i + 1, "emoji in a heading", "remove it")
                    break
        elif b.kind in ("list-item", "paragraph", "table"):
            for _, cs, ce in b.lines:
                if ce > cs and is_emoji(msk[cs]):
                    yield ctx.hit("L-EMOJI", sev, cs, cs + 1, "emoji used as a bullet", "remove it")


RE_TRIAD = re.compile(r"(?<![\w'\ue000\ue001-])[\w'-]+(?![\w'-])(?:[ \t]+[\w'-]+(?![\w'-])){0,2},[ \t\n]+[\w'-]+(?![\w'-])"
                      r"(?:[ \t]+[\w'-]+(?![\w'-])){0,2},?"
                      r"[ \t\n]+(?:and|or)[ \t\n]+[\w'-]+")


RE_ANAPHORA = re.compile(r"(?<![\w'\ue000\ue001-])(?P<w>[A-Za-z][\w'-]*(?:\s+[A-Za-z][\w'-]*)?)\s+[^,;.!?]{1,40}?,\s+(?P=w)\s+"
                         r"[^,;.!?]{1,40}?,?\s+(?:(?:and|or)\s+)?(?P=w)\b", re.I)
ANAPHORA_SKIP = {"the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "at", "by", "is"}
# A run that may repeat starts only where the run starts, so a long run is scanned once, not once per character.
RE_TAIL = re.compile(r"(?<![.!?\s\"')*_])[.!?\s\"')*_]+$")
RE_LIST_SPLIT = re.compile(r",|(?<!\s)\s+(?:and|or)\s+")
# Every word is bounded on both sides, so the engine never retries a shorter piece of a long word.
_W = r"[\w'-]+(?![\w'-])"
RE_PRED_LIST = re.compile(r"(?<![\w'\ue000\ue001-])(?P<a>" + _W + r"(?:[ \t]+" + _W + r")?),[ \t]+(?P<b>" + _W + r"(?:[ \t]+" + _W
                          + r")?),?[ \t]+(?:and|or)[ \t]+(?P<c>" + _W + r"(?:[ \t]+" + _W + r")?)$")
COPULAS = {"is", "are", "was", "were", "be", "been", "feels", "felt", "feel", "looks", "looked", "seems",
           "seemed", "stays", "stayed", "remains", "remained", "becomes", "became", "sounds", "sounded"}
RE_ABSTRACT = re.compile(r"(?:ity|ness|ion|ment|ance|ence|dom|ship|ism|cy|th)$")


def _bare_items(items, participles=False):
    """True when every item is one or two plain lowercase words with no determiner or verb.

    After a linking verb a participle is an adjective ('felt cluttered, noisy and dated'), so
    participles may be allowed.
    """
    for it in items:
        ws = it.split()
        if not ws or len(ws) > 2 or ws[0].lower() in DETS or ws[0].lower() in STOP:
            return False
        bad = ("aux",) if participles else ("aux", "past")
        if any(not w.islower() or w in PREPS or verb_form(w) in bad for w in ws):
            return False
    return True


RE_SPACE_RUN = re.compile(r"\s*")
RE_GAP = re.compile(r",?\s+")  # where the tail of a triad can start
RE_OR_AND = re.compile(r"and|or")


def triad_parts(body):
    """(a, b, c) of 'a, b and c' or 'a, b, or c' that is all of body, else None. Linear.

    a runs to the first comma. b is the shortest stretch after it that the
    tail ', and c' (comma optional, 'and' or 'or', c to the end) can follow.
    None of a, b and c holds a comma, a semicolon or a colon. The result is
    the match of ^([^,;:]+?),\\s+([^,;:]+?),?\\s+(?:and|or)\\s+([^,;:]+)$
    (a backtracking pattern that is quadratic on 'x, y and z and z and ...'),
    found by trying each place the tail can start once.
    """
    n = len(body)
    i = body.find(",")
    if i < 1 or ";" in body[:i] or ":" in body[:i]:
        return None
    bad = max(body.rfind(","), body.rfind(";"), body.rfind(":"))  # c starts after the last of these
    stop = n  # b cannot reach past the next comma, semicolon or colon
    for ch in ",;:":
        k = body.find(ch, i + 1)
        if k >= 0:
            stop = min(stop, k)

    def tail(k):
        # Where c starts when ',?\s+(?:and|or)\s+c$' matches at k, else None.
        p = k + 1 if k < n and body[k] == "," else k
        q = RE_SPACE_RUN.match(body, p).end()
        m = RE_OR_AND.match(body, q) if q > p else None
        if not m:
            return None
        r = m.end()
        t = RE_SPACE_RUN.match(body, r).end()
        if t == r:
            return None
        if t == n:
            t = n - 1  # c takes the last whitespace character back
            if t <= r:
                return None
        return t if t > bad else None

    s0 = i + 1
    first = RE_SPACE_RUN.match(body, s0).end()
    if first == s0:
        return None
    # The whitespace after the first comma is taken whole while b grows until the tail fits. Every
    # place inside one run of whitespace gives the same tail, so each run is tried once, at its start.
    for m in RE_GAP.finditer(body, first + 1):
        k = m.start()
        if k > stop:
            break
        c = tail(k)
        if c is not None:
            return body[:i], body[first:k], body[c:]
    # Then the first whitespace gives back one character, which is then all of b.
    for w in (first - 1, first - 2):
        if w > s0:
            c = tail(w + 1)
            if c is not None:
                return body[:i], body[w:w + 1], body[c:]
    return None


def _verb_triad(tk):
    """The span of one subject with three verbs, or None: 'The service owns its data, exposes an API and publishes events'."""
    mt = tk.text
    body = RE_TAIL.sub("", mt.strip())
    parts = triad_parts(body)
    if not parts:
        return None
    a, b, c = (RE_TOK.findall(x) for x in parts)
    if len(a) < 3 or len(b) < 2 or len(c) < 2:
        return None
    fb, fc = verb_form(b[0]), verb_form(c[0])
    if not fb or fb != fc or b[0].lower() in STOP or c[0].lower() in STOP:
        return None
    # The first item is subject plus verb, so look for a verb of the same form in its first five words.
    for k in range(1, min(5, len(a) - 1)):
        w = a[k].lower()
        if a[k - 1].lower() in DETS or a[k - 1].lower() in PREPS:
            continue
        if verb_form(w) == fb and w not in STOP and a[0].lower() not in PREPS and a[0].lower() not in SUBORDINATORS:
            # The objects after the second and third verbs must not be bare nouns of a noun list.
            if b[1].lower() in CLAUSE_WORDS or c[1].lower() in CLAUSE_WORDS:
                return None
            return (mt.find(a[k]), len(mt.rstrip()))
    return None


def _bare_list_sentence(tk, limit, words):
    """True for a short sentence that is nothing but a three-part list: 'Less code, fewer bugs, happier users.'"""
    if words > limit:
        return False
    body = RE_TAIL.sub("", tk.text.strip())
    if "," not in body:
        return False
    parts = [p for p in RE_LIST_SPLIT.split(body) if p.strip()]
    if len(parts) < 3 or any(len(p.split()) > 4 for p in parts):
        return False
    first = None
    for k, p in enumerate(parts):
        ws = [w.lower() for w in RE_TOK.findall(p)]
        # A clause or an aside between commas ('as it turns out', 'was a typo') makes it a sentence, not a list.
        if not ws or ws[0] in SUBJ_PRON or ws[0] == "there" or ws[0] in SUBORDINATORS or ws[0] in CLAUSE_WORDS:
            return False
        if any(w in SUBJ_PRON or verb_form(w) == "aux" for w in ws):
            return False
        if k == 0:
            first = ws[0]
            if any(w in IRREG_PAST or w in PREPS for w in ws) and first not in BASE_VERBS:
                return False
        elif first in DETS and verb_form(ws[0]) in ("past", "s"):
            # 'The fix, a one-line patch, landed on Friday' is a subject, an aside and a verb.
            return False
    return True


def _predicate_list(tk, abstractions):
    """The span of a predicate that is one bare three-part list: 'The tool is small, quick and boring.'"""
    body = RE_TAIL.sub("", tk.text.rstrip())
    m = RE_PRED_LIST.search(body)
    if not m:
        return None
    start = m.start("a")
    first = m.group("a").split()
    if len(first) == 2 and (first[0].lower() in COPULAS or is_finite(first[0])):
        # In 'is fast, cheap and boring' the regex took the verb into the first item.
        start = m.start("a") + m.group("a").index(first[1], len(first[0]))
    items = [m.group("a")[start - m.start("a"):], m.group("b"), m.group("c")]
    n = tk.before(start)
    if n < 2:
        return None
    verb = tk.low[n - 1]
    if tk.text[tk.ends[n - 1]:start].strip():
        return None
    if not _bare_items(items, participles=verb in COPULAS):
        return None
    if verb in COPULAS:
        return (tk.starts[n - 1], m.end())
    # After any other verb the items must read as abstractions: 'we wanted speed, focus and control'.
    if not is_finite(verb) or verb in STOP:
        return None
    heads = [it.split()[-1].lower() for it in items]
    abstract = sum(1 for h in heads if h in abstractions or RE_ABSTRACT.search(h))
    # Three bare singular words after a verb read as qualities too: 'it wanted speed, clarity and control'.
    singular = all(len(it.split()) == 1 and not it.lower().endswith("s") for it in items)
    if abstract >= 2 or singular:
        return (tk.starts[n - 1], m.end())
    return None


def _anaphoric(tk):
    """Spans of three items or short clauses that open with the same word.

    One example is 'easier to X, easier to Y and easier to Z'. With a pronoun
    subject it is three clauses ('it bends, it holds, it springs upright').
    """
    out = []
    for m in RE_ANAPHORA.finditer(tk.text):
        w = m.group("w").lower()
        if w in ANAPHORA_SKIP:
            continue
        if w in SUBJ_PRON or w in CONTRACTED_SUBJ:
            # Three clauses need a verb right after each repeat.
            k = tk.at_or_after(m.start())
            idx = [j for j in range(k, tk.before(m.end()) + 1) if j < len(tk) and tk.low[j] == w]
            if len(idx) < 3 or not all(j + 1 < len(tk) and (is_finite(tk.low[j + 1], w) or (
                    w in ("i", "you", "we", "they") and _plain_verb(tk.low[j + 1]))) for j in idx[:3]):
                continue
            end = tk.ends[min(idx[2] + 1, len(tk) - 1)]
            stop = RE_END_PUNCT.search(tk.text, end)
            out.append((m.start(), stop.start() if stop else len(tk.text.rstrip()), m.group("w")))
            continue
        out.append((m.start(), m.end(), m.group("w")))
    return out


def triads(ctx):
    """Every three-part shape L-TRIAD reads, found in one pass over the units.

    Returns (kind, start, end, word position) tuples in document order, with
    absolute offsets. The kinds are list for an 'X, Y and Z' triple anywhere
    in a sentence, verbs for one subject with three verbs, anaphora for three
    items or clauses that open with the same word, bare for a short sentence
    that is nothing but a three-part list and predicate for a predicate that
    is one list of bare adjectives or nouns.
    The corpus habit profile counts the same tuples, so draft and corpus are
    measured by one finder.
    """
    out = []
    pos = 0
    limit = ctx.dial("rhythm", "split_candidate_words", default=12)
    for u in ctx.units:
        mt = ctx.m(u)
        tk = ctx.tk(u)
        for m in RE_TRIAD.finditer(mt):
            out.append(("list", u.start + m.start(), u.start + m.end(), pos + tk.before(m.start())))
        if u.kind != "heading":
            for s, e, _ in _anaphoric(tk):
                out.append(("anaphora", u.start + s, u.start + e, pos + tk.before(s)))
        if u.kind in ("sentence", "list-item", "blockquote"):
            vt = _verb_triad(tk)
            if vt:
                out.append(("verbs", u.start + vt[0], u.start + vt[1], pos + tk.before(vt[0])))
            if u.kind != "blockquote" and _bare_list_sentence(tk, limit, u.words):
                out.append(("bare", u.start, u.end, pos))
            elif not vt:
                pl = _predicate_list(tk, ctx.lex.abstractions)
                if pl:
                    out.append(("predicate", u.start + pl[0], u.start + pl[1], pos + tk.before(pl[0])))
        pos += u.words
    return out


@detector(("L-TRIAD", "layout",
           "Three-part shapes. With a voice of at least 60 corpus sentences every 'X, Y and Z' triple "
           "warns once the draft has two or more and its rate per 1000 words exceeds 1.5 times the "
           "voice's own rate. Otherwise triples that come three or more to a 300-word stretch are "
           "candidates. Candidates on their own are a short sentence that is nothing but a three-part "
           "list ('Less code, fewer bugs, happier users.'), a predicate that is one bare list ('The tool "
           "is small, quick and boring.'), three items or clauses that open with the same word ('faster "
           "to build, faster to test and faster to ship', 'it bends, it holds, it springs back') and one "
           "subject with three verbs ('The worker reads the queue, retries failures and logs the rest.'). "
           "An aside between commas ('The answer, as it turns out, was a typo') is no list. The verb triads "
           "warn on the same corpus-rate terms as the triples."))
def d_triad(ctx):
    found = triads(ctx)
    cand = ctx.severity("L-TRIAD", "candidate")
    notes = {"anaphora": ("three parts that open with the same word", "keep the one that matters, or vary the shape"),
             "verbs": ("one subject with three verbs", "split it, or keep the two verbs that matter"),
             "bare": ("a sentence made of a bare three-part list", "say which of the three matters"),
             "predicate": ("a predicate that is one bare three-part list", "say which of the three matters")}
    words = max(ctx.doc.word_count(), 1)
    h = ctx.habits or {}
    # Verb triads are measured against the voice the same way as the triples below.
    nverbs = sum(1 for f in found if f[0] == "verbs")
    v_sev, v_note = cand, "no voice rate to compare"
    if ctx.habits_reliable() and h.get("words"):
        own = h.get("vtriads", 0) * 1000.0 / h["words"]
        if nverbs >= 2 and nverbs * 1000.0 / words > 1.5 * own:
            v_sev = ctx.severity("L-TRIAD", "warn")
            v_note = "%.1f per 1000 words against %.1f in the voice" % (nverbs * 1000.0 / words, own)
        else:
            v_note = "within 1.5 times the voice's %.1f per 1000 words" % own
    elif ctx.habits:
        v_note = "the voice corpus is too small to compare"
    for kind, s, e, _ in found:
        if kind in notes:
            msg, fix = notes[kind]
            if kind == "verbs":
                yield ctx.hit("L-TRIAD", v_sev, s, e, "%s (%s)" % (msg, v_note), fix)
            else:
                yield ctx.hit("L-TRIAD", cand, s, e, msg, fix, whole=kind == "bare")
    lists = [(w, s, e) for kind, s, e, w in found if kind == "list"]
    fix = "cut a list to the item that matters, or vary the shape"
    rate = len(lists) * 1000.0 / words
    if ctx.habits_reliable() and h.get("words"):
        vrate = h.get("triads", 0) * 1000.0 / h["words"]
        if len(lists) >= 2 and rate > 1.5 * vrate:
            for _, s, e in lists:
                yield ctx.hit("L-TRIAD", ctx.severity("L-TRIAD", "warn"), s, e,
                              "triples at %.1f per 1000 words against %.1f in the voice" % (rate, vrate), fix)
            return
        note = "within 1.5 times the voice's %.1f per 1000 words" % vrate
    elif ctx.habits:
        note = "the voice corpus is too small to compare"
    else:
        note = "no voice rate to compare"
    flagged = set()
    at = [f[0] for f in lists]
    for k, w in enumerate(at):
        # lists is in word order, so the triples within 300 words of this one are a contiguous run.
        last = bisect.bisect_left(at, w + 300, k)
        if last - k >= 3:
            flagged.update(range(k, last))
    for k in sorted(flagged):
        _, s, e = lists[k]
        yield ctx.hit("L-TRIAD", cand, s, e, "one of %d triples in a short stretch (%s)" % (len(lists), note), fix)


# Restatement ---------------------------------------------------------

_SUFFIXES = ("ations", "ation", "ments", "ment", "nesses", "ness", "ities", "ity", "ings", "ing", "iers",
             "ier", "ies", "ied", "ers", "er", "ed", "es", "ly", "s", "e")
LIGHT_VERBS = {"get", "gets", "got", "make", "makes", "made", "do", "does", "did", "go", "goes", "went",
               "gone", "become", "becomes", "became", "keep", "keeps", "kept", "put", "puts", "take", "takes",
               "took", "come", "comes", "came", "seem", "seems", "seemed", "stay", "stays", "stayed",
               "remain", "remains", "remained", "end", "ends", "ended", "turn", "turns", "turned"}


def stem(word):
    """A deliberately small stemmer that strips one common suffix and maps -ies to -y."""
    w = word.lower().replace("'", "")
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith("ied"):
        return w[:-3] + "y"
    for suf in _SUFFIXES:
        if len(w) - len(suf) >= 3 and w.endswith(suf):
            return w[:-len(suf)]
    return w


def _stems(text):
    return [stem(t) for t in content_words(text) if t not in LIGHT_VERBS and len(t) > 2]


def _stem_match(a, bs):
    for b in bs:
        if a == b or (min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a))):
            return True
    return False


# Subjects and objects too general to add a fact: 'We lost time.', 'People leave early.'
GENERIC_NOUNS = {"we", "i", "you", "they", "it", "this", "that", "people", "users", "user", "everyone",
                 "everybody", "someone", "somebody", "nobody", "anyone", "things", "thing", "everything",
                 "nothing", "something", "anything", "time", "stuff", "work", "folks", "customers", "teams",
                 "us", "them", "me", "one", "ones", "way", "lot", "lots", "all", "most", "some", "others"}


def _restates_generically(tk, prev_tk, prev_text):
    """True for a short sentence with a generic subject or object that brings nothing new.

    The sentence is subject, verb and a complement. Its subject or its object
    is a pronoun or a generic noun. It carries no number, no name, no code
    span and at most one content word that the sentence before does not have.
    That one word has to sit beside a word the two sentences share.
    """
    low = tk.low
    k = 1 if low and low[0] in ("and", "but", "so", "then") else 0
    if len(low) - k < 3:
        return False
    if any(t[:1].isupper() for t in (x.group(0) for x in tk.m[k + 1:])) or RE_DIGIT.search(tk.text):
        return False
    if any(p in tk.text for p in PLACEHOLDERS):
        return False
    subj = low[k]
    if subj in ("the", "a", "an", "our", "their", "your", "my") and k + 1 < len(low):
        k += 1
        subj = low[k]
    verb = low[k + 1] if k + 1 < len(low) else ""
    rest = [w for w in low[k + 2:] if w not in STOP]
    if not rest:
        return False
    generic = subj in GENERIC_NOUNS or any(w in GENERIC_NOUNS for w in rest)
    if not generic or verb in STOP and verb not in ("is", "are", "was", "were"):
        return False
    theirs = _stems(prev_text)
    new = [w for w in rest if w not in GENERIC_NOUNS and not is_finite(w, "they") and not _stem_match(stem(w), theirs)]
    shared = [w for w in rest + [subj] if _stem_match(stem(w), theirs)]
    return not new or (len(new) == 1 and bool(shared))


@detector(("R-RESTATE", "rhythm",
           "A short sentence (at most rhythm.split_candidate_words words) after a longer one that "
           "says again what that sentence said. One form closes a paragraph, shares at least a third "
           "of its content-word stems with the sentence before and brings no number or name ('The "
           "cache now keeps every page for an hour. Pages stay cached.'). The other has a pronoun or a "
           "generic noun as its subject or object (we, people, users, it, things, time) and adds no "
           "number, name, code span or new noun beyond one beside a shared word ('The import stalls "
           "whenever the disk fills up overnight. Things grind to a halt.'). Candidate."))
def d_restate(ctx):
    sev = ctx.severity("R-RESTATE", "candidate")
    limit = ctx.dial("rhythm", "split_candidate_words", default=12)
    last_in_para = {}
    for b in ctx.doc.blocks:
        if b.kind == "paragraph" and b.units:
            last_in_para[b.units[-1].n] = True
    prev = None
    for u, brk in ctx.doc.flow():
        if prev is not None and not brk and u.kind == "sentence" and u.words <= limit \
                and prev.words >= max(8, 2 * u.words) and not ctx.m(u).rstrip().endswith("?"):
            mt = ctx.m(u)
            mine = _stems(mt)
            theirs = _stems(ctx.m(prev))
            shared = [x for x in mine if _stem_match(x, theirs)]
            names = [t for t, _, _ in tokens(mt)[1:] if t[:1].isupper() and t.lower() not in
                     {x.lower() for x, _, _ in tokens(ctx.m(prev))}]
            if u.n in last_in_para and mine and shared and len(shared) * 3 >= len(mine) \
                    and not RE_DIGIT.search(mt) and not names:
                yield ctx.hit("R-RESTATE", sev, u.start, u.end,
                              "short sentence that restates the one before it (%s)" % ", ".join(sorted(set(shared))),
                              "cut it, or make it add the fact the reader does not have yet", whole=True)
            elif _restates_generically(ctx.tk(u), ctx.tk(prev), ctx.m(prev)):
                yield ctx.hit("R-RESTATE", sev, u.start, u.end,
                              "short sentence with a generic subject that adds nothing to the one before",
                              "cut it, or make it add the fact the reader does not have yet", whole=True)
        prev = u


# Framing devices -----------------------------------------------------

RE_CLEFT_STOCK = re.compile(
    r"(?:^|[,;:]\s+(?:and\s+|but\s+|because\s+|since\s+|so\s+)?|\b(?:and|but|because|since)\s+)"
    r"((?:what\s+(?:really\s+|actually\s+|truly\s+|ultimately\s+|finally\s+)?(?:matters|mattered|counts|counted|"
    r"helps|helped|works|worked|stands\s+out|stood\s+out|surprised\s+(?:me|us)|struck\s+(?:me|us)|changed|"
    r"changes|makes\s+(?:it|this|that|the\s+difference)|made\s+(?:it|this|that|the\s+difference)|sets\s+\w+\s+apart|"
    r"set\s+\w+\s+apart|separates|separated|drives|drove|decides|decided|kills|killed|hurts|hurt|breaks|broke|"
    r"saves|saved)(?:\s+(?:most|here|now|in\s+the\s+end|more|less|again))?\s+(?:is|was|are|were)|"
    r"the\s+(?:real\s+|whole\s+|simple\s+|honest\s+|short\s+)?(?:point|thing|truth|reality|key|trick|catch|upshot|"
    r"bottom\s+line|short\s+version|irony|funny\s+thing|good\s+news|bad\s+news)\s+(?:here\s+)?(?:is|was)(?:\s+that)?))\b",
    re.I)
RE_CLEFT_GENERAL = re.compile(
    r"^[\s\"'(*_]*(what\s+(?:[\w']+\s+){1,4}?(?:needed|need|needs|wanted|want|wants|got|gets|lacked|lacks|"
    r"missed|misses|did|does|do|learned|learnt|found|saw|see|built|fixed|forgot|forget|feared|fear|"
    r"liked|like|loved|love|hated|hate|cared\s+about|care\s+about|remember|remembered|noticed|notice|"
    r"bought|got\s+wrong|got\s+right)\s+(?:\w+\s+){0,2}?(?:is|was|were|are))\b", re.I)
RE_CLEFT_REVERSE = re.compile(r"\b((?:is|are|was|were)\s+what\s+(?:really\s+|actually\s+)?(?:matters|mattered|"
                              r"counts|counted|makes|made|keeps|kept|lets|let|gives|gave|turns|turned|separates|"
                              r"sets|drives|wins|won))\b", re.I)


@detector(("L-CLEFT", "layout",
           "A pseudo-cleft frame that delays the claim: 'What matters is', 'What counts is', 'What "
           "surprised me was', 'The point is', 'The thing is', 'The truth is' or 'The key is'. So does the "
           "reverse 'X is what matters' and the general shape 'What the team needed was'. Candidate, "
           "since 'The point is that the lock is held' can be plain speech."))
def d_cleft(ctx):
    for u in ctx.units:
        if u.kind == "heading":
            continue
        mt = ctx.m(u)
        found = [(m.start(1), m.end(1), 1) for m in RE_CLEFT_STOCK.finditer(mt)]
        found += [(m.start(1), m.end(1), 1) for m in RE_CLEFT_REVERSE.finditer(mt)]
        found += [(m.start(1), m.end(1), 0) for m in RE_CLEFT_GENERAL.finditer(mt)]
        reach = -1
        # A stock frame wins over the general one at the same place; both are candidates.
        for s, e, _ in sorted(found, key=lambda x: (x[0], -x[2])):
            if s < reach:
                continue
            reach = e
            yield ctx.hit("L-CLEFT", ctx.severity("L-CLEFT", "candidate"), u.start + s, u.start + e,
                          "cleft frame '%s' delays the claim" % " ".join(mt[s:e].split()),
                          "start with the thing itself: 'Speed matters' rather than 'What matters is speed'")


# The text talking about itself: 'This section explains', 'What follows is a walkthrough'.
_TEXT_SUBJECT = (r"(?:(?:this|the\s+following|the\s+next|the\s+rest\s+of\s+this|the\s+present)\s+(?:section|article|guide|"
                 r"post|blog\s+post|page|chapter|document|doc|note|essay|piece|tutorial|write-?up|paragraph|"
                 r"readme|report|thread|newsletter|issue|part|series|deck|memo|primer|walkthrough|overview|"
                 r"explainer|entry|lesson|module)s?|what\s+follows|the\s+following|below|above)")
_TELL_VERB = (r"explains?|covers?|describes?|shows?|walks?\s+(?:you\s+|us\s+|the\s+reader\s+)?through|summari[sz]es?|"
              r"outlines?|introduces?|discuss(?:es)?|explores?|looks?\s+at|goes\s+(?:over|through)|presents?|"
              r"details?|lays?\s+out|breaks?\s+down|reviews?|examines?|unpacks?|recaps?|sketches|sketch|"
              r"illustrates?|demonstrates?|tells?\s+(?:you|the\s+story)|lists?|documents?|answers?")
_TELL_NOUN = (r"summary|walkthrough|walk-through|overview|introduction|guide|tour|recap|primer|rundown|"
              r"breakdown|explanation|description|outline|look|list|roundup|digest|synopsis|review|tutorial")
RE_META = re.compile(
    r"(?:^[\s\"'(*_]*|[,;:]\s+|\b(?:and|but|so)\s+)("
    r"(?:let\s+us|let's|let\s+me)\s+(?:now\s+|first\s+|briefly\s+|quickly\s+|then\s+)?(?:turn|look|start|begin|"
    r"move\s+on|consider|examine|explore|walk|step\s+back|zoom\s+(?:in|out)|recap|review|revisit|return|focus|"
    r"talk|break|dig|unpack|see\s+(?:how|what|why|where)|get\s+(?:into|to|started)|explain|illustrate|pause|"
    r"be\s+clear|summari[sz]e|address|tackle|go\s+(?:over|through|back)|take\s+(?:a|stock)|spend\s+a\s+moment|"
    r"back\s+up|close|finish|end|wrap\s+up)\b"
    r"|as\s+(?:we|you)(?:'ll|'ve|\s+(?:will|shall|have|saw|discussed|noted|mentioned))(?:\s+(?:see|seen|shortly|"
    r"later|below|above|earlier|before|discover|find))?\b"
    r"|as\s+(?:mentioned|noted|discussed|described|shown|outlined|explained|stated|promised)\s+(?:above|below|"
    r"earlier|before|previously|in\s+the\s+(?:last|previous|next)\s+section)\b"
    r"|before\s+we\s+(?:get\s+into|dive|go\s+(?:any\s+)?further|start|begin|move\s+on|look|turn|jump|wrap\s+up|"
    r"close|go\s+on|get\s+to|continue|proceed)\b"
    r"|now\s+that\s+(?:we(?:'ve|\s+have)?|you(?:'ve|\s+have)?)\s+(?:covered|seen|established|looked\s+at|"
    r"discussed|laid\s+out|defined|gone\s+over|set\s+up|got\s+that|understood)\b"
    r"|now\s+that\s+(?=\S)[^,.;]{1,40}?\s+(?:is|are|has\s+been|have\s+been)\s+(?:covered|out\s+of\s+the\s+way|"
    r"established|settled|in\s+place|explained|clear)\b"
    r"|(?:this|which|that)\s+(?:brings|leads|takes)\s+us\s+to\b"
    r"|(?:turning|to\s+turn)\s+(?:now\s+)?to\b"
    r"|(?:a|one)\s+(?:quick|brief|short|final|last)\s+(?:word|note|aside|remark)\s+(?:about|on|before)\b"
    r"|it(?:'s|\s+is)\s+worth\s+(?:noting|stressing|mentioning|pointing\s+out|remembering|highlighting|"
    r"emphasi[sz]ing|repeating|recalling|saying|underlining|keeping\s+in\s+mind|spelling\s+out|"
    r"pausing|dwelling|a\s+(?:moment|word))\b"
    r"|in\s+this\s+(?:section|chapter|part|paragraph)\b|(?:below|later|next)\s+(?:we|I)(?:'ll|\s+will)?\s+"
    r"(?:look|explore|cover|walk|discuss|examine|see|show|explain|turn)\b"
    r"|(?:in\s+)?the\s+(?:following|next|previous|last)\s+(?:section|paragraph|chapter|part)s?\b"
    r"|(?:we|I)(?:'ll|\s+will)\s+(?:now\s+)?(?:look\s+at|explore|cover|walk\s+(?:you\s+)?through|discuss|"
    r"examine|dive|unpack|break\s+down|go\s+through|get\s+to|turn\s+to|start\s+with|begin\s+with|come\s+back\s+to|"
    r"return\s+to)\b"
    r"|more\s+on\s+(?:that|this|which)\s+(?:later|below|in\s+a\s+moment|shortly|in\s+a\s+bit)\b"
    r"|with\s+that\s+(?:in\s+mind|out\s+of\s+the\s+way|covered|settled|said)\b"
    r"|first,\s+(?:a|some)\s+(?:word|note|background|context)\b"
    r"|" + _TEXT_SUBJECT + r"\s+(?:(?:will|shall|is\s+going\s+to|aims\s+to|tries\s+to|sets\s+out\s+to|is\s+meant\s+to|"
    r"should|can|briefly|quickly|then|now)\s+)*(?:" + _TELL_VERB + r")\b"
    r"|" + _TEXT_SUBJECT + r"\s+(?:is|are|was|will\s+be|gives(?:\s+you)?|offers|provides|contains|has)\s+(?:a|an|the|my|"
    r"our|some)\s+(?:[\w-]+\s+){0,2}?(?:" + _TELL_NOUN + r")\b"
    r"|(?:below|above|here|next|what\s+follows|the\s+following)(?:\s*,)?\s+(?:is|are|you(?:'ll|\s+will)\s+find|"
    r"we\s+have)\s+(?:(?:a|an|the|my|our|some|two|three|four|five|several)\s*)?(?:[\w-]+\s+){0,2}?(?:" + _TELL_NOUN
    + r")\b"
    r")", re.I)


@detector(("L-META", "lexicon",
           "A sentence that talks about the text instead of the subject. It announces, defers or "
           "points ('Let us now turn to', 'let me explain', 'As we will see', 'as mentioned above', "
           "'Before we get into', 'Now that we have covered', 'This brings us to', 'Turning to', 'a "
           "quick word about', 'It is worth noting/stressing/mentioning', 'In this section', 'Below we "
           "look at', 'With that in mind'), or it makes the text its subject with a verb of telling "
           "('This article covers', 'The following is an overview', 'Above is a recap'). Candidate, "
           "since a reference page may point on purpose."))
def d_meta(ctx):
    sev = ctx.severity("L-META", "candidate")
    for u in ctx.units:
        if u.kind == "heading":
            continue
        for m in RE_META.finditer(ctx.m(u)):
            yield ctx.hit("L-META", sev, u.start + m.start(1), u.start + m.end(1),
                          "talks about the text: '%s'" % " ".join(m.group(1).split()),
                          "cut the announcement and say the thing")


# Past forms that are also present forms: 'tests let a team move'.
PAST_AMBIG = {"let", "put", "set", "cut", "hit", "read", "cost", "quit", "split", "spread", "hurt", "bet", "shut"}
RE_LESSON = re.compile(
    r"\b(what\s+(?:stayed|stuck|stays|sticks)\s+with\s+(?:me|us)"
    r"|what\s+(?:I|we)\s+(?:took|take)\s+(?:away\s+)?(?:from|was|is)"
    r"|what\s+(?:I|we)\s+(?:learned|learnt|learn|realized|realised|understood)(?:\s+(?:from|that\s+day|then))?"
    r"\s+(?:was|is)"
    r"|the\s+(?:real\s+|big\s+|main\s+|key\s+|biggest\s+|first\s+|hard\s+|simple\s+|lasting\s+)?lesson\s+"
    r"(?:here\s+|there\s+|for\s+(?:me|us|you|anyone)\s+)?(?:is|was|being)\b"
    r"|the\s+(?:real\s+|big\s+|main\s+|key\s+|biggest\s+|hard\s+|lasting\s+)?lessons?\s+(?:here\s+)?(?:I|we)\s+"
    r"(?:learned|learnt|took|drew|keep|carry)\b"
    r"|the\s+moral(?:\s+of\s+the\s+story)?\s+(?:is|was|here)"
    r"|(?:that\s+|it\s+|this\s+)?taught\s+(?:us|me|them|him|her|the\s+team|everyone)\b"
    r"|teach(?:es)?\s+(?:you|us|me|anyone|everyone)\s+(?:that|to|how)\b"
    r"|(?P<gen>in\s+the\s+end|at\s+the\s+end\s+of\s+the\s+day|(?:as\s+)?it\s+turns\s+out)"
    r"|if\s+there(?:'s|\s+is|\s+was)\s+(?:one|a\s+single)\s+(?:thing|lesson|takeaway)"
    r"|if\s+(?:I|we)\s+(?:learned|learnt|took)\s+(?:one|anything)"
    r"|(?:that's|that\s+is|this\s+is)\s+the\s+(?:real\s+)?(?:lesson|takeaway|moral)"
    r"|what\s+(?:it|(?:this|that|the|our|their|your|my)(?:\s+[\w'-]+)?)\s+(?:teaches|taught|shows|showed|tells|told|"
    r"reminds|reminded)\s+"
    r"(?:us|me|you|everyone|anyone)"
    r"|(?:^|(?<=[,;:]\s))[\s\"'(*_]*(?:looking\s+back(?:\s+(?:on\s+(?:it|this|that)|now))?|in\s+(?:hindsight|retrospect)|"
    r"with\s+(?:hindsight|the\s+benefit\s+of\s+hindsight)|in\s+the\s+cold\s+light\s+of\s+day)(?=\s*[,:;.!-]|\s+(?:it|the|we|i|this|that)\b)"
    r"|(?:the\s+)?moral\s+of\s+(?:the|this)\s+(?:story|tale)"
    r"|the\s+(?:real|actual|true|bigger|biggest|deeper|underlying)\s+(?:mistake|lesson|problem|error|failure|"
    r"takeaway|issue|win)\s+(?:here\s+|there\s+)?(?:was|is)"
    r")\b", re.I)


@detector(("L-LESSON", "lexicon",
           "A sentence that draws the lesson for the reader: 'what stayed with me', 'what I took from', "
           "'the lesson is', 'the moral', 'moral of the story' in any punctuation, 'taught us', 'teaches "
           "you that', 'what this teaches us', 'looking back', 'in hindsight', 'the real mistake was' and "
           "'if there is one thing'. The "
           "phrases 'in the end', 'at the end of the day' and 'it turns out' count only before a general "
           "claim in the present tense, so a past-tense narrative after them is left alone. Candidate."))
def d_lesson(ctx):
    sev = ctx.severity("L-LESSON", "candidate")
    for u in ctx.units:
        if u.kind == "heading":
            continue
        mt = ctx.m(u)
        for m in RE_LESSON.finditer(mt):
            if m.group("gen"):
                # 'In the end we shipped it' narrates; 'In the end, good tests are what count' draws a lesson.
                tk = ctx.tk(u)
                rest = tk.low[tk.at_or_after(m.end()):tk.at_or_after(m.end()) + 40]
                if any((w in IRREG_PAST and w not in PAST_AMBIG) or w in COMMON_PAST or w in ("was", "were", "had", "did")
                       or (len(w) > 3 and w.endswith("ed")) for w in rest):
                    continue
                if not any(w in ("is", "are", "'s", "matters", "counts", "wins", "pays") or w.endswith("'s")
                           or (len(w) > 3 and w.endswith("s") and not w.endswith("ss")) for w in rest):
                    continue
            yield ctx.hit("L-LESSON", sev, u.start + m.start(1), u.start + m.end(1),
                          "draws the lesson: '%s'" % " ".join(m.group(1).split()),
                          "let the facts carry it, or state the specific finding")


ANALOGY_HEADS = (r"swiss[- ]army\s+knife|duct\s+tape|glue|backbone|nervous\s+system|spine|beating\s+heart|"
                 r"heartbeat|workhorse|unsung\s+hero|grandfather|godfather|rosetta\s+stone|holy\s+grail|"
                 r"canary\s+in\s+the\s+coal\s+mine|uber|netflix|ferrari|rolls[- ]royce|lingua\s+franca|"
                 r"plumbing|immune\s+system|air\s+traffic\s+control|traffic\s+cop|bouncer|gatekeeper|"
                 r"librarian|janitor|concierge|referee|conductor|black\s+box|safety\s+net|seat\s+belt|"
                 r"guard\s+rails?|guardrails?|north\s+star|secret\s+weapon|engine\s+room|front\s+door|"
                 r"junk\s+drawer|kitchen\s+sink|crown\s+jewels?")
RE_ANALOGY = re.compile(
    r"(?:^[\s\"'(*_]*|[,;:]\s+|\b(?:and|but|so)\s+)("
    r"think\s+of\s+(?!(?:it|this|that|them)\s)(?:[\w'-]+\s+){1,6}?(?:as|like)\b"
    r"|imagine\s+(?:a|an|the|you|you're|if|that|being|your|for\s+a\s+moment|two|three|every)\b"
    r"|picture\s+(?:a|an|the|this|it|your|two|three|every)\b"
    r"|consider\s+(?:a|an)\s+(?:[\w'-]+\s+){0,3}?[\w'-]+\s+(?:that|which|who|where|whose)\b"
    r"|(?:it|this|that|which)(?:'s|\s+is|\s+was|\s+feels|\s+works)\s+(?:a\s+(?:bit|lot)\s+|kind\s+of\s+|sort\s+of\s+|"
    r"much\s+|exactly\s+|just\s+|rather\s+)?like\s+(?!(?:this|that|so|i|we|you|they|he|she|it)\b)[\w'-]+"
    r")"
    r"|\b((?:is|are|was|were|works|work|acts|act|behaves|behave|feels|feel|reads|read|functions|operates|"
    r"runs|sits|plays|looks)\s+(?:a\s+(?:bit|lot)\s+)?like\s+(?:a|an)\s+[\w'-]+)"
    r"|\b((?:is|are|was|were|became|becomes)\s+(?:the|a|an)\s+(?:" + ANALOGY_HEADS + r")\s+of)\b", re.I)


@detector(("L-ANALOGY", "lexicon",
           "An analogy marker: 'think of X as', 'imagine a', 'picture a', 'consider a X that', 'X is like "
           "a', 'it's like', 'works like a', 'X is the Swiss army knife (duct tape, backbone, glue, north "
           "star and kin) of Y', 'X is the <Name> of Y' and 'X is the <noun> of the <noun>' when the noun "
           "is not one that measures or locates a part of the whole. "
           "Candidate, since an analogy can teach, though generated prose reaches for one by reflex."))
def d_analogy(ctx):
    sev = ctx.severity("L-ANALOGY", "candidate")
    for u in ctx.units:
        if u.kind == "heading":
            continue
        mt = ctx.m(u)
        spans = []
        for m in RE_ANALOGY.finditer(mt):
            g = next(i for i in (1, 2, 3) if m.group(i))
            spans.append((m.start(g), m.end(g)))
        spans.extend(_x_of_y(ctx, u))
        reach = -1
        for a, b in sorted(spans):
            if a < reach:
                continue
            reach = b
            yield ctx.hit("L-ANALOGY", sev, u.start + a, u.start + b, "analogy marker '%s'" % " ".join(mt[a:b].split()),
                          "describe the mechanism directly unless the comparison really teaches")


# 'X is the Netflix of Y' (a capitalized name) and 'X is the seatbelt of the Y' (a noun from another world).
RE_NAME_OF = re.compile(r"\b((?:is|are|was|were|becomes|became|as)\s+the\s+"
                        r"([A-Z](?=[\w'-]*[a-z])[\w'-]*(?:\s+[A-Z][\w'-]*)?)"
                        r"\s+of\s+(?:the\s+|a\s+|an\s+|our\s+|your\s+)?[a-z][\w'-]+)")
RE_NOUN_OF_THE = re.compile(r"\b((?:is|are|was|were|becomes|became|as)\s+the\s+([a-z][\w'-]+)\s+of\s+the\s+([a-z][\w'-]+))",
                            re.I)
# Nouns that relate a thing to its whole or measure it ('the size of the file', 'the owner of the repo').
RELATIONAL_NOUNS = set("""
size length width height depth weight number count amount total sum average rest remainder part parts piece half
third quarter most bulk majority minority end start beginning middle center centre top bottom side edge front back
head tail root base core heart cause result effect outcome source origin purpose goal aim job role point name title
owner author maintainer creator member members version copy state status value cost price speed rate level
output input content contents body shape form type kind sort style format structure layout order sequence list
set group branch fork history future past present first last best worst latest oldest newest next previous same
opposite reverse inverse sign proof evidence reason basis subject topic focus scope extent limit limits range
bounds boundary area region scale size share percentage fraction portion lifetime duration age date time moment
day week month year hour minute second period phase stage step price quality quantity measure meaning definition
use purpose responsibility job task owner leader manager lead author head chair director president
capital home seat birthplace site location city country language currency symbol population city
inventor founder winner loser champion parent child sibling copy clone port subset superset union
""".split())


def _x_of_y(ctx, u):
    """Spans of 'X is the <Name> of Y' and 'X is the <noun> of the <noun>' metaphors."""
    mt = ctx.m(u)
    out = []
    for m in RE_NAME_OF.finditer(mt):
        name = m.group(2)
        if name.split()[0].lower() in RELATIONAL_NOUNS or name.isupper():
            continue
        out.append((m.start(1), m.end(1)))
    for m in RE_NOUN_OF_THE.finditer(mt):
        noun = m.group(2).lower()
        if noun in RELATIONAL_NOUNS or noun in STOP or m.group(2)[:1].isupper() or noun.endswith(("ing", "ion", "ment")):
            continue
        # The subject has to be a noun phrase; 'it is the end of the line' and kin are idiom, not analogy.
        n = ctx.tk(u).before(m.start())
        subj = ctx.tk(u).low[n - 1] if n else ""
        if not subj or subj in SUBJ_PRON or subj in ("this", "that", "there", "which", "what"):
            continue
        out.append((m.start(1), m.end(1)))
    return out


# A predicate of surprise or disbelief with no object that names the fact: 'What came next stunned us.'
RE_SURPRISE = re.compile(
    r"\b((?:what\s+(?:happened|came)\s+next)"
    r"|(?:(?:might|may|will|would|could|is\s+going\s+to|should|can)\s+(?:not\s+)?|(?:honestly\s+|really\s+|genuinely\s+)?)"
    r"(?:surprise[ds]?|shock(?:ed|s)?|stun(?:ned|s)?|amaze[ds]?|astonish(?:ed|es)?|startle[ds]?|"
    r"floored|blew\s+(?:my|our|their|your)\s+minds?|blow\s+your\s+mind)\s+(?:us|me|you|everyone|everybody|"
    r"them|nobody|no\s+one|the\s+team|all\s+of\s+us|most\s+people|people)(?:\s+(?:all|both|a\s+little|a\s+lot|"
    r"completely|at\s+first|again|too))?(?=[\s\"')*_]*(?:[.!][\s\"')*_]*)?$)"
    r"|(?:did\s+not|didn't|never|wouldn't|would\s+not|won't|will\s+not|couldn't|could\s+not|can't|cannot|"
    r"wasn't\s+ready\s+to|nobody|no\s+one)\s+(?:have\s+)?(?:expect(?:ed)?|believe(?:d)?|guess(?:ed)?|imagine(?:d)?|"
    r"predict(?:ed)?|see|saw|foresee|foresaw|anticipate(?:d)?)\s+(?:what|how|who|where|it\s+coming|this\s+coming|"
    r"that\s+coming|the\s+(?:twist|ending|outcome|result|answer))"
    r"|you(?:'ll|\s+will|\s+won't|\s+will\s+not|'d|\s+would)\s+never\s+(?:guess|believe)"
    r"|you\s+(?:won't|will\s+not|wouldn't|would\s+not)\s+(?:believe|guess)"
    r"|guess\s+what"
    r"|(?:is|was|were|are)(?:n't|\s+not)\s+what\s+(?:you|we|i|anyone|everyone|most\s+people)\s+(?:expect|expected|"
    r"think|thought|imagine|imagined)(?=[\s\"')*_]*(?:[.!][\s\"')*_]*)?$))", re.I)
RE_TEASER = re.compile(r"^[\s\"'(*_]*(?:and|but|so)\s+(?:that|this|here|there|it|that's|this's|here's|there's|"
                       r"it's|then)\b", re.I)
RE_Q_OPEN = re.compile(r"^[\s\"'(*_]*(?:is|are|was|were|am|do|does|did|can|could|will|would|should|shall|may|"
                       r"might|must|have|has|had|isn't|aren't|wasn't|weren't|don't|doesn't|didn't|can't|"
                       r"won't|wouldn't|shouldn't|haven't|hasn't|what|why|how|who|whom|whose|where|when|which)"
                       r"\b", re.I)
RE_BARE_WH = re.compile(r"^[\s\"'(*_]*(?:why|how|what|really|seriously|so|and|the\s+\w+|any\s+\w+)"
                        r"(?:\s+(?:so|not|then|now|exactly|else))?[\s\"')*_]*\?[\s\"')*_]*$", re.I)


@detector(("L-TEASER", "layout",
           "A teaser line is a short sentence that opens with And, But or So and a pointer ('And that is "
           "where it gets messy.', 'But here is the catch.'), or a short question with no verb of its "
           "own ('Sound familiar?', 'Too good to be true?', 'Why?'). So is a predicate of surprise or "
           "disbelief with no object that names the fact ('What came next stunned us.', 'This may "
           "shock you.', 'Nobody saw it coming', 'We never expected what the profiler showed', 'You "
           "won't believe'). Candidate."))
def d_teaser(ctx):
    sev = ctx.severity("L-TEASER", "candidate")
    sw = ctx.dial("rhythm", "short_words", default=8)
    for u in ctx.units:
        if u.kind not in ("sentence", "list-item", "blockquote") or u.words > sw + 2:
            continue
        mt = ctx.m(u)
        text = mt.strip().rstrip("*_)\"' ")
        why = None
        if RE_TEASER.match(mt) and not text.endswith("?"):
            why = "teaser line that points ahead instead of saying the thing"
        elif text.endswith("?") and u.words <= 5 and (RE_BARE_WH.match(mt) or not RE_Q_OPEN.match(mt)):
            why = "verbless question that teases the next line"
        if why:
            yield ctx.hit("L-TEASER", sev, u.start, u.end, why, "say the point plainly", whole=True)
    for u in ctx.units:
        if u.kind == "heading":
            continue
        for m in RE_SURPRISE.finditer(ctx.m(u)):
            yield ctx.hit("L-TEASER", sev, u.start + m.start(1), u.start + m.end(1),
                          "promises a surprise without naming it: '%s'" % " ".join(m.group(1).split()),
                          "say what happened; the fact can surprise on its own")


# Personification of a thing as owner of a human trait -----------------

RE_TRAIT = re.compile(
    r"\b((?:has|had|have|having|with|gets|got|develops|developed|holds|held|bears|bore|nurses|nursed|carries|"
    r"carried)\s+(?:a\s+|an\s+)?(?:(?:short|quick|bad|foul|"
    r"nasty|fiery|hot|vicious|terrible|famous)\s+temper|temper(?:s)?|(?:long|short|good|bad|selective|elephant's|"
    r"perfect|terrible)\s+memory|mind\s+of\s+(?:its|their)\s+own|(?:big|fragile|bruised)\s+ego|conscience|"
    r"sense\s+of\s+humou?r|heart\s+of\s+gold|(?:an\s+)?attitude(?:\s+problem)?|(?:short|long|little)\s+attention\s+"
    r"span|(?:no|little|infinite|endless)\s+patience|moods?|opinions\s+about|a\s+soul|feelings|"
    r"(?:an?\s+)?(?:old\s+|long-held\s+|real\s+|serious\s+)?grudge|(?:strong\s+)?opinions?\s+(?:on|about)|"
    r"(?:a\s+)?(?:fragile|sunny|prickly|difficult|charming|stubborn|nervous)\s+(?:temperament|disposition|personality)|"
    r"(?:a\s+)?(?:temperament|disposition|personality|crush\s+on|soft\s+spot\s+for|chip\s+on\s+(?:its|their)\s+shoulder))"
    r"|(?:its|their)\s+(?:short\s+|quick\s+|famous\s+|legendary\s+)?(?:temper|moods?|feelings|ego|conscience|"
    r"patience|attention\s+span|stubbornness|pride|personality|sense\s+of\s+humou?r))\b", re.I)


# Adjectives of emotion or temperament. The base list is extended by suffix below with its
# comparatives, superlatives and an un- form. Any '<word>-tempered', '-minded', '-hearted',
# '-natured' or '-spirited' compound joins by shape.
_TEMPER_BASE = """
smug moody happy sad angry grumpy picky fussy stubborn shy proud jealous cranky touchy grouchy sulky
petulant spiteful vain arrogant cocky timid nervous anxious cheerful gloomy bitter resentful envious
impatient patient polite rude cruel kind brave cowardly lonely bored curious greedy lazy eager
needy clingy jumpy skittish testy irritable irritated annoyed upset confused worried scared afraid
frightened offended grumbling grudging snobbish sheepish bashful humble modest pushy bossy nosy sneaky
cunning devious stoic sullen surly crabby whiny sassy cheeky haughty prickly paranoid neurotic
hysterical melodramatic dramatic temperamental finicky persnickety obstinate vindictive forgiving
gullible naive trusting suspicious wary fond tired weary sick allergic ashamed embarrassed guilty
excited thrilled delighted unimpressed disappointed miserable cheery chirpy grateful
""".split()
_TEMPER_ONLY_WITH_COMPLEMENT = {"greedy", "lazy", "eager", "patient", "kind", "forgiving", "naive", "trusting",
                                "suspicious", "sick", "tired", "dramatic", "modest", "humble", "curious"}


def _degrees(a):
    out = {a}
    if a.endswith("y"):
        out.update({a[:-1] + "ier", a[:-1] + "iest"})
    elif a.endswith("e"):
        out.update({a + "r", a + "st"})
    elif RE_CVC_END.search(a) and len(a) <= 4:
        out.update({a + a[-1] + "er", a + a[-1] + "est"})
    elif len(a) <= 6:
        out.update({a + "er", a + "est"})
    if a[:2] != "un":
        out.add("un" + a)
    return out


TEMPER_WORDS = set().union(*(_degrees(a) for a in _TEMPER_BASE))
RE_TEMPER = re.compile(
    r"\b((?:is|are|was|were|be|been|being|gets|get|got|getting|stays|stayed|seems|seemed|becomes|became|"
    r"grows|grew|turns|turned|feels|felt|looks|looked|sounds|sounded|acts|acted|goes|went|'s|'re)\s+"
    r"(?:(?:a\s+(?:bit|little|tad|lot)|very|so|too|rather|quite|pretty|really|always|never|sometimes|often|oddly|"
    r"strangely|weirdly|famously|notoriously|surprisingly|incredibly|extremely|super|kind\s+of|sort\s+of|more|"
    r"less|even|still|not|also|just|getting|downright|almost|deeply|mildly|slightly|easily|visibly|clearly)\s+){0,3}"
    r"([a-z]+(?:-(?:tempered|minded|hearted|natured|spirited|willed))?)"
    r"(?:\s+(about|with|of|to|at|when|if|towards?|around))?)\b", re.I)


def temper_hits(ctx, u):
    """Spans where a thing is given a mood or temperament: 'the scheduler gets grumpy under load'."""
    mt = ctx.m(u)
    out = []
    for m in RE_TEMPER.finditer(mt):
        tk = ctx.tk(u)
        adj = m.group(2).lower()
        compound = bool(RE_TEMPER_COMPOUND.search(adj))
        if not compound and adj not in TEMPER_WORDS:
            continue
        if adj in _TEMPER_ONLY_WITH_COMPLEMENT and not m.group(3):
            # In 'the regex is greedy' the word is technical. A complement ('greedy about locks') makes it a mood.
            continue
        subj, at = _subject_before(tk, m.start(1))
        if subj is None or subj.lower() in DETS or subj.lower() in PREPS or subj.lower() in RELS:
            continue
        if subj.lower() in STOP and subj.lower() not in ("it", "this", "that"):
            continue
        if is_person(subj, ctx.persons, _before_window(mt, at)):
            continue
        out.append((m.start(1), m.end(2), subj))
    return out


def trait_hits(ctx, u):
    """Spans where a thing owns a human trait: 'the router has a short temper', 'its moods'."""
    mt = ctx.m(u)
    out = []
    for m in RE_TRAIT.finditer(mt):
        tk = ctx.tk(u)
        first_it = next((tk.starts[k] for k, w in enumerate(tk.low) if w in ("it", "they")), None)
        phrase = m.group(1).lower()
        if phrase.startswith(("its ", "their ")):
            if phrase.startswith("their ") and not (first_it is not None and first_it < m.start()):
                subj, _ = _subject_before(tk, m.start())
                if subj is None or is_person(subj, ctx.persons):
                    continue
            out.append((m.start(1), m.end(1), "its"))
            continue
        if phrase.startswith("with "):
            n = tk.before(m.start(1))
            subj = tk.m[n - 1].group(0) if n else None
        else:
            subj, _ = _subject_before(tk, m.start(1))
        if subj is None or subj.lower() in DETS or subj.lower() in STOP and subj.lower() not in ("it", "this", "that"):
            continue
        if is_person(subj, ctx.persons):
            continue
        out.append((m.start(1), m.end(1), subj))
    out.extend(temper_hits(ctx, u))
    return out


# Voice rules ---------------------------------------------------------

def _rule_flags(flags):
    f = 0
    for c in flags or "":
        f |= {"i": re.I, "m": re.M, "s": re.S, "x": re.X}.get(c, 0)
    return f


_RULE_CACHE = {}


def rule_pattern(p):
    """The compiled pattern of one voice rule pattern entry, or None when it does not compile."""
    try:
        key = (p["regex"], p.get("flags"))
    except (KeyError, TypeError, AttributeError):
        return None
    if key not in _RULE_CACHE:
        try:
            _RULE_CACHE[key] = flex_compile(p["regex"], _rule_flags(p.get("flags")))
        except (re.error, TypeError):
            _RULE_CACHE[key] = None
    return _RULE_CACHE[key]


@detector(("V-RULE", "voice",
           "Every regex in the patterns of every voice rule. For ban and prefer rules a match is a "
           "finding; for require rules a scope (sentence, paragraph or piece) with no match is a "
           "finding. Severity from the rule."))
def d_vrule(ctx):
    doc = ctx.doc
    paras = [b for b in doc.blocks if b.units and b.kind != "blockquote"]
    for r in ctx.rules:
        pats = r.get("patterns") or []
        if not pats:
            continue
        sev = r.get("severity", "warn")
        scope = r.get("scope", "sentence")
        kind = r.get("kind", "ban")
        fix = r.get("statement", "")
        if r.get("examples_good"):
            fix += " For example: %s" % r["examples_good"][0]
        if scope == "sentence":
            regions = [(u.start, u.end) for u in ctx.units]
        elif scope == "paragraph":
            regions = [(b.units[0].start, b.units[-1].end) for b in paras]
        else:
            regions = [(ctx.units[0].start, ctx.units[-1].end)] if ctx.units else []
        quoted = sorted((u.start, u.end) for u in doc.units if u.kind == "blockquote")
        qstarts = [qa for qa, _ in quoted]

        def in_quote(x):
            k = bisect.bisect_right(qstarts, x) - 1
            return k >= 0 and quoted[k][0] <= x < quoted[k][1]

        for p in pats:
            rx = rule_pattern(p)
            if rx is None:
                continue
            for a, b in regions:
                if _segment.PROGRESS is not None:
                    _segment.PROGRESS[0] = doc.line_of(a)
                text = doc.masked[a:b]
                ms = [m for m in rx.finditer(text) if m.end() > m.start() and not in_quote(a + m.start())]
                if kind in ("ban", "prefer"):
                    for m in ms:
                        h = Hit("V-RULE", sev, a + m.start(), a + m.end(), r.get("title", r["id"]),
                                fix, r["id"])
                        yield h
                elif kind == "require" and not ms:
                    e = min(b, a + 200)
                    yield Hit("V-RULE", sev, a, e, "%s (required form missing)" % r.get("title", r["id"]),
                              fix, r["id"], True)
            if kind == "ban" and r.get("origin", "author") == "author":
                for a, b in ctx.long_units():
                    if _segment.PROGRESS is not None:
                        _segment.PROGRESS[0] = ctx.full.line_of(a)
                    for s, e in _windowed(rx, ctx.full.masked, a, b):
                        if not in_quote(s):
                            yield Hit("V-RULE", sev, s, e, r.get("title", r["id"]), fix, r["id"])


# A unit longer than MAX_UNIT is scanned by ban rules in windows of RULE_WINDOW characters that overlap by
# RULE_OVERLAP, so the cost of a pattern on it grows with its length even when the pattern is slow on long
# text. A match is kept by the window it starts in, before that window's overlap, so it is found once.
RULE_WINDOW = 2000
RULE_OVERLAP = 300


def _windowed(rx, text, a, b):
    """(start, end) of every non-empty match of rx in text[a:b], scanned window by window."""
    w = a
    while w < b:
        stop = min(b, w + RULE_WINDOW)
        keep = stop if stop == b else stop - RULE_OVERLAP
        for m in rx.finditer(text, w, stop):
            if m.start() >= keep:
                break
            if m.end() > m.start():
                yield m.start(), m.end()
        w = keep


CODES["U-TIMEOUT"] = Spec(
    "U-TIMEOUT", "unit",
    "The read did not finish within limits.check_seconds, so the draft cannot pass. Every pv command "
    "reads under that limit and stops the read when it runs out. The finding names the last line the "
    "reader started and the findings of the detectors that had finished are kept. Always block.")
CODES["U-ERROR"] = Spec(
    "U-ERROR", "unit",
    "pv's reader stopped before it gave a result, killed by a signal or ended without one, so the "
    "draft cannot pass. The finding names the line the reader had reached. Always block.")
CODES["U-FLOOD"] = Spec(
    "U-FLOOD", "unit",
    "The draft has more findings than one read lists (20,000 by default). pv keeps the first ones the "
    "detectors report, drops the rest and says how many it dropped. Always block.")


class Flood:
    """Where run_detectors stopped once it reached its limit (see run_detectors)."""

    def __init__(self):
        self.dropped = 0
        self.first_dropped = None
        self.hits = []  # every kept hit, when run_detectors had no on_group


def run_detectors(ctx, only=None, on_group=None, limit=None):
    """Run every detector and apply dials.severity. Returns a Flood.

    A detector that picks between severities itself (a density limit, a
    corpus rate) still reports at the author's override, unless a voice rule
    is bound to the code. Findings set to off are dropped.

    No two detectors share a code, so the hits of one detector are complete
    once it returns. on_group is called with them right then (without it
    they collect in Flood.hits). Once limit hits are kept the read stops at
    the next one: the detector that made it is closed, no later detector
    runs, Flood.dropped is 1 and Flood.first_dropped is that hit's offset.
    A draft that floods pv costs no more than its first limit findings.
    """
    flood = Flood()
    kept = 0
    for codes, f in FUNCS:
        if only and not any(_wanted(c, only) for c in codes):
            continue
        if flood.dropped:
            break
        group = []
        gen = f(ctx)
        for h in gen:
            if only and not _wanted(h.code, only):
                continue
            if h.code in ctx.sev_over and not h.rule_id:
                h.severity = ctx.sev_over[h.code]
            if h.code in LOCKED_BLOCK:
                h.severity = "block"
            if h.severity == "off":
                continue
            if limit is not None and kept >= limit:
                flood.dropped, flood.first_dropped = 1, h.start
                close = getattr(gen, "close", None)
                if close is not None:
                    close()
                break
            kept += 1
            group.append(h)
        if on_group is not None:
            on_group(group)
        else:
            flood.hits.extend(group)
    return flood


def _wanted(code, only):
    for o in only:
        o = o.strip()
        if not o:
            continue
        if o.endswith("*") or o.endswith("-"):
            if code.startswith(o.rstrip("*")):
                return True
        elif code == o:
            return True
    return False
