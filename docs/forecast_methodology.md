# Forecast Methodology — Module 3

How the token & cost forecast engine (`src/forecast/`) turns recorded telemetry into
the seat-scaled spend and capacity figures in the GSI Partner Blueprint. The formulas
below are PRD §6.3, expanded symbol by symbol; the worked example at the end is computed
by hand from the committed test fixtures so every step can be checked without running code.

## 1. Measured inputs (PRD §6.2)

For each workflow *w*, `WorkflowProfile.from_runs` averages the parsed runs:

| Symbol | Meaning | Source |
|---|---|---|
| `P_w` | mean prompt tokens per run = input + cache_read + cache_write | `agent_turn` events |
| `O_w` | mean output tokens per run | `agent_turn` events |
| `q_w` | mean API requests per run (Σ `num_model_turns`) | `agent_turn` events |
| `h_meas` | measured cache-hit fraction = Σ cache_read / Σ prompt (pooled across runs) | `agent_turn` events |
| `w_frac` | cache-write fraction = Σ cache_write / Σ prompt (pooled) | `agent_turn` events |
| `D_w` | mean automated duration (minutes; agent latency only — human gate wait is excluded by construction) | `agent_turn` events |

The MCP server never reports token counts (it cannot see them — PRD §3.4); all token
quantities come from the agent-runtime `agent_turn` events.

## 2. Per-run cost under a cache scenario

Cache scenarios set the hit rate `h`: `zero` → 0, `measured` → `h_meas`,
`optimized` → `h_opt` (default 0.85). Given per-MTok prices `p_in`, `p_read`,
`p_write`, `p_out`:

```
w(h)   = 0 if h == 0 else min(w_frac, 1 − h)     # writes cannot exceed the non-hit share
U(h)   = (1 − h − w(h)) · P_w                    # billed uncached input tokens
c_w(h) = [U(h)·p_in + h·P_w·p_read + w(h)·P_w·p_write + O_w·p_out] / 1e6
```

At `h = 0` caching is off entirely, so cache writes are zero too. Money is `Decimal`
end-to-end; float is used only for the fractions, and token quantities cross into
`Decimal` via `Decimal(str(...))` so no binary-representation noise is introduced by
the conversion itself. Full precision is kept internally; quantization to cents happens
only at presentation.

## 3. Volume and spend

With seats `S`, runs per user per month `R_w` (from `config/benchmarks.json`, default
2.0 when a workflow is absent), YoY growth `g`, months `m = 1..M`:

```
N_w(m)      = S · R_w · (1+g)^((m−1)/12)          # YoY growth compounded monthly
cost(m, h)  = Σ_w N_w(m) · c_w(h)
year1(h)    = Σ_{m ≤ 12} cost(m, h)
cache_savings(m) = cost(m, 0) − cost(m, h_meas)
cost_per_process = c_w(h_meas)
```

Multi-workflow corpora are summed per month, each workflow priced by its own observed
model (a workflow that recorded several models is priced by the first in sorted order,
and that choice is recorded as an assumption).

## 4. Capacity analysis (`--mode production`)

At analysis month `m*` (default 12), evaluated at the largest requested seat tier:

```
λ_peak  = [Σ_w N_w(m*) / (workdays · peak_hours · 60)] · k     # runs/min, burst k = 3
RPM_req  = λ_peak · q̄        ITPM_req = λ_peak · P̄        OTPM_req = λ_peak · Ō
tier*    = lowest tier satisfying all three;  bottleneck = argmax(required / limit)
L        = λ_peak · D̄        (Little's law)
pool     = ceil(1.5 · L)
```

`q̄`, `P̄`, `Ō`, `D̄` are volume-weighted means across workflows (with one workflow they
are simply that workflow's values). Defaults: 21 workdays/month, 8 peak hours/day,
burst factor 3, concurrency safety 1.5.

## 5. Provenance policy

Every resolved input flows through the `AssumptionRegistry` with one of three tags:

| Provenance | Meaning |
|---|---|
| `measured` | computed from parsed telemetry (noted "from N runs") |
| `default` | engine default or benchmarks-file value the user did not override |
| `flag` | explicitly passed on the command line |

The registry is idempotent by name (last write wins) and is embedded verbatim in both
`blueprint.md` (assumptions appendix) and `forecast.json`, together with the exact
pricing snapshot used (`as_of` + source). Loaders reject pricing or tier tables without
an `as_of` date. Benchmarks-file quantities (run rates, manual baselines) are always
`default` — they are editable assumptions, never measurements.

## 6. Worked example (from the committed test fixtures)

Inputs: `tests/fixtures/telemetry` (run_alpha + run_beta, workflow
`headcount_approval`, model `claude-sonnet-4-5`) and
`tests/fixtures/pricing_test.json` (input $3.00, output $15.00, cache write $3.75,
cache read $0.30 per MTok).

**Measured profile.** Prompt tokens per run: alpha (2100+850+1200) + (3400+2600+0) +
(3100+2600+0) = 15850; beta (2050+900+1150) + (3300+2500+0) + (2900+2500+0) = 15300.

```
P_w    = (15850 + 15300) / 2           = 15575 prompt tokens/run
O_w    = (1570 + 1470) / 2             = 1520 output tokens/run
q_w    = (8 + 8) / 2                   = 8 API requests/run
h_meas = (6050 + 5900) / 31150         = 239/623 ≈ 0.383628
w_frac = (1200 + 1150) / 31150         =  47/623 ≈ 0.075441
D_w    = (20700 + 19300) ms / 2 runs   = 20000 ms = 1/3 minute
```

**Measured-cache per-run cost.** Since 15575 = 623 × 25, the token split is exact:

```
w(h)      = min(47/623, 1 − 239/623 = 384/623) = 47/623      (clamp does not engage)
uncached  = (623 − 239 − 47)/623 · 15575 = 337 × 25 = 8425 tokens
cache-read  = 239 × 25 = 5975 tokens        cache-write = 47 × 25 = 1175 tokens

  8425 × $3.00  = $25275.00   per MTok-scaled
  5975 × $0.30  = $ 1792.50
  1175 × $3.75  = $ 4406.25
  1520 × $15.00 = $22800.00
  total           $54273.75 / 1e6 = $0.05427375 per run
```

(The engine's float fractions carry this as $0.054273750000000006 — a ~6e-18 artifact
of binary floating point, asserted exactly in `tests/test_forecast_math.py` and
invisible at any presentation precision.)

Zero-cache: (15575×3.00 + 1520×15.00)/1e6 = **$0.069525**. Optimized (h=0.85):
uncached = 1 − 0.85 − 47/623 → 1161.25 tokens, hit 13238.75, write 1175 →
(3483.75 + 3971.625 + 4406.25 + 22800)/1e6 ≈ **$0.03466**.

**Volume & capacity at 10,000 seats, R = 2.0/user/month, g = 0.30.**

```
N(1)  = 10000 · 2                 = 20,000 runs   → month-1 spend ≈ 20000 × $0.05427 ≈ $1,085.48
N(12) = 10000 · 2 · 1.3^(11/12)   ≈ 25,437.7 runs
λ_peak   = 25437.7 / (21 · 8 · 60) · 3 ≈ 7.57 runs/min
RPM_req  = 7.57 · 8      ≈ 60.6 requests/min
ITPM_req = 7.57 · 15575  ≈ 117,914 input tokens/min
OTPM_req = 7.57 · 1520   ≈ 11,508 output tokens/min
```

Against the frozen tier fixture, tier1 (50 / 30,000 / 8,000) fails all three
dimensions; tier2 (1,000 / 450,000 / 90,000) satisfies all three → **tier2 selected**,
with **ITPM the bottleneck** (117,914/450,000 ≈ 0.26, the largest ratio). Concurrency:
L = 7.57 × 1/3 ≈ 2.52 concurrent runs; pool = ceil(1.5 × 2.52) = **4**.

## 7. Limitations

- **Single-model-per-workflow pricing.** A workflow that mixes models is priced by its
  first sorted model; per-turn model attribution would need per-turn cost splits the
  telemetry deliberately does not fabricate.
- **ITPM conservatism.** `P_w` includes cache reads, so ITPM requirements count cached
  tokens at full weight; providers that discount cache reads against ITPM will show
  more headroom than forecast.
- **Burst factor is coarse.** Peak demand is mean working-hours demand × k (default 3);
  real arrival processes are burstier at small scale and smoother at large scale.
- **Seat-linear volume with uniform growth.** `N_w(m)` assumes every seat runs `R_w`
  processes/month and growth compounds smoothly; adoption curves are usually S-shaped.
- **Cache behavior is extrapolated.** `h_meas` from a small run corpus is applied to
  future volume; cache hit rates depend on traffic shape and TTLs at scale.
