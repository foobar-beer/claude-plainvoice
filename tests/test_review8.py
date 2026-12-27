"""Cases from the eighth review: rules as written, fences in list items, wrapped reads, draft reads, store shapes."""

import contextlib
import io
import json
import os
import random
import re
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from helpers import HERMETIC_ENV, PV, run_pv, slack

from plainvoice import bound, cli, detect
from plainvoice import check as C
from plainvoice import segment as S
from plainvoice import voice as V
from plainvoice.check import check_text
from plainvoice.voice import FAIL_HINT, Store


def rule(rid, pattern, flags="", severity="block"):
    return {"id": rid, "title": "T", "statement": "Cut it.", "kind": "ban", "severity": severity,
            "scope": "sentence", "origin": "author", "patterns": [{"regex": pattern, "flags": flags, "note": ""}]}


def findings(text, **kw):
    return sorted((f["code"], f["severity"], f.get("rule_id")) for f in check_text(text, **kw).findings)


def blocks(text, **kw):
    doc = S.segment(text, **kw)
    return [(b.kind, " ".join(u.text for u in b.units)) for b in doc.blocks if b.units]


def lexicon_hits(text, **kw):
    r = check_text(text, **kw)
    return sorted((f["code"], " ".join(re.sub(r"\\?\n[ \t>]*", " ", r.doc.source[h.start:h.end]).split()).lower())
                  for f, h in zip(r.findings, r.hits) if f["code"] in ("L-MACHINE", "L-SIGNPOST"))


ONE = "The parser reads every line of the file once and writes the result to the next stage of the build."


class AuthorRulesAsWritten(unittest.TestCase):
    """A voice rule's regex is compiled exactly as the author wrote it: pv rewrites no pattern."""

    def test_a_double_space_rule_does_not_fire_on_single_spaces(self):
        r = [rule("r-double-space", r"\w  \w")]
        self.assertEqual([f for f in findings(ONE + "\n", rules=r) if f[0] == "V-RULE"], [])
        # It still fires on a real double space, on one line, as the author meant.
        self.assertIn(("V-RULE", "block", "r-double-space"),
                      findings("The parser reads  every line once.\n", rules=r))

    def test_a_rule_in_verbose_mode_fires(self):
        r = [rule("r-verbose", r"(?x) very \s+ unique")]
        text = "That result was very unique among the builds we ran over the whole of last week.\n"
        self.assertIn(("V-RULE", "block", "r-verbose"), findings(text, rules=r))
        self.assertNotIn(("V-RULE", "block", "r-verbose"), findings("That result was unique.\n", rules=r))

    def test_a_star_after_a_space_finishes_at_once(self):
        r = [rule("r-order", "in order *to", severity="warn")]
        text = ('We wrote the page in order <a href="https://example.com/docs/page">click</a> the thing and then '
                'we went home for the day.\n') * 40
        t = time.process_time()
        res = check_text(text, rules=r)
        self.assertLess(time.process_time() - t, 2.0)
        self.assertNotIn("U-TIMEOUT", [f["code"] for f in res.findings])
        self.assertIn(("V-RULE", "warn", "r-order"), findings("We did it in order to ship.\n", rules=r))

    def test_a_rule_reads_a_wrapped_line_as_the_source_has_it(self):
        # The author's pattern sees one space where a renderer shows one, so a soft break inside a phrase is
        # no different from the space it stands for.
        r = [rule("r-phrase", r"\bvery unique\b")]
        self.assertIn(("V-RULE", "block", "r-phrase"), findings("That was very\nunique.\n", rules=r))
        self.assertIn(("V-RULE", "block", "r-phrase"), findings("- That was very\n  unique.\n", rules=r))
        self.assertIn(("V-RULE", "block", "r-phrase"), findings("> That was very\n> unique.\n", rules=r,
                                                                quotes_as_prose=True))


class FencesInListItems(unittest.TestCase):
    """A fence opened on a list marker line is a fence inside that item and ends where the item ends."""

    AFTER = "The plan is a game changer for every team that ships on a Friday."

    def test_a_fence_on_a_marker_line_ends_with_its_item(self):
        for opener in ("- ```", "- ~~~", "* ```sh", "1. ```", "3) ~~~", "10. ```", "- [ ] ```", "- [x] ~~~"):
            pad = " " * (opener.index(" ") + 1)
            for close in ("", pad + opener.split()[-1][:3] + "\n"):
                with self.subTest(opener=opener, closed=bool(close)):
                    text = "%s\n%scode inside\n%s\n%s\n" % (opener, pad, close, self.AFTER)
                    got = blocks(text)
                    self.assertEqual(got[-1], ("paragraph", self.AFTER))
                    self.assertIn(("L-MACHINE", "game changer"), lexicon_hits(text))
                    # A task box is the item's text, so a fence after it is no fence (as markdown-it reads it).
                    task = "[" in opener
                    self.assertEqual("code inside" in " ".join(t for _, t in got), task)

    def test_the_line_after_a_fence_in_an_item_is_not_lazy(self):
        # A fence has no lazy lines. An unindented line ends the item and the fence, so the indented fence
        # line after it goes on with that line's paragraph and never opens a fence that hides the rest.
        text = "10. ~~~\nplain words here\n    ~~~\n\n%s\n" % self.AFTER
        got = blocks(text)
        self.assertEqual(got[0], ("paragraph", "plain words here ~~~"))
        self.assertEqual(got[-1], ("paragraph", self.AFTER))

    def test_a_nested_item_fence_ends_with_the_nested_item(self):
        text = "- outer item\n  - ```\n    code inside\n  back in the outer item\n\n%s\n" % self.AFTER
        got = blocks(text)
        self.assertEqual(got[-1], ("paragraph", self.AFTER))
        self.assertIn(("list-item", "back in the outer item"), got)

    def test_an_indented_fence_in_an_item_holds_its_lines(self):
        text = "- item\n\n  ```\n  code inside\n\n  more code\n  ```\n\n%s\n" % self.AFTER
        got = blocks(text)
        self.assertNotIn("code inside", " ".join(t for _, t in got))
        self.assertNotIn("more code", " ".join(t for _, t in got))
        self.assertEqual(got[-1], ("paragraph", self.AFTER))

    def test_a_fence_in_a_quote_ends_with_the_quote(self):
        text = "> ```\n> code inside\n\n%s\n" % self.AFTER
        got = blocks(text)
        self.assertEqual(got[-1], ("paragraph", self.AFTER))
        self.assertNotIn("code inside", " ".join(t for _, t in got))

    def test_a_closed_fence_in_an_item_is_code_and_the_item_goes_on(self):
        text = "- item\n  ```\n  code inside\n  ```\n  more of the item\n"
        got = blocks(text)
        self.assertNotIn("code inside", " ".join(t for _, t in got))
        self.assertIn("more of the item", " ".join(t for _, t in got))


class WrappedLexicon(unittest.TestCase):
    """A lexicon entry is found across a break in every container a writer wraps."""

    PHRASES = [("game changer", "L-MACHINE"), ("a lot to unpack", "L-MACHINE"), ("needless to say", "L-MACHINE"),
               ("a closer look", "L-MACHINE"), ("out of the box", "L-MACHINE")]
    FORMS = {
        "paragraph": ("%s\n", "%s\n%s\n", {}),
        "list item": ("- %s\n", "- %s\n  %s\n", {}),
        "numbered item": ("1. %s\n", "1. %s\n   %s\n", {}),
        "nested item": ("- Parent item.\n  - %s\n", "- Parent item.\n  - %s\n    %s\n", {}),
        "quote as prose": ("> %s\n", "> %s\n> %s\n", {"quotes_as_prose": True}),
        "lazy quote as prose": ("> %s\n", "> %s\n%s\n", {"quotes_as_prose": True}),
        "footnote": ("A claim.[^1]\n\n[^1]: %s\n", "A claim.[^1]\n\n[^1]: %s\n    %s\n", {}),
        "crlf": ("%s\r\n", "%s\r\n%s\r\n", {}),
    }

    def test_every_break_inside_a_phrase(self):
        for phrase, code in self.PHRASES:
            sentence = "The new parser is %s for every team that ships on a Friday." % phrase
            at = sentence.index(phrase)
            for k, ch in enumerate(phrase):
                if ch != " ":
                    continue
                a, b = sentence[:at + k], sentence[at + k + 1:]
                for name, (one, two, kw) in self.FORMS.items():
                    with self.subTest(phrase=phrase, form=name, cut=k):
                        want = lexicon_hits(one % sentence, **kw)
                        self.assertIn(code, [c for c, _ in want])
                        self.assertEqual(lexicon_hits(two % (a, b), **kw), want)

    def test_the_reviewers_list_item(self):
        text = "- The new parser is a game\n  changer for every team that ships a release on a Friday afternoon.\n"
        self.assertIn(("L-MACHINE", "game changer"), lexicon_hits(text))

    def test_the_excerpt_is_the_same_wrapped_or_not(self):
        sentence = ("We rebuilt the scheduler over the winter and the new parser is a game changer for every "
                    "team that ships on a Friday afternoon with the old release scripts.")
        words = sentence.split()
        for width in range(3, len(words) - 1, 3):
            lines = [" ".join(words[i:i + width]) for i in range(0, len(words), width)]
            for name, text, kw in (("list item", "- " + "\n  ".join(lines) + "\n", {}),
                                   ("quote", "> " + "\n> ".join(lines) + "\n", {"quotes_as_prose": True}),
                                   ("footnote", "A claim.[^1]\n\n[^1]: " + "\n    ".join(lines) + "\n", {})):
                one = {"list item": "- %s\n", "quote": "> %s\n", "footnote": "A claim.[^1]\n\n[^1]: %s\n"}[name]
                want = sorted((f["code"], " ".join(f["excerpt"].split()))
                              for f in check_text(one % sentence, **kw).findings)
                got = sorted((f["code"], " ".join(f["excerpt"].replace("\n>", "\n").split()))
                             for f in check_text(text, **kw).findings)
                with self.subTest(form=name, width=width):
                    self.assertEqual(got, want)


class NumberedWraps(unittest.TestCase):
    """A wrapped line that starts with a number and a period opens an item only where a renderer opens one.

    CommonMark 0.31.2 section 5.2: when the first item of a list interrupts
    a paragraph, it must hold text and, when ordered, start at 1. A line
    indented to an item's content is inside that item's paragraph, so there
    '2019.' goes on with it. A line left of the content, or a line after a
    quote without its '>', matches only the document. Appendix A tries a
    new block there before it tries a lazy continuation. The open container
    is not a paragraph, so the marker opens a list. markdown-it-py
    3.0.0 and pandoc 3.1.3 (its CommonMark reader) read each case below
    that way.
    """

    def test_2019_stays_in_the_item(self):
        for text in ("- The release shipped in\n  2019. It was late.\n",
                     "1. The release shipped in\n   2019. It was late.\n",
                     "- Parent.\n  - The release shipped in\n    2019. It was late.\n",
                     "> The release shipped in\n> 2019. It was late.\n",
                     "The release shipped in\n2019. It was late.\n"):
            with self.subTest(text=text):
                self.assertIn("The release shipped in 2019.", [" ".join(u.text.split()) for u in
                                                               S.segment(text).units])

    def test_a_marker_outside_the_paragraph_opens_a_list(self):
        self.assertEqual(blocks("- The release shipped in\n2019. It was late.\n"),
                         [("list-item", "The release shipped in"), ("list-item", "It was late.")])
        self.assertEqual(blocks("> Quoted text here.\n2019. It was late.\n"),
                         [("blockquote", "Quoted text here."), ("list-item", "It was late.")])
        self.assertEqual(blocks("> - a\n> 2019. b\n")[1][0], "blockquote")
        self.assertEqual(len(blocks("> - a\n> 2019. b\n")), 2)

    def test_the_next_item_of_a_list_is_an_item(self):
        self.assertEqual(blocks("1. one\n   wraps\n7. seven\n"), [("list-item", "one wraps"), ("list-item", "seven")])
        self.assertEqual(blocks("1. one\n2) two\n"), [("list-item", "one"), ("list-item", "two")])
        self.assertEqual(blocks("- a\n2. b\n"), [("list-item", "a"), ("list-item", "b")])


class FiveSpaceItems(unittest.TestCase):
    """Five spaces or more after a list marker: the item opens with indented code.

    CommonMark 0.31.2 section 5.2, rule 2. The content then starts one space
    after the marker, so the rest of the line is code and a fence marker on
    it opens no fence. markdown-it-py 3.0.0 and pandoc 3.1.3 read each case
    below as code followed by the paragraph.
    """

    CASES = ("-     ~~~\n  plain words here\n", "-     code words here\n  plain words here\n",
             "1.      ~~~\n   plain words here\n", "- x\n-     ~~~\n  plain words here\n")

    def test_the_code_and_the_paragraph_after_it(self):
        for text in self.CASES:
            with self.subTest(text=text):
                doc = S.segment(text)
                self.assertIn("code", [b.kind for b in doc.blocks])
                self.assertEqual([u.text for u in doc.units if "words" in u.text], ["plain words here"])


class SoChainLimit(unittest.TestCase):
    def test_a_limit_of_zero_needs_a_join(self):
        dials = {"rhythm": {"so_chain": 0}}
        self.assertEqual([f for f in check_text("Plain words here.\n", dials=dials).findings
                          if f["code"] == "R-SOCHAIN"], [])
        self.assertEqual([f["code"] for f in check_text("So we moved the parser.\n", dials=dials).findings
                          if f["code"] == "R-SOCHAIN"], ["R-SOCHAIN"])

class Segmenter(unittest.TestCase):
    def test_a_hard_break_reads_as_a_space(self):
        for text in ("The parser reads every line  \nand writes it out.\n",
                     "The parser reads every line\\\nand writes it out.\n"):
            with self.subTest(text=text):
                self.assertEqual([" ".join(u.text.split()) for u in S.segment(text).units],
                                 ["The parser reads every line and writes it out."])
        self.assertIn(("L-MACHINE", "game changer"), lexicon_hits("It is a game\\\nchanger.\n"))

    def test_a_list_inside_a_quote_is_one_block_per_item(self):
        got = blocks("> - First quoted item here.\n> - Second quoted item here.\n", quotes_as_prose=True)
        self.assertEqual([t for _, t in got], ["First quoted item here.", "Second quoted item here."])
        units = S.segment("> - First quoted item here.\n> - Second quoted item here.\n", quotes_as_prose=True).units
        self.assertNotEqual(units[0].para, units[1].para)

    def test_indented_code_directly_under_a_heading_or_a_rule(self):
        for lead in ("## Heading", "Title\n=====", "---", "***"):
            with self.subTest(lead=lead):
                text = "%s\n    code here() is code\n\nProse after it.\n" % lead
                self.assertNotIn("code here", " ".join(u.text for u in S.segment(text).units))
                self.assertIn("Prose after it.", [u.text for u in S.segment(text).units])
        # Inside a paragraph an indented line is a continuation, not code.
        self.assertIn("code here", " ".join(u.text for u in S.segment("Words\n    code here\n").units))

    def test_an_escaped_backtick_opens_no_code_span(self):
        self.assertIn("ticks", S.segment("Use \\`ticks\\` around code.\n").masked)
        # Two backslashes are one escaped backslash, so the backtick after them opens a code span.
        self.assertNotIn("ticks", S.segment("Use \\\\`ticks` around code.\n").masked)
        self.assertNotIn("ticks", S.segment("Use `ticks` around code.\n").masked)

    def test_unpack_is_figurative_only(self):
        self.assertEqual(lexicon_hits("Download the archive and unpack it into /opt before you run it.\n"), [])
        self.assertEqual(lexicon_hits("We unpacked our bags at the hotel.\n"), [])
        self.assertIn(("L-MACHINE", "unpack the implications"),
                      lexicon_hits("Here we unpack the implications of the change.\n"))
        self.assertIn(("L-MACHINE", "a lot to unpack"), lexicon_hits("There is a lot to unpack here.\n"))

    def test_crlf_never_reaches_the_reading(self):
        doc = S.segment("One line here.\r\nTwo lines here.\r\n")
        self.assertNotIn("\r", doc.source)
        self.assertEqual([u.text for u in doc.units], ["One line here.", "Two lines here."])

    def test_a_footnote_goes_on_after_a_blank_line_indented_four(self):
        text = "A claim.[^1]\n\n[^1]: The note starts here.\n\n    The note goes on here.\n\nProse after it.\n"
        got = blocks(text)
        self.assertIn("The note goes on here.", " ".join(t for _, t in got))
        self.assertNotIn("code", [k for k, _ in got])

    def test_a_quote_read_as_prose_is_in_the_flow(self):
        doc = S.segment("Para one here.\n\n> Quoted one. Quoted two.\n", quotes_as_prose=True)
        self.assertEqual([(u.text, broken) for u, broken in doc.flow()],
                         [("Para one here.", True), ("Quoted one.", False), ("Quoted two.", False)])
        doc = S.segment("Para one here.\n\n> Quoted one. Quoted two.\n")
        self.assertEqual([u.text for u, _ in doc.flow()], ["Para one here."])


class DraftReads(unittest.TestCase):
    """pv reads a draft once, inside the time bound, never again after a stop."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.env = {"PLAINVOICE_HOME": str(self.dir / "voice")}
        run_pv("voice", "init", "--name", "Synthetic", "--summary", "Plain.", env=self.env)
        run_pv("dials", "set", "limits.check_seconds", "2", env=self.env)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_named_pipe_with_no_writer_is_exit_2_in_time(self):
        fifo = self.dir / "pipe.md"
        os.mkfifo(fifo)
        for mode in ("", "subprocess", "subprocess,thread-timer,no-pdeathsig"):
            for args in (("check", fifo), ("check", fifo, "--json"), ("segment", fifo), ("metrics", fifo)):
                with self.subTest(mode=mode, command=args[0], json="--json" in args):
                    room = slack()
                    started = time.monotonic()
                    r = run_pv(*args, env=dict(self.env, PV_WORKER=mode))
                    # The message names the limit that stopped the read. The clock only has to tell that limit
                    # from the next one (limits.command_seconds, 60) or a read that never ends.
                    self.assertLess(time.monotonic() - started, 2 + 2 * bound.GRACE + 4 * room)
                    self.assertEqual(r.returncode, 2, r.stderr)
                    self.assertEqual(r.stderr, "pv: could not read %s in 2 seconds (limits.check_seconds)\n" % fifo)
                    self.assertEqual(r.stdout, "")

    def test_an_endless_device_is_refused(self):
        r = run_pv("check", "/dev/zero", env=self.env)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stderr, "pv: /dev/zero holds more than %d bytes; pv reads a draft of at most that\n"
                         % C.MAX_DRAFT_BYTES)

    def test_a_stopped_check_does_not_read_the_draft_again(self):
        args = SimpleNamespace(draft=str(self.dir / "d.md"), json=False)
        out = io.StringIO()
        with mock.patch.object(C, "read_draft", side_effect=AssertionError("read again")), \
                contextlib.redirect_stdout(out):
            cli._stopped_check(args, "U-TIMEOUT", "pv could not read this draft in 2 seconds; the last unit it "
                               "started was at line 1", args.draft, 1, draft=("Plain words.\n", "0" * 64))
        self.assertIn("U-TIMEOUT block", out.getvalue())
        # The watching process reads only a regular file again, only when it is unchanged.
        fifo = self.dir / "p.md"
        os.mkfifo(fifo)
        with mock.patch.object(C, "read_draft", side_effect=AssertionError("read a pipe")):
            self.assertIsNone(cli._reread(str(fifo), "0" * 64))
        f = self.dir / "d.md"
        f.write_text("Plain words.\n", encoding="utf-8")
        sha = C.read_draft(f)[1]
        self.assertEqual(cli._reread(str(f), sha), ("Plain words.\n", sha))
        self.assertIsNone(cli._reread(str(f), "0" * 64))

    def test_out_of_memory_is_one_line(self):
        draft = self.dir / "d.md"
        draft.write_text("Plain words open the draft.\n\nSecond line here.\n", encoding="utf-8")
        args = cli.build_parser().parse_args(["check", str(draft), "--no-voice"])

        def oom(*a, **kw):
            e = MemoryError()
            e.pv_label, e.pv_line = str(draft), 3
            raise e
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(C, "check_with_voice", oom), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = cli.dispatch(args)
        self.assertEqual(code, 1)
        self.assertEqual(err.getvalue(), "pv: pv's reader ran out of memory while reading %s at line 3\n" % draft)
        self.assertIn("L3 U-ERROR block", out.getvalue())


class FloodStop(unittest.TestCase):
    """Once the cap is reached the read stops at the next hit: that detector is closed and no later one runs."""

    def test_the_stop(self):
        closed, later = [], []

        def many(ctx):
            try:
                for k in range(100):
                    yield detect.Hit("R-A", "warn", 2 * k, 2 * k + 1, "m", "f")
            finally:
                closed.append(True)

        def after(ctx):
            later.append(True)
            yield detect.Hit("R-B", "warn", 0, 1, "m", "f")
        ctx = detect.Ctx(S.segment("x " * 200), C.default_dials())
        with mock.patch.object(detect, "FUNCS", [(("R-A",), many), (("R-B",), after)]):
            flood = detect.run_detectors(ctx, limit=5)
        self.assertEqual((flood.dropped, flood.first_dropped), (1, 10))
        self.assertEqual(len(flood.hits), 5)
        self.assertEqual(closed, [True])
        self.assertEqual(later, [])
        with mock.patch.object(detect, "FUNCS", [(("R-A",), many), (("R-B",), after)]):
            flood = detect.run_detectors(ctx, limit=500)
        self.assertEqual((flood.dropped, flood.first_dropped), (0, None))
        self.assertEqual(later, [True])
        # The detector is closed when the read stops, before its hits go on to the caller.
        closed.clear()
        seen = []
        with mock.patch.object(detect, "FUNCS", [(("R-A",), many), (("R-B",), after)]):
            detect.run_detectors(ctx, limit=5, on_group=lambda g: seen.append((len(g), list(closed))))
        self.assertEqual(seen, [(5, [True])])


class WindowedScan(unittest.TestCase):
    """A windowed scan finds exactly the matches of one scan over the whole text, lookarounds included."""

    PATTERNS = (r"\bdelve\b(?= into the (?:rich )?tapestry of\b)", r"(?<!not )\bseamless(?:ly)?\b(?![-\w])",
                r"\bdelve\b(?!.{0,30}\btapestry\b)", r"\btapestry\b$", r"(?<=\. )delve\b", r"\bdelve(?:s|d)?\b")
    WORDS = ("delve", "delves", "into", "the", "rich", "tapestry", "of", "seamless", "seamlessly", "not", ".", "-",
             "x" * 40, "\n", "Delve", "TAPESTRY")

    def test_each_pattern_against_one_whole_scan(self):
        rnd = random.Random(12)
        checked = 0
        for pattern in self.PATTERNS:
            rx = re.compile(pattern, re.I | re.M)
            lits = detect.required_any(rx.pattern, rx.flags)
            window = detect.literal_window(rx.pattern, rx.flags)
            self.assertTrue(lits and window, pattern)
            for _ in range(400):
                text = " ".join(rnd.choice(self.WORDS) for _ in range(rnd.randint(1, 60)))
                for lower in (text.lower(), None):
                    want = [m.span() for m in rx.finditer(text)]
                    self.assertEqual([m.span() for m in detect.windowed_finditer(rx, text, lits, window, lower)], want,
                                     (pattern, text))
                    checked += bool(want)
        self.assertGreater(checked, 500)

    def test_a_lookahead_reads_past_the_window(self):
        rx = re.compile(self.PATTERNS[0], re.I)
        text = "We delve into the rich tapestry of it."
        window = detect.literal_window(rx.pattern, rx.flags)
        self.assertGreater(window[1], len(" into the rich tapestry of"))
        self.assertEqual([m.group(0) for m in detect.windowed_finditer(rx, text, ("delve",), window, text.lower())],
                         ["delve"])


class Worker(unittest.TestCase):
    def test_the_deadline_is_kept_across_the_start(self):
        now = time.monotonic()
        self.assertEqual(bound._deadline({"sent": now - 1, "deadline": now + 5, "seconds": 60}), now + 5)
        # A clock that does not match (sent in the future or long ago) counts from now.
        got = bound._deadline({"sent": now + 1000, "deadline": now + 1005, "seconds": 60, "spent": 10})
        self.assertAlmostEqual(got, time.monotonic() + 50, delta=1)

    def test_a_write_to_a_gone_parent_ends_the_worker(self):
        code = ("import os, sys; sys.path.insert(0, %r); from plainvoice import bound; r, w = os.pipe(); "
                "os.close(r); bound._emitter(w)({'t': 'x'}); sys.exit(0)" % str(Path(bound.__file__).parents[1]))
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, bound.EXIT_ORPHAN, r.stderr)


class Marks(unittest.TestCase):
    """A corpus file's mark and failures plus what each command says about a file left out."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        os.environ["PLAINVOICE_CACHE"] = str(self.dir / "cache")
        self.addCleanup(os.environ.__setitem__, "PLAINVOICE_CACHE", HERMETIC_ENV["PLAINVOICE_CACHE"])
        V._HABIT_CACHE.clear()
        self.addCleanup(V._HABIT_CACHE.clear)
        self.store = Store(self.dir / "voice")
        self.store.init("Synthetic", summary="Plain.")
        for name, text in (("good.md", "I fixed the gate on Sunday.\n"), ("stuck.md", "Third line of mine.\n")):
            (self.dir / name).write_text(text, encoding="utf-8")
            self.store.corpus_add(self.dir / name, "own-hand", "general")

    def tearDown(self):
        self.tmp.cleanup()

    def mark(self, at):
        base = self.store._habit_base()
        text = (self.store.corpus_dir / "stuck.md").read_text(encoding="utf-8")
        path = self.store._habit_dir() / (self.store._habit_key(base, text) + V._MARK)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"label": "corpus file stuck.md", "seconds": 2, "at": at}), encoding="utf-8")
        return path

    def test_a_mark_holds_for_a_day_and_never_from_the_future(self):
        now = time.time()
        for at, held in ((now - 60, True), (now - 2 * 86400, False), (now + 86400, False), (now + 60, False),
                         (True, False), ("x", False)):
            with self.subTest(at=at):
                V._HABIT_CACHE.clear()
                p = self.mark(at)
                self.assertEqual(bool(bound.read_mark(p)), held)
                notes = self.store.habit_notes()
                self.assertEqual([n.startswith("corpus file stuck.md could not be read in 2 seconds and is left "
                                               "out of the habits; that read could not be stopped") for n in notes],
                                 [True] if held else [])
                p.unlink()

    def test_a_cached_part_that_left_the_file_out_is_read_again(self):
        self.store.habit_parts()
        base = self.store._habit_base()
        text = (self.store.corpus_dir / "stuck.md").read_text(encoding="utf-8")
        cached = self.store._habit_dir() / (self.store._habit_key(base, text) + ".json")
        cached.write_text(json.dumps(V._left_out("an old note")), encoding="utf-8")
        V._HABIT_CACHE.clear()
        self.assertEqual(self.store.habit_notes(), [])
        self.assertEqual(self.store.habit_profile()["files"], 2)

    def test_a_good_read_clears_the_failures(self):
        real = Store._profile_file

        def broken(text, *a):
            if "Third" in text:
                raise KeyError("boom")
            return real(text, *a)
        for _ in range(2):
            V._HABIT_CACHE.clear()
            with mock.patch.object(Store, "_profile_file", staticmethod(broken)):
                self.store.habit_parts()
        V._HABIT_CACHE.clear()
        self.store.habit_parts()  # a good read
        self.store.dial_set("rhythm.short_words", 7)  # a new cache key, the same text
        V._HABIT_CACHE.clear()
        with mock.patch.object(Store, "_profile_file", staticmethod(broken)):
            notes = self.store.habit_notes()
        self.assertEqual(notes, ["corpus file stuck.md could not be read (KeyError: 'boom') and is left out of the "
                                 "habits"])
        # Three in a row without a good read between them get the hint.
        for _ in range(2):
            V._HABIT_CACHE.clear()
            with mock.patch.object(Store, "_profile_file", staticmethod(broken)):
                notes = self.store.habit_notes()
        self.assertTrue(notes[0].endswith("it failed 3 times in a row: " + FAIL_HINT), notes)

    def test_a_count_that_could_not_be_stopped_is_skipped(self):
        text = (self.store.corpus_dir / "stuck.md").read_text(encoding="utf-8")
        mark = self.store.count_mark(text)
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.write_text(json.dumps({"label": "corpus file stuck.md", "seconds": 2, "at": time.time()}))
        counts, left = cli.corpus_words(self.store)
        self.assertIsNone(counts["stuck.md"])
        self.assertEqual(counts["good.md"], 6)
        self.assertTrue(left["stuck.md"].startswith("corpus file stuck.md was not counted: counting it could not "
                                                    "be stopped in 2 seconds"), left)

    def test_validate_show_and_metrics_say_what_is_left_out(self):
        self.mark(time.time())
        env = {"PLAINVOICE_HOME": str(self.store.path), "PLAINVOICE_CACHE": str(self.dir / "cache")}
        r = run_pv("voice", "validate", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("warning: corpus file stuck.md could not be read in 2 seconds and is left out", r.stdout)
        self.assertIn("valid (0 errors, 1 warnings)", r.stdout)
        r = run_pv("voice", "metrics", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("corpus 2 files, sha ", r.stdout)
        self.assertIn("; the metrics count every file\nthe habits leave out stuck.md (pv voice show says why)\n",
                      r.stdout)
        js = json.loads(run_pv("voice", "metrics", "--json", env=env).stdout)
        self.assertEqual(js["habits_left_out"], ["stuck.md"])
        r = run_pv("voice", "show", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("left out: corpus file stuck.md could not be read", r.stdout)
        self.assertIn("metrics: current, from 2 files, the files left out of the habits too\n", r.stdout)


class StoreShapes(unittest.TestCase):
    """A store file of the wrong shape is one line naming the file and the field, exit 2, never a traceback."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.env = {"PLAINVOICE_HOME": str(self.dir / "voice")}
        run_pv("voice", "init", "--name", "Synthetic", "--summary", "Plain.", env=self.env)
        self.draft = self.dir / "d.md"
        self.draft.write_text("Plain words here.\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def run_all(self, file, content, want):
        path = self.dir / "voice" / file
        before = path.read_bytes()
        try:
            self._run_all(path, file, content, want)
        finally:
            path.write_bytes(before)

    def _run_all(self, path, file, content, want):
        path.write_text(content, encoding="utf-8")
        failed = 0
        for args in (("voice", "show"), ("dials", "show"), ("rule", "list"), ("corpus", "list"), ("eval",),
                     ("teach", "add", "--text", "A line."), ("metrics", self.draft, "--against-voice"),
                     ("check", self.draft)):
            with self.subTest(file=file, content=content, command=args[:2]):
                r = run_pv(*args, env=self.env)
                self.assertNotIn("Traceback", r.stderr)
                self.assertNotIn("internal error", r.stderr)
                # A command that never reads the file is not stopped by it. pv check names the voice as invalid.
                if r.returncode and args[0] != "check":
                    failed += 1
                    self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                    self.assertEqual(r.stderr, "pv: %s; fix it or run pv voice validate\n" % want)
                elif r.returncode:
                    self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                    self.assertEqual(len(r.stderr.splitlines()), 1, r.stderr)
        self.assertGreater(failed, 0)
        r = run_pv("voice", "validate", env=self.env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("error: ", r.stdout)
        self.assertEqual(run_pv("voice", "path", env=self.env).returncode, 0)

    def test_dials(self):
        self.run_all("dials.json", '{"schema": "plainvoice.dials.v1", "limits": null}',
                     "dials.json limits must be an object, not null")
        self.run_all("dials.json", '[]', "dials.json must be an object, not a list")
        self.run_all("dials.json", '{"schema": "plainvoice.dials.v1", "rhythm": {"short_words": "8"}}',
                     "dials.json rhythm.short_words must be a number, not a string")
        self.run_all("dials.json", '{"schema": "plainvoice.dials.v1", "floor": {"banned_phrases": [1]}}',
                     "dials.json floor.banned_phrases must be a list of strings, not a list")

    def test_index_rules_and_items(self):
        self.run_all("corpus/index.json", '[1, null, {"file": 5}, {"file": "x.md"}]',
                     "corpus/index.json entry 1 must be an object, not a number")
        self.run_all("corpus/index.json", '[{"file": "../../etc/passwd"}]',
                     "corpus/index.json entry 1 file must be a plain file name inside corpus/")
        self.run_all("rules.json", '[1, null, "x", []]', "rules.json entry 1 must be an object, not a number")
        self.run_all("voice.json", '{"schema": "plainvoice.voice.v1", "name": 5, "registers": []}',
                     "voice.json name must be a string, not a number")
        self.run_all("pairs.jsonl", '{"id": 5, "machine": [], "own": null}\n', "pairs.jsonl line 1 id must be a "
                     "string, not a number")

    def test_a_dial_set_to_null_can_be_set_again(self):
        (self.dir / "voice" / "dials.json").write_text('{"schema": "plainvoice.dials.v1", "limits": null}')
        r = run_pv("dials", "set", "limits.check_seconds", "5", env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads((self.dir / "voice" / "dials.json").read_text())["limits"], {"check_seconds": 5})

    def test_a_pattern_that_cannot_compile_is_refused(self):
        r = run_pv("rule", "add", "--id", "r-c", "--title", "t", "--statement", "s", "--kind", "ban", "--severity",
                   "warn", "--scope", "sentence", "--pattern", "x{99999999999}", env=self.env)
        self.assertEqual(r.returncode, 2)
        self.assertIn("does not compile: the repetition number is too large", r.stderr)
        self.assertNotIn("internal error", r.stderr)


if __name__ == "__main__":
    unittest.main()
