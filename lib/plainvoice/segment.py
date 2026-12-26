"""Markdown-aware segmentation into units and sentences.

Before anything else the text is normalized for matching. Every offset
maps back to the file through Doc.to_orig, so an excerpt is always a literal
piece of the file:

- A run of more than MAX_SPACE_RUN whitespace characters inside a line reads
  as one space. At the start of a line it keeps its first MAX_SPACE_RUN
  characters, which is still deep enough to be an indent. No pattern can
  spend more than that on a run of blanks.
- Zero-width characters that join or hyphenate inside a word (soft hyphen,
  word joiner, zero-width joiner and non-joiner, byte order mark) are
  dropped, so 'seam<SHY>less' reads as one word. A zero-width space marks a
  word break (UAX #29), so it reads as a space.

The segmenter then keeps four views of the normalized text. All four have the
same length, so an offset in one is the same offset in the others.

source  the normalized text
struct  block markers (heading hashes, list bullets, quote markers, table
        edge pipes) and skipped regions blanked to spaces, inline markup kept
floor   struct with comments and inline markup blanked, code spans and URLs
        replaced by placeholder characters
masked  floor with every token longer than MAX_TOKEN replaced by the code
        placeholder. The punctuation around such a token stays, so a period
        after it still ends a sentence. A run of CJK characters is never one
        token, since each character counts as a word.

The floor rules read floor, so a long token hides nothing from them. Every
other detector reads masked, so nothing can fire inside code, a URL or a
pasted blob. No prose pattern ever meets a token longer than MAX_TOKEN.
Unit text comes from struct, so it stays a literal piece of the draft (with
the normalization above). A unit longer than MAX_UNIT is too long to read as
prose; the detectors leave it to the floor and report it once (U-TOOLONG).
"""

import bisect
import re
from dataclasses import dataclass, field

CODE_CH = "\ue000"
URL_CH = "\ue001"
PLACEHOLDERS = CODE_CH + URL_CH

# Inside a pv worker (see bound) this is an int array shared with the watching process. Index 0 holds the
# line the reader is on, so a read that runs out of time can be named by its line.
PROGRESS = None

# Normalization for matching (see the module docstring).
MAX_SPACE_RUN = 200
_INLINE_SPACE = " \t\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000\x0b\x0c"
_JOINERS = "\u00ad\u200c\u200d\u2060\ufeff"
RE_NORMALIZE = re.compile("(?<![" + _INLINE_SPACE + "])[" + _INLINE_SPACE + "]{%d,}|[" % (MAX_SPACE_RUN + 1)
                          + _JOINERS + "]+|\u200b")
# Han, kana, bopomofo, Hangul, CJK punctuation and fullwidth forms. Each character is a word.
CJK = ("\u2e80-\u2fdf\u3001-\u303f\u3040-\u30ff\u3100-\u312f\u3130-\u318f\u31a0-\u31ff"
       "\u3200-\u32ff\u3300-\u33ff\u3400-\u4dbf\u4e00-\u9fff\ua960-\ua97f\uac00-\ud7af"
       "\uf900-\ufaff\ufe30-\ufe4f\uff00-\uffef\U00020000-\U0003134f")
# A token is a run of characters other than spaces, placeholders and CJK.
MAX_TOKEN = 200
_TOKEN_CH = "[^\\s" + PLACEHOLDERS + CJK + "]"
RE_LONG_RUN = re.compile("(?<!" + _TOKEN_CH + ")" + _TOKEN_CH + "{%d,}" % (MAX_TOKEN + 1))
TOKEN_OPENERS = "([{<\"'\u201c\u2018"
TOKEN_CLOSERS = ".,;:!?)]}>\"'\u201d\u2019\u2026"
# A unit longer than this is not read as prose (see detect.U-TOOLONG).
MAX_UNIT = 20000
RE_WORD_PIECE = re.compile("[" + CJK + "]|[^\\s" + CJK + "]+")
RE_ANY_CJK = re.compile("[" + CJK + "]")
# A run of RE_WORD_PIECE that holds a letter, a digit or a placeholder. The lookbehind starts it only where a
# run starts, so a run with none of them is read once.
RE_COUNTED_RUN = re.compile("(?<![^\\s" + CJK + "])[^\\s" + CJK + "]*?(?:(?![" + CJK + "])[^\\W_]|[\ue000\ue001])"
                            "[^\\s" + CJK + "]*")

UNIT_KINDS = ("heading", "sentence", "list-item", "table-cell", "caption",
              "blockquote", "code-lead-in")
PROSE_BLOCKS = ("paragraph", "heading", "list-item", "table", "blockquote", "caption")

ABBREV = {
    "e.g", "i.e", "vs", "cf", "mr", "mrs", "ms", "dr", "prof", "st", "approx", "fig",
    "figs", "eq", "eqs", "ref", "refs", "vol", "vols", "ch", "sec", "pp", "jr", "sr",
    "esp", "resp", "incl", "ca", "viz", "al", "dept", "lt", "sgt", "gen", "rev", "op", "mt", "ft",
}
# Times end a sentence when a capital follows: "We met at 9 a.m. The build was green."
TIME_ABBREV = {"a.m", "p.m"}
# Lowercase names that can open a sentence: "We use it daily. npm handles the rest."
LOWER_STARTS = {"npm", "pnpm", "iOS", "iPadOS", "macOS", "watchOS", "tvOS", "visionOS", "iPhone", "iPad",
                "eBay", "git", "jq", "yarn", "kubectl", "pip", "cargo", "nginx", "systemd", "zsh", "vim"}
# HTML blocks whose content is skipped up to the next blank line (CommonMark type 6),
# and the raw ones skipped up to their closing tag (type 1).
HTML_BLOCK_TAGS = {"address", "article", "aside", "blockquote", "body", "center", "details", "dialog", "dd",
                   "div", "dl", "dt", "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3",
                   "h4", "h5", "h6", "header", "hr", "html", "iframe", "legend", "li", "main", "menu", "nav",
                   "ol", "p", "section", "summary", "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul"}
HTML_RAW_TAGS = {"pre", "script", "style", "textarea"}
RE_HTML_BLOCK_OPEN = re.compile(r"^ {0,3}</?([A-Za-z][\w-]*)(?=[\s/>]|$)")
# These only abbreviate when a number follows, as in "No. 5" or "p. 12".
ABBREV_BEFORE_DIGIT = {"no", "nos", "nr", "p", "art", "para", "ex", "v", "ver"}

# Whitespace after a quote marker belongs to that marker, so no two runs of [ \t]* sit side by side to
# backtrack against each other on a long indent.
RE_FENCE_OPEN = re.compile(r"^[ \t]*(?:>[ \t]*)*(`{3,}|~{3,})(.*)$")
RE_FENCE_CLOSE = re.compile(r"^[ \t]*(?:>[ \t]*)*(`{3,}|~{3,})[ \t]*$")
RE_ATX = re.compile(r"^( {0,3})(#{1,6})(?=[ \t]|$)")
RE_SETEXT = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
RE_HR = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
RE_LIST = re.compile(r"^([ \t]*)([-*+]|\d{1,9}[.)])([ \t]+(?:\[[ xX]\][ \t]+)?|[ \t]*$)")
RE_QUOTE = re.compile(r"^[ \t]{0,3}(?:>[ \t]?)+")
_SEP_CELL = r":?-+:?[ \t]*"
RE_TABLE_SEP = re.compile(
    r"^[ \t]*(?:\|[ \t]*)?" + _SEP_CELL + r"(?:\|[ \t]*" + _SEP_CELL + r")+(?:\|[ \t]*)?$"
    r"|^[ \t]*\|[ \t]*" + _SEP_CELL + r"\|[ \t]*$")
# The attribute part never takes the slash of '/>', so a self-closing tag has one parse and a line of
# them cannot backtrack exponentially.
_TAG = r"</?[A-Za-z][\w:-]*(?:\s(?:[^<>/\n]|/(?!>))*)?/?>"
RE_HTML_LINE = re.compile(r"^[ \t]*(?:" + _TAG + r"[ \t]*)+$")
RE_LINKDEF = re.compile(r"^ {0,3}\[(?!\^)[^\]]+\]:[ \t]+\S")
RE_FOOTDEF = re.compile(r"^ {0,3}\[\^[^\]]+\]:[ \t]*")
RE_IMAGE_ONLY = re.compile(r"^\s*\[?!\[([^\]]*)\]\([^)]*\)(?:\]\([^)]*\))?\s*$")
RE_CAPTION_LEAD = re.compile(
    r"^\s*[*_]*(?:Figure|Fig\.|Table|Image|Diagram|Screenshot|Chart|Listing|Source)\s*\d*[.:]")
RE_EMPH_LINE = re.compile(r"^\s*([*_])[^*_\s].*\1\s*$")

RE_TICKS = re.compile(r"`+")
# The link body stops at the next '<', so an unclosed autolink is read once in all, never once per '<'.
RE_AUTOLINK = re.compile(r"<(?:https?|ftp|mailto):[^<>\s]+>|<[\w.+-]+@[\w-]+(?:\.[\w-]+)+>")
# Link text and nested brackets are bounded, so an unclosed '[' cannot make the scan quadratic. The
# destination stops at the next bracket, so it never runs into the next link. The blanks before it
# and the destination itself are atomic (a lookahead and a backreference), so a failed link is
# given up at once instead of retried at every shorter length.
RE_LINK = re.compile(
    r"(!?\[)((?:[^\[\]\n]|\[[^\[\]\n]{0,200}\]){0,500})(\]\((?=(\s*))\4<?(?=([^)\s>\[\]]{0,2000}))\5>?"
    r"(?:\s+(?:\"[^\"\n]{0,500}\"|'[^'\n]{0,500}'))?\s*\))")
RE_REFLINK = re.compile(r"(!?\[)((?:[^\[\]\n])+)(\]\[[^\]\n]*\])")
RE_FOOTREF = re.compile(r"\[\^[^\[\]\s]+\]")
RE_URL = re.compile(r"(?<![\w/@.])(?:https?://|ftp://|www\.)[^\s<>\[\]\"'`]+")
RE_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
RE_DOMAIN = re.compile(
    r"(?<![\w@./-])(?:[A-Za-z0-9-]+\.)+(?:com|org|net|io|dev|ai|app|co|cz|sk|de|uk|eu|us|gov|"
    r"edu|info|me|sh|so|tv|xyz|cloud|tech|site)(?![\w-])(?:/[^\s<>()\[\]\"'`]*)?")
RE_HTML_TAG = re.compile(_TAG)
RE_ESCAPE = re.compile(r"\\(?=[!-/:-@\[-`{-~])")
RE_EMPH = re.compile(r"\*{1,3}(?=\S)|(?<=\S)\*{1,3}|~~(?=\S)|(?<=\S)~~"
                     r"|(?<![\w\\])_{1,3}(?=\S)|(?<=\S)_{1,3}(?![\w])")
RE_BOUND = re.compile(r"(?<![.?!\u2026])([.?!\u2026]+)([\"')\]]*)(\s+)")
RE_WS = re.compile(r"\s+")
RE_COMMENT = re.compile(r"<!--.*?(?:-->|\Z)", re.S)
RE_ATX_TAIL = re.compile(r"(?<![ \t])(?:[ \t]+#+)?[ \t]*$")
RE_HTML_CLOSE = re.compile(r"</([A-Za-z][\w-]*)\s*>")
RE_LOWER_DOTTED = re.compile(r"(?:[a-z]\.)+[a-z]")
RE_ONE_CAP = re.compile(r"[A-Z]")
RE_CAP_DOT_SPACE = re.compile(r"[A-Z]\.\s")
RE_CAP_DOT = re.compile(r"[A-Z]\.")
RE_CODE_WORD = re.compile(r"[\w.+-]+")
RE_FIND_SEP = r"(?:[ \t]*\n[ \t>]*|[ \t]+)"


@dataclass
class Unit:
    n: int
    kind: str
    line: int
    end_line: int
    para: int
    text: str
    start: int
    end: int
    words: int
    block: int

    def to_dict(self):
        return {"n": self.n, "kind": self.kind, "line": self.line,
                "end_line": self.end_line, "para": self.para, "text": self.text,
                "words": self.words}


@dataclass
class Block:
    kind: str
    lines: list = field(default_factory=list)  # (lineno, content_start, content_end)
    para: int = 0
    raw_start: int = -1  # list items: offset of the bullet on the first line
    units: list = field(default_factory=list)
    alt: tuple = None  # span of the alt text in an image paragraph

    @property
    def start(self):
        return self.lines[0][1] if self.lines else 0

    @property
    def end(self):
        return self.lines[-1][2] if self.lines else 0

    @property
    def line(self):
        return self.lines[0][0] if self.lines else 0

    @property
    def end_line(self):
        return self.lines[-1][0] if self.lines else 0


class Doc:
    """A segmented document. Units are in reading order.

    Every offset is into the normalized text (source). to_orig and
    to_orig_end map one back to the text as given (original).
    """

    def __init__(self, source, original=None, offset_map=None):
        self.source = source
        self.original = source if original is None else original
        # (normalized offset, original offset) at each point where the two drift apart.
        self._map_norm = [p for p, _ in offset_map] if offset_map else [0]
        self._map_orig = [q for _, q in offset_map] if offset_map else [0]
        self.struct = ""
        self.floor = ""
        self.masked = ""
        self.units = []
        self.blocks = []
        self.line_starts = []
        self.comments = []      # (start, end) of HTML comments
        self.url_spans = []     # (start, end) of masked URLs
        self.front_matter = None
        self.warnings = []      # problems the reader should hear about, such as an unclosed fence

    def line_of(self, offset):
        return bisect.bisect_right(self.line_starts, offset)

    @property
    def normalized(self):
        return self.source is not self.original and self.source != self.original

    def to_orig(self, i):
        """The offset in the original text of normalized offset i (a start)."""
        k = bisect.bisect_right(self._map_norm, i) - 1
        return self._map_orig[k] + (i - self._map_norm[k])

    def to_orig_end(self, e):
        """The original offset that ends a span ending at normalized offset e."""
        return self.to_orig(e - 1) + 1 if e > 0 else 0

    def m(self, unit):
        return self.masked[unit.start:unit.end]

    def prose_units(self):
        """Units detectors may read. Quoted blocks are someone else's words."""
        return [u for u in self.units if u.kind != "blockquote"]

    def sentences(self):
        return [u for u in self.units if u.kind == "sentence"]

    def word_count(self):
        return sum(u.words for u in self.prose_units())

    def flow(self):
        """Sentence-like units with a flag for a structural break before each.

        A break is anything other than plain paragraph text between two units:
        a heading, list, table, code block, rule or quote. Blank lines between
        paragraphs do not break the flow. A list item holding several sentences
        is its own short flow.
        """
        out = []
        broken = True
        for b in self.blocks:
            if b.kind == "paragraph":
                for u in b.units:
                    if u.kind == "sentence":
                        out.append((u, broken))
                        broken = False
                    else:
                        broken = True
            elif b.kind == "list-item" and len(b.units) > 1:
                first = True
                for u in b.units:
                    out.append((u, True if first else False))
                    first = False
                broken = True
            else:
                broken = True
        return out


def count_words(text):
    """Words in text. A CJK character is one word. So is a run of code or URL placeholders.

    A word is a piece of RE_WORD_PIECE that is one CJK character or holds a
    letter, a digit or a placeholder, counted by two regex scans.
    """
    return len(RE_ANY_CJK.findall(text)) + len(RE_COUNTED_RUN.findall(text))


def normalize_ws(text):
    return RE_WS.sub(" ", text).strip()


def normalize(text):
    """The text as the detectors match it, with the map back to the original.

    Returns (normalized, offset_map). offset_map lists (normalized offset,
    original offset) pairs from (0, 0) on, one after every change.
    """
    out = []
    pairs = [(0, 0)]
    pos = 0
    npos = 0
    for m in RE_NORMALIZE.finditer(text):
        a, b = m.start(), m.end()
        out.append(text[pos:a])
        npos += a - pos
        run = m.group(0)
        if run == "\u200b":
            repl = " "
        elif run[0] in _JOINERS:
            repl = ""
        elif a == 0 or text[a - 1] == "\n":
            repl = run[:MAX_SPACE_RUN]
        else:
            repl = " "
        out.append(repl)
        npos += len(repl)
        pos = b
        if len(repl) != b - a:
            pairs.append((npos, b))
    out.append(text[pos:])
    return "".join(out), pairs


def _split_lines(text):
    out = []
    pos = 0
    for raw in text.split("\n"):
        end = pos + len(raw)
        body_end = end - 1 if raw.endswith("\r") else end
        out.append((pos, body_end))
        pos = end + 1
    return out


def _blank(chars, a, b):
    for i in range(a, b):
        if chars[i] not in "\n\r":
            chars[i] = " "


def _sub_same_len(regex, s, repl):
    """Apply regex replacements that keep the string length unchanged."""
    def fix(m):
        r = repl(m)
        assert len(r) == len(m.group(0))
        return r
    return regex.sub(fix, s)


def _paren_pairs(s):
    pairs = []
    stack = []
    for i, c in enumerate(s):
        if c == "(":
            stack.append(i)
        elif c == ")" and stack:
            pairs.append((stack.pop(), i))
    return pairs


def _quote_spans(s):
    pos = [i for i, c in enumerate(s) if c == '"']
    return [(pos[i], pos[i + 1]) for i in range(0, len(pos) - 1, 2)]


def _inside(p, spans):
    return any(a < p <= b for a, b in spans)


class _Cover:
    """Answers whether an offset lies inside any of a set of (open, close] spans, in log time."""

    def __init__(self, spans):
        n = 0
        events = []
        for a, b in spans:
            events.append((a + 1, 1))
            events.append((b + 1, -1))
        events.sort()
        self.pos, self.depth = [], []
        for x, d in events:
            n += d
            if self.pos and self.pos[-1] == x:
                self.depth[-1] = n
            else:
                self.pos.append(x)
                self.depth.append(n)

    def __contains__(self, p):
        i = bisect.bisect_right(self.pos, p) - 1
        return i >= 0 and self.depth[i] > 0


def _word_before(region, end):
    """The start of the run of non-space characters that ends at end."""
    k = end
    while k > 0 and not region[k - 1].isspace():
        k -= 1
    return k


def _guarded(region, punct_idx, next_idx):
    """True when a single period at punct_idx ends an abbreviation or initial."""
    k = _word_before(region, punct_idx)
    if k == punct_idx:
        return False
    t = region[k:punct_idx].lstrip("(\"'[")
    tl = t.lower()
    if tl in TIME_ABBREV:
        return not region[next_idx:next_idx + 1].isupper()
    if tl in ABBREV:
        return True
    if tl in ABBREV_BEFORE_DIGIT and region[next_idx].isdigit():
        return True
    if RE_LOWER_DOTTED.fullmatch(tl):
        return True
    if RE_ONE_CAP.fullmatch(t):
        if RE_CAP_DOT_SPACE.match(region, next_idx, next_idx + 3):
            return True
        j = k
        while j > 0 and region[j - 1].isspace():
            j -= 1
        if j == k or j == 0:
            return True
        p = region[_word_before(region, j):j].lstrip("(\"'[")
        if p[:1].isupper() or RE_CAP_DOT.fullmatch(p):
            return True
    return False


def _ends_sentence(s, a, b):
    """True when s[a:b] ends with sentence punctuation, perhaps followed by quotes."""
    k = b
    while k > a and s[k - 1] in "\"'":
        k -= 1
    return k > a and s[k - 1] in ".?!\u2026"


def _closes(text, tag):
    """True when text holds a closing tag for tag."""
    return any(m.group(1).lower() == tag for m in RE_HTML_CLOSE.finditer(text))


def _bracket_pairs(s):
    pairs = []
    stack = []
    for i, c in enumerate(s):
        if c == "[":
            stack.append(i)
        elif c == "]" and stack:
            pairs.append((stack.pop(), i))
    return pairs


RE_START_WORD = re.compile(r"[\w.+-]+")


RE_FIRST_WORD = re.compile(r"\S*")
CLOSERS = "\"')]*_~\u201d\u2019"


def line_ends_split(source, line_starts, lines):
    """True when a line end inside this block ends a sentence whatever the next line starts with.

    lines are the block's (line number, content start, content end). A
    block whose lines were wrapped to one width keeps a line end as a
    space, so 'brackets, etc.' at the end of a line stays in the sentence
    that goes on below it. Wrapped means each line but the last is as full
    as the next line's first word allows, measured against the longest line,
    which is what every greedy wrapper leaves. A block written one sentence
    per line splits there: every line but the last ends in sentence
    punctuation (at least two such lines), or the lines are not wrapped and
    most of them end that way.
    """
    if len(lines) < 2:
        return False
    rows = [(ce - line_starts[ln - 1], cs, ce) for ln, cs, ce in lines]
    width = max(n for n, _, _ in rows)
    body = rows[:-1]
    ends = 0
    for _, cs, ce in body:
        k = ce
        while k > cs and source[k - 1] in CLOSERS:
            k -= 1
        if k > cs and source[k - 1] in ".?!\u2026":
            ends += 1
    if ends == len(body) >= 2:
        return True
    for i, (n, _, _) in enumerate(body):
        _, ncs, nce = rows[i + 1]
        if n + 1 + RE_FIRST_WORD.match(source, ncs, nce).end() - ncs <= width:
            return ends * 2 > len(body)
    return False


def _sentence_spans(masked, struct, a, b, lower_starts=None, line_ends=False):
    """Split masked[a:b] into sentence spans, returned as absolute offsets.

    lower_starts holds the words that may open a sentence in lowercase (npm,
    iOS and names the draft writes as code spans). line_ends (see
    line_ends_split) makes punctuation at the end of a line end the sentence
    whatever the next line starts with; otherwise a line end is a space.
    """
    region = masked[a:b]
    parens = _paren_pairs(region)
    closing = {o: c for o, c in parens}
    covered = _Cover(parens + _quote_spans(region) + _bracket_pairs(region))
    starts = LOWER_STARTS if lower_starts is None else lower_starts
    cuts = []
    for m in RE_BOUND.finditer(region):
        nxt = m.end()
        if nxt >= len(region):
            continue
        ch = region[nxt]
        word = RE_START_WORD.match(region, nxt)
        lower_ok = bool(word) and word.group(0).rstrip(".") in starts
        line_end = line_ends and "\n" in m.group(3)
        if not (line_end or ch.isupper() or ch.isdigit() or ch in "\"'([" or ch in PLACEHOLDERS or lower_ok):
            continue
        p = m.end(2)
        if p in covered:
            continue
        if m.group(1) == "." and _guarded(region, m.start(1), nxt):
            continue
        if ch == "(":
            close = closing.get(nxt)
            if close is not None and _ends_sentence(region, nxt + 1, close):
                # A whole sentence in parentheses stays with the sentence it follows.
                continue
        cuts.append(p)
    spans = []
    prev = 0
    for c in cuts + [len(region)]:
        s, e = a + prev, a + c
        # Emphasis markers right after the punctuation belong to this sentence.
        while c != len(region) and e < b and struct[e] in "*_~" and masked[e] == " ":
            e += 1
        prev = e - a
        while s < e and struct[s].isspace():
            s += 1
        t = e
        while t > s and struct[t - 1].isspace():
            t -= 1
        if t > s and count_words(masked[s:t]) > 0:
            spans.append((s, t))
    return spans


def segment(text):
    """Segment markdown text into a Doc."""
    source, offset_map = normalize(text)
    doc = Doc(source, text, offset_map)
    lines = _split_lines(source)
    doc.line_starts = [ls for ls, _ in lines]
    struct = list(source)
    n = len(lines)
    is_code = [False] * n
    code_open = [False] * n

    # Front matter.
    if n and source[lines[0][0]:lines[0][1]].strip() in ("---", "+++"):
        delim = source[lines[0][0]:lines[0][1]].strip()
        for j in range(1, n):
            t = source[lines[j][0]:lines[j][1]].strip()
            if t == delim or (delim == "---" and t == "..."):
                doc.front_matter = (lines[0][0], lines[j][1])
                for k in range(0, j + 1):
                    is_code[k] = True
                _blank(struct, lines[0][0], lines[j][1])
                break

    # Fenced code.
    fence = None
    fence_line = None
    for i in range(n):
        if PROGRESS is not None:
            PROGRESS[0] = i + 1
        if doc.front_matter and lines[i][1] <= doc.front_matter[1]:
            continue
        text = source[lines[i][0]:lines[i][1]]
        if fence is None:
            m = RE_FENCE_OPEN.match(text) if ("```" in text or "~~~" in text) else None
            if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
                fence = m.group(1)
                is_code[i] = True
                code_open[i] = True
        else:
            is_code[i] = True
            close = RE_FENCE_CLOSE.match(text)
            if close and close.group(1)[0] == fence[0] and len(close.group(1)) >= len(fence):
                fence = None
                fence_line = None
            continue
        if fence is not None:
            fence_line = i + 1
    if fence is not None:
        doc.warnings.append("unclosed code fence opened on line %d; everything after it is read as code"
                            % fence_line)
    for i in range(n):
        if is_code[i]:
            _blank(struct, lines[i][0], lines[i][1])

    masked = list(struct)
    # HTML comments, only outside code.
    flat = "".join(masked)
    for m in RE_COMMENT.finditer(flat):
        doc.comments.append((m.start(), m.end()))
        _blank(masked, m.start(), m.end())

    # Block structure.
    blocks = []
    cur = None
    prev_blank = True
    list_indent = None
    in_indented = False
    html_until = None   # "" skips to the next blank line, a tag name skips to its closing tag

    def close():
        nonlocal cur
        if cur is not None:
            blocks.append(cur)
        cur = None

    def content(i, cs):
        ls, le = lines[i]
        ce = le
        while ce > cs and masked[ce - 1] in " \t\r":
            ce -= 1
        _blank(masked, ls, cs)
        _blank(struct, ls, cs)
        _blank(masked, ce, le)
        _blank(struct, ce, le)
        return (i + 1, cs, ce)

    def skip_line(i, kind):
        close()
        ls, le = lines[i]
        _blank(masked, ls, le)
        _blank(struct, ls, le)
        blocks.append(Block(kind, [(i + 1, ls, ls)]))

    for i in range(n):
        if PROGRESS is not None:
            PROGRESS[0] = i + 1
        ls, le = lines[i]
        if is_code[i]:
            if code_open[i]:
                close()
                blocks.append(Block("code", [(i + 1, ls, ls)]))
            prev_blank = False
            in_indented = False
            continue
        text = "".join(masked[ls:le])
        if not text.strip():
            if cur is not None and cur.kind != "code":
                close()
            if html_until == "":
                html_until = None
            prev_blank = True
            continue
        indent = len(text) - len(text.lstrip(" \t"))
        lead = text.lstrip(" \t")

        if in_indented and (indent >= 4 or text.startswith("\t")):
            _blank(masked, ls, le)
            _blank(struct, ls, le)
            prev_blank = False
            continue
        in_indented = False

        if cur is not None and cur.kind == "table":
            if "|" in text:
                if RE_TABLE_SEP.match(text):
                    _blank(masked, ls, le)
                    _blank(struct, ls, le)
                else:
                    cur.lines.append(_table_row(i, lines, masked, struct))
                prev_blank = False
                continue
            close()

        if html_until is not None:
            _blank(masked, ls, le)
            _blank(struct, ls, le)
            if html_until and _closes(text, html_until):
                html_until = None
            prev_blank = False
            continue
        # Every block marker tested below opens with a character other than a letter, so a line that
        # starts with a letter skips those tests.
        marker = not lead[:1].isalpha()
        hm = RE_HTML_BLOCK_OPEN.match(text) if marker and (cur is None or cur.kind != "paragraph") else None
        if hm and (hm.group(1).lower() in HTML_BLOCK_TAGS or hm.group(1).lower() in HTML_RAW_TAGS):
            tag = hm.group(1).lower()
            skip_line(i, "html")
            if tag in HTML_RAW_TAGS:
                if not _closes(text, tag):
                    html_until = tag
            else:
                html_until = ""
            prev_blank = False
            continue
        if marker and RE_HTML_LINE.match(text):
            skip_line(i, "html")
            prev_blank = False
            continue
        if marker and RE_LINKDEF.match(text):
            skip_line(i, "html")
            prev_blank = False
            continue
        if marker and cur is not None and cur.kind == "paragraph" and RE_SETEXT.match(text):
            cur.kind = "heading"
            _blank(masked, ls, le)
            _blank(struct, ls, le)
            close()
            prev_blank = False
            continue
        if marker and RE_HR.match(text):
            skip_line(i, "break")
            prev_blank = False
            continue
        m = RE_ATX.match(text) if marker else None
        if m:
            close()
            cs = ls + m.end()
            body = "".join(masked[cs:le])
            tail = RE_ATX_TAIL.search(body)
            ce = cs + tail.start() if tail else le
            while cs < ce and masked[cs] in " \t":
                cs += 1
            rec = content(i, cs)
            rec = (rec[0], cs, max(cs, ce))
            _blank(masked, ce, le)
            _blank(struct, ce, le)
            blocks.append(Block("heading", [rec]))
            prev_blank = False
            continue
        m = RE_QUOTE.match(text) if marker else None
        if m:
            if cur is None or cur.kind != "blockquote":
                close()
                cur = Block("blockquote")
            cs = ls + m.end()
            cur.lines.append(content(i, cs))
            prev_blank = False
            continue
        if "|" in text and ((lead.startswith("|") and text.count("|") >= 2) or RE_TABLE_SEP.match(
                "".join(masked[lines[i + 1][0]:lines[i + 1][1]]) if i + 1 < n and not is_code[i + 1] else "")):
            close()
            cur = Block("table")
            cur.lines.append(_table_row(i, lines, masked, struct))
            prev_blank = False
            continue
        m = RE_LIST.match(text) if marker else None
        if m:
            close()
            cur = Block("list-item")
            cur.raw_start = ls + len(m.group(1))
            list_indent = len(m.group(1)) + len(m.group(2)) + len(m.group(3) or " ")
            cs = ls + m.end()
            if cs > le:
                cs = le
            cur.lines.append(content(i, cs))
            prev_blank = False
            continue
        if prev_blank and (indent >= 4 or text.startswith("\t")) and (
                list_indent is None or indent >= list_indent + 4):
            close()
            blocks.append(Block("code", [(i + 1, ls, ls)]))
            _blank(masked, ls, le)
            _blank(struct, ls, le)
            in_indented = True
            prev_blank = False
            continue
        if cur is not None:
            cur.lines.append(content(i, ls + indent))
            prev_blank = False
            continue
        if prev_blank and list_indent is not None and indent >= 2:
            cur = Block("list-item")
            cur.lines.append(content(i, ls + indent))
            prev_blank = False
            continue
        if indent < 2:
            list_indent = None
        cur = Block("paragraph")
        fm = RE_FOOTDEF.match(text)
        cs = ls + (fm.end() if fm else indent)
        cur.lines.append(content(i, cs))
        prev_blank = False
    close()

    # Inline masking, block by block.
    for b in blocks:
        if b.kind in ("code", "html", "break") or not b.lines:
            continue
        a, e = b.start, b.end
        if PROGRESS is not None:
            PROGRESS[0] = b.lines[0][0]
        seg = "".join(masked[a:e])
        seg = _mask_inline(seg, a, doc)
        masked[a:e] = list(seg)

    doc.struct = "".join(struct)
    doc.floor = "".join(masked)
    doc.masked = mask_long_tokens(doc.floor)

    # Captions and image paragraphs.
    prev_prose = None
    for b in blocks:
        if b.kind == "paragraph":
            raw = doc.struct[b.start:b.end]
            mi = RE_IMAGE_ONLY.match(raw)
            if mi:
                b.kind = "caption"
                alt_s = b.start + mi.start(1)
                alt_e = b.start + mi.end(1)
                b.alt = (alt_s, alt_e) if mi.group(1).strip() else None
            elif RE_CAPTION_LEAD.match(raw) or (
                    prev_prose is not None and prev_prose.kind in ("caption", "table")
                    and len(b.lines) == 1 and RE_EMPH_LINE.match(raw)):
                b.kind = "caption"
        if b.kind in PROSE_BLOCKS:
            prev_prose = b
        elif b.kind != "break":
            prev_prose = None

    # Units. Words the draft writes as code spans may open a sentence in lowercase.
    lower = set(LOWER_STARTS)
    for _, _, cs, ce in code_spans(source):
        w = source[cs:ce].strip()
        if RE_CODE_WORD.fullmatch(w):
            lower.add(w)
    para = 0
    units = []
    for bi, b in enumerate(blocks):
        if b.kind not in PROSE_BLOCKS:
            continue
        para += 1
        b.para = para
        if PROGRESS is not None and b.lines:
            PROGRESS[0] = b.lines[0][0]
        spans = []
        if b.kind == "heading":
            kind = "heading"
            s, e = b.start, b.end
            if e > s and count_words(doc.masked[s:e]):
                spans = [(s, e)]
        elif b.kind == "table":
            kind = "table-cell"
            for _, cs, ce in b.lines:
                for c0, c1 in _table_cells(doc.masked, doc.struct, cs, ce):
                    spans.extend(_sentence_spans(doc.masked, doc.struct, c0, c1, lower))
        elif b.kind == "caption":
            kind = "caption"
            if b.alt:
                spans = [b.alt]
            elif b.alt is None and not RE_IMAGE_ONLY.match(doc.struct[b.start:b.end]):
                spans = [(b.start, b.end)] if count_words(doc.masked[b.start:b.end]) else []
        else:
            kind = {"paragraph": "sentence", "list-item": "list-item",
                    "blockquote": "blockquote"}[b.kind]
            spans = _sentence_spans(doc.masked, doc.struct, b.start, b.end, lower,
                                    line_ends_split(source, doc.line_starts, b.lines))
        for s, e in spans:
            u = Unit(n=len(units) + 1, kind=kind, line=doc.line_of(s),
                     end_line=doc.line_of(max(s, e - 1)), para=para,
                     text=normalize_ws(doc.struct[s:e]), start=s, end=e,
                     words=count_words(doc.masked[s:e]), block=bi)
            units.append(u)
            b.units.append(u)

    # The last sentence of a paragraph directly above a code block introduces it when it ends with a colon.
    for bi, b in enumerate(blocks):
        if b.kind == "code" and bi > 0:
            p = blocks[bi - 1]
            if p.kind == "paragraph" and p.units and p.units[-1].kind == "sentence":
                last = p.units[-1]
                if last.text.rstrip("*_ ").endswith(":"):
                    last.kind = "code-lead-in"

    doc.blocks = blocks
    doc.units = units
    return doc


def _table_cells(masked, struct, cs, ce):
    """Cell spans of one table row, split on pipes outside code spans that are not escaped."""
    cells = []
    start = cs
    for k in range(cs, ce + 1):
        if k == ce or (masked[k] == "|" and (k == 0 or struct[k - 1] != "\\")):
            a, b = start, k
            while a < b and masked[a] in " \t":
                a += 1
            while b > a and masked[b - 1] in " \t":
                b -= 1
            if b > a:
                cells.append((a, b))
            start = k + 1
    return cells


def _table_row(i, lines, masked, struct):
    ls, le = lines[i]
    text = "".join(masked[ls:le])
    cs = ls + (len(text) - len(text.lstrip(" \t")))
    if masked[cs:cs + 1] == ["|"]:
        cs += 1
    ce = le
    while ce > cs and masked[ce - 1] in " \t\r":
        ce -= 1
    if ce > cs and masked[ce - 1] == "|" and (ce - 2 < cs or masked[ce - 2] != "\\"):
        ce -= 1
    while cs < ce and masked[cs] in " \t":
        cs += 1
    while ce > cs and masked[ce - 1] in " \t":
        ce -= 1
    for k in list(range(ls, cs)) + list(range(ce, le)):
        if masked[k] not in "\n\r":
            masked[k] = " "
            struct[k] = " "
    return (i + 1, cs, ce)


def code_spans(text):
    """(start, end, content start, content end) of every inline code span, in one linear pass.

    A span opens with a run of backticks and closes at the next run of the
    same length, as CommonMark has it.
    """
    runs = [(m.start(), m.end()) for m in RE_TICKS.finditer(text)]
    by_len = {}
    for k, (a, b) in enumerate(runs):
        by_len.setdefault(b - a, []).append(k)
    out = []
    k = 0
    while k < len(runs):
        a, b = runs[k]
        same = by_len[b - a]
        j = bisect.bisect_right(same, k)
        if j < len(same):
            ca, cb = runs[same[j]]
            out.append((a, cb, b, ca))
            k = same[j] + 1
            continue
        k += 1
    return out


def mask_long_tokens(text):
    """text with every token longer than MAX_TOKEN replaced by the code placeholder.

    The opening and closing punctuation around a token stays as it is, so the
    comma, colon or period after a pasted hash reads exactly as before.
    """
    out = []
    pos = 0
    for m in RE_LONG_RUN.finditer(text):
        a, b = m.start(), m.end()
        while a < b and text[a] in TOKEN_OPENERS:
            a += 1
        while b > a and text[b - 1] in TOKEN_CLOSERS:
            b -= 1
        if b - a > MAX_TOKEN:
            out.append(text[pos:a])
            out.append(CODE_CH * (b - a))
            pos = b
    out.append(text[pos:])
    return "".join(out)


QUOTE_MARKS = str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"'})


def _mask_inline(seg, base, doc):
    # Each pattern below needs a character the test before it looks for. No replacement adds one, so a
    # segment without that character is left as it is without running the pattern.
    if "\\" in seg:
        seg = _sub_same_len(RE_ESCAPE, seg, lambda m: " ")
    if "`" in seg:
        chars = list(seg)
        for a, b, _, _ in code_spans(seg):
            chars[a:b] = CODE_CH * (b - a)
        seg = "".join(chars)

    def url(m):
        doc.url_spans.append((base + m.start(), base + m.end()))
        return URL_CH * len(m.group(0))

    if "<" in seg:
        seg = _sub_same_len(RE_AUTOLINK, seg, url)

    def link(m):
        return " " * len(m.group(1)) + m.group(2) + " " * len(m.group(3))

    if "[" in seg:
        seg = _sub_same_len(RE_LINK, seg, link)
        seg = _sub_same_len(RE_REFLINK, seg, link)
        seg = _sub_same_len(RE_FOOTREF, seg, lambda m: " " * len(m.group(0)))

    def bare_url(m):
        t = m.group(0)
        keep = len(t.rstrip(".,;:!?)"))
        # Keep a closing parenthesis that the URL itself opened.
        opened, closed = t.count("(", 0, keep), t.count(")", 0, keep)
        while keep < len(t) and t[keep] == ")" and opened > closed:
            keep += 1
            closed += 1
        doc.url_spans.append((base + m.start(), base + m.start() + keep))
        return URL_CH * keep + t[keep:]

    if "://" in seg or "www." in seg:
        seg = _sub_same_len(RE_URL, seg, bare_url)
    if "@" in seg:
        seg = _sub_same_len(RE_EMAIL, seg, bare_url)
    if "." in seg:
        seg = _sub_same_len(RE_DOMAIN, seg, bare_url)
    if "<" in seg:
        seg = _sub_same_len(RE_HTML_TAG, seg, lambda m: " " * len(m.group(0)))
    if "*" in seg or "_" in seg or "~~" in seg:
        seg = _sub_same_len(RE_EMPH, seg, lambda m: " " * len(m.group(0)))
    return seg.translate(QUOTE_MARKS)


def find_span(source, text):
    """Locate text in source, literally or with whitespace and quote markers relaxed.

    Returns (start, end) or None.
    """
    if not text:
        return None
    i = source.find(text)
    if i >= 0:
        return (i, i + len(text))
    parts = [re.escape(w) for w in text.split()]
    if not parts:
        return None
    m = re.search(RE_FIND_SEP.join(parts), source)
    return (m.start(), m.end()) if m else None
