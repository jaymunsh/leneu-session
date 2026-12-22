# leneu-session

Keep long Claude Code work moving across `/clear`, without writing handoffs by hand.

한국어 문서: [README-ko.md](README-ko.md)

Long tasks outlive a single context window. Waiting for auto-compact means summarizing at the moment you have the most to lose, and writing a handoff yourself means remembering to do it. This plugin does the bookkeeping while you work: it records every turn, saves a structured checkpoint at regular intervals, and restores the latest one when you run `/clear`.

**At a glance**

| Measure | Value |
|---|---|
| Hook time when a reply ends, 62MB / 568MB transcript | 0.5.3 256ms / 2,291ms → 0.6.0 **66ms / 67ms** (median) |
| State lost when 6 sessions end at once | 0.5.3 29/90 → 0.6.0 **0/90** |
| Injected after `/clear` (estimated tokens) | Median about 6,200, maximum about 8,200. **More than 0.5.4** (about 5,600 / 7,100) |
| What one checkpoint adds to the context | Median 2,652 tokens, maximum 5,673 (127 checkpoints from before 0.6.0) |
| 0.5.4 → 0.6.0 after `/clear` (Haiku, 5–6 runs per condition) | Broke a "don't touch" instruction 11/11 → **0/10**, answered about old commands and decisions correctly 13/22 → **20/20**, made an unapproved doc edit 5/5 → **0/5** |
| Self-test | 204/204 passed |

Measured on 2026-12-22 on an M1 Max with macOS 27.2.1 and Claude Code 2.1.354. The comparison has few runs, in situations written by the author. Methods and limits are in [docs/measurements.md](docs/measurements.md).

```
/leneu-session:leneu-init          once per project
  ... work as usual ...            turns and checkpoints are recorded for you
"새 대화 시작 추천 (/clear)"        the plugin suggests it, you decide when
/clear
.                                  any short input, and work continues
```

> **Status: 0.8.0, early.** The hooks, checkpoints and resume logic are covered by a self-test. The full interactive flow (checkpoint, `/clear`, `.`, `/compact`, interrupt) has been run in a real session in the default permission mode. For 0.6.0, resuming after `/clear` was compared a few times each with a small model. It hasn't been tested in auto mode or over a long real-world trial. Please report anything odd.

## Contents

- [Install](#install)
- [The flow in detail](#the-flow-in-detail)
- [Commands](#commands)
- [Configuration](#configuration)
- [What gets created](#what-gets-created)
- [How it works](#how-it-works)
- [Safety and privacy](#safety-and-privacy)
- [Known limitations](#known-limitations)
- [Coming from jay-session](#coming-from-jay-session)
- [Turning things off](#turning-things-off)
- [Why it works this way](#why-it-works-this-way)
- [Development](#development)

## Install

```bash
claude plugin marketplace add jaymunsh/leneu-session
claude plugin install leneu-session@leneu-session
```

Then run `/reload-plugins`, since commands and hooks are loaded at that point and `/clear` does not reload them. You install it once, not per repository. It requires Claude Code 2.1.163 or newer and `python3` (3.8 or newer), and has no other dependencies.

To update later:

```bash
claude plugin marketplace update leneu-session
claude plugin update leneu-session@leneu-session
```

The first line refreshes the cloned repository and the second refreshes what is installed. Run both, then `/reload-plugins`.

To try it without installing:

```bash
git clone https://github.com/jaymunsh/leneu-session.git
claude --plugin-dir ./leneu-session
```

**Use the full command names, or pick from the menu.** Type `/leneu` and choose the command, or type `/leneu-session:leneu-stop` in full. Short names without the `leneu-session:` prefix were unreliable in testing: one attempt returned `Unknown command`. Check the running command before pressing Enter.

## The flow in detail

```
── Session 1 ──────────────────────────────────────────
  > /leneu-session:leneu-init   turn it on for this project

  (you work)                    each turn is appended to today's log

  ~50K tokens of new context    Claude writes a checkpoint in one short
                                extra turn and replies "체크포인트 저장"
                                ("checkpoint saved")

  past 30% of the window        it answers "체크포인트 저장 · 새 대화 시작 추천 (/clear)"

  > /clear                      you type this, at a point that suits you

── Session 2 ──────────────────────────────────────────
  (the latest checkpoint and every turn after it
   are already in context)

  > .                           Claude checks the repository still matches,
                                then carries on with the next action
```

**Background subagents are waited for.** While a subagent you started in the background is still running, no checkpoint is requested and `/clear` isn't recommended, because the checkpoint would miss its result and `/clear` would drop the session that receives it. Both happen once the last subagent reports back, so the checkpoint includes its result. If a subagent never reports back, the wait ends after 8 turns. Background shell commands such as dev servers aren't waited for.

**You can run `/clear` whenever you like.** The recommendation is only a prompt. The end of a task is the best time, even if no recommendation has appeared.

**What you still do yourself:** type `/clear`, and send one message afterwards. No hook can clear a session, and a new session waits for input before Claude responds. If your message is unrelated to the earlier work, Claude ignores the restored record.

### What a checkpoint contains

Checkpoints list what the next session needs to act, not a story of what happened. Claude writes these sections, skips any that don't apply, and keeps the total under 6,000 characters:

- The current task's requirements and your corrections, **quoted verbatim**
- Confirmed facts: paths, commands, values, errors. Guesses are marked `추정:` and open questions `미확인:` (unconfirmed)
- Subagent results: the conclusion, the files it rests on, and what hasn't been applied yet
- Changed files and whether they were verified
- Decisions: what was chosen, what was rejected, and why
- Dead ends: what was tried and why it failed
- Done criteria: what has to be true for the task to count as finished
- Next actions: one to three, with file paths. What you asked for is marked `[오너 요청]` (owner's request); Claude's own ideas and anything waiting for your answer are marked `[내 제안]` (my proposal). A resumed session doesn't carry out a `[내 제안]` without approval

Done criteria keep a resumed session from stopping early or running past the goal. Dead ends matter most. `git log` tells the next session what changed, but only this record tells it which approach was abandoned.

### What happens on each kind of session start

| Start | What Claude receives |
|---|---|
| `/clear` | This terminal's latest checkpoint or handoff, plus the turns after it. With no checkpoint yet, just its own turns |
| New session | The same, with its age. If it's over 24 hours old, Claude asks whether to continue before acting on it. If other terminals in the same folder saved checkpoints in the last 24 hours, they're listed in one line each and Claude asks which to continue |
| After compaction | This chat's latest checkpoint and the turns after it, to restore decisions and dead ends the summary may have dropped. Claude carries on without briefing you. A chat with no record of its own gets nothing. A forked chat gets the original chat's record (or the folder's newest, if the original is unknown), marked as possibly another chat's |
| Resume or fork | Nothing, since the conversation is already present |
| `claude -p` | Nothing. Turns are still logged, but no checkpoints are requested |

**Several terminals on one folder.** Each record carries a session tag, and each `/clear` remembers which session it continues. A terminal's `/clear` therefore restores its own latest checkpoint or handoff and its own turns, even when another terminal saved something more recently or the session you just cleared never saved a checkpoint. Only if a terminal has no record at all does it get the folder's newest one, marked as another terminal's, and Claude asks before continuing. Worktrees have separate folders and never mix. An Orca chat picks up its own records after `/clear` too.

**Changing folders doesn't stop the recording.** If Claude runs `cd` into another folder, records still go to the project you started in. If it moves into a worktree partway through (`EnterWorktree`), that worktree is the project from then on. A brand-new worktree is turned on at the next `/clear` or new session, so nothing is recorded there until then.

**Your own words come along too.** What you said recently in the same chain of sessions is taken verbatim from the logs, up to 2,000 characters in total, in time order. This keeps an instruction like "don't touch this file" even if the checkpoint dropped it. Words already in the later turns or the checkpoint, short replies like "ok", text inserted by Orca and mail from other agents are left out. After compaction, only what you said in this chat is used. The checkpoint and later turns come first, and your words only use the leftover room.

**Claude is told to look before answering about the past.** Every restored text says to search the logs and the original transcript before answering about old commands, values or decisions, instead of relying on memory.

The checkpoint and later turns are capped at 8,000 characters, and the whole injected text, guidance included, stays under 9,500. An oversized checkpoint keeps its beginning and end, because the next actions come last, and gets a note pointing to the full record.

### Asking about past work

No command is needed. The bundled skill handles these:

- *"How did we fix that timeout last week?"* searches the logs.
- *"What did I get done this week?"* summarizes by topic.
- *"Log this one"* adds a manual entry for something the hook can't see, such as a reason or a constraint.
- *"Where did I leave off?"* finds the latest record, checks it against the repository, and briefs you.

### Using it with an Orca bot

Turned on in an Orca bot folder (`~/.orca/bots/<bot>`), it runs in bot mode: only the Home Chat and chats you opened yourself are recorded. Type `/clear` in one of them, send `.`, and it carries on. In the Home Chat you can also say "start fresh". Threads and automation chats are left alone. It's experimental; see [docs/orca-bot.md](docs/orca-bot.md).

## Commands

| Command | What it does |
|---|---|
| `/leneu-session:leneu-init` | Turns the plugin on for this project. Re-enables a stopped project and keeps its records. |
| `/leneu-session:leneu-stop` | Turns it off. Records are kept. |
| `/leneu-session:leneu-handoff [focus]` | Writes a handoff now and gives you a prompt to paste. |
| `/leneu-session:leneu-brief [--test]` | Writes a document explaining the whole project to an outside reader. |
| `/leneu-session:leneu-secure [on\|off\|add\|remove\|list]` | Masks personal data, internal addresses and words you choose in the records. |

### `/leneu-session:leneu-handoff`: a manual handoff

Checkpoints are automatic, so you only need this when you want a record right now, or when you're continuing somewhere the hooks aren't running, such as another agent or machine. The final output is one line, with an absolute path:

```
/Users/me/projects/foo/.leneu-session/handoffs/handoff-20261109-1430-6f74a221.md 읽고 검증한 뒤 이어서 진행해줘.
```

(The prompt is Korean for "read this, verify it, and continue.") You can narrow it with an argument: `/leneu-session:leneu-handoff auth refactor only`. A new handoff also resets the checkpoint interval, so you won't get a duplicate checkpoint right after it. Running it in a project that was never initialized creates the folder but leaves automatic recording off.

### `/leneu-session:leneu-brief`: explaining the project to someone else

`/leneu-session:leneu-handoff` passes on *the work in progress*. `/leneu-session:leneu-brief` explains *the project itself* to a reader who has never opened the repository, and writes `.leneu-session/project-brief.md`.

- **It stands alone.** The reader may not have the repository, so it doesn't rely on pointers like "see the README".
- **It labels its evidence.** Each claim is marked `[실행]` (ran it), `[코드]` (read the code) or `[기록]` (from logs or conversation), so a guess doesn't get passed along as fact.
- **It uses your history.** Decisions and dead ends come from the logs and handoffs, then get checked against the repository. A decision that has since been reversed is recorded as "it used to be this, now it's that".
- **It updates in place.** Later runs read only what changed since the recorded commit. Architecture decisions and pitfalls are always carried forward, because they can't be recovered from the repository.
- **`--test` checks for gaps.** A subagent reads only the brief, tries to answer how to run the project and where to start, and any gaps get filled in. This costs extra tokens, so it's off by default.

### `/leneu-session:leneu-secure`: working with sensitive material

Turn this on while working on confidential or shareable material, such as internal documents. Recording continues, but values are masked before they're written to logs, checkpoints and handoffs:

| Masked | Becomes |
|---|---|
| Email addresses | `[이메일]` |
| Phone numbers (Korean formats) | `[전화번호]` |
| Resident registration, card and account numbers | `[주민번호]`, `[카드번호]`, `[계좌번호]` |
| Private IPs, and hosts ending in `.internal`, `.corp`, `.local`, `.intra` or `.lan` | `[내부IP]`, `[내부주소]` |
| Long mixed-case tokens | `[토큰]` |
| Words you add: company, client, project or people names | `[지정어-1]`, `[지정어-2]`, … |

```
/leneu-session:leneu-secure                         turn it on
/leneu-session:leneu-secure add ACME, Project Blue  add words, separated by commas
/leneu-session:leneu-secure remove ACME
/leneu-session:leneu-secure list
/leneu-session:leneu-secure off                     turn it off; the word list is kept
```

- **Checkpoints point instead of copying.** Claude is asked to reference confidential documents by path and section rather than quote them, and to name people and companies by role.
- **It asks when unsure.** If a checkpoint or handoff contains a confidentiality marker such as `대외비`, `기밀`, `confidential` or `NDA`, you get a permission prompt before it's saved, showing how many values were masked.
- **A reminder appears at every session start** while it's on.

Patterns can't recognise confidential content written in plain prose, which is what the word list is for. Claude Code's own transcripts in `~/.claude/projects/` still hold the full conversation. This mode only covers the records this plugin writes.

## Configuration

Create `.leneu-session/config.json` if you need to. Every key is optional, and invalid values fall back to the defaults.

| Key | Default | Meaning |
|---|---|---|
| `context_window` | `1000000` | Context window size in tokens. Without this key, the size Claude Code reports is used (2.1.345 or newer), and `1000000` on older versions. |
| `clear_recommend_pct` | `30` | Recommend `/clear` at the end of the first turn past this percentage of the window, then at each later checkpoint. |
| `checkpoint_every_pct` | `5` | Request a checkpoint each time context grows by this percentage of the window. On windows smaller than 1M, checkpoints are at least 20K tokens apart. |
| `keep_log_days` | `0` | Delete daily logs older than this many days at session start. `0` keeps them forever. |
| `keep_handoffs` | `0` | When `/leneu-session:leneu-handoff` runs, keep only this many newest handoffs and delete the rest. `0` keeps them all. |

With the defaults, a checkpoint is requested about every 50K tokens, and the recommendation appears at the end of the first turn past 300K. Hooks only run between turns, so one long turn can overshoot the threshold.

On 1M-window models auto-compact fires at about 37–40% (367K–400K), so the 30% recommendation comes first. The point is Claude Code's auto-compact window (`modelSettings.<model>.autoCompactWindow` in `~/.claude/settings.json`, or `CLAUDE_CODE_AUTO_COMPACT_WINDOW`) minus a 33K buffer: `400000` compacts at about 367K. Check it with `/context`. Keep it above 300K, or the recommendation never comes first. Compaction while you're away (200K or more, idle about an hour) can't be headed off by a recommendation; the checkpoints written every 5% and the restore right after compaction cover it.

**On a 200K window**, the defaults recommend `/clear` past 60K and request a checkpoint about every 20K. If that's too early for you, raise the percentage. With Claude Code older than 2.1.345, also set the window size, or auto-compact may fire before any recommendation appears:

```json
{"context_window": 200000, "clear_recommend_pct": 45}
```

### Why these defaults

The measurements behind 5% and 30% are in [docs/evidence.md](docs/evidence.md). Checkpoints are written at intervals because the record has to exist *before* something goes wrong, and an interrupted session may never get another chance. They're written by the session already running because it holds the full context and reads it from the prompt cache, at roughly a tenth of the input cost of starting a separate one.

## What gets created

Nothing until you run a command that needs it.

```
<your project>/.leneu-session/
├── .gitignore              # contains *, so the whole folder stays out of git
├── logs/YYYY-MM-DD.md      # turns and checkpoints, append-only (see keep_log_days)
├── handoffs/handoff-*.md   # from /leneu-session:leneu-handoff, named with the session (see keep_handoffs)
├── project-brief.md        # from /leneu-session:leneu-brief, updated in place
├── config.json             # optional
├── secure.json             # /leneu-session:leneu-secure state and word list
├── hook-errors.log         # hook failures, reported at next session start
├── hook-errors.old.log     # failures already reported
├── disabled                # present while /leneu-session:leneu-stop is in effect
├── .state.json             # read position and token baseline per session
└── .pending-checkpoint-<session>.md  # brief stop for a checkpoint on its way to the log, one per session
```

A log looks like this, with its labels in Korean (`요청` request, `결과` result, `변경` changed, `도구` tools, `위임` delegated):

```markdown
## 2026-11-09 14:02 turn session=6f74a221 model=opus-5-5/medium
**요청:** Fix the bug in add()
**결과:** Changed the subtraction to addition. Tests pass.
**변경:** /path/to/calc.py
**도구:** Read, Agent, Edit, Bash
**위임:** Explore Find where add() is called

## 2026-11-09 14:15 checkpoint tokens=147000 session=6f74a221
**원본:** /path/to/transcript.jsonl
### 다음 액션
1. ...
```

Logs split by day and are never rewritten. Each turn keeps up to 400 characters of the request (without the text Orca puts in front of it) and the last 600 of the result, because conclusions come at the end. The header names the model and reasoning effort of the turn's last reply. A `**위임:**` line lists each subagent's type and short description, not its full prompt. The `**원본:**` line points to the full transcript if you need more.

## How it works

One Python script, six hooks.

| Hook | Fires when | What it does |
|---|---|---|
| `Stop` | Each turn ends | Logs new turns, moves a finished checkpoint into the log, and asks for a new checkpoint when one is due and no background subagent is running |
| `SessionStart` | A session starts | Recovers a checkpoint left behind by an interrupted session, prunes old logs if configured, injects the context from the table above, reports hook errors, and enables new git worktrees |
| `PreToolUse` (`Write`) | Before a file write | Auto-approves only the plugin's own checkpoint and handoff files. In secure mode, masks their content first and asks when it finds a confidentiality marker |
| `PreCompact` | Before compaction | Measures the context size and idle time. The summary itself is left to Claude Code |
| `PostCompact` | After compaction finishes | Logs those numbers and where the uncompacted transcript lives. A compaction that failed or was cancelled is not logged |
| `SessionEnd` | A session ends, including `/clear` | Logs a turn you interrupted with Esc, which `Stop` never saw |

Some design decisions worth knowing:

- **Context size comes from the transcript.** Hooks aren't told the context percentage, so the script sums the last main response's `input_tokens`, `cache_creation_input_tokens` and `cache_read_input_tokens`. Subagent usage is excluded, and a drop in the total is treated as compaction.
- **Prompts typed while Claude works are logged.** They're stored as `queued_command` attachments rather than user entries, so earlier versions missed them.
- **Running subagents come from the `Stop` input's `background_tasks`.** Background Bash commands and monitors aren't waited for, since they're often dev servers that never finish.
- **It leaves the compaction summary alone.** Whatever a `PreCompact` hook prints becomes instructions for the summary, so the hook prints nothing. Shaping the summary like a checkpoint was tried and dropped, since no one has measured whether it helps.
- **Restore text stays under 9,500 characters.** Hook output over 10,000 characters is moved to a file and only the first 2,000 reach Claude, which would cut off the next actions at the end.
- **Your words are picked by rules, not by a model.** If it isn't clear who said something, it's left out. Missing a sentence is better than presenting someone else's words as yours.
- **Checkpoints use `additionalContext`, not `decision: block`.** A block gets stored in the transcript as a hook error, and models then wrote about that "error" in their checkpoints.
- **Two steps keep the log format safe.** Claude writes to a temporary file, and the hook adds the header and timestamp when moving it into the log. Any `#` or `##` headers in the body get demoted so they can't look like new log sections. Code blocks are left alone.
- **Hooks never block your work.** Every failure is caught, logged and reported later, and the script always exits 0. A failed `/clear` restore is reported right away.
- **A malformed transcript doesn't stop recording.** The read position is saved even when a step fails, so the same turns aren't logged repeatedly.
- **If the read position is unknown, only the last turn is logged.** This covers a damaged state file, turning the plugin on mid-session, and forks. Logs can't be edited, so a missing turn is better than duplicated or unwanted ones.
- **Only the new part of the transcript is read.** The script saves where it stopped and reads from there. If the entry at that position isn't the one it saved, it reads the whole file again.
- **Sessions that end at the same time don't lose state.** The folder is locked only while saving, and each session updates only its own entry in the latest state. If the lock can't be taken within 0.5 seconds, that save is skipped and reported as a hook error.
- **The script waits briefly for the transcript.** The last response may not be on disk when `Stop` fires, so it waits up to 2 seconds. Otherwise token counts lag by a turn and results come out empty.
- **Git worktrees are handled for you.** The folder is gitignored and so missing from new worktrees. If the main checkout has the plugin on, a new worktree gets its own folder and a copy of the config. Worktrees don't share logs.
- **The project is found by walking up from the working directory,** stopping at the nearest `.git` or your home folder. The home folder itself is never used, even if a `.leneu-session/` folder exists there.

## Safety and privacy

- **Off by default.** Nothing is recorded in a project until you run `/leneu-session:leneu-init`. It refuses to run in your home folder, where it would apply to every folder below it.
- **Stays local.** The plugin sends nothing anywhere itself. The restored record does enter your Claude conversation as context.
- **Excluded from git.** The folder contains its own `.gitignore`. Logs can quote your prompts and results, so keep it that way unless you mean to share them.
- **Narrow auto-approval.** Only `.pending-checkpoint-<session>.md` files directly in the folder and direct `handoff-*.md` children of `handoffs/` are approved, and paths are resolved first so symlinks can't point elsewhere. Your own deny and ask rules still apply.
- **Limited secret masking.** Records always mask common formats: `sk-…`, `ghp_…`, `github_pat_…`, `AKIA…`, `Bearer …` and `xoxb-`/`xoxp-…`. A password pasted without a recognizable format is not masked. For personal data and confidential material, use `/leneu-session:leneu-secure`.
- **A committed `.leneu-session/` turns the plugin on.** The folder's presence is the switch, so a repository that commits it activates the plugin and has its contents injected, much like a `CLAUDE.md`.
- **Your settings are untouched.** Hooks ship inside the plugin, and `settings.json` isn't changed.

## Known limitations

- **`/clear` is manual.** No hook can run it.
- **Resuming takes one input.** A new session waits for you, so `.` or any short message is required.
- **Checkpoints are visible and cost tokens.** Each one adds a short turn. Adjust `checkpoint_every_pct` if that's too frequent.
- **Your words are only as complete as the log.** Requests are cut at 400 characters, so the end of a long instruction can be missing. Text that another program types into the terminal can't be told apart from yours.
- **The model adds the `[오너 요청]` labels, so they can be wrong.** In testing, 1 of 15 checkpoints had a wrong one. Older checkpoints have no labels.
- **A fresh `claude` can't tell which terminal it continues.** It restores the newest record and lists the other terminals' recent work, so Claude asks before continuing. After a `/clear`, each terminal follows its own chain.
- **Before 2.1.345, Claude Code doesn't report the window size.** Set `context_window` yourself on those versions.
- **Non-interactive detection relies on an undocumented value.** `CLAUDE_CODE_ENTRYPOINT` is `sdk-cli` under `claude -p`. If it's missing, the session is treated as interactive.
- **Other agents aren't supported yet.** Claude Code comes first, with Codex and others possible later. `/leneu-session:leneu-handoff` already produces a plain file any agent can read.

Skill and command instructions are written in Korean. Claude replies in whatever language you use, though some fixed lines and log labels stay Korean.

## Coming from jay-session

leneu-session succeeds [jay-session](https://github.com/jaymunsh/jay-claude).

| | jay-session | leneu-session |
|---|---|---|
| Handoff | Manual `/jay-new` | Automatic checkpoints, with `/leneu-session:leneu-handoff` when you want one |
| After `/clear` | Injects a path, then Claude reads the file | Injects the record and later turns directly |
| `/clear` timing | Your call | A recommendation at a configurable threshold |
| Log | Monthly `devlog.md` | Daily files, always part of the resume |
| Location | `.claude/session/` | `.leneu-session/` |

Disable jay-session when you switch, because running both means overlapping hooks. Existing `.claude/session/` files aren't migrated and stay where they are.

```bash
claude plugin disable jay-session@jay-claude
```

## Turning things off

```
/leneu-session:leneu-stop   stop recording here and keep the records
/leneu-session:leneu-init   turn it back on
```

Turns made while it's off are never logged, including after you turn it back on. To delete everything for a project, remove its `.leneu-session/` folder. To remove the plugin:

```bash
claude plugin uninstall leneu-session@leneu-session
```

This removes the hooks and commands. Files already written to your projects stay.

## Why it works this way

[docs/evidence.md](docs/evidence.md) collects the sources behind the design, quoted and checked: Anthropic's context engineering guidance, Chroma's context rot report, the short-context paper, and papers that measured how compaction loses instructions and records. It also has the measurements from real sessions that set the defaults, and the popular claims that couldn't be verified.

## Development

```bash
python3 scripts/session_hook.py --selftest
claude plugin validate .
```

All the logic and its tests live in `scripts/session_hook.py`. The design is in [docs/superpowers/specs](docs/superpowers/specs/2026-11-09-leneu-session-design.md) and the implementation plan in [docs/superpowers/plans](docs/superpowers/plans/2026-11-09-leneu-session.md), both in Korean.

## License

MIT
