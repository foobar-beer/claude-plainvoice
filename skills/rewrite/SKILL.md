---
name: rewrite
description: Repair a draft until no finding is open or three rounds have passed. Each round hands the open findings to the writer agent in repair mode, then re-runs every audit instrument on the new text. Runs an audit first when the current one is stale. Use on a draft path or a piece slug.
argument-hint: "[draft path or slug]"
disable-model-invocation: true
---

# Rewrite

You run the repair loop on one draft. The writer repairs, fresh readers audit the result and the gate counts what is left. No step of the loop judges the voice, since that judgment belongs to the author when they read the result.

The argument is `$ARGUMENTS`, which is a draft path or a piece slug. Throughout, `<project>` is `${CLAUDE_PROJECT_DIR}`. Resolve the slug and the draft path with `pv piece list`, or with `pv piece find <path>` when you were given a path. A draft that no piece owns has no brief to repair against, so send the author to `/plainvoice:audit <path>` first and stop.

## 1. Make sure the audit is current

```
pv audit status --draft <draft>
```

When any of the voice, facts, requirements or coldread artifacts is missing for the current draft sha, the audit is stale. Read `${CLAUDE_PLUGIN_ROOT}/skills/audit/SKILL.md` and follow its Procedure section from P1 to P7 with this `<slug>`, `<draft>` and `<project>`. When the audit is current, follow only its step P1, which gives you the `WORK` directory and the dials the loop needs.

## Loop

The write skill reads this file and follows this section too. It takes `<slug>`, `<draft>`, `<project>` and the `WORK` directory from the audit Procedure. Run at most three rounds, numbering them N = 1, 2, 3.

### L1. Hand the open findings to the writer

```
pv findings --draft <draft> --open --json > WORK/findings-N.json
pv pack writer --piece <slug> > WORK/writer-pack.md
```

Note how many findings are open. Spawn the writer with the Agent tool as `subagent_type` `plainvoice:writer` with this prompt, the actual paths written in.

```
Repair mode. Writer pack: WORK/writer-pack.md. Draft: <draft>. Slug: <slug>. Findings: WORK/findings-N.json.
```

When `models.writer` in the voice's `dials.json` names `sonnet`, `opus`, `haiku` or `fable`, pass it as the `model` parameter. The writer repairs in place paragraph by paragraph, re-reading each changed paragraph whole. Wait for it to return and keep what it returns for your report.

### L2. Audit the new text

Every repair can break the sentences around it, so all instruments run again. Read `${CLAUDE_PLUGIN_ROOT}/skills/audit/SKILL.md` and follow its Procedure section from P2 to P7 with the same `WORK` directory, overwriting the artifacts of the round before.

### L3. Decide whether to go on

Stop the loop when `pv gate --draft <draft>` exits 0. Stop it also when the round fixed nothing, which means the number of open findings in `pv findings --draft <draft> --open` did not go down from the count you noted in L1. Otherwise start the next round, up to three.

## 2. Report

Report in this order and add no verdict of your own.

1. The draft path and how many rounds ran, with the open finding count before and after each round.
2. The assets from `pv brief render --piece <slug>` with their status plus the capture instructions for every asset still `planned`.
3. When findings remain after the last round, say plainly that the loop ended with findings open and show `pv findings --draft <draft> --open` verbatim.
4. The `pv gate --draft <draft>` output verbatim, in a fenced block.
5. Then ask the author to read the piece themselves from top to bottom and to tell you any line that reads wrong to them. Each one goes straight to the teach skill.
