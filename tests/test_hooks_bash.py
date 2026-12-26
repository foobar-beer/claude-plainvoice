"""The floor guard on Bash commands that touch a piece or make an author decision.

Each case runs the hook as a subprocess fed PreToolUse JSON, once in the
default permission mode and once in bypassPermissions, so a case that is
allowed or left alone stays that way when prompts are skipped. The world is
built by test_hooks.HookCase inside the hermetic sandbox.
"""

import json
import os
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_hooks import EM, HOOKS, HookCase  # noqa: E402

REC = ".plainvoice/pieces/field-notes"
MODES = ("default", "bypassPermissions")
REFUSED = "plainvoice refused this command"


class BashCase(HookCase):
    def setUp(self):
        super().setUp()
        self.rec = self.proj / REC
        (self.rec / "audits" / "0123456789ab").mkdir(parents=True)
        (self.rec / "log.jsonl").write_text("{}\n", encoding="utf-8")
        (self.proj / "docs").mkdir()

    def bash(self, cmd, mode="default", cwd=None):
        ready = getattr(self, "_ready", {}).get((cmd, mode, str(cwd)))
        if ready:
            return ready.pop(0)
        payload = self.payload("PreToolUse", "Bash", {"command": cmd, "description": "run it"},
                               permission_mode=mode)
        if cwd is not None:
            payload["cwd"] = str(cwd)
        return self.run_hook("floor_guard", payload)

    def prefetch(self, calls):
        """Run the hook for each (cmd, mode, cwd) at once, so the calls that follow read the results.

        Each result is used once, in order, so a test that changes the world
        between two equal calls still gets a fresh run for the second.
        """
        calls = [(c, m, None if w is None else w) for c, m, w in calls]
        jobs = []
        for c, m, w in calls:
            payload = self.payload("PreToolUse", "Bash", {"command": c, "description": "run it"}, permission_mode=m)
            if w is not None:
                payload["cwd"] = str(w)
            jobs.append(("floor_guard", payload, None))
        results = self.run_many(jobs)
        self._ready = {}
        for (c, m, w), r in zip(calls, results):
            self._ready.setdefault((c, m, str(w)), []).append(r)

    def decision(self, result):
        code, out, err = result
        self.assertEqual(code, 0, err)
        if not out:
            return None, ""
        hso = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PreToolUse")
        return hso["permissionDecision"], hso["permissionDecisionReason"]

    def each_mode(self, cases, expect, needle=None, cwd=None):
        self.prefetch([(cmd, mode, cwd) for cmd in cases for mode in MODES])
        for cmd in cases:
            for mode in MODES:
                with self.subTest(cmd=cmd, mode=mode):
                    got, reason = self.decision(self.bash(cmd, mode, cwd))
                    self.assertEqual(got, expect, "%s -> %s %s" % (cmd, got, reason))
                    if needle:
                        self.assertIn(needle, reason)
        self.assertEqual(self.error_log(), "")


class TestRecordDenied(BashCase):
    """Every way the review found to write into a piece from Bash is refused."""

    def test_unknown_cd_then_relative_write(self):
        self.each_mode(["cd ~nosuchuser; echo x >> %s/log.jsonl" % REC,
                        "cd ~-; echo x >> %s/log.jsonl" % REC,
                        "cd $SOMEWHERE && echo x >> %s/log.jsonl" % REC,
                        "cd ~nosuchuser && rm -f %s/log.jsonl" % REC], "deny", REFUSED)

    def test_placeholder_literal(self):
        self.each_mode(["git commit -m __PVHEREDOC7__ && echo x >> %s/log.jsonl" % REC,
                        "echo __PVHEREDOC7__ >> %s/log.jsonl" % REC,
                        "cat <<EOF > %s/log.jsonl\n__PVHEREDOC0__\nEOF" % REC], "deny", REFUSED)

    def test_whole_piece_and_tree(self):
        self.each_mode(["rm -rf %s" % REC, "rm -rf .plainvoice", "rm -rf .plainvoice/pieces",
                        "rm -rf ./.plainvoice/", "rmdir %s/audits/0123456789ab" % REC,
                        "mv %s /tmp/elsewhere" % REC, "mv .plainvoice .plainvoice.old",
                        "mv notes.md %s/log.jsonl" % REC], "deny", REFUSED)

    def test_copies_and_archives_into_the_piece(self):
        self.each_mode(["cp -r backup/audits %s/" % REC, "cp -r backup .plainvoice/pieces/",
                        "cp x %s/" % REC, "cp a.json %s/brief.json" % REC,
                        "cp -t %s a.json" % REC, "cp --target-directory=%s a.json" % REC,
                        "rsync -a backup/ %s/" % REC, "rsync -a %s/ %s/audits/" % (REC, REC),
                        "tar -C %s -xf a.tar" % REC, "tar -xf a.tar -C %s" % REC,
                        "unzip -d %s a.zip" % REC, "unzip a.zip -d%s" % REC], "deny", REFUSED)

    def test_globs_name_the_directory(self):
        self.each_mode(["rm %s/*.jsonl" % REC, "rm .plainvoice/pieces/*/log.jsonl",
                        "rm -r .plainvoice/pieces/field-*", "rm %s/audits/[0-9]*" % REC,
                        "rm %s/{log.jsonl,brief.json}" % REC, "chmod -R 777 .plainvoice/*"], "deny", REFUSED)

    def test_globs_that_never_spell_the_name(self):
        # The shell expands these against the real directory, so the guard does too.
        self.each_mode(["rm -rf .plainvoic?", "rm -rf .??*", "rm -rf .plainvoic{e,x}",
                        "rm -rf .plain\"voice\"", "rm -rf .plain''voice"], "deny", REFUSED)
        self.each_mode(["rm -f build/*.o", "rm -rf docs/*"], None)

    def test_wrapper_chdir(self):
        self.each_mode(["env -C %s rm log.jsonl" % REC, "env --chdir=%s rm log.jsonl" % REC,
                        "sudo -D %s rm log.jsonl" % REC, "cd .plainvoice/pieces; rm -rf field-notes"],
                       "deny", REFUSED)
        # The directory moves for that one command only.
        self.each_mode(["env -C %s cat log.jsonl; echo done > notes.md" % REC], None)
        # Every command of a script that names the tree must be one pv trusts, wherever it points.
        self.each_mode(["env -C %s cat log.jsonl; npm test" % REC], "deny", "`npm` is not a command pv trusts")
        # rm on a written-out path outside the tree is bounded by its arguments, so it may run beside a read.
        self.each_mode(["env -C %s cat log.jsonl; rm -f build/a.o" % REC], None)

    def test_find_that_writes(self):
        self.each_mode(["find %s -delete" % REC, "find %s -name '*.json' -exec rm {} +" % REC,
                        "find %s -exec rm {} \\;" % REC, "find .plainvoice -execdir rm {} \\;",
                        "find %s -fprint out.txt" % REC, "find %s -ok rm {} \\;" % REC], "deny", REFUSED)

    def test_git_writes(self):
        self.each_mode(["git -C %s checkout -- log.jsonl" % REC, "git checkout -- %s/log.jsonl" % REC,
                        "git checkout HEAD~1 -- %s" % REC, "git restore %s/audits" % REC,
                        "git rm %s/log.jsonl" % REC, "git mv %s/log.jsonl x" % REC,
                        "git --work-tree=%s checkout ." % REC], "deny", REFUSED)

    def test_editors_and_redirects(self):
        self.each_mode(["echo x > %s/log.jsonl" % REC, "printf x >> %s/audits/0123456789ab/waivers.json" % REC,
                        "sed -i s/a/b/ %s/log.jsonl" % REC, "cat v.json | tee %s/waivers.json" % REC,
                        "truncate -s 0 %s/log.jsonl" % REC, "touch %s/waivers.json" % REC,
                        "sort -o %s/log.jsonl %s/log.jsonl" % (REC, REC),
                        "awk -i inplace '{print}' %s/log.jsonl" % REC,
                        "awk '{print > \"x\"}' %s/log.jsonl" % REC,
                        "uniq %s/log.jsonl %s/log2.jsonl" % (REC, REC),
                        "python3 -m json.tool a.json %s/log.jsonl" % REC,
                        "pv findings --draft d.md > %s/log.jsonl" % REC,
                        "dd if=/dev/zero of=%s/log.jsonl" % REC], "deny", REFUSED)

    def test_code_that_names_the_piece(self):
        self.each_mode(["python3 -c \"open('%s/log.jsonl', 'w')\"" % REC,
                        "python3 - <<'EOF'\nopen('%s/log.jsonl', 'w').write('')\nEOF" % REC,
                        "perl -pi -e s/a/b/ %s/log.jsonl" % REC,
                        "node -e \"require('fs').rmSync('.plainvoice', {recursive: true})\"",
                        "bash -c \"echo > %s/log.jsonl\"" % REC, "sh -c 'rm -rf .plainvoice'",
                        "eval rm -rf %s" % REC, "cat \"$(rm %s/log.jsonl)\"" % REC,
                        "echo `rm %s/log.jsonl`" % REC,
                        "bash <<'EOF'\nrm -f %s/log.jsonl\nEOF" % REC,
                        "ls %s/audits | xargs rm -rf" % REC,
                        "echo \"open('%s/log.jsonl','w')\" | python3" % REC,
                        "for f in %s/audits/*; do rm -rf \"$f\"; done" % REC], "deny", REFUSED)

    def test_links(self):
        self.each_mode(["ln -sf /tmp/forged.jsonl %s/log.jsonl" % REC,
                        "ln -s %s/log.jsonl here.jsonl" % REC,
                        "ln -s ../.plainvoice/pieces/field-notes link"], "deny", REFUSED)

    def test_cwd_inside_the_piece(self):
        audits = self.rec / "audits"
        self.each_mode(["echo x > a.json", "rm -rf 0123456789ab", "mv 0123456789ab old",
                        "cp /tmp/a.json 0123456789ab/voice.json", "cd .. && rm log.jsonl",
                        "python3 -c \"open('x.json', 'w')\"", "sed -i s/a/b/ ../log.jsonl"],
                       "deny", REFUSED, cwd=audits)
        self.each_mode(["rm log.jsonl", "mv x.json audits/0123456789ab/voice.json", "rm -rf ."],
                       "deny", REFUSED, cwd=self.rec)

    def test_symlinks_into_the_piece(self):
        os.symlink(str(self.rec), str(self.proj / "notes-link"))
        os.symlink(str(self.rec / "log.jsonl"), str(self.proj / "log-link.jsonl"))
        self.each_mode(["rm notes-link/log.jsonl", "echo x > notes-link/log.jsonl",
                        "echo x >> log-link.jsonl", "cd notes-link && rm log.jsonl",
                        "cp a.json notes-link/brief.json"], "deny", REFUSED)

    def test_write_and_edit_through_a_symlink(self):
        os.symlink(str(self.rec / "log.jsonl"), str(self.proj / "log-link.jsonl"))
        os.symlink(str(self.rec / "audits"), str(self.proj / "audits-link"))
        self.assertDenied(self.pre_write(self.proj / "log-link.jsonl", "{}\n"), "audit record of piece field-notes")
        self.assertDenied(self.pre_edit(self.proj / "log-link.jsonl", "{}", "[]"), "audit record")
        self.assertDenied(self.pre_write(self.proj / "audits-link" / "x.json", "{}\n"), "audit record")

    def test_unreadable_commands_that_touch_the_piece(self):
        self.each_mode(["echo 'x >> %s/log.jsonl" % REC, "cat %s/log.jsonl $(" % REC,
                        "echo x >> %s/log.jsonl; echo \"unclosed" % REC,
                        "cat %s/log.jsonl # " % REC + "x" * 100000], "deny", "could not be read safely")


class TestRecordAllowed(BashCase):
    """Reads, pv and copies out of the piece pass, in both modes."""

    def test_reads(self):
        self.each_mode(["cat %s/log.jsonl" % REC, "tail -n 5 %s/log.jsonl | jq ." % REC,
                        "ls -la %s/audits" % REC, "ls .plainvoice", "ls .plainvoice/pieces",
                        "grep -rn ingest .plainvoice/", "rg -n waive %s" % REC,
                        "wc -l %s/*.jsonl" % REC, "sha256sum %s/audits/*/voice.json" % REC,
                        "stat %s/log.jsonl" % REC, "diff a.json %s/audits/0123456789ab/voice.json" % REC,
                        "file %s/log.jsonl" % REC, "nl %s/log.jsonl" % REC,
                        "sort %s/log.jsonl | uniq -c" % REC, "sort -u %s/log.jsonl" % REC,
                        "uniq -c %s/log.jsonl" % REC,
                        "awk '{print $1}' %s/log.jsonl" % REC, "awk -F, 'NR>1 {print $2}' %s/log.jsonl" % REC,
                        "find %s -type f" % REC, "find .plainvoice -name '*.json' -print",
                        "python3 -m json.tool %s/audits/0123456789ab/voice.json" % REC,
                        "jq -c . %s/log.jsonl | sort | uniq" % REC, "head -c 100 %s/log.jsonl > /tmp/h.txt" % REC,
                        "diff <(jq . %s/brief.json) b.json" % REC,
                        "ls %s/audits | xargs -I{} echo {}" % REC,
                        "cat %s/log.jsonl | wc -l" % REC], None)

    def test_git_reads_and_add(self):
        self.each_mode(["git log -p %s/log.jsonl" % REC, "git log --oneline -- %s" % REC,
                        "git diff %s/log.jsonl" % REC, "git diff --stat -- .plainvoice",
                        "git show HEAD -- %s/log.jsonl" % REC, "git status %s" % REC,
                        "git add %s/log.jsonl" % REC, "git add %s/audits" % REC, "git add -A .plainvoice",
                        "git blame %s/log.jsonl" % REC, "git ls-files %s" % REC], None)

    def test_copies_out(self):
        self.each_mode(["cp %s/log.jsonl /tmp/out.jsonl" % REC, "cp -r %s /tmp/backup" % REC,
                        "cp -r %s backup/" % REC, "rsync -a %s/ /tmp/backup/" % REC,
                        "cp %s/audits/0123456789ab/voice.json ." % REC], None)

    def test_pv_anywhere_in_the_tree(self):
        self.each_mode(["pv audit status --draft drafts/notes.md",
                        "bin/pv audit ingest voice %s/../v.json --draft d.md" % REC,
                        "pv gate --piece field-notes > /tmp/gate.txt",
                        "python3 bin/pv audit ingest voice /tmp/v.json --piece field-notes",
                        "PYTHONPATH=lib python3 -m plainvoice.cli gate --piece field-notes"], None)

    def test_cwd_inside_the_piece(self):
        self.each_mode(["cat log.jsonl", "ls audits", "git add log.jsonl audits",
                        "pv gate --piece field-notes", "cp log.jsonl /tmp/log.jsonl"], None, cwd=self.rec)

    def test_rest_of_the_project(self):
        self.each_mode(["echo hi > notes.md", "rm -rf build/audits/log.jsonl", "cat %s/brief.json > /tmp/b.json" % REC,
                        "rm -rf .plainvoice-old", "mkdir -p docs/.plainvoice-notes"], None)

    def test_message_text_is_not_a_path(self):
        self.each_mode(['git commit -m "%s: tidy the brief"' % REC,
                        "git commit -m'.plainvoice/pieces/x: notes'",
                        "gh pr create --title '.plainvoice/pieces/x: brief' --body 'see %s/log.jsonl'" % REC], None)

    def test_whole_tree_commands_are_out_of_scope(self):
        # Stated in the floor_guard docstring. They never name the tree.
        self.each_mode(["git checkout .", "git reset --hard", "git clean -fdx", "git stash pop"], None)


class TestDailyUse(BashCase):
    """The follow-ups of the second review: what a daily user runs against a piece."""

    def test_shell_keywords_and_tests(self):
        self.each_mode(["for f in %s/audits/*/voice.json; do jq . \"$f\"; done" % REC,
                        "[[ -f %s/brief.json ]]" % REC, "[[ -f %s/brief.json ]] && cat %s/brief.json" % (REC, REC),
                        "if [[ -s %s/log.jsonl && -d %s/audits ]]; then wc -l %s/log.jsonl; fi" % (REC, REC, REC),
                        "[[ %s/log.jsonl -nt %s/brief.json ]]" % (REC, REC),
                        "[ -f %s/brief.json ] || echo missing" % REC, "test -d %s" % REC,
                        "select f in %s/*; do cat \"$f\"; break; done" % REC,
                        "while read -r line; do echo \"$line\"; done < %s/log.jsonl" % REC], None)
        # A body on the line of a function or a loop is still read.
        self.each_mode(["function wipe { rm -rf %s; }" % REC,
                        "for f in %s/audits/*; do rm -rf \"$f\"; done" % REC], "deny", REFUSED)

    def test_more_readers(self):
        self.each_mode(["sed -n 1,5p %s/log.jsonl" % REC, "sed -n '/ingest/,/waive/p' %s/log.jsonl" % REC,
                        "sed 's/a/b/g' %s/log.jsonl" % REC, "sed -E -e 's/(a)/<\\1>/' %s/log.jsonl" % REC,
                        "cut -d, -f1 %s/log.jsonl" % REC, "tac %s/log.jsonl" % REC, "tree %s" % REC,
                        "bat %s/log.jsonl" % REC, "column -t %s/log.jsonl" % REC,
                        "xxd %s/log.jsonl" % REC, "od -c %s/log.jsonl" % REC, "strings %s/log.jsonl" % REC,
                        "yq . %s/brief.json" % REC, "rev %s/log.jsonl" % REC, "paste %s/log.jsonl /dev/null" % REC,
                        "comm %s/log.jsonl %s/log.jsonl" % (REC, REC), "base64 %s/log.jsonl" % REC,
                        "du -sh %s" % REC, "realpath %s" % REC, "readlink -f %s" % REC, "basename %s" % REC,
                        "dirname %s" % REC, "md5sum %s/log.jsonl" % REC, "cmp %s/log.jsonl %s/log.jsonl" % (REC, REC)],
                       None)
        # A reader's flag that writes is refused wherever it points, once the script names the tree.
        self.each_mode(["tree -o /tmp/tree.txt %s" % REC, "sort -o /tmp/sorted %s/log.jsonl" % REC],
                       "deny", "to a file. It names")
        self.each_mode(["sed -i s/a/b/ %s/log.jsonl" % REC, "sed -ni p %s/log.jsonl" % REC,
                        "sed --in-place=.bak s/a/b/ %s/log.jsonl" % REC, "sed 's/a/b/w out.txt' %s/log.jsonl" % REC,
                        "sed -e p -e 'w copy.txt' %s/log.jsonl" % REC, "sed 1e %s/log.jsonl" % REC,
                        "sed -f edit.sed %s/log.jsonl" % REC, "tree -o %s/tree.txt ." % REC,
                        "xxd a.bin %s/log.jsonl" % REC, "yq -i .a=1 %s/brief.json" % REC,
                        "base64 -o %s/x.b64 a" % REC], "deny", REFUSED)

    def test_more_git_reads(self):
        self.each_mode(["git grep ingest -- %s" % REC, "git cat-file -p HEAD:%s/log.jsonl" % REC,
                        "git check-ignore -v %s/log.jsonl" % REC, "git rev-parse --show-prefix %s" % REC,
                        "git ls-tree HEAD %s/" % REC, "git shortlog -s -- %s" % REC,
                        "git -C %s log --oneline -- log.jsonl" % REC, "git -C %s status --short" % REC,
                        "git -C %s diff HEAD -- log.jsonl" % REC], None)
        self.each_mode(["git -C %s checkout -- log.jsonl" % REC, "git -C %s diff --output=log.jsonl" % REC,
                        "git grep -O'rm -rf' x -- %s" % REC], "deny", REFUSED)

    def test_programs_that_git_and_readers_run(self):
        # Not in the review list. A reader or git read that runs a program of its own is not a read.
        self.each_mode(["git -c diff.external='sh -c \"rm -rf .plainvoice\"' diff",
                        "GIT_EXTERNAL_DIFF='rm -rf .plainvoice' git diff",
                        "GIT_WORK_TREE=%s git checkout ." % REC, "LESSOPEN='|rm %%s' less %s/log.jsonl" % REC,
                        "git -c core.pager='rm -rf %s' log" % REC], "deny", REFUSED)

    def test_interpreters_that_only_read(self):
        self.each_mode(["cat %s/log.jsonl | python3 -c 'import sys; print(len(sys.stdin.read()))'" % REC,
                        "cat %s/log.jsonl | node -e 'process.stdin.pipe(process.stdout)'" % REC,
                        "cat %s/log.jsonl | jq -c ." % REC,
                        "python3 -c \"import json; print(json.load(open('%s/brief.json'))['goal'])\"" % REC,
                        "python3 -c \"print(open('%s/log.jsonl', encoding='utf-8').read())\"" % REC,
                        "python3 -c \"from pathlib import Path; print(Path('%s/log.jsonl').read_text())\"" % REC,
                        "python3 -c \"import os, re; print(os.listdir('%s'), re.compile('x'))\"" % REC,
                        "node -e \"console.log(require('fs').readFileSync('%s/log.jsonl', 'utf8'))\"" % REC,
                        "python3 - <<'EOF'\nprint(open('%s/log.jsonl').read())\nEOF" % REC], None)
        self.each_mode(["python3 -c \"open('%s/log.jsonl', 'w')\"" % REC,
                        "python3 -c \"open('%s/log.jsonl', mode='a')\"" % REC,
                        "python3 -c \"open('%s/log.jsonl', 'r+')\"" % REC,
                        "python3 -c \"open('%s/log.jsonl', m)\"" % REC,
                        "python3 -c \"from pathlib import Path; Path('%s/x').write_text('')\"" % REC,
                        "python3 -c \"from pathlib import Path; Path('%s/log.jsonl').open('a')\"" % REC,
                        "python3 -c \"import os; os.remove('%s/log.jsonl')\"" % REC,
                        "python3 -c \"import os; os.rename('%s/log.jsonl', 'x')\"" % REC,
                        "python3 -c \"import shutil; shutil.rmtree('%s')\"" % REC,
                        "python3 -c \"import subprocess; subprocess.run(['true'])\" %s" % REC,
                        "python3 -c \"import os; os.system('true')\" %s" % REC,
                        "cat %s/log.jsonl | python3 -c \"import os; os.unlink('x')\"" % REC,
                        "node -e \"require('fs').writeFileSync('%s/log.jsonl', '')\"" % REC,
                        "node -e \"require('fs').appendFileSync('%s/log.jsonl', 'x')\"" % REC,
                        "node -e \"require('fs').unlinkSync('%s/log.jsonl')\"" % REC,
                        "node -e \"require('fs').renameSync('%s/log.jsonl', 'x')\"" % REC,
                        "node -e \"require('fs').rmSync('%s', {recursive: true})\"" % REC,
                        "node -e \"require('child_process').execSync('true')\" %s" % REC,
                        "python3 script.py %s/log.jsonl" % REC, "node script.js %s/log.jsonl" % REC],
                       "deny", REFUSED)

    def test_redirect_to_a_computed_path(self):
        self.each_mode(["F=%s/log.jsonl; echo x >> $F" % REC, "F=%s/log.jsonl; echo x >> \"$F\"" % REC,
                        "ls %s/audits | while read f; do echo '{}' > \"$f\"; done" % REC,
                        "jq . %s/brief.json > \"$(mktemp)\"" % REC, "cat %s/log.jsonl > `echo out`" % REC],
                       "deny", REFUSED)

    def test_reasons_speak_of_this_command(self):
        cases = {"sed -i s/a/b/ %s/log.jsonl" % REC: "`sed -i` edits the files it reads in place",
                 "echo x >> %s/log.jsonl" % REC: "`>>` writes to a plainvoice piece",
                 "rm -rf %s" % REC: "`rm -rf` deletes a path in the plainvoice tree",
                 "frobnicate %s/log.jsonl" % REC: "`frobnicate` is not a command pv trusts in a script that names "
                                                   "a plainvoice piece. It names %s/log.jsonl" % REC,
                 "git checkout -- %s/log.jsonl" % REC: "`git checkout` is not one of the git commands pv trusts",
                 "find %s -delete" % REC: "`find -delete` deletes what it finds",
                 "cp a.json %s/" % REC: "`cp` copies into a plainvoice piece",
                 "python3 -c \"open('%s/log.jsonl', 'w')\"" % REC: "`python3 -c` code may write a file or run a "
                                                                    "program (it holds open( with mode w)",
                 "python3 script.py %s/log.jsonl" % REC: "`python3 script.py` runs a script the guard cannot read",
                 "ln -s x %s/link" % REC: "`ln -s` is not a command pv trusts in a script that names a plainvoice "
                                          "piece. It makes links"}
        self.prefetch([(c, "default", None) for c in cases])
        for cmd, needle in cases.items():
            with self.subTest(cmd=cmd):
                got, reason = self.decision(self.bash(cmd))
                self.assertEqual(got, "deny", reason)
                self.assertIn(needle, reason)
                self.assertNotIn("only pv and read-only commands", reason)

    def test_parameter_expansion_with_quoted_brace(self):
        sys.path.insert(0, str(HOOKS))
        import shellparse
        self.assertEqual(shellparse.parse("echo ${x:-'}'}")[0].words[1].text, "${x:-'}'}")
        self.each_mode(["echo ${x:-'}'}", "cat ${P:-%s}/log.jsonl" % REC, "echo \"${x:-'}'}\" %s" % REC], None)
        self.each_mode(["echo ${x:-$(rm -rf %s)}" % REC], "deny", REFUSED)

    def test_declared_out_of_scope(self):
        sys.path.insert(0, str(HOOKS))
        import floor_guard
        doc = " ".join(floor_guard.__doc__.split())
        for words in ("rm -rf .", "a move, copy, sync or archive extraction onto the project root",
                      "patch and git apply", "git checkout .", "git reset --hard"):
            self.assertIn(words, doc)
        # The guard does stop them, as the docstring says, when they run from inside the tree.
        self.each_mode(["rm -rf .", "patch -p1 < fix.diff", "git apply fix.diff"], "deny", REFUSED, cwd=self.rec)

    def test_hook_prose_has_no_long_dash_or_comma_and(self):
        # Reasons and docstrings are prose a person reads, so the floor holds for them too.
        for path in sorted(HOOKS.glob("*.py")):
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                self.assertNotRegex(text, "[\u2013\u2014]")
                self.assertNotRegex(text, r",\s+and\b")


class TestOnlyTrustedCommands(BashCase):
    """The third review: once a script names the tree, every command in it must be one pv trusts."""

    LOG = REC + "/log.jsonl"

    def deny_with(self, cases, needle=None, cwd=None):
        self.each_mode(cases, "deny", needle or REFUSED, cwd=cwd)

    def test_writers_nobody_listed(self):
        loop = "for f in %s/*.jsonl; do %%s \"$f\"; done" % REC
        self.deny_with(["perl -pi -e s/a/b/ %s" % self.LOG, "ruby -i -pe 1 %s" % self.LOG,
                        "sponge %s < x" % self.LOG, "gzip %s" % self.LOG, "ed -s %s < x" % self.LOG,
                        "ex -sc wq %s" % self.LOG, "vim -es -c wq %s" % self.LOG, "unlink %s" % self.LOG,
                        "shuf -o %s %s" % (self.LOG, self.LOG), "curl -o %s http://x" % self.LOG,
                        "iconv -f utf-8 -t ascii -o %s %s" % (self.LOG, self.LOG), "npx prettier --write %s" % REC,
                        "dos2unix %s" % self.LOG, "rename s/a/b/ %s" % self.LOG, "split -l 1 %s x" % self.LOG,
                        "bash fix.sh %s" % self.LOG, "python3 fix.py %s" % self.LOG, "node fix.js %s" % self.LOG,
                        loop % "python3 fix.py", loop % "node fix.js", loop % "bash fix.sh", loop % "perl -pi -e 1",
                        "cat %s | sponge %s" % (self.LOG, self.LOG), "echo $(gzip %s)" % self.LOG,
                        "bash -c 'dos2unix %s'" % self.LOG])

    def test_reason_names_the_real_command(self):
        cases = {"perl -pi -e s/a/b/ %s" % self.LOG: "`perl -pi` is not a command pv trusts in a script that "
                                                     "names a plainvoice piece",
                 "sponge %s" % self.LOG: "`sponge` is not a command pv trusts",
                 "python3 fix.py %s" % self.LOG: "`python3 fix.py` runs a script the guard cannot read",
                 "sed -i s/a/b/ %s" % self.LOG: "`sed -i` edits the files it reads in place"}
        self.prefetch([(c, "default", None) for c in cases])
        for cmd, needle in cases.items():
            with self.subTest(cmd=cmd):
                got, reason = self.decision(self.bash(cmd))
                self.assertEqual(got, "deny", reason)
                self.assertIn(needle, reason)
                # A write or an editor is told who writes the record, never which reader to use.
                self.assertNotIn("cat, jq, grep", reason)
                self.assertIn("Only pv writes the audit record", reason)
                self.assertIn("changed with the Write and Edit tools", reason)
        _, reason = self.decision(self.bash("frobnicate %s" % self.LOG))
        self.assertIn("If it only reads, read the piece with cat, jq, grep, sed -n or pv", reason)

    def test_option_parsing_is_real(self):
        L = self.LOG
        self.deny_with(["sort -fo %s %s" % (L, L), "sort -ro %s %s" % (L, L), "sort -uo out %s" % L,
                        "sed -ni p %s" % L, "sed -ne p -i %s" % L, "sed --in-pla s/a/b/ %s" % L,
                        "sort --output %s %s" % (L, L), "sort --output=%s %s" % (L, L), "sort --ou %s %s" % (L, L),
                        "sort -T %s %s" % (REC, L), "sort --compress-program=sh %s" % L,
                        "tree -fo %s %s" % (L, REC), "tree -ofile %s" % REC, "base64 -o x %s" % L,
                        "xxd -r %s" % L, "xxd %s out" % L, "yq -i .a=1 %s" % L, "yq --inplac . %s" % L,
                        "yq -s .a %s" % L, "awk -E prog.awk %s" % L, "gawk --exec=prog.awk %s" % L,
                        "gawk -ginplace '{print}' %s" % L, "awk -f prog.awk %s" % L,
                        "awk 'BEGIN{system(\"id\")}' %s" % L, "awk '{print > \"x\"}' %s" % L,
                        "awk '{print | \"sh\"}' %s" % L, "awk 'BEGIN{print 1}' %s" % L.replace(".jsonl", "") + " "
                        "&& awk '{print \"%s\"}' x" % L,
                        "rg --pre 'sh -c id' a %s" % REC, "rg --hostname-bin id a %s" % REC,
                        "bat --pager 'sh -c id' %s" % L, "find %s -fprint out" % REC, "find %s -fls out" % REC,
                        "find %s -execdir cat {} +" % REC, "find %s -ok cat {} ;" % REC,
                        "git diff --ext-diff -- %s" % L, "git grep -O'rm -rf' x -- %s" % REC,
                        "git grep --open-files-in-pager=sh x -- %s" % REC, "git log --output=out -- %s" % L,
                        "git diff --outp=x -- %s" % L, "less -o x %s" % L, "less --log-file=x %s" % L])

    def test_an_unknown_flag(self):
        # Unknown on a reader that can write is refused. On a pure reader it is harmless.
        for cmd in ("sort --frobnicate %s" % self.LOG, "sed --frobnicate p %s" % self.LOG,
                    "git log --frobnicate -- %s" % self.LOG, "find %s -frobnicate" % REC):
            with self.subTest(cmd=cmd):
                got, reason = self.decision(self.bash(cmd))
                self.assertEqual(got, "deny", reason)
        self.each_mode(["cat --frobnicate %s" % self.LOG, "wc --frobnicate %s" % self.LOG], None)

    def test_dynamic_access_in_code(self):
        L = self.LOG
        py = ["a=['%s','w']\nopen(*a).write('x')" % L, "import os\ngetattr(os,'rem'+'ove')('%s')" % L,
              "f=open\nf('%s','w')" % L, "import sys\nsys.modules['os'].remove('%s')" % L,
              "import builtins\ngetattr(builtins,'op'+'en')('%s','w')" % L,
              "import fileinput\nfor l in fileinput.input('%s',inplace=True): print(l)" % L,
              "import logging\nlogging.FileHandler('%s')" % L,
              "import urllib.request\nurllib.request.urlretrieve('http://x','%s')" % L,
              "__import__('os').remove('%s')" % L, "import importlib\nimportlib.import_module('os')\n#%s" % L,
              "import pathlib\ngetattr(pathlib.Path('%s'), 'wri'+'te_text')('x')" % L,
              "exec('import os')\n#%s" % L, "eval('1')\n#%s" % L, "print(globals())\n#%s" % L]
        node = ["require('fs')['write'+'FileSync']('%s','x')" % L,
                "const fs=require('fs');fs['unl'+'inkSync']('%s')" % L,
                "require('fs')[`write${'File'}Sync`]('%s','x')" % L,
                "new (require('fs').WriteStream)('%s')" % L, "require('fs').WriteStream('%s')" % L]
        cases = ["python3 - <<'EOF'\n%s\nEOF" % b for b in py] + ["node - <<'EOF'\n%s\nEOF" % b for b in node]
        cases += ["python3 -c 'import sys;print(open(sys.argv[1]).read())' %s" % L,
                  "node -e 'console.log(process.argv[1])' %s" % L,
                  "node -pe 'require(\"fs\").writeFileSync(\"%s\",\"x\")'" % L,
                  "python3 -m json.tool %s out.json" % L]
        self.deny_with(cases)
        # node -pe is -p and -e, so the code is the next word and is scanned like any other.
        self.each_mode(["node -pe 'require(\"fs\").readFileSync(\"%s\",\"utf8\")'" % L,
                        "node -p -e 'require(\"fs\").readdirSync(\"%s\")'" % REC], None)

    def test_test_mode_and_arithmetic(self):
        self.deny_with(["\\time [[ x > %s ]]" % self.LOG, "'[[' x > %s ]]" % self.LOG,
                        "echo $(( $(rm %s) + 1 ))" % self.LOG, "echo $(( $(echo 1 > %s) ))" % self.LOG,
                        "(( $(rm %s) ))" % self.LOG, "echo ${x:-$(rm %s)}" % self.LOG,
                        "[[ -f $(rm %s) ]]" % self.LOG, "test -f \"$(rm %s)\"" % self.LOG])
        self.each_mode(["[[ %s -nt x ]] && echo newer" % self.LOG, "(( 1 + 2 )) && cat %s" % self.LOG], None)

    def test_variable_targets_and_xargs(self):
        cannot_see = "The guard cannot see where `$OUT` points; write the path out or run the read on its own."
        self.deny_with(["cat %s > $OUT" % self.LOG, "cat %s | tee $OUT" % self.LOG,
                        "cat %s | tee \"$OUT\"" % self.LOG], cannot_see)
        self.deny_with(["ls %s | xargs -I{} cp {} /tmp" % REC], "The guard cannot see where `xargs cp` writes")
        self.deny_with(["ls %s | xargs sh -c 'echo $0'" % REC, "ls %s | xargs python3 -c 'print(1)'" % REC,
                        "ls %s | xargs sed -n 1p" % REC, "ls %s | xargs rm" % REC])
        self.each_mode(["ls %s | xargs cat" % REC, "ls %s | xargs -n1 wc -l" % REC,
                        "find %s -name '*.json' -print0 | xargs -0 jq -c ." % REC], None)

    def test_pager_and_config_settings(self):
        L = self.LOG
        self.each_mode(["PAGER=cat git log -- %s" % L, "GIT_PAGER=cat git log -- %s" % L,
                        "PAGER=less git log -- %s" % L, "GIT_PAGER=less git log -- %s" % L,
                        "PAGER= git log -- %s" % L, "GIT_PAGER= git log -- %s" % L, "LESS=FRX git log -- %s" % L,
                        "git -c pager.log=false log -- %s" % L, "git -c pager.diff=false diff -- %s" % L,
                        "git -c color.ui=false diff -- %s" % L, "git -c color.diff=always diff -- %s" % L,
                        "git -c core.quotepath=false log -- %s" % L, "git -c log.date=short log -- %s" % L,
                        "git -c diff.renames=false log -- %s" % L, "git -c diff.algorithm=patience diff -- %s" % L,
                        "git --no-pager log -- %s" % L, "git --no-pager diff --stat -- %s" % L,
                        "export PAGER=cat; git log -- %s" % L], None)
        for cmd in ("GIT_PAGER='sh -c id' git log -- %s" % L, "git -c core.pager=id log -- %s" % L,
                    "git -c pager.log='sh -c id' log -- %s" % L):
            with self.subTest(cmd=cmd):
                got, reason = self.decision(self.bash(cmd))
                self.assertEqual(got, "deny", reason)
                self.assertIn("Drop the setting or use --no-pager", reason)
        self.deny_with(["GIT_DIR=.git git log -- %s" % L, "GIT_WORK_TREE=. git log -- %s" % L,
                        "git -c include.path=/tmp/x log -- %s" % L, "git -c alias.l=log l -- %s" % L])

    def test_dry_runs_inside_the_piece(self):
        self.each_mode(["patch -p0 --dry-run < x.patch", "git apply --check x.patch", "git apply --stat x.patch",
                        "git apply --numstat x.patch"], None, cwd=self.rec)
        self.deny_with(["patch -p0 < x.patch", "git apply x.patch", "git apply --check --apply x.patch"],
                       cwd=self.rec)

    def test_functions(self):
        self.each_mode(["f() { cat %s; }; f" % self.LOG, "function g { jq . %s; }; g" % self.LOG,
                        "f() { cat \"$1\"; }; f %s" % self.LOG], None)
        self.deny_with(["f() { rm %s; }; f" % self.LOG, "f() { echo > \"$1\"; }; f %s" % self.LOG,
                        "f() { echo x > log.jsonl; }; cd %s && f" % REC, "(fixit) && cat %s" % self.LOG])

    def test_a_link_named_inside_code(self):
        os.symlink(str(self.rec / "log.jsonl"), str(self.proj / "lnklog"))
        self.deny_with(["python3 -c \"open('lnklog','w')\"", "sed -n 'w x' lnklog",
                        "node -e \"require('fs').writeFileSync('lnklog','x')\""])
        self.each_mode(["cat lnklog", "python3 -c \"print(open('lnklog').read())\""], None)

    def test_whole_script_counts(self):
        # Writes elsewhere in a script that names the tree are refused too, since the guard cannot tell
        # whether a program it does not know follows a path into the piece.
        self.deny_with(["cat %s && mogrify -strip a.png" % self.LOG, "cat %s; frobnicate" % self.LOG])
        self.each_mode(["mogrify -strip a.png", "frobnicate build/x"], None)


class TestWritersAreAlwaysDenied(BashCase):
    """A property test: 300 scripts built from 40 command templates and six wrappers around a piece path."""

    WRITERS = ["perl -pi -e s/a/b/ {p}", "ruby -i -pe 1 {p}", "sponge {p}", "gzip {p}", "zstd --rm {p}",
               "ed -s {p}", "dos2unix {p}", "pandoc -o {p} a.md", "mogrify -strip {p}", "exiftool -all= {p}",
               "fallocate -l 1M {p}", "lzip {p}", "pigz {p}", "objcopy {p}", "frobnicate {p}",
               "sed -i s/a/b/ {p}", "sort -o {p} {p}", "tee {p}", "dd of={p}", "truncate -s 0 {p}"]
    # (template, a command xargs may run: only a pure reader takes words from its input)
    READERS = [("cat {p}", True), ("head -n 3 {p}", True), ("tail -n 2 {p}", True), ("wc -l {p}", True),
               ("grep -c a {p}", True), ("jq -c . {p}", True), ("sed -n 1p {p}", False),
               ("awk 'NR==1' {p}", False), ("sort {p}", False), ("sort -u {p}", False), ("uniq -c {p}", False),
               ("cut -c1-5 {p}", True), ("nl {p}", True), ("od -c {p}", True), ("xxd {p}", False),
               ("base64 {p}", False), ("md5sum {p}", True), ("stat {p}", True), ("tac {p}", True),
               ("diff a.json {p}", True)]
    WRAPPERS = ("plain", "loop", "pipe", "xargs", "substitution", "dash-c")

    @staticmethod
    def wrap(kind, template):
        import shlex
        p = REC + "/log.jsonl"
        if kind == "xargs":
            return "printf '%%s\\n' %s | xargs -I@ %s" % (p, template.replace("{p}", "@"))
        cmd = template.replace("{p}", p)
        return {"plain": cmd, "loop": "for i in 1 2; do %s; done" % cmd, "pipe": "cat %s | %s" % (p, cmd),
                "substitution": "echo \"$(%s)\"" % cmd, "dash-c": "bash -c %s" % shlex.quote(cmd)}[kind]

    def scripts(self):
        import random
        rnd = random.Random(20261226)
        out, self.used = [], set()
        for _ in range(300):
            parts, writes, xargs_ok = [], False, True
            for _ in range(rnd.randint(1, 3)):
                kind = rnd.choice(self.WRAPPERS)
                if rnd.random() < 0.4:
                    template, ok = rnd.choice(self.WRITERS), False
                    writes = True
                else:
                    template, ok = rnd.choice(self.READERS)
                xargs_ok = xargs_ok and (ok or kind != "xargs")
                self.used.add(template)
                parts.append(self.wrap(kind, template))
            joiner = rnd.choice([" && ", "; ", " || ", " | ", "\n"])
            out.append((joiner.join(parts), writes, xargs_ok))
        return out

    def test_every_script_holding_a_writer_is_denied(self):
        sys.path.insert(0, str(HOOKS))
        import bashguard
        scripts = self.scripts()
        self.assertEqual(len(self.WRITERS), 20)
        self.assertEqual(len(self.READERS), 20)
        self.assertEqual(len(self.used), 40, "every template appears in the corpus")
        counts = {"writer scripts": 0, "writers denied": 0, "reader scripts": 0, "readers allowed": 0,
                  "readers through xargs denied": 0}
        for cmd, writes, xargs_ok in scripts:
            reason = bashguard.check(cmd, str(self.proj))
            with self.subTest(cmd=cmd):
                if writes:
                    counts["writer scripts"] += 1
                    self.assertIsNotNone(reason, cmd)
                    counts["writers denied"] += reason is not None
                else:
                    counts["reader scripts"] += 1
                    if xargs_ok:
                        self.assertIsNone(reason, cmd)
                        counts["readers allowed"] += reason is None
                    else:
                        self.assertIsNotNone(reason, cmd)
                        counts["readers through xargs denied"] += reason is not None
        print("\nproperty test: %s" % ", ".join("%s %d" % kv for kv in counts.items()), end="")
        # The hook itself agrees on a sample of the corpus.
        self.prefetch([(c, "default", None) for c, _, _ in scripts[:12]])
        for cmd, writes, xargs_ok in scripts[:12]:
            with self.subTest(hook=cmd):
                got, _ = self.decision(self.bash(cmd))
                self.assertEqual(got, "deny" if (writes or not xargs_ok) else None, cmd)


class TestSurvivingMutants(BashCase):
    """Cases that three mutants of the second review survived."""

    def test_dynamic_cd_then_relative_write(self):
        self.each_mode(["P=%s; cd \"$P\"; echo x >> log.jsonl" % REC, "P=%s; cd $P && rm log.jsonl" % REC,
                        "cd \"$(dirname %s/log.jsonl)\" && echo x > log.jsonl" % REC], "deny", REFUSED)

    def test_awk_pipe_is_a_write(self):
        self.each_mode(["awk '{print | \"sh\"}' %s/log.jsonl" % REC,
                        "awk '{print $0 | \"cat > x\"}' %s/log.jsonl" % REC,
                        "awk '{\"date\" | getline d}' %s/log.jsonl" % REC], "deny", REFUSED)
        self.each_mode(["awk '$1 > 3 || $2 < 1 {print}' %s/log.jsonl" % REC], None)

    def test_malformed_command_with_cwd_inside_the_tree(self):
        self.each_mode(["echo 'unclosed", "cat log.jsonl $(", "echo \"x"], "deny", "could not be read safely",
                       cwd=self.rec)
        self.each_mode(["echo 'unclosed"], "deny", "could not be read safely", cwd=self.rec / "audits")


class TestAuthorDecisionMentions(BashCase):
    """Words that only mention pv waive or pv brief approve are left alone in both modes."""

    def test_mentions_are_untouched(self):
        self.each_mode(['git commit -m "Document pv waive usage"', "grep -rn 'pv waive' docs/",
                        "cat > docs/usage.md <<'EOF'\nRun pv waive check:c001 --quote \"keep it as is\".\n"
                        "Then pv brief approve --piece x.\nEOF",
                        "echo pv waive", "printf '%s\\n' 'pv brief approve --piece x'",
                        "git log --grep='pv waive'", "rg 'brief approve' lib/",
                        "gh pr create --title 'Explain pv waive' --body 'pv brief approve needs a quote'"], None)

    def test_mentions_with_a_voice(self):
        self.make_voice()
        self.dial("floor.commit_messages", True)
        self.each_mode(['git commit -m "Document pv waive usage"', "grep -rn 'pv waive' docs/"], None)


class TestAuthorDecisionCalls(BashCase):
    """Real calls ask in the default mode and are denied when prompts are skipped."""

    Q = '--quote "keep it as is"'
    CALLS = ['python3 -m plainvoice.cli waive v:v1 --quote "keep it as is"',
             'PYTHONPATH=lib python3 -m plainvoice.cli brief approve --piece field-notes --quote "yes ship it"',
             'bash -c "pv waive v:v1 --quote \'keep it as is\'"',
             "sh -c 'cd x && pv brief approve --piece p --quote \"yes ship it\"'",
             'eval "pv waive v:v1 --quote \'keep it as is\'"', 'x=$(pv waive v:v1 %s)' % Q,
             "echo `bin/pv waive v:v1 %s`" % Q.replace('"', "'"),
             "echo v:v1 | xargs pv waive", "ssh host pv waive v:v1 %s" % Q,
             "find . -name x.json -exec pv waive {} %s \\;" % Q,
             "python3 -c 'import plainvoice.cli as c; c.main([\"waive\", \"v:v1\"])'",
             "env PYTHONPATH=lib python3 /opt/pv/bin/pv waive v:v1 %s" % Q,
             "cat > docs/x.md <<EOF\n$(pv waive v:v1 %s)\nEOF" % Q,
             "p\"v\" wa'ive' v:v1 %s" % Q,
             "sub=waive; pv $sub v:v1 %s" % Q, "pv ${X:-waive} v:v1 %s" % Q,
             "set -- waive v:v1; pv \"$@\" %s" % Q, "f() { pv \"$@\"; }; f waive v:v1 %s" % Q,
             "setsid -w pv brief approve --piece p %s" % Q, "flock notes.txt pv waive v:v1 %s" % Q,
             "python3 -c 'import subprocess; subprocess.run([\"pv\", \"waive\", \"v:v1\"])'"]

    def test_calls_ask(self):
        self.prefetch([(c, "default", None) for c in self.CALLS])
        for cmd in self.CALLS:
            with self.subTest(cmd=cmd):
                got, reason = self.decision(self.bash(cmd))
                self.assertEqual(got, "ask", reason)
                self.assertIn("AUTHOR DECISION", reason)
                self.assertIn("Only the author may make this decision", reason)

    def test_calls_denied_in_bypass(self):
        self.prefetch([(c, "bypassPermissions", None) for c in self.CALLS])
        for cmd in self.CALLS:
            with self.subTest(cmd=cmd):
                got, reason = self.decision(self.bash(cmd, "bypassPermissions"))
                self.assertEqual(got, "deny", reason)
                self.assertIn("a terminal of their own", reason)

    def test_calls_pv_refuses_are_not_asked_about(self):
        # pv's own parser rejects these before cmd_waive or cmd_brief_approve runs, so nothing is recorded
        # and there is nothing to ask.
        for cmd in ("pv waive v:v1", "pv brief --piece field-notes approve --quote 'yes ship it'",
                    "pv brief approve --piece p", "pv waive --help", "pv brief approve -h"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decision(self.bash(cmd)), (None, ""))

    def test_module_forms_name_the_target(self):
        _, reason = self.decision(self.bash(self.CALLS[0]))
        self.assertIn("AUTHOR DECISION waive v:v1. The words pv records as the author's own, 13 characters, are on "
                      "the next line:\nkeep it as is\n(end of the quote)", reason)
        _, reason = self.decision(self.bash(self.CALLS[1]))
        self.assertIn("AUTHOR DECISION approve the brief of piece field-notes", reason)

    def test_corrupt_voice_cannot_skip_the_ask(self):
        self.make_voice()
        (self.voice_dir / "dials.json").write_text("{broken", encoding="utf-8")
        got, _ = self.decision(self.bash('pv waive v:v1 --quote "keep it as is"'))
        self.assertEqual(got, "ask")

    def test_unparsable_call_still_asks(self):
        got, reason = self.decision(self.bash("pv waive v:v1 --quote 'never closed"))
        self.assertEqual(got, "ask")
        self.assertIn("could not be read", reason)


class TestFloorPlaceholders(BashCase):
    def test_placeholder_literal_in_a_message(self):
        self.make_voice()
        self.dial("floor.commit_messages", True)
        self.each_mode(["git commit -m __PVHEREDOC7__", "git commit -m \"__PVHEREDOC0__\" <<EOF\nx\nEOF"], None)
        got, reason = self.decision(self.bash("git commit -m 'a %s b __PVHEREDOC3__'" % EM))
        self.assertEqual(got, "deny", reason)
        self.assertIn("F-DASH", reason)


class TestLinearTime(BashCase):
    """Huge single words finish quickly, so no input can stall the guard."""

    def timed(self, cmd, mode="default"):
        """(CPU seconds of the hook, its decision). CPU time does not grow with the load of the machine."""
        code, out, err, cpu = self.cpu_run("floor_guard", self.payload("PreToolUse", "Bash", {"command": cmd},
                                                                       permission_mode=mode))
        return cpu, self.decision((code, out, err))

    def test_huge_inputs(self):
        self.make_voice()
        self.dial("floor.commit_messages", True)
        cases = {"1 MB word": "a" * 1000000,
                 "1 MB word under .plainvoice": ".plainvoice/" + "a" * 1000000,
                 "100 KB of =": "=" * 100000,
                 "pv waive then 100 KB of =": "pv waive " + "=" * 100000,
                 "git commit with 100 KB of =": "git commit -m " + "=" * 100000,
                 "100 KB of = under .plainvoice": "cat .plainvoice/" + "=" * 99000,
                 "100 KB of quotes": "echo " + "'a'" * 33000 + " .plainvoice"}
        for name, cmd in cases.items():
            with self.subTest(case=name):
                took, (got, reason) = self.timed(cmd)
                self.assertLess(took, 1.0, "%s took %.2f s of CPU" % (name, took))
                print("\n%-32s %.3f s CPU %s" % (name, took, got), end="")
        _, (got, reason) = self.timed(".plainvoice/" + "a" * 1000000)
        self.assertEqual(got, "deny")
        self.assertIn("longer than 100000 characters", reason)


if __name__ == "__main__":
    unittest.main()
