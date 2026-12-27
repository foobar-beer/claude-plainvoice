"""Corpus-aware severity, the eval sections built on it, metric sentences and P-ANIM.

Every voice here is synthetic. The corpus texts are written for these tests
and say nothing about any real author.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import L, L2, ROOT

from plainvoice import evalx
from plainvoice.check import check_text, check_with_voice, explain
from plainvoice.detect import metric_sentences, overt_relatives
from plainvoice.metrics import compute_text
from plainvoice.segment import segment
from plainvoice.voice import PvError, Store, cache_dir

# Plain sentences with no lexicon phrase, triple or other finding, used to
# grow a corpus past the 60 sentences a measured rate needs.
PLAIN = [
    "I fixed the boiler on a Saturday morning after the second cold shower of the week.",
    "My brother lent me his torch and a set of hex keys that did not quite fit.",
    "The pilot light went out twice before I found the draught from the cellar door.",
    "We taped the gap with the grey tape my father kept in the drawer by the sink.",
    "By noon the radiators were warm again and the cat had moved back to the hallway.",
    "I wrote the part number on the back of an envelope that I still keep in my wallet.",
]


def plain_paragraphs(n):
    return "\n\n".join(" ".join(PLAIN[(i + k) % len(PLAIN)] for k in range(3)) for i in range(n))


def severities(res, code):
    return [f["severity"] for f in res.findings if f["code"] == code]


class Voice(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.store = Store(self.dir / "voice")
        self.store.init("Synthetic Voice", summary="Plain workshop notes.")

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, name, text):
        p = self.dir / name
        p.write_text(text, encoding="utf-8")
        self.store.corpus_add(p, "own-hand", "notes")


class LexiconHabits(Voice):
    CORPUS = ("At its core the boiler is a box that heats water, which I only learned the hard way.\n\n"
              "Moreover, the manual was wrong about the valve. At its core the fix took ten minutes.\n")
    DRAFT = ("At its core, the release is a list of small fixes we made in March for the parser. "
             "Moreover, the team will leverage the new cache to make the second run faster.\n")

    def test_without_a_voice_the_phrases_warn(self):
        res = check_text(self.DRAFT)
        self.assertEqual(severities(res, "L-MACHINE"), ["warn", "warn"])
        self.assertEqual(severities(res, "L-SIGNPOST"), ["warn"])

    def test_a_phrase_the_author_uses_is_a_candidate_that_says_how_often(self):
        self.add("boiler.md", self.CORPUS)
        res = check_with_voice(self.DRAFT, self.store)
        by_code = [(f["code"], f["severity"], f["message"]) for f in res.findings
                   if f["code"] in ("L-MACHINE", "L-SIGNPOST")]
        core = [x for x in by_code if "At its core" in x[2]][0]
        self.assertEqual(core[1], "candidate")
        self.assertIn("the author uses this 2 times in the corpus", core[2])
        moreover = [x for x in by_code if x[0] == "L-SIGNPOST"][0]
        self.assertEqual(moreover[1], "candidate")
        self.assertIn("1 time in the corpus", moreover[2])
        leverage = [x for x in by_code if "leverage" in x[2]][0]
        self.assertEqual(leverage[1], "warn")

    def test_another_form_of_the_same_entry_counts_as_the_habit(self):
        self.add("tools.md", "I keep leveraging the old jig because it holds the board square while the glue sets.\n")
        res = check_with_voice("The team will leverage the new cache to make the second run faster.\n", self.store)
        self.assertEqual(severities(res, "L-MACHINE"), ["candidate"])

    def test_an_unconfirmed_file_is_no_habit(self):
        p = self.dir / "maybe.md"
        p.write_text(self.CORPUS, encoding="utf-8")
        self.store.corpus_add(p, "own-hand", "notes", confirmed=False)
        self.assertEqual(severities(check_with_voice(self.DRAFT, self.store), "L-SIGNPOST"), ["warn"])

    def test_a_rule_the_author_bound_is_never_lowered(self):
        self.add("boiler.md", self.CORPUS)
        self.store.rule_add({"id": "r-no-signposts", "title": "No signposts", "statement": "No signpost openers.", "kind": "ban",
                             "severity": "warn", "scope": "sentence", "patterns": [], "detector": "L-SIGNPOST"})
        res = check_with_voice(self.DRAFT, self.store)
        self.assertEqual(severities(res, "L-SIGNPOST"), ["warn"])

    def test_an_author_block_dial_is_never_lowered(self):
        self.add("boiler.md", self.CORPUS)
        self.store.dial_set("lexicon.machine_words", "block")
        self.store.dial_set("lexicon.signposts", "block")
        res = check_with_voice(self.DRAFT, self.store)
        self.assertEqual(set(severities(res, "L-MACHINE")), {"block"})
        self.assertEqual(severities(res, "L-SIGNPOST"), ["block"])

    def test_habits_false_turns_it_off(self):
        self.add("boiler.md", self.CORPUS)
        res = check_with_voice(self.DRAFT, self.store, habits=False)
        self.assertEqual(severities(res, "L-SIGNPOST"), ["warn"])


TRIADS = ("We packed the tent, the stove and the maps before dawn on the first day of the trip. "
          "On the ridge we met wind, sleet and a lost dog that followed us down to the hut.")


class TriadRate(Voice):
    def test_no_voice_never_warns(self):
        text = " ".join([TRIADS] * 3)
        sev = severities(check_text(text), "L-TRIAD")
        self.assertTrue(sev)
        self.assertEqual(set(sev), {"candidate"})

    def test_small_corpus_stays_candidate(self):
        self.add("short.md", "I went out to the shed. The roof leaked again.\n")
        sev = severities(check_with_voice(" ".join([TRIADS] * 3), self.store), "L-TRIAD")
        self.assertTrue(sev)
        self.assertEqual(set(sev), {"candidate"})
        msgs = [f["message"] for f in check_with_voice(TRIADS * 3, self.store).findings if f["code"] == "L-TRIAD"]
        self.assertTrue(any("too small" in m for m in msgs))

    def test_draft_far_above_a_measured_voice_warns(self):
        self.add("plain.md", plain_paragraphs(24))
        self.assertGreaterEqual(self.store.habit_profile()["sentences"], 60)
        self.assertEqual(self.store.habit_profile()["triads"], 0)
        res = check_with_voice(TRIADS, self.store)
        self.assertEqual(severities(res, "L-TRIAD"), ["warn", "warn"])
        self.assertIn("against 0.0 in the voice", [f for f in res.findings if f["code"] == "L-TRIAD"][0]["message"])

    def test_draft_near_the_voice_rate_is_not_a_warn(self):
        self.add("plain.md", plain_paragraphs(24))
        self.add("trip.md", "\n\n".join([TRIADS] * 8))
        prof = self.store.habit_profile()
        draft = TRIADS + " " + " ".join(PLAIN * 2)
        rate = 2 * 1000.0 / segment(draft).word_count()
        self.assertLess(rate, 1.5 * prof["triads"] * 1000.0 / prof["words"])
        self.assertNotIn("warn", severities(check_with_voice(draft, self.store), "L-TRIAD"))


SO_PARA = ("So we drove to the coast early that morning. The road was empty, so we stopped for coffee. "
           "So the plan changed again after lunch.")


RUN_PARA = ("We drove down to the coast early that morning because the forecast looked good. The road was "
            "empty. We stopped twice.")


class GenericCodeRate(Voice):
    # R-RUN2 is a warn by default and is not exempt, so it shows how habits treat a generic warn.
    def test_on_a_small_corpus_other_warns_stay_warns(self):
        self.assertEqual(severities(check_text(RUN_PARA), "R-RUN2"), ["warn"])
        self.add("coast.md", RUN_PARA + "\n")
        res = check_with_voice(RUN_PARA, self.store)
        self.assertEqual(severities(res, "R-RUN2"), ["warn"])

    def test_on_a_large_corpus_a_habit_drops_to_candidate(self):
        self.add("plain.md", plain_paragraphs(30) + "\n\n" + RUN_PARA + "\n")
        res = check_with_voice(RUN_PARA, self.store)
        self.assertEqual(severities(res, "R-RUN2"), ["candidate"])
        self.assertIn("the author's corpus has this 1 time", res.findings[[f["code"] for f in res.findings]
                                                                         .index("R-RUN2")]["message"])

    def test_on_a_large_corpus_only_a_draft_far_above_the_rate_warns(self):
        self.add("plain.md", plain_paragraphs(30) + "\n\n" + RUN_PARA + "\n")
        dense = "\n\n".join([RUN_PARA] * 3)
        self.assertEqual(set(severities(check_with_voice(dense, self.store), "R-RUN2")), {"warn"})
        # One instance of the habit is never above the author's rate, however short the draft.
        self.assertEqual(severities(check_with_voice(RUN_PARA, self.store), "R-RUN2"), ["candidate"])

    def test_an_author_severity_override_is_left_alone(self):
        self.add("plain.md", plain_paragraphs(30) + "\n\n" + RUN_PARA + "\n")
        self.store.dial_set("severity.R-RUN2", "warn")
        self.assertEqual(severities(check_with_voice(RUN_PARA, self.store), "R-RUN2"), ["warn"])

    def test_rather_than_allowance_follows_the_author(self):
        text = (L + " We chose files rather than a database. " + L2 + " The cache sits on disk rather than "
                "in memory. " + L + " We log rather than alert.")
        self.assertIn("block", severities(check_text(text), "C-RATHER"))
        self.add("habit.md", " ".join("I walk rather than drive, every time." for _ in range(20)) + "\n")
        self.assertEqual(set(severities(check_with_voice(text, self.store), "C-RATHER")), {"candidate"})

    def test_explain_names_the_habit_rule(self):
        self.assertIn("corpus", explain("R-SOCHAIN"))
        self.assertNotIn("drops to candidate", explain("F-DASH"))


class Cache(Voice):
    def test_profile_is_cached_on_disk_and_follows_the_corpus(self):
        self.add("boiler.md", LexiconHabits.CORPUS)
        first = self.store.habit_profile()
        files = list(cache_dir().glob("habits-*/*.json"))
        self.assertTrue(files)
        again = subprocess.run([sys.executable, "-c",
                                "import sys; sys.path.insert(0, %r); from plainvoice.voice import Store; "
                                "print(Store(%r).habit_profile()['words'])" % (str(ROOT / "lib"), str(self.store.path))],
                               capture_output=True, text=True, env=dict(os.environ))
        self.assertEqual(again.stdout.strip(), str(first["words"]))
        self.add("more.md", "I bought a new valve on Monday.\n")
        self.assertGreater(self.store.habit_profile()["words"], first["words"])

    def test_leave_out_by_file_or_by_text(self):
        self.add("a.md", "Moreover, the shed roof leaked in March.\n")
        self.add("b.md", "I fixed the shed roof in April with two sheets of tin.\n")
        self.assertEqual(self.store.habit_profile()["files"], 2)
        self.assertEqual(self.store.habit_profile(leave_out="a.md")["files"], 1)
        self.assertEqual(self.store.habit_profile(leave_out="the shed roof leaked")["files"], 1)
        self.assertIsNone(self.store.habit_profile(leave_out="the shed roof"))


class EvalSections(Voice):
    def test_section_3_lists_warns_and_judges_a_file_by_the_others(self):
        self.add("a.md", "Moreover, the shed roof leaked again in March after the storm.\n")
        self.add("b.md", "I fixed the shed roof in April with two sheets of tin.\n")
        fa = evalx.false_alarms(self.store)
        self.assertEqual([(w["file"], w["line"], w["code"]) for w in fa["warns"]], [("a.md", 1, "L-SIGNPOST")])
        self.assertTrue(fa["warns"][0]["excerpt"].startswith("Moreover"))
        out = evalx.render(evalx.report(self.store))
        self.assertIn('a.md L1 L-SIGNPOST "Moreover', out)
        self.assertIn("habits of the rest of the corpus, its own file included", out)
        self.add("c.md", "Moreover, the gutter on the north side needs a new bracket before the winter comes.\n")
        fa = evalx.false_alarms(self.store)
        self.assertEqual(fa["warns"], [])

    def test_section_3_judges_a_paragraph_by_the_rest_of_its_own_file(self):
        self.add("a.md", "Moreover, the shed roof leaked again in March after the storm.\n\n"
                         "I fixed it in April with two sheets of tin and a box of screws.\n\n"
                         "Moreover, the gutter on the north side needs a new bracket before winter.\n\n"
                         "Moreover, the fence leans toward the road after the last gale.\n")
        self.add("b.md", "I bought the tin from the yard on the edge of town on a Saturday.\n")
        fa = evalx.false_alarms(self.store)
        self.assertEqual([w for w in fa["warns"] if w["code"] == "L-SIGNPOST"], [])
        self.assertEqual(self.store.habit_profile(leave_para=("a.md", 1))["phrases"]["L-SIGNPOST"],
                         {"moreover": 2})

    def test_a_phrase_used_once_in_the_corpus_is_still_listed(self):
        self.add("a.md", "Moreover, the shed roof leaked again in March after the storm.\n\n"
                         "I fixed it in April with two sheets of tin and a box of screws.\n")
        self.add("b.md", "I bought the tin from the yard on the edge of town on a Saturday.\n")
        fa = evalx.false_alarms(self.store)
        self.assertEqual([(w["file"], w["line"]) for w in fa["warns"] if w["code"] == "L-SIGNPOST"], [("a.md", 1)])

    def test_section_2_puts_the_strict_figure_first(self):
        self.store.teach_add("Moreover, it ships.", labels=["signpost"])
        out = evalx.render(evalx.report(self.store))
        line = [x for x in out.splitlines() if "recall" in x][0]
        self.assertLess(line.index("block or warn"), line.index("beyond R-SHORT"))
        self.assertLess(line.index("beyond R-SHORT"), line.index("any severity"))
        self.assertIn("flagged lines are often fragments, so R-SHORT on a fragment proves nothing", out)

    def test_section_4_compares_rates_not_raw_counts(self):
        own = ("I rebuilt the gate on a wet Sunday, which took longer than I had hoped because the old hinge "
               "had rusted into the post and needed a hacksaw, two coffees and a call to my uncle. "
               "He said the post would outlast the gate and he turned out to be right about that one. The gate now "
               "swings without a sound when the wind comes off the field. "
               "The new latch came from the hardware store in town and I chose brass rather than steel for it.")
        machine = "Moreover, the gate is fixed."
        self.store.teach_add(machine, rewrite=own, labels=["signpost"])
        pd = evalx.pair_direction(self.store, [i for i in self.store.items() if i["_kind"] == "pair"])
        p = pd["pairs"][0]
        self.assertGreater(p["own"]["words"], p["machine"]["words"])
        self.assertGreaterEqual(p["machine"]["block_warn"], 1)
        self.assertEqual(p["own"]["block_warn"], 0)
        self.assertGreater(p["own"]["candidates"], 0)
        self.assertGreater(p["diff"], 0)
        self.assertEqual(pd["machine_worse"], 1)
        out = evalx.render(evalx.report(self.store))
        self.assertIn("block and warn findings per 100 words", out)
        self.assertIn("candidates per 100 words, machine", out)


class MetricSentences(unittest.TestCase):
    TEXT = ("Intro line here, with a few words.\n\n"
            '- "I wrote this down on a Tuesday. It still holds."\n'
            '- "Nobody reads the second page."\n'
            "- a fragment with no stop\n\n"
            "> A quoted thought that ends well.\n"
            "> And a second one!\n")

    def test_punctuated_list_items_and_quotes_count(self):
        ss = metric_sentences(segment(self.TEXT))
        self.assertEqual([u.text for u in ss], [
            "Intro line here, with a few words.", "I wrote this down on a Tuesday.", "It still holds.",
            '"Nobody reads the second page."', "A quoted thought that ends well.", "And a second one!"])
        m = compute_text(self.TEXT)
        self.assertEqual(m["n_sentences"], 6)
        self.assertEqual(m["n_words"], 7 + 7 + 3 + 5 + 6 + 4)

    def test_a_list_of_quotes_is_measured_as_sentences(self):
        items = "\n".join('- "We met at the station at nine. The train was late again. Nobody minded."'
                          for _ in range(10))
        m = compute_text(items + "\n")
        self.assertEqual(m["n_sentences"], 30)

    def test_unpunctuated_list_items_stay_out(self):
        self.assertEqual(compute_text("- milk\n- bread\n- a bag of apples\n")["n_sentences"], 0)

    def test_one_block_continues_its_run(self):
        m = compute_text('- "It rained. We stayed in. The fire went out."\n')
        self.assertEqual(m["n_sentences"], 3)
        self.assertEqual(m["max_short_run"], 3)


class OvertRelatives(unittest.TestCase):
    NOUN_THAT_VERB = ["We wrote tests that assert against it.", "Anything that runs twice gets a cache.",
                      "The code that will ship tomorrow is ready.", "I keep notes that never leave my desk.",
                      "A test that fails is worth reading."]
    NOUN_THAT_SUBJECT_VERB = ["It is a problem that I run into every week.", "The scripts that we kept still work.",
                              "The bug that the parser found was old.", "The one tool that I trust is make.",
                              "The work that we did held up."]
    NOT_RELATIVE = ["I found out that the build failed.", "That build broke.", "We fixed that build last week.",
                    "We cached it so that the run is fast.", "It means that the tests passed.",
                    "The problem is that we never measured it.", "Now that the cache works, we can ship.",
                    "I think that it works.", "He said that we should wait.", "The fact that we shipped surprised them.",
                    "She realized that the cache was cold.", "On that day we shipped.", "Make sure that the tests run.",
                    "It was so slow that we gave up.", "It was such a mess that we left.", "I like that build.",
                    "We knew that.", "Tests show that caching helps.", "After all that work we rested."]

    def test_noun_that_verb(self):
        for t in self.NOUN_THAT_VERB:
            self.assertEqual(overt_relatives(t), 1, t)

    def test_noun_that_subject_verb(self):
        for t in self.NOUN_THAT_SUBJECT_VERB:
            self.assertEqual(overt_relatives(t), 1, t)

    def test_complement_pointer_and_result_uses_are_not_counted(self):
        for t in self.NOT_RELATIVE:
            self.assertEqual(overt_relatives(t), 0, t)

    def test_the_metric_counts_them(self):
        text = " ".join(self.NOUN_THAT_VERB + self.NOUN_THAT_SUBJECT_VERB + self.NOT_RELATIVE)
        self.assertEqual(compute_text(text)["overt_that"], 10)


class ShareNeedsSize(unittest.TestCase):
    VOICE = {"short_share": 0.1}

    def share(self, text):
        return [f["severity"] for f in check_text(text, voice_metrics=self.VOICE).findings if f["code"] == "R-SHARE"]

    def test_one_short_question_in_five_sentences_is_silent(self):
        self.assertEqual(self.share(" ".join([L, L2, "Why bother?", L, L2])), [])

    def test_nineteen_sentences_are_too_few(self):
        self.assertEqual(self.share(" ".join([L] * 14 + ["It broke.", "We fixed it.", "Fine.", "Done.", "Good."])), [])

    def test_twenty_sentences_can_draw_it(self):
        self.assertEqual(self.share(" ".join([L] * 15 + ["It broke.", "We fixed it.", "Fine.", "Done.", "Good."])),
                         ["warn"])


class Personification(unittest.TestCase):
    def anim(self, text, dials=None):
        return [f["excerpt"] for f in check_text(text, dials=dials).findings if f["code"] == "P-ANIM"]

    def test_participle_used_as_an_adjective_is_no_predicate(self):
        for text in ("It was an implied thought that nobody voiced.", "The expected result is green.",
                     "We rely on trusted sources for the figures.", "Use trusted keys only.",
                     "Its preferred format is plain JSON.", "A deeply held belief stays with you."):
            self.assertEqual(self.anim(text), [], text)

    def test_the_verb_still_counts(self):
        for text in ("The parser expected tokens and got a blank line.", "The table knows the schema.",
                     "The signal wanted a reply.", "The environment remembers nothing."):
            self.assertTrue(self.anim(text), text)

    def test_a_voice_can_add_person_nouns(self):
        text = "Petra decides on Fridays and the board agrees."
        self.assertEqual(len(self.anim(text)), 2)
        dials = {"personification": {"person_nouns": ["Petra", "board"]}}
        self.assertEqual(self.anim(text, dials), [])
        self.assertTrue(self.anim("The cache wants a warm start.", dials))


class PersonNounsDial(Voice):
    def test_set_through_dials_and_validated(self):
        self.store.dial_set("personification.person_nouns", ["Petra"])
        self.assertEqual(self.store.dial_get("personification.person_nouns"), ["Petra"])
        res = check_with_voice("Petra decides on Fridays.", self.store)
        self.assertEqual([f for f in res.findings if f["code"] == "P-ANIM"], [])
        for bad in ("Petra", [3], [""]):
            with self.assertRaises(PvError):
                self.store.dial_set("personification.person_nouns", bad)

    def test_cli_round_trip(self):
        env = dict(os.environ, PLAINVOICE_HOME=str(self.store.path))
        env.pop("CLAUDE_PROJECT_DIR", None)
        pv = [sys.executable, str(ROOT / "bin" / "pv")]
        r = subprocess.run(pv + ["dials", "set", "personification.person_nouns", json.dumps(["board"])],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = subprocess.run(pv + ["dials", "get", "personification.person_nouns"], capture_output=True,
                           text=True, env=env)
        self.assertEqual(json.loads(r.stdout), ["board"])
        r = subprocess.run(pv + ["dials", "set", "personification.person_nouns", '"board"'],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()
