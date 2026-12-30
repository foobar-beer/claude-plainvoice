import json
import os
import tempfile
import unittest
from pathlib import Path

from helpers import FIXTURES, L

from plainvoice.voice import PvError, Store, Txn, project_root, resolve_path


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.store = Store(self.dir / "voice")
        self.store.init("Test Voice", summary="Plain and direct. Short on adjectives.")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text, binary=False):
        p = self.dir / name
        if binary:
            p.write_bytes(text)
        else:
            p.write_text(text, encoding="utf-8")
        return p


class Resolution(unittest.TestCase):
    def test_order(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            proj = t / "proj"
            (proj / "sub").mkdir(parents=True)
            (proj / ".git").mkdir()
            env = {"XDG_CONFIG_HOME": str(t / "xdg")}
            self.assertEqual(resolve_path(env, proj / "sub"), t / "xdg" / "plainvoice")
            (proj / ".plainvoice" / "voice").mkdir(parents=True)
            self.assertEqual(resolve_path(env, proj / "sub"), proj / ".plainvoice" / "voice")
            env["PLAINVOICE_HOME"] = str(t / "home")
            self.assertEqual(resolve_path(env, proj / "sub"), t / "home")

    def test_project_dir_env_wins(self):
        self.assertEqual(project_root("/", {"CLAUDE_PROJECT_DIR": "/x/y"}), Path("/x/y"))


class InitAndValidate(Base):
    def test_init_creates_a_valid_store(self):
        errors, _ = self.store.validate()
        self.assertEqual(errors, [])
        for name in ("voice.json", "corpus/index.json", "pairs.jsonl", "flags.jsonl", "rules.json", "dials.json"):
            self.assertTrue((self.store.path / name).exists(), name)
        self.assertTrue(any(r["id"] == "r-floor-long-dash" for r in self.store.rules()))

    def test_init_twice_is_refused(self):
        with self.assertRaises(PvError):
            self.store.init("Again")

    def test_validation_finds_problems(self):
        idx = [{"file": "missing.md", "provenance": "machine", "register": "x", "date": "d", "confirmed": True}]
        (self.store.corpus_dir / "index.json").write_text(json.dumps(idx))
        self.store.flags_file.write_text(json.dumps({"id": "f0001", "text": "x", "comment": "", "labels": [],
                                                     "rule_ids": ["r-nope"], "source": "s", "date": "d",
                                                     "split": "elsewhere", "fidelity": "verbatim",
                                                     "capture": {}}) + "\n")
        errors, _ = self.store.validate()
        text = "\n".join(errors)
        for needle in ("missing.md is missing", "provenance must be", "unknown rule r-nope",
                       "split must be", "capture.at"):
            self.assertIn(needle, text)


class Atomic(Base):
    def test_invalid_mutation_is_rolled_back(self):
        before = self.store.rules_file.read_bytes()
        with self.assertRaises(PvError):
            with Txn(self.store) as t:
                t.write(self.store.rules_file, b'[{"id": "bad id"}]')
        self.assertEqual(self.store.rules_file.read_bytes(), before)

    def test_new_file_is_removed_on_rollback(self):
        target = self.store.corpus_dir / "new.md"
        with self.assertRaises(PvError):
            with Txn(self.store) as t:
                t.write(target, b"text")
                t.write(self.store.voice_file, b"{}")
        self.assertFalse(target.exists())
        self.assertEqual(self.store.validate()[0], [])

    def test_exception_inside_rolls_back(self):
        before = self.store.voice_file.read_bytes()
        with self.assertRaises(RuntimeError):
            with Txn(self.store) as t:
                t.write(self.store.voice_file, b"{}")
                raise RuntimeError("boom")
        self.assertEqual(self.store.voice_file.read_bytes(), before)

    def test_no_temp_files_left(self):
        self.store.rule_add({"id": "r-x", "title": "X", "statement": "Say x."})
        leftovers = [p for p in self.store.path.rglob("*.tmp")]
        self.assertEqual(leftovers, [])


class Corpus(Base):
    def test_any_extension_byte_exact(self):
        for name, data in (("a.txt", b"Line one.\r\nLine two.  \n"), ("b.org", b"* heading\n"),
                           ("noext", b"plain\n\n\n")):
            p = self.write(name, data, binary=True)
            stored, added = self.store.corpus_add(p, "own-hand", "general")
            self.assertTrue(added)
            self.assertEqual((self.store.corpus_dir / stored).read_bytes(), data)
        self.assertEqual(self.store.validate()[0], [])

    def test_machine_text_is_refused(self):
        p = self.write("m.md", "Generated text.")
        with self.assertRaises(PvError):
            self.store.corpus_add(p, "machine", "general")

    def test_same_bytes_are_not_added_twice(self):
        p = self.write("a.md", "Same text.")
        self.store.corpus_add(p, "own-hand", "general")
        q = self.write("b.md", "Same text.")
        name, added = self.store.corpus_add(q, "own-hand", "general")
        self.assertEqual((name, added), ("a.md", False))

    def test_name_clash_gets_a_suffix(self):
        self.store.corpus_add(self.write("a.md", "One."), "own-hand", "general")
        (self.dir / "sub").mkdir()
        name, _ = self.store.corpus_add(self.write("sub/a.md", "Two."), "own-hand", "general")
        self.assertEqual(name, "a-2.md")


class Rules(Base):
    def test_add_update_and_refusals(self):
        r = self.store.rule_add({"id": "r-no-very", "title": "No very", "statement": "Cut very.",
                                 "patterns": [{"regex": "\\bvery\\b", "flags": "i"}]})
        self.assertEqual(r["id"], "r-no-very")
        with self.assertRaises(PvError):
            self.store.rule_add({"id": "r-no-very", "title": "Again", "statement": "Again."})
        with self.assertRaises(PvError):
            self.store.rule_add({"id": "r-bad", "title": "Bad", "statement": "Bad.", "patterns": [{"regex": "("}]})
        with self.assertRaises(PvError):
            self.store.rule_add({"id": "r-dash", "title": "Dash", "statement": "Dash.", "detector": "F-DASH",
                                 "severity": "warn"})
        u = self.store.rule_update("r-no-very", {"severity": "block"}, [{"regex": "\\breally\\b", "flags": "i"}],
                                   add_bad=["It is very fast."], add_good=["It is fast."])
        self.assertEqual(u["severity"], "block")
        self.assertEqual(len(u["patterns"]), 2)
        self.assertEqual((u["examples_bad"], u["examples_good"]), (["It is very fast."], ["It is fast."]))
        with self.assertRaises(PvError):
            self.store.rule_update("r-missing", {})


class Dials(Base):
    def test_get_set_and_floor(self):
        self.assertEqual(self.store.dial_get("rhythm.short_words"), 8)
        self.store.dial_set("rhythm.short_words", 6)
        self.assertEqual(self.store.dial_get("rhythm.short_words"), 6)
        self.store.dial_set("floor.spelling", "us")
        self.assertEqual(self.store.dials()["floor"]["spelling"], "us")
        for key, value in (("floor.long_dash", "warn"), ("floor.attribution", "off"),
                           ("rhythm.short_words", "many"), ("floor.spelling", "fr")):
            with self.subTest(key=key):
                with self.assertRaises(PvError):
                    self.store.dial_set(key, value)
        with self.assertRaises(PvError):
            self.store.dial_set("rhythm.nope", 1)
        with self.assertRaises(PvError):
            self.store.dial_set("rhythm", 1)
        self.assertEqual(self.store.validate()[0], [])
        self.assertEqual(self.store.dial_get("floor.long_dash"), "block")

    def test_a_phrase_the_author_approved_is_not_reported(self):
        from plainvoice import check as C
        text = ("With that in mind, I moved the stones to the shelf above the sink last spring.\n\n"
                "Moreover, the coarse stone is a game changer with the old jig that I built years ago.\n")

        def codes():
            return sorted(f["code"] for f in C.check_text(text, dials=self.store.dials()).findings
                          if f["code"].startswith("L-"))
        self.assertEqual(codes(), ["L-MACHINE", "L-META", "L-SIGNPOST"])
        self.assertEqual(self.store.dial_list_change("lexicon.own_phrases", "With  that in mind,"),
                         ["With that in mind,"])
        self.store.dial_list_change("lexicon.own_phrases", "game changer")
        self.assertEqual(self.store.dial_list_change("lexicon.own_phrases", "GAME changer"),
                         ["With that in mind,", "game changer"])
        self.assertEqual(codes(), ["L-SIGNPOST"])
        self.assertEqual(self.store.dial_list_change("lexicon.own_phrases", "game changer", remove=True),
                         ["With that in mind,"])
        self.assertEqual(codes(), ["L-MACHINE", "L-SIGNPOST"])
        for key, entry, remove in (("lexicon.own_phrases", "nope", True), ("floor.spelling", "us", False),
                                   ("lexicon.own_phrases", "  ", False)):
            with self.subTest(key=key, entry=entry):
                with self.assertRaises(PvError):
                    self.store.dial_list_change(key, entry, remove=remove)
        with self.assertRaises(PvError):
            self.store.dial_set("lexicon.own_phrases", ["ok", 5])
        self.assertEqual(self.store.validate()[0], [])


class Teach(Base):
    def test_split_alternates_per_label_first_is_heldout(self):
        splits = []
        for i, label in enumerate(["run", "run", "anim", "run", "anim", "run"]):
            it = self.store.teach_add("Line %d here." % i, labels=[label])
            splits.append((label, it["split"]))
        self.assertEqual(splits, [("run", "heldout"), ("run", "dev"), ("anim", "heldout"), ("run", "heldout"),
                                  ("anim", "dev"), ("run", "dev")])

    def test_ids_and_kinds(self):
        a = self.store.teach_add("A flagged line.")
        b = self.store.teach_add("A machine line.", rewrite="The author's line.", comment="why")
        c = self.store.teach_add("Another flagged line.")
        self.assertEqual((a["id"], b["id"], c["id"]), ("f0001", "p0001", "f0002"))
        self.assertEqual(b["own"], "The author's line.")

    def test_capture_with_draft_uses_character_overlap(self):
        draft = self.write("draft.md", L + "\n\nIt works. It scales. It ships.\n")
        hit = self.store.teach_add("It scales.", draft=draft, labels=["run"])
        self.assertTrue(hit["capture"]["check_caught"])
        self.assertIn("R-RUN3", hit["capture"]["check_codes"])
        self.assertEqual(hit["capture"]["mode"], "draft")
        miss = self.store.teach_add(L, draft=draft, labels=["clean"])
        self.assertFalse(miss["capture"]["check_caught"], miss["capture"])
        self.assertFalse(miss["capture"]["audit_seen"])
        self.assertFalse(miss["capture"]["audit_caught"])

    def test_capture_without_draft_checks_the_line_alone(self):
        it = self.store.teach_add("Reordering them changes nothing.")
        self.assertTrue(it["capture"]["check_caught"])
        self.assertIn("R-BUTTON", it["capture"]["check_codes"])
        self.assertNotIn("R-ONELINE", it["capture"]["check_codes"])
        self.assertEqual(it["capture"]["mode"], "isolated")

    def test_text_missing_from_draft_falls_back(self):
        draft = self.write("draft.md", L + "\n")
        it = self.store.teach_add("Not in the draft at all.", draft=draft)
        self.assertTrue(it["capture"]["mode"].startswith("isolated"))

    def test_link_and_unknown_rule(self):
        it = self.store.teach_add("A flagged line.")
        with self.assertRaises(PvError):
            self.store.teach_add("x", rule_ids=["r-nope"])
        self.store.teach_link(it["id"], ["r-short-run"])
        self.assertEqual(self.store.flags()[0]["rule_ids"], ["r-short-run"])
        self.assertEqual(self.store.flags()[0]["capture"], it["capture"])
        with self.assertRaises(PvError):
            self.store.teach_link("f0099", ["r-short-run"])


class Import(Base):
    def test_import_source_and_idempotence(self):
        src = FIXTURES / "voice_source_synth"
        r = self.store.import_source(src)
        self.assertEqual((r["corpus"], r["pairs"], r["flags"], r["rules"]), (3, 2, 3, 2))
        self.assertTrue(any("orphan" in w for w in r["warnings"]))
        files = {e["file"]: e for e in self.store.index()}
        self.assertEqual(files["morning.md"]["provenance"], "own-hand")
        self.assertEqual(files["pair-intro.own.md"]["provenance"], "own-rewrite")
        self.assertEqual((self.store.corpus_dir / "morning.md").read_bytes(),
                         (src / "own-hand" / "morning.md").read_bytes())
        flags = self.store.flags()
        self.assertEqual([f["fidelity"] for f in flags], ["verbatim", "paraphrased", "verbatim"])
        self.assertEqual([f["split"] for f in flags], ["heldout", "heldout", "dev"])
        self.assertTrue(all("capture" in f and f["capture"]["mode"] == "import" for f in flags))
        stated = [x for x in self.store.rules() if x["origin"] == "author"]
        self.assertEqual(len(stated), 2)
        self.assertEqual(stated[1]["severity"], "warn")
        self.assertEqual(self.store.validate()[0], [])
        again = self.store.import_source(src)
        self.assertEqual((again["corpus"], again["pairs"], again["flags"], again["rules"]), (0, 0, 0, 0))
        self.assertGreater(again["skipped"], 0)

    def test_folders_under_own_hand_are_read_and_a_readme_is_named(self):
        src = self.dir / "src"
        (src / "own-hand" / "posts").mkdir(parents=True)
        (src / "own-hand" / "top.md").write_text("# Top\n\nI keep two stones by the sink.\n", encoding="utf-8")
        (src / "own-hand" / "posts" / "deep.md").write_text(
            "# Deep\n\n<p>This paragraph sits in a raw tag.</p>\n\nA plain line that pv reads.\n", encoding="utf-8")
        (src / "own-hand" / "posts" / "README.md").write_text("# Index\n\nA list of posts.\n", encoding="utf-8")
        r = self.store.import_source(src)
        self.assertEqual(r["corpus"], 2)
        entries = {e["file"]: e for e in self.store.index()}
        self.assertEqual(sorted(entries), ["deep.md", "top.md"])
        self.assertEqual(entries["deep.md"]["note"], "imported from own-hand/posts/deep.md")
        self.assertEqual(len(r["warnings"]), 2, r["warnings"])
        self.assertIn("own-hand/posts/README.md is a README and was not imported", r["warnings"][0])
        self.assertIn("own-hand/posts/deep.md holds 7 words inside 1 HTML block (the first on line 3)",
                      r["warnings"][1])
        self.assertEqual(self.store.import_source(src)["corpus"], 0)

    def test_missing_directory(self):
        with self.assertRaises(PvError):
            self.store.import_source(self.dir / "nope")


class Metrics(Base):
    def test_metrics_file_and_staleness(self):
        self.store.corpus_add(self.write("a.md", L + " It broke."), "own-hand", "general")
        m = self.store.compute_metrics()
        self.assertEqual(m["metrics"]["n_sentences"], 2)
        self.assertEqual(m["corpus_sha"], self.store.corpus_sha())
        self.assertEqual(self.store.validate()[1], [])
        self.store.corpus_add(self.write("b.md", "More text here."), "own-hand", "general")
        self.assertTrue(any("stale" in w for w in self.store.validate()[1]))

    def test_unconfirmed_entries_do_not_count(self):
        self.store.corpus_add(self.write("a.md", L), "own-hand", "general", confirmed=False)
        self.assertEqual(self.store.compute_metrics()["metrics"]["n_sentences"], 0)


if __name__ == "__main__":
    unittest.main()
