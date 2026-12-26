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
pv voice show
```

`pv voice path` prints a path whether or not a voice exists there, so the test is `pv voice show`. When it prints a voice, tell the author in a few lines what it holds (corpus files, pairs, flags, rules) and ask whether to extend it. When it exits with status 2 and says "no voice at", there is none yet.

When none exists, ask where it should live and what to call it. A personal voice serves every project and lives under the user config directory. A project voice lives in the project's `.plainvoice/voice/` and travels with the project. The name is required and is usually the author's name or a short label for the voice. Run the command that matches their answer, then run `pv voice path` again and tell the author where the voice now lives.

```
pv voice init --name "<name>"
pv voice init --project --name "<name>"
```

The first creates a personal voice and the second a project voice. The summary and the registers stay empty at this point, because step 3 writes them from the measured corpus and the author's answers.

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

Use `--provenance own-rewrite` for text the author rewrote from their own earlier draft without a model. The register is a short name for the kind of writing, such as `blog`, `email` or `reference`. The same name always means the same kind.

When a directory of source material exists (`own-hand/*.md`, `pairs/<name>.machine.md` beside `<name>.own.md`, `flags-*.json`), offer to import it. Each own side of a pair is stored once, as the pair. It never goes into the corpus as well. A reader shown the same text as a pair and again as a corpus passage counts it twice and leans on it. `pv voice import-source` adds the own side of every pair to the corpus as well, so import the pairs yourself and give the command a copy of the directory without them. <!-- workaround until pv corpus list, pv corpus remove and the from_pair mark land in the core; then import the directory whole and remove or skip the pair own sides through pv -->

1. Copy everything in the directory except `pairs/` into `WORK/import`, then run the import with the register of the own-hand files.

   ```
   pv voice import-source WORK/import --register <register>
   ```

2. For each pair, store the machine side and the own side as one pair, with the reason the author gave when there is one.

   ```
   pv teach add --text "$(cat <dir>/pairs/<name>.machine.md)" --rewrite "$(cat <dir>/pairs/<name>.own.md)" --comment "<the author's reason>" --source import:pairs/<name> --fidelity verbatim
   ```

3. Run `pv voice show` and check that the corpus count matches the own-hand files you imported. When an earlier import already put a `pair-<name>.own.md` file in the corpus, tell the author, since `pv` has no command that removes a corpus file and taking it out means editing the corpus index of the store by hand.

## 3. Measure

```
pv voice metrics
```

Read the numbers back as plain observations, each with a quoted corpus line that shows it, such as "your median sentence runs 31 words, for example ...". Cover sentence length, short share, parentheticals, spaced hyphens, questions, the joiners you lean on, first person and comma before "and". Then ask which observations are really the author and which are an accident of that text.

The writer and the voice reader both read the summary and the registers first, so this step always writes them, even when the author's answers are short. Edit `<voice>/voice.json` with the Edit tool.

- `summary` holds a few sentences in the author's words on how they write, built from the observations they confirmed.
- `registers` maps every register name the corpus files use or a brief will name to one line saying who speaks and to whom, such as `"blog": "first person, to other home mechanics, story first and the fix after"`. A register with no line leaves the voice reader nothing to compare a draft's register with.

Then run `pv voice validate` and `pv voice show`. Show the author the summary and register lines `pv voice show` prints.

With fewer than 60 corpus sentences the metrics are labeled low-confidence, which you tell the author when it applies.

## 4. Devices and rules

From the corpus and from how the author has typed in this conversation, propose the devices and habits you can show with a quote. Offer them one at a time or in small groups, each with its quote, asking whether it is theirs. When a confirmed habit can be stated as a ban, a requirement or a preference, add it as a rule in the author's own words.

```
pv rule add --id r-<short-name> --title "<short title>" --statement "<the author's words>" --kind ban|require|prefer --severity block|warn|candidate --scope sentence|paragraph|piece [--pattern "<regex>"]
```

After each rule with a pattern, run `pv check <voice>/corpus/<file> --only V-RULE` on every corpus file and show the author any hit on their own text, as the teach skill's step 3 does.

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
