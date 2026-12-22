# How leneu-session works

한국어: [how-it-works-ko.md](how-it-works-ko.md)

## What a checkpoint contains

Up to 6,000 characters, skipping sections that don't apply:

- The current task's requirements and your corrections, quoted verbatim
- Confirmed facts: paths, commands, values, errors. Guesses are marked `추정:` and open questions `미확인:`
- Subagent results, changed files and whether they were verified
- Decisions (chosen, rejected, why) and dead ends (tried, why it failed)
- Done criteria
- One to three next actions. What you asked for is marked `[오너 요청]`. Claude's own ideas and anything waiting for your answer are marked `[내 제안]`, and a resumed session doesn't carry those out without approval

**Background subagents are waited for.** While one is running, no checkpoint is requested and `/clear` isn't suggested, because the result would be lost. The wait ends after 8 turns if a subagent never reports back. Background shell commands such as dev servers aren't waited for.

## What each kind of start receives

| Start | What Claude receives |
|---|---|
| `/clear` | This terminal's latest checkpoint or handoff, plus the turns after it. With no checkpoint yet, just its own turns |
| New session | The folder's newest record with its age, and one line for each other terminal that saved a checkpoint in the last 24 hours |
| After compaction | This chat's latest checkpoint and the turns after it. A chat with no record of its own gets nothing. A forked chat gets the original chat's record, marked as possibly another chat's |
| Resume or fork | Nothing, since the conversation is already present |
| `claude -p` | Nothing. Turns are still logged, but no checkpoints are requested |

- **Several terminals on one folder don't mix.** Each record carries a session tag, and `/clear` finds the session you just closed by the Claude Code process it ran in. If that session can't be found or never left a record, the terminal gets the folder's newest one with a note that it's from, or may be from, another terminal, and Claude asks before continuing.
- **Work taken over from another terminal stays findable.** If a new terminal continued an earlier record and you type `/clear` before it saves its own checkpoint, Claude gets the terminal's own turns and the file and heading of that first record, to read first if the work continues it. The record itself isn't injected again.
- **Your own words come along.** Up to 2,000 characters of what you recently said in the same chain of sessions are added verbatim, if there's room. Short replies, text inserted by Orca and mail from other agents are left out, and so is anything whose speaker isn't clear.
- **Claude is told to search before answering about the past,** in the logs and the original transcript.
- **The injected text stays under 9,500 characters.** Claude Code moves longer hook output to a file and passes on only the first 2,000. An oversized checkpoint keeps its beginning and end.

## Folders and worktrees

- The project is found by walking up from the folder you started in, stopping at the nearest `.git` or your home folder. The home folder itself is never used.
- If Claude runs `cd` into another folder, records still go to the project you started in.
- A new git worktree gets its own `.leneu-session/` and a copy of the settings if the main checkout has the plugin on. Logs aren't shared. If Claude enters a new worktree partway through a chat (`EnterWorktree`), recording there starts at the next `/clear` or new session.

## When auto-compact comes first

On 1M-window models auto-compact fires at about 367K–400K tokens, after the 30% suggestion. The point is Claude Code's auto-compact window (`modelSettings.<model>.autoCompactWindow` in `~/.claude/settings.json`, or `CLAUDE_CODE_AUTO_COMPACT_WINDOW`) minus 33K. Keep it above 300K, or the suggestion never comes first. Compaction while you're away (200K or more, idle about an hour) can't be headed off; the checkpoints every 5% and the restore after compaction cover it.

## Hooks

| Hook | What it does |
|---|---|
| `Stop` | Logs new turns, moves a finished checkpoint into the log, asks for a new one when due |
| `SessionStart` | Recovers a checkpoint left by an interrupted session, prunes old logs if configured, injects the context above, reports hook errors, turns on new worktrees |
| `PreToolUse` | Auto-approves only the plugin's own checkpoint and handoff files, and masks keys in them. In an Orca bot's Home Chat, notes `new-chat` |
| `PreCompact`, `PostCompact` | Log the size and idle time of a finished compaction and where the full transcript is. The summary is left to Claude Code |
| `SessionEnd` | Logs a turn you interrupted with Esc, which `Stop` never saw |

- **Hooks never block your work.** Failures are logged and reported at the next session start, and the script always exits 0.
- **Context size comes from the transcript:** the last main response's input and cache tokens, without subagents.
- **Only the new part of the transcript is read.** If the read position is unknown, only the last turn is logged, because a missing turn is better than duplicates.
- **State is saved under a lock,** so sessions that end at the same time don't lose it. If the lock can't be taken within 0.5 seconds, that save is skipped and reported.
- **Claude writes checkpoints to a temporary file,** and the hook adds the header and time when moving them into the log. The path is resolved first, so a symlink can't point elsewhere.
