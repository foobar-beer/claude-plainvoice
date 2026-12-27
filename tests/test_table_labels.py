"""Table cells that label a table, stance routed through the outline and a met ban with no line to point at."""

import json
import re
import unittest

import piecekit as K
from piecekit import run_pv
from plainvoice import piece as PC

SHARE = "connective share within dials"
RUN = "connective run within dials"

STANCE = [{"id": "O1", "claim": "A pull-through sharpener ruins a good knife.",
           "quote": "those pull-through things chew the edge up", "ref": "conversation"}]

# Two tables beside the kit's own. The first has an escaped pipe, a pipe in a code span, a cell holding two
# sentences and an empty first cell. The second has no leading pipes. The last pipe block has no delimiter row.
TABLES = """

| Stone | Note `a|b` |
| --- | --- |
| 1000 \\| coarse | Soak it. Then cut |
|  | Rinse the slurry |
| Fine \\| 6000. Rinse it | Polish |
| `x|y` mark. Wipe it | Dry |

Stone | Note
--- | ---
400 | Repair a chipped edge

| no | header |
| a | b |
"""


class _Base(unittest.TestCase):
    def setUp(self):
        self.k = K.Kit()
        self.k.ingest_all()

    def tearDown(self):
        self.k.close()

    def pv(self, *args):
        return run_pv(*args, env=self.k.env, cwd=self.k.root)

    def unit(self, text):
        return next(u for u in self.k.d().map_units() if u.text == text)

    def entry(self, art, text):
        n = self.unit(text).n
        return next(e for e in art["map"] if e["unit"] == n)

    def rejected(self, art):
        with self.assertRaises(PC.Rejected) as cm:
            PC.ingest("facts", art, str(self.k.draft))
        return "\n".join(cm.exception.problems)

    def gate(self):
        res = PC.evaluate(self.k.piece)
        return {c.name: c for c in res.conds}, res.info

    def structure(self, art, *texts, why="column header"):
        for t in texts:
            self.entry(art, t).update({"class": "structure", "facts": [], "why": why})
        return art


class LabelCells(_Base):
    def test_kit_table(self):
        lc = self.k.d().label_cells()
        self.assertEqual({u.text for u in self.k.d().map_units() if u.n in lc}, {"Grit", "Use", "1000", "6000"})

    def test_header_row_first_column_and_split_rules(self):
        k = self.k
        k.draft.write_text(k.draft.read_text(encoding="utf-8") + TABLES, encoding="utf-8")
        d = k.d()
        lc = d.label_cells()
        got = {(u.line, u.text): u.n in lc for u in d.map_units() if u.kind == "table-cell" and u.line > 11}
        base = k.line_of("| Stone | Note")
        want = {
            (base, "Stone"): True, (base, "Note `a|b`"): True,
            (base + 2, "1000 \\| coarse"): True, (base + 2, "Soak it."): False, (base + 2, "Then cut"): False,
            (base + 3, "Rinse the slurry"): False,
            (base + 4, "Fine \\| 6000."): True, (base + 4, "Rinse it"): True, (base + 4, "Polish"): False,
            (base + 5, "`x|y` mark."): True, (base + 5, "Wipe it"): True, (base + 5, "Dry"): False,
            (base + 7, "Stone"): True, (base + 7, "Note"): True, (base + 9, "400"): True,
            (base + 9, "Repair a chipped edge"): False,
            (base + 11, "no"): True, (base + 11, "header"): False, (base + 12, "a"): True, (base + 12, "b"): False,
        }
        self.assertEqual(got, want)


class StructureClass(_Base):
    def test_a_required_table_can_pass(self):
        # Header cells hold no fact. As connective they fail both dials, as structure they leave the counts.
        k = self.k
        art = k.artifact("facts")
        for t in ("Grit", "Use"):
            self.entry(art, t).update({"class": "connective", "facts": [], "why": "A column header."})
        PC.ingest("facts", art, str(k.draft))
        conds, _ = self.gate()
        n = len(k.d().map_units())
        line = k.line_of("| Grit | Use |")
        a, b = self.unit("Grit").n, self.unit("Use").n
        self.assertFalse(conds[SHARE].ok)
        # The draft's title is no prose unit, so the total leaves it out.
        self.assertEqual(conds[SHARE].detail, "2 of %d prose units carry no fact, at most 10%% may (unit %d line %d, "
                                              "unit %d line %d)" % (n - 1, a, line, b, line))
        self.assertFalse(conds[RUN].ok)
        self.assertEqual(conds[RUN].detail, "2 prose units in a row carry no fact, at most 1 may (unit %d line %d, "
                                            "unit %d line %d)" % (a, line, b, line))
        PC.ingest("facts", self.structure(k.artifact("facts"), "Grit", "Use"), str(k.draft))
        conds, info = self.gate()
        self.assertTrue(conds[SHARE].ok, conds[SHARE].detail)
        # With labels left out, both lines count prose units and the map line says how many there are.
        # Two header cells and the title are no prose.
        self.assertEqual(conds[SHARE].detail, "0 of %d prose units carry no fact, at most 10%% may" % (n - 3))
        self.assertEqual(conds["fact map covers every unit"].detail, "%d units in the map, %d of them prose" % (
            n, n - 3))
        self.assertTrue(conds[RUN].ok, conds[RUN].detail)
        self.assertEqual(conds[RUN].detail, "0 prose units in a row carry no fact, at most 1 may")
        self.assertFalse([x for x in info if "structure" in x])

    def test_structure_leaves_the_total_it_divides_by(self):
        # Three connectives are 3 of 11 prose units (27%) with the label cells counted and 3 of 7 (43%) without
        # them; the title is never counted.
        # Only the smaller total takes the share past the 25% maximum.
        k = self.k
        k.store.dial_set("facts.connective_max_share", 0.25)
        art = self.structure(k.artifact("facts"), "Grit", "Use", "1000", "6000")
        units = k.d().map_units()
        sentences = [u for u in units if u.kind == "sentence"]
        conn = [sentences[0], sentences[2], sentences[3]]
        for u in conn:
            next(e for e in art["map"] if e["unit"] == u.n).update(
                {"class": "connective", "facts": [], "why": "A bridge."})
        PC.ingest("facts", art, str(k.draft))
        conds, _ = self.gate()
        counted = len(units) - 5
        self.assertIn("3 of %d prose units carry no fact, at most 25%% may" % counted, conds[SHARE].detail)
        self.assertEqual(counted, 7)
        self.assertFalse(conds[SHARE].ok)

    def test_structure_runs_do_not_join_connectives(self):
        # A structure cell between two connective units neither counts nor breaks the run of what is counted.
        k = self.k
        art = self.structure(k.artifact("facts"), "Grit", "Use")
        units = [u for u in k.d().map_units() if u.text not in ("Grit", "Use")]
        before = units[units.index(self.unit("1000")) - 1]
        for u in (before, self.unit("1000")):
            next(e for e in art["map"] if e["unit"] == u.n).update(
                {"class": "connective", "facts": [], "why": "A bridge."})
        k.store.dial_set("facts.connective_max_share", 0.25)
        PC.ingest("facts", art, str(k.draft))
        conds, _ = self.gate()
        self.assertFalse(conds[RUN].ok)
        self.assertIn("2 prose units in a row carry no fact", conds[RUN].detail)

    def test_one_unit_reads_in_the_singular(self):
        k = self.k
        art = k.artifact("facts")
        u = next(u for u in k.d().map_units() if u.kind == "sentence")
        next(e for e in art["map"] if e["unit"] == u.n).update({"class": "connective", "facts": [], "why": "A bridge."})
        PC.ingest("facts", art, str(k.draft))
        conds, _ = self.gate()
        self.assertEqual(conds[SHARE].detail, "1 of %d prose units carries no fact, at most 10%% may (unit %d line %d)"
                         % (len(k.d().map_units()) - 1, u.n, u.line))
        self.assertEqual(conds[RUN].detail, "1 prose unit in a row carries no fact, at most 1 may (unit %d line %d)"
                         % (u.n, u.line))
        self.assertTrue(conds[SHARE].ok)
        self.assertTrue(conds[RUN].ok)

    def test_only_on_a_table_cell(self):
        k = self.k
        for text in ("Ten minutes is plenty.", "The blade held at fifteen degrees on the stone"):
            u = self.unit(text)
            art = self.structure(k.artifact("facts"), text)
            self.assertIn("map[%d] (unit %d) is a %s, so it cannot be structure" % (
                [e["unit"] for e in art["map"]].index(u.n), u.n, u.kind), self.rejected(art))

    def test_not_on_a_list_item(self):
        k = self.k
        k.draft.write_text(k.draft.read_text(encoding="utf-8") + "\n- Dry the stone on a rack.\n", encoding="utf-8")
        PC.ingest("check", k.check_json(), str(k.draft))
        art = self.structure(k.artifact("facts"), "Dry the stone on a rack.")
        self.assertEqual(self.unit("Dry the stone on a rack.").kind, "list-item")
        self.assertIn("is a list-item, so it cannot be structure", self.rejected(art))

    def test_a_heading_is_mapped_and_is_a_label_only_when_short(self):
        k = self.k
        h = next(u for u in k.d().doc.units if u.kind == "heading")
        self.assertIn(h.n, [u.n for u in k.d().map_units()])
        art = k.artifact("facts")
        self.assertIn("map is missing unit %d" % h.n,
                      self.rejected(dict(art, map=[e for e in art["map"] if e["unit"] != h.n])))
        # The kit's heading has seven words, one more than a label holds.
        self.assertEqual(h.words, PC.LABEL_MAX_WORDS + 1)
        e = next(e for e in art["map"] if e["unit"] == h.n)
        e.update({"class": "structure", "facts": [], "why": "The title."})
        self.assertIn("is structure, but a label of more than 6 words states something, map it as a unit",
                      self.rejected(art))

    def test_needs_a_short_why_and_no_facts(self):
        k = self.k
        art = self.structure(k.artifact("facts"), "Grit")
        del self.entry(art, "Grit")["why"]
        self.assertIn("is structure, so why must say in a few words what the cell labels", self.rejected(art))
        art = self.structure(k.artifact("facts"), "Grit", why="x" * 201)
        self.assertIn("at most 200 characters", self.rejected(art))
        PC.ingest("facts", self.structure(k.artifact("facts"), "Grit", why="x" * 200), str(k.draft))
        art = self.structure(k.artifact("facts"), "Grit")
        self.entry(art, "Grit")["facts"] = ["F1"]
        self.assertIn("is structure, so it names no facts", self.rejected(art))

    def test_body_cell_is_reported(self):
        k = self.k
        art = self.structure(k.artifact("facts"), "Grit", "Use", "1000", "Restore a dull edge")
        PC.ingest("facts", art, str(k.draft))
        conds, info = self.gate()
        u = self.unit("Restore a dull edge")
        self.assertIn("1 body cell classed as structure (unit %d line %d); a cell outside the header row and the "
                      "first column usually states a fact" % (u.n, u.line), info)
        r = self.pv("gate", "--draft", self.k.draft)
        self.assertIn("1 body cell classed as structure", r.stdout)
        data = json.loads(self.pv("gate", "--draft", self.k.draft, "--json").stdout)
        self.assertTrue([x for x in data["info"] if x.startswith("1 body cell classed as structure")])

    def test_labels_alone_add_no_line(self):
        art = self.structure(self.k.artifact("facts"), "Grit", "Use", "1000", "6000")
        PC.ingest("facts", art, str(self.k.draft))
        _, info = self.gate()
        self.assertFalse([x for x in info if "structure" in x])

    def test_facts_pack_defines_structure(self):
        r = self.pv("pack", "reader", "--piece", "whetstone", "--draft", self.k.draft, "--for", "facts")
        self.assertEqual(r.returncode, 0, r.stderr)
        line = [ln for ln in r.stdout.splitlines() if ln.startswith("- `structure` means ")]
        self.assertEqual(len(line), 1)
        self.assertIn('"Grit"', line[0])
        self.assertIn("`class` is one of six.", r.stdout)
        shape = json.loads(re.findall(r"```json\n(.*?)\n```", r.stdout, re.S)[-1])
        self.assertEqual([(e["unit"], e["class"]) for e in shape["map"]][-1], (self.unit("Grit").n, "structure"))

    def test_facts_example_without_a_table(self):
        k = self.k
        text = k.draft.read_text(encoding="utf-8")
        start = text.index("<!-- A1 -->")
        k.draft.write_text(text[:start] + text[text.index("I soak the stone"):], encoding="utf-8")
        units = [u.n for u in k.d().map_units()]
        self.assertEqual(k.d().label_cells(), set())
        r = self.pv("pack", "reader", "--piece", "whetstone", "--draft", k.draft, "--for", "facts")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("The example below maps unit %d and unit %d of this draft." % (units[0], units[1]), r.stdout)
        shape = json.loads(re.findall(r"```json\n(.*?)\n```", r.stdout, re.S)[-1])
        self.assertEqual([e["unit"] for e in shape["map"]], units[:2])


class StanceInOutline(_Base):
    def rebrief(self, edit):
        b = self.k.piece.brief()
        edit(b)
        b["approval"] = None
        self.k.write_brief(b)
        return b

    def test_outline_routes_a_stance_item(self):
        k = self.k
        b = self.rebrief(lambda b: (b.update(stance=STANCE), b["outline"][0]["facts"].append("O1")))
        errs, warns = PC.validate_brief(b, k.root, k.store)
        self.assertEqual(errs, [])
        self.assertFalse([w for w in warns if "O1" in w])
        PC.approve_brief(k.piece, "Yes, that is the brief.")
        r = self.pv("pack", "writer", "--piece", "whetstone")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout.splitlines()
        i = out.index("  - facts: F1, F2, F3, F4")
        self.assertEqual(out[i + 1], "  - stance: O1 A pull-through sharpener ruins a good knife.")

    def test_unknown_stance_id_and_unrouted_stance(self):
        k = self.k
        b = self.rebrief(lambda b: (b.update(stance=STANCE), b["outline"][0]["facts"].append("O2")))
        errs, warns = PC.validate_brief(b, k.root, k.store)
        self.assertIn("outline S1 names stance item O2, which the brief does not define", errs)
        self.assertIn("stance O1 is in no outline section", warns)
        b["outline"][0]["facts"][-1] = "F9"
        errs, _ = PC.validate_brief(b, k.root, k.store)
        self.assertIn("outline S1 names fact F9, which the brief does not define", errs)


class MetBan(_Base):
    def ban(self):
        b = self.k.piece.brief()
        b["requirements"].append({"id": "Q3", "text": "No brand names of stones", "kind": "ban",
                                  "origin": "author"})
        b["approval"] = None
        self.k.write_brief(b)
        PC.approve_brief(self.k.piece, "Yes, that is the brief.")

    def art(self, rid, met=True, where=()):
        a = self.k.artifact("requirements")
        a["requirements"].append({"id": rid, "met": met, "where": list(where),
                                  "why": "No stone is named by brand anywhere in the draft."})
        return a

    def test_met_ban_needs_no_line(self):
        self.ban()
        PC.ingest("requirements", self.art("Q3"), str(self.k.draft))
        conds, _ = self.gate()
        self.assertTrue(all(c.ok for c in conds.values() if "requirement" in c.name),
                        [(c.name, c.detail) for c in conds.values() if "requirement" in c.name])

    def test_met_content_still_needs_a_line(self):
        a = self.k.artifact("requirements")
        a["requirements"][0]["where"] = []
        with self.assertRaises(PC.Rejected) as cm:
            PC.ingest("requirements", a, str(self.k.draft))
        self.assertIn("requirements[0] (Q1) is met, so where must list the lines that meet it", cm.exception.problems)

    def test_requirements_pack_says_so(self):
        r = self.pv("pack", "reader", "--piece", "whetstone", "--draft", self.k.draft, "--for", "requirements")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("A requirement of kind `ban` is met by what the draft leaves out, so a met ban may have an "
                      "empty `where`.", r.stdout)


if __name__ == "__main__":
    unittest.main()
