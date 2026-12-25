"""What a Bash command does to a plainvoice piece and which author decisions it makes.

Two readings of one command, both built on shellparse:

record_check decides whether a command that touches the .plainvoice tree
may run. A command may read a piece with pv or with a reader pv trusts
(cat, jq, grep, sed -n and the rest of READERS and CHECKED_READERS).
python3 -c or node -e code may read one when it holds no write call.
Anything else that names a path at or under .plainvoice/pieces/<slug>, the
pieces directory or .plainvoice itself is refused with a reason in terms of
that command. So is a command the reader cannot read safely. It fails
closed.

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
PURE = {"echo", "printf", "true", "false", "pwd", "test", "[", "[[", "sleep", "date", "exit", "export", "unset",
        "set", "which", "type", "whoami", "hostname", "basename", "dirname", "realpath", "readlink", ":",
        "read", "local", "declare", "return", "shift", "break", "continue"}
# Commands that only read the files they are given and print to stdout.
READERS = {"cat", "less", "more", "head", "tail", "ls", "grep", "egrep", "fgrep", "rg", "wc", "sha256sum",
           "sha1sum", "md5sum", "stat", "diff", "cmp", "jq", "file", "nl", "du", "cut", "tac", "bat", "batcat",
           "column", "od", "strings", "rev", "paste", "comm"}
# Readers that can also write through an option or an extra argument. Each one is checked.
CHECKED_READERS = {"sed", "tree", "xxd", "yq", "base64", "sort", "uniq", "awk", "gawk", "mawk", "nawk", "find"}
AWKS = {"awk", "gawk", "mawk", "nawk"}
# Commands that write or remove the paths they are given.
WRITERS = {"rm", "rmdir", "mv", "cp", "tee", "truncate", "chmod", "chown", "ln", "rsync", "tar", "unzip", "sed",
           "dd", "install", "touch", "mkdir", "shred", "patch", "git"}
# What a writer does, for the reason the model reads.
WRITER_VERBS = {"rm": "deletes files", "rmdir": "deletes directories", "mv": "moves files",
                "cp": "copies files", "rsync": "copies files", "tee": "writes files", "truncate": "empties files",
                "touch": "creates or changes files", "chmod": "changes permissions", "chown": "changes owners",
                "tar": "unpacks or packs files", "unzip": "unpacks files", "dd": "writes files",
                "install": "copies files", "mkdir": "creates directories", "shred": "destroys files",
                "patch": "changes files", "ln": "makes links", "sed": "edits files"}
FIND_WRITES = {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}
GIT_READ = {"log", "show", "diff", "status", "add", "blame", "ls-files", "grep", "cat-file", "check-ignore",
            "rev-parse", "ls-tree", "shortlog"}
GIT_GLOBAL_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"}
OUTPUT_OPS = {">", ">>", ">|", "&>", "&>>", "<>", ">&"}
KEYWORDS = {"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "!", "{", "}", "time", "case",
            "esac", "coproc", "in"}
# Headers that run nothing themselves. Their words are values, read only for substitutions.
HEADERS = {"for", "select", "case"}
# Variables that make a reader or git run a command of their own.
CMD_VARS = {"PAGER", "GIT_PAGER", "GIT_EXTERNAL_DIFF", "GIT_EDITOR", "EDITOR", "VISUAL", "GIT_SSH",
            "GIT_SSH_COMMAND", "GIT_ASKPASS", "SSH_ASKPASS", "LESSOPEN", "LESSCLOSE", "BAT_PAGER", "MANPAGER",
            "GIT_EXEC_PATH", "GIT_DIR", "GIT_WORK_TREE", "BASH_ENV", "ENV", "LD_PRELOAD", "NODE_OPTIONS",
            "PERL5OPT", "RUBYOPT"}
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
REFUSED = "plainvoice refused this command. %s."
NAMES = " It names %s, which is %s."
TAIL = (" pv audit ingest, pv waive and pv external run write the audit record, so it shows what the "
        "instruments and the author did. Change a piece through pv. The draft and brief.json are edited with "
        "the Write and Edit tools.")
NOT_A_READER = ("`%s` %sis not on the list of readers pv trusts for a piece. Use cat, jq, grep or sed -n to "
                "read one")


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
    """(index of the command word, its base name, wrappers passed) after assignments, keywords and wrappers.

    A for, select or case header runs nothing, so it has no command. The
    name after function is skipped and the body that follows is read.
    """
    i, via = 0, []
    while i < len(words):
        t = words[i].text
        bare = not words[i].quoted  # a quoted keyword is an ordinary word
        if bare and t in HEADERS:
            return len(words), None, via
        if bare and t == "function":
            i += 2
            continue
        if is_assignment(t) or (bare and t in KEYWORDS):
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
    """The cheap test. True when the raw command names .plainvoice or runs from inside the .plainvoice tree."""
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


def refuse(what, mention=None):
    """The reason for a refusal: what this command does, the path it names and how to do it instead."""
    named = NAMES % (mention.text, mention.where) if mention is not None else ""
    return Refusal((REFUSED % what) + named + TAIL)


def record_check(cmd, cwd):
    """The deny reason for a command that touches a piece in a way pv does not, else None.

    For a command that names .plainvoice or runs from inside the tree. It
    never raises. Anything it cannot read is a refusal.
    """
    if len(cmd) > MAX_LEN:
        return UNSAFE % ("it is longer than %d characters" % MAX_LEN)
    try:
        script = shellparse.parse(cmd)
        base = os.path.realpath(cwd) if cwd else None
        st = _State(base, tree=True)
        _check_script(script, st, 0)
    except (Refusal, Unsafe) as e:
        return str(e)
    except ParseError as e:
        return UNSAFE % ("it does not parse: %s" % e)
    except Exception as e:  # noqa: BLE001 (fail closed on anything the analysis did not expect)
        return UNSAFE % ("the guard hit %s" % type(e).__name__)
    return None


def symlink_check(cmd, cwd):
    """For a command that never names .plainvoice, the refusal when one of its paths leads into a
    piece through a symlink, else None. Anything it cannot read lets the command through."""
    if len(cmd) > MAX_LEN:
        return None
    try:
        script = shellparse.parse(cmd)
        _check_script(script, _State(os.path.realpath(cwd) if cwd else None, tree=False), 0)
    except Refusal as e:
        return str(e)
    except Exception:  # noqa: BLE001 (outside the tree the guard fails open)
        return None
    return None


class _State:
    """Where the commands run and what the command as a whole has shown so far.

    tree is True when the command names the tree, so the record check runs
    fail closed. risky holds the first thing that would be harmless alone
    and is refused in a command that names the tree.
    """

    def __init__(self, base, tree):
        self.base = base
        self.tree = tree
        self.risky = None


def _check_script(script, st, depth):
    """Raises Refusal or Unsafe for the first command that may not run."""
    for simple in script:
        _check_simple(simple, st, depth)
    if st.tree and st.risky:
        raise Unsafe(UNSAFE % st.risky)


def _check_simple(simple, st, depth):
    """Raises for one simple command. env -C and sudo -D move only this command."""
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


def _unsafe(why):
    return Unsafe(UNSAFE % why)


def _check_one(simple, st, depth):
    words = simple.words
    i, name, via = command_at(words)
    for sub in nested(simple, depth):
        inner = _State(st.base, st.tree)
        _check_script(sub, inner, depth + 1)
        st.risky = st.risky or inner.risky
    _check_redirects(simple, st)
    if st.tree:
        _check_command_vars(words, i, via)
    if name is None:
        return
    if name in NAVIGATE:
        _navigate(st, name, words[i + 1:])
        return
    runs_code = name in CODE_RUNNERS or name in SHELLS or bool(re.fullmatch(r"python[0-9.]*", name))
    if runs_code and not _is_pv(words, i) and not _json_tool(words, i):
        _code_check(name, simple, words, i, st)
        return
    if (any(n == "xargs" for n, _, _ in via) or name == "parallel") and not _reads_only(name, words, i):
        st.risky = st.risky or "it pipes names into %s through xargs" % name
    if name == "git" and st.tree:
        _check_git_config(words, i)
    if name in PURE or name in READERS or _is_pv(words, i):
        return  # their arguments are never written, so there is nothing to resolve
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
                raise refuse("`ln` makes a link into the plainvoice tree",
                             Mention(w.text, "inside the .plainvoice tree", real))
    if st.base is not None and under_plainvoice(st.base) and (
            name == "patch" or (name == "git" and _git_sub(words, i) in ("apply", "am"))):
        raise refuse("`%s` runs inside the plainvoice tree and changes the files its patch names"
                     % (name if name == "patch" else "git " + _git_sub(words, i)))
    if not found:
        if unknown:
            raise _unsafe("`%s` takes a relative path after a cd the guard cannot follow" % name)
        if name in WRITERS and any(_has_variable(w) for w in words[i + 1:]):
            st.risky = st.risky or "`%s` writes to a path held in a variable" % name
        return
    if found[0][0] == i:
        raise refuse("It runs a program stored inside the plainvoice tree", found[0][1][0])
    verdict = _allowed(name, words, i, found, st.base)
    if verdict is not True:
        raise refuse(*verdict)


def _check_redirects(simple, st):
    for op, w in simple.redirects:
        if w is None or op in ("<<", "<<-", "<<<", "<", "<&"):
            continue
        if op == ">&" and (w.text.isdigit() or w.text == "-"):
            continue
        ms = mentions_in(w, st.base)
        if ms:
            raise refuse("`%s` writes to a plainvoice piece" % op, ms[0])
        if op in OUTPUT_OPS and st.tree and w.dynamic:
            raise _unsafe("`%s %s` writes to a path known only when the command runs" % (op, w.text))
        if op in OUTPUT_OPS and unresolved_relative(w, st.base):
            raise _unsafe("`%s` writes to a relative path after a cd the guard cannot follow" % op)


def _check_command_vars(words, i, via):
    """In a command that names the tree, refuse a variable that makes a reader or git run a command."""
    assigns = [w.text for w in words[:i] if is_assignment(w.text)]
    name = os.path.basename(words[i].text) if i < len(words) else None
    if name in ("export", "declare", "local", "env"):
        assigns += [w.text for w in words[i + 1:] if is_assignment(w.text)]
    for a in assigns:
        var = a.split("=", 1)[0]
        if var in CMD_VARS or var.startswith("GIT_CONFIG"):
            raise _unsafe("it sets %s, which can make a command run another program" % var)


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


# Code -------------------------------------------------------------------------

def _inline_body(name, words, i):
    """(the code a python -c or node -e/-p call runs, the index after it), else (None, None)."""
    py = bool(re.fullmatch(r"python[0-9.]*", name))
    flags = ("-c",) if py else ("-e", "--eval", "-p", "--print") if name == "node" else ()
    k = i + 1
    while k < len(words):
        t = words[k].text
        if t in flags:
            return (words[k + 1].text, k + 2) if k + 1 < len(words) else (None, None)
        if t.startswith("--eval=") or t.startswith("--print="):
            return t.split("=", 1)[1], k + 1
        if not t.startswith("-") or t == "-":
            return None, None  # a script file or stdin comes first
        k += 2 if (py and t in PY_VALUE_OPTS) else 1
    return None, None


def _code_check(name, simple, words, i, st):
    """Raises for code an interpreter runs that may write a piece.

    The guard reads python3 -c and node -e code and python3 or node code fed
    on stdin from a heredoc. Such code may read a piece when it holds no write
    call (see python_writes and node_writes). Other code the guard cannot read. It
    refuses such code when it names .plainvoice or runs from inside the
    tree. Code read from a pipe is risky. The body of bash -c and sh -c
    is shell and is read as such elsewhere.
    """
    shell = name in SHELLS
    if shell and any(_short_has(w, "c") or w.text == "--command" for w in words[i + 1:i + 2]):
        return
    readable = bool(re.fullmatch(r"python[0-9.]*", name)) or name == "node"
    body, _ = _inline_body(name, words, i) if readable else (None, None)
    stdin = [text for text, _ in simple.heredocs]
    stdin += [w.text for op, w in simple.redirects if op == "<<<" and w is not None]
    if body is None and readable and stdin and all(w.text.startswith("-") for w in words[i + 1:]):
        body = "\n".join(stdin)  # no script file, so the code comes on stdin
    if body is not None:
        why = python_writes(body) if name != "node" else node_writes(body)
        if why is None:
            return  # code that only reads may read a piece
        if _names_tree(simple, words, i, st):
            raise refuse("`%s` code that may write runs on a plainvoice piece (it holds %s)" % (name, why))
        if simple.sep in ("|", "|&"):
            st.risky = st.risky or "it pipes text into `%s` code that may write" % name
        return
    if _names_tree(simple, words, i, st):
        script = next((w.text for w in words[i + 1:] if not w.text.startswith("-")), None)
        what = ("`%s %s` runs a script the guard cannot read" % (name, script) if script
                else "`%s` runs code the guard cannot read" % name)
        raise refuse(what + " on a plainvoice piece")
    if st.base is None and len(words) > i + 1:
        raise _unsafe("`%s` runs code after a cd the guard cannot follow" % name)
    if simple.sep in ("|", "|&") and not simple.heredocs:
        st.risky = st.risky or "it pipes text into `%s`" % name


def _names_tree(simple, words, i, st):
    texts = [w.text for w in words[i + 1:]]
    texts += [body for body, _ in simple.heredocs]
    texts += [w.text for op, w in simple.redirects if op == "<<<" and w is not None]
    return any(".plainvoice" in t for t in texts) or (st.base is not None and under_plainvoice(st.base))


_PY_WORDS = re.compile(r"\b(write_text|write_bytes|unlink|rmtree|rename|removedirs|rmdir|mkdir|makedirs|touch|"
                       r"chmod|lchmod|chown|symlink_to|hardlink_to|link_to|truncate|utime|fdopen|FileIO|"
                       r"subprocess|shutil|sqlite3|dbm|shelve|tarfile|zipfile|ctypes|importlib|__import__|mmap|"
                       r"pty|system|popen|startfile|spawn[a-z]*|exec[lv][a-z]*)\b")
_PY_BARE = re.compile(r"(?<![\w.])(exec|eval|compile)\s*\(")
_PY_OS = re.compile(r"\bos\.([A-Za-z_][A-Za-z0-9_]*)")
_PY_FROM_OS = re.compile(r"\bfrom\s+os\s+import\s+([^\n;]*)")
_PY_OPEN = re.compile(r"\bopen\s*\(")
OS_READ = {"path", "listdir", "scandir", "walk", "stat", "lstat", "fstat", "getcwd", "getcwdb", "environ",
           "environb", "getenv", "sep", "altsep", "linesep", "pathsep", "curdir", "pardir", "extsep", "devnull",
           "fspath", "fsdecode", "fsencode", "name", "access", "cpu_count", "getpid", "get_terminal_size",
           "isatty", "strerror", "R_OK", "F_OK", "X_OK", "W_OK"}


def python_writes(body):
    """What in Python code may write a file or run a program, else None. When in doubt it answers."""
    m = _PY_WORDS.search(body) or _PY_BARE.search(body)
    if m:
        return m.group(1)
    for m in _PY_OS.finditer(body):
        if m.group(1) not in OS_READ:
            return "os.%s" % m.group(1)
    for m in _PY_FROM_OS.finditer(body):
        names = [x.strip().split(" ")[0] for x in m.group(1).replace("(", " ").replace(")", " ").split(",")]
        bad = [x for x in names if x and x not in OS_READ]
        if bad:
            return "from os import %s" % bad[0]
    if re.search(r"\bimport\s+os\s+as\b", body):
        return "import os as"
    if (".replace(" in body) and ("Path" in body or "pathlib" in body):
        return "Path.replace"
    for m in _PY_OPEN.finditer(body):
        # p.open(mode) takes the mode first. open(), io.open() and codecs.open() take the file first.
        j = m.start() - 1
        while j >= 0 and body[j] in " \t":
            j -= 1
        method = j >= 0 and body[j] == "."
        if method:
            k = j - 1
            while k >= 0 and (body[k].isalnum() or body[k] == "_"):
                k -= 1
            method = body[k + 1:j].strip() not in ("io", "codecs", "builtins")
        args = _call_args(body, m.end())
        if args is None:
            return "an open( the guard cannot read"
        mode = None
        pos = [a for a in args if not re.match(r"[A-Za-z_]\w*\s*=", a)]
        for a in args:
            if re.match(r"mode\s*=", a):
                mode = a.split("=", 1)[1].strip()
        if mode is None:
            at = 0 if method else 1
            mode = pos[at] if len(pos) > at else None
        if mode is None:
            continue
        lit = re.fullmatch(r"[rbuRBU]*(['\"])([^'\"]*)\1", mode)
        if lit is None:
            return "an open( with a mode the guard cannot read"
        if set(lit.group(2)) & set("wax+"):
            return "open( with mode %s" % lit.group(2)
    return None


_NODE_WORDS = re.compile(r"\b(writeFile\w*|appendFile\w*|unlink\w*|rename\w*|rm|rmSync|rmdir\w*|mkdir\w*|"
                         r"mkdtemp\w*|copyFile\w*|cp|cpSync|symlink\w*|link|linkSync|truncate\w*|ftruncate\w*|"
                         r"chmod\w*|lchmod\w*|chown\w*|lchown\w*|utimes\w*|lutimes\w*|createWriteStream|"
                         r"child_process|exec\w*|spawn\w*|fork|eval|Function|binding|vm|dlopen)\b")
_NODE_IMPORT = re.compile(r"\bimport\s*\(")
_NODE_OPEN = re.compile(r"\bopen(?:Sync)?\s*\(")


def node_writes(body):
    """What in Node code may write a file or run a program, else None. When in doubt it answers."""
    m = _NODE_WORDS.search(body)
    if m:
        return m.group(1)
    if _NODE_IMPORT.search(body):
        return "import("
    for m in _NODE_OPEN.finditer(body):
        args = _call_args(body, m.end())
        if args is None:
            return "an open( the guard cannot read"
        if len(args) < 2:
            continue
        lit = re.fullmatch(r"(['\"`])([^'\"`]*)\1", args[1])
        if lit is None or set(lit.group(2)) & set("wa+"):
            return "open( with flags %s" % args[1]
    return None


def _call_args(text, i):
    """The top-level arguments of a call whose ( ends at i, as stripped strings, or None when unbalanced.

    One forward pass over quotes and brackets.
    """
    out, cur, depth = [], [], 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in "'\"`":
            j = i + 1
            while j < n and text[j] != c:
                j += 2 if text[j] == "\\" else 1
            cur.append(text[i:j + 1])
            i = j + 1
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                out.append("".join(cur).strip())
                return [a for a in out if a]
            depth -= 1
        elif c == "," and depth == 0:
            out.append("".join(cur).strip())
            cur = []
            i += 1
            continue
        cur.append(c)
        i += 1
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


# What each command may do with a piece path -------------------------------------

def _allowed(name, words, i, found, base):
    """True when every mention is allowed for this command, else (what it does, the mention to name)."""
    idx = {k for k, _ in found}
    first = found[0][1][0]

    def at(k):
        return next(ms[0] for j, ms in found if j == k)
    texts = [w.text for w in words[i + 1:]]
    if name == "sed":
        why = sed_writes(words[i + 1:])
        return ("`sed %s` %s" % why, first) if why else True
    if name in ("sort", "tree", "base64"):
        # Each may write its output file, so the output must not be a piece path.
        for k in range(i + 1, len(words)):
            t = words[k].text
            if t in ("-o", "--output"):
                flag, value = t, k + 1
            elif t.startswith("--output="):
                flag, value = "--output", k
            elif t.startswith("-o") and len(t) > 2:
                flag, value = "-o", k
            else:
                continue
            if value in idx:
                return "`%s %s` writes its output into a plainvoice piece" % (name, flag), at(value)
        return True
    if name == "uniq":
        pos = _positional_indexes(words, i + 1, {"-f", "-s", "-w", "--skip-fields", "--skip-chars",
                                                 "--check-chars"})
        if len(pos) >= 2 and pos[1] in idx:
            return "`uniq` writes its output file into a plainvoice piece", at(pos[1])
        return True
    if name == "xxd":
        pos = _positional_indexes(words, i + 1, {"-c", "-cols", "-g", "-groupsize", "-l", "-len", "-s", "-seek",
                                                 "-o", "-offset", "-n", "-name"})
        if len(pos) >= 2 and pos[1] in idx:
            return "`xxd` writes its output file into a plainvoice piece", at(pos[1])
        return True
    if name == "yq":
        if any(t in ("-i", "--inplace") or t.startswith("--inplace=") or
               (t.startswith("-") and not t.startswith("--") and "i" in t[1:]) for t in texts):
            return "`yq -i` writes to a plainvoice piece", first
        return True
    if name in AWKS:
        if any(t in ("-f", "--file") or (t.startswith("-f") and not t.startswith("--")) or t.startswith("--file=")
               for t in texts):
            return "`%s -f` runs a program the guard cannot read" % name, first
        if any(t in ("-iinplace", "--include=inplace") or (t in ("-i", "--include") and k + 1 < len(texts)
                                                            and texts[k + 1] == "inplace")
               for k, t in enumerate(texts)):
            return "`%s -i inplace` writes to a plainvoice piece" % name, first
        pos = _positional_indexes(words, i + 1, {"-F", "-v", "--field-separator", "--assign", "-i",
                                                 "--include"})
        prog = words[pos[0]].text if pos else ""
        if awk_writes(prog):
            return ("`%s` has a redirect, a pipe or system() in its program, so it can write a file or run "
                    "a command" % name), first
        return True
    if name == "find":
        hit = next((t for t in texts if t in FIND_WRITES), None)
        if hit:
            return ("`find %s` changes a plainvoice piece or runs a command on it" % hit), first
        return True
    if re.fullmatch(r"python[0-9.]*", name) and _json_tool(words, i):
        pos = _positional_indexes(words, i + 3)
        others = [k for k in idx if not pos or k != pos[0]]
        if others:
            return "`%s -m json.tool` writes its output file into a plainvoice piece" % name, at(min(others))
        return True
    if name == "git":
        return _git_allowed(words, i, idx, at)
    if name in ("cp", "rsync"):
        return _copy_allowed(name, words, i, idx, at, base)
    verb = WRITER_VERBS.get(name)
    return NOT_A_READER % (name, verb + " and " if verb else ""), first


def sed_writes(args):
    """Why a sed call may write, as (flag, what it does), else None. When in doubt it answers."""
    scripts, k, have_e = [], 0, False
    while k < len(args):
        t = args[k].text
        if t == "--":
            k += 1
            break
        if t in ("-i", "--in-place") or t.startswith("--in-place="):
            return "-i", "writes to a plainvoice piece"
        if t in ("-f", "--file") or t.startswith("--file="):
            return "-f", "runs a script the guard cannot read"
        if t in ("-e", "--expression"):
            if k + 1 < len(args):
                scripts.append(args[k + 1].text)
            have_e = True
            k += 2
            continue
        if t.startswith("--expression="):
            scripts.append(t.split("=", 1)[1])
            have_e = True
        elif t in ("-l", "--line-length"):
            k += 2
            continue
        elif t.startswith("--"):
            pass
        elif t.startswith("-") and len(t) > 1:
            letters = t[1:]
            for j, ch in enumerate(letters):
                if ch == "i":
                    return "-i", "writes to a plainvoice piece"
                if ch == "f":
                    return "-f", "runs a script the guard cannot read"
                if ch in "el":
                    rest = letters[j + 1:]
                    if ch == "e":
                        if rest:
                            scripts.append(rest)
                        elif k + 1 < len(args):
                            scripts.append(args[k + 1].text)
                            k += 1
                        have_e = True
                    elif not rest:
                        k += 1
                    break
        elif not have_e and not scripts:
            scripts.append(t)
        k += 1
    if not have_e and not scripts and k < len(args):
        scripts.append(args[k].text)
    for sc in scripts:
        why = sed_script_writes(sc)
        if why:
            return why
    return None


_SED_ADDR = re.compile(r"(?:\d+(?:~\d+)?|\$|/(?:[^/\\\n]|\\.)*/[IM]*|\\(.)(?:(?!\1).)*\1[IM]*)")


def sed_script_writes(sc):
    """(command, what it does) when a sed script holds a w, W or e command or an s flag w or e, else None.

    One forward pass. A script it cannot follow counts as writing.
    """
    i, n = 0, len(sc)
    while i < n:
        while i < n and sc[i] in " \t\n;":
            i += 1
        if i >= n:
            return None
        for _ in range(2):  # an address, then an optional second one after a comma
            m = _SED_ADDR.match(sc, i)
            if m:
                i = m.end()
            if i < n and sc[i] == ",":
                i += 1
                if i < n and sc[i] in "+~":
                    i += 1
                continue
            break
        while i < n and sc[i] in " \t!":
            i += 1
        if i >= n:
            return None
        c = sc[i]
        i += 1
        if c in "{}":
            continue
        if c in "wWe":
            return c, "writes a file or runs a command"
        if c in "aicrRbtTvq:QlL#":
            j = sc.find("\n", i)
            if c in "btTvqQlL:" :
                k = min([x for x in (sc.find(";", i), j) if x >= 0] or [n])
                i = k
            else:
                i = n if j < 0 else j
            continue
        if c in "sy":
            if i >= n:
                return "s", "is a script the guard cannot read"
            d = sc[i]
            i += 1
            for _ in range(2):
                while i < n and sc[i] != d:
                    i += 2 if sc[i] == "\\" else 1
                if i >= n:
                    return c, "is a script the guard cannot read"
                i += 1
            if c == "s":
                start = i
                while i < n and sc[i] not in ";\n}":
                    i += 1
                flags = sc[start:i]
                if "w" in flags or "e" in flags:
                    return "s///" + ("w" if "w" in flags else "e"), "writes a file or runs a command"
            continue
        if c in "=dDgGhHnNpPxzF":
            continue
        return c, "is a script the guard cannot read"
    return None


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


_GIT_CMD_KEYS = re.compile(r"(pager|alias|editor|command|hook|fsmonitor|exec|program|helper|filter|textconv|"
                           r"external|ssh|askpass|sendmail|smtp|tool)", re.I)


def _git_sub(words, i):
    """The git subcommand after its global options."""
    k = i + 1
    while k < len(words) and words[k].text.startswith("-"):
        t = words[k].text
        k += 2 if (t in GIT_GLOBAL_VALUE and "=" not in t) else 1
    return words[k].text if k < len(words) else None


def _check_git_config(words, i):
    """Refuse git -c with a key that makes git run a program (a pager, an external diff, an alias)."""
    k = i + 1
    while k < len(words) and words[k].text.startswith("-"):
        t = words[k].text
        key = t.split("=", 1)[0]
        if key in ("-c", "--config-env"):
            val = t.split("=", 1)[1] if "=" in t else (words[k + 1].text if k + 1 < len(words) else "")
            if _GIT_CMD_KEYS.search(val.split("=", 1)[0]):
                raise _unsafe("`git %s %s` can make git run another program" % (key, val.split("=", 1)[0]))
        k += 1


def _git_allowed(words, i, idx, at):
    k = i + 1
    cdir = None
    while k < len(words) and words[k].text.startswith("-"):
        t = words[k].text
        key = t.split("=", 1)[0]
        if key in GIT_GLOBAL_VALUE:
            vk = k if "=" in t else k + 1
            val = t.split("=", 1)[1] if "=" in t else (words[vk].text if vk < len(words) else "")
            if vk in idx or k in idx:
                if key != "-C":
                    return ("`git %s` points git at a plainvoice piece" % key), at(vk if vk in idx else k)
                cdir = at(vk if vk in idx else k)
            k = vk + 1
            continue
        k += 1
    sub = words[k].text if k < len(words) else None
    if sub not in GIT_READ:
        m = cdir or at(min(j for j in idx if j > k) if any(j > k for j in idx) else min(idx))
        return ("`git %s` is not one of the git reads pv trusts for a piece (log, show, diff, status, add, "
                "blame, grep and the like)" % (sub or "")), m
    for j in range(k + 1, len(words)):
        t = words[j].text
        if t.startswith("--output") and (cdir is not None or j in idx):
            return "`git %s --output` writes a file into a plainvoice piece" % sub, cdir or at(j)
        if sub == "grep" and (t.startswith("-O") or t.startswith("--open-files-in-pager")):
            return "`git grep %s` runs a pager command on a plainvoice piece" % t.split("=")[0], cdir or at(min(idx))
    return True


def _copy_allowed(name, words, i, idx, at, base):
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
    into = "`%s` copies into a plainvoice piece" % name
    if dest is None:
        return "`%s` has no destination the guard can find" % name, at(min(idx))
    if dest in idx:
        return into, at(dest)
    d = words[dest].text
    d = d.split("=", 1)[1] if d.startswith("--target-directory=") else (d[2:] if d.startswith("-t") else d)
    real = resolve(d, base)
    if real and under_plainvoice(real):
        return "`%s` copies into the .plainvoice tree" % name, at(min(idx))
    if real is None and (".plainvoice" in d or base is None):
        return "`%s` copies a piece to a place the guard cannot resolve" % name, at(min(idx))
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
