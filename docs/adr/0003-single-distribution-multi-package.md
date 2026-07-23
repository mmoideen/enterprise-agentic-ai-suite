# ADR-0003 — Single distribution, multiple top-level import packages

**Status:** accepted (2026-07-23)

## Context

The PRD names its code by path throughout — `src/core/identity.py`,
`src/telemetry/events.py`, `src/mcp_server/middleware/auth.py`, and so on — and every
design document, docstring, and test in the repository cites those same paths (PRD §7).
The packaging question is how the seven packages (`core`, `telemetry`, `mcp_server`,
`orchestrator`, `reports`, `forecast`, `cli`) should be laid out:

1. **One top-level package** — `enterprise_agentic_ai_suite/` containing `core/`,
   `telemetry/`, … with imports like `from enterprise_agentic_ai_suite.core.identity
   import Role`.
2. **Multiple top-level packages in one distribution** — the seven packages sit
   directly under `src/`, imported as `from core.identity import Role`.

## Decision

One uv-managed distribution (`enterprise-agentic-ai-suite`) shipping the seven
top-level packages, declared explicitly in `pyproject.toml`:

```toml
[tool.hatch.build.targets.wheel]
packages = [
    "src/core", "src/telemetry", "src/mcp_server", "src/orchestrator",
    "src/reports", "src/forecast", "src/cli",
]
```

plus one console script (`suite = "cli.main:app"`), a committed `uv.lock`, and
`.python-version` pinning 3.12.

The deciding rationale is **PRD-path fidelity**: `src/core/...` in the spec *is*
`core.*` in the import system. Every reference in PRD.md, the docs/, module
docstrings ("PRD §3.2"), and the tests points at the same names a reviewer sees on
disk — no mental translation layer between the specification and the code. Module
boundaries also read as architecture: `mcp_server` importing `core` is visibly a
cross-module dependency, which the dependency rules in
[`ARCHITECTURE.md`](../ARCHITECTURE.md) constrain.

## Consequences

- Imports are short and match the documentation exactly (`from telemetry.events import
  ToolSpanEvent`).
- The wheel target must enumerate the packages explicitly (hatchling cannot infer
  seven top-level packages); adding an eighth package means touching `pyproject.toml`.
- **The tradeoff: generic top-level names.** `core`, `cli`, `reports` are
  collision-prone names that would be unacceptable in a distribution installed
  alongside arbitrary other packages — and would likely be rejected or squatted on
  PyPI. This is acceptable here because the distribution is **never published to
  PyPI**: it is a portfolio repository installed only into its own uv-managed virtual
  environment (`uv sync` from the committed lockfile). Publishing it would require
  renaming under a namespace first; this ADR is the marker for that decision.
- Tooling stays simple: ruff/pyright are pointed at `src` + `tests`, and the editable
  install gives tests the same import surface production code has.

## Alternatives considered

- **Single namespaced package** (`enterprise_agentic_ai_suite.core...`) — rejected:
  every path in the PRD and docs would diverge from the import paths, and for a repo
  whose primary audience *reads* it, that friction costs more than namespace safety
  buys. Nothing here is destined for a shared package index.
- **Seven separate distributions (monorepo of wheels)** — rejected: maximum packaging
  ceremony for zero benefit; the modules version together, share frozen contracts, and
  are always deployed together.
- **A flat `src/` without packaging (scripts + `PYTHONPATH`)** — rejected: loses the
  console entrypoint, the lockfile discipline, and the editable-install parity between
  tests and runtime.
