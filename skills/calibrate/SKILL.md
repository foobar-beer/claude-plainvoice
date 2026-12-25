---
name: calibrate
description: Build or extend the author's voice through conversation, one exchange at a time. Takes the author's own samples, measures them, turns confirmed habits into rules, runs a contrast exercise against machine prose and settles the floor dials. Stores everything as data in the voice store.
argument-hint: "[optional path to samples or a source directory]"
disable-model-invocation: true
---

# Calibrate

You build the author's voice as data from their own text and their own reactions. Run it as a conversation, one topic per exchange with any related questions asked together, waiting for each answer before the next topic. The voice that results is what the writer and the readers work from, which is why only the author's own words go into it.

The argument, when given, is `$ARGUMENTS`, a sample file or a directory of source material. Throughout, `<voice>` is the directory `pv voice path` prints.

The author's corrections are the richest material you will get. Whenever the author rejects or rewrites a line you wrote, in any step, store it through the teach skill before you continue.

## 1. Find or create the voice

```
pv voice path
```

When a voice exists there, run `pv voice show`, tell the author in a few lines what it holds (corpus files, pairs, flags, rules) and ask whether to extend it.

When none exists, ask where it should live. A personal voice serves every project and lives under the user config directory. A project voice lives in the project's `.plainvoice/voice/` and travels with the project. Run the command that matches their answer, then run `pv voice path` again and tell the author where the voice now lives.

```
pv voice init
pv voice init --project
```

The first creates a personal voice and the second a project voice.

## 2. Intake of the author's own text

Ask for anything the author typed themselves, such as an article, an email, documentation or a single paragraph. This step is optional and the author may skip it.

For each piece they give you, first ask whether they typed it themselves without a model drafting or polishing it, since only a yes puts it in the corpus. A piece the author revised from a machine draft stays out of the corpus. When the machine original exists beside it, the two become a pair (step 5 shows how to store one).

Before you add a sample, run the check on it and read the sample yourself.

```
pv check <sample>
```

When it reads as machine prose (many lexicon or rhythm findings, or a shape the author's other samples never use), say so plainly, quote the lines that read that way and ask the author about them, adding the sample only on their yes.

To add a pasted sample, make a work directory with `mktemp -d -t plainvoice-cal.XXXXXX` (it is `WORK` below), save the sample byte for byte with the Write tool to `WORK/<name>.sample` and add it with the command below. The `.sample` extension keeps the prose hooks off the author's own text, which is never corrected.

```
pv corpus add <file> --provenance own-hand --register <register> --note "<what it is, in the author's words>"
```

Use `--provenance own-rewrite` for text the author rewrote from their own earlier draft without a model. When a directory of source material exists (own-hand files, machine and own pairs, flag files), offer to import it whole.

```
pv voice import-source <dir>
```

## 3. Measure

```
pv voice metrics
```

Read the numbers back as plain observations, each with a quoted corpus line that shows it, such as "your median sentence runs 31 words, for example ...". Cover sentence length, short share, parentheticals, spaced hyphens, questions, the joiners you lean on, first person and comma before "and". Then ask which observations are really the author and which are an accident of that text. Write the author's answers into `voice.json` as part of `summary` and `registers`, in their words, with the Edit tool, then run `pv voice validate`.

With fewer than 60 corpus sentences the metrics are labeled low-confidence, which you tell the author when it applies.

## 4. Devices and rules

From the corpus and from how the author has typed in this conversation, propose the devices and habits you can show with a quote. Offer them one at a time or in small groups, each with its quote, asking whether it is theirs. When a confirmed habit can be stated as a ban, a requirement or a preference, add it as a rule in the author's own words.

```
pv rule add --id r-<short-name> --title "<short title>" --statement "<the author's words>" --kind ban|require|prefer --severity block|warn|candidate --scope sentence|paragraph|piece [--pattern "<regex>"]
```

Then ask what they hate in machine prose and let them answer in their own words, turning each answer into a rule the same way. When they give an example line with it, store that line as a flag and link the flag to the rule, using the id that `pv teach add` prints.

```
pv teach add --text "<the example line>" --comment "<their words>" --label <label> --source calibrate --fidelity verbatim
pv teach link <printed id> --rule <rule id>
```

## 5. Contrast exercise

This is the richest signal and takes the author about five minutes. Follow [contrast-exercise.md](contrast-exercise.md) for the passages, the marking and how each mark and rewrite is stored.

## 6. Live lines

The author's own longer messages in this conversation are their prose too. Offer the ones that run to several sentences as corpus candidates, quoted in full. Add only those the author confirms, saved byte for byte as in step 2.

```
pv corpus add <file> --provenance live-chat --register chat --note "calibration conversation"
```

## 7. Dials

Settle the floor dials by asking, one at a time, with the measured evidence beside each. For example, "a comma before 'and' appears 0 times in your 40 sentences, shall the floor block it?". Cover `comma_before_and`, `and_negation`, `colon_as_dash`, `spelling`, `numerals`, `banned_phrases`, `code_comments` and `commit_messages`. `long_dash` and `attribution` always block and are not asked.

Start from the values in force and record each answer with `pv dials set`, which takes a dotted key and a JSON value and validates the change. The file itself is never edited by hand.

```
pv dials show
pv dials set floor.comma_before_and '"block"'
pv dials get floor.comma_before_and
```

Show the author the `pv dials get` line after each change.

## 8. Close

```
pv voice validate
pv voice metrics
pv eval
```

Show the `pv eval` output verbatim in a fenced block. State the corpus size in sentences and words and what that size cannot support (under 60 sentences the metrics are low-confidence, under 30 labeled items the eval rates are too small to trust). Tell the author where the voice lives and, when it sits inside a git repository, that committing it is theirs to do.
