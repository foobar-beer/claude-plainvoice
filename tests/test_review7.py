"""Cases from the seventh review: line wrapping, the segmenter's markup edges and the command's exits."""

import json
import os
import re
import resource
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from helpers import FIXTURES, HERMETIC_ENV, PV, ROOT, run_pv, slack

from plainvoice import bound
from plainvoice import evalx
from plainvoice import segment as S
from plainvoice.check import check_text
from plainvoice.voice import PvError


def units(text, **kw):
    return [(u.kind, " ".join(u.text.split())) for u in S.segment(text, **kw).units]


def flat(text):
    return " ".join(S.segment(text).masked.split())


# ---------------------------------------------------------------------------------------------- wrapping

def _paragraphs(name):
    """(kind, paragraph) for each paragraph of a fixture; a '## honest' or '## machine' line names the kind."""
    kind, out = "honest", []
    for block in (FIXTURES / name).read_text(encoding="utf-8").split("\n\n"):
        block = block.strip()
        if block.startswith("## "):
            kind = block[3:].strip()
        elif block and not block.startswith("#"):
            out.append((kind, block))
    return out


PARAGRAPHS = _paragraphs("wrapped_honest.txt") + _paragraphs("wrap_property.txt")
WIDTHS = [12 + 5 * k for k in range(20)]
# A wrapped line may start with something CommonMark reads as a new block (a list marker, a heading, a fence).
# The unwrapped text never does, so such a wrap is a different document. The paragraphs are written so none
# of their wraps does. The test counts it if one ever does.
INTERRUPTS = re.compile(r"^(?:[-*+](?:[ \t]|$)|1[.)](?:[ \t]|$)|#{1,6}(?:[ \t]|$)|>|```|~~~|(?:=+|-+)[ \t]*$|"
                        r"(?:[-*_][ \t]*){3,}$)")


def _norm(excerpt):
    return " ".join(re.sub(r"\n>[ \t]?", "\n", excerpt).split())


def _reading(text, **kw):
    r = check_text(text, **kw)
    return ([(u.kind, u.text) for u in r.doc.units],
            sorted((f["code"], f["severity"], _norm(f["excerpt"]), _norm(r.doc.source[h.start:h.end]))
                   for f, h in zip(r.findings, r.hits)), r)


def _wrap(p, w, first="", rest=""):
    return textwrap.wrap(p, w, initial_indent=first, subsequent_indent=rest, break_long_words=False,
                         break_on_hyphens=False)


def _variants(p, w):
    """(name, unwrapped, wrapped, check_text options) for one paragraph at one width."""
    lines = _wrap(p, w)
    yield "paragraph", p, "\n".join(lines), {}
    yield "crlf", p, "\r\n".join(lines) + "\r\n", {}
    yield "list item", "- " + p, "\n".join(_wrap(p, w, "- ", "  ")), {}
    quote = "\n".join(_wrap(p, w, "> ", "> "))
    yield "quote", "> " + p, quote, {}
    yield "quote read as prose", "> " + p, quote, {"quotes_as_prose": True}
    yield "numbered item", "1. " + p, "\n".join(_wrap(p, w, "1. ", "   ")), {}
    yield "nested item", "- Parent item.\n  - " + p, "- Parent item.\n" + "\n".join(_wrap(p, w, "  - ", "    ")), {}
    note = "A claim.[^1]\n\n"
    yield "footnote", note + "[^1]: " + p, note + "\n".join(_wrap(p, w, "[^1]: ", "    ")), {}


class WrapProperty(unittest.TestCase):
    """Inside a paragraph a single line break is whitespace, so wrapping changes nothing pv reads.

    Each of the 100 paragraphs (60 honest, 40 written to sound like a
    machine) is wrapped at 20 widths in eight forms. The units and the
    findings (code, severity, excerpt and matched text, each with its
    whitespace and quote markers collapsed) must be those of the unwrapped
    text. The one stated exception is a block that
    sentence_per_line accepts, which is counted and checked to differ only
    by splitting at its line ends.
    """

    def test_the_paragraphs(self):
        kinds = [k for k, _ in PARAGRAPHS]
        self.assertEqual((len(PARAGRAPHS), kinds.count("honest"), kinds.count("machine")), (100, 60, 40))
        flagged = sum(bool(_reading(p)[1]) for k, p in PARAGRAPHS if k == "machine")
        self.assertGreaterEqual(flagged, 36, "the machine paragraphs must give the property findings to compare")

    def test_wrapping_changes_nothing(self):
        stats, diffs, seen = {}, [], {}
        for i, (_, p) in enumerate(PARAGRAPHS):
            for w in WIDTHS:
                for name, unwrapped, wrapped, kw in _variants(p, w):
                    st = stats.setdefault(name, {"cases": 0, "differ": 0, "sentence per line": 0, "interrupts": 0})
                    st["cases"] += 1
                    body = [re.sub(r"^(?:[ \t]*(?:- |1\. |\[\^1\]: |> ))?[ \t]*", "", line)
                            for line in wrapped.replace("\r", "").split("\n")]
                    if any(INTERRUPTS.match(line) for line in body[1:] if line not in ("Parent item.", "A claim.[^1]")):
                        st["interrupts"] += 1
                        continue
                    key = (unwrapped, tuple(sorted(kw.items())))
                    if key not in seen:
                        seen[key] = _reading(unwrapped, **kw)[:2]
                    want = seen[key]
                    got = _reading(wrapped, **kw)
                    spl = any(b.lines and S.sentence_per_line(got[2].doc.masked, b.lines) for b in got[2].doc.blocks)
                    if spl:
                        st["sentence per line"] += 1
                        joined = " ".join(t for _, t in got[0])
                        self.assertEqual(" ".join(joined.split()), " ".join(" ".join(t for _, t in want[0]).split()))
                        continue
                    if got[:2] != want:
                        st["differ"] += 1
                        diffs.append((name, i, w, [u for u in got[0] if u not in want[0]][:2],
                                      [f for f in want[1] if f not in got[1]][:2], [f for f in got[1] if f not in want[1]][:2]))
        print("\nwrap property: %s" % json.dumps(stats), file=sys.stderr)
        self.assertEqual(sum(s["cases"] for s in stats.values()), 100 * 20 * 8)
        self.assertEqual(sum(s["interrupts"] for s in stats.values()), 0)
        self.assertEqual(diffs, [])


class Wrapped(unittest.TestCase):
    """The reviewer's wrapping cases."""

    VOCAB = "we ship small changes often and the tests run fast so nobody waits long for the build".split()

    def test_a_period_then_lowercase_ends_a_sentence_wrapped_or_not(self):
        text = "i fixed it on monday. then the build broke. nobody knows why yet."
        want = [("sentence", "i fixed it on monday."), ("sentence", "then the build broke."),
                ("sentence", "nobody knows why yet.")]
        for w in (10, 18, 25, 40, 200):
            with self.subTest(width=w):
                self.assertEqual(units(textwrap.fill(text, w)), want)

    def test_a_wrapped_lowercase_essay_is_one_unit_per_sentence(self):
        import random
        r = random.Random(5)
        sentences = [" ".join(r.choice(self.VOCAB) for _ in range(r.randint(5, 12))) + "." for _ in range(2000)]
        for w in (40, 70, 100):
            with self.subTest(width=w):
                res = check_text(textwrap.fill(" ".join(sentences), w))
                self.assertEqual(len(res.doc.units), 2000)
                self.assertFalse([f for f in res.findings if f["code"] == "U-TOOLONG"])

    def test_sentence_per_line_splits_at_every_line_end(self):
        import random
        r = random.Random(5)
        lines = [" ".join(r.choice(self.VOCAB) for _ in range(r.randint(4, 14))) + "." for _ in range(1880)]
        doc = S.segment("\n".join(lines) + "\n")
        self.assertEqual(len(doc.units), 1880)

    def test_a_run_with_no_punctuation_is_one_unit(self):
        text = "\n".join(" ".join(self.VOCAB[:10]) for _ in range(2000)) + "\n"
        res = check_text(text)
        self.assertEqual(len(res.doc.units), 1)
        self.assertTrue([f for f in res.findings if f["code"] == "U-TOOLONG"])

    def test_abbreviations_at_a_line_end_do_not_split(self):
        cases = [
            "we bought paper, pens, tape, glue, rulers, etc.\nand then we went home, etc.\nin the end nobody "
            "complained, etc.\nwhich was nice.",
            "We bought paper, pens and e.g.\nstaples for the office and some etc.\nmore of the usual things.",
            "We went to see Dr.\nSmith on St.\nMark's Street with Mr.\nJones.",
        ]
        for text in cases:
            with self.subTest(text=text[:30]):
                self.assertEqual(len(units(text)), 1)
                self.assertEqual(units(text), units(" ".join(text.split("\n"))))
        text = ("we met Dr. Smith at 5 p.m. on St. Mark's Street with Mr. Jones and Mrs. Lee, i.e. the whole team, "
                "e.g. the interns, etc.")
        for w in range(14, 40, 2):
            with self.subTest(width=w):
                self.assertEqual(units(textwrap.fill(text, w, break_long_words=False)), units(text))

    def test_the_sentence_per_line_test(self):
        yes = ["we shipped it.\nthen the tests failed.\nso we fixed them.",
               "did we ship it?\nyes we did!\nthen the tests failed.",
               "One line “quoted.”\nTwo lines (closed.)\nthree."]
        no = ["we shipped it.\nthen the tests failed.",  # two lines are too few to tell
              "we shipped it.\nthen the tests\nfailed.",  # a line without an end
              "we met Dr.\nsmith and Mr.\njones there.",  # an abbreviation is not an end
              "we left at 5 p.m.\nand got home at 6 p.m.\nin the rain.",
              "J. R.\nR. Tolkien wrote\nthis."]
        for text in yes + no:
            with self.subTest(text=text):
                doc = S.segment(text)
                block = doc.blocks[0]
                self.assertEqual(S.sentence_per_line(doc.masked, block.lines), text in yes)

    def test_a_numbered_line_inside_a_paragraph_continues_it(self):
        # CommonMark lets only a list that starts at 1 interrupt a paragraph. An empty item cannot.
        text = "We fixed the gate on\n4. June and it held."
        self.assertEqual([b.kind for b in S.segment(text).blocks], ["paragraph"])
        self.assertEqual(units(text), units(text.replace("\n", " ")))
        for text, kinds in (("Text here\n*\nmore text", ["paragraph"]), ("Text here\n2. two\n", ["paragraph"]),
                            ("Text here\n1. one\n", ["paragraph", "list-item"]),
                            ("Text here\n* item\n", ["paragraph", "list-item"]),
                            ("Text here\n-\nmore text", ["heading", "paragraph"])):  # a setext underline
            with self.subTest(text=text):
                self.assertEqual([b.kind for b in S.segment(text).blocks], kinds)

    def test_crlf_reads_as_lf(self):
        text = "The parser reads every line.\nIt writes them out.\n\nThen it stops."
        self.assertEqual(units(text.replace("\n", "\r\n")), units(text))
        self.assertEqual(check_text(text.replace("\n", "\r\n")).counts(), check_text(text).counts())


# ---------------------------------------------------------------------------------------------- segmenter

class Segmenter(unittest.TestCase):
    """The markup edges of the seventh review, (a) to (f)."""

    def test_a_blanked_comment_does_not_make_a_line_code(self):
        for text in ("<!-- note -->The parser reads every line.\n",
                     "<!-- a long note here -->    The parser reads every line.\n",
                     "Before it.\n<!-- note -->     after the note the line goes on.\n"):
            with self.subTest(text=text):
                doc = S.segment(text)
                self.assertNotIn("code", [b.kind for b in doc.blocks])
                self.assertTrue(all(u.kind == "sentence" for u in doc.units))
        self.assertEqual(flat("Before it.\n<!--\nhidden words\n-->\nAfter it.\n"), "Before it. After it.")

    def test_a_link_definition_is_strict_and_its_title_is_text(self):
        self.assertEqual(units("[Note]: this line is prose, not a definition.\n"),
                         [("sentence", "[Note]: this line is prose, not a definition.")])
        self.assertEqual([u.kind for u in S.segment("[a]: https://x.org and then a sentence.\n").units], ["sentence"])
        for title in ('"The Title Here"', "'The Title Here'", "(The Title Here)"):
            with self.subTest(title=title):
                self.assertEqual(units("[a]: https://x.org " + title + "\n"), [("caption", "The Title Here")])
        self.assertEqual(units("[a]: <https://x.org>\n"), [])
        # A definition cannot interrupt a paragraph, so this line belongs to the paragraph.
        self.assertEqual([b.kind for b in S.segment("A paragraph line.\n[a]: https://x.org\n").blocks], ["paragraph"])

    def test_code_spans_and_escapes_are_masked_before_comments(self):
        self.assertEqual(units("Type `<!--` to open a comment, then write.\n\nNext paragraph -->.\n"),
                         [("sentence", "Type `<!--` to open a comment, then write."), ("sentence", "Next paragraph -->.")])
        self.assertEqual(len(units("Write \\<!-- here and keep going.\n\nMore text -->.\n")), 2)
        # An unclosed comment hides nothing.
        self.assertEqual(units("Open <!-- and never close it.\n\nThe next paragraph stays.\n"),
                         [("sentence", "Open <!-- and never close it."), ("sentence", "The next paragraph stays.")])

    def test_a_fence_indented_four_spaces_is_code(self):
        doc = S.segment("Para one.\n\n    ```\n    code here\n    ```\n\nPara two.\n")
        self.assertEqual([b.kind for b in doc.blocks], ["paragraph", "code", "paragraph"])
        self.assertEqual(units("Para one.\n\n    ```\n    code here\n    ```\n\nPara two.\n"),
                         [("sentence", "Para one."), ("sentence", "Para two.")])
        # Three spaces is still a fence. Inside a list item the indent counts from the item's content.
        self.assertEqual([b.kind for b in S.segment("   ```\n   not prose here.\n   ```\n").blocks], ["code"])
        doc = S.segment("- item\n\n  ```\n  x = 1\n  ```\n\n- next item\n")
        self.assertEqual([u.text for u in doc.units], ["item", "next item"])
        self.assertEqual([b.kind for b in S.segment("- item\n\n      ```\n      x = 1\n      ```\n").blocks],
                         ["list-item", "code"])

    def test_titles_and_visible_attributes_are_text(self):
        doc = S.segment('![alt words](x.png "Image title words")\n')
        self.assertEqual([(u.kind, u.text) for u in doc.units], [("caption", "alt words"), ("caption", "Image title words")])
        self.assertEqual(flat('See [docs](https://x.org "Link title words") now.\n'), 'See docs "Link title words" now.')
        self.assertEqual(units('<input placeholder="Type your name" value="Bob">\n'),
                         [("caption", "Type your name"), ("caption", "Bob")])
        self.assertEqual(flat('Click <abbr title="Hyper Text">HTML</abbr> now.\n'), 'Click "Hyper Text" HTML now.')
        self.assertEqual(units('<script title="x">var a;</script>\n'), [])
        self.assertEqual(units('<img src="a.png" alt="A gate in the rain">\n'), [("caption", "A gate in the rain")])

    def test_a_footnote_continuation_indented_four_spaces_is_prose(self):
        doc = S.segment("Text[^1].\n\n[^1]: The note starts.\n    It continues here.\n")
        self.assertNotIn("code", [b.kind for b in doc.blocks])
        self.assertEqual([u.text for u in doc.units], ["Text[^1].", "The note starts.", "It continues here."])
        # Past the footnote, four spaces after a blank line is code again.
        doc = S.segment("Para.\n\n    x = 1\n")
        self.assertEqual([b.kind for b in doc.blocks], ["paragraph", "code"])

    def test_a_token_longer_than_max_token_is_code_to_the_prose_detectors(self):
        # Pinned here because nothing else fails when the mask is removed (the round 8 mutation check).
        blob = "Zq" * 100 + "Z"  # 201 characters, one more than the 200 a token may have
        doc = S.segment("The hash (" + blob + "), then more.")
        self.assertIn("(" + S.CODE_CH * len(blob) + "), then more.", doc.masked)
        self.assertEqual(doc.floor.count(S.CODE_CH), 0)
        self.assertNotIn(S.CODE_CH, S.segment("The hash (" + blob[:-1] + "), then more.").masked)
        stuck = "it-is-not-just-a-tool-it-is-a-journey-" * 8
        codes = lambda t: sorted(f["code"] for f in check_text("We pasted " + t + " here.").findings)
        self.assertEqual(codes(stuck), codes("x" * len(stuck)))

    def test_quotes_as_prose(self):
        text = "Mine.\n\n> A quoted line\n> that wraps.\n\nMine again.\n\n> Another quote.\n"
        self.assertEqual([u.kind for u in S.segment(text).units], ["sentence", "blockquote", "sentence", "blockquote"])
        doc = S.segment(text, quotes_as_prose=True)
        self.assertEqual([u.kind for u in doc.units], ["sentence", "sentence", "sentence", "sentence"])
        self.assertEqual([b.kind for b in doc.blocks if b.as_prose], ["blockquote", "blockquote"])
        doc = S.segment(text, quotes_as_prose=[(3, 3)])
        self.assertEqual([u.kind for u in doc.units], ["sentence", "sentence", "sentence", "blockquote"])
        doc = S.segment(text, quotes_as_prose=[(7, 9)])
        self.assertEqual([u.kind for u in doc.units], ["sentence", "blockquote", "sentence", "sentence"])
        machine = "> It is not just a tool, it is a journey. Let us delve into the rich tapestry of it.\n"
        self.assertFalse(check_text(machine).findings)
        self.assertTrue(check_text(machine, quotes_as_prose=True).findings)


# ---------------------------------------------------------------------------------------------- the command

PLANT = '''
import os, sys
if os.environ.get("PV7_SLOW_START") and "plainvoice._worker" in " ".join(getattr(sys, "orig_argv", sys.argv)):
    import time
    time.sleep(float(os.environ["PV7_SLOW_START"]))  # a fresh interpreter that starts slowly, as on a busy machine
plant = os.environ.get("PV7_PLANT")
if plant:
    sys.path.insert(0, os.environ["PV_TEST_LIB"])
    if plant == "escape":
        from plainvoice import bound, cli
        real = cli.dispatch

        def dispatch(args):
            # A limit that reaches the top of the worker, past every handler of dispatch, after the draft was
            # read (a draft that was never read gives exit 2 and no report, see test_review8.DraftReads).
            if getattr(args, "draft", None):
                cli._read_draft(args.draft)
            raise bound.CommandTimeout(7, getattr(args, "draft", None), 2)
        cli.dispatch = dispatch
    elif plant == "spin":
        from plainvoice import detect as D

        def spin(ctx):
            while True:
                pass
            yield
        D.FUNCS.insert(0, (("R-SPIN",), spin))
    elif plant == "slowseg":
        from plainvoice import segment as S
        real = S.segment

        def segment(text, *a, **kw):
            if "Third" in text:
                while True:
                    pass
            return real(text, *a, **kw)
        S.segment = segment
    elif plant in ("oom", "bigalloc"):
        from plainvoice import detect as D

        def hungry(ctx):
            if plant == "bigalloc":
                bytearray(1 << 46)
            junk = []
            while True:
                junk.append(bytearray(50 << 20))
            yield
        D.FUNCS.insert(0, (("R-HUNGRY",), hungry))
'''


class Command(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "site").mkdir()
        (self.dir / "site" / "sitecustomize.py").write_text(PLANT, encoding="utf-8")
        (self.dir / "tmp").mkdir()
        self.env = dict(os.environ)
        self.env.update(HERMETIC_ENV)
        self.env.update(PLAINVOICE_HOME=str(self.dir / "voice"), PYTHONPATH=str(self.dir / "site"),
                        PV_TEST_LIB=str(ROOT / "lib"), TMPDIR=str(self.dir / "tmp"))
        self.draft = self.dir / "d.md"
        self.draft.write_text("Plain words open the draft.\n\nIt is not just a tool, it is a journey.\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def pv(self, *args, plant=None, mode="", rlimit_mb=None):
        env = dict(self.env, PV_WORKER=mode)
        if plant:
            env["PV7_PLANT"] = plant

        def pre():
            if rlimit_mb:
                resource.setrlimit(resource.RLIMIT_AS, (rlimit_mb << 20, rlimit_mb << 20))
        cmd = [sys.executable, str(PV)] + [str(a) for a in args]
        return subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=120, preexec_fn=pre)

    def test_a_limit_that_escapes_dispatch_is_reported(self):
        for mode in ("", "subprocess"):
            with self.subTest(mode=mode):
                r = self.pv("check", self.draft, "--no-voice", plant="escape", mode=mode)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn("pv: the command ran out of its 7 seconds (limits.command_seconds) while reading %s "
                              "at line 2" % self.draft, r.stderr)
                self.assertIn("U-TIMEOUT block", r.stdout)
                r = self.pv("segment", self.draft, plant="escape", mode=mode)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn("pv: the command ran out of its 7 seconds", r.stderr)

    def test_a_closed_pipe_keeps_the_exit_code(self):
        many = "\n\n".join("The gate broke \u2014 badly \u2014 on day %d." % k for k in range(400))
        self.draft.write_text(many + "\n", encoding="utf-8")
        for mode in ("", "subprocess"):
            with self.subTest(mode=mode):
                r = subprocess.run(["bash", "-c", "set -o pipefail; '%s' '%s' check '%s' --no-voice | head -1"
                                    % (sys.executable, PV, self.draft)], capture_output=True, text=True,
                                   env=dict(self.env, PV_WORKER=mode), timeout=120)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertEqual(len(r.stdout.splitlines()), 1)
                self.assertNotIn("Traceback", r.stderr)
                self.assertNotIn("internal error", r.stderr)
        clean = self.dir / "clean.md"
        clean.write_text("\n\n".join("I fixed gate %d on Sunday." % k for k in range(3000)) + "\n", encoding="utf-8")
        r = subprocess.run(["bash", "-c", "set -o pipefail; '%s' '%s' segment '%s' | head -1"
                            % (sys.executable, PV, clean)], capture_output=True, text=True, env=self.env, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_reader_out_of_memory_is_a_u_error(self):
        for plant in ("oom", "bigalloc"):
            for mode in ("", "subprocess"):
                with self.subTest(plant=plant, mode=mode):
                    r = self.pv("check", self.draft, "--no-voice", plant=plant, mode=mode, rlimit_mb=900)
                    self.assertEqual(r.returncode, 1, r.stderr)
                    self.assertIn("pv: pv's reader ran out of memory while reading %s" % self.draft, r.stderr)
                    self.assertIn("U-ERROR block", r.stdout)
                    self.assertNotIn("internal error", r.stderr)
                    self.assertNotIn("Traceback", r.stderr)
                    self.assertEqual(len(r.stderr.splitlines()), 1, r.stderr)

    def test_the_metrics_name_the_corpus_file_they_cannot_read(self):
        from plainvoice.voice import Store
        store = Store(self.dir / "voice")
        store.init("Synthetic", summary="Plain.")
        store.dial_set("limits.check_seconds", 2)
        for name, text in (("good.md", "I fixed the gate on Sunday.\n"), ("stuck.md", "Third line of mine.\n")):
            (self.dir / name).write_text(text, encoding="utf-8")
            store.corpus_add(self.dir / name, "own-hand", "general")
        for args in (("voice", "metrics"), ("metrics", self.draft, "--against-voice")):
            with self.subTest(command=args[0]):
                room = slack()  # starting pv and its reader on this machine now
                started = time.monotonic()
                r = self.pv(*args, plant="slowseg")
                self.assertLess(time.monotonic() - started, 2 + 2 + room)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn("pv: could not read corpus file stuck.md in 2 seconds (limits.check_seconds)", r.stderr)

    def test_no_record_file_is_left_behind(self):
        for mode in ("", "subprocess", "subprocess,thread-timer,no-pdeathsig"):
            with self.subTest(mode=mode):
                p = subprocess.Popen([sys.executable, str(PV), "check", str(self.draft), "--no-voice"],
                                     env=dict(self.env, PV_WORKER=mode), stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
                p.wait(60)
                p = subprocess.Popen([sys.executable, str(PV), "check", str(self.draft), "--no-voice"],
                                     env=dict(self.env, PV_WORKER=mode, PV7_PLANT="oom"), stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, start_new_session=True)
                time.sleep(0.6)
                os.killpg(p.pid, signal.SIGKILL)
                p.wait(60)
                self.assertEqual([f for f in os.listdir(self.dir / "tmp") if f.startswith(bound.RECORD_PREFIX)], [])

    def test_old_record_files_are_swept_once_a_day(self):
        tmp = self.dir / "sweep"
        tmp.mkdir()
        old, new = tmp / (bound.RECORD_PREFIX + "old"), tmp / (bound.RECORD_PREFIX + "new")
        other = tmp / "something-else"
        for f in (old, new, other):
            f.write_bytes(b"\0" * 8)
        now = time.time()
        os.utime(old, (now - 2 * 86400, now - 2 * 86400))
        os.utime(other, (now - 2 * 86400, now - 2 * 86400))
        saved = tempfile.tempdir
        tempfile.tempdir = str(tmp)
        try:
            bound.sweep_records(now)
            self.assertEqual(sorted(p.name for p in tmp.iterdir() if p.name != "pv-reads-swept-%d" % os.getuid()),
                             sorted([new.name, other.name]))
            os.utime(new, (now - 2 * 86400, now - 2 * 86400))
            bound.sweep_records(now + 60)  # the stamp is an hour old at most: no second sweep today
            self.assertTrue(new.exists())
            bound.sweep_records(now + 86400 + 60)
            self.assertFalse(new.exists())
            self.assertTrue(other.exists())
        finally:
            tempfile.tempdir = saved


class WorkerTimer(unittest.TestCase):
    """The worker stops a stuck read itself. The watching process's kill, GRACE seconds later, is only the
    backstop for a read that never looks for the timer, so the reports of the two must not be the only test."""

    def test_the_worker_stops_a_stuck_read_itself(self):
        from unittest import mock
        from plainvoice import check as C
        from plainvoice import detect

        def spin(ctx):
            while True:
                pass
            yield
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "sitecustomize.py").write_text(PLANT, encoding="utf-8")
            for mode in ("", "subprocess", "subprocess,thread-timer,no-pdeathsig"):
                with self.subTest(mode=mode):
                    seen = []
                    real = bound.run_job

                    def spy(job, on_message, seconds, check_seconds, **kw):
                        # The job's own deadline moves far out, so only the read's limit, counted from the
                        # moment the worker starts the read, can stop it. A slow start then changes nothing.
                        out = real(job, lambda m: (seen.append(m["t"]), on_message(m)), seconds + 60, check_seconds,
                                   **kw)
                        seen.append("how=" + str(out.how))
                        return out
                    env = {"PV_WORKER": mode, "PYTHONPATH": tmp, "PV_TEST_LIB": str(ROOT / "lib"), "PV7_PLANT": "spin"}
                    with mock.patch.dict(os.environ, env), mock.patch.object(bound, "run_job", spy), \
                            mock.patch.object(detect, "FUNCS", [(("R-SPIN",), spin)] + detect.FUNCS):
                        res = C.check_text_bounded("Plain words open the draft.\n", seconds=2)
                    self.assertTrue(res.timed_out)
                    self.assertIn("timeout", seen, "the worker did not stop the read itself")
                    self.assertIn("how=exit", seen)


    def test_a_reader_that_starts_late_is_a_timeout(self):
        # The reader starts 1.5 s into a 2 s read, so the job's deadline (the read plus GRACE) comes before the
        # read's own limit. Its report must still be the read running out of time, never a broken reader.
        from unittest import mock
        from plainvoice import check as C
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "sitecustomize.py").write_text(PLANT, encoding="utf-8")
            env = {"PV_WORKER": "subprocess", "PYTHONPATH": tmp, "PV_TEST_LIB": str(ROOT / "lib"),
                   "PV7_PLANT": "spin", "PV7_SLOW_START": "1.5"}
            with mock.patch.dict(os.environ, env):
                res = C.check_text_bounded("Plain words open the draft.\n", seconds=2)
        self.assertTrue(res.timed_out)
        self.assertEqual([f["code"] for f in res.findings if f["code"] in ("U-TIMEOUT", "U-ERROR")], ["U-TIMEOUT"])


class ScoreReader(unittest.TestCase):
    KEY = {"planted": 1, "corpus": 1, "doc_sha256": "x",
           "items": [{"kind": "planted", "line": 1, "end_line": 1, "label": "dash"},
                     {"kind": "corpus", "line": 3, "end_line": 3}]}

    def test_a_good_key_scores(self):
        s = evalx.score_reader(self.KEY, {"findings": [{"line": 1}]})
        self.assertEqual((s["planted_found"], s["corpus_flagged"]), (1, 0))

    def test_a_malformed_key_is_a_message(self):
        bad = [[], {"items": []}, {"planted": 1, "corpus": 1}, {"planted": 1, "corpus": 1, "items": [1]},
               dict(self.KEY, items=[{"kind": "x", "line": 1, "end_line": 1}]),
               dict(self.KEY, items=[{"kind": "planted", "line": "1", "end_line": 1}]),
               dict(self.KEY, items=[{"kind": "planted", "line": 3, "end_line": 1}]),
               dict(self.KEY, planted=True)]
        for key in bad:
            with self.subTest(key=key):
                with self.assertRaises(PvError):
                    evalx.score_reader(key, {"findings": []})
        with self.assertRaises(PvError):
            evalx.score_reader(self.KEY, [])

    def test_the_command_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            key, art = Path(tmp) / "k.json", Path(tmp) / "a.json"
            key.write_text(json.dumps({"items": []}), encoding="utf-8")
            art.write_text(json.dumps({"findings": []}), encoding="utf-8")
            r = run_pv("eval", "score-reader", "--key", key, "--artifact", art)
            self.assertEqual(r.returncode, 2)
            self.assertIn("pv: the key has no whole number under 'planted'; give the key file pv eval reader-doc "
                          "wrote", r.stderr)
            self.assertNotIn("internal error", r.stderr)


if __name__ == "__main__":
    unittest.main()
