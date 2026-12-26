"""The fourth review of the Bash guard: hangs, deadlines, reasons, narrower rules and the code scans.

Most cases call bashguard.check in this process against a synthetic project,
since they are about what the guard decides. The deadline cases run the real
hook as a subprocess from a copy of hooks/ with a loop or an exception
planted in it, since they are about what reaches the harness when the check
never returns.
"""

import json
import os
import random
import select
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import helpers  # noqa: E402

ROOT = helpers.ROOT
HOOKS = ROOT / "hooks"
sys.path.insert(0, str(HOOKS))
import bashguard  # noqa: E402
import floor_guard  # noqa: E402
import codescan  # noqa: E402
import readers  # noqa: E402
import shellparse  # noqa: E402

P = ".plainvoice/pieces/field-notes"
REFUSED = "plainvoice refused this command"
APART = "in its own Bash call, apart from the commands that read `.plainvoice`."
TAIL = "Only pv writes the audit record"


class World(unittest.TestCase):
    """A project with one piece, a build directory and links into the tree and onto the project."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="r4-", dir=str(helpers.SANDBOX)))
        cls.proj = proj = cls.tmp / "proj"
        rec = proj / P
        (rec / "audits" / "0123456789ab").mkdir(parents=True)
        (rec / "log.jsonl").write_text('{"event": "piece-new"}\n', encoding="utf-8")
        (rec / "piece.json").write_text('{"slug": "field-notes"}\n', encoding="utf-8")
        for d in ("build/out", "build/empty", "src", "docs", "lib", "tests/fixtures"):
            (proj / d).mkdir(parents=True, exist_ok=True)
        for f in ("build/a.o", "build/b.o", "src/run.sh", "docs/a.md", "docs/b.md", "lib/x.py", "notes.txt"):
            (proj / f).write_text("a b\n", encoding="utf-8")
        os.symlink(str(rec), str(proj / "lnk"))
        os.symlink(str(proj), str(proj / "up"))
        os.symlink(str(rec / "log.jsonl"), str(proj / "docs" / "log-link"))
        cls.old_env = {k: os.environ.get(k) for k in ("CLAUDE_PROJECT_DIR",)}
        os.environ["CLAUDE_PROJECT_DIR"] = str(proj)

    @classmethod
    def tearDownClass(cls):
        for k, v in cls.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def check(self, cmd, cwd=None):
        return bashguard.check(cmd.replace("@P@", P), str(cwd or self.proj))

    def allowed(self, cmds, cwd=None):
        for c in cmds:
            with self.subTest(cmd=c):
                r = self.check(c, cwd)
                self.assertIsNone(r, "%s -> %s" % (c, r))

    def denied(self, cmds, *needles, cwd=None):
        for c in cmds:
            with self.subTest(cmd=c):
                r = self.check(c, cwd)
                self.assertIsNotNone(r, "%s was allowed" % c)
                self.assertIn(REFUSED, r)
                for n in needles:
                    self.assertIn(n, r)


# 1a. The reader never hangs -------------------------------------------------------

WHITESPACE = ["\u00a0", "\u2028", "\u2029", "\u0085", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x1f", "\r",
              "\u1680", "\u2000", "\u2003", "\u200a", "\u202f", "\u205f", "\u3000", "\ufeff", "\x00", "\x7f"]
ALPHABET = list(" \t\n'\"\\$`<>|;&(){}[]*?!#~=%^,.:/-+@_") + list("abcxyz019") + WHITESPACE + \
    ["$(", "${", "$'", '$"', "<<", "<<-", "<<<", ">>", "&&", "||", ";;", "|&", "<(", ">(", "EOF", "\n",
     ".plainvoice", "cat ", "pv ", "waive "]

FUZZ_CHILD = textwrap.dedent("""
    import random, sys, time
    sys.path.insert(0, sys.argv[1])
    import shellparse
    alphabet = __import__("json").loads(sys.stdin.readline())
    seed, count = int(sys.argv[2]), int(sys.argv[3])
    rng = random.Random(seed)
    out = sys.stdout
    worst = (0.0, -1)
    for i in range(count):
        s = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 60)))
        out.write("S %d\\n" % i)
        out.flush()
        t = time.process_time()
        try:
            shellparse.parse(s)
        except shellparse.ParseError:
            pass
        except Exception as e:
            out.write("E %d %s %r\\n" % (i, type(e).__name__, s))
        worst = max(worst, (time.process_time() - t, i))
    out.write("W %.4f %d\\n" % worst)
    out.write("DONE\\n")
    out.flush()
""")


HANG_SECONDS = 20  # wall time with no progress that counts as a hang, far above any busy machine's delay


def fuzz_in_child(hooks_dir, seed, count, limit=1.0, child=FUZZ_CHILD):
    """(hung inputs, unexpected exceptions, inputs read, (worst CPU seconds, its index)).

    An input that makes no progress for HANG_SECONDS of wall time is a hang.
    limit is the CPU time one input may take, which the caller asserts, since
    CPU time does not grow with the load of the machine.
    """
    p = subprocess.Popen([sys.executable, "-c", child, str(hooks_dir), str(seed), str(count)],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    p.stdin.write(json.dumps(ALPHABET) + "\n")
    p.stdin.close()
    hung, errors = [], []
    fd = p.stdout.fileno()
    buf, last, done, worst = "", None, 0, (0.0, -1)
    try:
        while True:
            ready, _, _ = select.select([fd], [], [], HANG_SECONDS)
            if not ready:
                hung.append(last)
                break
            chunk = os.read(fd, 65536).decode("utf-8", "replace")
            if not chunk:
                break
            buf += chunk
            *lines, buf = buf.split("\n")
            for line in lines:
                if line.startswith("S "):
                    last = int(line[2:])
                elif line.startswith("E "):
                    errors.append(line)
                elif line.startswith("W "):
                    cpu, idx = line[2:].split()
                    worst = (float(cpu), int(idx))
            if "DONE" in lines:
                done = count
                break
    finally:
        p.kill()
        p.wait()
        p.stdout.close()
    return hung, errors, done, worst


class TestReaderProgress(unittest.TestCase):
    def test_unicode_whitespace_is_part_of_a_word(self):
        # bash splits words on space, tab and newline only, so NBSP and the rest stay inside the word.
        for ch in WHITESPACE:
            if ch in ("\x00",):
                continue
            with self.subTest(ch=repr(ch)):
                s = shellparse.parse("echo hi%sthere" % ch)
                self.assertEqual([w.text for w in s[0].words], ["echo", "hi%sthere" % ch])

    def test_trailing_ansi_backslash(self):
        with self.assertRaises(shellparse.ParseError):
            shellparse.parse("echo $'\\")

    def test_twenty_thousand_random_inputs_never_hang(self):
        hung, errors, done, worst = fuzz_in_child(HOOKS, 4, 20000)
        self.assertLess(worst[0], 1.0, "input %d took %.2f s of CPU" % (worst[1], worst[0]))
        self.assertEqual(hung, [], "the reader stopped making progress")
        self.assertEqual(errors, [])
        self.assertEqual(done, 20000)

    def test_every_hook_entry_check_survives_random_inputs(self):
        child = FUZZ_CHILD.replace("import shellparse", "import bashguard, shellparse").replace(
            "shellparse.parse(s)", "r = bashguard.check(s, '/tmp')\n        assert r is None or isinstance(r, str)")
        hung, errors, done, worst = fuzz_in_child(HOOKS, 5, 5000, limit=2.0, child=child)
        self.assertLess(worst[0], 2.0, "input %d took %.2f s of CPU" % (worst[1], worst[0]))
        self.assertEqual(hung, [])
        self.assertEqual(errors, [])
        self.assertEqual(done, 5000)


# 1b. The outcome bound --------------------------------------------------------------

def plant(src_hooks, dst, file, old, new):
    """Copy the plugin's hooks, lib and defaults to dst with one change made in file."""
    shutil.copytree(str(src_hooks), str(dst / "hooks"))
    for d in ("lib", "defaults"):
        shutil.copytree(str(ROOT / d), str(dst / d))
    p = dst / "hooks" / file
    text = p.read_text(encoding="utf-8")
    assert old in text, (file, old)
    p.write_text(text.replace(old, new, 1), encoding="utf-8")
    return dst / "hooks"


LOOP = "def parse(text, depth=0):\n    while True:\n        pass\n"
REGEX = ("def parse(text, depth=0):\n    import re\n    re.match(r'(a+)+$', 'a' * 64 + 'b')\n")
BOOM = "def parse(text, depth=0):\n    raise RuntimeError('planted')\n"


class TestDeadline(unittest.TestCase):
    """A check that never returns still gives the harness a decision, inside the deadline."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="r4d-", dir=str(helpers.SANDBOX)))
        cls.proj = cls.tmp / "proj"
        (cls.proj / P / "audits").mkdir(parents=True)
        (cls.proj / P / "log.jsonl").write_text("{}\n", encoding="utf-8")
        cls.dirs = {}
        for name, body in (("loop", LOOP), ("regex", REGEX), ("boom", BOOM)):
            cls.dirs[name] = plant(HOOKS, cls.tmp / name, "shellparse.py", "\ndef parse(text, depth=0):\n",
                                   "\n" + body + "\n\ndef _unused_parse(text, depth=0):\n")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_guard(self, hooks, tool_input, tool="Bash", mode="default", cwd=None, limit=None):
        payload = {"session_id": "s", "transcript_path": "/dev/null", "cwd": str(cwd or self.proj),
                   "permission_mode": mode, "hook_event_name": "PreToolUse", "tool_name": tool,
                   "tool_input": tool_input, "tool_use_id": "t"}
        env = dict(helpers.HERMETIC_ENV, PATH=os.environ.get("PATH", "/usr/bin:/bin"), LANG="C.UTF-8",
                   PLAINVOICE_CACHE=str(self.tmp / "cache"))
        if limit:
            env["PLAINVOICE_HOOK_DEADLINE"] = str(limit)
        env.pop("PLAINVOICE_HOME", None)
        t = time.monotonic()
        r = subprocess.run([sys.executable, str(hooks / "floor_guard.py")], input=json.dumps(payload).encode(),
                           capture_output=True, env=env, cwd=str(self.proj), timeout=30)
        dt = time.monotonic() - t
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout.decode()
        if not out:
            return None, "", dt
        obj = json.loads(out)
        h = obj["hookSpecificOutput"]
        if "permissionDecision" not in h:
            # Allowed with a note, which goes to the model and to the author alike.
            self.assertEqual(obj["systemMessage"], h["additionalContext"])
            return None, h["additionalContext"], dt
        return h["permissionDecision"], h["permissionDecisionReason"], dt

    LIMIT = 3  # seconds, the PLAINVOICE_HOOK_DEADLINE a hanging check runs with (it shortens the CPU limit too)

    def cases(self, hooks, why):
        jobs = [("deny", {"command": "cat %s/log.jsonl" % P}, "default", None),
                ("deny", {"command": "echo x >> %s/log.jsonl" % P}, "default", None),
                ("deny", {"command": "ls"}, "default", self.proj / P),
                (None, {"command": "ls /tmp"}, "default", None),
                ("ask", {"command": "pv waive voice:v001 --quote 'yes I mean it'"}, "default", None),
                ("deny", {"command": "pv waive voice:v001 --quote 'yes I mean it'"}, "bypassPermissions", None)]
        from concurrent.futures import ThreadPoolExecutor
        import test_hooks
        with ThreadPoolExecutor(min(len(jobs), test_hooks.PARALLEL)) as ex:
            limit = self.LIMIT if why == "timeout" else None
            got_all = list(ex.map(lambda j: self.run_guard(hooks, j[1], mode=j[2], cwd=j[3], limit=limit), jobs))
        for (expect, tin, mode, cwd), (got, reason, dt) in zip(jobs, got_all):
            with self.subTest(why=why, cmd=tin["command"], mode=mode):
                self.assertEqual(got, expect, reason)
                if why == "timeout":
                    self.assertLess(dt, self.LIMIT + 10.0)  # the wall deadline is the point here
                    self.assertIn("could not finish reading this command within its limit (3 seconds of CPU, 3 of "
                                  "wall time)", reason)
                if why == "error":
                    self.assertIn("failed while reading this command", reason)
                if expect is None:
                    # Never a silent allow: the note says what did not run.
                    self.assertIn("so it did not check the message floor of this command", reason)

    def test_python_loop_in_the_reader(self):
        self.cases(self.dirs["loop"], "timeout")

    def test_regex_stuck_in_c_code(self):
        # A regex holds the interpreter lock, so only killing the process can stop it.
        self.cases(self.dirs["regex"], "timeout")

    def test_exception_in_the_reader(self):
        self.cases(self.dirs["boom"], "error")

    def test_write_of_the_record_when_the_check_hangs(self):
        hooks = plant(HOOKS, self.tmp / "wloop", "floor_guard.py", "    bad = path_problem(path)\n    slug",
                      "    while True:\n        pass\n    bad = path_problem(path)\n    slug")
        L = self.LIMIT
        got, reason, dt = self.run_guard(hooks, {"file_path": str(self.proj / P / "log.jsonl"), "content": "x"},
                                         tool="Write", limit=L)
        self.assertEqual(got, "deny")
        self.assertIn("audit record", reason)
        self.assertLess(dt, L + 10.0)
        got, reason, dt = self.run_guard(hooks, {"file_path": str(self.proj / P / "audits" / "a\x00b"),
                                                 "content": "x"}, tool="Write", limit=L)
        self.assertEqual(got, "deny")
        self.assertIn("audit record", reason)  # the path as written names the record, read before anything else
        link = self.proj / "rec-link"
        if not link.exists():
            os.symlink(str(self.proj / P), str(link))
        got, reason, _ = self.run_guard(hooks, {"file_path": str(link / "log.jsonl"), "content": "x"}, tool="Write",
                                        limit=L)
        self.assertEqual(got, "deny")
        self.assertIn("audit record", reason)  # through the symlink, which only the resolved path shows
        got, reason, _ = self.run_guard(hooks, {"file_path": str(self.proj / "a\x00b.md"), "content": "x"},
                                        tool="Write", limit=L)
        self.assertEqual(got, "deny")
        self.assertIn("holds a NUL byte", reason)
        # No voice here, so no floor applies and the Write passes (test_hooks_r6 covers the case with one).
        got, _, dt = self.run_guard(hooks, {"file_path": str(self.proj / "notes.md"), "content": "x"}, tool="Write",
                                    limit=L)
        self.assertIsNone(got)
        self.assertLess(dt, L + 10.0)

    def test_import_failure_still_answers(self):
        hooks = plant(HOOKS, self.tmp / "noimport", "bashguard.py", "import shellparse",
                      "import shellparse\nraise ImportError('planted')")
        got, reason, _ = self.run_guard(hooks, {"command": "cat %s/log.jsonl" % P})
        self.assertEqual(got, "deny")
        self.assertIn("failed while reading this command", reason)
        got, _, _ = self.run_guard(hooks, {"command": "ls /tmp"})
        self.assertIsNone(got)

    def test_the_other_hooks_stop_at_their_deadline(self):
        for hook, deadline, said in (("session_context", 25, b"could not build its session note"),
                                     ("draft_check", 55, b"")):
            with self.subTest(hook=hook):
                mod = __import__(hook)
                self.assertEqual(mod.DEADLINE, deadline)
                hooks = plant(HOOKS, self.tmp / ("slow-" + hook), hook + ".py", "def main():\n",
                              "def main():\n    while True:\n        pass\n")
                payload = {"session_id": "s", "transcript_path": "/dev/null", "cwd": str(self.proj),
                           "hook_event_name": "PostToolUse", "tool_name": "Write",
                           "tool_input": {"file_path": str(self.proj / "notes.md"), "content": "x"}}
                env = dict(helpers.HERMETIC_ENV, PATH=os.environ.get("PATH", "/usr/bin:/bin"),
                           PLAINVOICE_HOOK_DEADLINE="1.5", PLAINVOICE_CACHE=str(self.tmp / "cache"))
                t = time.monotonic()
                r = subprocess.run([sys.executable, str(hooks / (hook + ".py"))], input=json.dumps(payload).encode(),
                                   capture_output=True, env=env, timeout=30)
                self.assertLess(time.monotonic() - t, 5.0)
                self.assertEqual(r.returncode, 0)
                if said:
                    self.assertIn(said, r.stdout)
                else:
                    self.assertEqual(r.stdout, b"")  # notes.md is no piece's draft

    def test_the_deadline_override_only_shortens(self):
        import pvhook
        self.assertEqual(pvhook.shorter_deadline(5, {"PLAINVOICE_HOOK_DEADLINE": "60"}), 5)
        self.assertEqual(pvhook.shorter_deadline(5, {"PLAINVOICE_HOOK_DEADLINE": "1"}), 1)
        self.assertEqual(pvhook.shorter_deadline(5, {"PLAINVOICE_HOOK_DEADLINE": "-3"}), 5)
        self.assertEqual(pvhook.shorter_deadline(5, {"PLAINVOICE_HOOK_DEADLINE": "x"}), 5)

    def test_the_deadline_counts_from_the_process_start(self):
        # A process that spent 1.5 s before it imported pvhook has 1.5 s less left.
        code = ("import sys, time\ntime.sleep(1.5)\nsys.path.insert(0, %r)\nimport pvhook\n"
                "print(time.monotonic() - pvhook.process_started())" % str(HOOKS))
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertGreaterEqual(float(r.stdout), 1.45)
        self.assertLess(float(r.stdout), 30)


class TestBashCost(World):
    """A Bash command loads the library and the voice only when it holds a message the floor reads."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from plainvoice.voice import Store
        cls.voice = cls.tmp / "voice"
        store = Store(cls.voice)
        store.init("Synthetic Author", summary="A synthetic voice for the cost tests.")
        store.dial_set("floor.commit_messages", True)

    def imports(self, cmd):
        payload = {"session_id": "s", "transcript_path": "/dev/null", "cwd": str(self.proj),
                   "permission_mode": "default", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "tool_input": {"command": cmd.replace("@P@", P)}, "tool_use_id": "t"}
        env = dict(helpers.HERMETIC_ENV, PATH=os.environ.get("PATH", "/usr/bin:/bin"), LANG="C.UTF-8",
                   PLAINVOICE_HOME=str(self.voice), PLAINVOICE_CACHE=str(self.tmp / "cache"))
        r = subprocess.run([sys.executable, "-X", "importtime", str(HOOKS / "floor_guard.py")],
                           input=json.dumps(payload).encode(), capture_output=True, env=env, cwd=str(self.proj),
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return {line.split("|")[-1].strip() for line in r.stderr.decode().splitlines() if line.startswith("import time")}

    def test_a_read_of_a_piece_named_notes_loads_no_library(self):
        # field-notes holds "notes", one of the words that let a command through to the message floor.
        got = self.imports("cat @P@/log.jsonl; git status")
        self.assertNotIn("plainvoice.voice", got)
        self.assertNotIn("plainvoice.detect", got)

    def test_a_commit_message_loads_the_exact_check_only_for_a_possible_hit(self):
        clean = self.imports("git commit -m 'Fix the notes'")
        self.assertIn("floorscan", clean)
        self.assertNotIn("plainvoice.detect", clean)
        self.assertIn("plainvoice.detect", self.imports("git commit -m 'Fix the notes \u2014 again'"))


class TestDraftCheckIsBounded(unittest.TestCase):
    """draft_check reads through the core's bounded check, so a read that never ends fails the draft."""

    def test_a_stuck_read_becomes_a_timeout_finding(self):
        import test_hooks
        tmp = Path(tempfile.mkdtemp(prefix="r4b-", dir=str(helpers.SANDBOX)))
        try:
            # The core reads in a worker through check_text, so a check_text that sleeps is a read that never ends.
            head = '    """Check text and return a CheckResult. This read has no time bound of its own (see check_text_bounded).'
            planted = plant(HOOKS, tmp / "plugin", "../lib/plainvoice/check.py", head,
                            "    __import__('time').sleep(60)\n" + head)
            case = test_hooks.TestDraftCheck("test_managed_draft_reports_run3")
            case.setUp()
            old = test_hooks.HOOKS
            test_hooks.HOOKS = planted
            try:
                case.make_voice()
                case.dial("limits.check_seconds", 2)
                p = case.piece("field-notes", "drafts/notes.md", test_hooks.run3_draft())
                t = time.monotonic()
                ctx = case.context(case.post(p, "Write"), "PostToolUse")
                self.assertLess(time.monotonic() - t, 15.0)
                self.assertIn("U-TIMEOUT", ctx)
            finally:
                test_hooks.HOOKS = old
                case.tearDown()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestBoundedWork(World):
    def test_many_glob_words_take_bounded_time(self):
        for cmd, expect in (("echo " + " ".join(["*"] * 30000), None),
                            ("echo " + " ".join(["*"] * 30000) + " >> %s/log.jsonl" % P, "deny")):
            t = time.process_time()
            r = bashguard.check(cmd, str(self.proj))
            self.assertLess(time.process_time() - t, 5.0)
            self.assertEqual(r is not None, expect == "deny")

    def test_more_distinct_globs_than_the_budget(self):
        globs = " ".join("*x%d%d" % (k, k) for k in range(8000))
        r = bashguard.check("ls " + globs, str(self.proj))
        self.assertIn("more paths and globs than the guard resolves", r)
        self.assertIn("Split it into smaller commands", r)
        # The globs come first, so the budget runs out before the guard reaches the piece path.
        r = bashguard.check("ls " + globs + " %s/" % P, str(self.proj))
        self.assertIn("could not be read safely", r)


# 2. Reasons -------------------------------------------------------------------------

class TestReasons(World):
    def test_off_the_list_ends_with_what_to_do(self):
        for cmd, run in (("cat @P@/log.jsonl; npm test", "npm test"), ("head -3 @P@/log.jsonl && make", "make"),
                         ("jq . @P@/piece.json; python3 src/run.sh", "python3 src/run.sh"),
                         ("cat @P@/log.jsonl; curl -s https://example.com", "curl -s https://example.com"),
                         ("cat @P@/log.jsonl; git push origin main", "git push origin main")):
            with self.subTest(cmd=cmd):
                r = self.check(cmd)
                self.assertTrue(r.endswith("Run `%s` %s" % (run, APART)), r)
                self.assertNotIn(TAIL, r)
                self.assertNotIn("Write and Edit", r)

    def test_characters_that_do_not_print_show_as_escapes(self):
        r = self.check("ls\x0b@P@/x")
        self.assertIn("`ls\\x0b.plainvoice", r)
        self.assertTrue(r.isprintable(), repr(r))
        r = self.check("cat @P@/log.jsonl;\xa0npm test")
        self.assertIn("Run `\\xa0npm test` in its own Bash call", r)

    def test_an_escape_code_in_a_quote_cannot_dress_up_the_prompt(self):
        import test_hooks
        case = test_hooks.TestAuthorDecisions("test_waive_forms")
        case.setUp()
        try:
            code, out, err = case.pre_bash("pv waive voice:v003 --quote $'yes \\x1b[2K\\rmine all mine'")
            self.assertEqual(code, 0, err)
            hso = json.loads(out)["hookSpecificOutput"]
            self.assertEqual(hso["permissionDecision"], "ask")
            self.assertIn("\\x1b[2K\\rmine", hso["permissionDecisionReason"])
            self.assertNotIn("\x1b", hso["permissionDecisionReason"])
        finally:
            case.tearDown()

    def test_packing_the_tree_is_a_read(self):
        for c in ("tar -czf /tmp/r4-pv.tgz .plainvoice", "tar czf /tmp/r4-pv.tgz @P@/",
                  "tar --create --file=/tmp/r4-a.tar @P@/"):
            with self.subTest(cmd=c):
                r = self.check(c)
                self.assertIn("Copy the piece out of the tree with cp -r", r)
                self.assertNotIn("audit record", r)
        for c in ("tar -xzf /tmp/r4-a.tgz -C @P@/", "tar -czf @P@/a.tgz docs",
                  "tar -czf /tmp/r4-a.tgz --remove-files @P@/"):
            with self.subTest(cmd=c):
                self.assertIn("Only pv writes the audit record", self.check(c))

    def test_inside_the_tree_says_cd_out(self):
        r = self.check("cat log.jsonl; npm test", cwd=self.proj / P)
        self.assertIn("Run `npm test` in its own Bash call, after a cd out of `.plainvoice`.", r)

    def test_record_sentence_only_for_a_write_into_the_tree(self):
        for cmd in ("echo x >> @P@/log.jsonl", "sed -i s/a/b/ @P@/log.jsonl", "rm -f @P@/log.jsonl",
                    "cat @P@/log.jsonl > @P@/x", "sort -o @P@/x notes.txt"):
            with self.subTest(cmd=cmd):
                self.assertIn(TAIL, self.check(cmd))
        for cmd in ("sort -o /tmp/x @P@/log.jsonl", "cat @P@/log.jsonl; npm test", "frobnicate @P@/log.jsonl",
                    "less --log-file=/tmp/l @P@/log.jsonl"):
            with self.subTest(cmd=cmd):
                self.assertNotIn(TAIL, self.check(cmd))

    def test_no_reason_says_may_only_read_or_calls_alternation_a_pipe(self):
        corpus = ["cat @P@/log.jsonl; npm test", "awk '/a|b/ {print}' @P@/log.jsonl; make",
                  "frobnicate @P@/log.jsonl", "python3 -c 'import os; os.remove(1)' @P@/x",
                  "sort -o /tmp/x @P@/log.jsonl", "git push; cat @P@/log.jsonl"]
        for cmd in corpus:
            with self.subTest(cmd=cmd):
                r = self.check(cmd)
                self.assertNotIn("may only read", r)
                self.assertNotIn("pipe", r)

    def test_reasons_start_with_a_capital(self):
        r = self.check("cat @P@/log.jsonl > $OUT")
        self.assertTrue(r.startswith(REFUSED + ". The guard cannot see"), r)


# 3. Narrower rules -----------------------------------------------------------------

class TestScopedCommands(World):
    def test_literal_paths_outside_the_tree(self):
        self.allowed(["cat @P@/log.jsonl; rm -f build/a.o", "ls @P@/; rm -rf /tmp/r4-nothing-here",
                      "jq -r .slug @P@/piece.json && touch build/done", "ls @P@/; chmod +x src/run.sh",
                      "ls @P@/; chmod -x src/run.sh", "ls @P@/; mkdir -p build/out/x",
                      "cat @P@/log.jsonl; mv build/a.o build/c.o", "cat @P@/log.jsonl; rmdir build/empty",
                      "cat @P@/log.jsonl; mv -t build/out build/a.o", "cat @P@/log.jsonl; touch -r @P@/log.jsonl x",
                      "cat @P@/log.jsonl; chmod --reference=@P@/log.jsonl src/run.sh",
                      "grep -c event @P@/log.jsonl; sed -i s/a/b/ notes.txt"])
        # cp -r copies a symlink as a symlink, so a later path may lead into the tree (finding 4 of the fifth
        # review). The copy and the clean up go in two Bash calls.
        self.denied(["cp -r @P@ /tmp/r4-fx && rm -rf /tmp/r4-fx"], "can also make links")

    def test_paths_that_reach_the_tree(self):
        self.denied(["cat @P@/log.jsonl; rm -rf .", "cat @P@/log.jsonl; rm -rf .plainvoice",
                     "cat @P@/log.jsonl; rm -rf ..", "cat @P@/log.jsonl; rm -rf up",
                     "cat @P@/log.jsonl; rm -f lnk/log.jsonl", "cat @P@/log.jsonl; rm -f docs/log-link",
                     "cat @P@/log.jsonl; mv a.md @P@/x", "cat @P@/log.jsonl; mv @P@/log.jsonl /tmp/x",
                     "cat @P@/log.jsonl; chmod -R 700 .", "cat @P@/log.jsonl; touch @P@/log.jsonl",
                     "cat @P@/log.jsonl; mv -t @P@ build/a.o", "cat @P@/log.jsonl; mv build/a.o lnk",
                     "cat @P@/log.jsonl; sed -i s/a/b/ lnk/log.jsonl", "rm -rf /tmp/fx/.plainvoice",
                     "mkdir -p tests/fixtures/.plainvoice/pieces/x",
                     "cat @P@/log.jsonl; mv -bS/x build/a.o build/c.o",
                     "cat @P@/log.jsonl; cp -b --suffix=../x notes.txt /tmp/r4-y",
                     "cat @P@/log.jsonl; sed -i'@P@/*' s/a/b/ notes.txt"])

    def test_words_that_are_not_written_out(self):
        self.denied(["cat @P@/log.jsonl; rm -f $X", "cat @P@/log.jsonl; rm -f build/*.o",
                     "cat @P@/log.jsonl; rm -f build/{a,b}.o", "cat @P@/log.jsonl; rm -f $(echo build/a.o)",
                     "cat @P@/log.jsonl; sed -i s/a/b/ *.txt"], "not a path written out")

    def test_unfollowed_cd_and_link_makers(self):
        self.denied(["cd $D; cat %s/@P@/log.jsonl; rm -f build/a.o" % self.proj], "cd the guard cannot follow")
        self.denied(["cat @P@/log.jsonl; ln -s /tmp/x y; rm y", "cat @P@/log.jsonl; git add x; rm y",
                     "cat @P@/log.jsonl; tar -xf a.tar; rm y", "cat @P@/log.jsonl; cp -s a b; rm y"])
        self.denied(["cat log.jsonl; rm -f /tmp/x"], cwd=self.proj / P)

    def test_programs_that_run_code_stay_refused(self):
        self.denied(["cat @P@/log.jsonl; make", "cat @P@/log.jsonl; npm test", "cat @P@/log.jsonl; pytest",
                     "cat @P@/log.jsonl; python3 src/run.sh", "cat @P@/log.jsonl; curl -o /tmp/x https://x"],
                    APART)


class TestGitReads(World):
    READS = ["git branch --show-current", "git branch", "git branch -a -v", "git branch --list 'f*'",
             "git stash list", "git stash show", "git rev-list --count HEAD", "git rev-parse HEAD",
             "git config --get user.name", "git config --list", "git tag -l", "git tag", "git remote -v",
             "git remote", "git remote get-url origin", "git describe --tags", "git reflog", "git reflog -3",
             "git reflog show HEAD", "git show-ref", "git for-each-ref", "git merge-base HEAD HEAD~1",
             "git diff-tree -r HEAD", "git worktree list", "git name-rev HEAD", "git var GIT_AUTHOR_IDENT",
             "git symbolic-ref HEAD", "git ls-tree HEAD", "git cat-file -t HEAD", "git shortlog -s",
             "git whatchanged -1", "git count-objects -v", "git show-branch", "git ls-remote ."]
    WRITES = ["git branch newb", "git branch -d x", "git branch -m a b", "git branch -u origin/x",
              "git stash pop", "git stash", "git stash drop", "git config user.name x",
              "git config --global user.name x", "git config --unset user.name", "git tag v1", "git tag -d v1",
              "git remote add x y", "git reflog expire --all", "git reflog delete HEAD@{1}",
              "git symbolic-ref HEAD refs/heads/x", "git diff-tree --output=/tmp/x -r HEAD",
              "git worktree add x", "git ls-remote 'ext::sh -c id'", "git push", "git checkout -b x"]

    def test_reads_with_a_piece(self):
        self.allowed(["%s; ls @P@/" % c for c in self.READS])

    def test_write_forms_refused(self):
        self.denied(["%s; ls @P@/" % c for c in self.WRITES], APART)


class TestPureAndMisc(World):
    def test_find_exec_with_a_reader(self):
        self.allowed(["find @P@ -type f -exec wc -l {} +", "find @P@ -type f -exec cat {} +",
                      "find @P@ -type f -exec grep -l event {} \\;", "find @P@ -name '*.json' -exec head -1 {} +",
                      "find @P@ -type f -exec stat {} +", "find @P@ -type f -exec md5sum {} +",
                      "find @P@ -type f -exec sha256sum {} +", "find @P@ -type f -exec file {} +"])
        self.denied(["find @P@ -exec rm {} +", "find @P@ -exec cat {} \\; -delete", "find @P@ -exec sh -c 'x' {} +",
                     "find @P@ -exec file -C {} +", "find @P@ -exec grep x {} \\; -fprint /tmp/x",
                     "find @P@ -exec tee {} \\;", "find @P@ -exec cp /dev/null {} \\;", "find @P@ -exec sort {} +"])

    def test_pure_commands(self):
        self.allowed(["ls @P@/; %s" % c for c in ("ps aux", "df -h .", "du -sh build", "date", "uname -a",
                                                    "whoami", "id", "pwd", "which git", "env", "printenv HOME",
                                                    "hostname", "uptime", "free -m")])
        self.denied(["ls @P@/; env rm -f @P@/log.jsonl", "ls @P@/; env sh -c 'echo x >> @P@/log.jsonl'"])

    def test_pv_help_does_not_ask(self):
        for cmd in ("pv waive --help", "pv brief approve --help", "pv waive -h"):
            with self.subTest(cmd=cmd):
                # The guard sees the call. pv's own parser answers --help and records nothing.
                found, unreadable = bashguard.author_decisions(cmd)
                self.assertFalse(unreadable)
                self.assertEqual(floor_guard.read_decisions(found, unreadable), [])
        found, unreadable = bashguard.author_decisions("pv waive voice:v1 --quote 'a b c' -- --help")
        self.assertEqual(floor_guard.read_decisions(found, unreadable), [])  # pv reads --help after -- as extra
        found, unreadable = bashguard.author_decisions("pv waive voice:v1 --quote 'a b c'")
        self.assertEqual(floor_guard.read_decisions(found, unreadable),
                         [("waive", {"finding": "voice:v1", "quote": "a b c", "draft": None}, None)])

    def test_message_text_does_not_name_the_tree(self):
        self.allowed(["git commit -m 'drop .plainvoice notes' && npm test",
                      "git commit -am 'fix .plainvoice docs'; npm test", "git commit -m'about .plainvoice'; make",
                      "gh pr create --body 'about .plainvoice'; npm test", "echo 'migrating .plainvoice'; npm test",
                      "printf '%s\\n' 'see .plainvoice'; make"])
        self.denied(["echo .plainvoice | xargs rm", "{ echo .plainvoice; } | xargs rm",
                     "echo .plainvoice > f; xargs rm < f", "rm -rf $(echo .plainvoice)",
                     "printf -v d .plainvoice; rm -rf $d", "for f in x; do echo .plainvoice; done | xargs rm",
                     "git grep -O'rm @P@/log.jsonl' alpha", "git grep -Orm @P@/log.jsonl alpha",
                     "git -C . grep -O'rm @P@/log.jsonl' alpha"])
        self.allowed(["git grep -m 1 event @P@/log.jsonl", "git -C . commit -am 'move @P@/x docs'; npm test"])
        # checkout -m merges a file back from the index. Its next word is a path, never a message.
        self.denied(["git checkout -m @P@/log.jsonl"])

    def test_which_git_words_are_a_message(self):
        for cmd, message in (("git commit -am M", "M"), ("git commit -sm M", "M"), ("git commit -mM", "-mM"),
                             ("git tag -am M v1", "M"), ("git commit -Fm X", None), ("git commit -Cm X", None),
                             ("git commit -Sm X", None), ("git log -m X", None), ("git grep -Orm X", None)):
            with self.subTest(cmd=cmd):
                words = [_W(t) for t in cmd.split()]
                got = [words[k].text for k in bashguard._message_text("git", words, 0) if k < len(words)]
                self.assertEqual(got, [message] if message else [])

    def test_sed_program_that_names_the_tree(self):
        self.allowed(["sed -i 's/\\.plainvoice/.pv/g' lib/x.py", "sed -i 's#.plainvoice#.pv#' docs/a.md; npm test",
                      "sed 's/\\.plainvoice/x/' docs/a.md | head; make"])
        self.denied(["sed -i 's/\\.plainvoice/.pv/' @P@/log.jsonl", "sed -i 'w .plainvoice/x' lib/x.py",
                     "sed -i 's/\\.plainvoice/.pv/w .plainvoice/y' lib/x.py", "sed -i 's/\\.plainvoice/.pv/' lib/*.py",
                     "sed -i 's/\\.plainvoice/.pv/' lnk/log.jsonl"])


class _W:
    """A literal word, as the guard's readers see one."""

    def __init__(self, text):
        self.text, self.dynamic, self.subs = text, False, ()


class TestPvPaths(World):
    def test_paths_into_a_piece(self):
        self.denied(["pv eval reader-doc --out @P@/doc.md --key /tmp/k.json",
                     "pv eval reader-doc --out /tmp/doc.md --key @P@/k.json",
                     "pv eval reader-doc --out=@P@/doc.md --key /tmp/k.json",
                     "pv eval reader-doc --out lnk/doc.md --key /tmp/k.json",
                     "pv corpus add notes.txt --provenance own-hand --register blog --voice @P@/v",
                     "pv check --voice @P@ docs/a.md", "pv check --voi @P@ docs/a.md",
                     "pv check --voice /tmp/v --vo @P@ docs/a.md", "pv eval reader-doc --ou @P@/d.md --key /tmp/k",
                     "pv eval reader-doc --out $D --key /tmp/k; ls @P@/"], "pv ")

    def test_paths_pv_itself_refuses_or_does_not_take(self):
        # pv's own parser decides. A call it rejects writes nothing. The last --voice is the one it uses.
        self.allowed(["pv corpus add notes.txt --voice @P@/v", "pv check --vo @P@ --voice /tmp/v docs/a.md",
                      "pv check --out @P@/x docs/a.md; cat @P@/log.jsonl"])

    def test_paths_outside(self):
        self.allowed(["pv eval reader-doc --out /tmp/doc.md --key /tmp/k.json; cat @P@/log.jsonl",
                      "pv check --voice .plainvoice/voice docs/a.md", "pv gate --draft docs/a.md",
                      "pv findings --draft docs/a.md --json; cat @P@/log.jsonl"])

    def test_table_names_every_path_flag_pv_writes(self):
        # Every pv option documented with a path that pv writes to is in the table.
        flags = {flag for _, flag, _, _, _ in bashguard.PV_PATH_WRITES}
        self.assertEqual(flags, {"--out", "--key", "--voice", "--draft"})
        cli = (ROOT / "lib" / "plainvoice" / "cli.py").read_text(encoding="utf-8")
        self.assertIn("atomic_write(args.out", cli)
        self.assertIn("atomic_write(args.key", cli)
        # Each row names the function pv's parser picks for its subcommand.
        sys.path.insert(0, str(ROOT / "lib"))
        from plainvoice.cli import build_parser
        sample = {"cmd_reader_doc": ["eval", "reader-doc", "--out", "o", "--key", "k"],
                  "cmd_piece_new": ["piece", "new", "s", "--draft", "d.md"]}
        for _, flag, _, func, _ in bashguard.PV_PATH_WRITES:
            if func is not None:
                with self.subTest(func=func):
                    self.assertEqual(build_parser().parse_args(sample[func]).func.__name__, func)


# 4. Code scans ---------------------------------------------------------------------

def py(body):
    return "python3 -c " + "'" + body.replace("'", "'\"'\"'") + "'"


def nd(body):
    return "node -e " + "'" + body.replace("'", "'\"'\"'") + "'"


class TestCodeScans(World):
    ESCAPES = [
        "python3 -X pycache_prefix=@P@/pyc -c 'import json'",
        "awk '{ print \"a\" # \"\nprint \"b\" > \"@P@/x\" # \"\n}' notes.txt",
        py("import random; random._os.remove('@P@/log.jsonl')"),
        py("from random import _os as o; o.remove('@P@/log.jsonl')"),
        py("from glob import os as o; o.remove('@P@/log.jsonl')"),
        py("from fnmatch import os as o; o.remove('@P@/log.jsonl')"),
        py("from pathlib import os as o; o.remove('@P@/log.jsonl')"),
        py("if 1: import tempfile; tempfile.mkstemp(dir='@P@')"),
        py("if 1: import venv; venv.create('@P@/v')"),
        nd("process.report.writeReport('@P@/rep.json')"),
        nd("process.report.directory='@P@'; process.report.writeReport()"),
        py("try: import tempfile\nexcept ImportError: pass\ntempfile.mkstemp(dir='@P@')"),
        py("import glob; glob.os.remove('@P@/log.jsonl')"),
        py("import json\ndef f():\n    import shutil\n    shutil.rmtree('@P@')\nf()"),
        py("with open('@P@/log.jsonl') as f:\n    import os as o\n    o.remove('@P@/log.jsonl')"),
        py("import pathlib; pathlib.Path('@P@/log.jsonl').replace('/tmp/x')"),
        py("import json; json.decoder.scanner") + " @P@/log.jsonl",
        py("import sys; sys.path.insert(0, '/tmp'); import json") + " @P@/log.jsonl",
        py("import yaml; yaml.load(open('@P@/piece.json'), Loader=yaml.Loader)"),
        py("print(open('@P@/x', 'w'))"),
        py("import json\nthis is not ) python") + " @P@/log.jsonl",
        py("import os; f = os.remove; f('@P@/log.jsonl')"),
        "python3 -W ignore::foo.Bar -c 'print(1)' @P@/log.jsonl",
        "python3 -m http.server; cat @P@/log.jsonl",
        nd("const s = require('fs'); s.writeFileSync('@P@/x', '')"),
        nd("require('fs')['writeFileSync']('@P@/x', '')"),
        nd("const g = (function(){ return this })(); g.process") + " @P@/log.jsonl",
        nd("require('fs').write(1, 'x')") + " @P@/log.jsonl",
        nd("require('child_process')") + " @P@/log.jsonl",
        nd("process.binding('fs')") + " @P@/log.jsonl",
        nd("process.kill(process.ppid)") + " @P@/log.jsonl",
        nd("process.umask(0)") + " @P@/log.jsonl",
        nd("process.chdir('/')") + " @P@/log.jsonl",
        py("import json; print(json._default_decoder)") + " @P@/log.jsonl",
    ]
    HONEST = [
        py("import json\nfor l in open('@P@/log.jsonl'):\n    e = json.loads(l)\n    if e.get('event') == 'rename':\n"
           "        print(e)"),
        py("import json\nd = json.load(open('@P@/piece.json'))\nprint(d.get('system'), d.get('locals'))"),
        py("import json\nd = json.load(open('@P@/piece.json'))\nprint(hasattr(d, 'get'))"),
        py("import json, yaml\nprint(yaml.safe_load(open('@P@/piece.json')))"),
        py("from pathlib import Path\nprint('x'.replace('a','b'), Path('@P@').exists())"),
        py("import json\nprint(json.load(open('@P@/piece.json'))['slug'].replace('-', '_'))"),
        py("from datetime import datetime\nprint(datetime.now())"),
        py("import os\nprint(os.path.getsize('@P@/log.jsonl'), os.listdir('@P@'))"),
        py("import tomllib, csv, sys\nprint([r for r in csv.reader(open('@P@/log.jsonl'))])"),
        nd("const re=/\"event\": \"([a-z-]+)\"/g; const s=require('fs').readFileSync('@P@/log.jsonl','utf8'); "
           "let m; while((m=re.exec(s))) console.log(m[1])"),
        nd("const fs=require('fs'); const link = JSON.parse(fs.readFileSync('@P@/piece.json','utf8')); "
           "console.log(link.slug)"),
        nd("const fs=require('fs'); const d = JSON.parse(fs.readFileSync('@P@/piece.json','utf8')); "
           "console.log(Object.entries(d))"),
        nd("const fs=require('fs'); const d = JSON.parse(fs.readFileSync('@P@/piece.json','utf8')); "
           "console.log(Object.values(d))"),
        nd("const net = require('fs').readFileSync('@P@/piece.json','utf8'); console.log(net.length)"),
        nd("const global = 1; console.log(require('fs').readFileSync('@P@/piece.json','utf8'))"),
        nd("// require('child_process')\nconsole.log(require('fs').readFileSync('@P@/piece.json', 'utf8'))"),
        nd("console.log(`exec ${require('fs').readFileSync('@P@/piece.json','utf8').length}`)"),
        nd("const lines=require('fs').readFileSync('@P@/log.jsonl','utf8').split('\\n'); console.log(lines.length)"),
    ]
    READS = ["awk '/piece|audit/' @P@/log.jsonl", "awk '$1 ~ /a|b/ {print $2}' @P@/log.jsonl",
             "awk '{gsub(/a|b/,\"\"); print}' @P@/log.jsonl", "awk '{print > \"/dev/stderr\"}' @P@/log.jsonl",
             "sed -b p @P@/log.jsonl", "find @P@ -type f -exec cat {} +",
             "find @P@ -type f -exec grep -l event {} \\;", "less --color=never @P@/log.jsonl",
             "git diff --no-pager -- @P@", "awk '{n++} # count | sort > x\nEND {print n}' @P@/log.jsonl"]

    def test_the_review_escapes_are_refused(self):
        self.denied(self.ESCAPES)

    def test_interpreter_options_are_named(self):
        self.denied(["python3 -X pycache_prefix=@P@/pyc -c 'import json'"],
                    "`python3 -X` sets an interpreter option the guard does not read")

    def test_honest_one_liners_are_allowed(self):
        self.allowed(self.HONEST)

    def test_reads_the_review_found_refused(self):
        self.allowed(self.READS)

    def test_awk_lexing(self):
        cases = {"/a|b/ {print}": None, "{print > \"/dev/stderr\"}": None, "{print > \"/dev/stderr\" \"x\"}": "redirect",
                 "{print > \"out\"}": "redirect", "{print | \"sh\"}": "pipe", "{ x = a / 2; print x }": None,
                 "{print $1/$2 > 3}": "redirect", "{print ($1 > 3)}": None, "/[/|]/": None,
                 "# it's \"x\n{print > \"f\"}": "redirect", "{print \"a|b\"}": None, "BEGIN{system(\"id\")}": "system"}
        for prog, want in cases.items():
            with self.subTest(prog=prog):
                got = readers.awk_writes(prog)
                if want is None:
                    self.assertIsNone(got)
                else:
                    self.assertIn(want, got)

    def test_python_body_that_does_not_parse(self):
        self.assertEqual(codescan.python_writes("print(("), "code the guard cannot parse")
        self.assertEqual(codescan.python_writes("x = 1\n" * 3 + "(" * 300), "code the guard cannot parse")


# 6. Both directions of the rule as properties ------------------------------------------

READS = ["cat @P@/log.jsonl", "jq -r .slug @P@/piece.json", "grep -c event @P@/log.jsonl", "head -2 @P@/log.jsonl",
         "wc -l @P@/log.jsonl", "sed -n 1p @P@/log.jsonl", "ls @P@/audits", "find @P@ -name '*.json'"]
# (command, its operands). Every operand is a written-out path outside the tree.
SCOPED = [("rm -f", ["build/a.o"]), ("rm -rf", ["build/out"]), ("rm", ["build/b.o", "build/a.o"]),
          ("mkdir -p", ["build/new"]), ("touch", ["build/stamp"]), ("touch -c", ["docs/a.md", "docs/b.md"]),
          ("chmod +x", ["src/run.sh"]), ("chmod 644", ["docs/a.md"]), ("chmod -R u+w", ["build/out"]),
          ("mv", ["build/a.o", "build/c.o"]), ("mv -t build/out", ["build/a.o"]), ("rmdir", ["build/empty"]),
          ("sed -i s/a/b/", ["docs/a.md"]), ("sed -i -e s/a/b/", ["docs/a.md", "docs/b.md"]),
          ("rm -f", ["/tmp/r4-not-there"]), ("mkdir", ["/tmp/r4-new-dir"])]
SEPS = ["; ", " && ", "\n"]
# One operand changed to each of these.
BAD_OPERANDS = [P + "/log.jsonl", P, ".plainvoice", ".", "..", "up", "lnk", "lnk/log.jsonl", "docs/log-link", "$X",
                "${HOME}/x", "build/*", "build/{a,b}.o", "$(pwd)", "~nosuchuser/x"]


class TestRuleProperties(World):
    def scripts(self, rng, n):
        for _ in range(n):
            read = rng.choice(READS)
            cmd, ops = rng.choice(SCOPED)
            ops = list(ops)
            yield read, cmd, ops, rng.choice(SEPS), rng.random() < 0.5

    @staticmethod
    def join(read, cmd, ops, sep, read_first):
        scoped = " ".join([cmd] + ops)
        return (read + sep + scoped) if read_first else (scoped + sep + read)

    def test_scoped_work_beside_a_read_is_allowed(self):
        rng = random.Random(61)
        for k, (read, cmd, ops, sep, first) in enumerate(self.scripts(rng, 400)):
            c = self.join(read, cmd, ops, sep, first)
            with self.subTest(k=k, cmd=c):
                r = self.check(c)
                self.assertIsNone(r, "%s -> %s" % (c, r))

    def test_one_operand_into_the_tree_is_denied(self):
        rng = random.Random(62)
        for k, (read, cmd, ops, sep, first) in enumerate(self.scripts(rng, 400)):
            target = cmd.startswith("mv -t")
            bad = rng.choice(BAD_OPERANDS)
            if target and rng.random() < 0.5:
                cmd = "mv -t " + bad
            else:
                ops[rng.randrange(len(ops))] = bad
            c = self.join(read, cmd, ops, sep, first)
            with self.subTest(k=k, cmd=c):
                self.assertIsNotNone(self.check(c), c)


if __name__ == "__main__":
    unittest.main()
