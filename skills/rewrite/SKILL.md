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

`WORK` holds the packs, artifacts and finding files, which pv writes through shell redirects. The plainvoice hooks refuse a shell write inside `.plainvoice/`, so `WORK` stays where P1 creates it. A copy out of `.plainvoice/` with `cp` is allowed. So is a script run on files in `WORK`. A script run with a `.plainvoice/` path among its arguments is refused, which is why the loop copies what it reads into `WORK` first. What the author reads goes in the project instead. Get the time with `date -u +%Y%m%dT%H%M%SZ` and write those files with the Write tool to `ASK`, which is `<project root>/.plainvoice/work/<slug>-<time>/`. The Write tool creates the directory. Every path you name to the author is the full path.

`TOOLS` below is `${CLAUDE_PLUGIN_ROOT}/skills/rewrite`, which holds the three scripts the loop runs.

## Loop

The write skill reads this file and follows this section too. It takes `<slug>`, `<draft>` and the `WORK` directory from the audit Procedure. Run at most three rounds, numbering them N = 1, 2, 3.

### L0. Before the first round

```
pv findings --draft <draft> --open --json > WORK/findings-1.json
pv brief show --piece <slug>
pv brief path --piece <slug>
pv audit status --draft <draft>
```

Count the findings in it and note the number as the count before round 1. When it is zero, the loop has nothing to repair, so go straight to the report.

Copy the brief into `WORK` with `cp <the path pv brief path printed> WORK/brief.json` and create an empty `WORK/named.txt` with `touch`, which the sort reads every round.

Hold each requirement against the brief's `person`, which is the person the piece narrates in. Hold it also against the structure requirement for how steps address the reader. A requirement worded for reference prose, such as "each variable is explained by what the reader gets", never turns the narration impersonal. When a requirement and the person pull apart, note the conflict for the report and add a line to every writer prompt that settles it, as in `Q5 is met in the narrating person: the author says what they put in each variable and what they get. The steps stay imperatives to the reader as Q7 says.`

### L1. Sort the findings, then hand the writer its share

The writer may use only the brief. A finding that asks for material the brief does not hold ends a round where the last one ended, so sort before the writer sees anything. The sort is a procedure with a written record, never a judgment from memory. Run it again every round, because each audit gives its findings new ids.

**Find the facts that could answer each finding.** Take every finding in `WORK/findings-N.json` whose instrument is `coldread` or `requirements`, `COLD-NOACT` among them, apart from the ids already in the question ledger. For each one, name the key nouns of what its message asks for, the things the reader wants to know about, such as `credentials file; file shape` or `license`. Write them with the Write tool to `WORK/nouns-N.txt`, one line per finding.

```
coldread:cr009 | credentials file; file shape
coldread:cr013 | license
```

Copy the stored facts artifact of the current draft, whose sha12 ends the first line of `pv audit status --draft <draft>`, then run the lookup.

```
cp <project root>/.plainvoice/pieces/<slug>/audits/<sha12>/facts.json WORK/facts-stored-N.json
pv segment --json <draft> > WORK/seg-before-N.json
python3 TOOLS/fact_lookup.py WORK/brief.json WORK/facts-stored-N.json WORK/nouns-N.txt WORK/named.txt > WORK/sort-N.md
```

`WORK/sort-N.md` lists for each finding every fact and stance item whose claim or quote holds its key nouns, `must` or `may`, with whether the draft carries it and the round it was named in. Its last line per finding is the sort.

- `sort: writer` means some fact on its list was not yet named to the writer for it. The finding goes to the writer. Add a line to the writer prompt for it that names the facts, as in `F24 and F41 may answer coldread:cr009. F41 is left out of the draft.` Append one line per named fact to `WORK/named.txt` as `F41 | N | coldread:cr009`.
- `sort: author` means no fact matches, or every fact that matches was named to the writer in an earlier round and the reader still asks. The finding becomes a question for the author.

Every finding of the other instruments goes to the writer too, apart from the pairs the writer listed under "findings that conflict" in an earlier round.

**Record the questions.** For each `sort: author` finding decide what the author has to supply: a fact only they know (`fact`), a decision only they can make (`decision`) or a source to point to (`source`). Write the question so the author can answer it in one line and add it to the ledger.

```
python3 TOOLS/questions.py add WORK/questions.json WORK/findings-N.json WORK/seg-before-N.json N sort fact coldread:cr002 "Has the check ever caught a broken file before it shipped? Name one case."
```

The ledger keeps every question across rounds. It holds one question per finding and never folds two findings into one question.

**Hand the writer its share.** Write it to `WORK/writer-findings-N.json`, keeping only the rows whose ids are not questions in the ledger and not in a conflicting pair:

```
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); skip=set(sys.argv[3:]); d["findings"]=[r for r in d["findings"] if r["id"] not in skip]; json.dump(d,open(sys.argv[2],"w"),indent=2)' WORK/findings-N.json WORK/writer-findings-N.json <ids of the questions and the conflicts>
```

When no finding is left for the writer, skip to the report.

```
pv pack writer --piece <slug> > WORK/writer-pack.md
cp <draft> WORK/draft-before-N.md
```

Spawn a fresh writer with the Agent tool as `subagent_type` `plainvoice:writer` with this prompt, the actual paths written in, followed by the person line from L0 and the fact lines from the sort.

```
Repair mode. Writer pack: WORK/writer-pack.md. Draft: <draft>. Slug: <slug>. Findings: WORK/writer-findings-N.json.
```

When `models.writer` in the `pv dials show --json` output names `sonnet`, `opus`, `haiku` or `fable`, pass it as the `model` parameter. The writer repairs in place with the Edit tool, only in the paragraphs that hold a finding. Wait for it to return and keep what it returns for your report.

**Check the scope of the round.** A repair that rewrites paragraphs no finding names throws away text the readers had no complaint about.

```
pv segment --json <draft> > WORK/seg-after-N.json
python3 TOOLS/scope_check.py WORK/seg-before-N.json WORK/seg-after-N.json WORK/writer-findings-N.json
```

It exits 0 when every changed paragraph holds a finding. When it exits 1 it prints each paragraph the round touched without one. Then put the draft back with `cp WORK/draft-before-N.md <draft>`, check with `cmp` that it matches and spawn one fresh writer with the same prompt plus the line `An earlier repair of this draft changed paragraphs that hold no finding. Change only the paragraphs that hold a finding:` followed by the lines the script printed. Run the scope check again. When it fails a second time, put the draft back again, stop the loop and report the paragraphs it printed.

**Take what the writer returned.** Three parts of it are the author's to settle.

- Each finding it lists under "the brief lacks" goes into the ledger with the question the writer gives for it, as `python3 TOOLS/questions.py add WORK/questions.json WORK/findings-N.json WORK/seg-before-N.json N writer <group> <id> "<question>"`.
- Findings it lists under "findings that conflict" ask for opposite things, so the writer answered neither. Keep each pair with what each one asks for the report. They stay out of the writer's share in later rounds.
- The line "answering these findings needs about N more words than the range allows" means the length range is the limit. Put the choice to the author: raise the range through `/plainvoice:brief <slug>`, or name what the piece drops to make room. Neither is yours or the writer's to decide.

### L2. Audit the new text

Every repair can break the sentences around it, so all instruments run again. Read `${CLAUDE_PLUGIN_ROOT}/skills/audit/SKILL.md` and follow its Procedure section from P2 to P7 with the same `WORK` directory, overwriting the artifacts of the round before.

### L3. Count after the round

```
pv findings --draft <draft> --open --json > WORK/findings-<N+1>.json
```

Count the findings and note the number as the count after round N. Carry the questions to the new findings. An entry is dropped only when its finding is closed.

```
pv segment --json <draft> > WORK/seg-now.json
python3 TOOLS/questions.py update WORK/questions.json WORK/findings-<N+1>.json WORK/seg-now.json N
```

`update` proposes to carry an entry to a new finding of the same code on the same sentence and prints `unmatched` for an entry it found none for. Check every carried line: read the question beside the new finding's message. Two findings on one sentence can ask different things. A carry that does not ask the same thing is undone with `unlink`. A fresh reader also often raises the same concern on another sentence, so read every unmatched question against the new findings of the same instrument. When a new finding asks the same thing, link them with `same`, so the question keeps its wording and the round it came from and is not asked twice.

```
python3 TOOLS/questions.py unlink WORK/questions.json <new id>
python3 TOOLS/questions.py same WORK/questions.json <old id> <new id> WORK/findings-<N+1>.json WORK/seg-now.json
```

Then close the entries no new finding asks for and render the file.

```
python3 TOOLS/questions.py prune WORK/questions.json N
python3 TOOLS/questions.py render WORK/questions.json <slug> > WORK/questions.md
```

Read `WORK/questions.md` and write it with the Write tool to `ASK/questions.md`, so the file in the project always shows every open question with the round it came from. Then sort the new findings as in L1 and count the writer's share apart from the questions and the conflicts.

The questions never stop the loop on their own. The rounds run on what the writer can answer. The questions wait until those are settled. Stop the loop when the writer's share is empty, or when the writer returned the length line. Stop it when the writer's share did not go down from the round before, since another round would repeat the same work. The one exception is a block finding the round introduced, whose code and excerpt were not open before it. It gets its round. Otherwise start the next round with the new file, up to three rounds.

## 2. Report

Whatever ended the loop, render the ledger once more with `python3 TOOLS/questions.py render WORK/questions.json <slug> > WORK/questions.md` and write it with the Write tool to `ASK/questions.md`, so the file holds every open question even when the loop stopped before L3.

Report in this order. Add nothing else: no summary paragraph, no verdict of your own and no remark on which repairs are worth checking.

1. On a trial, the trial line from the top of this file, alone on the first line.
2. The full path of the draft, how many rounds ran and the open finding count before round 1 and after each round.
3. The full path of `ASK/questions.md` and its content verbatim as it stands after the last round, every question with its id and its round. Say that `/plainvoice:brief <slug>` takes the answers in that order, records them in the brief, the author approves the brief again and `/plainvoice:rewrite <slug>` runs again after that. Then the writer's length line when it returned one, with the two choices it leaves the author. Then each pair of findings that conflict, with their ids and what each asks for. Then the person conflict from L0 when there was one.
4. The voice reader's overall answer, whole, read from the stored voice artifact. Its path is `<project root>/.plainvoice/pieces/<slug>/audits/<sha12>/voice.json`, where `<sha12>` is the draft sha on the first line of `pv audit status --draft <draft>`. Read it with the Read tool and give `answer`, `confidence`, every reason and `corpus_gap` as written, since `pv findings` and `pv gate` cut them short. When more than a third of its paragraphs are `cannot tell` because the corpus holds nothing in that register, the first line about voice is the corpus gap. Say what to add in the author's terms, such as "a passage of your own that explains a configuration or walks a reader through steps". Point to `/plainvoice:calibrate`. Then the rest.
5. The assets from `pv brief render --piece <slug>` with their status plus the capture instructions for every asset still `planned`.
6. When findings remain, say plainly that the loop ended with findings open. Show `pv findings --draft <draft> --open` verbatim in one fenced block with nothing inside it but that output. Below the block, for every line it cut short with ` ...`, give the finding's id with its whole message and excerpt from the last findings file, matched by `id`.
7. The `pv gate --draft <draft>` output verbatim, in a fenced block.
8. For each FAIL line in that output, one line naming what it needs, such as an asset file the author still has to capture, a brief the author still has to approve, a fact that still needs a source or the questions above. "every must fact carried by the draft" with its `FACT-MISSING` finding needs the missing `must` fact written in, or marked `may` by the author in the brief. A connective FAIL means too many units carry no fact, or too many in a row, which a rewrite answers by making them carry a fact or cutting them. "the two voice readers agree" on an external `no` or `cannot tell` is the author's to settle in the draft or to waive as `external:disagree`. A FAIL with `stored by an older pv, run the audit again` is answered by the audit this loop runs. "no text inside HTML blocks" is answered by writing that text as markdown. "the voice reader says the draft sounds like the author" on `cannot tell` is the author's to waive as `voice:overall`. On `no` it holds until a rewrite or more corpus changes the answer. A `COLD-NOACT` finding holds until a rewrite makes the cold reader act. Say which waivers are open to the author, as the audit Procedure's step P7 lists them.
9. Ask the author to read the piece as their reader would and name any line that reads wrong, each of which goes to the teach skill. On a trial, offer approval as the next step: `/plainvoice:brief <slug>` shows the brief, takes the answers to the questions and records the approval in the author's words.
