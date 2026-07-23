"""Per-run and per-workflow aggregates feeding the Module 3 forecast.

``RunStats`` reduces one ``RunRecord`` to the sums the forecast engine needs;
``WorkflowProfile`` averages runs of the same workflow into the measured
inputs of PRD §6.2 — mean prompt tokens ``P_w``, mean output tokens ``O_w``,
mean API requests ``q_w``, measured cache-hit fraction ``h_meas``, cache-write
fraction ``w_frac``, and mean automated duration ``D_w`` — which §6.3 turns
into cost, cache-savings, and capacity forecasts.
"""

from collections import Counter, defaultdict

from pydantic import BaseModel, Field

from telemetry.parser import RunRecord

_UNKNOWN_WORKFLOW = "unknown"


def _most_common(values: list[str], default: str) -> str:
    counts = Counter(values)
    if not counts:
        return default
    return counts.most_common(1)[0][0]


class RunStats(BaseModel):
    """Sums over one run's telemetry (token, cost, latency, governance)."""

    run_id: str
    workflow: str = Field(description="Most common workflow among agent turns, else 'unknown'.")
    prompt_tokens: int = Field(
        description="Σ (input + cache_read + cache_write) tokens over agent turns."
    )
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    api_requests: int = Field(description="Σ num_model_turns — one API request per model turn.")
    cost_usd: float
    automated_duration_minutes: float = Field(
        description=(
            "Σ agent-turn latency_ms / 60000. Pure compute time: agent turns record "
            "only model/tool execution latency, so human wait (e.g. the approval "
            "gate) is excluded by construction, not by subtraction."
        )
    )
    tool_calls: int = Field(description="Count of server-side tool spans, including denials.")
    denials: int = Field(description="Tool spans whose authz_decision starts with 'deny'.")
    models: list[str] = Field(description="Sorted distinct models seen in agent turns.")

    @classmethod
    def from_record(cls, record: RunRecord) -> "RunStats":
        turns = record.agent_turns
        spans = record.tool_spans
        return cls(
            run_id=record.run_id,
            workflow=_most_common([turn.workflow for turn in turns], _UNKNOWN_WORKFLOW),
            prompt_tokens=sum(
                turn.input_tokens + turn.cache_read_tokens + turn.cache_write_tokens
                for turn in turns
            ),
            output_tokens=sum(turn.output_tokens for turn in turns),
            cache_read_tokens=sum(turn.cache_read_tokens for turn in turns),
            cache_write_tokens=sum(turn.cache_write_tokens for turn in turns),
            api_requests=sum(turn.num_model_turns for turn in turns),
            cost_usd=sum(turn.cost_usd for turn in turns),
            automated_duration_minutes=sum(turn.latency_ms for turn in turns) / 60_000,
            tool_calls=len(spans),
            denials=sum(1 for span in spans if span.authz_decision.startswith("deny")),
            models=sorted({turn.model for turn in turns}),
        )


class WorkflowProfile(BaseModel):
    """Measured per-workflow inputs for the forecast math (PRD §6.2/§6.3)."""

    workflow: str
    runs_count: int
    mean_prompt_tokens: float = Field(description="P_w — mean prompt tokens per run.")
    mean_output_tokens: float = Field(description="O_w — mean output tokens per run.")
    mean_api_requests: float = Field(description="q_w — mean API requests per run.")
    cache_hit_fraction: float = Field(
        description="h_meas = Σ cache_read / Σ prompt tokens across runs (0.0 if Σ prompt = 0)."
    )
    cache_write_fraction: float = Field(
        description="w_frac = Σ cache_write / Σ prompt tokens across runs (0.0 if Σ prompt = 0)."
    )
    mean_duration_minutes: float = Field(description="D_w — mean automated duration per run.")
    mean_cost_usd: float
    models: list[str] = Field(description="Sorted union of models across the workflow's runs.")

    @classmethod
    def from_runs(cls, records: list[RunRecord]) -> "list[WorkflowProfile]":
        """Group runs by workflow and average them; profiles sorted by name."""
        groups: dict[str, list[RunStats]] = defaultdict(list)
        for record in records:
            stats = RunStats.from_record(record)
            groups[stats.workflow].append(stats)

        profiles: list[WorkflowProfile] = []
        for workflow in sorted(groups):
            group = groups[workflow]
            runs_count = len(group)
            total_prompt = sum(stats.prompt_tokens for stats in group)
            total_cache_read = sum(stats.cache_read_tokens for stats in group)
            total_cache_write = sum(stats.cache_write_tokens for stats in group)
            profiles.append(
                cls(
                    workflow=workflow,
                    runs_count=runs_count,
                    mean_prompt_tokens=total_prompt / runs_count,
                    mean_output_tokens=sum(s.output_tokens for s in group) / runs_count,
                    mean_api_requests=sum(s.api_requests for s in group) / runs_count,
                    cache_hit_fraction=(total_cache_read / total_prompt if total_prompt else 0.0),
                    cache_write_fraction=(
                        total_cache_write / total_prompt if total_prompt else 0.0
                    ),
                    mean_duration_minutes=(
                        sum(s.automated_duration_minutes for s in group) / runs_count
                    ),
                    mean_cost_usd=sum(s.cost_usd for s in group) / runs_count,
                    models=sorted({model for s in group for model in s.models}),
                )
            )
        return profiles
