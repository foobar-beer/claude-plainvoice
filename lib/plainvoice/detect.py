"""Deterministic detectors.

Each detector is written from a general definition of a machine-prose habit
and tuned for recall. When a hit is uncertain it is emitted as a candidate,
which an independent reader then accepts or rejects one by one. A detector
never stays quiet just to avoid a false alarm.

Detectors read the masked view of a segmented Doc, so code, inline code and
URLs never match. Quoted blocks are skipped because they hold someone else's
words.
"""

import json
import re
import statistics
from dataclasses import dataclass
from dataclasses import replace as dc_replace
from pathlib import Path

from .segment import PLACEHOLDERS
from .segment import _sentence_spans as seg_sentence_spans
from .segment import count_words as seg_count_words

SEVERITIES = ("block", "warn", "candidate")
# Below this many corpus sentences a measured voice rate is too thin to judge against.
HABIT_MIN_SENTENCES = 60
SEV_RANK = {"candidate": 0, "warn": 1, "block": 2}
DEFAULTS_DIR = Path(__file__).resolve().parents[2] / "defaults"

RE_TOK = re.compile(r"[^\W_](?:[\w'-]*[^\W_])?")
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


def _wb(frag):
    """Compile a lexicon fragment with word boundaries."""
    if frag.startswith("^"):
        return re.compile(r"^[\s\"'(\[]*(" + frag[1:] + r")(?![\w'-])", re.I)
    return re.compile(r"(?<![\w'-])(" + frag + r")(?![\w'-])", re.I)


class Lexicon:
    def __init__(self, data):
        self.data = data
        self.machine = []
        for e in data.get("machine", []):
            if isinstance(e, dict):
                self.machine.append((_wb(e["re"]), e.get("severity")))
            else:
                self.machine.append((_wb(e), None))
        sp = sorted(data.get("signposts", []), key=len, reverse=True)
        self.signpost = re.compile(r"^[\s\"'(\[]*(" + "|".join(re.escape(s) for s in sp)
                                   + r")(?![\w'-])", re.I)
        self.animate = re.compile(r"(?<![\w'-])(" + "|".join(data.get("animate", []))
                                  + r")(?![\w'-])", re.I)
        base = "|".join(data.get("animate_after_aux", []))
        self.animate_aux = re.compile(
            r"(?<![\w'-])(?:do|does|did|doesn't|don't|didn't|won't|will|would|wouldn't|can|can't|"
            r"cannot|could|couldn't|should|shouldn't|may|might|must|never|always|really|actually|"
            r"still|also|just|to)\s+(?:not\s+|really\s+|actually\s+|even\s+|truly\s+)*(" + base
            + r")(?![\w'-])", re.I)
        self.persons = set(data.get("person_nouns", []))
        self.abstractions = set(data.get("abstractions", []))
        self.verdicts = [re.compile(r"(?<![\w'-])(" + v + r")[\s\"')\]*_.!?]*$", re.I)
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


def is_person(word, persons, before=""):
    """True for a personal pronoun, a role noun from persons, or a name after 'by'."""
    persons = persons.persons if isinstance(persons, Lexicon) else persons
    w = word.lower()
    if w in PERSON_PRONOUNS:
        return True
    for cand in (w, w[:-1] if w.endswith("s") else w, w[:-2] if w.endswith("es") else w):
        if cand in persons:
            return True
    if word[:1].isupper() and re.search(r"\bby\s+$", before):
        return True
    return False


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


class Ctx:
    """Everything a detector needs: the doc, merged dials, lexicon, rules and voice data.

    The habits argument is the profile of the author's own confirmed corpus
    (see voice.Store.habit_profile), or None. With include_quotes the
    detectors read quoted units too, which is right only for that corpus.
    """

    def __init__(self, doc, dials, lexicon=None, rules=(), voice_metrics=None, habits=None,
                 include_quotes=False):
        self.doc = doc
        self.dials = dials
        self.lex = lexicon or load_lexicon()
        self.rules = list(rules or [])
        self.voice_metrics = voice_metrics
        self.habits = habits
        self.bound = {}
        for r in self.rules:
            if r.get("detector"):
                self.bound.setdefault(r["detector"], r)
        self.units = list(doc.units) if include_quotes else doc.prose_units()
        extra = self.dial("personification", "person_nouns", default=[]) or []
        self.persons = set(self.lex.persons) | {str(x).lower() for x in extra}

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

    def severity(self, code, default):
        r = self.bound.get(code)
        sev = r["severity"] if r else default
        if code in ("F-DASH", "F-ATTR"):
            sev = "block"
        return sev

    def m(self, u):
        # Curly apostrophes read as straight ones; the length is the same, so offsets hold.
        return self.doc.masked[u.start:u.end].replace("\u2019", "'").replace("\u2018", "'")

    def hit(self, code, sev, s, e, message, fix, whole=False, key=None):
        r = self.bound.get(code)
        return Hit(code, sev, s, e, message, fix, r["id"] if r else None, whole, key)

    def finditer(self, regex, units=None):
        for u in (self.units if units is None else units):
            for m in regex.finditer(self.m(u)):
                yield u, m


def _sev_ok(sev):
    return sev in SEVERITIES


# Floor ---------------------------------------------------------------

RE_ATTR = [re.compile(p, re.I) for p in (
    r"co-authored-by:[^\n]*\b(?:claude|anthropic|gpt|openai|copilot|gemini|grok|chatgpt|llm|ai)\b",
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
    for u, m in ctx.finditer(RE_DASH):
        yield ctx.hit("F-DASH", sev, u.start + m.start(), u.start + m.end(), msg, fix)
    fm = ctx.doc.front_matter
    if fm:
        for m in RE_DASH.finditer(ctx.doc.source, fm[0], fm[1]):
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
    regions = [(u.start, u.end, ctx.m(u)) for u in ctx.units]
    src = ctx.doc.source
    regions += [(a, b, src[a:b]) for a, b in ctx.doc.comments]
    regions += [(a, b, src[a:b]) for a, b in ctx.doc.url_spans]
    if ctx.doc.front_matter:
        a, b = ctx.doc.front_matter
        regions.append((a, b, src[a:b]))
    for b in ctx.doc.blocks:
        if b.kind in ("html",):
            for ln, cs, _ in b.lines:
                ls = ctx.doc.line_starts[ln - 1]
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


@detector(("F-COMMA-AND", "floor",
           "A comma directly before the word 'and', in a list or joining two clauses. Severity from "
           "floor.comma_before_and (off by default)."))
def d_comma_and(ctx):
    sev = ctx.severity("F-COMMA-AND", ctx.dial("floor", "comma_before_and", default="off"))
    if not _sev_ok(sev):
        return
    rx = re.compile(r",[ \t\n]*(?=and\b)", re.I)
    for u, m in ctx.finditer(rx):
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
    rx = re.compile(r"\band\s+(?:not|no|never|nothing|none|neither|nor|nobody|nowhere)\b", re.I)
    for u, m in ctx.finditer(rx):
        yield ctx.hit("F-AND-NEG", sev, u.start + m.start(), u.start + m.end(),
                      "'and' joined to a negation",
                      "say the positive thing, or make the negation its own plain sentence")


RE_DET_START = re.compile(r"^[\s\"'(*_]*(?:the|a|an|my|our|your|his|her|their|its|this|that|one|"
                          r"another|every|each|here's|here\s+is|what|why|how)\b", re.I)
RE_LIST_TAIL = re.compile(r"\b(?:following|as\s+follows|these|those|include|includes|including|"
                          r"namely|such\s+as|example|examples|e\.g|i\.e|steps|options|parts|"
                          r"things|reasons|ways|kinds|types|rules|ones|two|three|four|five|six|"
                          r"several|both|list|items|fields|values|flags|commands)\s*$", re.I)


def _looks_like_list(rest):
    rest = re.sub(r"[.!?]+\s*$", "", rest)
    items = [p for p in re.split(r",|;|\s+and\s+|\s+or\s+", rest) if p.strip()]
    return len(items) >= 3 and all(len(p.split()) <= 4 for p in items)


@detector(("F-COLON-DASH", "floor",
           "A colon standing in for a dash, which is a colon mid-sentence followed by a lowercase clause, "
           "or a short noun phrase such as 'The fix:' or 'My take:' followed by a reveal. A list "
           "introduction, a time, a URL, a key-value label or a quote after the colon is exempt. "
           "Severity from floor.colon_as_dash."))
def d_colon_dash(ctx):
    sev = ctx.severity("F-COLON-DASH", ctx.dial("floor", "colon_as_dash", default="candidate"))
    if not _sev_ok(sev):
        return
    for u in ctx.units:
        if u.kind == "code-lead-in":
            continue
        mt = ctx.m(u)
        for m in re.finditer(r":(?=[ \t\n]+\S)", mt):
            before, after = mt[:m.start()], mt[m.end():]
            if not before.strip():
                continue
            last = before.rstrip()[-1]
            if not (last.isalnum() or last in "\"')*_"):
                continue
            rest = after.strip()
            first = rest[0]
            if first in PLACEHOLDERS or first in "\"'`([" or first.isdigit():
                continue
            label = before.strip(" \t\n*_\"'")
            if label.lower() in KEY_LABELS:
                continue
            nlabel = len(label.split())
            if u.kind in ("list-item", "table-cell") and nlabel <= 3 and not RE_DET_START.match(label):
                continue
            if RE_LIST_TAIL.search(before) or _looks_like_list(rest):
                continue
            s = u.start + m.start()
            if first.islower():
                yield ctx.hit("F-COLON-DASH", sev, s, s + 1, "colon used as a dash before a clause",
                              "use a period, a comma or 'because'; or rewrite as one plain sentence")
            elif RE_DET_START.match(label) and nlabel <= 5:
                yield ctx.hit("F-COLON-DASH", sev, s, s + 1, "colon reveal after a short noun phrase",
                              "say it as a plain sentence, for example 'The fix is to ...'")


@detector(("F-BANNED", "floor",
           "Any phrase listed in floor.banned_phrases, case-insensitive, on word boundaries. Block."))
def d_banned(ctx):
    phrases = ctx.dial("floor", "banned_phrases", default=[]) or []
    sev = ctx.severity("F-BANNED", "block")
    for p in phrases:
        words = [re.escape(w) for w in str(p).split()]
        if not words:
            continue
        rx = re.compile(r"(?<![\w'-])" + r"\s+".join(words) + r"(?![\w'-])", re.I)
        for u, m in ctx.finditer(rx):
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
    for u in ctx.units:
        for t, s, e in tokens(ctx.m(u), u.start):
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
        for u in ctx.units:
            toks = tokens(ctx.m(u), u.start)
            for i, (t, s, e) in enumerate(toks):
                parts = t.lower().split("-")
                if all(p in nw or p == "one" for p in parts) and any(p in nw for p in parts) and i > 0:
                    yield ctx.hit("F-NUM", sev, s, e, "spelled-out number '%s'" % t, "use numerals")
    elif mode == "words-under-ten":
        rx = re.compile(r"(?<![\w.,:/#-])[0-9](?![\w.,:/%-]|\.\d)")
        for u, m in ctx.finditer(rx):
            yield ctx.hit("F-NUM", sev, u.start + m.start(), u.start + m.end(),
                          "digit under ten", "spell it out")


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
                          "short sentence (%d words)" % u.words,
                          "does it land a point, or does it belong joined to its neighbor?",
                          whole=True)


RE_SPLIT_OPEN = re.compile(r"^[\s\"'(*_]*(?:It|That|This|They|These|Those|Neither|Both|Each|Such|"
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
           "standard deviation below rhythm.uniform_stdev words. Warn."))
def d_uniform(ctx):
    sev = ctx.severity("R-UNIFORM", "warn")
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
           "Warn."))
def d_oneline(ctx):
    sev = ctx.severity("R-ONELINE", "warn")
    limit = ctx.dial("rhythm", "one_line_paragraph_words", default=10)
    for b in ctx.doc.blocks:
        if b.kind == "paragraph" and len(b.units) == 1 and b.units[0].kind == "sentence":
            u = b.units[0]
            if u.words <= limit:
                yield ctx.hit("R-ONELINE", sev, u.start, u.end,
                              "one-line paragraph (%d words)" % u.words,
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
           "or ', so we ...'). Warn."))
def d_sochain(ctx):
    sev = ctx.severity("R-SOCHAIN", "warn")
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
    r"\bless\s+(?:about\s+|of\s+)?[\w' -]{1,40}?\s+and\s+more\s+(?:about\s+|of\s+)?\w+",
    # 'X when in reality Y', 'In reality, it is ...'
    r"\b(?:when|while|but|whereas)\s+in\s+(?:reality|truth|fact)\b",
    # 'The code was never the problem; the process was.'
    r"\b(?:was|is|were|are)\s+never\s+(?:the|a|an|about)\b[^.?!;]{1,60}?[;,]\s*[\w' -]{1,30}?\s(?:was|is|were|are)"
    r"[\s\"')*_]*[.!]?[\s\"')*_]*$",
    # 'It is no longer a question of X but of Y.'
    r"\bno\s+longer\s+(?:a\s+(?:question|matter)\s+of|about)\b",
    r"\b(?:is|are|was|were|does|do|did|has|have)n't\b[^.?!;]{1,80}?[,;]\s*(?:it|they|this|that|he|she|"
    r"we|you)(?:'s|'re|\s+is|\s+are|\s+was|\s+were)\b",
    r"\b(?:is|are|was|were)\s+not\b[^.?!;]{1,80}?[,;]\s*(?:it|they|this|that|he|she|we|you)(?:'s|'re|"
    r"\s+is|\s+are|\s+was|\s+were)\b",
    r"\b(?:it|this|that)(?:'s|\s+is)\s+not\s+(?:that|because)\b[^.?!;]{1,80}?[,;]\s*(?:it|this|that)"
    r"(?:'s|\s+is)\b",
    # 'Speed isn't the feature; reliability is.'
    r"\b(?:is|are|was|were|does|do)(?:n't|\s+not)\b[^.?!;]{1,60}?[;,]\s*[\w' -]{1,30}?\s(?:is|are|was|were|does|do)"
    r"[\s\"')*_]*[.!]?[\s\"')*_]*$",
)]
RE_NOTBUT_WEAK = [re.compile(p, re.I) for p in (
    r"\bnot\b[^.?!;]{1,60}?,\s*but\b",
    r"\bnot\s+(?:just|only|merely|simply|so\s+much)\b",
    r"\bmore\s+than\s+(?:just|merely|simply)\b",
    r"\b(?:is|are|was|it's|that's|they're)\s+more\s+than\s+(?:a|an|the)\b(?!\s+(?:dozen|few|hundred|"
    r"thousand|million|year|month|week|day|decade|minute|second|third|half|quarter|bit|handful)\b)",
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
           "longer a question of' or a negated sentence followed by one that reasserts ('It's not "
           "about speed. It's about trust.'). These warn. The weaker 'not just', 'not only', 'more "
           "than just', 'is more than a', 'less X than Y', 'in reality', 'whereas', 'far from', "
           "'hardly', 'a distant second', 'comes second' and 'never the problem' are candidates when "
           "contrast.candidates is on."))
def d_notbut(ctx):
    strong = ctx.severity("C-NOTBUT", "warn")
    weak = ctx.severity("C-NOTBUT", "candidate") if ctx.dial("contrast", "candidates", default=True) else None
    fix = "say the positive claim once; drop the thing it is not"
    spans = []
    for u in ctx.units:
        mt = ctx.m(u)
        for rx in RE_NOTBUT_STRONG:
            for m in rx.finditer(mt):
                spans.append((u.start + m.start(), u.start + m.end(), strong, "not X but Y"))
        if weak:
            for rx in RE_NOTBUT_WEAK:
                for m in rx.finditer(mt):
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
    seen = []
    for s, e, sev, msg in sorted(spans, key=lambda x: (x[0], -SEV_RANK[x[2]])):
        if any(a <= s < b for a, b in seen):
            continue
        seen.append((s, e))
        yield ctx.hit("C-NOTBUT", sev, s, e, msg, fix)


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
    base = "candidate" if len(hits) <= allowed else "block"
    sev = ctx.severity(code, base) if code in ctx.bound and base == "candidate" else base
    note = "" if base == "candidate" else " (%d in %d words, limit %.1f per 1000)" % (len(hits), words, per)
    for u, m in hits:
        yield ctx.hit(code, sev, u.start + m.start(), u.start + m.end(), "'%s'%s" % (label, note),
                      "state what is done; the rejected option rarely needs naming")


@detector(("C-RATHER", "contrast",
           "Every 'rather than'. Candidate each; block when the count exceeds "
           "contrast.rather_than_per_1000 per 1000 words, or 1.5 times the author's own corpus rate "
           "when that is higher. At least one is always allowed."))
def d_rather(ctx):
    yield from _density_hits(ctx, "C-RATHER", re.compile(r"\brather\s+than\b", re.I),
                             "rather_than_per_1000", "rather than")


@detector(("C-INSTEAD", "contrast",
           "Every 'instead of'. Candidate each; block when the count exceeds "
           "contrast.instead_of_per_1000 per 1000 words, or 1.5 times the author's own corpus rate "
           "when that is higher. At least one is always allowed."))
def d_instead(ctx):
    yield from _density_hits(ctx, "C-INSTEAD", re.compile(r"\binstead\s+of\b", re.I),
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

def _subject_before(text, lex):
    """Find the subject head of the clause that ends where text ends.

    Returns (word, prefix) or (None, None) when there is no subject, as with an
    imperative.
    """
    toks = list(RE_TOK.finditer(text))
    i = len(toks) - 1
    crossed = False
    while i >= 0:
        t = toks[i]
        gap = text[t.end():toks[i + 1].start()] if i + 1 < len(toks) else text[t.end():]
        if re.search(r"[,;:()\"]", gap):
            break
        w = t.group(0).lower()
        if w in ("and", "but", "or", "nor"):
            crossed = True
            break
        if w in CLAUSE_WORDS:
            break
        if w in AUX_SKIP:
            i -= 1
            continue
        if w in ("that", "which") and i > 0:
            ante = toks[i - 1].group(0)
            return ante, text[:toks[i - 1].start()]
        return t.group(0), text[:t.start()]
    if crossed:
        # With a shared subject, take the head of the clause before the conjunction.
        start = 0
        for j in range(i - 1, -1, -1):
            gap = text[toks[j].end():toks[j + 1].start()]
            if re.search(r"[,;:()\"]", gap) or toks[j].group(0).lower() in CLAUSE_WORDS:
                start = j + 1
                break
        clause = toks[start:i]
        for k, t in enumerate(clause):
            w = t.group(0).lower()
            if k > 0 and (w in MODALS_AUX or w in IRREG_PAST or re.search(r"(?:s|ed)$", w)) \
                    and clause[k - 1].group(0).lower() not in DETS:
                return clause[k - 1].group(0), text[:clause[k - 1].start()]
        if clause:
            return clause[-1].group(0), text[:clause[-1].start()]
    return None, None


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


def _not_a_predicate(mt, vs, ve):
    """True when the lexicon word at mt[vs:ve] is used as a noun or an adjective.

    In 'was trust' or 'a hope' the determiner or copula right before the word
    makes it a noun. In 'an implied thought' adjectives sit between the
    determiner and the word. In 'the expected result' or 'use trusted keys' a
    participle modifies the noun right after it, so it is no predicate.
    """
    word = mt[vs:ve].strip().lower()
    if word.startswith(("is ", "are ", "was ", "were ")):
        return False
    before = [t.lower() for t in RE_TOK.findall(mt[:vs])]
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
        after = RE_TOK.findall(mt[ve:])
        nxt = after[0].lower() if after else ""
        noun_next = (bool(nxt) and nxt.isalpha() and nxt not in STOP and nxt not in PREPS
                     and nxt not in PERSON_PRONOUNS and nxt not in AUX_SKIP and not nxt.endswith("ly")
                     and not re.match(r"\s*[,;:.!?]", mt[ve:]))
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
           "router has a short temper', 'a cache with a long memory', 'its moods') counts too. "
           "Candidate."))
def d_anim(ctx):
    sev = ctx.severity("P-ANIM", "candidate")
    seen = []
    for u in ctx.units:
        if u.kind == "heading":
            continue
        mt = ctx.m(u)
        found = [(m.start(1), m.end(1), m.start(0)) for m in ctx.lex.animate.finditer(mt)]
        found += [(m.start(1), m.end(1), m.start(0)) for m in ctx.lex.animate_aux.finditer(mt)]
        for vs, ve, ms in found:
            if ms == vs and _not_a_predicate(mt, vs, ve):
                continue
            subj, prefix = _subject_before(mt[:ms] if ms < vs else mt[:vs], ctx.lex)
            if subj is None:
                continue
            if subj.lower() in DETS or subj.lower() in PREPS or subj.lower() in RELS:
                continue
            if is_person(subj, ctx.persons, prefix or ""):
                continue
            s, e = u.start + vs, u.start + ve
            key = (u.n, len(prefix or ""))
            if key in seen:
                continue
            seen.append(key)
            yield ctx.hit("P-ANIM", sev, s, e,
                          "'%s' %s gives a thing a mind" % (subj, mt[vs:ve].strip()),
                          "say what the thing does mechanically, or name the person who does it")
        for s, e, subj in trait_hits(ctx, u):
            key = (u.n, "trait", s)
            if key in seen:
                continue
            seen.append(key)
            yield ctx.hit("P-ANIM", sev, u.start + s, u.start + e,
                          "a thing given a human trait: '%s'" % " ".join(mt[s:e].split()),
                          "say what the thing does mechanically")


# Grammar habits ------------------------------------------------------

def _is_finite(w, subj):
    if w in DETS or w in PREPS or w in RELS or w in CLAUSE_WORDS:
        return False
    if w in MODALS_AUX or w in IRREG_PAST:
        return True
    if len(w) > 3 and w.endswith("ed"):
        return True
    if subj in ("he", "she", "it", "noun") and len(w) > 2 and w.endswith("s") and not w.endswith("ss"):
        return True
    if subj in ("i", "you", "we", "they", "noun") and w in BASE_VERBS:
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
        return not re.search(r"[^\s]", text[toks[a].end():toks[b].start()])

    for i, w in enumerate(low):
        if w in ZR_HEADS and i + 1 < len(toks) and clean_gap(i, i + 1):
            # 'everything you need', 'anything we ship'
            j = i + 1
            if low[j] in SUBJ_PRON and low[j] != "it":
                v = j + 1
                while v < len(low) and low[v] in ADVERB_GAP and clean_gap(v - 1, v):
                    v += 1
                if v < len(low) and clean_gap(v - 1, v) and _is_finite(low[v], low[j]):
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
                if _is_finite(low[v], agree) or (agree in ("i", "you", "we", "they") and _plain_verb(low[v])):
                    end = v
            elif subj in SUBJ_DET and j + 3 < len(toks) and clean_gap(j + 1, j + 2) and clean_gap(j + 2, j + 3):
                noun = low[j + 2]
                verb = low[j + 3]
                if noun not in DETS and noun not in PREPS and noun not in RELS and noun not in STOP:
                    if verb in BASE_VERBS and verb not in IRREG_PAST and not noun.endswith("s"):
                        pass
                    elif _is_finite(verb, "noun"):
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


def _verbish(w, plural_subject=True):
    if w in MODALS_AUX or w in IRREG_PAST or w in _NEG_AUX:
        return True
    if w in DETS or w in PREPS or w in RELS or w in CLAUSE_WORDS or w in SUBJ_PRON:
        return False
    if len(w) > 3 and w.endswith("ed"):
        return True
    if len(w) > 2 and w.endswith("s") and not w.endswith("ss"):
        return True
    return plural_subject and w in BASE_VERBS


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
            if low[i - 1] not in COMPLEMENT_NOUNS and low[j + 1] not in STOP and _verbish(low[j + 2]):
                n += 1
            continue
        plural = (low[i - 1].endswith("s") and not low[i - 1].endswith("ss")) or low[i - 1] in (
            "people", "those", "ones", "children", "men", "women", "data")
        if _verbish(nxt, plural):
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


COMMON_PAST = {"went", "came", "ran", "won", "did", "got", "sat", "stood", "fell", "grew", "rose", "drew",
               "ended", "landed", "settled"}


def _has_finite(words):
    for k, w in enumerate(words):
        if w in MODALS_AUX or w in IRREG_PAST or w in COMMON_PAST or w in ("is", "are", "was", "were", "am", "has",
                                                                            "had", "have"):
            return True
        if len(w) > 3 and w.endswith("ed") and k > 0:
            return True
        if k > 0 and len(w) > 3 and w.endswith("s") and not w.endswith("ss") and words[k - 1] not in DETS \
                and words[k - 1] not in PREPS:
            return True
    return False


def bare_appositives(mt):
    """Spans of ', the X ...' that renames the noun before the comma.

    The phrase runs from the comma to the end of the sentence or the next
    comma. It is no appositive when the text before the comma has no main
    verb ('In the end, the tests pass'), opens with a subordinator ('When it
    failed, the team rolled back'), when the phrase is itself a clause (det,
    noun, finite verb) or when it is one item of a list.
    """
    out = []
    for m in RE_APPOS_BARE.finditer(mt):
        before = mt[:m.start()]
        clause_start = max(before.rfind(","), before.rfind(";"))
        head = [w.lower() for w in RE_TOK.findall(before[clause_start + 1:])]
        if not head or head[0] in SUBORDINATORS or head[-1] in APPOS_PREV_STOP or head[-1] in STOP \
                or head[-1].endswith("ly") or head[-1].isdigit():
            continue
        if clause_start == -1 and not _has_finite(head):
            continue
        phrase = [w.lower() for w in RE_TOK.findall(m.group(0))]
        if len(phrase) < 2:
            continue
        # det noun verb: 'the tests passed' is a clause, not a name.
        k = 1
        while k < len(phrase) - 1 and RE_ADJ_SHAPE.search(phrase[k]) and phrase[k] not in STOP:
            k += 1
        nxt = phrase[k + 1] if k + 1 < len(phrase) else ""
        if nxt and (nxt in MODALS_AUX or nxt in IRREG_PAST or nxt in ("is", "are", "was", "were", "has", "had")
                    or (len(nxt) > 3 and nxt.endswith("ed"))
                    or (nxt.endswith("s") and not nxt.endswith("ss") and len(nxt) > 3 and nxt not in STOP)):
            continue
        rest = mt[m.end():]
        # A list such as 'apples, the pears and a melon' is no appositive.
        if re.match(r"[ \t]*,[^.!?]*?\b(?:and|or)\b", rest) or re.search(r"\b(?:and|or)\s+(?:a|an|the)\b", m.group(0)):
            continue
        if clause_start != -1 and re.search(r"\b(?:and|or)\s*$", before[clause_start + 1:].strip() + " "):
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
    seen = []
    for u, m in ctx.finditer(RE_APPOS):
        seen.append(u.start + m.start())
        yield ctx.hit("A-APPOS", sev, u.start + m.start(), u.start + m.end(), "bare appositive",
                      "make it a full clause or cut it")
    for u in ctx.units:
        if u.kind == "heading":
            continue
        for s, e in bare_appositives(ctx.m(u)):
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
    seen = set()
    for u in ctx.units:
        mt = ctx.m(u)
        for rx, own in ctx.lex.machine:
            sev = ctx.severity("L-MACHINE", own or default) if "L-MACHINE" in ctx.bound else (own or default)
            if not _sev_ok(sev):
                continue
            for m in rx.finditer(mt):
                key = (u.start + m.start(1), u.start + m.end(1))
                if any(a <= key[0] < b or key[0] <= a < key[1] for a, b in seen):
                    continue
                seen.add(key)
                yield ctx.hit("L-MACHINE", sev, key[0], key[1],
                              "machine-prose phrase '%s'" % m.group(1).strip(),
                              "say the concrete thing this phrase stands in for, or cut it",
                              key=rx.pattern)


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
                           r"afterwards?|finally|lastly|last)\b(?!\s+(?:time|of|one|week|year|month|day|"
                           r"night|thing|step)\b)", re.I)
RE_STEP_MID = re.compile(r"(?:[,;]\s+|\band\s+|\s-\s+)(then|next|after\s+that|afterwards?|finally|lastly)\b"
                         r"|\bstep\s+(?:\d+|one|two|three|four)\b|(?<![\w(])\(?\d\)(?=\s)", re.I)


@detector(("L-STEPS", "layout",
           "Three or more sequential steps written inside one prose paragraph (first, then, next, "
           "after that, finally, step 2, (3) ...). A candidate, since a numbered list or a table may serve "
           "the reader better."))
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
           "A heading in title case. It warns when two or more major words are capitalized, or a "
           "minor word such as of, the or with. It is a candidate when only one major word is, since "
           "that may be a name. All-caps words and words with inner capitals are ignored."))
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
        if minor_cap or (len(major) >= 2 and all(t[0][0].isupper() for t in major)):
            sev = "warn"
        elif len(major) == 1 and major[0][0][0].isupper():
            sev = "candidate"
        else:
            continue
        yield ctx.hit("L-TITLECASE", ctx.severity("L-TITLECASE", sev), u.start, u.end,
                      "title-case heading", "use sentence case", whole=True)


RE_BOLDLEAD = re.compile("^(?:[-*+]|\\d{1,9}[.)])[ \\t]+(?:\\[[ xX]\\][ \\t]+)?((?:\\*\\*|__)[^*_\\n]{1,80}?"
                         "(?:(?:\\*\\*|__)[ \\t]*[:\\-\u2013\u2014]|:[ \\t]*(?:\\*\\*|__)))")


@detector(("L-BOLDLEAD", "layout",
           "A bullet that opens with a bold label and a colon ('- **Speed**: ...' or "
           "'- **Speed:** ...') or a bold label and a dash. Warn."))
def d_boldlead(ctx):
    sev = ctx.severity("L-BOLDLEAD", "warn")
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
           "emoji anywhere in a heading. Warn."))
def d_emoji(ctx):
    sev = ctx.severity("L-EMOJI", "warn")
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


RE_TRIAD = re.compile(r"(?<![\w'-])[\w'-]+(?:[ \t]+[\w'-]+){0,2},[ \t\n]+[\w'-]+(?:[ \t]+[\w'-]+){0,2},?"
                      r"[ \t\n]+(?:and|or)[ \t\n]+[\w'-]+")


def find_triads(ctx):
    """(word position, start, end) of every 'X, Y and Z' triple in the units read."""
    found = []
    pos = 0
    for u in ctx.units:
        mt = ctx.m(u)
        for m in RE_TRIAD.finditer(mt):
            w = pos + len(RE_TOK.findall(mt[:m.start()]))
            found.append((w, u.start + m.start(), u.start + m.end()))
        pos += u.words
    return found


RE_ANAPHORA = re.compile(r"(?<![\w'-])(?P<w>[A-Za-z][\w'-]*(?:\s+[A-Za-z][\w'-]*)?)\s+[^,;.!?]{1,40}?,\s+(?P=w)\s+"
                         r"[^,;.!?]{1,40}?,?\s+(?:(?:and|or)\s+)?(?P=w)\b", re.I)
ANAPHORA_SKIP = {"the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "at", "by", "is", "it"}


def anaphoric_triples(mt):
    """Spans of three coordinated items that open with the same word: 'easier to X, easier to Y and easier to Z'."""
    out = []
    for m in RE_ANAPHORA.finditer(mt):
        if m.group("w").lower() in ANAPHORA_SKIP:
            continue
        out.append((m.start(), m.end(), m.group("w")))
    return out


def _verb_form(w):
    w = w.lower()
    if w in IRREG_PAST or (len(w) > 3 and w.endswith("ed")):
        return "past"
    if len(w) > 2 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        return "s"
    if w in BASE_VERBS:
        return "base"
    return None


def verb_triads(mt):
    """Spans of one subject with three verbs: 'The service owns its data, exposes an API and publishes events'."""
    body = re.sub(r"[.!?\s\"')*_]+$", "", mt.strip())
    m = re.match(r"^(?P<a>[^,;:]+?),\s+(?P<b>[^,;:]+?),?\s+(?:and|or)\s+(?P<c>[^,;:]+)$", body)
    if not m:
        return []
    a = RE_TOK.findall(m.group("a"))
    b = RE_TOK.findall(m.group("b"))
    c = RE_TOK.findall(m.group("c"))
    if len(a) < 3 or len(b) < 2 or len(c) < 2:
        return []
    fb, fc = _verb_form(b[0]), _verb_form(c[0])
    if not fb or fb != fc or b[0].lower() in STOP or c[0].lower() in STOP:
        return []
    # The first item is subject plus verb, so look for a verb of the same form in its first five words.
    for k in range(1, min(5, len(a) - 1)):
        w = a[k].lower()
        if a[k - 1].lower() in DETS or a[k - 1].lower() in PREPS:
            continue
        if _verb_form(w) == fb and w not in STOP and a[0].lower() not in PREPS and a[0].lower() not in SUBORDINATORS:
            # The objects after the second and third verbs must not be bare nouns of a noun list.
            if b[1].lower() in CLAUSE_WORDS or c[1].lower() in CLAUSE_WORDS:
                return []
            start = mt.find(a[k])
            return [(start, len(mt.rstrip()))]
    return []


@detector(("L-TRIAD", "layout",
           "'X, Y and Z' triples. With a voice of at least 60 corpus sentences every triple warns once "
           "the draft has two or more and its rate per 1000 words exceeds 1.5 times the voice's own "
           "rate. Without a voice, with a smaller corpus or within that rate, triples that come three or "
           "more to a 300-word stretch are candidates. A short sentence that is nothing but a three-part list ('Less code, "
           "fewer bugs, happier users.') is a candidate on its own. Three coordinated items that open with "
           "the same word ('faster to build, faster to test and faster to ship') are a candidate. A sentence "
           "that is one subject with three verbs ('The worker reads the queue, retries failures and logs "
           "the rest.') is a candidate that warns on the same corpus-rate terms as the triples."))
def d_triad(ctx):
    found = find_triads(ctx)
    for u in ctx.units:
        if u.kind == "heading":
            continue
        for s, e, w in anaphoric_triples(ctx.m(u)):
            yield ctx.hit("L-TRIAD", ctx.severity("L-TRIAD", "candidate"), u.start + s, u.start + e,
                          "three items that open with '%s'" % w, "keep the one that matters, or vary the shape")
    vt = [(u, s, e) for u in ctx.units if u.kind in ("sentence", "list-item") for s, e in verb_triads(ctx.m(u))]
    vwords = max(ctx.doc.word_count(), 1)
    vrate = len(vt) * 1000.0 / vwords
    h = ctx.habits or {}
    v_sev, v_note = "candidate", "no voice rate to compare"
    if ctx.habits_reliable() and h.get("words"):
        own = h.get("vtriads", 0) * 1000.0 / h["words"]
        if len(vt) >= 2 and vrate > 1.5 * own:
            v_sev, v_note = "warn", "%.1f per 1000 words against %.1f in the voice" % (vrate, own)
        else:
            v_note = "within 1.5 times the voice's %.1f per 1000 words" % own
    elif ctx.habits:
        v_note = "the voice corpus is too small to compare"
    for u, s, e in vt:
        yield ctx.hit("L-TRIAD", ctx.severity("L-TRIAD", v_sev), u.start + s, u.start + e,
                      "one subject with three verbs (%s)" % v_note, "split it, or keep the two verbs that matter")
    # A sentence that is nothing but a three-part list: 'Less code, fewer bugs, happier users.'
    limit = ctx.dial("rhythm", "split_candidate_words", default=12)
    for u in ctx.units:
        if u.kind in ("sentence", "list-item") and u.words <= limit:
            body = re.sub(r"[.!?\s\"')*_]+$", "", ctx.m(u).strip())
            parts = [p for p in re.split(r",|\s+(?:and|or)\s+", body) if p.strip()]
            head = [w.lower() for w in RE_TOK.findall(parts[0])] if parts else []
            clause = bool(head) and (head[0] in SUBJ_PRON or head[0] == "there" or head[0] in SUBORDINATORS
                                     or any(w in MODALS_AUX or w in IRREG_PAST or w in PREPS for w in head)
                                     or any(w.endswith("s") and not w.endswith("ss") for w in head[1:-1]))
            if len(parts) >= 3 and all(len(p.split()) <= 4 for p in parts) and "," in body and not clause:
                yield ctx.hit("L-TRIAD", ctx.severity("L-TRIAD", "candidate"), u.start, u.end,
                              "a sentence made of a bare three-part list", "say which of the three matters",
                              whole=True)
    fix = "cut a list to the item that matters, or vary the shape"
    words = max(ctx.doc.word_count(), 1)
    rate = len(found) * 1000.0 / words
    h = ctx.habits or {}
    if ctx.habits_reliable() and h.get("words"):
        vrate = h.get("triads", 0) * 1000.0 / h["words"]
        if len(found) >= 2 and rate > 1.5 * vrate:
            for _, s, e in found:
                yield ctx.hit("L-TRIAD", ctx.severity("L-TRIAD", "warn"), s, e,
                              "triples at %.1f per 1000 words against %.1f in the voice" % (rate, vrate), fix)
            return
        note = "within 1.5 times the voice's %.1f per 1000 words" % vrate
    elif ctx.habits:
        note = "the voice corpus is too small to compare"
    else:
        note = "no voice rate to compare"
    flagged = set()
    for w, _, _ in found:
        window = [k for k, f in enumerate(found) if w <= f[0] < w + 300]
        if len(window) >= 3:
            flagged.update(window)
    for k in sorted(flagged):
        _, s, e = found[k]
        yield ctx.hit("L-TRIAD", ctx.severity("L-TRIAD", "candidate"), s, e,
                      "one of %d triples in a short stretch (%s)" % (len(found), note), fix)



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


@detector(("R-RESTATE", "rhythm",
           "A short sentence (at most rhythm.split_candidate_words words) that closes a paragraph by "
           "saying again what the longer sentence before it said. At least one of its content-word stems "
           "(and at least a third of them) comes from the previous sentence. It brings no number or name "
           "of its own ('The cache now keeps every page for an hour. Pages stay cached.'). Candidate."))
def d_restate(ctx):
    sev = ctx.severity("R-RESTATE", "candidate")
    limit = ctx.dial("rhythm", "split_candidate_words", default=12)
    last_in_para = {}
    for b in ctx.doc.blocks:
        if b.kind == "paragraph" and b.units:
            last_in_para[b.units[-1].n] = True
    prev = None
    for u, brk in ctx.doc.flow():
        if prev is not None and not brk and u.n in last_in_para and u.words <= limit \
                and prev.words >= max(8, 2 * u.words):
            mt = ctx.m(u)
            mine = _stems(mt)
            theirs = _stems(ctx.m(prev))
            shared = [x for x in mine if _stem_match(x, theirs)]
            names = [t for t, _, _ in tokens(mt)[1:] if t[:1].isupper() and t.lower() not in
                     {x.lower() for x, _, _ in tokens(ctx.m(prev))}]
            if mine and shared and len(shared) * 3 >= len(mine) and not re.search(r"\d", mt) and not names \
                    and not mt.rstrip().endswith("?"):
                yield ctx.hit("R-RESTATE", sev, u.start, u.end,
                              "short sentence that restates the one before it (%s)" % ", ".join(sorted(set(shared))),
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
           "reverse 'X is what matters'. These warn. The general shape 'What the team needed was' is "
           "a candidate."))
def d_cleft(ctx):
    for u in ctx.units:
        if u.kind == "heading":
            continue
        mt = ctx.m(u)
        found = [(m.start(1), m.end(1), "warn") for m in RE_CLEFT_STOCK.finditer(mt)]
        found += [(m.start(1), m.end(1), "warn") for m in RE_CLEFT_REVERSE.finditer(mt)]
        found += [(m.start(1), m.end(1), "candidate") for m in RE_CLEFT_GENERAL.finditer(mt)]
        taken = []
        for s, e, sev in sorted(found, key=lambda x: (x[0], SEV_RANK[x[2]] * -1)):
            if any(a <= s < b or s <= a < e for a, b in taken):
                continue
            taken.append((s, e))
            yield ctx.hit("L-CLEFT", ctx.severity("L-CLEFT", sev), u.start + s, u.start + e,
                          "cleft frame '%s' delays the claim" % " ".join(mt[s:e].split()),
                          "start with the thing itself: 'Speed matters' rather than 'What matters is speed'")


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
    r"|now\s+that\s+[^,.;]{1,40}?\s+(?:is|are|has\s+been|have\s+been)\s+(?:covered|out\s+of\s+the\s+way|"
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
    r")", re.I)


@detector(("L-META", "lexicon",
           "A sentence that talks about the text instead of the subject. It announces, defers or "
           "points ('Let us now turn to', 'let me explain', 'As we will see', 'as mentioned above', "
           "'Before we get into', 'Now that we have covered', 'This brings us to', 'Turning to', 'a "
           "quick word about', 'It is worth noting/stressing/mentioning', 'In this section', 'Below we "
           "look at', 'With that in mind'). Warn."))
def d_meta(ctx):
    sev = ctx.severity("L-META", "warn")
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
    r")\b", re.I)


@detector(("L-LESSON", "lexicon",
           "A sentence that draws the lesson for the reader: 'what stayed with me', 'what I took from', "
           "'the lesson is', 'the moral', 'taught us', 'teaches you that' and 'if there is one thing'. The "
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
                rest = [w.lower() for w in RE_TOK.findall(mt[m.end():])]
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
    r")"
    r"|\b((?:is|are|was|were|works|work|acts|act|behaves|behave|feels|feel|reads|read|functions|operates|"
    r"runs|sits|plays|looks)\s+(?:a\s+(?:bit|lot)\s+)?like\s+(?:a|an)\s+[\w'-]+)"
    r"|\b((?:is|are|was|were|became|becomes)\s+(?:the|a|an)\s+(?:" + ANALOGY_HEADS + r")\s+of)\b", re.I)


@detector(("L-ANALOGY", "lexicon",
           "An analogy marker: 'think of X as', 'imagine a', 'picture a', 'X is like a', 'works like a', "
           "or 'X is the Swiss army knife (duct tape, backbone, glue, north star and kin) of Y'. "
           "Candidate, since an analogy can teach, though generated prose reaches for one by reflex."))
def d_analogy(ctx):
    sev = ctx.severity("L-ANALOGY", "candidate")
    for u in ctx.units:
        if u.kind == "heading":
            continue
        for m in RE_ANALOGY.finditer(ctx.m(u)):
            g = next(i for i in (1, 2, 3) if m.group(i))
            yield ctx.hit("L-ANALOGY", sev, u.start + m.start(g), u.start + m.end(g),
                          "analogy marker '%s'" % " ".join(m.group(g).split()),
                          "describe the mechanism directly unless the comparison really teaches")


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
           "own ('Sound familiar?', 'Too good to be true?', 'Why?'). Candidate."))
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


# Personification of a thing as owner of a human trait -----------------

RE_TRAIT = re.compile(
    r"\b((?:has|had|have|having|with|gets|got|develops|developed)\s+(?:a\s+|an\s+)?(?:(?:short|quick|bad|foul|"
    r"nasty|fiery|hot|vicious|terrible|famous)\s+temper|temper(?:s)?|(?:long|short|good|bad|selective|elephant's|"
    r"perfect|terrible)\s+memory|mind\s+of\s+(?:its|their)\s+own|(?:big|fragile|bruised)\s+ego|conscience|"
    r"sense\s+of\s+humou?r|heart\s+of\s+gold|(?:an\s+)?attitude(?:\s+problem)?|(?:short|long|little)\s+attention\s+"
    r"span|(?:no|little|infinite|endless)\s+patience|moods?|opinions\s+about|a\s+soul|feelings)"
    r"|(?:its|their)\s+(?:short\s+|quick\s+|famous\s+|legendary\s+)?(?:temper|moods?|feelings|ego|conscience|"
    r"patience|attention\s+span|stubbornness|pride|personality|sense\s+of\s+humou?r))\b", re.I)


def trait_hits(ctx, u):
    """Spans where a thing owns a human trait: 'the router has a short temper', 'its moods'."""
    mt = ctx.m(u)
    out = []
    for m in RE_TRAIT.finditer(mt):
        phrase = m.group(1).lower()
        if phrase.startswith(("its ", "their ")):
            if phrase.startswith("their ") and not re.search(r"\b(?:it|they)\b", mt[:m.start()], re.I):
                subj, _ = _subject_before(mt[:m.start()], ctx.lex)
                if subj is None or is_person(subj, ctx.persons):
                    continue
            out.append((m.start(1), m.end(1), "its"))
            continue
        before = mt[:m.start(1)]
        if phrase.startswith("with "):
            prev = RE_TOK.findall(before)
            subj = prev[-1] if prev else None
        else:
            subj, prefix = _subject_before(before, ctx.lex)
        if subj is None or subj.lower() in DETS or subj.lower() in STOP and subj.lower() not in ("it", "this", "that"):
            continue
        if is_person(subj, ctx.persons):
            continue
        out.append((m.start(1), m.end(1), subj))
    return out


# Voice rules ---------------------------------------------------------

def _rule_flags(flags):
    f = 0
    for c in flags or "":
        f |= {"i": re.I, "m": re.M, "s": re.S, "x": re.X}.get(c, 0)
    return f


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
        quoted = [(u.start, u.end) for u in doc.units if u.kind == "blockquote"]
        for p in pats:
            try:
                rx = re.compile(p["regex"], _rule_flags(p.get("flags")))
            except (re.error, KeyError, TypeError):
                continue
            for a, b in regions:
                text = doc.masked[a:b]
                ms = [m for m in rx.finditer(text) if m.end() > m.start()
                      and not any(qa <= a + m.start() < qb for qa, qb in quoted)]
                if kind in ("ban", "prefer"):
                    for m in ms:
                        h = Hit("V-RULE", sev, a + m.start(), a + m.end(), r.get("title", r["id"]),
                                fix, r["id"])
                        yield h
                elif kind == "require" and not ms:
                    e = min(b, a + 200)
                    yield Hit("V-RULE", sev, a, e, "%s (required form missing)" % r.get("title", r["id"]),
                              fix, r["id"], True)


def run_detectors(ctx, only=None):
    hits = []
    for codes, f in FUNCS:
        if only and not any(_wanted(c, only) for c in codes):
            continue
        for h in f(ctx):
            if only and not _wanted(h.code, only):
                continue
            hits.append(h)
    return hits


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
