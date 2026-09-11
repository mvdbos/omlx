# omlx / qwen4_exp — Session Observation Log

Monitoring a long autonomous pi session (death-rally project) driving the local omlx
server (`Qwen3.8-Flash-Next-oQ4e-mtp`, qwen4 QSA architecture) with growing contexts.
Goal: capture reproducible evidence of decode / prefill / context / throttling /
compaction anomalies to guide omlx optimization.

## Executive Summary

Observed one full agent-session cycle on the new runtime (11:29:32 → 13:03 local):
context grew 16k → 220k tokens, one pi compaction occurred, and the context was
regrowing (77.6k at 13:03:37). The checked-in dataset contains 166 completed
requests. The dominant costs, in order of impact:

1. **Decode speed falls from ~87 tok/s (16k ctx) to ~45 tok/s (200k ctx) — but
   the per-call backbone cost is flat until ~100k.** The larger measured factor
   is MTP speculative acceptance dropping 91% → 61–63% (tok/cycle 2.8 → 1.66);
   backbone cost also rises about 10% after 100k. (F1, F2)
2. **Compaction spends 192 s on summarization**: pi sent a 138k-token prompt
   that shared 29/138468 tokens with the cache — about 161 s of full prefill
   plus 29 s of summary decode. The `Chat completion` duration includes both,
   while its `50.4 tok/s` value measures decode only. (F14, F5)
3. **Prefix cache is fragile at the boundaries**: 48 "Skipping cache store
   (boundary_snapshot_unavailable)" events occurred through 13:03, while
   pi-side context restructures such as plan mode and compaction can diverge
   before the first 2048-token block and force full re-prefills. These are
   separate cache-loss mechanisms. (F5, F6)
4. **Throttle accounting has several discrete overhead levels**, dominated by
   16.1 GB before compaction, plus per-chunk deltas up to +22.5 GB. Through
   13:03, 96 "pricing route corrected" events show that the predicted prefill
   path often differed from the executed path. (F7, F8)
5. **"Materialized decode KV cache state: 122 arrays" is token-triggered**, at
   the configured decode-token interval (256 by default for array-cache
   models). Its roughly five-second cadence reflects decode throughput, not a
   wall-clock timer. Its direct cost is not instrumented. (F4)
6. **MTP parking (fallback to standard decode) fired 166 times through 13:03**,
   with escalating 128→256→512 backoff — check the park threshold at long
   context. (F3)
7. **No prefill memory-guard rejections were observed on the new runtime** even
   at 220k context; the old runtime rejected earlier requests around 150–170k.
   This run shows improvement, not proof against recurrence. (F13)
8. Host memory: omlx RSS was 38.4–45.1 GB across the full sampler window,
   free% ranged 20–94%, and swap did not grow. SSD writes averaged 54.4 MB per
   block: 5.49 GB through 12:08 and 13.76 GB through 13:03. (F12, F11)

## Proposed fixes (prioritized)

### Pi-side

1. **Keep the plan-mode prefix stable.** F5 diverged at token 382 because the
   serialized tool definitions changed. The plan-mode extension should keep the
   same tools in the same order and gate behavior internally instead of adding,
   removing, or reordering early prompt content.
2. **Compact earlier as a low-cost experiment.** Increase
   `compaction.reserveTokens` so auto-compaction runs with less history. Measure
   total compaction time per session: smaller prompts reduce each stall but may
   cause compaction more often. `keepRecentTokens` is a separate trade-off;
   lowering it makes the rebuilt context smaller but sends more text to the
   summarizer.
3. **Replace full-history summarization.** Use pi's `session_before_compact`
   extension hook to provide an incremental summary or call a cheaper/faster
   summarizer. A custom serializer can omit assistant thinking and compress
   repetitive tool calls/results beyond pi's existing 2000-character tool-result
   truncation. Preserve `firstKeptEntryId`, file-operation details, and usage.
4. **Instrument compaction phases.** Record the selected cut point, serialized
   summary-prompt tokens, summary prefill/decode duration, and rebuilt-context
   tokens. This distinguishes selection/serialization problems from server
   throughput.

### oMLX-side

1. **Recover long-context MTP efficiency.** Benchmark draft depth and parking
   thresholds by context bucket. If depth-2/3 work costs more than its accepted
   tokens above ~140k, reduce draft depth or park earlier there; keep the
   existing standard-decode fallback.
2. **Make boundary snapshots available on every cacheable path.** Record the
   prefill/cache path with each skip, then ensure cache-hit tails and short
   prefills capture the last completed 2048-token boundary. Keep skipping live
   non-sliceable state; storing it would risk corrupt prefix hits.
3. **Use the executed prefill route for memory accounting.** Move route
   selection to the same predicate used by execution, or defer route-dependent
   charging until the actual route is known. Validate each discrete overhead
   level against measured physical-footprint deltas before changing limits.
4. **Instrument latency phases directly.** Log `prefill_s`, `decode_s`, and
   `materialize_kv_s` separately. The current completion duration is end-to-end
   but tok/s is decode-only, and step-gap comparisons cannot isolate KV
   materialization cost.
5. **Avoid speculative cache-merge work.** Plan-mode divergence at token 382
   and compaction divergence at token 29 leave no complete cache block to reuse.
   Revisit non-prefix cache reuse only if the pi-side fixes still leave this as
   a measured bottleneck.

## Time conventions & runtime boundary (important)

- **Server log timestamps are local time** (CEST, UTC+02:00): `/Users/matthijs/.omlx/logs/server.log`
- **Pi session jsonl timestamps are UTC** (suffix `Z`): `…/2026-09-06T09-29-32-302Z_….jsonl`
- **Runtime boundary**: the monitored pi session started `2026-09-06T09:29:32.302Z`
  = `11:29:32` local. The omlx server log contains data from an **older omlx runtime**
  before that (roughly 10:25–11:26 local, prompts 143k–169k, tok/s 24–50). All
  performance findings below are restricted to the **new runtime** (log lines
  `>= 2026-09-06 11:29:32` local) unless explicitly marked "old runtime". The
  checked-in request dataset ends at `13:03:37`; the host sampler ends at
  `13:03:45`. Later live-log entries are excluded.

## Sources

| Source | Path |
|---|---|
| omlx server log (live) | `/Users/matthijs/.omlx/logs/server.log` |
| omlx crash log | `/Users/matthijs/.omlx/logs/crash.log` |
| pi session (target) | `/Users/matthijs/.pi/agent/sessions/--Users-matthijs-Projects-death-rally--/2026-09-06T09-29-32-302Z_01a0760d-358e-7250-8eef-22b93e837b01.jsonl` |
| host memory sampler | `docs/observation/host_sampler.sh` → `docs/observation/data/host_mem.csv` (15 s cadence, ran 11:46:40 → 13:03:45 local, 308 samples) |
| request dataset | `docs/observation/dataset.py` → `docs/observation/data/requests.jsonl` (default cutoff = session start) |

Re-run against the current live log without overwriting the checked-in snapshot:

```bash
python3 docs/observation/dataset.py /Users/matthijs/.omlx/logs/server.log --out /tmp/requests.jsonl
python3 docs/observation/analyze.py --log /Users/matthijs/.omlx/logs/server.log --since "2026-09-06"
```

The live log continued after this observation window, so current totals will be
higher. Historical request tables below use the checked-in `requests.jsonl`;
raw-event counts use explicit timestamp bounds against `server.log`.

---

## F1 — Decode tok/s declines from ~87 (16k) to ~45 (200k) context; per-call cost flat until ~100k

**Severity: medium. Table window: `11:30:39` → `12:41:59` local (116 requests, prompts below 200k).**

*Corrects an earlier version of this log that mixed in old-runtime data (before
`11:29:32` local) and concluded a 2.3x degradation with rising per-call cost. With
the new runtime only, the per-cycle backbone cost is flat and the tok/s decline is
driven by MTP acceptance (F2).*

Decode tok/s by prompt length (from `Chat completion:` lines, new runtime only;
updated 12:41 local to include the 160k–200k regime):

```
bucket            n   mean tok/s  min   max
  0-20000         2      86.8    82.8  90.7
 20000-40000      8      74.3    58.7  89.7
 40000-60000     10      63.2    54.2  76.3
 60000-80000     18      62.2    51.0  76.2
 80000-100000    18      56.0    48.5  68.8
100000-120000    18      52.4    46.9  61.9
120000-140000    12      50.1    47.0  55.5
140000-160000     8      47.8    44.7  50.7
160000-180000    13      45.5    42.8  49.7
180000-200000     9      45.0    42.1  47.5
```

`corr(tok/s, prompt) = -0.833`, n=116. The decline is now clearly
**sub-linear**: −40% from 40k→100k but only −10% from 140k→200k.
It flattens out around ~45 tok/s.

Per-cycle decode cost by context (from the immediately preceding `MTP[…] finish`
`timing[backbone=…]` record paired with each serial completion):

```
 ctx        n   bb/cyc ms   bb/tok ms   tok/cyc  acc%
  0-20000   2     31.6        11.3        2.80    91
 20000-40000  8   30.3        13.2        2.32    85
 40000-60000 10   31.2        14.6        2.16    82
 60000-80000 18   33.3        15.6        2.15    81
 80000-100000 18  33.7        16.9        2.02    76
100000-120000 18  33.6        17.6        1.92    75
120000-140000 12  34.5        18.7        1.85    73
140000-160000  8  36.3        20.3        1.81    71
160000-180000 13  36.3        21.4        1.71    63
180000-200000  9  36.0        22.0        1.66    61
```

`corr(bb/cyc, prompt)` stays weak (+0.4) up to ~100k, **then bb/cyc starts
creeping up (33.6 → 36.0 ms, +7%) from 100k→200k** — the first sign of
per-call cost growth, at very long context only.
`corr(tok/cycle, prompt) = -0.631` remains the strongest measured correlate of the tok/s decline.

**Interpretation**: qwen4's per-call backbone cost is roughly flat until ~100k
context, then grows about 10% by 200k. Falling speculative-decode efficiency is
the larger measured component, though this observational decomposition does not
exclude attention or KV-maintenance costs.

**Reproduction**: `python3 docs/observation/dataset.py /Users/matthijs/.omlx/logs/server.log`
prints the bucketed table and correlations.

---

## F2 — MTP speculative acceptance falls with context; tok/cycle 2.8→1.66

**Severity: medium. Same window as F1.**

```
 ctx            n   mean accept%   mean tok/cycle
  0-20000       2      90.9           2.80
 20000-40000    8      85.1           2.32
 40000-60000   10      81.8           2.16
 60000-80000   18      81.3           2.15
 80000-100000  18      76.4           2.02
100000-120000  18      75.0           1.92
120000-140000  12      73.0           1.85
140000-160000   8      71.0           1.81
160000-180000  13      63.0           1.71
180000-200000   9      61.2           1.66
```

`corr(acc%, prompt) = -0.586`, `corr(tok/cycle, prompt) = -0.631` (n=116).
Accept% falls from ~91% (16k) to ~61–63% (160k–200k) — the decline steepens
again after 140k. Depth breakdown shows collapses cluster at d2/d3 (e.g.
`depth[d1=88/116,d2=32/39,d3=3/3]` at `11:45:15.213`), the deeper draft heads
reject most at long context.

This is the largest observed component of the long-context decode slowdown;
dynamic draft depth and parking thresholds should be benchmarked before changing defaults.

---

## F3 — MTP parking with escalating backoff (128→256→512 standard tokens)

**Severity: informational / design observation. Window: `11:29:32`→`12:08:00` local.**
**Counts in window: 51 `finish=parked` events, 49 `re-entry probe started` events.**

When acceptance is low the engine "parks" MTP and falls back to standard decode
for N tokens before re-probing, and the backoff escalates:

```
2026-09-06 11:53:39,922 … MTP[83] parked for 128 standard tokens before re-entry probe
2026-09-06 11:53:39,922 … MTP[83] finish=parked tokens=59 cycles=…
2026-09-06 11:53:53,305 … MTP[83] parked for 128 standard tokens …
2026-09-06 11:53:56,660 … MTP[83] parked for 256 standard tokens …
2026-09-06 11:54:02,620 … MTP[83] parked for 512 standard tokens …
```

Example with accept collapse and re-entry:
```
2026-09-06 11:32:18,103 … MTP[35] parked for 128 standard tokens before re-entry probe
2026-09-06 11:32:18,103 … MTP[35] finish=parked tokens=977 cycles=586 tok/cycle=1.67 accept=389/611 (63.7%) …
2026-09-06 11:32:20,498 … MTP[35] re-entry probe started after 128 standard tokens
2026-09-06 11:32:20,708 … MTP[35] re-entry probe succeeded
```

**Interpretation**: parking is a deliberate protection that falls back to
standard decode when MTP acceptance is poor. It is frequent: 51 parks in the
initial 38.5-minute window and 166 through 13:03. Benchmark the threshold and
cooldown by context bucket rather than treating every park as a fault.

---

## F4 — Token-triggered "Materialized decode KV cache state: 122 arrays" during decode

**Severity: needs measurement. Window: `11:29:32`→`12:08:00` local. 235 events.**

During long decodes the scheduler logs:

```
2026-09-06 11:36:15,317 … Materialized decode KV cache state: 122 arrays
2026-09-06 11:36:19,638 … Materialized decode KV cache state: 122 arrays
2026-09-06 11:36:23,886 … Materialized decode KV cache state: 122 arrays
```

Consecutive events have a 4.97 s median interval in this window (4.83 s when
inter-request gaps over 10 s are excluded). The implementation explains this
cadence: `Scheduler.step()` increments `_tokens_since_kv_cache_eval` by emitted
responses and materializes once `_decode_eval_kv_cache_interval` is reached.
The default is 256 tokens for models with array caches. The longer interval at
long context therefore follows lower decode throughput; it is not evidence of a
wall-clock trigger.

Earlier step-gap comparisons (2.6 s around an event versus 84 ms otherwise)
are confounded by all work between those log lines and do not measure the
materialization itself. The operation calls `mx.eval`, so it may synchronize
the stream, but its direct wall time is currently unknown. Add a timer around
`_eval_generation_batch_cache()` before attributing decode cost to it.

---

## F5 — Pi context switch invalidates prefix cache → full re-prefill (63 s stall)

**Severity: high impact on agent-loop latency. Occurred `11:38:33`→`11:39:36` local.**

At `11:38:32.979Z` (= `11:38:32` local) the pi session posted
`customType: "plan-mode-execute"` with a new 8-step plan. The next omlx request
(`11:38:32,992` local, `messages=46`) then diverged from all stored prefixes at
token 382:

```
2026-09-06 11:38:33,670 … Cache miss for c70fa7d8-30fe-4526-b684-92ed9b9223bb
2026-09-06 11:38:33,672 … Request c70fa7d8…: prefix probe vs stored d0d4ae74…: common_prefix=382/43008 to…
```

The server re-prefilled the whole 53961-token prompt in 2048-token chunks
(`11:38:33`→`11:39:34`, ~61 s, ~885 tok/s), then decoded 109 tokens in ~2 s:

```
2026-09-06 11:39:36,416 … Chat completion: model=…, 109 tokens in 63.30s (65.7 tok/s), prompt: 53961, …
```

The completion line contains metrics with different scopes: `63.30s` is
end-to-end, while `65.7 tok/s` is computed from generation time after the first
token. It does not mix prefill into tok/s; the log should label both durations.

pi-side trigger, for correlation:
```
{"type":"custom_message","customType":"plan-mode-execute","timestamp":"2026-09-06T09:38:32.980Z", … "Execute the plan. …"}
```

**Interpretation**: a pi-side context restructure can invalidate reuse when it
changes the prompt before the first complete cache block. Here plan mode changed
the serialized tool prefix and divergence occurred at token 382, so no 2048-token
block was reusable. The practical fix is to keep the stable prefix stable; cache
persistence or merging cannot recover a non-matching first block.

---

## F6 — "Skipping cache store: boundary_snapshot_unavailable" (48 events through 13:03)

**Severity: medium (silent cache-ability loss). Examples `11:30:39.302` and
`11:31:44.158` local.**

```
2026-09-06 11:30:39,302 … Skipping cache store for 00c36e78-…: reason=boundary_snapshot_unavailable tokens=16782 block_size=2048 available_boundaries=0; storing live non-sliceable state would corrupt later prefix hits
2026-09-06 11:31:44,158 … Skipping cache store for 9c3806f8-…: reason=boundary_snapshot_unavailable tokens=36244 block_size=2048 avail…
```

There were 19 skips through 12:08 and 48 through 13:03. When this happens the
request's new prefix blocks are **not** persisted, so a later request may need to
prefill a larger tail. This is separate from F5, where a stored prefix existed
but the prompt diverged at token 382. The first request of the session
(`00c36e78`, prompt 16782) also skipped its store.

**Interpretation**: the log proves no completed boundary snapshot was available;
it does not prove which prefill path caused that state. Include the executed
prefill/cache path and captured-boundary count in diagnostics, then cover the
missing paths while retaining the corruption-prevention guard.

---

## F7 — Throttle accounting: discrete overhead levels and +22.5 GB grow events

**Severity: medium (memory-accounting accuracy). Initial window: `11:29:32`→`12:08:00` local, 184 throttle events.**

Overhead distribution through 12:41 local:
```
222  overhead=16111.34MB   (dominant)
 15  overhead=17677.49MB
 11  overhead=17153.58MB   (first appears 12:32:01.397 around kv 174k)
  9  overhead=33826.33MB
```

The levels are discrete, but the log alone does not identify them as weights,
QSA reservations, or doubling. After compaction still more levels appear, so
`overhead` is not a single fixed charge.

Examples with timestamps:
```
2026-09-06 11:45:09,969 … [throttle:external] qwen4-flat rid=867bb1ef… n=2048 kv_len=75776 delta=7682.83MB static=1099.12MB overhead=16111.34MB debt=0.00MB
2026-09-06 11:45:10,723 … [throttle:external] qwen4-flat rid=867bb1ef… n=410 kv_len=77824 delta=-6212.86MB static=220.68MB overhead=16111.34MB debt=6212.86MB
2026-09-06 11:56:28,025 … [throttle:external] qwen4-flat rid=274dda21… n=2048 kv_len=106496 delta=22477.70MB static=…   <- largest single grow
2026-09-06 11:56:13,634 … [throttle:external] qwen4-flat rid=7708d866… n=2048 kv_len=106496 delta=22243.39MB static=…
2026-09-06 11:51:39,637 … [throttle:external] qwen4-flat rid=9fb28175… n=2048 kv_len=92160 delta=20689.39MB static=…
```

In the initial window, 60 of 184 events have negative deltas and max debt is
26.5 GB. The +20–22.5 GB chunk deltas deserve comparison with physical-footprint
samples before changing scheduler limits; the accounting values alone do not
show over-reservation or blocked concurrency.

---

## F8 — Prefill routing prediction misses: "pricing route corrected after execution"

**Severity: medium (scheduler accuracy). Examples `11:38:35.116`, `11:38:37.470` local.**

```
2026-09-06 11:38:35,116 … Qwen4 prefill pricing route corrected after execution: rid=c70fa7d8… predicted=gathered actual=mask_dense q…
2026-09-06 11:38:37,470 … Qwen4 prefill pricing route corrected after execution: rid=c70fa7d8… predicted=mask_dense actual=gathered q…
```

Both directions occur (predicted gathered→actual mask_dense, and the reverse).
There were 32 corrections through 12:08, 66 through 12:41, and 96 through 13:03.
This happens on chunked prefills, including repeatedly for the F5 request.
Because the predicted route feeds pricing before execution, align its predicate
with the execution path or charge the route-dependent component afterward.

---

## F9 — Full-chunk gathered prefill slows from ~900 tok/s to ~700 tok/s

**Severity: informational. Window: session start → 12:41 local, 105 full chunks.**

For reproducibility, this table includes only `query=2048` gathered-prefill
steps and measures from that log line to the following external-throttle line:

```
kv                 n   mean tok/s   min
  0-20000         13      897       775
 20000-40000      11      916       888
 40000-60000       9      864       773
 60000-80000      13      804       752
 80000-100000     12      801       765
100000-120000     11      803       787
120000-140000     12      771       730
140000-160000      9      729       718
160000-180000      7      712       699
180000-200000      8      682       660
```

This proxy includes logging/scheduler overhead and is not a kernel-only timer,
but the long-context slowdown is clear. At ~700 tok/s, a 3k-token uncached tail
costs about 4.3 s. Add an explicit prefill timer before using finer differences
for optimization decisions.

---

## F10 — Prior hard crash: Fatal Python error: Aborted (pre-session, timestamp unknown)

**Severity: high (recurrence risk). Timestamp: NOT recoverable — crash.log has no
header timestamps; predates this session.**

```
Fatal Python error: Aborted
Thread … (most recent call first):
  … omlx/scheduler.py line 1460 in _do_external_prefill
  … omlx/scheduler.py line 3370 in _schedule_waiting
  … omlx/scheduler.py line 4018 in step
Thread … (most recent call first):
  … omlx/cache/boundary_snapshot_store.py line 318 in _writer_loop
Thread … (most recent call first):
  … omlx/cache/paged_ssd_cache.py line 962 in _writer_loop
```

The crash snapshot includes threads in the same concurrently active phases seen
here (external prefill, boundary-snapshot writer, SSD-cache writer), but the
trace does not establish which thread caused the abort. Preserve a timestamped
fresh crash log if it recurs.

---

## F11 — SSD tier-cache write volume: ~54.4 MB/block, 101 blocks in window

**Severity: informational. Window: `11:29:32`→`12:08:00` local. Example `11:30:44.526`.**

```
2026-09-06 11:30:44,526 … Enqueued block for SSD cache write: 5b7219ca299cc85d…, size=54.30 MB
```

101 blocks × ~54.4 MB = **5.49 GB written in this 38.5-minute window**. Through
13:03 the total is 253 blocks / 13.76 GB. A boundary snapshot contains 48 layer
states, but the SSD tier stores content-addressed blocks; the log does not show
that every turn rewrites the full prefix. Track unique block writes and bytes
per request over a full day before changing persistence.

---

## F12 — Host memory: RSS 41–45 GB initially; free% ranges 20–94%

**Severity: informational. Sampler started `11:46:40` local; initial comparison window ends `12:08:00`.**

Samples (15 s cadence, `host_mem.csv`):
```
2026-09-06T12:05:45+02:00 rss=43014MB cpu=67.7 load=3.05 free%=34
2026-09-06T12:06:00+02:00 rss=44742MB cpu=39.4 load=3.49 free%=28
2026-09-06T12:06:45+02:00 rss=43118MB cpu= 2.4 load=3.99 free%=94
2026-09-06T12:07:15+02:00 rss=43191MB cpu=101.4 load=4.03 free%=32
```

RSS range is 41.3–44.9 GB in this initial window and 38.4–45.1 GB over all 308
samples. Free memory reaches 20%, not 28%, and returns to 94%; swap remains
constant at 0.12 MB. The cadence is consistent with request activity, but the
15-second sampler cannot validate individual throttle-accounting deltas.

---

## F13 — Prefill memory-guard rejections at high context (old runtime, watch for recurrence)

**Severity: high when it fires. Old-runtime examples: `10:06:10.012`, `10:18:10.084`, and a near-miss throttle at `11:18:26.688` local. Zero occurrences on the new runtime through `12:41` local even though context reached 198k — the new runtime's guard has not fired.**

```
2026-09-06 10:06:10,012 - omlx.scheduler - WARNING - Request f4d4b079… rejected by prefill memory guard: Prefill would require ~118.67 GB peak (current 91.93 GB + KV+SDPA 26.73 GB) but dynamic ceiling is 109.93 GB.
2026-09-06 10:18:10,084 - omlx.scheduler - WARNING - Request 46aadbc8… rejected by prefill memory guard: Prefill would require ~114.31 GB peak (current 87.56 GB + KV+SDPA 26.75 GB) but dynamic ceiling is 109.83 GB.
2026-09-06 11:18:26,688 - omlx.scheduler - INFO - Prefill throttled for 620a52fd…: chunk 1445 -> 416 (usage 97.85GB vs sizing target 103.99GB, dynamic ceiling 115.55GB)
```

Both rejections are **before** the session start (`11:29:32` local) so they ran
on the old runtime, but they show the guard actively rejecting/trimming prefills
when KV+SDPA peaks exceed the dynamic ceiling. The 11:18 event shows the
recovery path (chunk shrunk 1445→416). **Watch for this warning on the new
runtime as the session approaches 150k+ context** — a rejection mid-session
would surface as a failed request to the pi agent.

---

## F14 — pi compaction: summarization costs 192 s (prefill ~161 s + decode 29 s)

**Severity: high. Summarization request: `12:49:51` → `12:53:03`; first post-compaction response completed at `12:53:32`.**

First compaction of the session, captured end-to-end.

### Sequence (server log, local time)

```
12:49:51,439  Chat completion: … prompt: 220531 …          <- last turn before compaction (max context)
12:49:51,505  Chat completion request received: … messages=2, stream=True …   <- the summarization request
12:49:52,006  Request 55ddf39f…: prefix probe vs stored 8f251450…: common_prefix=29/138468 tokens (~0 b…)
12:49:52,008  Reserved QSA indexer capacity for 138467 tokens across 12 caches (no mid-prefill doubling)
12:49:53,251  [throttle:external] … n=2048 kv_len=0 delta=-9087.80MB …
12:49:53,251 → 12:52:34,572  full prefill: 67× 2048-token chunks + one 1251-token tail (~161 s, ~858 tok/s)
12:52:34,588  Scheduled request 55ddf39f… (uid=166) with 1 tokens to process (138468 total), with cache
12:52:34,660  MTP path activated for uid=166 … primed=0
12:53:03,781  MTP[166] finish=stop tokens=1463 cycles=783 tok/cycle=1.87 accept=678/934 (72.6%) …
12:53:03,866  Chat completion: … 1462 tokens in 192.11s (50.4 tok/s), prompt: 138468, finish_reason=stop
12:53:31,981  pi-side compaction event (see below)
12:53:31,980  Chat completion: … 969 tokens in 28.08s (71.9 tok/s), prompt: 12152   <- fresh compacted context
```

### pi-side event (UTC)

```json
{"type": "compaction", "id": "07dd5422", "parentId": "00f22077",
 "timestamp": "2026-09-06T10:53:31.981Z",
 "summary": "\n\n## Goal\nDifferentiate tyre skid marks by surface …"}
```

### Host memory during the event (host_mem.csv, 15 s cadence)

```
12:49:56  rss=40237MB cpu=18.3 free%=34
12:50:41  rss=40375MB cpu=12.1 free%=30
12:51:42  rss=40542MB cpu=11.9 free%=28
12:52:42  rss=40688MB cpu=79.9 free%=32   <- decode phase begins
12:52:57  rss=40801MB cpu=73.6 free%=32
```
RSS stayed near 40 GB with no sampled spike. The first throttle record had a
`-9087.80MB` accounting delta, but that value alone does not prove which
allocation was released.

### What this means

1. The completion line reports **192.11 s end-to-end** and **50.4 tok/s for
   decode only**. Pure decode was 1463 tokens / 29.1 s = 50.3 tok/s at 138k,
   consistent with F1; the fields need clearer labels rather than a different
   throughput calculation.
2. **The summarization request had no reusable prefix block**:
   `common_prefix=29/138468`. It therefore prefills all 138k tokens in about
   161 s at ~858 tok/s.
3. **Post-compaction the cycle restarts**: prompt drops 220531 → 138468 (summary
   request) → 12152 (fresh compacted context), and decode speed recovers to
   71.9 tok/s. Prompt then regrows (45148 at 12:54:08, 45893 at 12:54:12).
4. The compaction summary itself (1462 tokens) decoded at tpc=1.87, accept 72.6%
   — normal MTP behavior at 138k, not degraded.

**Optimization target**: reduce the summarization input or maintain an
incremental summary. Ordinary prefix caching cannot reuse the active
conversation because the summarization prompt diverges at token 29, and decode
cannot begin until the complete prompt has been evaluated. See the prioritized
fixes above.

---

## Appendix — context growth & compaction watch

Prompt trajectory (new runtime): `16782` (11:30:39) → `92364` (11:51:08) →
`160007` (12:23:26) → `220531` (12:49:51, max pre-compaction) →
**compaction at 12:49:51–12:53:32 (F14)** → `12152` (12:53:32, fresh compacted
context) → `45893` (12:54:12) → `77629` (13:03:37, regrowing).

Compaction happened **once** so far (see F14 for the full trace). Expected:
context may regrow toward the compaction threshold. Compare any later compaction
against F14; observed full-chunk prefill throughput depends on context and was
roughly 700–900 tok/s.

## Tooling
- `docs/observation/host_sampler.sh` — detached 15 s host sampler
  (RSS, load, free %, pageins, decompressions, swap). PID in
  `data/host_sampler.pid`. Stop: `kill $(cat data/host_sampler.pid)`.
- `docs/observation/dataset.py` — per-request dataset + correlations
  (default cutoff = session start `2026-09-06 11:29:32`).
