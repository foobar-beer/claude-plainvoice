"""What a Bash command does to a plainvoice piece and which author decisions it makes.

Two readings of one command, both built on shellparse.

check decides whether a command may run. It first asks whether the script
names the .plainvoice tree: a word, a redirect target or a heredoc that
holds a .plainvoice path component, a path that resolves into the tree
through a symlink or a glob, or a working directory inside the tree. A
script that does not name the tree runs, whatever it does.

A script that names the tree may only read. Every simple command in it,
the bodies of loops, pipelines, substitutions, bash -c and eval included,
has to be one the guard trusts: pv itself, a shell builtin that changes no
file (cd, echo, printf, test, read, set, export and the like), a reader
(cat, jq, grep and the rest of readers.PURE, or one of readers.CHECKS with
its options parsed and checked), one of the git commands in
readers.GIT_SUBS, python3 or node code that passes the write scan in
codescan, or cp, rsync, mkdir or tee writing outside the tree. Anything else
is refused by name. So is an output redirect into the tree or to a path the
guard cannot see. This part fails closed: a script that names the tree and
cannot be read safely is refused.

author_decisions finds the pv waive and pv brief approve calls a command
would actually run. It looks only at command position, so a word that only
mentions them (a grep pattern, an echo argument, a commit message, a heredoc
going to a file) is not a call.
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
COPY_OUT = {"cp", "rsync", "mkdir", "tee"}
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
                "gzip": "replaces files", "gunzip": "replaces files", "bzip2": "replaces files", "xz": "replaces files",
                "zstd": "writes files", "curl": "writes files", "wget": "writes files", "shuf": "writes files",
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
SSH_VALUE_OPTS = {"-p", "-i", "-l", "-o", "-F", "-J", "-L", "-R", "-D", "-b", "-c", "-e", "-m", "-O", "-Q",
                  "-S", "-W", "-w", "-E", "-B", "-I"}
PV_VALUE_OPTS = {"--quote", "--draft", "--piece", "--voice", "--lines", "--only", "--out", "--key"}

UNSAFE = ("plainvoice refused this command. It touches a plainvoice piece and could not be read safely "
          "(%s). Run it as plain commands the guard can read, or use the pv command that does the job.")
REFUSED = "plainvoice refused this command. %s."
NAMES = " It names %s, which is %s."
TAIL = (" Only pv writes the audit record (pv audit ingest, pv waive and pv external run), so it shows what the "
        "instruments and the author did. The draft and brief.json are changed with the Write and Edit tools.")
SCRIPT = "a script that names a plainvoice piece"
NOT_TRUSTED = "`%s` is not a command pv trusts in " + SCRIPT
READ_HINT = ". If it only reads, read the piece with cat, jq, grep, sed -n or pv"
ONLY_READ = ". A script that names a plainvoice piece may only read"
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
    for m in itertools.islice(glob.iglob(pattern), GLOB_CAP):
        where = protected_where(os.path.realpath(m))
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
        for m in itertools.islice(glob.iglob(pattern), GLOB_CAP):
            if under_plainvoice(os.path.realpath(m)):
                return True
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
    """A command names a protected path in a way only pv may."""


class Unsafe(Exception):
    """A command touches the tree and the guard cannot read it safely."""


def refuse(what, mention=None, tail=True):
    """The reason for a refusal: what this command does, the path it names and how to do it instead."""
    named = NAMES % (mention.text, mention.where) if mention is not None else ""
    return Refusal((REFUSED % what) + named + (TAIL if tail else ""))


def _unsafe(why):
    return Unsafe(UNSAFE % why)


def check(cmd, cwd):
    """The deny reason for a Bash command, else None. It never raises.

    A script that names the tree is read fail closed. Any other script runs.
    """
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
        _run(script, _State((base,), values), 0, _check_simple)
    except (Refusal, Unsafe) as e:
        return str(e)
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

    def __init__(self, bases, values, funcs=None):
        self.bases = tuple(bases)
        self.values = values
        self.funcs = {} if funcs is None else funcs  # function name -> the bases its body was read with

    def child(self):
        return _State(self.bases, self.values, dict(self.funcs))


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
        for sub in nested(simple, depth):
            _run(sub, st.child(), depth + 1, fn)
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
                        found.add(resolve(t, b))
    st.bases = tuple(found) if len(found) <= MAX_BASES else (None,)


# Variables --------------------------------------------------------------------

_VAR_REF = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")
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


def _values(word, st, cap=16):
    """Every text a word may expand to, or None when the guard cannot know them."""
    if not word.dynamic:
        return [word.text]
    if word.subs or "`" in word.text:
        return None
    t = word.text
    refs = list(_VAR_REF.finditer(t))
    rest = _VAR_REF.sub("", t)
    if not refs or "$" in rest:
        return None
    choices = []
    for m in refs:
        name = m.group(1) or m.group(2)
        v = st.values.get(name)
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
                names = readers.glob_names(t, self.st.bases)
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

    def look(simple, st, depth):
        if found:
            return
        words = simple.words
        i, name, _ = command_at(words)
        skip = _message_text(name, words, i)
        for k, w in enumerate(words):
            if k not in skip and (_word_names_tree(w, st) or _text_reaches_tree(w.text, st, budget, listings)):
                found.append(w.text)
                return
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


def _first_mention(simple, st):
    """A Mention of the tree in a simple command, for the reason, else None. The command word is not one."""
    i, _, _ = command_at(simple.words)
    for k, w in enumerate(simple.words):
        if k == i:
            continue
        for t in (_values(w, st) or [w.text]):
            for b in st.bases:
                ms = mentions_in(t, b, w.dynamic and _values(w, st) is None)
                if ms:
                    return ms[0]
    return None


# The allowlist ------------------------------------------------------------------

def _label(name, words, i):
    """How to name a call in a reason: the program and its first option or its script."""
    nxt = words[i + 1].text if i + 1 < len(words) else ""
    if nxt.startswith("-") and nxt != "--" and len(nxt) <= 24:
        return "%s %s" % (name, nxt)
    return name


def _not_trusted(name, words, i):
    label = _label(name, words, i)
    verb = WRITER_VERBS.get(name)
    if verb:
        return (NOT_TRUSTED % label) + ". It " + verb
    return (NOT_TRUSTED % label) + READ_HINT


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
            raise refuse(_not_trusted(wname, words, start), _first_mention(simple, st))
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
    if pv or name in NAVIGATE or name == "eval":
        return
    ctx = _Ctx(st)
    if name in BUILTINS or name in readers.PURE:
        if name in ("mapfile", "readarray") and any(_short_has(w, "C") for w in words[i + 1:]):
            raise refuse("`%s -C` runs a callback the guard cannot check" % name)
        return
    if name in readers.CHECKS:
        why = _parse_or_refuse(lambda: readers.CHECKS[name](words, i, ctx), name, words, i)
        if why:
            raise refuse(why + ONLY_READ, _first_mention(simple, st))
        return
    if name == "git":
        why = _parse_or_refuse(lambda: readers.check_git(words, i, ctx), name, words, i)
        if why:
            config = why.startswith("`git -c")
            raise refuse(why + (". Drop the setting or use --no-pager" if "pager" in why
                                else ". Drop the setting" if config else ONLY_READ),
                         None if config else _first_mention(simple, st), tail=not config)
        return
    if re.fullmatch(r"python[0-9.]*", name):
        return _check_python(name, simple, words, i, st)
    if name == "node":
        return _check_node(simple, words, i, st)
    if name in SHELLS:
        return _check_shell(name, simple, words, i, st)
    if name in COPY_OUT:
        return _check_copy(name, simple, words, i, st, bases)
    if name == "patch":
        why = _parse_or_refuse(lambda: readers.check_patch(words, i, ctx), name, words, i)
        if why:
            raise refuse(why, _first_mention(simple, st))
        return
    raise refuse(_not_trusted(name, words, i), _first_mention(simple, st))


def _parse_or_refuse(fn, name, words, i):
    """Runs a reader check and turns an unknown option or an unreadable word into a refusal."""
    try:
        return fn()
    except Unknown as e:
        raise refuse("`%s %s` is not an option the guard knows for %s, so it cannot tell whether it writes. Run "
                     "the read without it" % (name, e, name))
    except Dynamic as e:
        raise refuse("the guard cannot see what `%s` holds. %s has options that write, so a word it cannot "
                     "read may be one of them. Write the value out" % (e, name))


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


def _check_target(text, word, st, bases, what, label):
    """Raises when a path a command writes to may lie in the tree or cannot be seen.

    text is the path as written. It is the whole word or, for an option
    with its value attached, the end of it.
    """
    texts = [text]
    if word.dynamic:
        vals = _values(word, st)
        if vals is None:
            raise refuse(CANNOT_SEE % text)
        prefix = word.text[:len(word.text) - len(text)] if word.text.endswith(text) else ""
        texts = [v[len(prefix):] for v in vals if v.startswith(prefix)]
    for t in texts:
        if t in ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty", "-") or re.fullmatch(r"/dev/fd/\d+", t):
            continue
        for b in bases:
            real = resolve(t, b)
            if real is None:
                if t.startswith("~"):
                    raise refuse(what, Mention(t, "a path the guard cannot resolve", None))
                raise _unsafe("%s writes to `%s`, a relative path after a cd the guard cannot follow" % (label, t))
            if under_plainvoice(real):
                raise refuse(what, Mention(t, protected_where(real) or "inside the .plainvoice tree", real))
            if any(c in t for c in "*?[{"):
                hit = glob_hit(t, b)
                if hit:
                    raise refuse(what, Mention(t, hit, real))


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
                     % (name, name), m)
    if name in readers.CHECKS or name == "git":
        raise refuse("`xargs %s` hands %s words from its input, which can be options that write. Name the "
                     "files in the command instead" % (name, name), m)
    if name in SHELLS or name in OTHER_SHELLS or name in ("eval", "node") or re.fullmatch(r"python[0-9.]*", name):
        raise refuse("`xargs %s` runs code made from its input, which the guard cannot see" % name, m)
    raise refuse(_not_trusted(name, words, i), m)


PY_SPEC = "bBdEhiIOPqsSuvVx"


def _check_python(name, simple, words, i, st):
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
            if c in "XW":
                if j + 1 >= len(t):
                    k += 1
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
                raise refuse("`%s -m json.tool` writes its output to the file named second (`%s`)%s"
                             % (name, pos[1].text, ONLY_READ), _first_mention(simple, st))
            if any(w.dynamic for w in args):
                raise refuse("the guard cannot see what `%s` gives json.tool" % next(w.text for w in args if w.dynamic))
            return
        raise refuse("`%s -m %s` runs a module the guard cannot read. It is not a command pv trusts in %s"
                     % (name, module, SCRIPT), _first_mention(simple, st))
    if body is None and script is not None and script != "-":
        raise refuse("`%s %s` runs a script the guard cannot read. It is not a command pv trusts in %s"
                     % (name, words[script].text, SCRIPT), _first_mention(simple, st))
    if body is None:
        body = _stdin_code(simple)
        if body is None:
            raise refuse("`%s` reads code from its input, which the guard cannot see" % name)
    _scan_body(name, "-c", codescan.python_writes(body), codescan.reads_argv(body), args, simple, st)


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
                         % (t, SCRIPT), _first_mention(simple, st))
        args = words[k + (1 if t == "-" else 0):]
        break
    if body is None:
        body = _stdin_code(simple)
        if body is None:
            raise refuse("`node` reads code from its input, which the guard cannot see")
    _scan_body("node", "-e", codescan.node_writes(body), codescan.reads_argv(body, node=True), args, simple, st)


def _stdin_code(simple):
    stdin = [text for text, _ in simple.heredocs]
    stdin += [w.text for op, w in simple.redirects if op == "<<<" and w is not None]
    return "\n".join(stdin) if stdin else None


def _scan_body(name, flag, why, argv, args, simple, st):
    if why:
        raise refuse("`%s %s` code may write a file or run a program (it holds %s)%s" % (name, flag, why, ONLY_READ),
                     _first_mention(simple, st))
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
                     % (name, words[operands[0]].text, SCRIPT), _first_mention(simple, st))
    if _stdin_code(simple) is None:
        raise refuse("`%s` reads commands from its input, which the guard cannot see" % name)


def _check_copy(name, simple, words, i, st, bases):
    try:
        why, targets = _parse_or_refuse(lambda: readers.copy_targets(name, words, i, _Ctx(st)), name, words, i)
    except Refusal:
        dyn = next((w for w in words[i + 1:] if w.dynamic and not _Ctx(st).option_safe(w)), None)
        if dyn is None:
            raise
        raise refuse(CANNOT_SEE % dyn.text)
    if why:
        raise refuse(why + ONLY_READ, _first_mention(simple, st))
    what = {"cp": "`cp` copies into a plainvoice piece", "rsync": "`rsync` copies into a plainvoice piece",
            "mkdir": "`mkdir` creates a directory in the plainvoice tree",
            "tee": "`tee` writes to a plainvoice piece"}[name]
    for text, word in targets:
        _check_target(text, word, st, bases, what, "`%s`" % name)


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
