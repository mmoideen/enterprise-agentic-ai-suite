"""Stats tests: hand-computed sums and means over the authored example fixtures.

Every expected value below is written out as arithmetic over the exact numbers
authored in tests/fixtures/telemetry/ so a reviewer can check the formulas
(PRD §6.2) without running anything.

run_alpha agent turns (input, cache_read, cache_write, output, model_turns, cost, latency_ms):
    orchestrator       2100,  850, 1200, 420, 2, 0.0174, 5200
    hr_specialist      3400, 2600,    0, 610, 3, 0.0201, 8100
    finance_specialist 3100, 2600,    0, 540, 3, 0.0182, 7400
run_beta agent turns:
    orchestrator       2050,  900, 1150, 390, 2, 0.0166, 4800
    hr_specialist      3300, 2500,    0, 580, 3, 0.0194, 7600
    finance_specialist 2900, 2500,    0, 500, 3, 0.0170, 6900
"""

from pathlib import Path

import pytest

from telemetry.parser import RunRecord, parse_run_dir, parse_runs_root
from telemetry.stats import RunStats, WorkflowProfile

FIXTURES = Path(__file__).parent / "fixtures" / "telemetry"

# Per-run sums, spelled out per event: prompt = input + cache_read + cache_write.
ALPHA_PROMPT_TOKENS = (2100 + 850 + 1200) + (3400 + 2600 + 0) + (3100 + 2600 + 0)  # 15850
ALPHA_OUTPUT_TOKENS = 420 + 610 + 540  # 1570
ALPHA_CACHE_READ = 850 + 2600 + 2600  # 6050
ALPHA_CACHE_WRITE = 1200 + 0 + 0
ALPHA_API_REQUESTS = 2 + 3 + 3  # 8
ALPHA_COST_USD = 0.0174 + 0.0201 + 0.0182
ALPHA_LATENCY_MS = 5200 + 8100 + 7400  # 20700

BETA_PROMPT_TOKENS = (2050 + 900 + 1150) + (3300 + 2500 + 0) + (2900 + 2500 + 0)  # 15300
BETA_OUTPUT_TOKENS = 390 + 580 + 500  # 1470
BETA_CACHE_READ = 900 + 2500 + 2500  # 5900
BETA_CACHE_WRITE = 1150 + 0 + 0
BETA_API_REQUESTS = 2 + 3 + 3
BETA_COST_USD = 0.0166 + 0.0194 + 0.0170
BETA_LATENCY_MS = 4800 + 7600 + 6900  # 19300


def test_run_stats_alpha_matches_hand_computed_sums() -> None:
    stats = RunStats.from_record(parse_run_dir(FIXTURES / "run_alpha"))
    assert stats.run_id == "run_alpha"
    assert stats.workflow == "headcount_approval"
    assert stats.prompt_tokens == ALPHA_PROMPT_TOKENS == 15850
    assert stats.output_tokens == ALPHA_OUTPUT_TOKENS == 1570
    assert stats.cache_read_tokens == ALPHA_CACHE_READ == 6050
    assert stats.cache_write_tokens == ALPHA_CACHE_WRITE == 1200
    assert stats.api_requests == ALPHA_API_REQUESTS == 8
    assert stats.cost_usd == pytest.approx(ALPHA_COST_USD)
    assert stats.automated_duration_minutes == pytest.approx(ALPHA_LATENCY_MS / 60_000)
    assert stats.tool_calls == 5  # includes the denied call
    assert stats.denials == 1  # the finance_analyst deny_scope span
    assert stats.models == ["claude-sonnet-4-5"]


def test_run_stats_beta_matches_hand_computed_sums() -> None:
    stats = RunStats.from_record(parse_run_dir(FIXTURES / "run_beta"))
    assert stats.run_id == "run_beta"
    assert stats.workflow == "headcount_approval"
    assert stats.prompt_tokens == BETA_PROMPT_TOKENS == 15300
    assert stats.output_tokens == BETA_OUTPUT_TOKENS == 1470
    assert stats.cache_read_tokens == BETA_CACHE_READ == 5900
    assert stats.cache_write_tokens == BETA_CACHE_WRITE == 1150
    assert stats.api_requests == BETA_API_REQUESTS == 8
    assert stats.cost_usd == pytest.approx(BETA_COST_USD)
    assert stats.automated_duration_minutes == pytest.approx(BETA_LATENCY_MS / 60_000)
    assert stats.tool_calls == 4
    assert stats.denials == 0
    assert stats.models == ["claude-sonnet-4-5"]


def test_workflow_profile_over_both_runs() -> None:
    records = parse_runs_root(FIXTURES)
    profiles = WorkflowProfile.from_runs(records)
    assert len(profiles) == 1
    profile = profiles[0]

    assert profile.workflow == "headcount_approval"
    assert profile.runs_count == 2
    # P_w and O_w: plain means over the two runs.
    assert profile.mean_prompt_tokens == pytest.approx((15850 + 15300) / 2)  # 15575.0
    assert profile.mean_output_tokens == pytest.approx((1570 + 1470) / 2)  # 1520.0
    assert profile.mean_api_requests == pytest.approx((8 + 8) / 2)
    # h_meas and w_frac: pooled fractions, sum-over-sum (not mean of per-run fractions).
    assert profile.cache_hit_fraction == pytest.approx((6050 + 5900) / (15850 + 15300))
    assert profile.cache_write_fraction == pytest.approx((1200 + 1150) / (15850 + 15300))
    # D_w: mean of per-run automated durations (pure compute; no human wait recorded).
    assert profile.mean_duration_minutes == pytest.approx((20700 / 60_000 + 19300 / 60_000) / 2)
    assert profile.mean_cost_usd == pytest.approx((ALPHA_COST_USD + BETA_COST_USD) / 2)
    assert profile.models == ["claude-sonnet-4-5"]


def test_empty_record_yields_zeroed_stats_and_unknown_workflow() -> None:
    empty = RunRecord(run_id="empty_run", events=[])
    stats = RunStats.from_record(empty)
    assert stats.workflow == "unknown"
    assert stats.prompt_tokens == 0
    assert stats.api_requests == 0
    assert stats.tool_calls == 0
    assert stats.denials == 0
    assert stats.models == []

    (profile,) = WorkflowProfile.from_runs([empty])
    assert profile.workflow == "unknown"
    assert profile.runs_count == 1
    # Division guard: sum of prompt tokens is 0, so both fractions define to 0.0.
    assert profile.cache_hit_fraction == 0.0
    assert profile.cache_write_fraction == 0.0
