"""A small reader for the shell commands the floor guard looks at.

It splits a command into simple commands, words, redirects and heredocs the
way a POSIX shell reads them. It parses command substitutions and
backticks as nested scripts, also inside $(( )), ${ } and an arithmetic
command (( )). It decodes $'...' the way bash does. It expands nothing
else. A word keeps $VAR, ~user and substitutions as written and says so in
Word.dynamic. Word.split says an expansion stands outside double quotes,
where the shell splits its value into more words.

Every scan moves forward through the text in chunks matched by plain
character classes, so the time is linear in the length of the command.
Anything it cannot read raises ParseError.
"""

import re

MAX_DEPTH = 40


class ParseError(Exception):
    """The command could not be read."""


# Bash splits words on space, tab and newline only. Every other character, a carriage return, a
# no-break space or a control character included, is part of a word.
_WS = re.compile(r"[ \t]+")
_PLAIN = re.compile(r"[^ \t\n'\"\\$`<>|;&()]+")
_DQ_PLAIN = re.compile(r"[^\"\\$`]+")
_BQ_PLAIN = re.compile(r"[^`\\]+")
_ANSI_PLAIN = re.compile(r"[^'\\]+")
_ARITH_PLAIN = re.compile(r"[^()$`'\"\\]+")
# Two operands with only blanks between them are not arithmetic, so bash reads (( as two subshells.
_NOT_ARITH = re.compile(r"[\w.\]}][ \t\n]+[\w.$({\[]")
_ANSI = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n", "r": "\r", "t": "\t",
         "v": "\v", "\\": "\\", "'": "'", '"': '"', "?": "?"}
_BRACE_PLAIN = re.compile(r"[^{}'\"\\$`]+")
_FD_PREFIX = re.compile(r"[0-9]+(?=[<>])")
_REDIR = re.compile(r"<<<|<<-|<<|<>|<&|<\(|>>|>&|>\||>\(|<|>")
# zsh reads $~name, $=name and $^name as the variable with a flag (glob, split, join).
_VAR = re.compile(r"\$(?:[~=^]*[A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!-])")
# zsh's clobber forms, each the same as the bash redirect it is written beside.
_ZSH_CLOBBER = {">": (">!",), ">>": (">>!", ">>|"), ">&": (">&!", ">&|"), "&>": ("&>!", "&>|"),
                "&>>": ("&>>!", "&>>|")}
SEPARATORS = ("&&", "||", ";;", "|&", ";", "&", "|", "(", ")")
# Words that may stand before [[ in one simple command.
TEST_LEAD = {"if", "elif", "while", "until", "!", "then", "do", "else", "{", "time"}


class Word:
    """One shell word. text has the quotes taken out and expansions left as written."""

    __slots__ = ("text", "subs", "quoted", "dynamic", "split")

    def __init__(self):
        self.text = ""
        self.subs = []      # scripts of the $( ) and backticks inside the word
        self.quoted = False
        self.dynamic = False  # the value depends on an expansion the reader does not do
        self.split = False    # an expansion stands outside double quotes

    def __repr__(self):
        return "Word(%r)" % self.text


class Simple:
    """One simple command with its words, redirects, heredocs and the operator before it."""

    __slots__ = ("words", "redirects", "heredocs", "subs", "sep", "funcdef", "src", "span", "pipe")

    def __init__(self, sep=None):
        self.funcdef = None  # the name, when this is the head of a function definition: name ( )
        self.words = []
        self.redirects = []  # (operator, Word or None)
        self.heredocs = []   # (body, expands)
        self.subs = []       # scripts from process substitution and expanding heredoc bodies
        self.sep = sep       # the operator that came before this command
        self.src = None      # the text this command was read from, with its place in it
        self.span = None     # (start, end) of the command in src
        self.pipe = None     # [start, end] of the pipeline it belongs to in src

    def text(self):
        """The pipeline this command is part of, as written, or None."""
        if self.src is None or self.pipe is None:
            return None
        return self.src[self.pipe[0]:self.pipe[1]].strip(" \t\n")

    def empty(self):
        return not (self.words or self.redirects or self.heredocs or self.subs)


_EMPTY_PARENS = re.compile(r"\([ \t]*\)")
_FUNC_NAME = re.compile(r"[^ \t\n$`'\"\\<>|&;()=]+")


def _function_head(cur):
    """The function name when the words so far are `name` or `function name`, else None."""
    ws = cur.words
    if cur.redirects or cur.heredocs or cur.subs or not ws or len(ws) > 2:
        return None
    if any(w.quoted or w.dynamic for w in ws):
        return None
    if len(ws) == 2 and ws[0].text != "function":
        return None
    name = ws[-1].text
    return name if _FUNC_NAME.fullmatch(name) else None


def parse(text, depth=0):
    """The simple commands of a command string, in order."""
    return _Parser(text, depth).run(stop_paren=False)


def parse_text_subs(text, depth=0):
    """Scripts of the $( ) and backticks in text that is not shell syntax, such as an expanding heredoc body."""
    out = []
    i, n = 0, len(text)
    while i < n:
        j = text.find("$(", i)
        k = text.find("`", i)
        if j < 0 and k < 0:
            break
        if k < 0 or (0 <= j < k):
            if text.startswith("$((", j):
                holder = Word()
                i = _Parser(text, depth + 1).dollar_dparen(j, holder)
                out.extend(holder.subs)
                continue
            p = _Parser(text, depth + 1)
            p.i = j + 2
            out.append(p.run(stop_paren=True))
            i = p.i
        else:
            body, end = _Parser(text, depth + 1).backtick(k)
            out.append(parse(body, depth + 1))
            i = end
    return out


def _link_pipes(out):
    """Gives every command the span of the pipeline it is part of."""
    prev = None
    for simple in out:
        if simple.span is None:
            continue
        if prev is not None and simple.sep in ("|", "|&"):
            simple.pipe = prev.pipe
            simple.pipe[1] = simple.span[1]
        else:
            simple.pipe = [simple.span[0], simple.span[1]]
        prev = simple
    return out


class _Parser:
    def __init__(self, text, depth):
        if depth > MAX_DEPTH:
            raise ParseError("nested too deep")
        self.s = text
        self.n = len(text)
        self.i = 0
        self.depth = depth
        self.pending = []  # heredocs waiting for the end of the line: (simple, delimiter, strip_tabs, expands)
        self._arith_one = -1  # where the last $(( came down to one open paren
        self.seg = 0  # where the command being read started

    # Scripts
    def run(self, stop_paren):
        s, n = self.s, self.n
        out = []
        cur = Simple()
        expect = None
        at_word_start = True
        in_test = False  # inside [[ ]], where < > && || ( ) are part of the test
        last = -1
        self.seg = self.i
        while self.i < n:
            if self.i <= last:
                # Every pass of this loop consumes text. One that does not is a bug, never a hang.
                raise ParseError("the reader made no progress at offset %d" % self.i)
            last = self.i
            c = s[self.i]
            if in_test and c in "<>&|()":
                op = s[self.i:self.i + 2] if s.startswith(("&&", "||"), self.i) else c
                self.i += len(op)
                tw = Word()
                tw.text = op
                cur.words.append(tw)
                at_word_start = True
                continue
            if c in " \t":
                self.i = _WS.match(s, self.i).end()
                at_word_start = True
                continue
            if c == "\\" and s.startswith("\\\n", self.i):
                self.i += 2
                continue
            if c == "\n":
                nl = self.i
                self.i += 1
                if expect:
                    raise ParseError("a redirect has no target")
                if self.pending:
                    self.read_heredocs()
                cur = self.finish(cur, out, "\n", nl)
                at_word_start = True
                continue
            if c == "#" and at_word_start:
                j = s.find("\n", self.i)
                self.i = n if j < 0 else j
                continue
            if c == ")" and stop_paren:
                if expect:
                    raise ParseError("a redirect has no target")
                self.i += 1
                self.finish(cur, out, None, self.i - 1)
                return _link_pipes(out)
            if s.startswith("&>", self.i):
                expect = "&>>" if s.startswith("&>>", self.i) else "&>"
                self.i += len(expect)
                self.i += self.clobber(expect)
                continue
            if c == "(" and not expect and s.startswith("((", self.i) and all(
                    not x.quoted and x.text in TEST_LEAD | {"for"} for x in cur.words):
                w = self.arith_command()
                if w is not None:
                    cur.words.append(w)
                    at_word_start = False
                    continue
            if c == "(" and not expect:
                fname = _function_head(cur)
                m = _EMPTY_PARENS.match(s, self.i) if fname else None
                if m:
                    cur.funcdef = fname
                    self.i = m.end()
                    cur = self.finish(cur, out, ";", self.i)
                    at_word_start = True
                    continue
            if c in ";&|()":
                if expect:
                    raise ParseError("a redirect has no target")
                op = next(o for o in SEPARATORS if s.startswith(o, self.i))
                end = self.i
                self.i += len(op)
                cur = self.finish(cur, out, op, end)
                at_word_start = True
                continue
            m = _FD_PREFIX.match(s, self.i) if at_word_start else None
            if m:
                self.i = m.end()
                continue
            if c in "<>":
                if expect:
                    raise ParseError("a redirect has no target")
                op = _REDIR.match(s, self.i).group(0)
                self.i += len(op)
                self.i += self.clobber(op)
                if op in ("<(", ">("):
                    sub = _Parser(s, self.depth + 1)
                    sub.i = self.i
                    cur.subs.append(sub.run(stop_paren=True))
                    self.i = sub.i
                    continue
                expect = op
                at_word_start = True
                continue
            w = self.word()
            at_word_start = False
            if not expect and not w.quoted:
                # A quoted or escaped lead word (\time) is a command, so [[ after it is an argument.
                if w.text == "[[" and all(not x.quoted and x.text in TEST_LEAD for x in cur.words):
                    in_test = True
                elif w.text == "]]":
                    in_test = False
            if expect:
                if expect in ("<<", "<<-"):
                    self.pending.append((cur, w.text, expect == "<<-", not w.quoted))
                cur.redirects.append((expect, w))
                expect = None
            else:
                cur.words.append(w)
        if stop_paren:
            raise ParseError("a ( is never closed")
        if expect:
            raise ParseError("a redirect has no target")
        if self.pending:
            # The shell reads to the end of input when a heredoc never closes.
            for simple, _, _, expands in self.pending:
                simple.heredocs.append(("", expands))
            self.pending = []
        self.finish(cur, out, None, self.i)
        return _link_pipes(out)

    def clobber(self, op):
        """1 when the redirect op just read goes on with zsh's ! or | (>!, >>!, &>|), else 0."""
        forms = _ZSH_CLOBBER.get(op, ())
        nxt = self.s[self.i:self.i + 1]
        return 1 if nxt and op + nxt in forms else 0

    def finish(self, cur, out, sep, end):
        """Closes the command cur, which ends at end. The next one starts after the operator sep."""
        if not cur.empty():
            cur.src, cur.span = self.s, (self.seg, end)
            out.append(cur)
        self.seg = self.i
        return Simple(sep)

    def read_heredocs(self):
        s, n = self.s, self.n
        for simple, delim, strip_tabs, expands in self.pending:
            body = []
            while self.i < n:
                j = s.find("\n", self.i)
                line = s[self.i:n if j < 0 else j]
                self.i = n if j < 0 else j + 1
                cand = line.lstrip("\t") if strip_tabs else line
                if cand == delim:
                    break
                body.append(cand)
            text = "\n".join(body)
            simple.heredocs.append((text, expands))
            if expands:
                simple.subs.extend(parse_text_subs(text, self.depth + 1))
        self.pending = []

    # Words
    def word(self):
        s, n = self.s, self.n
        w = Word()
        parts = []
        start = self.i
        while self.i < n:
            c = s[self.i]
            m = _PLAIN.match(s, self.i)
            if m:
                parts.append(m.group(0))
                self.i = m.end()
                continue
            if c == "'":
                j = s.find("'", self.i + 1)
                if j < 0:
                    raise ParseError("a ' is never closed")
                parts.append(s[self.i + 1:j])
                w.quoted = True
                self.i = j + 1
                continue
            if c == '"':
                self.double(w, parts)
                continue
            if c == "\\":
                if self.i + 1 < n:
                    if s[self.i + 1] != "\n":
                        parts.append(s[self.i + 1])
                    w.quoted = True
                self.i += 2
                continue
            if c == "$":
                was = w.dynamic
                w.dynamic = False
                self.dollar(w, parts, ansi=True)
                w.split = w.split or w.dynamic
                w.dynamic = was or w.dynamic
                continue
            if c == "`":
                start = self.i
                body, self.i = self.backtick(self.i)
                w.subs.append(parse(body, self.depth + 1))
                parts.append(s[start:self.i])
                w.dynamic = True
                w.split = True
                continue
            break
        if self.i == start:
            raise ParseError("the reader cannot start a word at offset %d (%r)" % (start, s[start:start + 1]))
        w.text = "".join(parts)
        if not w.quoted and w.text.startswith("~"):
            w.dynamic = w.dynamic or not re.fullmatch(r"~(?:/.*)?", w.text, re.S)
        return w

    def double(self, w, parts):
        s, n = self.s, self.n
        w.quoted = True
        self.i += 1
        while self.i < n:
            c = s[self.i]
            m = _DQ_PLAIN.match(s, self.i)
            if m:
                parts.append(m.group(0))
                self.i = m.end()
                continue
            if c == '"':
                self.i += 1
                return
            if c == "\\":
                nxt = s[self.i + 1] if self.i + 1 < n else ""
                if nxt in ("$", "`", '"', "\\"):
                    parts.append(nxt)
                elif nxt != "\n":
                    parts.append("\\" + nxt)
                self.i += 2
                continue
            if c == "$":
                self.dollar(w, parts, ansi=False)
                continue
            if c == "`":
                start = self.i
                body, self.i = self.backtick(self.i)
                w.subs.append(parse(body, self.depth + 1))
                parts.append(s[start:self.i])
                w.dynamic = True
                continue
        raise ParseError('a " is never closed')

    def dollar(self, w, parts, ansi):
        s = self.s
        start = self.i
        if s.startswith("$((", start):
            self.i = self.dollar_dparen(start, w)
            w.dynamic = True
        elif s.startswith("$(", start):
            sub = _Parser(s, self.depth + 1)
            sub.i = start + 2
            w.subs.append(sub.run(stop_paren=True))
            self.i = sub.i
            w.dynamic = True
        elif s.startswith("${", start):
            self.i = self.brace(start + 2, w)
            w.dynamic = True
        elif ansi and s.startswith("$'", start):
            self.i, text = self.ansi(start + 2)
            w.quoted = True
            parts.append(text)
            return
        else:
            m = _VAR.match(s, start)
            if m:
                self.i = m.end()
                w.dynamic = True
            else:
                self.i = start + 1
        parts.append(s[start:self.i])

    def brace(self, i, w):
        """The index after the } that closes a ${ opened before i.

        It reads the operand the way bash does: quotes protect a brace,
        nested braces count and a substitution inside is a script that
        runs, so it joins the word's subs.
        """
        s, n = self.s, self.n
        depth = 1
        while i < n:
            m = _BRACE_PLAIN.match(s, i)
            if m:
                i = m.end()
                continue
            c = s[i]
            if c == "\\":
                i += 2
            elif c == "'":
                j = s.find("'", i + 1)
                if j < 0:
                    raise ParseError("a ' inside ${ is never closed")
                i = j + 1
            elif c in ('"', "$"):
                inner = Word()
                self.i = i
                if c == '"':
                    self.double(inner, [])
                else:
                    self.dollar(inner, [], ansi=True)
                w.subs.extend(inner.subs)
                i = self.i
            elif c == "`":
                body, i = self.backtick(i)
                w.subs.append(parse(body, self.depth + 1))
            elif c == "{":
                depth += 1
                i += 1
            else:  # }
                depth -= 1
                i += 1
                if depth == 0:
                    return i
        raise ParseError("a ${ is never closed")

    def ansi(self, i):
        """(index after the closing quote, decoded text) of a $'...' string whose body starts at i."""
        s, n = self.s, self.n
        out = []
        while True:
            if i >= n:
                raise ParseError("a $' is never closed")
            m = _ANSI_PLAIN.match(s, i)
            if m:
                out.append(m.group(0))
                i = m.end()
                continue
            if s[i] == "'":
                return i + 1, "".join(out)
            if i + 1 >= n:
                raise ParseError("a $' is never closed")
            c = s[i + 1]
            i += 2
            if c in _ANSI:
                out.append(_ANSI[c])
            elif c in "01234567":
                m = re.match(r"[0-7]{0,2}", s[i:i + 2])
                out.append(chr(int(c + m.group(0), 8) & 0xFF))
                i += m.end()
            elif c in "xuU":
                m = re.match(r"[0-9A-Fa-f]{1,%d}" % {"x": 2, "u": 4, "U": 8}[c], s[i:i + 8])
                if m:
                    code = int(m.group(0), 16)
                    out.append(chr(code) if code < 0x110000 else "")
                    i += m.end()
                else:
                    out.append("\\" + c)
            elif c == "c" and i < n:
                out.append(chr(ord(s[i]) & 0x1F))
                i += 1
            else:
                out.append("\\" + c)

    def skip_arith(self, i, w, flat=None):
        """The index after the )) that closes arithmetic opened before i.

        Substitutions inside it run, so they join w.subs. flat, when given,
        collects the arithmetic text with each substitution as 0.
        """
        s, n = self.s, self.n
        depth = 2
        while i < n:
            m = _ARITH_PLAIN.match(s, i)
            if m:
                if flat is not None:
                    flat.append(m.group(0))
                i = m.end()
                continue
            c = s[i]
            if c in "()":
                depth += 1 if c == "(" else -1
                i += 1
                if depth == 1 and c == ")":
                    self._arith_one = i - 1
                if depth == 0:
                    return i
                if flat is not None:
                    flat.append(c)
                continue
            if c == "\\":
                i += 2
            elif c == "'":
                j = s.find("'", i + 1)
                if j < 0:
                    raise ParseError("a ' inside $(( is never closed")
                if flat is not None:
                    flat.append(s[i + 1:j])
                i = j + 1
            elif c == '"':
                inner = Word()
                self.i = i
                self.double(inner, flat if flat is not None else [])
                w.subs.extend(inner.subs)
                i = self.i
            elif c == "`":
                body, i = self.backtick(i)
                w.subs.append(parse(body, self.depth + 1))
                if flat is not None:
                    flat.append("0")
            else:  # $
                self.i = i
                inner = Word()
                self.dollar(inner, [], ansi=False)
                w.subs.extend(inner.subs)
                i = self.i
                if flat is not None:
                    flat.append("0")
        raise ParseError("a $(( is never closed")

    def dollar_dparen(self, start, w):
        """The index after a $(( at start, read as bash reads it.

        It is arithmetic when the two parens that close it stand together
        and the text is arithmetic. Otherwise bash reads $( with a subshell
        inside, as in $((rm x) | cat), so the command joins w.subs.
        """
        flat = []
        end = self.skip_arith(start + 3, w, flat)
        if self._arith_one == end - 2 and not _NOT_ARITH.search("".join(flat)):
            return end
        sub = _Parser(self.s, self.depth + 1)
        sub.i = start + 2
        try:
            w.subs.append(sub.run(stop_paren=True))
        except ParseError:
            return end  # not a command either, so the arithmetic reading stands
        return max(end, sub.i)

    def arith_command(self):
        """The word of an arithmetic command (( )) at self.i, or None when bash would read two subshells."""
        w = Word()
        flat = []
        start = self.i
        end = self.skip_arith(start + 2, w, flat)
        if _NOT_ARITH.search("".join(flat)):
            self.i = start
            return None
        w.text = self.s[start:end]
        w.dynamic = True
        self.i = end
        return w

    def backtick(self, i):
        """(body, index after the closing backtick) for a backtick at i."""
        s, n = self.s, self.n
        j = i + 1
        body = []
        while j < n:
            m = _BQ_PLAIN.match(s, j)
            if m:
                body.append(m.group(0))
                j = m.end()
                continue
            if s[j] == "\\":
                nxt = s[j + 1] if j + 1 < n else ""
                body.append(nxt if nxt in ("`", "\\", "$") else "\\" + nxt)
                j += 2
                continue
            return "".join(body), j + 1
        raise ParseError("a backtick is never closed")
