"""What a Bash command does to a plainvoice piece and which author decisions it makes.

Two readings of one command, both built on shellparse:

record_check decides whether a command that touches the .plainvoice tree
may run. A command may read a piece with pv or a read-only command. Anything
else that names a path at or under .plainvoice/pieces/<slug>, the pieces
directory or .plainvoice itself is refused. So is a command the reader
cannot read safely. It fails closed.

author_decisions finds the pv waive and pv brief approve calls a command
would actually run. It looks only at command position, so a word that only
mentions them (a grep pattern, an echo argument, a commit message, a heredoc
going to a file) is not a call.
"""

import glob
import itertools
import os
import re

import shellparse
from shellparse import ParseError

MAX_LEN = 100000

SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "mksh", "ash"}
CODE_RUNNERS = {"perl", "ruby", "node", "php", "deno", "bun"}
NAVIGATE = {"cd", "pushd", "popd"}
# Commands whose arguments are never paths they write. Only their redirects matter.
PURE = {"echo", "printf", "true", "false", "pwd", "test", "[", "sleep", "date", "exit", "export", "unset",
        "set", "which", "type", "whoami", "hostname", "basename", "dirname", "realpath", "readlink", ":"}
READERS = {"cat", "less", "more", "head", "tail", "ls", "grep", "egrep", "fgrep", "rg", "wc", "sha256sum",
           "sha1sum", "md5sum", "stat", "diff", "cmp", "jq", "file", "nl", "du"}
AWKS = {"awk", "gawk", "mawk", "nawk"}
# Commands that write or remove the paths they are given.
WRITERS = {"rm", "rmdir", "mv", "cp", "tee", "truncate", "chmod", "chown", "ln", "rsync", "tar", "unzip", "sed",
           "dd", "install", "touch", "mkdir", "shred", "patch", "git"}
FIND_WRITES = {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}
GIT_READ = {"log", "show", "diff", "status", "add", "blame", "ls-files"}
GIT_GLOBAL_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"}
OUTPUT_OPS = {">", ">>", ">|", "&>", "&>>", "<>", ">&"}
KEYWORDS = {"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "!", "{", "}", "time", "case",
            "esac", "[[", "]]", "coproc"}
WRAPPERS = {
    "env": {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"},
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-U", "--user", "--group", "--chdir"},
    "nice": {"-n", "--adjustment"},
    "ionice": {"-c", "-n", "-p", "-t"},
    "nohup": set(), "time": set(), "command": set(), "exec": {"-a"}, "builtin": set(),
    "stdbuf": {"-i", "-o", "-e"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "xargs": {"-I", "-L", "-n", "-P", "-s", "-d", "-E", "-a", "--arg-file", "--delimiter", "--max-args",
              "--max-procs", "--max-lines", "--replace", "--eof"},
}
WRAPPER_POSITIONALS = {"timeout": 1}
PY_VALUE_OPTS = {"-W", "-X", "--check-hash-based-pycs"}
SSH_VALUE_OPTS = {"-p", "-i", "-l", "-o", "-F", "-J", "-L", "-R", "-D", "-b", "-c", "-e", "-m", "-O", "-Q",
                  "-S", "-W", "-w", "-E", "-B", "-I"}
PV_VALUE_OPTS = {"--quote", "--draft", "--piece", "--voice", "--lines", "--only", "--out", "--key"}

UNSAFE = ("plainvoice refused this command. It touches a plainvoice piece and could not be read safely "
          "(%s). Run it as plain commands the guard can read, or use the pv command that does the job.")
RECORD = ("plainvoice refused this command. It names %s, which is %s, %s. Inside "
          ".plainvoice/pieces only pv and read-only commands may name a path. pv audit ingest, pv waive "
          "and pv external run write the audit record, so it shows what the instruments and the author "
          "did. Read it with a read-only command and change it through pv. The draft and brief.json are "
          "edited with the Write and Edit tools.")


# Paths ----------------------------------------------------------------------

def _parts(real):
    return real.split(os.sep)


def protected_where(real):
    """What a resolved path is inside the .plainvoice tree, when Bash may not write it, else None.

    Protected are .plainvoice itself, .plainvoice/pieces and everything at or
    under .plainvoice/pieces/<slug>.
    """
    parts = _parts(real)
    for i, p in enumerate(parts):
        if p != ".plainvoice":
            continue
        rest = parts[i + 1:]
        if not rest:
            return "the .plainvoice directory of every piece"
        if rest == ["pieces"]:
            return "the directory of every piece"
        if rest[0] == "pieces" and len(rest) >= 2 and rest[1]:
            return "inside piece %s" % rest[1]
    return None


def under_plainvoice(real):
    return ".plainvoice" in _parts(real)


def resolve(text, base):
    """The resolved absolute path a path word names, or None when it cannot be known.

    A word with a glob character names the directory it sits in. Symlinks
    resolve with realpath, as far as they exist.
    """
    t = os.path.expanduser(text) if text.startswith("~") else text
    if t.startswith("~"):
        return None
    if not os.path.isabs(t):
        if base is None:
            return None
        t = os.path.join(base, t)
    cut = min((t.find(c) for c in "*?[{" if c in t), default=-1)
    if cut >= 0:
        t = t[:cut].rsplit(os.sep, 1)[0] or os.sep
    return os.path.realpath(t)


class Mention:
    __slots__ = ("text", "where", "real")

    def __init__(self, text, where, real):
        self.text, self.where, self.real = text, where, real


_DELIMS = re.compile(r"[=,:;'\"()]+")


def mentions_in(word, base):
    """Protected paths a word names. A word that may name one but cannot be resolved counts too.

    Besides the whole word, the guard reads the value of an option, the text
    after an attached short option and each part of a word split at = , : ;
    quotes and parens, so of=PATH and open('PATH') count as naming PATH.
    """
    t = word.text
    if t.startswith("-") and len(t) > 1:
        cands = []
        if "=" in t:
            cands.append(t.split("=", 1)[1])
        if not t.startswith("--") and len(t) > 2 and ".plainvoice" in t:
            cands.append(t[2:])
    else:
        cands = [t]
    if ".plainvoice" in t:
        cands.extend(p.strip() for p in _DELIMS.split(t) if ".plainvoice" in p)
    out = []
    for c in cands:
        if not c:
            continue
        if word.dynamic and ".plainvoice" in c:
            out.append(Mention(c, "a path the guard cannot resolve", None))
            continue
        real = resolve(c, base)
        if real is None:
            if ".plainvoice" in c:
                out.append(Mention(c, "a path the guard cannot resolve", None))
            continue
        where = protected_where(real)
        if where:
            out.append(Mention(c, where, real))
        elif any(ch in c for ch in "*?[{"):
            hit = glob_hit(c, base)
            if hit:
                out.append(Mention(c, hit, real))
    return out


GLOB_CAP = 5000
_BRACES = re.compile(r"\{[^{}]*\}")


def glob_hit(text, base):
    """What a glob would reach inside the protected tree, else None.

    The shell expands the glob against the real directory, so the guard does
    too, with a brace group widened to * and at most GLOB_CAP matches read.
    That catches a pattern such as .plainvoic? that never spells the name.
    """
    t = os.path.expanduser(text) if text.startswith("~") else text
    if t.startswith("~") or (not os.path.isabs(t) and base is None):
        return None
    pattern = _BRACES.sub("*", t if os.path.isabs(t) else os.path.join(base, t))
    for m in itertools.islice(glob.iglob(pattern), GLOB_CAP):
        where = protected_where(os.path.realpath(m))
        if where:
            return where
    return None


def unresolved_relative(word, base):
    """True when base is unknown and the word is a relative path argument."""
    t = word.text
    return base is None and t and not t.startswith("-") and not os.path.isabs(os.path.expanduser(t))


# Commands -----------------------------------------------------------------------

def is_assignment(text):
    name, eq, _ = text.partition("=")
    return bool(eq) and bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name))


def command_at(words):
    """(index of the command word, its base name, wrappers passed) after assignments, keywords and wrappers."""
    i, via = 0, []
    while i < len(words):
        t = words[i].text
        if is_assignment(t) or t in KEYWORDS:
            i += 1
            continue
        name = os.path.basename(t)
        if name in WRAPPERS and not words[i].dynamic:
            start = i
            i += 1
            vals = WRAPPERS[name]
            left = WRAPPER_POSITIONALS.get(name, 0)
            while i < len(words):
                t2 = words[i].text
                if name == "env" and is_assignment(t2):
                    i += 1
                    continue
                if t2 == "--":
                    i += 1
                    break
                if t2.startswith("-") and t2 != "-":
                    i += 2 if t2 in vals else 1
                    continue
                if left:
                    left -= 1
                    i += 1
                    continue
                break
            via.append((name, start, i))
            continue
        return i, name, via
    return i, None, via


def _short_has(word, letter):
    t = word.text
    return t.startswith("-") and not t.startswith("--") and letter in t[1:]


def nested(simple, depth):
    """Scripts a simple command runs besides itself, as lists of Simple.

    These are its substitutions, the bodies of bash -c, sh -c, eval, ssh,
    su -c, watch and env -S, a shell's stdin heredoc or here-string and the
    command after find -exec. The command after xargs is read in place,
    since command_at looks through xargs as a wrapper.
    """
    out = list(simple.subs)
    for w in simple.words:
        out.extend(w.subs)
    for _, w in simple.redirects:
        if w is not None:
            out.extend(w.subs)
    words = simple.words
    i, name, via = command_at(words)
    for wname, start, end in via:
        if wname == "env":
            for k in range(start + 1, end - 1):
                if words[k].text in ("-S", "--split-string"):
                    out.append(shellparse.parse(words[k + 1].text, depth + 1))
    if name is None:
        return out
    args = words[i + 1:]
    if name in SHELLS:
        body = None
        k = 0
        while k < len(args) and args[k].text.startswith("-"):
            if _short_has(args[k], "c") or args[k].text == "--command":
                body = args[k + 1].text if k + 1 < len(args) else None
                break
            k += 1
        if body is not None:
            out.append(shellparse.parse(body, depth + 1))
        elif k >= len(args):
            for text, _ in simple.heredocs:
                out.append(shellparse.parse(text, depth + 1))
            for op, w in simple.redirects:
                if op == "<<<":
                    out.append(shellparse.parse(w.text, depth + 1))
    elif name == "eval":
        out.append(shellparse.parse(" ".join(w.text for w in args), depth + 1))
    elif name in ("su", "watch"):
        k = 0
        while k < len(args) and args[k].text.startswith("-"):
            if name == "su" and args[k].text in ("-c", "--command"):
                out.append(shellparse.parse(args[k + 1].text if k + 1 < len(args) else "", depth + 1))
                break
            k += 2 if (name == "watch" and args[k].text in ("-n", "-d", "--interval")) else 1
        else:
            if name == "watch":
                out.append(shellparse.parse(" ".join(w.text for w in args[k:]), depth + 1))
    elif name == "ssh":
        k = 0
        while k < len(args) and args[k].text.startswith("-"):
            k += 2 if args[k].text in SSH_VALUE_OPTS else 1
        if k + 1 < len(args):
            out.append(shellparse.parse(" ".join(w.text for w in args[k + 1:]), depth + 1))
    elif name == "find":
        for k, w in enumerate(args):
            if w.text in ("-exec", "-execdir", "-ok", "-okdir"):
                end = next((j for j in range(k + 1, len(args)) if args[j].text in (";", "+")), len(args))
                sim = shellparse.Simple()
                sim.words = args[k + 1:end]
                out.append([sim])
    return out


def walk(script, depth=0):
    """Every simple command of a script and of the scripts it runs, outermost first."""
    for simple in script:
        yield simple, depth
        for sub in nested(simple, depth):
            yield from walk(sub, depth + 1)


# The record guard -------------------------------------------------------------

def touches_tree(cmd, cwd):
    """The cheap test: the raw command names .plainvoice, or it runs from inside the .plainvoice tree."""
    if ".plainvoice" in cmd:
        return True
    try:
        return under_plainvoice(os.path.realpath(cwd))
    except (OSError, ValueError, TypeError):
        return False


class Refusal(Exception):
    """A command names a protected path in a way only pv may."""


class Unsafe(Exception):
    """A command touches the tree and the guard cannot read it safely."""


def record_check(cmd, cwd):
    """The deny reason for a command that touches a piece in a way pv does not, else None.

    For a command that names .plainvoice or runs from inside the tree. It
    never raises: anything it cannot read is a refusal.
    """
    if len(cmd) > MAX_LEN:
        return UNSAFE % ("it is longer than %d characters" % MAX_LEN)
    try:
        script = shellparse.parse(cmd)
        base = os.path.realpath(cwd) if cwd else None
        st = _State(base)
        st.mentioned = True  # the cheap test already found the tree
        _check_script(script, st, 0)
    except (Refusal, Unsafe) as e:
        return str(e)
    except ParseError as e:
        return UNSAFE % ("it does not parse: %s" % e)
    except Exception as e:  # noqa: BLE001 (fail closed on anything the analysis did not expect)
        return UNSAFE % ("the guard hit %s" % type(e).__name__)
    return None


def symlink_check(cmd, cwd):
    """For a command that never names .plainvoice: the refusal when one of its paths leads into a
    piece through a symlink, else None. Anything it cannot read lets the command through."""
    if len(cmd) > MAX_LEN:
        return None
    try:
        script = shellparse.parse(cmd)
        _check_script(script, _State(os.path.realpath(cwd) if cwd else None), 0)
    except Refusal as e:
        return str(e)
    except Exception:  # noqa: BLE001 (outside the tree the guard fails open)
        return None
    return None


class _State:
    def __init__(self, base):
        self.base = base
        self.mentioned = False
        self.risky = None


def _check_script(script, st, depth):
    """Raises Refusal or Unsafe for the first command that may not run."""
    for simple in script:
        reason = _check_simple(simple, st, depth)
        if reason:
            raise (Unsafe if reason.startswith(UNSAFE[:40]) else Refusal)(reason)
    if st.mentioned and st.risky:
        raise Unsafe(UNSAFE % st.risky)


def _check_simple(simple, st, depth):
    """The refusal for one simple command, else None. env -C and sudo -D move only this command."""
    _, name, via = command_at(simple.words)
    if not via:
        return _check_one(simple, st, depth)
    saved = st.base
    st.base = _wrapper_chdir(simple.words, via, st.base)
    try:
        return _check_one(simple, st, depth)
    finally:
        if name not in NAVIGATE:
            st.base = saved


def _check_one(simple, st, depth):
    words = simple.words
    i, name, via = command_at(words)
    for sub in nested(simple, depth):
        inner = _State(st.base)
        _check_script(sub, inner, depth + 1)
        st.mentioned = st.mentioned or inner.mentioned
        st.risky = st.risky or inner.risky
    for op, w in simple.redirects:
        if w is None or op in ("<<", "<<-", "<<<", "<", "<&"):
            continue
        if op == ">&" and (w.text.isdigit() or w.text == "-"):
            continue
        ms = mentions_in(w, st.base)
        if ms:
            return RECORD % (ms[0].text, ms[0].where, "as the target of a redirect")
        if op in OUTPUT_OPS and unresolved_relative(w, st.base):
            return UNSAFE % "a redirect writes to a relative path after a cd the guard cannot follow"
    if name is None:
        return None
    if name in NAVIGATE:
        _navigate(st, name, words[i + 1:])
        return None
    runs_code = name in CODE_RUNNERS or name in SHELLS or bool(re.fullmatch(r"python[0-9.]*", name))
    if runs_code and not _is_pv(words, i) and not _json_tool(words, i):
        reason = _code_check(name, simple, words, i, st)
        if reason:
            return reason
    if (any(n == "xargs" for n, _, _ in via) or name == "parallel") and not _reads_only(name, words, i):
        st.risky = st.risky or "it pipes names into %s through xargs" % name
    if name in PURE or name in READERS or _is_pv(words, i):
        # Their arguments are never written, so there is nothing to resolve.
        return None
    found, unknown = [], False
    text_args = _message_text(name, words, i)
    for k in range(i, len(words)):
        if k == i and "/" not in words[k].text:
            continue  # a bare command name is looked up on PATH, not in the directory
        if k in text_args:
            continue
        ms = mentions_in(words[k], st.base)
        if ms:
            found.append((k, ms))
        elif k > i and unresolved_relative(words[k], st.base):
            unknown = True
    if name == "ln":
        for w in words[i + 1:]:
            real = resolve(w.text, st.base) if not w.text.startswith("-") else None
            if (real and under_plainvoice(real)) or (real is None and ".plainvoice" in w.text):
                return RECORD % (w.text, "inside the .plainvoice tree", "as a link made by ln")
    if not found:
        if unknown and name not in PURE and name not in READERS and not _is_pv(words, i):
            return UNSAFE % "a relative path follows a cd the guard cannot follow"
        if name in WRITERS and any(_has_variable(w) for w in words[i + 1:]):
            st.risky = st.risky or "%s writes to a path held in a variable" % name
        return None
    st.mentioned = True
    if found[0][0] == i:
        return RECORD % (found[0][1][0].text, found[0][1][0].where, "as the command to run")
    verdict = _allowed(name, words, i, found, st.base)
    if verdict is True:
        return None
    k, ms = found[0] if verdict is False else verdict
    return RECORD % (ms[0].text, ms[0].where, "as an argument of " + name)


CHDIR_OPTS = {"env": ("-C", "--chdir"), "sudo": ("-D", "--chdir")}


def _wrapper_chdir(words, via, base):
    """The directory a command runs in after env -C or sudo -D in front of it.

    It applies to this command only, so the caller passes it on for this
    command alone. A value the guard cannot know leaves the directory unknown.
    """
    for wname, start, end in via:
        opts = CHDIR_OPTS.get(wname)
        if not opts:
            continue
        for k in range(start + 1, end):
            t = words[k].text
            val = None
            if t in opts and k + 1 < end:
                val = words[k + 1]
            elif t.startswith("--chdir="):
                val = shellparse.Word()
                val.text, val.dynamic = t[len("--chdir="):], words[k].dynamic
            if val is not None:
                base = None if val.dynamic else resolve(val.text, base)
    return base


def _has_variable(word):
    return word.dynamic and "$" in word.text and not word.subs


GIT_TEXT_OPTS = {"-m", "--message", "--trailer"}
GH_TEXT_OPTS = {"-t", "--title", "-b", "--body", "--notes", "-n"}


def _message_text(name, words, i):
    """Indexes of words that are message text for git or gh, never a path."""
    opts = GIT_TEXT_OPTS if name == "git" else GH_TEXT_OPTS if name == "gh" else None
    out = set()
    if not opts:
        return out
    for k in range(i + 1, len(words)):
        t = words[k].text
        if t in opts:
            out.add(k + 1)
        elif "=" in t and t.split("=", 1)[0] in opts:
            out.add(k)
        elif name == "git" and t.startswith("-m") and not t.startswith("--") and len(t) > 2:
            out.add(k)
    return out


def _reads_only(name, words, i):
    if _is_pv(words, i) or name in PURE or name in READERS or name in ("sort", "uniq"):
        return True
    return name == "find" and not any(w.text in FIND_WRITES for w in words[i + 1:])


def _code_check(name, simple, words, i, st):
    """The refusal for code an interpreter runs that may touch the tree, else None.

    The guard cannot read code. It refuses code that names .plainvoice and
    code run from inside the tree. Code read from a pipe is marked as risky.
    The body of bash -c and sh -c is shell and is read as such elsewhere.
    """
    shell = name in SHELLS
    has_c = any(_short_has(w, "c") or w.text == "--command" for w in words[i + 1:i + 2]) if shell else False
    if shell and has_c:
        return None
    texts = [w.text for w in words[i + 1:]]
    texts += [body for body, _ in simple.heredocs]
    texts += [w.text for op, w in simple.redirects if op == "<<<" and w is not None]
    if any(".plainvoice" in t for t in texts):
        return RECORD % (".plainvoice", "inside the .plainvoice tree", "in code run by " + name)
    if st.base is not None and under_plainvoice(st.base):
        return RECORD % (st.base, "inside the .plainvoice tree", "as the directory %s runs code in" % name)
    if st.base is None and len(words) > i + 1:
        return UNSAFE % ("%s runs code after a cd the guard cannot follow" % name)
    if simple.sep in ("|", "|&") and not simple.heredocs:
        st.risky = st.risky or "it pipes text into %s" % name
    return None


def _navigate(st, name, args):
    if name == "popd":
        st.base = None
        return
    target = next((w for w in args if not w.text.startswith("-") or w.text == "-"), None)
    if target is None:
        home = os.path.expanduser("~")
        st.base = None if home.startswith("~") else os.path.realpath(home)
        return
    if target.dynamic or target.text == "-":
        st.base = None
        return
    st.base = resolve(target.text, st.base)


def _is_pv(words, i):
    return _pv_args(words, i) is not None


def _json_tool(words, i):
    return [w.text for w in words[i + 1:i + 3]] == ["-m", "json.tool"]


def _positional_indexes(words, start, value_opts=()):
    out, k = [], start
    while k < len(words):
        t = words[k].text
        if t in value_opts:
            k += 2
            continue
        if not t.startswith("-") or t == "-":
            out.append(k)
        k += 1
    return out


def _allowed(name, words, i, found, base):
    """True when every mention is allowed for this command, else the first offending (index, mentions)."""
    idx = {k for k, _ in found}
    first = found[0]

    def bad(k):
        return next(f for f in found if f[0] == k)
    if _is_pv(words, i) or name in PURE:
        return True
    if name in READERS:
        return True
    if name == "sort":
        if any(w.text == "-o" or w.text.startswith("-o") or w.text.startswith("--output") for w in words[i + 1:]):
            return first
        return True
    if name == "uniq":
        pos = _positional_indexes(words, i + 1, {"-f", "-s", "-w", "--skip-fields", "--skip-chars",
                                                 "--check-chars"})
        if len(pos) >= 2 and pos[1] in idx:
            return bad(pos[1])
        return True
    if name in AWKS:
        texts = [w.text for w in words[i + 1:]]
        if any(t in ("-f", "--file", "-iinplace", "--include=inplace") or t.startswith("-f") for t in texts):
            return first
        if any(texts[k] in ("-i", "--include") and k + 1 < len(texts) and texts[k + 1] == "inplace"
               for k in range(len(texts))):
            return first
        pos = _positional_indexes(words, i + 1, {"-F", "-v", "--field-separator", "--assign", "-i",
                                                 "--include"})
        prog = words[pos[0]].text if pos else ""
        return first if awk_writes(prog) else True
    if name == "find":
        if any(w.text in FIND_WRITES for w in words[i + 1:]):
            return first
        return True
    if re.fullmatch(r"python[0-9.]*", name) and _json_tool(words, i):
        pos = _positional_indexes(words, i + 3)
        others = [k for k in idx if not pos or k != pos[0]]
        return bad(min(others)) if others else True
    if name == "git":
        return _git_allowed(words, i, idx, bad)
    if name in ("cp", "rsync"):
        return _copy_allowed(name, words, i, idx, bad, base)
    return first


_AWK_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def awk_writes(prog):
    """True when an awk program may write a file or run a command.

    A single | (a pipe to or from a command), a call of system and a > at
    paren depth zero inside a print or printf statement (an output redirect)
    count. Text inside string literals does not. One forward pass.
    """
    i, n = 0, len(prog)
    in_print = False
    depth = 0
    while i < n:
        c = prog[i]
        if c == '"':
            j = i + 1
            while j < n and prog[j] != '"':
                j += 2 if prog[j] == "\\" else 1
            i = j + 1
            continue
        if c == "|":
            if prog.startswith("||", i):
                i += 2
                continue
            return True
        if c == "(":
            depth += 1
        elif c == ")":
            depth = max(0, depth - 1)
        elif c in ";{}\n":
            in_print = False
            depth = 0
        elif c == ">" and in_print and depth == 0:
            return True
        m = _AWK_WORD.match(prog, i) if (c.isalpha() or c == "_") else None
        if m:
            word = m.group(0)
            if word in ("print", "printf"):
                in_print = True
                depth = 0
            elif word == "system":
                return True
            i = m.end()
            continue
        i += 1
    return False


def _git_allowed(words, i, idx, bad):
    k = i + 1
    while k < len(words) and words[k].text.startswith("-"):
        t = words[k].text
        name = t.split("=", 1)[0]
        if name in GIT_GLOBAL_VALUE:
            if "=" not in t:
                k += 1
            if k in idx or (k - 1) in idx:
                return bad(k if k in idx else k - 1)
        k += 1
    sub = words[k].text if k < len(words) else None
    if sub not in GIT_READ:
        return bad(min(idx))
    for j in idx:
        if words[j].text.startswith("--output"):
            return bad(j)
    return True


def _copy_allowed(name, words, i, idx, bad, base):
    dest = None
    k = i + 1
    while k < len(words):
        t = words[k].text
        if name == "cp" and t in ("-t", "--target-directory"):
            dest = k + 1 if k + 1 < len(words) else None
            break
        if name == "cp" and (t.startswith("--target-directory=") or (t.startswith("-t") and len(t) > 2
                                                                      and not t.startswith("--"))):
            dest = k
            break
        k += 1
    if dest is None:
        pos = _positional_indexes(words, i + 1)
        dest = pos[-1] if len(pos) >= 2 else None
    if dest is None:
        return bad(min(idx))
    if dest in idx:
        return bad(dest)
    d = words[dest].text
    d = d.split("=", 1)[1] if d.startswith("--target-directory=") else (d[2:] if d.startswith("-t") else d)
    real = resolve(d, base)
    if (real is None and (".plainvoice" in d or base is None)) or (real and under_plainvoice(real)):
        return bad(min(idx))
    return True


# Author decisions -----------------------------------------------------------------

def _pv_args(words, i):
    """The words after pv when the command at i runs pv, else None."""
    if i >= len(words) or words[i].dynamic:
        return None
    name = os.path.basename(words[i].text)
    if name == "pv":
        return words[i + 1:]
    if not re.fullmatch(r"python[0-9.]*", name):
        return None
    k = i + 1
    while k < len(words) and words[k].text.startswith("-") and words[k].text not in ("-m", "-c"):
        k += 2 if words[k].text in PY_VALUE_OPTS else 1
    if k + 1 < len(words) and words[k].text == "-m" and words[k + 1].text in ("plainvoice.cli", "plainvoice"):
        return words[k + 2:]
    if k < len(words) and not words[k].text.startswith("-") and os.path.basename(words[k].text) == "pv":
        return words[k + 1:]
    return None


def _python_c_decision(words, i):
    """A python -c body that imports plainvoice and names waive or approve, else None."""
    if i >= len(words) or not re.fullmatch(r"python[0-9.]*", os.path.basename(words[i].text)):
        return None
    for k in range(i + 1, len(words) - 1):
        if words[k].text == "-c":
            body = words[k + 1].text
            if "plainvoice" in body and ("waive" in body or "approve" in body):
                return body
            return None
    return None


def _opt(words, name):
    for k, w in enumerate(words):
        if w.text == name and k + 1 < len(words):
            return words[k + 1]
        if w.text.startswith(name + "="):
            fake = shellparse.Word()
            fake.text = w.text[len(name) + 1:]
            fake.dynamic = w.dynamic
            return fake
    return None


class Decision:
    __slots__ = ("kind", "target", "draft", "quote", "note")

    def __init__(self, kind, target=None, draft=None, quote=None, note=None):
        self.kind, self.target, self.draft, self.quote, self.note = kind, target, draft, quote, note


def _decision_of(simple):
    words = simple.words
    i, name, _ = command_at(words)
    if name is None:
        return None
    body = _python_c_decision(words, i)
    if body is not None:
        return Decision("python", note=" ".join(body.split())[:200])
    args = _pv_args(words, i)
    if args is None:
        return None
    pos = [args[k] for k in _positional_indexes(args, 0, PV_VALUE_OPTS)]
    texts = [w.text for w in pos]
    quote = _opt(args, "--quote")
    if texts[:1] == ["waive"]:
        target = pos[1] if len(pos) > 1 else None
        return Decision("waive", target, _opt(args, "--draft"), quote)
    if texts[:2] == ["brief", "approve"]:
        return Decision("approve", _opt(args, "--piece"), None, quote)
    return None


def author_decisions(cmd):
    """The pv waive and pv brief approve calls a command would run.

    Returns (decisions, unreadable). unreadable is True when the command did
    not parse and its text holds pv with waive or approve, so the caller can
    still put it to the author.
    """
    try:
        script = shellparse.parse(cmd)
        found = [d for d in (_decision_of(s) for s, _ in walk(script)) if d is not None]
    except ParseError:
        flat = cmd.lower()
        return [], ("pv" in flat and ("waive" in flat or "approve" in flat))
    return found, False
