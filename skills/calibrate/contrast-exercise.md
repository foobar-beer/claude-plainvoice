# Contrast exercise

The author learns more about their own voice from marking machine prose than from describing themselves. Every mark becomes stored data, so run the exercise in rounds and store as you go.

## Round one

1. Ask the author for a topic they know well and three to six facts about it in their own words. Use only those facts.
2. Write six short passages of 60 to 90 words each on that topic, each one deliberately in the default register of a language model. Vary the machine habits across the six so the author meets many of them, such as runs of short sentences, a contrast hung on the end of a clause, objects acting like people, a summary line closing the passage, signpost openers, triples and stock phrases. Number the passages and number the lines inside each.
3. Ask the author to mark every line they would never write, with a word on why when they have one. Wait for the marks.
4. Then ask for a rewrite of one passage, which you name by its number. Pick the one that drew the most marks. Say what the rewrite is for in one line: their version beside the machine version of the same facts is the strongest example the writer gets of how they would have said it. When they have given one, ask whether they would do a second and name that passage too. One rewrite is enough to go on.

## Storing the marks

Store every marked line as soon as the author returns, before you write anything else.

```
pv teach add --text "<the marked line, exact>" --comment "<their words>" --label <label> --source calibrate --fidelity verbatim
```

Store every rewritten passage as a pair, with the machine passage as the text and the author's version as the rewrite.

```
pv teach add --text "<the machine passage, exact>" --rewrite "<their rewrite, exact>" --comment "<their words, if any>" --label <label> --source calibrate --fidelity verbatim
```

When a comment states a rule ("I never open with a question"), add it as a rule in their words with `pv rule add --id ...`, as in step 4 of the skill. Then link each mark or pair that the rule covers with `pv teach link <id> --rule <rule id>`, using the id `pv teach add` printed for it.

## Later rounds

Write two more passages on the same topic from the same facts, this time toward the voice as it now stands. Read the store before you write them, meaning the corpus files in `<voice>/corpus/`, `<voice>/pairs.jsonl`, `<voice>/flags.jsonl` and `<voice>/rules.json`. Write toward the author's own sentences in the corpus and pairs, since a description of the voice is no basis for these passages.

Ask the author to mark and rewrite as before, store the results the same way and repeat the round once more. Stop when a round draws no new kind of objection, meaning every mark falls in a family already stored. Tell the author that is why you stopped.
