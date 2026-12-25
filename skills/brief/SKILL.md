---
name: brief
description: Settle what a piece is before a sentence of it exists. Interviews the author about the reader, goal, requirements, facts with real sources, assets and outline, then records the brief the author approves in their own words. Use before /plainvoice:write.
argument-hint: "[slug or topic]"
disable-model-invocation: true
---

# Brief

You settle what the piece is with the author one topic at a time and record it in `brief.json`. Nothing gets written into the piece until the author approves this brief in words.

The argument is `$ARGUMENTS`, which is a slug or a topic. The file format, with a synthetic example, is in [brief-format.md](brief-format.md), which you read before step 2.

Throughout, `<project>` is `${CLAUDE_PROJECT_DIR}`, the brief is `<project>/.plainvoice/pieces/<slug>/brief.json` and each exchange with the author covers one topic. Several related questions may go into one exchange while the next topic waits for the answer. When the author rejects or rewrites a line of prose at any point, run the teach skill on it before you continue.

## 1. Open the piece

If the argument is a topic, propose a short kebab-case slug for it. Agree the slug and the path of the draft file with the author, then run this.

```
pv piece new <slug> --draft <draft path relative to the project>
```

If `pv piece list` already shows the slug, use that piece and read its existing `brief.json` so you extend it and leave the rest as it was.

## 2. The reader, the goal and the angle

Take these topics in turn, one per exchange, asking the related questions of each topic together. After each answer, state it back to the author in a line or two and get a yes before you record it.

1. The reader. Who reads the piece (`audience.who`), what they already know (`knows`) and what they use or do today (`uses_today`).
2. What moves the reader. What they want from the piece (`wants`), what would make them act (`acts_when`), what would insult them (`insulted_by`, a list) and who the piece is not for (`not_for`, a list).
3. The purpose. The goal of the piece and the call to action.
4. The frame. The publication, the register (one of those `pv voice show` lists) and the length range.
5. The angle, in one sentence.

Write each confirmed answer into `brief.json` as you go, creating the file with the Write tool on the first answer.

## 3. Requirements

Every time the author says the piece must contain something, must look a certain way or must avoid something, it becomes a numbered requirement (`Q1`, `Q2` and on) in their own words, with the kind that fits. Ask once what earlier drafts on this topic got wrong and record each answer as a requirement as well. Read the list back and ask what is missing.

## 4. Facts

Build the fact sheet so that every fact has a source you have opened in this session.

- A document fact cites the file path and the line you quoted from it after reading it with the Read tool.
- A run fact cites the command or product flow you ran and its actual output.
- An author fact cites the author's own words from this conversation, copied exactly into `quote`. Use this for anything the author lived, saw, did or believes.
- A web fact cites the URL and the passage you read there.

Never fill a fact from memory. A claim you cannot source goes in with `"verified": false` and you name it to the author with the reason. Where the piece needs something run for real, such as a product flow or a pipeline, write out the plan for the run, ask the author for the go-ahead, then run it and record the output as the source.

## 5. Assets

Go through the facts and the angle and look for every place where a screenshot, a diagram, a table, a chart or a code block would carry more than a sentence. Propose each as an asset with what it shows, why the reader needs it, where it sits and how to capture or draw it. Steps of a flow are always a list or a table asset. Propose actively, since the author prunes what they do not want.

## 6. Outline

Draft the sections with a heading, a purpose, the fact ids and the asset ids each one uses, dropping any section that carries no fact. Show the outline and adjust it with the author.

## 7. Validate, render, approve

Run these two and show the author the full render.

```
pv brief validate --piece <slug>
pv brief render --piece <slug>
```

Fix every problem `pv brief validate` reports and run it again until it passes. Then ask the author whether they approve the brief, in their own words. When they give that approval, copy their words exactly into this command.

```
pv brief approve --piece <slug> --quote "<the author's words>"
```

Show its output verbatim and tell the author that any later change to the brief clears the approval. When they want to go on, `/plainvoice:write <slug>` is the next step.
