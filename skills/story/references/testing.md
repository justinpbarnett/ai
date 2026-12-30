# Testing stories and scripts

When the writer wants to choose between drafts, help them choose. Use a larger experiment only when it serves the task. Keep exercises and abandoned trials private and separate from the work. An experiment for a series needn't become part of that series.

## Define the decision first

Use the smallest piece that can actually show the effect. A first line tests an invitation. It tells you little about carrying a middle or rewarding a second reading.

- **Premise or plan.** Can someone say what the principal characters do and why, where their plans meet and how the ending becomes possible? Check a private outline by trying to draft its hardest transition. Compare a proposal to a proposal, a pre-draft plan to a plan, and a synopsis to a completed work. See [examples from working writers](writers.md#short-and-long-forms).
- **Short story.** Read the complete piece when testing closure. Ask what changed for the reader, what felt omitted and where attention wandered. Try removing the last paragraph.
- **Novel or series.** Sample an opening, an ordinary middle chapter, a return after a gap and a payoff. Check the actual intervening decisions. Change one early fact and locate the scenes it affects. See if book two can disappear without changing book three.
- **Script.** Read the scene once with the action, once with just the dialogue. What did the staging let you understand? What information exists only in a direction no audience member can perceive? Check the previous exit and the next entrance. For a pilot, can you describe both this episode’s result and next week’s problem? Distinguish a desk read from a performance.
- **Adaptation.** Identify one effect the writer wants to protect. Compare what a reader and a viewer can infer at the corresponding moment. A changed scene can be faithful to the effect. Check separately for factual or wording changes outside the brief.
- **Voice.** Ask what the teller cares about, then what the person across the room would have noticed instead. Read several unrelated drafts side by side. Do they keep casting the same names, trades and relatives, reaching for the same joke or finishing on the same kind of revelation? Look for a recurring choice that weakens a particular story. If changing names still leaves the same people, try changing what one of them wants from the encounter. Preserve intentional echoes and established identities.
- **Audio.** Use the same narrator, speed, level and treatment on both samples. Ask where the listener wanted to rewind and why. After a break, ask what they remember unprompted. Keep the listening result separate from a text judgment.
- **Edit.** Compare with the input and with leaving it alone. Did the stated problem go away? What did the edit damage? Check protected language with [check.py](../scripts/check.py) and inspect meaning by hand.

For a continuity test, start with a passage whose facts work. Make a copy and alter the one fact that breaks the inference. Read each version in isolation. Ask for the evidence first. Credit a reader for the pair only if they leave the sound passage alone and catch the real conflict in the other. Check their reason. A reader who always demands a fix can look excellent on broken drafts.

## Run one experiment

1. Save the present instructions, an ordinary strong prompt, briefs and model settings. Set aside unseen situations and authors. Keep enough variation in genre, form, narrator, quiet and action to catch a fix that only serves one kind of story.
2. Change one decision where possible. Give the same writer both versions under comparable conditions. Keep the original outputs, failures and measured lengths. If one version gets another draft or an extra clue, say so.
3. For a professional comparison, use material available for the purpose. Record the source and exact span privately. Give the writer a new situation matching form, viewpoint, tense, length and place in the work. Keep author, source text, solution, identities and distinctive phrases out of the writing context. Check for overlapping language. Keep published excerpts out of shared reports. An access problem is a reason to choose another source.
4. Normalize presentation equally. Match whole units or take comparable contiguous passages at natural boundaries. Don't pit a whole little story against the middle of a chapter. Avoid giving judges a commission that only one piece answers. Separate **which would you keep?** from **which did a person write?** Use different readers or fresh contexts. Track prior recognition. Keep the key away from readers.
5. For models, reverse the order in separate fresh contexts. Count a model once per case. A reversal that changes the choice after decoding is unstable. Retain ties, rejections, failures and disagreements. For people, ordinarily show each pair only once per reader, counterbalancing order across readers. Don't tell someone how their first choice scored before they finish.
6. Inspect a concrete loss, fix its cause and rerun on fresh work. Keep a rule when it helps transfer or repairs a demonstrated failure without damaging adjacent cases. Roll back needless guidance. Check the final installed files, including any references used. Stop a run when the evidence no longer supports another change. Record what would change that judgment.

## Local packets

[blind.py](../scripts/blind.py) uses Python 3 and local files. Make one private JSON manifest per study. Paths are relative to that manifest. The optional brief is shown to readers. In an origin study, control must be the human piece. In a preference study it can be the earlier draft. Use fresh text in each pair.

```json
[
  {"id": "midpoint", "control": "old.txt", "candidate": "new.txt", "brief": "Two middle scenes from a mystery."}
]
```

Run from the skill directory, using your own private paths.

```sh
python3 scripts/blind.py pack /path/to/cases.json /path/to/round --mode preference --readers 4
python3 scripts/blind.py score /path/to/round/key.json /path/to/round/sheet-*/votes.csv
```

Use a new output folder. Each reader needs only their sheet folder. Read the text and fill out the CSV without changing ticket numbers. The key contains the mapping, word counts and hashes. Keep it private until all votes are in. For a separate attribution round choose `--mode origin`. Add `--mirror` only for model readers with independent contexts. Give each model its own two sheets in separate sessions. A private `--seed` makes a shuffle reproducible.

The scorer requires one response per ticket. A reader who recognizes a piece can enter `skip` with `yes` in the recognition column. It excludes recognized reader–case pairs from the unrecognized counts. With mirrored readings it records an inconsistent pick as changed, including a switch to or from a tie. Look at the individual cases and notes before interpreting totals. Small panels, familiar books, order effects, unequal editing time and shared model habits limit what a result means. A classifier score or a model's confusion cannot establish that people find two pieces of writing indistinguishable. Report human evidence separately when you have it.

## Can you hear the same voice?

Give a reader one earlier sample and two new accounts of the same event. Which sounds like the same narrator? Use a different event for the sample. Remove names, unique catchphrases and clues that give away the answer. Keep the point of view and facts comparable. To test both narrators, give other readers the second narrator’s earlier sample. A reader who always picks the livelier page will miss one of them.

Use `--mode match` on the pack command above. Each case needs a `sample`, a `candidate` from the matching source and a `control` from the other. A sample can anchor several cases. Entries must be fresh. The tally calls a correct selection `match` and a wrong one `other`. A change of choice under reversal still counts as `changed`. Test preference separately.

```json
[
  {"id":"return", "sample":"early.txt", "candidate":"later.txt", "control":"same-event.txt", "brief":"Which passage has the same narrator as the sample?"}
]
```

For a collection, try a sample of several pieces from one source and a new pair on different subjects. If readers consistently match the source yet misidentify who wrote it, they’re hearing a recurring choice. A shared commissioning brief, editor, genre or taste could account for it. Ask what they heard and whether it hurts this story before revising anything.

## Listening by ear

Use this pass when the writer asks for narration or an audiobook. With the page out of view, track who spoke, similar names, pronouns, numbers and shifts in place or time. If two lines sound like one speech, try moving a speaker cue ahead of the first word that needs it. Preserve a good exchange when the problem is synthetic pronunciation. A silent read can flag a risk. Claim listening only when audio was played.

For a short listening session, add `--listen` to the pack command. Generating audio uses the local Daniel voice with macOS `say` and `ffmpeg`. Plain text and CSV work independently. Supply clean speakable text. Choose one listener per sheet and a few pairs at a time. The [audio helper](../scripts/narrate.py) speaks each passage once and embeds it in each relevant [ballot](../assets/listen.html).

Give each listener only their own generated `listen.html`. Open locally in a browser. For an ear test, play the sample if there is one, then both sides before opening transcripts. **Mark time** adds the current position to a private note. Choose a version, tie, neither or recognition as appropriate. **Save votes** exports the completed CSV. Closing the page clears unsaved answers. Score the downloaded CSVs in place of the blank ones. The page holds no key and sends nothing.

Keep the note with its timestamp. Check the recording for a pronunciation or playback issue before changing prose. Try the smallest repair on the actual passage. Then test the proposed lesson on a different situation, keeping the old instruction as a control.
