"""Whether a python3 or node body may write a file or run a program.

The floor guard lets python3 -c and node -e code read a plainvoice piece when
the code holds no write call. It cannot run the code, so it reads it.
Whatever it cannot follow counts as a write. Each scan returns the first
thing it found, for the reason the model reads, or None when the body only
reads.

The python scan parses the body with ast, so a word inside a string literal
is text and a body that does not parse is refused. Imports are found
anywhere in the tree of statements, inside try, if, with and functions too.
Only the modules in PY_MODULES may be imported. An attribute of one must be
public. It may not be a module either, unless PY_SUBMODULES lists it
(os.path). Where PY_ATTRS lists the attributes of a module, only those count. The
scan refuses the methods that write or run whatever object holds them
(write_text, unlink, rename and the rest of PY_WRITE_METHODS), Path.replace
with its one argument, open with a mode that writes or one it cannot read
and the builtins that reach other code (exec, eval, compile, getattr,
globals, vars and the like). A module used other than as module.name is
refused, so it cannot be handed to code that reaches its writers.

The node scan lexes the body first. The text of strings, templates,
comments and regex literals is blanked, so only code is read. require takes
only fs, path, os, util and .json files. fs and the names bound to it may
use only the functions in FS_READ, process only PROCESS_READ. A module
object (fs, process and the other built-in modules node -e offers as
globals) may only be used as module.name. Bracket access on one, passing
one to a function, spreading one or binding require itself to a name is
refused, so a name spelled at run time cannot reach a write. A word that
writes or runs (writeFile, exec, spawn and the rest) is refused unless the
code declared that name itself or it is a property of an object of its own.
exec on a regex is allowed.

Every pattern is a plain alternation or a character class, so each scan is
linear in the length of the body.
"""

import ast
import importlib
import re
import sys

# Modules python -c code may import, all read only. Each module's attributes go through
# PY_ATTRS when it has an entry there, else any public attribute that is not a module.
PY_MODULES = {"json", "sys", "os", "re", "pathlib", "collections", "itertools", "functools", "math",
              "statistics", "string", "textwrap", "datetime", "time", "csv", "hashlib", "base64", "binascii",
              "unicodedata", "difflib", "pprint", "glob", "fnmatch", "dataclasses", "enum", "decimal",
              "fractions", "random", "shlex", "html", "heapq", "bisect", "copy", "struct", "io", "codecs",
              "calendar", "uuid", "ast", "yaml", "tomllib", "operator"}
OS_READ = {"path", "listdir", "scandir", "walk", "stat", "lstat", "fstat", "getcwd", "getcwdb", "environ",
           "environb", "getenv", "sep", "altsep", "linesep", "pathsep", "curdir", "pardir", "extsep", "devnull",
           "fspath", "fsdecode", "fsencode", "name", "access", "cpu_count", "getpid", "get_terminal_size",
           "isatty", "strerror", "R_OK", "F_OK", "X_OK", "W_OK", "getuid", "getgid", "getlogin", "uname",
           "stat_result", "DirEntry", "PathLike", "error"}
PY_ATTRS = {
    "os": OS_READ,
    "sys": {"argv", "stdin", "stdout", "stderr", "exit", "version", "version_info", "platform", "maxsize",
            "byteorder", "getdefaultencoding", "getfilesystemencoding", "getrecursionlimit", "getsizeof",
            "float_info", "int_info", "hexversion", "implementation", "executable", "flags",
            "stdlib_module_names", "maxunicode"},
    "pathlib": {"Path", "PurePath", "PosixPath", "PurePosixPath", "WindowsPath", "PureWindowsPath"},
    "yaml": {"safe_load", "safe_load_all", "safe_dump", "safe_dump_all", "dump", "dump_all", "YAMLError",
             "SafeLoader", "CSafeLoader", "__version__"},
    "io": {"StringIO", "BytesIO", "TextIOWrapper", "open", "SEEK_SET", "SEEK_CUR", "SEEK_END"},
    "codecs": {"open", "decode", "encode", "lookup", "getreader", "getdecoder", "getencoder", "iterdecode",
               "BOM_UTF8", "BOM_UTF16", "BOM_UTF16_LE", "BOM_UTF16_BE", "BOM_UTF32"},
    "operator": {"itemgetter", "add", "sub", "mul", "truediv", "floordiv", "mod", "neg", "not_", "eq", "ne",
                 "lt", "le", "gt", "ge", "and_", "or_", "xor", "contains", "countOf", "indexOf", "truth"},
    "ast": {"literal_eval", "parse", "dump", "walk", "iter_child_nodes", "iter_fields", "get_docstring",
            "NodeVisitor", "unparse", "Module", "Expr", "Call", "Name", "Attribute", "Constant", "FunctionDef",
            "ClassDef", "Import", "ImportFrom", "Assign"},
}
# Submodules an attribute may reach.
PY_SUBMODULES = {("os", "path"), ("collections", "abc")}
# Builtins that reach other code or the names of the running program.
PY_BARE_NAMES = {"exec", "eval", "compile", "__import__", "getattr", "setattr", "delattr", "globals", "locals",
                 "vars", "breakpoint", "help", "__builtins__", "__loader__", "__spec__", "memoryview", "open"}
PY_OK_DUNDERS = {"__name__", "__file__", "__doc__", "__main__", "__init__", "__version__"}
# Methods that write or run, whatever object has them (a Path, a module handed around).
PY_WRITE_METHODS = {"write_text", "write_bytes", "touch", "mkdir", "makedirs", "rmdir", "removedirs", "unlink",
                    "rename", "renames", "symlink_to", "hardlink_to", "link_to", "chmod", "lchmod", "chown",
                    "lchown", "truncate", "utime", "rmtree", "fdopen", "system", "popen", "startfile",
                    "mkfifo", "mknod", "symlink", "link", "remove", "kill", "fork", "setattr", "unsafe_load",
                    "full_load", "load_all", "FileIO", "get_type_hints"}
_SPAWN = re.compile(r"(spawn|exec[lv]|posix_spawn)\w*$")


def _attr_chain(node):
    """(root name, [attr, ...]) of a.b.c, or (None, []) when the root is not a plain name."""
    attrs = []
    while isinstance(node, ast.Attribute):
        attrs.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        return node.id, attrs[::-1]
    return None, attrs[::-1]


def _module_attr_why(mod, attr):
    """Why mod.attr may not be used, else None."""
    if attr.startswith("_") and attr not in PY_OK_DUNDERS:
        return "%s.%s" % (mod, attr)
    allowed = PY_ATTRS.get(mod)
    if allowed is not None:
        return None if attr in allowed else "%s.%s" % (mod, attr)
    if (mod, attr) in PY_SUBMODULES:
        return None
    try:
        obj = getattr(importlib.import_module(mod), attr, None)
    except Exception:  # noqa: BLE001 (a module the hook cannot load is read by name only)
        obj = None
    if obj is not None and type(obj).__name__ == "module":
        return "%s.%s, a module" % (mod, attr)
    if attr in sys.stdlib_module_names and obj is None:
        return "%s.%s" % (mod, attr)
    return None


def _str_typed(node):
    return isinstance(node, (ast.Constant, ast.JoinedStr)) and not isinstance(getattr(node, "value", ""), bytes)


def python_writes(body):
    """What in Python code may write a file or run a program, else None. When in doubt it answers.

    The body is parsed, so a word inside a string literal is text and never a
    call. Code that does not parse is refused.
    """
    try:
        tree = ast.parse(body, mode="exec")
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return "code the guard cannot parse"
    try:
        return _py_scan(tree)
    except RecursionError:
        return "code nested deeper than the guard reads"


def _py_scan(tree):
    modules = {}  # bound name -> the module it names
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                top = a.name.split(".")[0]
                if top not in PY_MODULES:
                    return "import %s" % a.name
                if "." in a.name:
                    parts = a.name.split(".")
                    if (parts[0], parts[1]) not in PY_SUBMODULES or len(parts) > 2:
                        return "import %s" % a.name
                modules[a.asname or top] = a.name if a.asname else top
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level or mod.split(".")[0] not in PY_MODULES:
                return "from %s import" % ("." * node.level + mod)
            if "." in mod and tuple(mod.split(".")[:2]) not in PY_SUBMODULES:
                return "from %s import" % mod
            for a in node.names:
                if a.name == "*":
                    return "from %s import *" % mod
                why = _module_attr_why(mod, a.name)
                if why:
                    return "from %s import %s" % (mod, a.name)
                if (mod, a.name) in PY_SUBMODULES:
                    modules[a.asname or a.name] = mod + "." + a.name
    attr_parents = set()
    calls = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            attr_parents.add(id(node.value))
            a = node.attr
            if a.startswith("__") and a not in PY_OK_DUNDERS:
                return a
            if a in PY_WRITE_METHODS or _SPAWN.match(a):
                return a
            root, chain = _attr_chain(node)
            if root in modules and chain:
                mod = modules[root]
                why = _module_attr_why(mod, chain[0])
                if why:
                    return why
                if mod == "os" and chain[0] == "path" and len(chain) > 1:
                    why = _module_attr_why("os.path", chain[1])
                    if why:
                        return why
        elif isinstance(node, ast.Name):
            n = node.id
            if n in PY_BARE_NAMES and n != "open":
                return n
            if n.startswith("__") and n not in PY_OK_DUNDERS:
                return n
        elif isinstance(node, ast.Call):
            calls.append(node)
    call_funcs = {id(c.func) for c in calls}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in modules and id(node) not in attr_parents \
                and isinstance(node.ctx, ast.Load):
            return "the %s module used as a value" % modules[node.id]
        if isinstance(node, ast.Name) and node.id == "open" and id(node) not in call_funcs:
            return "a name bound to open"
        if isinstance(node, ast.Attribute) and node.attr in ("open", "replace") and id(node) not in call_funcs:
            return "a name bound to .%s" % node.attr
    if len(calls) > MAX_CALLS * 10:
        return "more calls than the guard reads"
    for c in calls:
        f = c.func
        if isinstance(f, ast.Attribute) and f.attr == "replace":
            # Path.replace(target) moves a file. str.replace takes two or three arguments.
            if any(isinstance(a, ast.Starred) for a in c.args) or c.keywords and any(k.arg is None for k in c.keywords):
                return ".replace(*"
            if len(c.args) == 1 and not c.keywords and not _str_typed(f.value):
                return ".replace( with one argument (Path.replace moves a file)"
        if isinstance(f, ast.Name) and f.id == "open" or isinstance(f, ast.Attribute) and f.attr == "open":
            why = _py_open_mode(c, modules)
            if why:
                return why
    return None


def _py_open_mode(c, modules):
    """Why one open() call may write, else None."""
    f = c.func
    method = isinstance(f, ast.Attribute)
    if method:
        root, chain = _attr_chain(f)
        if root in modules and modules[root] in ("io", "codecs") and chain == ["open"]:
            method = False  # io.open and codecs.open take the file first
    if any(isinstance(a, ast.Starred) for a in c.args):
        return "open(*"
    mode = None
    for k in c.keywords:
        if k.arg is None:
            return "open(**"
        if k.arg == "opener":
            return "open( with an opener"
        if k.arg == "mode":
            mode = k.value
    if mode is None:
        at = 0 if method else 1
        mode = c.args[at] if len(c.args) > at else None
    if mode is None:
        return None
    if not (isinstance(mode, ast.Constant) and isinstance(mode.value, str)):
        return "an open( with a mode the guard cannot read"
    if set(mode.value) & set("wax+"):
        return "open( with mode %s" % mode.value
    return None


def python_reads_argv(body):
    try:
        tree = ast.parse(body)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return True
    return any(isinstance(n, ast.Attribute) and n.attr == "argv" or isinstance(n, ast.Name) and n.id == "argv"
               or isinstance(n, ast.alias) and n.name == "argv" for n in ast.walk(tree))


# Modules node -e code may require.
NODE_MODULES = {"fs", "path", "os", "util", "fs/promises"}
# Module objects node -e offers as globals. Each may only be used as module.name.
NODE_GLOBAL_MODULES = {"fs", "path", "os", "util", "readline", "crypto", "string_decoder", "url", "querystring",
                       "assert", "events", "buffer", "process", "require", "module"}
# What fs and fs.promises offer that only reads. Their other functions write, link or change modes.
FS_READ = {"readFile", "readFileSync", "readdir", "readdirSync", "stat", "statSync", "lstat", "lstatSync",
           "fstat", "fstatSync", "exists", "existsSync", "access", "accessSync", "realpath", "realpathSync",
           "readlink", "readlinkSync", "opendir", "opendirSync", "createReadStream", "open", "openSync", "read",
           "readSync", "close", "closeSync", "constants", "promises", "Dirent", "Stats", "Dir", "watch",
           "watchFile", "unwatchFile", "statfs", "statfsSync", "glob", "globSync", "readv", "readvSync",
           "ReadStream", "F_OK", "R_OK", "W_OK", "X_OK"}
PROCESS_READ = {"argv", "argv0", "env", "exit", "exitCode", "stdout", "stderr", "stdin", "cwd", "platform",
                "version", "versions", "pid", "ppid", "arch", "hrtime", "memoryUsage", "uptime", "nextTick", "on",
                "once", "title", "execPath", "release", "emitWarning", "features", "config"}
_NODE_WORDS = re.compile(r"\b(writeFile\w*|appendFile\w*|unlink\w*|rename\w*|rm|rmSync|rmdir\w*|mkdir\w*|"
                         r"mkdtemp\w*|copyFile\w*|cp|cpSync|symlink\w*|link|linkSync|truncate\w*|ftruncate\w*|"
                         r"chmod\w*|fchmod\w*|lchmod\w*|chown\w*|fchown\w*|lchown\w*|utimes\w*|futimes\w*|"
                         r"lutimes\w*|createWriteStream|WriteStream|SyncWriteStream|child_process|exec\w*|spawn\w*|"
                         r"fork|eval|Function|binding|"
                         r"dlopen|vm|worker_threads|Worker|globalThis|global|constructor|__proto__|prototype|"
                         r"mainModule|getBuiltinModule|Reflect|Proxy|inspector|repl|cluster|wasi|v8|http|https|"
                         r"http2|net|tls|dgram|dns|tty|trace_events|createRequire|_load|_resolveFilename|this|"
                         r"report|arguments)\b")
_NODE_REQUIRE = re.compile(r"\brequire\s*\(")
_NODE_IMPORT_FROM = re.compile(r"\bfrom\s*(['\"])([^'\"]*)\1|\bimport\s*(['\"])([^'\"]*)\3")
# x = require(...) with nothing after the call, or x = name: x is the module, or the name, in turn.
_NODE_BIND = re.compile(r"([A-Za-z_$][\w$]*)\s*=(?![=>])\s*(?:require\s*\([^)]*\)(?!\s*[.\[(`])|"
                        r"([A-Za-z_$][\w$]*)\s*(?=[;,\n)]|$))")
_NODE_OPEN = re.compile(r"\bopen(?:Sync)?\s*\(")
_NODE_ARGV = re.compile(r"\bprocess\s*\.\s*argv\b")
_NODE_ENUM = re.compile(r"\bObject\s*\.\s*(assign|getOwnPropertyDescriptors?|getOwnPropertyNames|"
                        r"fromEntries|getPrototypeOf|setPrototypeOf|defineProperty|defineProperties|create)\b")
_NODE_DECL = re.compile(r"\b(?:const|let|var|function|class)\s+([A-Za-z_$][\w$]*)")
_NODE_PARAMS = re.compile(r"\bfunction\s*[\w$]*\s*\(([^()]*)\)|\(([^()]*)\)\s*=>|([A-Za-z_$][\w$]*)\s*=>")
_JS_IDENT = re.compile(r"[A-Za-z_$][\w$]*")
_JS_REGEX_AFTER = set("(,=:[!&|?{};+-*%<>~^")
_JS_KEYWORDS = {"return", "typeof", "case", "do", "else", "in", "of", "new", "delete", "void", "throw",
                "instanceof", "yield", "await"}


def strip_js(body):
    """The body with the text of strings, templates, comments and regex literals blanked.

    The result has the same length, so a position in it is a position in
    body. The expressions inside a template's ${ } stay code. A / opens a
    regex literal where an operand may stand and divides after one. Returns
    the text alone. strip_js_spans also gives the regex literal spans.
    """
    return strip_js_spans(body)[0]


def strip_js_spans(body):
    out = list(body)
    regexes = []
    stack = []  # open braces inside each ${ } of a template
    i, n, prev = 0, len(body), ""

    def blank(a, b):
        for k in range(a, min(b, n)):
            if out[k] != "\n":
                out[k] = " "

    while i < n:
        c = body[i]
        if c in " \t\r\n":
            i += 1
            continue
        if body.startswith("//", i):
            j = body.find("\n", i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
            continue
        if body.startswith("/*", i):
            j = body.find("*/", i + 2)
            j = n if j < 0 else j + 2
            blank(i, j)
            i = j
            continue
        if c in "'\"":
            j = i + 1
            while j < n and body[j] != c and body[j] != "\n":
                j += 2 if body[j] == "\\" else 1
            blank(i + 1, j)
            i, prev = min(j + 1, n), "str"
            continue
        if c == "`" or (c == "}" and stack and stack[-1] == 0):
            if c == "}":
                stack.pop()
            j = i + 1
            while j < n and body[j] != "`" and not body.startswith("${", j):
                j += 2 if body[j] == "\\" else 1
            blank(i + 1, j)
            if j >= n:
                i = n
            elif body[j] == "`":
                i, prev = j + 1, "str"
            else:
                stack.append(0)
                i, prev = j + 2, "("
            continue
        if c == "/" and (prev == "" or prev in _JS_REGEX_AFTER or prev in _JS_KEYWORDS):
            j, cls = i + 1, False
            while j < n and body[j] != "\n" and (cls or body[j] != "/"):
                if body[j] == "\\":
                    j += 2
                    continue
                if body[j] == "[":
                    cls = True
                elif body[j] == "]":
                    cls = False
                j += 1
            blank(i + 1, j)
            j = min(j + 1, n)
            while j < n and body[j].isalpha():
                j += 1
            regexes.append((i, j))
            i, prev = j, "str"
            continue
        if stack and c == "{":
            stack[-1] += 1
        elif stack and c == "}":
            stack[-1] -= 1
        m = _JS_IDENT.match(body, i)
        if m:
            i, prev = m.end(), m.group(0)
            continue
        if c.isdigit():
            j = i
            while j < n and (body[j].isalnum() or body[j] == "."):
                j += 1
            i, prev = j, "0"
            continue
        i, prev = i + 1, c
    return "".join(out), regexes


def _before(code, i):
    """The index of the last character before i that is not a blank, or -1."""
    j = i - 1
    while j >= 0 and code[j] in " \t\r\n":
        j -= 1
    return j


def _js_declared(code):
    names = set(_NODE_DECL.findall(code))
    for m in _NODE_PARAMS.finditer(code):
        for part in (m.group(1) or m.group(2) or m.group(3) or "").split(","):
            name = part.strip().split("=")[0].strip()
            if _JS_IDENT.fullmatch(name):
                names.add(name)
    return names


def node_writes(body):
    """What in Node code may write a file or run a program, else None. When in doubt it answers.

    The body is lexed first, so a word inside a string, a template's text, a
    comment or a regex literal is never read as code.
    """
    code, regexes = strip_js_spans(body)
    for m in _NODE_REQUIRE.finditer(code):
        lit = re.match(r"\s*(['\"])([^'\"]*)\1\s*\)", body[m.end():m.end() + 200])
        if lit is None or "\n" in lit.group(2):
            return "require( with a name the guard cannot read"
        name = lit.group(2)
        if name.replace("node:", "", 1) not in NODE_MODULES and not name.endswith(".json"):
            return "require('%s')" % name
    for m in _NODE_IMPORT_FROM.finditer(body):
        if code[m.start()] != body[m.start()]:
            continue  # inside a string or a comment
        mod = (m.group(2) or m.group(4)).replace("node:", "", 1)
        if mod not in NODE_MODULES:
            return "import of %s" % mod
    if re.search(r"\bimport\s*\(", code):
        return "import("
    declared = _js_declared(code)
    regex_ends = {e for _, e in regexes}
    regex_starts = {s for s, _ in regexes}
    regex_names = set()
    for m in re.finditer(r"([A-Za-z_$][\w$]*)\s*=(?![=>])\s*", code):
        if m.end() in regex_starts or re.match(r"new\s+RegExp\s*\(", code[m.end():m.end() + 20]):
            regex_names.add(m.group(1))
    for m in _NODE_WORDS.finditer(code):
        word = m.group(1)
        j = _before(code, m.start())
        dotted = j >= 0 and code[j] == "."
        if not dotted and word in declared and word not in ("this", "arguments"):
            continue  # a name the code declared itself
        if dotted and word == "exec":
            k = _before(code, j)
            if k + 1 in regex_ends:
                continue  # /re/.exec(s)
            r = re.search(r"([A-Za-z_$][\w$]*)$", code[:k + 1])
            if r and r.group(1) in regex_names:
                continue  # re.exec(s) on a name bound to a regex
        if dotted and word not in _NODE_DOT_BAD and not _NODE_WRITE_NAME.match(word):
            continue  # obj.net, obj.global: a property of the code's own object
        return word
    m = _NODE_ENUM.search(code)
    if m:
        return m.group(0)
    for m in re.finditer(r"\bprocess\s*\.\s*([A-Za-z_$][\w$]*)", code):
        j = _before(code, m.start())
        if (j < 0 or code[j] != ".") and m.group(1) not in PROCESS_READ:
            return "process.%s" % m.group(1)
    why = _fs_use(code, body)
    if why:
        return why
    if re.search(r"\bwith\s*\(", code):
        return "with ("
    if re.search(r"\[\s*`", code) or re.search(r"\{\s*\[", code):
        return "a computed property name"
    if re.search(r"\bnew\s*\(", code):
        return "new ("
    why = _module_values(code, body)
    if why:
        return why
    for n, m in enumerate(_NODE_OPEN.finditer(code)):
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


_NODE_DOT_BAD = {"binding", "mainModule", "constructor", "__proto__", "prototype", "_load", "_resolveFilename",
                 "getBuiltinModule", "dlopen", "report"}
_NODE_WRITE_NAME = re.compile(r"(writeFile|appendFile|unlink|rename|rm|rmSync|rmdir|mkdir|mkdtemp|copyFile|cp|"
                              r"cpSync|symlink|link|linkSync|truncate|ftruncate|chmod|fchmod|lchmod|chown|fchown|"
                              r"lchown|utimes|futimes|lutimes|createWriteStream|WriteStream|SyncWriteStream|exec|"
                              r"spawn|fork|eval)")
_FS_NAMES = {"fs", "fs/promises", "node:fs", "node:fs/promises"}


def _fs_use(code, body):
    """Why code uses fs, a name bound to it or require('fs') for more than reading, else None.

    Only the functions in FS_READ are allowed on them, so fs.write and
    fs.writev on a descriptor are refused along with the named writers.
    """
    names = {"fs"}
    for m in re.finditer(r"([A-Za-z_$][\w$]*)\s*=(?![=>])\s*require\s*\(", code):
        lit = re.match(r"\s*(['\"])([^'\"]*)\1\s*\)(?!\s*[.\[(`])", body[m.end():m.end() + 200])
        if lit and lit.group(2) in _FS_NAMES:
            names.add(m.group(1))
    for m in re.finditer(r"([A-Za-z_$][\w$]*)\s*=(?![=>])\s*(?:fs\s*\.\s*promises\b|fs\s*(?=[;,\n)]|$))", code):
        names.add(m.group(1))
    pat = r"(?<![\w$.])(%s)\s*\.\s*([A-Za-z_$][\w$]*)(?:\s*\.\s*([A-Za-z_$][\w$]*))?" % "|".join(
        re.escape(x) for x in sorted(names))
    uses = [(m.group(1), m.group(2), m.group(3)) for m in re.finditer(pat, code)]
    for m in re.finditer(r"\brequire\s*\(", code):
        lit = re.match(r"\s*(['\"])([^'\"]*)\1\s*\)\s*\.\s*([A-Za-z_$][\w$]*)(?:\s*\.\s*([A-Za-z_$][\w$]*))?",
                       body[m.end():m.end() + 300])
        if lit and lit.group(2) in _FS_NAMES:
            uses.append(("require('%s')" % lit.group(2), lit.group(3), lit.group(4)))
    for who, attr, then in uses:
        if attr not in FS_READ:
            return "%s.%s" % (who, attr)
        if attr == "promises" and then and then not in FS_READ:
            return "%s.promises.%s" % (who, then)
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


def _module_values(body, source=None):
    """Why a module object is used other than as module.name, else None.

    body is already lexed. source is the text before lexing, where the name
    a require call loads can still be read. A required .json file is data.
    """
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
        if source is not None and re.match(r"require\s*\(\s*(['\"])[^'\"]*\.json\1\s*\)$", source[m.start():m.end()]):
            continue
        if not (_AFTER_DOT.match(body, m.end()) or assigned(m.start()) and _AFTER_END.match(body, m.end())):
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
    if not node:
        return python_reads_argv(body)
    return bool(_NODE_ARGV.search(strip_js(body)))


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
