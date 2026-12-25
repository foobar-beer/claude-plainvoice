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
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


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
GIT_COMMIT_VALUE = {"-C", "-c", "-t", "--author", "--date", "--template", "--fixup", "--squash",
                    "--cleanup", "--reuse-message", "--reedit-message", "--pathspec-from-file"}
GIT_SHORT_VALUE = set("CctmF")

GH_TEXT = {
    ("pr", "create"): {"--title": "title", "-t": "title", "--body": "body", "-b": "body",
                       "--body-file": "body-file", "-F": "body-file"},
    ("pr", "edit"): {"--title": "title", "-t": "title", "--body": "body", "-b": "body",
                     "--body-file": "body-file", "-F": "body-file"},
    ("issue", "create"): {"--title": "title", "-t": "title", "--body": "body", "-b": "body",
                          "--body-file": "body-file", "-F": "body-file"},
    ("issue", "comment"): {"--body": "body", "-b": "body", "--body-file": "body-file", "-F": "body-file"},
    ("release", "create"): {"--title": "title", "-t": "title", "--notes": "body", "-n": "body",
                            "--notes-file": "body-file", "-F": "body-file"},
}
GH_VALUE = {"-R", "--repo", "-B", "--base", "-H", "--head", "-l", "--label", "-a", "--assignee",
            "-r", "--reviewer", "-m", "--milestone", "-p", "--project", "-T", "--template",
            "--target", "--recover", "--editor", "--add-label", "--remove-label", "--add-assignee",
            "--remove-assignee", "--add-reviewer", "--remove-reviewer", "--add-project",
            "--remove-project", "--notes-start-tag", "--discussion-category"}


def _is_cmd(word, name):
    return word == name or word.endswith("/" + name)


def git_commit_messages(seg, bodies, written, cwd):
    """The message parts of a git commit in one simple command, as (label, text)."""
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
    if i >= len(seg) or seg[i] != "commit":
        return []
    i += 1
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
            if name in ("--message", "--file", "--trailer"):
                if not eq:
                    val, i = nxt, i + 1
                if val is not None:
                    if name == "--file":
                        val = message_file(val, seg, bodies, written, git_dir)
                        if val is not None:
                            parts.append(("commit message file", val))
                    else:
                        parts.append(("commit trailer" if name == "--trailer" else "commit message",
                                      resolve_value(val, bodies)))
            elif not eq and name in GIT_COMMIT_VALUE:
                i += 1
            i += 1
            continue
        if w.startswith("-") and len(w) > 1:
            k = 1
            while k < len(w):
                c = w[k]
                if c in GIT_SHORT_VALUE:
                    val = w[k + 1:]
                    if not val:
                        val, i = nxt, i + 1
                    if val is not None and c == "m":
                        parts.append(("commit message", resolve_value(val, bodies)))
                    elif val is not None and c == "F":
                        val = message_file(val, seg, bodies, written, git_dir)
                        if val is not None:
                            parts.append(("commit message file", val))
                    break
                k += 1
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
    key = (seg[i + 1], seg[i + 2])
    flags = GH_TEXT.get(key)
    if flags is None:
        return []
    what = {"pr": "PR", "issue": "issue", "release": "release"}[key[0]]
    if key == ("issue", "comment"):
        what = "issue comment"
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
    """Every message text a Bash command would publish through git commit or gh, as (label, text)."""
    lifted, bodies = lift_heredocs(cmd)
    try:
        words = shell_words(lifted)
    except ValueError:
        return []
    segs = segments(words)
    written = files_from_heredocs(segs, bodies)
    out = []
    for seg in segs:
        out += git_commit_messages(seg, bodies, written, cwd)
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


def _protected_here(path):
    """The hook's own copy of the audit record rule, as (protected, slug).

    Inside <project>/.plainvoice/pieces/<slug>/ these are protected: anything
    under audits/, the piece's log.jsonl and any waivers.json.
    """
    p = Path(path)
    try:
        p = p.resolve()
    except OSError:
        pass
    parts = p.parts
    for i in range(len(parts) - 3):
        if parts[i] == ".plainvoice" and parts[i + 1] == "pieces":
            slug, rest = parts[i + 2], parts[i + 3:]
            if rest[0] == "audits" or rest == ("log.jsonl",) or rest[-1] == "waivers.json":
                return True, slug
    return False, None


def protected_piece_file(path):
    """The slug when path is part of a piece's audit record, else None.

    The library's piece.is_protected_path decides once it exists. Until then,
    or if it fails, the hook's own copy of the same rule decides.
    """
    hit, slug = _protected_here(path)
    try:
        from plainvoice.piece import is_protected_path
    except ImportError:
        return slug if hit else None
    try:
        lib = bool(is_protected_path(path))
    except Exception:
        return slug if hit else None
    if not lib:
        return None
    return slug or "unknown"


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


def author_decisions(cmd):
    """What a Bash command would waive or approve through pv, one description per decision."""
    lifted, bodies = lift_heredocs(cmd)
    try:
        words = shell_words(lifted)
    except ValueError:
        # Unbalanced quotes: fall back to a plain word test so the decision still reaches the author.
        if re.search(r"(?:^|[\s/;&|(])pv\s+(?:waive|brief\s+approve)\b", cmd):
            return ["a pv waive or pv brief approve command that could not be parsed"]
        return []
    out = []
    for seg in segments(words):
        args = _pv_args(seg)
        if not args:
            continue
        pos = _positionals(args)
        quote = _opt(args, "--quote")
        said = (' with the quote "%s"' % resolve_value(quote, bodies)) if quote else " with no quote"
        if pos[:1] == ["waive"]:
            fid = pos[1] if len(pos) > 1 else None
            draft = _opt(args, "--draft")
            out.append("waive finding %s%s%s" % (fid or "(none named)",
                                                 (" of draft %s" % draft) if draft else "", said))
        elif pos[:2] == ["brief", "approve"]:
            out.append("approve the brief of piece %s%s" % (_opt(args, "--piece") or "(none named)", said))
    return out


def ask(reason):
    pvhook.emit({"hookSpecificOutput": {"hookEventName": EVENT, "permissionDecision": "ask",
                                        "permissionDecisionReason": reason}})


def guard_author_decisions(data, cmd):
    """Ask the user about pv waive and pv brief approve. True when a decision was emitted."""
    found = author_decisions(cmd)
    if not found:
        return False
    head = "plainvoice: this command would %s." % "; and would ".join(found)
    if data.get("permission_mode") == "bypassPermissions":
        # This mode answers prompts on its own, so a prompt would not reach the author.
        deny("%s Only the author may make this decision. This session skips permission prompts. "
             "Do not run it. Ask the author to run the command themselves with the ! prefix." % head)
    else:
        ask("%s %s" % (head, AUTHOR_ONLY_TAIL))
    return True


def main():
    data = pvhook.read_input()
    tool = data.get("tool_name")
    tin = data.get("tool_input") or {}
    if tool not in ("Write", "Edit", "Bash") or not isinstance(tin, dict):
        return
    if tool == "Bash":
        cmd = tin.get("command")
        # Cheap exit for the many commands that cannot publish a message or run pv.
        if not isinstance(cmd, str) or not any(k in cmd for k in ("commit", "gh", "pv")):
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
