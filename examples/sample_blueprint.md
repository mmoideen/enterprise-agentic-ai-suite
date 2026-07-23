# GSI Partner Blueprint — Agentic Workflow Cost & Capacity Forecast

> Derived offline from 2 recorded run(s) across 1 workflow(s); every figure is provenance-tagged. Generated 2026-07-23T22:21:26.988Z.

## Executive summary

- **Cost per automated process: $0.0363** under the measured cache-hit rate `[measured]`
- Year-1 spend at **100 seats**: **$98.49** with measured caching `[assumption: 30.0% yearly growth, benchmark run rates]`
- Year-1 spend at **10,000 seats**: **$9,848.64** with measured caching `[assumption: 30.0% yearly growth, benchmark run rates]`
- Capacity: **tier2** covers projected peak demand; the binding dimension is **itpm** `[assumption: burst factor 3.0]`

## Measured workload profiles `[measured]`

Averages over the recorded runs parsed for this forecast.

| Workflow | Runs sampled | P_w (prompt tok/run) | O_w (output tok/run) | q_w (API req/run) | Cache hit | Cache write | Mean duration | Mean cost/run |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| headcount_approval | 2 | 18,792 | 793 | 6.0 | 84.3% | 15.6% | 0.29 min | $0.0365 |

## Spend forecast `[assumption: seat-linear volume, 30.0% yearly growth compounded monthly]`

### 100 seats

Run and token volume `[assumption: runs/user/month from benchmarks]`:

| Workflow | Runs, month 1 | Runs, month 12 | Tokens, month 1 | Tokens, month 12 |
|---|---:|---:|---:|---:|
| headcount_approval | 200 | 254 | 3,917,100 | 4,982,103 |

Monthly spend by cache scenario:

| Scenario | Cache hit h | Month 1 | Month 6 | Month 12 | Month 24 | Month 36 | Year 1 | 36-month total |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| zero | 0.0% | $16.72 | $18.66 | $21.27 | $27.65 | $35.95 | $226.97 | $905.60 |
| measured | 84.3% | $7.26 | $8.09 | $9.23 | $12.00 | $15.60 | $98.49 | $392.96 |
| optimized | 85.0% | $7.15 | $7.98 | $9.10 | $11.83 | $15.38 | $97.08 | $387.36 |

### 10,000 seats

Run and token volume `[assumption: runs/user/month from benchmarks]`:

| Workflow | Runs, month 1 | Runs, month 12 | Tokens, month 1 | Tokens, month 12 |
|---|---:|---:|---:|---:|
| headcount_approval | 20,000 | 25,438 | 391,710,000 | 498,210,334 |

Monthly spend by cache scenario:

| Scenario | Cache hit h | Month 1 | Month 6 | Month 12 | Month 24 | Month 36 | Year 1 | 36-month total |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| zero | 0.0% | $1,672.33 | $1,865.51 | $2,127.01 | $2,765.11 | $3,594.64 | $22,696.67 | $90,559.73 |
| measured | 84.3% | $725.66 | $809.49 | $922.96 | $1,199.85 | $1,559.80 | $9,848.64 | $39,296.07 |
| optimized | 85.0% | $715.32 | $797.95 | $909.80 | $1,182.74 | $1,537.56 | $9,708.23 | $38,735.84 |

## Prompt-caching impact

| Seats | Year 1, zero (h=0.0%) | Year 1, measured (h=84.3%) | Year 1, optimized (h=85.0%) | 
|---:|---:|---:|---:|
| 100 | $226.97 | $98.49 | $97.08 | 
| 10,000 | $22,696.67 | $9,848.64 | $9,708.23 | 

- At **100 seats**, the measured cache-hit rate saves **$12.04 in month 12 alone** versus running with caching disabled `[measured cache rate applied to assumed volume]`.
- At **10,000 seats**, the measured cache-hit rate saves **$1,204.05 in month 12 alone** versus running with caching disabled `[measured cache rate applied to assumed volume]`.

## Capacity & rate limits `[assumption: burst factor 3.0, 21 workdays × 8 peak hours/day]`

Peak demand at analysis month 12: **λ_peak = 7.57 runs/minute** (burst-adjusted).

| Requirement | Projected need |
|---|---:|
| Requests/min (RPM) | 45 |
| Input tokens/min (ITPM) | 142,273 |
| Output tokens/min (OTPM) | 6,004 |

| Tier | RPM limit | ITPM limit | OTPM limit | Fits? | Headroom |
|---|---:|---:|---:|:-:|---:|
| tier1 | 50 | 30,000 | 8,000 | no | — |
| tier2 | 1,000 | 450,000 | 90,000 | yes | 3.2× |
| tier3 | 2,000 | 800,000 | 160,000 | yes | 5.6× |
| tier4 | 4,000 | 2,000,000 | 400,000 | yes | 14.1× |

- Selected tier: **tier2** (lowest tier satisfying all three dimensions)
- Bottleneck dimension: **itpm** (largest required/limit ratio)
- Concurrency (Little's law): **L = 2.19** concurrent runs at peak
- Recommended client pool size: **4** (ceil(1.5 × L))

## Cost per process vs manual baseline

| Workflow | Automated duration `[measured]` | Manual baseline `[assumption]` | Measured cost/run `[measured]` |
|---|---:|---:|---:|
| headcount_approval | 0.29 min | 270.0 min | $0.0365 |

Manual baselines are illustrative benchmarks, not measurements — see the assumptions appendix.

## Assumptions appendix

Every non-measured input below is either an engine default or a CLI flag; measured rows come from the recorded runs.

| # | Name | Value | Provenance | Note |
|---:|---|---|---|---|
| 1 | `D_w.headcount_approval` | 0.28935235833333334 | measured | from 2 runs |
| 2 | `O_w.headcount_approval` | 793.0 | measured | from 2 runs |
| 3 | `P_w.headcount_approval` | 18792.5 | measured | from 2 runs |
| 4 | `analysis_month` | 12 | default | engine default |
| 5 | `burst_factor` | 3.0 | default | engine default |
| 6 | `cache_scenarios` | zero, measured, optimized | default | engine default |
| 7 | `capacity_seats` | 10000 | default | capacity analyzed at the largest requested seat tier (worst case) |
| 8 | `concurrency_safety` | 1.5 | default | engine default |
| 9 | `growth` | 0.3 | default | engine default |
| 10 | `h_meas.headcount_approval` | 0.8430224823732873 | measured | from 2 runs |
| 11 | `h_opt` | 0.85 | default | engine default |
| 12 | `horizon_months` | 36 | default | engine default |
| 13 | `itpm_accounting` | prompt tokens include cache reads | default | cache reads counted toward ITPM conservatively; provider limits may discount cached reads |
| 14 | `manual_baseline_minutes.headcount_approval` | 270.0 | default | illustrative benchmark from benchmarks.json |
| 15 | `mode` | production | flag | set on the command line |
| 16 | `peak_hours_per_day` | 8 | default | engine default |
| 17 | `q_w.headcount_approval` | 6.0 | measured | from 2 runs |
| 18 | `runs_per_user_per_month.headcount_approval` | 2.0 | default | from benchmarks.json |
| 19 | `seats` | 100, 10000 | flag | set on the command line |
| 20 | `w_frac.headcount_approval` | 0.15633896501263803 | measured | from 2 runs |
| 21 | `workdays_per_month` | 21 | default | engine default |

## Pricing snapshot

Rates as of **2026-07-23** — source: https://docs.claude.com/en/docs/about-claude/pricing — verify against the live pricing page before quoting externally

| Model | Input $/MTok | Output $/MTok | Cache write 5m $/MTok | Cache read $/MTok |
|---|---:|---:|---:|---:|
| claude-sonnet-5 | 3.5 | 22.5 | 4.375 | 0.35 |

---

*Independent portfolio project — not affiliated with, endorsed by, or connected to Workday, Inc. All underlying data is synthetic and all figures are illustrative; each is tagged `[measured]` (from recorded runs) or `[assumption]` (default or flag). Not financial guidance.*