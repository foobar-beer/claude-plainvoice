"""A small reader for the shell commands the floor guard looks at.

It splits a command into simple commands, words, redirects and heredocs the
way a POSIX shell reads them. It parses command substitutions and
backticks as nested scripts. It does not expand anything. A word keeps
$VAR, ~user and substitutions as written and says so in Word.dynamic.

Every scan moves forward through the text in chunks matched by plain
character classes, so the time is linear in the length of the command.
Anything it cannot read raises ParseError.
"""

import re

MAX_DEPTH = 40


class ParseError(Exception):
    """The command could not be read."""


_WS = re.compile(r"[ \t\r]+")
_PLAIN = re.compile(r"[^\s'\"\\$`<>|;&()]+")
_DQ_PLAIN = re.compile(r"[^\"\\$`]+")
_BQ_PLAIN = re.compile(r"[^`\\]+")
_ANSI_PLAIN = re.compile(r"[^'\\]+")
_ARITH_PLAIN = re.compile(r"[^()]+")
_BRACE_PLAIN = re.compile(r"[^{}'\"\\$`]+")
_FD_PREFIX = re.compile(r"[0-9]+(?=[<>])")
_REDIR = re.compile(r"<<<|<<-|<<|<>|<&|<\(|>>|>&|>\||>\(|<|>")
_VAR = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!-])")
SEPARATORS = ("&&", "||", ";;", "|&", ";", "&", "|", "(", ")")
# Words that may stand before [[ in one simple command.
TEST_LEAD = {"if", "elif", "while", "until", "!", "then", "do", "else", "{", "time"}


class Word:
    """One shell word. text has the quotes taken out and expansions left as written."""

    __slots__ = ("text", "subs", "quoted", "dynamic")

    def __init__(self):
        self.text = ""
        self.subs = []      # scripts of the $( ) and backticks inside the word
        self.quoted = False
        self.dynamic = False  # the value depends on an expansion the reader does not do

    def __repr__(self):
        return "Word(%r)" % self.text


class Simple:
    """One simple command with its words, redirects, heredocs and the operator before it."""

    __slots__ = ("words", "redirects", "heredocs", "subs", "sep")

    def __init__(self, sep=None):
        self.words = []
        self.redirects = []  # (operator, Word or None)
        self.heredocs = []   # (body, expands)
        self.subs = []       # scripts from process substitution and expanding heredoc bodies
        self.sep = sep       # the operator that came before this command

    def empty(self):
        return not (self.words or self.redirects or self.heredocs or self.subs)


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
                i = _Parser(text, depth + 1).skip_arith(j + 3)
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


class _Parser:
    def __init__(self, text, depth):
        if depth > MAX_DEPTH:
            raise ParseError("nested too deep")
        self.s = text
        self.n = len(text)
        self.i = 0
        self.depth = depth
        self.pending = []  # heredocs waiting for the end of the line: (simple, delimiter, strip_tabs, expands)

    # Scripts
    def run(self, stop_paren):
        s, n = self.s, self.n
        out = []
        cur = Simple()
        expect = None
        at_word_start = True
        in_test = False  # inside [[ ]], where < > && || ( ) are part of the test
        while self.i < n:
            c = s[self.i]
            if in_test and c in "<>&|()":
                op = s[self.i:self.i + 2] if s.startswith(("&&", "||"), self.i) else c
                self.i += len(op)
                tw = Word()
                tw.text = op
                cur.words.append(tw)
                at_word_start = True
                continue
            if c in " \t\r":
                self.i = _WS.match(s, self.i).end()
                at_word_start = True
                continue
            if c == "\\" and s.startswith("\\\n", self.i):
                self.i += 2
                continue
            if c == "\n":
                self.i += 1
                if expect:
                    raise ParseError("a redirect has no target")
                if self.pending:
                    self.read_heredocs()
                cur = self.finish(cur, out, "\n")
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
                self.finish(cur, out, None)
                return out
            if s.startswith("&>", self.i):
                expect = "&>>" if s.startswith("&>>", self.i) else "&>"
                self.i += len(expect)
                continue
            if c in ";&|()":
                if expect:
                    raise ParseError("a redirect has no target")
                op = next(o for o in SEPARATORS if s.startswith(o, self.i))
                self.i += len(op)
                cur = self.finish(cur, out, op)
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
                if w.text == "[[" and all(x.text in TEST_LEAD for x in cur.words):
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
        self.finish(cur, out, None)
        return out

    @staticmethod
    def finish(cur, out, sep):
        if not cur.empty():
            out.append(cur)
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
                self.dollar(w, parts, ansi=True)
                continue
            if c == "`":
                start = self.i
                body, self.i = self.backtick(self.i)
                w.subs.append(parse(body, self.depth + 1))
                parts.append(s[start:self.i])
                w.dynamic = True
                continue
            break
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
            self.i = self.skip_arith(start + 3)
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
            self.i = start + 2
            while True:
                if self.i >= self.n:
                    raise ParseError("a $' is never closed")
                m = _ANSI_PLAIN.match(s, self.i)
                if m:
                    self.i = m.end()
                    continue
                if s[self.i] == "\\":
                    self.i += 2
                    continue
                self.i += 1
                break
            w.quoted = True
            w.dynamic = True  # escapes such as \x2e can spell anything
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

    def skip_arith(self, i):
        """The index after the )) that closes an arithmetic expansion opened before i."""
        s, n = self.s, self.n
        depth = 2
        while i < n:
            m = _ARITH_PLAIN.match(s, i)
            if m:
                i = m.end()
                continue
            depth += 1 if s[i] == "(" else -1
            i += 1
            if depth == 0:
                return i
        raise ParseError("a $(( is never closed")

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
