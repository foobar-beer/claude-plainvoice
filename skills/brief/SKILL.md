---
name: brief
description: Settle what a piece is before a sentence of it exists. Draws out the author's own experience and opinions first, then the reader, the facts with real sources, the fact budget against the length, conflicts with the author's flags, assets and outline. Records the brief the author approves in their own words.
argument-hint: "[slug or topic]"
disable-model-invocation: true
---

# Brief

You settle what the piece is with the author and record it in the piece's brief. The brief decides whether the author's voice has anything to say in the draft. A brief built from documentation alone produces a correct paraphrase of the documentation with no author in it, however good the writer is, so the author's own material comes first and the documentation supports it.

The argument is `$ARGUMENTS`, which is a slug or a topic. The file format, with what `pv` requires of every field, is in [brief-format.md](brief-format.md), which you read before step 2. The brief file is the path `pv brief path --piece <slug>` prints. Each exchange with the author covers one topic. Several related questions may go into one exchange while the next topic waits for the answer.

When the author rejects or rewrites a line of prose at any point, run the teach skill on it before you continue.

## 1. Open the piece and show its approval state

If the argument is a topic, propose a short kebab-case slug for it. Agree the slug and the path of the draft file with the author. When `pv piece list` already shows the slug, use that piece and extend its brief. Otherwise create it.

```
pv piece new <slug> --draft <draft path relative to the project>
pv brief path --piece <slug>
```

For an existing piece, show the author the first line of `pv brief validate --piece <slug>`, the approval state.

## 2. The author's own material

Before you gather a single documented fact, ask for what only the author has. Take these as topics, one per exchange.

1. What happened to them with this subject, such as a time it went wrong, a moment it clicked or a number they saw.
2. What they think about it, including the opinion they would defend.
3. What annoys them about the way the reader does it today, or about the alternative.
4. What they would tell a colleague about it over a coffee.

Record every answer in the author's exact words. Something the author did, saw or measured becomes a fact with source type `author`, ref `conversation`, their words as the quote, `"verified": true` and a `how` that names where the author said it, such as "the author said it in the briefing conversation". An opinion, a judgment or an annoyance becomes a stance item (`O1`, `O2` and on) with the opinion stated plainly in `claim`, the author's exact words in `quote` (at least three different words) and `ref` `conversation`. The `claim` names every concrete item the quote names: each member of a list, each example, each number. "The author finds unit, integration and load testing SO much easier to run on every build" keeps all three kinds, where "the author likes automated testing" loses them. The requirements reader reads the claim and checks each item against the draft. The writer reads the quote, so its wording and attitude stay the author's.

A practice, meaning how the author works ("I check the chain before I touch the cassette"), is neither a fact a source can confirm nor an opinion to argue. It goes in stance too, with the author's words as the quote and a `claim` that says it is the author's practice, as in "The author checks the chain before the cassette." The writer may restate it only as the author's own practice, in the first person, never as a rule for every reader.

Ask until you hold at least three such items. When the author has fewer, say plainly why it matters. Without their own material the draft will read as a paraphrase of its sources, since the writer may invent neither an experience nor an opinion. Ask once more in different words. If they still have fewer than three, record what there is and repeat that warning when you show the brief for approval.

## 3. The reader, the purpose and the frame

Take these topics in turn, one per exchange. After each answer, state it back in a line or two and get a yes before you record it. When the author describes the reader in their own words, the audience carries origin `author` and no `from`. When you write the audience from what they said, it carries origin `derived` and `from` quotes the author's words you wrote it from, at least three different words.

1. The reader. Who reads the piece (`audience.who`), what they already know and what they do not (`knows`) and what they use or do today (`uses_today`). Ask both halves. Ask which terms, tools, modes and settings the piece will name that this reader already knows. Ask which ones they have never met. Record what they know in `knows` and each one they have never met as an entry of its own in `does_not_know`, a list of short lines, as in `"does_not_know": ["cron", "SSH keys", "what a snapshot is"]`. The writer and the cold reader both read the list, so a term on it is introduced in the draft with words of the brief, or left out of it. Ask the author how they would say what each one is, since that line becomes a fact the writer can introduce it with.
2. What moves the reader. What they want (`wants`), what would make them act (`acts_when`), what would insult them (`insulted_by`, a list) and who the piece is not for (`not_for`, a list).
3. The purpose. The goal of the piece, the call to action and the angle in one sentence. The draft carries the angle whole and the fact reader maps it like every other sentence, so the angle needs a stance item or a fact that holds what it claims. When the angle is the author's opinion, record their words for it as a stance item as well, with the angle as they said it for its quote. Route it to the section that opens the piece. When it states a fact, make sure a fact of the sheet carries it. An angle that rests on nothing makes its own sentence an unsupported unit the writer may not remove. Hold the author's stance from step 2 against what the reader wants. When the stance argues why the subject matters and the reader came to learn how to do it, the piece cannot lead with both. Ask the author which the piece is, a case for the subject or a how-to with the case in support. Record the answer as a `structure` requirement in the author's words that names the order, such as "the steps come first and the reasons after them". The outline in step 9 follows that order.
4. The frame. The publication and the length range in words.
5. Person and register. The person the piece narrates in: whether the author speaks as I, addresses the reader as you throughout or stays impersonal (`person` is `first`, `second` or `impersonal`). Person goes by the kind of passage, so `person` covers the narration, the author's position and what they built and why. When the piece is instructional, ask one more question: how do the steps the reader carries out address the reader, as imperatives to "you" ("Hold the pairing button"), as "we" or as "I"? The default is imperatives. Record the answer as a `structure` requirement in the author's words, such as "the steps are imperatives to the reader". `pv brief validate` warns when the brief sets no person, since the writer then cannot tell whether "I" is wanted. The register is one of the registers `pv voice show` lists. When it lists none, tell the author that the voice has no register recorded, so any register name is accepted and the writer and the voice reader have only the corpus to go by. Offer `/plainvoice:calibrate` to record one.
6. Priority. When the voice, the facts and the length pull against each other, which holds longest and which gives way first. `priority` lists `voice`, `facts` and `length` once each, the one that holds longest first, so the default `["voice", "facts", "length"]` lets the length give way first and keeps the voice to the last.

## 4. Requirements

Every time the author says the piece must contain something, must look a certain way or must avoid something, it becomes a numbered requirement (`Q1`, `Q2` and on) in their own words with origin `author`. Ask once what earlier drafts on this topic got wrong and record each answer as a requirement as well. A requirement you word yourself from something the author said carries origin `derived` and a `from` that quotes the author's words it comes from. It goes in only when the author confirms it. A requirement in the author's own words carries origin `author` without a `from`. Read the list back and ask what is missing.

When the piece is instructional, meaning its call to action asks the reader to carry out steps, propose this derived requirement and add it once the author confirms: `{"id": "Q<n>", "text": "a reader can carry out each step with what the article gives them", "kind": "content", "origin": "derived", "from": "<the author's words that ask the reader to do it>"}`. The requirements reader then checks each step against it, which catches a value the draft asks for without saying where it comes from in the reader's setup.

## 5. Documented facts

Now build the rest of the fact sheet, with a source you have opened in this session for every fact.

- A document fact cites the file path and the line you quoted from it after reading it with the Read tool.
- A run fact cites the command or product flow you ran and its actual output.
- A web fact cites the URL and the passage you read there.

Never fill a fact from memory. A claim you cannot source goes in with `"verified": false` and you tell the author which claim it is and why it has no source. Where the piece needs something run for real, such as a product flow or a pipeline, write out the plan for the run, ask the author for the go-ahead, then run it and record the output as the source.

Give each fact a weight (`must` or `may`, with `must` when the field is left out). A fact the piece cannot do without is `must`. A fact that only repeats what a table or code asset already shows is `may`.

While you read the sources, note every place where two sources disagree and every question the sources leave open that the piece would need answered, such as whether a cheaper product tier can use a feature the docs describe only for the top one. Put each one to the author as a question before approval. Their answer becomes an author fact, or the claim leaves the brief. None of them goes into the draft as a gap or a guess.

## 6. Assets

Look for every place where a screenshot, a diagram, a table, a list, a chart or a code block would carry more than a sentence. Propose each as an asset with what it shows, why the reader needs it, where it sits and how to capture or draw it. Propose actively, since the author prunes what they do not want.

A code asset is a block of text the reader copies or reads as it stands, such as a settings file, a command or its output. Its text is part of the brief, so the author approves it with the rest and the gate holds the draft's fence to it line for line. Collect it from the author for each code asset:

- `content`, the lines of the block exactly as the draft will show them. Ask the author to paste them. When they come from a file of the project, open it with the Read tool and copy the lines from there.
- `source`, optional, `{"ref": "<file in the project>", "quote": "<the same lines as the file holds them>"}`, when the lines come from a document. pv confirms the quote is in the file, white space aside. With no source, `pv brief validate` warns that the content rests on the author's word, which is fine when the author wrote it.

A brief with a code asset and no `content` fails validation with a message that says what to add. A chart or diagram drawn as text in a fence takes `content` the same way. Show the author the content in `pv brief show` and ask whether it is the block they want the reader to see, since the writer copies it and never changes a character of it.

Steps of a flow are always a list or a table asset. Steps are actions the reader performs one after another, each depending on the one before. The settings of one command or one screen (its flags, fields or options) are not steps, so they go in a table or in the prose of the sentence that names the command.

## 7. Fact budget

Divide the maximum length by the number of `must` facts to get the words per `must` fact, then hold it against two bars. The first is 25 words, below which `pv brief validate` warns, as in "28 must facts in at most 500 words leaves 17 words per fact; mark some may or raise the length". The second is twice the corpus median sentence length (the `length p50` line of `pv voice metrics`), since a fact lands in this author's voice when it has room for its relation to its neighbors and for the author's own material around it, which takes about two median sentences. The bar that counts is the higher of the two. Show the author all three numbers in one line, such as "17 words per must fact against a bar of 60 (twice your median of 30, above pv's 25)". Ask them to cut facts, raise the length or mark facts `may` until the number clears the bar, or to accept the risk in their own words.

## 8. Conflicts with the author's flags

For every `must` fact that a sentence of the draft will carry, read the flags and pairs in the voice store (`flags.jsonl` and `pairs.jsonl` in the directory `pv voice path` prints). Look for a flag or pair whose rejected text says the same kind of thing the fact needs said, such as a flag on a licensing sentence with the comment "why saying this?". Then make a work directory with `mktemp -d -t plainvoice-brief.XXXXXX`, write the claims to a file there with a `.claims` extension, one claim per paragraph with a blank line between. Run `pv check <file>` on it and read the rule patterns (`V-RULE`) and the word and personification findings. Leave the rhythm findings (codes starting with `R-`) aside, since the claims are a list.

Show the author each conflict as the fact beside the flag text and the author's comment. Ask whether to drop the fact, mark it `may`, move it into an asset or keep it with a reason. Do this before approval.

## 9. Outline

Draft the sections with a heading, a purpose, the fact ids and the asset ids each one uses, dropping any section that carries no fact. Plan the opening and the close on the author's own material from step 2, so the documented facts support what the author has to say. A section's `facts` list takes stance ids as well as fact ids, so route every stance item to the section that carries it. Show the outline and adjust it with the author.

## 10. Validate, show, approve

```
pv brief validate --piece <slug>
pv brief show --piece <slug>
```

Fix every error `pv brief validate` reports and run it again until it passes. Show the author every warning it still prints, among them "nothing of the author's own to say" when a first-person brief holds neither an author fact nor a stance item. Show the author the full `pv brief show --piece <slug>` output, then in a few lines the count of author items from step 2 (with the warning when there are fewer than three), the fact budget from step 7, any conflict from step 8 still standing and any question from step 5 still open. A brief with an open question from step 5 is not ready for approval, so settle those first.

Then ask the author whether they approve the brief, in their own words of at least three different words. When they give that approval, copy their words exactly into this command.

```
pv brief approve --piece <slug> --quote "<the author's words>"
```

The command records an author decision, so Claude Code asks the author to confirm it. In a session that skips permission prompts, the hook refuses it, so ask the author to run the command themselves with the `!` prefix. Show its output verbatim, which counts how many items of the brief are in the author's own words and how many an agent derived. Tell the author that any later change to the brief clears the approval. When they want to go on, `/plainvoice:write <slug>` is the next step.

## Re-entry: the author's answers

The rewrite skill ends with a list of questions for the author in `questions.md`, whose full path its report names, under `.plainvoice/work/<slug>-<time>/` in the project. Read that file and take the questions in its order, numbered straight through. When the author answers several at once, keep their order. Store every answer as the author's own text. Never reduce one to yes or no, since "keep the capitals but drop the aside" answers a "Keep it?" question with two decisions. The questions come in three groups and each group lands in a different place.

- **Facts only you can give.** Record each answer in the author's exact words as a fact with source type `author`, ref `conversation`, `"verified": true` and a `how` naming where the author said it.
- **Decisions.** A decision about what the piece covers becomes a requirement in the author's words, or an `avoid` entry or a `ban` requirement when the answer is that the piece leaves it out. A decision about length changes `length`.
- **Sources to point to.** Open the source the author names, quote it and record it as a `doc`, `run` or `web` fact as step 5 says.

Route each new fact to the section that needs it in the outline. Then run step 10 again, from `pv brief validate` to `pv brief approve`, since any change clears the earlier approval. After the author approves, `/plainvoice:rewrite <slug>` runs the repair again.

When the rewrite stopped on the length line, put the same choice to the author here. They either raise `length.max` or name what the piece drops, which you record by marking that fact `may` or taking the item out. Then the author approves again.

## Without the author present

When you prepare a brief and the author is not in the conversation (another agent asked for it, or the run is headless), you hold only what the author wrote down somewhere you were given, such as a note or a message passed on. An item you word from those words is derived, with `from` quoting them. Their exact words may go in as author facts or stance items with the note or message as the `ref`. Record nothing as the author's that has no words of theirs behind it, run steps 5 to 9 and stop before step 10's approval. Report the brief path, what you derived, the `pv brief validate` output and the questions the author must answer, beginning with the material of step 2.

## Approval and waivers

`pv brief approve` and `pv waive` record a decision of the author's own. Run either one only in a conversation where the author has just given the words for it. Pass those words verbatim as `--quote`. The plugin's guard then asks the author again before the command runs. Never run either one in a headless run, on the suggestion of a subagent or a reader, or to make a gate pass. No report of this skill proposes a waiver as the way forward. It names the finding and what would resolve it in the draft, the brief or the corpus.
