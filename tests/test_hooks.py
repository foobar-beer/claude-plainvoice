"""The three hooks, each run as a subprocess fed hook JSON on stdin.

Every test builds its own home, cache, project and (when it needs one) voice
inside the suite's sandbox from helpers.py. The hook runs with an environment
that holds only those and the sandbox's XDG dirs, so no real voice or cache on
the machine can leak in. The sandbox is removed when the run ends. The long
dashes are written as escapes so this file stays clean.
"""

import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import helpers  # noqa: E402  (the hermetic sandbox plus lib/ on sys.path)

from plainvoice.voice import Store  # noqa: E402

ROOT = helpers.ROOT
HOOKS = ROOT / "hooks"

EM = "\u2014"
EN = "\u2013"
COMMA_AND = "," + " and"  # built in parts so this file holds no literal one
CLEAN = ("We moved the parser into its own module last spring because the old layout kept breaking "
         "the release build.")
LONG = ("The new layout puts every format behind one small interface, which made the tests far easier "
        "to read and run.")


# How a test starts a hook. "fork" (the default) asks a helper process to fork a child for each run.
# The helper is a fresh python3 that imported the hooks and the library once and never ran a hook,
# so each child starts from the state python3 hook.py reaches after its imports, without paying for
# the interpreter start and the imports again. The child runs the hook file as __main__ with the
# test's stdin, environment and working directory. "subprocess" runs python3 on the file, as Claude
# Code does. A test that copies the hooks to plant a change always runs the copy as a subprocess.
# PLAINVOICE_HOOK_RUNNER=subprocess runs the whole suite the slow way.
RUNNER = os.environ.get("PLAINVOICE_HOOK_RUNNER", "fork")
if RUNNER not in ("fork", "subprocess"):
    raise SystemExit("PLAINVOICE_HOOK_RUNNER is fork or subprocess, not %r" % RUNNER)
# Hook runs at once in run_many. PLAINVOICE_TEST_PARALLEL lowers it on a busy machine.
PARALLEL = max(1, int(os.environ.get("PLAINVOICE_TEST_PARALLEL") or min(8, os.cpu_count() or 1)))

# The helper. It reads one JSON request per line on stdin and answers one JSON line per finished run.
FORK_HELPER = r"""
import builtins, json, os, select, signal, sys, tempfile, time, traceback, types
hooks, lib = sys.argv[1], sys.argv[2]
sys.path[:0] = [hooks, lib]
import pvhook, bashguard, readers, codescan, shellparse  # noqa: F401 (what the hooks import first)
for name in sorted(os.listdir(os.path.join(lib, "plainvoice"))):
    if name.endswith(".py"):
        __import__("plainvoice." + name[:-3] if name != "__init__.py" else "plainvoice")
codes = {}
running = {}
buf = b""
out = sys.stdout.buffer

def start(req):
    script = req["script"]
    if script not in codes:
        with open(script, "rb") as fh:
            codes[script] = compile(fh.read(), script, "exec")
    files = [tempfile.TemporaryFile() for _ in range(3)]
    files[0].write(req["stdin"].encode("utf-8"))
    files[0].seek(0)
    out.flush()
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            signal.signal(signal.SIGCHLD, signal.SIG_DFL)
            for fd, f in enumerate(files):
                os.dup2(f.fileno(), fd)
            os.chdir(req["cwd"])
            os.environ.clear()
            os.environ.update(req["env"])
            tempfile.tempdir = None
            sys.stdin = open(0, "r", encoding="utf-8", closefd=False)
            sys.stdout = open(1, "w", encoding="utf-8", closefd=False)
            sys.stderr = open(2, "w", encoding="utf-8", closefd=False)
            sys.argv = [script]
            sys.path[0] = os.path.dirname(script)
            main = types.ModuleType("__main__")
            main.__file__ = script
            main.__builtins__ = builtins
            sys.modules["__main__"] = main
            try:
                exec(codes[script], main.__dict__)
                code = 0
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
            except BaseException:
                traceback.print_exc()
                code = 1
            sys.stdout.flush()
            sys.stderr.flush()
        finally:
            os._exit(code)
    files[0].close()
    running[pid] = (req["id"], files[1], files[2], time.monotonic() + req["timeout"])

def answer(rid, status, fout, ferr, killed=False):
    texts = []
    for f in (fout, ferr):
        f.seek(0)
        texts.append(f.read().decode("utf-8"))
        f.close()
    code = os.waitstatus_to_exitcode(status) if status is not None else -9
    out.write((json.dumps({"id": rid, "code": code, "out": texts[0], "err": texts[1], "killed": killed}) + "\n")
              .encode("utf-8"))
    out.flush()

closed = False
while not closed or running:
    ready, _, _ = select.select([] if closed else [0], [], [], 0.002 if running else None)
    if ready:
        chunk = os.read(0, 1 << 20)
        if not chunk:
            closed = True
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            start(json.loads(line))
    while running:
        pid, status = os.waitpid(-1, os.WNOHANG)
        if not pid:
            break
        rid, fout, ferr, _ = running.pop(pid)
        answer(rid, status, fout, ferr)
    now = time.monotonic()
    for pid, (rid, fout, ferr, end) in list(running.items()):
        if now > end:
            os.kill(pid, 9)
            os.waitpid(pid, 0)
            running.pop(pid)
            answer(rid, None, fout, ferr, killed=True)
"""
_helper = []


def _stop_helper():
    for h in _helper:
        h.stdin.close()
        h.wait(30)
        h.stdout.close()


atexit.register(_stop_helper)


def _fork_helper():
    if not _helper or _helper[0].poll() is not None:
        env = dict(os.environ)
        env.update({"PYTHONIOENCODING": "utf-8", "TMPDIR": str(helpers.SANDBOX)})
        _helper[:] = [subprocess.Popen([sys.executable, "-c", FORK_HELPER, str(ROOT / "hooks"), str(ROOT / "lib")],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, cwd=str(helpers.SANDBOX))]
    return _helper[0]


def _forked_runs(data, env, cwd, timeout=120):
    """Run each (script, stdin bytes) in a child of the helper. Returns (returncode, stdout, stderr) for each."""
    helper = _fork_helper()
    results, sent, done = [None] * len(data), 0, 0
    while done < len(data):
        while sent < len(data) and sent - done < PARALLEL:
            script, body = data[sent]
            req = {"id": sent, "script": str(script), "stdin": body.decode("utf-8"), "env": env, "cwd": cwd,
                   "timeout": timeout}
            helper.stdin.write((json.dumps(req) + "\n").encode("utf-8"))
            helper.stdin.flush()
            sent += 1
        line = helper.stdout.readline()
        if not line:
            raise RuntimeError("the hook fork helper exited (code %s)" % helper.poll())
        got = json.loads(line)
        if got["killed"]:
            raise subprocess.TimeoutExpired([str(data[got["id"]][0])], timeout)
        results[got["id"]] = (got["code"], got["out"], got["err"])
        done += 1
    return results


class HookCase(unittest.TestCase):
    """A temp world with HOME, a cache, a project holding .git and an optional voice."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hooks-", dir=str(helpers.SANDBOX)))
        self.home = self.tmp / "home"
        self.cache = self.tmp / "cache"
        self.proj = self.tmp / "proj"
        self.voice_dir = self.tmp / "voice"
        for d in (self.home, self.cache, self.proj / ".git"):
            d.mkdir(parents=True)
        self.store = None

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # World building
    def make_voice(self, name="Synthetic Author"):
        self.store = Store(self.voice_dir)
        self.store.init(name, summary="A synthetic voice for the hook tests.")
        return self.store

    def dial(self, key, value):
        self.store.dial_set(key, value)

    def rule(self, rid, title, regex, severity="block", scope="sentence", kind="ban"):
        self.store.rule_add({"id": rid, "title": title, "statement": "Do not write %s." % regex,
                             "kind": kind, "severity": severity, "scope": scope,
                             "patterns": [{"regex": regex, "flags": "i"}]})

    def write(self, rel, text):
        p = self.proj / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def piece(self, slug, rel, text):
        from plainvoice import piece as PC
        p = self.write(rel, text)
        old = os.environ.get("CLAUDE_PROJECT_DIR")
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        try:
            PC.new_piece(slug, str(p))
        finally:
            if old is None:
                os.environ.pop("CLAUDE_PROJECT_DIR", None)
            else:
                os.environ["CLAUDE_PROJECT_DIR"] = old
        return p

    # Running a hook
    def env(self):
        e = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8", "PYTHONIOENCODING": "utf-8"}
        e.update(helpers.HERMETIC_ENV)
        e.update({"HOME": str(self.home), "PLAINVOICE_CACHE": str(self.cache),
                  "CLAUDE_PROJECT_DIR": str(self.proj)})
        if self.store is not None:
            e["PLAINVOICE_HOME"] = str(self.voice_dir)
        else:
            e.pop("PLAINVOICE_HOME")
        return e

    def run_hook(self, name, payload=None, raw=None):
        return self.run_many([(name, payload, raw)])[0]

    def run_many(self, jobs):
        """Run the hook for each (name, payload, raw) at once. Returns (returncode, stdout, stderr) for each."""
        env, cwd = self.env(), str(self.proj)
        data = [(HOOKS / ("%s.py" % name), (raw if raw is not None else json.dumps(payload)).encode("utf-8"))
                for name, payload, raw in jobs]
        if RUNNER == "fork" and HOOKS == ROOT / "hooks":
            return _forked_runs(data, env, cwd)

        def one(item):
            script, body = item
            r = subprocess.run([sys.executable, str(script)], input=body, capture_output=True, env=env, cwd=cwd,
                               timeout=120)
            return r.returncode, r.stdout.decode("utf-8"), r.stderr.decode("utf-8")
        if len(data) == 1:
            return [one(data[0])]
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(PARALLEL) as ex:
            return list(ex.map(one, data))

    def cpu_run(self, name, payload):
        """Run a hook the way hooks.json does (python3 -E -S). Returns (returncode, stdout, stderr, CPU seconds).

        The CPU time is the hook's own and its worker's, from wait4, so it
        does not grow with the load of the machine the way wall time does.
        """
        with tempfile.TemporaryFile() as fout, tempfile.TemporaryFile() as ferr:
            p = subprocess.Popen([sys.executable, "-E", "-S", str(HOOKS / ("%s.py" % name))], stdin=subprocess.PIPE,
                                 stdout=fout, stderr=ferr, env=self.env(), cwd=str(self.proj))
            p.stdin.write(json.dumps(payload).encode("utf-8"))
            p.stdin.close()
            _, status, usage = os.wait4(p.pid, 0)
            p.returncode = os.waitstatus_to_exitcode(status)
            fout.seek(0)
            ferr.seek(0)
            return (p.returncode, fout.read().decode("utf-8"), ferr.read().decode("utf-8"),
                    usage.ru_utime + usage.ru_stime)

    def payload(self, event, tool=None, tool_input=None, **extra):
        p = {"session_id": "sess-0001", "transcript_path": str(self.home / "t.jsonl"), "cwd": str(self.proj),
             "permission_mode": "default", "hook_event_name": event}
        if tool:
            p.update({"tool_name": tool, "tool_input": tool_input, "tool_use_id": "toolu_01TEST"})
        p.update(extra)
        return p

    def pre_write(self, path, content):
        return self.run_hook("floor_guard", self.payload("PreToolUse", "Write",
                                                         {"file_path": str(path), "content": content}))

    def pre_edit(self, path, old, new, replace_all=False):
        return self.run_hook("floor_guard", self.payload(
            "PreToolUse", "Edit", {"file_path": str(path), "old_string": old, "new_string": new,
                                   "replace_all": replace_all}))

    def pre_bash(self, command):
        return self.run_hook("floor_guard", self.payload("PreToolUse", "Bash",
                                                         {"command": command, "description": "run it"}))

    # Assertions
    def assertAllowed(self, result):
        code, out, err = result
        self.assertEqual(code, 0, err)
        self.assertEqual(out, "", "expected no output, got %s" % out)

    def assertDenied(self, result, *needles):
        code, out, err = result
        self.assertEqual(code, 0, err)
        self.assertTrue(out, "expected a deny, got no output (stderr %s)" % err)
        obj = json.loads(out)
        hso = obj["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PreToolUse")
        self.assertEqual(hso["permissionDecision"], "deny")
        reason = hso["permissionDecisionReason"]
        for n in needles:
            self.assertIn(n, reason)
        return reason

    def context(self, result, event):
        code, out, err = result
        self.assertEqual(code, 0, err)
        self.assertTrue(out, "expected context, got nothing (stderr %s)" % err)
        hso = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], event)
        return hso["additionalContext"]

    def error_log(self):
        p = self.cache / "hook-errors.log"
        return p.read_text(encoding="utf-8") if p.exists() else ""


class TestWiring(unittest.TestCase):
    def test_hooks_json_wires_three_hooks(self):
        cfg = json.loads((HOOKS / "hooks.json").read_text(encoding="utf-8"))
        hooks = cfg["hooks"]
        self.assertEqual(set(hooks), {"PreToolUse", "PostToolUse", "PostToolUseFailure", "SessionStart"})
        for groups in hooks.values():
            for g in groups:
                # -E -S: no PYTHON* variables and no site directory, which halves the start of each hook.
                self.assertEqual(g["hooks"][0]["args"][:2], ["-E", "-S"])
        pre = {g["matcher"]: g["hooks"][0]["args"][-1] for g in hooks["PreToolUse"]}
        self.assertEqual(pre, {"Write|Edit": "${CLAUDE_PLUGIN_ROOT}/hooks/floor_guard.py",
                               "Bash": "${CLAUDE_PLUGIN_ROOT}/hooks/floor_guard.py"})
        post = {g["matcher"]: g["hooks"][0]["args"][-1] for g in hooks["PostToolUse"]}
        self.assertEqual(post, {"Write|Edit": "${CLAUDE_PLUGIN_ROOT}/hooks/draft_check.py",
                                "Bash": "${CLAUDE_PLUGIN_ROOT}/hooks/record_check.py"})
        # A Bash call that exits non-zero fires PostToolUseFailure instead of PostToolUse (checked on Claude
        # Code 2.1.347). A failed command can change the record as well.
        failed = {g["matcher"]: g["hooks"][0]["args"][-1] for g in hooks["PostToolUseFailure"]}
        self.assertEqual(failed, {"Bash": "${CLAUDE_PLUGIN_ROOT}/hooks/record_check.py"})
        for groups in hooks.values():
            for g in groups:
                for h in g["hooks"]:
                    self.assertEqual(h["type"], "command")
                    self.assertEqual(h["command"], "python3")
                    script = h["args"][-1]
                    self.assertTrue(script.startswith("${CLAUDE_PLUGIN_ROOT}/hooks/"))
                    self.assertTrue((ROOT / script.split("}/", 1)[1]).is_file(), script)


class TestFloorGuardFiles(HookCase):
    def setUp(self):
        super().setUp()
        self.make_voice()

    def test_write_allowed(self):
        self.assertAllowed(self.pre_write(self.proj / "docs/a.md", "# Notes\n\n%s %s\n" % (CLEAN, LONG)))

    def test_write_denied_long_dash(self):
        reason = self.assertDenied(self.pre_write(self.proj / "docs/a.md", "# Notes\n\n%s\n\nIt broke %s again.\n"
                                                  % (CLEAN, EM)), "F-DASH", "L5", "fix:", "spaced hyphen")
        self.assertIn("1 block finding", reason)

    def test_write_denied_en_dash(self):
        self.assertDenied(self.pre_write(self.proj / "a.txt", "Pages 4 %s 9 cover it.\n" % EN), "F-DASH", "L1")

    def test_dash_in_code_is_not_prose(self):
        self.assertAllowed(self.pre_write(self.proj / "a.md", "%s\n\n```\nx %s y\n```\n\nUse `a%sb` here.\n"
                                          % (CLEAN, EM, EM)))

    def test_attribution_denied(self):
        self.assertDenied(self.pre_write(self.proj / "a.md", "%s\n\nCo-Authored-By: Claude <noreply@anthropic.com>\n"
                                         % CLEAN), "F-ATTR")

    def test_edit_allowed(self):
        p = self.write("a.md", "%s\n\nAn old line %s with a dash.\n\nThe end of it.\n" % (CLEAN, EM))
        # The file already holds a dash. An edit elsewhere must not be blocked by it.
        self.assertAllowed(self.pre_edit(p, "The end of it.", "The real end of the story."))

    def test_edit_denied_counts_lines_in_new_text(self):
        p = self.write("a.md", "%s\n\nThe end of it.\n" % CLEAN)
        reason = self.assertDenied(self.pre_edit(p, "The end of it.", "A first line.\nA second %s line." % EM),
                                   "F-DASH", "L2", "new text")
        self.assertNotIn("L1 ", reason)

    def test_edit_on_crlf_file(self):
        p = self.proj / "crlf.md"
        p.write_bytes(("%s\r\n\r\nOld %s line.\r\n\r\nThe end of it.\r\n" % (CLEAN, EM)).encode("utf-8"))
        self.assertAllowed(self.pre_edit(p, "The end of it.", "The real end."))
        self.assertDenied(self.pre_edit(p, "The end of it.", "One line.\r\nTwo %s lines." % EM), "F-DASH", "L2")
        self.assertDenied(self.pre_edit(p, "\nThe end of it.", "\nOne line.\nTwo %s lines." % EM), "F-DASH", "L3")

    def test_edit_into_code_fence_allowed(self):
        p = self.write("a.md", "%s\n\n```\nprint(1)\n```\n" % CLEAN)
        self.assertAllowed(self.pre_edit(p, "print(1)", "print('a %s b')" % EM))

    def test_edit_replace_all_checks_every_copy(self):
        p = self.write("a.md", "One TOKEN here.\n\nTwo TOKEN there.\n")
        self.assertDenied(self.pre_edit(p, "TOKEN", "x %s y" % EM, replace_all=True), "F-DASH")

    def test_edit_deletion_allowed(self):
        p = self.write("a.md", "%s\n\nA line %s here.\n" % (CLEAN, EM))
        self.assertAllowed(self.pre_edit(p, "A line %s here." % EM, ""))

    def test_write_inside_voice_store_allowed(self):
        self.assertAllowed(self.pre_write(self.voice_dir / "corpus" / "notes.md", "Mine %s all mine.\n" % EM))

    def test_write_under_plainvoice_dir_allowed(self):
        self.assertAllowed(self.pre_write(self.proj / ".plainvoice/pieces/x/notes.md", "A %s b.\n" % EM))

    def test_non_prose_file_allowed(self):
        self.assertAllowed(self.pre_write(self.proj / "data.json", '{"a": "x %s y"}\n' % EM))
        self.assertAllowed(self.pre_write(self.proj / "tool.py", "# a %s b\nx = 1\n" % EM))

    def test_exempt_glob_allowed(self):
        self.dial("floor.exempt_globs", ["vendor/*", "CHANGELOG.md"])
        self.assertAllowed(self.pre_write(self.proj / "vendor/lib/README.md", "A %s b.\n" % EM))
        self.assertAllowed(self.pre_write(self.proj / "CHANGELOG.md", "A %s b.\n" % EM))
        self.assertDenied(self.pre_write(self.proj / "docs/README.md", "A %s b.\n" % EM), "F-DASH")

    def test_prose_ext_dial(self):
        self.dial("floor.prose_ext", [".md"])
        self.assertAllowed(self.pre_write(self.proj / "a.txt", "A %s b.\n" % EM))

    def test_comma_and_follows_its_dial(self):
        text = "We packed the stones%s we left before noon on the second day of the trip.\n" % COMMA_AND
        self.assertAllowed(self.pre_write(self.proj / "a.md", text))
        self.dial("floor.comma_before_and", "warn")
        self.assertAllowed(self.pre_write(self.proj / "a.md", text))
        self.dial("floor.comma_before_and", "block")
        self.assertDenied(self.pre_write(self.proj / "a.md", text), "F-COMMA-AND")

    def test_candidate_never_blocks(self):
        # The colon reveal is a candidate by default.
        self.assertAllowed(self.pre_write(self.proj / "a.md", "The fix: it was the cache all along, every time.\n"))

    def test_banned_phrase_blocks(self):
        self.dial("floor.banned_phrases", ["synergy"])
        self.assertDenied(self.pre_write(self.proj / "a.md", "We found real synergy in the plan for the build.\n"),
                          "F-BANNED")

    def test_voice_rules_block_only_at_sentence_scope(self):
        self.rule("r-no-journey", "No journey talk", r"\bjourney\b", "block", "sentence")
        self.rule("r-no-truly", "No truly", r"\btruly\b", "warn", "sentence")
        self.rule("r-no-indeed", "No indeed", r"\bindeed\b", "block", "paragraph")
        self.assertDenied(self.pre_write(self.proj / "a.md", "The rewrite was a journey for the team that spring.\n"),
                          "V-RULE")
        self.assertAllowed(self.pre_write(self.proj / "a.md", "The rewrite was truly hard for the team that spring.\n"))
        self.assertAllowed(self.pre_write(self.proj / "a.md", "The rewrite was indeed hard for the team that spring.\n"))

    def test_hit_list_is_capped_at_twelve(self):
        text = "\n\n".join("Line %d has a dash %s here." % (i, EM) for i in range(20)) + "\n"
        reason = self.assertDenied(self.pre_write(self.proj / "a.md", text), "20 block findings",
                                   "8 more block findings not listed.")
        self.assertEqual(sum(1 for ln in reason.splitlines() if " F-DASH " in ln), 12)

    def test_relative_cwd_lookup_uses_hook_cwd(self):
        # The project root comes from CLAUDE_PROJECT_DIR, the glob from the project-relative path.
        self.dial("floor.exempt_globs", ["notes/*.md"])
        self.assertAllowed(self.pre_write(self.proj / "notes/x.md", "A %s b.\n" % EM))


class TestFloorGuardNoVoice(HookCase):
    def test_no_voice_allows_everything(self):
        self.assertAllowed(self.pre_write(self.proj / "a.md", "A %s b.\n" % EM))
        self.assertAllowed(self.pre_bash('git commit -m "a %s b"' % EM))
        self.assertEqual(self.error_log(), "")

    def test_project_voice_resolves_without_home_variable(self):
        # A voice at <project>/.plainvoice/voice/ resolves through CLAUDE_PROJECT_DIR.
        Store(self.proj / ".plainvoice" / "voice").init("Project Voice")
        self.assertDenied(self.pre_write(self.proj / "a.md", "A %s b.\n" % EM), "F-DASH")


class TestCodeComments(HookCase):
    def setUp(self):
        super().setUp()
        self.make_voice()
        self.dial("floor.code_comments", True)

    def test_off_by_default(self):
        self.dial("floor.code_comments", False)
        self.assertAllowed(self.pre_write(self.proj / "t.py", "# a %s b\nx = 1\n" % EM))

    def test_python_comment_denied(self):
        self.assertDenied(self.pre_write(self.proj / "t.py", "x = 1\n# keep it %s fast\n" % EM),
                          "comment L2 F-DASH", "comments and docstrings")

    def test_python_docstring_denied(self):
        src = 'def f():\n    """Return one %s always."""\n    return 1\n' % EM
        self.assertDenied(self.pre_write(self.proj / "t.py", src), "F-DASH", "L2")
        src = 'r"""Module text %s here."""\n\nx = 1\n' % EM
        self.assertDenied(self.pre_write(self.proj / "t.py", src), "F-DASH", "L1")

    def test_string_literal_is_not_a_comment(self):
        self.assertAllowed(self.pre_write(self.proj / "t.py", 'x = "a # b %s c"\ny = """free %s text"""\n'
                                          % (EM, EM)))
        self.assertAllowed(self.pre_write(self.proj / "t.js", 'const u = "http://x %s y";\n' % EM))

    def test_js_and_block_comments_denied(self):
        self.assertDenied(self.pre_write(self.proj / "t.js", "let a = 1; // one %s two\n" % EM), "F-DASH")
        self.assertDenied(self.pre_write(self.proj / "t.ts", "/**\n * Docs %s here.\n */\nlet a = 1;\n" % EM),
                          "F-DASH", "L2")

    def test_shell_hash_inside_word_is_not_a_comment(self):
        self.assertAllowed(self.pre_write(self.proj / "t.sh", 'echo ${#x} "%s"\n' % EM))
        self.assertDenied(self.pre_write(self.proj / "t.sh", "echo hi # say %s hi\n" % EM), "F-DASH")

    def test_attribution_and_comma_in_comments(self):
        self.assertDenied(self.pre_write(self.proj / "t.go", "// Generated with Claude\npackage x\n"), "F-ATTR")
        src = "# fast%s small\nx = 1\n" % COMMA_AND
        self.assertAllowed(self.pre_write(self.proj / "t.py", src))
        self.dial("floor.comma_before_and", "block")
        self.assertDenied(self.pre_write(self.proj / "t.py", src), "F-COMMA-AND")

    def test_edit_checks_only_new_comment_text(self):
        p = self.write("t.py", "# old %s comment\nx = 1\ny = 2\n" % EM)
        self.assertAllowed(self.pre_edit(p, "y = 2", "y = 3  # plain note"))
        self.assertDenied(self.pre_edit(p, "y = 2", "y = 3  # new %s note" % EM), "F-DASH", "L1")

    def test_edit_on_same_comment_line_keeps_old_text_out(self):
        p = self.write("t.py", "x = 1  # old %s part, then more\n" % EM)
        self.assertAllowed(self.pre_edit(p, "then more", "then some more"))


class TestCommitMessages(HookCase):
    def setUp(self):
        super().setUp()
        self.make_voice()
        self.dial("floor.commit_messages", True)

    def both(self, command, *needles):
        """Denied with the dial on, allowed with it off."""
        self.assertDenied(self.pre_bash(command), *needles)
        self.dial("floor.commit_messages", False)
        self.assertAllowed(self.pre_bash(command))
        self.dial("floor.commit_messages", True)

    def test_dash_message(self):
        self.both('git commit -m "Fix the cache %s for real"' % EM, "commit message L1 F-DASH")

    def test_short_cluster_and_attached(self):
        self.both('git add -A && git commit -am "Fix %s now"' % EM, "F-DASH")
        self.both("git commit -m'Fix %s now'" % EM, "F-DASH")

    def test_long_option_forms(self):
        self.both('git commit --message="Fix %s now"' % EM, "F-DASH")
        self.both('git commit --message "Fix %s now"' % EM, "F-DASH")

    def test_several_m_options(self):
        self.both('git commit -m "Title is fine" -m "Body %s not fine"' % EM, "F-DASH")

    def test_global_options_before_commit(self):
        self.both('git -C sub -c user.name=x commit -m "Fix %s now"' % EM, "F-DASH")

    def test_message_file(self):
        self.write("msg.txt", "Title\n\nBody %s here.\n" % EM)
        self.both("git commit -F msg.txt", "commit message file L3 F-DASH")
        self.both("git commit --file=msg.txt", "F-DASH")

    def test_heredoc_in_substitution(self):
        cmd = "git commit -m \"$(cat <<'EOF'\nAdd the guard\n\nIt reads the message %s only.\nEOF\n)\"" % EM
        self.both(cmd, "F-DASH", "L3")

    def test_heredoc_on_stdin(self):
        self.both("git commit -F - <<EOF\nAdd it\n\nNow %s fast.\nEOF" % EM, "F-DASH")

    def test_heredoc_into_file_then_commit(self):
        self.both("cat > m.txt <<'EOF'\nAdd it %s fast.\nEOF\ngit commit -F m.txt" % EM, "F-DASH")

    def test_attribution_trailer(self):
        cmd = ("git commit -m \"$(cat <<'EOF'\nAdd the guard\n\nCo-Authored-By: Claude <noreply@anthropic.com>\n"
               "EOF\n)\"")
        self.both(cmd, "F-ATTR")
        self.both('git commit -m "Add it" --trailer "Co-authored-by: Claude <noreply@anthropic.com>"', "F-ATTR")

    def test_gh_pr_create_and_edit(self):
        self.both('gh pr create --title "Add %s guard" --body "Plain body."' % EM, "PR title L1 F-DASH")
        self.both('gh pr create -t "Add guard" -b "Body %s here."' % EM, "PR body L1 F-DASH")
        self.both('gh pr edit 12 --body "Body %s here."' % EM, "PR body")
        self.write("body.md", "Body %s from a file.\n" % EM)
        self.both("gh pr create --title T --body-file body.md", "PR body")

    def test_gh_issue_create_and_comment(self):
        self.both('gh issue create --title "Bug %s here" --body "x"' % EM, "issue title")
        self.both('gh issue comment 7 --body "Seen it %s twice."' % EM, "issue comment body")
        self.both("gh issue comment 7 --body-file - <<EOF\nSeen %s twice.\nEOF" % EM, "issue comment body")

    def test_gh_release_create(self):
        self.both('gh release create v1.2 --title "One %s two" --notes "Plain."' % EM, "release title")
        self.both('gh release create v1.2 -n "Notes %s here."' % EM, "release body")

    def test_more_gh_forms(self):
        self.both('gh pr comment 12 --body "Seen it %s twice."' % EM, "PR comment body")
        self.both('gh pr review 12 --approve -b "Looks right %s ship it."' % EM, "PR review body")
        self.both('gh issue edit 7 --title "Bug %s here"' % EM, "issue title")
        self.both('gh release edit v1.2 --notes "Notes %s here."' % EM, "release body")

    def test_git_tag_and_notes(self):
        self.both('git tag -a v1.2 -m "Release %s two"' % EM, "tag message L1 F-DASH")
        self.both('git tag -am "Release %s two" v1.2' % EM, "tag message")
        self.both('git tag v1.2 --message="Release %s two"' % EM, "tag message")
        self.write("tag.txt", "Release %s notes\n" % EM)
        self.both("git tag -F tag.txt v1.2", "tag message file")
        self.both('git notes add -m "Reviewed %s twice" HEAD' % EM, "note L1 F-DASH")
        self.both('git notes --ref=review add -m "Reviewed %s twice"' % EM, "note")
        self.assertAllowed(self.pre_bash("git tag v1.2 && git notes show HEAD"))
        self.assertAllowed(self.pre_bash('git tag -u key%s v1.2' % EM))

    def test_text_elsewhere_in_command_never_blocks(self):
        self.assertAllowed(self.pre_bash('echo "a %s b" > x.md && git commit -m "Clean message"' % EM))
        self.assertAllowed(self.pre_bash('grep -rn "%s" docs/ ; git status' % EM))
        self.assertAllowed(self.pre_bash('git commit -m "Clean" -- "path %s.md"' % EM))
        self.assertAllowed(self.pre_bash('gh pr list --search "%s"' % EM))
        self.assertAllowed(self.pre_bash('gh pr create --label "a %s b" --title "Clean" --body "Clean."' % EM))

    def test_clean_messages_allowed(self):
        self.assertAllowed(self.pre_bash('git commit -m "Add the floor guard for commit messages"'))
        self.assertAllowed(self.pre_bash("ls -la"))

    def test_bash_ignores_voice_rules(self):
        self.rule("r-no-journey", "No journey talk", r"\bjourney\b", "block", "sentence")
        self.assertAllowed(self.pre_bash('git commit -m "Describe the journey of the parser"'))


class TestAuditRecord(HookCase):
    """Writes into a piece's audit record are refused, with or without a voice."""

    def record_paths(self):
        base = self.proj / ".plainvoice" / "pieces" / "field-notes"
        return [base / "audits" / "0123456789ab" / "voice.json",
                base / "audits" / "0123456789ab" / "waivers.json",
                base / "audits" / "notes.md",
                base / "log.jsonl",
                base / "waivers.json"]

    def check_refused(self):
        for p in self.record_paths():
            reason = self.assertDenied(self.pre_write(p, "{}\n"), "audit record of piece field-notes",
                                       "pv audit ingest, pv waive and pv external run")
            self.assertIn(str(p), reason)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("{}\n", encoding="utf-8")
            self.assertDenied(self.pre_edit(p, "{}", '{"a": 1}'), "audit record")

    def test_refused_without_a_voice(self):
        self.check_refused()

    def test_refused_with_a_voice(self):
        self.make_voice()
        self.check_refused()

    def test_rest_of_the_piece_is_writable(self):
        base = self.proj / ".plainvoice" / "pieces" / "field-notes"
        for p in (base / "brief.json", base / "piece.json", base / "notes" / "log.jsonl",
                  self.proj / "audits" / "log.jsonl"):
            self.assertAllowed(self.pre_write(p, "{}\n"))

    def floor_guard(self):
        if str(HOOKS) not in sys.path:
            sys.path.insert(0, str(HOOKS))
        import floor_guard
        return floor_guard

    def test_hook_copy_agrees_with_the_library(self):
        from plainvoice import piece as PC
        fg = self.floor_guard()
        self.assertEqual(tuple(fg.FALLBACK_PROTECTED_NAMES), tuple(PC.PROTECTED_NAMES))
        base = self.proj / ".plainvoice" / "pieces" / "field-notes"
        paths = [base / "audits", base / "audits" / "0123456789ab" / "voice.json",
                 base / "audits" / "0123456789ab" / "waivers.json", base / "log.jsonl", base / "waivers.json",
                 base / "notes" / "waivers.json", base / "brief.json", base / "piece.json", base / "notes" / "log.jsonl",
                 base / "draft.md", base, self.proj / ".plainvoice" / "pieces", self.proj / ".plainvoice" / "voice" / "log.jsonl",
                 self.proj / "audits" / "log.jsonl", self.proj / "pieces" / "x" / "audits" / "a.json",
                 Path("relative/.plainvoice/pieces/x/log.jsonl"), Path("~/.plainvoice/pieces/x/audits/a"),
                 str(base) + "/../field-notes/log.jsonl", base / "audits.md", base / "logs" / "log.jsonl.bak"]
        for p in paths:
            self.assertEqual(fg._protected_here(p), PC.is_protected_path(p), str(p))
        self.assertTrue(any(PC.is_protected_path(p) for p in paths))
        self.assertFalse(all(PC.is_protected_path(p) for p in paths))

    def test_the_copy_matches_the_library_rule(self):
        # The guard holds its own copy of piece.is_protected_path, so a Write never loads the library.
        from plainvoice import piece as PC
        fg = self.floor_guard()
        self.assertEqual(set(fg.FALLBACK_PROTECTED_NAMES), set(PC.PROTECTED_NAMES))
        pieces = self.proj / ".plainvoice" / "pieces"
        paths = [pieces / "x" / "audits" / "a.json", pieces / "x" / "audits", pieces / "x" / "log.jsonl",
                 pieces / "x" / "waivers.json", pieces / "x" / "deep" / "waivers.json", pieces / "x" / "a.md",
                 pieces / "x" / "brief.json", pieces / "x", pieces, pieces / "log.jsonl", self.proj / "a.md",
                 self.proj / ".plainvoice" / "work" / "log.jsonl", "~/.plainvoice/pieces/x/log.jsonl",
                 "rel/.plainvoice/pieces/y/audits/z", ".plainvoice/pieces/y/../y/log.jsonl",
                 str(pieces / "x" / "audits") + "/", "/.plainvoice/pieces/a/waivers.json",
                 pieces / "x" / "audits.bak", pieces / "x" / "log.jsonl.tmp"]
        for p in paths:
            with self.subTest(path=str(p)):
                self.assertEqual(fg.is_protected(str(p)), PC.is_protected_path(str(p)))
        self.assertEqual(fg.protected_piece_file(str(pieces / "x" / "audits" / "a.json")), "x")
        self.assertIsNone(fg.protected_piece_file(str(self.proj / "a.md")))


class TestAuthorDecisions(HookCase):
    """pv waive and pv brief approve go to the user as a permission prompt."""

    def asked(self, result, *needles):
        code, out, err = result
        self.assertEqual(code, 0, err)
        self.assertTrue(out, "expected an ask, got nothing (stderr %s)" % err)
        hso = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PreToolUse")
        self.assertEqual(hso["permissionDecision"], "ask")
        for n in needles + ("Only the author may make this decision", "a terminal of their own"):
            self.assertIn(n, hso["permissionDecisionReason"])
        return hso["permissionDecisionReason"]

    def test_waive_forms(self):
        for cmd in ('pv waive voice:v003 --quote "That line is mine"',
                    'bin/pv waive voice:v003 --quote "That line is mine"',
                    '/opt/plainvoice/bin/pv waive --draft d.md voice:v003 --quote "That line is mine"',
                    'python3 bin/pv waive voice:v003 --quote "That line is mine"',
                    'git status && pv waive voice:v003 --quote "That line is mine"',
                    'cd x; pv waive voice:v003 --quote "That line is mine"',
                    'echo y | pv waive voice:v003 --quote "That line is mine"'):
            self.asked(self.pre_bash(cmd), "AUTHOR DECISION waive voice:v003",
                       "17 characters, are on the next line:\nThat line is mine\n(end of the quote)")

    def test_waive_names_the_draft(self):
        self.asked(self.pre_bash('pv waive --draft drafts/a.md check:c004 --quote "fine as it stands"'),
                   "AUTHOR DECISION waive check:c004 of draft drafts/a.md")

    def test_short_quote_is_named(self):
        reason = self.asked(self.pre_bash('pv waive voice:v003 --quote "mine"'),
                            "That quote has 1 word and pv refuses fewer than 3")
        self.assertNotIn("That quote has 1 words", reason)
        self.asked(self.pre_bash('pv waive voice:v003 --quote "mine all mine"'), "\nmine all mine\n")
        self.assertNotIn("refuses", self.asked(self.pre_bash('pv waive voice:v003 --quote "mine all mine"')))

    def test_brief_approve(self):
        self.asked(self.pre_bash('ls && pv brief approve --piece field-notes --quote "Yes, ship this brief"'),
                   "AUTHOR DECISION approve the brief of piece field-notes",
                   "\nYes, ship this brief\n(end of the quote)")
        # pv's own parser refuses a call with no --quote before it records anything, so there is nothing to ask.
        self.assertAllowed(self.pre_bash("pv brief approve --piece field-notes"))

    def test_asks_with_a_voice_too(self):
        self.make_voice()
        self.dial("floor.commit_messages", True)
        self.asked(self.pre_bash('pv waive voice:v003 --quote "mine"'), "AUTHOR DECISION waive voice:v003")

    def test_floor_deny_wins_over_ask(self):
        self.make_voice()
        self.dial("floor.commit_messages", True)
        self.assertDenied(self.pre_bash('git commit -m "a %s b" && pv waive v:v1 --quote "x"' % EM), "F-DASH")

    def test_bypass_mode_denies(self):
        r = self.run_hook("floor_guard", self.payload("PreToolUse", "Bash", {"command": 'pv waive v:v1 --quote "x"'},
                                                      permission_mode="bypassPermissions"))
        self.assertDenied(r, "AUTHOR DECISION waive v:v1", "skips permission prompts", "a terminal of their own")

    def test_other_pv_commands_pass(self):
        for cmd in ("pv check draft.md", "pv brief validate --piece x", "pv findings --draft d.md --open",
                    "pvx waive v:v1", "mypv brief approve --piece x", "echo pv waived nothing"):
            self.assertAllowed(self.pre_bash(cmd))

    def test_nested_calls_ask(self):
        for cmd in ('bash -c "pv waive voice:v003 --quote \'mine\'"',
                    "sh -c 'pv brief approve --piece field-notes --quote yes'",
                    "echo voice:v003 | xargs pv waive",
                    'eval "pv waive voice:v003 --quote mine"',
                    'out=$(pv waive voice:v003 --quote "mine")',
                    "out=`bin/pv brief approve --piece field-notes --quote yes`"):
            reason = self.asked(self.pre_bash(cmd))
            if "xargs" not in cmd:
                self.assertTrue("voice:v003" in reason or "field-notes" in reason, reason)
        self.asked(self.pre_bash("echo voice:v003 | xargs pv waive"), "xargs reads from its input")

    def test_quoted_mentions_pass(self):
        # Text that only mentions the command is not a call (more in test_hooks_bash).
        self.assertAllowed(self.pre_bash('echo "pv waive v:v1 is how you waive"'))
        self.assertAllowed(self.pre_bash('grep -n "pv brief approve" README.md'))


class TestBashRecord(HookCase):
    """Bash commands that name a piece outside pv and read-only commands are refused."""

    REC = ".plainvoice/pieces/field-notes"

    def refused(self, cmd, cwd=None):
        payload = self.payload("PreToolUse", "Bash", {"command": cmd})
        if cwd:
            payload["cwd"] = str(cwd)
        return self.assertDenied(self.run_hook("floor_guard", payload), "plainvoice refused this command",
                                 "pv audit ingest, pv waive and pv external run")

    def test_writes_refused_without_a_voice(self):
        r = self.REC
        for cmd in ("echo x > %s/log.jsonl" % r,
                    "echo x >> %s/audits/0123456789ab/waivers.json" % r,
                    "rm -rf %s/audits" % r,
                    "cp v.json %s/audits/0123456789ab/voice.json" % r,
                    "sed -i s/a/b/ %s/log.jsonl" % r,
                    "cat v.json | tee %s/waivers.json" % r,
                    "cd %s && rm log.jsonl" % r,
                    'bash -c "echo > %s/log.jsonl"' % r,
                    "python3 - <<'EOF'\nopen('%s/log.jsonl', 'w').write('')\nEOF" % r,
                    'cat "$(rm %s/log.jsonl)"' % r,
                    "pv findings --draft d.md > %s/log.jsonl" % r,
                    "python3 -m json.tool a.json %s/log.jsonl" % r,
                    "truncate -s 0 %s/%s/log.jsonl" % (self.proj, r)):
            self.refused(cmd)

    def test_relative_path_inside_the_piece(self):
        d = self.proj / self.REC
        d.mkdir(parents=True)
        self.assertIn("inside piece field-notes", self.refused("rm log.jsonl", cwd=d))
        self.refused("mv x.json audits/0123456789ab/voice.json", cwd=d)

    def test_refused_with_a_voice(self):
        self.make_voice()
        self.refused("echo x > %s/log.jsonl" % self.REC)

    def test_reads_and_pv_pass(self):
        r = self.REC
        for cmd in ("cat %s/log.jsonl" % r,
                    "tail -n 5 %s/log.jsonl | jq ." % r,
                    "ls -la %s/audits" % r,
                    "grep -c ingest %s/log.jsonl" % r,
                    "sha256sum %s/audits/*/voice.json" % r,
                    "wc -l %s/log.jsonl && stat %s/waivers.json" % (r, r),
                    "diff a.json %s/audits/0123456789ab/voice.json" % r,
                    "head -3 %s/log.jsonl; less %s/log.jsonl; rg x %s/audits" % (r, r, r),
                    "python3 -m json.tool %s/audits/0123456789ab/voice.json" % r,
                    "cd %s && cat log.jsonl" % r,
                    "pv audit status --draft drafts/notes.md",
                    "bin/pv audit ingest voice %s/../v.json --draft d.md" % r):
            self.assertAllowed(self.pre_bash(cmd))

    def test_commands_that_name_no_record_pass(self):
        for cmd in ("echo hi > notes.md", "cat %s/brief.json > /tmp/b.json" % self.REC,
                    "rm -rf build/audits/log.jsonl", "cp %s/brief.json /tmp/brief.json" % self.REC):
            self.assertAllowed(self.pre_bash(cmd))
        # The whole piece is protected from Bash now, brief.json included.
        self.refused("cp a.json %s/brief.json" % self.REC)


class TestFailOpen(HookCase):
    def test_malformed_stdin_each_hook(self):
        self.make_voice()
        for name in ("floor_guard", "draft_check", "session_context", "record_check"):
            before = self.error_log().count("\n")
            self.assertAllowed(self.run_hook(name, raw="{not json"))
            log = self.error_log()
            self.assertEqual(log.count("\n"), before + 1, log)
            self.assertIn(name, log.splitlines()[-1])
            self.assertIn("JSONDecodeError", log.splitlines()[-1])

    def test_not_an_object(self):
        self.assertAllowed(self.run_hook("floor_guard", raw="[1, 2]"))
        self.assertIn("not a JSON object", self.error_log())

    def test_broken_voice_store_says_the_floor_did_not_run(self):
        self.make_voice()
        (self.voice_dir / "dials.json").write_text("{broken", encoding="utf-8")
        code, out, err = self.pre_write(self.proj / "a.md", "A %s b.\n" % EM)
        self.assertEqual(code, 0, err)
        obj = json.loads(out)
        self.assertNotIn("permissionDecision", obj["hookSpecificOutput"])
        for text in (obj["systemMessage"], obj["hookSpecificOutput"]["additionalContext"]):
            self.assertIn("the floor check of this Write of %s did not run" % (self.proj / "a.md"), text)
            self.assertIn("dials.json", text)


def run3_draft():
    return ("# Field notes\n\n%s\n\nIt broke. We fixed it. Then it broke again.\n\n%s\n" % (CLEAN, LONG))


class TestDraftCheck(HookCase):
    def post(self, path, tool="Edit"):
        tin = ({"file_path": str(path), "old_string": "x", "new_string": "y", "replace_all": False}
               if tool == "Edit" else {"file_path": str(path), "content": Path(path).read_text(encoding="utf-8")})
        return self.run_hook("draft_check", self.payload("PostToolUse", tool, tin,
                                                         tool_response={"filePath": str(path)}))

    def test_managed_draft_reports_run3(self):
        self.make_voice()
        p = self.piece("field-notes", "drafts/notes.md", run3_draft())
        for tool in ("Edit", "Write"):
            ctx = self.context(self.post(p, tool), "PostToolUse")
            self.assertIn("plainvoice check of drafts/notes.md (piece field-notes, voice Synthetic Author)", ctx)
            self.assertIn("R-RUN3", ctx)
            self.assertIn('L5 R-RUN3 [r-short-run]: "It broke. We fixed it. Then it broke again."', ctx)
            self.assertIn("fix:", ctx)
            self.assertIn("candidate", ctx)
            self.assertTrue(ctx.rstrip().endswith("A repair joins or rewrites the sentences and keeps every fact."))

    def test_unmanaged_file_is_silent(self):
        self.make_voice()
        self.piece("field-notes", "drafts/notes.md", run3_draft())
        other = self.write("drafts/other.md", run3_draft())
        self.assertAllowed(self.post(other))

    def test_clean_draft_reports_candidates_in_one_line(self):
        self.make_voice()
        p = self.piece("clean", "clean.md", "%s %s\n\n%s\n" % (CLEAN, LONG, CLEAN))
        ctx = self.context(self.post(p), "PostToolUse")
        self.assertEqual(len(ctx.splitlines()), 1, ctx)
        self.assertIn("No block or warn findings.", ctx)
        self.assertRegex(ctx, r"\d+ candidates?")

    def test_no_voice_runs_shipped_defaults(self):
        p = self.piece("field-notes", "drafts/notes.md", run3_draft())
        ctx = self.context(self.post(p), "PostToolUse")
        self.assertIn("no voice, shipped defaults", ctx)
        self.assertIn("R-RUN3", ctx)

    def test_context_is_capped_under_9000(self):
        self.make_voice()
        lines = ["Line %d has a dash %s in the middle of a sentence that runs long enough to matter here." % (i, EM)
                 for i in range(400)]
        p = self.piece("long", "long.md", "\n\n".join(lines) + "\n")
        ctx = self.context(self.post(p), "PostToolUse")
        self.assertLess(len(ctx), 9000)
        self.assertRegex(ctx, r"\d+ more not shown here \(\d+ block, \d+ warn\); run pv check long.md")
        self.assertIn("Repair every block finding before you write more.", ctx)
        import re
        shown = sum(1 for ln in ctx.splitlines() if re.match(r"L\d+ F-DASH\b", ln))
        more = int(re.search(r"(\d+) more not shown", ctx).group(1))
        self.assertGreater(shown, 20)
        # Every block finding is either listed or counted, none twice.
        self.assertEqual(shown + more, 400)

    def test_crlf_draft_lines(self):
        self.make_voice()
        text = ("# Field notes\r\n\r\n| Grit | Use |\r\n| --- | --- |\r\n| 1000 | Restore %s fast |\r\n\r\n"
                "It broke. We fixed it. Then it broke again.\r\n\r\n%s\r\n" % (EM, CLEAN))
        p = self.proj / "crlf.md"
        p.write_bytes(text.encode("utf-8"))
        from plainvoice import piece as PC
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.proj)
        try:
            PC.new_piece("crlf", str(p))
        finally:
            os.environ.pop("CLAUDE_PROJECT_DIR", None)
        self.assertIn(b"\r\n", p.read_bytes())
        ctx = self.context(self.post(p), "PostToolUse")
        self.assertRegex(ctx, r"\nL5 F-DASH[^\n]*Restore")
        self.assertIn('L7 R-RUN3 [r-short-run]: "It broke. We fixed it. Then it broke again."', ctx)
        self.assertNotIn("\r", ctx)

    def test_edit_lists_its_own_findings_first(self):
        self.make_voice()
        old = "The old line keeps a dash %s from last week." % EM
        new = "The new line adds a dash %s of its own." % EM
        p = self.piece("field-notes", "drafts/notes.md", "# Notes\n\n%s\n\n%s\n\n%s\n" % (old, CLEAN, new))
        tin = {"file_path": str(p), "old_string": "placeholder", "new_string": new, "replace_all": False}
        ctx = self.context(self.run_hook("draft_check", self.payload("PostToolUse", "Edit", tin)), "PostToolUse")
        lines = ctx.splitlines()
        mine = lines.index("Findings on the lines this edit touched (marked *):")
        other = lines.index("Other block findings:")
        self.assertLess(mine, other, ctx)
        self.assertTrue(lines[mine + 1].startswith("* block L7 F-DASH"), ctx)
        self.assertTrue(any(ln.startswith("L3 F-DASH") for ln in lines[other:]), ctx)
        self.assertNotIn("* block L3", ctx)
        # A Write rewrites the whole file, so nothing is singled out.
        tin = {"file_path": str(p), "content": p.read_text(encoding="utf-8")}
        ctx = self.context(self.run_hook("draft_check", self.payload("PostToolUse", "Write", tin)), "PostToolUse")
        self.assertNotIn("marked *", ctx)
        self.assertIn("Block findings:", ctx)

    def test_blockquote_is_read_as_pv_check_reads_it(self):
        import piecekit
        self.make_voice()
        quote = "The source said it plainly %s and moved on." % EM
        p = self.piece("quotes", "quotes.md", "# Quotes\n\n%s\n\n> %s\n" % (CLEAN, quote))
        # A quoted block that is no verified quotation of the brief is the writer's prose, so the dash in it
        # is a finding, as pv check reports it.
        ctx = self.context(self.post(p), "PostToolUse")
        self.assertIn("L5 F-DASH", ctx)
        # Once the brief holds the block as a fact's source quote it is someone else's words and no detector
        # fires in it.
        brief = piecekit.brief()
        brief["facts"][0]["source"]["quote"] = quote
        (self.proj / ".plainvoice" / "pieces" / "quotes" / "brief.json").write_text(json.dumps(brief),
                                                                                     encoding="utf-8")
        ctx = self.context(self.post(p), "PostToolUse")
        self.assertNotIn("F-DASH", ctx)
        # A brief that does not pass validation gets the refusal pv check prints, not a check.
        del brief["goal"]
        (self.proj / ".plainvoice" / "pieces" / "quotes" / "brief.json").write_text(json.dumps(brief),
                                                                                     encoding="utf-8")
        ctx = self.context(self.post(p), "PostToolUse")
        self.assertIn("since pv check refuses a piece whose brief does not pass validation", ctx)
        self.assertIn("the brief of piece quotes does not pass validation", ctx)
        # The floor guard reads no brief, so it leaves a quoted block to pv check and the gate.
        self.assertAllowed(self.pre_write(self.proj / "quoted.md", "> A quote %s kept as written.\n" % EM))

    def test_other_tools_are_ignored(self):
        self.make_voice()
        self.assertAllowed(self.run_hook("draft_check", self.payload("PostToolUse", "Bash", {"command": "ls"})))


class TestSessionContext(HookCase):
    def start(self):
        return self.run_hook("session_context", self.payload("SessionStart", source="startup", model="test-model"))

    def test_no_voice_is_silent(self):
        self.assertAllowed(self.start())

    def test_voice_context(self):
        self.make_voice()
        self.dial("floor.comma_before_and", "block")
        self.dial("floor.code_comments", True)
        ctx = self.context(self.start(), "SessionStart")
        self.assertLess(len(ctx), 1500)
        self.assertIn('plainvoice voice "Synthetic Author"', ctx)
        self.assertIn(str(self.voice_dir), ctx)
        self.assertIn("No long dash in prose", ctx)
        self.assertIn("long dash, AI attribution, comma before and", ctx)
        self.assertIn("code comments", ctx)
        self.assertIn("plainvoice:teach", ctx)
        self.assertIn("rejects, rewrites or complains", ctx)
        self.assertNotIn("Pieces:", ctx)

    def test_pieces_with_gate_state(self):
        self.make_voice()
        self.piece("field-notes", "drafts/notes.md", run3_draft())
        ctx = self.context(self.start(), "SessionStart")
        self.assertIn("Pieces: field-notes (drafts/notes.md, no audit yet).", ctx)

    def test_many_rules_are_cut_with_a_count(self):
        self.make_voice()
        for i in range(60):
            self.rule("r-synthetic-%02d" % i, "Synthetic rule number %02d about one habit of this author" % i,
                      r"\bzz%02d\b" % i, "warn")
        for i in range(10):
            self.piece("piece-%d" % i, "p%d.md" % i, CLEAN + "\n")
        ctx = self.context(self.start(), "SessionStart")
        self.assertLess(len(ctx), 1500)
        self.assertRegex(ctx, r"Rules \(64\): .*; \d+ more \(pv rule list\)\.")
        self.assertNotIn("; and", ctx)
        self.assertIn("plainvoice:teach", ctx)


class TestSessionGate(unittest.TestCase):
    """The pieces line reads the gate the way pv gate and pv piece list do, new conditions included."""

    def setUp(self):
        import piecekit
        self.k = piecekit.Kit()

    def tearDown(self):
        self.k.close()

    def line(self):
        k = self.k
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8", "PYTHONIOENCODING": "utf-8"}
        env.update(helpers.HERMETIC_ENV)
        env.update({"PLAINVOICE_HOME": str(k.voice_dir), "CLAUDE_PROJECT_DIR": str(k.root),
                    "PLAINVOICE_CACHE": str(k.tmp / "cache")})
        payload = {"session_id": "s", "cwd": str(k.root), "hook_event_name": "SessionStart", "source": "startup"}
        r = subprocess.run([sys.executable, str(HOOKS / "session_context.py")], input=json.dumps(payload).encode(),
                           capture_output=True, env=env, cwd=str(k.root), timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        ctx = json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]
        return next(ln for ln in ctx.splitlines() if ln.startswith("Pieces: "))

    def failing(self):
        from plainvoice import piece as PC
        return [c.name for c in PC.evaluate(self.k.piece, self.k.store).conds if not c.ok]

    def test_no_audit_yet(self):
        self.assertEqual(self.line(), "Pieces: whetstone (drafts/whetstone.md, no audit yet).")

    def test_pass_agrees_with_piece_list(self):
        from plainvoice import piece as PC
        self.k.ingest_all()
        self.assertEqual(PC.gate_summary(self.k.piece, self.k.store), ("pass", 0))
        self.assertEqual(self.line(), "Pieces: whetstone (drafts/whetstone.md, gate passes).")

    def test_pass_with_an_author_waiver(self):
        from plainvoice import piece as PC
        k = self.k
        k.ingest_all()
        art = k.artifact("voice")
        art["findings"].append({"id": "v009", "code": "VOICE-READ", "severity": "block",
                                "line": k.line_of("Hold the blade"), "excerpt": "Hold the blade", "message": "m",
                                "evidence": [k.dev_flag["id"]], "fix": "Hold the blade fixed", "status": "open"})
        PC.ingest("voice", art, str(k.draft))
        self.assertIn("gate fails on 1 condition: zero open block findings across the readers", self.line())
        PC.waive("voice:v009", "The imperative is how I write steps.", str(k.draft))
        self.assertEqual(PC.gate_summary(k.piece, k.store), ("pass", 1))
        self.assertEqual(self.line(), "Pieces: whetstone (drafts/whetstone.md, gate passes with 1 author waiver).")

    def test_voice_reader_says_no(self):
        from plainvoice import piece as PC
        k = self.k
        k.ingest_all()
        art = k.artifact("voice")
        art["overall"]["answer"] = "no"
        PC.ingest("voice", art, str(k.draft))
        self.assertEqual(self.failing(), ["the voice reader says the draft sounds like the author"])
        self.assertEqual(self.line(), "Pieces: whetstone (drafts/whetstone.md, gate fails on 1 condition: the voice "
                                      "reader says the draft sounds like the author).")

    def test_must_fact_dropped(self):
        from plainvoice import piece as PC
        k = self.k
        k.ingest_all()
        art = k.artifact("facts")
        for m in art["map"]:
            m["facts"] = ["F1" if f == "F4" else f for f in m["facts"]]
        PC.ingest("facts", art, str(k.draft))
        self.assertEqual(self.failing(), ["every must fact carried by the draft"])
        self.assertEqual(self.line(), "Pieces: whetstone (drafts/whetstone.md, gate fails on 1 condition: every "
                                      "must fact carried by the draft).")

    def test_many_conditions_are_counted(self):
        k = self.k
        k.ingest_all()
        (k.piece.audit_dir(k.d().sha) / "voice.json").unlink()
        names = self.failing()
        self.assertGreater(len(names), 2)
        self.assertEqual(self.line(), "Pieces: whetstone (drafts/whetstone.md, gate fails on %d conditions: %s; %s; "
                                      "%d more)." % (len(names), names[0], names[1], len(names) - 2))

    def test_library_without_evaluate_falls_back_to_gate_summary(self):
        from plainvoice import piece as PC
        if str(HOOKS) not in sys.path:
            sys.path.insert(0, str(HOOKS))
        import types
        import plainvoice
        import session_context
        self.k.ingest_all()
        # A library that offers gate_summary and none of the internals the hook reads first.
        stub = types.ModuleType("plainvoice.piece")
        stub.gate_summary = lambda piece, store=None: ("pass", 2)
        saved = sys.modules["plainvoice.piece"]
        try:
            sys.modules["plainvoice.piece"] = plainvoice.piece = stub
            self.assertEqual(session_context.gate_line(self.k.piece, self.k.store), "gate passes with 2 author waivers")
            del stub.gate_summary
            stub.gate_state = lambda piece, store=None: "no audit"
            self.assertEqual(session_context.gate_line(self.k.piece, self.k.store), "no audit yet")
        finally:
            sys.modules["plainvoice.piece"] = plainvoice.piece = saved


class TestSpeed(HookCase):
    """CPU time of each hook on a 2000-word draft. Printed, with a ceiling on CPU time as the assertion.

    Wall time grows with the load of the machine, so it is printed but not
    asserted (finding 11 of the fifth review).
    """

    def test_timings(self):
        self.make_voice()
        import random
        rnd = random.Random(7)
        words = ("parser module layout release build format interface tests team spring week stone knife edge "
                 "burr grit water minutes kitchen cook morning file branch commit review reader draft").split()
        paras, n = [], 0
        while n < 2000:
            sents = []
            for _ in range(4):
                k = rnd.randint(9, 26)
                s = " ".join(rnd.choice(words) for _ in range(k))
                sents.append(s[0].upper() + s[1:] + ".")
                n += k
            paras.append(" ".join(sents))
        text = "# Long draft\n\n" + "\n\n".join(paras) + "\n"
        p = self.piece("long", "long.md", text)
        runs = {
            "floor_guard Write": ("floor_guard", self.payload("PreToolUse", "Write", {"file_path": str(p),
                                                                                    "content": text}), 1.0),
            "floor_guard Edit": ("floor_guard", self.payload("PreToolUse", "Edit", {
                "file_path": str(p), "old_string": text[200:260], "new_string": "a new phrase here",
                "replace_all": False}), 1.0),
            "floor_guard Bash": ("floor_guard", self.payload("PreToolUse", "Bash", {"command": "ls -la"}), 1.0),
            "record_check Bash": ("record_check", self.payload("PostToolUse", "Bash", {"command": "ls -la"}), 1.0),
            "draft_check": ("draft_check", self.payload("PostToolUse", "Write", {"file_path": str(p),
                                                                                 "content": text}), 8.0),
            "session_context": ("session_context", self.payload("SessionStart", source="startup"), 3.0),
        }
        report = []
        for name, (hook, payload, ceiling) in runs.items():
            best = wall = None
            for _ in range(3):
                t0 = time.perf_counter()
                code, _, err, cpu = self.cpu_run(hook, payload)
                dt = time.perf_counter() - t0
                self.assertEqual(code, 0, err)
                best = cpu if best is None else min(best, cpu)
                wall = dt if wall is None else min(wall, dt)
            report.append("%s %.3fs CPU (%.3fs wall)" % (name, best, wall))
            self.assertLess(best, ceiling, name)
        sys.stderr.write("\nhook timings on a %d-word draft (best of 3, load %.1f): %s\n"
                         % (n, os.getloadavg()[0], "; ".join(report)))


if __name__ == "__main__":
    unittest.main()
