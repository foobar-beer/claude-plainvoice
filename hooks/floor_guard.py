#!/usr/bin/env python3
"""PreToolUse guard for the writing floor (Write, Edit and Bash).

It acts only when a plainvoice 2 voice resolves. A Write or Edit of a prose
file that would add a block-level floor finding is denied with a reason that
lists each hit. With floor.code_comments on, comments and docstrings of
source files are checked too. With floor.commit_messages on, the message of a
git commit and the title and body of a few gh commands are checked. Nothing
else in a Bash command is read. Any internal error lets the call through.
"""

import fnmatch
import os
import re
import shlex
from pathlib import Path

import pvhook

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
_PLACEHOLDER = "__PVHEREDOC%d__"
_PLACE_RE = re.compile(r"__PVHEREDOC(\d+)__")
_SUBST_CAT = re.compile(r"\$\(\s*cat\s+<<-?\s*__PVHEREDOC(\d+)__\s*\)")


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
    value = _SUBST_CAT.sub(lambda m: bodies[int(m.group(1))], value)
    return _PLACE_RE.sub(lambda m: bodies[int(m.group(1))], value)


def stdin_of(seg, bodies):
    """What a simple command reads on stdin from a heredoc or a here-string, or None."""
    for i, w in enumerate(seg[:-1]):
        if w == "<<":
            m = _PLACE_RE.fullmatch(seg[i + 1])
            if m:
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
    while i < len(seg) and re.fullmatch(r"[A-Za-z_]\w*=.*", seg[i], re.S):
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
    while i < len(seg) and re.fullmatch(r"[A-Za-z_]\w*=.*", seg[i], re.S):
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

def deny(reason):
    pvhook.emit({"hookSpecificOutput": {"hookEventName": EVENT, "permissionDecision": "deny",
                                        "permissionDecisionReason": reason}})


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


def guard_bash(tin, store, cwd):
    cmd = tin.get("command")
    if not isinstance(cmd, str):
        return False
    dials = store.dials()
    if not dials.get("floor", {}).get("commit_messages"):
        return False
    msgs = bash_messages(cmd, cwd)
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
    """The slug when path is part of a piece's audit record, else None."""
    return piece_slug(path) if is_protected(path) else None


# Decisions only the author makes --------------------------------------------

WRAPPERS = {"env", "command", "exec", "time", "nohup", "nice", "sudo"}
AUTHOR_ONLY_TAIL = ("Only the author may make this decision. Approve it only if you are the author and the "
                    "quoted words are your own. If no one can answer this prompt, the model should stop "
                    "and ask the author to run the command themselves with the ! prefix.")


def _pv_args(seg):
    """The arguments after pv when a simple command runs pv, else None."""
    i = 0
    while i < len(seg):
        w = seg[i]
        if re.fullmatch(r"[A-Za-z_]\w*=.*", w, re.S) or w in WRAPPERS or (i and seg[0] in WRAPPERS
                                                                          and w.startswith("-")):
            i += 1
            continue
        break
    if i < len(seg) and re.fullmatch(r"(?:.*/)?python3?(?:\.\d+)?", seg[i]):
        i += 1
    if i < len(seg) and _is_cmd(seg[i], "pv"):
        return seg[i + 1:]
    return None


PV_VALUE_OPTS = ("--quote", "--draft", "--piece", "--voice")


def _positionals(args):
    """Arguments that are neither options nor the value of a known pv option."""
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
            continue
        if a in PV_VALUE_OPTS:
            skip = True
            continue
        if not a.startswith("-"):
            out.append(a)
    return out


def _opt(args, name):
    for k, a in enumerate(args):
        if a == name and k + 1 < len(args):
            return args[k + 1]
        if a.startswith(name + "="):
            return a[len(name) + 1:]
    return None


_NESTED_PV = re.compile(r"(?:^|(?<=[\s;&|()<>=]))(?:\S*/)?pv\s+(waive|brief\s+approve)\b")


def nested_decisions(cmd):
    """pv waive and pv brief approve anywhere in a command, quotes stripped, as (kind, snippet).

    Quotes, backslashes, backticks and $( are taken out first, so a call
    inside bash -c, sh -c, eval, xargs or a command substitution is found the
    same as a bare one.
    """
    flat = re.sub(r"[\"'\\`]", " ", cmd.replace("$(", " ( "))
    out = []
    for m in _NESTED_PV.finditer(flat):
        end = re.search(r"[;&|)\n]", flat[m.end():])
        snippet = " ".join(flat[m.start():m.end() + (end.start() if end else len(flat))].split())
        out.append(("waive" if m.group(1) == "waive" else "approve", snippet[:160]))
    return out


def author_decisions(cmd):
    """What a Bash command would waive or approve through pv, one description per decision.

    A pv call the shell parse finds directly is described from its
    arguments. A search of the whole command with quotes stripped catches the
    calls nested in another command, which are described by their text.
    """
    nested = nested_decisions(cmd)
    lifted, bodies = lift_heredocs(cmd)
    try:
        words = shell_words(lifted)
    except ValueError:
        words = None
    out, direct = [], {"waive": 0, "approve": 0}
    for seg in segments(words or []):
        args = _pv_args(seg)
        if not args:
            continue
        pos = _positionals(args)
        if pos[:1] == ["waive"]:
            direct["waive"] += 1
        elif pos[:2] == ["brief", "approve"]:
            direct["approve"] += 1
    whole = " ".join(cmd.split())
    whole = whole if len(whole) <= 300 else whole[:297] + "..."
    for kind in ("waive", "approve"):
        found = [s for k, s in nested if k == kind]
        if len(found) > direct[kind]:
            # Some call of this kind is nested. Its arguments can come from a pipe or a
            # variable, so the author is shown the whole command.
            what = "waive a finding" if kind == "waive" else "approve a brief"
            out.append("%s through a pv call nested in the command, which reads in full [%s]. pv needs a "
                       "quote of at least %d of the author's own words" % (what, whole, min_quote_words()))
    for seg in segments(words or []):
        args = _pv_args(seg)
        if not args:
            continue
        pos = _positionals(args)
        quote = _opt(args, "--quote")
        said = quote_note(resolve_value(quote, bodies) if quote is not None else None)
        if pos[:1] == ["waive"]:
            fid = pos[1] if len(pos) > 1 else None
            draft = _opt(args, "--draft")
            out.append("waive %s%s%s" % (fid or "a finding it does not name",
                                         (" of draft %s" % draft) if draft else "", said))
        elif pos[:2] == ["brief", "approve"]:
            out.append("approve the brief of piece %s%s" % (_opt(args, "--piece") or "(none named)", said))
    return out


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
    n = len(quote.split())
    said = " with the author's words \"%s\"" % quote
    if n < need:
        said += ". That quote has %d word%s and pv refuses fewer than %d" % (n, "" if n == 1 else "s", need)
    return said


def ask(reason):
    pvhook.emit({"hookSpecificOutput": {"hookEventName": EVENT, "permissionDecision": "ask",
                                        "permissionDecisionReason": reason}})


def guard_author_decisions(data, cmd):
    """Ask the user about pv waive and pv brief approve. True when a decision was emitted."""
    found = author_decisions(cmd)
    if not found:
        return False
    # The same words pv prints on the first line when it records the decision.
    head = " ".join("AUTHOR DECISION %s." % f for f in found)
    if data.get("permission_mode") == "bypassPermissions":
        # This mode answers prompts on its own, so a prompt would not reach the author.
        deny("%s Only the author may make this decision. This session skips permission prompts. "
             "Do not run it. Ask the author to run the command themselves with the ! prefix." % head)
    else:
        ask("%s %s" % (head, AUTHOR_ONLY_TAIL))
    return True


# The audit record from Bash ---------------------------------------------------

READ_ONLY = {"cat", "less", "head", "tail", "ls", "grep", "rg", "wc", "sha256sum", "stat", "diff", "jq"}
NAVIGATE = {"cd", "pushd"}
REDIRECTS = {">", ">>", ">|", "&>", "&>>", "<>"}
_PATHLIKE = re.compile(r"[^\s'\"`<>|;&()=,]+")
RECORD_NAMES = ("audits", "log.jsonl", "waivers.json")

BASH_RECORD_REASON = ("plainvoice refused this command. It names %s, part of the audit record of piece %s, "
                      "outside a pv command or a read-only command (%s). These files are written only by "
                      "pv audit ingest, pv waive and pv external run. Read them with a read-only command "
                      "and change them through pv.")


def record_mentions(text, cwd):
    """Protected audit record paths named in a piece of command text, as (path, slug)."""
    out = []
    for m in _PATHLIKE.finditer(text):
        cand = m.group(0)
        if not any(n in cand for n in RECORD_NAMES):
            continue
        p = Path(cand).expanduser()
        p = p if p.is_absolute() else Path(cwd) / p
        if is_protected(str(p)):
            out.append((cand, piece_slug(str(p))))
    return out


def _command_at(seg):
    """(index of the command word, its base name) after env assignments and wrappers."""
    i = 0
    while i < len(seg) and (re.fullmatch(r"[A-Za-z_]\w*=.*", seg[i], re.S) or seg[i] in WRAPPERS
                            or (i and seg[0] in WRAPPERS and seg[i].startswith("-"))):
        i += 1
    if i >= len(seg):
        return i, None
    return i, seg[i].rsplit("/", 1)[-1]


def _may_name_record(seg, k):
    """True when word k of a simple command may name the audit record: pv, a read-only command, cd."""
    w = seg[k]
    if k and seg[k - 1] in REDIRECTS:
        return False
    if _pv_args(seg) is not None:
        return True
    if "$(" in w or "`" in w:
        return False
    i, name = _command_at(seg)
    if name in READ_ONLY or name in NAVIGATE:
        return k > i
    if name and re.fullmatch(r"python3?(?:\.\d+)?", name) and seg[i + 1:i + 3] == ["-m", "json.tool"]:
        # json.tool writes to its second positional, so only the first may name the record.
        rest = [j for j in range(i + 3, len(seg)) if not seg[j].startswith("-")]
        return bool(rest) and k == rest[0]
    return False


def guard_bash_record(cmd, cwd):
    """Deny a command that names the audit record outside pv and read-only commands. True when denied."""
    lifted, bodies = lift_heredocs(cmd)
    try:
        words = shell_words(lifted)
    except ValueError:
        words = None
    if words is None:
        found = record_mentions(cmd, cwd)
        if found:
            deny(BASH_RECORD_REASON % (found[0][0], found[0][1], "the command could not be parsed"))
            return True
        return False
    here = cwd
    for seg in segments(words):
        i, name = _command_at(seg)
        is_pv = _pv_args(seg) is not None
        for k, w in enumerate(seg):
            texts = [w]
            for m in _PLACE_RE.finditer(w):
                texts.append(bodies[int(m.group(1))])
            for t_no, t in enumerate(texts):
                for path, slug in record_mentions(t, here):
                    # Text inside a heredoc counts as allowed only when pv consumes it.
                    ok = is_pv if t_no else _may_name_record(seg, k)
                    if not ok:
                        deny(BASH_RECORD_REASON % (path, slug, name or "no command"))
                        return True
        if name in NAVIGATE and i + 1 < len(seg):
            target = Path(seg[i + 1]).expanduser()
            here = str(target if target.is_absolute() else Path(here) / target)
    return False


def main():
    data = pvhook.read_input()
    tool = data.get("tool_name")
    tin = data.get("tool_input") or {}
    if tool not in ("Write", "Edit", "Bash") or not isinstance(tin, dict):
        return
    if tool == "Bash":
        cmd = tin.get("command")
        if not isinstance(cmd, str):
            return
        # Cheap exit for the many commands that cannot publish a message, run pv or touch the record.
        keys = ("commit", "tag", "notes", "gh", "pv", ".plainvoice") + RECORD_NAMES
        if not any(k in cmd for k in keys) and ".plainvoice" not in str(data.get("cwd") or ""):
            return
        if guard_bash_record(cmd, pvhook.enter_cwd(data)):
            return
    else:
        path = tin.get("file_path")
        slug = protected_piece_file(path) if isinstance(path, str) and path else None
        if slug:
            # The audit record is guarded with or without a voice.
            deny(PROTECTED_REASON % (tool, path, slug))
            return
    cwd = pvhook.enter_cwd(data)
    store = pvhook.resolve_voice(cwd)
    if tool == "Bash":
        if store is not None and guard_bash(tin, store, cwd):
            return
        if "pv" in cmd:
            guard_author_decisions(data, cmd)
    elif store is not None:
        guard_file(tool, tin, store, cwd)


if __name__ == "__main__":
    pvhook.run("floor_guard", main)
