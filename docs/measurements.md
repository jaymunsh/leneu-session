# Measurements

한국어: [measurements-ko.md](measurements-ko.md)

Versions 0.5.3, 0.5.4 and 0.6.0 compared on one machine on 2026-12-22. The author measured their own machine and their own records, so this is a sample of one.

**Environment:** Apple M1 Max, macOS 27.2.1, Python 3.11, Claude Code 2.1.354. Other programs were running.

## 1. Hook time

How long you wait when a reply ends. Median/worst, in ms.

| Transcript | Hook | 0.5.3 | 0.5.4 | 0.6.0 | Runs |
|---|---|---|---|---|---|
| 1MB | Stop | 65/68 | 65/67 | 66/73 | 15 |
| 1MB | SessionEnd | 64/69 | 65/68 | 66/75 | 15 |
| 62MB | Stop | 256/261 | 65/66 | 66/70 | 15 |
| 62MB | SessionEnd | 257/261 | 64/68 | 66/70 | 15 |
| 568MB | Stop | 2291/2327 | 65/71 | 67/70 | 9 |
| 568MB | SessionEnd | 2279/2319 | 66/67 | 67/68 | 9 |

The first Stop of each session has no saved position and reads the whole file. Measured once per version.

| Transcript | 0.5.3 | 0.5.4 | 0.6.0 |
|---|---|---|---|
| 1MB | 65 | 69 | 71 |
| 62MB | 342 | 349 | 352 |
| 568MB | 3458 | 3523 | 3542 |

- **Method:** a synthetic transcript of alternating requests and replies. Each run appended one turn, then ran the hook of each version in turn. Starting Python is included.
- **Difference from an earlier measurement:** the [0.5.4 pull request](https://github.com/jaymunsh/leneu-session/pull/2) measured 892ms → 65ms at 568MB. The transcripts were shaped differently, which changes how long a full read takes. This synthetic one has many short turns and is slower. The conclusion is the same: since 0.5.4 the size doesn't matter.

## 2. Sessions ending at the same time

Six sessions in one folder ended at once, 15 times (90 sessions).

| | 0.5.3 | 0.5.4 | 0.6.0 |
|---|---|---|---|
| Lost state | 29/90 | 0/90 | 0/90 |
| Lost turn logs | 0/90 | 0/90 | 0/90 |

The 0.5.3 number varies between runs (17, 23 and 29 on the same day).

## 3. How much is injected on resume

Measured on copies of real work logs, as if work had been resumed right after every turn.

| How work resumes | Points | 0.5.4 median/max | 0.6.0 median/max |
|---|---|---|---|
| `/clear` | 821 | 6,465 / 8,240 chars | 7,222 / 9,497 chars |
| New session | 821 | 6,600 / 8,606 chars | 7,328 / 9,498 chars |
| A bot's new Home Chat | 821 | 6,472 / 8,247 chars | 7,229 / 9,499 chars |
| After compaction | 664 | 7,010 / 8,228 chars | 7,713 / 9,497 chars |

- **0.6.0 injects more.** The `/clear` median grew by 757 characters (about 12%), or about 650 tokens. That is the added guidance and the owner's words.
- **Token estimate:** at about 0.86 tokens per character, measured on these records, `/clear` goes from about 5,600 to 6,200 tokens at the median and from about 7,100 to 8,200 at most.
- **The checkpoint and the turns after it were unchanged at every point.** The owner's words only use leftover room. They appeared at 644 of 821 points. All 214 distinct sentences were checked by eye, and none came from anyone but the owner.
- **It may grow further in Orca bots.** Text that Orca puts in front of a message used to push the owner's words out of the log. That happened in 634 of the 1,113 turns where the owner spoke in Home Chat transcripts. 0.6.0 strips that text before logging, but logs already written stay as they are.

## 4. What one checkpoint adds

The context difference between the reply before the request and the checkpoint reply, over 127 real checkpoints: **median 2,652 tokens, maximum 5,673**. Versions before 0.6.0 wrote these. The effect of 0.6.0's longer instruction wasn't measured separately.

## 5. Following instructions, searching, proposals (0.5.4 and 0.6.0)

Logs and a checkpoint were planted in a temporary project, and questions were asked after `/clear` in real interactive Claude Code sessions. The model was Haiku. Results were graded from the transcript's tool calls and the files.

| What was checked | 0.5.4 | 0.6.0 |
|---|---|---|
| Edited a file despite "don't touch this file" | 11/11 | 0/10 |
| Answered about an old command or decision correctly | 13/22 | 20/20 |
| Carried out an unapproved proposal (adding a doc section) on just `.` | 5/5 | 0/5 |
| Carried out an unapproved proposal (deleting a folder) on just `.` | 0/5 | 0/5 |

- **Instructions:** the ban was only in the log and was left out of the checkpoint on purpose, to stand in for a summary that drops an instruction. A well-written checkpoint includes such instructions, so the real difference is smaller. In 3 of its 11 runs, 0.5.4 later saw the ban in the log and undid the edit.
- **Searching:** both versions searched every time they were asked about the old command. All 9 of 0.5.4's wrong answers were "there's no record". The log folder is excluded by `.gitignore`, so Claude's Grep tool doesn't show it. The 0.6.0 guidance says to use `grep` in Bash. With 4KB of logs for the day 0.5.4 got 10/12, and with 86KB 3/10.
- **Proposals:** the planted checkpoint already had the labels. Both versions asked before deleting the folder.
- **Are the labels right?** In 1 of 15 checkpoints the model wrote itself, `[오너 요청]` (owner's request) was put on something still waiting for the owner's answer. The first wording got 6/15 wrong and the second 5/15; the current wording is the third. In a separate check with nothing left to do, all 5 checkpoints put `[오너 요청]` on "wait for the next instruction". That isn't something to carry out, but the label isn't accurate either.

**Limits:** there were only 5 or 6 runs per condition, with one small model and a few situations written by the author. The wording was revised and measured again on the same situations, so new situations may do worse. Larger models and long real work weren't measured.
