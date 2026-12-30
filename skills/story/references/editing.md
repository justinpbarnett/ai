# Editing and continuity

## What to leave alone

Work from the supplied text and the latest accepted decisions. Mark exact lines, POV, tense, chronology, relationships, uncertainty, intentional omissions, voice and limits of this pass. Preserve facts and the difference between what happened, what someone believes and what a reader or viewer can infer. An awkward sentence may be the most accurate thing this person has ever said.

- **Reader response.** Locate the moment your interest, expectation or understanding changed. Describe what you believed just before and just after. Separate an observation from a guess at its cause. Give the most useful finding first, quote only what is needed and stop before a rewrite if the writer wants diagnosis.
- **Developmental edit.** Read for what the whole promises and what it actually delivers. Reverse-outline the relevant span from the pages. Where did a decision stop having consequences, a relationship change offstage or a reveal answer the wrong question? Try moving, losing or lengthening a scene before replacing the premise. Check the repaired version downstream.
- **Line edit.** Put the writer’s sentence next to the smallest change that solves the problem. Read the neighboring paragraph with both. If restoring the original loses nothing, keep it. A speaker cue can often go before or after the existing line. Try both and listen to the timing. Protect local idiom, unspoken connections, comic delay and the unfashionable thing only this voice would say. Return just the revised passage when requested.
- **Copyedit or proof.** Stay at the requested level. Check names, time, distances, spelling, punctuation, referents, and any specified house style. Preserve deliberate dialect, fragments and usages. Flag a consequential ambiguity instead of quietly settling it.
- **Script edit.** Track where everyone is, what the audience sees or hears and what each person can know. If the exchange works but the scene drags, try a later entrance or an earlier cut. Preserve speaker cues, scene IDs, production marks and protected lines. [Check the pages in the delivery format](screenwriting.md#format-and-check-the-pages).

For a blocked draft, go to the last action you believe. What move is the plan forcing next? Try the obvious refusal, the other person’s version or the scene half a chapter later. If the later scene works without the bridge, the missing transition may be short. If it depends on a change of heart, give that change real time.

When [reader notes disagree](animation.md#read-the-notes), put the proposed fixes aside and locate the passages that prompted them. What did each reader actually report, and where? If all you have are proposed fixes, a common cause is a guess. Look upstream for where the expectation formed. Try one change in context and check what the original did better. The writer decides which effects to keep.

Before calling something a dropped thread, find the words that [promise a return](animation.md#what-deserves-a-return). An encounter may have told us all we needed about someone. “I’d go back in May and ask” promises an attempt. “By May I’d have his name” promises a discovery. Protect the exact commitment and leave the rest open.

When an outline says the city surrenders, the crew mutinies or the family forgives her, find the first person who acts. What can that person do, what would it cost to refuse, and who is still free to say no? Check that the people, evidence and means of acting can reach one another in time. For a chain of exchanges, count what changes hands. Read each proposed version on its own, without borrowing a motive from an alternative.

## Sustaining a longer work

Use the writer's existing files and habits first. For short local work, keep context in memory. When a long project needs durable notes, keep them separate from the manuscript and proportional to the risk. Avoid creating a project or changing canon during an experiment.

1. Before a section, read its neighboring pages and the relevant decisions. Find what is physically true, who believes otherwise, how long since the last scene, and the private work that continued offstage.
2. While writing, keep the provisional future negotiable. Follow discoveries through the affected chapters. For a mystery, track when a fact becomes true, when each character can know it and when the reader first has a fair chance.
3. After the section, record only changes that later writing could get wrong. Give the source scene for a hard fact. Keep alternatives and unresolved questions labeled. An abandoned variant has no authority.
4. On a long job, work in coherent sections with a usable stopping point and enough state to resume. Track actual word counts and remaining scope. Continue through the requested extent when possible. Call a sample a sample and identify any work still open.

For example, a single note can be enough.

> Ch. 6, ferry. Jo returned the brass key to Lin. The reader saw the handoff. Sal still thinks Jo has it. The next crossing is Friday. Open question — does the duplicate work?

If the writer changes the handoff, find every later use of the key, every accusation it motivates and the scene in which the reader learns the truth. Update only the affected passages within scope. If asked only to flag problems, list the dependencies and leave the manuscript untouched.

If the story revisits an incident through several eyes, put those passages side by side. [Pixar’s Patrick Lin and Brian Boyd](https://blog.siggraph.org/2024/07/creating-different-worlds-in-cinematography.html/) describe revisiting the staging of shared events across episodes of *Win or Lose*. Check positions, times and lines that both people heard. Preserve differences in attention and any deliberate conflict between accounts.

## Verify the delivery

Reread the final version against the actual request. Count the text using the requested unit. Check the exact position and punctuation of locked language, including first and last lines. Keep the author’s spelling and typography where protected. Check that an edit didn’t resolve an uncertainty, explain a joke, invent a motive or add an ending. When the draft needs no change, say so or return it intact as the requested format permits.

Use [check.py](../scripts/check.py) from the skill directory with a plain text file containing just the requested unit, or pass `-` for standard input. It uses whitespace-separated words and literal substrings. Use the writer’s counting convention if it differs.

```sh
python3 scripts/check.py passage.txt --min 240 --max 320 --first "At noon" --keep "Muir" --last "I went."
```

Check exactly what the limit applies to. A dialogue budget may exclude narration, and a title may sit outside the story. If long, cut a specific repeated thought or unnecessary transition, then measure again. If short on an edit, give an existing thought time instead of inventing a new fact. Preserve dialect even when a grammar checker would flag it. When requirements genuinely conflict, name the conflict and protect the writer's meaning. Check the final version after every cut.

Where an outcome depends on a rule or a physical fact, check the evidence before giving a verdict. Pause just before the disputed event. From what has happened so far, what would a reader reasonably expect to be possible? Establish the time, position, knowledge or amount that matters. Compare that with the words that follow. If they agree, leave them alone. Make sure your judgment follows from the comparison.

For a calculation that carries the scene, write the sum in one unit and check it with a calculator or short program when available. Give each trip its own line. A reply needs the outward journey, time for someone to act and the journey back. Distinguish the event from the moment a character learns of it. For moving bodies, compare positions at the same instant. Check the result against the exact claim, including words like ‘first’, ‘until’ and ‘after’. Keep the working out of the prose unless the reader wants to do the sum too.
