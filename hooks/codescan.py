"""Whether a python3 or node body may write a file or run a program.

The floor guard lets python3 -c and node -e code read a plainvoice piece when
the code holds no write call. It cannot run the code, so it reads it.
Whatever it cannot follow counts as a write. Each scan returns the first
thing it found, for the reason the model reads, or None when the body only
reads.

The python scan allows a short list of modules and refuses every other
import, since a library writes files without calling open() in the body. It
refuses the calls that write or run (open with a write mode, write_text,
os.remove, shutil, subprocess and the like) and every dynamic way to reach
them: getattr and its relatives, __import__, importlib, sys.modules,
builtins, globals, exec, eval, compile, dunder attributes, a name bound to
open and the os module handed around as a value.

The node scan does the same for require. A module object (fs, process and
the other built-in modules node -e offers as globals) may only be used as
module.name. Bracket access on one, passing one to a function, spreading
one or binding require itself to a name is refused, so a name spelled at
run time cannot reach a write.

Every pattern is a plain alternation or a character class, so each scan is
linear in the length of the body.
"""

import re

PY_MODULES = {"json", "sys", "os", "re", "pathlib", "collections", "itertools", "functools", "math",
              "statistics", "string", "textwrap", "datetime", "time", "csv", "hashlib", "base64", "binascii",
              "unicodedata", "difflib", "pprint", "glob", "fnmatch", "typing", "dataclasses", "enum",
              "decimal", "fractions", "random", "shlex", "html", "heapq", "bisect", "copy", "struct", "io",
              "codecs", "locale", "calendar", "uuid", "ast"}
OS_READ = {"path", "listdir", "scandir", "walk", "stat", "lstat", "fstat", "getcwd", "getcwdb", "environ",
           "environb", "getenv", "sep", "altsep", "linesep", "pathsep", "curdir", "pardir", "extsep", "devnull",
           "fspath", "fsdecode", "fsencode", "name", "access", "cpu_count", "getpid", "get_terminal_size",
           "isatty", "strerror", "R_OK", "F_OK", "X_OK", "W_OK"}

_PY_IMPORT = re.compile(r"^[ \t]*import[ \t]+([^\n;#]+)|^[ \t]*from[ \t]+([\w.]+)[ \t]+import[ \t]+([^\n;#]+)"
                        r"|;[ \t]*import[ \t]+([^\n;#]+)|;[ \t]*from[ \t]+([\w.]+)[ \t]+import[ \t]+([^\n;#]+)",
                        re.M)
_PY_IMPORT_LINE = re.compile(r"(?:^|;)[ \t]*(?:from[ \t]+[\w.]+[ \t]+)?import[ \t]+[^\n;#]*", re.M)
_PY_WORDS = re.compile(r"\b(write_text|write_bytes|unlink|rmtree|rename|renames|removedirs|rmdir|mkdir|makedirs|"
                       r"touch|chmod|lchmod|chown|symlink_to|hardlink_to|link_to|truncate|utime|fdopen|FileIO|"
                       r"subprocess|shutil|sqlite3|dbm|shelve|tarfile|zipfile|ctypes|importlib|__import__|mmap|"
                       r"pty|system|popen|startfile|spawn[a-z]*|exec[lv][a-z]*|getattr|setattr|delattr|hasattr|"
                       r"attrgetter|methodcaller|__builtins__|builtins|globals|locals|vars|fileinput|logging|"
                       r"FileHandler|urllib|urlretrieve|breakpoint)\b")
_PY_BARE = re.compile(r"(?<![\w.])(exec|eval|compile|help)\b")
_PY_DUNDER = re.compile(r"__(?!(?:name|main|file|doc|init)__)\w+__")
_PY_SYSMOD = re.compile(r"\bsys\s*\.\s*modules\b")
_PY_OS = re.compile(r"\bos\s*\.\s*([A-Za-z_][A-Za-z0-9_]*)")
_PY_MODULE_VALUE = re.compile(r"(?<![\w.])(os|sys|io|codecs)\b(?!\s*\.)")
_PY_OPEN_REF = re.compile(r"\bopen\b(?!\s*\()")
_PY_OPEN = re.compile(r"\bopen\s*\(")
_PY_ARGV = re.compile(r"\bargv\b")


def python_writes(body):
    """What in Python code may write a file or run a program, else None. When in doubt it answers."""
    for m in _PY_IMPORT.finditer(body):
        names = [g for g in (m.group(1), m.group(4)) if g]
        if names:
            for part in names[0].replace("(", " ").replace(")", " ").split(","):
                mod = part.strip().split(" ")[0].split(".")[0]
                if mod and mod not in PY_MODULES:
                    return "import %s" % mod
                if mod == "os" and re.search(r"\bas\b", part):
                    return "import os as"
            continue
        mod, what = (m.group(2), m.group(3)) if m.group(2) else (m.group(5), m.group(6))
        if mod.split(".")[0] not in PY_MODULES:
            return "from %s import" % mod
        if mod == "os":
            for part in what.replace("(", " ").replace(")", " ").split(","):
                name = part.strip().split(" ")[0]
                if name and name not in OS_READ:
                    return "from os import %s" % name
    for rx in (_PY_WORDS, _PY_BARE):
        m = rx.search(body)
        if m:
            return m.group(1)
    m = _PY_DUNDER.search(body)
    if m:
        return m.group(0)
    if _PY_SYSMOD.search(body):
        return "sys.modules"
    for m in _PY_OS.finditer(body):
        if m.group(1) not in OS_READ:
            return "os.%s" % m.group(1)
    m = _PY_MODULE_VALUE.search(_PY_IMPORT_LINE.sub(" ", blank_strings(body, python=True)))
    if m:
        return "the %s module used as a value" % m.group(1)
    if re.search(r"\.replace\b", body) and ("Path" in body or "pathlib" in body):
        return "Path.replace"
    if _PY_OPEN_REF.search(body):
        return "a name bound to open"
    for n, m in enumerate(_PY_OPEN.finditer(body)):
        why = "more open( calls than the guard reads" if n >= MAX_CALLS else _open_mode(body, m)
        if why:
            return why
    return None


def _open_mode(body, m):
    """Why one open( call may write, else None."""
    # p.open(mode) takes the mode first. open(), io.open() and codecs.open() take the file first.
    j = m.start() - 1
    while j >= 0 and body[j] in " \t":
        j -= 1
    method = j >= 0 and body[j] == "."
    if method:
        k = j - 1
        while k >= 0 and (body[k].isalnum() or body[k] == "_"):
            k -= 1
        method = body[k + 1:j].strip() not in ("io", "codecs")
    args = call_args(body, m.end())
    if args is None:
        return "an open( the guard cannot read"
    if any(a.startswith("*") for a in args):
        return "open(*"
    if any(re.match(r"opener\s*=", a) for a in args):
        return "open( with an opener"
    pos = [a for a in args if not re.match(r"[A-Za-z_]\w*\s*=", a)]
    mode = next((a.split("=", 1)[1].strip() for a in args if re.match(r"mode\s*=", a)), None)
    if mode is None:
        at = 0 if method else 1
        mode = pos[at] if len(pos) > at else None
    if mode is None:
        return None
    lit = re.fullmatch(r"[rbuRBU]*(['\"])([^'\"]*)\1", mode)
    if lit is None:
        return "an open( with a mode the guard cannot read"
    if set(lit.group(2)) & set("wax+"):
        return "open( with mode %s" % lit.group(2)
    return None


NODE_MODULES = {"fs", "path", "os", "util", "readline", "crypto", "string_decoder", "url", "querystring",
                "assert", "events", "buffer", "fs/promises"}
# Module objects node -e offers as globals. Each may only be used as module.name.
NODE_GLOBAL_MODULES = {"fs", "path", "os", "util", "readline", "crypto", "string_decoder", "url", "querystring",
                       "assert", "events", "buffer", "process", "require", "module"}
_NODE_WORDS = re.compile(r"\b(writeFile\w*|appendFile\w*|unlink\w*|rename\w*|rm|rmSync|rmdir\w*|mkdir\w*|"
                         r"mkdtemp\w*|copyFile\w*|cp|cpSync|symlink\w*|link|linkSync|truncate\w*|ftruncate\w*|"
                         r"chmod\w*|fchmod\w*|lchmod\w*|chown\w*|fchown\w*|lchown\w*|utimes\w*|futimes\w*|"
                         r"lutimes\w*|createWriteStream|WriteStream|SyncWriteStream|child_process|exec\w*|spawn\w*|fork|eval|Function|binding|"
                         r"dlopen|vm|worker_threads|Worker|globalThis|global|constructor|__proto__|prototype|"
                         r"mainModule|getBuiltinModule|Reflect|Proxy|inspector|repl|cluster|wasi|v8|http|https|"
                         r"http2|net|tls|dgram|dns|tty|trace_events|createRequire|_load|_resolveFilename)\b")
_NODE_REQUIRE = re.compile(r"\brequire\s*\(\s*(?:(['\"])([^'\"]*)\1\s*\)|)")
_NODE_IMPORT_FROM = re.compile(r"\bfrom\s*(['\"])([^'\"]*)\1|\bimport\s*(['\"])([^'\"]*)\3")
_NODE_BIND = re.compile(r"([A-Za-z_$][\w$]*)\s*=(?![=>])\s*(?:require\s*\(|([A-Za-z_$][\w$]*)\s*(?=[;,\n)]|$))")
_NODE_OPEN = re.compile(r"\bopen(?:Sync)?\s*\(")
_NODE_ARGV = re.compile(r"\bprocess\s*\.\s*argv\b")
_NODE_ENUM = re.compile(r"\bObject\s*\.\s*(values|entries|assign|getOwnPropertyDescriptors?|getOwnPropertyNames|"
                        r"fromEntries|getPrototypeOf|setPrototypeOf|defineProperty)\b")


def node_writes(body):
    """What in Node code may write a file or run a program, else None. When in doubt it answers."""
    for m in _NODE_REQUIRE.finditer(body):
        if m.group(2) is None:
            return "require( with a name the guard cannot read"
        if m.group(2).replace("node:", "", 1) not in NODE_MODULES:
            return "require('%s')" % m.group(2)
    for m in _NODE_IMPORT_FROM.finditer(body):
        mod = (m.group(2) or m.group(4)).replace("node:", "", 1)
        if mod not in NODE_MODULES:
            return "import of %s" % mod
    if re.search(r"\bimport\s*\(", body):
        return "import("
    m = _NODE_WORDS.search(body) or _NODE_ENUM.search(body)
    if m:
        return m.group(0)
    if re.search(r"\bwith\s*\(", body):
        return "with ("
    if re.search(r"\[\s*`", body) or re.search(r"\{\s*\[", body):
        return "a computed property name"
    if re.search(r"\bnew\s*\(", body):
        return "new ("
    if re.search(r"\bthis\s*\[", body):
        return "bracket access on this"
    why = _module_values(body)
    if why:
        return why
    for n, m in enumerate(_NODE_OPEN.finditer(body)):
        if n >= MAX_CALLS:
            return "more open( calls than the guard reads"
        args = call_args(body, m.end())
        if args is None:
            return "an open( the guard cannot read"
        if len(args) < 2:
            continue
        lit = re.fullmatch(r"(['\"`])([^'\"`]*)\1", args[1])
        if lit is None or set(lit.group(2)) & set("wa+"):
            return "open( with flags %s" % args[1]
    return None


_AFTER_DOT = re.compile(r"\s*\.\s*[A-Za-z_$]")
_AFTER_CALL = re.compile(r"\s*\(")
_AFTER_BIND = re.compile(r"\s*=(?![=>])")
_AFTER_END = re.compile(r"\s*(?:[;,\n)]|$)")
MAX_CALLS = 200


def _char_before(body, i):
    """The last two characters before i that are not blanks."""
    j = i - 1
    while j >= 0 and body[j] in " \t\r\n":
        j -= 1
    return body[max(0, j - 1):j + 1]


def blank_strings(body, python=False):
    """The body with the text inside string literals blanked, so names in it are not read as code.

    A JavaScript template that holds ${ stays as it is, since its
    expressions are code. One forward pass.
    """
    out, i, n = [], 0, len(body)
    while i < n:
        c = body[i]
        if c not in "'\"`":
            j = i
            while j < n and body[j] not in "'\"`":
                j += 1
            out.append(body[i:j])
            i = j
            continue
        q = body[i:i + 3] if python and body[i:i + 3] in ("'''", '"""') else c
        j = i + len(q)
        while j < n and not body.startswith(q, j):
            j += 2 if body[j] == "\\" else 1
        end = min(n, j + len(q))
        if c == "`" and "${" in body[i:end]:
            out.append(body[i:end])
        else:
            out.append(q + " " * max(0, end - i - 2 * len(q)) + (q if j < n else ""))
        i = end
    return "".join(out)


def _module_values(body):
    """Why a module object is used other than as module.name, else None."""
    body = blank_strings(body)
    bound = set(NODE_GLOBAL_MODULES)
    for _ in range(MAX_CALLS):  # a name bound to require(...) or to a bound name is bound too
        grew = False
        for m in _NODE_BIND.finditer(body):
            if m.group(1) not in bound and (m.group(2) is None or m.group(2) in bound):
                bound.add(m.group(1))
                grew = True
        if not grew:
            break
    else:
        return "a chain of names the guard cannot follow"

    def assigned(i):
        b = _char_before(body, i)
        return b.endswith("=") and b not in ("==", "!=", "<=", ">=")

    for m in re.finditer(r"\brequire\s*\([^)]*\)", body):
        if not (_AFTER_DOT.match(body, m.end()) or assigned(m.start())):
            return "a required module used as a value"
    names = "|".join(re.escape(n) for n in sorted(bound, key=len, reverse=True))
    for m in re.finditer(r"(?<![\w$.])(?:%s)(?![\w$])" % names, body):
        e = m.end()
        if _AFTER_DOT.match(body, e):
            continue  # module.name
        if m.group(0) == "require" and _AFTER_CALL.match(body, e):
            continue  # a call, checked above
        if _AFTER_BIND.match(body, e):
            continue  # the binding itself
        if assigned(m.start()) and _AFTER_END.match(body, e):
            continue  # x = fs, so x is bound in turn
        return "the %s module used as a value" % m.group(0)
    return None


def reads_argv(body, node=False):
    """True when the body reads its command line arguments."""
    return bool((_NODE_ARGV if node else _PY_ARGV).search(body))


def call_args(text, i):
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
