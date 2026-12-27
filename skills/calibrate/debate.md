# Calibration debate

The voice has to carry every kind of passage the author will write with it. When the corpus holds little of the author's text, or nothing of a kind their next pieces need, a short conversation fills the gap with their own prose. You talk with them about their field the way an interested peer who half disagrees would. People write most like themselves when they are busy making a point, so your job is to keep them interested in the point. The answers they confirm go into the corpus as samples of their voice.

## Say what will happen

Tell the author openly what is about to happen and why before they agree. It takes about ten minutes and covers three to five subjects from their field. You will mostly talk with them about those subjects, offer a take of your own now and then and push back on theirs. Some of it will seem to have little to do with writing. That is deliberate, since people write most like themselves when they are thinking about the subject and not about the prose. Every answer of a few sentences is shown back to them afterward. It becomes a sample of their voice only on their yes. They may edit or drop any of them.

Ask them to answer in the language they publish in, in full sentences, the way they would answer a reader who asked. When that language is not the one `pv voice show` prints for the voice, say so before the first subject and ask which language the voice is for.

When the author declines, go on to step 3 of the skill.

## Aim at the blind spots

The blind spots named in step 2 decide what you talk about. When the corpus is thin and has none, aim at the kinds the next pieces need. Each kind of passage below has subjects that tend to draw it out. Keep the kind you are aiming at to yourself. You raise a subject from their field and never set an assignment. "Write me a paragraph that explains X" is exactly the request this page exists to avoid.

| Kind | What the passage does | Subjects that draw it out | Tag |
| --- | --- | --- | --- |
| story | tells what happened, in order | the last thing that broke and how they found the cause | `story` |
| argument | makes a case against a position | a piece of common advice in their field they think is wrong | `argument` |
| instruction | walks someone through steps | what they would tell someone starting out, how they do a job they do often | `howto` |
| opinion | judges something with some heat in it | a tool they stopped using and why, something that recently impressed or annoyed them | `opinion` |
| pitch | talks someone into something | a thing they recommend to everyone and what they say to a friend who doubts it | `pitch` |

When `pv voice show` already lists a register for one of these kinds, tag with that name instead. The same name always means the same kind of writing.

Every subject comes from what the author has told you they write about and care about. When you know too little to raise one well, ask about that first. Invent no topic of your own. Take the blind spots their next pieces need most before the others. Three to five subjects make a session. Raise a fifth only when the author is clearly enjoying it. A blind spot gets one subject per session, plus a second only when the first drew short answers.

## Keep them talking

Make one move per exchange and wait for the answer. Most of your moves are statements the author will want to answer, with questions in the minority. People write more and sound more like themselves when they are correcting someone, completing a picture or answering in kind than when they answer a question. These are the kinds of move, each with an invented example for an author who restores old espresso machines. They are kinds to adapt to the person, never a script to run through.

- A take of your own on their field, mild enough to be honest and wrong enough to invite correction. "I would have thought most people just fit a new gasket kit and skip the descaling."
- Mild disbelief or naivety about something they said, which draws the fuller story. "That can't be the whole reason it kept tripping."
- A range or a guess for them to correct. "So the strip-down took a weekend, maybe two?"
- A short take of your own first, a sentence or two, so they answer in kind and at a similar length. "My guess is that a good scan of the original service manual beats any forum thread, even a long one."
- A detail they dropped in passing, picked up with a remark that there seems to be more to it. "You mentioned the boiler only in passing. That sounds like it has a story behind it."
- A plain question for the concrete example, when the answer stays general. "Which machine was that?"

After one or two moves on an answer, go on to the next subject. Stop early when the author is clearly done with a subject, for example when they repeat themselves or say that is all there is. When an answer turns into a different kind of passage from the one you aimed at, let it. The tag follows what the answer turned out to be, so a subject aimed at a story that drew an argument is tagged `argument`.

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

When the subjects are done or the author stops, read what the corpus now holds.

```
pv voice show
pv corpus list
pv voice metrics
```

Tell the author plainly, with the numbers.

- The words and sentences in the corpus, from the `corpus:` line of `pv voice show` and the `sentences` line of `pv voice metrics`. Say how many words came from this debate.
- The kinds of passage now covered, each with its samples and words from `pv corpus list`. When a kind is your own reading of a file and not its tag, say so.
- The blind spots that remain, by name. That is every kind their next pieces need that still has under 300 words of samples. This is where the voice cannot yet guide the writer.
- The confidence, in pv's own words. Under 60 sentences `pv voice metrics` prints a line that starts "Low confidence." Quote that line. At this size every habit read from the samples is a guess the author still has to confirm.
- Real pieces they have typed for readers, added later through calibrate, should outweigh these samples. A piece they chose to write shows the voice at work and a debate answer was written on request.
- They can continue the debate at any time by running `/plainvoice:calibrate` again. Step 2 reads the blind spots afresh from the corpus, so the next session picks up what is still missing and adds to what is there.
- Running `/plainvoice:teach` after each piece is what grows the voice. Every line they reject or rewrite becomes data the writer works from.

Then go on to step 3 of the skill.
