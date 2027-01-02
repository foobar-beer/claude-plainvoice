# Changelog

## 2.0.2 (2026-12-31)

- `lexicon.own_phrases` holds phrases that the author really writes. The check no longer reports them as machine prose.
- `pv dials add` and `pv dials remove` change one entry of a list dial.
- Three false alarms are gone. A colon after "three operations" or "Step 2" is no dash. "It is important to understand" is no personified thing. "Tests that only their author can use" is not missing its "that".
- The calibration shows the machine passages before it asks what bothers the author in machine prose. It asks for the rewrite of one named passage after the marks. The dials are settled in one table.
- The README was added on 2027-01-01.

## 2.0.1 (2026-12-30)

- `pv voice import-source` reads the folders under `own-hand` at any depth and skips a `README.md` with a warning.
- `pv corpus add` and the import warn when a sample holds words inside HTML blocks, which pv does not read.

## 2.0.0 (2026-12-27)

plainvoice 2 replaces the first plugin and shares no code with it. A voice from version 1 is not read, so the author calibrates again.

- A voice is a directory of data with the author's own text, corrections, rules, measured habits and dials.
- A piece starts from a brief that the author approves.
- The audit is a deterministic check and four readers that did not write the draft. `pv gate` decides from the files on disk.
- Hooks check every prose file that an agent writes against the floor of the active voice.
- Skills: calibrate, brief, write, audit, rewrite, teach, eval and status.
- The calibration fills a thin corpus or a missing kind of writing through a conversation with the author. The confirmed answers are stored as samples.
- Where a placed code asset needs an introduction, a repair may add one paragraph above it.
- The requirements reader sees the angle of the brief.
- A voice finding on the author's own quoted words is refused.
- pv shows paths of up to 1,024 characters.
