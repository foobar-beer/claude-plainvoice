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
- A carriage return before a line feed is dropped, so a file with CRLF line
  ends reads exactly like the same file with LF ones.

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

Inside a paragraph, a heading, a list item or a quote a single line break is
whitespace. Everything between the end of one line's content and the start
of the next (the break, an indent, a quote's '>', the two spaces or the
backslash of a hard break) is a gap. In struct, floor and masked a gap is
spaces, the same length as what it replaces, so the offsets of the four
views still agree. The detectors read Doc.reading, the same document with
each gap one space, as a renderer shows it: there a wrapped block is the
block on one line, character for character. No pattern is rewritten to
reach across a break, so an author's rule means what it says. Every
offset maps back through the reading view to the file.

A sentence ends at '.', '?', '!' or an ellipsis, after any closing quotes
and brackets, when the next word starts a sentence and the word before the
period is not an abbreviation or an initial. In a block that opens in
lowercase, or a draft whose paragraphs mostly do, a lowercase word can start
one. Where the period falls on the line makes no difference. The one
exception is a block written a sentence per line (sentence_per_line): three
or more lines, each but the last ending in such punctuation after a word
that is not an abbreviation or an initial. There a line end also ends a
sentence, whatever the next line starts with.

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
from dataclasses import replace as dc_replace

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
                          + _JOINERS + "]+|\u200b|\r(?=\n)")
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

# Blocks whose line breaks read as blanks (see segment). A table row is a line of its own.
JOINED_BLOCKS = ("paragraph", "heading", "list-item", "blockquote")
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
RE_FENCE_OPEN = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")
RE_FENCE_CLOSE = re.compile(r"^[ \t]*(`{3,}|~{3,})[ \t]*$")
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
# A link reference definition as CommonMark has it on one line: a label, a destination and an optional title
# in double quotes, single quotes or parentheses, then nothing. The title is groups 1 to 3.
RE_LINKDEF = re.compile(r"^ {0,3}\[(?!\^)(?=[ \t]*[^\s\]])(?:[^\[\]\\\n]|\\.){1,999}\]:[ \t]*(?:<[^<>\n]*>|[^\s<]\S*)"
                        r"(?:[ \t]+(?:\"([^\"\n]*)\"|'([^'\n]*)'|\(([^()\n]*)\)))?[ \t]*$")
# Attributes whose values a reader sees: alt text, a tooltip, an accessible label, a field's hint and a
# button's caption.
RE_SEEN_ATTR = re.compile(r"""(?<![\w-])(?:alt|title|aria-label|placeholder|value)[ \t]*=[ \t]*(?:"([^"\n]*)"|'([^'\n]*)')""",
                          re.I)
HTML_HIDDEN_TAGS = {"script", "style"}
RE_FOOTDEF = re.compile(r"^ {0,3}\[\^[^\]]+\]:[ \t]*")
RE_IMAGE_ONLY = re.compile(r"^\s*\[?!\[([^\]]*)\](\([^)]*\))(?:\]\([^)]*\))?\s*$")
# The title at the end of a link or image destination: '(url "title")'.
RE_LINK_TITLE = re.compile(r"""\s("[^"\n]*"|'[^'\n]*')\s*\)$""")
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
    alt: tuple = None  # span of the alt text in an image paragraph, or of the text of a caption block
    title: tuple = None  # span of the title of the image in an image paragraph
    as_prose: bool = False  # a blockquote read as the draft's own prose (see segment)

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
        self.gaps = []          # (start, end) between the lines of a joined block: a line break and markup
        self.front_matter = None
        self.warnings = []      # problems the reader should hear about, such as an unclosed fence
        self.lowercase = False  # the draft opens its paragraphs in lowercase (see segment)

    def line_of(self, offset):
        return bisect.bisect_right(self.line_starts, offset)

    @property
    def reading(self):
        """This document as the detectors read it, with each gap one space (see ReadingDoc)."""
        r = self.__dict__.get("_reading")
        if r is None:
            r = self._reading = ReadingDoc(self) if self.gaps else self
        return r

    @property
    def normalized(self):
        return self.source is not self.original and self.source != self.original

    def to_src(self, i):
        """The offset in the segmented text (source) of offset i of this view, which is i (see ReadingDoc)."""
        return i

    def to_src_end(self, e):
        return e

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
        """Units detectors may read. Quoted blocks are someone else's words, unless read as prose (see segment)."""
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
            if b.kind == "paragraph" or b.as_prose:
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


class ReadingDoc(Doc):
    """A Doc with every gap between the lines of a block (see segment) read as one space.

    A renderer shows a soft break, the indent after it and a quote's '>' as
    one blank. So does this view, where a wrapped block is exactly the block
    on one line, in source, struct, floor and masked alike. Units and blocks
    keep their kinds, lines and words; their offsets are into this view.
    to_src and to_src_end map an offset back to base (the segmented
    document) and to_orig to the file as given, so a line number and an
    excerpt are always the file's own.
    """

    def __init__(self, base):
        super().__init__("", base.original)
        self.base = base
        self._gs, self._ge, self._gr = [], [], []
        shrink = 0
        for a, b in base.gaps:
            self._gs.append(a)
            self._ge.append(b)
            self._gr.append(a - shrink)
            shrink += b - a - 1
        for name in ("source", "struct", "floor", "masked"):
            setattr(self, name, self._collapse(getattr(base, name)))
        self.line_starts = [self.to_read(x) for x in base.line_starts]
        self.comments = [self.span(a, b) for a, b in base.comments]
        self.url_spans = [self.span(a, b) for a, b in base.url_spans]
        self.gaps = [(g, g + 1) for g in self._gr]
        self.front_matter = self.span(*base.front_matter) if base.front_matter else None
        self.warnings = base.warnings
        self.lowercase = base.lowercase
        units = {}
        for u in base.units:
            a, b = self.span(u.start, u.end)
            units[id(u)] = dc_replace(u, start=a, end=b)
        self.units = [units[id(u)] for u in base.units]
        self.blocks = []
        for b in base.blocks:
            self.blocks.append(dc_replace(
                b, lines=[(ln, self.to_read(cs), self.to_read_end(ce)) for ln, cs, ce in b.lines],
                raw_start=self.to_read(b.raw_start) if b.raw_start >= 0 else b.raw_start,
                units=[units[id(u)] for u in b.units],
                alt=self.span(*b.alt) if b.alt else None, title=self.span(*b.title) if b.title else None))

    def _collapse(self, view):
        parts, at = [], 0
        for a, b in zip(self._gs, self._ge):
            parts += [view[at:a], " "]
            at = b
        parts.append(view[at:])
        return "".join(parts)

    @property
    def reading(self):
        return self

    def to_read(self, s):
        """The offset in this view of offset s in base. An offset inside a gap maps to just past its space."""
        k = bisect.bisect_right(self._gs, s) - 1
        if k < 0:
            return s
        if s < self._ge[k]:
            return self._gr[k] + (s > self._gs[k])
        return self._gr[k] + 1 + s - self._ge[k]

    def to_read_end(self, e):
        """The offset in this view that ends a span ending at offset e in base."""
        return self.to_read(e - 1) + 1 if e > 0 else 0

    def span(self, a, b):
        return self.to_read(a), max(self.to_read(a), self.to_read_end(b))

    def to_src(self, r):
        """The offset in base of offset r in this view. A gap's space maps to the start of the gap."""
        k = bisect.bisect_right(self._gr, r) - 1
        if k < 0:
            return r
        if r == self._gr[k]:
            return self._gs[k]
        return self._ge[k] + r - self._gr[k] - 1

    def to_src_end(self, e):
        return self.to_src(e - 1) + 1 if e > 0 else 0

    def line_of(self, offset):
        return self.base.line_of(self.to_src(offset))

    def to_orig(self, i):
        return self.base.to_orig(self.to_src(i))

    def to_orig_end(self, e):
        return self.base.to_orig_end(self.to_src_end(e))

    @property
    def normalized(self):
        return self.base.normalized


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
        elif run == "\r":
            repl = ""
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


CLOSERS = "\"')]*_~\u201d\u2019"
# Short forms that a lowercase word may follow without a sentence ending between them, read only in a block
# written in lowercase (see _sentence_spans), where 'etc. and so on' is one sentence.
LOWER_ABBREV = {"etc", "inc", "ltd", "corp", "misc", "avg", "est", "jan", "feb", "aug", "sept", "oct", "nov", "dec"}


def _first_case(masked, a, b, lower_starts):
    """'lower' or 'upper' for the first word of masked[a:b], or None when its case says nothing.

    A word lower_starts names (npm, iOS, a name the draft writes as code), a
    digit, a placeholder or a letter without case says nothing.
    """
    k = a
    while k < b and not (masked[k].isalnum() or masked[k] in PLACEHOLDERS):
        k += 1
    if k >= b or not masked[k].isalpha() or masked[k].isupper() == masked[k].islower():
        return None
    word = RE_START_WORD.match(masked, k, b)
    if word and word.group(0).rstrip(".") in lower_starts:
        return None
    return "lower" if masked[k].islower() else "upper"


def sentence_per_line(masked, lines):
    """True when a block is written one sentence per line, so each of its line ends also ends a sentence.

    lines are the block's (line number, content start, content end). The test:
    the block has at least three lines and every line but the last ends in
    sentence punctuation (. ? ! or an ellipsis, perhaps followed by closing
    quotes, brackets or emphasis), where a period that ends an abbreviation
    or an initial (Dr., e.g., etc., J.) does not count. Two such line ends
    are the least that tell a habit from chance, so 'Fifth Ave.' at the end of
    the first of two lines does not end a sentence. A wrapped paragraph
    passes only when every one of its line breaks falls after a sentence.
    Then the extra ends fall where sentences end anyway.
    """
    if len(lines) < 3:
        return False
    for i, (_, cs, ce) in enumerate(lines[:-1]):
        k = ce
        while k > cs and masked[k - 1] in CLOSERS + " ":
            k -= 1
        if k <= cs or masked[k - 1] not in ".?!\u2026":
            return False
        if masked[k - 1] == "." and masked[k - 2:k - 1] != ".":
            word = masked[_word_before(masked, k - 1):k - 1].lstrip("(\"'[").lower()
            if word in LOWER_ABBREV or _guarded(masked, k - 1, lines[i + 1][1]):
                return False
    return True


def _sentence_spans(masked, struct, a, b, lower_starts=None, lowercase=False, line_ends=()):
    """Split masked[a:b] into sentence spans, returned as absolute offsets.

    A sentence ends at . ? ! or an ellipsis followed by a blank and a word
    that opens a sentence: a capital, a digit, a quote or bracket, a
    placeholder or a word lower_starts holds (npm, iOS and names the draft
    writes as code spans). With lowercase (a block written in lowercase,
    see segment) any word opens a sentence, unless the period ends an
    abbreviation from LOWER_ABBREV. A period after an abbreviation or an
    initial never ends one, whatever follows. Line breaks inside the block
    are blanks in masked, so the split reads a wrapped block exactly as the
    same block on one line. line_ends lists the content ends of the lines of
    a block written one sentence per line (see sentence_per_line); punctuation
    there ends a sentence whatever the next line starts with.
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
        line_end = False
        if line_ends:
            j = bisect.bisect_left(line_ends, a + m.start(3))
            line_end = j < len(line_ends) and line_ends[j] <= a + m.end(3)
        if not (line_end or ch.isupper() or ch.isdigit() or ch in "\"'([" or ch in PLACEHOLDERS or lower_ok):
            if not (lowercase and ch.isalpha()):
                continue
            if m.group(1) == "." and region[_word_before(region, m.start(1)):m.start(1)].lstrip(
                    "(\"'[").lower() in LOWER_ABBREV:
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


RE_GAP = re.compile(r"[ \t]*")


def _cols(text):
    """The columns of the blanks text opens with, a tab counting four."""
    return len(text) - len(text.lstrip(" \t")) + 3 * text[:len(text) - len(text.lstrip(" \t"))].count("\t")


def _unquote(text, most=None):
    """(quote depth, the rest) of a line: its quote markers and the one blank after each taken off.

    A marker may follow up to three spaces. most stops after that many
    markers, so the content of a fenced block in a quote keeps any '>' of
    its own.
    """
    if not text.lstrip(" ")[:1] == ">":
        return 0, text
    depth, k, n = 0, 0, len(text)
    while most is None or depth < most:
        j = k
        while j < n and j - k < 3 and text[j] == " ":
            j += 1
        if j >= n or text[j] != ">":
            break
        depth += 1
        k = j + 1
        if k < n and text[k] in " \t":
            k += 1
    return depth, text[k:] if depth else text


def _starts_late(m):
    """True for a numbered list item, matched by RE_LIST, that does not start at 1."""
    return m.group(2)[0].isdigit() and m.group(2)[:-1].lstrip("0") != "1"


def _comments(flat):
    """(start, end) of every HTML comment in flat, in one linear pass.

    A comment is <!-->, <!---> or <!-- up to the first -->, as CommonMark
    has it. An opener inside a code span or right after a backslash opens
    nothing. An opener with no closer after it is plain text.
    """
    out = []
    if "<!--" not in flat:
        return out
    spans = code_spans(flat)
    starts = [a for a, _, _, _ in spans]
    pos = 0
    while True:
        p = flat.find("<!--", pos)
        if p < 0:
            break
        k = bisect.bisect_right(starts, p) - 1
        escaped = p > 0 and flat[p - 1] == "\\" and (p < 2 or flat[p - 2] != "\\")
        if (k >= 0 and p < spans[k][1]) or escaped:
            pos = p + 1
            continue
        q = flat.find("-->", p + 2)
        if q < 0:
            break
        out.append((p, q + 3))
        pos = q + 3
    return out


def segment(text, quotes_as_prose=None):
    """Segment markdown text into a Doc.

    quotes_as_prose names the blockquotes to read as the draft's own prose:
    True for every one, or a collection of (first line, last line) ranges,
    1-based and inclusive, which takes each blockquote with a line inside
    one of them. Such a quote keeps its block kind and its offsets, its
    units are sentences (so every detector reads them and they count as
    words) and its block carries as_prose. Every other blockquote is someone
    else's words, kept out of the detectors and the word count.
    """
    source, offset_map = normalize(text)
    doc = Doc(source, text, offset_map)
    lines = _split_lines(source)
    doc.line_starts = [ls for ls, _ in lines]
    struct = list(source)
    n = len(lines)
    # The line a stopped read names: the empty line after a final line break is no line a writer sees.
    last = n - 1 if n > 1 and lines[-1][0] == lines[-1][1] else n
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

    # Fenced code (CommonMark 4.5). A fence sits in a container: a quote, a list item or both. It may open
    # on the item's own marker line ('1. ```sh'), is indented at most three columns past the item's
    # content and ends at its closing fence or where its container ends, whichever comes first. A quote
    # ends at a line with fewer quote markers (a fence has no lazy lines), an item at a line indented
    # less than its content once a blank line or a fence came before it. Blank lines inside a fence are
    # code only when the fence goes on after them.
    fence = None   # (fence marker, columns of its container's content, quote depth, item content columns)
    fence_line = None
    pending = []   # blank lines seen inside the open fence
    items = []     # (quote depth, content columns) of the open list items, innermost last
    prev_blank = True
    strict = False  # the line before was a fence line, which has no lazy continuation
    for i in range(n):
        if PROGRESS is not None:
            PROGRESS[0] = min(i + 1, last)
        if doc.front_matter and lines[i][1] <= doc.front_matter[1]:
            continue
        text = source[lines[i][0]:lines[i][1]]
        depth, inner = _unquote(text)
        blank = not inner.strip()
        if fence is not None:
            mark, base, fdepth, item = fence
            body = _unquote(text, fdepth)[1]
            ended = depth < fdepth or (item is not None and not blank and _cols(body) < item)
            if not ended:
                if blank:
                    pending.append(i)
                    continue
                for k in pending:
                    is_code[k] = True
                pending = []
                is_code[i] = True
                close = RE_FENCE_CLOSE.match(body)
                if close and close.group(1)[0] == mark[0] and len(close.group(1)) >= len(mark) and (
                        _cols(body[:close.start(1)]) - base <= 3):
                    fence = None
                    fence_line = None
                prev_blank = False
                strict = True
                continue
            prev_blank = bool(pending)
            strict = True
            fence, fence_line, pending = None, None, []
        if blank:
            prev_blank = True
            continue
        items = [it for it in items if it[0] <= depth]
        col = _cols(inner)
        if prev_blank or strict:
            items = [it for it in items if it[0] < depth or it[1] <= col]
        strict = False
        body, at = inner, col
        lm = RE_LIST.match(inner)
        if lm and inner[lm.end():].strip():
            mcol = _cols(lm.group(1))
            items = [it for it in items if not (it[0] == depth and it[1] > mcol)]
            gap = RE_GAP.match(lm.group(3)).group(0)
            spaces = _cols(gap)
            width = mcol + len(lm.group(2)) + (spaces if spaces <= 4 else 1)
            items.append((depth, width))
            # The item's own content starts after the marker and its spaces; a checkbox is part of it. After
            # five spaces or more the content starts one space after the marker and is indented code.
            body, at = inner[lm.start(3) + (len(gap) if spaces <= 4 else 1):], width
        prev_blank = False
        if "```" not in body and "~~~" not in body:
            continue
        m = RE_FENCE_OPEN.match(body)
        if not m or (m.group(1)[0] == "`" and "`" in m.group(2)):
            continue
        fcol = at + _cols(body[:m.start(1)]) if body is not inner else _cols(inner[:m.start(1)])
        own = [it for it in items if it[0] == depth and it[1] <= fcol]
        base = own[-1][1] if own else 0
        if fcol - base > 3:
            continue
        fence = (m.group(1), base, depth, base if own else None)
        fence_line = i + 1
        is_code[i] = True
        code_open[i] = True
    if fence is not None:
        doc.warnings.append("unclosed code fence opened on line %d; everything after it is read as code"
                            % fence_line)
    for i in range(n):
        if is_code[i]:
            _blank(struct, lines[i][0], lines[i][1])

    masked = list(struct)
    # HTML comments, only outside code. An opener inside a code span or after a backslash is text. So is one
    # that never closes.
    for a, b in _comments("".join(struct)):
        doc.comments.append((a, b))
        _blank(masked, a, b)

    # Block structure.
    blocks = []
    cur = None
    prev_blank = True
    list_indent = None  # the content column of the innermost open list item, the last of items
    items = []          # the content columns of the open list items, innermost last
    quote_item = None   # the content column of the list item that opened the quote block cur, if one did
    foot_indent = None
    in_indented = False
    after_leaf = False  # the line before ended a heading, a rule, a fence or a definition
    html_until = None   # "" skips to the next blank line, a tag name skips to its closing tag

    def leave_items(col):
        """Close the list items whose content starts right of col."""
        nonlocal list_indent
        while items and items[-1] > col:
            items.pop()
        list_indent = items[-1] if items else None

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

    def keep(i, a, e, text, raw):
        """Make text[a:e] of skipped line i a caption block of its own, as the line holds it."""
        ls = lines[i][0]
        masked[ls + a:ls + e] = list(text[a:e])
        struct[ls + a:ls + e] = list(raw[a:e])
        blocks.append(Block("caption", [(i + 1, ls + a, ls + e)], alt=(ls + a, ls + e)))

    def visible_attrs(i, text, raw):
        """A caption block for each attribute value a reader sees on skipped HTML line i (see RE_SEEN_ATTR)."""
        if "=" not in text:
            return
        for am in RE_SEEN_ATTR.finditer(text):
            g = 1 if am.group(1) is not None else 2
            if am.group(g).strip():
                keep(i, am.start(g), am.end(g), text, raw)

    def skip_line(i, kind):
        close()
        ls, le = lines[i]
        _blank(masked, ls, le)
        _blank(struct, ls, le)
        blocks.append(Block(kind, [(i + 1, ls, ls)]))

    for i in range(n):
        if PROGRESS is not None:
            PROGRESS[0] = min(i + 1, last)
        ls, le = lines[i]
        leaf, after_leaf = after_leaf, False
        if is_code[i]:
            if code_open[i]:
                close()
                blocks.append(Block("code", [(i + 1, ls, ls)]))
            prev_blank = False
            in_indented = False
            after_leaf = True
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
        # Whether a line is indented code is decided on the line as written, so a comment blanked at its
        # start never makes the text after it code.
        raw = "".join(struct[ls:le])
        deep = len(raw) - len(raw.lstrip(" \t")) >= 4 or raw.startswith("\t")
        code_indent = len(raw) - len(raw.lstrip(" \t"))

        if in_indented and deep and (list_indent is None or code_indent >= list_indent + 4):
            _blank(masked, ls, le)
            _blank(struct, ls, le)
            prev_blank = False
            continue
        in_indented = False
        # A line that does not go on with the paragraph before it (CommonMark 5.2 lazy continuation) leaves
        # every list item whose content starts right of it.
        if prev_blank or leaf or cur is None or cur.kind not in ("paragraph", "list-item", "blockquote"):
            leave_items(code_indent)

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
            if html_until not in HTML_HIDDEN_TAGS:
                visible_attrs(i, text, raw)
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
            if tag not in HTML_HIDDEN_TAGS:
                visible_attrs(i, text, raw)
            if tag in HTML_RAW_TAGS:
                if not _closes(text, tag):
                    html_until = tag
            else:
                html_until = ""
            prev_blank = False
            continue
        if marker and RE_HTML_LINE.match(text):
            skip_line(i, "html")
            visible_attrs(i, text, raw)
            prev_blank = False
            continue
        lm = RE_LINKDEF.match(text) if marker and (cur is None or cur.kind != "paragraph") else None
        if lm:
            # A link reference definition shows nothing but its title, a tooltip a reader sees. It cannot
            # interrupt a paragraph.
            skip_line(i, "html")
            g = next((g for g in (1, 2, 3) if lm.group(g) is not None), None)
            if g and lm.group(g).strip():
                keep(i, lm.start(g), lm.end(g), text, raw)
            prev_blank = False
            after_leaf = True
            continue
        if marker and cur is not None and cur.kind == "paragraph" and RE_SETEXT.match(text):
            cur.kind = "heading"
            _blank(masked, ls, le)
            _blank(struct, ls, le)
            close()
            prev_blank = False
            after_leaf = True
            continue
        if marker and RE_HR.match(text):
            skip_line(i, "break")
            prev_blank = False
            after_leaf = True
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
            after_leaf = True
            continue
        m = RE_QUOTE.match(text) if marker else None
        if m:
            cs = ls + m.end()
            inner = text[m.end():]
            if not inner.strip():
                # A quote line with nothing on it ends a paragraph of the quote, as a blank line would.
                close()
                quote_item = None
                prev_blank = False
                continue
            qm = RE_LIST.match(inner) if not inner[:1].isalpha() else None
            if qm and not inner[qm.end():].strip():
                qm = None
            if cur is None or cur.kind != "blockquote":
                close()
                cur = Block("blockquote")
                quote_item = None
            elif qm:
                # Inside the quote, as outside it: a list item starts a block of its own when it may
                # interrupt the paragraph before it, or sits left of the content of the item before it.
                if (quote_item is not None and len(qm.group(1)) < quote_item) or not _starts_late(qm):
                    close()
                    cur = Block("blockquote")
                else:
                    qm = None
            if qm and not cur.lines:
                gap = RE_GAP.match(qm.group(3)).group(0)
                quote_item = len(qm.group(1)) + len(qm.group(2)) + (len(gap) if len(gap) <= 4 else 1)
                cs = ls + m.end() + qm.start(3) + len(gap)
            cur.lines.append(content(i, cs))
            prev_blank = False
            continue
        if (prev_blank or leaf) and deep and (list_indent is None or code_indent >= list_indent + 4) and (
                foot_indent is None or code_indent >= foot_indent + 4):
            # Four columns past the content of the block it is in: indented code, whatever it looks like.
            close()
            blocks.append(Block("code", [(i + 1, ls, ls)]))
            _blank(masked, ls, le)
            _blank(struct, ls, le)
            in_indented = True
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
        if m and cur is not None and cur.kind in ("paragraph", "list-item", "blockquote"):
            # CommonMark 5.2: the first item of a list interrupts a paragraph only when it holds text and,
            # when numbered, starts at 1. That holds for the paragraph of a list item, so a wrap that leaves
            # '2019.' at the start of a line indented to the item's content goes on with the item. A marker
            # left of that content, or on a line after a quote with no '>', is outside the paragraph's
            # container: the item or the quote has ended there, no paragraph is left to interrupt and the
            # marker starts a list, as the reference renderers read it.
            left = cur.kind == "blockquote" or (
                cur.kind == "list-item" and list_indent is not None and len(m.group(1)) < list_indent)
            if not left and (not text[m.end():].strip() or _starts_late(m)):
                m = None
        if m:
            close()
            cur = Block("list-item")
            cur.raw_start = ls + len(m.group(1))
            # The content starts after the marker and its blanks (CommonMark 5.2). A task box is content.
            gap = RE_GAP.match(m.group(3) or "").group(0) or " "
            leave_items(len(m.group(1)))
            items.append(len(m.group(1)) + len(m.group(2)) + (len(gap) if len(gap) <= 4 else 1))
            list_indent = items[-1]
            rm = RE_LIST.match(raw)  # the gap as written, since a blanked comment is no space
            rgap = RE_GAP.match(rm.group(3) or "").group(0) if rm else ""
            if len(rgap) > 4 and "\t" not in rgap and raw[rm.end():].strip():
                # Five spaces or more after the marker: the item opens with indented code (CommonMark 5.2).
                cur = None
                blocks.append(Block("code", [(i + 1, ls, ls)]))
                _blank(masked, ls + m.start(3), le)
                _blank(struct, ls + m.start(3), le)
                in_indented = True
                prev_blank = False
                continue
            cs = ls + m.end()
            if cs > le:
                cs = le
            cur.lines.append(content(i, cs))
            prev_blank = False
            continue
        if cur is not None:
            cur.lines.append(content(i, ls + indent))
            prev_blank = False
            continue
        if items:
            # A paragraph inside the list item whose content it is indented to (CommonMark 5.2).
            cur = Block("list-item")
            cur.lines.append(content(i, ls + indent))
            prev_blank = False
            continue
        fm = RE_FOOTDEF.match(text)
        if fm:
            foot_indent = 4  # a footnote goes on in paragraphs indented four columns, as GitHub reads it
        elif indent < 4:
            foot_indent = None
        cur = Block("paragraph")
        cs = ls + (fm.end() if fm else indent)
        cur.lines.append(content(i, cs))
        prev_blank = False
    close()

    # Inside a block of prose a line break is a blank, as in its rendered form. The gap runs from the end of
    # one line's content to the start of the next, so it holds the indent, a quote's '>' and the backslash
    # of a hard break (CommonMark 6.7), which shows as a line break and is no text.
    for b in blocks:
        if b.kind in JOINED_BLOCKS:
            for i in range(len(b.lines) - 1):
                ln, ls, ce = b.lines[i]
                cs = b.lines[i + 1][1]
                if ce > ls and masked[ce - 1] == "\\" and (ce - 2 < ls or masked[ce - 2] != "\\"):
                    ce -= 1
                    b.lines[i] = (ln, ls, ce)
                if cs > ce:
                    doc.gaps.append((ce, cs))
                for k in range(ce, cs):
                    masked[k] = struct[k] = " "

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
                tm = RE_LINK_TITLE.search(raw, mi.end(1), mi.end(2))
                if tm and tm.group(1)[1:-1].strip():
                    b.title = (b.start + tm.start(1) + 1, b.start + tm.end(1) - 1)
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
    # A draft is written in lowercase when most of its paragraphs open in lowercase, or with no paragraph to
    # tell, most of its list items. A block whose own first word has a case follows that word instead.
    votes = {}
    for kinds in (("paragraph",), ("list-item",)):
        for b in blocks:
            if b.kind in kinds:
                c = _first_case(doc.masked, b.start, b.end, lower)
                if c:
                    votes[c] = votes.get(c, 0) + 1
        if votes:
            break
    doc.lowercase = votes.get("lower", 0) > votes.get("upper", 0)
    for b in blocks:
        if b.kind == "blockquote" and quotes_as_prose and (quotes_as_prose is True or any(
                lo <= ln <= hi for lo, hi in quotes_as_prose for ln, _, _ in b.lines)):
            b.as_prose = True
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
                    spans.extend(_sentence_spans(doc.masked, doc.struct, c0, c1, lower, doc.lowercase))
        elif b.kind == "caption":
            kind = "caption"
            if b.alt or b.title:
                spans = [x for x in (b.alt, b.title) if x and count_words(doc.masked[x[0]:x[1]])]
            elif not RE_IMAGE_ONLY.match(doc.struct[b.start:b.end]):
                spans = [(b.start, b.end)] if count_words(doc.masked[b.start:b.end]) else []
        else:
            kind = {"paragraph": "sentence", "list-item": "list-item",
                    "blockquote": "sentence" if b.as_prose else "blockquote"}[b.kind]
            own = _first_case(doc.masked, b.start, b.end, lower)
            ends = [ce for _, _, ce in b.lines[:-1]] if sentence_per_line(doc.masked, b.lines) else ()
            spans = _sentence_spans(doc.masked, doc.struct, b.start, b.end, lower,
                                    own == "lower" if own else doc.lowercase, ends)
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


def code_spans(text, escaped=()):
    """(start, end, content start, content end) of every inline code span, in one linear pass.

    A span opens with a run of backticks and closes at the next run of the
    same length, as CommonMark has it. escaped holds the offsets of
    backticks a backslash escapes: such a backtick is text, so a run that
    starts with one opens with the rest of the run.
    """
    runs = [(m.start(), m.end()) for m in RE_TICKS.finditer(text)]
    by_len = {}
    for k, (a, b) in enumerate(runs):
        by_len.setdefault(b - a, []).append(k)
    out = []
    k = 0
    while k < len(runs):
        a, b = runs[k]
        if a in escaped:
            a += 1
            if a == b:
                k += 1
                continue
        same = by_len.get(b - a, ())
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


def _tag_blanks(m):
    """An inline HTML tag blanked, all but the attribute values a reader sees (see RE_SEEN_ATTR), quotes and all."""
    t = m.group(0)
    if "=" not in t:
        return " " * len(t)
    out = [" "] * len(t)
    for am in RE_SEEN_ATTR.finditer(t):
        g = 1 if am.group(1) is not None else 2
        out[am.start(g) - 1:am.end(g) + 1] = t[am.start(g) - 1:am.end(g) + 1]
    return "".join(out)


def _unescape(seg):
    """seg with each backslash that escapes punctuation blanked, plus the offsets of the backticks escaped.

    A backslash escapes the character after it, so in '\\\\`' the first one
    escapes the second and the backtick stays a backtick.
    """
    chars = list(seg)
    ticks = set()
    p = seg.find("\\")
    while p >= 0:
        if RE_ESCAPE.match(seg, p):
            chars[p] = " "
            if seg[p + 1] == "`":
                ticks.add(p + 1)
            p = seg.find("\\", p + 2)
        else:
            p = seg.find("\\", p + 1)
    return "".join(chars), ticks


def _mask_inline(seg, base, doc):
    # Each pattern below needs a character the test before it looks for. No replacement adds one, so a
    # segment without that character is left as it is without running the pattern.
    escaped = set()
    if "\\" in seg:
        seg, escaped = _unescape(seg)
    if "`" in seg:
        chars = list(seg)
        for a, b, _, _ in code_spans(seg, escaped):
            chars[a:b] = CODE_CH * (b - a)
        seg = "".join(chars)

    def url(m):
        doc.url_spans.append((base + m.start(), base + m.end()))
        return URL_CH * len(m.group(0))

    if "<" in seg:
        seg = _sub_same_len(RE_AUTOLINK, seg, url)

    def link(m):
        # The title of a link or an image is text a reader sees, so it stays, quotes and all.
        tail = m.group(3)
        t = RE_LINK_TITLE.search(tail) if ('"' in tail or "'" in tail) else None
        if t:
            tail = " " * t.start(1) + t.group(1) + " " * (len(tail) - t.end(1))
        else:
            tail = " " * len(tail)
        return " " * len(m.group(1)) + m.group(2) + tail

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
        seg = _sub_same_len(RE_HTML_TAG, seg, _tag_blanks)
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
