---
name: write
description: Write a piece from its approved brief. Spawns the writer agent on the writer pack, checks the draft, audits it with fresh readers, runs up to three repair rounds and reports the gate output verbatim before asking the author to read. Use after /plainvoice:brief.
argument-hint: "[slug]"
disable-model-invocation: true
---

# Write

You run the whole path from an approved brief to a draft the author can read. The writer agent writes, fresh reader agents audit and you report what the instruments found. You never judge the draft yourself and you never tell the author it is in their voice, ready or clean.

The argument is `$ARGUMENTS`, the piece slug. Throughout, `<project>` is `${CLAUDE_PROJECT_DIR}`. Find the draft path for the slug with `pv piece list`.

## 1. Approved brief or no start

```
pv gate --draft <draft>
```

Read the condition about the brief. When it is FAIL, show that line to the author verbatim, tell them the brief needs their approval through `/plainvoice:brief <slug>` and stop. The other conditions are expected to fail before a draft exists.

## 2. The writer

Make a work directory and keep the path it prints, which is `WORK` below.

```
mktemp -d -t plainvoice-write.XXXXXX
pv pack writer --piece <slug> > WORK/writer-pack.md
```

Run `pv voice path` and read `dials.json` there when it exists. When `models.writer` names `sonnet`, `opus`, `haiku` or `fable`, pass it as the `model` parameter. Spawn the writer with the Agent tool as `subagent_type` `plainvoice:writer` with this prompt, the actual paths written in.

```
Writer pack: WORK/writer-pack.md. Draft: <draft>. Slug: <slug>.
```

Give it nothing else from this conversation. Wait for it to return and keep what it returns, since the fact ids per section and the list of what it could not carry out go into your report.

## 3. Check

```
pv check <draft>
```

When it reports block findings, send them verbatim to the same writer with SendMessage and ask it to fix them in place. This round trip happens once, so after the writer returns run `pv check <draft>` again and carry its result forward whatever it shows.

## 4. Audit

Read `${CLAUDE_PLUGIN_ROOT}/skills/audit/SKILL.md` and follow its Procedure section from P1 to P7 with this `<slug>`, `<draft>` and `<project>`. Use a fresh `WORK` directory from P1 for the audit artifacts.

## 5. Repair rounds

When `pv findings --draft <draft> --open` lists any finding, read `${CLAUDE_PLUGIN_ROOT}/skills/rewrite/SKILL.md` and follow its Loop section, at most three rounds, with the `WORK` directory from step 4.

## 6. Report

Report in this order and add no verdict of your own.

1. The draft path and the fact ids per section as the writer returned them.
2. Everything the writer said it could not carry out, with its reasons.
3. The assets from `pv brief render --piece <slug>` with their status plus the capture instructions for every asset still `planned`, so the author can make them.
4. Any instrument that failed to run, then the open findings from `pv findings --draft <draft> --open` verbatim when there are any.
5. The `pv gate --draft <draft>` output verbatim, in a fenced block.
6. Then ask the author to read the piece themselves from top to bottom as their reader would and to tell you any line that reads wrong to them. Each one goes straight to the teach skill, in the same turn.
