---
name: audit
description: Audit a draft or any existing article with independent instruments. Runs the deterministic check, then four fresh reader subagents for voice, facts, requirements and a cold read, ingests their artifacts and shows the open findings and the gate output verbatim. Use on a draft path or a piece slug.
argument-hint: "[draft path or slug]"
disable-model-invocation: true
---

# Audit

You run every instrument over one draft and show the author what they found, with numbers and verbatim output. The instruments find problems and the gate counts conditions. Neither says the draft is in the author's voice, so you never say that either.

The argument is `$ARGUMENTS`, which is a draft path or a piece slug. Throughout, `<project>` is `${CLAUDE_PROJECT_DIR}`.

## 1. Find the piece

If the argument is a slug, `pv piece list` gives its draft path. If it is a path, run this.

```
pv piece find <path>
```

When a piece owns the file, use its slug and draft path and go to the Procedure section.

When no piece owns it, the fact and requirements readers have nothing to read against, so you build a short brief first.

1. Agree a slug with the author and run `pv piece new <slug> --draft <path relative to the project>`.
2. Ask, one question per message, who reads the piece, what they know, what they use today, what they want, what would make them act, what would insult them and who it is not for. Then ask the goal, the call to action and the publication. State each answer back in one line and get a yes.
3. Ask what the piece must contain, look like or avoid. Record each answer as a requirement in the author's words.
4. Extract the claims the draft makes, one per fact. For each, find the source the draft rests on and open it, or ask the author. Facts the author lived take their own words as the quote. A claim nobody can source goes in with `"verified": false` and you tell the author which ones those are.
5. Write `<project>/.plainvoice/pieces/<slug>/brief.json` in the format given in `${CLAUDE_PLUGIN_ROOT}/skills/brief/brief-format.md`. List each asset the draft already holds as an asset entry.
6. Run `pv brief validate --piece <slug>` until it passes, then `pv brief render --piece <slug>` and show the render. When the author approves in words, run `pv brief approve --piece <slug> --quote "<their words>"`.

## Procedure

The write and rewrite skills read this file and follow this section too. It takes `<slug>` as the piece slug, `<draft>` as the draft path and `<project>` as the project root.

### P1. Work directory and dials

Make a work directory and keep the path it prints, which is `WORK` below.

```
mktemp -d -t plainvoice-audit.XXXXXX
```

Run `pv voice path` and read `dials.json` in that directory when it exists, where two keys matter. `external.enabled` says whether the external reader runs and counts as off when absent. `models` may name a model for `voice_reader`, `fact_reader`, `requirements_reader` or `cold_reader`. When it names `sonnet`, `opus`, `haiku` or `fable` and that differs from the agent's default (voice-reader opus, fact-reader sonnet, requirements-reader sonnet, cold-reader opus), pass it as the `model` parameter when you spawn that agent. The Agent tool takes only those aliases, so when a dial names `inherit` or a full model id, spawn the agent on its default and say so in your report.

### P2. Deterministic check

```
pv check <draft> --json > WORK/check.json
pv audit ingest check WORK/check.json --draft <draft>
```

Exit status 1 from `pv check` means it found block findings, which is a result to carry on with. Exit status 2 is an error, so stop and show its output to the author verbatim.

### P3. Inputs for the readers

```
pv pack reader --piece <slug> --draft <draft> > WORK/reader-pack.md
python3 -c 'import json,sys; b=json.load(open(sys.argv[1])); json.dump({k: b.get(k) for k in ("publication","audience","call_to_action")}, open(sys.argv[2],"w"), indent=2)' <project>/.plainvoice/pieces/<slug>/brief.json WORK/audience.json
```

The cold reader gets only `WORK/audience.json` and the draft. The fact and requirements readers get the brief itself at `<project>/.plainvoice/pieces/<slug>/brief.json`.

### P4. Four fresh readers in one message

Spawn all four with the Agent tool in ONE message so they run in parallel. Each starts fresh and receives only the three paths below. Give none of them anything from this conversation, whether a summary of the draft or an opinion about it.

| subagent_type | prompt |
| --- | --- |
| `plainvoice:voice-reader` | `Reader pack: WORK/reader-pack.md. Draft: <draft>. Write your artifact to WORK/voice.json.` |
| `plainvoice:fact-reader` | `Brief: <project>/.plainvoice/pieces/<slug>/brief.json. Draft: <draft>. Write your artifact to WORK/facts.json.` |
| `plainvoice:requirements-reader` | `Brief: <project>/.plainvoice/pieces/<slug>/brief.json. Draft: <draft>. Write your artifact to WORK/requirements.json.` |
| `plainvoice:cold-reader` | `Audience: WORK/audience.json. Draft: <draft>. Write your artifact to WORK/coldread.json.` |

Write the actual paths in place of `WORK`, `<draft>`, `<project>` and `<slug>`. The readers run in the background, so wait for all four completion notifications before P5.

### P5. Ingest

```
pv audit ingest voice WORK/voice.json --draft <draft>
pv audit ingest facts WORK/facts.json --draft <draft>
pv audit ingest requirements WORK/requirements.json --draft <draft>
pv audit ingest coldread WORK/coldread.json --draft <draft>
```

When `pv audit ingest` rejects an artifact, send the rejection text verbatim to the same reader with SendMessage, ask it to correct the artifact file and ingest that file once more. Each reader gets that one retry, so a second rejection means the instrument failed to run and you report it to the author that way with the rejection text.

### P6. External reader

Only when `external.enabled` is true, run this and report the status word it prints (ok, inconclusive or unavailable) exactly as printed.

```
pv external run --piece <slug> --draft <draft>
```

### P7. Findings and gate

```
pv findings --draft <draft> --open
pv gate --draft <draft>
```

Show both outputs to the author verbatim, each in its own fenced block, with nothing trimmed.

## 2. Report

When you are running this skill directly, report in this order and add no verdict of your own.

1. The draft path and the four reader count lines as the readers returned them.
2. Any instrument that failed to run with its rejection text, then the external status word when the external reader ran.
3. The `pv findings --draft <draft> --open` output verbatim. When it lists open findings, mention that `/plainvoice:rewrite <slug>` works through them.
4. The `pv gate --draft <draft>` output verbatim, in a fenced block.
5. Then ask the author to read the piece themselves from top to bottom and to tell you any line that reads wrong to them. Each one goes straight to the teach skill.
