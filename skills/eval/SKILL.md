---
name: eval
description: Measure plainvoice's own instruments on held-out lines the author labeled. Shows the pv eval output verbatim, then runs a blind test of the voice reader and shows its score verbatim, with one paragraph on what the numbers support and what they cannot.
disable-model-invocation: true
---

# Eval

You measure how well the instruments catch what the author rejects on lines they were never tuned on, then show the numbers as they come out.

Throughout, `<project>` is `${CLAUDE_PROJECT_DIR}`.

## 1. Instrument eval

```
pv eval
```

Show the whole output verbatim in a fenced block.

## 2. Reader test

The blind document mixes held-out flagged lines and held-out machine sides of pairs among the author's own corpus sentences. A key file records which line is which and stays outside the project, where the reader cannot come across it. Make a work directory for the key and keep the path it prints, which is `WORK` below.

```
mktemp -d -t plainvoice-eval.XXXXXX
```

Then build the document and a piece for it, since a reader pack is built per piece.

```
mkdir -p <project>/.plainvoice/eval
pv eval reader-doc --out <project>/.plainvoice/eval/reader-doc.md --key WORK/reader-key.json
pv piece new eval-reader --draft .plainvoice/eval/reader-doc.md
pv pack reader --piece eval-reader --draft <project>/.plainvoice/eval/reader-doc.md --exclude-split heldout > WORK/reader-pack.md
```

When `pv piece list` already shows `eval-reader`, skip `pv piece new`. The `--exclude-split heldout` flag keeps every held-out item out of the pack, so the reader meets the planted lines only in the document.

Spawn the voice reader with the Agent tool, `subagent_type` `plainvoice:voice-reader`, with this prompt and the actual paths written in. Pass `models.voice_reader` from the voice's `dials.json` as the `model` parameter when it names `sonnet`, `opus`, `haiku` or `fable`.

```
Reader pack: WORK/reader-pack.md. Draft: <project>/.plainvoice/eval/reader-doc.md. Write your artifact to WORK/eval-voice.json.
```

Give it nothing else from this conversation. It runs in the background, so wait for its completion notification before you score the artifact.

```
pv eval score-reader --key WORK/reader-key.json --artifact WORK/eval-voice.json
```

Show the whole output verbatim in a fenced block. The artifact is not ingested, since the blind document is no draft.

## 3. What the numbers support

Close with one paragraph in plain words on what the numbers support and what they do not, using the sample sizes from the output. Recall on a few dozen held-out lines is a rough estimate with a wide margin, a dev-split figure is no evidence that a detector generalizes and the reader score covers only the planted families. Name every count under 30 as too small to support a rate. Leave out any claim that the instruments certify the voice, since the author's own read is the final word on that.
