---
name: calibrate
description: Build or extend the author's voice through conversation, one exchange at a time. Takes the author's own samples, adds the answers from a debate where the samples are few or miss a kind of passage, measures them, turns confirmed habits into rules, runs a contrast exercise against machine prose and settles the floor dials. Stores everything as data in the voice store.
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

When none exists, ask where it should live, what to call it and which language they publish in, as a tag such as `en-US` or `de-DE`. A personal voice serves every project and lives under the user config directory. A project voice lives in the project's `.plainvoice/voice/` and travels with the project. The name is required and is usually the author's name or a short label for the voice. Run the command that matches their answer, then run `pv voice path` again and tell the author where the voice now lives.

```
pv voice init --name "<name>" --language <tag>
pv voice init --project --name "<name>" --language <tag>
```

The first creates a personal voice and the second a project voice. Without `--language` pv records `en-US`. The summary and the registers stay empty at this point, because step 3 writes them from the measured corpus and the author's answers.

## 2. Intake of the author's own text

Ask for anything the author typed themselves, such as an article, an email, documentation or a single paragraph. This step is optional and the author may skip it.

For each piece they give you, first ask whether they typed it themselves without a model drafting or polishing it, since only a yes puts it in the corpus. A piece the author revised from a machine draft stays out of the corpus. When the machine original exists beside it, the two become a pair (step 5 shows how to store one).

Before you add a sample, run the check on it and read the sample yourself.

```
pv check <sample>
```

When it reads as machine prose (many lexicon or rhythm findings, or a shape the author's other samples never use), say so plainly, quote the lines that read that way and ask the author about them, adding the sample only on their yes.

To add a pasted sample, make a work directory with `mktemp -d -t plainvoice-cal.XXXXXX` (it is `WORK` below). It sits outside the project because a sample belongs to no piece. `pv work new` makes a work directory only for a piece. Save the sample byte for byte with the Write tool to `WORK/<name>.sample` and add it with the command below. The `.sample` extension keeps the prose hooks off the author's own text, which is never corrected.

```
pv corpus add <file> --provenance own-hand --register <register> --note "<what it is, in the author's words>"
```

Use `--provenance own-rewrite` for text the author rewrote from their own earlier draft without a model. The register is a short name for the kind of writing, such as `blog`, `email` or `reference`. The same name always means the same kind.

When a directory of source material exists (`own-hand/` with its `.md` files, in folders too, `pairs/<name>.machine.md` beside `<name>.own.md`, `flags-*.json`), offer to import it whole with the register of the own-hand files. The import takes every `.md` file under `own-hand/` and skips a `README.md` by name. So first tell the author how many files it would take and from which folders, since a folder may hold drafts they do not want in.

```
pv voice import-source <dir> --register <register>
pv corpus list
```

When `pv corpus add` or the import warns that a file holds words inside HTML blocks, pv did not read those words, so they are missing from the voice. An export of a blog often wraps paragraphs in `<p>` tags. Tell the author which files and how many words. Offer to take the tags off those lines and nothing else, show them one file before and after. On their yes remove the file with `pv corpus remove` and add the unwrapped copy. Change no word, no punctuation and no line of the text itself.

The own side of each pair goes into the corpus as well, so it counts for the metrics. `pv corpus list` marks that file as "own side of pair p0001". The packs show it once as the pair and leave it out of the corpus passages. Show the author the `pv corpus list` output. When it lists a file the author does not want in the voice, such as one a model polished or one that repeats another, take it out with the command below, which moves it to `corpus/removed/` and keeps it.

```
pv corpus remove <file>
```

### Blind spots

When the intake is done, ask what the next piece or two will be and who reads them, unless the author has said already. Offer no example topics of your own, since the answer should come from them. Then read what the corpus holds.

```
pv voice show
pv corpus list
pv voice metrics
```

The `corpus:` line of `pv voice show` gives the total words and the `sentences` line of `pv voice metrics` the total sentences. `pv corpus list` gives each file's register and words. pv cannot tell what kind of passage a file holds, so read the files and judge it yourself, such as steps to follow, a story of something that happened, an argument against a position, an opinion with some heat in it or a pitch.

The corpus is thin under 60 sentences, the size under which `pv voice metrics` prints "Low confidence". It is thin under 1,200 words as well, which is about 60 sentences at a typical 20 words each. Either line alone makes it thin, so a few long sentences still count as a thin corpus. A kind of passage the next pieces need is a blind spot when the corpus holds under 300 words of it. That is about three paragraphs, the fewest that show how the author opens, carries and closes that kind of passage. When the author cannot yet say what they will write, every kind in the table of [debate.md](debate.md) counts as needed. An empty corpus is all blind spots.

Name each blind spot plainly with what you read, such as "three how-to posts with 900 words between them and nothing where you argue a point". Say which kinds are your own reading of the files. When the corpus is thin or has a blind spot, offer a debate aimed at those gaps and follow [debate.md](debate.md) for how to run it, how each answer is stored and what to say when it ends. The author may decline. The author may also ask for the debate on any corpus, which is how a later run continues one.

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

After each rule with a pattern, run `pv check <voice>/corpus/<file> --only V-RULE` on every file `pv corpus list` names and show the author any hit on their own text, as the teach skill's step 3 does.

A habit can also be a phrase that pv reports as machine prose although the author really writes it, such as an opener they like or a word the lexicon holds. When the author says a reported phrase is theirs, approve it for this voice with the phrase exactly as the finding printed it. No `L-` code reports an approved phrase again. Approve only on the author's word, one phrase at a time, since each one switches a check off.

```
pv dials add lexicon.own_phrases "<the phrase as pv check printed it>"
pv dials remove lexicon.own_phrases "<the phrase>"
```

## 5. Contrast exercise

This is the richest signal and takes the author about five minutes. Follow [contrast-exercise.md](contrast-exercise.md) for the passages, the marking and how each mark and rewrite is stored.

Most authors cannot name what they dislike in machine prose until they see it, so the exercise comes before the question. After it, ask whether anything else in machine prose bothers them that the passages did not show. Let them answer in their own words. "Nothing I can name" is a full answer. Turn each thing they do name into a rule as in step 4. When they give an example line with it, store that line as a flag and link the flag to the rule, using the id that `pv teach add` prints.

```
pv teach add --text "<the example line>" --comment "<their words>" --label <label> --source calibrate --fidelity verbatim
pv teach link <printed id> --rule <rule id>
```

## 6. Live lines

The author's own longer messages in this conversation are their prose too. Offer the ones that run to several sentences as corpus candidates, quoted in full. Leave out the answers from the debate, which are stored already. Add only those the author confirms, saved byte for byte as in step 2.

```
pv corpus add <file> --provenance live-chat --register chat --note "calibration conversation"
```

## 7. Dials

Settle the floor dials in one table, so the author answers them in one go. Give each dial a row with what it does in a few words, the measured evidence from their corpus, your recommendation and the value in force. For example, "comma before 'and': appears 0 times in your 40 sentences, I would block it". Ask the author to say yes to the table or to name the rows they want different. Take a dial on its own only when they ask about it. Cover `comma_before_and`, `and_negation`, `colon_as_dash`, `spelling`, `numerals`, `banned_phrases`, `code_comments` and `commit_messages`. `long_dash` and `attribution` always block and are not asked.

Start from the values in force and record each answer with `pv dials set`, which takes a dotted key and a JSON value and validates the change. The file itself is never edited by hand.

```
pv dials show
pv dials set floor.comma_before_and '"block"'
pv dials get floor.comma_before_and
```

When every dial is set, show the author the lines `pv dials show` prints for the floor.

## 8. Close

```
pv voice validate
pv voice metrics
pv eval
```

Show the `pv eval` output verbatim in a fenced block. State the corpus size in sentences and words and what that size cannot support (under 60 sentences the metrics are low-confidence, under 30 labeled items the eval rates are too small to trust). Tell the author where the voice lives and, when it sits inside a git repository, that committing it is theirs to do.

## Approval and waivers

`pv brief approve` and `pv waive` record a decision of the author's own. Run either one only in a conversation where the author has just given the words for it. Pass those words verbatim as `--quote`. The plugin's guard then asks the author again before the command runs. Never run either one in a headless run, on the suggestion of a subagent or a reader, or to make a gate pass. No report of this skill proposes a waiver as the way forward. It names the finding and what would resolve it in the draft, the brief or the corpus.
