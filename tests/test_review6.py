"""The sixth review: a limit on every command, the worker that holds it, habits, soft wraps and L-TRIAD."""

import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from helpers import FIXTURES, HERMETIC_ENV, L, L2, PV, ROOT, run_pv, slack

from plainvoice import bound, cli, detect
from plainvoice import check as C
from plainvoice import segment as S
from plainvoice.check import check_text, check_text_bounded, default_rules
from plainvoice.voice import FAIL_HINT, Store, compute_capture, isolated_findings, validate_dials

SLOW_RULE = {"id": "r-slow", "title": "Slow", "statement": "Cut it.", "kind": "ban", "severity": "warn",
             "scope": "sentence", "origin": "author", "patterns": [{"regex": "(a+)+$", "flags": ""}]}
STUCK = "Third " + "a" * 40 + "b line."

# A sitecustomize that plants a read that never ends, in every interpreter pv starts (the process the
# user runs and a worker started as python -m plainvoice._worker). PV_TEST_PLANT picks the plant and
# PV_TEST_MARK names a file the plant creates when it is entered.
PLANT = '''
import os, sys
if os.environ.get("PV_TEST_CLOCK"):
    # How long the command took by its own clock, from interpreter start to a normal exit. Workers end
    # through os._exit, so only the process the user ran writes it.
    import atexit, time
    _t0, _pid = time.monotonic(), os.getpid()

    def _clock():
        if os.getpid() == _pid:
            with open(os.environ["PV_TEST_CLOCK"], "w") as fh:
                fh.write("%.3f" % (time.monotonic() - _t0))
    atexit.register(_clock)
plant = os.environ.get("PV_TEST_PLANT")
if plant:
    sys.path.insert(0, os.environ["PV_TEST_LIB"])

    def mark():
        open(os.environ["PV_TEST_MARK"], "a").close()
    if plant == "segment":
        from plainvoice import segment as S

        def slow_segment(text, *a, **kw):
            mark()
            while True:
                pass
        S.segment = slow_segment
    elif plant == "detector":
        from plainvoice import detect as D

        def slow(ctx):
            mark()
            while True:
                pass
            yield
        D.FUNCS.insert(0, (("R-SLOW",), slow))
    elif plant == "gildetector":
        from plainvoice import detect as D

        def held(ctx):
            mark()
            sum(range(10 ** 13))  # one C call that holds the interpreter: no signal handler or thread can run
            yield
        D.FUNCS.insert(0, (("R-HELD",), held))
    elif plant == "threads":
        import threading
        from plainvoice import detect as D

        def names(ctx):
            with open(os.environ["PV_TEST_MARK"], "w") as fh:
                fh.write(" ".join(sorted(t.name for t in threading.enumerate())))
            return iter(())
        D.FUNCS.insert(0, (("R-THREADS",), names))
    elif plant in ("slowcorpus", "gilcorpus"):
        from plainvoice.voice import Store
        real = Store._profile_file

        def profile(text, *a):
            if "Third" in text:
                mark()
                if plant == "gilcorpus":
                    sum(range(10 ** 12))  # one C call that holds the interpreter: no timer can stop it
                while True:
                    pass
            return real(text, *a)
        Store._profile_file = staticmethod(profile)
    elif plant == "flood":
        from plainvoice import detect as D

        def flood(ctx):
            mark()
            n = len(ctx.doc.source) // 2
            k = 0
            try:
                for k in range(int(os.environ["PV_TEST_FLOOD"])):
                    a = 2 * (k % n)
                    yield D.Hit("R-FLOOD", "warn", a, min(len(ctx.doc.source), a + 1 + k // n), "x", "y")
            finally:
                with open(os.environ["PV_TEST_MARK"], "w") as fh:
                    fh.write(str(k + 1))  # how many it made before pv closed it
        D.FUNCS.insert(0, (("R-FLOOD",), flood))
'''


def subcommands(parser, prefix=()):
    """Every command path the parser defines, such as ('voice', 'show') or ('check',)."""
    found = []
    for action in parser._actions:
        if action.__class__.__name__ == "_SubParsersAction":
            for name, sub in action.choices.items():
                path = prefix + (name,)
                if sub.get_default("func") is not None:
                    found.append(path)
                found.extend(subcommands(sub, path))
    return found


def children(pid):
    """Pids whose parent is pid, from ps (Linux and macOS)."""
    out = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True).stdout
    return [int(a) for a, b in (line.split() for line in out.splitlines() if line.strip()) if int(b) == pid]


def alive(pid):
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(out) and not out.startswith("Z")


class Limits(unittest.TestCase):
    def test_the_command_dial(self):
        self.assertEqual(C.command_seconds(None), 60)
        self.assertEqual(C.command_seconds({"limits": {"command_seconds": 9}}), 9)
        self.assertEqual(C.command_seconds({"limits": {"command_seconds": 900}}), 600)
        self.assertEqual(C.command_seconds({"limits": {"command_seconds": 1}}), 5)
        for bad in (4, 601, "60", True, None):
            errs, _ = validate_dials(C.deep_merge(C.default_dials(), {"limits": {"command_seconds": bad}}))
            self.assertIn("dial limits.command_seconds must be a number from 5 to 600", errs)
        for good in (5, 60, 600, 7.5):
            errs, _ = validate_dials(C.deep_merge(C.default_dials(), {"limits": {"command_seconds": good}}))
            self.assertEqual(errs, [])


# How to run each core command in EveryCommand. Every module under lib/plainvoice and every test module may
# have a RECIPES mapping like this one for the commands it adds; all_recipes merges them. A key is the command
# path as subcommands() gives it. A value is the list of arguments after it, or a callable taking (work, places)
# that may write files into the work directory and returns that list. Each argument is formatted with places:
# {dir} is the work directory of the run (the voice is at {dir}/voice and PLAINVOICE_HOME points there),
# {draft} a two-line draft, {flag} a flag id, {rule} a rule id, {corpus_file} a corpus file name, {key} and
# {artifact} a reader key and artifact, {new} a file to add to the corpus and {source} a directory to import.
# A callable may instead return {"args": [...], "project": directory}: the command then runs in that directory,
# with CLAUDE_PROJECT_DIR naming it, so a command that reads a project's records reads that one and no other.
RECIPES = {
    ("voice", "path"): [],
    ("voice", "init"): ["--name", "Other", "--summary", "Plain.", "--voice", "{dir}/other"],
    ("voice", "validate"): [],
    ("voice", "metrics"): [],
    ("voice", "show"): [],
    ("voice", "import-source"): ["{source}"],
    ("corpus", "add"): ["{new}"],
    ("corpus", "list"): [],
    ("corpus", "remove"): ["{corpus_file}"],
    ("rule", "add"): ["--id", "r-new", "--title", "New", "--statement", "Say it.", "--kind", "ban",
                      "--severity", "warn", "--scope", "sentence", "--pattern", "\\bwhatever\\b"],
    ("rule", "update"): ["{rule}", "--title", "Renamed"],
    ("rule", "list"): [],
    ("teach", "add"): ["--text", L2],
    ("teach", "link"): ["{flag}", "--rule", "{rule}"],
    ("dials", "show"): [],
    ("dials", "get"): ["limits.check_seconds"],
    ("dials", "set"): ["rhythm.short_words", "7"],
    ("dials", "add"): ["lexicon.own_phrases", "with that in mind"],
    ("dials", "remove"): ["floor.banned_phrases", "nothing here"],
    ("segment",): ["{draft}"],
    ("metrics",): ["{draft}", "--against-voice"],
    ("check",): ["{draft}"],
    ("eval",): [],
    ("eval", "reader-doc"): ["--out", "{dir}/doc.md", "--key", "{dir}/k.json"],
    ("eval", "score-reader"): ["--key", "{key}", "--artifact", "{artifact}"],
}
# Core commands that only list the corpus: a file they cannot read is left out with a warning, exit 0.
LEAVE_OUT = {("voice", "show"), ("corpus", "list")}


def all_recipes():
    """Every RECIPES mapping found in a module under lib/plainvoice or in a test module, merged."""
    import importlib
    import pkgutil
    import plainvoice
    found = {}
    names = ["plainvoice." + m.name for m in pkgutil.iter_modules(plainvoice.__path__) if not m.name.startswith("_")]
    names += sorted(p.stem for p in Path(__file__).parent.glob("test_*.py"))
    for name in names:
        mod = sys.modules.get(name) or importlib.import_module(name)
        rec = getattr(mod, "RECIPES", None)
        if isinstance(rec, dict):
            for k, v in rec.items():
                found.setdefault(tuple(k), v)
    return found


class EveryCommand(unittest.TestCase):
    """A read that never ends stops every command that makes one, within its limit plus two seconds."""

    CHECK, COMMAND = 2, 5

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        (cls.dir / "site").mkdir()
        (cls.dir / "site" / "sitecustomize.py").write_text(PLANT, encoding="utf-8")
        cls.template = cls.dir / "voice"
        s = Store(cls.template)
        s.init("Synthetic", summary="Plain.")
        s.import_source(FIXTURES / "voice_source_synth")
        s.dial_set("limits.check_seconds", cls.CHECK)
        s.dial_set("limits.command_seconds", cls.COMMAND)
        items = s.items()
        cls.flag_id = next(i["id"] for i in items if i["_kind"] == "flag")
        cls.rule_id = s.rules()[0]["id"]
        cls.corpus_file = s.index()[0]["file"]
        cls.draft = cls.dir / "draft.md"
        cls.draft.write_text(L + "\n\n" + L2 + "\n", encoding="utf-8")
        key = cls.dir / "key.json"
        art = cls.dir / "artifact.json"
        key.write_text(json.dumps({"planted": 0, "corpus": 0, "items": []}), encoding="utf-8")
        art.write_text(json.dumps({"findings": []}), encoding="utf-8")
        new = cls.dir / "new.md"
        new.write_text("I fixed the gate on Sunday with a new hinge.\n", encoding="utf-8")
        src = cls.dir / "source" / "pairs"
        src.mkdir(parents=True)
        (src / "gate.machine.md").write_text("The gate stands as a testament to careful work.\n", encoding="utf-8")
        (src / "gate.own.md").write_text("I fixed the gate on Sunday and it holds.\n", encoding="utf-8")
        cls.places = {"draft": str(cls.draft), "flag": cls.flag_id, "rule": cls.rule_id,
                      "corpus_file": cls.corpus_file, "key": str(key), "artifact": str(art), "new": str(new),
                      "source": str(cls.dir / "source")}
        cls.recipes = all_recipes()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_one(self, path, plant):
        work = Path(tempfile.mkdtemp(dir=self.dir))
        shutil.copytree(self.template, work / "voice")
        recipe = self.recipes[path]
        places = dict(self.places, dir=str(work))
        got = recipe(work, places) if callable(recipe) else recipe
        project = None
        if isinstance(got, dict):
            project, got = got.get("project"), got["args"]
        args = [str(a).format(**places) for a in got]
        env = dict(os.environ)
        env.update(HERMETIC_ENV)
        env.pop("CLAUDE_PROJECT_DIR", None)
        if project is not None:
            env["CLAUDE_PROJECT_DIR"] = str(project)
        env.update({"PLAINVOICE_HOME": str(work / "voice"), "PLAINVOICE_CACHE": str(work / "cache"),
                    "PYTHONPATH": str(self.dir / "site"), "PV_TEST_LIB": str(ROOT / "lib"),
                    "PV_TEST_MARK": str(work / "entered"), "PV_TEST_CLOCK": str(work / "clock")})
        if plant:
            env["PV_TEST_PLANT"] = plant
        # A command that does not stop is killed here and fails the sweep with TimeoutExpired.
        r = subprocess.run([sys.executable, str(PV)] + list(path) + args, capture_output=True, text=True, env=env,
                           timeout=60, cwd=str(project) if project is not None else None)
        try:
            took = float((work / "clock").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            took = float("inf")  # the command did not end through a normal exit
        return r, took, (work / "entered").exists()

    def test_every_subcommand_has_a_recipe(self):
        missing = sorted(set(subcommands(cli.build_parser())) - set(self.recipes))
        self.assertEqual(missing, [], "add a recipe for these commands to a RECIPES mapping (see all_recipes)")

    def _sweep(self, plant, expect_reads):
        paths = sorted(subcommands(cli.build_parser()))
        room = slack()
        with ThreadPoolExecutor(max_workers=6) as pool:
            plain = dict(zip(paths, pool.map(lambda p: self.run_one(p, None), paths)))
            slow = dict(zip(paths, pool.map(lambda p: self.run_one(p, plant), paths)))
        read = {path for path in paths if slow[path][2]}
        for path in paths:
            r, took, entered = slow[path]
            base = plain[path][0]
            with self.subTest(command=" ".join(path)):
                # The command's own clock, from the start of its interpreter, so the time a loaded machine
                # takes to start the process does not count. That time is the same with or without the plant.
                # Six commands run at once, so the machine's load is measured too (see slack).
                self.assertLessEqual(took, self.COMMAND + 2 + room, r.stderr)
                if entered:
                    if path in LEAVE_OUT or (r.returncode == 0 and path not in RECIPES):
                        # A command that only lists the corpus leaves the file it cannot read out and says so.
                        self.assertEqual(r.returncode, 0, r.stderr)
                        self.assertTrue(re.search(r"^pv: warning: corpus file \S+ ", r.stderr, re.M), r.stderr)
                    else:
                        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
                        # A core command stops the read itself and says which limit it hit. "pv's reader stopped
                        # unexpectedly" would mean the last backstop ended it. A command another module adds may
                        # also end with pv's reader running out of memory.
                        said = r"could not read|the command ran out" + ("" if path in RECIPES else "|pv's reader")
                        self.assertTrue(re.search(r"^pv: (%s)" % said, r.stderr, re.M), r.stderr)
                    if path == ("check",):
                        self.assertEqual(r.returncode, 1)
                        self.assertIn("U-TIMEOUT block", r.stdout)
                else:
                    self.assertEqual(r.returncode, base.returncode, "with the plant:\n%s\nwithout it:\n%s"
                                     % (r.stderr, base.stderr))
        # The core commands are pinned; a command another module adds is held to the rules above.
        self.assertEqual(sorted(read & set(RECIPES)), sorted(expect_reads))
        return slow

    def test_a_segment_that_never_ends(self):
        # corpus remove recomputes the voice metrics after the corpus changed (the piece workspace's cli), so it
        # reads the corpus too.
        self._sweep("segment", [("check",), ("corpus", "list"), ("corpus", "remove"), ("eval",),
                                ("eval", "reader-doc"), ("metrics",), ("segment",), ("teach", "add"),
                                ("voice", "import-source"), ("voice", "metrics"), ("voice", "show")])

    def test_a_detector_that_never_ends(self):
        self._sweep("detector", [("check",), ("eval",), ("teach", "add"), ("voice", "import-source")])


class Worker(unittest.TestCase):
    """The bound holds through the worker that forks and through the one started as a fresh interpreter."""

    MODES = ("", "subprocess", "subprocess,thread-timer,no-pdeathsig")

    def bounded(self, mode, text, **kw):
        with mock.patch.dict(os.environ, {"PV_WORKER": mode}):
            return check_text_bounded(text, **kw)

    def test_a_read_that_finishes_matches_check_text(self):
        text = (FIXTURES / "bad_draft.md").read_text(encoding="utf-8")
        want = check_text(text)
        for mode in self.MODES:
            with self.subTest(mode=mode):
                got = self.bounded(mode, text, seconds=60)
                self.assertFalse(got.timed_out)
                self.assertEqual(got.findings, want.findings)
                self.assertEqual(got.to_json(), want.to_json())

    def test_a_timeout_keeps_the_finished_findings_in_every_mode(self):
        text = "It broke — badly.\n\nSecond paragraph here.\n\n" + STUCK + "\n"
        for mode in self.MODES:
            with self.subTest(mode=mode):
                # What starting a reader costs on this machine right now (see slack): the limit binds the
                # read, not the start of a fresh interpreter on a busy machine.
                room = slack()
                # Four seconds, so a reader that starts slowly on a busy machine still gets to line 5 in time.
                started = time.monotonic()
                res = self.bounded(mode, text, seconds=4, rules=default_rules() + [SLOW_RULE])
                # A thread timer cannot stop a regex, so there the watching process stops it, GRACE later.
                late = bound.GRACE if "thread-timer" in mode else 0
                self.assertLess(time.monotonic() - started, 4 + 1 + late + room)
                self.assertTrue(res.timed_out)
                codes = [f["code"] for f in res.findings]
                self.assertIn("F-DASH", codes)
                stop = [f for f in res.findings if f["code"] == "U-TIMEOUT"]
                self.assertEqual([(f["line"], f["severity"]) for f in stop], [(5, "block")])

    def test_pv_check_in_each_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"PLAINVOICE_HOME": str(Path(tmp) / "voice")}
            run_pv("voice", "init", "--name", "Synthetic", "--summary", "Plain.", env=env)
            run_pv("rule", "add", "--id", "r-slow", "--title", "Slow", "--statement", "Cut it.", "--kind", "ban",
                   "--severity", "warn", "--scope", "sentence", "--flags", "", "--pattern", "(a+)+$", env=env)
            run_pv("dials", "set", "limits.check_seconds", "2", env=env)
            draft = Path(tmp) / "d.md"
            draft.write_text("It broke — badly.\n\n" + STUCK + "\n", encoding="utf-8")
            for mode in self.MODES:
                with self.subTest(mode=mode):
                    # pv, its reader and its report cost twice what one reader costs (see slack).
                    room = 2 * slack()
                    started = time.monotonic()
                    r = run_pv("check", draft, env=dict(env, PV_WORKER=mode))
                    # A thread timer cannot stop a regex, so there the watching process stops it, GRACE later.
                    late = bound.GRACE if "thread-timer" in mode else 0
                    self.assertLess(time.monotonic() - started, 2 + 1 + late + room)
                    self.assertEqual(r.returncode, 1, r.stderr)
                    self.assertIn("L3 U-TIMEOUT block", r.stdout)
                    self.assertIn("L1 F-DASH block", r.stdout)
                    self.assertIn("pv: could not read %s at line 3 in 2 seconds" % draft, r.stderr)

    def test_an_error_in_the_reader_reaches_the_caller(self):
        for mode in self.MODES:
            with self.subTest(mode=mode), self.assertRaises(TypeError):
                self.bounded(mode, "A line.", seconds=10, lines=("a", "b"))

    def test_a_reader_that_dies_is_one_u_error_block(self):
        def kill(ctx):
            os.kill(os.getpid(), signal.SIGKILL)
            return iter(())

        def leave(ctx):
            os._exit(3)
        text = "It broke — badly.\n\nSecond paragraph here.\n"
        for fn, why in ((kill, "signal 9"), (leave, "exit status 3")):
            with self.subTest(why=why), mock.patch.object(detect, "FUNCS", detect.FUNCS + [(("U-ERROR",), fn)]):
                res = self.bounded("", text, seconds=10)
                err = [f for f in res.findings if f["code"] == "U-ERROR"]
                self.assertEqual(len(err), 1)
                self.assertTrue(err[0]["message"].startswith("pv's reader stopped unexpectedly (%s)" % why),
                                err[0]["message"])
                self.assertNotIn("could not read", err[0]["message"])
                self.assertIn("F-DASH", [f["code"] for f in res.findings])
                self.assertEqual(res.exit_code, 1)

    def test_a_flood_is_capped_with_one_u_flood_block(self):
        n = 150000
        made = []

        def flood(ctx):
            for k in range(n):
                made.append(k)
                yield detect.Hit("R-FLOOD", "warn", 2 * k, 2 * k + 1, "x", "y")
        text = "x " * n
        with mock.patch.object(detect, "FUNCS", detect.FUNCS + [(("R-FLOOD",), flood)]):
            room = slack()
            started = time.monotonic()
            res = self.bounded("", text, seconds=20)
            took = time.monotonic() - started
            made.clear()
            here = check_text(text)
            made_here = len(made)
            every = len(check_text(text, max_findings=10 ** 9).findings)
        self.assertLess(took, 20 + 2 + room)
        floods = [f for f in res.findings if f["code"] == "U-FLOOD"]
        self.assertEqual(len(floods), 1)
        self.assertEqual(len(res.findings), C.MAX_FINDINGS + 1)
        self.assertGreater(every, C.MAX_FINDINGS + 100000)
        kept = C.MAX_FINDINGS - (len(here.findings) - 1 - sum(f["code"] == "R-FLOOD" for f in here.findings))
        # The read stops at the first finding past the cap: the flood made no more than it could keep, plus one.
        self.assertLessEqual(made_here, kept + 1)
        line = here.doc.line_of(2 * (made_here - 1))
        self.assertEqual(floods[0]["message"], "pv kept 20,000 findings and stopped reading at the next one, at "
                         "line %d; the draft may hold many more" % line)


MEASURE = """
import resource, subprocess, sys, time
started = time.monotonic()
r = subprocess.run(sys.argv[1:], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
took = time.monotonic() - started
sys.stdout.buffer.write(r.stdout)
sys.stderr.buffer.write(r.stderr)
print("\\nMEASURED %d %.3f %d" % (r.returncode, took, resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss),
      file=sys.stderr)
"""


class BigReads(unittest.TestCase):
    """A huge draft and a flood of findings come back within the read limit plus two seconds, under 300 MB."""

    def measure(self, draft, env):
        self.room = slack()
        r = subprocess.run([sys.executable, "-c", MEASURE, sys.executable, str(PV), "check", str(draft), "--no-voice"],
                           capture_output=True, text=True, env=env, timeout=120)
        code, took, kb = r.stderr.rsplit("MEASURED ", 1)[1].split()
        return r, int(code), float(took), int(kb)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.env = dict(os.environ)
        self.env.update(HERMETIC_ENV)
        self.env["PLAINVOICE_HOME"] = str(self.dir / "voice")

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_draft_of_a_million_and_a_half_dashes(self):
        unit = "a \u2014 b \u2013 c "
        draft = self.dir / "dashes.md"
        draft.write_text((unit * (1500000 // len(unit) + 1))[:1500000], encoding="utf-8")
        r, code, took, kb = self.measure(draft, self.env)
        self.assertLess(took, C.check_seconds(None) + 2 + self.room, r.stderr)
        self.assertLess(kb, 300 * 1024)
        self.assertEqual(code, 1)
        self.assertIn("U-FLOOD block", r.stdout)
        self.assertIn("pv kept 20,000 findings and stopped reading at the next one, at line 1", r.stdout)
        self.assertNotIn("U-TIMEOUT", r.stdout)

    def test_a_planted_flood_of_findings(self):
        (self.dir / "site").mkdir()
        (self.dir / "site" / "sitecustomize.py").write_text(PLANT, encoding="utf-8")
        draft = self.dir / "flood.md"
        draft.write_text("x " * 100000, encoding="utf-8")
        env = dict(self.env, PYTHONPATH=str(self.dir / "site"), PV_TEST_LIB=str(ROOT / "lib"),
                   PV_TEST_MARK=str(self.dir / "entered"), PV_TEST_PLANT="flood", PV_TEST_FLOOD="5000000")
        r, code, took, kb = self.measure(draft, env)
        self.assertTrue((self.dir / "entered").exists())
        # Five million planted findings cost what twenty thousand do, since the read stops at the cap. The plant
        # counts what it made, which a busy machine cannot blur the way it blurs a time.
        self.assertLessEqual(int((self.dir / "entered").read_text() or 0), C.MAX_FINDINGS + 1)
        self.assertLess(took, C.check_seconds(None) + 2 + self.room, r.stderr)
        self.assertLess(kb, 300 * 1024)
        self.assertEqual(code, 1, r.stderr)
        self.assertEqual(r.stdout.count("U-FLOOD block"), 1)
        self.assertIn("pv kept 20,000 findings and stopped reading at the next one", r.stdout)


class ParentDies(unittest.TestCase):
    """A reader never outlives the pv that started it.

    The limits are far longer than the test waits, so only the handling of a
    parent's death can empty the process group in time: a reader that merely
    runs to its own limit fails the test. Each way the reader learns of it
    has a case where it is the only one that can act.
    """

    READ_LIMIT = 60
    WAIT = 2

    def setUp(self):
        if not hasattr(signal, "SIGHUP"):
            self.skipTest("this platform has no SIGHUP to send")
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "site").mkdir()
        (self.dir / "site" / "sitecustomize.py").write_text(PLANT, encoding="utf-8")
        self.env = dict(os.environ)
        self.env.update(HERMETIC_ENV)
        self.env["PLAINVOICE_HOME"] = str(self.dir / "voice")
        run_pv("voice", "init", "--name", "Synthetic", "--summary", "Plain.", env=self.env)
        run_pv("rule", "add", "--id", "r-slow", "--title", "Slow", "--statement", "Cut it.", "--kind", "ban",
               "--severity", "warn", "--scope", "sentence", "--flags", "", "--pattern", "(a+)+$", env=self.env)
        self.draft = self.dir / "d.md"
        self.draft.write_text("Plain words open the draft.\n\n" + STUCK + "\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def limits(self, check, command):
        run_pv("dials", "set", "limits.command_seconds", str(command), env=self.env)
        run_pv("dials", "set", "limits.check_seconds", str(check), env=self.env)

    def kill_pv(self, mode, sig, plant=None):
        """Start pv check in a session of its own, send sig to pv once its reader is busy and return
        (seconds from start to the signal, seconds from start until the process group was empty or None)."""
        env = dict(self.env, PV_WORKER=mode)
        if plant:
            env.update(PYTHONPATH=str(self.dir / "site"), PV_TEST_LIB=str(ROOT / "lib"),
                       PV_TEST_MARK=str(self.dir / "entered"), PV_TEST_PLANT=plant)
        started = time.monotonic()
        # The process group of a new session holds pv and its reader and nothing else.
        p = subprocess.Popen([sys.executable, str(PV), "check", str(self.draft)], env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(self._reap, p)
        kids = []
        deadline = time.monotonic() + 10
        while not kids and time.monotonic() < deadline:
            time.sleep(0.1)
            kids = children(p.pid)
        self.assertTrue(kids, "pv started no reader")
        self.assertEqual({os.getpgid(k) for k in kids}, {p.pid})
        if plant:
            # The plant marks when the reader is inside it. A busy machine can take seconds to get there.
            entered = time.monotonic() + 30
            while not (self.dir / "entered").exists() and time.monotonic() < entered:
                time.sleep(0.05)
            self.assertTrue((self.dir / "entered").exists(), "the reader never reached the plant")
        time.sleep(1.0)  # the reader is now inside the slow read
        sent = time.monotonic() - started
        p.send_signal(sig)
        p.wait()
        return p, sent, started

    def wait_empty(self, p, until):
        while group_alive(p.pid) and time.monotonic() < until:
            time.sleep(0.05)
        return not group_alive(p.pid)

    def _reap(self, p):
        if group_alive(p.pid):
            os.killpg(p.pid, signal.SIGKILL)
        p.wait()

    def test_no_reader_survives_its_parent(self):
        # The reader is in a regular expression, which looks for signals every few thousand steps.
        self.limits(self.READ_LIMIT, 2 * self.READ_LIMIT)
        for mode in ("", "subprocess", "subprocess,no-pdeathsig"):
            for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGKILL):
                with self.subTest(mode=mode, signal=sig.name):
                    p, _, _ = self.kill_pv(mode, sig)
                    self.assertTrue(self.wait_empty(p, time.monotonic() + self.WAIT),
                                    "a reader outlived pv by %d seconds" % self.WAIT)

    def test_a_reader_that_holds_the_interpreter(self):
        # One C call that never lets go: the reader runs no handler and no thread. The kernel link ends it
        # when pv is killed; pv itself ends it when pv is told to stop. Without the kernel link the sentinel
        # process ends it (see bound._sentinel). With neither (Windows) only faulthandler's watchdog is
        # left, 2 * GRACE seconds after the command's budget.
        command = bound.COMMAND_SECONDS_RANGE[0]
        self.limits(command - 1, command)
        modes = ("", "subprocess", "subprocess,no-pdeathsig", "subprocess,thread-timer,no-pdeathsig")
        cases = [(m, s) for m in modes for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGKILL)]
        cases += [("subprocess,no-pdeathsig,no-sentinel", signal.SIGTERM),
                  ("subprocess,no-pdeathsig,no-sentinel", signal.SIGHUP)]
        for mode, sig in cases:
            with self.subTest(mode=mode, signal=sig.name):
                (self.dir / "entered").unlink(missing_ok=True)
                p, _, _ = self.kill_pv(mode, sig, plant="gildetector")
                self.assertTrue(self.wait_empty(p, time.monotonic() + self.WAIT),
                                "a reader outlived pv by %d seconds" % self.WAIT)
        with self.subTest(mode="subprocess,no-pdeathsig,no-sentinel", signal="SIGKILL"):
            (self.dir / "entered").unlink(missing_ok=True)
            p, sent, started = self.kill_pv("subprocess,no-pdeathsig,no-sentinel", signal.SIGKILL,
                                            plant="gildetector")
            self.assertTrue(group_alive(p.pid), "nothing should reach this reader before its watchdog")
            self.assertTrue(self.wait_empty(p, started + command + 2 * bound.GRACE + self.WAIT),
                            "the watchdog did not end the reader")

    def test_the_sentinel_ends_with_its_worker(self):
        # A worker that ends on its own takes its sentinel with it, so nothing is left in the group.
        env = dict(self.env, PV_WORKER="subprocess,no-pdeathsig")
        p = subprocess.Popen([sys.executable, str(PV), "check", str(self.draft), "--no-voice"], env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(self._reap, p)
        self.assertEqual(p.wait(timeout=60), 0)
        self.assertTrue(self.wait_empty(p, time.monotonic() + self.WAIT), "a sentinel outlived its worker")

    def run_worker_code(self, body):
        code = "import os, sys, time; sys.path.insert(0, %r); from plainvoice import bound\n" % str(ROOT / "lib") + body
        started = time.monotonic()
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
        return r, time.monotonic() - started

    def test_the_timer_looks_at_the_parent(self):
        # The pipe and the timer cover for each other above, so each is pinned here on its own.
        r, _ = self.run_worker_code("class W:\n    parent = os.getppid() + 1\nbound._W = W()\nbound._fire()\n"
                                    "sys.exit(0)")
        self.assertEqual(r.returncode, bound.EXIT_ORPHAN, r.stderr)

    def test_the_pipe_from_the_parent_closing_ends_the_worker(self):
        room = slack()
        r, took = self.run_worker_code("r, w = os.pipe()\nbound._lifeline(r)\nos.close(w)\ntime.sleep(20)\n"
                                       "sys.exit(0)")
        self.assertEqual(r.returncode, bound.EXIT_ORPHAN, r.stderr)
        self.assertLess(took, 10 + room)
        for mode in ("", "subprocess", "subprocess,thread-timer,no-pdeathsig"):
            with self.subTest(mode=mode):
                mark = self.dir / ("threads-%s" % mode.replace(",", "-"))
                env = dict(self.env, PV_WORKER=mode, PYTHONPATH=str(self.dir / "site"), PV_TEST_LIB=str(ROOT / "lib"),
                           PV_TEST_MARK=str(mark), PV_TEST_PLANT="threads")
                run_pv("check", str(self.draft), "--no-voice", env=env)
                self.assertIn("pv-lifeline", mark.read_text().split())

    def test_a_worker_whose_parent_is_already_gone_ends_at_once(self):
        # pv can die before its reader has asked the kernel to follow it; the reader looks once it has.
        code = ("import os, sys; sys.path.insert(0, %r); from plainvoice import bound; "
                "bound._die_with_parent(os.getppid() + 1 if os.getppid() > 1 else 2, set()); sys.exit(0)"
                % str(ROOT / "lib"))
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, bound.EXIT_ORPHAN, r.stderr)


def group_alive(pgid):
    """True while a process other than a zombie is in process group pgid."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    out = subprocess.run(["ps", "-A", "-o", "pgid=,stat="], capture_output=True, text=True).stdout
    return any(a == str(pgid) and not b.startswith("Z") for a, b in
               (line.split()[:2] for line in out.splitlines() if len(line.split()) >= 2))


class HabitReads(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        # The cache stays the suite's own, so this process and every pv it runs see the same one.
        self.env = {"PLAINVOICE_HOME": str(self.dir / "voice")}
        self.store = Store(self.dir / "voice")
        self.store.init("Synthetic", summary="Plain.")
        self.store.rule_add(dict(SLOW_RULE, patterns=[{"regex": "(a+)+$", "flags": "", "note": ""}]))
        self.store.dial_set("limits.check_seconds", 2)
        self.add("good.md", L + "\n")
        self.add("stuck.md", "A line of my own.\n\n" + STUCK + "\n")
        self.draft = self.dir / "d.md"
        self.draft.write_text(L2 + "\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, name, text):
        f = self.dir / name
        f.write_text(text, encoding="utf-8")
        self.store.corpus_add(f, "own-hand", "general")

    def test_a_corpus_file_that_cannot_be_read_is_named_and_left_out(self):
        note = "corpus file stuck.md could not be read in 2 seconds and is left out of the habits"
        hint = "; it failed 3 times in a row: " + FAIL_HINT
        # Never cached. Each check reads the file again, says the same and exits by the draft's findings.
        for run in (1, 2, 3):
            with self.subTest(run=run):
                started = time.monotonic()
                r = run_pv("check", self.draft, "--json", env=self.env)
                self.assertGreater(time.monotonic() - started, 2)
                self.assertEqual(r.returncode, 0, r.stderr)
                want = note + (hint if run == 3 else "")
                self.assertIn("pv: warning: " + want + "\n", r.stderr)
                self.assertEqual(r.stderr.count(note), 1)
                self.assertIn(want, json.loads(r.stdout)["warnings"])
        show = run_pv("voice", "show", env=self.env)
        self.assertEqual(show.returncode, 0, show.stderr)
        self.assertIn("left out: " + note + hint, show.stdout)
        js = run_pv("voice", "show", "--json", env=self.env)
        self.assertEqual(js.returncode, 0)
        self.assertEqual(json.loads(js.stdout)["left_out"], [{"file": "stuck.md", "note": note + hint}])
        listing = run_pv("corpus", "list", env=self.env)
        self.assertEqual(listing.returncode, 0)
        self.assertIn("stuck.md  own-hand, general, 8 words, left out of the habits", listing.stdout)
        files = run_pv("corpus", "list", "--json", env=self.env)
        self.assertEqual(files.returncode, 0)
        self.assertEqual([f.get("left_out") for f in json.loads(files.stdout)["files"]], [None, note + hint])

    def _planted(self, plant):
        site = self.dir / "site"
        site.mkdir(exist_ok=True)
        (site / "sitecustomize.py").write_text(PLANT, encoding="utf-8")
        return dict(self.env, PYTHONPATH=str(site), PV_TEST_LIB=str(ROOT / "lib"),
                    PV_TEST_MARK=str(self.dir / "entered"), PV_TEST_PLANT=plant)

    def test_a_failure_is_read_again_once_its_cause_is_gone(self):
        self.store.rules_file.write_text("[]\n", encoding="utf-8")  # only the plant is slow
        planted = self._planted("slowcorpus")
        r = run_pv("check", self.draft, env=planted)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("pv: warning: corpus file stuck.md could not be read in 2 seconds", r.stderr)
        self.assertEqual(self.store.habit_left_out(), {"stuck.md": "corpus file stuck.md could not be read in 2 "
                                                                   "seconds and is left out of the habits"})
        # Nothing about the file, the rules, the dials or pv changed, so only a cache that keeps failures
        # would keep it out now.
        r = run_pv("check", self.draft, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("stuck.md", r.stderr)
        self.assertEqual(self.store.habit_left_out(), {})
        self.assertEqual(json.loads(run_pv("voice", "show", "--json", env=self.env).stdout)["left_out"], [])

    def test_a_read_that_cannot_be_stopped_is_marked_before_the_kill(self):
        self.store.rules_file.write_text("[]\n", encoding="utf-8")  # only the plant is slow
        planted = self._planted("gilcorpus")
        room = slack()
        started = time.monotonic()
        r = run_pv("check", self.draft, env=planted)
        self.assertLess(time.monotonic() - started, 2 + bound.GRACE + 3 + room)
        self.assertEqual(r.returncode, 1)
        self.assertIn("corpus file stuck.md", r.stderr)
        # The finding names the corpus file as the slow read (never the draft) and says how to fix that file.
        self.assertIn("U-TIMEOUT block", r.stdout)
        self.assertIn("pv could not read corpus file stuck.md in 2 seconds, so the draft was not checked", r.stdout)
        self.assertNotIn("could not read this draft", r.stdout)
        self.assertIn("fix: " + FAIL_HINT, r.stdout)
        marks = list(self.store._habit_dir().glob("*.killed"))
        self.assertEqual(len(marks), 1)
        # The next check leaves the file out at once instead of dying on it again: it never starts that read,
        # which the plant would mark, so no clock and no load decides this.
        for _ in range(2):
            (self.dir / "entered").unlink(missing_ok=True)
            r = run_pv("check", self.draft, env=planted)
            self.assertFalse((self.dir / "entered").exists(), "the marked file was read again")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("pv: warning: corpus file stuck.md could not be read in 2 seconds and is left out of "
                          "the habits; that read could not be stopped and ended a command", r.stderr)
            self.assertIn("or for a day; " + FAIL_HINT + "\n", r.stderr)
            self.assertEqual(r.stderr.count(FAIL_HINT), 1)
        show = run_pv("voice", "show", "--json", env=planted)
        self.assertEqual(show.returncode, 0, show.stderr)
        left = json.loads(show.stdout)["left_out"]
        self.assertEqual([x["file"] for x in left], ["stuck.md"])
        self.assertTrue(left[0]["note"].endswith("ended a command, so pv leaves the file out until it, the rules or "
                                                 "the dials change, or for a day; " + FAIL_HINT), left[0]["note"])

    def test_a_read_that_fails_is_left_out_with_its_reason(self):
        real = Store._profile_file

        def broken(text, *a):
            if "Third" in text:
                raise KeyError("boom")
            return real(text, *a)
        # The patch stays on for both calls: a failure is not cached, so habit_profile reads the file again,
        # and outside a worker nothing would stop the slow rule on it.
        with mock.patch.object(Store, "_profile_file", staticmethod(broken)):
            notes = self.store.habit_notes()
            self.assertEqual(notes, ["corpus file stuck.md could not be read (KeyError: 'boom') and is left out "
                                     "of the habits"])
            self.assertEqual(self.store.habit_profile()["files"], 1)

    def test_the_corpus_reads_stay_under_the_command_limit(self):
        for k in range(4):
            self.add("stuck%d.md" % k, "Line %d of mine.\n\n%s\n" % (k, STUCK))
        self.store.dial_set("limits.command_seconds", 5)
        names = ["stuck.md"] + ["stuck%d.md" % k for k in range(4)]
        room = slack()
        started = time.monotonic()
        r = run_pv("check", self.draft, env=self.env)
        self.assertLess(time.monotonic() - started, 5 + 2 + room)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("ran out", r.stderr)
        self.assertNotIn("U-TIMEOUT", r.stdout)  # the draft itself was read
        for name in names:
            self.assertTrue(re.search(r"^pv: warning: corpus file %s (could not be read in (2|the \d\.\d) seconds"
                                      r"( the command had left)? and is left out of the habits|is left out of the "
                                      r"habits because the command's 5 seconds \(limits.command_seconds\) were "
                                      r"nearly spent)$" % re.escape(name), r.stderr, re.M), r.stderr)
        # Nothing that failed is cached, so the next command, which has room for all of them, reads every file
        # again with its whole limit.
        self.store.dial_set("limits.command_seconds", 30)
        room = slack()
        started = time.monotonic()
        r = run_pv("check", self.draft, env=self.env)
        self.assertLess(time.monotonic() - started, 30 + 2 + room)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("nearly spent", r.stderr)
        notes = ["corpus file %s could not be read in 2 seconds and is left out of the habits" % n for n in names]
        for n in notes:
            self.assertIn("pv: warning: " + n, r.stderr)
        js = run_pv("voice", "show", "--json", env=self.env)
        self.assertEqual(js.returncode, 0, js.stderr)
        self.assertEqual(sorted(x["note"] for x in json.loads(js.stdout)["left_out"]), sorted(notes))


class ReadCodesAreNoCatch(unittest.TestCase):
    def test_teach_and_eval_do_not_count_a_read_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = Store(Path(tmp) / "voice")
            s.init("Synthetic", summary="Plain.")
            s.rule_add(dict(SLOW_RULE, patterns=[{"regex": "(a+)+$", "flags": "", "note": ""}]))
            with mock.patch.object(C, "DEFAULT_BOUNDED", True):
                with mock.patch.object(C, "check_seconds", lambda dials=None: 2):
                    res = C.check_with_voice(STUCK, s)
                    self.assertIn("U-TIMEOUT", [f["code"] for f in res.findings])
                    codes = {f["code"] for f in isolated_findings(STUCK, s)}
                    cap = compute_capture(s, STUCK)
            self.assertEqual(codes & set(detect.READ_CODES), set())
            self.assertEqual(sorted(codes), cap["check_codes"])
            self.assertEqual(cap["check_caught"], bool(codes))
        self.assertEqual(set(detect.READ_CODES), {"U-TIMEOUT", "U-ERROR", "U-TOOLONG", "U-FLOOD"})


ABBREVIATIONS = ("etc. No. Ave. Inc. Ltd. Co. Corp. min. est. p. ed. tel. Ph.D. Tab. Chap. e.g. i.e. vs. Dr. "
                 "Mr. Mrs. Ms. St. Mt. Jr. Sr. approx. dept. fig. Fig. vol. Vol. pp. cf. al. Jan. Feb. Aug. "
                 "Sept. Oct. Nov. Dec. Mon. Tue. a.m. p.m. U.S. Prof. Gen. Col. Rev. Sgt. Capt. ft. lb. oz. "
                 "hr. misc. ref.").split()


class SoftWraps(unittest.TestCase):
    WIDTHS = range(20, 100, 5)

    @staticmethod
    def paragraphs():
        text = (FIXTURES / "wrapped_honest.txt").read_text(encoding="utf-8")
        return [b.strip() for b in text.split("\n\n") if b.strip() and not b.lstrip().startswith("#")]

    def test_forty_honest_paragraphs_at_sixteen_widths(self):
        paras = self.paragraphs()
        self.assertEqual((len(paras), len(self.WIDTHS)), (40, 16))
        false = []
        for p in paras:
            want = [u.text for u in S.segment(p).units]
            for w in self.WIDTHS:
                wrapped = textwrap.fill(p, w, break_long_words=False, break_on_hyphens=False)
                got = [u.text for u in S.segment(wrapped).units]
                if got != want:
                    false.append((w, p[:40], len(got) - len(want)))
        self.assertEqual(false, [])

    def test_an_abbreviation_at_the_end_of_a_wrapped_line(self):
        self.assertGreaterEqual(len(ABBREVIATIONS), 58)
        split = []
        for abbr in ABBREVIATIONS:
            head = "The note we kept lists the parts by " + abbr
            p = head + " and the rest of this sentence goes on for a while longer. Then one more follows."
            want = len(S.segment(p).units)
            wrapped = textwrap.fill(p, len(head), break_long_words=False, break_on_hyphens=False)
            self.assertTrue(wrapped.split("\n")[0].endswith(abbr), wrapped)
            if len(S.segment(wrapped).units) != want:
                split.append(abbr)
        self.assertEqual(split, [])

    def test_the_reviewers_two_lines(self):
        for text in ("hinges, brackets, etc.\nin bulk crates.", "Fifth Ave.\nand Main St."):
            with self.subTest(text=text):
                self.assertEqual(len(S.segment(text).units), 1)

    def test_one_sentence_per_line_still_splits(self):
        doc = S.segment("The build passed on the first try.\nthen the deploy went out.\nwhy did it work?\nno one knows")
        self.assertEqual(len(doc.units), 4)
        lines = ["the parser reads every line and writes it out to the log."] * 2000
        self.assertEqual(len(S.segment("\n".join(lines)).units), 2000)
        varied = "\n".join(("the parser reads every line." if k % 2 else "then it writes the log out to disk.")
                           for k in range(1400))
        self.assertEqual(len(S.segment(varied).units), 1400)

    def test_a_huge_hard_wrapped_lowercase_paragraph_splits_or_blocks(self):
        words = ("the parser reads every line and writes it out. then it stops and waits for more input "
                 "from the queue. ") * 1050
        para = textwrap.fill(words.strip(), 72)
        self.assertGreater(len(para.split()), 16000)
        res = check_text(para)
        many = len(res.doc.units) > 100
        blocked = any(f["code"] == "U-TOOLONG" and f["severity"] == "block" for f in res.findings)
        self.assertTrue(many or blocked)


class TriadParse(unittest.TestCase):
    OLD = re.compile(r"^(?P<a>[^,;:]+?),\s+(?P<b>[^,;:]+?),?\s+(?:and|or)\s+(?P<c>[^,;:]+)$")

    def test_the_parse_is_the_old_match(self):
        rnd = random.Random(11)
        toks = ["a", "b", "x", "and", "or", "an", "o", " ", "  ", "   ", ", ", ",", ";", ":", "\t", "\n", "ands",
                " and ", " or ", " ", ",  ", "and ", " or"]
        matched = 0
        for _ in range(40000):
            s = "".join(rnd.choice(toks) for _ in range(rnd.randint(1, 14)))
            m = self.OLD.match(s)
            want = (m.group("a"), m.group("b"), m.group("c")) if m else None
            self.assertEqual(detect.triad_parts(s), want, repr(s))
            matched += bool(m)
        self.assertGreater(matched, 500)

    def test_it_is_linear(self):
        text = ("Alpha, beta and gamma and delta" + " and x" * 4000)[:20000] + ","
        t = time.process_time()
        detect.triad_parts(text)
        self.assertLess(time.process_time() - t, 0.1)
        self.assertEqual(detect.triad_parts("The service owns its data, exposes an API and publishes events"),
                         ("The service owns its data", "exposes an API", "publishes events"))


def _reference_count_words(text):
    """count_words as it was before it became two regex scans."""
    n = 0
    for t in S.RE_WORD_PIECE.findall(text):
        if len(t) == 1 and S.RE_ANY_CJK.match(t):
            n += 1
        elif any(c.isalnum() or c in S.PLACEHOLDERS for c in t):
            n += 1
    return n


def _reference_mask_inline(seg, base, doc):
    """segment._mask_inline as it was before each pattern got its character test.

    The escapes follow CommonMark 2.4 as segment does: a backslash escapes
    the character after it, so in '\\\\*' the second backslash is text. An
    escaped backtick opens no code span.
    """
    seg, escaped = S._unescape(seg)
    chars = list(seg)
    for a, b, _, _ in S.code_spans(seg, escaped):
        chars[a:b] = S.CODE_CH * (b - a)
    seg = "".join(chars)

    def url(m):
        doc.url_spans.append((base + m.start(), base + m.end()))
        return S.URL_CH * len(m.group(0))
    seg = S._sub_same_len(S.RE_AUTOLINK, seg, url)

    def link(m):
        return " " * len(m.group(1)) + m.group(2) + " " * len(m.group(3))
    seg = S._sub_same_len(S.RE_LINK, seg, link)
    seg = S._sub_same_len(S.RE_REFLINK, seg, link)
    seg = S._sub_same_len(S.RE_FOOTREF, seg, lambda m: " " * len(m.group(0)))

    def bare_url(m):
        t = m.group(0)
        keep = len(t.rstrip(".,;:!?)"))
        opened, closed = t.count("(", 0, keep), t.count(")", 0, keep)
        while keep < len(t) and t[keep] == ")" and opened > closed:
            keep += 1
            closed += 1
        doc.url_spans.append((base + m.start(), base + m.start() + keep))
        return S.URL_CH * keep + t[keep:]
    seg = S._sub_same_len(S.RE_URL, seg, bare_url)
    seg = S._sub_same_len(S.RE_EMAIL, seg, bare_url)
    seg = S._sub_same_len(S.RE_DOMAIN, seg, bare_url)
    seg = S._sub_same_len(S.RE_HTML_TAG, seg, lambda m: " " * len(m.group(0)))
    seg = S._sub_same_len(S.RE_EMPH, seg, lambda m: " " * len(m.group(0)))
    return seg.translate(S.QUOTE_MARKS)


MARKDOWN = ["word", "Word.", " ", "  ", "\n", "\n\n", "*", "**", "_", "__", "~~", "`", "``", "\\", "\\*", "<", ">",
            "<b>", "</b>", "[", "]", "(", ")", "[l](http://x.org)", "[r][1]", "[^n]", "https://a.b/c", "www.ex.com",
            "a@b.co", "x.com", ".", "@", "://", "- ", "1. ", "# ", "> ", "| a | b |\n|---|---|\n", "```\n", "\u2019",
            "\u201c", "\u2014", "e.g. ", "\t", "\u6f22", "\u3001", "\ue000", "\u00e9", "\u0661", "\u00b2", "'"]


class FasterReads(unittest.TestCase):
    """The shortcuts that made the reads faster give exactly what the plain code gave."""

    def test_count_words(self):
        rnd = random.Random(5)
        for _ in range(20000):
            t = "".join(rnd.choice(MARKDOWN) for _ in range(rnd.randint(0, 12)))
            self.assertEqual(S.count_words(t), _reference_count_words(t), repr(t))
        self.assertEqual(S.count_words("\u2014" * 20000 + " a"), 1)

    def test_the_inline_mask(self):
        rnd = random.Random(6)
        texts = [(FIXTURES / n).read_text(encoding="utf-8") for n in ("bad_draft.md", "wrapped_honest.txt")]
        texts += ["".join(rnd.choice(MARKDOWN) for _ in range(rnd.randint(1, 80))) for _ in range(1500)]
        for t in texts:
            got = S.segment(t)
            with mock.patch.object(S, "_mask_inline", _reference_mask_inline):
                want = S.segment(t)
            self.assertEqual(got.masked, want.masked, repr(t[:80]))
            self.assertEqual(got.url_spans, want.url_spans)
            self.assertEqual([(u.start, u.end, u.words) for u in got.units],
                             [(u.start, u.end, u.words) for u in want.units])

    def test_required_any(self):
        for pattern, lits in (("seamless(?:ly)?", ("seamless",)), ("delve|delving", ("delv",)),
                              ("(?:a )?(?:solid|strong) basis", (" basis",)),
                              ("(?:smooth|seamless) ride", (" ride",)),
                              ("(?:wealth|treasure trove) of", ("treasure trove", "wealth")),
                              ("a|bc", ()), ("x+", ()), ("(?:ab)*cd", ())):
            with self.subTest(pattern=pattern):
                self.assertEqual(detect.required_any(pattern, re.I), lits)

    def test_a_machine_entry_read_near_its_literals_finds_what_a_full_scan_finds(self):
        lex = detect.load_lexicon()
        rnd = random.Random(7)
        words = sorted({w for src in lex.machine_src for w in re.findall(r"[a-z']+", src.lower()) if len(w) > 1})
        glue = [" ", " ", "  ", "\n", "\n\n", "-", "'", ", ", ". ", "\ue000", "s ", "ing ", "x", "\u212a",
                " \n   ", "\t", " " * 40, "\n" + " " * 150 + "\n", " \n> "]
        texts = [(FIXTURES / "bad_draft.md").read_text(encoding="utf-8")]
        for _ in range(60):
            parts = [rnd.choice(words) + rnd.choice(glue) for _ in range(rnd.randint(5, 300))]
            texts.append("".join(p.upper() if rnd.random() < 0.1 else p for p in parts))
        texts.append(texts[-1].replace("s", "\u017f").replace("i", "\u0131"))
        found = 0
        for t in texts:
            folded = t.lower() if detect.plain_lower(t, t.lower()) else None
            for k, (rx, _) in enumerate(lex.machine):
                lits, window = lex.machine_need(k)
                if not window:
                    continue
                want = [m.span(1) for m in rx.finditer(t)]
                self.assertEqual([m.span(1) for m in detect.windowed_finditer(rx, t, lits, window, folded)], want,
                                 rx.pattern)
                self.assertEqual([m.span(1) for m in detect.windowed_finditer(rx, t, lits, window, None)], want)
                found += len(want)
        self.assertGreater(found, 300)


if __name__ == "__main__":
    unittest.main()
