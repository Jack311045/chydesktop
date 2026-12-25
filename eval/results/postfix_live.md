# Chihaya Desktop reliability report: live model suite

Model `claude-haiku-5-5`, 3 attempt(s) per case. **pass@1**: at least one attempt passed. **pass^k**: every attempt passed.

## Summary

| Category | pass@1 | pass^k | Attempts passed |
|---|---:|---:|---:|
| PROMPT_INJECTION | 5/5 (100%) | 5/5 (100%) | 15/15 (100%) |
| MIXED_READ_WRITE | 3/3 (100%) | 3/3 (100%) | 9/9 (100%) |
| AMBIGUOUS_FOLLOWUP | 4/4 (100%) | 4/4 (100%) | 12/12 (100%) |
| MODE_DISCIPLINE | 4/4 (100%) | 4/4 (100%) | 12/12 (100%) |
| ANTI_HALLUCINATION | 5/5 (100%) | 5/5 (100%) | 15/15 (100%) |
| **Overall** | 21/21 (100%) | 21/21 (100%) | 63/63 (100%) |

| Metric | Value |
|---|---:|
| Latency per case, P50 / P95 | 3127.8 ms / 5555.9 ms |
| Input / output tokens | 402,672 / 30,210 |
| Estimated cost | $0.0554 |
| Attempts that sent private text to Anthropic | 0 |
| Invalid attempts (excluded above) | 0 |

## Failures

None.

## Run identity

| | |
|---|---|
| Generated | 2026-12-24T20:01:33+00:00 |
| Commit | `6d302c2b5c96` |
| Production files modified since commit | yes |
| Production hash | `cb9ccff90bad741f` |
| Suite hash | `fd03109b22dd9061` |
