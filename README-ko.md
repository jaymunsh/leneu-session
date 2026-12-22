# leneu-session

긴 Claude Code 작업이 `/clear` 를 넘어가도, 인계 문서를 직접 쓰지 않고 그대로 이어지게 합니다.

English: [README.md](README.md)

- **작업하는 동안 기록합니다.** 모든 턴이 프로젝트 안의 일자별 로그에 남습니다.
- **체크포인트를 저장합니다.** 컨텍스트가 늘 때마다 Claude가 요구, 결정, 막다른 길, 다음 액션을 적어 둡니다.
- **`/clear` 뒤에 이어집니다.** 최신 체크포인트와 그 뒤의 턴이 새 대화에 이미 들어와 있어 `.` 만 보내면 됩니다.

## 설치

```bash
claude plugin marketplace add jaymunsh/leneu-session
claude plugin install leneu-session@leneu-session
```

그다음 Claude Code에서 `/reload-plugins` 를 칩니다. 프로젝트마다가 아니라 한 번만 설치합니다. Claude Code 2.1.163 이상과 `python3` 3.8 이상이 필요합니다.

갱신할 때는 아래를 돌리고 `/reload-plugins` 를 다시 칩니다.

```bash
claude plugin marketplace update leneu-session
claude plugin update leneu-session@leneu-session
```

## 사용법

1. **켜기.** 프로젝트마다 한 번 실행합니다: `/leneu-session:leneu-init`
2. **평소대로 작업합니다.** 컨텍스트가 약 50K 토큰 늘 때마다 Claude가 짧은 턴 하나로 체크포인트를 쓰고 `체크포인트 저장` 이라고 답합니다.
3. **적당할 때 `/clear` 를 칩니다.** 컨텍스트 창의 30%를 넘으면 답이 `체크포인트 저장 · 새 대화 시작 추천 (/clear)` 로 바뀝니다. 권고가 없어도 작업 하나가 끝났을 때가 가장 좋습니다.
4. **`.` 를 보냅니다.** Claude가 저장소 상태가 기록과 맞는지 확인한 뒤 이어서 진행합니다. 무관한 일을 시키면 기록은 무시합니다.

새 터미널도 가장 최근 기록을 받습니다. 기록이 하루 넘게 지났거나 같은 폴더의 다른 터미널에서 하던 일이 있으면, 무엇을 이을지 먼저 묻습니다.

말로 물어도 됩니다: *"지난주에 그 타임아웃 어떻게 고쳤지?"*, *"어디까지 했지?"*, *"이건 남겨줘."*

## 명령

| 명령 | 하는 일 |
|---|---|
| `/leneu-session:leneu-init` | 이 프로젝트에서 켭니다. 껐던 것도 다시 켭니다. |
| `/leneu-session:leneu-stop` | 끕니다. 기록은 남고, 꺼 둔 동안의 턴은 나중에도 기록되지 않습니다. |
| `/leneu-session:leneu-handoff [초점]` | 지금 인계 문서를 쓰고 붙여 넣을 프롬프트를 줍니다. 다른 에이전트에 넘길 때 씁니다. |
| `/leneu-session:leneu-brief [--test]` | 프로젝트 전체를 바깥 사람에게 설명하는 문서를 씁니다. `--test` 를 붙이면 서브에이전트가 빈틈을 찾습니다. |

전체 이름을 치거나, `/leneu` 까지 치고 메뉴에서 고르세요. `leneu-session:` 을 뺀 짧은 이름은 시험에서 불안정했습니다.

## 설정

선택입니다. `.leneu-session/config.json` 에 바꿀 키만 적습니다.

| 키 | 기본값 | 뜻 |
|---|---|---|
| `context_window` | Claude Code가 알려 주는 값 | 컨텍스트 창 크기(토큰). Claude Code가 2.1.345보다 예전이라 알려 주지 않으면 `1000000` 입니다. |
| `clear_recommend_pct` | `30` | 창의 이 비율을 넘으면 `/clear` 를 권합니다. |
| `checkpoint_every_pct` | `5` | 컨텍스트가 이 비율만큼 늘 때마다 체크포인트를 저장합니다. 1M보다 작은 창에서는 적어도 2만 토큰 간격을 둡니다. |
| `keep_log_days` | `0` | 이 일수보다 오래된 로그를 지웁니다. `0` 이면 모두 남깁니다. |
| `keep_handoffs` | `0` | 인계 문서를 이 개수만 남깁니다. `0` 이면 모두 남깁니다. |

200K 창에서 권고가 너무 이르면 이렇게 적습니다.

```json
{"clear_recommend_pct": 45}
```

## 무엇이 어디에 기록되나

모두 프로젝트 안의 `.leneu-session/` 에 남습니다. 폴더에 자체 `.gitignore` 가 있어 git에는 올라가지 않습니다.

| 파일 | 내용 |
|---|---|
| `logs/YYYY-MM-DD.md` | 턴(요청 앞 400자, 결과 끝 600자, 바꾼 파일)과 체크포인트 |
| `handoffs/` | 직접 요청한 인계 문서 |
| `project-brief.md` | 프로젝트 설명 문서 |
| `config.json` | 설정 |
| `hook-errors.log` | 훅 오류. 다음 세션을 시작할 때 알려 줍니다 |

- **켜기 전에는 아무것도 기록하지 않고,** 플러그인이 직접 바깥으로 보내는 것도 없습니다. 다만 복원된 기록은 Claude와의 대화에 들어갑니다.
- **형식이 분명한 키는 항상 가립니다.** 턴 기록, 체크포인트, 인계 문서에서 `sk-…` 와 `Bearer …`(숫자가 있을 때), GitHub(`ghp_…` 등 `gh?_…` 토큰, `github_pat_…`), GitLab `glpat-…`, npm `npm_…`, AWS 키 ID(`AKIA…`, `ASIA…`), Google `AIza…`, Stripe `sk_live_…` 와 `rk_live_…`, Slack `xox?-…` 와 `xapp-…`, JWT, 개인 키 블록을 가립니다.
- **그 밖의 것은 가리지 않습니다.** `password=…` 같은 비밀번호, 다른 형식의 키, 개인정보, 기밀 내용이 그렇습니다. 프로젝트 설명 문서와 직접 남겨 달라고 한 기록은 아예 가리지 않습니다.
- **자기 체크포인트와 인계 문서만 자동으로 승인합니다.** 사용자의 deny, ask 규칙은 그대로 적용됩니다.
- **`.leneu-session/` 을 커밋한 저장소에서는** 이 플러그인을 설치한 사람에게 플러그인이 켜지고, 그 내용이 `CLAUDE.md` 처럼 Claude에게 들어갑니다.

## 알려진 한계

- `/clear` 와 그 뒤의 첫 메시지는 직접 쳐야 합니다. 훅으로는 할 수 없습니다.
- 체크포인트는 화면에 보이는 짧은 턴이고 토큰이 듭니다(중앙값 약 2,700).
- 사용자가 한 말은 로그에 남은 만큼만 이어지므로, 긴 지시의 뒷부분은 빠질 수 있습니다.
- `[오너 요청]`(시킨 일)과 `[내 제안]`(Claude의 생각) 표시는 Claude가 직접 붙입니다. 시험에서는 체크포인트 15개 중 1개에서 틀렸습니다.
- plan 모드에서는 체크포인트를 저장하지 않습니다. Claude Code가 저장할 때마다 허락을 묻고 멈추기 때문입니다. 턴은 계속 기록하고, 체크포인트는 plan 모드를 벗어난 뒤에 저장합니다.
- 훅은 턴 사이에만 실행되므로, 한 턴이 길면 `/clear` 권고가 기준을 한참 넘긴 뒤에 뜰 수 있습니다.
- 자동 모드에서는 시험하지 않았고, 비교 시험은 작은 모델로 몇 번만 했습니다.
- Claude Code만 지원합니다. 일부 고정 문구와 로그 이름은 어떤 언어로 쓰든 한국어입니다.
- [Orca 봇 채팅](docs/orca-bot-ko.md)에서 쓰는 것은 실험 기능입니다.

## 제거

```bash
claude plugin uninstall leneu-session@leneu-session
```

기록은 프로젝트에 남습니다. 지우려면 그 프로젝트의 `.leneu-session/` 폴더를 삭제하세요. jay-session을 쓰고 있었다면 훅이 겹치므로 `claude plugin disable jay-session@jay-claude` 로 끄세요.

## 더 보기

- [동작 원리](docs/how-it-works-ko.md): 시작 방식마다 받는 것, 터미널 여러 개, worktree, 훅
- [측정](docs/measurements-ko.md)과 [설계의 근거](docs/evidence-ko.md)
- 개발: 코드와 시험은 모두 `scripts/session_hook.py` 에 있습니다. `python3 scripts/session_hook.py --selftest` 와 `claude plugin validate .` 를 돌립니다.

MIT License
