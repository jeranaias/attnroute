# Production Dogfooding Telemetry (`attnroute` Live Hooks)

Summary of **145,949** live hook events collected across Jesse Morgan's Claude Code & Antigravity sessions (`2026-10-04` to `2026-12-11` UTC, 23 distinct sessions, `attnroute.jsonl` = 64.78 MB).

## Hook Latency (n = 144,802)

| Metric | Value |
|---|---|
| **p50 latency** | `28.36 ms` |
| **p95 latency** | `118.49 ms` |

## Randomized A/B Arm Balance & Measurements

| Component | Total Events | A/B Arms | Key Measurement |
|---|---:|---|---|
| `output_cap` | `116,002` | `cap`: 58,154 · `held-out`: 57,848 | Ran in shadow/observe mode (`acting=0`) to measure oversized tool outputs without altering sessions: `36,251,525` `would_save_tokens_est` |
| `read_ledger` | `28,800` (`14,443` checks) | `ledger`: 14,124 · `held-out-file`: 14,081 · `held-out-turn`: 595 | `14,427` `ALLOW`, `16` duplicate-read `NOTICE`s (`100,263` `saved_tokens_est`) |
| `session_state` | `1,125` | — | `604` handbacks, `337` nudges, `184` compact alerts |

> **Scope note:** These figures are aggregate counts from single-operator dogfooding (`attnroute.jsonl`), not a multi-tenant external benchmark. `output_cap` was intentionally kept in shadow mode (`acting=0`) during this window to measure candidate savings before enabling hard truncation.
