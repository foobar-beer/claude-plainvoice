#!/usr/bin/env python3
"""PreToolUse guard for the writing floor and the piece record (Write, Edit and Bash).

What it is for. The guard stops accidents and lazy shortcuts by a model: a
long dash typed into a draft, an attribution line in a commit, a quick
echo into a piece's log, a waiver the model grants itself. It cannot stop
deliberate obfuscation by something with a shell. It does not try to.
The author's own read and the gate stay the real checks.

The floor. When a plainvoice 2 voice resolves, a Write or Edit of a prose
file that would add a block-level floor finding is denied with a reason
that lists each hit. With floor.code_comments on, comments and docstrings of
source files are checked too. With floor.commit_messages on, the message
text of git commit, git tag and git notes add and the title and body of the
gh pr, issue and release commands are checked. Nothing else in the command
is read for the floor. Any internal error there lets the call through.

The piece record. Write and Edit may not touch a piece's audits directory,
its log.jsonl or a waivers.json (piece.is_protected_path), including through
a symlink. In a Bash script that names the .plainvoice tree, or runs from
inside it, every command, loop bodies, pipelines, substitutions and bash -c
bodies included, has to be one the guard trusts (see bashguard): pv, a
builtin that changes no file, a reader whose options are parsed and
checked, a git read, python3 or node code that passes the scan, a copy out
of the tree, or rm, mv, rmdir, touch, chmod, mkdir and sed -i on paths
written out in full outside the tree. Anything else is refused by name, so
a writer nobody listed is refused too. This part fails closed. A script
that names the tree and cannot be read safely is denied. The draft and
brief.json are still edited with Write and Edit. Path words resolve through
symlinks and globs, so a link into a piece is caught even when the command
never spells .plainvoice. Out of scope are commands that change the whole
tree without naming it: git checkout ., git reset --hard, git clean, git
stash pop, rm -rf . and a find from the project root. So are a move, copy,
sync or archive extraction onto the project root. So are patch and git
apply run outside the tree, whose targets sit inside the patch.

The deadline. The whole hook runs under a hard deadline of DEADLINE
seconds, well under the 20 the harness allows (see pvhook). Past it, or on
an internal error, the fallback answers from the raw input. It denies a
Bash command whose text names .plainvoice or that runs inside the tree,
puts one that names pv with waive or approve to the author and allows the
rest. A Write or Edit of a piece's audit record is denied and any other is
allowed. A link into the tree that the command never spells is the one
case the fallback cannot see.

Author decisions. pv waive and pv brief approve, when a command would run
them (bare, by path, as python3 <path>/pv, python3 -m plainvoice.cli or
plainvoice code in python3 -c, also inside bash -c, sh -c, eval, $( ),
backticks, xargs, find -exec and ssh), get an ask so the user decides. In a
session that skips prompts they are denied. A word that only mentions them
is left alone. This runs before the voice resolves, so a broken voice
cannot skip it. Quotes split inside a word are joined the way the shell
joins them, so p"v" wa'ive' still asks. Its stated limits are variable
indirection (a command name built from variables), encoded text such as
base64 piped into a shell and a script written first and run later.
"""

import time

START = time.monotonic()  # the deadline counts from here, before the imports

import fnmatch
import json
import os
import re
import secrets
import shlex
import sys
from pathlib import Path

# A failed import must not let a command through, so the fallback below can still answer.
try:
    import pvhook
except Exception:  # noqa: BLE001
    pvhook = None
try:
    import bashguard
except Exception:  # noqa: BLE001
    bashguard = None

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


def run_floor(text, store, codes, with_voice_rules=True):
    """Block findings of the given floor codes (and blocking sentence rules) over text."""
    from plainvoice.check import check_text
    rules = store.rules()
    only = list(codes)
    use_rules = guard_rules(rules, with_voice_rules)
    if with_voice_rules and sentence_block_rules(rules):
        only.append("V-RULE")
    res = check_text(text, dials=store.dials_override(), rules=use_rules, only=only,
                     habits=None, voice_metrics=None)
    return [f for f in res.findings if f["severity"] == "block"], res.doc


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


def check_comments(src, regions, ext, store, codes):
    """Block hits of the comment codes inside the parts of comments the new text wrote."""
    from plainvoice.check import display_excerpt
    pieces = [p for p in comment_pieces(src, ext) if any(p[0] < b and p[1] > a for a, b in regions)]
    if not pieces:
        return []
    ct = CommentText(src, pieces)
    findings, _ = run_floor(ct.text, store, codes, with_voice_rules=False)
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
_NONCE = secrets.token_hex(8)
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


def is_excluded(target, store, dials, root):
    """True for a path the guard leaves alone: the voice store, any .plainvoice tree, an exempt glob."""
    t = Path(target)
    try:
        t = t.resolve()
    except OSError:
        pass
    if ".plainvoice" in t.parts:
        return True
    try:
        sp = store.path.resolve()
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
    return any(fnmatch.fnmatchcase(c, g) for g in globs for c in cands)


TAIL_PROSE = ("Rewrite each hit and write again. The author set this floor in the voice. "
              "The fix belongs in the text.")


def guard_file(tool, tin, store, cwd):
    from plainvoice.voice import project_root
    path = tin.get("file_path")
    if not isinstance(path, str) or not path:
        return
    dials = store.dials()
    floor = dials.get("floor", {})
    ext = Path(path).suffix.lower()
    prose = ext in [str(e).lower() for e in floor.get("prose_ext") or []]
    source = bool(floor.get("code_comments")) and ext in SOURCE_EXT
    if not (prose or source):
        return
    if is_excluded(path, store, dials, project_root(cwd=cwd)):
        return
    text, regions = new_text(tool, tin)
    if not text or not regions:
        return
    codes = blocking_floor(dials, store.rules())
    if prose:
        findings, _ = run_floor(text, store, codes)
        hits = hits_in_regions(findings, text, regions)
    else:
        hits = check_comments(text, regions, ext, store, [c for c in codes if c in COMMENT_CODES])
    if not hits:
        return
    what = "new text" if tool == "Edit" else "content"
    scope = ("comments and docstrings of the " + what) if source else what
    head = ("plainvoice floor guard denied this %s of %s because the %s has %d block finding%s "
            "(lines count from the start of the %s; voice %s)." % (
                tool, path, scope, len(hits), "" if len(hits) == 1 else "s", what, store.path))
    deny(render_reason(head, hits, TAIL_PROSE))


def guard_bash(tin, store, cwd, msgs=None):
    cmd = tin.get("command")
    if not isinstance(cmd, str):
        return False
    dials = store.dials()
    if not dials.get("floor", {}).get("commit_messages"):
        return False
    msgs = bash_messages(cmd, cwd) if msgs is None else msgs
    if not msgs:
        return False
    codes = blocking_floor(dials, store.rules())
    hits = []
    for label, text in msgs:
        if not text.strip():
            continue
        findings, _ = run_floor(text, store, codes, with_voice_rules=False)
        hits += hits_in_regions(findings, text, [(0, len(text))], label)
    if not hits:
        return False
    head = ("plainvoice floor guard denied this command because its message text has %d block "
            "finding%s (lines count within each message; voice %s)." % (
                len(hits), "" if len(hits) == 1 else "s", store.path))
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
    """The hook's copy of piece.is_protected_path, used only when the library cannot be imported.

    Inside <project>/.plainvoice/pieces/<slug>/ these are protected: anything
    under audits/, the piece's log.jsonl and any waivers.json. It looks only
    at the path, the way the library does.
    """
    parts = Path(os.path.abspath(os.path.expanduser(str(path)))).parts
    for i in range(len(parts) - 3):
        if parts[i] == ".plainvoice" and parts[i + 1] == "pieces":
            rest = parts[i + 3:]
            if rest and (rest[0] in FALLBACK_PROTECTED_NAMES or rest[-1] == "waivers.json"):
                return True
    return False


def is_protected(path):
    """The single audit record rule: the library's, or the hook's copy when the import fails."""
    try:
        from plainvoice.piece import is_protected_path
    except ImportError:
        return _protected_here(path)
    return bool(is_protected_path(path))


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
                    "quoted words are your own. If no one can answer this prompt, the model should stop "
                    "and ask the author to run the command themselves with the ! prefix.")


def min_quote_words():
    try:
        from plainvoice.piece import MIN_QUOTE_WORDS
    except ImportError:
        return 3
    return MIN_QUOTE_WORDS


def quote_note(quote):
    """How a decision's quote reads in the reason, with pv's minimum when it falls short."""
    need = min_quote_words()
    if quote is None:
        return " with no quote. pv refuses it without a quote of at least %d of the author's own words" % need
    if quote.dynamic:
        return " with a quote computed when the command runs (%s)" % quote.text
    n = len(quote.text.split())
    said = " with the author's words \"%s\"" % quote.text
    if n < need:
        said += ". That quote has %d word%s and pv refuses fewer than %d" % (n, "" if n == 1 else "s", need)
    return said


def describe(d):
    """One decision in the words pv prints when it records it."""
    if d.kind == "python":
        return ("AUTHOR DECISION waive or approve through plainvoice code run by python3 -c (%s). pv needs a "
                "quote of at least %d of the author's own words." % (d.note, min_quote_words()))
    if d.kind == "waive":
        target = d.target.text if d.target is not None else "a finding read from its input"
        draft = (" of draft %s" % d.draft.text) if d.draft is not None else ""
        return "AUTHOR DECISION waive %s%s%s." % (target, draft, quote_note(d.quote))
    piece = d.target.text if d.target is not None else "(none named)"
    return "AUTHOR DECISION approve the brief of piece %s%s." % (piece, quote_note(d.quote))


def ask(reason):
    pvhook.emit({"hookSpecificOutput": {"hookEventName": EVENT, "permissionDecision": "ask",
                                        "permissionDecisionReason": visible(reason)}})


def decide_author(data, decisions, unreadable):
    """Ask the user about pv waive and pv brief approve, or deny when no prompt can reach the author."""
    if decisions:
        head = " ".join(describe(d) for d in decisions)
    else:
        head = ("AUTHOR DECISION possibly made by this command. It names pv with waive or approve and could "
                "not be read, so the guard cannot tell what it would record.")
    if data.get("permission_mode") == "bypassPermissions":
        # This mode answers prompts on its own, so a prompt would not reach the author.
        deny("%s Only the author may make this decision. This session skips permission prompts. "
             "Do not run it. Ask the author to run the command themselves with the ! prefix." % head)
    else:
        ask("%s %s" % (head, AUTHOR_ONLY_TAIL))


# Bash -----------------------------------------------------------------------------

MESSAGE_KEYS = ("commit", "tag", "notes", "gh")


def guard_bash_command(data, cmd):
    """The Bash branch. The record guard runs first and fails closed, then the author decisions,
    then the message floor, which needs a voice and fails open."""
    raw_cwd = data.get("cwd")
    cwd = raw_cwd if isinstance(raw_cwd, str) and raw_cwd else os.getcwd()
    reason = bashguard.check(cmd, cwd)
    if reason:
        deny(reason)
        return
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
    if any(k in cmd for k in MESSAGE_KEYS) and len(cmd) <= bashguard.MAX_LEN:
        try:
            # The messages are found first. Only a command that holds one loads the library and the voice,
            # so a read of piece field-notes does not pay for them.
            msgs = bash_messages(cmd, cwd)
            store = pvhook.resolve_voice(pvhook.enter_cwd(data)) if msgs else None
            if store is not None and guard_bash(data.get("tool_input") or {}, store, cwd, msgs):
                return
        except Exception as exc:  # noqa: BLE001 (the message floor fails open; the ask below still runs)
            pvhook.log_error("floor_guard", exc)
    if decisions or unreadable:
        decide_author(data, decisions, unreadable)


# The deadline and the fallback ---------------------------------------------------

DEADLINE = 5  # seconds, against the 20 the harness gives the hook in hooks.json
FALLBACK_TIMEOUT = "the guard could not read this command in %g seconds"
FALLBACK_ERROR = "the guard failed while reading this command (the error is in hook-errors.log in the plainvoice cache)"
FALLBACK_DENY = ("plainvoice refused this command. %s. It %s. Run it as plain, shorter commands or use the pv "
                 "command that does the job.")
FALLBACK_ASK = ("AUTHOR DECISION possibly made by this command. %s. It names pv with waive or approve, so the "
                "guard cannot tell what it would record.")


def _in_tree(path):
    try:
        return ".plainvoice" in os.path.realpath(path).split(os.sep)
    except (OSError, ValueError, TypeError):
        return False


def fallback(data, why):
    """The decision when the full check fails or runs past DEADLINE. Plain string tests only.

    A Bash command is denied when its text names .plainvoice or it runs
    inside the tree. One that names pv with waive or approve goes to the
    author. Any other is allowed. A Write or Edit is denied when it would
    touch a piece's audit record and allowed otherwise.
    """
    secs = pvhook.shorter_deadline(DEADLINE) if pvhook is not None else DEADLINE
    head = FALLBACK_TIMEOUT % secs if why == "timeout" else FALLBACK_ERROR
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
                return _decision("deny", (FALLBACK_ASK % head) + " Only the author may make this decision. This "
                                 "session skips permission prompts. Do not run it. Ask the author to run the "
                                 "command themselves with the ! prefix.")
            return _decision("ask", (FALLBACK_ASK % head) + " " + AUTHOR_ONLY_TAIL)
        return None
    if tool in ("Write", "Edit"):
        path = tin.get("file_path")
        if isinstance(path, str) and path:
            for p in (path, os.path.realpath(os.path.expanduser(path))):
                if _protected_here(p):
                    return _decision("deny", PROTECTED_REASON % (tool, path, piece_slug(p)))
    return None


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
    if bashguard is None:
        raise ImportError("bashguard could not be imported")
    data = pvhook.read_input()
    tool = data.get("tool_name")
    tin = data.get("tool_input") or {}
    if tool not in ("Write", "Edit", "Bash") or not isinstance(tin, dict):
        return
    if tool == "Bash":
        cmd = tin.get("command")
        if isinstance(cmd, str):
            guard_bash_command(data, cmd)
        return
    path = tin.get("file_path")
    slug = protected_piece_file(path) if isinstance(path, str) and path else None
    if slug:
        # The audit record is guarded with or without a voice.
        deny(PROTECTED_REASON % (tool, path, slug))
        return
    cwd = pvhook.enter_cwd(data)
    store = pvhook.resolve_voice(cwd)
    if store is not None:
        guard_file(tool, tin, store, cwd)


if __name__ == "__main__":
    if pvhook is None:
        _bare_fallback()
    pvhook.run("floor_guard", main, deadline=DEADLINE, started=START, fallback=fallback)
