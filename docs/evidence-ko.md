# leneu-session이 이렇게 동작하는 이유

English: [evidence.md](evidence.md)

이 문서는 설계의 근거를 정리합니다. 외부 주장은 원문에서 인용했고, 2026-11-12에 출처를 직접 열어 확인했습니다. 그 뒤에 더하거나 고친 항목에는 그 날짜를 적었습니다. 온라인에서 돌지만 출처에서 찾지 못한 주장은 사실처럼 되풀이되지 않도록 마지막에 따로 적었습니다.

## 1. 컨텍스트가 길어지면 모델이 흐려진다

**Anthropic, [Effective context engineering for AI agents](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)** (2025-09-29)

> LLMs have an "attention budget" that they draw on when parsing large volumes of context.

> Every new token introduced depletes this budget by some amount.

글은 이것을 *context rot*이라고 부르고, 해법 두 가지를 듭니다. 둘 다 이 플러그인이 씁니다.
- 압축
- "structured note-taking": 에이전트가 "컨텍스트 창 밖의 메모리에 남는 메모를 정기적으로 쓰는" 방식

**Chroma, [Context Rot](https://www.trychroma.com/research/context-rot)** (기술 보고서, 2025-07-14). GPT-4.1, Claude 4, Gemini 2.5, Qwen3 등 모델 18개를 평가했습니다.

> model performance consistently degrades with increasing input length.

**leneu-session이 가져온 것:** 지금 쓰는 컨텍스트는 작게 두고, 중요한 상태는 대화가 아니라 파일에 둡니다. 체크포인트가 그 메모입니다.

## 2. 짧은 컨텍스트와 인계는 잃는 것이 적다

**Belcak 외, [You don't need long context](https://arxiv.org/abs/2611.05306)** (arXiv:2611.05306, v1 2026-11-03. 2026-12-02에도 판은 이것 하나뿐)

> frontier language models sacrifice little to no task accuracy when maintaining short contexts.

> the disparity in cost may rise to as much as 7x.

7배는 오픈 웨이트 모델을 256K 컨텍스트 창으로 서빙할 때와 16K로 서빙할 때의 생성 토큰당 비용 차이입니다. 모델에 따라 3.6배에서 7배입니다. 논문은 이렇게도 적습니다.

> Their numerical boundaries are rough rules of thumb.

이 문장은 "짧은 컨텍스트"를 16K–50K로 정의한 부분에 대한 것입니다. 저자들은 이렇게 단서를 답니다.

> Our evidence does not rule out the existence of tasks for which long context is beneficial

좋은 압축이 남기는 것(부록 A, 2026-12-02 원문 인용):

> the most accuracy-preserving compactions, regardless of the frequency of compaction, are those that contain (1) a verbatim or near-verbatim copy of the input task, (2) a record of agent's current occupation, intentions, and planned next steps, and (3) all the artifacts that are of direct relevance to future execution, including (3a) a decomposed plan made from the input task, (3b) a list of requirements detailing when to consider the task complete, …

체크포인트 항목은 이것에 맞췄습니다. 요구는 원문 그대로, 다음 액션, 완료 기준입니다. 논문의 압축 프롬프트(부록 G)도 "Separate observations from unverified ideas"라고 요구해서, 체크포인트는 확인하지 못한 내용에 `추정:`을 붙입니다.

**공개 비판 (2026-12-02).** Shen, "Short versus Short", Zenodo 2026-11-07, [doi:10.5281/zenodo.24032933](https://doi.org/10.5281/zenodo.24032933). 동료 심사 전 프리프린트이고 초록만 읽었습니다.

> the paper's uncompacted baselines have median per-task histories of 7.2K–32K tokens, against the paper's own reference of approximately 256K tokens

> compaction lowered GPT 5.6 Sol's aggregate token use in 17 of 22 configurations yet raised its nominal cost in 21 of 22.

두 지적 모두 논문의 표 3과 맞습니다. 비교군의 길이 중간값이 32K(Opus)와 18K(GPT)이고, 실제 정가 기준으로 GPT의 비용은 압축하면 $167.68에서 $184~$203로 올랐습니다. 그래서 이 논문은 방향(지금 쓰는 컨텍스트를 짧게 두고 구조화된 메모로 인계)의 근거이지, 200K 이상 세션의 기준값 근거는 아닙니다.

**요약은 정보를 잃는다 (2026-12-02).** Chen 외, [CompAct-Bench](https://arxiv.org/abs/2611.25673) (arXiv:2611.25673). 압축기 12종, 10% 보존 조건입니다.

> average post-compaction accuracy falls to 56.7%, and the best model reaches only 68.5%

> 69.1% are preserved, 25.3% omitted, 5.6% distorted

전형적인 왜곡으로 "turning unresolved issues into apparent conclusions"를 듭니다. 체크포인트를 압축 요약과 따로 남기고, 추정을 표시하는 이유입니다.

**논문에서 가져오지 *않은* 것:**

- **토큰 기준값:** Claude Code는 첫 메시지 전에 이미 약 47K 토큰을 씁니다(시스템 프롬프트, 도구, CLAUDE.md). 그래서 16K–48K 한도를 그대로 쓸 수 없습니다.
- **비용 주장:** 7배는 오픈 웨이트 모델의 GPU 서빙 비용 추정입니다. "2.2배~233배"는 논문에 있지만, 논문의 가상 요금제(부록 B)로 추정한 두 범위를 이은 숫자입니다. 긴 작업은 "ranging from 2.2x to 8.8x for Opus 4.5 and from 2.4x to 5.0x for GPT 5.6 Sol", 긴 입력은 "from 6.5x to 54.6x for Opus 4.5 and from 4.4x to 233.3x for GPT 5.6 Sol"입니다. 실제 정가로는 압축이 GPT의 비용을 올렸습니다. Claude는 프롬프트 캐시 덕분에 긴 컨텍스트를 다시 읽는 비용이 이미 낮고, 다른 연구는 컨텍스트를 덜어내면 "increases cost by 38--116% with a tenth-price cache"라고 측정했습니다([arXiv:2611.22238](https://arxiv.org/abs/2611.22238)).

## 3. 압축과 요약은 지시와 기록을 잃는다 (2026-12-22)

0.6.0에 반영한 논문 4편입니다. 모두 arXiv 프리프린트이고 심사를 거쳤는지는 확인하지 못했습니다. 수치는 초록에서 확인했습니다. leneu-session을 시험한 논문은 없습니다. leneu에서 잰 값은 [measurements-ko.md](measurements-ko.md)에 따로 있습니다.

**찾아보지 않으면 틀린다.** Srivastava, [You Don't Need Long Context, You Need the Record](https://arxiv.org/abs/2611.39334) (arXiv:2611.39334, v1 2026-11-29). 엔지니어 4명의 코딩 에이전트 세션에서, 압축 뒤 남은 컨텍스트로 이전 작업에 대한 질문에 답할 수 있는지 쟀습니다.

> Agents with only that context scored 22-35% on questions about earlier work.

> Plain transcript files searched with grep scored 77-94%

> Without the instruction, agents often did not search.

- **반영한 것:** 이어갈 때마다 넣는 글에 "먼저 검색하라"는 안내를 넣었습니다. leneu의 로그는 일반 파일이라 `grep` 으로 찾습니다.
- **한계:** 저자가 논문에서 시험한 검색 도구(CtrlB Recall)를 만드는 회사 소속입니다.

**하지 말라는 지시가 압축에서 사라진다.** Wang 외, [Lost in Context Compaction](https://arxiv.org/abs/2608.11242) (arXiv:2608.11242, v2 2026-10-11). "do not delete any emails until I confirm" 같은 부수 지시가 압축 뒤에도 남는지 쟀습니다.

> an agent deleted emails without approval in 30/100 sessions after compaction, compared with none before compaction.

> The evaluated compactors retain only 17% of injected SCs on average.

지시를 요약과 따로 보관해 다시 붙이는 방법으로 "over 90% retention"을 얻었습니다.

- **반영한 것:** 오너가 최근에 한 말을 원문 그대로, 체크포인트와 따로 넣습니다.
- **한계:** 논문은 모델로 지시를 골라냅니다. leneu는 모델을 부르지 않고 최근 말을 2,000자까지 넣는 더 단순한 방식이라, 오래된 지시는 빠질 수 있습니다. 논문의 90%는 leneu에 해당하지 않습니다.

**요약에는 확인된 사실과 요약한 쪽의 생각이 섞인다.** Min·Chen, [Prune the Summary, Not the History](https://arxiv.org/abs/2610.20927) (arXiv:2610.20927, v1 2026-10-14). 널리 쓰이는 압축기 하나에서 실패한 실행의 원인을 따졌습니다.

> 83% of failed runs trace back to an action that carries out a specific summary entry, most of which no environment output supports.

- **반영한 것:** 다음 액션에 시킨 일(`[오너 요청]`)과 Claude의 생각(`[내 제안]`)을 표시하고, 답을 모르는 것은 `미확인:` 으로 적습니다.
- **한계:** 논문은 근거 없는 항목을 별도 모델로 가려 지웁니다. leneu는 지우지 않고, 쓰는 모델이 직접 표시합니다. 표시가 틀릴 수 있습니다.

**압축은 하던 방향을 바꿀 수 있다.** Woolford·Suzuki, [Wait... what was I doing?](https://arxiv.org/abs/2611.38421) (arXiv:2611.38421, v2 2026-12-09). 압축 직전의 세션 하나를 복제해, 압축 방법마다 35번씩 하던 방향을 이어가는지 봤습니다.

> with compaction switched off the agent continued it in all 15 runs

저자들은 이전 결정이 "its explicit statement"와 "its implicit consequences"로 전해진다고 봅니다.

- **반영한 것:** 정해진 일과 제안을 글로 분명히 구분해 적습니다.
- **한계:** 실제 세션 하나와 로컬 모델 하나의 결과이고, 비교한 방법 중 하나는 저자들이 만든 것입니다. 표시를 붙이는 방식 자체를 시험한 논문은 아닙니다.

세 가지 모두 작은 비교에서 0.5.4보다 나아서 넣었습니다. 효과가 없어 뺀 항목은 없습니다. 표시 문구는 처음 두 가지가 자주 틀려 세 번째 것을 씁니다.

## 4. Claude Code 공식 안내

**[Claude Code 문서: context window](https://code.claude.com/docs/en/context-window)**

> run `/clear` when switching to unrelated work. Old conversation crowds out the files you need next and costs tokens on every message.

**Claude Code가 압축하는 시점 (2026-12-02).** [Model config](https://code.claude.com/docs/en/model-config#compaction-near-400k-on-a-1m-model):

> On `auto` at 400K, compaction runs at about 367K tokens. The status line's `used_percentage` then reads about 37%, because it counts against the full 1M.

[자리 비움 압축(idle compaction)](https://code.claude.com/docs/en/settings-reference#idlecompaction)은 2.1.299부터 기본으로 켜져 있습니다. 컨텍스트가 기준("default of 200,000")에 이르고 "about an hour has passed since the last request"일 때 일어납니다.

**[훅 문서: PreCompact 출력](https://code.claude.com/docs/en/hooks#precompact-output)**

> When a PreCompact hook exits 0 and doesn't block, Claude Code uses its stdout as instructions for the compaction summary. Keep that stdout under 10,000 characters per hook.

2026-12-02에 `/compact`로 시험해 보니, 여기에 체크포인트 항목을 출력하면 요약이 그 항목을 따랐습니다. 하지만 leneu-session은 이렇게 하지 않습니다. Claude Code 기본 요약보다 나은지 잰 적이 없어서, 훅은 아무것도 출력하지 않고 압축 시점의 크기와 방치 시간만 기록합니다.

## 5. 실제 세션에서 잰 값

압축과 체크포인트 수치는 한 사용자의 30일치 Claude Code 기록에서, 마지막 두 줄은 디스크에 있는 기록 83개 전체에서 나왔습니다. 토큰 수와 항목 종류만 봤고 내용은 읽지 않았습니다. 플러그인을 만든 사람과 같은 사용자의 기록이라, 표본 하나입니다.

| 측정 | 결과 |
|---|---|
| 자동 압축 | 28건 |
| 300K 토큰(1M 창의 30%) 전에 일어난 압축 | 28건 중 21건 |
| 압축 시점의 최소값과 중간값 | 201,443과 약 247K 토큰 |
| 체크포인트 없이 압축된 경우: 간격 10% | 28건 중 3건 |
| 체크포인트 없이 압축된 경우: 간격 5%(기본값) | 28건 중 0건 |
| 체크포인트로 늘어난 토큰: 간격 10% / 5% / 3% | 1.1% / 1.8% / 2.6% |
| 모델이 일하는 도중 입력해서 이전 버전이 기록하지 못한 메시지 | 43건 |
| 세션이 끝날 때 아직 도는 것으로 남은 백그라운드 서브에이전트 | 기록 83개 중 0건 |

**체크포인트 간격이 5%인 이유:** 이 기록에서는 컨텍스트가 다 차기 한참 전에 압축이 일어나는 경우가 많았습니다. 2026-12-02에 다시 세어 보니 이유가 보였습니다. 디스크에 남은 자동 압축 11건(28건과는 다른, 더 작은 표본)이 모두 마지막 응답 54~55분 뒤, 218K~354K 토큰에서 일어난 자리 비움 압축이었습니다. 간격을 5%로 두면 모든 압축 직전에 되살릴 체크포인트가 있었고, 늘어난 토큰은 2%가 안 됐습니다.

**그래도 `/clear` 권유를 30%에 두는 이유:** 권유가 압축보다 먼저 나온 경우는 21%뿐이었습니다. 18%로 낮추면 전부 먼저 나옵니다. 그래도 기본값을 30%로 둔 건, `/clear`를 너무 일찍 권하면 아직 쓸모 있는 맥락까지 끊기기 때문입니다. 권유가 늦는 경우는 체크포인트와 압축 후 복원이 보완합니다. 일찍 정리하는 쪽이 좋으면 `clear_recommend_pct`를 낮추세요.

## 확인하지 못한 주장

이 주제의 요약 글에 자주 나오지만 인용된 출처에서 찾지 못한 주장입니다. 이 플러그인의 근거로 쓰지 않습니다.

- **"컨텍스트 40% 안팎에서 인계하라":** 논문에도 Anthropic 문서에도 없습니다.
- **"압축하는 시점에 모델은 가장 멍청한 상태다(least intelligent point)":** Claude Code 문서와 Anthropic 엔지니어링 글 어디에서도 이 표현을 찾지 못했습니다.
- **"16K–36K(약 30~40%)":** 단위 오류입니다. 16K–36K는 1M 창의 약 2~4%입니다.
- **"Brainy Papers" 실험(`/compact` 뒤 세부 사항 6가지가 모두 사라짐):** 출처를 찾지 못했습니다.
