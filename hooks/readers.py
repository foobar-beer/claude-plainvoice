"""Option tables and checks for the commands the floor guard lets read a piece.

In a script that names a plainvoice piece the guard lets through only the
commands it trusts. Some of them read and never write, whatever their
options (cat, grep, jq and the rest of PURE). Others read by default and
write or run a program through an option or an extra argument (sed, awk,
sort, tree, yq, xxd, base64, git, find, rg, bat, less, file, uniq). For
those the guard parses the options the way the program does and refuses
any option that writes or runs a program. It refuses an option it does not
know too, since it cannot tell what that option does.

The parser follows GNU getopt. Short flags combine (-fo is -f then -o), a
short option's value is the rest of the word or the next word, a long
option's value follows = or comes as the next word, a unique prefix of a
long option names it (--in-pla is --in-place) and -- ends the options.
Options may come after the operands, as GNU programs allow. tree and xxd
read their options in their own way and have their own readers.

A table is a string of entries. An entry names one option and its aliases
joined by commas. -x is a short flag, -x= a short option with a value and
-x? a short option whose value can only be attached. --name, --name= and
--name? are the same for a long option. The last name of an entry is the
key the checks use. # stands for a number written as an option (-5).

Each check returns None when the call may run and otherwise what the call
does, as a phrase for the reason the model reads.

The tables were read from the --help output and the man pages of GNU sed
4.9, coreutils 9.4, gawk 5.2, findutils 4.9, tree 2.1, xxd 2023-10,
ripgrep 14.1, less 643, file 5.45 and git 2.43. The tables of yq 4 and bat
0.24 follow their documentation.
"""

import glob
import itertools
import os
import re


class Unknown(Exception):
    """An option the table does not know, an ambiguous prefix or an option missing its value."""


class Dynamic(Exception):
    """A word the guard cannot read stands where an option could be."""


class Spec:
    """One program's options, parsed from a table string."""

    def __init__(self, table, writes=None, attached=True, negations=False):
        self.short = {}   # letter -> (kind, key)
        self.long = {}    # name -> (kind, key)
        self.number = False
        self.writes = writes or {}
        self.attached = attached
        for entry in table.split():
            names = entry.split(",")
            key = names[-1].lstrip("-").rstrip("=?")
            for n in names:
                kind = n[-1] if n[-1] in "=?" else ""
                bare = n.rstrip("=?")
                if bare == "#":
                    self.number = True
                elif bare.startswith("--"):
                    self.long[bare[2:]] = (kind, key)
                elif bare.startswith("-") and len(bare) == 2:
                    self.short[bare[1]] = (kind, key)
                else:
                    raise ValueError("bad table entry %r" % entry)
        if negations:
            for name, (kind, key) in list(self.long.items()):
                if kind == "":
                    if name.startswith("no-"):
                        self.long.setdefault(name[3:], ("", "no-" + name[3:]))
                    else:
                        self.long.setdefault("no-" + name, ("", "no-" + name))

    def find_long(self, name):
        if name in self.long:
            return name
        hits = [n for n in self.long if n.startswith(name)]
        if len(hits) == 1:
            return hits[0]
        if hits:
            # Several names share the prefix. They count as one when all are the same option.
            keys = {self.long[n][1] for n in hits}
            if len(keys) == 1:
                return hits[0]
        raise Unknown("--" + name)


class Opt:
    """One option as parsed. index is its word and vword the word that holds its value."""

    __slots__ = ("key", "label", "value", "index", "vword")

    def __init__(self, key, label, value, index, vword=None):
        self.key, self.label, self.value, self.index = key, label, value, index
        self.vword = index if vword is None else vword


def parse(spec, words, start, ctx, permute=True):
    """(options, operand indexes) of words[start:], the GNU getopt way.

    ctx.option_safe(word) says whether a word the guard cannot read for
    certain still cannot start with a dash. When it can, Dynamic is raised,
    since the word could be an option.
    """
    opts, operands = [], []
    k, n = start, len(words)
    while k < n:
        w = words[k]
        t = w.text
        if not ctx.option_safe(w):
            raise Dynamic(w.text)
        if t == "--":
            operands.extend(range(k + 1, n))
            break
        if t.startswith("--") and len(t) > 2:
            name, eq, val = t[2:].partition("=")
            full = spec.find_long(name)
            kind, key = spec.long[full]
            if kind == "" and eq:
                raise Unknown("--" + full + "=")
            vword = k
            if kind == "=" and not eq:
                if k + 1 >= n:
                    raise Unknown("--" + full)
                vword = k + 1
                val = words[vword].text
            opts.append(Opt(key, "--" + full, val if (eq or kind == "=") else None, k, vword))
            k = vword + 1
            continue
        if t.startswith("-") and len(t) > 1:
            if spec.number and t[1:].isdigit():
                opts.append(Opt("#", t, t[1:], k))
                k += 1
                continue
            j, take_next = 1, []
            while j < len(t):
                c = t[j]
                if c not in spec.short:
                    raise Unknown("-" + c)
                kind, key = spec.short[c]
                if kind == "":
                    opts.append(Opt(key, "-" + c, None, k))
                    j += 1
                    continue
                rest = t[j + 1:]
                if not spec.attached:
                    take_next.append((key, c))
                    j += 1
                    continue
                if kind == "?":
                    opts.append(Opt(key, "-" + c, rest or None, k))
                elif rest:
                    opts.append(Opt(key, "-" + c, rest, k))
                else:
                    if k + 1 >= n:
                        raise Unknown("-" + c)
                    opts.append(Opt(key, "-" + c, words[k + 1].text, k, k + 1))
                    k += 1
                break
            at = k
            for key, c in take_next:
                if spec.short[c][0] == "?":
                    opts.append(Opt(key, "-" + c, None, at))
                    continue
                if k + 1 >= n:
                    raise Unknown("-" + c)
                k += 1
                opts.append(Opt(key, "-" + c, words[k].text, at, k))
            k += 1
            continue
        operands.append(k)
        if not permute:
            operands.extend(range(k + 1, n))
            break
        k += 1
    return opts, operands


class Why(str):
    """A reason phrase that remembers the path the option writes (value) or that it edits in place."""

    value = None
    inplace = False

    def __mod__(self, args):
        out = Why(str.__mod__(self, args))
        out.value, out.inplace = self.value, self.inplace
        return out


def _first_write(spec, opts):
    """A reason template for the first option that writes or runs a program, else None."""
    for o in opts:
        what = spec.writes.get(o.key)
        if what:
            out = Why("`%%s %s` %s" % (o.label, what))
            out.inplace = "in place" in what
            out.value = None if out.inplace else o.value
            return out
    return None


# Pure readers ------------------------------------------------------------------

# Commands that only read the files they are given and print, whatever their options.
PURE = {"cat", "head", "tail", "ls", "grep", "egrep", "fgrep", "wc", "sha1sum", "sha224sum", "sha256sum",
        "sha384sum", "sha512sum", "md5sum", "b2sum", "cksum", "sum", "stat", "diff", "cmp", "jq", "nl", "du",
        "cut", "tac", "column", "od", "hexdump", "strings", "rev", "paste", "comm", "more", "fold", "fmt",
        "expand", "unexpand", "pr", "tr", "join", "seq", "zcat", "printenv", "id", "uname", "date", "whoami",
        "hostname", "which", "basename", "dirname", "realpath", "readlink", "pwd", "true", "false", "sleep",
        "echo", "printf", "test", "[", "ps", "df", "uptime", "free", "nproc", "tty", "groups", "locale",
        "arch", "logname", "users"}


# Readers that can write ----------------------------------------------------------

SED = Spec("-n,--quiet,--silent -e=,--expression= -f=,--file= -l=,--line-length= -i?,--in-place? "
           "-E,-r,--regexp-extended -s,--separate -u,--unbuffered -z,--null-data,--zero-terminated "
           "--debug --posix --sandbox --follow-symlinks -b,--binary --help --version",
           writes={"in-place": "edits the files it reads in place",
                   "file": "runs a sed script from a file the guard cannot read"})

AWK = Spec("-F=,--field-separator= -v=,--assign= -f=,--file= -e=,--source= -E=,--exec= -i=,--include= "
           "-l=,--load= -b,--characters-as-bytes -c,--traditional -C,--copyright -d?,--dump-variables? "
           "-D?,--debug? -g,--gen-pot -h,--help -I,--trace -k,--csv -L?,--lint? -M,--bignum "
           "-N,--use-lc-numeric -n,--non-decimal-data -o?,--pretty-print? -O,--optimize -p?,--profile? "
           "-P,--posix -r,--re-interval -s,--no-optimize -S,--sandbox -t,--lint-old -V,--version -W=",
           writes={"file": "runs an awk program from a file the guard cannot read",
                   "exec": "runs an awk program from a file the guard cannot read",
                   "include": "loads awk source the guard cannot read (-i inplace edits files)",
                   "load": "loads a compiled extension",
                   "dump-variables": "writes its variables to a file",
                   "debug": "runs the awk debugger",
                   "pretty-print": "writes the program to a file",
                   "profile": "writes a profile to a file",
                   "W": "passes an option the guard cannot check"})

SORT = Spec("-b,--ignore-leading-blanks -d,--dictionary-order -f,--ignore-case -g,--general-numeric-sort "
            "-i,--ignore-nonprinting -M,--month-sort -h,--human-numeric-sort -n,--numeric-sort "
            "-R,--random-sort --random-source= -r,--reverse --sort= -V,--version-sort --batch-size= "
            "-c,--check? -C --compress-program= --debug --files0-from= -k=,--key= -m,--merge "
            "-o=,--output= -s,--stable -S=,--buffer-size= -t=,--field-separator= "
            "-T=,--temporary-directory= --parallel= -u,--unique -z,--zero-terminated --help --version",
            writes={"output": "writes its output to a file",
                    "temporary-directory": "writes temporary files to a directory",
                    "compress-program": "runs a program to compress its temporary files"})

UNIQ = Spec("-c,--count -d,--repeated -D --all-repeated? -f=,--skip-fields= --group? -i,--ignore-case "
            "-s=,--skip-chars= -u,--unique -z,--zero-terminated -w=,--check-chars= --help --version")

BASE64 = Spec("-d,--decode -i,--ignore-garbage -w=,--wrap= -o=,--output= --help --version",
              writes={"output": "writes its output to a file"})

TREE = Spec("-a -d -l -f -x -L= -R -P= -I= --gitignore --gitfile= --ignore-case --matchdirs --metafirst --prune "
            "--info --infofile= --noreport --charset= --filelimit= -o= -q -N -Q -p -u -g -s -h --si --du -D "
            "--timefmt= -F --inodes --device -v -t -c -U -r --dirsfirst --filesfirst --sort= -i -A -S -n -C "
            "-X -J -H= -T= --nolinks --hintro= --houtro= --fromfile --fromtabfile --fflinks --version --help",
            writes={"o": "writes its listing to a file",
                    "R": "writes 00Tree.html files into the directories it lists"},
            attached=False)

YQ = Spec("-C,--colors -M,--no-colors -e,--exit-status -i,--inplace --in-place -I=,--indent= -N,--no-doc "
          "-n,--null-input -o=,--output-format= -p=,--input-format= -P,--prettyPrint -r,--unwrapScalar "
          "-s=,--split-exp= -v,--verbose -0,--nul-output -h,--help -V,--version --from-file= --front-matter= "
          "--expression= --header-preprocess --no-header-preprocess -c,--compact-output -j,--tojson "
          "-y,--yaml-output -Y,--yaml-roundtrip -S,--sort-keys -a,--ascii-output -R,--raw-input",
          writes={"inplace": "edits the file in place", "in-place": "edits the file in place",
                  "split-exp": "writes each result to a file of its own"})

RG = Spec("-e=,--regexp= -f=,--file= --pre= --pre-glob= -z,--search-zip -s,--case-sensitive --crlf "
          "--dfa-size-limit= -E=,--encoding= --engine= -F,--fixed-strings -i,--ignore-case -v,--invert-match "
          "-x,--line-regexp -m=,--max-count= --mmap -U,--multiline --multiline-dotall --no-unicode --null-data "
          "-P,--pcre2 --regex-size-limit= -S,--smart-case --stop-on-nonmatch -a,--text -j=,--threads= "
          "-w,--word-regexp --auto-hybrid-regex --no-pcre2-unicode --binary -L,--follow -g=,--glob= "
          "--glob-case-insensitive -.,--hidden --iglob= --ignore-file= --ignore-file-case-insensitive "
          "-d=,--max-depth= --max-filesize= --no-ignore --no-ignore-dot --no-ignore-exclude --no-ignore-files "
          "--no-ignore-global --no-ignore-parent --no-ignore-vcs --no-require-git --one-file-system -t=,--type= "
          "-T=,--type-not= --type-add= --type-clear= -u,--unrestricted -A=,--after-context= "
          "-B=,--before-context= --block-buffered -b,--byte-offset --color= --colors= --column -C=,--context= "
          "--context-separator= --no-context-separator --field-context-separator= --field-match-separator= "
          "--heading -h,--help --hostname-bin= --hyperlink-format= --include-zero --line-buffered "
          "-n,--line-number -N,--no-line-number -M=,--max-columns= --max-columns-preview -0,--null "
          "-o,--only-matching --path-separator= --passthru -p,--pretty -q,--quiet -r=,--replace= --sort= "
          "--sortr= --trim --vimgrep -H,--with-filename -I,--no-filename --sort-files -c,--count "
          "--count-matches -l,--files-with-matches --files-without-match --json --debug --no-ignore-messages "
          "--no-messages --stats --trace --files --generate= --no-config --pcre2-version --type-list "
          "-V,--version --no-pre",
          writes={"pre": "runs a program on each file it searches",
                  "hostname-bin": "runs a program to find the host name"},
          negations=True)

BAT = Spec("-A,--show-all --nonprintable-notation= -p,--plain -P -l=,--language= -H=,--highlight-line= "
           "--file-name= -d,--diff --diff-context= --tabs= --wrap= -S,--chop-long-lines --terminal-width= "
           "-n,--number --color= --italic-text= --decorations= -f,--force-colorization --paging= --pager= "
           "-m=,--map-syntax= --ignored-suffix= --theme= --list-themes --style= -r=,--line-range= "
           "-L,--list-languages -u,--unbuffered --diagnostic --acknowledgements --set-terminal-title "
           "-s,--squeeze-blank --squeeze-limit= --strip-ansi= --binary= --config-file --config-dir --cache-dir "
           "--generate-config-file --no-config --no-custom-assets --lessopen --no-lessopen -h,--help "
           "-V,--version",
           writes={"pager": "runs a pager program the guard cannot check",
                   "generate-config-file": "writes a config file",
                   "lessopen": "runs the LESSOPEN preprocessor"})

LESS = Spec("-a,--search-skip-screen -A,--SEARCH-SKIP-SCREEN -b=,--buffers= -B,--auto-buffers -c,--clear-screen "
            "-C,--CLEAR-SCREEN -d,--dumb -e,--quit-at-eof -E,--QUIT-AT-EOF -f,--force -F,--quit-if-one-screen "
            "-g,--hilite-search -G,--HILITE-SEARCH -h=,--max-back-scroll= -i,--ignore-case -I,--IGNORE-CASE "
            "-j=,--jump-target= -J,--status-column -K,--quit-on-intr -L,--no-lessopen -m,--long-prompt "
            "-M,--LONG-PROMPT -n,--line-numbers -N,--LINE-NUMBERS -o=,--log-file= -O=,--LOG-FILE= "
            "-p=,--pattern= -P=,--prompt= -q,--quiet,--silent -Q,--QUIET,--SILENT -r,--raw-control-chars "
            "-R,--RAW-CONTROL-CHARS -s,--squeeze-blank-lines -S,--chop-long-lines -t=,--tag= -T=,--tag-file= "
            "-u,--underline-special -U,--UNDERLINE-SPECIAL -V,--version -w,--hilite-unread -W,--HILITE-UNREAD "
            "-x=,--tabs= -X,--no-init -y=,--max-forw-scroll= -z=,--window= -~,--tilde -#=,--shift= "
            "-k=,--lesskey-file= --follow-name --incsearch --line-num-width= --mouse --no-keypad --no-histdups "
            "--rscroll= --save-marks --status-col-width= --use-backslash --use-color --wordwrap --header= "
            "-D=,--color= "
            "--exit-follow-on-close --redraw-on-quit --help",
            writes={"log-file": "writes what it shows to a log file",
                    "LOG-FILE": "writes what it shows to a log file",
                    "save-marks": "writes its marks to the history file"})

FILE = Spec("--help -v,--version -m=,--magic-file= -z,--uncompress -Z,--uncompress-noreport -b,--brief "
            "-c,--checking-printout -e=,--exclude= --exclude-quiet= -f=,--files-from= -F=,--separator= "
            "-i,--mime --apple --extension --mime-type --mime-encoding -k,--keep-going -l,--list "
            "-L,--dereference -h,--no-dereference -n,--no-buffer -N,--no-pad -0,--print0 -p,--preserve-date "
            "-P=,--parameter= -r,--raw -s,--special-files -S,--no-sandbox -C,--compile -d",
            writes={"compile": "writes a compiled magic file",
                    "preserve-date": "resets the times of the files it reads"})


def _plain(spec, name):
    """A check for a reader whose only danger is in its option table."""
    def check(words, i, ctx):
        opts, _ = parse(spec, words, i + 1, ctx)
        w = _first_write(spec, opts)
        return w % name if w else None
    return check


def check_sed(words, i, ctx):
    opts, operands = parse(SED, words, i + 1, ctx)
    w = _first_write(SED, opts)
    if w:
        return w % "sed"
    scripts = [o for o in opts if o.key == "expression"]
    if scripts:
        texts = [(o.value, words[o.vword]) for o in scripts]
    else:
        if not operands:
            return None
        texts = [(words[operands[0]].text, words[operands[0]])]
    for text, word in texts:
        if ctx.unknown(word):
            return "`sed` runs a script the guard cannot see (`%s`)" % word.text
        why = sed_script_writes(text)
        if why:
            return "`sed %s` %s" % why
    return None


def check_awk(words, i, ctx, name="awk"):
    opts, operands = parse(AWK, words, i + 1, ctx, permute=False)
    w = _first_write(AWK, opts)
    if w:
        return w % name
    progs = [(o.value, words[o.vword]) for o in opts if o.key == "source"]
    if not progs:
        if not operands:
            return None
        progs = [(words[operands[0]].text, words[operands[0]])]
    for text, word in progs:
        if ctx.unknown(word):
            return "`%s` runs a program the guard cannot see (`%s`)" % (name, word.text)
        why = awk_writes(text)
        if why:
            return "`%s` %s" % (name, why)
    return None


def check_uniq(words, i, ctx):
    _, operands = parse(UNIQ, words, i + 1, ctx)
    if len(operands) >= 2:
        return "`uniq` writes its output to the file named second (`%s`)" % words[operands[1]].text
    return None


def check_yq(words, i, ctx):
    opts, _ = parse(YQ, words, i + 1, ctx)
    w = _first_write(YQ, opts)
    return w % "yq" if w else None


def check_bat(words, i, ctx, name="bat"):
    opts, operands = parse(BAT, words, i + 1, ctx)
    w = _first_write(BAT, opts)
    if w:
        return w % name
    if operands and words[operands[0]].text == "cache":
        return "`%s cache` builds or clears its cache" % name
    return None


def check_less(words, i, ctx):
    k = i + 1
    for j in range(i + 1, len(words)):
        if words[j].text.startswith("+"):
            return "`less %s` runs less commands the guard cannot check" % words[j].text
    opts, _ = parse(LESS, words, k, ctx)
    w = _first_write(LESS, opts)
    return w % "less" if w else None


XXD_FLAGS = set("abCEehipdruv")
XXD_VALUES = {"c": "cols", "g": "groupsize", "l": "len", "n": "name", "o": "offset", "s": "seek", "R": ""}


def check_xxd(words, i, ctx):
    """xxd decides an option by its first letter after the dash, with values attached or in the next word."""
    k, operands = i + 1, []
    while k < len(words):
        w = words[k]
        t = w.text
        if not ctx.option_safe(w):
            raise Dynamic(t)
        if t == "--":
            operands.extend(range(k + 1, len(words)))
            break
        if t.startswith("-") and len(t) > 1:
            c = t[1]
            if c == "r":
                return "`xxd -r` turns a hex dump back into a binary file"
            if c in XXD_VALUES:
                long = XXD_VALUES[c]
                if len(t) == 2 or (long and t[2:].startswith(long)):
                    k += 1
                k += 1
                continue
            if c in XXD_FLAGS:
                k += 1
                continue
            raise Unknown(t)
        operands.append(k)
        k += 1
    if len(operands) >= 2:
        return "`xxd` writes its output to the file named second (`%s`)" % words[operands[1]].text
    return None


FIND_LEAD = {"-H", "-L", "-P"}
FIND_ZERO = {"-depth", "-d", "-mount", "-xdev", "-noleaf", "-ignore_readdir_race", "-noignore_readdir_race",
             "-daystart", "-follow", "-nowarn", "-warn", "-empty", "-executable", "-readable", "-writable",
             "-nouser", "-nogroup", "-print", "-print0", "-ls", "-prune", "-quit", "-true", "-false", "-not",
             "-a", "-and", "-o", "-or", "!", "(", ")", ",", "-help", "--help", "-version", "--version"}
FIND_ONE = {"-maxdepth", "-mindepth", "-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename", "-regex",
            "-iregex", "-regextype", "-type", "-xtype", "-size", "-mtime", "-mmin", "-atime", "-amin", "-ctime",
            "-cmin", "-newer", "-anewer", "-cnewer", "-used", "-perm", "-user", "-group", "-uid", "-gid",
            "-links", "-inum", "-samefile", "-lname", "-ilname", "-printf", "-fstype", "-context",
            "-files0-from"}
FIND_WRITES = {"-delete": "deletes what it finds", "-exec": "runs a command on what it finds",
               "-execdir": "runs a command on what it finds", "-ok": "runs a command on what it finds",
               "-okdir": "runs a command on what it finds", "-fprint": "writes its list to a file",
               "-fprint0": "writes its list to a file", "-fprintf": "writes its list to a file",
               "-fls": "writes its list to a file"}
_NEWER_XY = re.compile(r"-newer[aBcmt][aBcmt]$")
# Pure readers find -exec and -execdir may run. The command's own words are checked as a command too.
FIND_EXEC_READERS = {"wc", "cat", "head", "tail", "grep", "egrep", "fgrep", "stat", "file", "md5sum", "sha1sum",
                     "sha256sum", "sha512sum", "b2sum", "cksum", "ls", "jq", "nl", "od", "strings", "du"}


def check_find(words, i, ctx):
    k, n = i + 1, len(words)
    while k < n and (words[k].text in FIND_LEAD or re.match(r"-[DO]", words[k].text)):
        if not ctx.option_safe(words[k]):
            raise Dynamic(words[k].text)
        k += 2 if words[k].text == "-D" else 1
    expr = False
    while k < n:
        w = words[k]
        t = w.text
        if not expr and ctx.option_safe(w) and not t.startswith("-") and t not in ("!", "(", ")", ","):
            k += 1  # a starting point
            continue
        expr = True
        if not ctx.option_safe(w):
            raise Dynamic(t)
        if t == "-exec" and k + 1 < n:
            cmd = words[k + 1]
            if not cmd.dynamic and cmd.text in FIND_EXEC_READERS:
                end = next((j for j in range(k + 2, n) if words[j].text in (";", "+")), None)
                if end is None:
                    raise Unknown(t)
                k = end + 1
                continue
        if t in FIND_WRITES:
            return "`find %s` %s" % (t, FIND_WRITES[t])
        if t in FIND_ZERO:
            k += 1
        elif t in FIND_ONE or _NEWER_XY.match(t):
            k += 2
        else:
            raise Unknown(t)
    return None


# Programs inside the scripts of sed and awk -----------------------------------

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
            if c in "btTvqQlL:":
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


AWK_QUIET_FILES = {"/dev/stderr", "/dev/stdout", "/dev/null"}


def _awk_string_end(prog, i):
    """The index after the string that opens at i."""
    j, n = i + 1, len(prog)
    while j < n and prog[j] != '"' and prog[j] != "\n":
        j += 2 if prog[j] == "\\" else 1
    return min(j + 1, n)


def _awk_regex_end(prog, i):
    """The index after the regex literal that opens at i, a / in a bracket expression included."""
    j, n = i + 1, len(prog)
    while j < n and prog[j] != "/" and prog[j] != "\n":
        if prog[j] == "\\":
            j += 2
            continue
        if prog[j] == "[":
            j += 1
            if j < n and prog[j] == "^":
                j += 1
            if j < n and prog[j] == "]":
                j += 1
            while j < n and prog[j] != "]" and prog[j] != "\n":
                j += 2 if prog[j] == "\\" else 1
        j += 1
    return min(j + 1, n)


def awk_writes(prog):
    """What in an awk program may write a file or run a command, else None.

    The program is lexed first, so a | or > inside a string, a regex literal
    or a # comment is text. Then a single | or |& (a pipe to or from a
    command), a call of system, a > or >> at paren depth zero inside a print
    or printf statement (an output redirect, unless it goes to /dev/stderr,
    /dev/stdout or /dev/null), an @load or @include and a string naming
    .plainvoice count. A / starts a regex literal where an operand may stand
    and divides after one. One forward pass.
    """
    i, n = 0, len(prog)
    in_print = False
    depth = 0
    operand = False  # the last token was a value, so a / divides
    while i < n:
        c = prog[i]
        if c == "#":
            j = prog.find("\n", i)
            i = n if j < 0 else j
            continue
        if c == '"':
            j = _awk_string_end(prog, i)
            if ".plainvoice" in prog[i:j]:
                return "names a plainvoice path inside its program"
            i, operand = j, True
            continue
        if c == "/" and not operand:
            i, operand = _awk_regex_end(prog, i), True
            continue
        if c == "\\" and i + 1 < n and prog[i + 1] == "\n":
            i += 2
            continue
        if c == "@" and prog.startswith(("@load", "@include"), i):
            return "loads code with %s" % ("@load" if prog.startswith("@load", i) else "@include")
        if c == "|":
            if prog.startswith("||", i):
                i, operand = i + 2, False
                continue
            return "has a pipe in its program, so it can run a command"
        if c == "(":
            depth += 1
        elif c == ")":
            depth = max(0, depth - 1)
            i, operand = i + 1, True
            continue
        elif c in ";{}\n":
            in_print = False
            depth = 0
        elif c == ">" and in_print and depth == 0:
            j = i + (2 if prog.startswith(">>", i) else 1)
            while j < n and prog[j] in " \t":
                j += 1
            if j < n and prog[j] == '"':
                end = _awk_string_end(prog, j)
                k = end
                while k < n and prog[k] in " \t":
                    k += 1
                if prog[j + 1:end - 1] in AWK_QUIET_FILES and (k >= n or prog[k] in ";}\n#"):
                    i, operand = end, True
                    continue
            return "has an output redirect in its program, so it can write a file"
        if c == "]" or c == "$":
            i, operand = i + 1, c == "]"
            continue
        if c.isdigit() or c == ".":
            j = i
            while j < n and (prog[j].isalnum() or prog[j] == "."):
                j += 1
            i, operand = j, True
            continue
        m = _AWK_WORD.match(prog, i) if (c.isalpha() or c == "_") else None
        if m:
            word = m.group(0)
            if word in ("print", "printf"):
                in_print = True
                depth = 0
            elif word == "system":
                return "calls system() in its program, so it can run a command"
            i = m.end()
            operand = word not in AWK_KEYWORDS
            continue
        if c not in " \t\r":
            operand = False
        i += 1
    return None


AWK_KEYWORDS = {"print", "printf", "return", "in", "if", "else", "while", "for", "do", "getline", "case",
                "BEGIN", "END", "BEGINFILE", "ENDFILE", "delete", "exit", "next", "nextfile", "function",
                "func", "switch", "default"}


CHECKS = {"sed": check_sed, "sort": _plain(SORT, "sort"), "uniq": check_uniq, "base64": _plain(BASE64, "base64"),
          "tree": _plain(TREE, "tree"), "xxd": check_xxd, "yq": check_yq, "rg": _plain(RG, "rg"),
          "bat": check_bat, "batcat": lambda w, i, c: check_bat(w, i, c, "batcat"), "less": check_less,
          "file": _plain(FILE, "file"), "find": check_find}
for _awk in ("awk", "gawk", "mawk", "nawk"):
    CHECKS[_awk] = (lambda name: lambda w, i, c: check_awk(w, i, c, name))(_awk)


# Commands that copy a piece out ----------------------------------------------------

CP = Spec("-a,--archive --attributes-only -b --backup? --copy-contents -d --debug -f,--force -i,--interactive -H "
          "-l,--link -L,--dereference -n,--no-clobber -P,--no-dereference -p --preserve? --no-preserve= --parents "
          "-R,-r,--recursive --reflink? --remove-destination --sparse= --strip-trailing-slashes "
          "-s,--symbolic-link -S=,--suffix= -t=,--target-directory= -T,--no-target-directory -u --update? "
          "-v,--verbose -x,--one-file-system -Z --context? --help --version",
          writes={"link": "makes hard links to what it copies", "symbolic-link": "makes links to what it copies"})

RSYNC = Spec("-a,--archive -r,--recursive -v,--verbose -z,--compress -h,--human-readable -n,--dry-run --progress "
             "--partial -P -c,--checksum -u,--update -i,--itemize-changes -q,--quiet -R,--relative "
             "-x,--one-file-system -H,--hard-links -A,--acls -X,--xattrs -S,--sparse -W,--whole-file -l,--links "
             "-L,--copy-links -p,--perms -t,--times -g,--group -o,--owner -D --devices --specials "
             "-k,--copy-dirlinks -K,--keep-dirlinks --delete --delete-before --delete-during --delete-delay "
             "--delete-after --delete-excluded --exclude= --include= --exclude-from= --include-from= --files-from= "
             "--stats --info= --mkpath --ignore-existing --existing --size-only -O,--omit-dir-times --no-perms "
             "--no-owner --no-group --no-times --chmod= --inplace --append --safe-links --copy-unsafe-links "
             "--numeric-ids -m,--prune-empty-dirs -0,--from0 -I,--ignore-times --modify-window= --max-size= "
             "--min-size= --max-delete= --bwlimit= --timeout= --out-format= --list-only --ignore-errors --force "
             "-e=,--rsh= --rsync-path= --remove-source-files --link-dest= --copy-dest= --compare-dest= "
             "--log-file= --write-batch= --only-write-batch= --read-batch= -T=,--temp-dir= --backup-dir= "
             "--partial-dir= --daemon --config= --help --version",
             writes={"rsh": "runs a remote shell program", "rsync-path": "runs a program on the other side",
                     "remove-source-files": "deletes what it copies", "link-dest": "makes hard links",
                     "copy-dest": "copies from a second source", "compare-dest": "compares with a second source",
                     "log-file": "writes a log file", "write-batch": "writes a batch file",
                     "only-write-batch": "writes a batch file", "read-batch": "applies a batch file",
                     "temp-dir": "writes temporary files to a directory",
                     "backup-dir": "writes backups to a directory", "partial-dir": "keeps partial files in a directory",
                     "daemon": "runs as a daemon", "config": "reads a daemon config"})

MKDIR = Spec("-m=,--mode= -p,--parents -v,--verbose -Z --context? --help --version")

TEE = Spec("-a,--append -i,--ignore-interrupts -p --output-error? --help --version")

PATCH = Spec("--dry-run -p=,--strip= -i=,--input= -R,--reverse -N,--forward -t,--batch -f,--force "
             "-s,--silent,--quiet --verbose -F=,--fuzz= -l,--ignore-whitespace -u,--unified -c,--context "
             "-n,--normal --binary -d=,--directory= --posix -E,--remove-empty-files -Z,--set-utc -T,--set-time "
             "-b,--backup -B=,--prefix= -V=,--version-control= -z=,--suffix= -Y=,--basename-prefix= "
             "--backup-if-mismatch --no-backup-if-mismatch -o=,--output= -r=,--reject-file= -D=,--ifdef= "
             "-e,--ed -g=,--get= --merge? --read-only= --reject-format= --quoting-style= --follow-symlinks "
             "--help -v,--version",
             writes={"output": "writes the patched file to a path of its own", "reject-file": "writes a reject file",
                     "ed": "runs ed on the patch", "get": "runs a version control program to get the files",
                     "merge": "writes conflict markers into the files"})


# Commands whose effect is bounded by their arguments (coreutils 9.4 --help). The guard lets them
# run in a script that names a piece when every path they get is written out and lies outside
# the tree. Options that read a path (touch -r, chmod --reference) take any path.
SCOPED = {
    "rm": Spec("-f,--force -i -I --interactive? --one-file-system --no-preserve-root --preserve-root? "
               "-r,-R,--recursive -d,--dir -v,--verbose --help --version"),
    "rmdir": Spec("--ignore-fail-on-non-empty -p,--parents -v,--verbose --help --version"),
    "mv": Spec("--backup? -b --debug -f,--force -i,--interactive -n,--no-clobber --no-copy "
               "--strip-trailing-slashes -S=,--suffix= -t=,--target-directory= -T,--no-target-directory --update? "
               "-u -v,--verbose -Z,--context --help --version"),
    "touch": Spec("-a -c,--no-create -d=,--date= -f -h,--no-dereference -m -r=,--reference= -t= --time= "
                  "--help --version"),
    "chmod": Spec("-c,--changes -f,--silent,--quiet -v,--verbose --no-preserve-root --preserve-root "
                  "--reference= -R,--recursive --help --version"),
    "mkdir": MKDIR,
}
# A chmod mode can look like an option (-x, -rw).
_CHMOD_MODE = re.compile(r"[-+=][rwxXstugo]*([,][ugoa]*[-+=][rwxXstugo]*)*|[ugoa]*([-+=][rwxXstugo]*)+(,.*)?|[0-7]{1,4}")


def scoped_paths(name, words, i, ctx):
    """(operand word indexes the command changes, the target directory index or None, recursive).

    For mv the last operand is the destination unless -t names one. Raises
    Unknown or Dynamic like parse.
    """
    spec = SCOPED[name]
    start = i + 1
    mode_at = None
    if name == "chmod":
        rest = []
        for k in range(start, len(words)):
            t = words[k].text
            if mode_at is None and t.startswith("-") and _CHMOD_MODE.fullmatch(t) and not t.startswith("--"):
                mode_at = k
                continue
            rest.append(words[k])
        opts, operands = parse(spec, rest, 0, ctx)
        index = [k for k in range(start, len(words)) if k != mode_at]
        operands = [index[k] for k in operands]
        if mode_at is None and not any(o.key == "reference" for o in opts):
            operands = operands[1:]  # the mode
        return operands, None, any(o.key == "recursive" for o in opts)
    opts, operands = parse(spec, words, start, ctx)
    target = next((o.vword for o in opts if o.key == "target-directory"), None)
    recursive = any(o.key == "recursive" for o in opts) or name == "mv"
    return operands, target, recursive


def copy_targets(name, words, i, ctx):
    """(what refuses the call or None, [(path text, its word)] of what the call writes to)."""
    if name == "cp":
        opts, operands = parse(CP, words, i + 1, ctx)
        w = _first_write(CP, opts)
        if w:
            return w % "cp", []
        target = [(o.value, words[o.vword]) for o in opts if o.key == "target-directory"]
        if target:
            return None, target
        if len(operands) < 2:
            return "`cp` has no destination the guard can find", []
        return None, [(words[operands[-1]].text, words[operands[-1]])]
    if name == "rsync":
        opts, operands = parse(RSYNC, words, i + 1, ctx)
        w = _first_write(RSYNC, opts)
        if w:
            return w % "rsync", []
        for k in operands:
            t = words[k].text
            if t.startswith("rsync://") or re.match(r"[^/]*:", t) and not t.startswith(("./", "/")):
                return "`rsync %s` copies to or from another machine the guard cannot see" % t, []
        if len(operands) < 2:
            return None, []
        return None, [(words[operands[-1]].text, words[operands[-1]])]
    _, operands = parse(MKDIR if name == "mkdir" else TEE, words, i + 1, ctx)
    return None, [(words[k].text, words[k]) for k in operands]


def check_patch(words, i, ctx):
    opts, _ = parse(PATCH, words, i + 1, ctx)
    w = _first_write(PATCH, opts)
    if w:
        return w % "patch"
    if not any(o.key == "dry-run" for o in opts):
        return "`patch` changes the files its patch names"
    return None


# git ------------------------------------------------------------------------------

GIT_GLOBAL = Spec("-p,--paginate -P,--no-pager --no-replace-objects --no-lazy-fetch --no-optional-locks "
                  "--no-advice --literal-pathspecs --glob-pathspecs --noglob-pathspecs --icase-pathspecs --bare "
                  "--version --help --html-path --man-path --info-path -C= -c= --namespace= --list-cmds= "
                  "--attr-source= --exec-path? --git-dir= --work-tree= --config-env= --super-prefix=",
                  writes={"exec-path": "runs git programs from a directory of its choice",
                          "git-dir": "points git at another repository",
                          "work-tree": "points git at another work tree",
                          "config-env": "sets git config from a variable the guard cannot see",
                          "super-prefix": "is an internal option"})

_DIFF = ("-p,-u,--patch -s,--no-patch -U=,--unified= --output= --output-indicator-new= --output-indicator-old= "
         "--output-indicator-context= --raw --patch-with-raw --indent-heuristic --no-indent-heuristic --minimal "
         "--patience --histogram --anchored= --diff-algorithm= --stat? --compact-summary --numstat --shortstat "
         "-X?,--dirstat? --cumulative --dirstat-by-file? --summary --patch-with-stat -z --name-only --name-status "
         "--submodule? --color? --no-color --color-moved? --no-color-moved --color-moved-ws= --no-color-moved-ws "
         "--word-diff? --word-diff-regex= --color-words? --no-renames --rename-empty --no-rename-empty --check "
         "--ws-error-highlight= --full-index --binary --abbrev? -B?,--break-rewrites? -M?,--find-renames? "
         "-C?,--find-copies? --find-copies-harder -D,--irreversible-delete -l= --diff-filter= -S= -G= "
         "--find-object= --pickaxe-all --pickaxe-regex -O= --skip-to= --rotate-to= -R --relative? --no-relative "
         "-a,--text --ignore-cr-at-eol --ignore-space-at-eol -b,--ignore-space-change -w,--ignore-all-space "
         "--ignore-blank-lines -I=,--ignore-matching-lines= --inter-hunk-context= -W,--function-context "
         "--exit-code --quiet --ext-diff --no-ext-diff --textconv --no-textconv --ignore-submodules? "
         "--src-prefix= --dst-prefix= --no-prefix --default-prefix --line-prefix= --ita-invisible-in-index "
         "--ita-visible-in-index -1,--base -2,--ours -3,--theirs -0 --diff-merges= --no-diff-merges "
         "--combined-all-paths --remerge-diff --cc --dd -m -c -t -h,--help --no-pager")
# --no-pager is a git option, not one of diff's. After the command name git rejects it and does nothing.
_REVS = ("--follow --no-decorate --decorate? --decorate-refs= --decorate-refs-exclude= --clear-decorations --source "
         "--mailmap --no-mailmap --use-mailmap --no-use-mailmap --full-diff --log-size -L= # -n=,--max-count= "
         "--skip= --since=,--after= --since-as-filter= --until=,--before= --author= --committer= --grep-reflog= "
         "--grep= --all-match --invert-grep -i,--regexp-ignore-case --basic-regexp -E,--extended-regexp "
         "-F,--fixed-strings -P,--perl-regexp --remove-empty --merges --no-merges --min-parents= --max-parents= "
         "--no-min-parents --no-max-parents --first-parent --exclude-first-parent-only --not --all --branches? "
         "--tags? --remotes? --glob= --exclude= --exclude-hidden= --reflog --alternate-refs --single-worktree "
         "--ignore-missing --bisect --stdin --cherry-mark --cherry-pick --left-only --right-only --cherry "
         "-g,--walk-reflogs --merge --boundary --simplify-by-decoration --show-pulls --full-history --dense --sparse "
         "--simplify-merges --ancestry-path? --date-order --author-date-order --topo-order --reverse --no-walk? "
         "--do-walk --pretty? --format= --abbrev-commit --no-abbrev-commit --oneline --encoding= --expand-tabs? "
         "--no-expand-tabs --notes? --no-notes --show-notes? --show-notes-by-default --standard-notes "
         "--no-standard-notes --show-signature --relative-date --date= --parents --children --left-right --graph "
         "--show-linear-break? -q --count")

GIT_SUBS = {
    "log": Spec(_DIFF + " " + _REVS, writes={"output": "writes its output to a file",
                                             "ext-diff": "runs an external diff program"}),
    "show": Spec(_DIFF + " " + _REVS, writes={"output": "writes its output to a file",
                                              "ext-diff": "runs an external diff program"}),
    "diff": Spec(_DIFF + " --cached,--staged --no-index --merge-base",
                 writes={"output": "writes its output to a file", "ext-diff": "runs an external diff program"}),
    "status": Spec("-s,--short -b,--branch --show-stash --porcelain? --long -v,--verbose -u?,--untracked-files? "
                   "--ignore-submodules? --ignored? -z --column? --no-column --ahead-behind --no-ahead-behind "
                   "--renames --no-renames --find-renames? -h,--help"),
    "add": Spec("-n,--dry-run -v,--verbose -f,--force -i,--interactive -p,--patch -e,--edit --sparse "
                "-u,--update -A,--all,--no-ignore-removal --no-all,--ignore-removal -N,--intent-to-add --refresh "
                "--ignore-errors --ignore-missing --no-warn-embedded-repo --renormalize --chmod= "
                "--pathspec-from-file= --pathspec-file-nul -h,--help",
                writes={"interactive": "asks questions and opens an editor",
                        "patch": "asks questions and opens an editor", "edit": "opens an editor"}),
    "commit": Spec("-a,--all -p,--patch -C=,--reuse-message= -c=,--reedit-message= --fixup= --squash= "
                   "--reset-author --short --branch --porcelain --long -z,--null -F=,--file= --author= --date= "
                   "-m=,--message= -t=,--template= -s,--signoff --no-signoff --trailer= -n,--no-verify --verify "
                   "--allow-empty --allow-empty-message --cleanup= -e,--edit --no-edit --amend --no-post-rewrite "
                   "-i,--include -o,--only --pathspec-from-file= --pathspec-file-nul -u?,--untracked-files? "
                   "-v,--verbose -q,--quiet --dry-run --status --no-status -S?,--gpg-sign? --no-gpg-sign -h,--help",
                   writes={"patch": "asks questions and opens an editor", "edit": "opens an editor",
                           "reedit-message": "opens an editor"}),
    "blame": Spec("-b --root --show-stats -L= -l -t -S= --reverse= --first-parent -p,--porcelain --line-porcelain "
                  "--incremental --encoding= --contents= --date= --progress --no-progress -M? -C? --ignore-rev= "
                  "--ignore-revs-file= --color-lines --color-by-age --score-debug -f,--show-name "
                  "-n,--show-number -s -e,--show-email -w --abbrev= -c -h,--help"),
    "ls-files": Spec("-c,--cached -d,--deleted -m,--modified -o,--others -i,--ignored -s,--stage --directory "
                     "--no-empty-directory -u,--unmerged -k,--killed --resolve-undo -z -t -v -f --format= "
                     "-x=,--exclude= -X=,--exclude-from= --exclude-per-directory= --exclude-standard "
                     "--error-unmatch --with-tree= --full-name --recurse-submodules --abbrev? --debug --eol "
                     "--deduplicate --sparse -h,--help"),
    "grep": Spec("--cached --no-index --untracked --no-exclude-standard --exclude-standard --recurse-submodules -a,--text "
                 "--textconv --no-textconv -i,--ignore-case -I --max-depth= -r,--recursive --no-recursive "
                 "-w,--word-regexp -v,--invert-match -h -H --full-name -E,--extended-regexp -G,--basic-regexp "
                 "-P,--perl-regexp -F,--fixed-strings -n,--line-number --column -l,--files-with-matches "
                 "--name-only -L,--files-without-match -O?,--open-files-in-pager? -z,--null -o,--only-matching "
                 "-c,--count --color? --no-color --break --heading -p,--show-function -A=,--after-context= "
                 "-B=,--before-context= -C=,--context= # --threads= -f= -e= --and --or --not --all-match "
                 "-q,--quiet -m=,--max-count= -W,--function-context -h,--help",
                 writes={"open-files-in-pager": "runs a pager program on what it finds"}),
    "cat-file": Spec("-t -s -e -p --textconv --filters --path= --batch? --batch-check? --batch-command? "
                     "--batch-all-objects --buffer --unordered --allow-unknown-type --follow-symlinks -z -Z "
                     "--mailmap --no-mailmap --use-mailmap --no-use-mailmap -h,--help"),
    "check-ignore": Spec("-q,--quiet -v,--verbose --stdin -z -n,--non-matching --no-index -h,--help"),
    "rev-parse": Spec("--parseopt --sq-quote --keep-dashdash --stop-at-non-option --stuck-long --revs-only "
                      "--no-revs --flags --no-flags --default= --prefix= --verify -q,--quiet --sq --short? --not "
                      "--abbrev-ref? --symbolic --symbolic-full-name --all --branches? --tags? --remotes? --glob= "
                      "--exclude= --exclude-hidden= --disambiguate= --local-env-vars --path-format= --git-dir "
                      "--git-common-dir --resolve-git-dir= --git-path= --show-toplevel --show-superproject-working-tree "
                      "--shared-index-path --absolute-git-dir --is-inside-git-dir --is-inside-work-tree "
                      "--is-bare-repository --is-shallow-repository --show-cdup --show-prefix --show-object-format? "
                      "--since=,--after= --until=,--before= -h,--help"),
    "ls-tree": Spec("-d -r -t -l,--long -z --name-only,--name-status --object-only --full-name --full-tree "
                    "--format= --abbrev? -h,--help"),
    "shortlog": Spec("-n,--numbered -s,--summary -e,--email --format? --group= -c,--committer -w? " + _REVS),
    "apply": Spec("--stat --numstat --summary --check --index --intent-to-add -3,--3way --ours --theirs --union "
                  "--build-fake-ancestor= -R,--reverse --reject -z -p= -C= --unidiff-zero --apply --no-add "
                  "--allow-binary-replacement,--binary --exclude= --include= --ignore-space-change,--ignore-whitespace "
                  "--whitespace= --inaccurate-eof -v,--verbose -q,--quiet --recount --directory= --unsafe-paths "
                  "--allow-empty --cached -h,--help",
                  writes={"apply": "applies the patch", "reject": "writes reject files",
                          "build-fake-ancestor": "writes an index file", "3way": "merges the patch into files",
                          "index": "applies the patch to the index"}),
}
# The read forms below come from git 2.43 <command> -h. Each keeps only the options that list or show.
_DIFF_WRITES = {"output": "writes its output to a file", "ext-diff": "runs an external diff program"}
_BRANCH_WRITES = ("-t,--track? --no-track -u=,--set-upstream-to= --unset-upstream -d,--delete -D -m,--move -M "
                  "-c,--copy -C --create-reflog --edit-description -f,--force")
GIT_SUBS.update({
    "branch": Spec("-v,--verbose --no-verbose -q,--quiet --no-quiet --color? --no-color -r,--remotes --contains= "
                   "--no-contains= --abbrev? --no-abbrev -a,--all --omit-empty --no-omit-empty -l,--list "
                   "--show-current --merged= --no-merged= --column? --no-column --sort= --no-sort --points-at= "
                   "-i,--ignore-case --no-ignore-case --format= " + _BRANCH_WRITES,
                   writes={k: "changes branches" for k in ("track", "set-upstream-to", "unset-upstream", "delete",
                                                         "D", "move", "M", "copy", "C", "create-reflog",
                                                         "edit-description", "force")}),
    "tag": Spec("-l,--list -n? --column? --no-column --contains= --no-contains= --merged= --no-merged= "
                "--omit-empty --sort= --points-at= --format= --color? --no-color -i,--ignore-case "
                "-d,--delete -v,--verify -a,--annotate -m=,--message= -F=,--file= -e,--edit -s,--sign "
                "--cleanup= -u=,--local-user= -f,--force --create-reflog",
                writes={k: "creates, deletes or verifies tags" for k in (
                    "delete", "verify", "annotate", "message", "file", "edit", "sign", "cleanup", "local-user",
                    "force", "create-reflog")}),
    "describe": Spec("--contains --debug --all --tags --long --first-parent --abbrev? --exact-match --candidates= "
                     "--match= --exclude= --always --dirty? --broken? --no-contains --no-debug --no-all --no-tags "
                     "--no-long --no-first-parent --no-abbrev --no-exact-match --no-always --no-dirty --no-broken"),
    "show-ref": Spec("--tags --heads --exists --verify --head -d,--dereference -s?,--hash? --abbrev? -q,--quiet "
                     "--exclude-existing? --no-tags --no-heads --no-dereference --no-hash --no-abbrev --no-quiet"),
    "for-each-ref": Spec("-s,--shell -p,--perl --python --tcl --omit-empty --count= --format= --color? --no-color "
                         "--exclude= --sort= --points-at= --merged= --no-merged= --contains= --no-contains= "
                         "--ignore-case --stdin"),
    "merge-base": Spec("-a,--all --octopus --independent --is-ancestor --fork-point"),
    "name-rev": Spec("--name-only --tags --refs= --exclude= --all --annotate-stdin --undefined --always "
                     "--no-name-only --no-tags --no-undefined --no-always"),
    "symbolic-ref": Spec("-q,--quiet --short --recurse --no-recurse -d,--delete -m=",
                         writes={"delete": "deletes a symbolic ref", "m": "changes a symbolic ref"}),
    "count-objects": Spec("-v,--verbose -H,--human-readable"),
    "show-branch": Spec("-a,--all -r,--remotes --color? --no-color --more? --list --no-name --current --sha1-name "
                        "--merge-base --independent --topo-order --topics --sparse --date-order -g?,--reflog?"),
    "rev-list": Spec(_REVS + " --max-age= --min-age= --objects --objects-edge --objects-edge-aggressive "
                     "--disk-usage? --unpacked --header --object-names --no-object-names --no-abbrev --abbrev= "
                     "--bisect --bisect-vars --bisect-all --in-commit-order --timestamp --indexed-objects "
                     "--use-bitmap-index --filter= --missing= --exclude-promisor-objects"),
    "diff-tree": Spec(_DIFF + " -r --root --merge-base --stdin -v --no-commit-id --pretty? --format= --always "
                      "--combined-all-paths --encoding= --notes?", writes=_DIFF_WRITES),
    "whatchanged": Spec(_DIFF + " " + _REVS, writes=_DIFF_WRITES),
    "var": Spec("-l"),
    "ls-remote": Spec("-q,--quiet -t,--tags -h,--heads --refs --get-url --sort= --symref --exit-code "
                      "--upload-pack=", writes={"upload-pack": "runs a program of its choice on the other side"}),
    "config": Spec("--global --system --local --worktree -f=,--file= --blob= --get --get-all --get-regexp "
                   "--get-urlmatch -l,--list --fixed-value --get-color --get-colorbool -t=,--type= --bool --int "
                   "--bool-or-int --bool-or-str --path --expiry-date -z,--null --name-only --includes "
                   "--no-includes --show-origin --show-scope --default= --replace-all --add --unset --unset-all "
                   "--rename-section --remove-section -e,--edit",
                   writes={k: "changes git config" for k in ("replace-all", "add", "unset", "unset-all",
                                                            "rename-section", "remove-section", "edit")}),
})
GIT_SUBS["show"].number = True
GIT_SUBS["whatchanged"].number = True
GIT_SUBS["rev-list"].number = True
# Commands with a second word that picks what they do. Only the forms that list or show are read here.
GIT_ACTIONS = {
    "stash": {"list": Spec(_DIFF + " " + _REVS, writes=_DIFF_WRITES),
              "show": Spec(_DIFF + " -u,--include-untracked --no-include-untracked --only-untracked",
                           writes=_DIFF_WRITES)},
    "worktree": {"list": Spec("--porcelain --no-porcelain -v,--verbose --no-verbose --expire= --no-expire -z")},
    "reflog": {"show": Spec(_DIFF + " " + _REVS, writes=_DIFF_WRITES), "exists": Spec("")},
    "remote": {"get-url": Spec("--push --no-push --all --no-all")},
}
GIT_ACTION_DEFAULT = {"reflog": "show", "stash": None, "worktree": None}
GIT_LIST = ("log, show, diff, status, add, commit, blame, grep, ls-files, branch and tag listing, stash list, "
            "rev-list, config --get and the like")


def _git_form_why(sub, opts, operands, words):
    """Why a parsed call of a read-capable git command would change something, else None."""
    keys = {o.key for o in opts}
    if sub == "branch" and operands and not keys & {"list", "contains", "no-contains", "merged", "no-merged",
                                                   "points-at"}:
        return "`git branch <name>` creates a branch"
    if sub == "tag" and operands and "list" not in keys and "n" not in keys:
        return "`git tag <name>` creates a tag"
    if sub == "symbolic-ref" and len(operands) != 1:
        return "`git symbolic-ref` with two names changes a symbolic ref"
    if sub == "config":
        reads = {"get", "get-all", "get-regexp", "get-urlmatch", "list", "get-color", "get-colorbool"}
        if not keys & reads:
            return "`git config` without --get or --list sets a value"
    if sub == "var" and len(operands) > 1:
        return "`git var` takes one name"
    if sub == "ls-remote" and operands and ("::" in words[operands[0]].text or words[operands[0]].dynamic):
        return "`git ls-remote %s` may name a remote helper, which runs a program" % words[operands[0]].text
    return None

# git -c keys that never make git run a program or write a file of their own.
_GIT_SAFE_KEY = re.compile(r"(color\.[\w.-]+|core\.quotepath|log\.\w+|i18n\.\w+|grep\.\w+|status\.\w+|"
                           r"blame\.\w+|core\.abbrev|core\.whitespace|column\.\w+|advice\.\w+|format\.pretty|"
                           r"pretty\.[\w-]+|safe\.directory|user\.(name|email)|init\.defaultbranch|"
                           r"diff\.(noprefix|mnemonicprefix|relative|renames|renamelimit|algorithm|context|"
                           r"interhunkcontext|indentheuristic|colormoved|colormovedws|statgraphwidth|wserrorhighlight|"
                           r"statnamewidth|dirstat|ignoresubmodules|submodule|suppressblankempty|wordregex|"
                           r"orderfile|srcprefix|dstprefix|autorefreshindex))$", re.I)
_BOOL = re.compile(r"(?i)(|true|false|yes|no|on|off|0|1)$")
SAFE_PAGERS = {"cat", "less", "more"}


def safe_pager(value):
    """True when a pager setting runs only cat, less or more with flags that write nothing."""
    parts = value.split()
    if not parts:
        return True
    if os.path.basename(parts[0]) not in SAFE_PAGERS or any(c in value for c in "|;&$`<>()"):
        return False
    return all(safe_less_flags(p) for p in parts[1:])


def safe_less_flags(text):
    """True when one word of less flags (as in LESS or a pager setting) writes no file and runs nothing."""
    if not text.startswith("-") or text.startswith("-+"):
        return False
    if text.startswith("--"):
        name = text[2:].split("=", 1)[0]
        try:
            key = LESS.long[LESS.find_long(name)][1]
        except Unknown:
            return False
        return key not in LESS.writes
    body = text[1:]
    for j, c in enumerate(body):
        if c not in LESS.short:
            return False
        kind, key = LESS.short[c]
        if key in LESS.writes:
            return False
        if kind:
            return True  # the rest of the word is its value
    return True


def git_config_why(item):
    """Why a git -c key=value may not be set in a script that names a piece, else None."""
    key, _, value = item.partition("=")
    low = key.lower()
    if re.fullmatch(r"pager\.[\w-]+", low):
        return None if _BOOL.match(value) or safe_pager(value) else "`git -c %s` makes git run a pager program" % key
    if low == "core.pager":
        return None if safe_pager(value) else "`git -c %s` makes git run a pager program" % key
    if _GIT_SAFE_KEY.match(low):
        return None
    return "`git -c %s` is a setting the guard does not trust, since it can make git run another program" % key


def check_git(words, i, ctx):
    """What a git call does that pv does not allow in a script that names a piece, else None."""
    k, n = i + 1, len(words)
    while k < n and words[k].text.startswith("-"):
        w = words[k]
        if not ctx.option_safe(w):
            raise Dynamic(w.text)
        t = w.text
        name, eq, val = t.partition("=")
        if name.startswith("--"):
            if name[2:] not in GIT_GLOBAL.long:
                raise Unknown(name)
            kind, key = GIT_GLOBAL.long[name[2:]]
        else:
            if len(t) != 2 or t[1] not in GIT_GLOBAL.short:
                raise Unknown(t)
            kind, key, eq = GIT_GLOBAL.short[t[1]][0], GIT_GLOBAL.short[t[1]][1], ""
        if key in GIT_GLOBAL.writes and (kind != "?" or eq):
            return "`git %s` %s" % (name, GIT_GLOBAL.writes[key])
        if kind == "=" and not eq:
            if k + 1 >= n:
                raise Unknown(name)
            k += 1
            val = words[k].text
            if key == "c" and ctx.unknown(words[k]):
                return "`git -c` sets a value the guard cannot see (`%s`)" % words[k].text
        if key == "c":
            why = git_config_why(val)
            if why:
                return why
        k += 1
    if k >= n:
        return None
    if not ctx.option_safe(words[k]) or ctx.unknown(words[k]):
        raise Dynamic(words[k].text)
    sub = words[k].text
    spec = GIT_SUBS.get(sub)
    label = sub
    if sub in GIT_ACTIONS:
        nxt = words[k + 1] if k + 1 < n else None
        if nxt is not None and (not ctx.option_safe(nxt) or ctx.unknown(nxt)):
            raise Dynamic(nxt.text)
        action = nxt.text if nxt is not None and nxt.text in GIT_ACTIONS[sub] else None
        if action is not None:
            k += 1
        elif sub == "remote" and (nxt is None or nxt.text in ("-v", "--verbose")):
            return None if k + 2 >= n else "`git remote %s` is not a form of git remote pv trusts" % words[k + 2].text
        else:
            action = GIT_ACTION_DEFAULT.get(sub)
            changes = sub == "reflog" and nxt is not None and nxt.text in ("expire", "delete")
            if action is None or changes or (nxt is not None and not nxt.text.startswith("-") and sub != "reflog"):
                return ("`git %s %s` is not a form of git %s pv trusts in a script that names a plainvoice piece "
                        "(only %s)" % (sub, nxt.text if nxt is not None else "", sub,
                                       ", ".join(sorted(GIT_ACTIONS[sub]))))
        spec = GIT_ACTIONS[sub][action]
        label = sub + " " + action
    if spec is None:
        return "`git %s` is not one of the git commands pv trusts in a script that names a plainvoice piece (%s)" \
               % (sub, GIT_LIST)
    opts, operands = parse(spec, words, k + 1, ctx)
    w = _first_write(spec, opts)
    if w:
        return w % ("git " + label)
    if sub == "apply" and not any(o.key in ("check", "stat", "numstat", "summary") for o in opts):
        return "`git apply` changes the files its patch names"
    return _git_form_why(sub, opts, operands, words)


# Words the shell will expand ----------------------------------------------------------

_BRACE = re.compile(r"\{([^{}]*,[^{}]*)\}")
GLOB_CAP = 2000


def brace_words(text, cap=64):
    """The words a brace expansion makes of text, at most cap of them."""
    out = [text]
    while True:
        changed, nxt = False, []
        for t in out:
            m = _BRACE.search(t)
            if not m:
                nxt.append(t)
                continue
            changed = True
            for part in m.group(1).split(","):
                nxt.append(t[:m.start()] + part + t[m.end():])
        out = nxt[:cap]
        if not changed or len(nxt) >= cap:
            return out


def glob_names(text, bases, iglob=None):
    """The names a glob expands to in each base directory, at most GLOB_CAP of them.

    iglob, when given, replaces glob.iglob, so the caller can count the work.
    """
    out = []
    for base in bases:
        if base is None:
            return None
        pattern = text if os.path.isabs(text) else os.path.join(base, text)
        found = iglob(pattern) if iglob else itertools.islice(glob.iglob(pattern), GLOB_CAP)
        for m in found:
            out.append(m if os.path.isabs(text) else os.path.relpath(m, base))
    return out
