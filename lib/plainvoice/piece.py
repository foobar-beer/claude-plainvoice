"""The piece workspace: brief, audit artifacts, findings, waivers and the gate.

A piece lives in <project>/.plainvoice/pieces/<slug>/. Every gate condition is
computed here from files on disk. A reader's artifact is checked against the
draft, the brief and the voice store before it is stored. The gate
recomputes what it can (the draft hash, the check, unit coverage, asset files
and references) instead of reading it back from an artifact. It also runs the
full ingest validation again on every stored artifact.

What this defends against is accident and a lazy or self-serving reader: an
agent that writes an artifact, a waiver or an approval into the piece
directory by hand, a stale artifact left from an older draft, brief or voice,
and an artifact that would not pass ingest. Ingest, waive and approve record
the hash of every file they write in log.jsonl. The gate honors only files
whose bytes match that record. What it cannot defend against is someone with
write access who forges log.jsonl itself, since the log is an ordinary file.
The hooks deny direct writes to the paths in PROTECTED_NAMES to close the
easy route to that. pv waive and pv brief approve record a decision only
when the author saw it, at a terminal of their own or through the guard's
prompt (see consent).
"""

import errno
import hashlib
import html as _html
import json
import os
import re
import shlex
import stat
import urllib.parse
from pathlib import Path

from . import check as C
from . import detect
from .safetext import visible as _visible
from .safetext import (RE_UNPRINTABLE, RE_UNPRINTABLE_BUT_NL, UNPRINTABLE, bad_chars_phrase, char_class,
                       control_chars, printable, printable_block, shown_path)
from .segment import RE_LINKDEF, RE_TABLE_SEP, Unit, count_words, find_span, normalize_ws, segment
from .voice import (DIAL_CAPS, FsError, PvError, Store, atomic_write, fs, fs_is_file, fs_resolve, fs_why,
                    now, project_root, read_capped, read_utf8, resolve_path)

SCHEMA_PIECE = "plainvoice.piece.v1"
SCHEMA_BRIEF = "plainvoice.brief.v1"
SCHEMA_AUDIT = "plainvoice.audit.v1"
SCHEMA_CHECK = "plainvoice.check.v1"
SCHEMA_FINDINGS = "plainvoice.findings.v1"
SCHEMA_GATE = "plainvoice.gate.v1"

INSTRUMENTS = ("check", "voice", "facts", "requirements", "coldread", "external")
READERS = ("voice", "facts", "requirements", "coldread")
FINDING_SOURCES = ("voice", "facts", "requirements", "coldread", "external")
ID_PREFIX = {"check": "c", "voice": "v", "external": "x", "facts": "fx", "requirements": "q", "coldread": "cr"}
READER_CODES = {
    "facts": ("FACT-UNSUPPORTED", "FACT-FILLER", "FACT-FABRICATED", "FACT-OVERSTATED", "FACT-MISSING"),
    "requirements": ("REQ-UNMET", "REQ-ASSET", "REQ-AVOID", "REQ-INSULT", "REQ-TITLE"),
    "coldread": ("COLD-STOPPED", "COLD-DOUBT", "COLD-NOACT", "COLD-OBJECTION", "COLD-UNPARSEABLE", "COLD-EMPTY",
                 "COLD-CONTEXT", "COLD-TWOMEANINGS", "COLD-NOSTEP"),
}
# The cold reader's tests of whether a reader can follow a sentence. Each is a block the author may waive, quotes
# the whole sentence it is about and carries the reader's own restatement of it.
FOLLOW_CODES = {
    "COLD-UNPARSEABLE": "you cannot restate the sentence after one read",
    "COLD-EMPTY": "an explanation explains nothing",
    "COLD-CONTEXT": "the sentence needs something the draft never gave you",
    "COLD-TWOMEANINGS": "one phrase carries two meanings in its sentence or paragraph",
    "COLD-NOSTEP": "you lack something you need to act",
}
RESTATEMENT_MIN_WORDS = 3


def is_follow(code):
    """True for a code of the follow tests. A code of another type than a string is none."""
    return isinstance(code, str) and code in FOLLOW_CODES
# The answers a voice reader gives for a paragraph and for the whole draft. yes means this reads like the author
# wrote it, never only that no rule rejects it.
VOICE_ANSWERS = ("yes", "no", "cannot tell")
CONFIDENCES = ("high", "medium", "low")
# Paragraphs that get the voice question: those holding the author's prose. A code-lead-in is the sentence
# before a code block, so it is prose like any other. LEFT_OUT says what gets no question and why.
VOICE_PARA_KINDS = ("sentence", "code-lead-in", "list-item")
FINDING_KINDS = ("register",)
# Brief fields that quote a source or describe multi-line material, by their path with list positions left
# out. A newline and a tab are part of such a value: a fact may quote nine lines of a pipeline step and an
# asset may say what a code block shows line by line. A CR counts as a line end. pv brief show and the packs
# print these values in a fenced block of their own and keep the lines; one-line places such as gate details
# and errors print them through printable. Every other field is one line, so a newline there is an error.
# A derived item's from stays one line too, since it is printed inline after the item it marks.
MULTILINE_FIELDS = ("facts.source.quote", "stance.quote", "assets.shows", "assets.capture", "assets.content",
                    "assets.source.quote")
MULTILINE_ALLOW = "\n\t\r"
# A supported unit cites at most this many ids. More is a list written as a sentence, or padding.
MAX_UNIT_IDS = 3
MAX_OVERALL_REASONS = 3
EVIDENCE_REQUIRED = ("voice", "external", "facts")
FINDING_SEVERITIES = ("block", "warn")
# Every unit pv segment finds holds words a reader reads, so every kind is in the fact map. A quoted block is
# someone else's words, but quoting them is a claim that they were said. A heading is often the piece's
# boldest claim.
MAP_UNIT_KINDS = ("sentence", "code-lead-in", "list-item", "table-cell", "caption", "heading", "blockquote")
FACT_CLASSES = ("supported", "connective", "structure", "title", "unsupported", "filler", "fabricated-experience")
# title is for the draft's title, its first H1. Only that unit takes it. It is the piece's name, held to the
# brief's working title by the requirements reader, so it needs no fact. Every other heading is a label or a
# statement.
# structure is for a label: a heading or a table cell that names what follows and states nothing. It is accepted
# only on these unit kinds and only on a unit short enough to be a label.
STRUCTURE_KINDS = ("table-cell", "heading")
LABEL_MAX_WORDS = 6
# Sentence punctuation with more words after it ends one statement and starts another, so a label holds none.
RE_LABEL_SENTENCE = re.compile(r"[.!?;:]+[\"'”’)\]*_]*\s+\S*[^\W_]")
STRUCTURE_WHY_MAX = 200
FACT_CLASS_DEFS = (
    ("supported", "the unit states a fact from the sheet, in wording no stronger than the fact's claim"),
    ("connective", "a clause-length bridge that could not be joined to a neighbor, with the reason in `why`; a "
                   "full sentence that only links two others is filler"),
    ("structure", "a heading or a table cell that labels what follows and states no fact, such as the header cell "
                  "\"Grit\", a row label or the heading \"Choosing a stone\", with a short `why` (\"column "
                  "header\"). A label holds at most %d words and no sentence punctuation followed by more words; a "
                  "longer one states something and is mapped like a sentence. It never fits a sentence, list item, "
                  "caption or quoted block. pv reports it on any cell outside the header row and the first column"
                  % LABEL_MAX_WORDS),
    ("title", "the draft's title, its first H1 heading. Only that unit takes it. It names the piece, so it needs no "
              "fact and names none; the requirements reader holds it to the brief's working title. A later H1 "
              "or any other heading is structure or is mapped like a sentence"),
    ("unsupported", "the unit makes a claim no fact on the sheet supports"),
    ("filler", "the unit restates the one before it, announces what comes next, summarizes or decorates "
               "without a claim"),
    ("fabricated-experience", "a first-person experience, opinion or anecdote with no fact of source type "
                              "`author` and no stance item behind it"),
)
WORD_COUNT_NOTE = ("every unit of the body, a quoted block included unless it is a verified quotation of the brief; "
                   "code assets left out")
# What the fact map and the voice paragraphs leave out of a draft and why. The facts and voice packs print the
# line for their reader and the gate counts what this draft holds of each. Text inside an HTML block is in
# neither: pv cannot read it, so the gate fails while one holds words a reader would see.
RE_HTML_HIDDEN = re.compile(r"<!--.*?(?:-->|\Z)|<(script|style)\b.*?(?:</\1\s*>|\Z)", re.S | re.I)
RE_ANY_TAG = re.compile(r"</?[A-Za-z!][^>]*>")
RE_ALT_ATTR = re.compile(r"""\b(?:alt|title|aria-label|placeholder|value|label)\s*=\s*"""
                         r"""(?:"([^"]*)"|'([^']*)'|([^\s>"']+))""", re.I)
HTML_LINE = ("pv cannot read text inside an HTML block, so the gate fails while one holds words a reader would see; "
             "write that text as markdown.")
LEFT_OUT_LINES = {
    "facts": "What the map leaves out and why: code assets (their text is the brief's, approved by the author and "
             "shown below with its source; the sentence that introduces one is a unit) and link definitions "
             "(addresses no reader sees). The gate fails a draft that holds anything else outside a unit. "
             + HTML_LINE,
    "voice": "What the paragraph question leaves out and why: headings, tables and the captions under images and "
             "tables (labels and data, too short to compare with the corpus passage by passage; raise a finding on "
             "the line when one is off), verified quotations (a quoted block whose text is a quote of the brief is "
             "someone else's words) and code assets (not prose). A quoted block that is not a "
             "verified quotation is the writer's prose and is listed with the paragraphs. " + HTML_LINE,
}
# The brief's length, in words, as validation accepts it. A number outside it is refused before any use.
LENGTH_BOUNDS = (1, 100000)
# The version of what an artifact's voice fingerprint covers. An artifact stored under another version was read
# by an older pv, so nothing in it can say whether the voice changed since.
# Version 2 leaves the time limits out (limits.*): how long pv may read changes no reader's judgment. Version 3
# binds a voice or external artifact to the brief's stance quotes, which its pack shows.
FINGERPRINT_VERSION = 3
BAD_CLASS_CODE = {"unsupported": "FACT-UNSUPPORTED", "filler": "FACT-FILLER",
                  "fabricated-experience": "FACT-FABRICATED"}
EXTERNAL_STATUSES = ("ok", "inconclusive", "unavailable")

REQ_KINDS = ("content", "structure", "asset", "ban", "tone")
SOURCE_TYPES = ("doc", "run", "author", "web")
ASSET_KINDS = ("screenshot", "diagram", "table", "list", "code", "chart")
ASSET_STATUSES = ("planned", "ready")
# A screenshot is always a file. The other kinds may live in the draft as a block.
FILE_ASSETS = ("screenshot",)
AUDIENCE_TEXT = ("who", "knows", "uses_today", "wants", "acts_when")
AUDIENCE_LISTS = ("insulted_by", "not_for")
# Optional lists of the audience, each entry a short line of its own.
AUDIENCE_OPTIONAL_LISTS = ("does_not_know",)
AUDIENCE_ENTRY_MAX = 200
BRIEF_KEYS = ("schema", "working_title", "publication", "register", "length", "person", "priority", "audience",
              "goal", "call_to_action", "angle", "requirements", "stance", "facts", "assets", "outline", "avoid",
              "approval")
# Who an item of the brief comes from. author is the author's own words. derived is an agent's wording of
# something the author said, with that saying quoted in from. Approving the brief makes a derived item the
# author's.
ORIGINS = ("author", "derived")
PERSONS = ("first", "second", "impersonal")
PRIORITY_ITEMS = ("voice", "facts", "length")
DEFAULT_PRIORITY = ["voice", "facts", "length"]
FACT_WEIGHTS = ("must", "may")
MIN_WORDS_PER_MUST_FACT = 25

CLOSING_PASS = "Instruments passed. This is not a verdict on the voice. The author's read decides."
EXTERNAL_SOURCE = "pv external run"
MIN_QUOTE_WORDS = 3
CONNECTIVE_SHARE_CAP = DIAL_CAPS[("facts", "connective_max_share")]
CONNECTIVE_RUN_CAP = DIAL_CAPS[("facts", "connective_max_run")]
QUOTED_SHARE_CAP = DIAL_CAPS[("piece", "max_quoted_share")]

# Entries of a piece directory only pv writes. The hooks deny a direct write to any of them.
PROTECTED_NAMES = ("audits", "log.jsonl", "waivers.json")


def is_protected_path(path):
    """Whether path is inside a piece's audits directory, or is its log.jsonl or a waivers.json.

    It looks only at the path, so it works for a file that does not exist yet.
    """
    parts = Path(os.path.abspath(os.path.expanduser(str(path)))).parts
    for i in range(len(parts) - 3):
        if parts[i] == ".plainvoice" and parts[i + 1] == "pieces":
            rest = parts[i + 3:]
            if rest and rest[0] in PROTECTED_NAMES:
                return True
            if rest and rest[-1] == "waivers.json":
                return True
    return False


QUOTE_LIMIT, MODEL_LIMIT, DETAIL_LIMIT, MAX_QUOTE_CHARS = 240, 80, 200, 500
# A gate line shows a reader's or the author's sentence whole up to this many characters. A longer one is cut
# on a word and says where the rest is. pv findings never cuts one.
GATE_SENTENCE_LIMIT = 300
REST_IN_FINDINGS = " ... (pv findings has the rest)"
# pv findings wraps a long line here, onto continuation lines indented by WRAP_INDENT.
WRAP_WIDTH, WRAP_INDENT = 100, "      "


def gate_text(text):
    """A reader's or the author's sentence for a gate line: whole up to GATE_SENTENCE_LIMIT characters, else cut
    on a word with REST_IN_FINDINGS after it."""
    t = printable(text)
    if len(t) <= GATE_SENTENCE_LIMIT:
        return t
    cut = t.rfind(" ", 0, GATE_SENTENCE_LIMIT + 1)
    return t[:cut if cut > GATE_SENTENCE_LIMIT // 2 else GATE_SENTENCE_LIMIT].rstrip() + REST_IN_FINDINGS


def wrapped(text, indent="", width=None):
    """One line of pv findings, whole, wrapped on spaces onto continuation lines indented by WRAP_INDENT more
    than the first. Joining the lines with one space gives the line back, since printable leaves single spaces."""
    import textwrap
    width = width or WRAP_WIDTH
    lines = textwrap.wrap(text, width=width, initial_indent=indent, subsequent_indent=indent + WRAP_INDENT,
                          break_long_words=False, break_on_hyphens=False)
    return lines or [indent + text]
# A path or ref longer than this is refused by validation before any file system call sees it.
MAX_PATH_CHARS = 1024
# The largest draft, brief, artifact or source document pv reads (voice.MAX_FILE_BYTES).
from .voice import MAX_FILE_BYTES  # noqa: E402


def read_text_capped(path, what, cap=MAX_FILE_BYTES):
    """read_capped as UTF-8 with a leading BOM dropped."""
    try:
        text = read_capped(path, what, cap).decode("utf-8")
    except UnicodeDecodeError:
        raise FsError("cannot read %s %s, since it is not UTF-8 text" % (what, shown_path(path)), "not UTF-8 text")
    return text[1:] if text.startswith("\ufeff") else text


def check_quote(quote, what):
    """Refuse an author quote that is too short, too long or holds a control character."""
    bad = control_chars(quote or "")
    if bad:
        raise PvError("--quote holds a control character (%s); give the author's words on one line"
                      % ", ".join(bad[:4]))
    if len(quote or "") > MAX_QUOTE_CHARS:
        raise PvError("--quote is %d characters long; keep the author's words under %d"
                      % (len(quote), MAX_QUOTE_CHARS))
    if quote_words(quote) < MIN_QUOTE_WORDS:
        raise PvError("--quote must hold at least %d different words of the author's own, each of two letters or "
                      "more, for the %s" % (MIN_QUOTE_WORDS, what))


def quote_words(quote):
    """Distinct words in the author's quote. A word holds at least two letters, so "- - -" and "a a a" count 0."""
    words = set()
    for tok in (quote or "").split():
        letters = "".join(ch for ch in tok if ch.isalpha())
        if len(letters) >= 2:
            words.add(letters.lower())
    return len(words)


SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
HEX64 = re.compile(r"[0-9a-f]{64}")


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def text_sha(text):
    # surrogatepass, so a brief holding a lone surrogate escape still hashes and validation can name the field.
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _kinds(kinds):
    """sentence, list-item and caption: unit kinds for a message, joined the way a sentence lists them."""
    return ", ".join(kinds[:-1]) + " and " + kinds[-1] if len(kinds) > 1 else "".join(kinds)


def _join_and(items):
    """Phrases joined the way a sentence lists them: a, b and c."""
    items = list(items)
    return ", ".join(items[:-1]) + " and " + items[-1] if len(items) > 1 else "".join(items)


def _plural(n, word, many=None):
    return "%d %s" % (n, word if n == 1 else (many or word + "s"))


def _write(path, data):
    """atomic_write, with an OSError turned into a one-line PvError."""
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, data)
    except OSError as e:
        raise PvError("cannot write %s (%s)" % (shown_path(path), e.strerror or e))


def _short(text, limit=60):
    t = normalize_ws(text or "")
    return t if len(t) <= limit else t[:limit - 3].rstrip() + "..."


def _ids(items, limit=12):
    items = list(items)
    if len(items) <= limit:
        return ", ".join(items)
    return ", ".join(items[:limit]) + " and %d more" % (len(items) - limit)


# Project and pieces ------------------------------------------------------

def project_dir():
    return project_root() or Path.cwd().resolve()


def pieces_root(root=None):
    return Path(root or project_dir()) / ".plainvoice" / "pieces"


class Piece:
    def __init__(self, root, slug):
        self.root = Path(root)
        self.slug = slug
        self.dir = pieces_root(self.root) / slug

    @property
    def piece_file(self):
        return self.dir / "piece.json"

    @property
    def brief_file(self):
        return self.dir / "brief.json"

    @property
    def log_file(self):
        return self.dir / "log.jsonl"

    @property
    def audits_dir(self):
        return self.dir / "audits"

    def exists(self):
        return self.piece_file.is_file()

    def meta(self):
        try:
            with open(self.piece_file, encoding="utf-8") as fh:
                m = json.load(fh)
        except FileNotFoundError:
            raise PvError("no piece %s at %s" % (self.slug, self.dir))
        except (ValueError, RecursionError) as e:
            raise PvError("%s is not valid JSON: %s" % (shown_path(self.piece_file), e))
        except OSError as e:
            raise PvError("cannot read %s (%s)" % (shown_path(self.piece_file), e.strerror or e))
        if not isinstance(m, dict) or m.get("schema") != SCHEMA_PIECE or not isinstance(m.get("draft"), str):
            raise PvError("%s must hold schema %s and a draft path" % (shown_path(self.piece_file), SCHEMA_PIECE))
        return m

    @property
    def draft_rel(self):
        return self.meta()["draft"]

    @property
    def draft_path(self):
        return fs_resolve(self.root / self.draft_rel, "the draft")

    def brief(self):
        """The brief as a dict, or None when there is none yet. Every command reads the brief here, so none
        touches a brief whose structure does not pass validation; BriefInvalid lists the errors instead."""
        brief = self.brief_raw()
        if brief is not None:
            errors = structure_errors(brief)
            if errors:
                raise BriefInvalid(self, errors)
        return brief

    def brief_raw(self):
        """The brief as the file holds it, unvalidated. Only pv brief validate reads it this way."""
        if not fs_is_file(self.brief_file, "the brief"):
            return None
        try:
            brief = json.loads(read_text_capped(self.brief_file, "the brief"))
        except FsError as e:
            if "not UTF-8" in str(e):
                raise BriefInvalid(self, ["brief.json is not UTF-8 text"])
            raise
        except (ValueError, RecursionError) as e:
            raise BriefInvalid(self, ["brief.json is not valid JSON (%s)" % (
                str(e) if isinstance(e, ValueError) else "it nests too deep to read")])
        if too_deep(brief):
            raise BriefInvalid(self, ["brief.json nests deeper than %d levels; a brief is a few levels deep"
                                      % MAX_JSON_DEPTH])
        return brief

    def audit_dir(self, sha):
        return self.audits_dir / sha[:12]

    def log(self, event):
        event = dict({"at": now()}, **event)
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            with open(self.log_file, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as e:
            raise PvError("cannot write %s (%s)" % (shown_path(self.log_file), e.strerror or e))

    def events(self):
        """Every event of log.jsonl that parses, in order."""
        if not self.log_file.is_file():
            return []
        try:
            with open(self.log_file, encoding="utf-8") as fh:
                lines = fh.readlines()
        except (OSError, UnicodeDecodeError) as e:
            raise PvError("cannot read %s (%s)" % (shown_path(self.log_file), getattr(e, "strerror", None) or e))
        out = []
        for line in lines:
            try:
                e = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(e, dict):
                out.append(e)
        return out


def all_pieces(root=None):
    base = pieces_root(root)
    if not base.is_dir():
        return []
    out = []
    for d in sorted(base.iterdir()):
        p = Piece(base.parent.parent, d.name)
        if p.exists():
            out.append(p)
    return out


def get_piece(slug, root=None):
    p = Piece(root or project_dir(), slug)
    if not p.exists():
        known = [x.slug for x in all_pieces(p.root)]
        raise PvError("no piece %s in %s%s" % (slug, pieces_root(p.root),
                                              (" (pieces here are %s)" % ", ".join(known)) if known else ""))
    return p


def _roots_for(path):
    """Project roots that may hold the piece of a path: the session's, the file's own, then cwd."""
    parent = fs_resolve(path, "the draft").parent
    found = [project_root()]
    if parent.exists():
        found.append(project_root(cwd=parent))
    found.append(Path.cwd())
    roots = []
    for r in found:
        if r is not None and Path(r).resolve() not in roots:
            roots.append(Path(r).resolve())
    return roots


def find_piece(path):
    """The piece whose draft is this file, or None. The file need not exist yet."""
    target = fs_resolve(path, "the draft")
    for root in _roots_for(path):
        for p in all_pieces(root):
            try:
                if p.draft_path == target:
                    return p
            except PvError:
                continue
    return None


def piece_for_draft(path):
    p = find_piece(path)
    if p is None:
        raise PvError("no piece owns %s; run pv piece new <slug> --draft %s first" % (
            shown_path(path), shown_path(path)))
    return p


def new_piece(slug, draft):
    if not SLUG_RE.fullmatch(slug or ""):
        raise PvError("slug %r must be lowercase letters, digits and hyphens, starting with a letter or digit"
                      % slug)
    root = project_dir()
    p = Piece(root, slug)
    if p.exists():
        raise PvError("piece %s already exists at %s" % (slug, p.dir))
    target = fs_resolve(draft, "the draft")
    try:
        rel = target.relative_to(root)
    except ValueError:
        raise PvError("the draft %s is outside the project %s; give a path inside it" % (
            shown_path(target), shown_path(root)))
    owner = find_piece(target)
    if owner is not None:
        raise PvError("piece %s already owns %s" % (owner.slug, rel))
    _write(p.piece_file, json.dumps({"schema": SCHEMA_PIECE, "slug": slug, "draft": rel.as_posix(),
                                           "created": now()}, indent=2) + "\n")
    p.log({"event": "piece-new", "slug": slug, "draft": rel.as_posix()})
    return p


def resolve_store(store=None):
    """The voice store a piece command reads, or None when no plainvoice 2 voice resolves."""
    if store is not None:
        return store
    s = Store(resolve_path())
    return s if s.is_v2() else None


def voice_dials(store):
    return store.dials() if store is not None else C.deep_merge(C.default_dials(), {})


# Draft -------------------------------------------------------------------

class Draft:
    """A draft as pv sees it right now. Nothing about it comes from an artifact."""

    def __init__(self, path):
        self.path = Path(path)
        self.exists = fs_is_file(self.path, "the draft")
        self._doc = None
        self._map_units = None
        if not self.exists:
            self.raw, self.sha, self.text, self.lines = b"", None, "", []
            return
        self.raw = read_capped(self.path, "the draft")
        self.sha = sha256_bytes(self.raw)
        try:
            self.text = self.raw.decode("utf-8")
        except UnicodeDecodeError:
            raise PvError("%s is not UTF-8 text" % shown_path(self.path))
        # The text pv check reads: line endings kept, a leading BOM dropped. Every excerpt is a substring of it.
        if self.text.startswith("\ufeff"):
            self.text = self.text[1:]
        self.lines = self.text.split("\n")
        self.starts = []
        pos = 0
        for ln in self.lines:
            self.starts.append(pos)
            pos += len(ln) + 1

    @property
    def n_lines(self):
        n = len(self.lines)
        return n - 1 if n and self.lines[-1] == "" else n

    @property
    def doc(self):
        if self._doc is None:
            self._doc = segment(self.text)
        return self._doc

    def line_of(self, offset):
        lo, hi = 0, len(self.starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.starts[mid] <= offset:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1

    def locate(self, excerpt, line):
        """Start offset of the excerpt when it begins on that line, else None."""
        if not excerpt or not (1 <= line <= len(self.lines)):
            return None
        ls = self.starts[line - 1]
        le = ls + len(self.lines[line - 1])
        i = self.text.find(excerpt, ls)
        while i >= 0 and i <= le:
            if i < le or (i == le and not self.lines[line - 1]):
                return i
            i = self.text.find(excerpt, i + 1)
        return None

    def excerpt_problem(self, excerpt, line):
        """Why the excerpt is not a literal substring at its line, or None when it is."""
        if self.locate(excerpt, line) is not None:
            return None
        found = []
        i = self.text.find(excerpt)
        while i >= 0 and len(found) < 5:
            found.append(self.line_of(i))
            i = self.text.find(excerpt, i + 1)
        if found:
            lines = [str(x) for x in sorted(set(found))]
            return "is not on line %d. It starts on line %s. Give that line or quote text that starts on line %d" % (
                line, " and ".join(lines) if len(lines) < 3 else _ids(lines), line)
        span = find_span(self.text, excerpt)
        if span is not None:
            return ("matches line %d only with whitespace or line breaks changed. Copy it character for "
                    "character from one line" % self.line_of(span[0]))
        return "is not in the draft. Copy it character for character from line %d" % line

    def map_units(self):
        """Every unit the fact map holds: the units pv segment finds. A piece draft holds no front matter."""
        if self._map_units is None:
            self._map_units = [u for u in self.doc.units if u.kind in MAP_UNIT_KINDS]
        return self._map_units

    def title_unit(self):
        """The draft's title: its first H1 heading, an ATX "# " line or a setext heading underlined with "=", as a
        unit of pv segment. None when the draft has no H1."""
        for u in self.doc.units:
            if u.kind != "heading":
                continue
            raw = self.lines[u.line - 1].rstrip("\r") if u.line - 1 < len(self.lines) else ""
            # A setext heading's text may run over several lines; its underline is the line after the last.
            under = self.lines[u.end_line].rstrip("\r") if u.end_line < len(self.lines) else ""
            if re.match(r" {0,3}#(?:[ \t]|$)", raw) or (not re.match(r" {0,3}#{1,6}(?:[ \t]|$)", raw)
                                                       and re.match(r" {0,3}=+[ \t]*$", under)):
                return u
        return None

    def label_cells(self):
        """Unit numbers of the table cells that label a table, those in its header row or its first column.

        A row is a header when a delimiter row follows it, as Markdown has it. A cell is in the first column
        when it starts before the row's first unescaped pipe outside a code span, the split pv segment uses."""
        doc, out = self.doc, set()
        raw = self.text.split("\n")
        for b in doc.blocks:
            if b.kind != "table" or not b.units:
                continue
            first = b.lines[0][0]
            header = first < len(raw) and bool(RE_TABLE_SEP.match(raw[first].strip()))
            rows = []
            for ln, cs, ce in b.lines:
                cut = next((k for k in range(cs, ce)
                            if doc.masked[k] == "|" and (k == 0 or doc.struct[k - 1] != "\\")), ce)
                rows.append((ln, cs, ce, cut))
            for u in b.units:
                for ln, cs, ce, cut in rows:
                    if cs <= u.start <= ce:
                        if (header and ln == first) or u.start < cut:
                            out.add(u.n)
                        break
        return out

    def paragraphs(self):
        """Paragraph index to (first line, last line), over every unit."""
        out = {}
        for u in self.doc.units:
            a, b = out.get(u.para, (u.line, u.end_line))
            out[u.para] = (min(a, u.line), max(b, u.end_line))
        return dict(sorted(out.items()))

    def voice_paragraphs(self, brief=None):
        """The paragraphs a voice reader answers for: those holding a sentence, a code-lead-in or a list item. A
        quoted block that is not a verified quotation of the brief counts too, since that is the writer's prose."""
        prose = {u.para for u in self.doc.units if u.kind in VOICE_PARA_KINDS}
        prose |= {u.para for q in quotations(self, brief)[1] for u in q["block"].units}
        return {k: v for k, v in self.paragraphs().items() if k in prose}

    def left_out(self, brief=None, scan=None):
        """What this draft holds that the fact map or the voice paragraphs leave out, as {reader: [phrase]}. The
        code assets and link definitions come from the scan of the raw lines, so an indented
        footnote paragraph, which the scan refuses, is never counted as code."""
        sc = scan or scan_draft(self, brief)
        doc = self.doc
        blocks = [b for b in doc.blocks if b.kind in ("heading", "caption", "table") and b.units]
        count = lambda kind: sum(1 for b in blocks if b.kind == kind)
        code = len(sc.code_assets)
        verified = len(quotations(self, brief)[0])
        facts = ([_plural(code, "code asset")] if code else []) + (
            [_plural(sc.link_definitions, "link definition")] if sc.link_definitions else [])
        voice = ["%s" % _plural(n, word) for n, word in (
            (count("heading"), "heading"), (count("caption"), "caption"), (count("table"), "table"),
            (verified, "verified quotation"), (code, "code asset")) if n]
        return {"facts": facts, "voice": voice}

    def html_text(self):
        """(first line, words) for each HTML block that holds text a reader would see.

        An HTML block runs from the line pv segment marks html to the next line of any other block. Comments,
        scripts and styles are hidden from a reader. Tags are not text, but an alt attribute is."""
        doc = self.doc
        owned = {ln for b in doc.blocks for ln, _, _ in b.lines}
        out = []
        for b in doc.blocks:
            if b.kind != "html" or not b.lines:
                continue
            first = last = b.lines[0][0]
            if first > len(self.lines) or RE_LINKDEF.match(self.lines[first - 1]):
                continue
            while last < len(self.lines) and last + 1 not in owned:
                last += 1
            text = RE_HTML_HIDDEN.sub(" ", "\n".join(self.lines[first - 1:last]))
            alts = [next(g for g in m.groups() if g is not None) for m in RE_ALT_ATTR.finditer(text)]
            seen = _html.unescape(RE_ANY_TAG.sub(" ", text))
            words = count_words(seen) + sum(count_words(_html.unescape(a)) for a in alts)
            if words:
                out.append((first, words))
        return out

    def numbered(self):
        width = len(str(max(1, self.n_lines)))
        return "\n".join("%*d  %s" % (width, n, visible(self.lines[n - 1].rstrip("\r")))
                         for n in range(1, self.n_lines + 1))


# What a piece draft may hold -----------------------------------------------
#
# The gate's condition "the draft holds only what pv reads" rests on a scan of the raw lines that is kept
# deliberately simple and does not use pv segment. A piece is markdown prose with a few kinds of block. A fence
# is the block of a code asset of the brief, with the asset's marker on the line above it. A comment stands
# alone on its line. A link definition is the strict one-line form, there is no front matter and code is
# never indented. The scan names whatever breaks one of those rules. Then every line holding a letter or a
# digit has to be inside a unit pv segment reports, a code asset, a whole-line comment, a link definition or
# nothing else. A line where the scan and pv segment disagree is then in neither, so it fails.

RE_FENCE_OPEN = re.compile(r"(`{3,}|~{3,})(.*)$")
RE_QUOTE_MARK = re.compile(r" {0,3}> ?")
RE_LIST_MARK = re.compile(r"([-*+]|\d{1,9}[.)])(?:( {1,4})(?=\S)|[ \t]*$)")
RE_LINKDEF_LIKE = re.compile(r"\[(?:[^\]\\]|\\.)*\]:")
RE_FOOTNOTE_DEF = re.compile(r"\[\^[^\]\s]+\]:")
RE_LINKDEF_STRICT = re.compile(
    r"\[((?:[^\[\]\\]|\\.)+)\]:[ \t]*(<[^<>\n]*>|[^\s<>]+)(?:[ \t]+(\"[^\"\n]*\"|'[^'\n]*'|\([^()\n]*\)))?[ \t]*$")
# A destination that looks like a URL or a path: a scheme, a path from the root or the current directory, an
# anchor or a name with a slash or a dot in it.
RE_DESTINATION = re.compile(r"(?:[A-Za-z][A-Za-z0-9+.-]*:\S+|[/#]\S*|\.{1,2}/\S*|[\w%~+-]+(?:[./][\w%~#?&=+-]+)+)$")
RE_WORD_CHAR = re.compile(r"[^\W_]")
RE_HTML_START = re.compile(r"</?[A-Za-z][\w-]*(?:\s|/?>|$)|<[!?]")
# A title in an inline link or image: [text](destination "title").
RE_MD_TITLE = re.compile(r"\]\(\s*(?:<[^>\n]*>|[^)\s]+)\s+(\"[^\"\n]*\"|'[^'\n]*'|\([^()\n]*\))\s*\)")
# A first line that opens front matter in some renderer or static site generator (YAML ---, TOML +++, JSON or
# Hugo ;;;) or that renders as a thematic break. pv strips all whitespace before matching it.
RE_FRONT_OPENER = re.compile(r"(?:-{3,}|\+{3,}|;{3,}|\*{3,}|_{3,}|(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})")
# Asset kinds whose block in the draft may be a fence (IN_DRAFT_KINDS).
FENCE_ASSET_KINDS = ("code", "chart", "diagram")


def _indent(s):
    """(columns, characters) of the leading whitespace of s, a tab reaching the next multiple of 4."""
    col = 0
    for i, ch in enumerate(s):
        if ch == " ":
            col += 1
        elif ch == "\t":
            col += 4 - col % 4
        else:
            return col, i
    return col, len(s)


def _unquote(line):
    """(the line without its quote markers, how many quote levels it is in)."""
    depth = 0
    while True:
        m = RE_QUOTE_MARK.match(line)
        if not m:
            return line, depth
        line, depth = line[m.end():], depth + 1


def _whole_comment(s):
    """Whether s is one HTML comment and nothing else, opened and closed on this line."""
    t = s.strip()
    return len(t) >= 7 and t.startswith("<!--") and t.endswith("-->") and t.count("<!--") == 1 \
        and t.count("-->") == 1


def fence_assets(brief):
    """Ids of the assets of the brief whose block in the draft may be a fence."""
    out = []
    for a in (brief or {}).get("assets") or [] if isinstance(brief, dict) else []:
        if isinstance(a, dict) and isinstance(a.get("id"), str) and a.get("kind") in FENCE_ASSET_KINDS \
                and not (a.get("path") or "").strip():
            out.append(a["id"])
    return out


# Characters a draft may not hold anywhere. A bidi control shows text in an order no reader of pv sees; a
# zero-width or other invisible character hides words or splits them; a control does either. A tab is allowed.
RE_DRAFT_HIDDEN = re.compile(char_class(UNPRINTABLE - {0x09}))
# Every image in a draft, inline or reference style, outside code spans. Its target is checked separately.
RE_ANY_IMAGE = re.compile(r"!\[(?:[^\]\\]|\\.)*\](?:\(\s*(?:<([^>]*)>|([^)\s]*))[^)]*\)|\[[^\]]*\])?")
# A data: URL as the target of an image, a link, a link definition, an autolink or an HTML attribute.
RE_DATA_URL = re.compile(r"(?:\]\(\s*<?|\]:\s*<?|<|\b(?:src|srcset|href|poster|data|xlink:href)\s*=\s*[\"']?)\s*data:",
                         re.I)
RE_CODE_SPAN = re.compile(r"(`+)(?:(?!\1).)+?\1")
IMAGE_ASSET_KINDS = ("screenshot", "chart", "diagram")


def image_assets(brief):
    """Ids of the assets of the brief an image may show."""
    return [a["id"] for a in (brief or {}).get("assets") or [] if isinstance(brief, dict)
            and isinstance(a, dict) and isinstance(a.get("id"), str) and a.get("kind") in IMAGE_ASSET_KINDS]


# The info string of a code asset's fence: nothing, or one word naming the language, as Markdown renderers read it.
RE_FENCE_INFO = re.compile(r"[A-Za-z0-9_+#.-]{0,32}")


def visible(text):
    """Text with every character a draft may not hold written as <U+XXXX>, so a pack or a message never prints
    a bidi control or an invisible character raw. Tabs and line breaks stay."""
    return _visible(text)


class DraftScan:
    """What scan_draft found in a draft's raw lines."""

    def __init__(self):
        self.problems = []        # (line, what is wrong and what to write instead)
        self.allowed = {}         # line -> what holds it outside a unit
        self.reported = set()     # lines a problem already names
        self.code_assets = []     # {"id", "line", "end", "info", "body"} for each declared fence
        self.titles = []          # (line, title) of each inline link or image title
        self.footnotes = 0        # indented footnote continuation lines
        self.link_definitions = 0
        self.comments = 0

    def fail(self, line, msg, lines=None):
        self.problems.append((line, msg))
        self.reported.update(lines if lines is not None else [line])


def scan_draft(draft, brief=None):
    """Scan the raw lines of a draft for what a piece may not hold, without pv segment. See the section note."""
    sc = DraftScan()
    lines = [ln[:-1] if ln.endswith("\r") else ln for ln in draft.lines[:draft.n_lines]]
    n = len(lines)
    for k, ln_text in enumerate(lines):
        hidden = sorted({"U+%04X" % ord(c) for c in RE_DRAFT_HIDDEN.findall(ln_text)})
        if hidden:
            sc.fail(k + 1, "line %d holds %s, which a reader does not see or sees reordered, so the text shown is not "
                           "the text pv reads; remove %s" % (k + 1, _join_and(hidden), "it" if len(hidden) == 1
                                                             else "them"))
    if getattr(draft, "raw", b"").startswith(b"\xef\xbb\xbf"):
        # A byte order mark is U+FEFF too. pv and most renderers drop it, but it is a zero-width character, so a
        # draft starts without one; the writer saves the file as UTF-8 with no BOM.
        sc.fail(1, "line 1 starts with U+FEFF, a byte order mark; a draft holds no zero-width character, so save "
                   "the file as UTF-8 without a BOM")
    image_ids = image_assets(brief)
    images_used = {}
    start = 0
    if lines and RE_FRONT_OPENER.fullmatch(lines[0].strip()):
        # A piece draft holds no front matter. Every renderer reads this line differently (a rule, the start of
        # YAML or TOML), so pv refuses it rather than guess. The publication's metadata lives in the brief.
        sc.fail(1, "line 1 is %s, which opens front matter or draws a rule; a piece draft holds no front matter, "
                   "so the publication's metadata lives in the brief. Start the draft with its title"
                % _short(lines[0].strip(), 20))
    ids = fence_assets(brief)
    used = {}
    stack = []          # content columns of the open list items
    para = False        # the line before is paragraph text, so an indented line continues it
    footnote = False    # inside a footnote definition
    blank_before = True
    i = start
    while i < n:
        raw, ln = lines[i], i + 1
        if not raw.strip():
            para, blank_before = False, True
            i += 1
            continue
        body, depth = _unquote(raw)
        col, cut = _indent(body)
        content = body[cut:]
        if depth:
            stack = []
        elif blank_before:
            while stack and col < stack[-1]:
                stack.pop()
        base = stack[-1] if stack and col >= stack[-1] else 0
        eff = col - base
        if eff >= 4 and not para:
            if footnote and not depth:
                sc.footnotes += 1
                sc.fail(ln, "line %d continues a footnote in an indented paragraph, which a renderer without "
                            "footnotes shows as code; pv reads a footnote as one paragraph, so join this text to "
                            "the footnote's first line" % ln)
            else:
                sc.fail(ln, "line %d: indent of 4 or more makes this line code in a renderer; pv reads only "
                            "fenced code in a piece" % ln)
            para, blank_before = False, False
            i += 1
            continue
        if eff < 4:
            footnote = bool(RE_FOOTNOTE_DEF.match(content)) or (footnote and not blank_before)
        fence = RE_FENCE_OPEN.match(content) if eff < 4 else None
        if fence and not (fence.group(1)[0] == "`" and "`" in fence.group(2)):
            mark, info = fence.group(1), fence.group(2).strip()
            close, stop = None, n
            for j in range(i + 1, n):
                b2, d2 = _unquote(lines[j])
                if depth and d2 < depth and lines[j].strip():
                    stop = j
                    break
                c2, cut2 = _indent(b2)
                t2 = b2[cut2:].rstrip()
                if base and lines[j].strip() and c2 < base:
                    stop = j
                    break
                if c2 - base < 4 and len(t2) >= len(mark) and set(t2) == {mark[0]}:
                    close = j
                    break
            last = close + 1 if close is not None else stop
            block = list(range(ln, last + 1))
            if close is None:
                sc.fail(ln, "line %d opens a fence that never closes, so a renderer shows what follows as code; "
                            "close it" % ln, block)
            elif depth:
                sc.fail(ln, "line %d opens a fence inside a quoted block; a code asset stands on its own outside "
                            "any quote" % ln, block)
            else:
                prev = lines[i - 1] if i > 0 else ""
                aid = next((x for x in ids if _whole_comment(prev)
                            and re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(x), prev)), None)
                if aid and aid not in used and not RE_FENCE_INFO.fullmatch(info):
                    sc.fail(ln, 'line %d gives the fence of code asset %s the info string "%s", which is more than '
                                'a language; a code asset\'s fence carries at most one word, its language. Anything '
                                'you want to say about the code goes outside the fence'
                            % (ln, aid, _short(visible(info), 40)), block)
                elif aid and aid not in used:
                    used[aid] = ln
                    sc.code_assets.append({"id": aid, "line": ln, "end": last, "info": info,
                                           "body": lines[i + 1:last - 1]})
                    for k in block:
                        sc.allowed[k] = "code asset %s" % aid
                elif aid:
                    sc.fail(ln, "line %d opens a second block for code asset %s, whose block is on line %d; a "
                                "code asset has one block" % (ln, aid, used[aid]), block)
                else:
                    sc.fail(ln, "line %d opens a fence that is no code asset of the brief; put a code asset's "
                                "marker (%s) on the line above it, or write the text as prose" % (
                                    ln, "<!-- %s -->" % ids[0] if ids else "<!-- A1 --> for an asset of kind code"),
                            block)
            i = last if close is not None else stop
            para, blank_before = False, False
            continue
        if "<!--" in raw or "-->" in raw:
            t = content.strip()
            if not depth and eff < 4 and _whole_comment(t):
                sc.allowed[ln] = "comment"
                sc.comments += 1
            elif depth:
                sc.fail(ln, "line %d holds a comment inside a quoted block, where a renderer may show it; a comment "
                            "stands on a line of its own outside any quote" % ln)
            elif t.startswith("<!--") and "-->" not in t[4:]:
                sc.fail(ln, "line %d opens a comment that does not close on that line; a comment opens and "
                            "closes on a line of its own" % ln)
            elif t.startswith("<!--") or t.endswith("-->"):
                sc.fail(ln, "line %d holds a comment beside other text; give the comment a line of its own, "
                            "since a renderer may show the text and pv does not read it" % ln)
            else:
                sc.fail(ln, "line %d holds <!-- or --> outside a comment of its own line, which can hide the text "
                            "after it; write those characters only inside a code asset" % ln)
            para, blank_before = False, False
            i += 1
            continue
        if eff < 4 and RE_LINKDEF_LIKE.match(content) and not RE_FOOTNOTE_DEF.match(content):
            m = RE_LINKDEF_STRICT.match(content)
            dest = m.group(2)[1:-1] if m and m.group(2).startswith("<") else (m.group(2) if m else "")
            if m and not para and dest and RE_DESTINATION.match(dest):
                if dest.strip().lower().startswith("data:"):
                    sc.fail(ln, "line %d links a data: URL, whose content no reader of pv sees; link a file of the "
                                "project instead" % ln)
                elif m.group(3):
                    sc.fail(ln, 'line %d gives a link definition the title %s, which a reader sees as a tooltip '
                                'and pv does not read; drop the title' % (ln, _short(m.group(3), 60)))
                else:
                    sc.allowed[ln] = "link definition"
                    sc.link_definitions += 1
                para = False
            else:
                sc.fail(ln, "line %d starts like a link definition but renders as a paragraph; a definition is "
                            "[label]: destination on a line of its own, so write any other text as a sentence"
                            % ln)
                para = True
            blank_before = False
            i += 1
            continue
        for m in RE_MD_TITLE.finditer(content):
            sc.titles.append((ln, m.group(1)[1:-1]))
        bare = RE_CODE_SPAN.sub(lambda m: " " * len(m.group(0)), content)
        if RE_DATA_URL.search(bare):
            sc.fail(ln, "line %d links a data: URL, whose content no reader of pv sees; link a file of the project "
                        "instead" % ln)
        elif RE_ANY_IMAGE.search(bare):
            prev = next((lines[j] for j in range(i - 1, -1, -1) if lines[j].strip()), "")
            aid = next((x for x in image_ids if _whole_comment(prev)
                        and re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(x), prev)), None)
            shown = len(RE_ANY_IMAGE.findall(bare))
            if aid is None or i == 0 or not lines[i - 1].strip() == prev.strip():
                sc.fail(ln, "line %d shows an image that is no asset of the brief; declare it as an asset of kind "
                            "screenshot, chart or diagram and put its marker (<!-- A1 -->) on the line directly "
                            "above the image" % ln)
            elif shown > 1:
                sc.fail(ln, "line %d shows %d images under the marker of %s; an image asset is one image, so give "
                            "each its own asset and marker" % (ln, shown, aid))
            elif aid in images_used:
                sc.fail(ln, "line %d shows image asset %s again, whose image is on line %d; an image asset is shown "
                            "once" % (ln, aid, images_used[aid]))
            else:
                images_used[aid] = ln
        if not depth and eff < 4:
            item = RE_LIST_MARK.match(content)
            if item:
                while stack and stack[-1] > col:
                    stack.pop()
                stack.append(col + len(item.group(1)) + (len(item.group(2)) if item.group(2) else 1))
        para = not re.match(r"#{1,6}(?:\s|$)", content)
        blank_before = False
        i += 1
    return sc


def draft_problems(draft, brief=None, scan=None):
    """(scan, problems) for the gate's condition "the draft holds only what pv reads". The scan's own findings,
    then every line with a letter or a digit on it that no unit, code asset, comment, link definition or front
    matter holds."""
    sc = scan or scan_draft(draft, brief)
    units = draft.map_units()
    covered = set(sc.allowed)
    for u in units:
        covered.update(range(u.line, u.end_line + 1))
    problems = list(sc.problems)
    reported = set(sc.reported)
    for ln, title in sc.titles:
        t = normalize_ws(title)
        if t and not any(u.line <= ln <= u.end_line and t in normalize_ws(u.text) for u in units):
            problems.append((ln, 'line %d gives an image or link the title "%s", which a reader sees as a tooltip '
                                 'and pv does not read; drop the title or put the words in the text'
                             % (ln, _short(t, 60))))
            reported.add(ln)
    for ln in range(1, draft.n_lines + 1):
        if ln in covered or ln in reported:
            continue
        s = draft.lines[ln - 1].rstrip("\r")
        if not RE_WORD_CHAR.search(s):
            continue
        body = _unquote(s)[0].strip()
        if RE_HTML_START.match(body):
            problems.append((ln, "line %d holds HTML, which pv does not read; write it as markdown" % ln))
        else:
            problems.append((ln, 'line %d holds "%s", which is in no unit pv reads; write it as a sentence, a list '
                                 'item, a heading or a table' % (ln, _short(body, 40))))
    return sc, sorted(problems)


CODE_ASSET_RULE = ("A code asset's text is the brief's. Its fence holds the asset's content exactly, line for "
                   "line, under the asset's marker. Paste it and do not change a character; the fence may carry "
                   "one word after its opening backticks, the language. The gate compares the two after line endings and trailing spaces and fails on "
                   "the first line that differs. Anything you want to say about the code goes outside the fence.")


# What the writer pack tells the writer a draft may hold. Each rule is one the gate's condition "the draft holds
# only what pv reads" enforces.
DRAFT_RULES = (
    "- Every line with words on it is in a sentence, a list item, a heading, a table, a caption or a quoted block. "
    "pv reads those and nothing else.",
    "- A fenced block is the block of a code asset of the brief, with the asset's marker (<!-- A1 -->) on the line "
    "directly above it. Any other fence fails. So does a fence that never closes.",
    "- No line is indented 4 spaces or a tab, except to continue a list item. A renderer shows such a line as code.",
    "- A comment stands alone on its line and closes there. The characters <!-- and --> appear nowhere else, not "
    "even in a code span.",
    "- A link definition is [label]: destination on a line of its own, with no title.",
    "- No front matter. The draft starts with its title; the publication's metadata lives in the brief.",
    "- No HTML. pv does not read it.",
    "- A quoted block is someone else's words only when its text is a quote of the brief (a fact's source.quote or "
    "a stance quote). Any other quoted block is your prose and pv reads it as such. Verified quotations may hold "
    "at most a quarter of the words unless the dial piece.max_quoted_share says otherwise.",
)


def quoted_blocks(draft):
    """(first line, last line, text, words) for each quoted block pv segment finds, its text with the quote
    markers gone and the whitespace collapsed."""
    out = []
    for b in draft.doc.blocks:
        if b.kind == "blockquote" and b.units:
            out.append((b.lines[0][0], b.lines[-1][0], normalize_ws(" ".join(u.text for u in b.units)),
                        sum(u.words for u in b.units), b))
    return out


def brief_quotes(brief):
    """(id, quote) for every source.quote of a fact and every stance quote of the brief, whitespace collapsed."""
    out = []
    b = brief if isinstance(brief, dict) else {}
    for f in b.get("facts") or [] if isinstance(b.get("facts"), list) else []:
        src = f.get("source") if isinstance(f, dict) and isinstance(f.get("source"), dict) else {}
        if isinstance(f, dict) and isinstance(f.get("id"), str) and _nonempty(src.get("quote")):
            out.append((f["id"], normalize_ws(src["quote"])))
    for s in b.get("stance") or [] if isinstance(b.get("stance"), list) else []:
        if isinstance(s, dict) and isinstance(s.get("id"), str) and _nonempty(s.get("quote")):
            out.append((s["id"], normalize_ws(s["quote"])))
    return out


def quotations(draft, brief):
    """(verified, prose): the quoted blocks whose text is a quote of the brief, each with the id it quotes, then
    the rest. A verified quotation is someone else's words; any other quoted block is the writer's prose."""
    quotes = brief_quotes(brief)
    verified, prose = [], []
    for first, last, text, words, b in quoted_blocks(draft):
        fid = next((i for i, q in quotes if q and q == text), None)
        (verified if fid else prose).append({"line": first, "end": last, "words": words, "id": fid, "block": b})
    return verified, prose


def piece_words(draft, brief):
    """The words of a piece draft as the gate counts them: every unit pv segment finds outside code and front
    matter, a quoted block included unless it is a verified quotation."""
    return draft.doc.word_count() + sum(q["words"] for q in quotations(draft, brief)[1])


def piece_check(draft, store, brief, **kw):
    """pv check of a piece draft, the one read pv check, the check artifact, the packs and the gate all use.

    It reads the draft as it is, with quotes_as_prose naming every quoted block that is no verified quotation
    of the brief. pv segment reads those as the writer's sentences, so every detector reads them. A verified
    quotation stays someone else's words. It always runs under the time limit of limits.check_seconds,
    so a draft that cannot be read in time gets a U-TIMEOUT block finding and fails, never a command that
    hangs."""
    res = C.check_with_voice(draft.text, store, bounded=True, path=str(draft.path), source_sha=draft.sha,
                             quotes_as_prose=prose_quote_ranges(draft, brief), **kw)
    return authors_words(res, draft, brief)


def prose_quote_ranges(draft, brief):
    """(first line, last line) of each quoted block that is the writer's prose: every one but a verified
    quotation of the brief."""
    return [(q["line"], q["end"]) for q in quotations(draft, brief)[1]]


def stance_spans(draft, brief):
    """(start, end, stance id) of each place the draft reproduces a stance quote of the brief, whitespace aside."""
    out = []
    for o in (brief or {}).get("stance") or [] if isinstance(brief, dict) else []:
        q = o.get("quote") if isinstance(o, dict) else None
        if not isinstance(q, str) or not isinstance(o.get("id"), str) or quote_words(q) < MIN_QUOTE_WORDS:
            continue
        rx = re.compile(r"\s+".join(re.escape(t) for t in q.split()))
        out += [(m.start(), m.end(), o["id"]) for m in rx.finditer(draft.text)]
    return out


def authors_words(res, draft, brief):
    """A pv check finding whose words all lie inside a stance quote the draft reproduces is the author's own
    phrase. It becomes a candidate with the note "the author's words, stance O2", never a block or a warn. A read
    code (U-) and the locked floor (F-DASH, F-ATTR) are left as they are."""
    spans = stance_spans(draft, brief)
    if not spans or res is None:
        return res
    for k, f in enumerate(res.findings):
        if f.get("severity") == "candidate" or str(f.get("code", "")).startswith("U-") \
                or f.get("code") in detect.LOCKED_BLOCK:
            continue
        a, b = f.get("start"), f.get("end")
        sid = next((sid for x, y, sid in spans if isinstance(a, int) and isinstance(b, int) and x <= a and b <= y),
                   None)
        if sid is None:
            continue
        f["severity"] = "candidate"
        f["note"] = "the author's words, stance %s" % sid
        f["message"] = "%s (the author's words, stance %s)" % (f.get("message") or "", sid)
        if k < len(res.hits):
            res.hits[k].severity = "candidate"
    return res


def check_for_cli(draft_path, store, **kw):
    """pv check of a draft that belongs to a piece, read as the gate reads it, or None for any other file. A
    piece whose brief does not pass validation raises BriefInvalid, so pv check prints the refusal and no counts."""
    try:
        piece = find_piece(draft_path)
    except FsError:
        raise
    except PvError:
        return None
    if piece is None:
        return None
    brief = piece.brief()
    draft = Draft(draft_path)
    if not draft.exists:
        raise PvError("no such file %s" % shown_path(draft_path))
    return piece_check(draft, store, brief, **kw)


def problems_detail(scan, problems, shown=6):
    """The detail of "the draft holds only what pv reads"."""
    if not problems:
        held = [_plural(n, w) for n, w in ((len(scan.code_assets), "code asset"), (scan.comments, "comment"),
                                           (scan.link_definitions, "link definition")) if n]
        return "every line with words is in a unit" + (", or in %s" % _join_and(held) if held else "")
    out = "; ".join(msg for _, msg in problems[:shown])
    if len(problems) > shown:
        out += "; and %d more (pv gate --json lists every one)" % (len(problems) - shown)
    return out


# What a read that did not finish says on the gate line. The codes come from pv check: U-TIMEOUT when a read ran
# out of time, U-TOOLONG for a unit too long to read, U-ERROR when the reader stopped and U-FLOOD when it found
# more than it could list.
READ_CODES = {
    "U-TIMEOUT": "pv could not read the draft in %s seconds",
    "U-TOOLONG": "a unit too long for pv to read as prose",
    "U-ERROR": "pv's reader stopped before it finished the draft",
    "U-FLOOD": "pv found more than it could list and stopped listing",
}


def check_counts_detail(res, counts, dials):
    """The detail of "pv check has zero block findings", naming every read that did not finish."""
    reads = [f for f in res.findings if f["severity"] == "block" and f["code"] in READ_CODES]
    if not reads:
        return "%d block, %d warn, %d candidate" % (counts["block"], counts["warn"], counts["candidate"])
    secs = "%g" % C.check_seconds(dials)
    named = ", ".join("%s at line %d, %s" % (f["code"], f["line"], READ_CODES[f["code"]] % secs
                                             if "%s" in READ_CODES[f["code"]] else READ_CODES[f["code"]])
                      for f in reads[:3])
    other = counts["block"] - len(reads)
    return "%d block: %s%s; %d warn, %d candidate" % (
        counts["block"], named, (" and %d other" % other) if other > 0 else "", counts["warn"],
        counts["candidate"])


# Brief -------------------------------------------------------------------

def brief_sha(brief):
    """sha256 of the canonical brief JSON with approval set to null."""
    b = dict(brief)
    b["approval"] = None
    return text_sha(json.dumps(b, sort_keys=True, ensure_ascii=False, separators=(",", ":")))


def approval_state(brief, piece=None):
    """('approved', approval), ('stale', approval), ('unrecorded', approval) or ('none', None).

    With a piece, an approval counts only when pv brief approve logged it for
    this brief sha, so an approval written into brief.json by hand does not.
    """
    a = brief.get("approval") if isinstance(brief, dict) else None
    if not a:
        return "none", None
    if not isinstance(a, dict) or a.get("brief_sha") != brief_sha(brief):
        return "stale", a
    if piece is not None and not approval_logged(piece, a):
        return "unrecorded", a
    return "approved", a


def approval_logged(piece, approval):
    return any(e.get("event") == "approve" and e.get("brief_sha") == approval.get("brief_sha")
               and e.get("quote") == approval.get("quote") and e.get("at") == approval.get("at")
               for e in piece.events())


def _nonempty(v):
    return isinstance(v, str) and bool(v.strip())


# The longest value an error or a decision line echoes back, so a pasted page never floods the terminal.
ECHO_LIMIT = 200


def _shown(v, limit=60):
    """A value quoted for a message: a string printable and in quotes, anything else as Python writes it."""
    return "'%s'" % printable(v, limit) if isinstance(v, str) else printable(repr(v), limit)


MAX_JSON_DEPTH = 32


def too_deep(obj, limit=MAX_JSON_DEPTH):
    """Whether a JSON value nests deeper than limit, found without recursion."""
    stack = [(obj, 1)]
    while stack:
        v, d = stack.pop()
        if isinstance(v, (dict, list)):
            if d > limit:
                return True
            stack.extend((x, d + 1) for x in (v.values() if isinstance(v, dict) else v))
    return False


def _num(n):
    """A whole number for a message. One too long to read is named by its size, never written out."""
    return str(n) if -10 ** 12 < n < 10 ** 12 else "a number of more than 12 digits"


def _h(v):
    """v when it can be looked up in a set or a dict, else None. A reader may put a list where an id belongs."""
    return v if isinstance(v, (str, int, float, bool)) else None


def _resolve_ref(root, ref):
    """Where a doc ref points: an absolute path as given, a relative one under the project. A ref is never
    home-expanded; validation refuses one that starts with ~."""
    p = Path(ref)
    return p if p.is_absolute() else Path(root) / p


def asset_path_problem(root, path):
    """Why an asset path is not a relative path inside the project, or None."""
    if len(path) > MAX_PATH_CHARS:
        return "is %d characters long, more than the %d a path may have" % (len(path), MAX_PATH_CHARS)
    if "\x00" in path:
        return "holds a NUL character"
    if path.startswith("~") or Path(path).is_absolute():
        return "must be relative to the project, not absolute"
    if root is None:
        return None
    try:
        fs_resolve(Path(root) / path, "the asset path").relative_to(fs_resolve(root, "the project"))
    except ValueError:
        return "leaves the project"
    except FsError as e:
        return "cannot be resolved (%s)" % e.why
    return None


def _stat_or_none(path):
    """os.stat of path, or None when nothing is there. Every other failure is raised for fs to name."""
    try:
        return os.stat(path)
    except FileNotFoundError:
        return None


def asset_file_ok(root, path):
    """(ok, why) for an asset file: relative, inside the project, a regular file with content."""
    why = asset_path_problem(root, path)
    if why:
        return False, why
    try:
        p = fs_resolve(Path(root) / path, "the asset file")
        st = fs("the asset file", p, _stat_or_none, p)
        if st is None:
            return False, "does not exist"
        if not stat.S_ISREG(st.st_mode):
            return False, "is not a regular file"
        if st.st_size == 0:
            return False, "is empty"
    except FsError as e:
        return False, "cannot be read (%s)" % e.why
    return True, None


class ReadIncomplete(PvError):
    """pv check did not finish reading the draft, so nothing that lists its units can be built. Exits 1, like a
    gate that fails, since the draft is what has to change."""
    exit_code = 1

    def __init__(self, res, what):
        found = [f for f in res.findings if f["code"] in READ_CODES and f["severity"] == "block"]
        f = found[0] if found else {"code": "U-TIMEOUT", "line": 1, "message": "pv did not finish reading the draft",
                                    "fix_hint": None}
        super().__init__("%s needs a full read of the draft and pv check did not finish one (%s at line %d, %s)%s"
                         % (what, f["code"], f["line"], printable(f["message"], DETAIL_LIMIT),
                            "; %s" % printable(f["fix_hint"], DETAIL_LIMIT) if f.get("fix_hint") else ""))


def require_full_read(res, what):
    """Raise ReadIncomplete when pv check stopped before it read every unit of the draft. A read that ran in a
    worker of its own comes back without its doc, so completeness is what the result says: it did not time out
    and holds no block finding of a read code (U-TIMEOUT, U-ERROR, U-TOOLONG, U-FLOOD)."""
    if getattr(res, "timed_out", False) or any(f.get("code") in READ_CODES and f.get("severity") == "block"
                                               for f in res.findings):
        raise ReadIncomplete(res, what)
    return res


class BriefInvalid(PvError):
    """A brief whose structure does not pass validation. No command reads it; the CLI prints the errors and
    exits 1."""
    exit_code = 1

    def __init__(self, piece, errors):
        self.errors = list(errors)
        shown = ["error: %s" % printable(e) for e in self.errors[:20]]
        if len(self.errors) > 20:
            shown.append("and %d more" % (len(self.errors) - 20))
        # Each line is printable, so the CLI prints one line of stderr for each.
        self.lines = (["the brief of piece %s does not pass validation, so pv reads nothing from it (%s):"
                       % (piece.slug, _plural(len(self.errors), "error"))] + shown
                      + ["fix it and run pv brief validate --piece %s" % piece.slug])
        super().__init__("\n".join(self.lines))


def structure_errors(brief):
    """The errors of a brief in itself, before any file or voice is consulted. A brief with none is safe for
    every command to read."""
    return validate_brief(brief, None, None)[0]


def validate_brief(brief, root, store=None):
    """Return (errors, warnings) for a brief dict. With root None the checks that read a file are skipped,
    which is what structure_errors runs."""
    errors, warnings = [], []
    E, W = errors.append, warnings.append
    if not isinstance(brief, dict):
        return ["the brief must be a JSON object"], []
    if brief.get("schema") != SCHEMA_BRIEF:
        E("schema must be %s" % SCHEMA_BRIEF)
    # The author approves the view, so the raw text may hold nothing the view hides or reorders.
    for field, text in _strings(brief):
        bad = control_chars(text, MULTILINE_ALLOW if _field_kind(field) in MULTILINE_FIELDS else "")
        if bad:
            E("%s holds %s, which the brief view would hide; remove %s%s" % (
                field, bad_chars_phrase(bad), "it" if len(bad) == 1 else "them",
                ". The field is one line; only %s may span lines" % ", ".join(MULTILINE_FIELDS)
                if {"U+000A", "U+000D"} & set(bad) else ""))
    for k in ("working_title", "publication", "register", "goal", "call_to_action", "angle"):
        if not _nonempty(brief.get(k)):
            E("%s must be a non-empty string" % k)
    for k in brief:
        if k not in BRIEF_KEYS:
            W("unknown key %s is ignored" % printable(k, ECHO_LIMIT))
    if store is not None and _nonempty(brief.get("register")):
        regs = (store.voice() or {}).get("registers") or {}
        if regs and brief["register"] not in regs:
            E("register %s is not a register of the voice (expected one of %s)"
              % (printable(brief["register"], ECHO_LIMIT), printable(", ".join(sorted(regs)), ECHO_LIMIT)))
    ln = brief.get("length")
    if not isinstance(ln, dict) or not all(isinstance(ln.get(k), int) and not isinstance(ln.get(k), bool)
                                           for k in ("min", "max")):
        E("length must be {\"min\": <words>, \"max\": <words>} with whole numbers")
    elif not all(LENGTH_BOUNDS[0] <= ln[k] <= LENGTH_BOUNDS[1] for k in ("min", "max")):
        E("length min and max must each be between %d and %d words (they are %s and %s)" % (
            LENGTH_BOUNDS + (_num(ln["min"]), _num(ln["max"]))))
    elif not ln["min"] <= ln["max"]:
        E("length min must not be above max (it is %d to %d)" % (ln["min"], ln["max"]))

    aud = brief.get("audience")
    if not isinstance(aud, dict):
        E("audience must be an object with %s" % ", ".join(AUDIENCE_TEXT + AUDIENCE_LISTS))
    else:
        for k in AUDIENCE_TEXT:
            if not _nonempty(aud.get(k)):
                E("audience.%s must be a non-empty string" % k)
        for k in AUDIENCE_LISTS:
            v = aud.get(k)
            if not isinstance(v, list) or not all(_nonempty(x) for x in v):
                E("audience.%s must be a list of non-empty strings" % k)
        for k in AUDIENCE_OPTIONAL_LISTS:
            if k not in aud:
                continue
            v = aud[k]
            if not isinstance(v, list) or not all(_nonempty(x) for x in v):
                E("audience.%s must be a list of non-empty strings, or left out" % k)
                continue
            # A line break is refused with every other control character of a one-line field, below.
            for n, x in enumerate(v):
                if len(x) > AUDIENCE_ENTRY_MAX:
                    E("audience.%s[%d] holds %d characters; each entry is a short line of at most %d"
                      % (k, n, len(x), AUDIENCE_ENTRY_MAX))
        if "origin" in aud or "from" in aud:
            _check_origin(aud, "audience", E)

    person = brief.get("person")
    if person is None:
        W("person is not set, so the writer does not know whether \"I\" is wanted (first, second or impersonal)")
    elif person not in PERSONS:
        E("person must be one of %s" % ", ".join(PERSONS))
    pr = brief.get("priority")
    if pr is not None and not _priority_ok(pr):
        E("priority must list %s once each, in the order they give way last to first "
          "(the default is %s)" % (", ".join(PRIORITY_ITEMS), ", ".join(DEFAULT_PRIORITY)))

    def id_list(key, prefix):
        items = brief.get(key)
        if not isinstance(items, list):
            E("%s must be a list" % key)
            return []
        seen, good = set(), []
        for n, it in enumerate(items):
            where = "%s[%d]" % (key, n)
            if not isinstance(it, dict):
                E(where + " must be an object")
                continue
            iid = it.get("id")
            if not isinstance(iid, str) or not re.fullmatch(prefix + r"[1-9]\d*", iid):
                E("%s id %s must look like %s1" % (where, _shown(iid), prefix))
                continue
            if iid in seen:
                E("%s repeats id %s" % (where, printable(iid, ECHO_LIMIT)))
                continue
            seen.add(iid)
            good.append(it)
        return good

    reqs = id_list("requirements", "Q")
    if isinstance(brief.get("requirements"), list) and not brief["requirements"]:
        E("requirements must hold at least one requirement, or the requirements reader has nothing to check")
    for r in reqs:
        w = "requirement %s" % r["id"]
        if not _nonempty(r.get("text")):
            E(w + " text must be the author's words")
        if r.get("kind") not in REQ_KINDS:
            E("%s kind must be one of %s" % (w, ", ".join(REQ_KINDS)))
        _check_origin(r, w, E)

    stance = []
    if "stance" in brief:
        stance = id_list("stance", "O")
        for o in stance:
            w = "stance %s" % o["id"]
            if not _nonempty(o.get("claim")):
                E(w + " claim must state the author's opinion or claim")
            if not _nonempty(o.get("quote")):
                E(w + " quote must hold the author's own words the claim comes from")
            elif quote_words(o["quote"]) < MIN_QUOTE_WORDS:
                E("%s quote must hold at least %d different words of the author's own" % (w, MIN_QUOTE_WORDS))
            if "ref" in o and not (_nonempty(o["ref"]) and len(o["ref"]) <= MAX_PATH_CHARS):
                E(w + " ref must name where the author said it, in at most %d characters" % MAX_PATH_CHARS)
            if "weight" in o:
                E(w + " carries weight, but a stance item is the author's own and the writer always uses it; "
                  "remove weight")

    facts = id_list("facts", "F")
    if isinstance(brief.get("facts"), list) and not brief["facts"]:
        E("facts must hold at least one fact, or no sentence of the draft can be supported")
    for f in facts:
        w = "fact %s" % f["id"]
        if not _nonempty(f.get("claim")):
            E(w + " claim must be a non-empty string")
        if "origin" in f or "from" in f:
            E(w + " carries %s, but a fact says where it comes from in source; remove %s" % (
                "origin" if "origin" in f else "from", "origin" if "origin" in f else "from"))
        if not isinstance(f.get("verified"), bool):
            E(w + " verified must be true or false")
        src = f.get("source")
        if not isinstance(src, dict):
            E(w + " source must be {\"type\", \"ref\", \"quote\"}")
            continue
        st = src.get("type")
        if st not in SOURCE_TYPES:
            E("%s source.type must be one of %s" % (w, ", ".join(SOURCE_TYPES)))
        if not _nonempty(src.get("ref")):
            E(w + " source.ref must name the file, command, URL or 'conversation'")
        elif src["ref"].lstrip().startswith("~"):
            E(w + " source.ref starts with ~, which pv never expands; give the path from the project root or "
                  "an absolute path")
            continue
        elif len(src["ref"]) > MAX_PATH_CHARS:
            E("%s source.ref is %d characters long, more than the %d a ref may have"
              % (w, len(src["ref"]), MAX_PATH_CHARS))
            continue
        if f.get("weight", "must") not in FACT_WEIGHTS:
            E("%s weight must be must or may (a may fact can be left out for length)" % w)
        if not isinstance(src.get("quote", ""), str):
            E(w + " source.quote must be a string")
        if st == "author" and not _nonempty(src.get("quote")):
            E(w + " has source type author, so source.quote must hold the author's own words")
        if f.get("verified") is True:
            if not _nonempty(src.get("quote")):
                E(w + " is verified, so source.quote must hold the quoted line or output")
            if not _nonempty(f.get("how")):
                E(w + " is verified, so how must say how it was checked")
            if st == "doc" and root is not None and _nonempty(src.get("ref")) and _nonempty(src.get("quote")):
                path = _resolve_ref(root, src["ref"])
                try:
                    found = fs_is_file(path, "source.ref")
                except FsError as e:
                    E("%s source.ref %s cannot be read (%s)" % (w, shown_path(src["ref"]), e.why))
                    continue
                if not found:
                    E("%s source.ref %s does not exist (resolved as %s)" % (
                        w, shown_path(src["ref"]), shown_path(path)))
                else:
                    try:
                        body = read_text_capped(path, "source.ref")
                    except FsError as e:
                        if "not UTF-8" in str(e):
                            W("%s source.ref %s is not UTF-8 text, so pv cannot confirm the quote" % (
                                w, shown_path(src["ref"])))
                        else:
                            E("%s source.ref %s cannot be read (%s)" % (w, shown_path(src["ref"]), e.why))
                    else:
                        if normalize_ws(src["quote"]) not in normalize_ws(body):
                            E("%s source.quote is not in %s. Copy the line from the file exactly"
                              % (w, shown_path(src["ref"])))
        elif f.get("verified") is False:
            W(w + " is unverified. Any sentence that uses it blocks the gate")
        if "how" in f and not isinstance(f["how"], str):
            E(w + " how must be a string")

    assets = id_list("assets", "A")
    for a in assets:
        w = "asset %s" % a["id"]
        if a.get("kind") not in ASSET_KINDS:
            E("%s kind must be one of %s" % (w, ", ".join(ASSET_KINDS)))
        for k in ("purpose", "shows", "near", "capture"):
            if not _nonempty(a.get(k)):
                E("%s %s must be a non-empty string" % (w, k))
        if not isinstance(a.get("path", ""), str):
            E(w + " path must be a string")
        elif a.get("kind") in FILE_ASSETS and not _nonempty(a.get("path")):
            E("%s is a %s, so path must name the image file" % (w, a.get("kind")))
        elif _nonempty(a.get("path")):
            why = asset_path_problem(root, a["path"])
            if why:
                E("%s path %s %s" % (w, shown_path(a["path"]), why))
        if a.get("status") not in ASSET_STATUSES:
            E("%s status must be one of %s" % (w, ", ".join(ASSET_STATUSES)))
        _validate_asset_content(a, w, root, E, W)
        if a.get("status") == "ready" and root is not None and _nonempty(a.get("path")) \
                and not asset_path_problem(root, a["path"]):
            ok, why = asset_file_ok(root, a["path"])
            if not ok:
                W("%s is marked ready but %s %s" % (w, shown_path(a["path"]), why))

    fact_ids = {f["id"] for f in facts}
    stance_ids = {o["id"] for o in stance}
    asset_ids = {a["id"] for a in assets}
    outline = id_list("outline", "S")
    used_f, used_a = set(), set()
    for s in outline:
        w = "outline %s" % s["id"]
        for k in ("heading", "purpose"):
            if not _nonempty(s.get(k)):
                E("%s %s must be a non-empty string" % (w, k))
        # A section routes facts and stance items alike, so facts takes F and O ids.
        for key, known, used in (("facts", fact_ids | stance_ids, used_f), ("assets", asset_ids, used_a)):
            v = s.get(key, [])
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                E("%s %s must be a list of ids" % (w, key))
                continue
            for x in v:
                if x not in known:
                    E("%s names %s %s, which the brief does not define" % (
                        w, "stance item" if key == "facts" and x.startswith("O") else key[:-1], x))
                used.add(x)
    near = {s["id"] for s in outline} | {s.get("heading") for s in outline if isinstance(s.get("heading"), str)}
    for a in assets:
        if _nonempty(a.get("near")) and a["near"] not in near:
            W("asset %s near %s is not an outline id or heading" % (a["id"], _shown(a["near"])))
    # A may fact belongs in a section when the writer has room for it. It belongs in none when the brief leaves
    # its place open. So only a must fact that no section routes is worth a warning.
    must_ids = {f["id"] for f in facts if f.get("weight", "must") == "must"}
    for f in sorted(must_ids - used_f):
        W("fact %s is in no outline section" % f)
    for o in sorted(stance_ids - used_f):
        W("stance %s is in no outline section" % o)
    for a in sorted(asset_ids - used_a):
        W("asset %s is in no outline section" % a)

    av = brief.get("avoid")
    if not isinstance(av, list) or not all(isinstance(x, str) for x in av):
        E("avoid must be a list of strings")

    ap = brief.get("approval")
    if ap is not None:
        if not isinstance(ap, dict):
            E("approval must be null or the object pv brief approve writes")
        else:
            if ap.get("by") != "author" or not _nonempty(ap.get("at")) or not _nonempty(ap.get("quote")) \
                    or not HEX64.fullmatch(str(ap.get("brief_sha", ""))):
                E("approval must be null or {\"by\": \"author\", \"at\", \"brief_sha\", \"quote\"} as pv brief "
                  "approve writes it; never write it by hand")
            elif quote_words(ap.get("quote")) < MIN_QUOTE_WORDS:
                E("approval quote must hold at least %d different words of the author's own" % MIN_QUOTE_WORDS)

    for line in brief_callouts(brief):
        W(line)
    return errors, warnings


def brief_callouts(brief):
    """What the brief itself makes likely to go wrong, said wherever the brief is approved, written or gated."""
    b = brief if isinstance(brief, dict) else {}
    facts = [f for f in b.get("facts") or [] if isinstance(f, dict)] if isinstance(b.get("facts"), list) else []
    stance = [o for o in b.get("stance") or [] if isinstance(o, dict)] if isinstance(b.get("stance"), list) else []
    out = []
    own = [f for f in facts if isinstance(f.get("source"), dict) and f["source"].get("type") == "author"]
    if b.get("person") == "first" and not own and not stance:
        out.append("nothing of the author's own to say, the draft will read as a paraphrase of its sources "
                   "(person is first, with no fact of source type author and no stance item)")
    must = [f for f in facts if f.get("weight", "must") == "must"]
    if facts and not must:
        out.append("no fact is required, so the gate checks none; make the facts the piece cannot do without must")
    ln = b.get("length")
    mx = ln.get("max") if isinstance(ln, dict) else None
    # Integer arithmetic only, on a number validation accepts, so no length can overflow it.
    if must and isinstance(mx, int) and not isinstance(mx, bool) and LENGTH_BOUNDS[0] <= mx <= LENGTH_BOUNDS[1] \
            and mx < MIN_WORDS_PER_MUST_FACT * len(must):
        out.append("%d must facts in at most %d words leaves %d words per fact; mark some may or raise the length"
                   % (len(must), mx, mx // len(must)))
    return out


def _check_origin(item, where, E):
    origin = item.get("origin")
    if origin not in ORIGINS:
        E("%s origin must be author (the author's own words) or derived (an agent's wording, with from quoting "
          "what the author said)" % where)
    elif origin == "derived" and not _nonempty(item.get("from")):
        E("%s is derived, so from must quote what the author said that it was written from" % where)
    elif origin == "derived" and quote_words(item["from"]) < MIN_QUOTE_WORDS:
        E("%s from must hold at least %d different words of the author's own, like any quote"
          % (where, MIN_QUOTE_WORDS))
    elif origin == "author" and "from" in item:
        E("%s is the author's own words, so it carries no from" % where)


def _priority_ok(pr):
    return (isinstance(pr, list) and len(pr) == len(PRIORITY_ITEMS) and all(isinstance(x, str) for x in pr)
            and set(pr) == set(PRIORITY_ITEMS))


def priority(brief):
    pr = brief.get("priority") if isinstance(brief, dict) else None
    return list(pr) if _priority_ok(pr) else list(DEFAULT_PRIORITY)


def priority_sentence(brief):
    """The priority as a plain sentence: what gives way first when voice, facts and length conflict."""
    order = priority(brief)
    return "when they conflict, %s gives way first, %s next and %s last." % (order[-1], order[-2], order[0])


def is_content_asset(a):
    """Whether an asset is a fenced block whose text the brief holds: code, chart or diagram with no path."""
    return isinstance(a, dict) and a.get("kind") in FENCE_ASSET_KINDS and not _nonempty(a.get("path"))


def content_lines(text):
    """The lines of a block's text as pv compares them: line endings and trailing whitespace dropped, blank lines
    at the end left out."""
    out = [ln.rstrip() for ln in str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while out and not out[-1]:
        out.pop()
    return out


def _validate_asset_content(a, w, root, E, W):
    """content and source of an asset. The text of a code asset is the brief's, so the author's approval covers
    it and the gate holds the draft's fence to it line by line."""
    content, src = a.get("content"), a.get("source")
    if not is_content_asset(a):
        for k in ("content", "source"):
            if k in a:
                E("%s carries %s, but only a fenced asset (code, chart or diagram with no path) has fixed text; a %s "
                  "is written by the writer and mapped by the fact reader, so remove %s"
                  % (w, k, printable(a.get("kind"), 20) if a.get("kind") in ASSET_KINDS else "file asset", k))
        return
    if content is None:
        if a.get("kind") == "code":
            E("%s is a code asset with no content. Its text is part of the brief, so the author's approval covers it "
              "and the gate holds the draft's fence to it: add \"content\" with the lines of the block exactly as "
              "the draft shows them. When they come from a document, add \"source\": {\"ref\": <file>, "
              "\"quote\": <the lines in that file>} as well. Approve the brief again after the change" % w)
        return
    if not isinstance(content, str) or not content_lines(content):
        E("%s content must hold the lines of the block, as a non-empty string" % w)
        return
    if src is None:
        W("%s has no source, so its content rests on the author's word" % w)
        return
    if not isinstance(src, dict) or set(src) - {"ref", "quote"} or not _nonempty(src.get("ref")) \
            or not _nonempty(src.get("quote")):
        E('%s source must be {"ref": <file in the project>, "quote": <the lines of the content in that file>}' % w)
        return
    if src["ref"].lstrip().startswith("~") or len(src["ref"]) > MAX_PATH_CHARS:
        E("%s source.ref must be a path from the project root or an absolute path of at most %d characters"
          % (w, MAX_PATH_CHARS))
        return
    if root is None:
        return
    path = _resolve_ref(root, src["ref"])
    try:
        found = fs_is_file(path, "source.ref")
        body = read_text_capped(path, "source.ref") if found else None
    except FsError as e:
        E("%s source.ref %s cannot be read (%s)" % (w, shown_path(src["ref"]), e.why))
        return
    if body is None:
        E("%s source.ref %s does not exist (resolved as %s)" % (w, shown_path(src["ref"]), shown_path(path)))
    elif normalize_ws(src["quote"]) not in normalize_ws(body):
        E("%s source.quote is not in %s. Copy the lines from the file exactly" % (w, shown_path(src["ref"])))


def unchecked_assets(brief, root):
    """Ids of the content assets whose text pv cannot confirm: no source, or a source quote pv did not find."""
    out = []
    for a in (brief or {}).get("assets") or [] if isinstance(brief, dict) else []:
        if not is_content_asset(a) or not isinstance(a.get("content"), str):
            continue
        errs = []
        _validate_asset_content(a, "", root, errs.append, errs.append)
        if errs:
            out.append(printable(a.get("id")))
    return out


def fence_mismatch(asset, brief):
    """Why a code asset's fence in the draft is not the content of its asset in the brief, or None."""
    a = next((x for x in (brief or {}).get("assets") or [] if isinstance(x, dict) and x.get("id") == asset["id"]),
             None)
    content = a.get("content") if isinstance(a, dict) else None
    if not isinstance(content, str) or not content_lines(content):
        return ("its asset in the brief has no content, so pv cannot tell what the block holds; add content to %s "
                "(pv brief validate says how)" % asset["id"])
    want, have = content_lines(content), content_lines("\n".join(asset["body"]))
    for k in range(max(len(want), len(have))):
        w = want[k] if k < len(want) else None
        h = have[k] if k < len(have) else None
        if w != h:
            line = asset["line"] + 1 + k
            if h is None:
                return "the block ends at draft line %d, but the brief's content goes on with \"%s\"" % (
                    line - 1, _short(w, 60))
            if w is None:
                return "line %d holds \"%s\", past the end of the brief's content" % (line, _short(h, 60))
            return "line %d holds \"%s\" where the brief's content has \"%s\"" % (
                line, _short(h, 60), _short(w, 60))
    return None


def _field_kind(field):
    """facts[23].source.quote as facts.source.quote, the form MULTILINE_FIELDS lists."""
    return re.sub(r"\[\d+\]", "", field)


def _strings(obj, where=""):
    """(field, text) for every string in a JSON value, the field written as facts[0].source.quote."""
    if isinstance(obj, str):
        yield where or "(the value)", obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _strings(v, "%s.%s" % (where, k) if where else str(k))
    elif isinstance(obj, list):
        for n, v in enumerate(obj):
            yield from _strings(v, "%s[%d]" % (where, n))


def origin_counts(brief):
    """(own, derived): items of the brief that carry an origin, counted by it. Stance items are the author's own."""
    b = brief if isinstance(brief, dict) else {}
    items = [r for r in b.get("requirements") or [] if isinstance(r, dict)]
    aud = b.get("audience")
    if isinstance(aud, dict):
        items.append(dict(aud, origin=aud.get("origin", "author")))
    derived = sum(1 for it in items if it.get("origin") == "derived")
    own = len(items) - derived + sum(1 for o in b.get("stance") or [] if isinstance(o, dict))
    return own, derived


def support_sheet(brief):
    """What a unit may rest on, by id: every fact and every stance item of the brief."""
    out = {}
    b = brief if isinstance(brief, dict) else {}
    for key in ("facts", "stance"):
        items = b.get(key)
        for it in items if isinstance(items, list) else []:
            if isinstance(it, dict) and isinstance(it.get("id"), str):
                out[it["id"]] = it
    return out


def brief_ids(brief):
    out = set()
    if isinstance(brief, dict):
        for key in ("requirements", "stance", "facts", "assets"):
            items = brief.get(key)
            for it in items if isinstance(items, list) else []:
                if isinstance(it, dict) and isinstance(it.get("id"), str):
                    out.add(it["id"])
    return out


def load_valid_brief(piece, store=None):
    brief = piece.brief()
    if brief is None:
        raise PvError("piece %s has no brief yet; write %s in the brief format" % (
            piece.slug, shown_path(piece.brief_file)))
    return brief


def unchecked_facts(brief, root):
    """Facts whose source pv cannot confirm. That is every type but doc, plus a doc fact whose quote pv did not find."""
    out = []
    for f in (brief or {}).get("facts") or []:
        if not isinstance(f, dict):
            continue
        src = f.get("source") if isinstance(f.get("source"), dict) else {}
        st = src.get("type")
        if st == "doc" and f.get("verified") is True and _nonempty(src.get("ref")) and _nonempty(src.get("quote")):
            path = _resolve_ref(root, src["ref"])
            try:
                if fs_is_file(path) and normalize_ws(src["quote"]) in normalize_ws(read_text_capped(path, "source.ref")):
                    continue
            except PvError:
                pass
        out.append((printable(f.get("id")), st))
    return out


# What a fact pv could not confirm rests on, by its source type.
RESTS_ON = (("author", "the author's word"), ("run", "a command run pv did not repeat"),
            ("web", "a web page pv does not fetch"), ("doc", "a document quote pv could not find"))


def unchecked_line(unchecked):
    """2 facts rest on the author's word (F1, F2); 1 fact rests on a web page pv does not fetch (F5)."""
    parts = []
    for st, what in RESTS_ON + ((None, "a source pv could not check"),):
        ids = [fid for fid, t in unchecked if t == st or (st is None and t not in dict(RESTS_ON))]
        if ids:
            parts.append("%s on %s (%s)" % ("1 fact rests" if len(ids) == 1 else "%d facts rest" % len(ids), what,
                                           ", ".join(ids)))
    return "; ".join(parts)


def clear_stale_approval(piece, brief):
    state, ap = approval_state(brief)
    if state != "stale":
        return False
    brief = dict(brief)
    brief["approval"] = None
    _write(piece.brief_file, json.dumps(brief, indent=2, ensure_ascii=False) + "\n")
    piece.log({"event": "approval-cleared", "approved_at": ap.get("at") if isinstance(ap, dict) else None,
               "brief_sha": brief_sha(brief)})
    return True


def approve_brief(piece, quote, store=None):
    brief = load_valid_brief(piece, store)
    check_quote(quote, "approval")
    errors, _ = validate_brief(brief, piece.root, store)
    if errors:
        raise PvError("the brief has %s; fix them before approval: %s"
                      % (_plural(len(errors), "error"), "; ".join(errors)))
    sha = brief_sha(brief)
    brief = dict(brief)
    stamp = now()
    brief["approval"] = {"by": "author", "at": stamp, "brief_sha": sha, "quote": quote}
    _write(piece.brief_file, json.dumps(brief, indent=2, ensure_ascii=False) + "\n")
    piece.log({"event": "approve", "at": stamp, "brief_sha": sha, "quote": quote})
    return brief["approval"]


def _md_list(items):
    return "\n".join("- %s" % x for x in items) if items else "- (none)"


def _origin_mark(item, approved):
    """How render_brief marks an item an agent wrote from the author's words."""
    if item.get("origin") != "derived":
        return ""
    return ' [derived from "%s"%s]' % (_p(item.get("from")), ", approved by the author" if approved else "")


def _multi(value):
    return isinstance(value, str) and ("\n" in value or "\r" in value)


def _fenced(value, indent="    "):
    """A brief value as a fenced block, so no line of it starts a line of pv's own or opens markdown structure.

    The fence is longer than the longest run of backticks in the text it holds, so no line of the value can
    close it. A value that is not a string is shown as it would be on one line."""
    text = printable_block(value) if isinstance(value, str) else _p(value)
    ticks = "`" * max(3, max([len(m) for m in re.findall(r"`+", text)] + [0]) + 1)
    return [indent + ticks + "text"] + [indent + ln if ln else "" for ln in text.split("\n")] + [indent + ticks]


# What opens a block when it starts a line or a list item: a heading, a quote, a list, a fence, a table, HTML or
# a setext underline.
RE_BLOCK_START = re.compile(r"\s*(?:[#>|<=+*_~`-]|\d+[.)])")


def _lead(value):
    """A value that starts a list item, printable, with a backslash before a character that would open a block
    there, so the item shows the value as text."""
    text = _p(value)
    m = RE_BLOCK_START.match(text)
    if not m:
        return text
    i = len(m.group(0)) - 1 if not m.group(0).strip()[:1].isdigit() else m.end() - 1
    return text[:i] + "\\" + text[i:]


def _p(value):
    """A brief value for one line of rendered text. Brief text is the author's, but it is printed, so it is made
    printable like any other text that reaches a terminal."""
    return printable("" if value is None else value)


def render_brief(brief, slug=None, parts=None, with_approval=True, piece=None, draft=None):
    """The brief as markdown, every value on its own line made printable. parts limits the sections for packs.
    With a draft each asset also says where the draft holds it, as the gate finds it."""
    b = brief if isinstance(brief, dict) else {}
    parts = parts or ("frame", "audience", "purpose", "requirements", "stance", "facts", "assets", "outline",
                      "avoid")
    out = []
    title = _p(b.get("working_title")) or "(no working title)"
    out.append("# %s" % title)
    if slug:
        out.append("")
        out.append("Piece %s, brief sha %s." % (_p(slug), brief_sha(b)[:12]))
    state, ap = approval_state(b, piece)
    approved = state == "approved"
    if with_approval:
        out.append("")
        if approved:
            out.append('Approved by the author at %s. The author said "%s"' % (_p(ap.get("at")),
                                                                            printable(ap.get("quote"), QUOTE_LIMIT)))
        elif state == "stale":
            out.append("Not approved. The brief changed after the approval of %s, which no longer counts."
                       % (_p(ap.get("at")) if isinstance(ap, dict) else "an earlier version"))
        elif state == "unrecorded":
            out.append("Not approved. The approval in brief.json was not recorded by pv brief approve.")
        else:
            out.append("Not approved yet.")
        own, derived = origin_counts(b)
        if derived:
            out.append("%s in the author's own words and %s an agent derived from what the author said%s." % (
                _plural(own, "item"), _plural(derived, "item"),
                ", which the approval made the author's" if approved else "; approving the brief makes them the "
                                                                           "author's"))
    if "frame" in parts:
        ln = b.get("length") or {}
        out += ["", "## Frame", "",
                "- Publication: %s" % _p(b.get("publication")),
                "- Register: %s" % _p(b.get("register")),
                "- Length: %s to %s words" % (_p(ln.get("min", "?")), _p(ln.get("max", "?"))),
                "- Person: %s" % (_p(b.get("person")) or "not set"),
                "- Priority: %s" % priority_sentence(b)]
    if "publication" in parts:
        out += ["", "## Publication", ""] + _fenced(b.get("publication"), "")
    aud = b.get("audience") or {}
    if not isinstance(aud, dict):
        aud = {}
    if "audience" in parts:
        out += ["", "## Audience%s" % _origin_mark(aud, approved), "",
                "- Who: %s" % _p(aud.get("who")),
                "- Knows: %s" % _p(aud.get("knows"))]
        if aud.get("does_not_know"):
            out.append("- Does not know:")
            out += ["  - %s" % _lead(x) for x in aud.get("does_not_know")]
        out += ["- Uses today: %s" % _p(aud.get("uses_today")),
                "- Wants: %s" % _p(aud.get("wants")),
                "- Acts when: %s" % _p(aud.get("acts_when"))]
        out.append("- Insulted by:")
        out += ["  - %s" % _lead(x) for x in (aud.get("insulted_by") or ["(none)"])]
        out.append("- Not for:")
        out += ["  - %s" % _lead(x) for x in (aud.get("not_for") or ["(none)"])]
    if "insulted_by" in parts:
        out += ["", "## What insults the audience (audience.insulted_by)", "",
                _md_list([_lead(x) for x in aud.get("insulted_by") or []])]
    # A value that stands on a line of its own is fenced, so a value of backticks, a heading or a comment opens
    # nothing in the markdown around it.
    if "purpose" in parts:
        for head, key in (("Goal", "goal"), ("Call to action", "call_to_action"), ("Angle", "angle")):
            out += ["", "## %s" % head, ""] + _fenced(b.get(key), "")
    if "call_to_action" in parts:
        out += ["", "## Call to action", ""] + _fenced(b.get("call_to_action"), "")
    if "requirements" in parts:
        out += ["", "## Requirements", ""]
        reqs = [r for r in b.get("requirements") or [] if isinstance(r, dict)]
        out.append(_md_list(["%s (%s) %s%s" % (_p(r.get("id")), _p(r.get("kind")), _p(r.get("text")),
                                               _origin_mark(r, approved)) for r in reqs]))
    if "stance" in parts:
        stance = [o for o in b.get("stance") or [] if isinstance(o, dict)]
        if stance:
            out += ["", "## Stance (the author's opinions and claims)", ""]
            for o in stance:
                out.append("- %s %s" % (_p(o.get("id")), _p(o.get("claim"))))
                ref = " (%s)" % _p(o["ref"]) if o.get("ref") else ""
                if _multi(o.get("quote")):
                    out += ["  - the author said%s:" % ref, ""] + _fenced(o["quote"]) + [""]
                else:
                    out.append('  - the author said: "%s"%s' % (_p(o.get("quote")), ref))
    if "facts" in parts:
        out += ["", "## Facts", ""]
        facts = [f for f in b.get("facts") or [] if isinstance(f, dict)]
        if not facts:
            out.append("- (none)")
        for f in facts:
            src = f.get("source") if isinstance(f.get("source"), dict) else {}
            out.append("- %s %s%s" % (_p(f.get("id")), _p(f.get("claim")),
                                      " (may be left out for length)" if f.get("weight") == "may" else ""))
            out.append("  - source: %s, %s" % (_p(src.get("type")), _p(src.get("ref"))))
            if _multi(src.get("quote")):
                out += ["  - quote:", ""] + _fenced(src["quote"]) + [""]
            elif src.get("quote"):
                out.append('  - quote: "%s"' % _p(src.get("quote")))
            out.append("  - verified: %s" % ("yes" if f.get("verified") is True else "NO"))
            if f.get("how"):
                out.append("  - how: %s" % _p(f["how"]))
    if "assets" in parts:
        out += ["", "## Assets", ""]
        assets = [a for a in b.get("assets") or [] if isinstance(a, dict)]
        if not assets:
            out.append("- (none)")
        for a in assets:
            out.append("- %s %s, %s" % (_p(a.get("id")), _p(a.get("kind")), _p(a.get("status"))))
            if draft is not None and draft.exists and isinstance(a.get("id"), str):
                out.append("  - %s" % asset_place(piece, draft, a))
            for k in ("purpose", "shows", "near", "capture", "path"):
                if _multi(a.get(k)) and "assets." + k in MULTILINE_FIELDS:
                    out += ["  - %s:" % k, ""] + _fenced(a[k]) + [""]
                elif a.get(k):
                    out.append("  - %s: %s" % (k, _p(a[k])))
            if isinstance(a.get("content"), str):
                out += ["  - content, the block's text exactly:", ""] + _fenced(a["content"]) + [""]
            src = a.get("source") if isinstance(a.get("source"), dict) else None
            if src is not None:
                out.append("  - source: %s" % _p(src.get("ref")))
                if isinstance(src.get("quote"), str):
                    out += ["  - quote:", ""] + _fenced(src["quote"]) + [""]
            elif is_content_asset(a) and isinstance(a.get("content"), str):
                out.append("  - source: none, the content rests on the author's word")
    stance_text = {o.get("id"): o.get("claim") for o in b.get("stance") or [] if isinstance(o, dict)}
    if "outline" in parts:
        out += ["", "## Outline", ""]
        secs = [x for x in b.get("outline") or [] if isinstance(x, dict)]
        if not secs:
            out.append("- (none)")
        for x in secs:
            out.append("- %s %s" % (_p(x.get("id")), _p(x.get("heading"))))
            out.append("  - purpose: %s" % _p(x.get("purpose")))
            ids = [i for i in x.get("facts") or [] if isinstance(i, str)]
            out.append("  - facts: %s" % (", ".join(_p(i) for i in ids if not i.startswith("O")) or "(none)"))
            mine = [i for i in ids if i.startswith("O")]
            if mine:
                out.append("  - stance: %s" % ", ".join("%s %s" % (_p(i), _p(stance_text.get(i, ""))) for i in mine))
            out.append("  - assets: %s" % (", ".join(_p(i) for i in x.get("assets") or []) or "(none)"))
    if "avoid" in parts:
        out += ["", "## Avoid", "", _md_list([_lead(x) for x in b.get("avoid") or []])]
    return "\n".join(out)


# Voice evidence ----------------------------------------------------------

class VoiceIndex:
    """What a voice artifact may cite, taken from the store itself."""

    def __init__(self, store, include_corpus=True):
        self.store = store
        self.include_corpus = include_corpus
        self.rules = {r.get("id") for r in store.rules()} if store else set()
        self.pairs = {p.get("id") for p in store.pairs()} if store else set()
        self.flags = {f.get("id") for f in store.flags()} if store else set()
        self.corpus = {}
        self.passages = {}
        if store and include_corpus:
            for e, text in store.corpus_texts():
                self.corpus[e["file"]] = text
                doc = segment(text)
                paras = sorted({u.para for u in doc.units if u.kind != "heading"})
                self.passages[e["file"]] = (doc, paras)

    @property
    def n_passages(self):
        return sum(len(p) for _, p in self.passages.values())

    def corpus_problem(self, ref):
        """Why corpus:<file>#<words> does not resolve, or None. Also returns its passage."""
        body = ref[len("corpus:"):]
        if "#" not in body:
            return "must be corpus:<file>#<words quoted from that file>", None
        fname, quote = body.split("#", 1)
        if not self.include_corpus:
            return "cites the corpus, which this pack did not hold", None
        if fname not in self.corpus:
            known = sorted(self.corpus)
            return ("names corpus file %s, which is not a confirmed corpus file (the files are %s)"
                    % (fname, _ids(known) or "none"), None)
        if not quote.strip():
            return "quotes no words after the #", None
        text = self.corpus[fname]
        span = find_span(text, quote)
        if span is None and normalize_ws(quote) not in normalize_ws(text):
            return ('quotes "%s", which is not in corpus file %s. Copy the words exactly' % (_short(quote), fname),
                    None)
        doc, _ = self.passages[fname]
        para = None
        if span is not None:
            for u in doc.units:
                if u.end > span[0] and u.kind != "heading":
                    para = u.para
                    break
        return None, (fname, para if para is not None else quote)

    def problem(self, eid):
        if not isinstance(eid, str) or not eid.strip():
            return "is not a string id"
        if eid.startswith("corpus:"):
            return self.corpus_problem(eid)[0]
        if re.fullmatch(r"r-[a-z0-9][a-z0-9-]*", eid):
            return None if eid in self.rules else "is not a rule in the voice store"
        if re.fullmatch(r"p\d{4,}", eid):
            return None if eid in self.pairs else "is not a pair in the voice store"
        if re.fullmatch(r"f\d{4,}", eid):
            return None if eid in self.flags else "is not a flag in the voice store"
        return "is not a rule id (r-...), pair id (p0001), flag id (f0001) or corpus:<file>#<quoted words>"


# Artifact validation -----------------------------------------------------

class Ctx:
    """Everything pv computes itself to judge an artifact."""

    _READ = object()

    def __init__(self, piece, draft, store=None, include_corpus=None, brief=_READ):
        self.piece = piece
        self.draft = draft
        self.store = resolve_store(store)
        self.dials = voice_dials(self.store)
        # The gate passes the brief it read, None when that brief did not pass validation. Everyone else reads
        # it here, through the validating loader.
        self.brief = (piece.brief() if piece is not None else None) if brief is Ctx._READ else brief
        if include_corpus is None:
            # Only the external instrument reads this. Its pack holds the corpus only when the dials allow it.
            include_corpus = bool(self.dials.get("external", {}).get("include_corpus"))
        self.include_corpus = include_corpus
        self._check = None
        self._vindex = {}
        self._reuse = None
        self._corpus_index = None

    @property
    def check(self):
        if self._check is None:
            self._check = piece_check(self.draft, self.store, self.brief)
        return self._check

    def vindex(self, include_corpus=True):
        if include_corpus not in self._vindex:
            self._vindex[include_corpus] = VoiceIndex(self.store, include_corpus)
        return self._vindex[include_corpus]

    def candidates(self):
        return [f for f in self.check.findings if f["severity"] == "candidate"]


class Problems:
    def __init__(self):
        self.items = []

    def __call__(self, msg):
        self.items.append(msg)

    def __bool__(self):
        return bool(self.items)

    def __len__(self):
        return len(self.items)


def _fwhere(n, f):
    fid = f.get("id") if isinstance(f, dict) and isinstance(f.get("id"), str) else None
    return "findings[%d]%s" % (n, " (%s)" % fid if fid else "")


def label_problem(u):
    """Why a unit is too much to be a label, or None. A label names what follows and states nothing."""
    if u.words > LABEL_MAX_WORDS:
        return "a label of more than %d words states something, map it as a unit" % LABEL_MAX_WORDS
    if RE_LABEL_SENTENCE.search(u.text):
        return ("a label holds no sentence punctuation followed by more words. This one does, so it states "
                "something; map it as a unit")
    return None


def _brief_problem(eid, ids):
    if eid in ids:
        return None
    return "is not a fact, stance, requirement or asset id of the brief (the brief defines %s)" % (_ids(sorted(ids)) or
                                                                                          "none")


def quotes_whole_units(draft, start, excerpt):
    """True when the excerpt at start runs from the first character of a unit to the last character of a unit,
    so it quotes one or more whole sentences."""
    lead = len(excerpt) - len(excerpt.lstrip())
    first, last = start + lead, start + len(excerpt.rstrip())
    units = draft.doc.units
    return any(u.start == first for u in units) and any(u.end == last for u in units)


def restatement_problem(code, restatement, excerpt):
    """Why a follow finding's restatement does not count, or None."""
    what = ("the sentence in your own words, or what you could not resolve in it" if code == "COLD-UNPARSEABLE"
            else "the sentence in your own words")
    if not isinstance(restatement, str) or not restatement.strip():
        return "is missing; a %s finding carries restatement, %s" % (code, what)
    words = word_list(restatement)
    if len(set(words)) < RESTATEMENT_MIN_WORDS:
        return "holds %s; a restatement is at least %d different words, %s" % (
            _plural(len(set(words)), "different word"), RESTATEMENT_MIN_WORDS, what)
    if isinstance(excerpt, str):
        share = shared_in_order(words, word_list(excerpt))
        if share * 100 >= RESTATEMENT_MAX_SHARED * len(words):
            return ("shares %d of its %d words in order with the sentence, %d%% or more, so it repeats the sentence "
                    "and restates nothing; give %s" % (share, len(words), RESTATEMENT_MAX_SHARED, what))
    return None


RE_WORD = re.compile(r"[^\W_]+(?:['\u2019][^\W_]+)*")
# A restatement may share fewer than this share of its words, in order, with the sentence it restates.
RESTATEMENT_MAX_SHARED = 60


def word_list(text):
    """The words of a text, lower case, without punctuation."""
    return [w.lower() for w in RE_WORD.findall(text if isinstance(text, str) else "")]


def shared_in_order(a, b):
    """How many words of a appear in b in the same order: the longest common subsequence of the two."""
    if not a or not b:
        return 0
    prev = [0] * (len(b) + 1)
    for x in a:
        cur = [0]
        for j, y in enumerate(b):
            cur.append(prev[j] + 1 if x == y else max(prev[j + 1], cur[j]))
        prev = cur
    return prev[-1]


def _follow_finding_ok(w, f, ex, start, draft, P):
    """The cold reader's follow tests: a restatement on each follow finding, the whole sentence as its excerpt,
    and no restatement on any other cold finding."""
    code = f.get("code")
    if not is_follow(code):
        if "restatement" in f:
            P("%s restatement belongs to the follow tests (%s) only; leave it out of a %s finding"
              % (w, ", ".join(FOLLOW_CODES), printable(code, 40)))
            return False
        return True
    ok = True
    why = restatement_problem(code, f.get("restatement"), ex)
    if why:
        P("%s restatement %s" % (w, why))
        ok = False
    if start is not None and not quotes_whole_units(draft, start, ex):
        P('%s excerpt "%s" is part of a sentence; a %s finding quotes the whole sentence it is about, from its '
          'first word to its last' % (w, _short(ex), code))
        ok = False
    return ok


def _validate_findings(inst, art, ctx, P):
    """Check every finding and return [(finding, start offset)] for the good ones."""
    findings = art.get("findings")
    if not isinstance(findings, list):
        P("findings must be a list (use [] when there are none)")
        return []
    prefix = ID_PREFIX[inst]
    if inst in ("voice", "external"):
        codes = set(detect.CODES) | {"VOICE-READ"}
        code_hint = "VOICE-READ or a pv check code"
    else:
        codes = set(READER_CODES[inst])
        code_hint = ", ".join(READER_CODES[inst])
    seen = set()
    vindex = ctx.vindex(ctx.include_corpus if inst == "external" else True)
    bids = brief_ids(ctx.brief)
    located = []
    for n, f in enumerate(findings):
        w = _fwhere(n, f)
        if not isinstance(f, dict):
            P(w + " must be an object")
            continue
        ok = True
        fid = f.get("id")
        if not isinstance(fid, str) or not re.fullmatch(re.escape(prefix) + r"\d+", fid):
            P("%s id %r must be %s followed by digits, such as %s001" % (w, fid, prefix, prefix))
            ok = False
        elif fid in seen:
            P("%s id %s is used twice; ids are unique in an artifact" % (w, fid))
            ok = False
        else:
            seen.add(fid)
        if _h(f.get("code")) not in codes:
            P("%s code %r is not accepted for %s (expected %s)" % (w, f.get("code"), inst, code_hint))
            ok = False
        sevs = FINDING_SEVERITIES
        if inst == "coldread":
            sevs = ("block",) if f.get("code") == "COLD-NOACT" or is_follow(f.get("code")) else ("warn",)
        if f.get("severity") not in sevs:
            P("%s severity %r must be %s%s" % (w, f.get("severity"), " or ".join(sevs),
                                              " for %s" % f.get("code") if inst == "coldread" else ""))
            ok = False
        line = f.get("line")
        if not isinstance(line, int) or isinstance(line, bool) or line < 1:
            P("%s line %r must be a line number of 1 or more" % (w, line))
            ok, line = False, None
        elif line > ctx.draft.n_lines:
            P("%s line %d is past the end of the draft, which has %s" % (w, line, _plural(ctx.draft.n_lines, "line")))
            ok, line = False, None
        ex = f.get("excerpt")
        start = None
        if not isinstance(ex, str) or not ex.strip():
            P(w + " excerpt must be the text copied from the draft")
            ok = False
        elif line is not None:
            why = ctx.draft.excerpt_problem(ex, line)
            if why:
                P('%s excerpt "%s" %s' % (w, _short(ex), why))
                ok = False
            else:
                start = ctx.draft.locate(ex, line)
        if not _nonempty(f.get("message")):
            P(w + " message must say what is wrong")
            ok = False
        ev = f.get("evidence")
        if not isinstance(ev, list) or not all(isinstance(x, str) for x in ev):
            P(w + " evidence must be a list of id strings")
            ok = False
        else:
            if inst in EVIDENCE_REQUIRED and not ev:
                P("%s evidence is empty; every %s finding cites at least one %s" % (
                    w, inst, "fact, stance, requirement or asset id of the brief" if inst == "facts"
                    else "rule, pair, flag or corpus line"))
                ok = False
            for eid in ev:
                why = vindex.problem(eid) if inst in ("voice", "external") else _brief_problem(eid, bids)
                if why:
                    P("%s evidence %s %s" % (w, eid, why))
                    ok = False
        fix = f.get("fix")
        kind = f.get("kind")
        if inst in ("voice", "external"):
            if kind is not None and kind not in FINDING_KINDS:
                P("%s kind %r must be register or left out" % (w, kind))
                ok = False
            analogy = f.get("analogy", False)
            if not isinstance(analogy, bool):
                P("%s analogy %r must be true or left out" % (w, analogy))
                ok = False
            elif analogy and f.get("severity") != "warn":
                P(w + " reasons by analogy, so it is a warn; confirm or reject the analogy with pv teach")
                ok = False
            conf = f.get("confidence")
            if conf is not None and conf not in CONFIDENCES:
                P("%s confidence %r must be one of %s" % (w, conf, ", ".join(CONFIDENCES)))
                ok = False
            elif conf == "low" and f.get("severity") == "block":
                P(w + ' is a block with "confidence": "low"; a weak finding is a warn so it shows without blocking')
                ok = False
        elif kind is not None:
            P("%s kind is for voice findings only" % w)
            ok = False
        if inst in ("voice", "external") and kind == "register":
            if f.get("severity") != "warn":
                P(w + " is a register finding, which is a warn")
                ok = False
            if fix not in (None, "") or f.get("delete", False) is not False:
                P(w + " is a register finding, so it carries no fix and no delete; the register of the whole "
                      "draft differs from the corpus")
                ok = False
        elif inst in ("voice", "external"):
            delete = f.get("delete", False)
            if delete is True:
                if fix != "":
                    P(w + ' has "delete": true, so fix must be the empty string ""')
                    ok = False
            elif delete is not False:
                P("%s delete %r must be true or left out" % (w, delete))
                ok = False
            elif not _nonempty(fix):
                P(w + ' fix must hold the full replacement text for the excerpt, or the finding carries '
                      '"delete": true with fix "" when the sentence should go')
                ok = False
        elif fix is not None and not isinstance(fix, str):
            P(w + " fix must be null or the replacement text")
            ok = False
        if isinstance(fix, str) and isinstance(ex, str) and fix.strip() and fix.strip() == ex.strip():
            P(w + " fix is the excerpt unchanged, which repairs nothing")
            ok = False
        if inst == "coldread" and not _follow_finding_ok(w, f, ex, start, ctx.draft, P):
            ok = False
        if f.get("status") != "open":
            P("%s status %r must be open; only pv waive marks a finding waived" % (w, f.get("status")))
            ok = False
        if ok:
            located.append((f, start))
    return located


def _common(inst, art, ctx, P):
    if not isinstance(art, dict):
        P("the artifact must be a JSON object")
        return False
    if art.get("schema") != SCHEMA_AUDIT:
        P("schema %r must be %s" % (art.get("schema"), SCHEMA_AUDIT))
    if art.get("instrument") != inst:
        P("instrument %r must be %s, the instrument it is ingested as" % (art.get("instrument"), inst))
    sha = art.get("draft_sha256")
    if not isinstance(sha, str) or not HEX64.fullmatch(sha):
        P("draft_sha256 must be the 64 hex characters sha256sum prints for the draft (it is %r)" % sha)
    elif sha != ctx.draft.sha:
        P("draft_sha256 is %s but the draft %s hashes to %s now; the artifact belongs to another version of "
          "the draft. Run the reader again on the current draft" % (sha[:12], ctx.draft.path, ctx.draft.sha[:12]))
    rd = art.get("reader")
    kinds = ("external",) if inst == "external" else ("agent", "tool")
    if not isinstance(rd, dict):
        P('reader must be {"kind": "%s", "model": "<model name>"}' % kinds[0])
    else:
        if rd.get("kind") not in kinds:
            P("reader.kind %r must be %s for the %s instrument" % (rd.get("kind"), " or ".join(kinds), inst))
        if not _nonempty(rd.get("model")):
            P("reader.model must name the model that read the draft")
    return True


def _span_overlaps(a0, a1, b0, b1):
    return a0 < b1 and a1 > b0


def _validate_dispositions(art, ctx, P, required, located):
    disp = art.get("dispositions")
    if disp is None and not required:
        return []
    if not isinstance(disp, list):
        P("dispositions must be a list with one entry per check candidate")
        return []
    cands = {c["id"]: c for c in ctx.candidates()}
    others = {f["id"]: f for f in ctx.check.findings if f["severity"] != "candidate"}
    vindex = ctx.vindex(True)
    seen, out = set(), []
    for n, d in enumerate(disp):
        w = "dispositions[%d]" % n
        if not isinstance(d, dict):
            P(w + " must be an object")
            continue
        cid = d.get("candidate")
        if not isinstance(cid, str):
            P("%s candidate must be the id of a candidate in pv check, a string" % w)
            continue
        w = "%s (%s)" % (w, cid)
        good = True
        if cid not in cands:
            if cid in others:
                P("%s candidate %s is a %s finding in pv check, not a candidate" % (w, cid,
                                                                                 others[cid]["severity"]))
            else:
                P("%s candidate %r is not a candidate in pv check of this draft (candidates are %s)"
                  % (w, cid, _ids(sorted(cands)) or "none"))
            good = False
        elif cid in seen:
            P("%s candidate %s is dispositioned twice" % (w, cid))
            good = False
        if d.get("verdict") not in ("defect", "ok"):
            P("%s verdict %r must be defect or ok" % (w, d.get("verdict")))
            good = False
        if not _nonempty(d.get("why")):
            P(w + " why must give the reason for the verdict")
            good = False
        ev = d.get("evidence", [])
        if not isinstance(ev, list) or not all(isinstance(x, str) for x in ev):
            P(w + " evidence must be a list of ids (it may be empty)")
            good = False
        else:
            for eid in ev:
                why = vindex.problem(eid)
                if why:
                    P("%s evidence %s %s" % (w, eid, why))
                    good = False
        if good:
            seen.add(cid)
            c = cands[cid]
            if d["verdict"] == "defect":
                hit = any(s is not None and f["severity"] == "block"
                          and _span_overlaps(s, s + len(f["excerpt"]), c["start"], c["end"]) for f, s in located)
                if not hit:
                    P("%s says defect, but no block finding covers the candidate's text on line %d (\"%s\"). "
                      "Raise the defect as a block finding with a fix; a warn does not count"
                      % (w, c["line"], _short(c["excerpt"])))
            out.append(dict(d, check={"code": c["code"], "line": c["line"], "start": c["start"],
                                      "end": c["end"], "excerpt": c["excerpt"]}))
    if required:
        missing = sorted(set(cands) - seen - {_h(d.get("candidate")) for d in disp if isinstance(d, dict)})
        if missing:
            P("dispositions is missing %s. Every candidate in pv check gets one disposition"
              % ", ".join(missing))
    return out


def _validate_paragraphs(art, ctx, P, located, include_corpus):
    paras = art.get("paragraphs")
    if not isinstance(paras, list):
        P("paragraphs must be a list with one entry per paragraph index of pv segment")
        return
    want = ctx.draft.voice_paragraphs(ctx.brief)
    every = ctx.draft.paragraphs()
    vindex = ctx.vindex(include_corpus)
    need = min(2, vindex.n_passages) if include_corpus else 0
    seen = set()
    for n, p in enumerate(paras):
        w = "paragraphs[%d]" % n
        if not isinstance(p, dict):
            P(w + " must be an object")
            continue
        para = p.get("para")
        if not isinstance(para, int) or isinstance(para, bool) or para not in want:
            if _h(para) in every:
                P("%s para %d holds no prose (a heading, caption, table or quoted block), so it gets no voice "
                  "question; leave it out" % (w, para))
            else:
                P("%s para %r is not a prose paragraph of this draft (they are %s)"
                  % (w, para, _ids([str(x) for x in want]) or "none"))
            continue
        w = "paragraphs[%d] (para %d)" % (n, para)
        if para in seen:
            P(w + " is listed twice")
            continue
        seen.add(para)
        if p.get("read") is not True:
            P(w + " read must be true; every paragraph is read")
        verdict = p.get("would_author_write_it")
        if verdict not in VOICE_ANSWERS:
            P("%s would_author_write_it %r must be yes, no or cannot tell" % (w, verdict))
        if not _nonempty(p.get("why")):
            P(w + " why must say what the compared passages do that the paragraph does or does not do")
        if "reused_from" in p or is_reused(p):
            _validate_reused(w, p, para, verdict, ctx, P, include_corpus)
        elif verdict == "cannot tell" and quote_words(p["why"]) < MIN_QUOTE_WORDS:
            P("%s is cannot tell, so why must say in at least %d different words what the corpus lacks to tell"
              % (w, MIN_QUOTE_WORDS))
        cw = p.get("compared_with", [])
        if not isinstance(cw, list) or not all(isinstance(x, str) for x in cw):
            P(w + " compared_with must be a list of corpus:<file>#<first words of the passage>")
            cw = []
        passages = set()
        for ref in cw:
            if not ref.startswith("corpus:"):
                P('%s compared_with entry "%s" must start with corpus:' % (w, _short(ref)))
                continue
            why, passage = vindex.corpus_problem(ref)
            if why:
                P('%s compared_with "%s" %s' % (w, _short(ref), why))
            else:
                passages.add(passage)
        if len(passages) < need:
            P("%s compared_with names %s; the corpus has %s, so name %d different ones"
              % (w, _plural(len(passages), "distinct passage"), _plural(vindex.n_passages, "passage"), need))
        if verdict == "no":
            a, b = want[para]
            on = [f for f, _ in located if a <= f["line"] <= b]
            if not any(f["severity"] == "block" or _weak_no(f) for f in on):
                P("%s says the author would not write it, but no finding on lines %d to %d carries that no. Raise "
                  "a block finding when the evidence is a rule, flag or pair, or a warn with \"confidence\": "
                  "\"low\" when it rests on the corpus alone or on an analogy" % (w, a, b))
    missing = [str(x) for x in want if x not in seen]
    if missing:
        P("paragraphs is missing para %s. Every prose paragraph is listed" % _ids(missing))


def _weak_no(f):
    """A warn that may carry a no: low confidence, with evidence from the corpus alone or by analogy."""
    ev = f.get("evidence") or []
    return (f.get("severity") == "warn" and f.get("confidence") == "low"
            and (f.get("analogy") is True or (ev and all(str(e).startswith("corpus:") for e in ev))))


# A paragraph the reader recognized as the author's own corpus, reused, has a why that starts with these words or
# names the corpus file in reused_from. The reader cannot judge the author's words against themselves, so it is
# cannot tell. The gate and pv findings count it on its own.
REUSED_PREFIX = "reused from corpus"


# A run of at least this many words in a row that a corpus file holds too is a shared run.
REUSED_RUN_WORDS = 8
# A sentence follows a corpus sentence when it shares at least this share of its words with it in order. It also
# shares FOLLOW_MIN_WORDS words at least.
FOLLOW_SHARE = 0.6
FOLLOW_MIN_WORDS = 5


def word_runs(words, n):
    return {tuple(words[k:k + n]) for k in range(len(words) - n + 1)}


def stance_quotes(brief):
    """[id, quote] of each stance entry of the brief, in order: all a voice pack shows of the brief."""
    st = brief.get("stance") if isinstance(brief, dict) else None
    return [[o["id"], o["quote"]] for o in (st if isinstance(st, list) else [])
            if isinstance(o, dict) and isinstance(o.get("id"), str) and isinstance(o.get("quote"), str)]


def stance_sha(brief):
    """sha256 over the stance quotes of the brief, the part of it a voice or external artifact is bound to."""
    return text_sha(_canon(stance_quotes(brief)))


def words_outside_stance(text, brief):
    """The words of text outside the stance quotes of the brief, as lists split wherever a quote's words were, so
    a run of shared words never reaches across the author's own words of the brief. A word is inside when it is
    part of a quote the text reproduces whole, or of a run of REUSED_RUN_WORDS or more words in a row the text
    shares with a quote, which is how a draft that reworks a quote still carries pieces of it."""
    quotes = stance_quotes(brief)
    spans = []
    for _, q in quotes:
        if quote_words(q) >= MIN_QUOTE_WORDS:
            rx = re.compile(r"\s+".join(re.escape(t) for t in q.split()))
            spans += [(m.start(), m.end()) for m in rx.finditer(text)]
    words = [(m.group(0), any(a <= m.start() < b for a, b in spans)) for m in RE_WORD.finditer(text)]
    grams = set().union(*[word_runs(word_list(q), REUSED_RUN_WORDS) for _, q in quotes] or [set()])
    low = [w.lower() for w, _ in words]
    inside = [s for _, s in words]
    n = REUSED_RUN_WORDS
    for i in range(len(low) - n + 1):
        if tuple(low[i:i + n]) in grams:
            inside[i:i + n] = [True] * n
    segs, cur = [], []
    for (w, _), out in zip(words, inside):
        if out:
            if cur:
                segs.append(cur)
            cur = []
        else:
            cur.append(w)
    return segs + ([cur] if cur else [])


class CorpusIndex:
    """The corpus a voice pack holds, indexed for what a draft paragraph shares with it: the words of each file in
    one line, its runs of REUSED_RUN_WORDS words and the sentences of each passage."""

    def __init__(self, vindex):
        self.files, self.grams, self.sentences, self.passages, self.postings = {}, {}, [], {}, {}
        for f in sorted(vindex.corpus):
            words = word_list(vindex.corpus[f])
            self.files[f] = " %s " % " ".join(words)
            for g in word_runs(words, REUSED_RUN_WORDS):
                self.grams.setdefault(g, set()).add(f)
            doc, paras = vindex.passages[f]
            by_para = {}
            for u in doc.units:
                by_para.setdefault(u.para, []).append(u)
            for para in paras:
                for u in by_para.get(para, []):
                    ws = word_list(u.text)
                    if u.kind == "heading" or not ws:
                        continue
                    sid = len(self.sentences)
                    self.sentences.append((f, para, ws))
                    self.passages.setdefault((f, para), []).append(sid)
                    counts = {}
                    for x in ws:
                        counts[x] = counts.get(x, 0) + 1
                    for x, c in counts.items():
                        self.postings.setdefault(x, []).append((sid, c))

    def runs(self, segs):
        """(file, words) of each longest run of REUSED_RUN_WORDS or more words in a row that a corpus file holds
        too. Also the set of word positions they cover."""
        n, found, covered, base = REUSED_RUN_WORDS, [], set(), 0
        for seg in segs:
            low = [x.lower() for x in seg]
            files = sorted(set().union(*[self.grams.get(tuple(low[i:i + n]), set())
                                         for i in range(len(low) - n + 1)] or [set()]))
            for f in files:
                i = 0
                while i + n <= len(low):
                    if f not in self.grams.get(tuple(low[i:i + n]), ()):
                        i += 1
                        continue
                    j = i + n
                    while j < len(low) and " %s " % " ".join(low[i:j + 1]) in self.files[f]:
                        j += 1
                    found.append((f, seg[i:j]))
                    covered.update(range(base + i, base + j))
                    i = j
            base += len(seg)
        return found, covered

    def follows(self, sentences):
        """(file, passage first words, sentences followed) of each corpus passage whose sentences the given ones
        follow, at least one of them, in order."""
        matches = []
        for s in sentences:
            got = set()
            need = max(FOLLOW_MIN_WORDS, -(-len(s) * 6 // 10))
            if len(s) >= FOLLOW_MIN_WORDS:
                counts = {}
                for x in s:
                    counts[x] = counts.get(x, 0) + 1
                acc = {}
                for x, c in counts.items():
                    for sid, k in self.postings.get(x, ()):
                        acc[sid] = acc.get(sid, 0) + min(c, k)
                got = {sid for sid, a in acc.items() if a >= need and
                       shared_in_order(s, self.sentences[sid][2]) >= need}
            matches.append(got)
        out = []
        for key in sorted({self.sentences[sid][:2] for got in matches for sid in got}):
            sids = self.passages[key]
            prev = [0] * (len(sids) + 1)
            for got in matches:
                cur = [0]
                for j, sid in enumerate(sids):
                    cur.append(prev[j] + 1 if sid in got else max(prev[j + 1], cur[j]))
                prev = cur
            out.append((key[0], " ".join(self.sentences[sids[0]][2][:8]), prev[-1]))
        return out


def corpus_reuse(ctx):
    """What each prose paragraph of a piece draft shares with the corpus of its voice pack, the stance quotes of
    the brief left out: {para: {"lines", "words", "in_runs", "runs", "sentences", "follows", "marked", "files"}}
    for each paragraph with a shared run or a followed passage. A paragraph follows the corpus when at least half
    its words are in shared runs or, with 2 or more sentences, when at least half of them follow the sentences of
    one corpus passage in order. Empty for a draft of no piece and with no voice. A pack without the corpus shows
    none of it. Its artifact may mark no paragraph reused."""
    if ctx._reuse is not None:
        return ctx._reuse
    out = {}
    if ctx.piece is not None and ctx.store is not None:
        vi = ctx.vindex(True)
        if vi.corpus:
            if ctx._corpus_index is None:
                ctx._corpus_index = CorpusIndex(vi)
            ci = ctx._corpus_index
            units = {}
            for u in ctx.draft.doc.units:
                units.setdefault(u.para, []).append(u)
            for para, lines in ctx.draft.voice_paragraphs(ctx.brief).items():
                us = units.get(para, [])
                segs = words_outside_stance(" ".join(u.text for u in us), ctx.brief)
                words = sum(len(s) for s in segs)
                runs, covered = ci.runs(segs)
                sents = [[x.lower() for seg in words_outside_stance(u.text, ctx.brief) for x in seg] for u in us]
                sents = [s for s in sents if s]
                follows = [f for f in ci.follows(sents) if f[2] * 2 >= len(sents)] if len(sents) >= 2 else []
                if not runs and not follows:
                    continue
                marked = bool(words and len(covered) * 2 >= words) or bool(follows)
                out[para] = {"lines": lines, "words": words, "in_runs": len(covered), "runs": runs,
                             "sentences": len(sents), "follows": follows, "marked": marked,
                             "files": sorted({f for f, _ in runs} | {f for f, _, _ in follows})}
    ctx._reuse = out
    return out


def _validate_reused(w, p, para, verdict, ctx, P, include_corpus):
    """A paragraph said to be reused from the corpus: answered cannot tell, with a why of at least 3 words, on a
    paragraph the pack marks as following the corpus and naming one of the files the pack lists for it."""
    rf = p.get("reused_from")
    if verdict != "cannot tell":
        P("%s names reused_from, so it is answered cannot tell, since the author's own words cannot be judged "
          "against themselves" % w)
    if isinstance(p.get("why"), str) and len(word_list(p["why"])) < RESTATEMENT_MIN_WORDS:
        P("%s is reused from the corpus, so why must say in at least %d words where the author wrote it"
          % (w, RESTATEMENT_MIN_WORDS))
    if "reused_from" in p and not _nonempty(rf):
        P(w + " reused_from must name the corpus file the paragraph is reused from, or be left out")
        return
    reuse = corpus_reuse(ctx) if include_corpus else {}
    got = reuse.get(para)
    if not got or not got["marked"]:
        P("%s is said to be reused from the corpus, but the pack does not mark paragraph %d as following the "
          "corpus (%s); answer it as a paragraph of the draft"
          % (w, para, "this pack holds no corpus" if not include_corpus else
             "%d of its %d words are in shared runs" % (got["in_runs"], got["words"]) if got else
             "it shares no run of %d words with the corpus" % REUSED_RUN_WORDS))
        return
    if "reused_from" in p and rf not in got["files"]:
        P("%s reused_from %s is not a file the pack lists for paragraph %d, which are %s"
          % (w, printable(rf), para, ", ".join(got["files"])))


def is_reused(p):
    """True for a paragraph entry answered cannot tell because the paragraph is reused from the corpus."""
    if not isinstance(p, dict) or p.get("would_author_write_it") != "cannot tell":
        return False
    why = p.get("why")
    return _nonempty(p.get("reused_from")) or (isinstance(why, str) and why.strip().lower().startswith(REUSED_PREFIX))


def reused_paragraphs(art):
    """The para numbers of the well-formed entries answered cannot tell because they are reused from the corpus."""
    paras = (art or {}).get("paragraphs") if isinstance(art, dict) else None
    ans = paragraph_answers(art)
    return sorted({p["para"] for p in paras if isinstance(paras, list) and is_reused(p)
                   and isinstance(p.get("para"), int) and ans.get(p["para"], ("",))[0] == "cannot tell"}) \
        if isinstance(paras, list) else []


def paragraph_counts(art):
    """{yes, no, cannot_tell, reused_from_corpus}: the paragraph answers counted, reused ones among cannot tell."""
    ans = paragraph_answers(art)
    out = {k.replace(" ", "_"): sum(1 for a, _ in ans.values() if a == k) for k in VOICE_ANSWERS}
    out["reused_from_corpus"] = len(reused_paragraphs(art))
    return out


def paragraph_answers(art):
    """{para: (answer, why)} for the well-formed paragraph entries of a voice or external artifact."""
    out = {}
    paras = (art or {}).get("paragraphs") if isinstance(art, dict) else None
    for p in paras if isinstance(paras, list) else []:
        if isinstance(p, dict) and isinstance(p.get("para"), int) and p.get("would_author_write_it") in VOICE_ANSWERS:
            out.setdefault(p["para"], (p["would_author_write_it"], p.get("why")))
    return out


def _para_names(paras):
    paras = sorted(paras)
    if len(paras) == 1:
        return "paragraph %d" % paras[0]
    return "paragraphs %s and %d" % (", ".join(str(x) for x in paras[:-1]), paras[-1])


def paragraph_tally(art):
    """The paragraph answers in one phrase, such as 9 of 11 paragraphs yes, 2 cannot tell (paragraphs 4 and 7)."""
    ans = paragraph_answers(art)
    if not ans:
        return "no paragraph answers"
    yes = [p for p, (a, _) in ans.items() if a == "yes"]
    out = ["%d of %d paragraphs yes" % (len(yes), len(ans))]
    for kind in ("no", "cannot tell"):
        ps = [p for p, (a, _) in ans.items() if a == kind]
        if ps:
            out.append("%d %s (%s)" % (len(ps), kind, _para_names(ps)))
    reused = reused_paragraphs(art)
    if reused:
        out.append("%d of them reused from the corpus (%s)" % (len(reused), _para_names(reused)))
    return ", ".join(out)


def _validate_overall(art, P, required):
    ov = art.get("overall")
    if ov is None and not required:
        return
    if not isinstance(ov, dict):
        P('overall must be {"answer", "confidence", "reasons", "corpus_gap"}: what you think of the whole draft')
        return
    # A yes for the whole draft has to agree with the paragraphs it is made of.
    if ov.get("answer") == "yes":
        ans = paragraph_answers(art)
        nos = [p for p, (a, _) in ans.items() if a == "no"]
        unsure = [p for p, (a, _) in ans.items() if a == "cannot tell"]
        if ov.get("confidence") == "low":
            P("overall.answer is yes with confidence low; a low-confidence yes is cannot tell, so answer cannot "
              "tell and say in corpus_gap what is missing")
        elif nos:
            P("overall.answer is yes, but %s %s no; a draft holding a paragraph the author would not write is "
              "not a yes" % (_para_names(nos), "says" if len(nos) == 1 else "say"))
        elif ans and len(unsure) * 3 > len(ans):
            P("overall.answer is yes, but %d of %s %s cannot tell, more than a third, so the honest overall is "
              "cannot tell" % (len(unsure), _plural(len(ans), "prose paragraph"), "is" if len(unsure) == 1 else "are"))
    if ov.get("answer") not in VOICE_ANSWERS:
        P("overall.answer %r must be yes, no or cannot tell" % ov.get("answer"))
    if ov.get("confidence") not in CONFIDENCES:
        P("overall.confidence %r must be one of %s" % (ov.get("confidence"), ", ".join(CONFIDENCES)))
    rs = ov.get("reasons")
    if not isinstance(rs, list) or not 1 <= len(rs) <= MAX_OVERALL_REASONS or not all(_nonempty(x) for x in rs):
        P("overall.reasons must hold one to %d non-empty strings" % MAX_OVERALL_REASONS)
    gap = ov.get("corpus_gap")
    if not isinstance(gap, str):
        P("overall.corpus_gap must be a string, empty when the corpus was enough")
    elif ov.get("answer") == "cannot tell" and not gap.strip():
        P("overall.answer is cannot tell, so corpus_gap must say what the corpus lacks to tell")


def _refuse_findings_on_stance(located, ctx, P):
    """A voice finding whose excerpt lies inside a stance quote the draft reproduces is refused: those words are
    the author writing, so no reader can say they do not sound like the author. The locked floor and a read code
    hold inside a quote too, as in authors_words."""
    spans = stance_spans(ctx.draft, ctx.brief)
    for f, start in located:
        code = str(f.get("code", ""))
        if not isinstance(start, int) or code.startswith("U-") or code in detect.LOCKED_BLOCK:
            continue
        ex = " ".join(str(f.get("excerpt") or "").split())
        sid = next((sid for x, y, sid in spans
                    if x <= start < y and ex in " ".join(ctx.draft.text[x:y].split())), None)
        if sid is not None:
            P("%s excerpt \"%s\" lies inside the author's own words (stance %s). Those words are the author "
              "writing and never a voice finding. Drop the finding, or raise it on the sentence that thinned "
              "the quote" % ("finding %s" % f.get("id"), _short(ex), sid))


def _validate_voice(inst, art, ctx, P):
    include_corpus = ctx.include_corpus if inst == "external" else True
    located = _validate_findings(inst, art, ctx, P)
    _refuse_findings_on_stance(located, ctx, P)
    disp = _validate_dispositions(art, ctx, P, inst == "voice", located)
    _validate_paragraphs(art, ctx, P, located, include_corpus)
    _validate_overall(art, P, True)
    return {"dispositions": disp} if disp or inst == "voice" else {}


def _validate_facts(art, ctx, P):
    located = _validate_findings("facts", art, ctx, P)
    m = art.get("map")
    if not isinstance(m, list):
        P("map must be a list with one entry per %s unit" % _kinds(MAP_UNIT_KINDS))
        return {}
    units = {u.n: u for u in ctx.draft.map_units()}
    all_units = {u.n: u for u in ctx.draft.doc.units}
    title = ctx.draft.title_unit()
    facts = support_sheet(ctx.brief)
    seen = set()
    for n, e in enumerate(m):
        w = "map[%d]" % n
        if not isinstance(e, dict):
            P(w + " must be an object")
            continue
        un = e.get("unit")
        if not isinstance(un, int) or isinstance(un, bool) or un not in units:
            if _h(un) in all_units:
                P("%s unit %d is a %s, which the map leaves out" % (w, un, all_units[un].kind))
            else:
                P("%s unit %r is not a unit number of this draft (pv segment --json lists them)" % (w, un))
            continue
        w = "map[%d] (unit %d)" % (n, un)
        if un in seen:
            P(w + " is mapped twice")
            continue
        seen.add(un)
        u = units[un]
        want = text_sha(u.text)
        if e.get("text_sha") != want:
            P('%s text_sha %s does not match the unit, whose text "%s" hashes to %s'
              % (w, str(e.get("text_sha"))[:12], _short(u.text), want[:12]))
        cls = e.get("class")
        if cls not in FACT_CLASSES:
            P("%s class %r must be one of %s" % (w, cls, ", ".join(FACT_CLASSES)))
        is_title = title is not None and un == title.n
        if is_title and cls != "title":
            P('%s is the draft\'s title, its first H1, so its class is title. It names the piece and the '
              'requirements reader holds it to the working title' % w)
        elif cls == "title" and not is_title:
            P("%s is classed title, but only the draft's title, its first H1 on line %d, takes that class"
              % (w, title.line) if title is not None else "%s is classed title, but this draft has no H1 title" % w)
        fl = e.get("facts")
        if not isinstance(fl, list) or not all(isinstance(x, str) for x in fl):
            P(w + " facts must be a list of fact or stance ids")
            fl = []
        for fid in fl:
            if fid not in facts:
                P("%s names %s, which is neither a fact nor a stance item of the brief" % (w, _shown(fid, 40)))
        twice = sorted({x for x in fl if fl.count(x) > 1})
        if twice:
            P("%s names %s more than once; a unit names each id once" % (w, ", ".join(_shown(x, 40) for x in twice)))
        if cls == "supported" and not fl:
            P(w + " is supported, so facts must name the fact or stance ids that support it")
        if cls == "supported" and len(fl) > MAX_UNIT_IDS:
            P("%s cites %d ids, more than %d. A sentence that states four facts is a list; split it or cite what "
              "it states" % (w, len(fl), MAX_UNIT_IDS))
        if cls == "connective" and not _nonempty(e.get("why")):
            P(w + " is connective, so why must say why the bridge cannot be joined to a neighbor")
        if cls == "structure":
            if u.kind not in STRUCTURE_KINDS:
                P("%s is a %s, so it cannot be structure; structure is only for a heading or a table cell that "
                  "labels what follows" % (w, u.kind))
            else:
                why_not = label_problem(u)
                if why_not:
                    P("%s is structure, but %s" % (w, why_not))
            if not _nonempty(e.get("why")) or len(e.get("why")) > STRUCTURE_WHY_MAX:
                P("%s is structure, so why must say in a few words what the cell labels (at most %d characters)"
                  % (w, STRUCTURE_WHY_MAX))
            if fl:
                P(w + " is structure, so it names no facts")
        if cls == "title" and is_title and fl:
            P(w + " is the title, so it names no facts")
        if _h(cls) in BAD_CLASS_CODE:
            code = BAD_CLASS_CODE[cls]
            if not any(f["code"] == code and u.line <= f["line"] <= u.end_line for f, _ in located):
                P("%s is classed %s, but no %s finding sits on line %s" % (
                    w, cls, code, u.line if u.line == u.end_line else "%d to %d" % (u.line, u.end_line)))
    missing = [str(x) for x in units if x not in seen]
    if missing:
        P("map is missing unit %s. Every %s unit is mapped" % (_ids(missing), _kinds(MAP_UNIT_KINDS)))
    # A must fact the reader could not find stated is reported once. It is never reported while a unit states it.
    blist = (ctx.brief or {}).get("facts")
    must = {f["id"] for f in blist if isinstance(f, dict) and isinstance(f.get("id"), str)
            and f.get("weight", "must") == "must"} if isinstance(blist, list) else set()
    stated = {x for e in m if isinstance(e, dict) and e.get("class") == "supported"
              and isinstance(e.get("facts"), list) for x in e["facts"] if isinstance(x, str)}
    reported = set()
    for f, _ in located:
        if f["code"] != "FACT-MISSING":
            continue
        w = "finding %s" % f["id"]
        ev = f.get("evidence") if isinstance(f.get("evidence"), list) else []
        if f["severity"] != "block":
            P(w + " is FACT-MISSING, so its severity is block")
        # Exactly one id that is a must fact: a FACT-MISSING that also cites a stance item, a requirement or a may
        # fact says something else besides, so it is refused rather than read as one claim.
        if len(ev) != 1:
            P("%s is FACT-MISSING, so its evidence is exactly one id, the must fact the draft leaves out (it "
              "holds %s)" % (w, _plural(len(ev), "id")))
            continue
        if _h(ev[0]) not in must:
            P("%s is FACT-MISSING, so its one evidence id must be a must fact of the brief; %s is not one" % (
                w, _shown(ev[0], 40)))
            continue
        ids = ev
        if ids[0] in stated:
            P("%s reports %s missing, but a supported unit of the map states it" % (w, ids[0]))
        if ids[0] in reported:
            P("%s reports %s missing a second time" % (w, ids[0]))
        reported.add(ids[0])
    return {}


def asset_reference(draft, asset):
    """Line of the first reference to an asset in the draft, or None.

    A reference is an HTML comment holding the asset id, or a markdown image or
    link whose target is the asset's path.
    """
    if not draft.exists:
        return None
    rx = re.compile(r"<!--(?:(?!-->).)*?(?<![\w-])%s(?![\w-])(?:(?!-->).)*?-->" % re.escape(asset["id"]), re.S)
    m = rx.search(draft.text)
    hits = [m.start()] if m else []
    path = (asset.get("path") or "").strip()
    if path:
        for m2 in re.finditer(r"\]\(\s*(?:<([^>\n]*)>|([^)\s]+))", draft.text):
            target = urllib.parse.unquote((m2.group(1) if m2.group(1) is not None else m2.group(2)).strip())
            if target == path or Path(target).name == Path(path).name and target.endswith(path.lstrip("./")):
                hits.append(m2.start())
    return draft.line_of(min(hits)) if hits else None


IN_DRAFT_KINDS = {
    "table": ("table", "a table"),
    "list": ("list", "a list"),
    "code": ("fence", "a fenced code block"),
    "chart": ("fence image", "a fenced block or an image"),
    "diagram": ("fence image", "a fenced block or an image"),
}
FENCE_RE = re.compile(r"(`{3,}|~{3,})")
LIST_RE = re.compile(r"(?:[-*+]|\d+[.)])(?:\s+(.*))?$")
# An image, or a linked image [![alt](target)](url), whose inner target is what the draft shows. A target
# in angle brackets may hold spaces.
IMAGE_RE = re.compile(r"\[?!\[[^\]]*\]\(\s*(?:<([^>]*)>|([^)\s]*))(?:\s+\"[^\"]*\")?\s*\)")
TABLE_SEP_RE = re.compile(r"\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?$")


def _fence_block(draft, n, marker):
    """(ok, why) for the fence that opens on line n: it closes and holds a line that is not blank."""
    body = []
    for m in range(n + 1, draft.n_lines + 1):
        s = draft.lines[m - 1].strip()
        if s.startswith(marker[0] * len(marker)) and not s.strip(marker[0]):
            if not any(x.strip() for x in body):
                return False, "the fence on line %d holds nothing" % n
            return True, None
        body.append(s)
    return False, "the fence opened on line %d never closes" % n


def _table_block(draft, n):
    rows = []
    for m in range(n, draft.n_lines + 1):
        s = draft.lines[m - 1].strip()
        if not s.startswith("|"):
            break
        if not TABLE_SEP_RE.fullmatch(s):
            rows.append([c.strip() for c in s.strip("|").split("|")])
    if len(rows) < 2 or not any(any(c for c in row) for row in rows[1:]):
        return False, "the table at line %d needs a header row and at least one data row with a cell that is not " \
                      "empty" % n
    return True, None


def _image_target(piece, draft, n, target):
    target = urllib.parse.unquote((target or "").strip().strip("<>").strip())
    if len(target) > MAX_PATH_CHARS:
        return False, "the image on line %d names a target of %d characters, more than the %d a path may have" % (
            n, len(target), MAX_PATH_CHARS)
    if not target:
        return False, "the image on line %d names no file" % n
    if re.match(r"[a-z][a-z0-9+.-]*:", target, re.I):
        return False, "the image on line %d points at %s, not at a file in the project" % (n, target)
    if target.startswith("~") or Path(target).is_absolute():
        return False, "the image on line %d points at %s, which must be relative to the draft" % (n, target)
    if "\x00" in target:
        return False, "the image on line %d names a target holding a NUL character" % n
    try:
        rel = os.path.relpath(fs_resolve(draft.path.parent / target, "the image"),
                              fs_resolve(piece.root, "the project"))
    except FsError as e:
        return False, "the image on line %d points at %s, which cannot be resolved (%s)" % (n, target, e.why)
    except ValueError as e:
        return False, "the image on line %d points at %s, which cannot be resolved (%s)" % (n, target, fs_why(e))
    if rel == ".." or rel.startswith(".." + os.sep):
        return False, "the image on line %d points at %s, which leaves the project" % (n, target)
    ok, why = asset_file_ok(piece.root, rel)
    if not ok:
        return False, "the image on line %d points at %s, which %s" % (n, target, why)
    return True, None


def asset_place(piece, draft, asset):
    """Where the draft holds an asset, as the gate finds it: "in the draft at line N", the line of its block or
    image under the marker; "marked at line M, but <why>" when the gate refuses what follows the marker; or "not
    in the draft yet"."""
    ref = asset_reference(draft, asset)
    if ref is None:
        return "not in the draft yet"
    ok, how = asset_status(piece, draft, asset) if piece is not None else (True, None)
    if not ok:
        return "marked at line %d, but %s" % (ref, how)
    n = next((k for k in range(ref + 1, draft.n_lines + 1) if draft.lines[k - 1].strip()
              and not draft.lines[k - 1].strip().startswith("<!--")), None)
    return "in the draft at line %d" % n if n else "marked at line %d, but nothing follows it" % ref


def asset_status(piece, draft, asset):
    """(ok, how) for an asset: its file, or for an asset that lives in the draft its block after the reference.

    A file counts only when its path is relative, stays inside the project and
    names a regular file with content. A block in the draft counts only when it
    holds something: a fence with a line in it, a table with a header and a data
    row with a cell that is not empty, a list item holding a letter or digit, or
    an image (a linked image by its inner image, its target URL-decoded) whose
    file passes the same file rule.
    """
    path = (asset.get("path") or "").strip()
    if path:
        ok, why = asset_file_ok(piece.root, path)
        return ok, path if ok else "%s %s" % (path, why)
    kind = asset.get("kind")
    shapes, what = IN_DRAFT_KINDS.get(kind, (None, None))
    if shapes is None:
        return False, "a %s needs a file path" % kind
    line = asset_reference(draft, asset)
    if line is None:
        return False, "no reference in the draft, so no block to find"
    for n in range(line + 1, draft.n_lines + 1):
        s = draft.lines[n - 1].strip()
        if not s or s.startswith("<!--"):
            continue
        fence = FENCE_RE.match(s)
        img = IMAGE_RE.match(s)
        item = LIST_RE.match(s)
        if "fence" in shapes and fence:
            ok, why = _fence_block(draft, n, fence.group(1))
        elif "image" in shapes and img:
            # Every image on the line is checked, so a good first image cannot vouch for a broken second one.
            ok, why = True, None
            for m in IMAGE_RE.finditer(s):
                ok, why = _image_target(piece, draft, n, m.group(1) if m.group(1) is not None else m.group(2))
                if not ok:
                    break
        elif shapes == "table" and s.startswith("|"):
            ok, why = _table_block(draft, n)
        elif shapes == "list" and item:
            ok, why = (True, None) if any(ch.isalnum() for ch in (item.group(1) or "")) else (
                False, "the list item on line %d holds no letter or digit" % n)
        else:
            return False, "line %d after the reference is not %s" % (n, what)
        return (True, "in the draft at line %d" % n) if ok else (False, why)
    return False, "nothing follows the reference on line %d" % line


def asset_exists(piece, draft, asset):
    return asset_status(piece, draft, asset)[0]


def _validate_title(t, given, located, ctx, P):
    """The requirements reader's answer for the draft's title: held to the brief's working title or not."""
    title = ctx.draft.title_unit()
    titled = [f for f, _ in located if f["code"] == "REQ-TITLE"]
    if title is None:
        if t is not None:
            P("title must be null or left out, since the draft has no H1 title")
        for f in titled:
            P("finding %s is REQ-TITLE, but the draft has no H1 title" % f["id"])
        return
    if not isinstance(t, dict):
        P('title must be {"line", "held_to_brief", "why"} for the draft\'s title on line %d%s' % (
            title.line, "" if given else "; the artifact leaves it out"))
        return
    if t.get("line") != title.line:
        P("title line %r must be %d, the line of the draft's first H1" % (t.get("line"), title.line))
    held = t.get("held_to_brief")
    if not isinstance(held, bool):
        P("title held_to_brief %r must be true or false" % (held,))
    if not _nonempty(t.get("why")):
        P("title why must say in a sentence how the title compares with the working title")
    on_line = [f for f in titled if f["line"] == title.line]
    if held is False and len(on_line) != 1:
        P("title is not held to the brief, so exactly one REQ-TITLE block finding sits on line %d (there are %d)"
          % (title.line, len(on_line)))
    if held is True and titled:
        P("title is held to the brief, so no REQ-TITLE finding belongs in the artifact")
    for f in titled:
        if f["line"] != title.line:
            P("finding %s is REQ-TITLE, so it sits on line %d, the draft's title" % (f["id"], title.line))
        if f["severity"] != "block":
            P("finding %s is REQ-TITLE, so its severity is block" % f["id"])


def _validate_requirements(art, ctx, P):
    located = _validate_findings("requirements", art, ctx, P)
    brief = ctx.brief or {}
    reqs = [r.get("id") for r in brief.get("requirements") or [] if isinstance(r, dict)]
    kinds = {r.get("id"): r.get("kind") for r in brief.get("requirements") or [] if isinstance(r, dict)}
    assets = [a for a in brief.get("assets") or [] if isinstance(a, dict)]
    rl = art.get("requirements")
    if not isinstance(rl, list):
        P("requirements must be a list with one entry per requirement of the brief")
        rl = []
    seen = set()
    for n, r in enumerate(rl):
        w = "requirements[%d]" % n
        if not isinstance(r, dict):
            P(w + " must be an object")
            continue
        rid = r.get("id")
        if rid not in reqs:
            P("%s id %r is not a requirement of the brief (the brief has %s)" % (w, rid, _ids(reqs) or "none"))
            continue
        w = "requirements[%d] (%s)" % (n, rid)
        if rid in seen:
            P(w + " is listed twice")
            continue
        seen.add(rid)
        if not isinstance(r.get("met"), bool):
            P(w + " met must be true or false")
        where = r.get("where")
        if not isinstance(where, list) or not all(isinstance(x, int) and not isinstance(x, bool) for x in where):
            P(w + " where must be a list of line numbers")
            where = []
        for x in where:
            if not 1 <= x <= ctx.draft.n_lines:
                P("%s where names line %d, outside the draft's %s" % (w, x, _plural(ctx.draft.n_lines, "line")))
        # A ban is met by what the draft leaves out, so a met ban has no line to point at.
        if r.get("met") is True and not where and kinds.get(rid) != "ban":
            P(w + " is met, so where must list the lines that meet it")
        if not _nonempty(r.get("why")):
            P(w + " why must give one sentence of reason")
        if r.get("met") is False and not any(f["code"] == "REQ-UNMET" and rid in f.get("evidence", [])
                                             for f, _ in located):
            P("%s is not met, so a REQ-UNMET finding must cite %s in its evidence" % (w, rid))
    missing = [x for x in reqs if x not in seen]
    if missing:
        P("requirements is missing %s. Every requirement of the brief is listed" % _ids(missing))
    _validate_title(art.get("title", None), "title" in art, located, ctx, P)
    al = art.get("assets")
    if not isinstance(al, list):
        P("assets must be a list with one entry per asset of the brief")
        al = []
    known = {a["id"]: a for a in assets}
    seen_a, computed = set(), []
    for n, a in enumerate(al):
        w = "assets[%d]" % n
        if not isinstance(a, dict):
            P(w + " must be an object")
            continue
        aid = a.get("id")
        if _h(aid) not in known:
            P("%s id %r is not an asset of the brief (the brief has %s)" % (w, aid, _ids(known) or "none"))
            continue
        w = "assets[%d] (%s)" % (n, aid)
        if aid in seen_a:
            P(w + " is listed twice")
            continue
        seen_a.add(aid)
        ref = a.get("referenced_at")
        if ref is not None and (not isinstance(ref, int) or isinstance(ref, bool) or not 1 <= ref <= ctx.draft.n_lines):
            P("%s referenced_at %r must be a line of the draft or null" % (w, ref))
        if not isinstance(a.get("file_exists"), bool):
            P(w + " file_exists must be true or false (pv recomputes it either way)")
        if ref is None and not any(f["code"] == "REQ-ASSET" and aid in f.get("evidence", []) for f, _ in located):
            P("%s has no reference, so a REQ-ASSET finding must cite %s in its evidence" % (w, aid))
        computed.append({"id": aid, "reader_referenced_at": ref, "reader_file_exists": a.get("file_exists"),
                         "referenced_at": asset_reference(ctx.draft, known[aid]),
                         "file_exists": asset_exists(ctx.piece, ctx.draft, known[aid])})
    missing = [x for x in known if x not in seen_a]
    if missing:
        P("assets is missing %s. Every asset of the brief is listed" % _ids(missing))
    return {"assets": computed}


def _validate_coldread(art, ctx, P):
    located = _validate_findings("coldread", art, ctx, P)
    if not _nonempty(art.get("reader_profile")):
        P("reader_profile must say in a sentence or two who the reader is")
    ans = art.get("answers")
    if not isinstance(ans, dict):
        P("answers must be an object with what_is_it_about, what_i_learned, what_worked, where_i_stopped_caring, "
          "what_i_did_not_believe, could_not_restate, would_i_act, why and objections")
        return {}
    if not _nonempty(ans.get("what_is_it_about")):
        P("answers.what_is_it_about must be a non-empty string")
    for k in ("what_i_learned", "objections"):
        v = ans.get(k)
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            P("answers.%s must be a list of strings" % k)
    for k, code in (("where_i_stopped_caring", "COLD-STOPPED"), ("what_i_did_not_believe", "COLD-DOUBT")):
        v = ans.get(k)
        if not isinstance(v, list):
            P('answers.%s must be a list of {"line", "why"}' % k)
            continue
        for n, e in enumerate(v):
            w = "answers.%s[%d]" % (k, n)
            if not isinstance(e, dict):
                P('%s must be {"line", "why"}' % w)
                continue
            line = e.get("line")
            if not isinstance(line, int) or isinstance(line, bool) or not 1 <= line <= ctx.draft.n_lines:
                P("%s line %r must be a line of the draft (1 to %d)" % (w, line, ctx.draft.n_lines))
                continue
            if not _nonempty(e.get("why")):
                P(w + " why must give the reason")
            if not any(f["code"] == code and f["line"] == line for f, _ in located):
                P("%s names line %d, so a %s finding must sit on line %d" % (w, line, code, line))
    _validate_could_not_restate(ans.get("could_not_restate"), art.get("findings"), ctx, P)
    v = ans.get("what_worked")
    if not isinstance(v, list) or not all(_nonempty(x) for x in v):
        P("answers.what_worked must be a list of strings, empty when nothing worked")
    act = ans.get("would_i_act")
    if act not in ("yes", "no"):
        P("answers.would_i_act %r must be yes or no" % act)
    if not _nonempty(ans.get("why")):
        P("answers.why must give the reason for would_i_act")
    noact = [f for f, _ in located if f["code"] == "COLD-NOACT"]
    if act == "no" and len(noact) != 1:
        P("answers.would_i_act is no, so exactly one COLD-NOACT block finding gives the reason (there are %d)"
          % len(noact))
    if act == "yes" and noact:
        P("answers.would_i_act is yes, so no COLD-NOACT finding belongs in the artifact")
    blocks = [f for f, _ in located if f.get("severity") == "block" and f["code"] != "COLD-NOACT"]
    if act == "yes" and blocks:
        P("answers.would_i_act is yes, but %s %s block finding%s of your own; a reader stopped by a block would not "
          "act, so answer no or resolve them in your reading" % (
              _join_and([printable(f.get("id"), 40) for f in blocks]), "is a" if len(blocks) == 1 else "are",
              "" if len(blocks) == 1 else "s"))
    objs = ans.get("objections")
    n_obj = sum(1 for f, _ in located if f["code"] == "COLD-OBJECTION")
    if isinstance(objs, list) and n_obj != len(objs):
        P("answers.objections holds %s, so the artifact holds as many COLD-OBJECTION warn findings (it holds %d)"
          % (_plural(len(objs), "objection"), n_obj))
    return {}


def _validate_could_not_restate(v, findings, ctx, P):
    """answers.could_not_restate against the COLD-UNPARSEABLE findings: an entry for each and a finding for each
    entry, on the same line. A finding counts here by its code and line even when another field of it is refused,
    so one mistake is reported once."""
    findings = findings if isinstance(findings, list) else []
    located = [(f, None) for f in findings if isinstance(f, dict) and f.get("code") == "COLD-UNPARSEABLE"
               and isinstance(f.get("line"), int) and not isinstance(f.get("line"), bool)]
    if not isinstance(v, list):
        P('answers.could_not_restate must be a list of {"line", "why", "restatement"}, empty when you could restate '
          'every sentence')
        return
    lines = set()
    for n, e in enumerate(v):
        w = "answers.could_not_restate[%d]" % n
        if not isinstance(e, dict):
            P('%s must be {"line", "why", "restatement"}' % w)
            continue
        line = e.get("line")
        if not isinstance(line, int) or isinstance(line, bool) or not 1 <= line <= ctx.draft.n_lines:
            P("%s line %r must be a line of the draft (1 to %d)" % (w, line, ctx.draft.n_lines))
            continue
        if line in lines:
            P("%s names line %d again; list each sentence you could not restate once" % (w, line))
            continue
        lines.add(line)
        if not _nonempty(e.get("why")):
            P(w + " why must say what stopped you restating it")
        on_line = next((f.get("excerpt") for f, _ in located if f["line"] == line
                        and isinstance(f.get("excerpt"), str)), None)
        if on_line is None:
            on_line = ctx.draft.lines[line - 1] if line - 1 < len(ctx.draft.lines) else None
        why = restatement_problem("COLD-UNPARSEABLE", e.get("restatement"), on_line)
        if why:
            P("%s restatement %s" % (w, why))
        if not any(f["code"] == "COLD-UNPARSEABLE" and f["line"] == line for f, _ in located):
            P("%s names line %d, so a COLD-UNPARSEABLE finding must sit on line %d" % (w, line, line))
    for n, f in enumerate(findings):
        if (f, None) in located and f["line"] not in lines:
            P("%s is a COLD-UNPARSEABLE finding on line %d, so answers.could_not_restate names line %d"
              % (_fwhere(n, f), f["line"], f["line"]))


def _validate_external(art, ctx, P):
    st = art.get("status") if isinstance(art, dict) else None
    if st not in EXTERNAL_STATUSES:
        P("status %r must be one of %s" % (st, ", ".join(EXTERNAL_STATUSES)))
        return {}
    if not isinstance(art.get("detail", ""), str):
        P("detail must be a string")
    if st != "ok":
        if not _nonempty(art.get("detail")):
            P("detail must say why the status is %s" % st)
        if art.get("findings") not in ([], None):
            P("findings must be empty when the status is %s" % st)
        return {}
    return _validate_voice("external", art, ctx, P)


# Control characters a string field may hold. A fix may span lines and hold a tab. An excerpt must
# be a literal substring of the draft, so it may hold any character the draft itself holds.
FIELD_ALLOW = {"fix": "\n\t"}


def _control_problems(obj, P, where="", key=None, draft_chars=""):
    if isinstance(obj, str):
        bad = control_chars(obj, draft_chars if key == "excerpt" else FIELD_ALLOW.get(key, ""))
        if bad and all(0xD800 <= int(b[2:], 16) <= 0xDFFF for b in bad):
            P("%s holds %s; readers write plain text" % (where or "the artifact", bad_chars_phrase(bad)))
        elif bad:
            P("%s holds a control character (%s). Readers write plain text and only fix may hold a newline "
              "or a tab" % (where or "the artifact", ", ".join(bad[:4])))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if not isinstance(k, str) or control_chars(k):
                P("%s has a key holding a control character" % (where or "the artifact"))
                continue
            _control_problems(v, P, "%s.%s" % (where, k) if where else k, k, draft_chars)
    elif isinstance(obj, list):
        for n, v in enumerate(obj):
            _control_problems(v, P, "%s[%d]" % (where, n), key, draft_chars)


def validate_artifact(inst, art, ctx):
    """Return (problems, computed). An empty problem list means the artifact may be stored."""
    P = Problems()
    if inst not in INSTRUMENTS or inst == "check":
        raise PvError("instrument %s is not a reader instrument" % inst)
    if not ctx.draft.exists:
        P("the draft %s does not exist" % shown_path(ctx.draft.path))
        return P.items, {}
    if not _common(inst, art, ctx, P):
        return P.items, {}
    draft_chars = "".join(set(RE_UNPRINTABLE.findall(ctx.draft.text))) if ctx.draft.exists else ""
    _control_problems({k: v for k, v in art.items() if k != "pv"}, P, draft_chars=draft_chars)
    if inst in ("facts", "requirements") and not ctx.brief:
        P("piece %s has no brief, so %s ids cannot be checked" % (ctx.piece.slug, inst))
        return P.items, {}
    if inst in ("voice", "external") and ctx.store is None:
        P("no plainvoice 2 voice resolves, so the evidence ids cannot be checked")
        return P.items, {}
    fn = {"voice": lambda: _validate_voice("voice", art, ctx, P), "facts": lambda: _validate_facts(art, ctx, P),
          "requirements": lambda: _validate_requirements(art, ctx, P),
          "coldread": lambda: _validate_coldread(art, ctx, P), "external": lambda: _validate_external(art, ctx, P)}
    computed = fn[inst]()
    return P.items, computed


# Ingest ------------------------------------------------------------------

class Rejected(Exception):
    def __init__(self, inst, source, problems):
        self.inst, self.source, self.problems = inst, source, problems
        super().__init__(self.render())

    def render(self, moved=None):
        lines = ["rejected %s artifact %s, nothing was stored. %s:" % (self.inst, printable(self.source),
                                                                      _plural(len(self.problems), "problem"))]
        lines += ["  - %s" % printable(p) for p in self.problems]
        if moved:
            lines.append("pv moved the rejected file to %s. Read the draft again, write a new artifact that "
                         "answers every problem above and ingest that file." % printable(str(moved)))
        else:
            lines.append("Fix every problem above and ingest again.")
        return "\n".join(lines)


def set_aside(path, root=None):
    """Move a rejected artifact file to <name>.rejected-<n>.json beside it, n the first number not taken, so a
    retry starts from a new file and not from a patch of the rejected one. pv moves only a regular file, not a
    symlink, that lies inside a work directory pv work new made in this project; any other file stays where it
    is, so a wrong path never moves a draft, a record or a corpus file. Returns (new path, None) or (None, why it
    stayed)."""
    from . import work as W
    p = Path(path)
    try:
        st = os.lstat(p)
    except OSError as e:
        return None, fs_why(e)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None, "it is a symlink or not a regular file, which pv never moves"
    if W.work_dir_of(p, root or project_dir()) is None:
        return None, ("pv moves a rejected file only inside a work directory it made (pv work new --piece <slug>), "
                      "so it leaves this one where it is")
    try:
        base = p.name[:-5] if p.name.endswith(".json") else p.name
        for n in range(1, 10000):
            target = p.with_name("%s.rejected-%d.json" % (base, n))
            if not os.path.lexists(target):
                os.rename(p, target)
                return target, None
        return None, "every name up to %s.rejected-9999.json is taken" % base
    except OSError as e:
        return None, fs_why(e)


def _write_recorded(piece, path, data):
    """Write a file pv owns and return the log fields that record its hash."""
    data = data.encode("utf-8") if isinstance(data, str) else data
    _write(path, data)
    return {"file": Path(path).relative_to(piece.dir).as_posix(), "file_sha256": sha256_bytes(data)}


def recorded_entries(piece):
    """The log entry of pv's last write of each file, from log.jsonl."""
    return {e["file"]: e for e in piece.events() if e.get("file") and e.get("file_sha256")}


def recorded_hashes(piece):
    """The hash pv last recorded for each file it wrote."""
    return {k: e["file_sha256"] for k, e in recorded_entries(piece).items()}


def _canon(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


# What no judgment reads. The models section names which model plays each role. These two
# external keys decide whether and when the external reader is launched. external.command is
# left out here too and goes into the external artifact's own fingerprint, so changing it sends
# only the external reader back to work.
FINGERPRINT_SKIP_SECTIONS = ("models", "limits")
FINGERPRINT_SKIP = (("external", "enabled"), ("external", "timeout_s"), ("external", "command"))
# voice.json fields that enter a pack. Name and dates stay out of every pack.
PROFILE_FIELDS = ("summary", "registers", "smoothing")


def voice_fingerprint(store):
    """The judgment fingerprint: what a reader's judgment depends on in the voice.

    That is which voice it is, its rules, the dials an instrument or a pack
    reads and the voice.json fields a pack prints. Pairs, flags and corpus
    additions leave it unchanged, so adding material does not force a new
    audit. None when no plainvoice 2 voice resolves.
    """
    if store is None:
        return None
    v = store.voice() or {}
    dials = json.loads(_canon(store.dials()))
    for sec in FINGERPRINT_SKIP_SECTIONS:
        dials.pop(sec, None)
    for sec, key in FINGERPRINT_SKIP:
        if isinstance(dials.get(sec), dict):
            dials[sec].pop(key, None)
    return {"voice": text_sha(_canon([v.get("name"), v.get("created")])),
            "rules": text_sha(_canon(sorted(store.rules(), key=lambda r: str(r.get("id")) if isinstance(r, dict)
                                            else ""))),
            "dials": text_sha(_canon(dials)),
            "profile": text_sha(_canon({k: v.get(k) for k in PROFILE_FIELDS}))}


def external_fingerprint(store):
    """The judgment fingerprint plus external.command, for the external artifact alone."""
    if store is None:
        return None
    return text_sha(_canon([voice_fingerprint(store), store.dials().get("external", {}).get("command")]))


def _corpus_file_sha(store, e):
    sha = e.get("sha256")
    if isinstance(sha, str) and HEX64.fullmatch(sha):
        return sha
    try:
        return sha256_bytes((store.corpus_dir / e["file"]).read_bytes())
    except (OSError, KeyError, TypeError):
        return None


def corpus_fingerprint(store):
    """The sorted sha256 of every confirmed corpus file, as the index records it."""
    if store is None:
        return None
    return sorted(x for x in (_corpus_file_sha(store, e) for e in store.eligible_corpus()) if x)


def corpus_edited(store):
    """Confirmed corpus files whose bytes no longer match the sha256 the index recorded when they were added."""
    out = []
    for e in store.eligible_corpus():
        sha = e.get("sha256")
        if not (isinstance(sha, str) and HEX64.fullmatch(sha)):
            continue
        try:
            if sha256_bytes((store.corpus_dir / e["file"]).read_bytes()) != sha:
                out.append(e["file"])
        except OSError:
            out.append(e["file"])
    return out


def pv_block(piece, ctx, source):
    """The metadata pv stores beside an artifact. The artifact itself is kept exactly as validated."""
    return {"ingested_at": now(), "source": str(source), "draft": piece.draft_rel,
            "fingerprint_version": FINGERPRINT_VERSION, "voice_fingerprint": voice_fingerprint(ctx.store),
            "corpus_fingerprint": corpus_fingerprint(ctx.store),
            "brief_sha": brief_sha(ctx.brief) if ctx.brief else None, "stance_sha": stance_sha(ctx.brief)}


def is_recorded(piece, path, hashes=None):
    """Whether a file pv wrote is unchanged since pv wrote it."""
    hashes = recorded_hashes(piece) if hashes is None else hashes
    rel = Path(path).relative_to(piece.dir).as_posix()
    try:
        return fs_is_file(path) and hashes.get(rel) == sha256_bytes(read_capped(path, "the stored file"))
    except PvError:
        return False


def _store_artifact(piece, draft, inst, payload, source):
    adir = piece.audit_dir(draft.sha)
    snap = adir / "draft.md"
    try:
        adir.mkdir(parents=True, exist_ok=True)
        if not snap.exists():
            atomic_write(snap, draft.raw)
    except OSError as e:
        raise PvError("cannot write %s (%s)" % (snap, e.strerror or e))
    rec = _write_recorded(piece, adir / ("%s.json" % inst), json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    n = len(payload.get("findings") or [])
    piece.log(dict({"event": "ingest", "instrument": inst, "draft_sha256": draft.sha, "source": str(source),
                    "findings": n, "status": payload.get("status")}, **rec))
    return adir / ("%s.json" % inst)


def ingest_check(piece, draft, art, source, store=None):
    P = Problems()
    if not draft.exists:
        raise Rejected("check", source, ["the draft %s does not exist" % shown_path(draft.path)])
    store = resolve_store(store)
    fresh = piece_check(draft, store, piece.brief())
    fj = fresh.to_json()
    if not isinstance(art, dict):
        raise Rejected("check", source, ["the artifact must be the JSON object pv check --json prints"])
    if art.get("schema") != SCHEMA_CHECK:
        P("schema %r must be %s, the output of pv check --json" % (art.get("schema"), SCHEMA_CHECK))
    if art.get("draft_sha256") != fj["draft_sha256"]:
        P("draft_sha256 %s is not the current draft's %s; run pv check <draft> --json again"
          % (str(art.get("draft_sha256"))[:12], fj["draft_sha256"][:12]))
    key = lambda f: (f.get("code"), f.get("line"), f.get("severity"), f.get("excerpt"))
    if not isinstance(art.get("findings"), list):
        P("findings must be the list pv check --json prints")
    theirs = [key(f) for f in art.get("findings") if isinstance(f, dict)] if isinstance(art.get("findings"), list) \
        else []
    ours = [key(f) for f in fresh.findings]
    if not P and theirs != ours:
        P("the findings differ from a fresh pv check of this draft with the current voice (%d in the file, %d "
          "now); run pv check <draft> --json again" % (len(theirs), len(ours)))
    if P:
        raise Rejected("check", source, P.items)
    payload = dict(fj, instrument="check",
                   pv={"ingested_at": now(), "source": str(source), "recomputed": True,
                       "fingerprint_version": FINGERPRINT_VERSION, "voice_fingerprint": voice_fingerprint(store)})
    return _store_artifact(piece, draft, "check", payload, source)


def ingest(inst, path_or_obj, draft_path, store=None, source=None):
    """Validate and store an artifact. Raises Rejected with every problem, storing nothing."""
    if inst not in INSTRUMENTS:
        raise PvError("unknown instrument %s; use one of %s" % (inst, ", ".join(INSTRUMENTS)))
    if inst == "external":
        raise PvError("external artifacts come only from pv external run, which runs the reader itself; "
                      "an external artifact ingested by hand would not count")
    piece = piece_for_draft(draft_path)
    draft = Draft(piece.draft_path)
    if isinstance(path_or_obj, (str, Path)):
        source = source or str(path_or_obj)
        if not fs_is_file(path_or_obj, "the artifact") and not os.path.lexists(path_or_obj):
            raise PvError("no such file %s" % shown_path(path_or_obj))
        try:
            art = json.loads(read_text_capped(path_or_obj, "the artifact"))
        except FsError as e:
            if "not UTF-8" in str(e):
                raise Rejected(inst, source, ["the file is not UTF-8 text"])
            raise
        except ValueError as e:
            raise Rejected(inst, source, ["the file is not valid JSON (%s)" % e])
        except RecursionError:
            raise Rejected(inst, source, ["the file nests too deep to read as JSON"])
    else:
        art, source = path_or_obj, source or "(in memory)"
    if too_deep(art):
        raise Rejected(inst, source, ["the artifact nests deeper than %d levels" % MAX_JSON_DEPTH])
    if inst == "check":
        return ingest_check(piece, draft, art, source, store)
    ctx = Ctx(piece, draft, store)
    problems, computed = validate_artifact(inst, art, ctx)
    if problems:
        raise Rejected(inst, source, problems)
    payload = dict(art)
    payload["pv"] = dict(pv_block(piece, ctx, source), computed=computed.get("assets"))
    return _store_artifact(piece, draft, inst, payload, source)


# Findings and waivers ----------------------------------------------------

def tampered_artifacts(piece, sha):
    """Instruments whose stored artifact was changed after pv stored it."""
    adir = piece.audit_dir(sha)
    hashes = recorded_hashes(piece)
    return [i for i in INSTRUMENTS if (adir / ("%s.json" % i)).is_file()
            and not is_recorded(piece, adir / ("%s.json" % i), hashes)]


def load_artifacts(piece, sha):
    """Stored artifacts for a draft sha. A file changed outside pv counts as missing."""
    adir = piece.audit_dir(sha)
    hashes = recorded_hashes(piece)
    out = {}
    for inst in INSTRUMENTS:
        p = adir / ("%s.json" % inst)
        if not p.is_file() or not is_recorded(piece, p, hashes):
            continue
        try:
            with open(p, encoding="utf-8") as fh:
                a = json.load(fh)
        except (ValueError, OSError, RecursionError):
            continue
        if not isinstance(a, dict):
            continue
        # A stored artifact of another sha under the same 12-character prefix is not this draft's.
        if a.get("draft_sha256") == sha:
            out[inst] = a
    return out


def waivers_trusted(piece, sha):
    p = piece.audit_dir(sha) / "waivers.json"
    return not p.is_file() or is_recorded(piece, p)


def load_waivers(piece, sha):
    """Waivers pv recorded for a draft sha. A waivers file changed outside pv holds none."""
    p = piece.audit_dir(sha) / "waivers.json"
    if not p.is_file() or not is_recorded(piece, p):
        return []
    try:
        with open(p, encoding="utf-8") as fh:
            ws = json.load(fh)
    except (OSError, ValueError, RecursionError):
        return []
    if not isinstance(ws, list):
        return []
    # A waiver counts when pv waive logged it with the same words for this draft.
    logged = {(e.get("finding"), e.get("quote"), e.get("draft_sha256")) for e in piece.events()
              if e.get("event") == "waive"}
    return [w for w in ws if isinstance(w, dict) and w.get("by") == "author"
            and quote_words(w.get("quote")) >= MIN_QUOTE_WORDS
            and (w.get("finding"), w.get("quote"), w.get("draft_sha256")) in logged]


# Fields of a finding that say nothing about what was judged. Everything else is in the waiver key.
VOLATILE_FINDING_FIELDS = ("status",)
# start is the character offset of the excerpt, so identical findings on one line are separate waivers.
CHECK_KEY_FIELDS = ("code", "severity", "line", "start", "excerpt", "message", "rule_id")


def finding_sha(inst, f, art=None):
    """sha256 of what a waiver covers. A finding that differs in any judged field gets another key.

    For pv check it is the judged fields of the fresh finding, since check ids
    are renumbered on every run. For the external status it is the status, the
    detail and the reader of the stored run.
    """
    if inst == "external" and f == "disagree":
        v, e = art
        body = {"disagree": [(v or {}).get("overall"), (e or {}).get("overall")]}
    elif inst == "external" and f is None:
        a = art or {}
        body = {"status": a.get("status"), "detail": a.get("detail"),
                "model": (a.get("reader") or {}).get("model") if isinstance(a.get("reader"), dict) else None}
    elif inst == "voice" and f is None:
        body = {"overall": (art or {}).get("overall")}
    elif inst == "check":
        body = {k: f.get(k) for k in CHECK_KEY_FIELDS}
    else:
        body = {k: v for k, v in f.items() if k not in VOLATILE_FINDING_FIELDS}
    return text_sha(_canon([inst, body]))


def waiver_for(waivers, inst, f, art=None):
    k = finding_sha(inst, f, art)
    for w in waivers:
        if w.get("instrument") == inst and w.get("finding_sha") == k:
            return w
    return None


def wellformed(f):
    """Whether a stored finding has the shape every command reads. Ingest refuses any other, so one that is not
    comes from a file pv did not write; it is left out of every list and its artifact fails the gate."""
    return (isinstance(f, dict) and isinstance(f.get("id"), str) and isinstance(f.get("code"), str)
            and f.get("severity") in FINDING_SEVERITIES and isinstance(f.get("line"), int)
            and not isinstance(f.get("line"), bool) and isinstance(f.get("excerpt"), str)
            and isinstance(f.get("message"), str) and isinstance(f.get("evidence", []), list)
            and all(isinstance(x, str) for x in f.get("evidence", []))
            and (f.get("fix") is None or isinstance(f.get("fix"), str)))


def stored_findings(art):
    """The well-formed findings of a stored artifact with a count of the others it holds."""
    fs = art.get("findings") if isinstance(art, dict) else None
    fs = fs if isinstance(fs, list) else []
    good = [f for f in fs if wellformed(f)]
    return good, len(fs) - len(good) + (0 if art is None or isinstance(art.get("findings"), list) else 1)


def collect_findings(piece, draft, store=None, ctx=None):
    """Every finding for the current draft: fresh pv check block and warn findings, then the readers'."""
    rows = []
    if not draft.exists:
        return rows, {}, [], None
    ctx = ctx or Ctx(piece, draft, store)
    arts = load_artifacts(piece, draft.sha)
    waivers = load_waivers(piece, draft.sha)
    for f in ctx.check.findings:
        if f["severity"] == "candidate":
            continue
        w = waiver_for(waivers, "check", f)
        rows.append({"id": "check:%s" % f["id"], "instrument": "check", "local_id": f["id"], "code": f["code"],
                     "severity": f["severity"], "line": f["line"], "excerpt": f["excerpt"],
                     "message": f["message"], "evidence": [f["rule_id"]] if f.get("rule_id") else [],
                     "fix": None, "repair": "hint", "fix_hint": f.get("fix_hint"),
                     "status": "waived" if w else "open", "waiver": w})
    ctx.unreadable = {}
    for inst in FINDING_SOURCES:
        a = arts.get(inst)
        if not a:
            continue
        found, odd = stored_findings(a)
        if odd:
            ctx.unreadable[inst] = odd
        for f in found:
            w = waiver_for(waivers, inst, f)
            rows.append({"id": "%s:%s" % (inst, f["id"]), "instrument": inst, "local_id": f["id"],
                         "code": f["code"], "severity": f["severity"], "line": f["line"],
                         "excerpt": f["excerpt"], "message": f["message"], "evidence": f.get("evidence") or [],
                         "fix": f.get("fix"), "repair": "delete" if f.get("delete") is True
                         else "replace" if _nonempty(f.get("fix")) else None,
                         "kind": f.get("kind"), "analogy": f.get("analogy") is True,
                         "confidence": f.get("confidence"),
                         "status": "waived" if w else "open", "waiver": w})
            if inst == "coldread" and isinstance(f.get("restatement"), str):
                rows[-1]["restatement"] = f["restatement"]
    return rows, arts, waivers, ctx


# Findings against an earlier draft --------------------------------------------------------------------------

SINCE_MARKS = ("carried", "new on changed text", "new on unchanged text")


def earlier_draft(piece, ref):
    """(sha, Draft) of an earlier draft pv read: the audit snapshot whose sha starts with ref. A prefix of at
    least 7 characters names it when one snapshot matches."""
    ref = (ref or "").strip().lower()
    if not ref:
        raise PvError("--since takes the sha of an earlier draft; it is empty")
    if not re.fullmatch(r"[0-9a-f]{7,64}", ref):
        raise PvError("--since takes the sha of an earlier draft, at least 7 hex characters as pv prints them")
    found = []
    if piece.audits_dir.is_dir():
        for d in sorted(piece.audits_dir.iterdir()):
            snap = d / "draft.md"
            if not (d.name.startswith(ref[:12]) or ref.startswith(d.name)) or not snap.is_file():
                continue
            sha = sha256_bytes(read_capped(snap, "the snapshot"))
            if sha.startswith(ref):
                found.append((sha, Draft(snap)))
    if not found:
        raise PvError("no earlier draft with sha %s; pv keeps a draft it read under %s" % (
            ref[:12], shown_path(piece.audits_dir)))
    if len(found) > 1:
        raise PvError("sha %s names %d earlier drafts; give more of it" % (ref, len(found)))
    return found[0]


def previous_draft(piece, sha):
    """(sha, Draft) of the draft read last before the one with this sha, from the ingest events of the log, or
    None when no earlier draft was read."""
    seen = []
    for e in piece.events():
        d = e.get("draft_sha256")
        if e.get("event") == "ingest" and isinstance(d, str) and d != sha:
            seen.append(d)
    for d in reversed(seen):
        snap = piece.audit_dir(d) / "draft.md"
        if snap.is_file():
            try:
                if sha256_bytes(read_capped(snap, "the snapshot")) == d:
                    return d, Draft(snap)
            except PvError:
                continue
    return None


def finding_unit(draft, f):
    """The unit a finding sits in: the one holding the start of its excerpt, else the first on its line."""
    line, ex = f.get("line"), f.get("excerpt")
    if not isinstance(line, int) or isinstance(line, bool):
        return None
    start = draft.locate(ex, line) if isinstance(ex, str) and ex else None
    units = draft.doc.units
    if start is not None:
        hit = next((u for u in units if u.start <= start < max(u.end, u.start + 1)), None)
        if hit is not None:
            return hit
    return next((u for u in units if u.line <= line <= u.end_line), None)


def _since_key(draft, f, inst):
    u = finding_unit(draft, f)
    text = u.text if u is not None else (draft.lines[f["line"] - 1] if isinstance(f.get("line"), int)
                                          and 1 <= f["line"] <= len(draft.lines) else "")
    return (inst, f.get("code"), text_sha(normalize_ws(text))), u


def mark_since(rows, draft, piece, earlier):
    """Mark each row against an earlier draft: carried when the earlier draft had a finding of the same reader
    and code on a unit of the same text, new on unchanged text when the unit's text is the same and no such
    finding was raised then, new on changed text otherwise. The text of a unit is compared by text_sha."""
    sha, old = earlier
    old_texts = {text_sha(normalize_ws(u.text)) for u in old.doc.units}
    old_texts |= {text_sha(normalize_ws(ln)) for ln in old.lines if ln.strip()}
    old_keys = set()
    for inst, a in load_artifacts(piece, sha).items():
        found, _ = stored_findings(a)
        for f in found:
            old_keys.add(_since_key(old, f, inst)[0])
    counts = dict.fromkeys(SINCE_MARKS, 0)
    for r in rows:
        key, u = _since_key(draft, r, r["instrument"])
        mark = "carried" if key in old_keys else ("new on unchanged text" if key[2] in old_texts
                                                  else "new on changed text")
        r["since"] = {"draft_sha256": sha, "mark": mark, "unit": u.n if u is not None else None}
        counts[mark] += 1
    return counts


def changed_outside_pv(piece, sha):
    """The readers whose stored artifact for a draft sha is there but no longer the file pv recorded."""
    adir = piece.audit_dir(sha)
    hashes = recorded_hashes(piece)
    return [inst for inst in INSTRUMENTS if (adir / ("%s.json" % inst)).is_file()
            and not is_recorded(piece, adir / ("%s.json" % inst), hashes)]


def changed_note(sha, changed):
    """The note that an earlier artifact was edited outside pv and so marks nothing, or ""."""
    if not changed:
        return ""
    return ("the %s artifact%s of draft %s %s changed outside pv, so pv does not use %s to mark findings"
            % (_join_and(changed), "" if len(changed) == 1 else "s", sha[:12], "was" if len(changed) == 1 else
               "were", "it" if len(changed) == 1 else "them"))


def since_line(sha, counts, changed=()):
    line = "since draft %s: %s" % (sha[:12], ", ".join("%d %s" % (counts[m], m) for m in SINCE_MARKS))
    return semicolon(line, changed_note(sha, changed)) if changed else line


def waive(finding_id, quote, draft_path=None):
    check_quote(quote, "waiver")
    if ":" not in finding_id:
        raise PvError("finding ids look like voice:v001 or facts:fx002, as pv findings prints them")
    inst, local = finding_id.split(":", 1)
    if inst not in INSTRUMENTS:
        raise PvError("unknown instrument %s in %s" % (inst, finding_id))
    pieces = [piece_for_draft(draft_path)] if draft_path else all_pieces(project_dir())
    matches = []
    for p in pieces:
        d = Draft(p.draft_path)
        if not d.exists:
            continue
        arts = load_artifacts(p, d.sha)
        if inst == "external" and local in ("status", "disagree"):
            a = arts.get("external")
            if a is not None:
                matches.append((p, d, None, a if local == "status" else (arts.get("voice"), a)))
            continue
        if inst == "voice" and local == "overall":
            a = arts.get("voice")
            if a is not None:
                matches.append((p, d, None, a))
            continue
        if inst == "check":
            ctx = Ctx(p, d)
            for f in ctx.check.findings:
                if f["id"] == local and f["severity"] != "candidate":
                    matches.append((p, d, f, None))
            continue
        a = arts.get(inst)
        for f in stored_findings(a)[0] if a else []:
            if f.get("id") == local:
                matches.append((p, d, f, a))
    if not matches:
        raise PvError("no finding %s for the current draft of %s" % (
            finding_id, pieces[0].slug if len(pieces) == 1 else "any piece"))
    if len(matches) > 1:
        raise PvError("%s exists in pieces %s; pass --draft to say which" % (
            finding_id, ", ".join(m[0].slug for m in matches)))
    p, d, f, a = matches[0]
    waivers = load_waivers(p, d.sha)
    if inst == "voice" and local == "overall":
        ans = (a.get("overall") or {}).get("answer")
        if ans != "cannot tell":
            raise PvError("the voice reader answered %s for the whole draft. Only a cannot tell can be waived; a no "
                          "is fixed in the draft or the corpus" % ans)
        if waiver_for(waivers, "voice", None, a):
            raise PvError("the voice reader's overall answer for this draft is already waived")
        entry = {"finding": finding_id, "instrument": "voice", "id": "overall", "code": None, "line": None,
                 "excerpt": None, "severity": None, "message": (a.get("overall") or {}).get("corpus_gap"),
                 "overall_answer": ans, "finding_sha": finding_sha("voice", None, a)}
    elif inst == "external" and local == "disagree":
        dis = disagreement(*a)
        if dis is None:
            raise PvError("the voice reader and the external reader do not differ on this draft (%s); there is "
                          "nothing to waive" % agreement(*a)[1])
        if waiver_for(waivers, "external", "disagree", a):
            raise PvError("the disagreement of the two voice readers on this draft is already waived")
        entry = {"finding": finding_id, "instrument": "external", "id": "disagree", "code": None, "line": None,
                 "excerpt": None, "severity": None, "message": dis,
                 "finding_sha": finding_sha("external", "disagree", a)}
    elif inst == "external" and local == "status":
        if a.get("status") == "ok":
            raise PvError("the external reader's status is ok for this draft; there is nothing to waive")
        if waiver_for(waivers, "external", None, a):
            raise PvError("the external status of this draft is already waived")
        entry = {"finding": finding_id, "instrument": "external", "id": "status", "code": None,
                 "line": None, "excerpt": None, "severity": None, "message": a.get("detail"),
                 "external_status": a.get("status"), "finding_sha": finding_sha("external", None, a)}
    else:
        if inst == "check" and f["severity"] == "block":
            raise PvError("%s is a block finding of pv check. Fix it in the draft; the gate reruns pv check "
                          "and a waiver would not change that" % finding_id)
        if f.get("code") == "COLD-NOACT":
            raise PvError("%s says the cold reader would not act. That stops the piece; change the draft and "
                          "read it cold again" % finding_id)
        if waiver_for(waivers, inst, f):
            raise PvError("%s is already waived" % finding_id)
        entry = {"finding": finding_id, "instrument": inst, "id": local, "code": f.get("code"),
                 "line": f.get("line"), "excerpt": f.get("excerpt"), "severity": f.get("severity"),
                 "message": f.get("message"), "finding_sha": finding_sha(inst, f)}
    entry.update({"by": "author", "at": now(), "quote": quote, "draft_sha256": d.sha})
    rec = _write_recorded(p, p.audit_dir(d.sha) / "waivers.json",
                          json.dumps(waivers + [entry], indent=2, ensure_ascii=False) + "\n")
    p.log(dict({"event": "waive", "finding": finding_id, "draft_sha256": d.sha, "quote": quote}, **rec))
    return p, entry


# Gate --------------------------------------------------------------------

class Cond:
    def __init__(self, name, ok, detail=""):
        self.name, self.ok, self.detail = name, bool(ok), detail

    def line(self):
        """One line, whatever a detail holds. Fields are capped where they enter the detail."""
        detail = printable(self.detail)
        return "%s  %s%s" % ("PASS" if self.ok else "FAIL", self.name, " (%s)" % detail if detail else "")


def _excused(rows, inst, code, pred):
    return any(r["instrument"] == inst and r["code"] == code and r["status"] == "waived" and pred(r) for r in rows)


BRIEF_BOUND = ("facts", "requirements", "coldread")
FINGERPRINT_PARTS = (("rules", "the rules"), ("dials", "the dials"),
                     ("profile", "the summary, registers or smoothing note"))


OLDER_PV = "stored by an older pv, run the audit again"


def fingerprint_change(stored, current, version=FINGERPRINT_VERSION):
    """Why an artifact's voice fingerprint does not match the current voice, or None when it does.

    version is the fingerprint_version the artifact was stored with. Under another version than the running
    one the fingerprint covers other parts, so a difference says nothing about the rules or the dials."""
    if version != FINGERPRINT_VERSION:
        return OLDER_PV
    if current is None:
        return "no plainvoice 2 voice resolves, so nothing confirms the voice it was read against"
    if not isinstance(stored, dict) or not all(stored.get(k) for k in ("voice", "rules", "dials", "profile")):
        return "it records no voice fingerprint, so the voice it was read against is unknown"
    if stored["voice"] != current["voice"]:
        return "it was read against another voice than the one that resolves now"
    changed = [label for k, label in FINGERPRINT_PARTS if stored[k] != current[k]]
    if changed:
        return "%s of the voice changed since it was read, so a new audit is due" % " and ".join(changed)
    return None


def _brief_target(brief, piece):
    """The sha of the brief version the author approved through pv, else of the current brief.

    A brief edited after approval keeps the approved sha as the target, so the
    brief line alone reports the change. Once the author approves the new
    version, every artifact read against the old one fails.
    """
    if brief is None:
        return None
    ap = brief.get("approval")
    if isinstance(ap, dict) and HEX64.fullmatch(str(ap.get("brief_sha", ""))) and approval_logged(piece, ap):
        return ap["brief_sha"]
    return brief_sha(brief)


def _trust(inst, art, ctx, piece, tampered, entries, fp, target):
    """(ok, detail, computed) for one stored reader artifact, checked the way ingest checks a new one.

    pv audit status and the gate both call this, so neither calls an artifact present that the other rejects.
    """
    sha12 = ctx.draft.sha[:12]
    if inst in tampered:
        return False, "the stored file changed after pv ingested it; ingest the artifact again", {}
    if art is None:
        return False, "missing for draft sha %s" % sha12, {}
    pv = art.get("pv") if isinstance(art.get("pv"), dict) else {}
    if inst == "external":
        entry = entries.get((piece.audit_dir(ctx.draft.sha) / "external.json").relative_to(piece.dir).as_posix())
        if not entry or entry.get("source") != EXTERNAL_SOURCE:
            return False, "the log does not show it came from %s; run %s" % (EXTERNAL_SOURCE, EXTERNAL_SOURCE), {}
    why = fingerprint_change(pv.get("voice_fingerprint"), fp, pv.get("fingerprint_version"))
    if why:
        return False, why, {}
    if inst == "external" and pv.get("external_fingerprint") != external_fingerprint(ctx.store):
        return False, "external.command changed since this read, so it does not say what the current reader " \
                      "would; run %s again" % EXTERNAL_SOURCE, {}
    if inst == "voice" or (inst == "external" and ctx.include_corpus):
        seen = pv.get("corpus_fingerprint")
        if not isinstance(seen, list) or not all(isinstance(x, str) for x in seen):
            return False, "it records no corpus fingerprint, so the corpus it compared against is unknown", {}
        gone = sorted(set(seen) - set(corpus_fingerprint(ctx.store) or []))
        if gone:
            return False, "%s it compared against %s been removed or replaced since; run the reader again" % (
                _plural(len(gone), "corpus file"), "has" if len(gone) == 1 else "have"), {}
    if inst in BRIEF_BOUND:
        got = pv.get("brief_sha")
        if got != target:
            return False, "read against brief sha %s, but the approved brief is %s; run the reader again" % (
                str(got)[:12], str(target)[:12]), {}
        bound = "brief sha %s" % str(target)[:12]
    else:
        # A voice pack shows the brief's stance quotes and nothing else of it, so a changed stance makes the read
        # stale and any other change of the brief leaves it valid.
        got, now_sha = pv.get("stance_sha"), stance_sha(ctx.brief)
        if got != now_sha:
            return False, "read against stance sha %s, but the brief's stance is now %s; the pack showed the " \
                          "author's own words of the old stance, so run the reader again" % (
                              str(got)[:12], now_sha[:12]), {}
        bound = "bound to the brief's stance only (stance sha %s)" % now_sha[:12]
    body = {k: v for k, v in art.items() if k != "pv"}
    problems, computed = validate_artifact(inst, body, ctx)
    if problems:
        return False, "the stored file no longer passes ingest with %s, the first is %s; run the reader again" % (
            _plural(len(problems), "problem"), problems[0]), {}
    return True, "present for %s, voice unchanged, %s" % (sha12, bound), computed


def _word_range(brief):
    ln = (brief or {}).get("length")
    if isinstance(ln, dict) and all(isinstance(ln.get(k), int) and not isinstance(ln.get(k), bool)
                                    for k in ("min", "max")):
        return ln["min"], ln["max"]
    return None


def _percent(share):
    return "%g%%" % round(share * 100, 1)


def _on_lines(units):
    """Name units by number and line for a gate detail, or nothing when there are none."""
    if not units:
        return ""
    shown = ", ".join("unit %d line %d" % (u.n, u.line) for u in units[:6])
    return " (%s%s)" % (shown, "; %d more" % (len(units) - 6) if len(units) > 6 else "")


def capped(value, cap):
    return min(value, cap) if isinstance(value, (int, float)) and not isinstance(value, bool) else cap


class GateResult:
    """The conditions, the information lines and every waiver the gate applied."""

    def __init__(self):
        self.conds, self.info, self.waivers, self.draft = [], [], [], None

    @property
    def failed(self):
        return sum(1 for c in self.conds if not c.ok)

    def final_line(self):
        if self.failed:
            return "Gate failed: %s." % _plural(self.failed, "condition")
        if self.waivers:
            return "Gate passed with %s. This is not a verdict on the voice. The author's read decides." % (
                _plural(len(self.waivers), "author waiver"))
        return CLOSING_PASS

    def waiver_lines(self):
        out = ["Author waivers (%d)%s" % (len(self.waivers), ":" if self.waivers else ", none")]
        for w in self.waivers:
            out.append('  %s %s, waived with the words "%s"' % (
                printable(w["id"]), waived_what(w), gate_text(w.get("quote"))))
        return out

    def lines(self):
        return ([c.line() for c in self.conds] + ["INFO  %s" % printable(x) for x in self.info]
                + self.waiver_lines() + [self.final_line()])

    def to_json(self):
        return {"schema": SCHEMA_GATE, "result": "fail" if self.failed else "pass", "failed": self.failed,
                "draft_sha256": self.draft.sha if self.draft else None,
                "conditions": [{"name": c.name, "ok": c.ok, "detail": c.detail} for c in self.conds],
                "info": list(self.info), "waivers": list(self.waivers), "final": self.final_line()}


def waived_what(w):
    """What one waiver row of the gate covers, in words. A row about the whole draft has no line or excerpt, so
    it says what was waived instead of printing empty ones."""
    if w["id"] == "external:disagree":
        return gate_text(w.get("message"))
    if w["id"] == "voice:overall":
        return 'the voice reader cannot tell for the whole draft, corpus gap "%s"' % gate_text(w.get("message"))
    if w["id"] == "external:status":
        return 'the external reader status %s, "%s"' % (
            printable(str(w.get("code") or "")[len("EXTERNAL-"):].lower(), 20), gate_text(w.get("message")))
    return '%s %s line %s "%s"' % (printable(w.get("severity") or "-", 20), printable(w.get("code") or "-"),
                                   printable(w.get("line") or "-", 12), gate_text(w.get("excerpt") or ""))


def gate(piece, store=None):
    """Every gate condition, computed from disk, as (list of Cond, draft). evaluate() gives the whole result."""
    res = evaluate(piece, store)
    return res.conds, res.draft


def _waiver_row(r):
    w = r["waiver"]
    return {"id": r["id"], "instrument": r["instrument"], "severity": r["severity"], "code": r["code"],
            "line": r["line"], "excerpt": r["excerpt"], "message": r.get("message"), "quote": w.get("quote"),
            "at": w.get("at")}


def evaluate(piece, store=None):
    """Every gate condition, computed from disk, with the information lines and the waivers applied."""
    store = resolve_store(store)
    dials = voice_dials(store)
    res = GateResult()
    conds = res.conds
    add = lambda name, ok, detail="": conds.append(Cond(name, ok, detail))

    # The gate fails closed. Without a calibrated voice no reader artifact can be confirmed.
    if store is None:
        add("a voice resolves", False, "no plainvoice 2 voice at %s; run pv init and calibrate" % resolve_path())
    elif store.validate()[0]:
        errors = store.validate()[0]
        add("a voice resolves", False, "the voice at %s is invalid (%s%s); run pv voice validate" % (
            store.path, errors[0], " and %d more" % (len(errors) - 1) if len(errors) > 1 else ""))
    elif corpus_edited(store):
        edited = corpus_edited(store)
        add("a voice resolves", False, "corpus/%s %s edited in place since %s added, so the corpus the readers "
                                       "compared against is not the author's confirmed text; add the new text "
                                       "again with pv corpus add" % (
                                           ", corpus/".join(edited), "was" if len(edited) == 1 else "were",
                                           "it was" if len(edited) == 1 else "they were"))
    elif not store.eligible_corpus():
        add("a voice resolves", False, "the voice at %s holds no confirmed corpus of the author's own text, so "
                                       "no reader has anything to compare against" % store.path)
    else:
        add("a voice resolves", True, "%s, %s" % (store.path, _plural(len(store.eligible_corpus()), "corpus file")))
    fp = voice_fingerprint(store)

    name = "brief approved and unchanged"
    brief = None
    try:
        brief = piece.brief()
    except BriefInvalid as e:
        add(name, False, "the brief has %s, so pv reads nothing from it; run pv brief validate"
            % _plural(len(e.errors), "error"))
    except PvError as e:
        add(name, False, str(e))
    else:
        if brief is None:
            add(name, False, "no brief.json yet")
        else:
            errors, _ = validate_brief(brief, piece.root, store)
            state, ap = approval_state(brief, piece)
            if errors:
                add(name, False, "the brief has %s; run pv brief validate" % _plural(len(errors), "error"))
            elif state == "approved":
                add(name, True, "approved %s, brief sha %s" % (ap.get("at"), brief_sha(brief)[:12]))
            elif state == "stale":
                add(name, False, "the brief changed after the approval of %s"
                    % (ap.get("at") if isinstance(ap, dict) else "an earlier version"))
            elif state == "unrecorded":
                add(name, False, "the approval in brief.json was not recorded by pv brief approve")
            else:
                add(name, False, "not approved; run pv brief approve with the author's words")
    target = _brief_target(brief, piece) if isinstance(brief, dict) else None

    draft = Draft(piece.draft_path)
    add("draft exists", draft.exists, piece.draft_rel if draft.exists else "%s is missing" % piece.draft_rel)
    if not draft.exists:
        for name in ("the draft holds prose", "no text inside HTML blocks", "the draft holds only what pv reads",
                     "code assets hold code", "draft length within the brief", "quoted words within dials",
                     "pv check has zero block findings") + tuple(
                "%s artifact for the current draft" % i for i in READERS) + (
                "zero open block findings across the readers", "every check candidate dispositioned",
                "fact map covers every unit", "connective share within dials", "connective run within dials",
                "zero unsupported, filler or fabricated units", "no unit uses an unverified fact",
                "every must fact carried by the draft", "every requirement met", "every asset file exists",
                "every asset referenced in the draft",
                "the voice reader says the draft sounds like the author", "cold reader would act"):
            add(name, False, "no draft")
        if dials["external"].get("enabled"):
            add("external reader ok", False, "no draft")
            add("the two voice readers agree", False, "no draft")
        return res
    res.draft = draft

    # A code-lead-in is the sentence that introduces a code block, so it counts as prose like any sentence.
    n_sent = sum(1 for u in draft.doc.units if u.kind in ("sentence", "code-lead-in"))
    add("the draft holds prose", n_sent > 0, _plural(n_sent, "sentence") if n_sent else
        "pv segment finds no sentence, so no reader has prose to judge")
    hidden = draft.html_text()
    n_hidden = sum(n for _, n in hidden)
    add("no text inside HTML blocks", not hidden, "none" if not hidden else
        "%s %s %s inside HTML, which no reader of pv sees; write it as markdown" % (
            "line %d" % hidden[0][0] if len(hidden) == 1 else "lines %s" % _ids([str(x) for x, _ in hidden], 8),
            "holds" if len(hidden) == 1 else "hold", _plural(n_hidden, "word")))
    scan, problems = draft_problems(draft, brief)
    add("the draft holds only what pv reads", not problems, problems_detail(scan, problems))
    differ = [(a, fence_mismatch(a, brief)) for a in scan.code_assets]
    differ = [(a, why) for a, why in differ if why]
    add("code assets hold code", not differ,
        "; ".join("%s at line %d is not its content in the brief, %s" % (a["id"], a["line"], why)
                  for a, why in differ) if differ else
        ("%s, each the content of its asset in the brief" % _plural(len(scan.code_assets), "code asset")
         if scan.code_assets else "no code asset"))
    words = piece_words(draft, brief)
    rng = _word_range(brief)
    if rng is None:
        add("draft length within the brief", False, "%s with no length in the brief to hold it to"
            % _plural(words, "word"))
    else:
        add("draft length within the brief", rng[0] <= words <= rng[1],
            "%s as pv counts them, the brief asks %d to %d" % (_plural(words, "word"), rng[0], rng[1]))
    verified = quotations(draft, brief)[0]
    quoted = sum(q["words"] for q in verified)
    total = words + quoted
    qshare = quoted / total if total else 0.0
    qdial = dials.get("piece", {}).get("max_quoted_share", 0.25)
    qmax = capped(qdial, QUOTED_SHARE_CAP)
    add("quoted words within dials", qshare <= qmax + 1e-9,
        "%d of %s %s in verified quotations, at most %s may%s" % (
            quoted, _plural(total, "word"), "is" if quoted == 1 else "are", _percent(qmax),
            " (the dial says %s but pv caps it at %s)" % (qdial, QUOTED_SHARE_CAP) if qmax != qdial else ""))

    ctx = Ctx(piece, draft, store, brief=brief)
    counts = ctx.check.counts()
    add("pv check has zero block findings", counts["block"] == 0, check_counts_detail(ctx.check, counts, dials))
    rows, arts, waivers, _ = collect_findings(piece, draft, ctx=ctx)
    tampered = tampered_artifacts(piece, draft.sha)
    entries = recorded_entries(piece)
    computed = {}
    for inst in READERS:
        ok, detail, comp = _trust(inst, arts.get(inst), ctx, piece, tampered, entries, fp, target)
        add("%s artifact for the current draft" % inst, ok, detail)
        if ok:
            computed[inst] = comp
    ext_trust = None
    if dials["external"].get("enabled"):
        ext_trust = _trust("external", arts.get("external"), ctx, piece, tampered, entries, fp, target)
        if ext_trust[0]:
            computed["external"] = ext_trust[2]

    raw_arts, arts = arts, {k: v for k, v in arts.items() if k in computed}
    reader_rows = [r for r in rows if r["instrument"] in FINDING_SOURCES and r["instrument"] in arts]
    open_block = [r["id"] for r in reader_rows if r["severity"] == "block" and r["status"] == "open"]
    waived_block = [r["id"] for r in reader_rows if r["severity"] == "block" and r["status"] == "waived"]
    waived_note = ", %d waived by the author (%s)" % (len(waived_block), _ids(waived_block, 8)) \
        if waived_block else ""
    missing_readers = [i for i in READERS if i not in arts]
    if missing_readers:
        add("zero open block findings across the readers", False,
            "%s not confirmed" % ", ".join(missing_readers))
    else:
        add("zero open block findings across the readers", not open_block,
            ("%d open: %s" % (len(open_block), _ids(open_block, 8)) if open_block else "0 open") + waived_note)
    if not waivers_trusted(piece, draft.sha):
        conds[-1].detail += "; waivers.json changed outside pv, so none of its waivers count"

    if "voice" not in computed:
        raw = raw_arts.get("voice")
        disp = (raw or {}).get("dispositions")
        have = {_h(d.get("candidate")) for d in (disp if isinstance(disp, list) else []) if isinstance(d, dict)}
        open_c = [c["id"] for c in ctx.candidates() if c["id"] not in have]
        add("every check candidate dispositioned", False, "no confirmed voice artifact" + (
            "; %d of %s have no disposition in the stored one: %s" % (
                len(open_c), _plural(len(ctx.candidates()), "candidate"), _ids(open_c, 8))
            if raw is not None and open_c else ""))
    else:
        done = {(d["check"].get("code"), d["check"].get("start"), d["check"].get("end"))
                for d in computed["voice"].get("dispositions") or [] if isinstance(d.get("check"), dict)}
        open_c = [c["id"] for c in ctx.candidates() if (c["code"], c["start"], c["end"]) not in done]
        add("every check candidate dispositioned", not open_c,
            "%d of %s have no disposition: %s" % (len(open_c), _plural(len(ctx.candidates()), "candidate"),
                                                _ids(open_c, 8))
            if open_c else _plural(len(ctx.candidates()), "candidate"))

    facts = arts.get("facts")
    fd = dials.get("facts", {})
    if facts is None:
        for name in ("fact map covers every unit", "connective share within dials", "connective run within dials",
                     "zero unsupported, filler or fabricated units", "no unit uses an unverified fact",
                     "every must fact carried by the draft"):
            add(name, False, "no confirmed facts artifact")
    else:
        units = draft.map_units()
        by_unit = {e.get("unit"): e for e in facts.get("map") or [] if isinstance(e, dict)}
        uncovered = [str(u.n) for u in units if u.n not in by_unit or by_unit[u.n].get("text_sha") != text_sha(u.text)]
        # Cells that label a table state no fact. They are left out of the connective counts and the total.
        structure = [u for u in units if (by_unit.get(u.n) or {}).get("class") in ("structure", "title")]
        counted = [u for u in units if u not in structure]
        # Both lines name the same denominator. When labels are left out, the map line says how many are prose.
        what = "prose unit" if structure else "unit"
        add("fact map covers every unit", not uncovered,
            "unit %s not mapped" % _ids(uncovered, 8) if uncovered else
            ("%s in the map, %d of them prose" % (_plural(len(units), "unit"), len(counted)) if structure
             else _plural(len(units), "unit")))
        conn = [u for u in counted if (by_unit.get(u.n) or {}).get("class") == "connective"]
        share = len(conn) / len(counted) if counted else 0.0
        dial = fd.get("connective_max_share", 0.10)
        mx = capped(dial, CONNECTIVE_SHARE_CAP)
        add("connective share within dials", share <= mx + 1e-9,
            "%d of %s %s no fact, at most %s may%s%s" % (
                len(conn), _plural(len(counted), what), "carries" if len(conn) == 1 else "carry", _percent(mx),
                _on_lines(conn),
                " (the dial says %s but pv caps it at %s)" % (dial, CONNECTIVE_SHARE_CAP) if mx != dial else ""))
        run, best = [], []
        for u in counted:
            run = run + [u] if (by_unit.get(u.n) or {}).get("class") == "connective" else []
            if len(run) > len(best):
                best = run
        dial = fd.get("connective_max_run", 1)
        mr = capped(dial, CONNECTIVE_RUN_CAP)
        add("connective run within dials", len(best) <= mr, "%s in a row %s no fact, at most %s may%s%s" % (
            _plural(len(best), what), "carries" if len(best) == 1 else "carry", mr, _on_lines(best),
            " (the dial says %s but pv caps it at %s)" % (dial, CONNECTIVE_RUN_CAP) if mr != dial else ""))
        labels = draft.label_cells()
        # A heading classed structure is a label too; only a table cell outside the labels draws this line.
        body = [u for u in structure if u.kind == "table-cell" and u.n not in labels
                and (by_unit.get(u.n) or {}).get("class") == "structure"]
        if body:
            res.info.append("%d body %s classed as structure%s; a cell outside the header row and the first "
                            "column usually states a fact" % (len(body), "cell" if len(body) == 1 else "cells",
                                                               _on_lines(body)))
        bad, excused = [], 0
        for u in units:
            e = by_unit.get(u.n) or {}
            cls = e.get("class")
            if cls in BAD_CLASS_CODE:
                if _excused(rows, "facts", BAD_CLASS_CODE[cls], lambda r: u.line <= r["line"] <= u.end_line):
                    excused += 1
                else:
                    bad.append("unit %d %s" % (u.n, cls))
        add("zero unsupported, filler or fabricated units", not bad,
            (_ids(bad, 6) if bad else "none") + (", %d excused by waiver" % excused if excused else ""))
        fsheet = support_sheet(brief)
        stance_ids = {o.get("id") for o in (brief or {}).get("stance") or [] if isinstance(o, dict)}
        uses, carried = [], set()
        for u in units:
            e = by_unit.get(u.n) or {}
            for fid in e.get("facts") or []:
                f = fsheet.get(fid)
                if f is None:
                    uses.append("unit %d names %s, which the brief no longer holds" % (u.n, fid))
                elif fid not in stance_ids and f.get("verified") is not True:
                    uses.append("unit %d uses unverified %s" % (u.n, fid))
                if e.get("class") == "supported":
                    carried.add(fid)
        add("no unit uses an unverified fact", not uses, _ids(uses, 4) if uses else "none")
        sheet = [f for f in (brief or {}).get("facts") or [] if isinstance(f, dict) and isinstance(f.get("id"), str)]
        must_out = [f["id"] for f in sheet if f.get("weight", "must") == "must" and f["id"] not in carried]
        may_out = [f["id"] for f in sheet if f.get("weight") == "may" and f["id"] not in carried]
        n_must = sum(1 for f in sheet if f.get("weight", "must") == "must")
        reported = [r for r in rows if r["instrument"] == "facts" and r["code"] == "FACT-MISSING"
                    and r["status"] == "open"]
        gone = sorted({e for r in reported for e in r["evidence"]})
        parts = []
        if must_out:
            parts.append("%s not carried by any supported unit" % _ids(must_out, 8))
        if gone:
            parts.append("the facts reader reports %s missing (%s)" % (
                _ids(gone, 8), ", ".join(r["id"] for r in reported[:4])))
        add("every must fact carried by the draft", not must_out and not gone,
            ("; ".join(parts) if parts else "%s carried" % _plural(n_must, "must fact")) +
            (", may fact %s left out" % _ids(may_out, 8) if may_out else ""))

    req = arts.get("requirements")
    if req is None or brief is None:
        add("every requirement met", False, "no confirmed requirements artifact" if req is None else "no brief")
    else:
        got = {r.get("id"): r for r in req.get("requirements") or [] if isinstance(r, dict)}
        unmet, excused = [], 0
        for r in brief.get("requirements") or []:
            rid = r.get("id") if isinstance(r, dict) else None
            e = got.get(rid)
            if e is None:
                unmet.append("%s not checked" % rid)
            elif e.get("met") is not True:
                if _excused(rows, "requirements", "REQ-UNMET", lambda x: rid in x["evidence"]):
                    excused += 1
                else:
                    unmet.append("%s unmet" % rid)
        title = draft.title_unit()
        tj = req.get("title") if isinstance(req.get("title"), dict) else None
        if title is not None and (tj is None or tj.get("held_to_brief") is not True):
            if _excused(rows, "requirements", "REQ-TITLE", lambda x: x["line"] == title.line):
                excused += 1
            else:
                unmet.append("the title on line %d not held to the brief" % title.line)
        add("every requirement met", not unmet,
            (_ids(unmet, 6) if unmet else _plural(len(got), "requirement") +
             (" and the title" if title is not None else "")) +
            (", %d excused by waiver" % excused if excused else ""))
    assets = [a for a in (brief or {}).get("assets") or [] if isinstance(a, dict) and isinstance(a.get("id"), str)]
    status = [(a["id"],) + asset_status(piece, draft, a) for a in assets]
    bad = ["%s %s" % (aid, how) for aid, ok, how in status if not ok]
    add("every asset file exists", not bad,
        "; ".join(bad) if bad else ", ".join("%s %s" % (aid, how) for aid, _, how in status) or "no assets")
    no_ref = [a["id"] for a in assets if asset_reference(draft, a) is None]
    add("every asset referenced in the draft", not no_ref,
        "no reference to %s (an HTML comment holding the id on the line above the block, or the image path)"
        % ", ".join(no_ref) if no_ref else _plural(len(assets), "asset"))

    voice_art = arts.get("voice")
    ov_w = None
    name = "the voice reader says the draft sounds like the author"
    if voice_art is None:
        add(name, False, "no confirmed voice artifact")
    else:
        ov = voice_art.get("overall") if isinstance(voice_art.get("overall"), dict) else {}
        ans, conf = ov.get("answer"), ov.get("confidence")
        reasons = overall_reasons(ov, gate_text)
        tally = paragraph_tally(voice_art)
        if ans == "yes":
            add(name, True, "yes, confidence %s, %s, because %s" % (conf, tally, reasons))
        elif ans == "cannot tell":
            ov_w = waiver_for(waivers, "voice", None, voice_art)
            gap = gate_text(ov.get("corpus_gap"))
            if ov_w is not None:
                add(name, True, 'cannot tell, confidence %s, %s, waived by the author with the words "%s"; '
                                'corpus gap %s' % (conf, tally, gate_text(ov_w.get("quote")), gap))
            else:
                add(name, False, "cannot tell, confidence %s, %s; corpus gap %s" % (conf, tally, gap))
        else:
            add(name, False, "%s, confidence %s, %s, because %s" % (printable(ans, 20), conf, tally, reasons))

    cold = arts.get("coldread")
    if cold is None:
        add("cold reader would act", False, "no confirmed coldread artifact")
    else:
        ans_c = cold.get("answers") or {}
        act = ans_c.get("would_i_act")
        unrestated = ans_c.get("could_not_restate") or []
        restate = "could not restate %s" % _plural(len(unrestated), "sentence")
        add("cold reader would act", act == "yes", "yes; %s" % restate if act == "yes" else
            '%s, "%s"; %s' % (printable(act, 20), gate_text(ans_c.get("why")), restate))

    ext_w = dis_w = None
    if ext_trust is not None:
        ext = arts.get("external")
        if ext is None:
            missing = not (piece.audit_dir(draft.sha) / "external.json").is_file()
            add("external reader ok", False, "no external artifact; run %s" % EXTERNAL_SOURCE if missing
                else ext_trust[1])
        else:
            st = ext.get("status")
            ext_w = waiver_for(waivers, "external", None, ext)
            how = ran_line(ext)
            if st == "ok":
                eo = ext.get("overall") if isinstance(ext.get("overall"), dict) else {}
                add("external reader ok", True, "ok, answer %s, confidence %s, %s; %s; %s" % (
                    printable(eo.get("answer"), 20), printable(eo.get("confidence"), 20), paragraph_tally(ext), how,
                    ext_trust[1]))
            elif ext_w is not None:
                add("external reader ok", True, '%s, waived by the author with the words "%s"; %s' % (
                    st, printable(ext_w.get("quote"), QUOTE_LIMIT), how))
            else:
                add("external reader ok", False, '%s, "%s"; %s' % (st, printable(ext.get("detail"), DETAIL_LIMIT),
                                                                    how))
        # Two readers of the same voice that answer the whole draft differently are something the author settles.
        state, text = agreement(arts.get("voice"), ext)
        if state == "same":
            add("the two voice readers agree", True, text)
        elif state == "not compared":
            res.info.append("the two voice readers agree: %s" % text)
        else:
            dis_w = waiver_for(waivers, "external", "disagree", (arts.get("voice"), ext))
            if dis_w is not None:
                add("the two voice readers agree", True, 'waived by the author: %s, with the words "%s"' % (
                    answers_only(arts.get("voice"), ext), printable(dis_w.get("quote"), QUOTE_LIMIT)))
            else:
                add("the two voice readers agree", False, "%s; settle it in the draft or run pv waive "
                    "external:disagree" % text)
    else:
        old = raw_arts.get("external")
        add("external reader ok", True, "not required, external.enabled is false" if old is None else
            "not required now, but an external read exists for this draft with status %s" % old.get("status"))

    # Information the author reads before the waivers. None of it fails the gate.
    res.info.extend(brief_callouts(brief))
    out = draft.left_out(brief, scan)
    if out["facts"] or out["voice"]:
        res.info.append("; ".join(
            "%s %s" % (label, ", ".join(out[k])) for k, label in (
                ("facts", "not in the fact map:"), ("voice", "not in the voice paragraphs:")) if out[k])
            + "; the facts and voice packs say why")
    if verified:
        res.info.append("%s %s in verified quotations (%s), left out of the voice question, the length count "
                        "and pv check" % (_plural(quoted, "word"), "is" if quoted == 1 else "are", ", ".join(
                            "%s at line %d" % (q["id"], q["line"]) for q in verified)))
    if scan.code_assets:
        cw = [(a, sum(count_words(ln) for ln in a["body"])) for a in scan.code_assets]
        n_cw = sum(w for _, w in cw)
        res.info.append("%s %s inside code assets (%s), left out of the length count" % (
            _plural(n_cw, "word"), "is" if n_cw == 1 else "are",
            ", ".join("%s at line %d holds %d" % (a["id"], a["line"], w) for a, w in cw)))
    unchecked = unchecked_facts(brief, piece.root)
    rests = [unchecked_line(unchecked)] if unchecked else []
    ua = unchecked_assets(brief, piece.root)
    if ua:
        rests.append("%s on the author's word (%s)" % (
            "1 code asset rests" if len(ua) == 1 else "%d code assets rest" % len(ua), ", ".join(ua)))
    if rests:
        res.info.append("; ".join(rests))
    for inst in ("check",) + FINDING_SOURCES:
        n = sum(1 for r in rows if r["instrument"] == inst and r["severity"] == "warn" and r["status"] == "open"
                and (inst == "check" or inst in arts))
        if n:
            res.info.append("%s open %s from %s" % (n, "warn finding" if n == 1 else "warn findings", inst))
    if facts is not None:
        carrying = [u for u in draft.map_units()
                    if ((by_unit.get(u.n) or {}).get("facts") and (by_unit.get(u.n) or {}).get("class") == "supported")]
        for inst in ("voice", "external"):
            for f in (arts.get(inst) or {}).get("findings") or []:
                if f.get("delete") is True:
                    hit = [u for u in carrying if u.line <= f.get("line", 0) <= u.end_line]
                    for u in hit:
                        res.info.append('%s:%s deletes "%s" on line %d while unit %d carries %s, so deleting '
                                        "it drops the fact" % (
                                            inst, printable(f.get("id")), gate_text(f.get("excerpt")), f.get("line"),
                                            u.n, ", ".join(by_unit[u.n]["facts"])))
    prev = previous_draft(piece, draft.sha)
    if prev is not None:
        counts = mark_since([dict(r) for r in rows if r["status"] == "open"], draft, piece, prev)
        n = counts["new on unchanged text"]
        line = ("%s raised on text unchanged since draft %s, the one read before this; pv findings --since %s "
                "marks each" % (_plural(n, "open finding"), prev[0][:12], prev[0][:12]))
        changed = changed_outside_pv(piece, prev[0])
        res.info.append(semicolon(line, changed_note(prev[0], changed)) if changed else line)
    applied = [r for r in rows if r["status"] == "waived" and (r["instrument"] == "check" or r["instrument"] in arts)]
    res.waivers = [_waiver_row(r) for r in applied]
    if ov_w is not None:
        gap = (arts["voice"].get("overall") or {}).get("corpus_gap")
        res.waivers.append({"id": "voice:overall", "instrument": "voice", "severity": None,
                            "code": "VOICE-CANNOT-TELL", "line": None, "excerpt": gap, "message": gap,
                            "quote": ov_w.get("quote"), "at": ov_w.get("at")})
    if dis_w is not None:
        res.waivers.append({"id": "external:disagree", "instrument": "external", "severity": None,
                            "code": "EXTERNAL-DISAGREE", "line": None, "excerpt": None,
                            "message": disagreement(arts.get("voice"), arts.get("external")),
                            "quote": dis_w.get("quote"), "at": dis_w.get("at")})
    if ext_w is not None:
        ext = arts.get("external")
        res.waivers.append({"id": "external:status", "instrument": "external", "severity": None,
                            "code": "EXTERNAL-%s" % str(ext.get("status")).upper(), "line": None,
                            "excerpt": ext.get("detail"), "message": ext.get("detail"),
                            "quote": ext_w.get("quote"), "at": ext_w.get("at")})
    orphan = len(waivers) - len(res.waivers)
    if orphan > 0:
        res.info.append("%s recorded for this draft %s no current finding and %s not count" % (
            _plural(orphan, "waiver"), "matches" if orphan == 1 else "match", "does" if orphan == 1 else "do"))
    return res


def _overall(a):
    ov = a.get("overall") if isinstance(a, dict) else None
    return ov if isinstance(ov, dict) else {}


def agreement(voice_art, ext_art):
    """How the two voice readers' answers for the whole draft compare, as (state, text).

    state is same, differ or not compared. They are compared only when the voice reader says yes and the
    external reader has an answer; a voice reader's no or cannot tell already fails the gate on its own line.
    Anything but the same answer is a difference. An external no is one. An external cannot tell is one too,
    since it leaves the yes unconfirmed. The author settles a difference in the draft or waives it."""
    v, e = _overall(voice_art), _overall(ext_art)
    if not isinstance(voice_art, dict) or v.get("answer") not in VOICE_ANSWERS:
        return "not compared", "not compared, there is no confirmed voice answer"
    if v.get("answer") != "yes":
        return "not compared", "not compared, the voice reader did not say yes"
    if not isinstance(ext_art, dict) or ext_art.get("status") != "ok" or e.get("answer") not in VOICE_ANSWERS:
        return "not compared", "not compared, the external reader has no answer (its status is %s)" % (
            printable(ext_art.get("status"), 20) if isinstance(ext_art, dict) else "missing")
    if e.get("answer") == "yes":
        return "same", "voice yes, external yes"
    return "differ", "voice yes with confidence %s, external %s with confidence %s" % (
        printable(v.get("confidence"), 20), e.get("answer"), printable(e.get("confidence"), 20))


def disagreement(voice_art, ext_art):
    """What the two readers differ on as a sentence for the waiver, when agreement finds a difference, else None."""
    state, text = agreement(voice_art, ext_art)
    if state != "differ":
        return None
    lead = "the external reader cannot tell" if _overall(ext_art).get("answer") == "cannot tell" \
        else "the two voice readers disagree"
    return "%s (%s)" % (lead, text)


def answers_only(voice_art, ext_art):
    """voice yes, external no: the two answers with no confidence, for the waived gate line."""
    return "voice %s, external %s" % (_overall(voice_art).get("answer"), _overall(ext_art).get("answer"))


def ran_line(ext):
    """What the external reader ran, for the gate line: the argv pv built and the model."""
    pv = ext.get("pv") if isinstance(ext.get("pv"), dict) else {}
    argv = pv.get("argv")
    if argv:
        pf = pv.get("prompt_file")
        shown = " ".join(shlex.quote(printable(a, 200)) if a != pf else "<prompt file>" for a in argv)
    else:
        cmd = pv.get("command") or []
        shown = "nothing, %s" % ("command %s" % " ".join(printable(a, 200) for a in cmd) if cmd else "no command")
    model, asked = pv.get("model"), pv.get("model_requested")
    told = printable(model, MODEL_LIMIT) if model else "not stated"
    if asked and asked != model:
        told += " (the command asked for %s)" % printable(asked, MODEL_LIMIT)
    binary = pv.get("binary")
    return "ran: %s, binary %s, model %s" % (printable(shown, 400), printable(binary, 200) if binary else "none",
                                            told)


def gate_summary(piece, store=None):
    """(state, author waivers applied) for pv piece list. The state is pass, fail or no audit."""
    draft = Draft(piece.draft_path)
    if not draft.exists or not any(i in load_artifacts(piece, draft.sha) for i in READERS):
        return "no audit", 0
    res = evaluate(piece, store)
    return "fail" if res.failed else "pass", len(res.waivers)


def gate_state(piece, store=None):
    """pass, fail or no audit. The session context hook prints it for every piece."""
    return gate_summary(piece, store)[0]


# Capture for teach -------------------------------------------------------

def audit_capture(draft_path, span):
    """(audit_seen, audit_caught) for text the author flagged at span of the current draft.

    Seen means a stored reader audit of some version of this draft held the
    text. Caught means a finding of such an audit overlapped it.
    """
    piece = find_piece(draft_path)
    if piece is None or span is None:
        return False, False
    try:
        text = read_utf8(draft_path)[span[0]:span[1]]
    except (OSError, UnicodeDecodeError):
        return False, False
    if not text.strip() or not piece.audits_dir.is_dir():
        return False, False
    seen = caught = False
    for adir in sorted(piece.audits_dir.iterdir()):
        snap = adir / "draft.md"
        if not snap.is_file():
            continue
        snap_draft = Draft(snap)
        where = find_span(snap_draft.text, text)
        if where is None:
            continue
        arts = load_artifacts(piece, snap_draft.sha)
        readers = [arts[i] for i in FINDING_SOURCES if i in arts and arts[i].get("status", "ok") == "ok"]
        if not readers:
            continue
        seen = True
        for a in readers:
            for f in a.get("findings") or []:
                s = snap_draft.locate(f.get("excerpt", ""), f.get("line", 0))
                if s is not None and _span_overlaps(s, s + len(f["excerpt"]), where[0], where[1]):
                    caught = True
    return seen, caught


# Shapes for packs ----------------------------------------------------------

def finding_example(inst):
    p = ID_PREFIX[inst]
    code = {"voice": "VOICE-READ", "external": "VOICE-READ", "facts": "FACT-UNSUPPORTED",
            "requirements": "REQ-UNMET", "coldread": "COLD-STOPPED"}[inst]
    return {"id": p + "001", "code": code, "severity": "warn" if inst == "coldread" else "block",
            "line": "<line number where the excerpt starts>",
            "excerpt": "<text copied character for character from that line>",
            "message": "<what is wrong, in one or two sentences>",
            "evidence": ["<id>"] if inst in EVIDENCE_REQUIRED else [],
            "fix": "<full replacement text for the excerpt>" if inst in ("voice", "external")
            else None, "status": "open"}


def delete_example(inst):
    f = finding_example(inst)
    f.update({"id": ID_PREFIX[inst] + "002", "message": "<why the sentence should go rather than be rewritten>",
              "fix": "", "delete": True})
    return f


def register_example(inst):
    f = finding_example(inst)
    f.update({"id": ID_PREFIX[inst] + "003", "kind": "register", "severity": "warn",
              "message": "<how the register of the draft differs from the corpus>"})
    f.pop("fix")
    return f


def analogy_example(inst, with_corpus):
    f = finding_example(inst)
    f.update({"id": ID_PREFIX[inst] + "004", "severity": "warn", "analogy": True, "confidence": "low",
              "message": "<what the author does in a like case and why this sentence differs>",
              "evidence": ["corpus:<file>#<exact quoted words>" if with_corpus else "<rule, pair or flag id>"]})
    return f


def cold_examples():
    stop = finding_example("coldread")
    noact = dict(stop, id="cr002", code="COLD-NOACT", severity="block",
                 message="<why you would not do what the call to action asks>")
    obj = dict(stop, id="cr003", code="COLD-OBJECTION", message="<the objection, as you would say it>")
    follow = dict(stop, id="cr004", code="COLD-UNPARSEABLE", severity="block",
                  excerpt="<the whole sentence, from its first word to its last>",
                  message="<what you could not follow>",
                  restatement="<the sentence in your own words, or what you could not resolve in it>")
    return [stop, noact, obj, follow]


def facts_example_units(draft):
    """Units for the facts example. The first two entries avoid label cells, which would teach the wrong
    class. The structure entry is the first cell that labels a table, if the draft has one."""
    units = draft.map_units()
    labels = draft.label_cells()
    plain = [u.n for u in units if u.n not in labels]
    n1 = (plain or [u.n for u in units] or [1])[0]
    n2 = next((n for n in plain if n != n1), next((u.n for u in units if u.n != n1), n1 + 1))
    n3 = next((u.n for u in units if u.n in labels), None)
    return n1, n2, n3


def _example_line(draft):
    n1, n2, n3 = facts_example_units(draft)
    if n3 is None:
        return "The example below maps unit %d and unit %d of this draft." % (n1, n2)
    return ("The example below maps unit %d and unit %d of this draft, then unit %d as a cell that labels a "
            "table." % (n1, n2, n3))


def artifact_shape(inst, ctx):
    """The exact JSON a reader returns for this instrument, filled with this draft's values."""
    with_corpus = inst == "voice" or (inst == "external" and ctx.include_corpus)
    base = {"schema": SCHEMA_AUDIT, "instrument": inst, "draft_sha256": ctx.draft.sha,
            "reader": {"kind": "external" if inst == "external" else "agent", "model": "<model name>"},
            "findings": [finding_example(inst)] + ([delete_example(inst), register_example(inst),
                                                   analogy_example(inst, with_corpus)]
                                                  if inst in ("voice", "external") else [])}
    if inst == "coldread":
        base["findings"] = cold_examples()
    if inst in ("voice", "external"):
        base["dispositions"] = [{"candidate": "c001", "verdict": "defect|ok", "why": "<reason>",
                                 "evidence": ["<id, may be empty for an ok>"]}]
        paras = list(ctx.draft.voice_paragraphs(ctx.brief)) or [1]
        base["paragraphs"] = [{"para": paras[0], "read": True, "would_author_write_it": "yes|no|cannot tell",
                               "compared_with": ["corpus:<file>#<first words of the passage>"] if with_corpus else [],
                               "why": "<what the %s do that this paragraph does or does not do>"
                                      % ("compared passages" if with_corpus else "rules, pairs and flags")}]
        base["overall"] = {"answer": "yes|no|cannot tell", "confidence": "high|medium|low",
                           "reasons": ["<one to three reasons, in your words>"],
                           "corpus_gap": "<what the corpus lacks to tell, empty when it was enough>"}
    if inst == "external":
        base["status"] = "ok"
        base["detail"] = ""
    if inst == "facts":
        n1, n2, n3 = facts_example_units(ctx.draft)
        base["map"] = [{"unit": n1, "text_sha": "<text_sha of unit %d from the unit list>" % n1, "facts": ["F1"],
                        "class": "|".join(FACT_CLASSES)},
                       {"unit": n2, "text_sha": "<text_sha of unit %d>" % n2, "facts": [], "class": "connective",
                        "why": "<why this bridge cannot join a neighbor>"}]
        if n3 is not None:
            base["map"].append({"unit": n3, "text_sha": "<text_sha of unit %d>" % n3, "facts": [],
                                "class": "structure", "why": "<what the cell labels, such as column header>"})
    if inst == "requirements":
        base["requirements"] = [{"id": "Q1", "met": True, "where": [12], "why": "<one sentence>"}]
        base["assets"] = [{"id": "A1", "referenced_at": 30, "file_exists": True}]
        title = ctx.draft.title_unit()
        if title is not None:
            base["title"] = {"line": title.line, "held_to_brief": True,
                             "why": "<how the title compares with the working title, one sentence>"}
    if inst == "coldread":
        base["reader_profile"] = "<who you read as, one or two sentences>"
        base["answers"] = {"what_is_it_about": "<one sentence>", "what_i_learned": ["<item>"],
                           "what_worked": ["<what made you keep reading, may be empty>"],
                           "where_i_stopped_caring": [{"line": 18, "why": "<reason>"}],
                           "what_i_did_not_believe": [{"line": 22, "why": "<reason>"}],
                           "could_not_restate": [{"line": 18, "why": "<what stopped you>",
                                                  "restatement": "<what you could make of it>"}],
                           "would_i_act": "yes|no", "why": "<reason>", "objections": ["<item>"]}
    return json.dumps(base, indent=2, ensure_ascii=False)


def artifact_rules(inst, ctx):
    """What pv audit ingest enforces, as a list a reader can follow."""
    d = ctx.draft
    p = ID_PREFIX[inst]
    r = ["`schema` is `%s`, `instrument` is `%s` and `draft_sha256` is `%s`, the sha256 of the draft file."
         % (SCHEMA_AUDIT, inst, d.sha),
         "`reader.kind` is `%s` and `reader.model` names the model that read the draft."
         % ("external" if inst == "external" else "agent")]
    if inst in ("voice", "external"):
        r.append("Finding `code` is `VOICE-READ` for a sentence you found yourself, or the pv check code of "
                 "the candidate the finding comes from.")
    else:
        r.append("Finding `code` is one of %s." % ", ".join("`%s`" % c for c in READER_CODES[inst]))
    r += ["Finding `id` is `%s` followed by digits (`%s001`, `%s002` and on), unique in the artifact." % (p, p, p),
          "Finding `severity` is %s." % ("`block` for `COLD-NOACT` and the follow tests (%s), `warn` for the "
                                          "rest" % ", ".join("`%s`" % c for c in FOLLOW_CODES)
                                          if inst == "coldread" else "`block` or `warn`"),
          "Finding `line` is the line of the draft where the `excerpt` starts, between 1 and %d. The excerpt is "
          "copied character for character and starts on that line." % d.n_lines,
          "Finding `status` is `open`. Only the author waives a finding, through pv waive."]
    if inst in ("voice", "external"):
        with_corpus = inst == "voice" or ctx.include_corpus
        kinds = "a rule id, a pair id, a flag id or `corpus:<file>#<exact quoted words>`" if with_corpus \
            else "a rule id, a pair id or a flag id, since this pack holds no corpus to cite"
        r += ["Every finding cites at least one id in `evidence`, each of which exists in the voice store as "
              "this pack shows it (%s)." % kinds,
              "Every finding carries `fix` with the full replacement text for its excerpt, different from the "
              "excerpt. When the right repair is to remove the sentence, the finding carries `\"delete\": true` "
              "and `fix` is the empty string. No other form is accepted, except for a register finding.",
              "A finding with `\"kind\": \"register\"` says the register of the whole draft differs from the "
              "corpus. It is a `warn`, points at one sentence that shows it and carries no `fix`.",
              "A finding that reasons by analogy (the author does X in a like case) carries `\"analogy\": true` and "
              "is a `warn`. The author confirms or rejects the analogy with pv teach.",
              "A finding may carry `confidence` `high`, `medium` or `low`. A `block` is never `low`."]
        if inst == "voice":
            cands = [c["id"] for c in ctx.candidates()]
            r.append("`dispositions` holds exactly one entry for each check candidate: %s. `verdict` is `defect` "
                     "or `ok` and `why` is required. `evidence` may be empty." % (", ".join(cands) or "(none)"))
            r.append("A `defect` disposition needs a `block` finding whose excerpt overlaps the candidate's text. "
                     "A `warn` does not count.")
        else:
            r.append("`dispositions` is optional. When present each entry names a check candidate once.")
        paras = d.voice_paragraphs(ctx.brief)
        r.append("`paragraphs` holds exactly one entry for each prose paragraph: %s. Each entry has `\"read\": "
                 "true`, `would_author_write_it` `yes`, `no` or `cannot tell` and a `why`. A `cannot tell` says "
                 "in at least %d words what the corpus lacks to tell." % (
                     _ids([str(x) for x in paras], 400) or "(none)", MIN_QUOTE_WORDS))
        r.append("`yes` means this reads like the author wrote it. It never means only that no rule rejects it. "
                 "When you cannot tell, answer `cannot tell` and say why; that answer needs no finding.")
        vi = ctx.vindex(ctx.include_corpus if inst == "external" else True)
        need = min(2, vi.n_passages) if (inst == "voice" or ctx.include_corpus) else 0
        if need:
            r.append("Each paragraph's `compared_with` names %d different corpus passages as "
                     "`corpus:<file>#<first words of the passage>`, with words copied from that file." % need)
        else:
            r.append("`compared_with` may be an empty list, since this pack holds no corpus passages.")
        r.append("A paragraph answered `no` has at least one finding on its lines. It is a `block` when its evidence "
                 "is a rule, flag or pair. It is a `warn` with `\"confidence\": \"low\"` when the evidence is the "
                 "corpus alone or an analogy, so a weak no shows without blocking.")
        r.append("`overall` is %s. It gives your answer for the whole draft in `answer` (`yes`, `no` or `cannot "
                 "tell`), your `confidence` (`high`, `medium` or `low`), one to three `reasons` and `corpus_gap`, "
                 "which says what the corpus lacks to tell and is empty when it was enough. The gate fails on `no` "
                 "and on `cannot tell`." % "required")
        if ctx.piece is not None:
            marked = [p for p, r_ in sorted(corpus_reuse(ctx).items()) if r_["marked"]] if (
                inst == "voice" or ctx.include_corpus) else []
            if marked:
                r.append("A paragraph the pack marks \"follows the corpus\" (%s) is the author's own text, reused. "
                         "Answer it `cannot tell`, since the author's words cannot be judged against themselves. "
                         "Give it a `why` of at least 3 words that says where the author wrote it. Name one of the "
                         "files the pack lists for it in `reused_from`. No other paragraph carries `reused_from` or a `why` "
                         "that starts \"Reused from corpus\". The gate counts these on their own; for an overall "
                         "`yes` they count as `cannot tell`." % ", ".join("para %d" % p for p in marked))
            else:
                r.append("pv marks no paragraph of this draft as following the corpus, so no paragraph carries "
                         "`reused_from` or a `why` that starts \"Reused from corpus\".")
        r.append("`overall.answer` agrees with the paragraphs. It cannot be `yes` while any paragraph is `no`, "
                 "while more than a third of the paragraphs are `cannot tell` or with confidence `low`; each of "
                 "those is a `cannot tell` or a `no`.")
    if inst == "external":
        r.append("`status` is `ok` and `detail` may be empty. pv sets these itself when the reply cannot be used.")
    if inst == "facts":
        units = d.map_units()
        r += ["Every finding cites at least one fact, stance, requirement or asset id of the brief in `evidence`.",
              "`map` holds exactly one entry for each unit of kind %s (%s), with the `text_sha` copied from the "
              "unit list. A unit names each id once." % (_kinds(MAP_UNIT_KINDS), _plural(len(units), "unit")),
              "`class` is one of six. A `supported` unit names its fact ids (F) or stance ids (O), since an "
              "opinion of the author's stance supports a unit the way a fact does.",
              "A fact of weight `may` can be left out of the draft for length. Raise no finding for its absence. "
              "Every fact of weight `must` is carried by at least one `supported` unit, or the gate fails.",
              "A unit is supported by a fact only when the unit itself asserts what the fact's claim says. Cite "
              "nothing the unit merely touches, mentions or sits near. A `supported` unit cites at most %d ids; a "
              "sentence that states four facts is a list, so it is split in the draft." % MAX_UNIT_IDS,
              "A must fact that no unit states is reported, never papered over. Raise one `FACT-MISSING` finding "
              "for it, `block`, with that fact's id alone in `evidence`, on the line where the draft should have "
              "stated it. An open `FACT-MISSING` fails the gate."]
        r += ["`%s` means %s." % (c, d) for c, d in FACT_CLASS_DEFS]
        r += ["A unit classed `unsupported`, `filler` or `fabricated-experience` has a `block` finding with code "
              "`FACT-UNSUPPORTED`, `FACT-FILLER` or `FACT-FABRICATED` on its line.",
              "`FACT-OVERSTATED` applies to a unit whose wording is stronger than the claim of the fact it names "
              "(\"always\" where the claim says \"usually\", a number rounded up, a cause where the source shows "
              "only a sequence). Keep the unit's class, raise the finding as `block` on its line and quote the "
              "source in the message.",
              _example_line(d)]
    if inst == "requirements":
        r += ["`evidence` is optional. Any id in it is a requirement (Q), fact (F), stance (O) or asset (A) id of "
              "the brief.",
              "`requirements` holds exactly one entry per requirement of the brief. A met requirement lists "
              "its lines in `where`. An unmet one has a `REQ-UNMET` finding citing its id.",
              "A requirement of kind `ban` is met by what the draft leaves out, so a met ban may have an empty "
              "`where`. Say in `why` what you looked for.",
              "`assets` holds exactly one entry per asset of the brief. An asset with `referenced_at` null has "
              "a `REQ-ASSET` finding citing its id. pv recomputes `file_exists` and the reference itself.",
              "Length is pv's to check. The gate compares pv's own word count with the brief's length, so do "
              "not raise it as a finding.",
              ("`title` answers for the draft's title on line %d, its first H1: `held_to_brief` is true when it "
               "names the piece the working title names and promises nothing the brief does not. When it is "
               "false, one `REQ-TITLE` block finding sits on that line." % d.title_unit().line)
              if d.title_unit() is not None else "The draft has no H1 title, so `title` is left out."]
    if inst == "coldread":
        r += ["`evidence` is an empty list and `fix` is null.",
              "`what_worked` lists what kept you reading. It may be empty.",
              "When `would_i_act` is `no`, exactly one `COLD-NOACT` block finding gives the reason on the line where "
              "you gave up. A reader who would not act stops the piece.",
              "Each entry in `objections` has one `COLD-OBJECTION` warn finding.",
              "A follow finding (%s) quotes the whole sentence it is about as its `excerpt` and carries "
              "`restatement`, the sentence in your own words: at least %d different words, fewer than %d%% of them "
              "shared in order with the sentence. For `COLD-UNPARSEABLE` it may say what you could not resolve. No "
              "other finding carries `restatement`."
              % (", ".join("`%s`" % c for c in FOLLOW_CODES), RESTATEMENT_MIN_WORDS, RESTATEMENT_MAX_SHARED),
              "Every line appears once in `could_not_restate`; its restatement follows the same rule.",
              "`would_i_act` is `yes` only when the artifact holds no block finding: a reader a block stopped would "
              "not act.",
              "Every entry in `could_not_restate` has a `COLD-UNPARSEABLE` finding on its line and every "
              "`COLD-UNPARSEABLE` finding has an entry on its line. The list is empty when you could restate every "
              "sentence.",
              "Every line in `where_i_stopped_caring` has a `COLD-STOPPED` finding on that line and every line "
              "in `what_i_did_not_believe` has a `COLD-DOUBT` finding on that line.",
              "`would_i_act` is `yes` only if this reader would now do what the call to action asks."]
    return r


# CLI -----------------------------------------------------------------------

def _out(text=""):
    """Write text and a newline. Fields are made printable where they are inserted; this is the backstop
    that keeps any control character but the newline pv put there from reaching the terminal."""
    import sys
    sys.stdout.write(RE_UNPRINTABLE_BUT_NL.sub(" ", text) + "\n")


def _err(text):
    import sys
    sys.stderr.write(printable(text, 2000) + "\n")


def safe_json(obj):
    """JSON with every stored value exact and every unprintable character escaped, so the text stays one
    terminal-safe document. json.dumps escapes C0 controls itself, but not C1, separators or bidi controls."""
    text = json.dumps(obj, indent=2, ensure_ascii=False)
    return RE_UNPRINTABLE_BUT_NL.sub(lambda m: _json_escape(m.group()), text)


def _json_escape(ch):
    """A character as JSON writes it escaped. One beyond U+FFFF, such as a tag character, is a surrogate pair."""
    cp = ord(ch)
    if cp <= 0xFFFF:
        return "\\u%04x" % cp
    cp -= 0x10000
    return "\\u%04x\\u%04x" % (0xD800 + (cp >> 10), 0xDC00 + (cp & 0x3FF))


def _piece_arg(args):
    return get_piece(args.piece)


def cmd_piece_new(args):
    p = new_piece(args.slug, args.draft)
    _out("created piece %s at %s" % (p.slug, printable(p.dir)))
    _out("draft %s" % printable(p.draft_rel))
    _out("brief %s (write it in the brief format, then run pv brief validate --piece %s)"
         % (printable(p.brief_file), p.slug))
    return 0


def length_report(piece):
    """The gate's word count for the draft of a piece, the brief's range and the margin, with one line for it."""
    draft = Draft(piece.draft_path)
    brief = piece.brief()
    rng = _word_range(brief)
    rep = {"piece": piece.slug, "draft": piece.draft_rel, "words": None, "min": rng[0] if rng else None,
           "max": rng[1] if rng else None, "within": None, "counts": WORD_COUNT_NOTE}
    if not draft.exists:
        rep["line"] = "piece length unknown, the draft %s is missing" % printable(piece.draft_rel)
        return rep
    words = piece_words(draft, brief)
    rep["words"] = words
    head = "piece length %s as the gate counts them" % _plural(words, "word")
    if rng is None:
        rep["line"] = head + ", the brief sets no length"
        return rep
    lo, hi = rng
    rep["within"] = lo <= words <= hi
    if words > hi:
        margin = "%s over the maximum" % _plural(words - hi, "word")
    elif words < lo:
        margin = "%s short of the minimum" % _plural(lo - words, "word")
    else:
        margin = "%s of room under the maximum and %d above the minimum" % (_plural(hi - words, "word"), words - lo)
    rep["line"] = "%s, the brief asks %d to %d, so %s" % (head, lo, hi, margin)
    return rep


def cmd_piece_length(args):
    rep = length_report(get_piece(args.piece))
    if args.json:
        _out(safe_json(rep))
        return 0
    _out(rep["line"])
    _out("pv counts %s" % WORD_COUNT_NOTE)
    return 0


def cmd_piece_list(args):
    pieces = all_pieces(project_dir())
    store = resolve_store()
    rows, invalid = [], []
    for p in pieces:
        # A piece whose brief does not pass validation is listed, but nothing of it is read.
        try:
            p.brief()
        except BriefInvalid as e:
            invalid.append(e)
            rows.append({"slug": p.slug, "draft": None, "gate": "brief invalid", "waivers": 0, "dir": str(p.dir),
                         "errors": e.errors})
            continue
        except PvError:
            pass
        try:
            state, nw = gate_summary(p, store)
            rows.append({"slug": p.slug, "draft": p.draft_rel, "gate": state, "waivers": nw, "dir": str(p.dir)})
        except PvError as e:
            rows.append({"slug": p.slug, "draft": None, "gate": "fail", "waivers": 0, "dir": str(p.dir),
                         "error": str(e)})
    if args.json:
        _out(safe_json(rows))
        return 1 if invalid else 0
    if not rows:
        _out("no pieces in %s" % pieces_root())
        return 0
    w1 = max(len(r["slug"]) for r in rows)
    w2 = max(len(r["draft"] or "-") for r in rows)
    for r in rows:
        _out("%-*s  %-*s  %s%s" % (w1, r["slug"], w2, printable(r["draft"], 200) or "-", r["gate"],
                                 ", %s" % _plural(r["waivers"], "author waiver") if r["waivers"] else ""))
    for e in invalid:
        for line in e.lines:
            _err("pv: " + line)
    return 1 if invalid else 0


def cmd_piece_find(args):
    p = find_piece(args.path)
    if p is None:
        raise PvError("no piece owns %s" % shown_path(args.path))
    if args.json:
        _out(safe_json({"slug": p.slug, "draft": p.draft_rel, "dir": str(p.dir)}))
    else:
        _out("%s %s" % (p.slug, printable(p.draft_rel, 200)))
    return 0


def cmd_piece_path(args):
    _out(str(get_piece(args.slug).dir.resolve()))
    return 0


def cmd_brief_path(args):
    _out(str(_piece_arg(args).brief_file.resolve()))
    return 0


def cmd_brief_validate(args):
    p = _piece_arg(args)
    try:
        brief = p.brief_raw()
    except BriefInvalid as e:
        for err in e.errors:
            _out("error: " + printable(err))
        _out("%s: invalid (%s, 0 warnings)" % (printable(p.brief_file), _plural(len(e.errors), "error")))
        return 1
    if brief is None:
        _out("error: no brief at %s" % printable(p.brief_file))
        _out("%s: invalid (1 error, 0 warnings)" % printable(p.brief_file))
        return 1
    store = resolve_store()
    errors, warnings = validate_brief(brief, p.root, store)
    cleared = False
    if not errors:
        cleared = clear_stale_approval(p, brief)
    # The approval line comes first, so whoever reads the output knows at once whether the brief counts.
    state, ap = approval_state(p.brief_raw(), p)
    if cleared:
        _out("approval cleared, the brief changed after it was approved; the author approves it again")
    elif state == "approved":
        _out('approval: approved %s, "%s"' % (printable(ap.get("at"), 40), printable(ap.get("quote"), QUOTE_LIMIT)))
    elif state == "stale":
        _out("approval: does not count, the brief changed after it was approved")
    elif state == "unrecorded":
        _out("approval: does not count, pv brief approve did not record it")
    else:
        _out("approval: none")
    for e in errors:
        _out("error: " + printable(e))
    for w in warnings:
        _out("warning: " + printable(w))
    _out("%s: %s (%s, %s)" % (printable(p.brief_file), "invalid" if errors else "valid", _plural(len(errors), "error"),
                              _plural(len(warnings), "warning")))
    return 1 if errors else 0


def cmd_brief_render(args):
    p = _piece_arg(args)
    path = getattr(args, "draft", None)
    if path is not None and not str(path).strip():
        raise PvError("--draft takes the path of the piece's draft; it is empty")
    draft = Draft(path) if path else (Draft(p.draft_path) if fs_is_file(p.draft_path, "the draft") else None)
    if path and not draft.exists:
        raise PvError("the draft %s does not exist" % shown_path(path))
    _out(render_brief(load_valid_brief(p), p.slug, piece=p, draft=draft))
    return 0


def _author_saw(args):
    """Refuse a decision the author did not see (see consent): no terminal of theirs and no ticket for it."""
    from . import consent
    kind, fields = consent.fields_of(args)
    try:
        return consent.require(kind, fields)
    except consent.Refused as e:
        raise PvError(str(e))


def cmd_brief_approve(args):
    p = _piece_arg(args)
    check_quote(args.quote, "approval")
    _author_saw(args)
    ap = approve_brief(p, args.quote, resolve_store())
    title = (p.brief() or {}).get("working_title")
    _out('AUTHOR DECISION approve the brief of piece %s, "%s", sha %s' % (p.slug, printable(title, 80),
                                                                          ap["brief_sha"][:12]))
    for line in brief_callouts(p.brief()):
        _out("NOTE " + line)
    _out('approved the brief with the words "%s"' % printable(ap["quote"], QUOTE_LIMIT))
    own, derived = origin_counts(p.brief())
    if derived == 1:
        tail = "1 derived item, which is now the author's"
    elif derived:
        tail = "%d derived items, which are now the author's" % derived
    else:
        tail = "0 derived items"
    _out("the author approves %s in their own words and %s" % (_plural(own, "item"), tail))
    _out("any later change to the brief clears this approval")
    return 0


def cmd_audit_ingest(args):
    try:
        path = ingest(args.instrument, args.file, args.draft)
    except Rejected as r:
        moved, why = set_aside(args.file)
        _out(r.render(moved))
        if moved is None:
            _out("the rejected file stays at %s (%s)" % (shown_path(args.file), why))
        return 1
    with open(path, encoding="utf-8") as fh:
        a = json.load(fh)
    n = len(a.get("findings") or [])
    extra = ""
    if args.instrument == "check":
        c = a.get("counts") or {}
        extra = ", recomputed by pv (%d block, %d warn, %d candidate)" % (c.get("block", 0), c.get("warn", 0),
                                                                         c.get("candidate", 0))
    _out("stored %s artifact for draft %s with %s%s" % (args.instrument, a.get("draft_sha256", "")[:12],
                                                         _plural(n, "finding"), extra))
    _out(str(path))
    return 0


STATUS_WORDS = (
    ("changed after pv ingested it", "tampered, the file changed after pv stored it"),
    ("read against brief sha", "stale, read against an older brief"),
    ("changed since it was read", "stale, read against an older voice"),
    (OLDER_PV, "stale, " + OLDER_PV),
    ("another voice", "stale, read against another voice"),
    ("no plainvoice 2 voice resolves", "unconfirmed, no voice resolves"),
    ("external.command changed", "stale, read by another external command"),
    ("corpus file", "stale, read against an older corpus"),
    ("no longer passes ingest", "invalid, no longer passes ingest"),
    ("log does not show", "untrusted, not stored by pv external run"),
    ("records no", "untrusted, no pv record of what it was read against"),
)


def trust_word(detail):
    for needle, word in STATUS_WORDS:
        if needle in detail:
            return word
    return "rejected, %s" % printable(detail, DETAIL_LIMIT)


def _counts(rows, inst, sev):
    mine = [r for r in rows if r["instrument"] == inst and r["severity"] == sev]
    return "%s %d open, %d waived" % (sev, sum(1 for r in mine if r["status"] == "open"),
                                      sum(1 for r in mine if r["status"] == "waived"))


def cmd_audit_status(args):
    p = piece_for_draft(args.draft)
    p.brief()
    d = Draft(p.draft_path)
    if not d.exists:
        _out("draft %s is missing" % printable(p.draft_rel, 200))
        for inst in INSTRUMENTS:
            _out("%-13s missing  block -  warn -" % inst)
        return 0
    store = resolve_store()
    rows, arts, waivers, ctx = collect_findings(p, d, store)
    brief = None
    try:
        brief = p.brief()
    except PvError:
        pass
    target = _brief_target(brief, p) if isinstance(brief, dict) else None
    tampered, entries, fp = tampered_artifacts(p, d.sha), recorded_entries(p), voice_fingerprint(store)
    _out("piece %s, draft %s, sha %s" % (p.slug, printable(p.draft_rel, 200), d.sha[:12]))
    for inst in INSTRUMENTS:
        counts = "%s  %s" % (_counts(rows, inst, "block"), _counts(rows, inst, "warn"))
        if inst == "check":
            tail = "" if inst in arts else "  (not ingested; counts from a fresh pv check)"
            _out("%-13s %-7s  %s%s" % (inst, "present" if inst in arts else "missing", counts, tail))
            continue
        if inst == "external" and not voice_dials(store)["external"].get("enabled"):
            _out("%-13s not required, external.enabled is false%s" % (inst, "" if inst not in arts else
                 "; a stored read with status %s does not count" % printable(arts[inst].get("status"), 40)))
            continue
        if inst not in arts and inst not in tampered:
            _out("%-13s missing  block -  warn -" % inst)
            continue
        ok, detail, _ = _trust(inst, arts.get(inst), ctx, p, tampered, entries, fp, target)
        word = "present" if ok else trust_word(detail)
        if ok and inst == "external" and arts[inst].get("status") != "ok":
            word = printable(arts[inst].get("status"), 40)
            if waiver_for(waivers, "external", None, arts[inst]):
                word += ", waived by the author"
        _out("%-13s %-7s  %s" % (inst, word, counts))
    for reader in ("voice", "external"):
        ov = overall_line(arts.get(reader), reader)
        if ov:
            _out(ov)
    res = evaluate(p, store)
    _out("author waivers %d" % len(res.waivers))
    return 0


def overall_reasons(ov, show=printable):
    """The reasons for an overall answer, to follow "because": the first letter of each lowered, unless its word
    is I, an acronym or a name written in capitals. show is printable for pv findings and gate_text for a gate
    line."""
    rs = (ov or {}).get("reasons") if isinstance(ov, dict) else None
    rs = [after_because(show(x)) for x in rs if isinstance(x, str)] if isinstance(rs, list) else []
    # Joined by semicolons, so the period that ends each reason but the last gives way to the semicolon.
    return "; ".join([x[:-1] if x.endswith(".") and not x.endswith("..") and not x.endswith(REST_IN_FINDINGS)
                      else x for x in rs[:-1]] + rs[-1:]) \
        or "no reason given"


def after_because(text):
    """text with its first letter lowered, so it reads on after "because". "I", "API" and "GitHub" keep theirs."""
    word = re.match(r"\S*", text).group(0)
    letters = [ch for ch in word if ch.isalpha()]
    if not letters or not letters[0].isupper() or word in ("I", "I'm", "I've", "I'd", "I'll") \
            or len(letters) > 1 and any(ch.isupper() for ch in letters[1:]):
        return text
    i = text.index(letters[0])
    return text[:i] + letters[0].lower() + text[i + 1:]


def paragraph_lines(art):
    """One line for each paragraph the reader did not answer yes, with the reader's why."""
    return ["  paragraph %d %s - %s" % (p, a, printable(why) or "no reason given")
            for p, (a, why) in sorted(paragraph_answers(art).items()) if a != "yes"]


def overall_line(art, reader="voice"):
    """One line for what a voice reader thinks of the whole draft, or None without an overall answer."""
    ov = art.get("overall") if isinstance(art, dict) else None
    if not isinstance(ov, dict):
        return None
    line = "overall " + reader + " answer %s, confidence %s, %s, because %s" % (
        printable(ov.get("answer"), 20), printable(ov.get("confidence"), 20), paragraph_tally(art),
        overall_reasons(ov))
    gap = printable(ov.get("corpus_gap"))
    return semicolon(line, "corpus gap %s" % gap) if gap else line


def reader_overall(arts):
    """What each reader thinks of the whole draft, for pv findings --json: voice and external with their answer,
    confidence, whole reasons, corpus gap and paragraph counts; the cold reader with would_i_act and why."""
    out = {}
    for reader in ("voice", "external"):
        a = arts.get(reader)
        ov = a.get("overall") if isinstance(a, dict) else None
        if isinstance(ov, dict):
            rs = ov.get("reasons")
            out[reader] = {"answer": ov.get("answer"), "confidence": ov.get("confidence"),
                           "reasons": [x for x in rs if isinstance(x, str)] if isinstance(rs, list) else [],
                           "corpus_gap": ov.get("corpus_gap") if isinstance(ov.get("corpus_gap"), str) else "",
                           "paragraphs": paragraph_counts(a)}
    cold = arts.get("coldread")
    ans = cold.get("answers") if isinstance(cold, dict) else None
    if isinstance(ans, dict):
        cnr = ans.get("could_not_restate")
        out["coldread"] = {"would_i_act": ans.get("would_i_act"),
                           "why": ans.get("why") if isinstance(ans.get("why"), str) else "",
                           "could_not_restate": len(cnr) if isinstance(cnr, list) else 0}
    return out


def cold_overall_line(art):
    """One line for what the cold reader thinks of the whole draft, or None without answers."""
    ans = art.get("answers") if isinstance(art, dict) else None
    if not isinstance(ans, dict):
        return None
    cnr = ans.get("could_not_restate")
    line = "overall coldread would act %s, because %s" % (
        printable(ans.get("would_i_act")), after_because(printable(ans.get("why"))) or "no reason given")
    return semicolon(line, "could not restate %s" % _plural(len(cnr) if isinstance(cnr, list) else 0, "sentence"))


def semicolon(before, after):
    """before; after, with the single period that ends before giving way to the semicolon."""
    if before.endswith(".") and not before.endswith(".."):
        before = before[:-1]
    return before + "; " + after


def render_findings(rows):
    """Text lines for pv findings. Every field a reader or the author wrote passes through printable."""
    lines = []
    # A register finding is about the whole draft, so it comes first.
    rows = sorted(rows, key=lambda r: 0 if r.get("kind") == "register" else 1)
    for r in rows:
        state = "open" if r["status"] == "open" else 'waived ("%s")' % printable(r["waiver"].get("quote"))
        lines += wrapped('%s %s %s L%s %s "%s" - %s' % (
            printable(r["id"]), printable(r["severity"]), state, printable(r["line"]),
            printable(r["code"]), printable(r["excerpt"] or ""), printable(r["message"])))
        if r.get("kind") == "register":
            lines.append("    register: the draft's register differs from the corpus, so no single fix applies")
        if r.get("analogy"):
            lines.append("    by analogy, confirm or reject with teach")
        if r.get("confidence") == "low":
            lines.append("    low confidence, shown without blocking")
        if r.get("repair") == "delete":
            lines.append("    fix: delete the sentence")
        elif r.get("fix"):
            lines += wrapped("fix (replace with): %s" % printable(r["fix"]), "    ")
        elif r.get("fix_hint"):
            lines += wrapped("hint: %s" % printable(r["fix_hint"]), "    ")
        if r.get("restatement"):
            lines += wrapped("restatement: %s" % printable(r["restatement"]), "    ")
        if r.get("evidence"):
            lines += wrapped("evidence: %s" % printable(", ".join(str(e) for e in r["evidence"])), "    ")
        if r.get("since"):
            lines.append("    since %s: %s" % (r["since"]["draft_sha256"][:12], r["since"]["mark"]))
    return lines


def untrusted_artifacts(piece, draft, store, arts, ctx):
    """{reader: the gate's detail} for each stored reader artifact the gate does not count: stale, stored by an
    older pv, changed by hand or for another voice. _trust decides, as it does for the gate and pv audit status."""
    brief = None
    try:
        brief = piece.brief()
    except PvError:
        pass
    target = _brief_target(brief, piece) if isinstance(brief, dict) else None
    tampered, entries, fp = tampered_artifacts(piece, draft.sha), recorded_entries(piece), voice_fingerprint(store)
    out = {}
    for inst in READERS:
        if inst not in arts and inst not in tampered:
            continue
        ok, detail, _ = _trust(inst, arts.get(inst), ctx, piece, tampered, entries, fp, target)
        if not ok:
            out[inst] = detail
    return out


def cmd_findings(args):
    p = piece_for_draft(args.draft)
    p.brief()
    d = Draft(p.draft_path)
    if not d.exists:
        raise PvError("the draft %s does not exist" % shown_path(p.draft_rel))
    store = resolve_store()
    earlier = earlier_draft(p, args.since) if getattr(args, "since", None) is not None else None
    changed = changed_outside_pv(p, earlier[0]) if earlier else []
    rows, arts, _, ctx = collect_findings(p, d, store)
    since = mark_since(rows, d, p, earlier) if earlier else None
    shown = [r for r in rows if r["status"] == "open"] if args.open else rows
    missing = [i for i in READERS if i not in arts]
    odd = getattr(ctx, "unreadable", {})
    untrusted = untrusted_artifacts(p, d, store, arts, ctx)
    if args.json:
        doc = {"schema": SCHEMA_FINDINGS, "piece": p.slug, "draft": p.draft_rel, "draft_sha256": d.sha,
               "missing": missing, "overall": reader_overall(arts), "findings": shown, "unreadable": odd,
               "untrusted": untrusted}
        if since is not None:
            doc["since"] = {"draft_sha256": earlier[0], "counts": since, "changed_outside_pv": changed}
        _out(safe_json(doc))
        return 0
    # An artifact the gate does not count is named first, with the gate's own line, before any of its findings.
    for inst, detail in untrusted.items():
        _out("FAIL  %s artifact for the current draft (%s)" % (inst, detail))
    if untrusted:
        _out("the findings of %s below do not count until the audit runs again" % _join_and(untrusted))
        _out("")
    for inst, n in sorted(odd.items()):
        _out("the %s artifact holds %s pv did not store in that shape, so %s not listed; pv audit status says "
             "whether the artifact counts" % (inst, _plural(n, "finding"), "it is" if n == 1 else "they are"))
    said = False
    for reader in ("voice", "external"):
        ov = overall_line(arts.get(reader), reader)
        if ov:
            for part in wrapped(ov):
                _out(part)
            for line in paragraph_lines(arts.get(reader)):
                for part in wrapped(line[2:], "  "):
                    _out(part)
            said = True
    cold = cold_overall_line(arts.get("coldread"))
    if cold:
        for part in wrapped(cold):
            _out(part)
        said = True
    if said:
        _out("")
    for line in render_findings(shown):
        _out(line)
    if shown:
        _out("")
    for inst in missing:
        _out("no %s artifact for this draft (sha %s)" % (inst, d.sha[:12]))
    n_open = sum(1 for r in rows if r["status"] == "open")
    nb = sum(1 for r in rows if r["status"] == "open" and r["severity"] == "block")
    _out("%d open (%d block, %d warn), %d waived" % (n_open, nb, n_open - nb, len(rows) - n_open))
    if since is not None:
        _out(since_line(earlier[0], since, changed))
    return 0


def waiver_summary(w):
    if w["id"] == "disagree":
        return printable(w.get("message"), DETAIL_LIMIT)
    if w["id"] == "status":
        return "the external reader status %s" % printable(w.get("external_status"), 40)
    if w["id"] == "overall":
        return "the voice reader's overall answer %s" % printable(w.get("overall_answer"), 40)
    return '%s %s %s on line %s, "%s"' % (printable(w["finding"], 40), printable(w.get("severity"), 20),
                                         printable(w.get("code"), 40), printable(w.get("line"), 12),
                                         printable(w.get("excerpt"), 80))


def cmd_waive(args):
    check_quote(args.quote, "waiver")
    _author_saw(args)
    p, w = waive(args.finding, args.quote, args.draft)
    _out("AUTHOR DECISION waive %s in piece %s" % (waiver_summary(w), p.slug))
    _out('waived %s with the author\'s words "%s"' % (printable(w["finding"], 40), printable(w["quote"], QUOTE_LIMIT)))
    return 0


def cmd_gate(args):
    p = piece_for_draft(args.draft)
    p.brief()  # a brief that does not pass validation is refused here, with its errors
    res = evaluate(p)
    if args.json:
        _out(safe_json(res.to_json()))
    else:
        for line in res.lines():
            _out(line)
    p.log({"event": "gate", "draft_sha256": res.draft.sha if res.draft else None,
           "result": "fail" if res.failed else "pass", "failed": [c.name for c in res.conds if not c.ok],
           "waivers": len(res.waivers)})
    return 1 if res.failed else 0


def register_cli(sub):
    p = sub.add_parser("piece", help="piece workspaces")
    ps = p.add_subparsers(dest="piece_cmd", metavar="<subcommand>")
    ps.required = True
    a = ps.add_parser("new", help="create a piece for a draft path")
    a.add_argument("slug")
    a.add_argument("--draft", required=True, metavar="PATH", help="the draft file, inside the project")
    a.set_defaults(func=cmd_piece_new)
    a = ps.add_parser("list", help="every piece with its draft and gate state")
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_piece_list)
    a = ps.add_parser("find", help="which piece owns a file")
    a.add_argument("path")
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_piece_find)
    a = ps.add_parser("path", help="print the absolute piece directory")
    a.add_argument("slug")
    a.set_defaults(func=cmd_piece_path)
    a = ps.add_parser("length", help="the draft's word count as the gate counts it, against the brief")
    a.add_argument("--piece", required=True, metavar="SLUG")
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_piece_length)

    p = sub.add_parser("brief", help="the brief of a piece")
    bs = p.add_subparsers(dest="brief_cmd", metavar="<subcommand>")
    bs.required = True
    for name, fn, hlp in (("validate", cmd_brief_validate, "validate brief.json"),
                          ("render", cmd_brief_render, "print the brief as markdown"),
                          ("show", cmd_brief_render, "print the brief as markdown (the same as render)"),
                          ("approve", cmd_brief_approve, "record the author's approval"),
                          ("path", cmd_brief_path, "print the absolute brief.json path")):
        a = bs.add_parser(name, help=hlp)
        a.add_argument("--piece", required=True, metavar="SLUG")
        if name == "approve":
            a.add_argument("--quote", required=True, help="the author's own words of approval")
        if name in ("render", "show"):
            a.add_argument("--draft", metavar="PATH", help="say where this draft holds each asset (the piece's own "
                                                           "draft is used when it exists)")
        a.set_defaults(func=fn)

    p = sub.add_parser("audit", help="audit artifacts of a draft")
    au = p.add_subparsers(dest="audit_cmd", metavar="<subcommand>")
    au.required = True
    a = au.add_parser("ingest", help="validate and store an instrument artifact")
    a.add_argument("instrument", choices=INSTRUMENTS)
    a.add_argument("file")
    a.add_argument("--draft", required=True, metavar="PATH")
    a.set_defaults(func=cmd_audit_ingest)
    a = au.add_parser("status", help="which artifacts exist for the current draft")
    a.add_argument("--draft", required=True, metavar="PATH")
    a.set_defaults(func=cmd_audit_status)

    a = sub.add_parser("findings", help="the findings of every instrument for the current draft")
    a.add_argument("--draft", required=True, metavar="PATH")
    a.add_argument("--open", action="store_true", help="leave out waived findings")
    a.add_argument("--since", metavar="SHA", help="mark each finding against an earlier draft: carried, new on "
                                                  "changed text or new on unchanged text")
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_findings)

    a = sub.add_parser("waive", help="waive a finding with the author's words")
    a.add_argument("finding", help="an id as pv findings prints it, such as voice:v003, or external:status")
    a.add_argument("--quote", required=True, help="the author's own words")
    a.add_argument("--draft", metavar="PATH", help="the draft, when the id exists in several pieces")
    a.set_defaults(func=cmd_waive)

    a = sub.add_parser("gate", help="every condition a draft must meet before the author reads it")
    a.add_argument("--draft", required=True, metavar="PATH")
    a.add_argument("--json", action="store_true", help="the conditions, information lines and waivers as JSON")
    a.set_defaults(func=cmd_gate)
