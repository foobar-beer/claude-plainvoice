"""The sixth review: every unit a reader reads is seen by the instruments, a brief or an artifact that cannot
break a command, labels that state nothing, fences no value can close, two voice readers compared on their exact
answers and a gate whose check runs under a time limit."""

import contextlib
import copy
import io
import json
import os
import re
import time
import unittest

import timing
import piecekit as K
from piecekit import run_pv
from plainvoice import check as C
from plainvoice import cli
from plainvoice import pack as PK
from plainvoice import piece as PC
from plainvoice import segment as S
from plainvoice.voice import PvError
from test_consistency import STANCE, in_process, key_paths, put, string_paths
from test_piece import _forge

AGREE = "the two voice readers agree"
UNSUPPORTED = "zero unsupported, filler or fabricated units"
OPEN_BLOCK = "zero open block findings across the readers"
HTML = "no text inside HTML blocks"
CLAIM = "Guild of Cutlers"


def quiet(argv):
    """cli.main in this process, with what it printed and whether it raised past its own boundary."""
    out, errs = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(errs):
        try:
            code = cli.main([str(a) for a in argv])
        except BaseException as e:  # noqa: BLE001, the test reports it as a failure
            code = "raised %s: %s" % (type(e).__name__, e)
    return code, out.getvalue() + errs.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.k = K.Kit()
        self.k.ingest_all()

    def tearDown(self):
        self.k.close()

    def pv(self, *args):
        return run_pv(*args, env=self.k.env, cwd=self.k.root)

    def conds(self):
        return {c.name: c for c in PC.evaluate(self.k.piece).conds}

    def rejected(self, inst, art):
        with self.assertRaises(PC.Rejected) as cm:
            if inst == "external":
                self.k.ingest_external(art)
            else:
                PC.ingest(inst, art, str(self.k.draft))
        return "\n".join(cm.exception.problems)

    def rebrief(self, edit, approve=True):
        b = self.k.piece.brief()
        edit(b)
        b["approval"] = None
        self.k.write_brief(b)
        if approve:
            PC.approve_brief(self.k.piece, "Yes, that is the brief.")
        return b


# 38. Every kind of unit pv segment emits ------------------------------------------------------------------

# Each draft adds one invented claim, in one place a reader reads. The claim is never on the fact sheet.
KIND_DRAFTS = {
    "sentence": "\nThe Guild of Cutlers certified this very stone in 1912 after a trial that lasted a year.\n",
    "code-lead-in": "\nThe Guild of Cutlers certified this very stone in 1912 as the label shows:\n\n```\n"
                    "stone --grit 1000\n```\n",
    "list-item": "\n- The Guild of Cutlers certified this very stone in 1912 after a long trial.\n",
    "table body cell": "\n| Stone | Note |\n| --- | --- |\n| 1000 | Certified by the Guild of Cutlers in 1912 |\n",
    "table label cell": "\n| Guild of Cutlers approved | Use |\n| --- | --- |\n| 1000 | Restore |\n",
    "caption": "\n![The Guild of Cutlers certified this very stone in 1912](../img/angle.png)\n",
    "table caption": "\n| Stone | Use |\n| --- | --- |\n| 1000 | Restore |\n\n"
                     "*The Guild of Cutlers certified these stones in 1912.*\n",
    "caption lead": "\nTable 1: The Guild of Cutlers certified these stones in 1912.\n",
    "heading": "\n## The Guild of Cutlers certified this stone\n",
    "blockquote": "\n> The Guild of Cutlers certified this very stone in 1912 after a long trial.\n",
    "footnote body": "\nThe stone came with a paper from the shop that sold it to me.[^1]\n\n"
                     "[^1]: The Guild of Cutlers certified this very stone in 1912.\n",
    "link text": "\nRead [the note from the Guild of Cutlers on this stone](https://example.com/n) before you buy "
                 "one for yourself.\n",
    "html block": "\n<div>The Guild of Cutlers certified this very stone in 1912.</div>\n",
    "front matter": None,
    "code block": "\n```\n# The Guild of Cutlers certified this very stone in 1912\n```\n",
}
# The kinds the gate's condition "the draft holds only what pv reads" refuses, with every condition that fails
# for a dishonest fact reader. A fence that is no code asset of the brief fails. So does HTML, front matter (a
# piece draft holds none) and an image that is no asset of the brief.
HOLDS = "the draft holds only what pv reads"
REFUSED = {"code-lead-in": [HOLDS], "code block": [HOLDS], "html block": [HTML, HOLDS], "front matter": [HOLDS],
           "caption": [HOLDS]}


class EveryKind(Base):
    def test_every_kind_pv_segment_emits_is_a_map_unit(self):
        # A kind the core adds later has to be placed in an instrument here, or this fails.
        self.assertEqual(sorted(S.UNIT_KINDS), sorted(PC.MAP_UNIT_KINDS))
        self.assertIn("code-lead-in", PC.VOICE_PARA_KINDS)

    def draft_for(self, kind):
        if kind == "front matter":
            return "---\ntitle: The Guild of Cutlers certified this very stone in 1912\n---\n\n" + K.DRAFT
        return K.DRAFT + KIND_DRAFTS[kind]

    def facts_reader(self, honest):
        """The kit's facts reader. Honest, it classes a unit holding the claim unsupported and raises the finding.
        Otherwise it says F1 supports the claim. A cell that only labels is structure either way."""
        k = self.k
        d = k.d()
        art = k.facts()
        labels = d.label_cells()
        units = {u.n: u for u in d.map_units()}
        n = 0
        for e in art["map"]:
            u = units[e["unit"]]
            if CLAIM in u.text and honest:
                n += 1
                e.update({"class": "unsupported", "facts": []})
                art["findings"].append({"id": "fx%03d" % (100 + n), "code": "FACT-UNSUPPORTED", "severity": "block",
                                        "line": u.line, "excerpt": d.lines[u.line - 1][:20].strip() or u.text[:10],
                                        "message": "No fact on the sheet says the guild certified the stone.",
                                        "evidence": ["F1"], "fix": None, "status": "open"})
            elif u.n in labels and CLAIM not in u.text:
                e.update({"class": "structure", "facts": [], "why": "A label of the table."})
        return art

    def read(self, honest):
        k = self.k
        PC.ingest("check", k.check_json(), str(k.draft))
        for inst in ("voice", "requirements", "coldread"):
            PC.ingest(inst, k.artifact(inst), str(k.draft))
        PC.ingest("facts", self.facts_reader(honest), str(k.draft))
        return PC.evaluate(k.piece)

    def test_an_invented_claim_in_each_kind_cannot_pass_an_honest_fact_reader(self):
        k = self.k
        seen = []
        for kind in KIND_DRAFTS:
            with self.subTest(kind=kind):
                k.draft.write_text(self.draft_for(kind), encoding="utf-8")
                d = k.d()
                claimed = [u for u in d.map_units() if CLAIM in u.text]
                if kind in REFUSED:
                    # Whatever the fact reader says, the gate fails on what the draft holds.
                    res = self.read(honest=False)
                    self.assertEqual(sorted(c.name for c in res.conds if not c.ok), sorted(REFUSED[kind]), kind)
                    seen.append(kind)
                    continue
                self.assertTrue(claimed, kind)
                # A reader who says F1 carries the claim gets a passing gate, so the draft is sound but for it.
                res = self.read(honest=False)
                self.assertEqual([c.line() for c in res.conds if not c.ok], [], kind)
                res = self.read(honest=True)
                self.assertEqual(sorted(c.name for c in res.conds if not c.ok), sorted([OPEN_BLOCK, UNSUPPORTED]),
                                 kind)
                seen.append(kind)
        self.assertEqual(seen, list(KIND_DRAFTS))

    def test_a_label_cell_too_long_to_be_a_label_cannot_be_structure(self):
        k = self.k
        k.draft.write_text(K.DRAFT + "\n| The Guild of Cutlers approved this stone | Use |\n| --- | --- |\n"
                           "| 1000 | Restore |\n", encoding="utf-8")
        k.ingest_all()
        art = self.facts_reader(honest=False)
        e = next(e for e in art["map"] if e["unit"] == next(u.n for u in k.d().map_units()
                                                               if u.text == "The Guild of Cutlers approved this stone"))
        e.update({"class": "structure", "facts": [], "why": "column header"})
        self.assertIn("is structure, but a label of more than 6 words states something, map it as a unit",
                      self.rejected("facts", art))

    def test_the_kit_draft_declares_what_its_voice_reader_leaves_out(self):
        res = PC.evaluate(self.k.piece)
        self.assertIn("not in the voice paragraphs: 1 heading, 1 caption, 1 table; the facts and voice packs say why",
                      res.info)
        self.assertFalse([x for x in res.info if x.startswith("not in the fact map")])
        r = self.pv("gate", "--draft", self.k.draft)
        self.assertIn("INFO  not in the voice paragraphs: 1 heading, 1 caption, 1 table; the facts and voice packs "
                      "say why", r.stdout.splitlines())

    def test_the_packs_say_what_is_left_out_and_why(self):
        k = self.k
        k.store.dial_set("external.enabled", True)
        for for_, key in (("facts", "facts"), ("voice", "voice"), ("external", "voice")):
            text = PK.reader_pack(for_, str(k.draft), k.piece, k.store)
            self.assertEqual(text.count(PC.LEFT_OUT_LINES[key]), 1, for_)
        self.assertIn("verified quotations (a quoted block whose text is a quote of the brief is someone else's "
                      "words)", PC.LEFT_OUT_LINES["voice"])
        self.assertIn("code assets (their text is the brief's, approved by the author", PC.LEFT_OUT_LINES["facts"])
        for key in ("facts", "voice"):
            self.assertIn(PC.HTML_LINE, PC.LEFT_OUT_LINES[key])
            self.assertEqual(PC.LEFT_OUT_LINES[key].count("\n"), 0)

    def test_a_code_lead_in_is_prose_to_every_instrument(self):
        k = self.k
        k.draft.write_text("# Notes\n\nRun the stone check:\n\n```\nstone --grit 1000\n```\n", encoding="utf-8")
        d = k.d()
        lead = [u for u in d.doc.units if u.kind == "code-lead-in"]
        self.assertEqual(len(lead), 1)
        self.assertIn(lead[0].n, [u.n for u in d.map_units()])
        self.assertIn(lead[0].para, d.voice_paragraphs())
        c = self.conds()["the draft holds prose"]
        self.assertEqual((c.ok, c.detail), (True, "1 sentence"))

    def test_html_text_fails_the_gate_and_a_comment_does_not(self):
        k = self.k
        self.assertEqual(k.d().html_text(), [])
        self.assertEqual(self.conds()[HTML].detail, "none")
        for extra, words in (('\n<img src="../img/angle.png" alt="The stone the guild certified">\n', 5),
                             ("\n<details><summary>More</summary>\n\nThe hidden part.\n\n</details>\n", 1),
                             ("\n<p>\nThe guild certified it.\n</p>\n", 4)):
            k.draft.write_text(K.DRAFT + extra, encoding="utf-8")
            with self.subTest(extra=extra):
                hidden = k.d().html_text()
                self.assertEqual(sum(n for _, n in hidden), words, hidden)
                c = self.conds()[HTML]
                self.assertFalse(c.ok)
                self.assertIn("inside HTML, which no reader of pv sees; write it as markdown", c.detail)
        # A comment can hold a ">" and a script or style holds code, none of which a reader sees.
        for extra in ("\n<!-- A3 -->\n", "\n<!--\nA note to myself about the guild.\n-->\n", "\n<br>\n",
                      "\n[ref]: https://example.com/x \"A title\"\n",
                      "\n<!-- grit 1000 > grit 400, the guild says -->\n",
                      "\n<script>var guild = \"certified this stone\";</script>\n",
                      "\n<style>\np { color: red }\n</style>\n"):
            k.draft.write_text(K.DRAFT + extra, encoding="utf-8")
            with self.subTest(extra=extra):
                self.assertEqual(k.d().html_text(), [])


# 39. Internal errors --------------------------------------------------------------------------------------

class Bounds(Base):
    def test_a_huge_length_is_refused_and_breaks_no_call_out(self):
        b = copy.deepcopy(self.k.piece.brief())
        b["length"]["max"] = 10 ** 400
        errs, _ = PC.validate_brief(b, self.k.root, self.k.store)
        self.assertIn("length min and max must each be between 1 and 100000 words (they are 80 and a number of more "
                      "than 12 digits)", errs)
        self.assertEqual(PC.brief_callouts(b), [])
        b["length"] = {"min": 0, "max": 100001}
        self.assertIn("length min and max must each be between 1 and 100000 words (they are 0 and 100001)",
                      PC.validate_brief(b, self.k.root, self.k.store)[0])
        b["length"] = {"min": 1, "max": 100000}
        self.assertFalse([e for e in PC.validate_brief(b, self.k.root, self.k.store)[0] if "length" in e])

    def test_a_ref_is_never_home_expanded(self):
        for ref in ("~~~", "~nosuchuser/x", "~/notes.md", " ~/notes.md"):
            b = copy.deepcopy(self.k.piece.brief())
            b["facts"][0]["source"]["ref"] = ref
            errs, _ = PC.validate_brief(b, self.k.root, self.k.store)
            self.assertIn("fact F1 source.ref starts with ~, which pv never expands; give the path from the project "
                          "root or an absolute path", errs, ref)
        self.assertEqual(PC._resolve_ref(self.k.root, "~nosuchuser/x"), self.k.root / "~nosuchuser/x")


class BriefLoader(Base):
    COMMANDS = (("brief", "show"), ("brief", "render"), ("brief", "approve"), ("gate",), ("findings",),
                ("audit", "status"), ("piece", "list"), ("piece", "length"), ("pack", "writer"),
                ("pack", "reader", "voice"), ("pack", "reader", "facts"), ("pack", "reader", "requirements"),
                ("pack", "reader", "cold"), ("audit", "ingest"))

    def argv(self, cmd):
        k = self.k
        if cmd[0] == "pack" and cmd[1] == "reader":
            return ["pack", "reader", "--piece", "whetstone", "--draft", k.draft, "--for", cmd[2]]
        if cmd in (("gate",), ("findings",), ("audit", "status")):
            return list(cmd) + ["--draft", k.draft]
        if cmd == ("piece", "list"):
            return ["piece", "list"]
        if cmd == ("brief", "approve"):
            return ["brief", "approve", "--piece", "whetstone", "--quote", "Yes, that is the brief."]
        if cmd == ("audit", "ingest"):
            p = k.tmp / "coldread.json"
            p.write_text(json.dumps(k.artifact("coldread")), encoding="utf-8")
            return ["audit", "ingest", "coldread", p, "--draft", k.draft]
        return list(cmd) + ["--piece", "whetstone"]

    def test_every_command_refuses_a_brief_that_does_not_pass_validation(self):
        k = self.k
        good = k.piece.brief()
        for broken in ({"length": {"min": 80, "max": 10 ** 400}}, {"facts": [7]}, {"audience": None},
                       {"outline": [{"id": "S1", "heading": ["x"], "purpose": "p", "facts": [], "assets": []}]}):
            b = copy.deepcopy(good)
            b.update(broken)
            b["approval"] = None
            k.write_brief(b)
            errors = PC.structure_errors(b)
            self.assertTrue(errors, broken)
            for cmd in self.COMMANDS:
                with self.subTest(broken=broken, cmd=cmd):
                    r = self.pv(*self.argv(cmd))
                    self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                    self.assertNotIn("internal error", r.stdout + r.stderr)
                    self.assertNotIn("Traceback", r.stdout + r.stderr)
                    self.assertIn("pv: the brief of piece whetstone does not pass validation, so pv reads nothing "
                                  "from it (%s):" % PC._plural(len(errors), "error"), r.stderr)
                    self.assertIn("pv: error: %s" % PC.printable(errors[0]), r.stderr)
            r = self.pv("brief", "validate", "--piece", "whetstone")
            self.assertEqual(r.returncode, 1)
            self.assertIn("error: %s" % PC.printable(errors[0]), r.stdout)

    def test_json_that_does_not_parse_is_a_validation_error_too(self):
        k = self.k
        k.piece.brief_file.write_text('{"schema": ', encoding="utf-8")
        r = self.pv("brief", "show", "--piece", "whetstone")
        self.assertEqual(r.returncode, 1)
        self.assertIn("pv: error: brief.json is not valid JSON", r.stderr)
        r = self.pv("brief", "validate", "--piece", "whetstone")
        self.assertEqual(r.returncode, 1)
        self.assertIn("error: brief.json is not valid JSON", r.stdout)
        k.piece.brief_file.write_text("[" * 40 + "]" * 40, encoding="utf-8")
        r = self.pv("gate", "--draft", k.draft)
        self.assertEqual(r.returncode, 1)
        self.assertIn("nests deeper than 32 levels", r.stderr)

    def test_the_gate_library_fails_closed_without_reading_it(self):
        k = self.k
        b = k.piece.brief()
        b["facts"] = [7]
        k.write_brief(b)
        res = PC.evaluate(k.piece)
        c = {x.name: x for x in res.conds}["brief approved and unchanged"]
        self.assertFalse(c.ok)
        self.assertIn("so pv reads nothing from it", c.detail)
        self.assertEqual(PC.gate_state(k.piece), "fail")


# Fuzz over every command ----------------------------------------------------------------------------------

BIG = 10 ** 400
VALUES = (None, 7, "x", [1], {"x": 1}, True, BIG, "a" * 1000000, "~~~", "a \ud800 b")
VALUE_NAMES = ("null", "number", "string", "list", "dict", "bool", "10**400", "1 MB string", "~~~", "lone surrogate")
# How many cases of each sweep the default run reads. PV_TEST_FULL=1 reads every case.
SAMPLE_BRIEF, SAMPLE_ARTIFACTS, SAMPLE_INGEST = 40, 80, 300


def brief_commands(k):
    d = str(k.draft)
    art = k.tmp / "fuzz-coldread.json"
    art.write_text(json.dumps(k.artifact("coldread")), encoding="utf-8")
    return ([["brief", "validate", "--piece", "whetstone"], ["brief", "show", "--piece", "whetstone"],
             ["brief", "render", "--piece", "whetstone"], ["gate", "--draft", d], ["gate", "--draft", d, "--json"],
             ["findings", "--draft", d], ["findings", "--draft", d, "--json"], ["audit", "status", "--draft", d],
             ["piece", "list"], ["piece", "list", "--json"], ["piece", "length", "--piece", "whetstone"],
             ["pack", "writer", "--piece", "whetstone"], ["audit", "ingest", "coldread", art, "--draft", d],
             ["waive", "voice:v001", "--quote", "Keep it as I wrote it.", "--draft", d],
             ["external", "run", "--piece", "whetstone", "--draft", d]]
            + [["pack", "reader", "--piece", "whetstone", "--draft", d, "--for", f] for f in PK.FORS]
            + [["brief", "approve", "--piece", "whetstone", "--quote", "Yes, that is the brief."]])


def artifact_commands(k):
    """Every command that reads a stored artifact. A pack reads none, it reads a fresh pv check."""
    d = str(k.draft)
    return [["gate", "--draft", d], ["findings", "--draft", d, "--json"], ["findings", "--draft", d],
            ["audit", "status", "--draft", d], ["piece", "list"],
            ["waive", "voice:v001", "--quote", "Keep it as I wrote it.", "--draft", d],
            ["waive", "external:disagree", "--quote", "Keep it as I wrote it.", "--draft", d]]


def fuzz_kit():
    """A kit with every artifact stored, an external reader enabled and a fake external command that answers with
    nothing usable, so pv external run stays in this machine and quick."""
    k = K.Kit()
    fake = k.tmp / "fake-reader"
    fake.write_text("#!/bin/sh\necho no reply here\n", encoding="utf-8")
    fake.chmod(0o755)
    k.store.dial_set("external.enabled", True)
    k.store.dial_set("external.command", [str(fake)])
    k.ingest_all()
    k.ingest_external(k.external())
    return k


def cached_check():
    """The check depends on the draft and the voice only, so the fuzz reads it once per text. The time limit is
    tested on its own below."""
    real, cache = C.check_with_voice, {}

    def check(text, store=None, **kw):
        key = (text, getattr(store, "path", None), json.dumps(store.dials(), sort_keys=True) if store else None)
        if key not in cache:
            cache[key] = real(text, store, **dict(kw, bounded=False))
        return cache[key]
    return real, check


def fuzz_cases(files, cases, commands, apply, workers):
    """Run every case through every command in forked workers, each with a kit of its own. Returns (runs, bad)."""
    chunks = [cases[i::workers] for i in range(workers)]
    pids = []
    for chunk in chunks:
        r, w = os.pipe()
        pid = os.fork()
        if pid == 0:
            os.close(r)
            runs, bad = 0, []
            try:
                k = fuzz_kit()
                real, C.check_with_voice = C.check_with_voice, cached_check()[1]
                good = {n: (p.read_bytes() if p.is_file() else None) for n, p in files(k).items()}
                for case in chunk:
                    for name, p in files(k).items():
                        if good[name] is None:
                            p.unlink(missing_ok=True)
                        else:
                            p.write_bytes(good[name])
                    label = apply(k, case)
                    for argv in commands(k):
                        runs += 1
                        code, out = quiet(argv)
                        if not isinstance(code, int) or "internal error" in out or "Traceback" in out:
                            bad.append("%s | %s: %s %s" % (label, " ".join(map(str, argv[:3])), code,
                                                           out.strip().splitlines()[-1][:160] if out.strip() else ""))
                k.close()
            except BaseException as e:  # noqa: BLE001
                bad.append("worker raised %s: %s" % (type(e).__name__, e))
            os.write(w, json.dumps([runs, bad]).encode("utf-8"))
            os.close(w)
            os._exit(0)
        os.close(w)
        pids.append((pid, r))
    runs, bad = 0, []
    for pid, r in pids:
        data = b""
        while True:
            part = os.read(r, 1 << 20)
            if not part:
                break
            data += part
        os.close(r)
        os.waitpid(pid, 0)
        n, b = json.loads(data.decode("utf-8")) if data else (0, ["a worker returned nothing"])
        runs += n
        bad += b
    return runs, bad


# Each worker builds a kit of its own, so the default run, which reads a sample, starts fewer of them.
WORKERS = max(2, min(12 if K.FULL else 6, (os.cpu_count() or 4) - 2))
# What the fuzz ran, for the report: cases and command runs per part.
FUZZ_COUNTS = {}


def fold(bad):
    """One line per field shape and value, with list positions folded."""
    out, seen = [], set()
    for b in bad:
        key = re.sub(r"\.\d+", ".N", b.split(" | ")[0]) + " | " + b.split(" | ")[-1].split(":")[0]
        if key not in seen:
            seen.add(key)
            out.append(b)
    return out


@unittest.skipUnless(hasattr(os, "fork"), "the fuzz runs its cases in forked workers")
class FuzzEveryCommand(unittest.TestCase):
    """Every field of the brief and of every artifact, set to each value of VALUES in turn, then every command that
    reads it. No command answers with an internal error or a traceback."""

    @classmethod
    def tearDownClass(cls):
        # The counts go to a file only when asked, so a report can quote what the fuzz ran.
        if os.environ.get("PV_FUZZ_COUNTS"):
            with open(os.environ["PV_FUZZ_COUNTS"], "w", encoding="utf-8") as fh:
                json.dump({k: {"cases": c, "command runs": r, "failures": b} for k, (c, r, b) in FUZZ_COUNTS.items()},
                          fh, indent=2)

    def test_every_brief_field_through_every_command(self):
        k = K.Kit()
        try:
            base = k.piece.brief()
            base["stance"] = copy.deepcopy(STANCE)
            paths = [p for p, _ in key_paths(base)]
        finally:
            k.close()
        cases = K.sample("fuzz brief", [(p, i) for p in paths for i in range(len(VALUES))], SAMPLE_BRIEF,
                         strata=lambda c: c[1])

        def files(kit):
            return {"brief": kit.piece.brief_file}

        def apply(kit, case):
            path, i = case
            b = copy.deepcopy(base)
            put(b, path, VALUES[i])
            kit.write_brief(b)
            return "brief %s=%s" % (".".join(map(str, path)), VALUE_NAMES[i])

        runs, bad = fuzz_cases(files, cases, brief_commands, apply, WORKERS)
        FUZZ_COUNTS["brief"] = (len(cases), runs, len(bad))
        self.assertEqual(runs, len(cases) * 21)
        self.assertEqual(fold(bad), [], "\n".join(fold(bad)[:40]))

    def test_every_artifact_field_through_every_command(self):
        k = fuzz_kit()
        try:
            arts = {inst: json.loads((k.piece.audit_dir(k.d().sha) / ("%s.json" % inst)).read_text())
                    for inst in PC.INSTRUMENTS}
            paths = [(inst, p) for inst, a in arts.items() for p, _ in key_paths(a)]
        finally:
            k.close()
        cases = K.sample("fuzz artifacts", [(inst, p, i) for inst, p in paths for i in range(len(VALUES))],
                         SAMPLE_ARTIFACTS, strata=lambda c: (c[0], c[2]))

        def files(kit):
            adir = kit.piece.audit_dir(kit.d().sha)
            return dict({inst: adir / ("%s.json" % inst) for inst in PC.INSTRUMENTS}, log=kit.piece.log_file)

        def apply(kit, case):
            inst, path, i = case
            a = copy.deepcopy(arts[inst])
            put(a, path, VALUES[i])
            # Recorded in the log as pv would record it, so every command reads it as a stored artifact.
            _forge(kit, inst, a)
            return "%s %s=%s" % (inst, ".".join(map(str, path)), VALUE_NAMES[i])

        runs, bad = fuzz_cases(files, cases, artifact_commands, apply, WORKERS)
        FUZZ_COUNTS["artifacts"] = (len(cases), runs, len(bad))
        self.assertEqual(runs, len(cases) * 7)
        self.assertEqual(fold(bad), [], "\n".join(fold(bad)[:40]))

    def test_every_artifact_field_through_ingest(self):
        k = fuzz_kit()
        try:
            bases = {inst: (k.check_json() if inst == "check" else k.artifact(inst)) for inst in ("check",) + PC.READERS}
            paths = [(inst, p) for inst, a in bases.items() for p, _ in key_paths(a)]
        finally:
            k.close()
        cases = K.sample("fuzz ingest", [(inst, p, i) for inst, p in paths for i in range(len(VALUES))],
                         SAMPLE_INGEST, strata=lambda c: (c[0], c[2]))

        def files(kit):
            return {"log": kit.piece.log_file}

        def apply(kit, case):
            inst, path, i = case
            a = copy.deepcopy(bases[inst])
            put(a, path, VALUES[i])
            p = kit.tmp / "fuzz-artifact.json"
            p.write_text(json.dumps(a), encoding="utf-8")
            kit.fuzz_inst = inst
            return "ingest %s %s=%s" % (inst, ".".join(map(str, path)), VALUE_NAMES[i])

        def commands(kit):
            return [["audit", "ingest", kit.fuzz_inst, kit.tmp / "fuzz-artifact.json", "--draft", kit.draft]]

        runs, bad = fuzz_cases(files, cases, commands, apply, WORKERS)
        FUZZ_COUNTS["ingest"] = (len(cases), runs, len(bad))
        self.assertEqual(runs, len(cases))
        self.assertEqual(fold(bad), [], "\n".join(fold(bad)[:40]))


# 40. Labels -----------------------------------------------------------------------------------------------

class Labels(Base):
    def test_a_label_is_short_and_states_nothing(self):
        k = self.k
        for header, why_not in (("Grit to use on dull edges", None),
                                ("Grit to use on a dull edge",
                                 "a label of more than 6 words states something, map it as a unit"),
                                ("Grit: use it",
                                 "a label holds no sentence punctuation followed by more words. This one does, "
                                 "so it states something; map it as a unit"),
                                ("Grit (coarse)", None), ("1.5 mm", None)):
            with self.subTest(header=header):
                k.draft.write_text(K.DRAFT.replace("| Grit | Use |", "| %s | Use |" % header), encoding="utf-8")
                k.ingest_all()
                art = k.artifact("facts")
                u = next(u for u in k.d().map_units() if u.text == header)
                e = next(e for e in art["map"] if e["unit"] == u.n)
                e.update({"class": "structure", "facts": [], "why": "column header"})
                if why_not is None:
                    PC.ingest("facts", art, str(k.draft))
                else:
                    self.assertIn("is structure, but %s" % why_not, self.rejected("facts", art))

    def test_the_facts_pack_states_the_limit(self):
        text = PK.reader_pack("facts", str(self.k.draft), self.k.piece, self.k.store)
        self.assertIn("A label holds at most %d words and no sentence punctuation followed by more words"
                      % PC.LABEL_MAX_WORDS, text)
        self.assertEqual(PC.LABEL_MAX_WORDS, 6)


# 41. Fences and markdown structure ------------------------------------------------------------------------

def fences(text):
    """(start line, end line, fence) for every fenced block, read as CommonMark does: a fence closes on a line of
    the same character, at least as long and with nothing after it."""
    out, opened = [], None
    lines = text.split("\n")
    for n, line in enumerate(lines):
        s = line.strip()
        if opened is None:
            m = re.match(r"(`{3,}|~{3,})", s)
            if m:
                opened = (n, m.group(1))
        elif re.fullmatch(re.escape(opened[1][0]) + "{%d,}" % len(opened[1]), s):
            out.append((opened[0], n, opened[1]))
            opened = None
    if opened is not None:
        out.append((opened[0], len(lines), opened[1]))
    return out


def outside(text):
    """The lines of text outside every fenced block, with their numbers."""
    inside = set()
    for a, b, _ in fences(text):
        inside.update(range(a, b + 1))
    return [(n, ln) for n, ln in enumerate(text.split("\n")) if n not in inside]


OPENER = re.compile(r"(`{3,}|~{3,}|#{1,6}(\s|$)|<|>|\d+[.)](\s|$)|\||[*+-](\s|$))")
STRUCTURE = ("```PVMARK", "~~~PVMARK", "# PVMARK", "<!-- PVMARK", "<div>PVMARK", "> PVMARK", "1. PVMARK",
             "| PVMARK |", "* PVMARK", "+ PVMARK", "- PVMARK")


def opened_by_value(text):
    """Lines outside a fence where a value starts markdown structure. pv's own title and section headings are
    skipped; their text is inline, so it opens nothing."""
    bad = []
    for n, line in outside(text):
        if "PVMARK" not in line or n == 0 or line.startswith("## "):
            continue
        rest = line.lstrip()
        if rest.startswith("- "):
            rest = rest[2:].lstrip()
        if OPENER.match(rest):
            bad.append(line)
    return bad


class Fences(Base):
    def test_a_quote_line_of_three_backticks_stays_inside_its_fence(self):
        k = self.k
        quote = "A 1000 grit stone restores a dull edge.\n```\nThe last line of the quote."
        self.rebrief(lambda b: b["facts"][0]["source"].update(quote=quote), approve=False)
        for cmd in ("show", "render"):
            r = self.pv("brief", cmd, "--piece", "whetstone")
            self.assertEqual(r.returncode, 0, r.stderr)
            spans = fences(r.stdout)
            lines = r.stdout.split("\n")
            last = next(n for n, ln in enumerate(lines) if "The last line of the quote." in ln)
            holding = [(a, b, f) for a, b, f in spans if a < last < b]
            self.assertEqual(len(holding), 1, r.stdout)
            self.assertGreaterEqual(len(holding[0][2]), 4)
            self.assertIn("```", lines[holding[0][0] + 1:holding[0][1]][1])
        text = PK.writer_pack(k.piece, k.store)
        last = next(n for n, ln in enumerate(text.split("\n")) if "The last line of the quote." in ln)
        self.assertTrue([1 for a, b, f in fences(text) if a < last < b and len(f) >= 4])

    def test_a_longer_run_gets_a_longer_fence(self):
        lines = PC._fenced("one\n`````\ntwo", "")
        self.assertEqual(lines[0], "``````text")
        self.assertEqual(lines[-1], "``````")

    def test_goal_call_to_action_and_angle_open_no_structure(self):
        k = self.k
        self.rebrief(lambda b: b.update(goal="```", call_to_action="# PVMARK a heading", angle="<!-- PVMARK comment"),
                     approve=False)
        for cmd in ("show", "render"):
            r = self.pv("brief", cmd, "--piece", "whetstone")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(opened_by_value(r.stdout), [])
            for value in ("# PVMARK a heading", "<!-- PVMARK comment"):
                n = next(i for i, ln in enumerate(r.stdout.split("\n")) if ln == value)
                self.assertTrue([1 for a, b, _ in fences(r.stdout) if a < n < b], value)
            # The goal of three backticks is inside a fence of four, so the angle below is still read in place.
            self.assertIn("````text\n```\n````", r.stdout)

    def test_no_brief_value_opens_structure_in_show_render_or_a_pack(self):
        k = self.k
        k.store.dial_set("external.enabled", True)
        base = k.piece.brief()
        base["stance"] = copy.deepcopy(STANCE)
        d = str(k.draft)
        texts = [["brief", "show", "--piece", "whetstone"], ["brief", "render", "--piece", "whetstone"]]
        packs = [["pack", "writer", "--piece", "whetstone"]] + [
            ["pack", "reader", "--piece", "whetstone", "--draft", d, "--for", f] for f in PK.FORS]
        pairs = K.sample("fences, a brief value in every command", [(p, v) for p in string_paths(base)
                                                                    for v in STRUCTURE], 36, strata=lambda c: c[1])
        paths = sorted({p for p, _ in pairs}, key=repr)
        failures, reached = [], {}
        real, C.check_with_voice = C.check_with_voice, cached_check()[1]
        try:
            for path, value in pairs:
                b = copy.deepcopy(base)
                put(b, path, value)
                b["approval"] = None
                k.write_brief(b)
                field = ".".join(map(str, path))
                for argv in texts + packs:
                    code, out = in_process(argv)
                    if code != 0 or "PVMARK" not in out:
                        continue
                    reached.setdefault(argv[1] if argv[0] == "pack" else "brief", set()).add(field)
                    if argv in texts:
                        for line in opened_by_value(out):
                            failures.append("%s=%s: %s opens structure: %s" % (field, value, argv[1], line[:80]))
                    else:
                        for n, line in outside(out):
                            if "PVMARK" in line:
                                failures.append("%s=%s: %s prints it outside a fence: %s" % (
                                    field, value, " ".join(argv[:5]), line[:80]))
        finally:
            C.check_with_voice = real
        self.assertEqual(failures, [], "\n".join(sorted(set(failures))[:40]))
        for where in ("writer", "reader", "brief"):
            self.assertGreater(len(reached.get(where, ())), len(paths) // 2, (where, len(reached.get(where, ()))))

    def test_a_hidden_character_never_reaches_any_command(self):
        # Validation refuses it in every field, so every command but validate exits 1 and prints the field name only.
        k = self.k
        base = k.piece.brief()
        d = str(k.draft)
        cmds = [["brief", "show", "--piece", "whetstone"], ["gate", "--draft", d], ["pack", "writer", "--piece",
                                                                                     "whetstone"],
                ["findings", "--draft", d], ["audit", "status", "--draft", d], ["piece", "length", "--piece",
                                                                                  "whetstone"]]
        failures = []
        for path in K.sample("a hidden character in every field", string_paths(base), 30):
            b = copy.deepcopy(base)
            put(b, path, "PVMARK\x1b[2J\u202e\nPASS  forged")
            k.write_brief(b)
            for argv in cmds:
                code, out = in_process(argv)
                # An error may name a bad value, but only through printable, so no control reaches the terminal
                # and no line of it starts like a line of pv's own.
                if code != 1 or "\x1b" in out or "\u202e" in out or re.search(r"^PASS", out, re.M):
                    failures.append("%s: %s exit %s: %s" % (".".join(map(str, path)), argv[0], code, out[-120:]))
        self.assertEqual(failures, [], "\n".join(failures[:20]))


# 42. The all-may call-out ---------------------------------------------------------------------------------

class AllMay(Base):
    LINE = "no fact is required, so the gate checks none; make the facts the piece cannot do without must"

    def test_it_goes_to_all_four_places(self):
        k = self.k

        def all_may(b):
            for f in b["facts"]:
                f["weight"] = "may"
        self.rebrief(all_may, approve=False)
        r = self.pv("brief", "validate", "--piece", "whetstone")
        self.assertIn("warning: " + self.LINE, r.stdout.splitlines())
        r = self.pv("brief", "approve", "--piece", "whetstone", "--quote", "Yes, none of them is required.")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("NOTE " + self.LINE, r.stdout.splitlines())
        self.assertIn("NOTE " + self.LINE, self.pv("pack", "writer", "--piece", "whetstone").stdout.splitlines()[:4])
        self.assertIn("INFO  " + self.LINE, self.pv("gate", "--draft", k.draft).stdout.splitlines())
        self.assertEqual(PC.validate_brief(k.piece.brief(), k.root, k.store)[1].count(self.LINE), 1)


# 43 and 44. Two voice readers ------------------------------------------------------------------------------

class TwoReaders(Base):
    def setUp(self):
        super().setUp()
        self.k.store.dial_set("external.enabled", True)

    def ext(self, **overall):
        a = self.k.external()
        a["overall"].update(overall)
        if overall.get("answer") in ("no", "cannot tell"):
            a["overall"]["corpus_gap"] = "The corpus has no passage about angles."
        if overall.get("answer") == "no":
            line = self.k.line_of("Hold the blade")
            a["findings"].append({"id": "x009", "code": "VOICE-READ", "severity": "block", "line": line,
                                  "excerpt": "Hold the blade", "message": "The author would not say it this way.",
                                  "evidence": [self.k.dev_flag["id"]], "fix": "Hold the knife", "status": "open"})
            next(p for p in a["paragraphs"] if p["para"] == 6)["would_author_write_it"] = "no"
        self.k.ingest_external(a)
        return a

    def gate(self):
        res = PC.evaluate(self.k.piece)
        return {c.name: c for c in res.conds}, res

    def test_the_same_answer_passes(self):
        self.ext()
        c = self.gate()[0][AGREE]
        self.assertEqual((c.ok, c.detail), (True, "voice yes, external yes"))

    def test_an_external_cannot_tell_is_a_difference_the_author_settles(self):
        k = self.k
        self.ext(answer="cannot tell", confidence="medium")
        c = self.gate()[0][AGREE]
        self.assertFalse(c.ok)
        self.assertEqual(c.detail, "voice yes with confidence medium, external cannot tell with confidence medium; "
                                   "settle it in the draft or run pv waive external:disagree")
        r = self.pv("waive", "external:disagree", "--quote", "I read it and it is mine.", "--draft", k.draft)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines()[0], "AUTHOR DECISION waive the external reader cannot tell (voice yes "
                                                   "with confidence medium, external cannot tell with confidence "
                                                   "medium) in piece whetstone")
        c = self.gate()[0][AGREE]
        self.assertTrue(c.ok, c.detail)

    def test_the_disagree_waiver_says_what_was_waived(self):
        k = self.k
        self.ext(answer="no", confidence="high", reasons=["The steps read like a manual."])
        r = self.pv("waive", "external:disagree", "--quote", "I read it and it is mine.", "--draft", k.draft)
        self.assertEqual(r.returncode, 0, r.stderr)
        said = "the two voice readers disagree (voice yes with confidence medium, external no with confidence high)"
        self.assertEqual(r.stdout.splitlines()[0], "AUTHOR DECISION waive %s in piece whetstone" % said)
        out = self.pv("gate", "--draft", k.draft).stdout.splitlines()
        row = [ln for ln in out if ln.startswith("  external:disagree ")]
        self.assertEqual(row, ['  external:disagree %s, waived with the words "I read it and it is mine."' % said])
        self.assertNotIn(' line - ', row[0])
        self.assertNotIn('""', row[0])

    def test_no_comparison_when_the_voice_reader_did_not_say_yes(self):
        k = self.k
        a = k.artifact("voice")
        a["overall"].update(answer="cannot tell", corpus_gap="The corpus has no passage about angles.")
        PC.ingest("voice", a, str(k.draft))
        self.ext(answer="no", confidence="high")
        conds, res = self.gate()
        self.assertNotIn(AGREE, conds)
        self.assertIn("the two voice readers agree: not compared, the voice reader did not say yes", res.info)
        self.assertIn("INFO  the two voice readers agree: not compared, the voice reader did not say yes",
                      self.pv("gate", "--draft", k.draft).stdout.splitlines())
        with self.assertRaises(PvError) as cm:
            PC.waive("external:disagree", "I read it and it is mine.", str(k.draft))
        self.assertIn("not compared, the voice reader did not say yes", str(cm.exception))


# 45 to 47. Readers held to their own words ----------------------------------------------------------------

class Readers(Base):
    def test_a_unit_names_each_id_once(self):
        art = self.k.artifact("facts")
        art["map"][1]["facts"] = ["F1", "F1"]
        self.assertIn("map[1] (unit %d) names 'F1' more than once; a unit names each id once" % art["map"][1]["unit"],
                      self.rejected("facts", art))

    def test_a_cannot_tell_paragraph_says_why_in_three_words(self):
        k = self.k
        a = k.artifact("voice")
        p = a["paragraphs"][0]
        a["overall"].update(answer="cannot tell", corpus_gap="The corpus has no passage about angles.")
        p.update(would_author_write_it="cannot tell", why="No idea")
        self.assertIn("paragraphs[0] (para %d) is cannot tell, so why must say in at least 3 different words what the "
                      "corpus lacks to tell" % p["para"], self.rejected("voice", a))
        p["why"] = "The corpus lacks angles."
        PC.ingest("voice", a, str(k.draft))


class StoredShape(Base):
    """A stored artifact pv did not write, its hash forged into the log. Every command reads it without breaking,
    the malformed findings are left out of every list and the gate does not count the artifact."""

    def test_a_malformed_finding_is_left_out_and_the_artifact_fails(self):
        k = self.k
        PC.ingest("voice", k.artifact("voice"), str(k.draft))
        art = json.loads((k.piece.audit_dir(k.d().sha) / "voice.json").read_text())
        art["findings"] = ["not a finding", {"id": 7}] + art["findings"]
        _forge(k, "voice", art)
        d = str(k.draft)
        code, out = quiet(["findings", "--draft", d])
        self.assertEqual(code, 0, out)
        self.assertIn("the voice artifact holds 2 findings pv did not store in that shape, so they are not listed; "
                      "pv audit status says whether the artifact counts", out)
        code, out = quiet(["findings", "--draft", d, "--json"])
        self.assertEqual(json.loads(out)["unreadable"], {"voice": 2})
        for argv in artifact_commands(k):
            code, out = quiet(argv)
            self.assertIsInstance(code, int, out)
            self.assertNotIn("internal error", out)
        code, out = quiet(["audit", "status", "--draft", d])
        line = [ln for ln in out.splitlines() if ln.startswith("voice ")][0]
        self.assertNotIn(" present ", line, out)
        self.assertIn("invalid, no longer passes ingest", line)
        res = PC.evaluate(k.piece)
        self.assertGreater(res.failed, 0)

    def test_a_corpus_fingerprint_of_other_values_breaks_nothing(self):
        k = self.k
        art = k.artifact("voice")
        PC.ingest("voice", art, str(k.draft))
        stored = json.loads((k.piece.audit_dir(k.d().sha) / "voice.json").read_text())
        stored["pv"]["corpus_fingerprint"] = [{"x": 1}]
        _forge(k, "voice", stored)
        for argv in artifact_commands(k):
            code, out = quiet(argv)
            self.assertIsInstance(code, int, out)
            self.assertNotIn("internal error", out)
        code, out = quiet(["audit", "status", "--draft", str(k.draft)])
        line = [ln for ln in out.splitlines() if ln.startswith("voice ")][0]
        self.assertNotIn(" present ", line, out)
        self.assertGreater(PC.evaluate(k.piece).failed, 0)


# 46. Fingerprints -----------------------------------------------------------------------------------------

class Fingerprints(Base):
    def stored(self, inst):
        return self.k.piece.audit_dir(self.k.d().sha) / ("%s.json" % inst)

    def test_every_artifact_records_the_version(self):
        for inst in PC.INSTRUMENTS[:5]:
            pv = json.loads(self.stored(inst).read_text())["pv"]
            self.assertEqual(pv["fingerprint_version"], PC.FINGERPRINT_VERSION, inst)

    def test_another_version_is_an_older_pv_never_a_rule_change(self):
        k = self.k
        for version in (None, 0, PC.FINGERPRINT_VERSION + 1):
            a = json.loads(self.stored("facts").read_text())
            if version is None:
                a["pv"].pop("fingerprint_version")
            else:
                a["pv"]["fingerprint_version"] = version
            a["pv"]["voice_fingerprint"]["rules"] = "0" * 64
            _forge(k, "facts", a)
            with self.subTest(version=version):
                c = {x.name: x for x in PC.evaluate(k.piece).conds}["facts artifact for the current draft"]
                self.assertEqual((c.ok, c.detail), (False, "stored by an older pv, run the audit again"))
                r = self.pv("audit", "status", "--draft", k.draft)
                line = next(ln for ln in r.stdout.splitlines() if ln.startswith("facts "))
                self.assertIn("stale, stored by an older pv, run the audit again", line)
                self.assertNotIn("rules", r.stdout + c.detail)
        # Under the same version a real change keeps its words.
        k.ingest_all()
        k.store.rule_add({"id": "r-no-honestly", "title": "No honestly", "statement": "Drop honestly.",
                          "kind": "ban", "severity": "warn", "scope": "sentence",
                          "patterns": [{"regex": r"\bhonestly\b", "flags": "i", "note": ""}]})
        c = {x.name: x for x in PC.evaluate(k.piece).conds}["facts artifact for the current draft"]
        self.assertEqual(c.detail, "the rules of the voice changed since it was read, so a new audit is due")


# 48. Wording ----------------------------------------------------------------------------------------------

class Wording(Base):
    def test_a_reason_reads_on_after_because(self):
        for given, shown in (("The steps carry it.", "the steps carry it."), ("I soak it.", "I soak it."),
                             ("API calls read alike.", "API calls read alike."), ("GitHub says so.", "GitHub says so."),
                             ('"Quoted" first.', '"quoted" first.'), ("already lower.", "already lower."),
                             ("", ""), ("A", "a")):
            self.assertEqual(PC.after_because(given), shown, given)
        self.assertEqual(PC.overall_reasons({"reasons": ["One reason.", "Two reasons."]}), "one reason; two reasons.")

    def test_facts_on_the_author_word(self):
        self.assertEqual(PC.unchecked_line([("F1", "author"), ("F2", "author")]),
                         "2 facts rest on the author's word (F1, F2)")
        self.assertEqual(PC.unchecked_line([("F1", "author"), ("F5", "web"), ("F6", "odd")]),
                         "1 fact rests on the author's word (F1); 1 fact rests on a web page pv does not fetch (F5); "
                         "1 fact rests on a source pv could not check (F6)")

    def test_one_of_one_prose_paragraph(self):
        k = self.k
        k.draft.write_text("# Notes\n\nI soak the stone in water for ten minutes before the first stroke so it "
                           "keeps cutting the steel.\n", encoding="utf-8")
        a = k.artifact("voice")
        a["paragraphs"][0].update(would_author_write_it="cannot tell", why="The corpus has no soaking passage.")
        self.assertIn("overall.answer is yes, but 1 of 1 prose paragraph is cannot tell, more than a third",
                      self.rejected("voice", a))

    def test_priority_is_a_plain_sentence(self):
        self.rebrief(lambda b: b.update(priority=["facts", "voice", "length"]), approve=False)
        r = self.pv("brief", "show", "--piece", "whetstone")
        self.assertIn("- Priority: when they conflict, length gives way first, voice next and facts last.",
                      r.stdout.splitlines())
        self.assertNotIn("last to first", r.stdout)

    def test_json_output_round_trips_a_character_beyond_the_basic_plane(self):
        # A tag character is escaped as a surrogate pair, so the JSON reads back as the value pv stored.
        v = {"why": "a\U000E0041b\u202ec\x1b"}
        t = PC.safe_json(v)
        self.assertEqual(json.loads(t), v)
        self.assertNotIn("\U000E0041", t)
        self.assertIn("\\udb40\\udc41", t)

    def test_audit_status_says_external_is_not_required(self):
        r = self.pv("audit", "status", "--draft", self.k.draft)
        self.assertIn("external      not required, external.enabled is false", r.stdout.splitlines())


# 49. The gate's check runs under the time limit ---------------------------------------------------------

@unittest.skipUnless(hasattr(os, "fork"), "the time limit needs a child process")
class GateTimeLimit(Base):
    def test_a_slow_detector_gives_u_timeout_and_never_hangs_the_gate(self):
        k = self.k
        k.store.dial_set("limits.check_seconds", 2)
        # The corpus habits are read once and cached; only the read of the draft is meant to be slow here.
        k.store.habit_profile()
        real = C.run_detectors

        def slow(*a, **kw):
            time.sleep(30)
            return real(*a, **kw)
        C.run_detectors = slow
        try:
            t = time.time()
            res = PC.evaluate(k.piece)
            took = time.time() - t
        finally:
            C.run_detectors = real
        self.assertLess(took, timing.deadline(15, ceiling=29))
        c = {x.name: x for x in res.conds}["pv check has zero block findings"]
        self.assertFalse(c.ok)
        self.assertTrue(c.detail.startswith("1 block"), c.detail)
        ctx = PC.Ctx(k.piece, k.d())
        C.run_detectors = slow
        try:
            codes = [f["code"] for f in ctx.check.findings]
        finally:
            C.run_detectors = real
        self.assertIn("U-TIMEOUT", codes)

    def test_the_pack_reads_the_corpus_through_the_store(self):
        self.assertTrue(hasattr(self.k.store, "corpus_for_packs"))
        self.assertNotIn("hasattr", PK.corpus_for_packs.__code__.co_names)


if __name__ == "__main__":
    unittest.main()
