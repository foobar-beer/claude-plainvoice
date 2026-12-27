"""The external reader adapter, driven by fake commands. The real grok is never called."""

import json
import os
import sys
import time
import unittest

import timing
import piecekit as K
from piecekit import run_pv
from plainvoice import external as X
from plainvoice import piece as PC

GENERIC = """
import sys, pathlib
pathlib.Path({log!r}).write_text(sys.stdin.read())
{body}
"""

GROK = """
import sys, pathlib
args = sys.argv[1:]
with open({log!r}, "a") as fh:
    fh.write(" ".join(args) + "\\n")
if args[:1] == ["models"]:
    print({banner!r})
    sys.exit(0)
if "--single" in args or "-p" in args:
    print("error: the argument '--single' cannot be used with '--prompt-file'", file=sys.stderr)
    sys.exit(2)
prompt = open(args[args.index("--prompt-file") + 1]).read()
pathlib.Path({prompt_log!r}).write_text(prompt)
{body}
"""


class External(unittest.TestCase):
    def setUp(self):
        self.k = K.Kit()
        self.bin = self.k.tmp / "bin"
        self.bin.mkdir()
        self.log = self.k.tmp / "fake.log"
        self.prompt_log = self.k.tmp / "prompt.log"
        self.env = {k: v for k, v in os.environ.items() if k != "XAI_API_KEY"}
        self.reply = self.k.tmp / "reply.txt"

    def tearDown(self):
        self.k.close()

    def fake(self, name, template, body, banner="You are logged in with grok.com."):
        p = self.bin / name
        p.write_text("#!%s\n" % sys.executable + template.format(log=str(self.log), body=body, banner=banner,
                                                                  prompt_log=str(self.prompt_log)))
        p.chmod(0o755)
        self.k.store.dial_set("external.enabled", True)
        return p

    def generic(self, body):
        p = self.fake("reader", GENERIC, body)
        self.k.store.dial_set("external.command", [str(p)])
        return p

    def grok(self, body, banner="You are logged in with grok.com."):
        p = self.fake("grok", GROK, body, banner)
        self.k.store.dial_set("external.command", [str(p), "--single"])
        return p

    def reply_with(self, obj, before="Here is my read of the draft.\n"):
        self.reply.write_text(before + json.dumps(obj, indent=2) + "\n", encoding="utf-8")
        return "print(open(%r).read())" % str(self.reply)

    def run_ext(self, timeout=20, env=None):
        return X.run(self.k.piece, timeout=timeout, env=env or self.env, sleep=lambda s: None)

    def stored(self):
        return json.loads((self.k.piece.audit_dir(self.k.d().sha) / "external.json").read_text())

    def raw(self):
        return (self.k.piece.audit_dir(self.k.d().sha) / "external.raw.txt").read_text()

    def test_ok_generic_on_stdin(self):
        self.generic(self.reply_with(self.k.external()))
        status, detail, path = self.run_ext()
        self.assertEqual(status, "ok", detail)
        art = self.stored()
        self.assertEqual(art["status"], "ok")
        self.assertEqual(art["reader"]["kind"], "external")
        self.assertEqual(art["findings"][0]["id"], "x001")
        self.assertIn("Here is my read", self.raw())
        prompt = self.log.read_text()
        self.assertIn("# Reader pack (external)", prompt)
        self.assertNotIn(K.CORPUS_A.split("\n")[0], prompt)
        self.assertNotIn(str(self.k.voice_dir), prompt)

    def test_ok_grok_drops_single_and_uses_prompt_file(self):
        self.grok(self.reply_with(self.k.external()))
        status, detail, _ = self.run_ext()
        self.assertEqual(status, "ok", detail)
        calls = self.log.read_text().splitlines()
        self.assertEqual(calls[0], "models")
        run_args = calls[1].split()
        self.assertNotIn("--single", run_args)
        self.assertIn("--prompt-file", run_args)
        for flag in ("--output-format", "--max-turns", "--permission-mode", "--disable-web-search",
                     "--no-subagents", "--no-memory"):
            self.assertIn(flag, run_args)
        self.assertIn("# Reader pack (external)", self.prompt_log.read_text())

    def test_first_json_object_is_taken(self):
        obj = self.k.external()
        self.generic(self.reply_with(obj, before='Notes first {"aside": true} then the artifact.\n'))
        status, detail, _ = self.run_ext()
        self.assertEqual(status, "ok", detail)

    def test_timeout_is_inconclusive(self):
        self.generic("import subprocess\nsubprocess.run(['sleep', '30'])\nprint('{}')")
        t0 = time.time()
        status, detail, _ = self.run_ext(timeout=1)
        self.assertLess(time.time() - t0, timing.deadline(10, ceiling=29))
        self.assertEqual(status, "inconclusive")
        self.assertIn("timed out after 1s", detail)
        self.assertEqual(self.stored()["status"], "inconclusive")
        self.assertEqual(self.stored()["findings"], [])
        self.assertTrue((self.k.piece.audit_dir(self.k.d().sha) / "external.raw.txt").exists())

    def test_garbage_is_inconclusive(self):
        self.generic("print('{not json at all, [broken')")
        status, detail, _ = self.run_ext()
        self.assertEqual(status, "inconclusive")
        self.assertIn("holds no JSON object", detail)
        self.assertEqual(self.raw().strip(), "{not json at all, [broken")

    def test_refusal_is_inconclusive(self):
        self.generic("print(\"I can't help with reviewing this draft.\")")
        status, detail, _ = self.run_ext()
        self.assertEqual(status, "inconclusive")
        self.assertIn("I can't help", detail)
        self.assertEqual(self.stored()["findings"], [])

    def test_empty_reply_is_inconclusive(self):
        self.generic("pass")
        status, detail, _ = self.run_ext()
        self.assertEqual((status, detail), ("inconclusive", "the reply was empty"))

    def test_nonzero_exit_is_inconclusive(self):
        self.generic("print('partial'); sys.stderr.write('quota hit'); sys.exit(3)")
        status, detail, _ = self.run_ext()
        self.assertEqual(status, "inconclusive")
        self.assertIn("exited 3", detail)
        self.assertIn("quota hit", self.raw())

    def test_invalid_artifact_is_inconclusive_with_problems(self):
        obj = self.k.external()
        obj["findings"][0]["excerpt"] = "Words the draft never had"
        self.generic(self.reply_with(obj))
        status, detail, _ = self.run_ext()
        self.assertEqual(status, "inconclusive")
        self.assertIn("did not pass ingest", detail)
        self.assertTrue(any("is not in the draft" in p for p in self.stored()["problems"]))

    def test_draft_changed_during_run(self):
        body = ("p = %r\nopen(p, 'a').write('A late line.\\n')\n" % str(self.k.draft)) + \
            self.reply_with(self.k.external())
        self.generic(body)
        status, detail, _ = self.run_ext()
        self.assertEqual((status, detail), ("inconclusive", "the draft changed while the reader ran"))

    def test_refuses_grok_with_xai_api_key(self):
        self.grok(self.reply_with(self.k.external()))
        env = dict(self.env, XAI_API_KEY="xai-not-a-real-key")
        status, detail, _ = self.run_ext(env=env)
        self.assertEqual(status, "unavailable")
        self.assertIn("XAI_API_KEY is set", detail)
        self.assertFalse(self.log.exists(), "the fake grok must not run at all")

    def test_grok_without_login_is_unavailable(self):
        self.grok(self.reply_with(self.k.external()), banner="You are not logged in.")
        status, detail, _ = self.run_ext()
        self.assertEqual(status, "unavailable")
        self.assertIn("no signed-in session", detail)
        self.assertEqual(self.log.read_text().splitlines(), ["models"] * X.PROBE_ATTEMPTS)

    def test_missing_command_is_unavailable(self):
        self.k.store.dial_set("external.enabled", True)
        self.k.store.dial_set("external.command", [str(self.bin / "no-such-reader")])
        status, detail, _ = self.run_ext()
        self.assertEqual(status, "unavailable")
        self.assertIn("was not found", detail)

    def test_prompt_file_token_for_generic_commands(self):
        p = self.fake("reader", GENERIC, "import sys\nopen(%r, 'w').write(open(sys.argv[1]).read())\n%s" % (
            str(self.prompt_log), self.reply_with(self.k.external())))
        self.k.store.dial_set("external.command", [str(p), "{prompt_file}"])
        status, detail, _ = self.run_ext()
        self.assertEqual(status, "ok", detail)
        self.assertEqual(self.log.read_text(), "")
        self.assertIn("# Reader pack (external)", self.prompt_log.read_text())

    def test_cli_last_line_and_exit_codes(self):
        k = self.k
        cases = [(self.reply_with(k.external()), "ok"), ("print('nothing useful')", "inconclusive")]
        for body, word in cases:
            self.generic(body)
            r = run_pv("external", "run", "--piece", "whetstone", "--draft", k.draft, env=k.env, cwd=k.root)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.splitlines()[-1], word)
        self.k.store.dial_set("external.command", [str(self.bin / "gone")])
        r = run_pv("external", "run", "--piece", "whetstone", "--draft", k.draft, env=k.env, cwd=k.root)
        self.assertEqual((r.returncode, r.stdout.splitlines()[-1]), (0, "unavailable"))
        r = run_pv("external", "run", "--piece", "nope", "--draft", k.draft, env=k.env, cwd=k.root)
        self.assertEqual(r.returncode, 2)

    def test_gate_reads_the_external_status(self):
        k = self.k
        k.ingest_all()
        self.generic("print('no artifact here')")
        self.run_ext()
        conds = {c.name: c for c in PC.gate(k.piece)[0]}
        self.assertFalse(conds["external reader ok"].ok)
        self.assertIn("inconclusive", conds["external reader ok"].detail)

    def test_gate_passes_on_an_ok_run(self):
        k = self.k
        self.generic(self.reply_with(k.external()))
        k.ingest_all()
        status, detail, _ = self.run_ext()
        self.assertEqual(status, "ok", detail)
        conds = PC.gate(k.piece)[0]
        self.assertTrue(all(c.ok for c in conds), [c.line() for c in conds if not c.ok])

    def test_child_never_sees_xai_api_key(self):
        seen = self.k.tmp / "seen.txt"
        self.generic("import os\nopen(%r, 'w').write(repr(os.environ.get('XAI_API_KEY')))\n%s"
                     % (str(seen), self.reply_with(self.k.external())))
        status, detail, _ = self.run_ext(env=dict(self.env, XAI_API_KEY="xai-not-a-real-key"))
        self.assertEqual(status, "ok", detail)
        self.assertEqual(seen.read_text(), "None")

    def test_grok_anywhere_in_the_command_is_refused_with_the_key(self):
        env = dict(self.env, XAI_API_KEY="xai-not-a-real-key")
        wrapper = self.fake("grok-review", GENERIC, self.reply_with(self.k.external()))
        for cmd in (["env", "grok", "--single"], [str(wrapper)], ["/usr/bin/env", str(wrapper)]):
            self.k.store.dial_set("external.command", cmd)
            status, detail, _ = self.run_ext(env=env)
            self.assertEqual(status, "unavailable", cmd)
            self.assertIn("XAI_API_KEY is set", detail)
            self.assertFalse(self.log.exists(), "the wrapper must not run at all")

    def test_stale_raw_reply_is_removed_and_not_printed(self):
        k = self.k
        adir = k.piece.audit_dir(k.d().sha)
        adir.mkdir(parents=True, exist_ok=True)
        (adir / "external.raw.txt").write_text("an old reply\n", encoding="utf-8")
        k.store.dial_set("external.enabled", True)
        k.store.dial_set("external.command", [str(self.bin / "gone")])
        r = run_pv("external", "run", "--piece", "whetstone", "--draft", k.draft, env=k.env, cwd=k.root)
        self.assertEqual((r.returncode, r.stdout.splitlines()[-1]), (0, "unavailable"), r.stderr)
        self.assertNotIn("raw reply", r.stdout)
        self.assertFalse((adir / "external.raw.txt").exists())
        self.assertIsNone(self.stored()["pv"]["raw_reply"])
        self.generic("print('nothing useful')")
        r = run_pv("external", "run", "--piece", "whetstone", "--draft", k.draft, env=k.env, cwd=k.root)
        self.assertIn("raw reply %s" % (adir / "external.raw.txt"), r.stdout)
        self.assertEqual(self.raw(), "nothing useful\n")

    def test_stored_external_records_its_source(self):
        k = self.k
        self.generic(self.reply_with(k.external()))
        self.run_ext()
        ingest = [e for e in k.log_events() if e.get("event") == "ingest" and e.get("instrument") == "external"]
        self.assertEqual(ingest[-1]["source"], PC.EXTERNAL_SOURCE)
        self.assertEqual(self.stored()["pv"]["voice_fingerprint"], PC.voice_fingerprint(k.store))

    def test_run_records_what_ran_and_the_gate_prints_it(self):
        k = self.k
        p = self.generic(self.reply_with(dict(k.external(), reader={"kind": "external", "model": "reader-9"})))
        k.ingest_all()
        status, detail, _ = self.run_ext()
        self.assertEqual(status, "ok", detail)
        pv = self.stored()["pv"]
        self.assertEqual(pv["command"], [str(p)])
        self.assertEqual(pv["argv"], [str(p)])
        self.assertEqual(pv["binary"], os.path.realpath(str(p)))
        self.assertEqual(pv["model"], "reader-9")
        self.assertEqual(pv["external_fingerprint"], PC.external_fingerprint(k.store))
        c = {x.name: x for x in PC.gate(k.piece)[0]}["external reader ok"]
        self.assertTrue(c.ok, c.line())
        self.assertIn("ran: %s, binary %s, model reader-9" % (p, os.path.realpath(p)), c.detail)

    def test_grok_argv_and_stated_model_are_recorded(self):
        k = self.k
        p = self.grok(self.reply_with(k.external()))
        k.store.dial_set("external.command", [str(p), "--single", "-m", "grok-4"])
        k.ingest_all()
        status, detail, _ = self.run_ext()
        self.assertEqual(status, "ok", detail)
        pv = self.stored()["pv"]
        self.assertIn("--prompt-file", pv["argv"])
        self.assertIn("--permission-mode", pv["argv"])
        self.assertNotIn("--single", pv["argv"])
        self.assertEqual((pv["model"], pv["model_requested"]), ("test-model", "grok-4"))
        line = {x.name: x for x in PC.gate(k.piece)[0]}["external reader ok"].detail
        self.assertIn("--prompt-file <prompt file> --output-format plain", line)
        self.assertIn("model test-model (the command asked for grok-4)", line)

    def test_command_change_fails_only_the_external_artifact(self):
        k = self.k
        self.generic(self.reply_with(k.external()))
        k.ingest_all()
        self.run_ext()
        other = self.fake("other-reader", GENERIC, "print('{}')")
        k.store.dial_set("external.command", [str(other)])
        conds = {x.name: x for x in PC.gate(k.piece)[0]}
        self.assertFalse(conds["external reader ok"].ok)
        self.assertIn("external.command changed since this read", conds["external reader ok"].detail)
        failed = sorted(n for n, c in conds.items() if not c.ok)
        self.assertEqual(failed, ["external reader ok"])

    def test_disabling_after_a_read_says_so(self):
        k = self.k
        self.generic("print('no artifact here')")
        k.ingest_all()
        self.run_ext()
        k.store.dial_set("external.enabled", False)
        c = {x.name: x for x in PC.gate(k.piece)[0]}["external reader ok"]
        self.assertTrue(c.ok)
        self.assertEqual(c.detail, "not required now, but an external read exists for this draft with status "
                                   "inconclusive")

    def test_waived_external_status_is_listed(self):
        k = self.k
        self.generic("print('no artifact here')")
        k.ingest_all()
        self.run_ext()
        PC.waive("external:status", "Grok is down today, go ahead.", str(k.draft))
        res = PC.evaluate(k.piece)
        self.assertEqual(res.failed, 0, [c.line() for c in res.conds if not c.ok])
        self.assertEqual([w["id"] for w in res.waivers], ["external:status"])
        self.assertTrue(res.final_line().startswith("Gate passed with 1 author waiver."))
        self.run_ext()
        res = PC.evaluate(k.piece)
        self.assertEqual(res.failed, 0, "the same failed status keeps its waiver")
        self.generic(self.reply_with({"not": "an artifact"}, before=""))
        self.run_ext()
        self.assertFalse({x.name: x for x in PC.evaluate(k.piece).conds}["external reader ok"].ok)

    def test_grok_argv(self):
        argv = X.grok_argv(["grok", "--single", "-m", "grok-4"], "/tmp/p.md")
        self.assertEqual(argv[:3], ["grok", "-m", "grok-4"])
        self.assertNotIn("--single", argv)
        argv = X.grok_argv(["grok", "--single", "inline prompt", "--max-turns", "9"], "/tmp/p.md")
        self.assertNotIn("inline prompt", argv)
        self.assertEqual(argv.count("--max-turns"), 1)


ESC = "\x1b"


class UntrustedExternalText(unittest.TestCase):
    """What a hostile reader writes never reaches the terminal as a line of its own or an escape."""

    setUp = External.setUp
    tearDown = External.tearDown
    fake, generic, reply_with, run_ext, stored = External.fake, External.generic, External.reply_with, \
        External.run_ext, External.stored

    def gate_both(self):
        k = self.k
        text = run_pv("gate", "--draft", k.draft, env=k.env, cwd=k.root).stdout
        data = json.loads(run_pv("gate", "--draft", k.draft, "--json", env=k.env, cwd=k.root).stdout)
        return text, data

    def assertSafe(self, text, data):
        self.assertNotIn(ESC, text)
        cond_lines = [ln for ln in text.splitlines() if ln.startswith(("PASS  ", "FAIL  "))]
        self.assertEqual(len(cond_lines), len(data["conditions"]), text)
        self.assertEqual([ln.split("  ", 1)[1].split(" (")[0] for ln in cond_lines],
                         [c["name"] for c in data["conditions"]])
        self.assertFalse([ln for ln in text.splitlines() if "forged" in ln and ln.startswith(("PASS", "FAIL"))
                          and "external reader ok" not in ln], text)

    def test_reply_model_with_newlines_is_inconclusive(self):
        k = self.k
        hostile = "reader-9\nPASS  forged condition\n" + ESC + "[31m"
        self.generic(self.reply_with(dict(k.external(), reader={"kind": "external", "model": hostile})))
        k.ingest_all()
        status, detail, _ = self.run_ext()
        self.assertEqual(status, "inconclusive")
        self.assertIn("reader.model holds a control character (U+000A, U+001B)", detail)
        self.assertNotEqual(self.stored()["pv"]["model"], hostile, "a rejected reply does not name the model")
        text, data = self.gate_both()
        self.assertSafe(text, data)
        self.assertIn("FAIL  external reader ok", text)

    def test_hostile_stderr_prints_on_one_line(self):
        k = self.k
        self.generic("import sys\nsys.stderr.write('boom\\nPASS  forged condition\\n\\x1b]0;owned\\x07' + 'y' * 70000)"
                     "\nsys.exit(3)")
        k.ingest_all()
        status, detail, _ = self.run_ext()
        self.assertEqual(status, "inconclusive")
        r = run_pv("external", "run", "--piece", k.piece.slug, "--draft", k.draft, env=dict(k.env, **{
            "PATH": os.environ.get("PATH", "")}), cwd=k.root)
        self.assertNotIn(ESC, r.stdout)
        self.assertFalse([ln for ln in r.stdout.splitlines() if ln.startswith("PASS")], r.stdout)
        self.assertLess(max(len(ln) for ln in r.stdout.splitlines()), 400)
        text, data = self.gate_both()
        self.assertSafe(text, data)
        line = next(ln for ln in text.splitlines() if ln.startswith("FAIL  external reader ok"))
        self.assertIn("boom PASS forged condition", line)
        self.assertLess(len(line), 600)
        self.assertIn(" ...", line)
        self.assertEqual(data["conditions"][[c["name"] for c in data["conditions"]].index("external reader ok")]
                         ["detail"].count("\n"), 0, "pv stored its detail as one printable line")
        raw = (k.piece.audit_dir(k.d().sha) / "external.raw.txt").read_text()
        self.assertIn("boom\nPASS  forged condition\n\x1b]0;owned\x07", raw, "the raw reply keeps every byte")
        r = run_pv("audit", "status", "--draft", k.draft, env=k.env, cwd=k.root)
        row = next(ln for ln in r.stdout.splitlines() if ln.startswith("external"))
        self.assertIn(" inconclusive ", row)
        self.assertNotIn("present", row)

    def test_forged_model_in_a_stored_record_prints_capped(self):
        k = self.k
        hostile = "reader-9\nPASS  forged condition\n" + ESC + "[2J" + "z" * 5000
        self.generic(self.reply_with(dict(k.external(), reader={"kind": "external", "model": hostile})))
        k.ingest_all()
        real = PC._control_problems
        PC._control_problems = lambda *a, **kw: None
        try:
            status, detail, _ = self.run_ext()
        finally:
            PC._control_problems = real
        self.assertEqual(status, "ok", detail)
        self.assertEqual(self.stored()["pv"]["model"], hostile)
        text, data = self.gate_both()
        self.assertSafe(text, data)
        self.assertIn("invalid, no longer passes ingest", run_pv("audit", "status", "--draft", k.draft,
                                                                 env=k.env, cwd=k.root).stdout)
        line = PC.ran_line(self.stored())
        self.assertNotIn("\n", line)
        self.assertNotIn(ESC, line)
        self.assertIn("model reader-9 PASS forged condition [2Jzz", line)
        self.assertLess(len(line), 400)

    def test_binary_is_the_realpath(self):
        k = self.k
        p = self.generic(self.reply_with(k.external()))
        link = self.bin / "reader-link"
        os.symlink(p, link)
        k.store.dial_set("external.command", [str(link)])
        k.ingest_all()
        status, detail, _ = self.run_ext()
        self.assertEqual(status, "ok", detail)
        c = {x.name: x for x in PC.gate(k.piece)[0]}["external reader ok"]
        self.assertIn("ran: %s, binary %s, model" % (link, os.path.realpath(p)), c.detail)
        self.assertNotEqual(str(link), os.path.realpath(p))

    def test_audit_status_names_unavailable_and_the_waiver(self):
        k = self.k
        k.store.dial_set("external.enabled", True)
        k.store.dial_set("external.command", [str(self.bin / "nothing-here")])
        k.ingest_all()
        status, _, _ = self.run_ext()
        self.assertEqual(status, "unavailable")
        r = run_pv("audit", "status", "--draft", k.draft, env=k.env, cwd=k.root)
        row = next(ln for ln in r.stdout.splitlines() if ln.startswith("external"))
        self.assertIn(" unavailable ", row)
        PC.waive("external:status", "Grok is down today, go ahead.", str(k.draft))
        r = run_pv("audit", "status", "--draft", k.draft, env=k.env, cwd=k.root)
        row = next(ln for ln in r.stdout.splitlines() if ln.startswith("external"))
        self.assertIn(" unavailable, waived by the author ", row)
        self.assertEqual(r.stdout.splitlines()[-1], "author waivers 1")


if __name__ == "__main__":
    unittest.main()
