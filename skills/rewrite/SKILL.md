---
name: rewrite
description: Repair a draft until no finding the writer can answer is open or three rounds have passed. Each round hands the open findings to the writer agent in repair mode, then re-runs every audit instrument on the new text. What only the author can answer becomes a list of questions. Runs an audit first when the current one is stale. Use on a draft path or a piece slug.
argument-hint: "[draft path or slug]"
disable-model-invocation: true
---

# Rewrite

You run the repair loop on one draft. The writer repairs, fresh readers audit the result and the gate counts what is left. What the writer cannot answer from the brief becomes a list of questions for the author, which is often the most useful thing the run produces. No step of the loop judges the voice, since that judgment belongs to the author when they read the result.

The argument is `$ARGUMENTS`, which is a draft path or a piece slug. Resolve the slug and the draft path with `pv piece list`, or with `pv piece find <path>` when you were given a path. A draft that no piece owns has no brief to repair against, so send the author to `/plainvoice:audit <path>` first and stop.

A brief that fails validation stops everything. `pv brief validate` then ends with `invalid` and every other pv command for the piece exits 1 with `pv: the brief of piece <slug> does not pass validation, so pv reads nothing from it`, followed by the errors. When you see either, stop. Show the author those lines verbatim in a fenced block and send them to `/plainvoice:brief <slug>` to fix the brief. No instrument, pack or gate runs until it passes.

Read the first line of `pv brief validate --piece <slug>`, the approval state. When it reads anything but `approval: approved`, the run is a trial. Never ask about it, whoever started the run and whether or not anyone can answer. Go on with the loop. Every writer prompt below ends with `Trial run, the brief is not approved.` The first line of your report is this line, exactly as written here with the slug filled in, with no bold, no prefix and nothing after it on the line:

```
The brief of <slug> is not approved, so this ran as a trial and no gate can pass.
```

Approval is offered at the end of the report as the next step, never before the loop.

## 1. Make sure the audit is current

```
pv audit status --draft <draft>
```

It prints one line per instrument with its name, the state of its artifact for the current draft sha and its open block and warn counts. Its first line ends with the draft sha. The state is `present`, `missing` or a reason the artifact no longer counts, such as `stale, stored by an older pv, run the audit again`. The external line reads `not required, external.enabled is false` when the external reader is off. When any of voice, facts, requirements or coldread shows anything but `present`, the audit is stale, so read `${CLAUDE_PLUGIN_ROOT}/skills/audit/SKILL.md` and follow its Procedure section from P1 to P7 with this `<slug>` and `<draft>`. When the audit is current, follow only its step P1, which gives you the `WORK` directory and the dials the loop needs.

`WORK` is pv's work directory for the piece, `<project root>/.plainvoice/work/<slug>-<time>/`. It holds every pack, listing and reader artifact of the run, which pv writes with `--out` and the readers with the Write tool. It holds `questions.md` too, the file the author reads.

The loop's own scripts keep their records in a second directory, `LOOP`. The plainvoice hooks refuse any script run on a path inside `.plainvoice/` and any `cp` into it, so the scripts cannot work in `WORK`. `LOOP` is a directory of their own outside the project, made once before the first round. Keep the path it prints.

```
mktemp -d -t plainvoice-loop.XXXXXX
```

A copy out of `.plainvoice/` into `LOOP` with `cp` is allowed. So is `pv` writing there with `--out`. Nothing the author needs stays only in `LOOP`. Every path you name to the author is the full path.

`TOOLS` below is `${CLAUDE_PLUGIN_ROOT}/skills/rewrite`, which holds the three scripts the loop runs.

Run every command in a code block below as a Bash call of its own, one command per call, with no `&&`, `;` or `cd` joining two of them. The plainvoice hooks refuse a call that copies out of `.plainvoice/` and runs a script in the same line, even when each part alone is allowed. Each form below was tested alone against the hooks.

## Loop

The write skill reads this file and follows this section too. It takes `<slug>`, `<draft>`, the `WORK` directory from the audit Procedure and the `LOOP` directory. Run at most three rounds, numbering them N = 1, 2, 3.

### L0. Before the first round

```
pv findings --draft <draft> --open --json --out LOOP/findings-1.json
pv brief show --piece <slug>
pv brief path --piece <slug>
pv audit status --draft <draft>
cp <the path pv brief path printed> LOOP/brief.json
cp <draft> LOOP/draft-best.md
test -e <draft>.plan.md
cp <draft>.plan.md LOOP/plan-best.md
```

The plan file travels with its draft. Every time this skill saves or puts back a draft, it saves or puts back `<draft>.plan.md` beside it the same way, so the plan never describes a draft that was undone.

When `test -e <draft>.plan.md` fails, the draft has no plan, as when the author asks to rewrite an article the plugin did not write. Skip the plan copy. The first repair writer creates the plan from the draft and the brief before it edits, since its prompt says so (L1). Until a round has created it, putting the plan back means removing the one a writer made, with `rm <draft>.plan.md`.

Count the findings and note the number as the count before round 1, with its block count apart. When it is zero, the loop has nothing to repair, so go straight to the report. The draft as it stands is the best draft so far, round 0 in `LOOP/best.txt`, which you write with the Write tool as one line: `round 0, <block> block, <total> open`.

The person of the piece is the brief's `person` and its structure requirement for how steps address the reader, as the brief states them. Add no line of your own about person to the writer prompt.

### L1. Sort the findings, then hand the writer its share

The writer may use only the brief. A finding that asks for material the brief does not hold ends a round where the last one ended, so sort before the writer sees anything. The sort is a procedure with a written record, never a judgment from memory. Run it again every round, because each audit gives its findings new ids.

**Pick the key terms.** Take every finding in `LOOP/findings-N.json` whose instrument is `coldread` or `requirements`, `COLD-NOACT` among them, apart from the ids already in the question ledger. For each one, name at most three key terms, the specific things its message asks about: an identifier the draft or the brief writes in backticks, such as `` `FERRY_REMOTE` ``, or a product noun that a fact of the brief is about, such as `remote` or `retention`. Words such as `step`, `value` or `setup` say nothing specific, so they are never key terms. Write the lines with the Write tool to `LOOP/terms-N.txt`.

```
coldread:cr005 | `FERRY_REMOTE`; remote
coldread:cr008 | retention
```

**List the candidates.** Copy the stored facts artifact of the current draft, whose sha12 ends the first line of `pv audit status --draft <draft>`, take the segments and run the lookup.

```
cp <project root>/.plainvoice/pieces/<slug>/audits/<sha12>/facts.json LOOP/facts-stored-N.json
pv segment --json <draft> --out LOOP/seg-before-N.json
python3 TOOLS/fact_lookup.py candidates LOOP/brief.json LOOP/facts-stored-N.json LOOP/terms-N.txt > LOOP/sort-N.md
```

`LOOP/sort-N.md` gives each finding at most three candidates, the facts and stance items that hold the exact identifier or every other key term, ranked by overlap, with their claims. A term too common to say anything is ignored with a note.

**Decide each candidate.** Read every candidate's claim beside the finding's message and decide whether it answers what the reader asks. A fact that only touches the subject does not. One that says old copies are pruned does not answer how many are kept. One that calls a host name an example does not give the real host. A finding that asks only for a change to the writing (an order, a cut, a clearer sentence, a term the draft already has the material to introduce) is `writing`. Write one line per decision with the Write tool to `LOOP/verdicts-N.txt`, each with its reason.

```
coldread:cr005 | F12 | yes | gives the remote's form as a host and a path
coldread:cr008 | F6 | no | says old copies are pruned, not how many are kept
coldread:cr001 | - | writing | asks for the opening to reach the tool sooner
```

Then run the decision, which applies the rule and keeps the record of what was named for which finding.

```
python3 TOOLS/fact_lookup.py decide LOOP/findings-N.json LOOP/terms-N.txt LOOP/verdicts-N.txt LOOP/named.json N > LOOP/sorted-N.md
```

`LOOP/sorted-N.md` names the writer's share, the author's share and a `prompt:` line per writer finding, such as `F12 answers coldread:cr005.` A finding goes to the author when no candidate answers it, or when every fact that answers it was named to the writer for the same concern in an earlier round and the reader still asks. The same concern is the same code, the same label at the head of the message and a key term in common, so two findings on one sentence that ask different things keep separate records. Running `decide` again for the same round gives the same sort, since it replaces that round's record. Every finding of the other instruments goes to the writer too, apart from the pairs the writer listed under "findings that conflict" in an earlier round.

**Record the questions.** For each finding in the author's share decide what the author has to supply: a fact only they know (`fact`), a decision only they can make (`decision`) or a source to point to (`source`). Write the question so the author can answer it in one line and add it to the ledger.

```
python3 TOOLS/questions.py add LOOP/questions.json LOOP/findings-N.json LOOP/seg-before-N.json N sort fact coldread:cr002 "Has the check ever caught a broken file before it shipped? Name one case."
```

The ledger keeps every question across rounds. It holds one question per finding and never folds two findings into one question.

A finding whose message begins `Angle.` says the brief holds nothing that backs its angle. The writer may not change the angle, so it goes to the author as a `decision`: `Your angle says "<the part the finding names>". Which of your words or facts back it, or how should the angle read?`

A `pv check` finding whose words lie inside a stance quote the draft reproduces arrives as a candidate whose message ends `(the author's words, stance O1)`. The voice reader answers it and it is nobody's to repair. A locked floor finding (a long dash or an attribution line) or a `U-` read code inside a quote stays a finding. The writer may not change the author's words, so it goes to the author as a `decision`: `Your words in O1 hold <what the finding names>. Keep them as they are?`

**Hand the writer its share.** Write it to `LOOP/writer-findings-N.json`, keeping only the rows whose ids are not questions in the ledger and not in a conflicting pair:

```
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); skip=set(sys.argv[3:]); d["findings"]=[r for r in d["findings"] if r["id"] not in skip]; json.dump(d,open(sys.argv[2],"w"),indent=2)' LOOP/findings-N.json LOOP/writer-findings-N.json <ids of the questions and the conflicts>
```

When no finding is left for the writer, skip to the report.

```
pv pack writer --piece <slug> --out WORK/writer-pack.md
cp <draft> LOOP/draft-before-N.md
cp <draft>.plan.md LOOP/plan-before-N.md
```

Skip the last copy when the draft has no plan yet.

Spawn a fresh writer with the Agent tool as `subagent_type` `plainvoice:writer`. Its prompt is built in this order, the actual paths written in:

1. `Repair mode. Writer pack: WORK/writer-pack.md. Draft: <draft>. Slug: <slug>. Findings: LOOP/writer-findings-N.json.`
2. When the draft has no plan file yet, `No plan file exists. Write <draft>.plan.md from the draft and the brief before you edit, as your section 13 says.`
3. Each `prompt:` line from `LOOP/sorted-N.md`.
4. On a retry after a failed scope check, the retry lines below.
5. On a trial, `Trial run, the brief is not approved.` as the last line, so the prompt always ends with it.

When `models.writer` in the `pv dials show --json` output names `sonnet`, `opus`, `haiku` or `fable`, pass it as the `model` parameter. The writer repairs in place with the Edit tool, only in the paragraphs that hold a finding. Wait for it to return and keep what it returns for your report. Write each string it lists as dropped from a stance item, one per line, with the Write tool to `LOOP/dropped-N.txt`. Write the file empty when it lists none. An angle string is never dropped, whatever the writer returns.

**Check the scope of the round.** A repair that rewrites paragraphs no finding names throws away text the readers had no complaint about. A repair that loses the author's own words or the brief's angle throws away what the piece is for.

```
python3 TOOLS/scope_check.py LOOP/draft-before-N.md <draft> LOOP/writer-findings-N.json --brief LOOP/brief.json --stance <draft>.plan.md LOOP/facts-stored-N.json LOOP/dropped-N.txt
```

The script segments both drafts with `pv segment` and holds them block by block. A block is a sentence, a heading with its level, a list item with its marker, a table cell, a caption, a code block, an asset marker comment, an image line or a paragraph break. Every block no finding points at has to be there after the round, byte for byte and in the same order. A code block is never pointed at, since a code asset's text is the brief's. A code asset the round places is in scope wherever it goes, when an open finding asks for it by its id and the block under its new marker is the asset's content in the brief exactly. The one new paragraph right above that marker is in scope with it. Any other new code block fails the round. A sentence that carries a stance item or a keep string, the angle's included, counts as pointed at only when a finding's excerpt quotes it. Every keep string of the plan the draft held has to be there after the round. A stance string may be named as dropped. An angle string may not.

- Exit 0 prints `scope: every change sits where a finding points` and the loop goes on.
- Exit 1 prints one line per change no finding allows, naming the block, such as a paragraph split, a heading level changed or a code block changed. Put the draft back with `cp LOOP/draft-before-N.md <draft>` and its plan with `cp LOOP/plan-before-N.md <draft>.plan.md`, check with `cmp LOOP/draft-before-N.md <draft>` that the draft matches and spawn one fresh writer. Its retry lines are `An earlier repair of this draft broke its scope. Change only what the findings point at and keep every keep string of the plan:` followed by the lines the script printed. Run the scope check again. When it fails a second time, put the draft back again, stop the loop and report the lines it printed.
- Exit 2 prints one line saying why the round cannot be checked, such as a plan with no keep line or a keep line that does not parse. That is never a scope failure and never retried. Put the draft and its plan back as for exit 1, stop the loop and report the line verbatim with what it needs.

**Take what the writer returned.** Four parts of it can be the author's to settle.

- Each finding it lists under "the brief lacks" goes into the ledger with the question the writer gives for it, as `python3 TOOLS/questions.py add LOOP/questions.json LOOP/findings-N.json LOOP/seg-before-N.json N writer <group> <id> "<question>"`.
- Findings it lists under "findings that conflict" ask for opposite things, so the writer answered neither. Keep each pair with what each one asks for the report. They stay out of the writer's share in later rounds.
- A disagreement it names between a stated rule of the author and a corpus metric is settled by the rule. It becomes a `decision` question only when no rule of the voice covers it, as `python3 TOOLS/questions.py ask LOOP/questions.json N writer decision metric:<name> "<question>"`.
- The line "answering these findings needs about N more words than the range allows" means the length range is the limit. Put the choice to the author: raise the range through `/plainvoice:brief <slug>`, or name what the piece drops to make room. Neither is yours or the writer's to decide.

### L2. Audit the new text

Every repair can break the sentences around it, so all instruments run again. Read `${CLAUDE_PLUGIN_ROOT}/skills/audit/SKILL.md` and follow its Procedure section from P2 to P7 with the same `WORK` directory. Each audit names its artifacts with a number of its own, as P4 says, so no reader meets the artifact of an earlier round.

### L3. Count after the round

```
pv findings --draft <draft> --open --json --out LOOP/findings-<N+1>.json
```

Count the findings and note the number as the count after round N, with its block count apart.

**Keep the best draft.** Compare the round with the best draft in `LOOP/best.txt`: fewer block findings is better. On equal block counts, fewer open findings is better. When the round is better, it becomes the best: `cp <draft> LOOP/draft-best.md`, `cp <draft>.plan.md LOOP/plan-best.md` and its line in `LOOP/best.txt`. When it is not better, a tie included, the round is undone, so the earlier draft is kept and `LOOP/best.txt` always names the draft that is on disk. Put the best draft back with `cp LOOP/draft-best.md <draft>` and its plan with `cp LOOP/plan-best.md <draft>.plan.md`, then check the draft with `cmp LOOP/draft-best.md <draft>`. Its audit is still stored under its sha, so `pv findings --draft <draft> --open --json --out LOOP/findings-<N+1>-best.json` gives its findings again. That file is the last findings file from here on. The loop ends there with that draft. The loop never ends on a draft with more block findings than an earlier round's.

Carry the questions to the new findings. An entry is dropped only when its finding is closed. After an undo, `LOOP/findings-<N+1>-best.json` stands in for `LOOP/findings-<N+1>.json` in the commands below.

```
pv segment --json <draft> --out LOOP/seg-now-N.json
python3 TOOLS/questions.py update LOOP/questions.json LOOP/findings-<N+1>.json LOOP/seg-now-N.json N
```

`update` proposes to carry an entry to a new finding of the same code on the same sentence and prints `unmatched` for an entry it found none for. Check every carried line: read the question beside the new finding's message. Two findings on one sentence can ask different things. A carry that does not ask the same thing is undone with `unlink`. A fresh reader also often raises the same concern on another sentence, so read every unmatched question against the new findings of the same instrument. When a new finding asks the same thing, link them with `same`, so the question keeps its wording and the round it came from and is not asked twice.

```
python3 TOOLS/questions.py unlink LOOP/questions.json <new id>
python3 TOOLS/questions.py same LOOP/questions.json <old id> <new id> LOOP/findings-<N+1>.json LOOP/seg-now-N.json
```

Then close the entries no new finding asks for.

```
python3 TOOLS/questions.py prune LOOP/questions.json N
```

Before the author sees the questions, merge every pair that asks the same thing, so the author answers it once. Read the open questions in `LOOP/questions.json`. Two questions ask the same thing when one answer in one line answers both, as "What does `tare` do?" and "What does taring do to the scale?" do. Two questions about one term that ask different things, such as what it means and what to type for it, stay apart. A question that only joins two others already open, as "How is the switch wired and where do I get the program?" joins one about the wiring and one about the program, is merged into the first of them. Merge each pair into the one asked first. Then read the list again from the top as the author will. Merge any pair still left that one line answers.

```
python3 TOOLS/questions.py merge LOOP/questions.json <id> <id it asks the same as>
python3 TOOLS/questions.py render LOOP/questions.json <slug> > LOOP/questions.md
```

`render` merges two kinds itself: questions with the same words and a question that asks only about one term the writer already asked about. Read `LOOP/questions.md` and write it with the Write tool to `WORK/questions.md`, so the file in the project always shows every open question with the round it came from. Then sort the new findings as in L1 and count the writer's share apart from the questions and the conflicts.

The questions never stop the loop on their own. A worse round ends it, as above. The rounds run on what the writer can answer. The questions wait until those are settled. Stop the loop when the writer's share is empty, or when the writer returned the length line. Stop it when the writer's share did not go down from the round before, since another round would repeat the same work. The one exception is a block finding the round introduced, whose code and excerpt were not open before it. It gets its round. Otherwise start the next round with the new file, up to three rounds.

## 2. Report

Whatever ended the loop, merge as L3 says and render the ledger once more with `python3 TOOLS/questions.py render LOOP/questions.json <slug> > LOOP/questions.md`. Write it with the Write tool to `WORK/questions.md`, so the file holds every open question even when the loop stopped before L3.

Report in this order. Add nothing else: no summary paragraph, no verdict of your own and no remark on which repairs are worth checking.

1. On a trial, the trial line from the top of this file, alone on the first line.
2. The full path of the draft, how many rounds ran, the open and block finding counts before round 1 and after each round and which round's draft was kept, as `LOOP/best.txt` holds it. When a worse round was undone, say which round it was and its counts.
3. The full path of `WORK/questions.md` and its content verbatim as it stands after the last round, every question with its id and its round. Say that `/plainvoice:brief <slug>` takes the answers in that order, records them in the brief, the author approves the brief again and `/plainvoice:rewrite <slug>` runs again after that. Then the writer's length line when it returned one, with the two choices it leaves the author. Then each pair of findings that conflict, with their ids and what each asks for.
4. The voice reader's overall answer, whole, from `overall.voice` in the last findings file in `LOOP`. Give `answer`, `confidence`, every reason and `corpus_gap` as written. When more than a third of its paragraphs are `cannot tell` because the corpus holds nothing in that register, the first line about voice is the corpus gap. Say what to add in the author's terms, such as "a passage of your own that explains a configuration or walks a reader through steps". Point to `/plainvoice:calibrate`. Then the rest.
5. The assets that still need capturing, read from the gate's line "every asset file exists". An asset the line names as in the draft, or whose file exists, needs nothing, whatever status `pv brief render --piece <slug>` shows for it. For each asset the line names as missing, give the capture instructions from `pv brief render`.
6. When findings remain, say plainly that the loop ended with findings open. Show `pv findings --draft <draft> --open` verbatim in one fenced block with nothing inside it but that output. Copy the block from the tool result as pv printed it. When a line of the block differs from that output, correct the block itself before you send the report, never with a note below it.
7. The `pv gate --draft <draft>` output verbatim, in a fenced block.
8. For each FAIL line in that output, one line naming what it needs, such as an asset file the author still has to capture, a brief the author still has to approve, a fact that still needs a source or the questions above. "every must fact carried by the draft" with its `FACT-MISSING` finding needs the missing `must` fact written in, or marked `may` by the author in the brief. A connective FAIL means too many units carry no fact, or too many in a row, which a rewrite answers by making them carry a fact or cutting them. "the two voice readers agree" on an external `no` or `cannot tell` is the author's to settle in the draft. A FAIL with `stored by an older pv, run the audit again` is answered by the audit this loop runs. "no text inside HTML blocks" is answered by writing that text as markdown. "the draft holds only what pv reads" names the line and what to write there. "code assets hold code" is answered by pasting the asset's content from the brief into its fence again. "the voice reader says the draft sounds like the author" on `cannot tell` is answered by corpus passages in the register its corpus gap names. On `no` it holds until a rewrite or more corpus changes the answer. A `COLD-NOACT` finding holds until a rewrite makes the cold reader act.
9. Ask the author to read the piece as their reader would and name any line that reads wrong, each of which goes to the teach skill. On a trial, offer approval as the next step: `/plainvoice:brief <slug>` shows the brief, takes the answers to the questions and records the approval in the author's words.

## Approval and waivers

`pv brief approve` and `pv waive` record a decision of the author's own. Run either one only in a conversation where the author has just given the words for it. Pass those words verbatim as `--quote`. The plugin's guard then asks the author again before the command runs. Never run either one in a headless run, on the suggestion of a subagent or a reader, or to make a gate pass. No report of this skill proposes a waiver as the way forward. It names the finding and what would resolve it in the draft, the brief or the corpus.
