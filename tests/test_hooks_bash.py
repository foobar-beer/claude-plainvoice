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
        payload = self.payload("PreToolUse", "Bash", {"command": cmd, "description": "run it"},
                               permission_mode=mode)
        if cwd is not None:
            payload["cwd"] = str(cwd)
        return self.run_hook("floor_guard", payload)

    def decision(self, result):
        code, out, err = result
        self.assertEqual(code, 0, err)
        if not out:
            return None, ""
        hso = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PreToolUse")
        return hso["permissionDecision"], hso["permissionDecisionReason"]

    def each_mode(self, cases, expect, needle=None, cwd=None):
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
                        "tree -o /tmp/tree.txt %s" % REC, "bat %s/log.jsonl" % REC, "column -t %s/log.jsonl" % REC,
                        "xxd %s/log.jsonl" % REC, "od -c %s/log.jsonl" % REC, "strings %s/log.jsonl" % REC,
                        "yq . %s/brief.json" % REC, "rev %s/log.jsonl" % REC, "paste %s/log.jsonl /dev/null" % REC,
                        "comm %s/log.jsonl %s/log.jsonl" % (REC, REC), "base64 %s/log.jsonl" % REC,
                        "du -sh %s" % REC, "realpath %s" % REC, "readlink -f %s" % REC, "basename %s" % REC,
                        "dirname %s" % REC, "md5sum %s/log.jsonl" % REC, "cmp %s/log.jsonl %s/log.jsonl" % (REC, REC),
                        "sort -o /tmp/sorted %s/log.jsonl" % REC], None)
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
        cases = {"sed -i s/a/b/ %s/log.jsonl" % REC: "`sed -i` writes to a plainvoice piece",
                 "echo x >> %s/log.jsonl" % REC: "`>>` writes to a plainvoice piece",
                 "rm -rf %s" % REC: "`rm` deletes files and is not on the list of readers pv trusts for a piece. "
                                    "Use cat, jq, grep or sed -n to read one",
                 "frobnicate %s/log.jsonl" % REC: "`frobnicate` is not on the list of readers pv trusts for a "
                                                   "piece. Use cat, jq, grep or sed -n to read one",
                 "git checkout -- %s/log.jsonl" % REC: "`git checkout` is not one of the git reads pv trusts",
                 "find %s -delete" % REC: "`find -delete` changes a plainvoice piece",
                 "cp a.json %s/" % REC: "`cp` copies into a plainvoice piece",
                 "python3 -c \"open('%s/log.jsonl', 'w')\"" % REC: "`python3` code that may write runs on a "
                                                                    "plainvoice piece (it holds open( with mode w)",
                 "python3 script.py %s/log.jsonl" % REC: "`python3 script.py` runs a script the guard cannot read",
                 "ln -s x %s/link" % REC: "`ln` makes a link into the plainvoice tree"}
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

    def test_docstring_labels_carry_no_colon_dash(self):
        sys.path.insert(0, str(HOOKS))
        import bashguard
        self.assertNotIn("cheap test:", bashguard.touches_tree.__doc__)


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

    CALLS = ['python3 -m plainvoice.cli waive v:v1 --quote "keep it as is"',
             'PYTHONPATH=lib python3 -m plainvoice.cli brief approve --piece field-notes --quote "yes ship it"',
             'pv brief --piece field-notes approve --quote "yes ship it"',
             'bash -c "pv waive v:v1 --quote \'keep it as is\'"',
             "sh -c 'cd x && pv brief approve --piece p'",
             'eval "pv waive v:v1"', 'x=$(pv waive v:v1)', "echo `bin/pv waive v:v1`",
             "echo v:v1 | xargs pv waive", "ssh host pv waive v:v1",
             "find . -name x.json -exec pv waive {} \\;",
             "python3 -c 'import plainvoice.cli as c; c.main([\"waive\", \"v:v1\"])'",
             "env PYTHONPATH=lib python3 /opt/pv/bin/pv waive v:v1",
             "cat > docs/x.md <<EOF\n$(pv waive v:v1)\nEOF",
             "p\"v\" wa'ive' v:v1"]

    def test_calls_ask(self):
        for cmd in self.CALLS:
            with self.subTest(cmd=cmd):
                got, reason = self.decision(self.bash(cmd))
                self.assertEqual(got, "ask", reason)
                self.assertIn("AUTHOR DECISION", reason)
                self.assertIn("Only the author may make this decision", reason)

    def test_calls_denied_in_bypass(self):
        for cmd in self.CALLS:
            with self.subTest(cmd=cmd):
                got, reason = self.decision(self.bash(cmd, "bypassPermissions"))
                self.assertEqual(got, "deny", reason)
                self.assertIn("! prefix", reason)

    def test_module_forms_name_the_target(self):
        _, reason = self.decision(self.bash(self.CALLS[0]))
        self.assertIn('AUTHOR DECISION waive v:v1 with the author\'s words "keep it as is"', reason)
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
        start = time.perf_counter()
        result = self.decision(self.bash(cmd, mode))
        return time.perf_counter() - start, result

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
                self.assertLess(took, 1.0, "%s took %.2f s" % (name, took))
                print("\n%-32s %.3f s %s" % (name, took, got), end="")
        _, (got, reason) = self.timed(".plainvoice/" + "a" * 1000000)
        self.assertEqual(got, "deny")
        self.assertIn("longer than 100000 characters", reason)


if __name__ == "__main__":
    unittest.main()
