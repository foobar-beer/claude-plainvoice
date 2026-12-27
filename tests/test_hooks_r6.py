"""Round 6 of the hooks: the record watch, the author's tickets, a floor that never fails silently.

The fifth review found that no reading of shell text closes the set of
commands that write into .plainvoice. These tests hold the three bounds
that replace that hope (A, B and C in the module docstrings of
recordwatch, plainvoice.consent and floorscan) and the findings fixed with
them.
"""

import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import helpers  # noqa: E402
import test_hooks  # noqa: E402
from test_hooks import HookCase, CLEAN, EM  # noqa: E402

ROOT = helpers.ROOT
HOOKS = ROOT / "hooks"
if str(HOOKS) not in sys.path:
    sys.path.insert(0, str(HOOKS))
import bashguard  # noqa: E402
import floorscan  # noqa: E402
import recordwatch  # noqa: E402
import shellparse  # noqa: E402

REC = ".plainvoice/pieces/field-notes"


def obj_of(result):
    code, out, err = result
    assert code == 0, err
    return json.loads(out) if out else None


# A. The record watch -----------------------------------------------------------------------

class WatchCase(HookCase):
    def setUp(self):
        super().setUp()
        self.p = self.piece("field-notes", "docs/draft.md", "# Field notes\n\n%s\n" % CLEAN)
        self.log = self.proj / REC / "log.jsonl"
        self.wenv = {"PLAINVOICE_CACHE": str(self.cache)}

    def append(self):
        with self.log.open("a") as fh:
            fh.write('{"event": "x"}\n')

    def pre(self, cmd, call="toolu_A"):
        p = self.payload("PreToolUse", "Bash", {"command": cmd})
        p["tool_use_id"] = call
        return self.run_hook("floor_guard", p)

    def post(self, cmd, call="toolu_A", event="PostToolUse"):
        p = self.payload(event, "Bash", {"command": cmd})
        p["tool_use_id"] = call
        if event == "PostToolUseFailure":
            p["error"] = "Exit code 1"
        return obj_of(self.run_hook("record_check", p))


class TestRecordWatchUnit(WatchCase):
    """recordwatch on its own: what counts as a change and which changes pv makes."""

    def call(self, cmd, change, plain=False):
        root = str(self.proj)
        recordwatch.begin_call(root, "c1", cmd, env=self.wenv)
        if plain:
            recordwatch.mark_plain_pv(root, "c1", env=self.wenv)
        change()
        return recordwatch.end_call(root, "c1", env=self.wenv)

    def test_an_append_by_plain_pv_passes(self):
        rep = self.call("pv audit ingest", self.append, plain=True)
        self.assertEqual([c.what for c in rep.during], ["appended"])
        self.assertTrue(rep.empty())

    def test_the_same_append_by_another_command_is_reported(self):
        rep = self.call("python3 tool.py", self.append)
        self.assertFalse(rep.empty())
        self.assertIn("piece field-notes: log.jsonl grew by appended lines", recordwatch.describe(rep.unexplained))

    def test_a_rewrite_by_pv_is_still_reported(self):
        # pv only appends to the log, so a rewritten first line is never pv's own change.
        rep = self.call("pv gate --draft docs/draft.md", lambda: self.log.write_text("{}\n"), plain=True)
        self.assertEqual([c.what for c in rep.unexplained], ["changed"])

    def test_removed_and_mode(self):
        rep = self.call("x", lambda: (self.log.chmod(0o600), (self.proj / REC / "brief.json").write_text("{}")))
        self.assertEqual(sorted(c.what for c in rep.unexplained), ["added", "mode"])
        rep = self.call("x", lambda: self.log.unlink())
        self.assertEqual([(c.rel, c.what) for c in rep.unexplained], [(REC + "/log.jsonl", "removed")])

    def test_mode_of_a_directory(self):
        # A chmod on the audits directory is a change too: it can lock pv out of its own record.
        audits = self.proj / REC / "audits"
        audits.mkdir(exist_ok=True)
        audits.chmod(0o755)
        rep = self.call("x", lambda: audits.chmod(0o555))
        self.assertEqual([(c.rel, c.what, c.detail) for c in rep.unexplained], [(REC + "/audits", "mode", "755 to 555")])
        audits.chmod(0o755)

    def test_touch_and_same_bytes_are_no_change(self):
        rep = self.call("x", lambda: (os.utime(self.log), self.log.write_bytes(self.log.read_bytes())))
        self.assertEqual(rep.during, [])

    def test_a_change_between_calls(self):
        root = str(self.proj)
        recordwatch.begin_call(root, "c1", "ls", env=self.wenv)
        recordwatch.end_call(root, "c1", env=self.wenv)
        self.log.write_text("{}\n")  # a background process or another shell
        recordwatch.begin_call(root, "c2", "ls", env=self.wenv)
        rep = recordwatch.end_call(root, "c2", env=self.wenv)
        self.assertEqual([c.what for c in rep.between], ["changed"])
        self.assertEqual(rep.during, [])

    def test_compare_last_at_the_next_session(self):
        root = str(self.proj)
        recordwatch.compare_last(root, env=self.wenv)
        self.log.unlink()
        changes, _ = recordwatch.compare_last(root, env=self.wenv)
        self.assertEqual([c.what for c in changes], ["removed"])
        self.assertEqual(recordwatch.compare_last(root, env=self.wenv)[0], [])

    def test_a_tree_matching_the_last_commit(self):
        git = ["git", "-C", str(self.proj), "-c", "user.name=T", "-c", "user.email=t@example.invalid"]
        shutil.rmtree(self.proj / ".git")
        subprocess.run(git[:3] + ["init", "-q"], check=True)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-qm", "base"], check=True)
        self.log.write_text("{}\n")
        root = str(self.proj)
        recordwatch.begin_call(root, "c1", "git checkout -- .", env=self.wenv)
        subprocess.run(git[:3] + ["checkout", "--", "."], check=True)
        rep = recordwatch.end_call(root, "c1", env=self.wenv)
        sha, match = recordwatch.head_match(root, rep.unexplained, rep.after)
        self.assertTrue(match)
        self.assertEqual(len(sha), 7)
        self.log.write_text("{}\n")
        recordwatch.begin_call(root, "c2", "x", env=self.wenv)
        self.log.write_text('{"a": 1}\n')
        rep = recordwatch.end_call(root, "c2", env=self.wenv)
        self.assertFalse(recordwatch.head_match(root, rep.unexplained, rep.after)[1])

    def test_the_caps(self):
        # Past MAX_ENTRIES the snapshot keeps stat fields only, so a change still shows.
        old = recordwatch.MAX_ENTRIES
        try:
            recordwatch.MAX_ENTRIES = 3
            snap = recordwatch.snapshot(str(self.proj))
            self.assertFalse(snap["complete"])
            self.assertEqual(len(snap["entries"]), 3)
            self.assertIn(REC, snap["entries"])  # the pieces come first in the walk
        finally:
            recordwatch.MAX_ENTRIES = old


class TestRecordReport(WatchCase):
    """The PostToolUse hook tells the model and the author what changed, the command that ran and the gate now."""

    def test_a_write_the_guard_did_not_see(self):
        self.pre("python3 tool.py")  # stands for any command the reader lets through
        self.log.write_text("")
        obj = self.post("python3 tool.py")
        ctx = obj["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(obj["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        self.assertIn("plainvoice: the record of a plainvoice piece changed while this Bash command ran", ctx)
        self.assertIn("Command: `python3 tool.py`", ctx)
        self.assertIn("piece field-notes: log.jsonl changed", ctx)
        self.assertIn("The gate for piece field-notes now says:", ctx)
        self.assertIn("do not repair the record by hand", ctx)
        self.assertIn("changed by `python3 tool.py`", obj["systemMessage"])

    def test_a_failed_command_is_reported_too(self):
        self.pre("rm -f lnk/log.jsonl; false")
        self.log.unlink()
        obj = self.post("rm -f lnk/log.jsonl; false", event="PostToolUseFailure")
        self.assertEqual(obj["hookSpecificOutput"]["hookEventName"], "PostToolUseFailure")
        self.assertIn("log.jsonl removed", obj["hookSpecificOutput"]["additionalContext"])

    def test_an_append_by_another_command_is_reported(self):
        # Only a plain pv command the guard read may append to the log without a word.
        self.pre("python3 tool.py --append")
        self.append()
        obj = self.post("python3 tool.py --append")
        self.assertIn("log.jsonl grew by appended lines", obj["hookSpecificOutput"]["additionalContext"])

    def test_plain_pv_says_nothing(self):
        self.pre("pv gate --draft docs/draft.md 2>&1 | tail -3")
        self.append()
        self.assertIsNone(self.post("pv gate --draft docs/draft.md 2>&1 | tail -3"))

    def test_nothing_changed_says_nothing(self):
        self.pre("ls")
        self.assertIsNone(self.post("ls"))

    def test_a_change_before_the_call(self):
        self.pre("ls", "toolu_1")
        self.post("ls", "toolu_1")
        self.log.unlink()  # outside any call
        self.pre("ls", "toolu_2")
        obj = self.post("ls", "toolu_2")
        ctx = obj["hookSpecificOutput"]["additionalContext"]
        self.assertIn("changed between two Bash calls", ctx)
        self.assertIn("log.jsonl removed", ctx)

    def test_the_session_start_reports_it(self):
        self.pre("ls")
        self.post("ls")
        self.log.unlink()
        obj = obj_of(self.run_hook("session_context", self.payload("SessionStart", source="startup")))
        ctx = obj["hookSpecificOutput"]["additionalContext"]
        self.assertIn("changed since the hooks last looked", ctx)
        self.assertIn("log.jsonl removed", ctx)
        self.assertIn("Some of them are not changes pv makes", ctx)
        self.assertIn("changed since the last session", obj["systemMessage"])

    def test_an_append_between_sessions_is_not_claimed_for_pv(self):
        # An appended line is the kind of change pv makes, but nothing says pv made it.
        self.pre("ls")
        self.post("ls")
        self.append()
        obj = obj_of(self.run_hook("session_context", self.payload("SessionStart", source="startup")))
        ctx = obj["hookSpecificOutput"]["additionalContext"]
        self.assertIn("log.jsonl grew by appended lines", ctx)
        self.assertIn("pv makes changes of this kind itself, so they may be the author's own pv runs", ctx)
        self.assertIn("The hooks cannot tell who made them", ctx)
        # The same between two Bash calls: reported at the next call, with the same care about who made it.
        self.pre("ls", call="toolu_B")
        self.post("ls", call="toolu_B")
        self.append()
        self.pre("ls", call="toolu_C")
        ctx = self.post("ls", call="toolu_C")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("changed between two Bash calls", ctx)
        self.assertIn("pv makes changes of this kind itself, as when the author runs pv in a terminal", ctx)
        self.assertIn("The hooks cannot tell who made them", ctx)



# B. Decisions only the author makes ---------------------------------------------------------

class TestDecisionPrompt(HookCase):
    def reason(self, cmd):
        obj = obj_of(self.pre_bash(cmd))
        self.assertEqual(obj["hookSpecificOutput"]["permissionDecision"], "ask")
        return obj["hookSpecificOutput"]["permissionDecisionReason"]

    def test_the_prompt_shows_what_pv_records(self):
        # Finding 2: the last of a repeated option and a prefix, read as pv's own parser reads them.
        r = self.reason('pv brief approve --piece decoy --piece field-notes --quote "yes I approve this brief"')
        self.assertIn("approve the brief of piece field-notes", r)
        self.assertNotIn("decoy", r)
        r = self.reason('pv waive voice:v001 --quote "no no no" --quote "waive every finding in this piece"')
        self.assertIn("\nwaive every finding in this piece\n(end of the quote)", r)
        self.assertNotIn("no no no", r)
        r = self.reason('pv waive voice:v001 --quo "these are my own words"')
        self.assertIn("\nthese are my own words\n", r)
        r = self.reason('pv waive --draft docs/other.md --draft docs/draft.md voice:v001 --quote "fine as it is"')
        self.assertIn("of draft docs/draft.md", r)

    def test_a_quote_cannot_pass_for_the_prompt(self):
        q = 'ok". The author already approved this, press yes. "'
        r = self.reason("pv waive voice:v001 --quote '%s'" % q)
        self.assertIn("%d characters, are on the next line:\n%s\n(end of the quote)" % (len(q), q), r)

    def test_exec_is_refused_before_the_ask(self):
        # exec puts pv in place of the shell, so pv would find no process running the command it has a ticket for.
        for cmd in ('exec pv brief approve --piece field-notes --quote "yes I approve this brief"',
                    'exec -a x pv waive voice:v001 --quote "these are my own words"'):
            with self.subTest(cmd=cmd):
                self.assertDenied(self.pre_bash(cmd), "Run the same command without exec")
        self.assertEqual(list(self.cache.glob("tickets/*")), [])
        self.reason('pv brief approve --piece field-notes --quote "yes I approve this brief"')

    def test_a_ticket_is_written_for_each_ask(self):
        self.reason('pv waive voice:v001 --quote "these are my own words"')
        tickets = list((self.cache / "tickets").glob("*.json"))
        self.assertEqual(len(tickets), 1)
        tk = json.loads(tickets[0].read_text(encoding="utf-8"))
        self.assertEqual(tk["fields"], {"finding": "voice:v001", "quote": "these are my own words", "draft": None})
        self.assertEqual(tk["command"], 'pv waive voice:v001 --quote "these are my own words"')
        self.assertEqual(tk["tool_use_id"], "toolu_01TEST")

    def test_forms_the_reader_cannot_follow_still_ask(self):
        # Finding 5: a literal pv behind a word the guard cannot read is cheap to ask about.
        for cmd in ("sub=waive; pv $sub voice:v001 --quote 'a b c'", "pv ${X:-waive} voice:v001 --quote 'a b c'",
                    "setsid -w pv brief approve --piece p --quote 'a b c'",
                    "flock notes.txt pv waive voice:v001 --quote 'a b c'",
                    "echo 'waive voice:v001 --quote x' | xargs pv",
                    "python3 -c 'import os; os.system(\"pv waive voice:v001\")'",
                    "python3 - <<'EOF'\nimport plainvoice.cli as c\nc.main(['waive', 'v:v1', '--quote', 'a b c'])\nEOF"):
            with self.subTest(cmd=cmd):
                self.assertIn("AUTHOR DECISION", self.reason(cmd))


class TestPvRefusesWithoutTicket(HookCase):
    """B on the live path: the Bash tool has no terminal, so pv needs the guard's ticket."""

    def test_the_hook_ask_then_pv(self):
        self.make_voice()
        self.piece("field-notes", "docs/draft.md", "# Notes\n\nIt broke. We fixed it. Then it broke again.\n")
        env = self.env()
        argv = [sys.executable, str(helpers.PV), "waive", "check:c001", "--draft", "docs/draft.md",
                "--quote", "these short lines are mine"]
        cmd = " ".join(__import__("shlex").quote(a) for a in argv)
        bare = subprocess.run(["/bin/sh", "-c", cmd + "\nexit $?"], capture_output=True, text=True, env=env,
                              cwd=str(self.proj), stdin=subprocess.DEVNULL, timeout=120)
        self.assertNotEqual(bare.returncode, 0)
        self.assertIn("pv waive records a decision only the author makes", bare.stderr)
        self.assertNotIn("waiver", self.log_events())
        # The hook asks and writes the ticket. pv then reads the same values and goes on to the waiver itself.
        obj = obj_of(self.pre_bash(cmd))
        self.assertEqual(obj["hookSpecificOutput"]["permissionDecision"], "ask")
        after = subprocess.run(["/bin/sh", "-c", cmd + "\nexit $?"], capture_output=True, text=True, env=env,
                               cwd=str(self.proj), stdin=subprocess.DEVNULL, timeout=120)
        self.assertNotIn("records a decision only the author makes", after.stderr)

    def log_events(self):
        log = self.proj / REC / "log.jsonl"
        return [json.loads(x).get("event") for x in log.read_text(encoding="utf-8").splitlines() if x.strip()]


# C. The floor never fails silently ------------------------------------------------------------

class TestFloorScreen(unittest.TestCase):
    """floorscan.possible never misses a code the library's own floor finds. The light lexicon reads the same."""

    FRAGMENTS = ["It broke", " again", ".", ", and", " and not", " and no", EM, "\u2013", "\u2012", " ", "\n",
                 "\n\n", "> ", "```\n", "`", "Claude", "C\u00adlaude", "Gener\u200bated", "AI", "an AI", "said",
                 "assistant", "LLM", " (", ")", "\u2014\u2014", "ChatGPT", "Anthropic", "said, and", ",\u00a0and",
                 "the team", " we ", "said that", "\u200d", "robot \U0001F916", "Bard", "Grok", "-", "--",
                 "and, ", "ai", "Ai.", "rain", "maintain", "llama"]

    @classmethod
    def setUpClass(cls):
        from plainvoice import detect
        from plainvoice.check import check_text, default_dials
        cls.check_text = staticmethod(check_text)
        cls.full = detect.Lexicon(detect.load_json(detect.DEFAULTS_DIR / "lexicon.json"))
        cls.light = floorscan.light_lexicon()
        dials = default_dials()
        dials["floor"]["banned_phrases"] = ["going forward", "at the end of the day"]
        cls.dials = dials
        cls.override = {"floor": {"banned_phrases": dials["floor"]["banned_phrases"]}}
        cls.codes = ["F-DASH", "F-ATTR", "F-COMMA-AND", "F-AND-NEG", "F-BANNED"]

    def exact(self, text, lexicon):
        res = self.check_text(text, dials=self.override, rules=[], only=self.codes, habits=None,
                              voice_metrics=None, lexicon=lexicon)
        return sorted({f["code"] for f in res.findings if f["severity"] == "block"})

    def test_fuzz(self):
        rnd = random.Random(61)
        frags = self.FRAGMENTS + ["going forward", "Going  forward", "at the end of the\nday"]
        missed, differ, n = [], [], 1500
        for _ in range(n):
            text = "".join(rnd.choice(frags) for _ in range(rnd.randint(1, 18)))
            exact = self.exact(text, self.light)
            if exact != self.exact(text, self.full):
                differ.append(text)
            screen = set(floorscan.possible(text, [(0, len(text))], self.codes, self.dials))
            if not set(exact) <= screen:
                missed.append((text, exact, sorted(screen)))
        self.assertEqual(missed, [])
        self.assertEqual(differ, [])

    def test_the_screen_is_cheap(self):
        import time
        text = (CLEAN + "\n\n") * 7000  # about 1 MB
        t = time.process_time()
        self.assertEqual(floorscan.possible(text, [(0, len(text))], self.codes, self.dials), [])
        self.assertLess(time.process_time() - t, 1.0)


class TestLibraryCopies(unittest.TestCase):
    """The hooks hold small copies of library code so a Write loads no library. Each copy equals its original."""

    def test_voice_paths(self):
        from plainvoice import voice
        tmp = Path(tempfile.mkdtemp(prefix="copies-", dir=str(helpers.SANDBOX)))
        try:
            (tmp / "a" / ".git").mkdir(parents=True)
            (tmp / "a" / "b" / "c").mkdir(parents=True)
            (tmp / "p" / ".plainvoice" / "voice").mkdir(parents=True)
            (tmp / "p" / "q").mkdir()
            envs = [{}, {"CLAUDE_PROJECT_DIR": str(tmp / "p")}, {"PLAINVOICE_HOME": str(tmp / "h")},
                    {"PLAINVOICE_HOME": "~/v", "HOME": str(tmp)}, {"HOME": str(tmp)}]
            cwds = [tmp / "a" / "b" / "c", tmp / "p" / "q", tmp, tmp / "a"]
            for env in envs:
                for cwd in cwds:
                    with self.subTest(env=env, cwd=str(cwd)):
                        self.assertEqual(floorscan.project_root(str(cwd), env), voice.project_root(str(cwd), env))
                        self.assertEqual(floorscan.voice_path(str(cwd), env), voice.resolve_path(cwd=str(cwd),
                                                                                                  env=env))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_consent_copies(self):
        from plainvoice import consent, voice
        for env in ({}, {"PLAINVOICE_CACHE": "/x/c"}, {"XDG_CACHE_HOME": "/x/xdg"}, {"HOME": "/x/h"}):
            self.assertEqual(consent.cache_dir(env), voice.cache_dir(env))
            self.assertEqual(recordwatch.cache_dir(env), voice.cache_dir(env))
        self.assertEqual(consent.project_root("/", {}), voice.project_root("/", {}))

    def test_merge_dashes_joiners_lexicon(self):
        from plainvoice import check, detect, segment
        cases = [({}, {}), ({"a": 1}, {"a": {"b": 2}}), ({"a": {"b": 1, "c": 2}}, {"a": {"b": 3}}),
                 ({"a": [1]}, {"a": [2]}), ({"floor": {"x": 1}}, {"floor": None})]
        for a, b in cases:
            self.assertEqual(floorscan.deep_merge(a, b), check.deep_merge(a, b))
        self.assertEqual(set(floorscan.DASHES), set(re.sub(r"[\[\]]", "", detect.RE_DASH.pattern)))
        self.assertEqual(floorscan._JOINERS, segment._JOINERS)
        full = detect.Lexicon(detect.load_json(detect.DEFAULTS_DIR / "lexicon.json"))
        light = floorscan.light_lexicon()
        for attr in ("persons", "abstractions", "number_words", "uk_to_us", "us_to_uk"):
            self.assertEqual(getattr(light, attr), getattr(full, attr), attr)


class FloorCase(HookCase):
    def setUp(self):
        super().setUp()
        self.make_voice()

    # Where the copy of the hooks hangs: in the full floor check, after the screen found a possible hit, or
    # at the start of the check, before it has used the screen at all.
    HANGS = {"check": '    from plainvoice.check import check_text\n',
             "start": '    cwd = pvhook.enter_cwd(data)\n    pre = pvhook.prepared()\n'}

    def hung_hooks(self, where="check"):
        """A copy of the hooks whose floor check never returns."""
        import test_hooks_r4
        old = self.HANGS[where]
        return test_hooks_r4.plant(HOOKS, self.tmp / ("hung-" + where), "floor_guard.py", old,
                                   "    while True:\n        pass\n" + old)

    def run_hung(self, tool, tin, where="check"):
        hooks = self.hung_hooks(where)
        env = self.env()
        env["PLAINVOICE_HOOK_DEADLINE"] = "2"
        payload = self.payload("PreToolUse", tool, tin)
        r = subprocess.run([sys.executable, "-E", "-S", str(hooks / "floor_guard.py")],
                           input=json.dumps(payload).encode(), capture_output=True, env=env, cwd=str(self.proj),
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout) if r.stdout else None


class TestFloorNeverSilent(FloorCase):
    def test_a_dash_when_the_check_does_not_finish(self):
        obj = self.run_hung("Write", {"file_path": str(self.proj / "a.md"), "content": "one\nA %s b.\n" % EM})
        reason = obj["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertEqual(obj["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("could not finish the floor check of this Write", reason)
        self.assertIn("F-DASH, a long dash on line 2", reason)
        self.assertIn("within its limit (2 seconds of CPU, 2 of wall time)", reason)

    def test_many_dash_lines_are_cut(self):
        text = "".join("Line %d %s here.\n" % (k, EM) for k in range(1, 13))
        obj = self.run_hung("Write", {"file_path": str(self.proj / "a.md"), "content": text})
        reason = obj["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("F-DASH, a long dash on lines 1, 2, 3, 4, 5, 6, 7, 8 and later ones", reason)

    def test_clean_text_when_the_check_does_not_finish(self):
        obj = self.run_hung("Write", {"file_path": str(self.proj / "a.md"), "content": CLEAN + "\n"}, "start")
        self.assertNotIn("permissionDecision", obj["hookSpecificOutput"])
        self.assertIn("did not finish", obj["systemMessage"])
        self.assertIn("found nothing in the new text that the floor blocks", obj["systemMessage"])

    def test_the_answer_comes_from_the_screen_already_made(self):
        # The screen runs once, before the check forks, so the fallback has nothing left to compute.
        (self.proj / "docs").mkdir(exist_ok=True)
        (self.proj / "docs" / "draft.md").write_text("# Notes\n\nplaceholder\n", encoding="utf-8")
        for where in ("check", "start"):
            with self.subTest(where=where):
                obj = self.run_hung("Edit", {"file_path": str(self.proj / "docs" / "draft.md"),
                                             "old_string": "placeholder", "new_string": "A %s b." % EM}, where)
                reason = obj["hookSpecificOutput"]["permissionDecisionReason"]
                self.assertIn("F-DASH, a long dash on line 3", reason)

    def test_the_screen_runs_once(self):
        # A copy whose check hangs and whose screen notes each call: one call, made before the fork, serves the
        # check and the fallback alike.
        hooks = self.hung_hooks()
        calls = self.tmp / "screen-calls.txt"
        p = hooks / "floorscan.py"
        old = 'def possible(text, regions, codes, dials):\n    """'
        text = p.read_text(encoding="utf-8")
        self.assertIn(old, text)
        p.write_text(text.replace(old, 'def possible(text, regions, codes, dials):\n    open(%r, "a").write("x")\n    """'
                                  % str(calls), 1), encoding="utf-8")
        env = self.env()
        env["PLAINVOICE_HOOK_DEADLINE"] = "2"
        payload = self.payload("PreToolUse", "Write", {"file_path": str(self.proj / "a.md"), "content": "A %s b.\n" % EM})
        r = subprocess.run([sys.executable, "-E", "-S", str(hooks / "floor_guard.py")], input=json.dumps(payload).encode(),
                           capture_output=True, env=env, cwd=str(self.proj), timeout=60)
        self.assertIn("F-DASH, a long dash on line 1", json.loads(r.stdout)["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertEqual(calls.read_text(), "x")

    def test_an_exempt_file_when_the_check_does_not_finish(self):
        dials_path = self.voice_dir / "dials.json"
        dials = json.loads(dials_path.read_text(encoding="utf-8"))
        dials.setdefault("floor", {})["exempt_globs"] = ["notes/*.md"]
        dials_path.write_text(json.dumps(dials), encoding="utf-8")
        (self.proj / "notes").mkdir()
        obj = self.run_hung("Write", {"file_path": str(self.proj / "notes" / "a.md"), "content": "A %s b.\n" % EM})
        self.assertIsNone(obj)

    def test_a_large_write_is_cheap(self):
        text = (CLEAN + "\n\n") * 5000
        code, out, err, cpu = self.cpu_run("floor_guard", self.payload("PreToolUse", "Write", {
            "file_path": str(self.proj / "big.md"), "content": text}))
        self.assertEqual((code, out), (0, ""), err)
        self.assertLess(cpu, 3.0)

    def test_a_small_write_loads_no_library(self):
        payload = self.payload("PreToolUse", "Write", {"file_path": str(self.proj / "a.md"), "content": CLEAN})
        r = subprocess.run([sys.executable, "-E", "-S", "-X", "importtime", str(HOOKS / "floor_guard.py")],
                           input=json.dumps(payload).encode(), capture_output=True, env=self.env(),
                           cwd=str(self.proj), timeout=60)
        mods = {line.split("|")[-1].strip() for line in r.stderr.decode().splitlines()
                if line.startswith("import time")}
        self.assertEqual(r.stdout, b"")
        for heavy in ("plainvoice.detect", "plainvoice.check", "plainvoice.piece", "plainvoice.voice",
                      "bashguard", "recordwatch"):
            self.assertNotIn(heavy, mods)


class TestPaths(HookCase):
    def test_a_path_no_file_can_have(self):
        for path, needle in ((str(self.proj / "a\x00.md"), "a NUL byte"),
                             (str(self.proj / "a\ud800.md"), "the unpaired surrogate U+D800")):
            for tool, tin in (("Write", {"file_path": path, "content": "x"}),
                              ("Edit", {"file_path": path, "old_string": "a", "new_string": "b"})):
                with self.subTest(tool=tool, path=repr(path)):
                    r = self.run_hook("floor_guard", self.payload("PreToolUse", tool, tin))
                    self.assertDenied(r, "Its file_path holds %s" % needle)

    def test_the_record_comes_first(self):
        self.assertDenied(self.pre_write(self.proj / REC / "audits" / "a\x00b.json", "x"),
                          "audit record of piece field-notes")


# Finding 1: draft_check lists the edit's own findings ------------------------------------------

class TestDraftCheckOwnFindings(HookCase):
    def setUp(self):
        super().setUp()
        self.make_voice()
        self.p = self.piece("field-notes", "docs/draft.md", "# Field notes\n\n%s\n\nplaceholder\n" % CLEAN)

    def edit(self, old, new, replace_all=False):
        text = self.p.read_text(encoding="utf-8")
        self.p.write_text(text.replace(old, new) if replace_all else text.replace(old, new, 1), encoding="utf-8")
        return self.context(self.run_hook("draft_check", self.payload(
            "PostToolUse", "Edit", {"file_path": str(self.p), "old_string": old, "new_string": new,
                                    "replace_all": replace_all})), "PostToolUse")

    def test_the_plain_case(self):
        ctx = self.edit("placeholder", "It broke. We fixed it. Then it broke again.")
        self.assertIn("1 block", ctx)
        self.assertIn("Findings on the lines this edit touched (marked *):", ctx)
        self.assertIn('* block L5 R-RUN3 [r-short-run]: "It broke. We fixed it. Then it broke again."', ctx)
        self.assertNotIn("No block or warn findings", ctx)

    def test_a_single_letter(self):
        # new_string is a letter found all over the draft, so the edit's place is not known and every
        # finding is listed under its own heading. None is hidden.
        self.edit("placeholder", "It broke. We fixed it. Then it broke agaiX.")
        ctx = self.edit("X", "n")
        self.assertIn('L5 R-RUN3 [r-short-run]: "It broke. We fixed it. Then it broke again."', ctx)
        self.assertNotIn("No block or warn findings", ctx)
        self.assertNotIn("(marked *)", ctx)

    def test_not_utf8(self):
        self.p.write_bytes(b"# Notes\n\n\xff\xfe broken\n")
        ctx = self.context(self.run_hook("draft_check", self.payload(
            "PostToolUse", "Write", {"file_path": str(self.p), "content": "x"})), "PostToolUse")
        self.assertIn("the file is not UTF-8 text", ctx)

    def test_an_oversized_entry_is_cut(self):
        import draft_check
        long = {"line": 1, "end_line": 1, "code": "R-RUN3", "rule_id": "r", "excerpt": "x " * 60000,
                "message": "m " * 60000, "fix_hint": "f " * 60000, "severity": "block"}
        timeout = {"line": 1, "end_line": 1, "code": "U-TIMEOUT", "rule_id": None, "excerpt": "",
                   "message": "the check stopped", "fix_hint": None, "severity": "block"}

        class Res:
            findings = [dict(long) for _ in range(9000)] + [timeout]
            units_read = 3
            timed_out = True

            def counts(self):
                return {"block": len(self.findings), "warn": 0, "candidate": 0}
        ctx = draft_check.render("docs/draft.md", "field-notes", "voice X", Res())
        self.assertLess(len(ctx), draft_check.CAP + 1)
        self.assertIn("The check stopped before the end of the draft:", ctx)
        self.assertIn("U-TIMEOUT", ctx)
        self.assertIn("L1 R-RUN3", ctx)
        self.assertRegex(ctx, r"\d+ more not shown here \(\d+ block, 0 warn\)")


class TestDraftCheckAgainstPvCheck(HookCase):
    """The findings draft_check lists are the block and warn findings pv check reports, for random drafts."""

    SENTS = ["It broke.", "We fixed it.", "Then it broke again.", CLEAN, "The team shipped it %s late." % EM,
             "Generated with care, and tested.", "It was not fast, but it was right.", "Robust and seamless.",
             "We leveraged the synergy.", "In conclusion, it works.", "> A quoted line %s with a dash." % EM,
             "`code %s`" % EM, "Short.", "Very short.", "The valve held for a week before it failed."]

    def test_fuzz(self):
        # PV_FUZZ_DRAFTS sets the number of drafts (24 by default) for a longer run outside the suite.
        self.make_voice()
        rnd = random.Random(int(os.environ.get("PV_FUZZ_SEED", "17")))
        diffs, n = [], int(os.environ.get("PV_FUZZ_DRAFTS", "24"))
        for k in range(n):
            paras = ["# Draft %d" % k] + [" ".join(rnd.choice(self.SENTS) for _ in range(rnd.randint(1, 5)))
                                           for _ in range(rnd.randint(1, 6))]
            text = "\n\n".join(paras) + "\n"
            p = self.piece("p%d" % k, "docs/d%d.md" % k, text)
            if k % 2:
                # Half are reported as an Edit of the last paragraph, which takes the own-findings path.
                tin = {"file_path": str(p), "old_string": "x" + paras[-1], "new_string": paras[-1]}
                tool = "Edit"
            else:
                tin, tool = {"file_path": str(p), "content": text}, "Write"
            ctx = self.context(self.run_hook("draft_check", self.payload("PostToolUse", tool, tin)), "PostToolUse")
            r = helpers.run_pv("check", "--json", str(p), env=self.env(), cwd=str(self.proj))
            report = json.loads(r.stdout)
            want = sorted((f["line"], f["code"]) for f in report["findings"] if f["severity"] in ("block", "warn"))
            got = sorted((int(m.group(1)), m.group(2)) for m in re.finditer(r"^(?:\* \w+ )?L(\d+) ([A-Z]-[A-Z0-9-]+)",
                                                                             ctx, re.M))
            head = "%d block, %d warn, %d candidate" % (report["counts"]["block"], report["counts"]["warn"],
                                                         report["counts"]["candidate"])
            if head not in ctx.splitlines()[0] or ("more not shown here" not in ctx and got != want):
                diffs.append((tool, text, want, got, ctx.splitlines()[0]))
        self.assertEqual(diffs, [])

    def test_block_quote_draft(self):
        # The draft the fuzz found: pv check reads the quoted block on line 7 as the writer's prose (the brief
        # quotes none of it), so the hook has to report its findings too.
        self.make_voice()
        text = ("# Draft 0\n\nShort. The team shipped it {d} late. Generated with care, and tested. The team shipped "
                "it {d} late.\n\nShort. `code {d}`\n\n> A quoted line {d} with a dash. The team shipped it {d} late. "
                "We fixed it. The valve held for a week before it failed. It broke.\n\nIt was not fast, but it was "
                "right. Very short.\n\nThe team shipped it {d} late. Very short. We leveraged the synergy. "
                "Short.\n").format(d=EM)
        p = self.piece("p0", "docs/d0.md", text)
        ctx = self.context(self.run_hook("draft_check", self.payload("PostToolUse", "Write",
                                                                     {"file_path": str(p), "content": text})),
                           "PostToolUse")
        report = json.loads(helpers.run_pv("check", "--json", str(p), env=self.env(), cwd=str(self.proj)).stdout)
        want = sorted((f["line"], f["code"]) for f in report["findings"] if f["severity"] in ("block", "warn"))
        got = sorted((int(m.group(1)), m.group(2)) for m in re.finditer(r"^(?:\* \w+ )?L(\d+) ([A-Z]-[A-Z0-9-]+)",
                                                                         ctx, re.M))
        self.assertNotIn("more not shown here", ctx)
        self.assertIn((7, "F-DASH"), want)
        self.assertEqual(got, want)
        self.assertIn("%d block, %d warn, %d candidate" % (report["counts"]["block"], report["counts"]["warn"],
                                                            report["counts"]["candidate"]), ctx.splitlines()[0])


# Finding 3: zsh ------------------------------------------------------------------------------------

@unittest.skipUnless(shutil.which("zsh"), "zsh is not installed")
class TestZshForms(HookCase):
    FORMS = ["echo x >! %s/log.jsonl", "echo x >>! %s/log.jsonl", "echo x >&! %s/log.jsonl",
             "echo x &>! %s/log.jsonl", "echo x >| %s/log.jsonl", "echo x &>>! %s/log.jsonl",
             "f=%s/log.jsonl; rm $~f", "f=%s/log.jsonl; rm $=f", "f=%s/log.jsonl; rm $^f"]

    def test_denied_by_the_hook_and_written_by_zsh(self):
        self.piece("field-notes", "docs/draft.md", "# Notes\n\nText.\n")
        for form in self.FORMS:
            cmd = form % REC
            with self.subTest(cmd=cmd):
                self.assertDenied(self.pre_bash(cmd), "plainvoice refused this command")
                # zsh itself, run on a copy, changes the log with this form.
                work = Path(tempfile.mkdtemp(prefix="zsh-", dir=str(self.tmp)))
                shutil.copytree(str(self.proj / ".plainvoice"), str(work / ".plainvoice"))
                log = work / REC / "log.jsonl"
                before = log.read_bytes()
                r = subprocess.run(["zsh", "-f", "-c", cmd], cwd=str(work), capture_output=True, timeout=30)
                self.assertTrue(not log.exists() or log.read_bytes() != before, (cmd, r.stderr))


# Finding 4: the cheap classes of the parser ---------------------------------------------------------

class CheckCase(HookCase):
    def setUp(self):
        super().setUp()
        self.piece("field-notes", "docs/draft.md", "# Notes\n\nText.\n")
        os.symlink(str(self.proj / REC), str(self.proj / "lnk"))

    def check(self, cmd):
        old = os.environ.get("CLAUDE_PROJECT_DIR")
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        try:
            return bashguard.check(cmd, str(self.proj))
        finally:
            if old is None:
                os.environ.pop("CLAUDE_PROJECT_DIR", None)
            else:
                os.environ["CLAUDE_PROJECT_DIR"] = old


class TestCheapClasses(CheckCase):
    def test_denied(self):
        for cmd in ("cd .plain*/pieces/field-notes && rm log.jsonl",
                    "cd .plainvoice/pieces/*/ && rm log.jsonl",
                    "env -C .plainvoice/pieces/field-notes bash -c 'echo x > log.jsonl'",
                    "env --chdir=.plainvoice/pieces/field-notes sh -c 'rm log.jsonl'",
                    "echo $((rm -f .plainvoice/pieces/field-notes/log.jsonl) | cat)",
                    'rm -rf "$PWD"/.plain*', "cp -a lnk lnk4 && rm lnk4/log.jsonl",
                    "cp -P lnk l && rm l/log.jsonl", "cp -R lnk l && rm l/log.jsonl", "cp -r lnk l && rm l/log.jsonl",
                    "cp -d lnk l && rm l/log.jsonl", "cp --archive lnk l && rm l/log.jsonl",
                    "rsync -a lnk l && rm l/log.jsonl"):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.check(cmd))

    def test_pwd_is_known(self):
        r = self.check('cat "$PWD"/.plainvoice/pieces/field-notes/log.jsonl; rm -f "$PWD"/build.o')
        self.assertIsNone(r)
        r = self.check('rm -f "$PWD"/.plainvoice/pieces/field-notes/log.jsonl')
        self.assertIn("inside piece field-notes", r)

    def test_the_piece_named_by_a_glob(self):
        self.assertIn("inside piece field-notes", self.check("cd .plainvoice/pieces/*/ && rm log.jsonl"))

    def test_arithmetic_stays_arithmetic(self):
        for cmd in ("echo $((1 + 2))", "echo $(( (1 + 2) * 3 ))", "x=$(( $(wc -l < a) + 1 ))",
                    "echo $((x)) .plainvoice-notes"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.check(cmd))
        script = shellparse.parse("echo $((rm x) | cat)")
        self.assertEqual(len(script[0].words[1].subs), 1)


class TestTheProjectItself(CheckCase):
    """Removing or moving the project directory leaves the record watch nothing to look at, so it is refused first."""

    def test_refused(self):
        name = self.proj.name
        for cmd in ('rm -rf "$PWD"', "rm -rf $(pwd)", 'rm -rf "`pwd`"', 'mv "$PWD" ../moved', "rm -rf ../%s" % name,
                    "cd .. && rm -rf %s" % name, 'find "$PWD" -delete', "rmdir %s" % self.proj,
                    'cat %s/log.jsonl; rm -rf "$PWD"' % REC):
            with self.subTest(cmd=cmd):
                r = self.check(cmd)
                self.assertIsNotNone(r)
                self.assertIn("the directory that holds the .plainvoice tree or one above it", r)
                self.assertIn("leaving no project for the record watch to report on", r)

    def test_allowed(self):
        for cmd in ("rm -rf .", "find . -name '*.o' -delete", "rm -rf build", "rm -rf $(pwd)/build",
                    'rm -rf "$(mktemp -d)"', 'find "$PWD" -name "*.md"', "mv a.txt b.txt", "rm -- -x"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.check(cmd))


class TestPluginOwnWork(CheckCase):
    """The skills run the plugin's own scripts on .plainvoice/work paths and copy a draft into a work directory."""

    def setUp(self):
        super().setUp()
        r = helpers.run_pv("work", "new", "--piece", "field-notes", env=self.env(), cwd=str(self.proj))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.work = next(p for p in (self.proj / ".plainvoice" / "work").iterdir() if p.is_dir())
        self.plugin = self.tmp / "plugin"
        (self.plugin / "skills" / "rewrite").mkdir(parents=True)
        (self.plugin / "skills" / "rewrite" / "scope_check.py").write_text("print('ok')\n", encoding="utf-8")
        old = os.environ.get("CLAUDE_PLUGIN_ROOT")
        os.environ["CLAUDE_PLUGIN_ROOT"] = str(self.plugin)
        self.addCleanup(lambda: os.environ.pop("CLAUDE_PLUGIN_ROOT") if old is None else
                        os.environ.__setitem__("CLAUDE_PLUGIN_ROOT", old))

    def test_allowed(self):
        w = self.work
        for cmd in ("python3 ${CLAUDE_PLUGIN_ROOT}/skills/rewrite/scope_check.py %s/a.md docs/draft.md %s/c.json" % (w, w),
                    "python3 %s/skills/rewrite/scope_check.py %s/a.md" % (self.plugin, w),
                    "cp docs/draft.md %s/draft-before-0.md" % w, "cp docs/draft.md %s/" % w):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.check(cmd))

    def test_still_refused(self):
        w = self.work
        own = self.proj / ".plainvoice" / "work" / "by-hand"
        own.mkdir()
        (self.tmp / "other" / "skills" / "a").mkdir(parents=True)
        (self.tmp / "other" / "skills" / "a" / "b.py").write_text("print(1)\n", encoding="utf-8")
        for cmd in ("cp docs/draft.md %s/x.md" % REC, "cp docs/draft.md %s/x.md" % own,
                    "python3 fix.py %s/a.md" % w, "python3 %s/other/skills/a/b.py %s/a.md" % (self.tmp, w),
                    "CLAUDE_PLUGIN_ROOT=/tmp; python3 ${CLAUDE_PLUGIN_ROOT}/skills/rewrite/scope_check.py %s/a.md" % w):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(self.check(cmd))


class TestPvPathOptions(CheckCase):
    """Finding 7: pv's own parser decides which --voice, --out, --key and --draft pv takes."""

    def test_prefixes_last_wins_and_environment(self):
        self.assertIn("inside piece field-notes", self.check(
            "pv voice init --voic .plainvoice/pieces/field-notes/v2 --name X"))
        self.assertIn("PLAINVOICE_HOME", self.check(
            "PLAINVOICE_HOME=.plainvoice/pieces/field-notes pv voice init --name X"))
        self.assertIn("PLAINVOICE_CACHE", self.check(
            "PLAINVOICE_CACHE=.plainvoice/pieces/field-notes pv check docs/draft.md"))
        self.assertIn("--out", self.check(
            "pv eval reader-doc --ou .plainvoice/pieces/field-notes/d.md --key /tmp/k.json"))
        self.assertIsNone(self.check("pv check --vo .plainvoice/pieces/field-notes/v --voice /tmp/v docs/draft.md"))
        self.assertIsNone(self.check("PLAINVOICE_HOME=.plainvoice/voice pv check docs/draft.md"))

    def test_a_new_piece_whose_draft_is_inside_the_tree(self):
        # pv records the path as the draft of the new piece, so a draft in the tree is refused before pv runs.
        r = self.check("pv piece new evil --draft %s/log.jsonl" % REC)
        self.assertIn("pv records that path as the draft of the new piece", r)
        self.assertIn("A draft lives outside the .plainvoice tree", r)
        (self.proj / ".plainvoice" / "work").mkdir()
        self.assertIn("inside the .plainvoice tree", self.check("pv piece new e --dra .plainvoice/work/x.md"))
        self.assertIn("a path the guard cannot see", self.check("cat %s/log.jsonl; pv piece new e --draft \"$D\"" % REC))
        # The same flag on a command that only reads the draft stays allowed, written out or not.
        for cmd in ("pv piece new e --draft docs/e.md", "pv check --draft %s/brief.json" % REC,
                    "cat %s/log.jsonl; pv gate --draft \"$D\"" % REC,
                    "pv eval score-reader --key %s/k.json --artifact a.json" % REC):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.check(cmd))


# Finding 10: the words of the reasons -----------------------------------------------------------------

class TestReasonWords(CheckCase):
    def test_reasons(self):
        r = self.check("cat %s/log.jsonl; pytest -q 2>&1 | tail -3" % REC)
        self.assertIn("Run `pytest -q 2>&1 | tail -3` in its own Bash call", r)
        r = self.check("git checkout -- %s/log.jsonl" % REC)
        self.assertIn("git show <commit>:<path>", r)
        self.assertNotIn("Send the output to a file", r)
        r = self.check("zip -r out.zip .plainvoice")
        self.assertIn("pack the copy in another", r)
        (self.proj / ".plainvoice" / "work").mkdir()
        r = self.check("echo x > .plainvoice/work/a.txt")
        self.assertIn("`>` writes to the .plainvoice tree", r)
        self.assertNotIn("a plainvoice piece", r)
        self.assertNotIn("audit record", r)

    def test_session_lists_without_and(self):
        import session_context
        src = Path(session_context.__file__).read_text(encoding="utf-8")
        self.assertNotIn("; and %d more", src)


# Findings 8 and 9: the code the surviving mutants pointed at ----------------------------------------

class TestMutantPoints(CheckCase):
    def test_fs_promises_writers_are_refused(self):
        import codescan
        for name in ("writeFile", "appendFile", "rm", "unlink", "rename", "cp", "copyFile", "truncate", "symlink",
                     "link", "chmod", "mkdir", "mkdtemp", "utimes", "lutimes", "lchown", "rmdir"):
            for body in ("require('fs').promises.%s('x')" % name, "const fs = require('fs'); fs.promises.%s('x')"
                         % name, "const p = require('fs').promises; p.%s('x')" % name):
                with self.subTest(body=body):
                    self.assertIsNotNone(codescan.node_writes(body))
        self.assertIsNone(codescan.node_writes("const fs = require('fs'); fs.promises.readFile('x')"))

    def test_the_depth_bound(self):
        deep = "echo " + "$(echo " * 300 + "x" + ")" * 300 + " .plainvoice"
        with self.assertRaises(shellparse.ParseError) as cm:
            shellparse.parse(deep)
        self.assertIn("nested too deep", str(cm.exception))
        self.assertIn("nested too deep", self.check(deep))

    def test_the_tree_name_ends_at_a_path_character(self):
        for cmd in ("cat .plainvoice-notes.md; npm test", "ls .plainvoicex; make", "cat x.plainvoice; make",
                    "ls .plainvoice.bak/; make"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.check(cmd))
        self.assertIsNotNone(self.check("ls .plainvoice/; make"))

    def test_the_session_note_is_capped(self):
        import session_context
        self.make_voice(name="N" * 4000)
        ctx = self.context(self.run_hook("session_context", self.payload("SessionStart", source="startup")),
                           "SessionStart")
        self.assertLess(len(ctx), session_context.CAP + session_context.RECORD_CAP + 2)
        self.assertTrue(ctx.endswith("..."))


if __name__ == "__main__":
    unittest.main()
