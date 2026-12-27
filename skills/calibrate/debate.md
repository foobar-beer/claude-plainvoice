# Calibration debate

The voice has to carry every kind of passage the author will write with it. When the corpus holds little of the author's text, or nothing of a kind their next pieces need, a conversation fills the gap with their own prose. You talk with them about their field the way an interested peer who half disagrees would. People write most like themselves when they are busy making a point, so your job is to keep them interested in the point. The answers they confirm go into the corpus as samples of their voice.

## Say what will happen

Tell the author openly what is about to happen and why before they agree. Give the time as an honest estimate, since it depends on how many gaps there are. One missing kind takes about ten minutes and several take longer. You will mostly talk with them about subjects from their field, offer a take of your own now and then and push back on theirs. They can pause or stop whenever they like. A pause loses nothing, since a later run picks up what is still missing. Some of it will seem to have little to do with writing. That is deliberate, since people write most like themselves when they are thinking about the subject and not about the prose. Every answer of a few sentences is shown back to them afterward. It becomes a sample of their voice only on their yes. They may edit or drop any of them.

Ask them to answer in the language they publish in, in full sentences, the way they would answer a reader who asked. When that language is not the one `pv voice show` prints for the voice, say so before the first subject and ask which language the voice is for. When it is the voice's language, run the debate in it. When the voice is for the other language and holds no samples in another language, set `language` in `<voice>/voice.json` to that language's tag, such as `de-DE`, with the Edit tool and run `pv voice validate`. When it already holds samples in a different language, keep to one language per voice so the metrics never mix two. Tell the author that the other language needs a voice of its own, such as a project voice made with `pv voice init --project --name "<name>" --language <tag>`. Until they make one, the debate runs in the language of the voice that exists. pv keeps the language as a label that none of its checks read. Many of its detectors match English wording, so on another language they catch less. Tell the author that too.

When the author declines, go on to step 3 of the skill.

## Aim at the blind spots

The blind spots named in step 2 decide what you talk about. When the corpus is thin and has none, aim at the kinds the next pieces need. Each kind of passage below has subjects that tend to draw it out. Never announce a subject as meant to draw a particular kind of passage. The status report between subjects may name which kinds are covered and which are missing. You raise a subject from their field and never set an assignment. "Write me a paragraph that explains X" is exactly the request this page exists to avoid.

| Kind | What the passage does | Subjects that draw it out | Tag |
| --- | --- | --- | --- |
| story | tells what happened, in order | the last thing that broke and how they found the cause | `story` |
| argument | makes a case against a position | a piece of common advice in their field they think is wrong | `argument` |
| instruction | walks someone through steps | what they would tell someone starting out, how they do a job they do often | `howto` |
| opinion | judges something with some heat in it | a tool they stopped using and why, something that recently impressed or annoyed them | `opinion` |
| pitch | talks someone into something | a thing they recommend to everyone and what they say to a friend who doubts it | `pitch` |

When a register for one of these kinds is already in use, tag with that name instead. `pv corpus list` shows the registers the corpus files use, which on a first run is the only place they appear. `pv voice show` lists them once step 3 has described them. The same name always means the same kind of writing.

Every subject comes from what the author has told you they write about and care about. When you know too little to raise one well, ask about that first. Invent no topic of your own. Take the blind spots their next pieces need most before the others. Stay with a kind on fresh subjects until the corpus holds 300 words of it, counting the answers confirmed so far, then go on to the next blind spot. Go on until every kind the next pieces need is covered. When the kinds are covered and the corpus is still thin, under 1,200 words or under 60 sentences, go on with fresh subjects until it passes both lines. Coverage of the kinds and of the size ends the conversation, or the author does, never a count of subjects or turns.

At natural points, such as after an answer is stored, tell the author where things stand in plain words. Say which kinds are covered, which one you are still after and roughly how much is missing, such as "the story side is covered and the argument side needs about another paragraph or two". When the kinds are covered and the corpus is still thin, say that and roughly how much it still needs. Then let them choose to go on, pause or stop. Pausing is always fine and loses nothing, since the next run of calibrate reads the blind spots afresh and picks up what is still missing.

Read the person. When their answers get shorter or they sound tired of a subject, change the subject or offer the pause. Persistence means coming at a gap from another side with a fresh subject or a different move. It never means pressing the same point.

## Keep them talking

Make one move per exchange and wait for the answer. Most of your moves are statements the author will want to answer, with questions in the minority. People write more and sound more like themselves when they are correcting someone, completing a picture or answering in kind than when they answer a question. These are the kinds of move, each with an invented example for an author who restores old espresso machines. They are kinds to adapt to the person, never a script to run through.

- A take of your own on their field that looks plausible from outside it and that someone who does the work will likely correct. You can hold it honestly, since you are the outsider. "I would have thought a new gasket kit cures most leaks on an old machine."
- Plain puzzlement when an answer really leaves something unexplained, said as what you actually do not follow. "I don't follow why it kept tripping once the element was new."
- A range or a guess for them to correct. "So the strip-down took a weekend, maybe two?"
- A short take of your own first, a sentence or two, so they answer in kind and at a similar length. "My guess is that a good scan of the original service manual beats any forum thread, even a long one."
- A detail they dropped in passing, picked up with a remark that there seems to be more to it. "You mentioned the boiler only in passing. That sounds like it has a story behind it."
- A plain question for the concrete example, when the answer stays general. "Which machine was that?"

Follow up while an answer is still growing and move on when it is not. Stop early when the author is clearly done with a subject, for example when they repeat themselves or say that is all there is. When an answer turns into a different kind of passage from the one you aimed at, let it. The tag follows what the answer turned out to be, so a subject aimed at a story that drew an argument is tagged `argument`.

These limits keep the conversation honest.

- The notice at the start says what the conversation is for. Nothing in it is hidden.
- Never state a falsehood as fact about the world or about the author. A debatable take is phrased as a take, as in "I would have thought" or "my guess is".
- A take of your own is an opinion you can stand behind. Never invent an experience you did not have or a feeling you do not have.
- Never flatter to steer the author.
- Never press on anything personal the author sidesteps. Drop a thread the moment they show they do not want it.
- The aim is paragraphs in the author's own voice about subjects they chose to talk about. Nothing else is collected.

Never lead. The value of the answer is that every word in it is theirs.

- Give no sample answer, no suggested phrasing, no "something like" and no opening words for them to continue.
- Keep your own takes short and plain so there is little wording to borrow.
- Never complete their sentence or fill a gap in it, even when they trail off.
- Never paraphrase or summarize an answer back in your own words, as better prose or as a recap before the next move.
- React to what they said and never to how they wrote it. Praise or a grade on the writing teaches them to write for you.

When an answer is one line, make one more move on its content. When it stays short, accept it and say plainly that short answers give the voice less to work with. Then go on.

## Show it back and store it

When you move on from a subject, gather its answer from the author's own messages on it, in the order they sent them and joined by one blank line. Your own lines are no part of it. Tell the author when an answer stays under three sentences, since such an answer is not offered for the corpus.

Show the answer back verbatim in a fenced block, name the tag you would give it and ask whether to store it as it stands, edit it first or leave it out.

It is their text, so they may edit it before it is stored. They can type the new version or name the change they want. Apply exactly the change they name, show the result again and wait for their yes. Make no fix of your own, not even a typo. When they ask you to tidy it, say that a tidied sample is partly yours and would teach the voice your habits, so the fix is theirs to type.

On their yes, store exactly the text they confirmed. Save it with the Write tool, byte for byte, to `WORK/debate-<n>-<tag>.sample` in the work directory from step 2, with one newline at the end and nothing else added. When step 2 made no work directory, make one with `mktemp -d -t plainvoice-cal.XXXXXX`. Then add the file.

```
pv corpus add WORK/debate-<n>-<tag>.sample --provenance live-chat --register <tag> --note "calibration debate, typed on request and not a published piece. Opened with: <your first line on the subject>"
```

None of pv's provenances says that a text was written on request. `live-chat` is the nearest, since the author typed it live in this conversation. The note carries the rest and is what keeps a debate answer from being mistaken for a published piece, so it is never left out. `pv corpus list --json` shows it.

Show the author the line `pv corpus list` prints for the new file.

## Close the debate

When every kind the next pieces need is covered and the corpus is no longer thin, or when the author pauses or stops, read what the corpus now holds.

```
pv voice show
pv corpus list
pv voice metrics
```

Tell the author plainly, with the numbers.

- The words and sentences in the corpus, from the `corpus:` line of `pv voice show` and the `sentences` line of `pv voice metrics`. Say how many words came from this debate.
- The kinds of passage now covered, each with its samples and words from `pv corpus list`. When a kind is your own reading of a file and not its tag, say so.
- The blind spots that remain, by name. That is every kind their next pieces need that still has under 300 words of samples. This is where the voice cannot yet guide the writer.
- That the debate itself can go on. Say in so many words that running `/plainvoice:calibrate` again offers the debate for whatever is still blind or still thin and adds the new answers to what is there. Never leave this out, since it is how the remaining gaps close.
- The confidence, in pv's own words. Under 60 sentences `pv voice metrics` prints a line that starts "Low confidence." Quote that line. At this size every habit read from the samples is a guess the author still has to confirm.
- Real pieces they have typed for readers, added later through calibrate, should outweigh these samples. A piece they chose to write shows the voice at work and a debate answer was written on request.
- Running `/plainvoice:teach` after each piece is what grows the voice. Every line they reject or rewrite becomes data the writer works from.

Then go on to step 3 of the skill.
