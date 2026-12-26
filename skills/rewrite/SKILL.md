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

Show the author the first line of `pv brief validate --piece <slug>`, the approval state. Unless it reads `approval: approved`, there are two cases.

- The author is in the conversation. Ask whether to approve first through `/plainvoice:brief <slug>` or run a trial.
- The author is not in the conversation, because another agent asked for the run or it runs headless and no one will answer. Never stop on a question nobody can answer. Run it as a trial and make this the first line of your report: `The brief of <slug> is not approved, so this ran as a trial and no gate can pass.`

In a trial every writer prompt below ends with `Trial run, the brief is not approved.`

## 1. Make sure the audit is current

```
pv audit status --draft <draft>
```

It prints one line per instrument with its name, the state of its artifact for the current draft sha and its open block and warn counts. Its first line ends with the draft sha. The state is `present`, `missing` or a reason the artifact no longer counts, such as `stale, stored by an older pv, run the audit again`. The external line reads `not required, external.enabled is false` when the external reader is off. When any of voice, facts, requirements or coldread shows anything but `present`, the audit is stale, so read `${CLAUDE_PLUGIN_ROOT}/skills/audit/SKILL.md` and follow its Procedure section from P1 to P7 with this `<slug>` and `<draft>`. When the audit is current, follow only its step P1, which gives you the `WORK` directory and the dials the loop needs.

`WORK` holds the packs, artifacts and finding files, which pv writes through shell redirects. The plainvoice hooks refuse a shell write inside `.plainvoice/`, so `WORK` stays where P1 creates it. What the author reads goes in the project instead. Get the time with `date -u +%Y%m%dT%H%M%SZ` and write those files with the Write tool to `ASK`, which is `<project root>/.plainvoice/work/<slug>-<time>/`. The Write tool creates the directory. Every path you name to the author is the full path.

## Loop

The write skill reads this file and follows this section too. It takes `<slug>`, `<draft>` and the `WORK` directory from the audit Procedure. Run at most three rounds, numbering them N = 1, 2, 3.

### L0. Before the first round

```
pv findings --draft <draft> --open --json > WORK/findings-1.json
pv brief show --piece <slug>
```

Count the findings in it and note the number as the count before round 1. When it is zero, the loop has nothing to repair, so go straight to the report.

Hold each requirement against the brief's `person`. A requirement worded for the reader or for reference prose, such as "each variable is explained by what the reader gets", still has to be met in the person the brief sets. When `person` is `first`, note the conflict for the report. Add a line to every writer prompt that settles it, as in `Person first governs Q5: explain each variable as what the author puts there and what he gets.`

### L1. Sort the findings, then hand the writer its share

The writer may use only the brief. A finding that asks for material the brief does not hold ends a round where the last one ended, so sort before the writer sees anything. Sort again every round, because each audit gives its findings new ids.

Read each finding in `WORK/findings-N.json` whose instrument is `coldread` or `requirements`, `COLD-NOACT` among them. Ask whether any fact of the brief, `must` or `may`, any stance item or any requirement answers what the message asks.

- When one does, the finding goes to the writer. When that fact is one the draft left out, such as a `may` fact dropped for length, add a line to the writer prompt that names it: `F23 answers coldread:cr010 and was left out.`
- When none does, it is a question for the author. Note what the author has to supply: a fact only they know, a decision only they can make or a source to point to.

Every other finding goes to the writer too. Write the writer's share to `WORK/writer-findings-N.json`, keeping only the rows whose ids are not questions:

```
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); skip=set(sys.argv[3:]); d["findings"]=[r for r in d["findings"] if r["id"] not in skip]; json.dump(d,open(sys.argv[2],"w"),indent=2)' WORK/findings-N.json WORK/writer-findings-N.json <ids of the questions>
```

Write the questions with the Write tool to `ASK/questions.md`, replacing the file of the round before. Group them by what the author supplies, in this shape, numbered straight through so the brief skill can take the answers in the same order.

```
# Questions for the author, piece <slug>

Answer each in one line. /plainvoice:brief <slug> takes the answers in this order.

## Facts only you can give
1. coldread:cr002. Has the check ever caught a broken file before it shipped? Name one case.

## Decisions
2. coldread:cr006. Does the piece cover the old file format, or only the current one?

## Sources to point to
3. requirements:q004. Which page documents the limit on file size?
```

Every finding gets its own numbered question with its id. Never fold two findings into one question. Write each question so the author can answer it in one line.

When no finding is left for the writer, skip to the report.

```
pv pack writer --piece <slug> > WORK/writer-pack.md
```

Spawn a fresh writer with the Agent tool as `subagent_type` `plainvoice:writer` with this prompt, the actual paths written in, followed by the person line from L0 and the left-out fact lines when there are any.

```
Repair mode. Writer pack: WORK/writer-pack.md. Draft: <draft>. Slug: <slug>. Findings: WORK/writer-findings-N.json.
```

When `models.writer` in the `pv dials show --json` output names `sonnet`, `opus`, `haiku` or `fable`, pass it as the `model` parameter. The writer repairs in place paragraph by paragraph, re-reading each changed paragraph whole. Wait for it to return and keep what it returns for your report. Three parts of what it returns are the author's to settle.

- A finding it lists under "the brief lacks" becomes a question in `ASK/questions.md`, with the question the writer gives for it.
- Findings it lists under "findings that conflict" ask for opposite things, so the writer answered neither. Keep each pair with what each one asks for the report. They stay out of the writer's share in later rounds.
- The line "answering these findings needs about N more words than the range allows" means the length range is the limit. Put the choice to the author: raise the range through `/plainvoice:brief <slug>`, or name what the piece drops to make room. Neither is yours or the writer's to decide.

### L2. Audit the new text

Every repair can break the sentences around it, so all instruments run again. Read `${CLAUDE_PLUGIN_ROOT}/skills/audit/SKILL.md` and follow its Procedure section from P2 to P7 with the same `WORK` directory, overwriting the artifacts of the round before.

### L3. Count after the round

```
pv findings --draft <draft> --open --json > WORK/findings-<N+1>.json
```

Count the findings and note the number as the count after round N. Then sort them as in L1 and count the writer's share apart from the questions and the conflicts.

The questions never stop the loop on their own. The rounds run on what the writer can answer. The questions wait until those are settled. Stop the loop when the writer's share is empty, or when the writer returned the length line. Stop it when the writer's share did not go down from the round before, since another round would repeat the same work. The one exception is a block finding the round introduced, whose code and excerpt were not open before it. It gets its round. Otherwise start the next round with the new file, up to three rounds.

## 2. Report

Report in this order. Add nothing else: no summary paragraph, no verdict of your own and no remark on which repairs are worth checking.

1. When the run was a trial with no author present, the trial line from the top of this file.
2. The full path of the draft, how many rounds ran and the open finding count before round 1 and after each round.
3. The full path of `ASK/questions.md` and its content verbatim, every question with its id. Say that `/plainvoice:brief <slug>` takes the answers in that order, records them in the brief, the author approves the brief again and `/plainvoice:rewrite <slug>` runs again after that. Then the writer's length line when it returned one, with the two choices it leaves the author. Then each pair of findings that conflict, with their ids and what each asks for. Then the person conflict from L0 when there was one.
4. The voice reader's overall answer, whole, read from the stored voice artifact. Its path is `<project root>/.plainvoice/pieces/<slug>/audits/<sha12>/voice.json`, where `<sha12>` is the draft sha on the first line of `pv audit status --draft <draft>`. Read it with the Read tool and give `answer`, `confidence`, every reason and `corpus_gap` as written, since `pv findings` and `pv gate` cut them short. When more than a third of its paragraphs are `cannot tell` because the corpus holds nothing in that register, the first line about voice is the corpus gap. Say what to add in the author's terms, such as "a passage of your own that explains a configuration or walks a reader through steps". Point to `/plainvoice:calibrate`. Then the rest.
5. The assets from `pv brief render --piece <slug>` with their status plus the capture instructions for every asset still `planned`.
6. When findings remain, say plainly that the loop ended with findings open. Show `pv findings --draft <draft> --open` verbatim, with the whole message and excerpt from the last findings file under every line it cut short with ` ...`, matched by `id`.
7. The `pv gate --draft <draft>` output verbatim, in a fenced block.
8. For each FAIL line in that output, one line naming what it needs, such as an asset file the author still has to capture, a brief the author still has to approve, a fact that still needs a source or the questions above. "every must fact carried by the draft" with its `FACT-MISSING` finding needs the missing `must` fact written in, or marked `may` by the author in the brief. A connective FAIL means too many units carry no fact, or too many in a row, which a rewrite answers by making them carry a fact or cutting them. "the two voice readers agree" on an external `no` or `cannot tell` is the author's to settle in the draft or to waive as `external:disagree`. A FAIL with `stored by an older pv, run the audit again` is answered by the audit this loop runs. "no text inside HTML blocks" is answered by writing that text as markdown. "the voice reader says the draft sounds like the author" on `cannot tell` is the author's to waive as `voice:overall`. On `no` it holds until a rewrite or more corpus changes the answer. A `COLD-NOACT` finding holds until a rewrite makes the cold reader act. Say which waivers are open to the author, as the audit Procedure's step P7 lists them.
9. Ask the author to read the piece as their reader would and name any line that reads wrong, each of which goes to the teach skill.
