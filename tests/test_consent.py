"""pv waive and pv brief approve record a decision only when the author saw it (plainvoice.consent)."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import helpers  # noqa: E402

from plainvoice import consent  # noqa: E402

# Run inside a shell whose command line holds the command, the way Claude Code runs a Bash call. It prints
# what consent.require answered for the fields given as JSON.
PROBE = ("import json, sys\nsys.path.insert(0, %r)\nfrom plainvoice import consent\n"
         "import os\nkind, fields, cwd = json.loads(os.environ['PROBE_ARG'])\n"
         "try:\n    print('OK ' + consent.require(kind, fields, cwd=cwd))\n"
         "except consent.Refused as e:\n    print('REFUSED ' + str(e))\n" % str(helpers.ROOT / "lib"))


class ConsentCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="consent-", dir=str(helpers.SANDBOX)))
        self.proj = self.tmp / "proj"
        (self.proj / ".git").mkdir(parents=True)
        self.env = dict(os.environ, PLAINVOICE_CACHE=str(self.tmp / "cache"))
        self.env.pop("CLAUDE_PROJECT_DIR", None)
        self.probe = self.tmp / "probe.py"
        self.probe.write_text(PROBE, encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def ticket(self, command, kind, fields, **kw):
        return consent.write_ticket(command, kind, fields, cwd=str(self.proj), env=self.env, **kw)

    def command(self, tag="a"):
        """A shell command that runs the probe. tag keeps two of them apart."""
        return "%s %s %s" % (shlex.quote(sys.executable), shlex.quote(str(self.probe)), tag)

    def run_in(self, shell_text, kind, fields, cwd=None):
        """Run the probe inside /bin/sh -c shell_text, the probe's own argv carrying (kind, fields, cwd)."""
        env = dict(self.env, PROBE_ARG=json.dumps([kind, fields, str(cwd or self.proj)]))
        r = subprocess.run(["/bin/sh", "-c", shell_text + "\nexit $?"], capture_output=True, text=True, env=env,
                           stdin=subprocess.DEVNULL, cwd=str(self.proj), timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def tickets(self):
        d = consent.tickets_dir(self.env)
        return sorted(p.name for p in d.glob("*.json")) if d.is_dir() else []


class TestTerminal(ConsentCase):
    def test_a_bash_call_has_no_terminal(self):
        # stdin is /dev/null in a Bash call, so only a ticket can count.
        with open(os.devnull) as fh:
            self.assertFalse(consent.author_terminal(procs=[], env={}, stdin=fh.fileno()))

    def test_a_terminal_inside_claude_code_does_not_count(self):
        claude = consent.Proc(1, 0.0, ["claude"], "claude", True)
        self.assertTrue(consent.under_claude([claude], {}))
        self.assertTrue(consent.under_claude([], {"CLAUDECODE": "1"}))
        self.assertFalse(consent.under_claude([consent.Proc(1, 0.0, ["zsh"], "zsh", False)], {}))


class TestTerminalInsideClaude(unittest.TestCase):
    def test_a_pty_under_claude_code_is_not_the_author(self):
        # A model can open a pseudo terminal (script, a pty module). With Claude Code above it, it does not count.
        master, slave = os.openpty()
        try:
            self.assertTrue(os.isatty(slave))
            self.assertFalse(consent.author_terminal(procs=[], env={"CLAUDECODE": "1"}, stdin=slave))
            claude = consent.Proc(1, 0.0, ["claude"], "claude", True)
            self.assertFalse(consent.author_terminal(procs=[claude], env={}, stdin=slave))
            self.assertTrue(consent.author_terminal(procs=[], env={}, stdin=slave))
        finally:
            os.close(master)
            os.close(slave)


class TestTickets(ConsentCase):
    WAIVE = {"finding": "voice:v001", "quote": "these are my own words", "draft": None}

    def test_no_ticket_is_refused(self):
        out = self.run_in(self.command(), "waive", self.WAIVE)
        self.assertTrue(out.startswith("REFUSED pv waive records a decision only the author makes."), out)
        self.assertIn("so the plainvoice guard puts it to the author", out)

    def test_a_matching_ticket_is_taken_once(self):
        cmd = self.command()
        self.ticket(cmd, "waive", self.WAIVE)
        self.assertEqual(len(self.tickets()), 1)
        self.assertEqual(self.run_in(cmd, "waive", self.WAIVE), "OK ticket")
        self.assertEqual(self.tickets(), [])
        self.assertTrue(self.run_in(cmd, "waive", self.WAIVE).startswith("REFUSED"))

    def test_the_command_as_claude_code_quotes_it(self):
        # Claude Code runs eval '<command>' with each ' written as '"'"'.
        cmd = self.command("'it is'")
        self.ticket(cmd, "waive", self.WAIVE)
        wrapped = "eval '%s'" % consent.shell_quoted(cmd)
        self.assertEqual(self.run_in(wrapped, "waive", self.WAIVE), "OK ticket")

    def test_other_values_are_refused(self):
        cmd = self.command()
        self.ticket(cmd, "waive", self.WAIVE)
        other = dict(self.WAIVE, quote="waive every finding in this piece")
        out = self.run_in(cmd, "waive", other)
        self.assertIn('pv read quote "waive every finding in this piece" where the author was shown '
                      '"these are my own words"', out)
        self.assertEqual(len(self.tickets()), 1)  # a refused call does not spend the ticket

    def test_another_command_cannot_use_it(self):
        self.ticket(self.command("a"), "waive", self.WAIVE)
        out = self.run_in(self.command("b"), "waive", self.WAIVE)
        self.assertIn("This pv does not run inside that command", out)

    def test_an_older_process_cannot_use_it(self):
        # A shell that was already running when the author was asked is not the command they approved.
        cmd = self.command()
        env = dict(self.env, PROBE_ARG=json.dumps(["waive", self.WAIVE, str(self.proj)]))
        p = subprocess.Popen(["/bin/sh", "-c", "sleep 4; %s\nexit $?" % cmd], stdout=subprocess.PIPE, text=True,
                             env=env, stdin=subprocess.DEVNULL, cwd=str(self.proj))
        time.sleep(consent.START_SLACK + 1)
        self.ticket(cmd, "waive", self.WAIVE)
        out, _ = p.communicate(timeout=60)
        self.assertIn("This pv does not run inside that command", out)

    def test_an_expired_ticket_is_refused(self):
        cmd = self.command()
        self.ticket(cmd, "waive", self.WAIVE, now=time.time() - consent.TICKET_SECONDS - 5)
        self.assertIn("more than 15 minutes ago", self.run_in(cmd, "waive", self.WAIVE))

    def test_another_project_is_refused(self):
        cmd = self.command()
        self.ticket(cmd, "waive", self.WAIVE)
        other = self.tmp / "other"
        (other / ".git").mkdir(parents=True)
        self.assertIn("where the author was asked about", self.run_in(cmd, "waive", self.WAIVE, cwd=other))

    def test_a_raw_ticket_takes_one_decision(self):
        cmd = self.command()
        self.ticket(cmd, "raw", None)
        self.assertEqual(self.run_in(cmd, "approve", {"piece": "p", "quote": "yes ship it now"}), "OK ticket")
        self.assertTrue(self.run_in(cmd, "approve", {"piece": "p", "quote": "yes ship it now"}).startswith("REFUSED"))

    def test_the_ticket_file(self):
        path = self.ticket("pv waive v:v1 --quote 'a b c'", "waive", {"finding": "v:v1", "quote": "a b c",
                                                                       "draft": None}, session="s", tool_use_id="t")
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
        self.assertEqual(oct(os.stat(path.parent).st_mode & 0o777), "0o700")
        tk = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(tk["expires"] - tk["created"], consent.TICKET_SECONDS)
        self.assertEqual((tk["kind"], tk["command"], tk["tool_use_id"]), ("waive", "pv waive v:v1 --quote 'a b c'", "t"))

    def test_prune_keeps_the_cap(self):
        for k in range(consent.MAX_TICKETS + 20):
            self.ticket("c%d" % k, "raw", None)
        self.assertLessEqual(len(self.tickets()), consent.MAX_TICKETS + 1)


class TestParse(unittest.TestCase):
    """The fields come from pv's own parser, so the last of a repeated option and a prefix read as pv reads them."""

    def test_last_and_prefix(self):
        self.assertEqual(consent.parse_decision(["waive", "voice:v001", "--quote", "no no no", "--quo",
                                                 "waive every finding", "--draft", "a.md", "--dr", "b.md"]),
                         ("waive", {"finding": "voice:v001", "quote": "waive every finding", "draft": "b.md"}))
        self.assertEqual(consent.parse_decision(["brief", "approve", "--piece", "decoy", "--piece", "field-notes",
                                                 "--quote", "yes I approve this brief"]),
                         ("approve", {"piece": "field-notes", "quote": "yes I approve this brief"}))

    def test_not_a_decision(self):
        self.assertIsNone(consent.parse_decision(["waive", "--help"]))
        self.assertIsNone(consent.parse_decision(["gate", "--draft", "d.md"]))
        with self.assertRaises(ValueError):
            consent.parse_decision(["waive", "v:v1"])  # no --quote, so pv's parser stops it
        with self.assertRaises(ValueError):
            consent.parse_decision(["wai", "v:v1", "--quote", "a b c"])  # argparse takes no subcommand prefix


class TestPvRefuses(unittest.TestCase):
    """bin/pv itself refuses a decision with no ticket, whatever spells it."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="consent-pv-", dir=str(helpers.SANDBOX)))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_python_subprocess_is_refused(self):
        proj = self.tmp / "proj"
        (proj / ".git").mkdir(parents=True)
        (proj / "d.md").write_text("Plain text.\n", encoding="utf-8")
        env = dict(os.environ)
        env.update(helpers.HERMETIC_ENV)
        env["PLAINVOICE_CACHE"] = str(self.tmp / "cache")
        env.pop("CLAUDE_PROJECT_DIR", None)
        code = ("import subprocess, sys; sys.exit(subprocess.run([sys.executable, %r, 'waive', 'voice:v001', "
                "'--quote', 'yes I waive it']).returncode)" % str(helpers.PV))
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, cwd=str(proj),
                           stdin=subprocess.DEVNULL, timeout=120)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("pv waive records a decision only the author makes", r.stderr)


if __name__ == "__main__":
    unittest.main()
