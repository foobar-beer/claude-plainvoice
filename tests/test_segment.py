import re
import unittest

from helpers import FIXTURES

from plainvoice.segment import find_span, normalize_ws, segment


def texts(src, kind=None):
    return [u.text for u in segment(src).units if kind is None or u.kind == kind]


def kinds(src):
    return [(u.kind, u.text) for u in segment(src).units]


class Sentences(unittest.TestCase):
    def test_wrapped_lines_join(self):
        src = "This sentence wraps\nonto a second line. And a third\n  line too."
        self.assertEqual(texts(src), ["This sentence wraps onto a second line.", "And a third line too."])
        u = segment(src).units
        self.assertEqual((u[0].line, u[0].end_line, u[1].line, u[1].end_line), (1, 2, 2, 3))

    def test_abbreviations_do_not_split(self):
        for s in ["Dr. Smith met the team.", "We use tools, e.g. linters, every day.",
                  "Compare it with Go, i.e. the language, first.", "It was Rust vs. Go again.",
                  "See Fig. 3 for the layout.", "Read No. 5 first.", "It took approx. ten minutes.",
                  "Mr. and Mrs. Novak came by.", "Smith et al. found the same."]:
            with self.subTest(s=s):
                self.assertEqual(texts(s), [s])

    def test_no_as_a_word_still_splits(self):
        self.assertEqual(texts("No. That is wrong."), ["No.", "That is wrong."])

    def test_initials(self):
        self.assertEqual(texts("We read J. R. R. Tolkien last year."), ["We read J. R. R. Tolkien last year."])
        self.assertEqual(texts("I got an A. Then I left."), ["I got an A.", "Then I left."])

    def test_decimals_versions_files(self):
        s = "Pi is 3.14 and v1.2.3 ships in config.yaml today. Then it ends."
        self.assertEqual(texts(s), ["Pi is 3.14 and v1.2.3 ships in config.yaml today.", "Then it ends."])

    def test_sentence_ending_in_number_splits(self):
        self.assertEqual(texts("It costs 5. Ten people came."), ["It costs 5.", "Ten people came."])

    def test_ellipsis(self):
        self.assertEqual(texts("He waited... then left."), ["He waited... then left."])
        self.assertEqual(texts("He waited... Then he left."), ["He waited...", "Then he left."])
        self.assertEqual(texts("He waited\u2026 then left."), ["He waited\u2026 then left."])

    def test_parenthesized_sentences_belong_to_host(self):
        self.assertEqual(texts("He left (I saw it. It was late.) and came back."),
                         ["He left (I saw it. It was late.) and came back."])
        self.assertEqual(texts("It failed. (The log said so.) Then we fixed it."),
                         ["It failed. (The log said so.)", "Then we fixed it."])
        self.assertEqual(texts("(Optional) Install the plugin. Then run it."),
                         ["(Optional) Install the plugin.", "Then run it."])

    def test_unbalanced_parenthesis_does_not_swallow_splits(self):
        self.assertEqual(texts("Step a) is here. Step b is next."), ["Step a) is here.", "Step b is next."])
        self.assertEqual(texts("A smiley :( appears. Then it goes."), ["A smiley :( appears.", "Then it goes."])

    def test_quotes(self):
        self.assertEqual(texts('She said "Stop. Now." Then she left.'), ['She said "Stop. Now."', "Then she left."])
        self.assertEqual(texts('"Why?" she asked.'), ['"Why?" she asked.'])
        self.assertEqual(texts("She said \u201cStop. Now.\u201d Then she left."),
                         ["She said \u201cStop. Now.\u201d", "Then she left."])

    def test_inline_code_and_urls_do_not_split(self):
        s = "Run `make test. Now` and see https://example.com/a.b.c for more. Then stop."
        self.assertEqual(texts(s), ["Run `make test. Now` and see https://example.com/a.b.c for more.", "Then stop."])

    def test_url_at_end_of_sentence(self):
        self.assertEqual(texts("Read https://example.com/docs. Then ask."), ["Read https://example.com/docs.", "Then ask."])
        self.assertEqual(texts("Mail ops@example.com. Then wait."), ["Mail ops@example.com.", "Then wait."])

    def test_links_keep_their_text(self):
        doc = segment("Read [the guide](https://x.org/a.b). Then ask.")
        self.assertEqual([u.text for u in doc.units], ["Read [the guide](https://x.org/a.b).", "Then ask."])
        self.assertIn("the guide", doc.m(doc.units[0]))
        self.assertNotIn("x.org", doc.m(doc.units[0]))

    def test_emphasis_stays_with_its_sentence(self):
        self.assertEqual(texts("It is **done.** Next we ship."), ["It is **done.**", "Next we ship."])
        self.assertEqual(texts("We wait. **Then** we ship."), ["We wait.", "**Then** we ship."])

    def test_question_and_exclamation(self):
        self.assertEqual(texts("Is it fast? Yes! It is."), ["Is it fast?", "Yes!", "It is."])

    def test_code_span_counts_as_one_word(self):
        u = segment("Run `pv check --json draft.md` now.").units[0]
        self.assertEqual(u.words, 3)

    def test_markup_is_not_counted(self):
        u = segment("It is **very** _fast_ - see [this](https://x.org).").units[0]
        self.assertEqual(u.words, 6)


class Blocks(unittest.TestCase):
    def test_front_matter_is_skipped(self):
        self.assertEqual(texts("---\ntitle: X. Y\ntags: [a]\n---\n\nBody here."), ["Body here."])
        self.assertEqual(texts("+++\ntitle = 'x'\n+++\nBody."), ["Body."])

    def test_dashes_without_closing_are_not_front_matter(self):
        self.assertIn("Body here.", texts("---\n\nBody here."))

    def test_fences(self):
        src = "Before.\n\n```python\nx = 'Not. Prose.'\n```\n\n~~~\nAlso. Code.\n~~~\n\nAfter."
        self.assertEqual(texts(src), ["Before.", "After."])

    def test_unclosed_fence_runs_to_end(self):
        self.assertEqual(texts("Before.\n\n```\ncode. More.\n"), ["Before."])

    def test_longer_fence_closes_only_with_longer(self):
        src = "````\n```\nnot closed. Here.\n```\n````\n\nAfter."
        self.assertEqual(texts(src), ["After."])

    def test_indented_code(self):
        self.assertEqual(texts("Text here.\n\n    code. here.\n    more.\n\nAfter."), ["Text here.", "After."])

    def test_html_comments(self):
        self.assertEqual(texts("A.\n\n<!-- hidden. text. -->\n\nB."), ["A.", "B."])
        self.assertEqual(texts("A <!-- x. Y. --> b. C."), ["A <!-- x. Y. --> b.", "C."])

    def test_headings(self):
        self.assertEqual(kinds("# Title here #\n\nText."), [("heading", "Title here"), ("sentence", "Text.")])
        self.assertEqual(kinds("Setext title\n===\n\nText."), [("heading", "Setext title"), ("sentence", "Text.")])
        self.assertEqual(kinds("Sub title\n---\n\nText."), [("heading", "Sub title"), ("sentence", "Text.")])

    def test_rule_is_not_a_heading(self):
        self.assertEqual(kinds("Text.\n\n---\n\nMore."), [("sentence", "Text."), ("sentence", "More.")])

    def test_lists(self):
        src = "- First item. Two sentences.\n- Second item\n  wraps here.\n1. Numbered one\n2) Numbered two\n- [x] Done task"
        self.assertEqual(kinds(src), [("list-item", "First item."), ("list-item", "Two sentences."),
                                      ("list-item", "Second item wraps here."), ("list-item", "Numbered one"),
                                      ("list-item", "Numbered two"), ("list-item", "Done task")])
        paras = [u.para for u in segment(src).units]
        self.assertEqual(paras[0], paras[1])
        self.assertNotEqual(paras[1], paras[2])

    def test_list_continuation_paragraph(self):
        src = "- Item one.\n\n  More about item one.\n\nBack to prose."
        self.assertEqual(kinds(src), [("list-item", "Item one."), ("list-item", "More about item one."),
                                      ("sentence", "Back to prose.")])

    def test_tables(self):
        src = "| Name | Use |\n|------|:---:|\n| pv | checks. It is fast. |\n| x \\| y | z |"
        self.assertEqual(kinds(src), [("table-cell", "Name"), ("table-cell", "Use"), ("table-cell", "pv"),
                                      ("table-cell", "checks."), ("table-cell", "It is fast."),
                                      ("table-cell", "x \\| y"), ("table-cell", "z")])

    def test_table_without_leading_pipe(self):
        src = "Name | Use\n--- | ---\npv | checks"
        self.assertEqual(texts(src, "table-cell"), ["Name", "Use", "pv", "checks"])

    def test_blockquote(self):
        src = "> Quoted one. Quoted two\n> still quoted.\n\nOurs."
        self.assertEqual(kinds(src), [("blockquote", "Quoted one."), ("blockquote", "Quoted two still quoted."),
                                      ("sentence", "Ours.")])

    def test_caption_and_image(self):
        src = "![A diagram of the build](build.png)\n\n*Figure 1: the build graph.*\n\nFigure 2. Another one."
        self.assertEqual(kinds(src), [("caption", "A diagram of the build"),
                                      ("caption", "*Figure 1: the build graph.*"),
                                      ("caption", "Figure 2. Another one.")])

    def test_code_lead_in(self):
        src = "We install it first. Run this:\n\n```\npip install x\n```"
        self.assertEqual(kinds(src), [("sentence", "We install it first."), ("code-lead-in", "Run this:")])

    def test_a_paragraph_above_code_without_a_colon_stays_a_sentence(self):
        for src in ("The installer needs root.\n\n```\npip install x\n```",
                    "We install it first. Then it runs.\n\n```\npip install x\n```"):
            with self.subTest(src=src):
                self.assertNotIn("code-lead-in", [k for k, _ in kinds(src)])
        self.assertEqual(kinds("Install it with:\n\n```\npip install x\n```"), [("code-lead-in", "Install it with:")])

    def test_html_lines_and_link_definitions(self):
        self.assertEqual(texts("<div align=\"center\">\n\nText.\n\n</div>\n\n[ref]: https://x.org"), ["Text."])

    def test_footnote_definition(self):
        self.assertEqual(texts("Claim here.[^1]\n\n[^1]: The source. Second."),
                         ["Claim here.[^1]", "The source.", "Second."])

    def test_paragraph_numbers_increase(self):
        doc = segment("# H\n\nOne. Two.\n\nThree.\n\n- four")
        self.assertEqual([u.para for u in doc.units], [1, 2, 2, 3, 4])

    def test_crlf(self):
        self.assertEqual(texts("One line.\r\nSecond.\r\n\r\nThird."), ["One line.", "Second.", "Third."])


class Findable(unittest.TestCase):
    """Every unit's text must be findable in the source at its line span."""

    def check_file(self, src):
        lines = src.split("\n")
        doc = segment(src)
        self.assertTrue(doc.units)
        for u in doc.units:
            region = "\n".join(lines[u.line - 1:u.end_line])
            stripped = "\n".join(re.sub(r"^[ \t]*(?:>[ \t]?)*", "", ln) for ln in region.split("\n"))
            ok = u.text in region or normalize_ws(u.text) in normalize_ws(stripped)
            self.assertTrue(ok, (u.n, u.kind, u.text, region))
            self.assertIsNotNone(find_span(src, u.text), u.text)

    def test_fixtures(self):
        for name in ("segment_mixed.md", "bad_draft.md", "clean_draft.md"):
            with self.subTest(name=name):
                self.check_file((FIXTURES / name).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
