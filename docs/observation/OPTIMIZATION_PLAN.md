# Long-Context Optimization Plan

This plan turns the five highest-value fixes from [FINDINGS.md](FINDINGS.md)
into measurable work. It covers both the pi client and the oMLX server.

## Goal

Reduce long-context agent latency without weakening cache correctness or memory
safety. Optimize the observed workload first; generalize only after benchmarks
show the same bottleneck elsewhere.

## Baseline

Observation window: `2026-09-06 11:29:32` through `13:03:37` local.

| Metric | Observed |
|---|---:|
| Completed requests | 166 |
| Session elapsed time | ~93.0 min |
| Summed LLM request wall time | 4044.8 s / 67.4 min |
| Output tokens | 149,815 |
| Estimated decode time | 2888.5 s / 48.1 min |
| Requests at context >=140k | 55 |
| Output tokens at context >=140k | 58,809 |
| Decode time at context >=140k | 1274.4 s / 21.2 min |
| Mean decode rate at context >=140k | 46.1 tok/s |
| Plan-mode full-prefill event | 63.3 s wall, ~61 s prefill |
| Compaction summarization | 192.1 s wall, ~161 s prefill, ~29 s decode |
| Boundary snapshot skips | 48 |
| Estimated avoidable prefill after skips | ~40,960 tokens |
| Prefill-route corrections | 96 |

Decode time is estimated as `completion_tokens / reported_decode_tok_s`.
Request wall time comes from the completion duration and includes prefill.

## Expected combined gain

The first four fixes target distinct measured costs. Fix 5 primarily improves
memory safety and concurrency predictability; this serial run provides no
honest latency estimate for it.

| Fix | Expected saving per comparable session |
|---|---:|
| 1. Stable pi plan-mode prefix | ~55–60 s |
| 2. Lean/incremental pi compaction | ~80–161 s |
| 3. Long-context MTP tuning | ~205–294 s |
| 4. Reliable boundary snapshots | ~46–59 s |
| 5. Correct prefill-route accounting | 0 s measured |
| **Combined** | **~386–574 s / 6.4–9.6 min** |

Expected combined improvement:

- **~10–14% of LLM request wall time** (67.4-minute baseline).
- **~7–10% of full session elapsed time** (93-minute baseline).
- **~20–30% faster decode above 140k context** if MTP reaches 55–60 tok/s.
- **Compaction reduced from 192 s to roughly 31–112 s**, before accounting for
  any background cost of maintaining an incremental summary.

These are scenario estimates, not promises. Validate each fix independently,
then run the full workload with all fixes enabled to measure interactions.

---

## 1. Pi: keep the plan-mode prefix stable

### Evidence

At `11:38:33`, entering plan execution changed the serialized tool prefix:

- Prompt: 53,961 tokens.
- First divergence: token 382.
- Cache block size: 2048 tokens.
- Reusable blocks: zero.
- Result: ~61 seconds of full prefill.

The log shows the stored and new prompts diverging inside tool definitions. Pi
core does not provide plan mode; this change belongs in the installed plan-mode
extension or package.

### Hypothesis

Keeping system instructions and tool schemas byte-for-byte stable across plan
state changes will preserve the existing cached prefix. Plan state can be sent
as a later custom message and enforced inside tool handlers rather than by
adding, removing, or reordering tools.

### Implementation plan

1. Locate the extension that emits `customType: "plan-mode-execute"`.
2. Capture the exact serialized system prompt and tool list before and after
   entering plan execution.
3. Keep tool names, descriptions, schemas, and ordering constant in both modes.
4. Move mode-specific instructions into the custom message appended at the
   transition point.
5. If tools must be disabled, keep their schemas registered and reject invalid
   calls in the handler with a clear mode-specific error.
6. Add a serialization regression check asserting that the pre-transition
   token prefix is unchanged when plan execution starts.

### Validation

Run the same plan transition with a warm prefix cache and inspect:

- `common_prefix` and `served cached_tokens`.
- Number of prefill tokens after the transition.
- Time to first token and total request duration.
- Behavior of tools that are unavailable in the current mode.

### Success criteria

- Divergence occurs after the previously cached conversation, not inside the
  system/tool prefix.
- At least the prior completed cache boundary is reused.
- Plan-mode transition prefill falls from ~61 seconds to <=5 seconds for a
  comparable 54k-token prompt.
- No tool becomes callable in a mode where it should be blocked.

### Expected gain

The preceding request stored a 51,200-token boundary. Reusing it would leave
roughly 2,761 tokens instead of 53,961 to prefill. At the observed ~885 tok/s,
that saves approximately **58 seconds** for this transition.

Gain scales with the number and context size of mode transitions. A session
without a prompt-changing extension gets no benefit.

### Risks and rollback

- Handler-level gating may expose disabled tool names to the model and increase
  accidental calls. Return a concise corrective error and measure call rate.
- Any schema/order change still invalidates the prefix. Keep a token-prefix
  snapshot test rather than relying on object equality.
- Roll back by restoring mode-specific registration if stable schemas cause a
  functional regression.

---

## 2. Pi: replace full-history compaction with lean or incremental compaction

### Evidence

The first compaction generated a one-off summarization request with:

- 138,468 prompt tokens.
- Only 29 tokens shared with the active cached prompt.
- ~161 seconds of prefill.
- ~29 seconds of summary decode.
- 192.11 seconds end-to-end.

Ordinary prefix caching cannot reuse the active conversation because pi
serializes the history as summarizer input under a different prompt. Pi already
truncates serialized tool results to 2000 characters, but assistant thinking,
assistant text, tool calls, and remaining tool-result text can still dominate.

### Hypothesis

Reducing the text sent to the summarizer is the direct fix. Earlier compaction
is a configuration-only experiment; a `session_before_compact` extension can
produce the larger gain by supplying a lean or incrementally maintained
summary.

### Implementation plan

#### Phase A: configuration experiment

1. Increase `compaction.reserveTokens` so pi compacts earlier with less total
   history.
2. Keep `keepRecentTokens` unchanged for the first experiment.
3. Measure compaction frequency and total compaction time per session.
4. Change `keepRecentTokens` only in a separate experiment. Lowering it reduces
   rebuilt context but sends more history to the summarizer.

#### Phase B: compaction telemetry

Record for every compaction:

- Trigger reason and context tokens before compaction.
- `firstKeptEntryId` and estimated tokens retained.
- Serialized summarization-prompt tokens.
- Tokens by category: thinking, assistant text, tool calls, tool results.
- Summary prefill, decode, and end-to-end duration.
- Summary output tokens and rebuilt-context tokens.

#### Phase C: custom compaction

1. Implement a pi extension using `session_before_compact`.
2. Start with pi's prepared `messagesToSummarize`, `turnPrefixMessages`,
   `previousSummary`, and `fileOps`.
3. Exclude assistant thinking unless it contains information absent from the
   visible answer; preserve explicit decisions and constraints in the summary.
4. Collapse repetitive tool calls and successful command output to operation,
   target, and result.
5. Preserve errors, unresolved failures, user constraints, changed files, and
   next steps.
6. Either:
   - Send the lean serialization to a faster/cheaper summarizer, or
   - Maintain a structured incremental summary during the session and return it
     directly at compaction time.
7. Return a valid compaction result with `summary`, `firstKeptEntryId`,
   `tokensBefore`, file-operation details, and usage when a model was called.
8. Fall back to pi's default compaction if custom summary generation fails.

### Validation

Replay or simulate the observed session branch and compare:

- Summary input tokens.
- Compaction stall and total per-session compaction time.
- Rebuilt context size and time until the next compaction.
- Whether the next agent can identify the goal, current state, changed files,
  failed attempts, decisions, and next action.

Use a continuation task as the correctness check; summary size alone is not a
success metric.

### Success criteria

- Reduce summary input from 138k to <=70k tokens in the first version.
- Stretch target: <=25k tokens or no foreground summarization call when an
  incremental summary is current.
- Reduce foreground compaction from 192 seconds to <=110 seconds initially and
  <=45 seconds at the stretch target.
- No missing user constraint, unresolved error, modified-file record, or next
  step in continuation evaluation.
- Total compaction time across a full session decreases despite any increase in
  compaction frequency.

### Expected gain

At the observed ~858 tok/s full-prompt prefill rate:

- Halving summary input saves about **80 seconds**.
- Eliminating nearly all foreground summary prefill saves up to **161 seconds**.
- Returning an already maintained summary could also avoid most of the 29-second
  decode, but its maintenance cost must be subtracted; that extra gain is not
  included in the combined estimate.

### Risks and rollback

- Aggressive filtering can lose reasoning that was never copied into the final
  answer. Validate continuation quality, not just format.
- Earlier compaction can increase the number of stalls.
- Incremental summaries move cost earlier rather than making it free.
- The extension must handle split turns and previous summaries correctly.
- Roll back by disabling the extension; pi's default compaction remains intact.

---

## 3. oMLX: recover long-context MTP efficiency

### Evidence

From 16k to 180–200k context:

- MTP acceptance falls from ~91% to ~61%.
- Tokens per cycle fall from 2.80 to 1.66.
- Decode falls from ~87 tok/s to ~45 tok/s.
- Backbone time per cycle remains near-flat through 100k, then rises modestly.
- Depth-2 and depth-3 acceptance account for much of the rejection.
- Parking and re-entry are frequent at long context.

For prompts >=140k, the session spent an estimated 1274.4 seconds decoding
58,809 output tokens at 46.1 tok/s.

### Hypothesis

At long context, some deeper draft work costs more than the accepted tokens it
produces. Context-aware maximum depth and parking policy can improve net tokens
per second even if raw speculative acceptance falls.

### Implementation plan

1. Extend benchmark output with prompt/context bucket, attempted and accepted
   tokens by depth, backbone time, draft time, verify time, parking reason,
   parked standard-decode rate, and re-entry result.
2. Establish controlled baselines at 40k, 100k, 140k, 180k, and 220k using the
   same prompts and deterministic output settings.
3. Benchmark these policies independently:
   - Existing adaptive depth and parking.
   - Maximum depth 2 above a context threshold.
   - Maximum depth 1 above a context threshold.
   - Earlier park threshold at low rolling acceptance.
   - Longer initial cooldown where repeated probes lose time.
4. Select policy by measured tok/s, not acceptance percentage alone.
5. Add the smallest context-aware branch to
   `omlx/patches/mlx_lm_mtp/batch_generator.py`; do not add a new policy layer.
6. Keep the current standard-decode handoff and exponential re-entry cooldown.
7. Add focused tests in `tests/test_mtp_depth_controller.py` and
   `tests/test_mlx_lm_mtp_patch.py` for threshold selection, parking, re-entry,
   and output equivalence.

### Validation

- Run fixed-prompt benchmarks with current and candidate policies.
- Compare output tokens, finish reason, and deterministic token sequence.
- Measure tok/s and component timings at each context bucket.
- Run an agent-session replay to catch policy oscillation not visible in a
  single long decode.

### Success criteria

- >=15% decode throughput improvement above 140k with no regression below 100k.
- Target 55 tok/s; stretch target 60 tok/s for the observed >=140k mix.
- Identical output under deterministic sampling.
- No increase in crashes, cache reconciliation failures, or time-to-first-token.
- Re-entry probes demonstrate positive net throughput; otherwise remain parked
  longer.

### Expected gain

For the observed >=140k output:

| Target rate | Estimated decode saving |
|---|---:|
| 52 tok/s | 143 s |
| 55 tok/s | 205 s |
| 60 tok/s | 294 s |

The combined plan uses **205–294 seconds**. This is the largest recurring gain,
but it depends on achieving the target without shifting equivalent cost into
unreported draft or synchronization work.

### Risks and rollback

- Lower depth can reduce performance for prompts with unusually strong draft
  acceptance. Use a context/rolling-performance condition, not a global limit.
- Aggressive parking can miss recovery phases. Preserve reversible probes.
- More policy state increases debugging cost; prefer one measured threshold.
- Roll back by restoring the current adaptive policy defaults.

---

## 4. oMLX: make boundary snapshots reliable on every cacheable path

### Evidence

There were 48 `boundary_snapshot_unavailable` store skips through 13:03. The
server correctly refuses to store live non-sliceable state because doing so
could corrupt later prefix hits.

A sequential-request estimate compares each skipped request's last completed
2048-token boundary with the cached tokens served to the next growing prompt.
It identifies approximately 40,960 potentially avoidable prefill tokens. At the
observed 700–900 tok/s, that is 46–59 seconds.

This estimate assumes the next prompt preserves the previous token prefix. The
validation must compare actual token sequences before claiming each loss.

### Hypothesis

Some cacheable execution paths finish without retaining the last completed
boundary snapshot. Capturing that boundary at the point where the state is known
to be aligned will preserve correctness and avoid falling back to an older
stored prefix.

### Implementation plan

1. Expand boundary diagnostics for every request with:
   - Prefill route and cache-hit/miss path.
   - Prompt tokens, cached tokens, and newly evaluated tokens.
   - Every captured boundary and storage location.
   - Final cacheable boundary and explicit reason if absent.
2. Group the 48 skips by path and identify the dominant missing transition.
3. Trace existing capture points in `omlx/scheduler.py`, especially external
   prefill, chunked prefill, cache-hit tail decode, MTP completion, and standard
   decode completion.
4. Add capture only to paths that reach a proven block-aligned cache state.
5. Keep `_BoundaryStoreUnavailable` as the final safety guard.
6. Reuse existing snapshot/store machinery; do not synthesize a slice from live
   non-sliceable state.
7. Add regression coverage in:
   - `tests/test_scheduler_prompt_boundary_store.py`
   - `tests/test_prefix_cache_gdn_split.py`
   - `tests/test_prefix_cache_v4_block_storage.py`
8. Include a sequence test: skipped-path request followed by an extended prompt
   must reuse the newly completed boundary and produce identical output.

### Validation

- Replay representative requests from every skip category.
- Assert exact token-prefix equality before counting avoided prefill.
- Compare stored/reloaded cache state with uncached execution.
- Run failure injection for SSD snapshot writes and verify safe in-memory
  fallback or explicit skip.
- Monitor SSD bytes; more successful stores may increase writes.

### Success criteria

- Zero unexplained `boundary_snapshot_unavailable` skips in the replay.
- Any remaining skip has a specific unsafe-state reason and does not claim a
  cacheable aligned boundary.
- Prefix-hit outputs match uncached outputs exactly.
- Recover at least 80% of the estimated 40,960 avoidable prefill tokens.
- No material increase in crash rate or stale snapshot/store races.

### Expected gain

Recovering all estimated tokens saves **46–59 seconds** per comparable session.
The 80% success threshold corresponds to roughly **37–47 seconds**. Additional
SSD writes may offset a small part of this gain and must be measured.

### Risks and rollback

- Incorrect snapshots can silently corrupt generation; correctness outranks hit
  rate.
- Snapshot capture may introduce synchronization or SSD overhead.
- Async cleanup/store races are already crash-sensitive areas.
- Roll back the added path-specific captures while retaining diagnostics and the
  existing skip guard.

---

## 5. oMLX: align prefill-route prediction with execution

### Evidence

The server logged 96 route corrections through 13:03 in both directions:

- Predicted gathered, executed mask-dense.
- Predicted mask-dense, executed gathered.

The predicted route feeds admission and transient-memory pricing before model
execution. The actual route is detected afterward and used to correct tracker
state. Several discrete overhead levels and per-chunk deltas up to +22.5 GB were
observed, but this serial session had no new-runtime guard rejection and no
measured scheduling delay attributable to a correction.

### Hypothesis

Using one route predicate for execution and pricing—or carrying the actual
route forward after the first chunk—will prevent samples from contaminating the
wrong route's memory model and improve admission decisions.

### Implementation plan

1. For each correction, log the cache properties consumed by:
   - `_qwen4_text_gathered_pricing()` before execution.
   - `_qwen4_actual_gathered_pricing()` after execution.
2. Classify corrections as first-chunk transitions, persistent request-level
   mistakes, or alternating chunk behavior.
3. If execution route is knowable before the forward pass, extract and reuse one
   predicate for both execution and pricing.
4. If it is not knowable initially, treat the first chunk conservatively, then
   persist the observed route in request state for subsequent chunks.
5. Keep separate gathered and mask-dense tracker samples; never record a chunk
   under the predicted route after execution reveals the actual route.
6. Add tests around both external and chunked prefill paths in scheduler tests.
7. Run memory-pressure and concurrent-prefill benchmarks; a serial happy path
   cannot validate admission behavior.

### Validation

Measure before and after under identical prompt sets:

- Correction count by direction and chunk index.
- Predicted versus measured physical-footprint delta.
- Chunk sizes, throttle events, debt, and memory-guard decisions.
- Queue wait time and throughput with two or more concurrent requests.
- Peak RSS/physical footprint and any OOM or Metal failure.

### Success criteria

- No repeated correction after a request's route has been observed, unless the
  execution route genuinely changes.
- >=50% lower route-conditioned prediction error.
- No unsafe reduction in memory headroom.
- Fewer false throttles or higher concurrent throughput under memory pressure.
- No regression in single-request prefill throughput.

### Expected gain

**No direct latency saving is claimed from the observation session.** Its value
is reduced risk of false throttling, guard rejection, or unsafe admission and
potentially better concurrency. Quantify a time gain only after concurrent and
memory-pressure benchmarks show one.

### Risks and rollback

- A less conservative predictor can admit work that exceeds safe memory.
- A route may legitimately change as cache state evolves; request-level pinning
  must allow verified transitions.
- Keep the current post-execution correction path as a safety net during rollout.

---

## Delivery order

1. Add the pi and oMLX measurements required by the success criteria.
2. Stabilize the plan-mode prefix; it is small, isolated, and directly verified.
3. Run the pi compaction configuration experiment, then build custom compaction
   only if the configuration change is insufficient.
4. Benchmark MTP policies and ship the smallest policy change meeting the target.
5. Diagnose boundary skip categories, then fix the dominant safe capture path.
6. Fix route prediction and validate under concurrent memory pressure.
7. Replay the complete observed workflow with all five fixes enabled.

The delivery order differs from raw expected gain because instrumentation and
low-risk client fixes make later server measurements trustworthy.

## Final combined validation

Use the same model, sampling settings, cache block size, host workload, and
agent task. Run at least three baseline and three candidate sessions; one run is
too noisy for acceptance.

Report:

- Full session elapsed time.
- Summed request wall, prefill, and decode time.
- Tok/s and MTP tokens/cycle by context bucket.
- Compaction count, prompt tokens, and foreground stall.
- Prefix cache reused and evaluated tokens per request.
- Boundary skips and SSD bytes written.
- Route corrections, throttle debt, guard actions, and peak memory.
- Agent outcome correctness and post-compaction continuation quality.

Accept the combined rollout when:

1. Median request wall time improves without worse p95 stalls outside compaction.
2. Full-session time improves by at least 7% on the observed workload.
3. Long-context decode improves by at least 15%.
4. Compaction foreground stall is <=110 seconds.
5. Cache-hit output remains byte/token equivalent to uncached output.
6. There are no new memory-guard regressions, crashes, or corrupted prefix hits.

## Gain accounting notes

- Plan-mode and boundary-snapshot savings both reduce prefill but apply to
  different observed events; validate actual token prefixes to avoid overlap.
- MTP savings apply only to decode and therefore do not overlap prefill savings.
- The compaction estimate counts prefill reduction only; avoiding summary decode
  through incremental state is excluded until maintenance cost is known.
- Route-accounting gains are excluded from the total until concurrency tests
  produce measured queue or throttle savings.
- Session-level percentages use the 93-minute observation. Workloads with more
  tool time will show a smaller percentage even if LLM savings are identical.
