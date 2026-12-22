# Using leneu-session with an Orca bot

한국어: [orca-bot-ko.md](orca-bot-ko.md)

**Experimental.** Checked with Orca 1.4.281 and Claude Code 2.1.334. If Orca changes, bot mode may stop working. In that case it stops recording; it doesn't post stray text into threads.

Checked on a real bot on 2026-12-02: logging and checkpoints in the Home Chat, the new Home Chat picking up the work after "start fresh" (including one that started 3 minutes after `new-chat`), and chats other than the Home Chat left untouched. Restore after compaction hasn't been checked on a bot yet.

## Turning it on

Run `/leneu-init` in the bot's chat, or turn it on from a terminal in the bot folder:

```bash
cd ~/.orca/bots/<bot> && python3 <plugin path>/scripts/session_hook.py --init
```

Turned on in a bot folder (`~/.orca/bots/<bot>`), it runs in bot mode with no extra setting. The message printed on init says so.

## How it differs

| | Plain Claude Code | Bot Home Chat | Bot thread or automation chat |
|---|---|---|---|
| Turn logs, checkpoints | Yes | Yes | No |
| When the context grows | "새 대화 시작 추천 (/clear)" | "새 대화 시작 추천" (start a new chat) | Nothing added |
| Picking up the work | Right after `/clear` | In the new Home Chat opened by `orca bot new-chat` | No |
| Restore after compaction | Yes | Yes | No |

- **Only the Home Chat is recorded.** A chat woken by a Slack, GitHub or Linear thread or by an automation posts its last reply outside as is. So that chat gets no logging, no checkpoint requests and no notices.
- **Only your words are logged as the request.** Orca puts its own text in front of your message, and that part is stripped. Mail from other agents is logged but never restored as something you said.
- **Say "start fresh" instead of `/clear`.** Nobody types `/clear` in a bot chat. When you ask, the bot runs `orca bot new-chat`. The new Home Chat starts when you send your next message, even just `.`, and it gets the latest checkpoint and carries on without asking first. After 24 hours it no longer picks up the work.
- A Home Chat opened any other way, such as by an Orca restart, receives nothing.

## How it tells them apart

- **Bot mode:** `CLAUDE_CODE_ENTRYPOINT=orca` and a folder under `~/.orca/bots/`. Orca workers running in ordinary projects don't count.
- **Home Chat:** the chat's current name, the last one Orca wrote into the transcript, is `Home`. A Home Chat forked by Orca starts with a copy of the old chat, then gets `Home (fork)` and then `Home`, so the hook reads the transcript from the end. A chat renamed away from `Home` stops being treated as the Home Chat. Automation chats get other names, such as `Tidy-up` or `Look around`. A chat with no name yet isn't treated as the Home Chat.
- **A new Home Chat starting:** its transcript file doesn't exist yet at that point, so the hook checks whether the chat title it receives (`session_title`) is `Home`. If no title arrives, it checks whether the chat's Orca id (`ORCA_AGENT_SESSION_ID`) is the Home Chat id that `orca bot chats` reports. It asks only when a `new-chat` marker is waiting.
- **Spotting `new-chat`:** the PreToolUse hook runs only for this command, through the condition `Bash(*bot new-chat*)`. Other Bash calls don't start the script.

## Known limits

- If the bot runs `new-chat` before finishing its first turn, the chat isn't known to be the Home Chat yet, and the new chat doesn't pick up the work.
- If the Orca CLI doesn't answer when the new Home Chat starts, it doesn't pick up the work. Injecting into a chat that might not be the Home Chat could let a thread take over the Home Chat's work and post it outside, so missing the handover is the safer failure.
