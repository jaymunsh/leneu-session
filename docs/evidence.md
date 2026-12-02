# Why leneu-session works this way

한국어: [evidence-ko.md](evidence-ko.md)

This page lists what the design rests on. Each external claim is quoted from the source and was checked on 2026-11-12; items added or corrected on 2026-12-02 are marked with that date. Claims that circulate online but could not be found in a source are listed separately, so they don't get repeated as fact.

## 1. Long context degrades the model

**Anthropic, [Effective context engineering for AI agents](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)** (2025-09-29)

> LLMs have an "attention budget" that they draw on when parsing large volumes of context.

> Every new token introduced depletes this budget by some amount.

The article calls this *context rot* and describes two remedies this plugin uses: compaction, and "structured note-taking", where "the agent regularly writes notes persisted to memory outside of the context window".

**Chroma, [Context Rot](https://www.trychroma.com/research/context-rot)** (technical report, 2025-07-14). The report evaluated 18 models, including GPT-4.1, Claude 4, Gemini 2.5 and Qwen3.

> model performance consistently degrades with increasing input length.

**What leneu-session takes from this:** keep the live context small, and keep the important state in files instead of in the conversation. The checkpoints are those notes.

## 2. Short context with handoffs loses little

**Belcak et al., [You don't need long context](https://arxiv.org/abs/2611.05306)** (arXiv:2611.05306, v1 2026-11-03; still the only version on 2026-12-02)

> frontier language models sacrifice little to no task accuracy when maintaining short contexts.

> the disparity in cost may rise to as much as 7x.

The 7x compares the cost per generated token when serving open-weight models at a 256K context window instead of 16K. The paper gives 3.6x to 7x depending on the model. It also notes:

> Their numerical boundaries are rough rules of thumb.

That sentence is about its 16K–50K definition of "short context". The authors add:

> Our evidence does not rule out the existence of tasks for which long context is beneficial

What a good compaction keeps (Appendix A, quoted 2026-12-02):

> the most accuracy-preserving compactions, regardless of the frequency of compaction, are those that contain (1) a verbatim or near-verbatim copy of the input task, (2) a record of agent's current occupation, intentions, and planned next steps, and (3) all the artifacts that are of direct relevance to future execution, including (3a) a decomposed plan made from the input task, (3b) a list of requirements detailing when to consider the task complete, …

The checkpoint sections mirror this: requirements quoted verbatim, next actions, and done criteria. The paper's own compaction prompt (Appendix G) also asks to "Separate observations from unverified ideas", which is why checkpoints mark unverified facts with `추정:`.

**A published critique (2026-12-02).** Shen, "Short versus Short", Zenodo 2026-11-07, [doi:10.5281/zenodo.24032933](https://doi.org/10.5281/zenodo.24032933), a preprint that isn't peer reviewed. Only the abstract was read.

> the paper's uncompacted baselines have median per-task histories of 7.2K–32K tokens, against the paper's own reference of approximately 256K tokens

> compaction lowered GPT 5.6 Sol's aggregate token use in 17 of 22 configurations yet raised its nominal cost in 21 of 22.

Both points match the paper's Table 3: baseline median lengths of 32K (Opus) and 18K (GPT), and GPT's cost at real list prices rising from $167.68 to $184–$203 with compaction. So the paper supports the direction (keep the live context short, hand off with structured notes), not thresholds for sessions of 200K or more.

**Summaries lose information (2026-12-02).** Chen et al., [CompAct-Bench](https://arxiv.org/abs/2611.25673) (arXiv:2611.25673), with 12 compactors at 10% retention:

> average post-compaction accuracy falls to 56.7%, and the best model reaches only 68.5%

> 69.1% are preserved, 25.3% omitted, 5.6% distorted

It names "turning unresolved issues into apparent conclusions" as a typical distortion. That is the reason to keep checkpoints separately from the compaction summary, and to mark guesses.

**What leneu-session does *not* take from the paper:**

- **Its token thresholds.** Claude Code uses about 47K tokens before the first message (system prompt, tools, CLAUDE.md), so a 16K–48K limit can't be applied as written.
- **Its cost claims.** The 7x is a GPU serving estimate for open-weight models. The "2.2x to 233x" figure is in the paper, but it joins two ranges estimated under the paper's hypothetical context-dependent pricing (Appendix B): "ranging from 2.2x to 8.8x for Opus 4.5 and from 2.4x to 5.0x for GPT 5.6 Sol" for long tasks, and "from 6.5x to 54.6x for Opus 4.5 and from 4.4x to 233.3x for GPT 5.6 Sol" for long inputs. At real list prices compaction raised GPT's cost. On Claude, prompt caching already makes rereading a long context cheap; a separate study found that removing context "increases cost by 38--116% with a tenth-price cache" ([arXiv:2611.22238](https://arxiv.org/abs/2611.22238)).

## 3. Claude Code's own guidance

**[Claude Code docs: context window](https://code.claude.com/docs/en/context-window)**

> run `/clear` when switching to unrelated work. Old conversation crowds out the files you need next and costs tokens on every message.

**When Claude Code compacts (2026-12-02).** [Model config](https://code.claude.com/docs/en/model-config#compaction-near-400k-on-a-1m-model):

> On `auto` at 400K, compaction runs at about 367K tokens. The status line's `used_percentage` then reads about 37%, because it counts against the full 1M.

[Idle compaction](https://code.claude.com/docs/en/settings-reference#idlecompaction) is on by default since 2.1.299. It runs once the context has reached a threshold with a "default of 200,000" and "about an hour has passed since the last request".

**[Hooks: PreCompact output](https://code.claude.com/docs/en/hooks#precompact-output)**

> When a PreCompact hook exits 0 and doesn't block, Claude Code uses its stdout as instructions for the compaction summary. Keep that stdout under 10,000 characters per hook.

On 2026-12-02 a `/compact` test confirmed that printing the checkpoint sections there makes the summary follow them. leneu-session doesn't do this: whether it beats Claude Code's own summary hasn't been measured, so the hook prints nothing and only logs the compaction's size and idle time.

## 4. Measured on real sessions

The compaction and checkpoint numbers come from one user's Claude Code transcripts over 30 days, and the last two rows from all 83 transcripts on disk. Only token counts and entry types were read, not content. The scripts and the user are the same as in the plugin's development, so this is a sample of one.

| Measurement | Result |
|---|---|
| Automatic compactions | 28 |
| Compactions that fired before 300K tokens (30% of a 1M window) | 21 of 28 |
| Smallest and median size when compaction fired | 201,443 and about 247K tokens |
| Compactions with no checkpoint before them: checkpoints every 10% | 3 of 28 |
| Compactions with no checkpoint before them: checkpoints every 5% (default) | 0 of 28 |
| Extra tokens spent on checkpoints, every 10% / 5% / 3% | 1.1% / 1.8% / 2.6% |
| Prompts typed while Claude was working, which earlier versions failed to log | 43 |
| Background subagents still marked running at the end of a session | 0 of 83 transcripts |

**Why checkpoints every 5%.** In this sample, compaction often fired well before the context filled. A re-count on 2026-12-02 suggests why: the 11 automatic compactions still on disk (a different, smaller sample than the 28) all happened 54–55 minutes after the last reply, which is idle compaction, at 218K–354K tokens. With checkpoints every 5%, every compaction had a recent checkpoint to restore. The cost was under 2% more tokens.

**Why `/clear` is still recommended at 30%.** The recommendation came before compaction in only 21% of cases. Lowering it to 18% would have caught all of them. The default stays at 30% because recommending `/clear` too early cuts off useful context. The checkpoints and the compaction restore cover the remaining cases. Lower `clear_recommend_pct` if you'd rather clear early.

## Claims we could not verify

These claims appear in summaries of this topic, but we couldn't find them in the cited sources. They are not used here.

- **"Hand off at about 40% of the context."** This is not in the paper or in Anthropic's docs.
- **"The model is at its least intelligent point when compacting."** We found this wording in neither the Claude Code docs nor the Anthropic engineering article.
- **"16K–36K (about 30–40%)."** This is a unit error. 16K–36K is about 2–4% of a 1M window.
- **A "Brainy Papers" test where six code details were all lost after `/compact`.** We couldn't find the source.
