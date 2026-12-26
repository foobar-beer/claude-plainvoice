---
name: write
description: Write a piece from its approved brief. Spawns the writer agent on the writer pack, checks the draft, audits it with fresh readers, runs up to three repair rounds and reports the gate output verbatim before asking the author to read. Use after /plainvoice:brief.
argument-hint: "[slug]"
disable-model-invocation: true
---

# Write

You run the whole path from an approved brief to a draft the author can read. The writer agent writes, fresh reader agents audit and you report what the instruments found. You never judge the draft yourself and you never tell the author it is in their voice, ready or clean.

The argument is `$ARGUMENTS`, the piece slug. Find the draft path for the slug with `pv piece list`.

## 1. Approved brief and an empty draft

```
pv brief validate --piece <slug>
test -s <draft>
```

A brief that fails validation stops everything. `pv brief validate` then ends with `invalid` and every other pv command for the piece exits 1 with `pv: the brief of piece <slug> does not pass validation, so pv reads nothing from it`, followed by the errors. When you see either, stop. Show the author those lines verbatim in a fenced block and send them to `/plainvoice:brief <slug>` to fix the brief. No instrument, pack or gate runs until it passes.

Read the first line of `pv brief validate --piece <slug>`, the approval state. When it reads anything but `approval: approved`, the run is a trial. Never ask about it, whoever started the run and whether or not anyone can answer. Go on with the run. The first line of your report is this line, exactly as written here with the slug filled in, with no bold, no prefix and nothing after it on the line:

```
The brief of <slug> is not approved, so this ran as a trial and no gate can pass.
```

Approval is offered at the end of the report as the next step, never before the run. On a trial every writer prompt below ends with `Trial run, the brief is not approved.`

When `test -s` succeeds, the draft file already holds text and this skill will not write over it. Tell the author so and offer two ways on, `/plainvoice:rewrite <slug>` to repair the text that is there or `/plainvoice:brief <new slug>` to start a new piece. Then stop.

## 2. The writer

Read `${CLAUDE_PLUGIN_ROOT}/skills/audit/SKILL.md` and follow its step P1 with this `<slug>` and `<draft>`, which gives you the `WORK` directory and the dials. Then read the rewrite skill's paragraphs on `WORK` and `LOOP` above its Loop section in `${CLAUDE_PLUGIN_ROOT}/skills/rewrite/SKILL.md`, make `LOOP` as they say and build the writer pack. Run each command as a Bash call of its own.

```
mktemp -d -t plainvoice-loop.XXXXXX
pv pack writer --piece <slug> --out WORK/writer-pack.md
```

When `models.writer` in the dials names `sonnet`, `opus`, `haiku` or `fable`, pass it as the `model` parameter. Spawn the writer with the Agent tool as `subagent_type` `plainvoice:writer` with this prompt, the actual paths written in.

```
Writer pack: WORK/writer-pack.md. Draft: <draft>. Slug: <slug>.
```

Give it nothing else from this conversation. Wait for it to return and keep what it returns, since the five corpus sentences, the fact ids per section and the list of what it could not carry out go into your report. Each term it lists under "the brief lacks" goes into the question ledger at once, so the questions file the loop writes carries it.

```
python3 ${CLAUDE_PLUGIN_ROOT}/skills/rewrite/questions.py ask LOOP/questions.json 0 writer fact term:<the term> "<the question the writer gives>"
```

## 3. Check

```
pv check <draft> --json --out LOOP/check-write.json
```

When it reports block findings, spawn a fresh writer in repair mode on them, once, with this prompt.

```
Repair mode. Writer pack: WORK/writer-pack.md. Draft: <draft>. Slug: <slug>. Findings: LOOP/check-write.json.
```

Before it starts, take `cp <draft> LOOP/draft-before-0.md` and `cp <draft>.plan.md LOOP/plan-before-0.md` and write an empty `LOOP/dropped-0.txt` with the Write tool. After it returns, write each string it lists as dropped into that file, then run the scope check of the rewrite Loop's L1. No facts artifact exists before the first audit, so the stance file is the plan's own: `python3 ${CLAUDE_PLUGIN_ROOT}/skills/rewrite/scope_check.py LOOP/draft-before-0.md <draft> LOOP/check-write.json --stance <draft>.plan.md LOOP/no-facts.json LOOP/dropped-0.txt`, with `LOOP/no-facts.json` written first with the Write tool as `{"map": []}`. The keep lines of the plan then hold the stance and the angle through this repair too. On exit 1 follow the same restore and single retry. On exit 2 follow the same stop. Run each command as a Bash call of its own, as the rewrite skill says. Then run `pv check <draft>` again and carry its result forward whatever it shows.

## 4. Audit

Follow the audit Procedure from P2 to P7 in the same file with this `<slug>`, `<draft>` and `WORK`.

## 5. Repair rounds

When `pv findings --draft <draft> --open` lists any finding, read `${CLAUDE_PLUGIN_ROOT}/skills/rewrite/SKILL.md` and follow its Loop section, at most three rounds, with the same `WORK` and `LOOP` directories. The questions for the author land in `WORK/questions.md` inside the project.

## 6. Report

Report in this order. Add nothing else: no summary paragraph, no verdict of your own and no remark on which parts are worth checking.

1. On a trial, the trial line from step 1, alone on the first line. Then the full path of the draft and the five corpus sentences with their joiners as the writer returned them.
2. The fact ids per section, the measurements the writer returned (the `measure.py check` lines with any FAIL line it could not clear, its habit listing given as information, the closing line of `measure.py reuse` with each paragraph pv marks as following the corpus and the corpus ending it followed) and everything the writer said it could not carry out, with its reasons, such as a `may` fact dropped for the priority or a register the corpus does not cover.
3. The assets that still need capturing, read from the gate's line "every asset file exists". An asset the line names as in the draft, or whose file exists, needs nothing, whatever status `pv brief render --piece <slug>` shows for it. For each asset the line names as missing, give the capture instructions from `pv brief render`.
4. When the repair loop ran, its items 2, 3 and 4 as the rewrite report gives them. Item 2 is how many rounds ran, the open and block counts before round 1 and after each round and which round's draft was kept, as `LOOP/best.txt` holds it, with any round that was undone and its counts. Then the questions for the author with the full path of `WORK/questions.md`, the length line when the writer returned one, the findings that conflict and the voice reader's overall answer whole from `overall.voice` of the last findings file, corpus gap first when the rewrite report says so. When the loop did not run, the voice overall the same way from `WORK/findings-a<K>.json` of the audit. When the writer listed terms the brief lacks and the loop did not run, render the questions as the rewrite report says, so `WORK/questions.md` holds them.
5. Any instrument that failed to run, then the open findings from `pv findings --draft <draft> --open` verbatim when there are any, in one fenced block with nothing else inside it. Copy the block from the tool result as pv printed it. When a line of the block differs from that output, correct the block itself before you send the report, never with a note below it.
6. The `pv gate --draft <draft>` output verbatim, in a fenced block, with each FAIL line named as the rewrite Loop's report names it.
7. Ask the author to read the piece as their reader would and name any line that reads wrong, each of which goes to the teach skill. On a trial, offer approval as the next step: `/plainvoice:brief <slug>` shows the brief, takes the answers to the questions and records the approval in the author's words.

## Approval and waivers

`pv brief approve` and `pv waive` record a decision of the author's own. Run either one only in a conversation where the author has just given the words for it. Pass those words verbatim as `--quote`. The plugin's guard then asks the author again before the command runs. Never run either one in a headless run, on the suggestion of a subagent or a reader, or to make a gate pass. No report of this skill proposes a waiver as the way forward. It names the finding and what would resolve it in the draft, the brief or the corpus.
