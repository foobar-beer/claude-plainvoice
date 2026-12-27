"""Packs: held-out exclusion, what each reader may see and the JSON shape each one states."""

import json
import re
import unittest

import piecekit as K
from piecekit import run_pv
from plainvoice import pack as PK
from plainvoice import piece as PC

HELD = (K.HELD_OWN, K.HELD_MACHINE, K.HELD_FLAG)
DEV = (K.DEV_MACHINE, K.DEV_OWN, K.DEV_FLAG)
CORPUS_LINE = "I keep two stones by the sink"


def norm(text):
    return " ".join(text.split())


class Packs(unittest.TestCase):
    def setUp(self):
        self.k = K.Kit()

    def tearDown(self):
        self.k.close()

    def pack(self, *args):
        r = run_pv("pack", *args, env=self.k.env, cwd=self.k.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def reader(self, for_, *extra):
        return self.pack("reader", "--piece", "whetstone", "--draft", self.k.draft, "--for", for_, *extra)

    def assertNoVoiceMaterial(self, text):
        for t in (CORPUS_LINE,) + HELD + DEV + ("Never call a task a journey.",):
            self.assertNotIn(norm(t), norm(text))
        self.assertNotIn("## Rules", text)
        self.assertNotIn("## Pairs", text)
        self.assertNotIn("## Corpus", text)

    def assertNoPrivate(self, text):
        self.assertNotIn("Synthetic Cook", text)
        self.assertNotIn(str(self.k.voice_dir), text)
        self.assertNotIn(str(self.k.tmp), text)

    def shape(self, text):
        blocks = re.findall(r"```json\n(.*?)\n```", text, re.S)
        self.assertTrue(blocks, "no JSON shape in the pack")
        return json.loads(blocks[-1])

    def assertShapeMatches(self, text, inst):
        shape = self.shape(text)
        art = self.k.artifact(inst)
        self.assertEqual(set(shape), set(art))
        self.assertEqual(shape["draft_sha256"], self.k.d().sha)
        self.assertEqual(shape["instrument"], inst)
        self.assertEqual(set(shape["findings"][0]), {"id", "code", "severity", "line", "excerpt", "message",
                                                     "evidence", "fix", "status"})
        for key in ("map", "requirements", "assets", "paragraphs", "dispositions"):
            if key in shape:
                self.assertTrue(set(art[key][0]) <= set().union(*[set(x) for x in shape[key]]), key)

    def test_heldout_excluded(self):
        text = self.reader("voice", "--exclude-split", "heldout")
        for t in HELD:
            self.assertNotIn(norm(t), norm(text), t)
        for t in DEV:
            self.assertIn(norm(t), norm(text), t)
        self.assertNotIn(self.k.held_pair["id"], text)
        self.assertNotIn(self.k.held_flag["id"], text)
        self.assertNotIn("pair-soak.own.md", text)
        self.assertIn("2 held-out pairs and flags are left out", text)
        self.assertIn("1 corpus file that holds held-out pair text is left out", text)

    def test_heldout_present_without_the_flag(self):
        text = self.reader("voice")
        for t in HELD:
            self.assertIn(norm(t), norm(text), t)

    def test_heldout_excluded_from_writer_when_asked(self):
        text = self.pack("writer", "--piece", "whetstone", "--exclude-split", "heldout")
        for t in HELD:
            self.assertNotIn(norm(t), norm(text), t)

    def test_heldout_guard_refuses_a_leaking_pack(self):
        v = self.k.store.voice()
        v["summary"] = "Plain kitchen talk. " + K.HELD_FLAG
        self.k.store.voice_file.write_text(json.dumps(v), encoding="utf-8")
        r = run_pv("pack", "reader", "--draft", self.k.draft, "--exclude-split", "heldout", env=self.k.env,
                   cwd=self.k.root)
        self.assertEqual(r.returncode, 2)
        self.assertIn("held-out text would remain", r.stderr)
        self.assertEqual(r.stdout, "")

    def test_voice_pack_without_piece(self):
        loose = self.k.root / "reader-doc.md"
        loose.write_text("A line from a test document about stones and knives.\n", encoding="utf-8")
        text = self.pack("reader", "--draft", loose, "--for", "voice", "--exclude-split", "heldout")
        self.assertIn("# Reader pack (voice) for reader-doc.md", text)
        self.assertIn("## pv check output", text)
        self.assertIn("1  A line from a test document", text)

    def test_voice_pack_contents(self):
        text = self.reader("voice")
        for header in ("## Voice summary", "## Rules (", "## Pairs (", "## Flags (", "## Corpus (",
                       "## Metrics of the draft against the voice", "## pv check output",
                       "## Prose paragraphs of the draft", "## Draft with line numbers", "## What to return"):
            self.assertIn(header, text)
        self.assertIn(norm(K.CORPUS_A), norm(text))
        self.assertIn("c001 candidate", text)
        self.assertIn("`dispositions` holds exactly one entry for each check candidate: c001", text)
        self.assertNoPrivate(text)
        self.assertShapeMatches(text, "voice")

    def test_corpus_is_verbatim(self):
        weird = "Line with ``` three backticks inside\nand a second line.\n"
        f = self.k.tmp / "fence.md"
        f.write_text(weird, encoding="utf-8")
        self.k.store.corpus_add(f, "own-hand", "workshop")
        text = self.reader("voice")
        self.assertIn("````text\n" + weird + "````", text)

    def test_external_pack_omits_corpus_by_default(self):
        text = self.reader("external")
        self.assertNotIn(norm(CORPUS_LINE), norm(text))
        self.assertNotIn("## Corpus", text)
        self.assertIn("the corpus is left out of this pack", text)
        self.assertIn("use no tools", text)
        self.assertNoPrivate(text)
        self.assertShapeMatches(text, "external")

    def test_external_pack_with_corpus_when_dialed(self):
        self.k.store.dial_set("external.include_corpus", True)
        text = self.reader("external")
        self.assertIn(norm(CORPUS_LINE), norm(text))

    def test_facts_pack(self):
        text = self.reader("facts")
        self.assertNoVoiceMaterial(text)
        self.assertNoPrivate(text)
        self.assertRegex(text, r"The brief follows as data from brief.json.\n\n````+markdown\n# Sharpening")
        for header in ("## Brief", "\n## Audience\n", "\n## Requirements\n", "\n## Facts\n", "\n## Assets\n",
                       "\n## Outline\n", "## Units", "## Draft with line numbers", "## What to return"):
            self.assertIn(header, text)
        self.assertIn("A 1000 grit stone restores a dull edge in about ten minutes.", text)
        for u in self.k.d().map_units():
            self.assertIn("| %d | %s |" % (u.n, u.kind), text)
            self.assertIn(PC.text_sha(u.text), text)
        self.assertShapeMatches(text, "facts")

    def test_requirements_pack(self):
        text = self.reader("requirements")
        self.assertNoVoiceMaterial(text)
        for needle in ("## Requirements", "Q1 (content) Name the grit", "## Assets", "img/angle.png",
                       "## Outline", "S1 Sharpening", "## Avoid", "Brand names of stones",
                       "Being told a sharp knife is safer", "## Draft with line numbers"):
            self.assertIn(needle, text)
        self.assertNotIn("I soak it ten minutes first or it glazes", text)
        self.assertNotIn("## Facts", text)
        self.assertShapeMatches(text, "requirements")

    def test_cold_pack(self):
        text = self.reader("cold")
        self.assertNoVoiceMaterial(text)
        self.assertNoPrivate(text)
        b = K.brief()
        for needle in (b["publication"], b["audience"]["who"], b["audience"]["insulted_by"][0],
                       b["audience"]["not_for"][0], b["call_to_action"]):
            self.assertIn(needle, text)
        for leak in [f["claim"] for f in b["facts"]] + [f["source"]["quote"] for f in b["facts"]] + [
                b["goal"], b["angle"], b["requirements"][0]["text"], "docs/whetstone-notes.md", "## Facts",
                "## Requirements", "## Outline", "## Units"]:
            self.assertNotIn(leak, text)
        body = text.split("## The draft\n", 1)[1].split("## The draft with line numbers", 1)[0]
        self.assertIn(K.DRAFT.splitlines()[2], body)
        self.assertNotRegex(body, r"\n\s*\d+  # Sharpening")
        self.assertIn("1  # Sharpening a kitchen knife", text)
        self.assertShapeMatches(text, "coldread")

    def test_writer_pack(self):
        text = self.pack("writer", "--piece", "whetstone")
        for header in ("# Writer pack for piece whetstone", "## Voice summary", "## Rules (5)", "## Pairs (2)",
                       "## Flags (2)", "## Corpus (3 files", "## Voice metrics", "## Dials that bind", "## Brief"):
            self.assertIn(header, text)
        self.assertIn(norm(K.CORPUS_B), norm(text))
        self.assertIn("Machine:", text)
        self.assertIn("Why, in the author's words:\n\n```text\nNo journeys.\n```", text)
        self.assertIn('floor.long_dash = "block"', text)
        self.assertIn("I soak it ten minutes first or it glazes and stops cutting.", text)
        self.assertNoPrivate(text)

    def test_facts_pack_defines_the_classes(self):
        text = self.reader("facts")
        for cls, _ in PC.FACT_CLASS_DEFS:
            self.assertEqual(len(re.findall(r"^- `%s` means " % re.escape(cls), text, re.M)), 1, cls)
        self.assertIn("`FACT-OVERSTATED` applies to a unit whose wording is stronger than the claim", text)
        units = self.k.d().map_units()
        shape = self.shape(text)
        labels = self.k.d().label_cells()
        plain = [u.n for u in units if u.n not in labels]
        self.assertEqual([e["unit"] for e in shape["map"]], [plain[0], plain[1], min(labels)])
        self.assertEqual([e["class"] for e in shape["map"]][1:], ["connective", "structure"])
        self.assertIn("The example below maps unit %d and unit %d of this draft, then unit %d as a cell that "
                      "labels a table." % (plain[0], plain[1], min(labels)), text)
        # The heading is a unit of the map like any other, so the example may start on it.
        self.assertEqual(units[0].kind, "heading")
        kinds = {u.n: u.kind for u in self.k.d().doc.units}
        self.assertIn(kinds[shape["map"][0]["unit"]], PC.MAP_UNIT_KINDS)

    def test_writer_pack_states_the_asset_convention(self):
        text = self.pack("writer", "--piece", "whetstone")
        self.assertIn("## How the gate reads assets", text)
        self.assertIn("Mark every asset with an HTML comment holding its id, such as `<!-- A1 -->`, on the line "
                      "directly above the image, table, list or code block it names.", text)
        self.assertIn("The assets of this brief, one per line as id, kind and where it lives:\n\n```text\n"
                      "A1 table in the draft\nA2 screenshot file img/angle.png\n```", text)
        self.assertIn("needs 80 to 600", text)

    def test_packs_say_how_the_check_artifact_is_made(self):
        line = ("The check artifact comes from `pv check <draft> --json > <file>` followed by "
                "`pv audit ingest check <file> --draft <draft>`. A caption is a unit of the fact map. It gets no "
                "voice question, as the paragraph list below says.")
        self.assertIn(line, self.pack("writer", "--piece", "whetstone"))
        self.assertIn(line, self.reader("voice"))
        self.assertNotIn("pv check <draft> --json", self.reader("external"), "the outside reader runs nothing")

    def test_caption_is_a_unit_and_a_paragraph(self):
        from plainvoice.segment import segment
        doc = segment("# T\n\nA sentence here.\n\n![x](a.png)\n\nFigure 1: The angle on the stone.\n\nMore.\n")
        caps = [u for u in doc.units if u.kind == "caption"]
        self.assertEqual(len(caps), 2)
        paras = [u.para for u in doc.units]
        for u in caps:
            self.assertEqual(paras.count(u.para), 1, "a caption is a paragraph of its own")

    def test_voice_pack_states_the_two_fix_forms(self):
        text = self.reader("voice")
        self.assertIn('the finding carries `"delete": true` and `fix` is the empty string. No other form is '
                      "accepted, except for a register finding.", text)
        shape = self.shape(text)
        self.assertEqual((shape["findings"][1]["fix"], shape["findings"][1]["delete"]), ("", True))
        self.assertIn("A `defect` disposition needs a `block` finding", text)
        self.assertIn("A paragraph answered `no` has at least one finding on its lines. It is a `block` when its "
                      "evidence is a rule, flag or pair.", text)

    def test_external_pack_lists_only_evidence_it_can_satisfy(self):
        text = self.reader("external")
        self.assertNotIn("corpus:", text)
        self.assertIn("(a rule id, a pair id or a flag id, since this pack holds no corpus to cite)", text)
        self.k.store.dial_set("external.include_corpus", True)
        text = self.reader("external")
        self.assertIn("`corpus:<file>#<exact quoted words>`", text)

    def test_requirements_pack_states_length_and_count(self):
        text = self.reader("requirements")
        words = self.k.d().doc.word_count()
        self.assertIn("## Length", text)
        self.assertIn("The brief asks for 80 to 600 words. pv counts %d words in the draft" % words, text)

    def test_requirements_pack_states_the_asset_convention(self):
        text = self.reader("requirements")
        self.assertIn("## How an asset is referenced", text)
        self.assertIn("`referenced_at` is the line of the reference pv finds by this convention.", text)
        self.assertIn("Mark every asset with an HTML comment holding its id", text)
        self.assertIn("A fence closes and holds at least one line that is not blank.", text)

    def test_piece_required_for_brief_packs(self):
        for for_ in ("facts", "requirements", "cold"):
            r = run_pv("pack", "reader", "--draft", self.k.draft, "--for", for_, env=self.k.env, cwd=self.k.root)
            self.assertEqual(r.returncode, 2)
            self.assertIn("needs --piece", r.stderr)

    def test_draft_must_belong_to_piece(self):
        other = self.k.root / "other.md"
        other.write_text("Other text.\n")
        r = run_pv("pack", "reader", "--piece", "whetstone", "--draft", other, "--for", "facts", env=self.k.env,
                   cwd=self.k.root)
        self.assertEqual(r.returncode, 2)
        self.assertIn("is not the draft of piece whetstone", r.stderr)

    def test_pack_shapes_ingest_round_trip(self):
        """Artifacts written to the field names a pack states are accepted by ingest."""
        for inst, for_ in (("voice", "voice"), ("facts", "facts"), ("requirements", "requirements"),
                           ("coldread", "cold")):
            text = self.reader(for_)
            shape = self.shape(text)
            art = self.k.artifact(inst)
            self.assertEqual(sorted(shape), sorted(art), inst)
            PC.ingest(inst, art, str(self.k.draft))


if __name__ == "__main__":
    unittest.main()
