# Using leneu-session with an Orca bot

한국어: [orca-bot-ko.md](orca-bot-ko.md)

**Experimental.** Checked with Orca 1.4.281 and Claude Code 2.1.334. If Orca changes, bot mode may stop working. In that case it stops recording; it doesn't post stray text into threads.

Checked on a real bot on 2026-12-02: logging and checkpoints in the Home Chat, the new Home Chat picking up the work after "start fresh" (including one that started 3 minutes after `new-chat`), and chats other than the Home Chat left untouched. Restore after compaction hasn't been checked on a bot yet.

Resuming after `/clear` (0.7.0), 2026-12-22: how Orca opens the new conversation was checked in the code of Orca 1.4.316 and in the records of 5 Home Chats that had already been cleared. With Claude Code 2.1.354 started the same way, the Home Chat picked up the work and a thread starting at the same moment received nothing. Typing `/clear` in a real bot chat hasn't been tried yet.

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
| When the context grows | "새 대화 시작 추천 (/clear)" (start a new chat) | "새 대화 시작 추천 (/clear)" | Nothing added |
| Picking up the work | Right after `/clear` | Right after `/clear`, or in the new Home Chat opened by `orca bot new-chat` | No |
| Restore after compaction | Yes | Yes | No |

- **Only the Home Chat is recorded.** A chat woken by a Slack, GitHub or Linear thread or by an automation posts its last reply outside as is. So that chat gets no logging, no checkpoint requests and no notices.
- **Only your words are logged as the request.** Orca puts its own text in front of your message, and that part is stripped. Mail from other agents is logged but never restored as something you said.
- **In the Home Chat, type `/clear`, then send `.`.** The new conversation starts with your next message. It gets the latest checkpoint and the turns after it, and carries on without asking first. It's still the same Orca chat, so reports from Orca workers you started keep coming to it. Orca refuses `/clear` while the bot is replying, or while a question or background task is pending.
- **Saying "start fresh" works too.** The bot runs `orca bot new-chat` to open a new Home Chat, which picks up the work the same way on your next message. After 24 hours it no longer does. The bot runs this only when you ask.
- A new Home Chat opened any other way receives nothing.

## How it tells them apart

- **Bot mode:** `CLAUDE_CODE_ENTRYPOINT=orca` and a folder under `~/.orca/bots/`. Orca workers running in ordinary projects don't count.
- **Home Chat:** the chat's current name, the last one Orca wrote into the transcript, is `Home`. A Home Chat forked by Orca starts with a copy of the old chat, then gets `Home (fork)` and then `Home`, so the hook reads the transcript from the end. A chat renamed away from `Home` stops being treated as the Home Chat. Automation chats get other names, such as `Tidy-up` or `Look around`. A chat with no name yet isn't treated as the Home Chat.
- **A new Home Chat starting:** its transcript file doesn't exist yet at that point, so the hook checks whether the chat title it receives (`session_title`) is `Home`. If no title arrives, it checks whether the chat's Orca id (`ORCA_AGENT_SESSION_ID`) is the Home Chat id that `orca bot chats` reports. It asks only for a Home Chat that was cleared, or when a `new-chat` marker is waiting.
- **Spotting `/clear`:** Orca doesn't pass `/clear` to Claude Code. It ends the process and starts a new one with a new `session_id` on your next message. The hooks see `SessionEnd` with `other` and `SessionStart` with `startup`, so `/clear` itself isn't visible. The Orca id stays the same, though, so the hook keeps the Home Chat's Orca id in its state and links a new conversation that starts with the same id. Threads have other ids and receive nothing.
- **Spotting `new-chat`:** the PreToolUse hook runs only for this command, through the condition `Bash(*bot new-chat*)`. Other Bash calls don't start the script.

## Known limits

- If the bot runs `new-chat` before finishing its first turn, the chat isn't known to be the Home Chat yet, and the new chat doesn't pick up the work.
- After updating to 0.7.0, the Home Chat has to finish one reply before its Orca id is saved. A `/clear` before that doesn't pick up the work.
- A Home Chat rewound to its first message, or switched to another agent and back, may also start again with the same id and receive the earlier record as if it had been cleared.
- If no chat title arrives and the Orca CLI doesn't answer when the new Home Chat starts, it doesn't pick up the work. Injecting into a chat that might not be the Home Chat could let a thread take over the Home Chat's work and post it outside, so missing the handover is the safer failure.
