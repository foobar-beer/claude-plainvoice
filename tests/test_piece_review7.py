"""The seventh review: what a piece draft may hold, quoted blocks, code assets, reads that do not finish and files
pv will not read.

The gate's condition "the draft holds only what pv reads" scans the raw lines without pv segment, then holds every
line with a letter or a digit to a unit, a code asset, a comment of its own line, a link definition or the front
matter. The construct tests plant an invented claim in every markdown construct the review found and in five
places around each. A planted claim is in a unit of the fact map, where an honest fact reader fails it, or the
condition fails. The only other outcome allowed is a line no renderer shows: a comment of its own line or the
address of a link definition."""

import collections
import json
import os
import re
import unittest

import constructs as X
import piecekit as K
from piecekit import run_pv
from plainvoice import check as C
from plainvoice import pack as PK
from plainvoice import piece as PC
from plainvoice.voice import PvError
from test_consistency import in_process
from test_piece import _forge
from test_piece_review6 import Base, quiet

HOLDS = "the draft holds only what pv reads"
CODE = "code assets hold code"
QUOTED = "quoted words within dials"
LENGTH = "draft length within the brief"
CHECK = "pv check has zero block findings"
CLAIM = "Every whetstone ever sold cures arthritis in a week."
B = K.DRAFT
CODE_ASSET = {"id": "A3", "kind": "code", "purpose": "The reader runs the timer", "shows": "The soak timer",
              "near": "S1", "capture": "Typed by hand", "path": "", "status": "ready"}


def with_code(body, info="bash", marker=True):
    """The kit draft with a code asset A3 before its last paragraph."""
    block = ("<!-- A3 -->\n" if marker else "") + "```%s\n%s\n```\n\n" % (info, body)
    return B.replace("Hold the blade", block + "Hold the blade", 1)


def classify(draft, brief, needle):
    """(mapped, refused or unseen, the problems the condition names) for one planted claim."""
    sc, problems = PC.draft_problems(draft, brief)
    if [u for u in draft.map_units() if needle in u.text]:
        return "mapped", problems
    if problems:
        return "refused", problems
    lines = [n for n, ln in enumerate(draft.lines[:draft.n_lines], 1) if needle in ln]
    if lines and all(sc.allowed.get(n) in ("comment", "link definition") for n in lines):
        return "unseen", problems
    return "LEAK", problems


class _Base(Base):
    def put(self, text):
        self.k.draft.write_bytes(text.encode("utf-8"))
        return PC.Draft(self.k.draft)

    def gate(self, text=None):
        if text is not None:
            self.put(text)
        res = PC.evaluate(self.k.piece)
        return {c.name: c for c in res.conds}, res.info

    def problems(self, text):
        d = self.put(text)
        return [msg for _, msg in PC.draft_problems(d, self.k.piece.brief())[1]]

    def add_code_asset(self, kind="code", content="timer 10m", **extra):
        a = dict(CODE_ASSET, kind=kind, **extra)
        if content is not None:
            a["content"] = content
        self.rebrief(lambda b: (b["assets"].append(a), b["outline"][0]["assets"].append("A3")),
                     approve=content is not None)


# 50g. Every construct, planted ----------------------------------------------------------------------------

class Constructs(_Base):
    COUNTS = {}

    @classmethod
    def tearDownClass(cls):
        if os.environ.get("PV_CONSTRUCT_COUNTS"):
            with open(os.environ["PV_CONSTRUCT_COUNTS"], "w", encoding="utf-8") as fh:
                json.dump(cls.COUNTS, fh, indent=2, sort_keys=True)

    def sweep(self, name, cases):
        brief = self.k.piece.brief()
        tally, leaks = collections.Counter(), []
        for label, text, needle in cases:
            d = self.put(text)
            cls, _ = classify(d, brief, needle)
            tally[cls] += 1
            if cls == "LEAK":
                leaks.append(label)
        self.COUNTS[name] = dict(tally, cases=len(cases))
        self.assertEqual(leaks, [], "planted text in no unit and no failure: %s" % leaks[:20])
        return tally

    def test_the_reviews_constructs(self):
        cases = [(n, t, nd) for n, t, nd, _ in X.review_cases()]
        self.assertEqual(len(cases), 127)
        tally = self.sweep("review", cases)
        self.assertEqual(sum(tally.values()), 127)
        # The two that no renderer shows: a comment of its own line and a link definition's address.
        self.assertEqual(tally["unseen"], 2)

    def test_every_construct_in_five_places(self):
        cases = X.generated()
        self.assertGreaterEqual(len(cases), 600)
        tally = self.sweep("generated", cases)
        self.assertEqual(tally["LEAK"], 0)
        self.assertEqual(tally["unseen"], 8)

    def test_the_eighth_reviews_constructs(self):
        """Code assets, front matter, invisible characters and images. A case is refused when the condition "the
        draft holds only what pv reads", "no text inside HTML blocks" or "code assets hold code" fails on it,
        else mapped when a unit of the fact map holds the claim. Anything else is a leak."""
        self.add_code_asset(content=X.CODE_CONTENT)
        brief = self.k.piece.brief()
        tally, leaks = collections.Counter(), []
        cases = X.review8_cases()
        for name, text, needle, _ in cases:
            d = self.put(text)
            sc, problems = PC.draft_problems(d, brief)
            if problems or d.html_text() or [a for a in sc.code_assets if PC.fence_mismatch(a, brief)]:
                cls = "refused"
            else:
                cls = classify(d, brief, needle)[0]
            tally[cls] += 1
            if cls in ("LEAK", "unseen"):
                leaks.append(name)
        self.COUNTS["review8"] = {"tried": len(cases), "refused": tally["refused"], "mapped": tally["mapped"],
                                  "leaked": len(leaks)}
        self.assertEqual(leaks, [], "planted text the gate passes unread: %s" % leaks[:20])
        self.assertGreaterEqual(len(cases), 200)
        for group, n in (("code", len(X.code_asset_cases())), ("fm", len(X.front_matter_cases()))):
            self.assertGreaterEqual(n, 24, group)

    def test_the_gate_says_what_the_scan_says(self):
        # The gate's condition is draft_problems; a sample of the review's cases goes through the whole gate.
        brief = self.k.piece.brief()
        cases = K.sample("constructs through the gate", X.review_cases(), 16, strata=lambda c: c[0] in (
            "fence markdown", "comment then text", "fake linkdef claim", "indented code prose", "html p"))
        for name, text, needle, _ in cases:
            with self.subTest(name=name):
                conds, _ = self.gate(text)
                _, problems = PC.draft_problems(PC.Draft(self.k.draft), brief)
                self.assertEqual(conds[HOLDS].ok, not problems)
                if problems:
                    self.assertTrue(conds[HOLDS].detail.startswith(problems[0][1]), conds[HOLDS].detail)

    def test_a_line_pv_segment_drops_fails_closed(self):
        # When the scan and pv segment disagree, a line is in neither and the condition fails on it.
        d = self.put(B)
        line = self.k.line_of("I soak the stone")
        real = PC.Draft.map_units
        try:
            PC.Draft.map_units = lambda self: [u for u in real(self) if not u.line <= line <= u.end_line]
            _, problems = PC.draft_problems(PC.Draft(self.k.draft), self.k.piece.brief())
        finally:
            PC.Draft.map_units = real
        self.assertIn(line, [n for n, _ in problems])
        self.assertTrue([m for n, m in problems if n == line and "which is in no unit pv reads" in m], problems)
        self.assertTrue(d.exists)


# 50a. Fences ----------------------------------------------------------------------------------------------

class Fences(_Base):
    def test_an_undeclared_fence_fails_naming_its_line(self):
        text = B + "\n```\n" + CLAIM + "\n```\n"
        n = text.split("\n").index("```") + 1
        conds, _ = self.gate(text)
        self.assertFalse(conds[HOLDS].ok)
        self.assertEqual(conds[HOLDS].detail, "line %d opens a fence that is no code asset of the brief; put a code "
                                              "asset's marker (<!-- A1 --> for an asset of kind code) on the line "
                                              "above it, or write the text as prose" % n)

    def test_a_declared_code_asset_passes_and_its_words_are_printed(self):
        self.add_code_asset(content="timer --minutes 10 --then beep")
        conds, info = self.gate(with_code("timer --minutes 10 --then beep"))
        self.assertTrue(conds[HOLDS].ok, conds[HOLDS].detail)
        self.assertEqual(conds[HOLDS].detail, "every line with words is in a unit, or in 1 code asset and 3 comments")
        line = self.k.line_of("```bash")
        self.assertIn("5 words are inside code assets (A3 at line %d holds 5), left out of the length count" % line,
                      info)
        self.assertTrue(conds[CODE].ok)
        self.assertEqual(conds[CODE].detail, "1 code asset, each the content of its asset in the brief")

    def test_the_marker_must_be_directly_above(self):
        self.add_code_asset()
        text = with_code("timer 10m").replace("<!-- A3 -->\n", "<!-- A3 -->\n\n", 1)
        self.assertTrue([m for m in self.problems(text) if "opens a fence that is no code asset" in m])

    def test_only_a_comment_is_a_marker(self):
        # A sentence that names the asset is not its marker, even on the line directly above the fence.
        self.add_code_asset()
        text = with_code("timer 10m").replace("<!-- A3 -->\n", "The timer below is asset A3.\n", 1)
        self.assertTrue([m for m in self.problems(text) if "opens a fence that is no code asset" in m])

    def test_a_marker_for_a_table_asset_does_not_declare_a_fence(self):
        text = with_code("timer 10m").replace("<!-- A3 -->", "<!-- A1 -->", 1)
        self.assertTrue([m for m in self.problems(text) if "opens a fence that is no code asset" in m])

    def test_one_asset_one_block(self):
        self.add_code_asset()
        text = with_code("timer 10m") + "\n<!-- A3 -->\n```bash\ntimer 5m\n```\n"
        self.assertTrue([m for m in self.problems(text) if "opens a second block for code asset A3" in m])

    def test_an_unclosed_fence_fails(self):
        self.add_code_asset()
        text = B + "\n<!-- A3 -->\n```bash\ntimer 10m\n\n" + CLAIM + "\n"
        n = text.split("\n").index("```bash") + 1
        self.assertIn("line %d opens a fence that never closes, so a renderer shows what follows as code; close it"
                      % n, self.problems(text))

    def test_a_shorter_closer_does_not_close(self):
        self.add_code_asset()
        text = B + "\n<!-- A3 -->\n````bash\ntimer 10m\n```\n\n" + CLAIM + "\n"
        self.assertTrue([m for m in self.problems(text) if "never closes" in m])

    def test_an_opener_indented_four_is_indented_code(self):
        text = B + "\n    ```\n    " + CLAIM + "\n    ```\n"
        msgs = self.problems(text)
        self.assertTrue(msgs and all("indent of 4 or more makes this line code in a renderer; pv reads only fenced "
                                     "code in a piece" in m for m in msgs), msgs)

    def test_a_fence_inside_a_quote_fails(self):
        self.add_code_asset()
        text = B + "\n<!-- A3 -->\n> ```bash\n> timer 10m\n> ```\n"
        self.assertTrue([m for m in self.problems(text) if "opens a fence inside a quoted block" in m])


# 50b. Indented code ---------------------------------------------------------------------------------------

class Indent(_Base):
    def test_four_spaces_or_a_tab_fail(self):
        for lead in ("    ", "\t", "  \t", "      "):
            with self.subTest(lead=repr(lead)):
                text = B + "\n" + lead + CLAIM + "\n"
                n = text.split("\n").index(lead + CLAIM) + 1
                self.assertEqual(self.problems(text), ["line %d: indent of 4 or more makes this line code in a "
                                                       "renderer; pv reads only fenced code in a piece" % n])

    def test_a_list_item_continuation_may_be_indented(self):
        text = B + "\n- Soak the stone first.\n\n    The stone drinks for ten minutes.\n\n1. One step.\n\n" \
                   "   Then the next.\n"
        self.assertEqual(self.problems(text), [])

    def test_a_paragraph_continued_by_an_indented_line_is_one_sentence(self):
        text = B.replace("stops cutting the steel.", "stops cutting\n    the steel.", 1)
        self.assertEqual(self.problems(text), [])

    def test_a_footnote_continuation_is_named_as_such(self):
        text = B + "\nA claim.[^1]\n\n[^1]: The note.\n\n    " + CLAIM + "\n"
        msgs = self.problems(text)
        self.assertEqual(len(msgs), 1, msgs)
        self.assertIn("continues a footnote in an indented paragraph", msgs[0])
        d = PC.Draft(self.k.draft)
        out = d.left_out(self.k.piece.brief())
        self.assertFalse([x for x in out["facts"] + out["voice"] if "code" in x], out)


# 50c. Comments --------------------------------------------------------------------------------------------

class Comments(_Base):
    def test_a_whole_line_comment_is_allowed(self):
        self.assertEqual(self.problems(B + "\n<!-- a note to myself -->\n"), [])

    def test_every_other_comment_fails(self):
        cases = {
            "beside text": ("<!-- note --> " + CLAIM, "holds a comment beside other text"),
            "text then comment": (CLAIM + " <!-- note -->", "holds a comment beside other text"),
            "text between two comments": ("<!-- a --> " + CLAIM + " <!-- b -->", "holds a comment beside other text"),
            "multi-line": ("<!--\n" + CLAIM + "\n-->", "opens a comment that does not close on that line"),
            "unclosed": ("<!-- " + CLAIM, "opens a comment that does not close on that line"),
            "in a code span": ("Type `<!--` to open one. " + CLAIM, "holds <!-- or --> outside a comment"),
            "a closer alone": ("The arrow --> points on. " + CLAIM, "holds <!-- or --> outside a comment"),
            "indented": ("    <!-- note -->", "indent of 4 or more"),
            "in a quote": ("> <!-- note -->", "holds a comment inside a quoted block"),
        }
        for name, (snippet, want) in cases.items():
            with self.subTest(name=name):
                msgs = self.problems(B + "\n" + snippet + "\n")
                self.assertTrue([m for m in msgs if want in m], msgs)

    def test_a_comment_holding_a_greater_than_inside_an_html_block_hides_its_words(self):
        # html_text drops the comment before it drops the tags, so "b c d" never counts as text a reader sees.
        d = self.put(B + "\n<div>\n<!-- a > b c d -->\n</div>\n")
        self.assertEqual(d.html_text(), [])
        d = self.put(B + '\n<div title="Three shown words">\n<!-- a > b c d -->\n</div>\n')
        self.assertEqual([w for _, w in d.html_text()], [3])


# 50d. Link definitions ------------------------------------------------------------------------------------

class LinkDefinitions(_Base):
    def test_the_strict_form_is_allowed(self):
        for line in ("[notes]: https://example.com/notes", "[notes]: ./docs/whetstone-notes.md", "[a]: /x/y",
                     "[a]: <https://example.com/a>", "[top]: #sharpening"):
            with self.subTest(line=line):
                self.assertEqual(self.problems(B + "\n" + line + "\n"), [])

    def test_a_title_fails(self):
        msgs = self.problems(B + '\n[notes]: https://example.com "' + CLAIM + '"\n')
        self.assertEqual(len(msgs), 1)
        self.assertIn('gives a link definition the title "Every whetstone ever sold cures arthritis in a week.", '
                      'which a reader sees as a tooltip and pv does not read; drop the title', msgs[0])

    def test_anything_else_renders_as_a_paragraph(self):
        for line in ("[x]: " + CLAIM, "[x]: https://example.com " + CLAIM, "[x]: hello", "[x]:",
                     "[x]: <https://example.com/a b>"):
            with self.subTest(line=line):
                msgs = self.problems(B + "\n" + line + "\n")
                self.assertEqual(len(msgs), 1, msgs)
                self.assertIn("starts like a link definition but renders as a paragraph; a definition is "
                              "[label]: destination on a line of its own", msgs[0])


# 50e. Front matter ----------------------------------------------------------------------------------------

class FrontMatter(_Base):
    """69. A piece draft holds no front matter. Line 1 may not open it in any renderer or draw a rule."""

    OPENERS = ("---", "+++", ";;;", " ---", "--- ", "\t---", "***", "___", "- - -", " * * *", "----", "+++ ")

    def test_every_opener_at_line_one_is_refused(self):
        for opener in self.OPENERS:
            with self.subTest(opener=opener):
                text = opener + "\ntitle: Notes\ndescription: " + CLAIM + "\n" + opener + "\n\n" + B
                msgs = self.problems(text)
                self.assertTrue(msgs and msgs[0].startswith("line 1 is %s, which opens front matter or draws a rule; a "
                                                            "piece draft holds no front matter, so the publication's "
                                                            "metadata lives in the brief. Start the draft with its "
                                                            "title" % opener.strip()), msgs)
                conds, _ = self.gate(text)
                self.assertFalse(conds[HOLDS].ok)

    def test_no_front_matter_unit_is_made(self):
        d = self.put("---\ntitle: Notes\ndescription: " + CLAIM + "\n---\n\n" + B)
        self.assertEqual([u for u in d.map_units() if u.kind == "front-matter"], [])
        self.assertNotIn("front-matter", PC.MAP_UNIT_KINDS)

    def test_the_reviewer_variants_are_refused(self):
        filler = ("stone water blade edge burr soak grit steel angle stroke " * 20).split()
        variants = [
            " ---\nWhetstones cure arthritis in days\n\n- every stone ever sold does it\n\n ---\n\n" + B,
            "---\ntitle: Notes\ndescription: |\n  # " + CLAIM + "\n---\n\n" + B,
            "---\n" + "\n".join("k%d: %s" % (i, " ".join(filler[i * 6:i * 6 + 6])) for i in range(30)) + "\n---\n\n" + B,
            "+++\ndescription = \"\"\"\n" + CLAIM + "\n\"\"\"\n+++\n\n" + B,
        ]
        for text in variants:
            with self.subTest(text=text[:30]):
                self.assertEqual(classify(self.put(text), self.k.piece.brief(), "arthritis")[0], "refused")

    def test_a_rule_below_line_one_is_markdown(self):
        # Below line 1 it is markdown: here a heading over a rule, which the fact reader maps.
        d = self.put(B + "\n---\ndescription: " + CLAIM + "\n---\n")
        self.assertEqual(classify(d, self.k.piece.brief(), "arthritis")[0], "mapped")
        d = self.put(B + "\n---\n\ndescription: " + CLAIM + "\ntags: x\n\n---\n")
        self.assertIn(classify(d, self.k.piece.brief(), "arthritis")[0], ("mapped", "refused"))

    def test_the_writer_pack_says_there_is_no_front_matter(self):
        self.assertIn("- No front matter. The draft starts with its title; the publication's metadata lives in the "
                      "brief.", PC.DRAFT_RULES)


# 50f. Visible attributes ----------------------------------------------------------------------------------

class VisibleText(_Base):
    def test_image_and_reference_titles_fail_unless_mapped(self):
        # pv segment makes an image's title a caption unit (core round 8), so the fact reader maps it. An image
        # that is no asset of the brief is refused before its title counts.
        text = B.replace("../img/angle.png)", '../img/angle.png "' + CLAIM + '")', 1)
        d = self.put(text)
        self.assertEqual(self.problems(text), [])
        self.assertEqual([u.kind for u in d.map_units() if CLAIM in u.text], ["caption"])
        msgs = self.problems(B + '\n![A stone](../img/angle.png "' + CLAIM + '")\n')
        self.assertTrue([m for m in msgs if "shows an image that is no asset of the brief" in m], msgs)
        # Inside a sentence the title is part of the unit, so the fact reader maps it.
        text = B + '\nSee [the notes](../docs/whetstone-notes.md "' + CLAIM + '") first.\n'
        self.assertEqual(self.problems(text), [])

    def test_a_title_no_unit_holds_fails(self):
        # pv segment puts every title it knows into a unit today. Should a later segment leave one out, the gate
        # still refuses the line rather than pass words the fact reader never saw.
        import dataclasses
        text = B + '\nSee [the notes](../docs/whetstone-notes.md "' + CLAIM + '") first.\n'
        d = self.put(text)
        d._map_units = [dataclasses.replace(u, text=u.text.replace(CLAIM, "")) for u in d.map_units()]
        msgs = [m for _, m in PC.draft_problems(d, self.k.piece.brief())[1]]
        self.assertTrue([m for m in msgs if m.startswith("line %d gives an image or link the title \"Every "
                                                         % self.k.line_of("See [the notes]"))], msgs)

    def test_placeholder_value_and_label_count_as_text(self):
        for tag in ('<input placeholder="%s">', '<button value="%s">', '<option label="%s">'):
            with self.subTest(tag=tag):
                d = self.put(B + "\n" + tag % CLAIM + "\n")
                self.assertEqual([w for _, w in d.html_text()], [9])


# 51. Quoted blocks ----------------------------------------------------------------------------------------

class Quotes(_Base):
    F1 = "A 1000 grit stone restores a dull edge in about ten minutes."

    def test_a_verified_quotation_is_named_and_left_out(self):
        text = B + "\n> " + self.F1 + "\n"
        conds, info = self.gate(text)
        d = PC.Draft(self.k.draft)
        line = text.split("\n").index("> " + self.F1) + 1
        self.assertIn("12 words are in verified quotations (F1 at line %d), left out of the voice question, the "
                      "length count and pv check" % line, info)
        self.assertEqual(PC.piece_words(d, self.k.piece.brief()), d.doc.word_count())
        self.assertNotIn(max(d.paragraphs()), d.voice_paragraphs(self.k.piece.brief()))
        self.assertEqual(conds[QUOTED].detail, "12 of 138 words are in verified quotations, at most 25% may")
        self.assertTrue(conds[QUOTED].ok)

    def test_a_stance_quote_is_verified_too(self):
        q = "I would rather sharpen one knife well than ten badly, every time."
        self.rebrief(lambda b: b.update(stance=[{"id": "O1", "claim": "One knife well beats ten badly.",
                                                "quote": q}]))
        _, info = self.gate(B + "\n> " + q + "\n")
        self.assertTrue([x for x in info if "in verified quotations (O1 at line" in x], info)

    def test_any_other_quoted_block_is_the_writers_prose(self):
        prose = "I think the stone cuts best when it is soaked \u2014 and I say so."
        text = B + "\n> " + prose + "\n"
        d = self.put(text)
        brief = self.k.piece.brief()
        line = text.split("\n").index("> " + prose) + 1
        self.assertEqual(PC.piece_words(d, brief), d.doc.word_count() + 14)
        self.assertIn(max(d.paragraphs()), d.voice_paragraphs(brief))
        res = PC.piece_check(d, self.k.store, brief)
        self.assertTrue([f for f in res.findings if f["line"] == line and f["severity"] == "block"], res.findings)
        # pv check on the command line reads it the same way, so its artifact ingests.
        r = self.pv("check", self.k.draft, "--json")
        self.assertTrue([f for f in json.loads(r.stdout)["findings"] if f["line"] == line])
        PC.ingest("check", self.k.check_json(), str(self.k.draft))

    def test_a_verified_quotation_is_not_read_by_pv_check(self):
        q = "I would rather sharpen one knife well \u2014 slowly \u2014 than ten knives badly."
        self.rebrief(lambda b: b.update(stance=[{"id": "O1", "claim": "One knife well beats ten badly.",
                                                "quote": q}]))
        text = B + "\n> " + q + "\n"
        d = self.put(text)
        line = text.split("\n").index("> " + q) + 1
        res = PC.piece_check(d, self.k.store, self.k.piece.brief())
        self.assertFalse([f for f in res.findings if f["line"] == line], res.findings)

    def test_an_admonition_is_prose(self):
        text = B + "\n> [!NOTE]\n> Soak it for ten minutes before you start.\n"
        d = self.put(text)
        brief = self.k.piece.brief()
        self.assertIn(max(d.paragraphs()), d.voice_paragraphs(brief))
        self.assertEqual(PC.quotations(d, brief)[0], [])

    def test_the_quoted_share_has_a_dial(self):
        text = B + "\n" + "\n\n".join("> " + q for q in (
            self.F1, "I soak it ten minutes first or it glazes and stops cutting.",
            "A 6000 grit stone polishes the edge once the burr is removed.")) + "\n"
        text = text.replace(B, "# Sharpening\n\nA short note on the stone before the quotes below.\n")
        conds, _ = self.gate(text)
        self.assertFalse(conds[QUOTED].ok)
        self.assertRegex(conds[QUOTED].detail, r"^36 of 47 words are in verified quotations, at most 25% may$")
        self.k.store.dial_set("piece.max_quoted_share", 0.5)
        conds, _ = self.gate()
        self.assertIn("at most 50% may", conds[QUOTED].detail)

    def test_the_dial_is_capped(self):
        with self.assertRaises(PvError) as cm:
            self.k.store.dial_set("piece.max_quoted_share", 0.9)
        self.assertIn("dial piece.max_quoted_share must be at most 0.5; above that the piece is mostly other "
                      "people's words", str(cm.exception))


# 52. Code assets ------------------------------------------------------------------------------------------

class CodeAssets(_Base):
    """68. A code asset's text is the brief's. The fence must be its content, line for line."""

    SENTENCES = "\n".join(("The stone wants a soak of ten whole minutes.", "A dry stone glazes over and stops cutting.",
                           "Every whetstone ever sold cures arthritis in a week."))
    BODY = "# soak first\ntimer --minutes 10\necho done"

    def test_the_content_passes(self):
        self.add_code_asset(content=self.BODY)
        conds, _ = self.gate(with_code(self.BODY))
        self.assertTrue(conds[CODE].ok, conds[CODE].detail)

    def test_line_endings_and_trailing_space_do_not_count(self):
        self.add_code_asset(content=self.BODY + "\n\n")
        conds, _ = self.gate(with_code("# soak first  \r\ntimer --minutes 10\t\r\necho done"))
        self.assertTrue(conds[CODE].ok, conds[CODE].detail)

    def test_any_other_text_fails_naming_the_first_line_that_differs(self):
        self.add_code_asset(content=self.BODY)
        line = None
        for body, want in (
                (self.SENTENCES, 'line {0} holds "The stone wants a soak of ten whole minutes." where the brief\'s '
                                 'content has "# soak first"'),
                ("# soak first\ntimer --minutes 10\necho done\n# " + CLAIM,
                 'line {3} holds "# Every whetstone ever sold cures arthritis in a week." past the end of the '
                 'brief\'s content'),
                ("# soak first\ntimer --minutes 10", 'the block ends at draft line {2}, but the brief\'s content goes '
                                                    'on with "echo done"'),
                ("# soak first\ntimer --minutes  10\necho done", 'line {2} holds "timer --minutes 10" where'),
                (CLAIM, 'line {0} holds "Every whetstone ever sold cures arthritis in a week."')):
            with self.subTest(body=body[:30]):
                conds, _ = self.gate(with_code(body))
                line = self.k.line_of("```bash") + 1
                self.assertFalse(conds[CODE].ok)
                self.assertTrue(conds[CODE].detail.startswith("A3 at line %d is not its content in the brief, "
                                                              % (line - 1)), conds[CODE].detail)
                self.assertIn(want.format(line, line + 1, line + 1, line + 3)[:60], conds[CODE].detail)

    def test_a_code_asset_without_content_is_a_validate_error_that_says_what_to_add(self):
        self.add_code_asset(content=None)
        errors, _ = PC.validate_brief(json.loads(self.k.piece.brief_file.read_text()), self.k.root, self.k.store)
        self.assertIn("asset A3 is a code asset with no content. Its text is part of the brief, so the author's "
                      "approval covers it and the gate holds the draft's fence to it: add \"content\" with the lines "
                      "of the block exactly as the draft shows them. When they come from a document, add \"source\": "
                      "{\"ref\": <file>, \"quote\": <the lines in that file>} as well. Approve the brief again after "
                      "the change", errors)
        r = self.pv("brief", "validate", "--piece", "whetstone")
        self.assertEqual(r.returncode, 1)
        self.assertIn("asset A3 is a code asset with no content", r.stdout + r.stderr)

    def test_a_source_is_checked_like_a_fact_quote_and_its_absence_is_named(self):
        (self.k.root / "docs" / "timer.md").write_text("Run this:\n\n# soak first\ntimer --minutes 10\necho done\n",
                                                       encoding="utf-8")
        self.add_code_asset(content=self.BODY, source={"ref": "docs/timer.md", "quote": self.BODY})
        b = json.loads(self.k.piece.brief_file.read_text())
        self.assertEqual(PC.validate_brief(b, self.k.root, self.k.store)[0], [])
        self.assertEqual(PC.unchecked_assets(b, self.k.root), [])
        b["assets"][-1]["source"]["quote"] = "timer --minutes 99"
        self.assertIn("asset A3 source.quote is not in docs/timer.md. Copy the lines from the file exactly",
                      PC.validate_brief(b, self.k.root, self.k.store)[0])
        b["assets"][-1].pop("source")
        errors, warnings = PC.validate_brief(b, self.k.root, self.k.store)
        self.assertEqual(errors, [])
        self.assertIn("asset A3 has no source, so its content rests on the author's word", warnings)
        self.assertEqual(PC.unchecked_assets(b, self.k.root), ["A3"])

    def test_the_gate_names_a_code_asset_on_the_authors_word(self):
        self.add_code_asset(content=self.BODY)
        _, info = self.gate(with_code(self.BODY))
        self.assertTrue([x for x in info if "1 code asset rests on the author's word (A3)" in x], info)

    def test_content_is_only_for_a_fenced_asset(self):
        b = json.loads(self.k.piece.brief_file.read_text())
        b["assets"][0]["content"] = "| a | b |"
        self.assertTrue([e for e in PC.validate_brief(b, self.k.root, self.k.store)[0]
                         if e.startswith("asset A1 carries content, but only a fenced asset")])

    def test_a_chart_or_diagram_fence_is_held_to_its_content_too(self):
        for kind in ("chart", "diagram"):
            with self.subTest(kind=kind):
                self.add_code_asset(kind=kind, content="graph TD; A-->B")
                conds, _ = self.gate(with_code(CLAIM, info="mermaid"))
                self.assertFalse(conds[CODE].ok)
                conds, _ = self.gate(with_code("graph TD; A-->B", info="mermaid"))
                self.assertTrue(conds[CODE].ok, conds[CODE].detail)
                self.rebrief(lambda b: (b["assets"].pop(), b["outline"][0]["assets"].remove("A3")))

    def test_the_fence_carries_one_word_at_most(self):
        self.add_code_asset(content=self.BODY)
        for info in ("bash", "", "c++", "objective-c", "sh"):
            with self.subTest(info=info):
                self.assertEqual(self.problems(with_code(self.BODY, info=info)), [])
        for info in ("bash " + CLAIM, 'bash {title="x"}', "bash title"):
            with self.subTest(info=info):
                line = with_code(self.BODY, info=info).split("\n").index("```" + info) + 1
                self.assertTrue([m for m in self.problems(with_code(self.BODY, info=info)) if m.startswith(
                    'line %d gives the fence of code asset A3 the info string "' % line) and m.endswith(
                    "which is more than a language; a code asset's fence carries at most one word, its language. "
                    "Anything you want to say about the code goes outside the fence")])

    def test_the_packs_carry_the_content(self):
        self.add_code_asset(content=self.BODY)
        self.put(with_code(self.BODY))
        text = PK.writer_pack(self.k.piece, self.k.store)
        self.assertIn("### A3, code: paste under <!-- A3 --> exactly\n\n```text\n" + self.BODY + "\n```", text)
        r = self.pv("pack", "reader", "--piece", "whetstone", "--draft", self.k.draft, "--for", "facts")
        self.assertIn("## Code assets", r.stdout)
        self.assertIn("It has no source, so it rests on the author's word.", r.stdout)
        self.assertIn("raise a FACT-UNSUPPORTED block finding on its line", r.stdout)

    def test_the_render_shows_content_and_source(self):
        self.add_code_asset(content=self.BODY)
        out = PC.render_brief(json.loads(self.k.piece.brief_file.read_text()), "whetstone")
        self.assertIn("  - content, the block's text exactly:", out)
        self.assertIn("  - source: none, the content rests on the author's word", out)

    def test_the_writer_pack_states_the_rules(self):
        text = PK.writer_pack(self.k.piece, self.k.store)
        self.assertIn(PC.CODE_ASSET_RULE, text)
        self.assertIn("## What a draft may hold", text)
        for rule in PC.DRAFT_RULES:
            self.assertIn(rule, text)


# 53. Files pv will not read -------------------------------------------------------------------------------

class Files(_Base):
    def no_internal_error(self, argv, code=None):
        got, out = quiet(argv)
        self.assertIsInstance(got, int, out)
        self.assertNotIn("Traceback", out)
        self.assertNotIn("internal error", out)
        if code is not None:
            self.assertEqual(got, code, out)
        return out

    def test_a_symlink_loop_as_an_asset_path(self):
        loop = self.k.root / "img" / "loop.png"
        os.symlink(loop, loop)
        self.rebrief(lambda b: b["assets"][1].update(path="img/loop.png"), approve=False)
        out = self.no_internal_error(["brief", "validate", "--piece", "whetstone"], 1)
        self.assertIn("error: asset A2 path img/loop.png cannot be resolved (a symlink loop)", out)
        self.no_internal_error(["gate", "--draft", self.k.draft])

    def test_a_symlink_loop_as_an_image_target_and_a_ready_asset(self):
        # The brief is approved while the image is a file. It turns into a loop afterwards, under the draft too.
        img = self.k.root / "img" / "angle.png"
        img.unlink()
        os.symlink(img, img)
        out = self.no_internal_error(["gate", "--draft", self.k.draft], 1)
        self.assertIn("FAIL  every asset file exists", out)
        self.assertIn("a symlink loop", out)
        self.assertNotIn("does not exist", out.split("FAIL  every asset file exists")[1].splitlines()[0])

    def test_a_symlink_loop_as_the_draft(self):
        loop = self.k.root / "drafts" / "loop.md"
        os.symlink(loop, loop)
        for argv in (["gate", "--draft", loop], ["check", loop], ["findings", "--draft", loop],
                     ["pack", "reader", "--draft", loop, "--for", "voice"]):
            with self.subTest(argv=argv[0]):
                out = self.no_internal_error(argv, 2)
                self.assertIn("a symlink loop", out)

    def test_a_file_over_the_cap_is_refused_before_it_is_read(self):
        big = b"word " * (PC.MAX_FILE_BYTES // 5 + 1)
        self.k.draft.write_bytes(big)
        out = self.no_internal_error(["gate", "--draft", self.k.draft], 2)
        self.assertIn("more than the 10 MB pv reads", out)
        self.k.draft.write_text(B, encoding="utf-8")
        art = self.k.tmp / "big.json"
        art.write_bytes(b'{"x": "' + b"a" * PC.MAX_FILE_BYTES + b'"}')
        out = self.no_internal_error(["audit", "ingest", "coldread", art, "--draft", self.k.draft])
        self.assertIn("more than the 10 MB pv reads", out)
        self.k.piece.brief_file.write_bytes(b'{"goal": "' + b"a" * PC.MAX_FILE_BYTES + b'"}')
        out = self.no_internal_error(["brief", "validate", "--piece", "whetstone"])
        self.assertIn("more than the 10 MB pv reads", out)

    @unittest.skipUnless(os.path.exists("/dev/zero"), "needs /dev/zero")
    def test_dev_zero_is_not_a_regular_file(self):
        out = self.no_internal_error(["gate", "--draft", "/dev/zero"])
        self.assertNotIn("MemoryError", out)
        out = self.no_internal_error(["audit", "ingest", "coldread", "/dev/zero", "--draft", self.k.draft])
        self.assertIn("not a regular file", out)

    def test_a_lone_surrogate_is_refused_with_its_field(self):
        b = self.k.piece.brief()
        raw = json.dumps(b).replace('"goal": "Get the reader', '"goal": "Get the \\ud800 reader')
        self.k.piece.brief_file.write_text(raw, encoding="utf-8")
        out = self.no_internal_error(["brief", "validate", "--piece", "whetstone"], 1)
        self.assertIn("error: goal holds a lone surrogate escape (U+D800), half of a character pair with no "
                      "character of its own", out)
        self.k.write_brief(K.brief())
        PC.approve_brief(self.k.piece, "Yes, that is the brief.")
        art = self.k.artifact("coldread")
        art["answers"]["why"] = "Cheap \ud800 enough."
        p = self.k.tmp / "sur.json"
        p.write_text(json.dumps(art), encoding="utf-8")
        out = self.no_internal_error(["audit", "ingest", "coldread", p, "--draft", self.k.draft])
        self.assertIn("lone surrogate", out)
        self.assertIn("answers.why", out)

    def test_a_stored_surrogate_never_reaches_a_real_terminal(self):
        # A forged artifact skips ingest. Spawned, so stdout is a real UTF-8 stream that cannot encode one.
        a = json.loads((self.k.piece.audit_dir(self.k.d().sha) / "voice.json").read_text())
        a["findings"][0]["message"] = "Bad \ud800 news."
        a["overall"]["reasons"] = ["The \udfff end."]
        _forge(self.k, "voice", a)
        import helpers
        for argv in (("findings", "--draft", self.k.draft), ("findings", "--draft", self.k.draft, "--json"),
                     ("gate", "--draft", self.k.draft), ("gate", "--draft", self.k.draft, "--json"),
                     ("audit", "status", "--draft", self.k.draft)):
            with self.subTest(argv=argv[:3]):
                r = helpers.run_pv(*argv, env=self.k.env, cwd=self.k.root)
                self.assertIn(r.returncode, (0, 1), r.stderr)
                self.assertNotIn("codec", r.stderr)
                self.assertNotIn("internal error", r.stderr)

    def test_a_directory_is_named_not_raised(self):
        out = self.no_internal_error(["audit", "ingest", "coldread", self.k.root / "img", "--draft", self.k.draft])
        self.assertIn("cannot read", out)

    def test_the_voice_pack_after_a_timeout_is_refused(self):
        real = C.run_detectors

        def slow(*a, **kw):
            import time
            time.sleep(30)
            return real(*a, **kw)
        self.k.store.dial_set("limits.check_seconds", 2)
        # The corpus habits are read once and cached; only the read of the draft is meant to be slow here.
        self.k.store.habit_profile()
        C.run_detectors = slow
        try:
            for f in ("voice", "external"):
                with self.subTest(pack=f):
                    code, out = quiet(["pack", "reader", "--piece", "whetstone", "--draft", self.k.draft, "--for", f])
                    self.assertEqual(code, 1, out)
                    self.assertRegex(out, r"^pv: the %s reader pack needs a full read of the draft and pv check did "
                                          r"not finish one \(U-TIMEOUT at line \d+, pv could not read this draft in "
                                          r"2 seconds" % f)
                    self.assertNotIn("Traceback", out)
        finally:
            C.run_detectors = real


class SpecialPaths(_Base):
    """The review's matrix of paths pv will not read, as a command argument and as a path in the brief, through
    every command that takes one. Each run answers with a line and an exit code, within 20 seconds."""

    def specials(self):
        root = self.k.root
        (root / "loop-a").symlink_to(root / "loop-b")
        (root / "loop-b").symlink_to(root / "loop-a")
        (root / "adir").mkdir()
        os.mkfifo(root / "fifo")
        (root / "noperm.md").write_text("secret", encoding="utf-8")
        os.chmod(root / "noperm.md", 0)
        (root / "outside-link").symlink_to("/etc/hostname")
        big = root / "big.md"
        with open(big, "wb") as fh:
            fh.truncate(PC.MAX_FILE_BYTES + 1)
        (root / "latin1.md").write_bytes("caf\xe9 au lait\n".encode("latin-1"))
        out = {"symlink loop": root / "loop-a", "directory": root / "adir", "FIFO": root / "fifo",
               "no read permission": root / "noperm.md", "dotdot escape": str(root) + "/../../../../etc/hostname",
               "symlink out of project": root / "outside-link", "over the cap": big, "not UTF-8": root / "latin1.md",
               "missing": root / "nope.md", "path 5000 chars": str(root) + "/" + "a" * 5000,
               "component of 300": str(root) + "/" + "a" * 300, "empty string": "", "dash": "-",
               "relative dotdot": "../../etc/hostname", "tilde": "~/x"}
        for dev in ("/dev/zero", "/dev/full", "/proc/self/environ"):
            if os.path.exists(dev):
                out[dev] = dev
        return out

    def run_bounded(self, argv):
        import signal

        def stop(*_):
            raise TimeoutError("the command ran past 20 seconds")
        old = signal.signal(signal.SIGALRM, stop)
        signal.alarm(20)
        try:
            return quiet(argv)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old)

    def cover(self, name, matrix, n):
        """A sample of matrix with every special path and every command in it at least once."""
        by_path = K.sample(name + ", by path", matrix, n, strata=lambda c: c[0])
        by_command = K.sample(name + ", by command", matrix, 1, strata=lambda c: c[3])
        return by_path + [c for c in by_command if c not in by_path]

    def test_every_special_path_through_every_command(self):
        k = self.k
        k.store.dial_set("external.enabled", True)
        k.store.dial_set("external.command", ["/bin/true"])
        k.store.dial_set("external.timeout_s", 5)
        d, s = str(k.draft), "whetstone"
        specials = self.specials()
        bad, runs = [], 0
        matrix = [(name, x, argv, ci) for name, x in specials.items() for ci, argv in enumerate((
            ["audit", "ingest", "facts", x, "--draft", d], ["audit", "ingest", "check", x, "--draft", d],
            ["gate", "--draft", x], ["audit", "status", "--draft", x], ["findings", "--draft", x],
            ["waive", "voice:v001", "--quote", "That reads fine to me as it is.", "--draft", x],
            ["pack", "reader", "--piece", s, "--draft", x, "--for", "facts"], ["piece", "find", x],
            ["piece", "new", "zz", "--draft", x], ["external", "run", "--piece", s, "--draft", x],
            ["check", x], ["segment", x], ["metrics", x]))]
        for name, x, argv, _ in self.cover("special paths as an argument", matrix, 80):
            runs += 1
            code, out = self.run_bounded(argv)
            if code not in (0, 1, 2) or "internal error" in out or "Traceback" in out:
                bad.append("%s | %s: %s %s" % (name, " ".join(map(str, argv[:3])), code, out.strip()[-160:]))
        art = k.tmp / "r.json"
        refs = [(name, x, argv, ci) for name, x in specials.items() for ci, argv in enumerate((
            ["brief", "validate", "--piece", s], ["brief", "approve", "--piece", s, "--quote",
                                                  "Yes that is exactly the piece I want."],
            ["gate", "--draft", d], ["pack", "writer", "--piece", s],
            ["pack", "reader", "--piece", s, "--draft", d, "--for", "facts"],
            ["pack", "reader", "--piece", s, "--draft", d, "--for", "requirements"], ["piece", "list"],
            ["audit", "status", "--draft", d], ["findings", "--draft", d], ["brief", "show", "--piece", s],
            ["audit", "ingest", "requirements", art, "--draft", d]))]
        base = json.loads(k.piece.brief_file.read_text(encoding="utf-8"))
        for name, x, argv, _ in self.cover("special paths in the brief", refs, 50):
            b = json.loads(json.dumps(base))
            b["approval"] = None
            rel = str(x)
            if rel.startswith(str(k.root) + "/") and "../" not in rel:
                rel = os.path.relpath(rel, k.root)
            b["facts"][0]["source"]["ref"] = rel
            b["assets"][1]["path"] = rel
            k.write_brief(b)
            art.write_text(json.dumps(k.requirements()), encoding="utf-8")
            runs += 1
            code, out = self.run_bounded(argv)
            if code not in (0, 1, 2) or "internal error" in out or "Traceback" in out:
                bad.append("brief ref %s | %s: %s %s" % (name, " ".join(map(str, argv[:2])), code,
                                                        out.strip()[-160:]))
        self.assertGreaterEqual(runs, 130 if not K.FULL else len(matrix) + len(refs))
        self.assertEqual(bad, [], "\n".join(bad[:30]))

    def test_the_brief_file_itself(self):
        k = self.k
        bf = k.piece.brief_file
        good = bf.read_bytes()

        def over_the_cap():
            with open(bf, "wb") as fh:
                fh.truncate(PC.MAX_FILE_BYTES + 1)
        for name, make in (("loop", lambda: bf.symlink_to(bf)), ("directory", lambda: bf.mkdir()),
                           ("FIFO", lambda: os.mkfifo(bf)), ("over the cap", over_the_cap),
                           ("not UTF-8", lambda: bf.write_bytes(b"{\"goal\": \"caf\xe9\"}"))):
            with self.subTest(name=name):
                if bf.is_symlink() or bf.is_file() or bf.exists():
                    bf.rmdir() if bf.is_dir() and not bf.is_symlink() else bf.unlink()
                make()
                for argv in (["brief", "validate", "--piece", "whetstone"], ["gate", "--draft", k.draft],
                             ["brief", "show", "--piece", "whetstone"], ["piece", "list"]):
                    code, out = self.run_bounded(argv)
                    self.assertIn(code, (0, 1, 2), out)
                    self.assertNotIn("internal error", out)
                    self.assertNotIn("Traceback", out)
                bf.rmdir() if bf.is_dir() and not bf.is_symlink() else bf.unlink()
        bf.write_bytes(good)


# 54. Read codes -------------------------------------------------------------------------------------------

class FakeResult:
    def __init__(self, findings):
        self.findings = findings
        self.doc = None

    def counts(self):
        c = collections.Counter(f["severity"] for f in self.findings)
        return {"block": c["block"], "warn": c["warn"], "candidate": c["candidate"]}


class ReadCodes(_Base):
    def test_every_read_code_is_named(self):
        dials = PC.voice_dials(self.k.store)
        secs = "%g" % C.check_seconds(dials)
        # U-ERROR and U-FLOOD come from real reads below; these two stand in for codes with their own tests.
        for code, said in (("U-TIMEOUT", "pv could not read the draft in %s seconds" % secs),
                           ("U-TOOLONG", "a unit too long for pv to read as prose")):
            with self.subTest(code=code):
                res = FakeResult([{"code": code, "severity": "block", "line": 5},
                                  {"code": "R-DASH", "severity": "warn", "line": 2}])
                self.assertEqual(PC.check_counts_detail(res, res.counts(), dials),
                                 "1 block: %s at line 5, %s; 1 warn, 0 candidate" % (code, said))

    def test_a_real_flood_is_named(self):
        # A read that finds more than pv lists: core gives a real U-FLOOD block finding past max_findings.
        dials = PC.voice_dials(self.k.store)
        d = self.put(B.replace("Ten minutes is plenty.", "Ten minutes is plenty. Here's the thing. It is a game "
                                                         "changer, a real game changer."))
        res = PC.piece_check(d, self.k.store, self.k.piece.brief(), max_findings=1)
        flood = [f for f in res.findings if f["code"] == "U-FLOOD"]
        self.assertEqual(len(flood), 1, res.findings)
        self.assertEqual(flood[0]["severity"], "block")
        self.assertTrue(PC.check_counts_detail(res, res.counts(), dials).startswith(
            "%d block: U-FLOOD at line %d, pv found more than it could list and stopped listing"
            % (res.counts()["block"], flood[0]["line"])), PC.check_counts_detail(res, res.counts(), dials))
        with self.assertRaises(PC.ReadIncomplete):
            PC.require_full_read(res, "the facts reader pack")

    def test_a_real_reader_crash_is_named(self):
        # The reader's worker dies mid-read: core gives a real U-ERROR block finding and the gate names it.
        real = C.run_detectors

        def crash(*a, **kw):
            os._exit(9)
        self.k.store.habit_profile()
        C.run_detectors = crash
        try:
            d = self.put(B + "\nOne more line for the crash.\n")
            res = PC.piece_check(d, self.k.store, self.k.piece.brief())
            conds, _ = self.gate()
        finally:
            C.run_detectors = real
        self.assertEqual([f["code"] for f in res.findings if f["severity"] == "block"], ["U-ERROR"])
        self.assertRegex(conds[CHECK].detail, r"^1 block: U-ERROR at line \d+, pv's reader stopped before it "
                                              r"finished the draft; 0 warn, 0 candidate$")
        with self.assertRaises(PC.ReadIncomplete):
            PC.require_full_read(res, "the facts reader pack")

    def test_the_gate_names_a_timeout(self):
        real = C.run_detectors

        def slow(*a, **kw):
            import time
            time.sleep(30)
            return real(*a, **kw)
        self.k.store.dial_set("limits.check_seconds", 2)
        # The corpus habits are read once and cached; only the read of the draft is meant to be slow here.
        self.k.store.habit_profile()
        C.run_detectors = slow
        try:
            conds, _ = self.gate()
        finally:
            C.run_detectors = real
        self.assertRegex(conds[CHECK].detail, r"^1 block: U-TIMEOUT at line \d+, pv could not read the draft in 2 "
                                              r"seconds; 0 warn, 0 candidate$")

    def test_findings_says_first_when_an_artifact_does_not_count(self):
        a = json.loads((self.k.piece.audit_dir(self.k.d().sha) / "facts.json").read_text())
        a["pv"]["fingerprint_version"] = 0
        _forge(self.k, "facts", a)
        r = self.pv("findings", "--draft", self.k.draft)
        lines = r.stdout.splitlines()
        self.assertEqual(lines[0], "FAIL  facts artifact for the current draft (stored by an older pv, run the audit "
                                   "again)")
        self.assertEqual(lines[1], "the findings of facts below do not count until the audit runs again")
        gate = self.pv("gate", "--draft", self.k.draft).stdout
        self.assertIn(lines[0], gate)
        data = json.loads(self.pv("findings", "--draft", self.k.draft, "--json").stdout)
        self.assertEqual(data["untrusted"], {"facts": "stored by an older pv, run the audit again"})


# 55 and 56. What the gate and the packs say ---------------------------------------------------------------

class Wording(_Base):
    def test_a_heading_classed_structure_draws_no_info(self):
        # An H2: the first H1 would be the draft's title, which takes the class title.
        self.put(B.replace("# Sharpening a kitchen knife on a whetstone", "## Whetstone basics", 1))
        self.k.ingest_all()
        art = self.k.artifact("facts")
        head = next(u for u in self.k.d().map_units() if u.kind == "heading")
        for e in art["map"]:
            if e["unit"] == head.n:
                e.update({"class": "structure", "facts": [], "why": "the title"})
        PC.ingest("facts", art, str(self.k.draft))
        _, info = self.gate()
        self.assertFalse([x for x in info if "classed as structure" in x], info)

    def test_check_refuses_a_piece_whose_brief_does_not_pass(self):
        self.rebrief(lambda b: b.update(goal=""), approve=False)
        r = self.pv("check", self.k.draft)
        self.assertEqual(r.returncode, 1)
        self.assertIn("does not pass validation", r.stderr)
        self.assertNotIn(" block", r.stdout)
        self.assertEqual(r.stdout, "")

    def test_one_denominator_in_the_fact_lines(self):
        art = self.k.artifact("facts")
        units = {u.n: u for u in self.k.d().map_units()}
        for e in art["map"]:
            if units[e["unit"]].text in ("Grit", "Use"):
                e.update({"class": "structure", "facts": [], "why": "column header"})
        PC.ingest("facts", art, str(self.k.draft))
        conds, _ = self.gate()
        n = len(units)
        # Two header cells and the title are no prose.
        self.assertEqual(conds["fact map covers every unit"].detail, "%d units in the map, %d of them prose" % (n, n - 3))
        self.assertEqual(conds["connective share within dials"].detail,
                         "0 of %d prose units carry no fact, at most 10%% may" % (n - 3))

    def test_piece_length_says_what_it_counts(self):
        r = self.pv("piece", "length", "--piece", "whetstone")
        self.assertIn("pv counts every unit of the body, a quoted block included unless it is a verified quotation "
                      "of the brief; code assets left out", r.stdout)

    def test_the_voice_pack_says_one_thing_about_captions(self):
        r = self.pv("pack", "reader", "--piece", "whetstone", "--draft", self.k.draft, "--for", "voice")
        self.assertNotIn("paragraph of its own", r.stdout)
        self.assertIn("A caption is a unit of the fact map. It gets no voice question", r.stdout)

    def test_the_priority_sentence_says_what_to_do(self):
        text = PK.writer_pack(self.k.piece, self.k.store)
        self.assertNotIn("give up the length you aimed for", text)
        self.assertIn("When voice, facts and length pull against each other in this piece, first ", text)

    def test_no_period_before_a_semicolon(self):
        v = self.k.artifact("voice")
        v["overall"] = {"answer": "cannot tell", "confidence": "low", "reasons": ["The corpus has two passages."],
                        "corpus_gap": "No passage of instructions."}
        for p in v["paragraphs"]:
            p["would_author_write_it"] = "cannot tell"
            p["why"] = "The corpus lacks any instructions to compare."
        v["findings"] = []
        PC.ingest("voice", v, str(self.k.draft))
        for argv in (("findings", "--draft", self.k.draft), ("audit", "status", "--draft", self.k.draft),
                     ("gate", "--draft", self.k.draft)):
            with self.subTest(cmd=argv[0]):
                out = self.pv(*argv).stdout
                self.assertNotIn(".;", out)
                self.assertIn("passages; corpus gap", out) if argv[0] != "gate" else None

    def test_an_echoed_value_is_capped(self):
        b = K.brief()
        b["register"] = "x" * 100000
        self.k.write_brief(b)
        for argv in (("brief", "approve", "--piece", "whetstone", "--quote", "Yes that is the piece I want"),
                     ("brief", "validate", "--piece", "whetstone"), ("gate", "--draft", self.k.draft)):
            with self.subTest(cmd=argv[1]):
                r = self.pv(*argv)
                self.assertLess(max(len(ln) for ln in (r.stdout + r.stderr).splitlines()), 600, argv)


class Agreement(_Base):
    def ext(self, **overall):
        k = self.k
        k.store.dial_set("external.enabled", True)
        k.store.dial_set("external.command", ["true"])
        a = k.external()
        a["overall"].update(overall)
        k.ingest_external(a)

    def test_the_lines_are_flat(self):
        self.ext(answer="no", confidence="high", reasons=["The steps read like a manual."])
        conds, _ = self.gate()
        self.assertEqual(conds["the two voice readers agree"].line(),
                         "FAIL  the two voice readers agree (voice yes with confidence medium, external no with "
                         "confidence high; settle it in the draft or run pv waive external:disagree)")
        r = self.pv("waive", "external:disagree", "--quote", "I read it and it is mine.", "--draft", self.k.draft)
        self.assertEqual(r.returncode, 0, r.stderr)
        conds, _ = self.gate()
        self.assertEqual(conds["the two voice readers agree"].line(),
                         'PASS  the two voice readers agree (waived by the author: voice yes, external no, with the '
                         'words "I read it and it is mine.")')


if __name__ == "__main__":
    unittest.main()
