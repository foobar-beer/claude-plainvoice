#!/usr/bin/env python3
"""PreToolUse guard for the writing floor and the piece record (Write, Edit and Bash).

What it is for. The guard stops accidents and lazy shortcuts by a model: a
long dash typed into a draft, an attribution line in a commit, a quick
echo into a piece's log, a waiver the model grants itself. Three bounds
hold whatever the guard can read of a command. The record watch reports
every change to the .plainvoice tree that pv did not make (recordwatch, A
below). pv itself refuses a decision the author was not shown
(plainvoice.consent, B below). The floor never fails without saying so (C below).
The reading of shell text is a first line with good messages on top of
those bounds, nothing more.

The floor. When a plainvoice 2 voice resolves, a Write or Edit of a prose
file that would add a block-level floor finding is denied with a reason
that lists each hit. With floor.code_comments on, comments and docstrings of
source files are checked too. With floor.commit_messages on, the message
text of git commit, git tag and git notes add and the title and body of the
gh pr, issue and release commands are checked. Nothing else in the command
is read for the floor. The new text is screened first (floorscan): a linear
scan that loads no library and clears most writes on its own. Only text the
screen cannot clear goes to the library's floor detectors, with a lexicon
cut down to what they read.

C. The floor never fails silently. The check runs under a CPU limit and a
wall limit (pvhook). When it does not finish, a Write or Edit whose new text
holds anything the floor may block is denied with the lines and the words
"did not run to the end". One whose text the screen clears is allowed with a
note saying the check did not finish. A broken voice file gives a note too.
A file_path no file can have (a NUL byte, a lone surrogate) is denied with a
reason, after the lexical check for the audit record.

The piece record. Write and Edit may not touch a piece's audits directory,
its log.jsonl or a waivers.json (piece.is_protected_path, held here as a
copy so a Write loads no library), including through a symlink. In a Bash
script that names the .plainvoice tree, or runs from inside it, every
command, loop bodies, pipelines, substitutions and bash -c bodies included,
has to be one the guard trusts (see bashguard): pv, a builtin that changes
no file, a reader whose options are parsed and checked, a git read, python3
or node code that passes the scan, a copy out of the tree, or rm, mv,
rmdir, touch, chmod, mkdir and sed -i on paths written out in full outside
the tree. Anything else is refused by name. The draft and brief.json are
still edited with Write and Edit.

A. The record watch. Before each Bash call this hook stores a snapshot of
each watched tree in the plainvoice cache (recordwatch.begin_call). The
PostToolUse hook (record_check) compares and reports any change that the
call did not make as a plain pv command the guard read and allowed. It
names the files, the command and what the gate says now. When every
changed file matches the last commit it says the change may come from a
branch switch or a checkout. Nothing is restored.

B. Author decisions. pv waive and pv brief approve, when a command would run
them, get an ask that shows what pv's own parser reads from the command:
the finding or piece, the draft and the quote on a line of its own with its
length. With the ask the hook writes a ticket that pv checks before it
records the decision (plainvoice.consent). A command the guard cannot read
word for word gets an ask about the command as written. In a session that
skips prompts the call is denied. pv refuses any decision that comes with
neither a ticket nor the author's own terminal, so a form the guard does
not see runs no decision.

What the guard does not promise. It does not read every way a shell
command can write. A command that writes into the tree with a spelling the
reader does not refuse runs. The record watch reports it after the call. Whole-tree commands stay allowed and are reported the same way: git
checkout ., git reset --hard, git stash pop, git clean, rm -rf . and a find
or a grep -rl | xargs sed -i from the project root, chmod -R and rsync
--delete onto it. So is a move, copy, sync or archive extraction onto the
project root. So are patch and git apply run outside the tree, whose
targets sit inside the patch. An rm, rmdir, mv or find -delete given the
project directory itself or one above it is the exception: it is refused,
since it would leave no project for the record watch to report on. A
change made and undone inside one call is not seen. A
tree outside the session's project and working directory is not watched.
Nothing here stops deliberate forgery by something with a shell. The gate
is what binds the record, since it honors only files whose bytes match what
pv recorded.
"""

import time

START = time.monotonic()  # the deadline counts from here, before the imports

import json
import os
import re
import sys
from pathlib import Path

# A failed import must not let a command through, so the fallback below can still answer.
try:
    import pvhook
except Exception:  # noqa: BLE001
    pvhook = None
try:
    import floorscan
except Exception:  # noqa: BLE001
    floorscan = None
# The Bash modules load only for a Bash call (load_bash), so a Write or Edit does not pay for them.
bashguard = recordwatch = None


def load_bash():
    """Imports the shell reader and the record watch. An ImportError reaches the fallback."""
    global bashguard, recordwatch
    if bashguard is None:
        import bashguard as reader
        bashguard = reader
    if recordwatch is None:
        import recordwatch as watch
        recordwatch = watch

EVENT = "PreToolUse"
MAX_HITS = 12

SOURCE_EXT = (".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".kt", ".go", ".rs", ".rb", ".sh", ".bash",
              ".zsh", ".c", ".h", ".cpp", ".cs", ".php", ".swift", ".sql", ".yaml", ".yml", ".toml")

# Each floor code with the dial under "floor" that sets its severity. The
# last field is the severity a detector uses when no dial names one.
FLOOR_DIALS = (
    ("F-DASH", "long_dash", "block"),
    ("F-ATTR", "attribution", "block"),
    ("F-COMMA-AND", "comma_before_and", "off"),
    ("F-AND-NEG", "and_negation", "off"),
    ("F-COLON-DASH", "colon_as_dash", "candidate"),
    ("F-BANNED", None, "block"),
    ("F-SPELL", None, "warn"),
    ("F-NUM", None, "warn"),
)
ALWAYS_BLOCK = ("F-DASH", "F-ATTR")
COMMENT_CODES = ("F-DASH", "F-ATTR", "F-COMMA-AND")


# Which detectors block ----------------------------------------------------

def bound_rules(rules):
    """Voice rules that set the severity of a built-in code, by code."""
    out = {}
    for r in rules or []:
        if isinstance(r, dict) and r.get("detector"):
            out.setdefault(r["detector"], r)
    return out


def blocking_floor(dials, rules):
    """The floor codes whose effective severity is block under these dials and rules.

    F-DASH and F-ATTR always block. A rule bound to a code overrides its dial,
    the way the detectors resolve it. F-BANNED blocks once a phrase is listed,
    F-SPELL and F-NUM only when spelling or numerals is set and a rule raises
    them to block.
    """
    floor = dials.get("floor", {})
    bound = bound_rules(rules)
    codes = []
    for code, dial, default in FLOOR_DIALS:
        if code in ALWAYS_BLOCK:
            codes.append(code)
            continue
        sev = floor.get(dial, default) if dial else default
        if code in bound:
            sev = bound[code].get("severity", sev)
        if sev != "block":
            continue
        if code == "F-BANNED" and not floor.get("banned_phrases"):
            continue
        if code == "F-SPELL" and floor.get("spelling") not in ("us", "uk"):
            continue
        if code == "F-NUM" and floor.get("numerals", "off") in (None, "off"):
            continue
        codes.append(code)
    return codes


def sentence_block_rules(rules):
    """Voice rules a guard may block on: severity block, scope sentence, with patterns."""
    return [r for r in rules or [] if isinstance(r, dict) and r.get("severity") == "block"
            and r.get("scope", "sentence") == "sentence" and r.get("patterns")]


def guard_rules(rules, with_voice_rules):
    """The rule list handed to the check: blocking sentence rules plus bound rules stripped of patterns.

    Bound rules stay so a code keeps the severity the author gave it. Their
    patterns go unless the rule itself qualifies, so no paragraph or piece
    rule runs here.
    """
    keep = {id(r) for r in sentence_block_rules(rules)} if with_voice_rules else set()
    out = []
    for r in rules or []:
        if not isinstance(r, dict):
            continue
        if id(r) in keep:
            out.append(r)
        elif r.get("detector"):
            out.append(dict(r, patterns=[]))
    return out


# Running the floor over text ----------------------------------------------

class Hit:
    def __init__(self, line, code, excerpt, fix, where=""):
        self.line, self.code, self.excerpt, self.fix, self.where = line, code, excerpt, fix, where


def run_floor(text, floor, codes, with_voice_rules=True, regions=None, screened=None):
    """Block findings of the given floor codes (and blocking sentence rules) over text.

    The screen in floorscan answers first. When no code could have a finding
    on the regions, nothing else runs. Otherwise the library's own floor
    detectors read the text, with a lexicon cut down to what they use.
    screened is the screen's answer for codes when it is already known
    (screen_write). V-RULE is never screened, so it is added here.
    """
    rules = floor.rules
    use_rules = guard_rules(rules, with_voice_rules)
    if screened is None:
        screened = floorscan.possible(text, regions or [(0, len(text))], list(codes), floor.dials)
    want = list(screened)
    if with_voice_rules and sentence_block_rules(rules):
        want.append("V-RULE")
    if not want:
        return []
    from plainvoice.check import check_text
    res = check_text(text, dials=floor.override, rules=use_rules, only=want, habits=None, voice_metrics=None,
                     lexicon=floorscan.light_lexicon())
    return [f for f in res.findings if f["severity"] == "block"]


def line_in(text, pos):
    return text.count("\n", 0, pos) + 1


def overlaps(f, regions):
    for a, b in regions:
        if f["start"] < b and f["end"] > a:
            return (a, b)
    return None


def apply_edit(original, old, new, replace_all):
    """The file text after an Edit plus the spans the new text occupies in it.

    When the file or old_string cannot be found the new text stands alone,
    which is what the tool would refuse anyway.
    """
    if original is not None and old and old not in original and "\r\n" in original:
        # The tool may send LF text for a CRLF file. Match on LF then.
        original = original.replace("\r\n", "\n")
    if original is None or not old or old not in original:
        return new, [(0, len(new))]
    if not replace_all:
        i = original.index(old)
        return original[:i] + new + original[i + len(old):], [(i, i + len(new))]
    parts, regions, pos, out_len = [], [], 0, 0
    while True:
        i = original.find(old, pos)
        if i < 0:
            break
        parts.append(original[pos:i])
        out_len += i - pos
        regions.append((out_len, out_len + len(new)))
        parts.append(new)
        out_len += len(new)
        pos = i + len(old)
    parts.append(original[pos:])
    return "".join(parts), regions


def read_text(path):
    """A file as UTF-8 with its line endings kept, the way pv reads a draft."""
    try:
        text = Path(path).read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return text[1:] if text.startswith("\ufeff") else text


def new_text(tool, tin):
    """(text to check, spans of the new text in it) for a Write or an Edit."""
    if tool == "Write":
        content = tin.get("content")
        if not isinstance(content, str):
            return None, []
        return content, [(0, len(content))]
    new = tin.get("new_string")
    if not isinstance(new, str) or not new:
        return None, []
    old = tin.get("old_string") if isinstance(tin.get("old_string"), str) else ""
    return apply_edit(read_text(tin.get("file_path")), old, new, bool(tin.get("replace_all")))


def hits_in_regions(findings, text, regions, where=""):
    from plainvoice.check import display_excerpt
    out = []
    for f in findings:
        reg = overlaps(f, regions)
        if reg is None:
            continue
        line = line_in(text, f["start"]) - line_in(text, reg[0]) + 1
        ex, cut = display_excerpt(f["excerpt"])
        out.append(Hit(line, f["code"], ex + ("..." if cut else ""), f.get("fix_hint") or f["message"], where))
    return out


# Comments and docstrings of source files ------------------------------------

def _family(ext):
    if ext == ".py":
        return dict(line=("#",), block=(), quotes="\"'", triple=True, word_hash=False, docstrings=True)
    if ext in (".sh", ".bash", ".zsh"):
        return dict(line=("#",), block=(), quotes="\"'", triple=False, word_hash=True, raw_single=True)
    if ext in (".yaml", ".yml"):
        return dict(line=("#",), block=(), quotes="\"'", triple=False, word_hash=True)
    if ext == ".toml":
        return dict(line=("#",), block=(), quotes="\"'", triple=True)
    if ext == ".rb":
        return dict(line=("#",), block=(), quotes="\"'", triple=False)
    if ext == ".sql":
        return dict(line=("--",), block=(("/*", "*/"),), quotes="'\"", triple=False, doubled=True)
    if ext == ".php":
        return dict(line=("//", "#"), block=(("/*", "*/"),), quotes="\"'", triple=False)
    if ext == ".rs":
        return dict(line=("//",), block=(("/*", "*/"),), quotes="\"", triple=False)
    if ext in (".js", ".ts", ".tsx", ".jsx", ".go"):
        return dict(line=("//",), block=(("/*", "*/"),), quotes="\"'`", triple=False)
    if ext in (".swift", ".kt"):
        return dict(line=("//",), block=(("/*", "*/"),), quotes="\"'", triple=True)
    return dict(line=("//",), block=(("/*", "*/"),), quotes="\"'", triple=False)


_DOC_PREFIX = re.compile(r"[rRuUbBfF]{1,2}(?=\"\"\"|''')")


def _docstring_start(src, i, last_code_line):
    """True when a triple quote at i opens a Python docstring.

    A docstring opens its line (a string prefix such as r may come first) and
    either no code comes before it in the file or the last code line ends
    with a colon, as a def or a class line does.
    """
    ls = src.rfind("\n", 0, i) + 1
    lead = src[ls:i].strip()
    if lead and not re.fullmatch(r"[rRuU]{1,2}", lead):
        return False
    return last_code_line is None or last_code_line.rstrip().endswith(":")


def comment_pieces(src, ext):
    """(start, end) spans of comment text and docstring text in source code.

    A small scanner that skips string literals, so a '#' or '//' inside a
    string is not taken for a comment. Spans hold the text after the comment
    marker and inside the docstring quotes.
    """
    fam = _family(ext)
    pieces = []
    i, n = 0, len(src)
    last_code_line = None
    line_has_code = False
    while i < n:
        ch = src[i]
        if ch == "\n":
            if line_has_code:
                last_code_line = src[src.rfind("\n", 0, i) + 1:i]
            line_has_code = False
            i += 1
            continue
        block = next(((o, c) for o, c in fam["block"] if src.startswith(o, i)), None)
        if block:
            j = src.find(block[1], i + len(block[0]))
            j = n if j < 0 else j
            pieces.append((i + len(block[0]), j))
            i = min(n, j + len(block[1]))
            continue
        mark = next((m for m in fam["line"] if src.startswith(m, i)), None)
        if mark and not (fam.get("word_hash") and i > 0 and not src[i - 1].isspace()):
            j = src.find("\n", i)
            j = n if j < 0 else j
            pieces.append((i + len(mark), j))
            i = j
            continue
        if ch in fam["quotes"]:
            line_has_code = True
            if fam.get("triple") and src.startswith(ch * 3, i):
                j = src.find(ch * 3, i + 3)
                j = n if j < 0 else j
                if fam.get("docstrings") and _docstring_start(src, i, last_code_line):
                    pieces.append((i + 3, j))
                i = min(n, j + 3)
                continue
            raw = (fam.get("raw_single") and ch == "'") or (ch == "`" and ext == ".go")
            multiline = ch == "`" or fam.get("raw_single")
            j = i + 1
            while j < n:
                c = src[j]
                if c == "\\" and not raw:
                    j += 2
                    continue
                if c == ch or (c == "\n" and not multiline):
                    break
                j += 1
            i = j + 1 if j < n and src[j] == ch else j
            continue
        if fam.get("docstrings"):
            m = _DOC_PREFIX.match(src, i)
            if m and (i == 0 or not (src[i - 1].isalnum() or src[i - 1] == "_")):
                i = m.end()
                continue
        if not ch.isspace():
            line_has_code = True
        i += 1
    return pieces


_LEAD_MARKS = re.compile(r"^[ \t]*(?:[#*/!]+[ \t]?)*[ \t]*")
_TRAIL_MARKS = re.compile(r"[ \t]*\*+/?[ \t]*$")


class CommentText:
    """The comment bodies of a source text, one source line to one line, with an offset map.

    Each body is stripped of its markers and leading space so the segmenter
    reads it as prose. Line numbers line up with the source. Every character
    maps back to its source offset, so a finding can be tested against the
    spans an edit changed.
    """

    def __init__(self, src, pieces):
        per_line = {}
        for a, b in pieces:
            pos = a
            while pos < b:
                e = src.find("\n", pos, b)
                e = b if e < 0 else e
                body = src[pos:e]
                lead = _LEAD_MARKS.match(body).end()
                tail = _TRAIL_MARKS.search(body, lead)
                stop = tail.start() if tail else len(body)
                if body[lead:stop].strip():
                    per_line.setdefault(src.count("\n", 0, pos), []).append((pos + lead, body[lead:stop]))
                pos = e + 1
        out, self.map = [], []  # runs of (text_start, text_end, src_start)
        nlines = src.count("\n") + 1
        cur = 0
        for ln in range(nlines):
            for k, (sp, body) in enumerate(sorted(per_line.get(ln, []))):
                if k:
                    out.append(" ")
                    cur += 1
                self.map.append((cur, cur + len(body), sp))
                out.append(body)
                cur += len(body)
            if ln < nlines - 1:
                out.append("\n")
                cur += 1
        self.text = "".join(out)

    def to_src(self, pos):
        for a, b, sp in self.map:
            if a <= pos < b:
                return sp + (pos - a)
        return None


def check_comments(src, regions, ext, floor, codes):
    """Block hits of the comment codes inside the parts of comments the new text wrote."""
    pieces = [p for p in comment_pieces(src, ext) if any(p[0] < b and p[1] > a for a, b in regions)]
    if not pieces:
        return []
    ct = CommentText(src, pieces)
    findings = run_floor(ct.text, floor, codes, with_voice_rules=False)
    if not findings:
        return []
    from plainvoice.check import display_excerpt
    out = []
    for f in findings:
        s = ct.to_src(f["start"])
        if s is None:
            continue
        e = ct.to_src(max(f["start"], f["end"] - 1))
        e = s + 1 if e is None else e + 1
        reg = next(((a, b) for a, b in regions if s < b and e > a), None)
        if reg is None:
            continue
        ex, cut = display_excerpt(f["excerpt"])
        out.append(Hit(line_in(src, s) - line_in(src, reg[0]) + 1, f["code"], ex + ("..." if cut else ""),
                       f.get("fix_hint") or f["message"], "comment"))
    return out


# Messages inside Bash commands ----------------------------------------------

_HEREDOC = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]+)'|\"([^\"\n]+)\"|\\?([A-Za-z_][\w.-]*))")
# A marker no command can know in advance, so a literal placeholder in a
# command never reads as a lifted heredoc.
_NONCE = os.urandom(8).hex()
_PLACEHOLDER = "__PVH" + _NONCE + "_%d__"
_PLACE_RE = re.compile(r"__PVH" + _NONCE + r"_(\d+)__")
_SUBST_CAT = re.compile(r"\$\(\s*cat\s+<<-?\s*__PVH" + _NONCE + r"_(\d+)__\s*\)")


def _body(bodies, m):
    k = int(m.group(1))
    return bodies[k] if k < len(bodies) else m.group(0)


def lift_heredocs(cmd):
    """Take heredoc bodies out of a command.

    Returns the command with each heredoc replaced by a placeholder word and
    its body removed, plus the list of bodies. A '<<' with no closing
    delimiter line is left alone, since it is no heredoc.
    """
    lines = cmd.split("\n")
    out, bodies = [], []
    k = 0
    while k < len(lines):
        line = lines[k]
        ops = [m for m in _HEREDOC.finditer(line) if not line[m.start():].startswith("<<<")]
        ops = [m for m in ops if m.start() == 0 or line[m.start() - 1] != "<"]
        if not ops:
            out.append(line)
            k += 1
            continue
        j = k + 1
        found = []
        for m in ops:
            delim = m.group(2) or m.group(3) or m.group(4)
            strip_tabs = bool(m.group(1))
            body = []
            while j < len(lines):
                cand = lines[j].lstrip("\t") if strip_tabs else lines[j]
                if cand == delim:
                    break
                body.append(cand)
                j += 1
            if j >= len(lines):
                found = None
                break
            found.append((m, "\n".join(body)))
            j += 1
        if found is None:
            out.append(line)
            k += 1
            continue
        new_line, last = [], 0
        for m, body in found:
            new_line.append(line[last:m.start()])
            new_line.append("<<" + _PLACEHOLDER % len(bodies))
            bodies.append(body)
            last = m.end()
        new_line.append(line[last:])
        out.append("".join(new_line))
        k = j
    return "\n".join(out), bodies


def shell_words(cmd):
    import shlex
    lx = shlex.shlex(cmd, posix=True, punctuation_chars="();<>|&\n")
    lx.whitespace = " \t\r"
    lx.whitespace_split = True
    lx.commenters = ""
    return list(lx)


def segments(words):
    """Simple commands of a word list, split at ; && || | & ( ) and newlines."""
    seg, out = [], []
    for w in words:
        if w and all(c in "();|&\n" for c in w):
            if seg:
                out.append(seg)
            seg = []
        else:
            seg.append(w)
    if seg:
        out.append(seg)
    return out


def resolve_value(value, bodies):
    """A message value with any $(cat <<EOF ...) heredoc put back in."""
    value = _SUBST_CAT.sub(lambda m: _body(bodies, m), value)
    return _PLACE_RE.sub(lambda m: _body(bodies, m), value)


def stdin_of(seg, bodies):
    """What a simple command reads on stdin from a heredoc or a here-string, or None."""
    for i, w in enumerate(seg[:-1]):
        if w == "<<":
            m = _PLACE_RE.fullmatch(seg[i + 1])
            if m and int(m.group(1)) < len(bodies):
                return bodies[int(m.group(1))]
        if w == "<<<":
            return resolve_value(seg[i + 1], bodies)
    return None


def files_from_heredocs(segs, bodies):
    """Files a command writes from a heredoc, such as cat > msg.txt <<EOF, by name."""
    out = {}
    for seg in segs:
        body = stdin_of(seg, bodies)
        if body is None:
            continue
        for i, w in enumerate(seg[:-1]):
            if w in (">", ">>") and not _PLACE_RE.fullmatch(seg[i + 1]):
                out[seg[i + 1]] = body
    return out


def message_file(path, seg, bodies, written, cwd):
    if path in ("-", "/dev/stdin"):
        return stdin_of(seg, bodies)
    if path in written:
        return written[path]
    p = Path(path)
    if not p.is_absolute():
        p = Path(cwd) / p
    try:
        if p.is_file() and p.stat().st_size <= 1 << 20:
            return p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return None


GIT_GLOBAL_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}

# Message forms of git, by subcommand: the label for a hit, the options that
# carry the message or name a message file, extra text options and the
# options that take a value (so their value is never read as a message).
GIT_FORMS = {
    "commit": {"label": "commit message", "msg": {"--message"}, "file": {"--file"},
               "extra": {"--trailer": "commit trailer"},
               "value": {"-C", "-c", "-t", "--author", "--date", "--template", "--fixup", "--squash",
                         "--cleanup", "--reuse-message", "--reedit-message", "--pathspec-from-file"},
               "short_value": set("CctmF")},
    "tag": {"label": "tag message", "msg": {"--message"}, "file": {"--file"}, "extra": {},
            "value": {"-u", "--local-user", "--cleanup", "--sort", "--format", "--points-at", "--contains",
                      "--no-contains", "--merged", "--no-merged", "--color", "--column"},
            "short_value": set("umF")},
    "notes add": {"label": "note", "msg": {"--message"}, "file": {"--file"}, "extra": {},
                  "value": {"-C", "-c", "--reuse-message", "--reedit-message"},
                  "short_value": set("mFCc")},
}

GH_TEXT_FLAGS = {"--title": "title", "-t": "title", "--body": "body", "-b": "body",
                 "--body-file": "body-file", "-F": "body-file"}
GH_BODY_FLAGS = {"--body": "body", "-b": "body", "--body-file": "body-file", "-F": "body-file"}
GH_RELEASE_FLAGS = {"--title": "title", "-t": "title", "--notes": "body", "-n": "body",
                    "--notes-file": "body-file", "-F": "body-file"}
GH_TEXT = {
    ("pr", "create"): ("PR", GH_TEXT_FLAGS),
    ("pr", "edit"): ("PR", GH_TEXT_FLAGS),
    ("pr", "comment"): ("PR comment", GH_BODY_FLAGS),
    ("pr", "review"): ("PR review", GH_BODY_FLAGS),
    ("issue", "create"): ("issue", GH_TEXT_FLAGS),
    ("issue", "edit"): ("issue", GH_TEXT_FLAGS),
    ("issue", "comment"): ("issue comment", GH_BODY_FLAGS),
    ("release", "create"): ("release", GH_RELEASE_FLAGS),
    ("release", "edit"): ("release", GH_RELEASE_FLAGS),
}
GH_VALUE = {"-R", "--repo", "-B", "--base", "-H", "--head", "-l", "--label", "-a", "--assignee",
            "-r", "--reviewer", "-m", "--milestone", "-p", "--project", "-T", "--template",
            "--target", "--recover", "--editor", "--add-label", "--remove-label", "--add-assignee",
            "--remove-assignee", "--add-reviewer", "--remove-reviewer", "--add-project",
            "--remove-project", "--notes-start-tag", "--discussion-category", "--tag"}


def _is_cmd(word, name):
    return word == name or word.endswith("/" + name)


def git_messages(seg, bodies, written, cwd):
    """The message parts of git commit, git tag and git notes add in one simple command, as (label, text)."""
    i = 0
    while i < len(seg) and bashguard.is_assignment(seg[i]):
        i += 1
    if i >= len(seg) or not _is_cmd(seg[i], "git"):
        return []
    i += 1
    git_dir = cwd
    while i < len(seg) and seg[i].startswith("-"):
        if seg[i] in GIT_GLOBAL_VALUE and i + 1 < len(seg):
            if seg[i] == "-C":
                git_dir = str(Path(cwd) / seg[i + 1])
            i += 2
        else:
            i += 1
    if i >= len(seg):
        return []
    sub = seg[i]
    i += 1
    if sub == "notes":
        while i < len(seg) and seg[i].startswith("--ref"):
            i += 1 if "=" in seg[i] else 2
        if i >= len(seg) or seg[i] != "add":
            return []
        sub, i = "notes add", i + 1
    form = GIT_FORMS.get(sub)
    if form is None:
        return []
    label = form["label"]
    parts = []
    while i < len(seg):
        w = seg[i]
        nxt = seg[i + 1] if i + 1 < len(seg) else None
        if w == "--":
            break
        if w in ("<<", "<<<", ">", ">>", "<", "2>", "&>"):
            i += 2
            continue
        if w.startswith("--"):
            name, eq, val = w.partition("=")
            if name in form["msg"] or name in form["file"] or name in form["extra"]:
                if not eq:
                    val, i = nxt, i + 1
                if val is not None:
                    if name in form["file"]:
                        val = message_file(val, seg, bodies, written, git_dir)
                        if val is not None:
                            parts.append((label + " file", val))
                    else:
                        parts.append((form["extra"].get(name, label), resolve_value(val, bodies)))
            elif not eq and name in form["value"]:
                i += 1
            i += 1
            continue
        if w.startswith("-") and len(w) > 1:
            for k in range(1, len(w)):
                c = w[k]
                if c in form["short_value"]:
                    val = w[k + 1:]
                    if not val:
                        val, i = nxt, i + 1
                    if val is not None and c == "m":
                        parts.append((label, resolve_value(val, bodies)))
                    elif val is not None and c == "F":
                        val = message_file(val, seg, bodies, written, git_dir)
                        if val is not None:
                            parts.append((label + " file", val))
                    break
            i += 1
            continue
        i += 1
    return parts


def gh_messages(seg, bodies, written, cwd):
    """Title and body text of the gh commands the guard reads, as (label, text)."""
    i = 0
    while i < len(seg) and bashguard.is_assignment(seg[i]):
        i += 1
    if i + 2 >= len(seg) or not _is_cmd(seg[i], "gh"):
        return []
    form = GH_TEXT.get((seg[i + 1], seg[i + 2]))
    if form is None:
        return []
    what, flags = form
    i += 3
    parts = []
    while i < len(seg):
        w = seg[i]
        nxt = seg[i + 1] if i + 1 < len(seg) else None
        if w in ("<<", "<<<", ">", ">>", "<"):
            i += 2
            continue
        name, eq, val = w.partition("=")
        if not name.startswith("--") and name.startswith("-") and len(name) > 2 and not eq:
            name, val, eq = name[:2], name[2:], "attached"
        if name in flags:
            if not eq:
                val, i = nxt, i + 1
            if val is not None:
                kind = flags[name]
                if kind == "body-file":
                    val = message_file(val, seg, bodies, written, cwd)
                    kind = "body"
                else:
                    val = resolve_value(val, bodies)
                if val is not None:
                    parts.append(("%s %s" % (what, kind), val))
        elif not eq and name in GH_VALUE:
            i += 1
        i += 1
    return parts


def bash_messages(cmd, cwd):
    """Every message text a Bash command would publish through git or gh, as (label, text)."""
    lifted, bodies = lift_heredocs(cmd)
    try:
        words = shell_words(lifted)
    except ValueError:
        return []
    segs = segments(words)
    written = files_from_heredocs(segs, bodies)
    out = []
    for seg in segs:
        out += git_messages(seg, bodies, written, cwd)
        out += gh_messages(seg, bodies, written, cwd)
    return out


# Decisions ---------------------------------------------------------------

def visible(text):
    """text with every character that does not print written as its escape, so an escape code in a
    command or a quote cannot dress up the prompt the author reads. A newline stays."""
    if text.isprintable():
        return text
    return "".join(c if c.isprintable() or c == "\n" else c.encode("unicode_escape").decode("ascii") for c in text)


def deny(reason):
    pvhook.emit({"hookSpecificOutput": {"hookEventName": EVENT, "permissionDecision": "deny",
                                        "permissionDecisionReason": visible(reason)}})


def render_reason(head, hits, tail):
    lines = [head]
    for h in hits[:MAX_HITS]:
        where = (h.where + " ") if h.where else ""
        lines.append('%sL%d %s "%s" - fix: %s' % (where, h.line, h.code, h.excerpt, h.fix))
    if len(hits) > MAX_HITS:
        more = len(hits) - MAX_HITS
        lines.append("%d more block finding%s not listed." % (more, "" if more == 1 else "s"))
    lines.append(tail)
    return "\n".join(lines)


def is_excluded(target, floor, dials, root):
    """True for a path the guard leaves alone: the voice store, any .plainvoice tree, an exempt glob."""
    t = Path(target)
    try:
        t = t.resolve()
    except OSError:
        pass
    if ".plainvoice" in t.parts:
        return True
    try:
        sp = Path(floor.path).resolve()
        if t == sp or sp in t.parents:
            return True
    except OSError:
        pass
    globs = dials.get("floor", {}).get("exempt_globs") or []
    cands = [t.as_posix(), t.name]
    if root is not None:
        try:
            cands.append(t.relative_to(Path(root).resolve()).as_posix())
        except ValueError:
            pass
    import fnmatch
    return any(fnmatch.fnmatchcase(c, g) for g in globs for c in cands)


TAIL_PROSE = ("Rewrite each hit and write again. The author set this floor in the voice. "
              "The fix belongs in the text.")


def guard_file(tool, tin, floor, cwd, pre=None):
    """Deny a Write or Edit whose new text adds a block-level floor finding. pre is screen_write's answer."""
    path = tin.get("file_path")
    if not isinstance(path, str) or not path:
        return
    if pre is not None and pre.get("floor") is floor and pre.get("path") == path and pre.get("tool") == tool:
        if pre.get("skip"):
            return
        text, regions, codes, prose, source = pre["text"], pre["regions"], pre["codes"], pre["prose"], pre["source"]
        _deny_hits(tool, path, floor, text, regions, codes, prose, source, pre["found"])
        return
    dials = floor.dials
    settings = dials.get("floor", {})
    ext = Path(path).suffix.lower()
    prose = ext in [str(e).lower() for e in settings.get("prose_ext") or []]
    source = bool(settings.get("code_comments")) and ext in SOURCE_EXT
    if not (prose or source):
        return
    if is_excluded(path, floor, dials, floorscan.project_root(cwd=cwd)):
        return
    text, regions = new_text(tool, tin)
    if not text or not regions:
        return
    codes = blocking_floor(dials, floor.rules)
    if source and not prose:
        codes = [c for c in codes if c in COMMENT_CODES]
    _deny_hits(tool, path, floor, text, regions, codes, prose, source, None)


def _deny_hits(tool, path, floor, text, regions, codes, prose, source, screened):
    if prose:
        findings = run_floor(text, floor, codes, regions=regions, screened=screened)
        hits = hits_in_regions(findings, text, regions) if findings else []
    else:
        hits = check_comments(text, regions, Path(path).suffix.lower(), floor, codes)
    if not hits:
        return
    what = "new text" if tool == "Edit" else "content"
    scope = ("comments and docstrings of the " + what) if source else what
    head = ("plainvoice floor guard denied this %s of %s because the %s has %d block finding%s "
            "(lines count from the start of the %s; voice %s)." % (
                tool, path, scope, len(hits), "" if len(hits) == 1 else "s", what, floor.path))
    deny(render_reason(head, hits, TAIL_PROSE))


def guard_bash(tin, floor, cwd, msgs=None):
    cmd = tin.get("command")
    if not isinstance(cmd, str):
        return False
    dials = floor.dials
    if not dials.get("floor", {}).get("commit_messages"):
        return False
    msgs = bash_messages(cmd, cwd) if msgs is None else msgs
    if not msgs:
        return False
    codes = blocking_floor(dials, floor.rules)
    hits = []
    for label, text in msgs:
        if not text.strip():
            continue
        findings = run_floor(text, floor, codes, with_voice_rules=False)
        if findings:
            hits += hits_in_regions(findings, text, [(0, len(text))], label)
    if not hits:
        return False
    head = ("plainvoice floor guard denied this command because its message text has %d block "
            "finding%s (lines count within each message; voice %s)." % (
                len(hits), "" if len(hits) == 1 else "s", floor.path))
    deny(render_reason(head, hits, "Rewrite the message and run the command again. Only the message "
                                   "text was read, nothing else in the command."))
    return True


# The audit record ----------------------------------------------------------

PROTECTED_REASON = ("plainvoice refused this %s of %s. It is part of the audit record of piece %s. These "
                    "files are written only by pv audit ingest, pv waive and pv external run, so the "
                    "record shows what the instruments and the author actually did. Run the pv command "
                    "that records the change instead.")

FALLBACK_PROTECTED_NAMES = ("audits", "log.jsonl", "waivers.json")


def _protected_here(path):
    """The hook's copy of piece.is_protected_path, so a Write or Edit is checked without loading the library.

    Inside <project>/.plainvoice/pieces/<slug>/ these are protected: anything
    under audits/, the piece's log.jsonl and any waivers.json. It looks only
    at the path, the way the library does. A test holds the two equal.
    """
    parts = Path(os.path.abspath(os.path.expanduser(str(path)))).parts
    for i in range(len(parts) - 3):
        if parts[i] == ".plainvoice" and parts[i + 1] == "pieces":
            rest = parts[i + 3:]
            if rest and (rest[0] in FALLBACK_PROTECTED_NAMES or rest[-1] == "waivers.json"):
                return True
    return False


def is_protected(path):
    """The audit record rule (piece.is_protected_path), read without the library."""
    return _protected_here(path)


def piece_slug(path):
    """The slug a .plainvoice/pieces path belongs to, for the message."""
    parts = Path(os.path.abspath(os.path.expanduser(str(path)))).parts
    for i in range(len(parts) - 2):
        if parts[i] == ".plainvoice" and parts[i + 1] == "pieces":
            return parts[i + 2]
    return "unknown"


def protected_piece_file(path):
    """The slug when path, or the file a symlink at path leads to, is part of a piece's audit record."""
    for p in (path, os.path.realpath(os.path.expanduser(str(path)))):
        if is_protected(p):
            return piece_slug(p)
    return None


# Decisions only the author makes --------------------------------------------

AUTHOR_ONLY_TAIL = ("Only the author may make this decision. Approve it only if you are the author and the "
                    "quoted words are your own. If no one can answer this prompt, the model should stop and ask "
                    "the author to run the command in a terminal of their own.")
BYPASS_TAIL = ("Only the author may make this decision. This session skips permission prompts, so the author "
               "would not see one. Do not run it. Ask the author to run the command in a terminal of their own.")


def min_quote_words():
    try:
        from plainvoice.piece import MIN_QUOTE_WORDS
    except ImportError:
        return 3
    return MIN_QUOTE_WORDS


def quote_block(quote):
    """The quote on a line of its own with its length, so no quote can pass for the prompt's own words."""
    if quote is None:
        return " pv refuses it, since it has no --quote."
    shown = visible(quote).replace("\n", "\\n")
    lines = [" The words pv records as the author's own, %d character%s, are on the next line:" % (
        len(quote), "" if len(quote) == 1 else "s"), shown, "(end of the quote)"]
    n = len(quote.split())
    need = min_quote_words()
    if n < need:
        lines.append("That quote has %d word%s and pv refuses fewer than %d." % (n, "" if n == 1 else "s", need))
    return "\n".join(lines)


def describe(kind, fields, note=None):
    """One decision, read with pv's own parser, in the words pv prints when it records it."""
    if kind == "waive":
        draft = (" of draft %s" % visible(fields["draft"])) if fields.get("draft") is not None else ""
        return "AUTHOR DECISION waive %s%s.%s" % (visible(fields["finding"]), draft, quote_block(fields.get("quote")))
    if kind == "approve":
        return "AUTHOR DECISION approve the brief of piece %s.%s" % (visible(fields["piece"]),
                                                                     quote_block(fields.get("quote")))
    return ("AUTHOR DECISION possibly made by this command (%s). The guard cannot read the finding, the piece or "
            "the quote from it. If you approve, pv takes one decision from this command as written, with the "
            "values it gives when it runs." % (note or "it names pv with waive or approve"))


def ask(reason):
    pvhook.emit({"hookSpecificOutput": {"hookEventName": EVENT, "permissionDecision": "ask",
                                        "permissionDecisionReason": visible(reason)}})


def read_decisions(decisions, unreadable):
    """(kind, fields, note) for every decision, each pv argv read with pv's own parser.

    A call pv would reject before it records anything is left out, since pv
    stops on it by itself. A call the parser cannot be loaded for counts as
    one the guard cannot read.
    """
    out = []
    for d in decisions:
        if d.kind != "pv":
            out.append(("raw", None, d.note))
            continue
        try:
            from plainvoice import consent
            found = consent.parse_decision(d.argv)
        except ValueError:
            continue
        except Exception as exc:  # noqa: BLE001 (the author is still asked)
            pvhook.log_error("floor_guard", exc)
            out.append(("raw", None, "pv words the guard could not read with pv's parser"))
            continue
        if found is not None:
            out.append((found[0], found[1], None))
    if unreadable:
        out.append(("raw", None, "it names pv with waive or approve and could not be read"))
    return out


def write_tickets(data, cmd, items):
    """Store one ticket per decision for pv to check (plainvoice.consent). Returns an error text or None."""
    try:
        from plainvoice import consent
        for kind, fields, _ in items:
            consent.write_ticket(cmd, kind, fields, cwd=data.get("cwd") if isinstance(data.get("cwd"), str) else None,
                                 session=data.get("session_id"), tool_use_id=data.get("tool_use_id"))
    except Exception as exc:  # noqa: BLE001
        pvhook.log_error("floor_guard", exc)
        return "%s: %s" % (type(exc).__name__, exc)
    return None


EXEC_TAIL = ("plainvoice refused this command. exec puts pv in place of the shell that runs the command, so pv "
             "cannot tell that this is the command the author was asked about and would refuse the decision. Run "
             "the same command without exec and the author is asked.")


def decide_author(data, cmd, decisions, unreadable):
    """Ask the author about pv waive and pv brief approve, with a ticket for pv, or deny when no prompt reaches them.

    Returns True when it answered.
    """
    items = read_decisions(decisions, unreadable)
    if not items:
        return False
    many = len(items) > 1
    head = "\n".join(("%d. " % (k + 1) if many else "") + describe(kind, fields, note)
                     for k, (kind, fields, note) in enumerate(items))
    if data.get("permission_mode") == "bypassPermissions":
        deny("%s\n%s" % (head, BYPASS_TAIL))
        return True
    if any(d.replaced for d in decisions):
        deny("%s\n%s" % (head, EXEC_TAIL))
        return True
    failed = write_tickets(data, cmd, items)
    tail = AUTHOR_ONLY_TAIL
    if failed:
        tail += (" The guard could not store the ticket pv checks before it records a decision (%s), so pv will "
                 "refuse it." % failed)
    ask("%s\n%s" % (head, tail))
    return True


# Bash -----------------------------------------------------------------------------

MESSAGE_KEYS = ("commit", "tag", "notes", "gh")
NOT_RUN = ("plainvoice: the floor check of this command's message text did not run (%s). The message was not "
           "checked for long dashes or attribution.")


def notice(text):
    """Allow the call and say why a check did not run, to the model and to the author."""
    pvhook.emit({"systemMessage": text, "hookSpecificOutput": {"hookEventName": EVENT, "additionalContext": text}})


def guard_bash_command(data, cmd):
    """The Bash branch. The record guard runs first and fails closed, then the author decisions,
    then the message floor, which needs a voice and says so when it cannot run."""
    raw_cwd = data.get("cwd")
    cwd = raw_cwd if isinstance(raw_cwd, str) and raw_cwd else os.getcwd()
    reason = bashguard.check(cmd, cwd)
    if reason:
        deny(reason)
        return
    # Marked before the asks below, so a decision the author approves is not reported as a stray change.
    mark_plain_pv(data, cmd)
    # Every command is read, since quotes split inside a word hide pv from a plain text search.
    flat = cmd.lower()
    named = "pv" in flat or "plainvoice" in flat
    try:
        if len(cmd) > bashguard.MAX_LEN:
            decisions, unreadable = [], named and ("waive" in flat or "approve" in flat)
        else:
            decisions, unreadable = bashguard.author_decisions(cmd)
    except Exception as exc:  # noqa: BLE001 (an unexpected failure still reaches the author)
        pvhook.log_error("floor_guard", exc)
        decisions, unreadable = [], named
    unchecked = None
    if any(k in cmd for k in MESSAGE_KEYS) and len(cmd) <= bashguard.MAX_LEN:
        try:
            # The messages are found first. Only a command that holds one reads the voice.
            msgs = bash_messages(cmd, cwd)
            floor = floorscan.load_floor(pvhook.enter_cwd(data)) if msgs else None
            if floor is not None and guard_bash(data.get("tool_input") or {}, floor, cwd, msgs):
                return
        except Exception as exc:  # noqa: BLE001 (the ask below still runs and the author hears of it)
            pvhook.log_error("floor_guard", exc)
            unchecked = NOT_RUN % ("%s, logged in hook-errors.log in the plainvoice cache" % type(exc).__name__)
    if (decisions or unreadable) and decide_author(data, cmd, decisions, unreadable):
        return
    if unchecked:
        notice(unchecked)


def mark_plain_pv(data, cmd):
    """Tell the record watch that this call is a plain pv command the guard read and allowed."""
    calls = pvhook.prepared() or {}
    if not calls.get("roots") or not bashguard.plain_pv(cmd):
        return
    for root in calls["roots"]:
        try:
            recordwatch.mark_plain_pv(root, data.get("tool_use_id"))
        except Exception as exc:  # noqa: BLE001
            pvhook.log_error("floor_guard", exc)


def prepare(data):
    """The work done before the check forks (pvhook.run): it stands whatever happens to the check."""
    if data.get("tool_name") == "Bash":
        return begin_call(data)
    return screen_write(data)


def screen_write(data):
    """Before the guard reads a Write or Edit: the floor screen of the new text, done once.

    The check reuses it, so the screen runs once. The fallback answers from
    it with no work left, so a check that runs out of time still answers
    well inside the harness's timeout.
    """
    tool, tin = data.get("tool_name"), data.get("tool_input")
    if tool not in ("Write", "Edit") or not isinstance(tin, dict) or floorscan is None:
        return None
    path = tin.get("file_path")
    if not isinstance(path, str) or not path or path_problem(path) or _lexical_slug(path):
        return None
    cwd = pvhook.enter_cwd(data)
    out = {"tool": tool, "path": path}
    try:
        floor = floorscan.load_floor(cwd)
    except (ValueError, OSError) as exc:
        out["voice_error"] = exc
        return out
    out["floor"] = floor
    if floor is None:
        return out
    settings = floor.dials.get("floor", {})
    ext = Path(path).suffix.lower()
    prose = ext in [str(e).lower() for e in settings.get("prose_ext") or []]
    source = bool(settings.get("code_comments")) and ext in SOURCE_EXT
    text, regions = (new_text(tool, tin) if (prose or source) else (None, None))
    if not (prose or source) or not text or not regions or is_excluded(path, floor, floor.dials,
                                                                         floorscan.project_root(cwd=cwd)):
        out["skip"] = True
        return out
    codes = blocking_floor(floor.dials, floor.rules)
    if source and not prose:
        codes = [c for c in codes if c in COMMENT_CODES]
    out.update(text=text, regions=regions, codes=codes, prose=prose, source=source,
               found=floorscan.possible(text, regions, codes, floor.dials))
    return out


def begin_call(data):
    """Before the guard reads a Bash call: the record watch's snapshot of every watched tree (recordwatch)."""
    if data.get("tool_name") != "Bash":
        return None
    global recordwatch
    if recordwatch is None:
        import recordwatch as watch
        recordwatch = watch
    tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    cmd = tin.get("command") if isinstance(tin.get("command"), str) else ""
    roots = recordwatch.watched_roots(data.get("cwd") if isinstance(data.get("cwd"), str) else None)
    for root in roots:
        recordwatch.begin_call(root, data.get("tool_use_id"), cmd)
    return {"roots": roots}


# The limits and the fallback ---------------------------------------------------

DEADLINE = 16  # seconds of wall time, against the 20 the harness gives the hook in hooks.json
CPU = 6  # seconds of CPU for the check itself
FALLBACK_TIMEOUT = "the guard could not finish reading this command within its limit (%g seconds of CPU, %g of wall time)"
FALLBACK_ERROR = "the guard failed while reading this command (the error is in hook-errors.log in the plainvoice cache)"
FALLBACK_DENY = ("plainvoice refused this command. %s. It %s. Run it as plain, shorter commands or use the pv "
                 "command that does the job.")
FALLBACK_ASK = ("AUTHOR DECISION possibly made by this command. %s. It names pv with waive or approve, so the "
                "guard cannot tell what it would record.")
FALLBACK_NOTICE = ("plainvoice: %s, so it did not check the message floor of this command or links into the "
                   "record. The record watch still reports any change to a piece after the command runs.")
FILE_NOT_RUN = ("plainvoice could not finish the floor check of this %s of %s (%s). The new text holds what the "
                "floor may block (%s) and the check did not run to the end, so the guard cannot let it through. "
                "Write the text again in smaller parts, or take out what the list names.")
VOICE_UNREADABLE = ("plainvoice: the floor check of this %s of %s did not run, because a file of the voice does not "
                    "parse (%s). The author should repair the voice.")
FILE_SCREENED = ("plainvoice: the floor check of this %s of %s did not finish (%s). Its screen found nothing in "
                 "the new text that the floor blocks, so the guard let it through.")
BAD_PATH = ("plainvoice refused this %s. Its file_path holds %s, which no path on disk can hold, so the guard "
            "cannot tell what it would write. Give the path as plain text.")


def _in_tree(path):
    try:
        return ".plainvoice" in os.path.realpath(path).split(os.sep)
    except (OSError, ValueError, TypeError):
        return False


def path_problem(path):
    """What makes a file_path unusable (a NUL byte, a lone surrogate), or None."""
    if "\x00" in path:
        return "a NUL byte"
    try:
        path.encode("utf-8")
    except UnicodeEncodeError as e:
        return "the unpaired surrogate U+%04X" % ord(path[e.start])
    return None


def _limits_text(why):
    if why == "timeout":
        cpu = pvhook.shorter_deadline(CPU) if pvhook is not None else CPU
        wall = pvhook.shorter_deadline(DEADLINE) if pvhook is not None else DEADLINE
        return FALLBACK_TIMEOUT % (cpu, wall)
    return FALLBACK_ERROR


def fallback(data, why):
    """The answer when the full check fails or goes over its limits. Standard library only.

    A Bash command is denied when its text names .plainvoice or it runs
    inside the tree. One that names pv with waive or approve goes to the
    author. Any other is allowed with a note that the check did not finish.
    A Write or Edit is denied when its path cannot be read or is part of a
    piece's audit record, or when the floor screen finds something in the
    new text the check did not get to. Otherwise it is allowed, since the
    screen shows no floor finding is possible.
    """
    head = _limits_text(why)
    head = head[:1].upper() + head[1:]
    tool = data.get("tool_name")
    tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    if tool == "Bash":
        cmd = tin.get("command")
        if not isinstance(cmd, str):
            return None
        cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else ""
        if ".plainvoice" in cmd or (cwd and _in_tree(cwd)):
            what = "names the .plainvoice tree" if ".plainvoice" in cmd else "runs inside the .plainvoice tree"
            return _decision("deny", FALLBACK_DENY % (head, what))
        flat = cmd.lower()
        if ("pv" in flat or "plainvoice" in flat) and ("waive" in flat or "approve" in flat):
            if data.get("permission_mode") == "bypassPermissions":
                return _decision("deny", (FALLBACK_ASK % head) + " " + BYPASS_TAIL)
            failed = _raw_ticket(data, cmd)
            tail = AUTHOR_ONLY_TAIL + (" pv will refuse it, since the guard could not store its ticket (%s)." % failed
                                       if failed else "")
            return _decision("ask", (FALLBACK_ASK % head) + " " + tail)
        text = FALLBACK_NOTICE % (head[:1].lower() + head[1:])
        return {"systemMessage": text, "hookSpecificOutput": {"hookEventName": EVENT, "additionalContext": text}}
    if tool in ("Write", "Edit"):
        path = tin.get("file_path")
        if not isinstance(path, str) or not path:
            return None
        slug = _lexical_slug(path)
        if slug:
            return _decision("deny", PROTECTED_REASON % (tool, path, slug))
        bad = path_problem(path)
        if bad:
            return _decision("deny", BAD_PATH % (tool, bad))
        real = os.path.realpath(os.path.expanduser(path))
        if _protected_here(real):
            return _decision("deny", PROTECTED_REASON % (tool, path, piece_slug(real)))
        return _floor_fallback(data, tool, tin, path, head)
    return None


def _raw_ticket(data, cmd):
    try:
        from plainvoice import consent
        consent.write_ticket(cmd, "raw", None, cwd=data.get("cwd") if isinstance(data.get("cwd"), str) else None,
                             session=data.get("session_id"), tool_use_id=data.get("tool_use_id"))
    except Exception as exc:  # noqa: BLE001
        return "%s: %s" % (type(exc).__name__, exc)
    return None


def _floor_fallback(data, tool, tin, path, head):
    """Deny a Write or Edit the full floor check did not finish when the screen finds a possible hit."""
    if floorscan is None:
        return None
    pre = pvhook.prepared()
    if pre is not None and pre.get("tool") == tool and pre.get("path") == path:
        # The screen ran before the check forked, so nothing is left to compute here.
        if "voice_error" in pre:
            text = VOICE_UNREADABLE % (tool, path, pre["voice_error"])
            return {"systemMessage": text, "hookSpecificOutput": {"hookEventName": EVENT, "additionalContext": text}}
        if pre.get("floor") is None or pre.get("skip"):
            return None
        return _screen_answer(tool, path, head, pre["text"], pre["regions"], pre["found"])
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) and os.path.isdir(data["cwd"]) else None
    try:
        floor = floorscan.load_floor(cwd)
    except (ValueError, OSError) as exc:
        text = VOICE_UNREADABLE % (tool, path, exc)
        return {"systemMessage": text, "hookSpecificOutput": {"hookEventName": EVENT, "additionalContext": text}}
    try:
        if floor is None:
            return None
        floor_dials = floor.dials.get("floor", {})
        ext = Path(path).suffix.lower()
        prose = ext in [str(e).lower() for e in floor_dials.get("prose_ext") or []]
        source = bool(floor_dials.get("code_comments")) and ext in SOURCE_EXT
        if not (prose or source):
            return None
        text, regions = new_text(tool, tin)
        if not text or not regions or is_excluded(path, floor, floor.dials, floorscan.project_root(cwd=cwd)):
            return None
        codes = blocking_floor(floor.dials, floor.rules)
        if source and not prose:
            codes = [c for c in codes if c in COMMENT_CODES]
        found = floorscan.possible(text, regions, codes, floor.dials)
    except Exception as exc:  # noqa: BLE001 (the floor did not run and the answer says so)
        found = ["the floor screen failed too, %s" % type(exc).__name__]
        text, regions = "", []
    return _screen_answer(tool, path, head, text, regions, found)


SHOWN_LINES = 8


def _dash_lines(text, regions, most):
    """The first most line numbers that hold a long dash in the regions, counted in one pass."""
    out, line, at = [], 1, 0
    for a, b in sorted(regions):
        for m in floorscan.RE_DASH.finditer(text, max(a, at), b):
            line += text.count("\n", at, m.start())
            at = m.start()
            if not out or out[-1] != line:
                out.append(line)
                if len(out) >= most:
                    return out
    return out


def _screen_answer(tool, path, head, text, regions, found):
    """The fallback's answer from the screen: deny with each possible hit, or allow with a note."""
    if not found:
        text = FILE_SCREENED % (tool, path, head[:1].lower() + head[1:])
        return {"systemMessage": text, "hookSpecificOutput": {"hookEventName": EVENT, "additionalContext": text}}
    shown = []
    for code in found:
        if code == "F-DASH":
            lines = _dash_lines(text, regions, SHOWN_LINES + 1)
            listed = ", ".join(str(n) for n in lines[:SHOWN_LINES]) + (" and later ones" if len(lines) > SHOWN_LINES
                                                                        else "")
            shown.append("F-DASH, a long dash on line%s %s" % ("" if len(lines) == 1 else "s", listed))
        else:
            shown.append(code)
    return _decision("deny", FILE_NOT_RUN % (tool, path, head[:1].lower() + head[1:], "; ".join(shown)))


def _decision(kind, reason):
    return {"hookSpecificOutput": {"hookEventName": EVENT, "permissionDecision": kind,
                                   "permissionDecisionReason": visible(reason)}}


def _bare_fallback():
    """Answer with the fallback when pvhook itself cannot be imported."""
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        obj = fallback(data, "error") if isinstance(data, dict) else None
        if obj is not None:
            sys.stdout.write(json.dumps(obj))
    except Exception:  # noqa: BLE001
        pass
    sys.exit(0)


def main():
    if floorscan is None:
        raise ImportError("floorscan could not be imported")
    data = pvhook.read_input()
    tool = data.get("tool_name")
    tin = data.get("tool_input") or {}
    if tool not in ("Write", "Edit", "Bash") or not isinstance(tin, dict):
        return
    if tool == "Bash":
        cmd = tin.get("command")
        if isinstance(cmd, str):
            load_bash()
            guard_bash_command(data, cmd)
        return
    path = tin.get("file_path")
    if not isinstance(path, str) or not path:
        return
    bad = path_problem(path)
    slug = _lexical_slug(path)
    if slug:
        deny(PROTECTED_REASON % (tool, path, slug))  # the path as written names the record, whatever it resolves to
        return
    if bad:
        deny(BAD_PATH % (tool, bad))
        return
    slug = protected_piece_file(path)
    if slug:
        # The audit record is guarded with or without a voice.
        deny(PROTECTED_REASON % (tool, path, slug))
        return
    cwd = pvhook.enter_cwd(data)
    pre = pvhook.prepared()
    if pre is not None and pre.get("tool") == tool and pre.get("path") == path:
        if "voice_error" in pre:
            notice(VOICE_UNREADABLE % (tool, path, pre["voice_error"]))
        elif pre.get("floor") is not None:
            guard_file(tool, tin, pre["floor"], cwd, pre)
        return
    try:
        floor = floorscan.load_floor(cwd)
    except (ValueError, OSError) as exc:
        notice(VOICE_UNREADABLE % (tool, path, exc))
        return
    if floor is not None:
        guard_file(tool, tin, floor, cwd)


def _lexical_slug(path):
    """The slug when the path as written, before anything resolves it, is part of a piece's audit record."""
    try:
        return piece_slug(path) if _protected_here(path) else None
    except (ValueError, UnicodeError):
        return None


if __name__ == "__main__":
    if pvhook is None:
        _bare_fallback()
    pvhook.run("floor_guard", main, deadline=DEADLINE, cpu=CPU, started=START, fallback=fallback,
               prepare=prepare)
