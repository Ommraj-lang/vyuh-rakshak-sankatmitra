#!/usr/bin/env python3
"""CLI Benchmark Script: Baseline (Mode A) vs Multi-Agent (Mode B).

Runs identical seeds and disruption scripts across both modes, verifies
determinism hashes if requested, and exports comparison JSON & CSV files
for charts and judge verification.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List

from app.scenarios import list_scenario_ids, load_scenario
from metrics.evaluator import BenchmarkEvaluator, PairwiseBenchmarkReport


def main() -> int:
    parser = argparse.ArgumentParser(description="SankatMitra Mode A vs Mode B benchmark CLI")
    parser.add_argument(
        "--scenario",
        default="all",
        help="Scenario ID (comma-separated) or 'all'",
    )
    parser.add_argument(
        "--seeds",
        default="",
        help="Optional comma-separated seed overrides (defaults to each scenario's default_seed)",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("outputs"),
        help="Directory to write benchmark_comparison.json and benchmark_comparison.csv",
    )
    parser.add_argument(
        "--verify-determinism",
        action="store_true",
        help="Re-run each (scenario, seed) and assert identical SHA-256 hashes",
    )
    args = parser.parse_args()

    scenario_ids = (
        list_scenario_ids()
        if args.scenario.strip().lower() == "all"
        else [s.strip() for s in args.scenario.split(",") if s.strip()]
    )
    if not scenario_ids:
        print("No scenarios found.", file=sys.stderr)
        return 1

    seed_overrides: List[int] = [int(x.strip()) for x in args.seeds.split(",") if x.strip()]
    evaluator = BenchmarkEvaluator()
    reports: List[PairwiseBenchmarkReport] = []
    all_ok = True

    header = (
        f"{'SCENARIO':<26} {'SEED':>4} {'MODE':<6} {'AVG_R':>7} {'MAX_R':>7} "
        f"{'FIRST':>6} {'COV%':>6} {'DONE%':>6} {'UTIL%':>6} {'VIOL':>4} {'LAT_ms':>7}"
    )
    print(header)
    print("-" * len(header))

    for sid in scenario_ids:
        scenario = load_scenario(sid)
        seeds = seed_overrides if seed_overrides else [scenario.default_seed]
        for seed in seeds:
            rep = evaluator.evaluate_scenario(scenario, seed=seed)
            reports.append(rep)
            for m in (rep.baseline, rep.multi_agent):
                print(
                    f"{sid:<26} {seed:>4} {m.mode:<6} "
                    f"{m.avg_response_time_s:>6.1f}s {m.worst_response_time_s:>6.1f}s "
                    f"{m.time_to_first_intervention_s:>5.1f}s {m.coverage_pct:>5.1f}% "
                    f"{m.mission_completion_rate_pct:>5.1f}% {m.agent_utilization_pct:>5.1f}% "
                    f"{m.constraint_violations:>4} {m.avg_replan_latency_ms:>7.3f}"
                )
            if args.verify_determinism:
                rep2 = evaluator.evaluate_scenario(scenario, seed=seed)
                ok_a = rep.baseline.determinism_sha256 == rep2.baseline.determinism_sha256
                ok_b = rep.multi_agent.determinism_sha256 == rep2.multi_agent.determinism_sha256
                if not (ok_a and ok_b):
                    print(f"[FAIL] Determinism mismatch for {sid} (seed={seed})", file=sys.stderr)
                    all_ok = False
                else:
                    print(f"  [OK] Determinism SHA-256 verified for {sid} (seed={seed})")

    json_path = evaluator.export_json(reports, args.out_dir / "benchmark_comparison.json")
    csv_path = evaluator.export_csv(reports, args.out_dir / "benchmark_comparison.csv")
    print(f"\nExported JSON: {json_path}")
    print(f"Exported CSV : {csv_path}")
    return 0 if all_ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
