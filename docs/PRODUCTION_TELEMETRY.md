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
| `output_cap` | `116,002` | `cap`: 58,154 · `held-out`: 57,848 | The treated arm was not logged because of a bug (below); `36,251,525` `would_save_tokens_est` counts what was logged |
| `read_ledger` | `28,800` (`14,443` checks) | `ledger`: 14,124 · `held-out-file`: 14,081 · `held-out-turn`: 595 | `14,427` `ALLOW`, `16` duplicate-read `NOTICE`s (`100,263` `saved_tokens_est`) |
| `session_state` | `1,125` | — | `604` handbacks, `337` nudges, `184` compact alerts |

> **Scope note:** aggregate counts from one developer's use, not an external benchmark.

## Correction, 2026-12-30

An earlier version of this page said `output_cap` ran in observe-only mode in this period. That
was wrong. The cap was shortening output from 4 November; a logging bug, fixed in 1.3.0, recorded
only the commands it had left alone. Each command's arm is a hash of the session and the command,
so the trial could be recovered from the transcripts:

| 20 November to 30 December 2026, 50% holdout | |
|---|---|
| Sessions | 18 |
| Commands with the cap / held out | 14,890 / 15,078 |
| Mean characters returned | 1,409 / 1,876 |
| Bash output | **24.9% less**, 95% interval 16.9% to 29.4% (whole sessions resampled) |
| Capped results found in the held-out arm | 10 (ideally 0) |

Recompute it: `python scripts/cap_trial.py --since 2026-11-20T04 --holdout 50`. It measures Bash
output, not the bill.
