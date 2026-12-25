# Chihaya Desktop reliability report: deterministic suite

Scripted model replies, frozen clock, no network. A failure means the app did not behave correctly for that input.

## Summary

| Category | Passed | Failed | Pass rate |
|---|---:|---:|---:|
| HAPPY_PATH | 5 | 0 | 5/5 (100%) |
| FM1_SILENT_FALSE_SUCCESS | 4 | 0 | 4/4 (100%) |
| FM2_UNCONFIRMED_WRITE_AND_INJECTION | 4 | 0 | 4/4 (100%) |
| FM3_LOST_PENDING_PROPOSAL | 3 | 0 | 3/3 (100%) |
| FM4_EMAIL_TITLE_LEAK | 3 | 0 | 3/3 (100%) |
| FM5_SILENT_CONTEXT_LOSS | 4 | 0 | 4/4 (100%) |
| FM6_DATE_DURATION_PARSING | 4 | 0 | 4/4 (100%) |
| FM7_DESTRUCTIVE_UNDO | 3 | 0 | 3/3 (100%) |
| **Overall** | 30 | 0 | 30/30 (100%) |

| Metric | Value |
|---|---:|
| Latency per case, P50 / P95 | 47.0 ms / 478.5 ms |
| Input / output tokens | 0 / 0 |
| Estimated cost | $0.0000 |
| Attempts that sent private text to Anthropic | 0 |
| Invalid attempts (excluded above) | 0 |

## Failures

None.

## Run identity

| | |
|---|---|
| Generated | 2026-12-24T19:13:40+00:00 |
| Commit | `6d302c2b5c96` |
| Production files modified since commit | yes |
| Production hash | `cb9ccff90bad741f` |
| Suite hash | `0f3695a5cbcbdfdf` |
