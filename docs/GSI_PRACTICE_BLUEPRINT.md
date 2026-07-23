# The GSI Partner Blueprint — as a practice deliverable

What a GSI or partner practice would actually take from this repository, and why the
generated blueprint is built the way it is.

## The deliverable

When a partner architect proposes an agentic workflow to an enterprise client, the
conversation ends at the same three questions this suite is built around: is it
governed, does it run the real process, and what does it cost at scale. The first two
are demonstrated live; the third needs a document that survives a CFO's scrutiny.

That document is the **GSI Partner Blueprint** — generated, not hand-written — by
running the forecast engine over recorded pilot telemetry:

```bash
uv run suite forecast --runs data/sample_runs --seats 100 --seats 10000 --mode production
```

The committed example is [`examples/sample_blueprint.md`](../examples/sample_blueprint.md)
(with machine-readable [`examples/sample_forecast.json`](../examples/sample_forecast.json)
beside it). It contains, in client-presentation order: an executive summary (cost per
process, year-1 spend per seat tier, selected API tier), the measured workload
profiles, seat-scaled spend under three cache scenarios, prompt-caching savings, a
rate-limit/capacity analysis with the binding dimension named, the manual-baseline
comparison, a complete assumptions appendix, and the exact pricing snapshot used. The
math behind every number is specified symbol-by-symbol — with a hand-checkable worked
example — in [`forecast_methodology.md`](forecast_methodology.md).

## The engagement pattern it implies

1. **Instrument a pilot, not a spreadsheet.** Run the client's workflow a handful of
   times with real agents against governed tools; the telemetry contract
   ([`telemetry_contract.md`](telemetry_contract.md)) captures tokens, cache behavior,
   request counts, and durations as a side effect of running.
2. **Forecast from measurements.** The engine averages the recorded runs into workload
   profiles and scales them by seats, adoption rate, and growth — so the spend curve is
   anchored to observed behavior, not vendor benchmarks.
3. **Swap in client-specific assumptions.** `config/benchmarks.json` (run rates, manual
   baselines), `config/model_pricing.json`, and `config/rate_limit_tiers.json` are
   plain data files with mandatory `as_of` + source fields — a practice replaces the
   illustrative values with the client's negotiated pricing, actual tier limits, and
   measured manual baselines, and regenerates.
4. **Present the capacity plan with the spend.** The production-mode analysis names the
   lowest API tier that fits, the bottleneck dimension, and a concurrency pool size —
   the questions a platform team asks in the same meeting the CFO asks about spend.

## The credibility mechanism: assumptions with provenance

The reason a generated document can be defended in front of a client is the
**provenance policy**. Every input the forecast consumes is tagged with where it came
from, and the tag travels into the rendered output:

| Tag | Meaning |
|---|---|
| `[measured]` | computed from parsed run telemetry (noted "from N runs") |
| `default` | an engine default or benchmarks-file value the user did not override |
| `flag` | explicitly set on the command line |

Rules that keep the tags honest: benchmarks-file quantities (run rates, manual
baselines) are *always* assumptions, never measurements; the pricing snapshot embeds
its `as_of` date and source, and the loader rejects tables without one; the blueprint
template renders with `StrictUndefined`, so a missing value fails the build instead of
leaving a silent gap; and the assumptions appendix is generated from the same registry
the math consumed — the document cannot claim inputs the engine did not use.

The committed example shows the effect: the executive summary's "Cost per automated
process: $0.0363" carries `[measured]`, while the 270-minute manual baseline a few
sections below carries `[assumption]` — a reviewer can tell at a glance which numbers
to trust and which to replace. The
same discipline runs through the CXO dashboard (every row `[measured]` or
`[assumption]`) — including the headline speedup figure, which is deliberately
assumption-tagged because it derives from the illustrative manual baseline.

Nothing in a client deliverable ages faster than an unlabeled number. The provenance
registry is the difference between "our model says $9,849/year at 10,000 seats" and
"your recorded runs say $9,849/year at 10,000 seats, under the named assumptions in
the appendix — and here is exactly which ones to change."

---

*Independent portfolio project — not affiliated with, endorsed by, or connected to
Workday, Inc. All figures derive from synthetic data and are illustrative.*
