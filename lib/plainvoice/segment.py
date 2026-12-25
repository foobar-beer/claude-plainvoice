"""Markdown-aware segmentation into units and sentences.

The segmenter keeps three views of the source. All three have the same
length, so an offset in one is the same offset in the others.

source  the text as read
struct  block markers (heading hashes, list bullets, quote markers, table
        edge pipes) and skipped regions blanked to spaces, inline markup kept
masked  struct with comments and inline markup blanked, code spans and URLs
        replaced by placeholder characters

Detectors read masked, so nothing can fire inside code or a URL. Unit text
comes from struct, so it stays a literal piece of the draft.
"""

import bisect
import re
from dataclasses import dataclass, field

CODE_CH = "\ue000"
URL_CH = "\ue001"
PLACEHOLDERS = CODE_CH + URL_CH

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

RE_FENCE_OPEN = re.compile(r"^[ \t]*(?:>[ \t]?)*[ \t]*(`{3,}|~{3,})(.*)$")
RE_ATX = re.compile(r"^( {0,3})(#{1,6})(?=[ \t]|$)")
RE_SETEXT = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
RE_HR = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
RE_LIST = re.compile(r"^([ \t]*)([-*+]|\d{1,9}[.)])([ \t]+(?:\[[ xX]\][ \t]+)?|[ \t]*$)")
RE_QUOTE = re.compile(r"^[ \t]{0,3}(?:>[ \t]?)+")
RE_TABLE_SEP = re.compile(
    r"^[ \t]*\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)+\|?[ \t]*$"
    r"|^[ \t]*\|[ \t]*:?-+:?[ \t]*\|[ \t]*$")
RE_HTML_LINE = re.compile(r"^[ \t]*(?:</?[A-Za-z][\w:-]*(?:\s[^<>]*)?/?>[ \t]*)+$")
RE_LINKDEF = re.compile(r"^ {0,3}\[(?!\^)[^\]]+\]:[ \t]+\S")
RE_FOOTDEF = re.compile(r"^ {0,3}\[\^[^\]]+\]:[ \t]*")
RE_IMAGE_ONLY = re.compile(r"^\s*\[?!\[([^\]]*)\]\([^)]*\)(?:\]\([^)]*\))?\s*$")
RE_CAPTION_LEAD = re.compile(
    r"^\s*[*_]*(?:Figure|Fig\.|Table|Image|Diagram|Screenshot|Chart|Listing|Source)\s*\d*[.:]")
RE_EMPH_LINE = re.compile(r"^\s*([*_])[^*_\s].*\1\s*$")

RE_TICKS = re.compile(r"`+")
# A run of non-space characters longer than this is opaque to prose detectors, like code.
MAX_TOKEN = 200
RE_LONG_TOKEN = re.compile(r"(?<!\S)\S{%d,}" % (MAX_TOKEN + 1))
RE_NOT_CODE = re.compile("[^\ue000]+")
RE_AUTOLINK = re.compile(r"<(?:https?|ftp|mailto):[^>\s]+>|<[\w.+-]+@[\w-]+(?:\.[\w-]+)+>")
# Link text and nested brackets are bounded, so an unclosed '[' cannot make the scan quadratic.
RE_LINK = re.compile(
    r"(!?\[)((?:[^\[\]\n]|\[[^\[\]\n]{0,200}\]){0,500})(\]\(\s*<?[^)\s>]{0,2000}>?(?:\s+(?:\"[^\"\n]{0,500}\"|"
    r"'[^'\n]{0,500}'))?\s*\))")
RE_REFLINK = re.compile(r"(!?\[)((?:[^\[\]\n])+)(\]\[[^\]\n]*\])")
RE_FOOTREF = re.compile(r"\[\^[^\]\s]+\]")
RE_URL = re.compile(r"(?<![\w/@.])(?:https?://|ftp://|www\.)[^\s<>\[\]\"'`]+")
RE_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
RE_DOMAIN = re.compile(
    r"(?<![\w@./-])(?:[A-Za-z0-9-]+\.)+(?:com|org|net|io|dev|ai|app|co|cz|sk|de|uk|eu|us|gov|"
    r"edu|info|me|sh|so|tv|xyz|cloud|tech|site)(?![\w-])(?:/[^\s<>()\[\]\"'`]*)?")
RE_HTML_TAG = re.compile(r"</?[A-Za-z][\w:-]*(?:\s[^<>\n]*)?/?>")
RE_ESCAPE = re.compile(r"\\(?=[!-/:-@\[-`{-~])")
RE_EMPH = re.compile(r"\*{1,3}(?=\S)|(?<=\S)\*{1,3}|~~(?=\S)|(?<=\S)~~"
                     r"|(?<![\w\\])_{1,3}(?=\S)|(?<=\S)_{1,3}(?![\w])")
RE_BOUND = re.compile(r"([.?!\u2026]+)([\"')\]]*)(\s+)")
RE_WORDTOK = re.compile(r"\S+")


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
    """A segmented document. Units are in reading order."""

    def __init__(self, source):
        self.source = source
        self.struct = ""
        self.masked = ""
        self.units = []
        self.blocks = []
        self.line_starts = []
        self.comments = []      # (start, end) of HTML comments
        self.url_spans = []     # (start, end) of masked URLs
        self.opaque_spans = []  # (start, end) of tokens longer than MAX_TOKEN, masked as code
        self.front_matter = None
        self.warnings = []      # problems the reader should hear about, such as an unclosed fence

    def line_of(self, offset):
        return bisect.bisect_right(self.line_starts, offset)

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
    return sum(1 for t in RE_WORDTOK.findall(text)
               if any(c.isalnum() or c in PLACEHOLDERS for c in t))


def normalize_ws(text):
    return re.sub(r"\s+", " ", text).strip()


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
    if re.fullmatch(r"(?:[a-z]\.)+[a-z]", tl):
        return True
    if re.fullmatch(r"[A-Z]", t):
        if re.match(r"[A-Z]\.\s", region[next_idx:next_idx + 3]):
            return True
        j = k
        while j > 0 and region[j - 1].isspace():
            j -= 1
        if j == k or j == 0:
            return True
        p = region[_word_before(region, j):j].lstrip("(\"'[")
        if p[:1].isupper() or re.fullmatch(r"[A-Z]\.", p):
            return True
    return False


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


def _sentence_spans(masked, struct, a, b, lower_starts=None):
    """Split masked[a:b] into sentence spans, returned as absolute offsets.

    lower_starts holds the words that may open a sentence in lowercase (npm,
    iOS and names the draft writes as code spans).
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
        if not (ch.isupper() or ch.isdigit() or ch in "\"'([" or ch in PLACEHOLDERS or lower_ok):
            continue
        p = m.end(2)
        if p in covered:
            continue
        if m.group(1) == "." and _guarded(region, m.start(1), nxt):
            continue
        if ch == "(":
            close = closing.get(nxt)
            if close is not None and re.search(r"[.?!\u2026][\"']*$", region[nxt + 1:close]):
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


def segment(source):
    """Segment markdown text into a Doc."""
    doc = Doc(source)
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
        if doc.front_matter and lines[i][1] <= doc.front_matter[1]:
            continue
        text = source[lines[i][0]:lines[i][1]]
        if fence is None:
            m = RE_FENCE_OPEN.match(text)
            if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
                fence = m.group(1)
                is_code[i] = True
                code_open[i] = True
        else:
            is_code[i] = True
            close = re.match(r"^[ \t]*(?:>[ \t]?)*[ \t]*(" + re.escape(fence[0]) + r"{"
                             + str(len(fence)) + r",})[ \t]*$", text)
            if close:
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
    for m in re.finditer(r"<!--.*?(?:-->|\Z)", flat, re.S):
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
            if html_until and re.search(r"</" + re.escape(html_until) + r"\s*>", text, re.I):
                html_until = None
            prev_blank = False
            continue
        hm = RE_HTML_BLOCK_OPEN.match(text) if cur is None or cur.kind != "paragraph" else None
        if hm and (hm.group(1).lower() in HTML_BLOCK_TAGS or hm.group(1).lower() in HTML_RAW_TAGS):
            tag = hm.group(1).lower()
            skip_line(i, "html")
            if tag in HTML_RAW_TAGS:
                if not re.search(r"</" + tag + r"\s*>", text, re.I):
                    html_until = tag
            else:
                html_until = ""
            prev_blank = False
            continue
        if RE_HTML_LINE.match(text):
            skip_line(i, "html")
            prev_blank = False
            continue
        if RE_LINKDEF.match(text):
            skip_line(i, "html")
            prev_blank = False
            continue
        if cur is not None and cur.kind == "paragraph" and RE_SETEXT.match(text):
            cur.kind = "heading"
            _blank(masked, ls, le)
            _blank(struct, ls, le)
            close()
            prev_blank = False
            continue
        if RE_HR.match(text):
            skip_line(i, "break")
            prev_blank = False
            continue
        m = RE_ATX.match(text)
        if m:
            close()
            cs = ls + m.end()
            body = "".join(masked[cs:le])
            tail = re.search(r"(?:[ \t]+#+)?[ \t]*$", body)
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
        m = RE_QUOTE.match(text)
        if m:
            if cur is None or cur.kind != "blockquote":
                close()
                cur = Block("blockquote")
            cs = ls + m.end()
            cur.lines.append(content(i, cs))
            prev_blank = False
            continue
        nxt = "".join(masked[lines[i + 1][0]:lines[i + 1][1]]) if i + 1 < n and not is_code[i + 1] else ""
        if (lead.startswith("|") and text.count("|") >= 2) or ("|" in text and RE_TABLE_SEP.match(nxt)):
            close()
            cur = Block("table")
            cur.lines.append(_table_row(i, lines, masked, struct))
            prev_blank = False
            continue
        m = RE_LIST.match(text)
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
        seg = "".join(masked[a:e])
        seg = _mask_inline(seg, a, doc)
        masked[a:e] = list(seg)

    doc.struct = "".join(struct)
    doc.masked = "".join(masked)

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
        if re.fullmatch(r"[\w.+-]+", w):
            lower.add(w)
    para = 0
    units = []
    for bi, b in enumerate(blocks):
        if b.kind not in PROSE_BLOCKS:
            continue
        para += 1
        b.para = para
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
            spans = _sentence_spans(doc.masked, doc.struct, b.start, b.end, lower)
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


def _mask_inline(seg, base, doc):
    seg = _sub_same_len(RE_ESCAPE, seg, lambda m: " ")
    chars = list(seg)
    for a, b, _, _ in code_spans(seg):
        chars[a:b] = CODE_CH * (b - a)
    seg = "".join(chars)

    # A pasted blob or hash longer than MAX_TOKEN reads as code, which keeps every detector linear on it.
    # The floor still reads the parts outside code (doc.opaque_spans, or doc.url_spans for a long URL),
    # so a long token cannot hide a dash or an attribution.
    def opaque(m):
        t = m.group(0)
        is_url = RE_URL.match(t.lstrip("(<\"'"), 0) is not None
        for p in RE_NOT_CODE.finditer(t):
            (doc.url_spans if is_url else doc.opaque_spans).append((base + m.start() + p.start(),
                                                                  base + m.start() + p.end()))
        return CODE_CH * len(t)

    seg = _sub_same_len(RE_LONG_TOKEN, seg, opaque)

    def url(m):
        doc.url_spans.append((base + m.start(), base + m.end()))
        return URL_CH * len(m.group(0))

    seg = _sub_same_len(RE_AUTOLINK, seg, url)

    def link(m):
        return " " * len(m.group(1)) + m.group(2) + " " * len(m.group(3))

    seg = _sub_same_len(RE_LINK, seg, link)
    seg = _sub_same_len(RE_REFLINK, seg, link)
    seg = _sub_same_len(RE_FOOTREF, seg, lambda m: " " * len(m.group(0)))

    def bare_url(m):
        t = m.group(0)
        keep = len(t.rstrip(".,;:!?)"))
        # Keep a closing parenthesis that the URL itself opened.
        while keep < len(t) and t[keep] == ")" and t[:keep].count("(") > t[:keep].count(")"):
            keep += 1
        doc.url_spans.append((base + m.start(), base + m.start() + keep))
        return URL_CH * keep + t[keep:]

    seg = _sub_same_len(RE_URL, seg, bare_url)
    seg = _sub_same_len(RE_EMAIL, seg, bare_url)
    seg = _sub_same_len(RE_DOMAIN, seg, bare_url)
    seg = _sub_same_len(RE_HTML_TAG, seg, lambda m: " " * len(m.group(0)))
    seg = _sub_same_len(RE_EMPH, seg, lambda m: " " * len(m.group(0)))
    return seg.translate(str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"'}))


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
    m = re.search(r"(?:[ \t]*\n[ \t>]*|[ \t]+)".join(parts), source)
    return (m.start(), m.end()) if m else None
