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

Show the author the line of `pv brief validate` that starts with `approval`, which is the approval state of the brief, before anything else. <!-- shape pending: pv brief show --piece <slug> --> When it reads anything other than `approval: approved`, tell the author the brief needs their approval through `/plainvoice:brief <slug>` and stop, since the writer refuses a brief that is not approved. The one way past this is the author asking in their own words for a trial run on the unapproved brief. Then every writer prompt below ends with `Trial run, the brief is not approved.` and you say in the report that the draft comes from an unapproved brief.

When `test -s` succeeds, the draft file already holds text and this skill will not write over it. Tell the author so and offer two ways on, `/plainvoice:rewrite <slug>` to repair the text that is there or `/plainvoice:brief <new slug>` to start a new piece. Then stop.

## 2. The writer

Read `${CLAUDE_PLUGIN_ROOT}/skills/audit/SKILL.md` and follow its step P1 with this `<slug>` and `<draft>`, which gives you the `WORK` directory and the dials. Then build the writer pack.

```
pv pack writer --piece <slug> > WORK/writer-pack.md
```

When `models.writer` in the dials names `sonnet`, `opus`, `haiku` or `fable`, pass it as the `model` parameter. Spawn the writer with the Agent tool as `subagent_type` `plainvoice:writer` with this prompt, the actual paths written in.

```
Writer pack: WORK/writer-pack.md. Draft: <draft>. Slug: <slug>.
```

Give it nothing else from this conversation. Wait for it to return and keep what it returns, since the five corpus sentences, the fact ids per section and the list of what it could not carry out go into your report.

## 3. Check

```
pv check <draft> --json > WORK/check-write.json
```

When it reports block findings, spawn a fresh writer in repair mode on them, once, with this prompt.

```
Repair mode. Writer pack: WORK/writer-pack.md. Draft: <draft>. Slug: <slug>. Findings: WORK/check-write.json.
```

After it returns, run `pv check <draft>` again and carry its result forward whatever it shows.

## 4. Audit

Follow the audit Procedure from P2 to P7 in the same file with this `<slug>`, `<draft>` and `WORK`.

## 5. Repair rounds

When `pv findings --draft <draft> --open` lists any finding, read `${CLAUDE_PLUGIN_ROOT}/skills/rewrite/SKILL.md` and follow its Loop section, at most three rounds, with the same `WORK` directory.

## 6. Report

Report in this order and add no verdict of your own.

1. The draft path and the five corpus sentences with their joiners as the writer returned them.
2. The fact ids per section and everything the writer said it could not carry out, with its reasons, such as a `may` fact dropped for the priority or a register the corpus does not cover.
3. The assets from `pv brief render --piece <slug>` with their status plus the capture instructions for every asset still `planned`, so the author can make them.
4. Any instrument that failed to run, then the open findings from `pv findings --draft <draft> --open` verbatim when there are any.
5. The `pv gate --draft <draft>` output verbatim, in a fenced block, with each FAIL line named as the rewrite Loop's report names it.
6. Then ask the author to read the piece themselves from top to bottom as their reader would and to tell you any line that reads wrong to them. Each one goes straight to the teach skill, in the same turn.
