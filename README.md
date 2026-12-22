# leneu-session

Keep long Claude Code work moving across `/clear`, without writing handoffs by hand.

한국어: [README-ko.md](README-ko.md)

- **It records as you work.** Every turn goes into a daily log in your project.
- **It saves checkpoints.** As the context grows, Claude writes down the requirements, decisions, dead ends and next actions.
- **It picks up after `/clear`.** The latest checkpoint and the turns after it are already in the new conversation, so `.` is enough to continue.

## Install

```bash
claude plugin marketplace add jaymunsh/leneu-session
claude plugin install leneu-session@leneu-session
```

Then type `/reload-plugins` in Claude Code. You install it once, not per project. It needs Claude Code 2.1.163 or newer and `python3` 3.8 or newer.

To update, run these and type `/reload-plugins` again:

```bash
claude plugin marketplace update leneu-session
claude plugin update leneu-session@leneu-session
```

## Use

1. **Turn it on** once in each project: `/leneu-session:leneu-init`
2. **Work as usual.** About every 50K tokens of new context, Claude spends one short turn on a checkpoint and answers `체크포인트 저장` ("checkpoint saved").
3. **Type `/clear`** when it suits you. Past 30% of the context window the answer becomes `체크포인트 저장 · 새 대화 시작 추천 (/clear)`, which suggests starting a new chat. The end of a task is the best moment, even without the suggestion.
4. **Send `.`** and Claude checks that the repository still matches the record, then carries on. If you ask for something unrelated instead, the record is ignored.

A new terminal gets the newest record too. If that record is over a day old, or other terminals were working in the same folder, Claude asks what to continue first.

You can also just ask: *"How did we fix that timeout last week?"*, *"Where did I leave off?"*, *"Log this one."*

## Commands

| Command | What it does |
|---|---|
| `/leneu-session:leneu-init` | Turns it on for this project, or back on after a stop. |
| `/leneu-session:leneu-stop` | Turns it off. Records are kept, and turns made while it's off are never logged. |
| `/leneu-session:leneu-handoff [focus]` | Writes a handoff now and gives you a prompt to paste, for example into another agent. |
| `/leneu-session:leneu-brief [--test]` | Writes a document that explains the whole project to an outside reader. `--test` has a subagent look for gaps. |

Type the full name, or type `/leneu` and pick from the menu. Short names without `leneu-session:` were unreliable in testing.

## Settings

Optional. Create `.leneu-session/config.json` with only the keys you want to change.

| Key | Default | Meaning |
|---|---|---|
| `context_window` | reported by Claude Code | Context window in tokens. `1000000` if Claude Code is older than 2.1.345 and doesn't report it. |
| `clear_recommend_pct` | `30` | Suggest `/clear` past this percentage of the window. |
| `checkpoint_every_pct` | `5` | Save a checkpoint each time the context grows by this percentage. On windows smaller than 1M, at least 20K tokens apart. |
| `keep_log_days` | `0` | Delete logs older than this many days. `0` keeps them all. |
| `keep_handoffs` | `0` | Keep only this many handoffs. `0` keeps them all. |

If the suggestion comes too early on a 200K window:

```json
{"clear_recommend_pct": 45}
```

## What is recorded, and where

Everything stays in `.leneu-session/` inside your project. The folder has its own `.gitignore`, so git skips it.

| File | Contents |
|---|---|
| `logs/YYYY-MM-DD.md` | Turns (first 400 characters of the request, last 600 of the result, changed files) and checkpoints |
| `handoffs/` | Handoffs you asked for |
| `project-brief.md` | The project brief |
| `config.json` | Your settings |
| `hook-errors.log` | Hook failures, shown at the next session start |

- **Nothing is recorded until you turn it on,** and the plugin sends nothing anywhere itself. Restored records do enter your conversation with Claude.
- **Keys with a recognizable format are always masked** in turn logs, checkpoints and handoffs: `sk-…` and `Bearer …` (when they contain a digit), GitHub (`ghp_…` and the other `gh?_…` tokens, `github_pat_…`), GitLab `glpat-…`, npm `npm_…`, AWS key IDs (`AKIA…`, `ASIA…`), Google `AIza…`, Stripe `sk_live_…` and `rk_live_…`, Slack `xox?-…` and `xapp-…`, JWTs and private key blocks.
- **Everything else is not masked:** passwords such as `password=…`, other key formats, personal data and confidential text. Project briefs and entries you ask Claude to log aren't masked at all.
- **Only its own checkpoint and handoff files are approved automatically.** Your deny and ask rules still apply.
- **A repository that commits `.leneu-session/` turns the plugin on** for anyone who has it installed, and its contents reach Claude, much like a `CLAUDE.md`.

## Known limitations

- `/clear` and the first message after it are up to you. No hook can do either.
- Each checkpoint is a visible short turn and costs tokens (median about 2,700).
- What you said is only as complete as the log, so the end of a long instruction can be missing.
- Claude adds the `[오너 요청]` (you asked for it) and `[내 제안]` (its own idea) labels itself. In testing, 1 of 15 checkpoints had a wrong one.
- No checkpoints are saved in plan mode, because Claude Code would stop to ask permission for each one. Turns are still logged, and the checkpoint comes once you leave plan mode.
- One long turn can overshoot the `/clear` suggestion, because hooks only run between turns.
- It hasn't been tested in auto mode, and comparisons were made only with a small model and few runs.
- Only Claude Code is supported. Some fixed lines and log labels are in Korean, whatever language you use.
- Use in [Orca bot chats](docs/orca-bot.md) is experimental.

## Remove

```bash
claude plugin uninstall leneu-session@leneu-session
```

Records stay in your projects. Delete a project's `.leneu-session/` folder to remove them. If you're coming from jay-session, turn it off with `claude plugin disable jay-session@jay-claude`, because the hooks overlap.

## More

- [How it works](docs/how-it-works.md): what each kind of start receives, several terminals, worktrees, hooks
- [Measurements](docs/measurements.md) and [the evidence behind the design](docs/evidence.md)
- Development: all code and tests are in `scripts/session_hook.py`. Run `python3 scripts/session_hook.py --selftest` and `claude plugin validate .`

MIT License
