---
name: teach
description: Store an author's correction the moment it happens. Records a rejected line, the author's rewrite and their comment in the voice store, generalizes it to a rule with a tested pattern and repairs every sibling in the open draft in the same turn.
when_to_use: Invoke on your own, without being asked, whenever the author rejects a line of prose, rewrites one, says a line reads wrong or states a rule about how they write. Also when the author types /plainvoice:teach with the line and what is wrong with it.
argument-hint: "[the line and what is wrong with it]"
---

# Teach

The author has rejected a line, rewritten one or stated a rule. You store it now, before anything else in this turn, then generalize it and repair its siblings. A correction heard and left unstored is lost, which is the failure this skill exists to stop.

The argument, when the author typed one, is `$ARGUMENTS`. When you invoked this skill yourself, the correction is in the author's last message.

## 1. Work out what was given

Pin down three things.

- The rejected text, exact. When a draft is open, copy it character for character from the draft file itself, since your memory of it or your own earlier message may differ.
- The author's rewrite, when they gave one, exactly as they typed it.
- The author's comment, in their exact words. Leave out your paraphrase of it.

When the author pointed at a line without quoting it ("the second sentence of the intro"), read the draft and quote the line back to them in one line to confirm you have the right one before you store it.

Pick a label for the family of the problem. Use the family of the check code when one applies (`floor`, `rhythm`, `contrast`, `personification`, `grammar`, `lexicon`, `layout`) or a label already in the store that `pv voice show` lists. Coin a new short kebab-case label only when neither fits.

## 2. Store it

```
pv teach add --text "<rejected text>" [--rewrite "<their rewrite>"] [--comment "<their words>"] --label <label> [--rule <rule id>] [--draft <draft>] --source conversation --fidelity verbatim
```

Use `--fidelity paraphrased` only when the exact rejected text cannot be recovered. Tell the author when you do. Read the output back and note two things it records about the moment of capture, whether `pv check` had caught the line and whether an audit had passed it.

## 3. Generalize

```
pv rule list
```

Decide which existing rule this correction falls under. When none does, draft a new rule whose statement uses the author's own words from the comment and add it.

```
pv rule add --title "<short title>" --statement "<the author's words>" --kind ban|require|prefer --severity block|warn|candidate --scope sentence|paragraph|piece
```

When the shape can be matched by a regular expression, add at least one pattern to the rule.

```
pv rule update <rule id> --add-pattern "<regex>"
```

Test the pattern at once, on the draft and on the author's own corpus.

```
pv check <draft> --only V-RULE
pv eval
```

Read the false-alarm section of the `pv eval` output. When the new pattern fires on any line of the author's own corpus, show the author each such line verbatim and ask whether to keep the pattern, narrow it or drop it, keeping it only on their answer.

## 4. Siblings

When a draft is open, run the check over it.

```
pv check <draft>
```

For every hit in the same family as the correction, read the whole paragraph around it. List those siblings, then repair each one now, in this turn, using the author's rewrite as the model for a repair that keeps every fact of the sentence it replaces. When no draft is open, skip this step and say so.

## 5. Report

Report in four lines and add nothing after them.

1. What was stored (flag or pair id) and under which rule id.
2. Whether `pv check` had caught it at capture and whether an audit had passed it, from the `pv teach add` output.
3. How many siblings were found and how many were repaired.
4. What the rule now matches, with its patterns and the count of corpus false alarms from `pv eval`.
