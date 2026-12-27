"""What a Bash command does to a plainvoice piece and which author decisions it makes.

Two readings of one command, both built on shellparse.

check decides whether a command may run. It first asks whether the script
names the .plainvoice tree: a word, a redirect target or a heredoc that
holds a .plainvoice path component, a path that resolves into the tree
through a symlink or a glob, or a working directory inside the tree. A
script that does not name the tree runs, whatever it does.

Once a script names the tree, every simple command in it, the bodies of
loops, pipelines, substitutions, bash -c and eval included, has to be one
the guard trusts. These are pv itself, a shell builtin that changes no file
(cd, echo, printf, test, read, set, export and the like) and a reader. A
reader is cat, jq, grep and the rest of readers.PURE, or one of
readers.CHECKS with its options parsed and checked. The git commands in
readers.GIT_SUBS and readers.GIT_ACTIONS count, in their list and show
forms. So does python3 or node code that passes the scan in codescan. So
do cp, rsync and tee writing outside the tree. rm, mv, rmdir, touch, chmod,
mkdir and sed -i run too when every path they change is written out in
full and leads outside the tree, through symlinks as well, holds no tree
and is no directory above one (see _check_scoped). Anything else is
refused by name, with the advice to run it in a Bash call of its own. An
output redirect into the tree or to a path the guard cannot see is refused
as well. This part fails closed: a script that names the tree and cannot
be read safely is refused. The words of a commit message, a gh body, a sed
program that writes nothing and an echo whose output only reaches the
terminal do not count as naming the tree.

One check resolves at most WORK_BUDGET paths and glob matches. Past that it
refuses the command, so a script of thousands of glob words stays fast.

author_decisions finds the pv waive and pv brief approve calls a command
would actually run, so the floor guard can put them to the author. It looks
at command position, at pv behind a program it does not read as a wrapper
(setsid, flock, ssh) and at code an interpreter runs, so a word that only
mentions them (a grep pattern, an echo argument, a commit message, a heredoc
going to a file) is not a call. The values come from pv's own parser.

What this reading does not promise. The parser follows bash and the zsh
forms the Bash tool meets here (>!, >>!, &>!, $~f, $=f), but no reading of
shell text sees every write: names built at run time, scripts written
first and run later, encodings and whole-tree commands all get through.
That is why it is not the bound. A change it lets through is reported by
the record watch (recordwatch) after the call. A decision it misses is
refused by pv itself, which has no ticket from the guard for it
(plainvoice.consent).
"""

import glob
import itertools
import os
import re

import codescan
import readers
import shellparse
from readers import Dynamic, Unknown
from shellparse import ParseError

MAX_LEN = 100000

SHELLS = {"bash", "sh", "dash"}
OTHER_SHELLS = {"zsh", "ksh", "mksh", "ash", "fish", "csh", "tcsh", "busybox"}
NAVIGATE = {"cd", "pushd", "popd"}
# Builtins and keywords that change no file. Their redirects and assignments are checked on their own.
BUILTINS = {"echo", "printf", "true", "false", "test", "[", "[[", "read", "set", "export", "local", "declare",
            "typeset", "readonly", "shift", "break", "continue", "return", "exit", "wait", "sleep", ":", "unset",
            "pwd", "getopts", "shopt", "umask", "mapfile", "readarray", "dirs", "times", "jobs", "type"}
COPY_OUT = {"cp", "rsync", "tee"}
# Commands bounded by their arguments. They run in a script that names the tree when every path they
# change is written out and lies outside the tree (see _check_scoped).
SCOPED = {"rm", "rmdir", "mv", "touch", "chmod", "mkdir"}
# Commands that can make a link, after which a path outside the tree may lead into it.
LINK_MAKERS = {"ln", "link", "tar", "bsdtar", "unzip", "rsync", "git", "cpio", "pax", "7z", "ditto"}
# What a writer does, for the reason the model reads.
WRITER_VERBS = {"rm": "deletes files", "rmdir": "deletes directories", "unlink": "deletes a file",
                "mv": "moves files", "truncate": "empties files", "touch": "creates or changes files",
                "chmod": "changes permissions", "chown": "changes owners", "tar": "unpacks or packs files",
                "unzip": "unpacks files", "dd": "writes files", "install": "copies files", "shred": "destroys files",
                "ln": "makes links", "patch": "changes files", "sponge": "writes files", "split": "writes files",
                "csplit": "writes files", "rename": "renames files", "dos2unix": "edits files in place",
                "unix2dos": "edits files in place", "ed": "edits files", "ex": "edits files", "vi": "edits files",
                "vim": "edits files", "nvim": "edits files", "nano": "edits files", "emacs": "edits files",
                "perl": "runs a program", "ruby": "runs a program", "php": "runs a program", "deno": "runs a program",
                "bun": "runs a program", "npx": "runs a program", "npm": "runs a program", "make": "runs a program",
                "zip": "packs files and can move them into the archive (-m)",
                "gzip": "replaces files", "gunzip": "replaces files", "bzip2": "replaces files", "xz": "replaces files",
                "zstd": "writes files", "curl": "fetches a URL and can save it to a file",
                "wget": "downloads files", "shuf": "writes files",
                "iconv": "writes files", "mktemp": "creates files", "source": "runs a script", ".": "runs a script",
                "trap": "runs code later", "alias": "defines commands", "let": "evaluates arithmetic",
                "hash": "changes which program a name runs", "enable": "changes the shell's builtins",
                "fc": "runs commands from the history", "history": "writes the history file",
                "sudo": "runs a command as another user", "doas": "runs a command as another user",
                "ssh": "runs a command on another machine", "su": "runs a command as another user",
                "watch": "runs a command again and again", "parallel": "runs commands"}
KEYWORDS = {"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "!", "{", "}", "time", "case",
            "esac", "coproc", "in"}
# Headers that run nothing themselves. Their words are values, read only for substitutions.
HEADERS = {"for", "select", "case"}
OUTPUT_OPS = {">", ">>", ">|", "&>", "&>>", "<>", ">&"}
BIN_DIRS = {"/bin", "/usr/bin", "/usr/local/bin", "/sbin", "/usr/sbin", "/opt/homebrew/bin"}

S = readers.Spec
WRAPPERS = {
    "env": S("-i,--ignore-environment -0,--null -u=,--unset= -C=,--chdir= -S=,--split-string= --block-signal? "
             "--default-signal? --ignore-signal? --list-signal-handling -v,--debug --help --version"),
    "nice": S("-n=,--adjustment= # --help --version"),
    "nohup": S("--help --version"),
    "command": S("-p -v -V"),
    "builtin": S(""),
    "exec": S("-a= -c -l"),
    "stdbuf": S("-i=,--input= -o=,--output= -e=,--error= --help --version"),
    "timeout": S("-s=,--signal= -k=,--kill-after= --foreground --preserve-status -v,--verbose --help --version"),
    "ionice": S("-c=,--class= -n=,--classdata= -p=,--pid= -P=,--pgid= -t,--ignore -u=,--uid= --help --version"),
    "xargs": S("-0,--null -a=,--arg-file= -d=,--delimiter= -E= -e?,--eof? -I= -i?,--replace? -L=,--max-lines= -l? "
               "-n=,--max-args= -o,--open-tty -p,--interactive -P=,--max-procs= --process-slot-var= "
               "-r,--no-run-if-empty -s=,--max-chars= --show-limits -t,--verbose -x,--exit --help --version"),
    "sudo": S("-A,--askpass -b,--background -B,--bell -C=,--close-from= -D=,--chdir= -E,--preserve-env? -e,--edit "
              "-g=,--group= -H,--set-home -h?,--host= -i,--login -K,--remove-timestamp -k,--reset-timestamp "
              "-l,--list -N,--no-update -n,--non-interactive -P,--preserve-groups -p=,--prompt= -R=,--chroot= "
              "-r=,--role= -S,--stdin -s,--shell -t=,--type= -T=,--command-timeout= -U=,--other-user= "
              "-u=,--user= -V,--version -v,--validate --help"),
}
WRAPPER_POSITIONALS = {"timeout": 1}
TRUSTED_WRAPPERS = {"env", "nice", "nohup", "command", "builtin", "exec", "stdbuf", "timeout", "ionice", "xargs"}
PY_VALUE_OPTS = {"-W", "-X", "--check-hash-based-pycs"}
PY_WARNING_ACTIONS = {"ignore", "default", "error", "always", "module", "once", "all"}
SSH_VALUE_OPTS = {"-p", "-i", "-l", "-o", "-F", "-J", "-L", "-R", "-D", "-b", "-c", "-e", "-m", "-O", "-Q",
                  "-S", "-W", "-w", "-E", "-B", "-I"}
PV_VALUE_OPTS = {"--quote", "--draft", "--piece", "--voice", "--lines", "--only", "--out", "--key"}

UNSAFE = ("plainvoice refused this command. It touches a plainvoice piece and could not be read safely "
          "(%s). Run it as plain commands the guard can read, or use the pv command that does the job.")
REFUSED = "plainvoice refused this command. %s."
EXHAUSTED = ("plainvoice refused this command. It names more paths and globs than the guard resolves in one "
             "command (%d), so the guard cannot tell whether one of them leads into a plainvoice piece. "
             "Split it into smaller commands.")
NAMES = " It names %s, which is %s."
TAIL = (" Only pv writes the audit record (pv audit ingest, pv waive and pv external run), so it shows what the "
        "instruments and the author did. The draft and brief.json are changed with the Write and Edit tools.")
TAIL_TREE = (" pv keeps its own files in the .plainvoice tree and only pv writes them. Put files of your own "
             "outside .plainvoice.")
SCRIPT = "a script that names a plainvoice piece"
NOT_TRUSTED = "`%s` is not a command pv trusts in " + SCRIPT
READ_HINT = " If it only reads, read the piece with cat, jq, grep, sed -n or pv."
READ_INSTEAD = " Read the piece with cat, jq, grep, sed -n or pv instead."
SED_INSTEAD = " Use sed -i for an edit like this, since the guard reads sed programs."
# Where a word names the tree as text, such as a program, rather than as a path.
LEXICAL = "text the guard cannot tell from a path"
# What to do when the refused command does not name the tree itself.
APART = " Run `%s` in its own Bash call, apart from the commands that read `.plainvoice`."
APART_IN_TREE = " Run `%s` in its own Bash call, after a cd out of `.plainvoice`."
GIT_HINT = (" To read an older version of the record, use git show <commit>:<path> or git log -p. A git command "
            "that changes a piece's files is the author's to run. One that changes the whole tree, such as a branch "
            "switch, still runs and the record watch reports what it changed.")
CANNOT_SEE = "the guard cannot see where `%s` points; write the path out or run the read on its own"

# A .plainvoice path component, also right after an attached short option such as -C.plainvoice.
_TREE = re.compile(r"(?:(?<![\w.])|(?<=^-[A-Za-z])|(?<=^-[A-Za-z]{2}))\.plainvoice(?![\w.-])")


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


def _names_a_piece(where):
    """True when a mention's place is a piece, the pieces directory or the whole tree (protected_where)."""
    return where.startswith(("inside piece ", "the directory of every piece", "the .plainvoice directory"))


def under_plainvoice(real):
    return ".plainvoice" in _parts(real)


class Exhausted(Exception):
    """The command asks for more path resolution than one check may do."""


# One check may resolve this many paths and glob matches (a glob costs 5). Past it the guard refuses
# the command, so a script of thousands of glob words costs well under a second and never slips
# through.
WORK_BUDGET = 6000
_work = [WORK_BUDGET]
_memo = {}


def _reset_work():
    _work[0] = WORK_BUDGET
    _memo.clear()


def _spend(n=1):
    _work[0] -= n
    if _work[0] < 0:
        raise Exhausted()


def _memoized(kind, text, base, fn):
    key = (kind, text, base)
    if key not in _memo:
        _memo[key] = fn()
    return _memo[key]


def _iglob(pattern):
    """glob.iglob that spends budget on every match and stops at GLOB_CAP. A bad pattern matches nothing.

    A glob reads a directory, which costs about as much as five path resolutions.
    """
    _spend(5)
    try:
        for m in itertools.islice(glob.iglob(pattern), GLOB_CAP):
            _spend()
            yield m
    except (ValueError, OSError):
        return


def resolve(text, base):
    """The resolved absolute path a path word names, or None when it cannot be known.

    A word with a glob character names the directory it sits in. Symlinks
    resolve with realpath, as far as they exist.
    """
    return _memoized("resolve", text, base, lambda: _resolve(text, base))


def _resolve(text, base):
    _spend()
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
    try:
        return os.path.realpath(t)
    except (ValueError, OSError):  # a NUL byte, or a loop the system refuses to follow
        return None


class Mention:
    __slots__ = ("text", "where", "real")

    def __init__(self, text, where, real):
        self.text, self.where, self.real = text, where, real


_DELIMS = re.compile(r"[=,:;'\"()]+")


def mentions_in(text, base, dynamic=False):
    """Protected paths a word names. A word that may name one but cannot be resolved counts too.

    Besides the whole word, the guard reads the value of an option, the text
    after an attached short option and each part of a word split at = , : ;
    quotes and parens, so of=PATH and open('PATH') count as naming PATH.
    """
    t = text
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
        if dynamic and ".plainvoice" in c:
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
    return _memoized("glob_hit", pattern, None, lambda: _glob_where(pattern))


def _glob_where(pattern):
    for m in _iglob(pattern):
        real = resolve(m, None)
        where = protected_where(real) if real else None
        if where:
            return where
    return None


def _reaches_tree(text, base):
    """True when a path word leads into the .plainvoice tree once resolved, globbed or followed."""
    real = resolve(text, base)
    if real is not None and under_plainvoice(real):
        return True
    if any(ch in text for ch in "*?[{") and base is not None:
        t = os.path.expanduser(text) if text.startswith("~") else text
        pattern = _BRACES.sub("*", t if os.path.isabs(t) else os.path.join(base, t))
        return _memoized("reaches", pattern, None, lambda: any(
            (lambda r: r is not None and under_plainvoice(r))(resolve(m, None)) for m in _iglob(pattern)))
    return False


# Commands -----------------------------------------------------------------------

def is_assignment(text):
    name, eq, _ = text.partition("=")
    return bool(eq) and bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(\[[^\]]*\])?\+?", name))


class _Loose:
    """A reading context that takes every word as written, for finding the command word."""

    @staticmethod
    def option_safe(word):
        return True

    @staticmethod
    def unknown(word):
        return False


def _skip_wrapper(name, words, k):
    """The index of the first word after a wrapper's options and its own operands."""
    spec = WRAPPERS[name]
    try:
        _, operands = readers.parse(spec, words, k, _Loose, permute=False)
        k = operands[0] if operands else len(words)
    except Unknown:
        while k < len(words) and words[k].text.startswith("-") and words[k].text != "-":
            if words[k].text == "--":
                k += 1
                break
            k += 1
    if name == "env":
        while k < len(words) and is_assignment(words[k].text):
            k += 1
    return k + WRAPPER_POSITIONALS.get(name, 0)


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
        if bare and t == "time":
            i += 1
            while i < len(words) and words[i].text in ("-p", "--"):
                i += 1
            continue
        if is_assignment(t) or (bare and t in KEYWORDS):
            i += 1
            continue
        if bare and t.startswith("(("):
            return i, "((", via
        name = os.path.basename(t)
        if name in WRAPPERS and not words[i].dynamic:
            start = i
            i = _skip_wrapper(name, words, i + 1)
            via.append((name, start, i))
            continue
        return i, name, via
    return i, None, via


def _short_has(word, letter):
    t = word.text
    return t.startswith("-") and not t.startswith("--") and letter in t[1:]


SHELL_SPEC = S("-c -e -u -x -v -f -n -o= -O= -l -s -B -C -h -H -a -m -p -t -r -i -E -T -b -k -P "
               "--norc --noprofile --posix --login --verbose --noediting --restricted --rcfile= --init-file= "
               "--debugger --dump-strings --dump-po-strings --wordexp --protected --help --version")


def shell_body(words, k):
    """(the body of a bash -c call or None, its word index, the opts) for the shell options at words[k:]."""
    opts, operands = readers.parse(SHELL_SPEC, words, k, _Loose, permute=False)
    body = None
    if any(o.key == "c" for o in opts):
        body = operands[0] if operands else None
    return body, operands, opts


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
            for k in range(start + 1, end):
                t = words[k].text
                if t in ("-S", "--split-string") and k + 1 < len(words):
                    out.append(shellparse.parse(words[k + 1].text, depth + 1))
                elif t.startswith("--split-string="):
                    out.append(shellparse.parse(t.split("=", 1)[1], depth + 1))
                elif t.startswith("-S") and len(t) > 2:
                    out.append(shellparse.parse(t[2:], depth + 1))
    if name is None:
        return out
    args = words[i + 1:]
    if name in SHELLS or name in OTHER_SHELLS:
        try:
            body, operands, opts = shell_body(words, i + 1)
        except Unknown:
            body, operands, opts = None, [], []
            for k in range(i + 1, len(words)):
                if _short_has(words[k], "c") and k + 1 < len(words):
                    body = k + 1
                    break
        if body is not None:
            out.append(shellparse.parse(words[body].text, depth + 1))
        elif not operands or any(o.key == "s" for o in opts):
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

class Refusal(Exception):
    """One simple command may not run in a script that names the tree.

    what says what the command does. mention is the tree path it names.
    write is True when the refusal is about writing into the tree, so the
    reason tells who writes the record. final is True when what already
    says what to do. hint is what to do when the command names the tree.
    simple is the command, filled in where it is checked.
    """

    def __init__(self, what, mention=None, write=False, final=False, hint=None):
        super().__init__(what)
        self.what, self.mention, self.write, self.final, self.hint = what, mention, write, final, hint
        self.simple = None

    def render(self, in_tree):
        text = REFUSED % (self.what[:1].upper() + self.what[1:])
        if self.final:
            return text
        named = NAMES % (self.mention.text, self.mention.where) if self.mention is not None else ""
        if self.write:
            if self.mention is not None and not _names_a_piece(self.mention.where):
                # A path such as .plainvoice/work is pv's own, not a piece's audit record.
                text = REFUSED % (self.what[:1].upper() + self.what[1:]).replace("a plainvoice piece",
                                                                                "the .plainvoice tree")
                return text + named + TAIL_TREE
            return text + named + (TAIL if self.mention is not None else "")
        if self.mention is not None:
            return text + named + (self.hint or READ_INSTEAD)
        if self.simple is None:
            return text + (self.hint or "")
        return text + ((APART_IN_TREE if in_tree else APART) % command_text(self.simple))


class Unsafe(Exception):
    """A command touches the tree and the guard cannot read it safely."""


def refuse(what, mention=None, tail=True, write=False, hint=None):
    """A Refusal. tail=False marks a reason whose text already says what to do."""
    return Refusal(what, mention, write=write, final=not tail, hint=hint)


_SAFE_WORD = re.compile(r"[\w@%+=:,./-]+")
COMMAND_TEXT_MAX = 120


def command_text(simple):
    """The pipeline a simple command is part of, as written, for the reason. Long commands are cut."""
    written = simple.text()
    if written:
        return written if len(written) <= COMMAND_TEXT_MAX else written[:COMMAND_TEXT_MAX - 3] + "..."
    out = []
    for w in simple.words:
        t = w.text
        plain = w.dynamic or not w.quoted or _SAFE_WORD.fullmatch(t)
        out.append(t if plain else "'" + t.replace("'", "'\\''") + "'")
    for op, w in simple.redirects:
        if w is not None and op not in ("<<", "<<-"):
            out.append(op + w.text)
    text = " ".join(out)
    return text if len(text) <= COMMAND_TEXT_MAX else text[:COMMAND_TEXT_MAX - 3] + "..."


def _unsafe(why):
    return Unsafe(UNSAFE % why)


def check(cmd, cwd):
    """The deny reason for a Bash command, else None. It never raises.

    A script that names the tree is read fail closed. Any other script runs.
    A character of the command that does not print (a no-break space, a
    vertical tab, a line separator, an escape code) shows in the reason as
    its escape, so the reason shows the command the way the shell reads it.
    """
    why = _check(cmd, cwd)
    return None if why is None else visible(why)


def visible(text):
    """text with every character that does not print written as its escape. A newline stays."""
    if text.isprintable():
        return text
    return "".join(c if c.isprintable() or c == "\n" else c.encode("unicode_escape").decode("ascii") for c in text)


def _check(cmd, cwd):
    _reset_work()
    try:
        base = os.path.realpath(cwd) if cwd else None
    except (OSError, ValueError, TypeError):
        base = None
    in_tree = base is not None and under_plainvoice(base)
    raw = in_tree or bool(_TREE.search(cmd))
    if len(cmd) > MAX_LEN:
        return UNSAFE % ("it is longer than %d characters" % MAX_LEN) if raw else None
    try:
        script = shellparse.parse(cmd)
    except ParseError as e:
        return UNSAFE % ("it does not parse: %s" % e) if raw else None
    named = in_tree
    try:
        values = _collect_values(script)
        home = os.environ.get("HOME")
        if home and values.get("HOME", set()) is not None:
            values.setdefault("HOME", set()).add(home)  # the shell starts with the HOME the hook sees
        named = named or _names_tree(script, _State((base,), values))
        if not named:
            return None
        _run(script, _State((base,), values, links=_makes_links(script)), 0, _check_one)
    except Refusal as e:
        return e.render(in_tree)
    except Unsafe as e:
        return str(e)
    except Exhausted:
        # Fail closed even when nothing names the tree yet, since an unread glob may reach it.
        if raw or named:
            return UNSAFE % ("it names more paths and globs than the guard resolves in one command, "
                             "%d resolutions" % WORK_BUDGET)
        return EXHAUSTED % WORK_BUDGET
    except ParseError as e:
        return UNSAFE % ("part of it does not parse: %s" % e) if (raw or named) else None
    except Exception as e:  # noqa: BLE001 (fail closed on anything the analysis did not expect)
        return UNSAFE % ("the guard hit %s" % type(e).__name__) if (raw or named) else None
    return None


class _State:
    """Where the commands may run and what the script assigns to its variables.

    bases holds every directory a command may run in at this point. A cd the
    guard follows adds its target and one it cannot follow adds None, so a
    cd that runs only sometimes, in a subshell or in a pipeline still counts.
    """

    def __init__(self, bases, values, funcs=None, links=False):
        self.bases = tuple(bases)
        self.values = values
        self.funcs = {} if funcs is None else funcs  # function name -> the bases its body was read with
        self.links = links  # the script runs a command that can make a link

    def child(self):
        return _State(self.bases, self.values, dict(self.funcs), self.links)


def _defines(simple):
    """The name of the function a simple command starts to define, else None."""
    if simple.funcdef:
        return simple.funcdef
    ws = simple.words
    if len(ws) >= 2 and ws[0].text == "function" and not ws[0].quoted:
        return ws[1].text
    return None


def _run(script, st, depth, fn):
    """Calls fn(simple, st, depth) for every simple command, nested scripts first, following cd."""
    for simple in script:
        subs = nested(simple, depth)
        if subs:
            # A script the command runs (bash -c, eval, a substitution) is read in every directory it may
            # run in, here and wherever env -C or sudo -D in front of the command sends it.
            child_bases = _nested_bases(simple, st)
            for sub in subs:
                child = st.child()
                child.bases = child_bases
                _run(sub, child, depth + 1, fn)
        fn(simple, st, depth)
        defined = _defines(simple)
        if defined:
            # The body follows in the same script and is read with these bases. A call
            # is safe only from bases the body was read with.
            seen = st.funcs.get(defined)
            st.funcs[defined] = set(st.bases) if seen is None else seen & set(st.bases)
        i, name, _ = command_at(simple.words)
        if name in NAVIGATE:
            _navigate(st, name, simple.words[i + 1:])


MAX_BASES = 16


def _nested_bases(simple, st):
    words = simple.words
    _, _, via = command_at(words)
    if not via:
        return st.bases
    found = set(st.bases) | set(_wrapper_bases(words, via, st))
    return tuple(found) if len(found) <= MAX_BASES else (None,)


def _navigate(st, name, args):
    found = set(st.bases)
    if name == "popd":
        found.add(None)
    else:
        target = next((w for w in args if not w.text.startswith("-") or w.text == "-"), None)
        if target is None:
            home = os.path.expanduser("~")
            found.add(None if home.startswith("~") else os.path.realpath(home))
        else:
            texts = _values(target, st) if target.dynamic else [target.text]
            if texts is None or target.text == "-":
                found.add(None)
            else:
                for t in texts:
                    for b in st.bases:
                        found.update(_cd_targets(t, b))
    st.bases = tuple(found) if len(found) <= MAX_BASES else (None,)


def _cd_targets(text, base):
    """The directories cd text may enter from base. A glob gives every directory it matches.

    A glob that matches nothing makes cd fail, so the shell stays where it
    was, which the caller keeps anyway.
    """
    if not any(c in text for c in "*?["):
        return {resolve(text, base)}
    names = readers.glob_names(text, [base], _iglob) if base is not None else None
    if names is None:
        return {None}
    out = set()
    for n in names:
        r = resolve(n, base)
        if r is None or os.path.isdir(r):
            out.add(r)
    return out


# Variables --------------------------------------------------------------------

# zsh writes a flag between $ and the name ($~f globs the value, $=f splits it).
_VAR_REF = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|[~=^]*([A-Za-z_]\w*))")
_EXACT_REF = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))$")
UNKNOWN = None


def _collect_values(script):
    """name -> the literal values the script assigns to it, or None when some value cannot be known."""
    vals = {}

    def add(name, value):
        if name in vals and vals[name] is None:
            return
        if value is None:
            vals[name] = None
        else:
            vals.setdefault(name, set()).add(value)

    for simple, _ in walk(script):
        words = simple.words
        i, name, _ = command_at(words)
        head = words[0].text if words else ""
        if head in ("for", "select") and not words[0].quoted and len(words) >= 2:
            var = words[1].text
            if len(words) >= 3 and words[2].text == "in":
                for w in words[3:]:
                    add(var, None if (w.dynamic or w.text[:1] in "*?[") else w.text)
            else:
                add(var, None)
            continue
        assigns = [w for w in words[:i] if is_assignment(w.text)] if name is not None else \
            [w for w in words if is_assignment(w.text)]
        if name in ("export", "declare", "local", "typeset", "readonly"):
            assigns += [w for w in words[i + 1:] if is_assignment(w.text)]
        if name is not None and assigns and name not in ("export", "declare", "local", "typeset", "readonly"):
            assigns = []  # a prefix assignment sets the variable for that command only
        for w in assigns:
            var, _, value = w.text.partition("=")
            add(var.rstrip("+").split("[")[0], None if (w.dynamic or var.endswith("+") or "[" in var) else value)
        if name in ("read", "mapfile", "readarray", "getopts"):
            for w in words[i + 1:]:
                if re.fullmatch(r"[A-Za-z_]\w*", w.text):
                    add(w.text, None)
        if name == "printf":
            for k in range(i + 1, len(words) - 1):
                if words[k].text == "-v":
                    add(words[k + 1].text, None)
        if name == "((":
            for m in re.finditer(r"([A-Za-z_]\w*)\s*(?:[-+*/%&|^]|<<|>>)?=(?!=)|([A-Za-z_]\w*)\s*(?:\+\+|--)|"
                                 r"(?:\+\+|--)\s*([A-Za-z_]\w*)", words[i].text):
                add(m.group(1) or m.group(2) or m.group(3), None)
    return vals


_PWD_SUB = re.compile(r"\$\(\s*pwd(?:\s+-[LP])?\s*\)|`\s*pwd(?:\s+-[LP])?\s*`")


def _values(word, st, cap=16):
    """Every text a word may expand to, or None when the guard cannot know them.

    $(pwd) and `pwd` count as $PWD, the only substitutions the guard knows.
    """
    if not word.dynamic:
        return [word.text]
    t = word.text
    if word.subs or "`" in t:
        t, n = _PWD_SUB.subn("$PWD", t)
        if n != len(word.subs or ()) or "`" in t or "$(" in t:
            return None
    refs = list(_VAR_REF.finditer(t))
    rest = _VAR_REF.sub("", t)
    if not refs or "$" in rest:
        return None
    choices = []
    for m in refs:
        name = m.group(1) or m.group(2)
        v = st.values.get(name)
        if v is None and name == "PWD" and name not in st.values and None not in st.bases:
            v = set(st.bases)  # the directory each command of the script may run in
        if v is None:
            return None
        choices.append(sorted(v))
    out = []
    for combo in itertools.islice(itertools.product(*choices), cap + 1):
        text, last = [], 0
        for m, v in zip(refs, combo):
            text.append(t[last:m.start()])
            text.append(v)
            last = m.end()
        text.append(t[last:])
        out.append("".join(text))
    return out if len(out) <= cap else None


class _Ctx:
    """What the reader checks may ask about a word: whether it could be an option, whether it is unknown."""

    def __init__(self, st):
        self.st = st

    def option_safe(self, word):
        if not word.dynamic:
            t = word.text
            if t.startswith("-"):
                return True
            if "{" in t and "," in t and any(x.startswith("-") for x in readers.brace_words(t)):
                return False
            if any(c in t for c in "*?[") and t[:1] in "*?[":
                names = _memoized("names", t, self.st.bases, lambda: readers.glob_names(t, self.st.bases, _iglob))
                return names is not None and not any(os.path.basename(n).startswith("-") or n.startswith("-")
                                                     for n in names)
            return True
        vals = _values(word, self.st)
        if vals is None:
            # A word that starts with plain text cannot start with a dash, unless the shell splits it.
            return not word.split and word.text[:1] not in "$`-" and bool(word.text)
        return not any(p.startswith("-") for v in vals for p in (v.split() if word.split else [v]))

    def unknown(self, word):
        return word.dynamic and _values(word, self.st) is None


# Finding the tree ----------------------------------------------------------------

def _names_tree(script, st):
    """True when some word, redirect target or heredoc of the script names or reaches the .plainvoice tree."""
    found = []
    budget = [TOKEN_BUDGET]
    listings = {}

    plain = _plain_top(script)
    roots = []

    def look(simple, st, depth):
        if found:
            return
        words = simple.words
        i, name, _ = command_at(words)
        skip = _message_text(name, words, i) | _program_text(name, words, i, st)
        if name in ("echo", "printf") and depth == 0 and plain and i == 0 and not simple.redirects \
                and not any(w.text == "-v" for w in words[1:]):
            skip = set(range(1, len(words)))  # text that only reaches the terminal
        for k, w in enumerate(words):
            if k not in skip and (_word_names_tree(w, st) or _text_reaches_tree(w.text, st, budget, listings)):
                found.append(w.text)
                return
        if name in TREE_REMOVERS:
            for w in _removed_paths(name, words, i):
                real = _holds_a_root(w, st, roots)
                if real:
                    raise refuse(ROOT_REMOVED % (_label(name, words, i), w.text, real, TREE_REMOVERS[name]),
                                 tail=False)
        for op, w in simple.redirects:
            if w is not None and op not in ("<<", "<<-") and _word_names_tree(w, st):
                found.append(w.text)
                return
        for text, _ in simple.heredocs:
            if _TREE.search(text) or _text_reaches_tree(text, st, budget, listings):
                found.append(text)
                return

    _run(script, st, 0, look)
    return bool(found)


# Commands that remove or move the directory they are given. Run on the directory that holds the
# tree, or one above it, they take the record with them and leave no project for the record watch to
# look at, so the guard reads them as naming the tree (see _check_scoped).
TREE_REMOVERS = {"rm": "remove", "rmdir": "remove", "mv": "move", "find": "delete"}
ROOT_REMOVED = ("`%s` gets `%s`, which is %s, the directory that holds the .plainvoice tree or one above it. It "
                "would %s the record of every piece with it, leaving no project for the record watch to report "
                "on. The author can do that in a terminal of their own")


def _removed_paths(name, words, i):
    """The words of a command at i that name a directory it may remove or move.

    A path whose last part is . or .. is left out: rm, rmdir and mv refuse
    it and find does not delete its own starting point when it is "." (find
    . -name '*.o' -delete stays a plain command). find counts only with
    -delete, the one action of it that removes.
    """
    rest = words[i + 1:]
    if name == "find" and not any(w.text == "-delete" for w in rest):
        return []
    out = []
    for w in rest:
        t = w.text
        if name == "find" and t.startswith(("-", "(", "!")) and not w.quoted:
            break  # the expression starts here
        if (t.startswith("-") and not w.quoted) or not t or os.path.basename(t.rstrip("/")) in (".", ".."):
            continue
        out.append(w)
    return out


def _holds_a_root(w, st, roots):
    """The resolved path when the word leads to a directory that holds a .plainvoice tree the guard knows of."""
    vals = _values(w, st)
    if not vals:
        return None
    if not roots:
        roots.append(_tree_roots(st.bases))
    for v in vals:
        for b in st.bases:
            real = resolve(v, b) if b else None
            if real is None:
                continue
            top = real.rstrip(os.sep) + os.sep
            if any(r.startswith(top) for r in roots[0]):
                return real
    return None


TOKEN_BUDGET = 2000
_PATH_TOKEN = re.compile(r"[\w.~/+@%-]+")


def _text_reaches_tree(text, st, budget, listings):
    """True when a path written inside code or a program (open('lnk','w'), sed 'w lnk') leads into the tree.

    Only a token that starts at /, ~, . or .. or whose first part is an
    entry of the directory the command runs in can lead anywhere, so only
    those are resolved. Past TOKEN_BUDGET such tokens the text counts as
    naming the tree, since the guard stopped reading it.
    """
    for m in _PATH_TOKEN.finditer(text):
        tok = m.group(0)
        first = tok.split("/", 1)[0]
        for b in st.bases:
            if b is None:
                continue
            if not (tok[:1] in "/~" or first in (".", "..")):
                if b not in listings:
                    _spend()
                    try:
                        listings[b] = set(os.listdir(b))
                    except OSError:
                        listings[b] = set()
                if first not in listings[b]:
                    continue
            budget[0] -= 1
            if budget[0] < 0:
                return True
            real = resolve(tok, b)
            if real is not None and under_plainvoice(real):
                return True
    return False


def _word_names_tree(w, st):
    texts = _values(w, st) if w.dynamic else [w.text]
    if texts is None:
        texts = [w.text]
    for t in texts:
        if _TREE.search(t):
            return True
        for b in st.bases:
            if b is not None and _reaches_tree(t, b):
                return True
            if "=" in t and t.split("=", 1)[1] and b is not None and _reaches_tree(t.split("=", 1)[1], b):
                return True
    return False


def _script_mention(simple, st):
    """The mention and write flag of a refused script run. A script given a tree path may write it."""
    m = _first_mention(simple, st)
    return {"mention": m, "write": m is not None and m.where != LEXICAL}


def _may_name(text, base):
    """False for a relative word that names nothing in a base inside the tree.

    Inside the tree every relative word resolves into it, so only an
    existing path counts as one the command names (npm test names no file).
    """
    if not base or not under_plainvoice(base) or text.startswith(("/", "~")):
        return True
    return os.path.lexists(os.path.join(base, text))


def _first_mention(simple, st):
    """A Mention of the tree in a simple command, for the reason, else None. The command word is not one."""
    words = simple.words
    i, name, _ = command_at(words)
    skip = {i} | _message_text(name, words, i) | _program_text(name, words, i, st)
    for k, w in enumerate(words):
        if k in skip:
            continue
        for t in (_values(w, st) or [w.text]):
            for b in st.bases:
                if not w.dynamic and not _may_name(t, b):
                    continue
                ms = mentions_in(t, b, w.dynamic and _values(w, st) is None)
                if ms:
                    return ms[0]
    for k, w in enumerate(words):
        if k in skip or w.dynamic:
            continue
        for b in st.bases:
            if not _may_name(w.text, b):
                continue
            real = resolve(w.text, b) if b else None
            if real is not None and under_plainvoice(real):
                return Mention(w.text, "inside the .plainvoice tree", real)
    for k, w in enumerate(words):
        if k in skip or not (_TREE.search(w.text) or any(_may_name(w.text, b) for b in st.bases)):
            continue
        if _word_names_tree(w, st):
            return Mention(w.text, LEXICAL, None)
    for text, _ in simple.heredocs:  # code or input given on stdin
        for m in _TREE_TOKEN.finditer(text):
            for b in st.bases:
                real = resolve(m.group(0), b)
                if real is not None and under_plainvoice(real):
                    return Mention(m.group(0), protected_where(real) or "inside the .plainvoice tree", real)
    return None


_TREE_TOKEN = re.compile(r"[\w./~@+-]*(?<![\w.])\.plainvoice(?![\w.-])[\w./@+-]*")


# The allowlist ------------------------------------------------------------------

def _label(name, words, i):
    """How to name a call in a reason: the program and its first option or its script."""
    nxt = words[i + 1].text if i + 1 < len(words) else ""
    if nxt.startswith("-") and nxt != "--" and len(nxt) <= 24:
        return "%s %s" % (name, nxt)
    return name


def _not_trusted(name, words, i, simple, st):
    """The Refusal of a command that is not on the allowlist."""
    label = _label(name, words, i)
    verb = WRITER_VERBS.get(name)
    m = _first_mention(simple, st)
    lexical = m is not None and m.where == LEXICAL
    if verb:
        hint = SED_INSTEAD if lexical and name in ("perl", "ruby") else READ_HINT
        packs = m is not None and (_tar_only_reads_tree(name, words, i, st) or _zip_only_reads(name, words, i))
        if packs:
            hint = " Copy the piece out of the tree with cp -r in one Bash call and pack the copy in another."
        write = m is not None and not lexical and not packs
        return refuse((NOT_TRUSTED % label) + ". It " + verb, m, write=write, hint=hint)
    return refuse(NOT_TRUSTED % label, m, hint=READ_HINT)


def _zip_only_reads(name, words, i):
    """True when zip only packs what it names (no -m, which moves the files into the archive)."""
    if name != "zip":
        return False
    for w in words[i + 1:]:
        t = w.text
        if w.dynamic or t in ("--move", "--mo", "--mov") or (t.startswith("-") and not t.startswith("--")
                                                           and "m" in t[1:]):
            return False
    return True


def _tar_only_reads_tree(name, words, i, st):
    """True when tar packs an archive written out outside the tree, so the tree is only read.

    Only the reason depends on it. tar stays refused in a script that names
    the tree, since its options can run programs (-I, --to-command).
    """
    if name not in ("tar", "bsdtar"):
        return False
    create, archive, k, n = False, None, i + 1, len(words)
    while k < n:
        w = words[k]
        t = w.text
        if w.dynamic or t == "--remove-files":
            return False
        if t in ("--create", "-c"):
            create = True
        elif t.startswith("--file="):
            archive = t[len("--file="):]
        elif t in ("--file", "-f") and k + 1 < n:
            archive, k = words[k + 1].text, k + 1
        elif re.fullmatch(r"-?[A-Za-z]+", t) and (k == i + 1 or t.startswith("-")) and not t.startswith("--"):
            cluster = t.lstrip("-")
            create = create or "c" in cluster
            if "f" in cluster:
                rest = cluster[cluster.index("f") + 1:]
                if rest and t.startswith("-"):
                    archive = rest
                elif not rest and k + 1 < n:
                    archive, k = words[k + 1].text, k + 1
        k += 1
    if not create or not archive or archive == "-" or any(c in archive for c in "*?[{$`"):
        return False
    return all(b is not None and not mentions_in(archive, b) for b in st.bases)


def _check_one(simple, st, depth):
    """_check_simple, with the refused command and the tree path it names filled in on a Refusal."""
    try:
        _check_simple(simple, st, depth)
    except Refusal as e:
        if e.simple is None:
            e.simple = simple
            if e.mention is None and not e.write:
                e.mention = _first_mention(simple, st)
        raise


def _check_simple(simple, st, depth):
    """Raises Refusal or Unsafe when one simple command may not run in a script that names the tree."""
    words = simple.words
    i, name, via = command_at(words)
    bases = _wrapper_bases(words, via, st)
    _check_redirects(simple, st)  # the shell opens them before any wrapper changes the directory
    pv = name is not None and _is_pv(words, i)
    _check_assignments(simple, words, i, name, via, st, pv)
    if name is None or name == "((" or simple.funcdef:
        return
    w0 = words[i]
    if not via and not w0.quoted and name == w0.text and name in st.funcs:
        if set(bases) <= st.funcs[name]:
            return  # its body was read where it was defined, with these bases
        raise refuse("`%s` is a function the guard read where it was defined. Here it may run in another "
                     "directory, so define it after the cd or write its commands out" % name,
                     _first_mention(simple, st))
    if w0.dynamic and not pv:
        raise refuse("the guard cannot see which command `%s` runs" % w0.text)
    if any(n == "command" and any(words[k].text in ("-v", "-V") for k in range(s + 1, e)) for n, s, e in via):
        return  # command -v only looks a name up
    for wname, start, end in via:
        if wname not in TRUSTED_WRAPPERS:
            raise _not_trusted(wname, words, start, simple, st)
        _parse_or_refuse(lambda: readers.parse(WRAPPERS[wname], words, start + 1, _Ctx(st), permute=False),
                         wname, words, start)
    if "/" in w0.text and not pv:
        where = None
        for b in bases:
            real = resolve(w0.text, b)
            if real is None or under_plainvoice(real):
                where = Mention(w0.text, "inside the .plainvoice tree" if real else "a path the guard cannot resolve",
                                real)
                break
        if where is not None:
            raise refuse("It runs a program stored inside the plainvoice tree", where)
        if os.path.dirname(w0.text) not in BIN_DIRS:
            raise refuse((NOT_TRUSTED % w0.text) + ". It runs a program the guard cannot read",
                         _first_mention(simple, st))
    if any(n == "xargs" for n, _, _ in via):
        _check_xargs(name, words, i, simple, st, pv)
    if pv:
        return _check_pv(_pv_args(words, i), st, bases)
    if name in NAVIGATE or name == "eval":
        return
    ctx = _Ctx(st)
    if name in BUILTINS or name in readers.PURE:
        if name in ("mapfile", "readarray") and any(_short_has(w, "C") for w in words[i + 1:]):
            raise refuse("`%s -C` runs a callback the guard cannot check" % name)
        return
    if name == "sed" and _check_sed_inplace(simple, words, i, st, bases):
        return
    if name in readers.CHECKS:
        why = _parse_or_refuse(lambda: readers.CHECKS[name](words, i, ctx), name, words, i)
        if why:
            raise _reader_refusal(why, simple, st)
        return
    if name == "git":
        why = _parse_or_refuse(lambda: readers.check_git(words, i, ctx), name, words, i)
        if why:
            if why.startswith("`git -c"):
                raise refuse(why + (". Drop the setting or use --no-pager" if "pager" in why else
                                    ". Drop the setting"), tail=False)
            if "pv trusts in a script" in str(why):
                raise refuse(str(why), _first_mention(simple, st), hint=GIT_HINT)
            raise _reader_refusal(why, simple, st)
        return
    if re.fullmatch(r"python[0-9.]*", name):
        return _check_python(name, simple, words, i, st)
    if name == "node":
        return _check_node(simple, words, i, st)
    if name in SHELLS:
        return _check_shell(name, simple, words, i, st)
    if name in SCOPED:
        return _check_scoped(name, simple, words, i, st, bases)
    if name in COPY_OUT:
        return _check_copy(name, simple, words, i, st, bases)
    if name == "patch":
        why = _parse_or_refuse(lambda: readers.check_patch(words, i, ctx), name, words, i)
        if why:
            raise refuse(why, _first_mention(simple, st))
        return
    raise _not_trusted(name, words, i, simple, st)


def _reader_refusal(why, simple, st):
    """The Refusal for a reader option that writes or runs a program.

    It is about a write into the tree when the option edits the files read
    and one of them is in the tree, or when the file it writes is in the
    tree. Otherwise the hint says how to get the output without it.
    """
    m = _first_mention(simple, st)
    if getattr(why, "inplace", False):
        if m is not None and m.real is None and str(why).startswith("`sed"):
            return refuse(str(why) + ". A sed program may name .plainvoice only when every file it edits is a "
                          "path written out in full outside the tree", tail=False)
        return refuse(str(why), m, write=m is not None and m.where != LEXICAL,
                      hint=" Read the piece without editing it.")
    value = getattr(why, "value", None)
    if value:
        for b in st.bases:
            for t in mentions_in(value, b):
                return refuse(str(why), t, write=True)
    return refuse(str(why), m, hint=" Send the output to a file outside .plainvoice with > instead, or drop the "
                                    "option.")


def _parse_or_refuse(fn, name, words, i):
    """Runs a reader check and turns an unknown option or an unreadable word into a refusal."""
    try:
        return fn()
    except Unknown as e:
        raise refuse("`%s %s` is not an option the guard knows for %s, so it cannot tell whether it writes"
                     % (name, e, name), hint=" Run the read without it.")
    except Dynamic as e:
        raise refuse("the guard cannot see what `%s` holds. %s has options that write, so a word it cannot "
                     "read may be one of them" % (e, name), hint=" Write the value out.")


def _wrapper_bases(words, via, st):
    """The directories a command may run in after env -C or sudo -D in front of it."""
    bases = st.bases
    for wname, start, end in via:
        if wname not in ("env", "sudo"):
            continue
        opt = ("-C", "--chdir") if wname == "env" else ("-D", "--chdir")
        for k in range(start + 1, end):
            t = words[k].text
            val = None
            if t in opt and k + 1 < end:
                val = words[k + 1]
            elif t.startswith("--chdir="):
                val = shellparse.Word()
                val.text, val.dynamic = t[len("--chdir="):], words[k].dynamic
            elif t.startswith(opt[0]) and len(t) > 2:
                val = shellparse.Word()
                val.text, val.dynamic = t[2:], words[k].dynamic
            if val is not None:
                texts = _values(val, st)
                bases = (None,) if texts is None else tuple({resolve(x, b) for x in texts for b in bases})
    return bases


def _in_pv_work_dir(path, real):
    """True when a path, as written and as it resolves, lies in a work directory pv work new made.

    pv's own test decides (plainvoice.work.work_dir_of): the name, the marker
    file pv writes and no symlink on the way. A directory given as the target
    counts for the file cp puts in it.
    """
    parts = _parts(real)
    if ".plainvoice" not in parts:
        return False
    root = os.sep.join(parts[:parts.index(".plainvoice")]) or os.sep
    try:
        from plainvoice.work import work_dir_of
    except Exception:  # noqa: BLE001 (no library to ask, so the path stays refused)
        return False
    probes = [(path, real)]
    if os.path.isdir(real):
        probes = [(os.path.join(path, "x"), os.path.join(real, "x"))]
    try:
        return all(work_dir_of(p, root) is not None and work_dir_of(r, root) is not None for p, r in probes)
    except Exception:  # noqa: BLE001
        return False


def _check_target(text, word, st, bases, what, label, work_ok=False):
    """Raises when a path a command writes to may lie in the tree or cannot be seen.

    text is the path as written. It is the whole word or, for an option
    with its value attached, the end of it. work_ok lets the path lie in a
    work directory pv work new made (cp of a draft into it, as the skills do).
    """
    texts = [text]
    if word.dynamic:
        vals = _values(word, st)
        if vals is None:
            raise refuse(CANNOT_SEE % text, write=True)
        prefix = word.text[:len(word.text) - len(text)] if word.text.endswith(text) else ""
        texts = [v[len(prefix):] for v in vals if v.startswith(prefix)]
    for t in texts:
        if t in ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty", "-") or re.fullmatch(r"/dev/fd/\d+", t):
            continue
        for b in bases:
            real = resolve(t, b)
            if real is None:
                if t.startswith("~"):
                    raise refuse(what, Mention(t, "a path the guard cannot resolve", None), write=True)
                raise _unsafe("%s writes to `%s`, a relative path after a cd the guard cannot follow" % (label, t))
            if under_plainvoice(real):
                if work_ok and _in_pv_work_dir(os.path.join(b, os.path.expanduser(t)), real):
                    continue
                raise refuse(what, Mention(t, protected_where(real) or "inside the .plainvoice tree", real),
                             write=True)
            if any(c in t for c in "*?[{"):
                hit = glob_hit(t, b)
                if hit:
                    raise refuse(what, Mention(t, hit, real), write=True)


def _check_redirects(simple, st):
    for op, w in simple.redirects:
        if w is None or op in ("<<", "<<-", "<<<", "<", "<&"):
            continue
        if op == ">&" and (w.text.isdigit() or w.text == "-"):
            continue
        if op in (">&", "<&") and w.text.endswith("-") and w.text[:-1].isdigit():
            continue
        _check_target(w.text, w, st, st.bases, "`%s` writes to a plainvoice piece" % op, "`%s`" % op)


PAGER_VARS = {"PAGER", "GIT_PAGER", "MANPAGER", "BAT_PAGER", "SYSTEMD_PAGER", "DELTA_PAGER"}
GIT_SAFE_VARS = {"GIT_NO_REPLACE_OBJECTS", "GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS",
                 "GIT_ICASE_PATHSPECS", "GIT_OPTIONAL_LOCKS", "GIT_TERMINAL_PROMPT", "GIT_AUTHOR_NAME",
                 "GIT_AUTHOR_EMAIL", "GIT_AUTHOR_DATE", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
                 "GIT_COMMITTER_DATE", "GIT_CONFIG_NOSYSTEM", "GIT_FLUSH", "GIT_ADVICE", "GIT_DIFF_OPTS"}
# Variables that make a program run code or a program of their choice, or read a config that can.
RUN_VARS = {"EDITOR", "VISUAL", "LESSOPEN", "LESSCLOSE", "LESSEDIT", "LESSKEY", "LESSKEYIN", "LESSKEY_SYSTEM",
            "BASH_ENV", "ENV", "LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT", "NODE_OPTIONS", "NODE_PATH",
            "PERL5OPT", "PERL5LIB", "RUBYOPT", "PROMPT_COMMAND", "PS1", "PS2", "PS4", "SHELLOPTS", "BASHOPTS",
            "IFS", "PATH", "CDPATH", "RIPGREP_CONFIG_PATH", "BAT_CONFIG_PATH", "BAT_CONFIG_DIR", "BAT_CACHE_PATH",
            "SSH_ASKPASS", "SUDO_ASKPASS", "PYTHONSTARTUP", "PYTHONHOME", "PYTHONPATH", "PYTHONUSERBASE",
            "PYTHONPYCACHEPREFIX", "PYTHONEXECUTABLE", "PYTHONBREAKPOINT", "PYTHONINSPECT", "PYTHONPLATLIBDIR",
            "PYTHONSAFEPATH", "JQ_COLORS", "GREP_OPTIONS"}
PATH_VARS = {"HOME", "TMPDIR", "TMP", "TEMP", "LESSHISTFILE", "HISTFILE", "XDG_CONFIG_HOME", "XDG_CACHE_HOME",
             "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR"}
EXPORTERS = ("export", "declare", "local", "typeset", "readonly")


def _check_assignments(simple, words, i, name, via, st, pv):
    """Refuses a variable that makes a reader, git or the shell run a program, or holds shell code."""
    assigns = [w for w in words[:i] if is_assignment(w.text)] if name is not None else \
        [w for w in words if is_assignment(w.text)]
    for wname, start, end in via:
        if wname == "env":
            assigns += [words[k] for k in range(start + 1, end) if is_assignment(words[k].text)]
    if name in EXPORTERS:
        assigns += [w for w in words[i + 1:] if is_assignment(w.text)]
    for w in assigns:
        var, _, value = w.text.partition("=")
        var = var.rstrip("+")
        if not w.subs and ("$(" in value or "`" in value) and w.quoted:
            raise refuse("it stores shell code in %s, which the shell may run later where the guard cannot "
                         "follow" % var)
        if "@P}" in value:
            raise refuse("it expands %s as a prompt, which can run shell code" % var)
        texts = _values(w, st) if w.dynamic else [w.text]
        vals = None if texts is None else [t.partition("=")[2] for t in texts]
        if var in PAGER_VARS:
            if vals is None or not all(readers.safe_pager(v) for v in vals):
                raise refuse("it sets %s to a program the guard does not trust. Drop the setting or use "
                             "--no-pager" % var, tail=False)
        elif var == "LESS":
            # less reads LESS as its own options, with the leading dash optional.
            if vals is None or not all(all(readers.safe_less_flags(p if p.startswith("-") else "-" + p)
                                           for p in v.split()) for v in vals):
                raise refuse("it sets LESS to options that can make less write a file. Drop the setting",
                             tail=False)
        elif var in ("GIT_DIR", "GIT_WORK_TREE"):
            raise refuse("it sets %s, which points git at another repository or work tree. Drop the setting "
                         "or use git -C" % var, tail=False)
        elif var.startswith("GIT_") and var not in GIT_SAFE_VARS:
            raise refuse("it sets %s, which changes what git reads, writes or runs. Drop the setting" % var,
                         tail=False)
        elif var in RUN_VARS or var.startswith("BASH_FUNC_"):
            if pv and var in ("PYTHONPATH", "PYTHONSAFEPATH"):
                continue
            raise refuse("it sets %s, which can make a command run another program. Drop the setting" % var,
                         tail=False)
        elif var in ("PLAINVOICE_HOME", "PLAINVOICE_CACHE"):
            # pv keeps the voice store and its caches there, so neither may lead into a piece.
            for v in vals if vals is not None else [None]:
                for b in st.bases:
                    real = resolve(v, b) if (v and b) else None
                    where = protected_where(real) if real else "a path the guard cannot resolve"
                    if where:
                        raise refuse("it sets %s to `%s`, which is %s. pv writes there, so give it a path "
                                     "outside the piece" % (var, v if v is not None else w.text, where), tail=False)
        elif var in PATH_VARS:
            if vals is None or any(_TREE.search(v) for v in vals) or any(
                    _reaches_tree(v, b) for v in vals for b in st.bases if b is not None and v):
                raise refuse("it points %s into the plainvoice tree or at a path the guard cannot see, so a "
                             "program may write there" % var, tail=False)
    if name in ("[[", "declare", "typeset", "local", "readonly", "export"):
        for w in words[i + 1:]:
            if w.quoted and not w.subs and ("$(" in w.text or "`" in w.text):
                raise refuse("`%s` gets shell code as text, which bash can run while it evaluates arithmetic"
                             % name)


def _check_xargs(name, words, i, simple, st, pv):
    if name is None or pv or name in readers.PURE:
        return
    m = _first_mention(simple, st)
    if name in COPY_OUT:
        raise refuse("the guard cannot see where `xargs %s` writes; write the paths out or run %s on its own"
                     % (name, name), m, tail=False)
    if name in readers.CHECKS or name == "git":
        raise refuse("`xargs %s` hands %s words from its input, which can be options that write. Name the "
                     "files in the command instead" % (name, name), m)
    if name in SHELLS or name in OTHER_SHELLS or name in ("eval", "node") or re.fullmatch(r"python[0-9.]*", name):
        raise refuse("`xargs %s` runs code made from its input, which the guard cannot see" % name, m)
    raise _not_trusted(name, words, i, simple, st)


PY_SPEC = "bBdEhiIOPqsSuvVx"


# The plugin this guard ships in. Its skills run scripts of their own on .plainvoice/work paths.
PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


def _plugin_script(w, st):
    """True when the word names a script of the plugin's own skills: <plugin root>/skills/<skill>/<name>.py."""
    t = w.text
    roots = [r for r in (os.environ.get("CLAUDE_PLUGIN_ROOT"), PLUGIN_ROOT) if r]
    if w.subs:
        return False
    texts = [t]
    if w.dynamic:
        if "CLAUDE_PLUGIN_ROOT" in st.values:
            return False  # the script sets it itself
        texts = [t.replace("${CLAUDE_PLUGIN_ROOT}", r).replace("$CLAUDE_PLUGIN_ROOT", r) for r in roots]
        if any("$" in x or "`" in x for x in texts):
            return False
    for x in texts:
        for b in st.bases:
            real = resolve(x, b) if b or x.startswith("/") else None
            if real is None or not real.endswith(".py") or not os.path.isfile(real):
                continue
            for r in roots:
                rel = os.path.relpath(real, os.path.realpath(r)).split(os.sep)
                if len(rel) == 3 and rel[0] == "skills" and ".." not in rel:
                    return True
    return False


def _check_python(name, simple, words, i, st):
    if i + 1 < len(words) and _plugin_script(words[i + 1], st):
        return  # the plugin's own code, trusted as pv is
    k, body, module, script = i + 1, None, None, None
    while k < len(words):
        w = words[k]
        t = w.text
        if w.dynamic:
            raise refuse("the guard cannot see what `%s` gives %s" % (t, name))
        if t == "--":
            script = k + 1 if k + 1 < len(words) else None
            break
        if t in ("--help", "--version") or t.startswith("--check-hash-based-pycs"):
            k += 2 if t == "--check-hash-based-pycs" else 1
            continue
        if t == "-":
            script = "-"
            break
        if not t.startswith("-"):
            script = k
            break
        j, stop = 1, False
        while j < len(t):
            c = t[j]
            if c in ("c", "m"):
                val, nk = (t[j + 1:], k) if j + 1 < len(t) else ((words[k + 1].text, k + 1) if k + 1 < len(words)
                                                                  else (None, k))
                if c == "c":
                    body, k = val, nk
                else:
                    module, k = val, nk
                stop = True
                break
            if c == "X":
                raise refuse("`%s -X` sets an interpreter option the guard does not read (some write files, "
                             "such as pycache_prefix)" % name)
            if c == "W":
                val = t[j + 1:] if j + 1 < len(t) else (words[k + 1].text if k + 1 < len(words) else "")
                if j + 1 >= len(t):
                    k += 1
                if val not in PY_WARNING_ACTIONS:
                    raise refuse("`%s -W %s` names a warning category, which makes python import a module"
                                 % (name, val))
                break
            if c == "i":
                raise refuse("`%s -i` goes on to read code from its input, which the guard cannot see" % name)
            if c not in PY_SPEC:
                raise refuse("`%s %s` is not an option the guard knows for %s" % (name, t, name))
            j += 1
        k += 1
        if stop:
            break
    args = words[k:]
    if module is not None:
        if module == "json.tool":
            pos = [w for w in args if not w.text.startswith("-") or w.text == "-"]
            if len(pos) >= 2:
                into = [m for b in st.bases for m in mentions_in(pos[1].text, b, pos[1].dynamic)]
                raise refuse("`%s -m json.tool` writes its output to the file named second (`%s`)"
                             % (name, pos[1].text), into[0] if into else _first_mention(simple, st),
                             write=bool(into), hint=" Send the output to a file with > instead.")
            if any(w.dynamic for w in args):
                raise refuse("the guard cannot see what `%s` gives json.tool" % next(w.text for w in args if w.dynamic))
            return
        raise refuse("`%s -m %s` runs a module the guard cannot read. It is not a command pv trusts in %s"
                     % (name, module, SCRIPT), _first_mention(simple, st))
    if body is None and script is not None and script != "-":
        raise refuse("`%s %s` runs a script the guard cannot read. It is not a command pv trusts in %s"
                     % (name, words[script].text, SCRIPT), **_script_mention(simple, st))
    flag = "-c"
    if body is None:
        body, flag = _stdin_code(simple), "code on stdin"
        if body is None:
            raise refuse("`%s` reads code from its input, which the guard cannot see" % name)
    _scan_body(name, flag, codescan.python_writes(body), codescan.reads_argv(body), args, simple, st)


NODE_FLAGS = {"-c", "--check", "--no-warnings", "--no-deprecation", "--trace-warnings", "--trace-deprecation",
              "--enable-source-maps", "-v", "--version", "-h", "--help", "--throw-deprecation",
              "--pending-deprecation", "--trace-uncaught", "--no-experimental-fetch"}
NODE_VALUES = ("--input-type=", "--stack-trace-limit=", "--unhandled-rejections=", "--title=",
               "--max-old-space-size=")


def _check_node(simple, words, i, st):
    """node may run -e or -p code that passes the scan, or code on stdin from a heredoc.

    node reads -pe as -p and -e with the code in the next word. -p takes
    the next word as code too unless it is an option. --print=X ignores X
    and reads code from stdin. Any option outside NODE_FLAGS is refused.
    """
    k, n, body, args = i + 1, len(words), None, []
    while k < n:
        w = words[k]
        t = w.text
        if w.dynamic:
            raise refuse("the guard cannot see what `%s` gives node" % t)
        if t == "--":
            args = words[k + 1:]
            break
        if t in ("-e", "--eval", "-pe") or (t in ("-p", "--print") and k + 1 < n
                                            and not words[k + 1].text.startswith("-")):
            if k + 1 >= n:
                break
            if words[k + 1].dynamic:
                raise refuse("the guard cannot see the code `%s` gives node" % words[k + 1].text)
            body = words[k + 1].text
            k += 2
            continue
        if t.startswith("--eval="):
            body = t[len("--eval="):]
            k += 1
            continue
        if t in ("-p", "--print") or t.startswith("--print="):
            k += 1
            continue
        if t in NODE_FLAGS or t.startswith(NODE_VALUES):
            k += 1
            continue
        if t.startswith("-") and t != "-":
            raise refuse("`node %s` is not an option the guard knows for node, so it cannot tell whether it "
                         "loads code" % t)
        if body is None and t != "-":
            raise refuse("`node %s` runs a script the guard cannot read. It is not a command pv trusts in %s"
                         % (t, SCRIPT), **_script_mention(simple, st))
        args = words[k + (1 if t == "-" else 0):]
        break
    if body is None:
        body, flag = _stdin_code(simple), "code on stdin"
        if body is None:
            raise refuse("`node` reads code from its input, which the guard cannot see")
    else:
        flag = "-e"
    _scan_body("node", flag, codescan.node_writes(body), codescan.reads_argv(body, node=True), args, simple, st)


def _stdin_code(simple):
    stdin = [text for text, _ in simple.heredocs]
    stdin += [w.text for op, w in simple.redirects if op == "<<<" and w is not None]
    return "\n".join(stdin) if stdin else None


def _scan_body(name, flag, why, argv, args, simple, st):
    if why:
        m = _first_mention(simple, st)
        who = ("`%s %s` code" % (name, flag)) if flag.startswith("-") else ("`%s` %s" % (name, flag))
        raise refuse("%s may write a file or run a program (it holds %s)" % (who, why), m,
                     write=m is not None and m.where != LEXICAL)
    if argv and any(_word_names_tree(w, st) or (w.dynamic and _values(w, st) is None) for w in args):
        raise refuse("`%s %s` code reads its arguments. One of them is a plainvoice path or a word the guard "
                     "cannot see, so put the path in the code" % (name, flag))


def _check_shell(name, simple, words, i, st):
    try:
        body, operands, opts = shell_body(words, i + 1)
    except Unknown as e:
        raise refuse("`%s %s` is not an option the guard knows for %s" % (name, e, name))
    for o in opts:
        if o.key in ("rcfile", "init-file", "debugger", "i"):
            raise refuse("`%s %s` runs code from a file or the terminal the guard cannot read" % (name, o.label))
    if body is not None:
        if words[body].dynamic and _values(words[body], st) is None:
            raise refuse("the guard cannot see the code `%s` gives %s" % (words[body].text, name))
        return
    if operands and not any(o.key == "s" for o in opts):
        raise refuse("`%s %s` runs a script the guard cannot read. It is not a command pv trusts in %s"
                     % (name, words[operands[0]].text, SCRIPT), **_script_mention(simple, st))
    if _stdin_code(simple) is None:
        raise refuse("`%s` reads commands from its input, which the guard cannot see" % name)


def _makes_links(script):
    """True when some command of the script can make a link (ln, tar, unzip, rsync, git or cp with -a, -d, -l, -P, -r, -R or -s)."""
    for simple, _ in walk(script):
        i, name, _ = command_at(simple.words)
        if name in LINK_MAKERS:
            return True
        if name == "cp":
            for w in simple.words[i + 1:]:
                if w.dynamic or _cp_keeps_links(w.text):
                    return True
    return False


# cp options that make a link or copy one as a link. -s and -l make one. -a, -d, -P, -R and -r copy a symlink as
# a symlink (GNU cp does so for -r and -R unless -L or -H is given).
CP_LINK_SHORT = set("sldaPRr")
CP_LINK_LONG = ("--link", "--symbolic-link", "--archive", "--no-dereference", "--recursive", "--preserve")


def _cp_keeps_links(t):
    if t.startswith("--"):
        return any(t == o or t.startswith(o + "=") or (len(t) > 4 and o.startswith(t)) for o in CP_LINK_LONG)
    return t.startswith("-") and len(t) > 1 and bool(CP_LINK_SHORT & set(t[1:]))


def _tree_roots(bases):
    """The .plainvoice directories the guard knows of: beside each base and its parents and the project's."""
    roots = set()
    starts = [b for b in bases if b]
    proj = os.environ.get("CLAUDE_PROJECT_DIR")
    if proj:
        starts.append(proj)
    for b in starts:
        d = resolve(b, None) or b
        while True:
            cand = os.path.join(d, ".plainvoice")
            _spend()
            if os.path.isdir(cand):
                roots.add(resolve(cand, None) or cand)
            parent = os.path.dirname(d)
            if parent == d:
                break
            d = parent
    return roots


WALK_CAP = 5000


def _holds_tree(path):
    """True when a directory has a .plainvoice directory somewhere below it, or is too big to tell."""
    seen = 0
    for top, dirs, _ in os.walk(path):
        if ".plainvoice" in dirs:
            return True
        seen += len(dirs) + 1
        _spend()
        if seen > WALK_CAP:
            return True
    return False


SCOPED_LITERAL = ("`%s` gets `%s`, which is not a path written out. In a script that names a plainvoice piece "
                  "rm, mv, rmdir, touch, chmod, mkdir and sed -i run only on paths written out in full")


def _check_scoped(name, simple, words, i, st, bases):
    """rm, mv, rmdir, touch, chmod and mkdir on written-out paths that stay clear of the tree.

    Every path the command changes must be a literal (no variable, glob,
    substitution or brace) that resolves outside the tree, through
    symlinks too. It may not hold a tree either. The script may run no
    command that makes links. Every directory the command may run in is
    known and outside the tree.
    """
    _scoped_preamble(name, st, bases)
    try:
        operands, target, recursive = readers.scoped_paths(name, words, i, _Ctx(st))
    except Dynamic as e:
        raise refuse(SCOPED_LITERAL % (name, e))
    except Unknown as e:
        raise refuse("`%s %s` is not an option the guard knows for %s" % (name, e, name))
    paths = [words[k] for k in operands] + ([words[target]] if target is not None else [])
    if name == "mv":
        _check_suffix(name, words, i, st)
    dest_dir = None
    if name == "mv":
        dest_dir = words[target].text if target is not None else (paths[-1].text if len(paths) >= 2 else None)
    _check_scoped_paths(_label(name, words, i), paths, bases, recursive, dest_dir, SCOPED_VERBS[name], st)


SCOPED_VERBS = {"rm": "deletes", "rmdir": "removes", "mv": "moves", "touch": "changes the times of",
                "chmod": "changes the mode of", "mkdir": "creates", "sed -i": "edits in place"}


def _check_sed_inplace(simple, words, i, st, bases):
    """True when sed -i edits only written-out files outside the tree and its program writes nothing else.

    The same rule as rm and the others. sed -i replaces each file it is
    given. With --follow-symlinks it writes through a symlink instead, so
    every file must resolve outside the tree on both readings.
    """
    try:
        opts, operands = readers.parse(readers.SED, words, i + 1, _Ctx(st))
    except (Unknown, Dynamic):
        return False
    if not any(o.key == "in-place" for o in opts) or any(o.key == "file" for o in opts):
        return False
    if any(o.key == "in-place" and o.value and ("/" in o.value or "*" in o.value) for o in opts):
        raise refuse("`sed -i` gets a backup suffix with a / or * in it, which names a path of its own")
    progs = [o.vword for o in opts if o.key == "expression"]
    if not progs:
        if not operands:
            return False
        progs, operands = [operands[0]], operands[1:]
    for k in progs:
        if k is None or words[k].dynamic or readers.sed_script_writes(words[k].text):
            return False
    if not operands:
        return False
    _scoped_preamble("sed -i", st, bases)
    _check_scoped_paths("sed -i", [words[k] for k in operands], bases, False, None, SCOPED_VERBS["sed -i"], st)
    return True


def _scoped_preamble(name, st, bases):
    if st.links:
        raise refuse("`%s` runs in a script that can also make links (ln, tar, unzip, rsync, git or cp with -a, -d, -l, -P, -r, -R or -s), "
                     "so a path outside the tree may lead into it" % name)
    if any(b is None for b in bases):
        raise refuse("`%s` runs after a cd the guard cannot follow, so it cannot tell where its paths point" % name)
    inside = next((b for b in bases if under_plainvoice(b)), None)
    if inside is not None:
        raise refuse("`%s` runs inside the .plainvoice tree" % name, write=True,
                     mention=Mention(inside, protected_where(inside) or "inside the .plainvoice tree", inside))


def _only_pwd(text, st):
    """True when every variable in text is $PWD and the script does not assign PWD itself."""
    refs = [m.group(1) or m.group(2) for m in _VAR_REF.finditer(text)]
    return bool(refs) and all(r == "PWD" for r in refs) and "PWD" not in st.values


def _check_scoped_paths(name, paths, bases, recursive, dest_dir, verb="changes", st=None):
    """Refuses unless every path is written out and leads outside the tree, holding none of it.

    name labels the call in the reason (rm -rf) and verb says what it does
    to a path (deletes). A word whose only expansion is $PWD ("$PWD"/build)
    counts as written out, once for each directory the command may run in.
    """
    if not paths:
        return
    roots = _tree_roots(bases)
    texts_of = []
    for w in paths:
        t = w.text
        vals = [t]
        if w.dynamic and st is not None and _only_pwd(_PWD_SUB.sub("$PWD", t), st):
            vals = _values(w, st)
        elif w.dynamic or w.subs:
            vals = None
        if not vals or any(any(c in v for c in "*?[{") or (v.startswith("~") and resolve(v, None) is None)
                               for v in vals):
            raise refuse(SCOPED_LITERAL % (name, t))
        texts_of.extend((v, t) for v in vals)
    for t, written in texts_of:
        for b in bases:
            texts = [t]
            if name == "mv" and dest_dir is not None and t != dest_dir:
                # A moved file lands in the destination directory under its own name.
                d = resolve(dest_dir, b)
                if d and os.path.isdir(d):
                    texts.append(os.path.join(dest_dir, os.path.basename(t.rstrip("/")) or t))
            for x in texts:
                full = os.path.normpath(os.path.join(b, os.path.expanduser(x)))
                real = resolve(x, b)
                for p in {full, real}:
                    if p is None:
                        raise refuse(SCOPED_LITERAL % (name, x))
                    if under_plainvoice(p):
                        what = ("`sed -i` edits the files it reads in place" if name == "sed -i" else
                                "`%s` %s a path in the plainvoice tree" % (name, verb))
                        raise refuse(what,
                                     Mention(x, protected_where(p) or "inside the .plainvoice tree", p), write=True)
                    if any(r == p or r.startswith(p.rstrip(os.sep) + os.sep) for r in roots):
                        if name.split()[0] in TREE_REMOVERS:
                            raise refuse(ROOT_REMOVED % (name, written, p, TREE_REMOVERS[name.split()[0]]), tail=False)
                        raise refuse("`%s` %s a directory that holds the plainvoice tree" % (name, verb),
                                     Mention(x, "a directory that holds the .plainvoice tree", p), write=True)
                    if recursive and os.path.isdir(p) and not os.path.islink(full) and _holds_tree(p):
                        raise refuse("`%s` %s a directory that holds a .plainvoice tree or is too big to search"
                                     % (name, verb), Mention(x, "a directory that holds a .plainvoice tree", p),
                                     write=True)


def _check_suffix(name, words, i, st):
    """Refuses a backup suffix (mv and cp -S) with a / in it, since the backup then lands on a path of its own."""
    spec = readers.CP if name == "cp" else readers.SCOPED["mv"]
    try:
        opts, _ = readers.parse(spec, words, i + 1, _Ctx(st))
    except (Unknown, Dynamic):
        return  # the parse that follows refuses what it cannot read
    for o in opts:
        if o.key == "suffix" and o.value is not None and "/" in o.value:
            raise refuse("`%s` gets a backup suffix with a / in it, which names a path of its own" % name)


def _check_copy(name, simple, words, i, st, bases):
    if name == "cp":
        _check_suffix(name, words, i, st)
    try:
        why, targets = _parse_or_refuse(lambda: readers.copy_targets(name, words, i, _Ctx(st)), name, words, i)
    except Refusal:
        dyn = next((w for w in words[i + 1:] if w.dynamic and not _Ctx(st).option_safe(w)), None)
        if dyn is None:
            raise
        raise refuse(CANNOT_SEE % dyn.text, tail=False)
    if why:
        raise refuse(why, _first_mention(simple, st))
    what = {"cp": "`cp` copies into a plainvoice piece", "rsync": "`rsync` copies into a plainvoice piece",
            "mkdir": "`mkdir` creates a directory in the plainvoice tree",
            "tee": "`tee` writes to a plainvoice piece"}[name]
    for text, word in targets:
        _check_target(text, word, st, bases, what, "`%s`" % name, work_ok=name == "cp")


GIT_TEXT_OPTS = {"-m", "--message", "--trailer"}
# The git commands whose -m is a message. Elsewhere -m is a number (grep, revert) or a mode.
GIT_MESSAGE_SUBS = {"commit", "tag", "merge", "notes", "stash"}
# Short options of those commands that take no value, so they may share a cluster with m (-am, -sm).
_GIT_CLUSTER = re.compile(r"-[asvqnepfi]*m.*")
GH_TEXT_OPTS = {"-t", "--title", "-b", "--body", "--notes", "-n"}
# Words that open or close a compound command. Output of one can go to a pipe or a file.
_COMPOUND = {"{", "}", "for", "while", "until", "do", "done", "if", "then", "else", "elif", "fi", "case",
             "esac", "select", "function", "coproc", "exec", "!", "time"}


def _plain_top(script):
    """True when a script is a plain list of commands: no pipe, subshell, group, loop, function or exec.

    In such a script the output of echo reaches only the terminal or a
    redirect of its own.
    """
    for simple in script:
        if simple.sep in ("|", "|&", "(", ")") or simple.funcdef:
            return False
        if any(w.text in _COMPOUND and not w.quoted for w in simple.words[:1]):
            return False
    return True


def _message_text(name, words, i):
    """Indexes of words that are message text for git or gh, never a path.

    Only git commit, tag, merge, notes and stash have one, found after the
    global options. A cluster of short options that ends in m (-am, -sm)
    takes the next word as its message. One with m inside (-mfix) holds it.
    """
    opts = GIT_TEXT_OPTS if name == "git" else GH_TEXT_OPTS if name == "gh" else None
    out = set()
    if not opts:
        return out
    start = i + 1
    if name == "git":
        start = _git_sub_index(words, i)
        if start is None or words[start].text not in GIT_MESSAGE_SUBS:
            return out
    for k in range(start + 1 if name == "git" else start, len(words)):
        t = words[k].text
        if t in opts:
            out.add(k + 1)
        elif "=" in t and t.split("=", 1)[0] in opts:
            out.add(k)
        elif name == "git" and _GIT_CLUSTER.fullmatch(t):
            out.add(k + 1 if t.endswith("m") and "m" not in t[1:-1] else k)
    return out


def _git_sub_index(words, i):
    """The index of git's subcommand after its global options, or None when the guard cannot tell."""
    k, n = i + 1, len(words)
    while k < n and words[k].text.startswith("-"):
        t = words[k].text
        if words[k].dynamic:
            return None
        if t in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"):
            k += 1
        k += 1
    return k if k < n and not words[k].dynamic else None


def _program_text(name, words, i, st):
    """Indexes of sed program words that name the tree only as text.

    Applies when the program writes no file and runs nothing (no w, W or e)
    and every file operand is a written-out path outside the tree.
    """
    if name != "sed":
        return set()
    try:
        opts, operands = readers.parse(readers.SED, words, i + 1, _Ctx(st))
    except (Unknown, Dynamic):
        return set()
    if any(o.key == "file" for o in opts):
        return set()
    progs = [o.vword for o in opts if o.key == "expression"]
    if not progs:
        if not operands:
            return set()
        progs, operands = [operands[0]], operands[1:]
    for k in progs:
        if k is None or words[k].dynamic or readers.sed_script_writes(words[k].text):
            return set()
    for k in operands:
        w = words[k]
        if w.dynamic or w.subs or any(c in w.text for c in "*?[{"):
            return set()
        for b in st.bases:
            real = resolve(w.text, b) if b else None
            if real is None or under_plainvoice(real) or _word_names_tree(w, st):
                return set()
    return set(progs)


# The pv arguments that name a path pv writes to or keeps. pv writes everything else it writes inside
# the piece it is told about, which is its job. A path given here must not lead into a piece. The
# draft path pv piece new records must not lead into the .plainvoice tree at all.
#   subcommand          flag      what pv does with it                 function       may not lead into
#   eval reader-doc     --out     writes the blind test document       cmd_reader_doc a piece
#   eval reader-doc     --key     writes the key of the test document  cmd_reader_doc a piece
#   (every subcommand)  --voice   writes the voice store: corpus, rules, teach items, dials, metrics.json
#                                 and the habit cache that any command that reads the voice may refresh
#   piece new           --draft   records it as the new piece's draft  cmd_piece_new  the tree
PV_PATH_WRITES = (
    (("eval", "reader-doc"), "--out", "writes the blind test document there", "cmd_reader_doc", "piece"),
    (("eval", "reader-doc"), "--key", "writes the key of the test document there", "cmd_reader_doc", "piece"),
    ((), "--voice", "writes the voice store and its caches there", None, "piece"),
    (("piece", "new"), "--draft", "records that path as the draft of the new piece", "cmd_piece_new", "tree"),
)

PV_PATH_FIX = {
    "piece": "Give it a path outside the piece",
    "tree": "A draft lives outside the .plainvoice tree. Give it the path of the draft file",
}


def _check_pv(args, st, bases):
    """Refuses a pv call that would write a path given on its command line into a piece.

    argparse takes the last of a repeated option and expands a unique
    prefix (--voi for --voice). So every word that may be read as one of
    the flags is a candidate. A candidate that leads where the row forbids
    is then read with pv's own parser (build_parser). The call is refused
    when pv would act on it in the row's subcommand. A call pv's parser
    rejects writes nothing.
    """
    rows = {flag: (sub, what, func, scope) for sub, flag, what, func, scope in PV_PATH_WRITES}
    found = []
    k, n = 0, len(args)
    while k < n:
        w = args[k]
        if w.text == "--" and not w.quoted:
            break
        for flag in rows:
            hit, attached = _pv_flag(w.text, flag)
            if not hit:
                continue
            if attached is not None:
                found.append((flag, w, attached))
            elif k + 1 < n:
                found.append((flag, args[k + 1], args[k + 1].text))
        k += 1
    for flag, value, text in found:
        sub, what, func, scope = rows[flag]
        label = "pv %s" % " ".join(sub + (flag,))
        if value.dynamic or value.subs:
            if func is None or _pv_subcommand(args) in (func, "unknown"):
                raise refuse("`%s` gets `%s`, a path the guard cannot see. pv %s. Write the path out"
                             % (label, value.text, what), tail=False)
            continue
        for b in bases:
            real = resolve(text, b) if b else None
            if real is None:
                where = "a path the guard cannot resolve"
            elif scope == "tree":
                where = "inside the .plainvoice tree" if under_plainvoice(real) else None
            else:
                where = protected_where(real)
            if where and _pv_acts_on(args, flag, text, func):
                raise refuse("`%s` gets `%s`, which is %s. pv %s. %s" % (label, text, where, what, PV_PATH_FIX[scope]),
                             tail=False)


def _pv_parse(texts):
    """pv's own parse of texts: the namespace, "exit" when pv stops on its arguments or None when it cannot be asked."""
    try:
        from plainvoice.cli import build_parser
    except Exception:  # noqa: BLE001 (no library to ask)
        return None
    import contextlib
    import io
    sink = io.StringIO()
    try:
        with contextlib.redirect_stderr(sink), contextlib.redirect_stdout(sink):
            return build_parser().parse_args(texts)
    except SystemExit:
        return "exit"
    except Exception:  # noqa: BLE001
        return None


def _func_name(ns):
    return getattr(getattr(ns, "func", None), "__name__", None)


def _pv_subcommand(args):
    """The function pv runs for args, with every word the guard cannot see read as a plain value.

    "exit" when pv stops on its arguments, "unknown" when the parse cannot tell.
    """
    ns = _pv_parse(["x" if (w.dynamic or w.subs) else w.text for w in args])
    if ns is None:
        return "unknown"
    if ns == "exit":
        return "exit"
    return _func_name(ns) or "unknown"


def _pv_flag(t, flag):
    """(True, the value written after = or None) when argparse may read the word t as flag."""
    if not t.startswith("--") or len(t) < 3:
        return False, None
    name, eq, val = t.partition("=")
    if len(name) >= 3 and flag.startswith(name):
        return True, (val if eq else None)
    return False, None


def _pv_acts_on(args, flag, text, func=None):
    """True when pv's own parser reads text as the value of flag, in function func when it is given.

    True too when it cannot be asked.
    """
    if any(w.dynamic or w.subs for w in args):
        return func is None or _pv_subcommand(args) in (func, "unknown")
    ns = _pv_parse([w.text for w in args])
    if ns is None:
        return True
    if ns == "exit":
        return False  # pv stops on its own arguments and writes nothing
    if func is not None and _func_name(ns) != func:
        return False
    return getattr(ns, flag[2:], None) == text


def _is_pv(words, i):
    return _pv_args(words, i) is not None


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


_CODE_RUNNER = re.compile(r"python[0-9.]*|node|perl|ruby|bash|sh|zsh|dash")


def _python_c_decision(words, i):
    """A python -c body that imports plainvoice and names waive or approve, else None."""
    if i >= len(words) or not re.fullmatch(r"python[0-9.]*", os.path.basename(words[i].text)):
        return None
    for k in range(i + 1, len(words) - 1):
        if words[k].text == "-c":
            body = words[k + 1].text
            if _PV_CODE.search(body) and _DECISION_WORD.search(body):
                return body
            return None
    return None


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


class Decision:
    """A pv waive or pv brief approve a command would run.

    kind is waive, approve or raw. argv holds the words after pv when every
    one is written out, so the caller can read them with pv's own parser.
    raw is a call the guard cannot read word for word (a variable, a
    substitution, plainvoice code in python3 -c). note says what it is.
    """

    __slots__ = ("kind", "argv", "note", "replaced")

    def __init__(self, kind, argv=None, note=None):
        self.kind, self.argv, self.note = kind, argv, note
        self.replaced = False  # run under exec, which puts pv in place of the shell that runs the command


_DECISION_WORD = re.compile(r"(?i)waive|approve")


def _maybe_decision(texts):
    """True when the positional words of a pv call could name waive or brief approve, prefixes included."""
    if not texts:
        return False
    first = texts[0]
    if first and "waive".startswith(first) and len(first) >= 2:
        return True
    return first == "brief" and len(texts) > 1 and "approve".startswith(texts[1]) and len(texts[1]) >= 2


_PV_CODE = re.compile(r"(?<![\w.-])(?:pv|plainvoice)(?![\w-])")


def _decision_of(simple, mentions):
    d = _read_decision(simple, mentions)
    if d is not None:
        d.replaced = any(v[0] == "exec" for v in command_at(simple.words)[2])
    return d


def _read_decision(simple, mentions):
    words = simple.words
    i, name, via = command_at(words)
    if name is None:
        return None
    body = _python_c_decision(words, i)
    if body is not None:
        return Decision("raw", note="pv or plainvoice code run by python3 -c")
    if mentions and _CODE_RUNNER.fullmatch(os.path.basename(name)) and any(
            _PV_CODE.search(t) and _DECISION_WORD.search(t) for t, _ in simple.heredocs):
        return Decision("raw", note="a %s script read from a heredoc that runs pv" % os.path.basename(name))
    args = _pv_args(words, i)
    if args is None and i < len(words) and words[i].dynamic and words[i].text.endswith("/pv") and not words[i].subs:
        args = words[i + 1:]  # "$PLUG"/bin/pv: where pv lives is a variable, its words are written out
    if args is None:
        if i < len(words) and words[i].dynamic and mentions:
            return Decision("raw", note="a program named by `%s`, which the guard cannot see" % words[i].text)
        if mentions:
            # pv behind a program the guard does not read as a wrapper (setsid, flock, ssh host): its words
            # are pv's own when they are written out.
            k = next((k for k in range(i + 1, len(words)) if not words[k].dynamic and words[k].text
                      and os.path.basename(words[k].text) == "pv"), None)
            if k is not None:
                rest = words[k + 1:]
                if any(w.dynamic or w.subs for w in rest):
                    return Decision("raw", note="pv run by `%s` with words the guard cannot see" % name)
                texts = [rest[j].text for j in _positional_indexes(rest, 0, PV_VALUE_OPTS)]
                if _maybe_decision(texts):
                    return Decision("pv", argv=[w.text for w in rest])
        return None
    if any(v[0] == "xargs" for v in via):
        return Decision("raw", note="pv with words xargs reads from its input") if mentions else None
    if any(w.dynamic or w.subs for w in args):
        return Decision("raw", note="pv with words the guard cannot see") if mentions else None
    texts = [args[k].text for k in _positional_indexes(args, 0, PV_VALUE_OPTS)]
    if not _maybe_decision(texts):
        return None
    return Decision("pv", argv=[w.text for w in args])


def author_decisions(cmd):
    """The pv waive and pv brief approve calls a command would run.

    Returns (decisions, unreadable). A decision of kind pv still has to be
    read with pv's own parser (consent.parse_decision), which says whether
    it is one and what it records. unreadable is True when the command did
    not parse and its text holds pv with waive or approve, so the caller
    can still put it to the author.
    """
    flat = cmd.lower()
    mentions = bool(_DECISION_WORD.search(flat))
    try:
        script = shellparse.parse(cmd)
        found = [d for d in (_decision_of(s, mentions) for s, _ in walk(script)) if d is not None]
    except ParseError:
        return [], ("pv" in flat and mentions)
    return found, False


# A plain pv command ------------------------------------------------------------------

# Readers a plain pv command may pipe its output through. None of them writes a file without a redirect.
PLAIN_READERS = {"tail", "head", "grep", "jq", "cat", "wc", "sort", "uniq", "cut", "tr", "nl", "column"}


def plain_pv(cmd):
    """True when a command runs pv and nothing else that can write.

    Every simple command is pv, a reader from PLAIN_READERS or cd, every
    word is written out, nothing runs in a substitution or a nested shell
    and output goes only to the terminal, a pipe or /dev/null. A change to
    the tree that such a command makes is pv's own (see recordwatch).
    """
    if len(cmd) > MAX_LEN:
        return False
    try:
        script = shellparse.parse(cmd)
    except ParseError:
        return False
    seen = False
    for simple in script:
        words = simple.words
        if not words or simple.funcdef or simple.subs or simple.sep in ("(", ")"):
            return False
        if any(w.dynamic or w.subs for w in words):
            return False
        head = words[0]
        if head.quoted and head.text != os.path.basename(head.text):
            return False
        if _pv_args(words, 0) is not None and not is_assignment(head.text):
            seen = True
        elif head.text == "cd" and len(words) <= 2:
            pass
        elif head.text not in PLAIN_READERS:
            return False
        for op, w in simple.redirects:
            if op in ("<", "<<", "<<-", "<<<"):
                continue
            if w is not None and op == ">&" and (w.text.isdigit() or w.text == "-"):
                continue
            if w is not None and op in (">", ">>", ">|", "&>", "&>>") and w.text == "/dev/null" and not w.dynamic:
                continue
            return False
    return seen
