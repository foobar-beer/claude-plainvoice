---
name: rewrite
description: Repair a draft until no finding is open or three rounds have passed. Each round hands the open findings to the writer agent in repair mode, then re-runs every audit instrument on the new text. Runs an audit first when the current one is stale. Use on a draft path or a piece slug.
argument-hint: "[draft path or slug]"
disable-model-invocation: true
---

# Rewrite

You run the repair loop on one draft. The writer repairs, fresh readers audit the result and the gate counts what is left. No step of the loop judges the voice, since that judgment belongs to the author when they read the result.

The argument is `$ARGUMENTS`, which is a draft path or a piece slug. Resolve the slug and the draft path with `pv piece list`, or with `pv piece find <path>` when you were given a path. A draft that no piece owns has no brief to repair against, so send the author to `/plainvoice:audit <path>` first and stop.

Show the author the first line of `pv brief validate --piece <slug>`, the approval state. Unless it reads `approval: approved`, ask whether to approve first through `/plainvoice:brief <slug>` or run a trial, in which case every writer prompt below ends with `Trial run, the brief is not approved.`

A brief that fails validation stops everything. `pv brief validate` then ends with `invalid` and every other pv command for the piece exits 1 with `pv: the brief of piece <slug> does not pass validation, so pv reads nothing from it`, followed by the errors. When you see either, stop. Show the author those lines verbatim in a fenced block and send them to `/plainvoice:brief <slug>` to fix the brief. No instrument, pack or gate runs until it passes.

## 1. Make sure the audit is current

```
pv audit status --draft <draft>
```

It prints one line per instrument with its name, the state of its artifact for the current draft sha and its open block and warn counts. The state is `present`, `missing` or a reason the artifact no longer counts, such as `stale, stored by an older pv, run the audit again`. The external line reads `not required, external.enabled is false` when the external reader is off. When any of voice, facts, requirements or coldread shows anything but `present`, the audit is stale, so read `${CLAUDE_PLUGIN_ROOT}/skills/audit/SKILL.md` and follow its Procedure section from P1 to P7 with this `<slug>` and `<draft>`. When the audit is current, follow only its step P1, which gives you the `WORK` directory and the dials the loop needs.

## Loop

The write skill reads this file and follows this section too. It takes `<slug>`, `<draft>` and the `WORK` directory from the audit Procedure. Run at most three rounds, numbering them N = 1, 2, 3.

### L0. Count before the first round

```
pv findings --draft <draft> --open --json > WORK/findings-1.json
```

Count the findings in it and note the number as the count before round 1. When it is zero, the loop has nothing to repair, so go straight to the report.

### L1. Hand the open findings to the writer

```
pv pack writer --piece <slug> > WORK/writer-pack.md
```

Spawn a fresh writer with the Agent tool as `subagent_type` `plainvoice:writer` with this prompt, the actual paths written in.

```
Repair mode. Writer pack: WORK/writer-pack.md. Draft: <draft>. Slug: <slug>. Findings: WORK/findings-N.json.
```

When `models.writer` in the `pv dials show --json` output names `sonnet`, `opus`, `haiku` or `fable`, pass it as the `model` parameter. The writer repairs in place paragraph by paragraph, re-reading each changed paragraph whole. Wait for it to return and keep what it returns for your report.

### L2. Audit the new text

Every repair can break the sentences around it, so all instruments run again. Read `${CLAUDE_PLUGIN_ROOT}/skills/audit/SKILL.md` and follow its Procedure section from P2 to P7 with the same `WORK` directory, overwriting the artifacts of the round before.

### L3. Count after the round

```
pv findings --draft <draft> --open --json > WORK/findings-<N+1>.json
```

Count the findings and note the number as the count after round N. Stop the loop when it is zero. Stop it also when it did not go down from the count before the round, since another round would repeat the same work. Otherwise start the next round with that file, up to three rounds.

## 2. Report

Report in this order and add no verdict of your own.

1. The draft path, how many rounds ran and the open finding count before round 1 and after each round.
2. The assets from `pv brief render --piece <slug>` with their status plus the capture instructions for every asset still `planned`.
3. When findings remain, say plainly that the loop ended with findings open and show `pv findings --draft <draft> --open` verbatim.
4. The `pv gate --draft <draft>` output verbatim, in a fenced block.
5. For each FAIL line in that output, one line naming it as a condition this loop cannot repair and what it needs, such as an asset file the author still has to capture, a brief the author still has to approve, a fact that still needs a source or findings the author has to direct after three rounds. "every must fact carried by the draft" with its `FACT-MISSING` finding needs the missing `must` fact written in, or marked `may` by the author in the brief. A connective FAIL means too many units carry no fact, or too many in a row, which a rewrite answers by making them carry a fact or cutting them. "the two voice readers agree" on an external `no` or `cannot tell` is the author's to settle in the draft or to waive as `external:disagree`. A FAIL with `stored by an older pv, run the audit again` is answered by the audit this loop runs. "no text inside HTML blocks" is answered by writing that text as markdown. "the voice reader says the draft sounds like the author" on `cannot tell` is the author's to waive as `voice:overall`. On `no` it holds until a rewrite or more corpus changes the answer. A `COLD-NOACT` finding holds until a rewrite makes the cold reader act. Say which waivers are open to the author, as the audit Procedure's step P7 lists them.
6. Ask the author to read the piece as their reader would and name any line that reads wrong, each of which goes to the teach skill.
