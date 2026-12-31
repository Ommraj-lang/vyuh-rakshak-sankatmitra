#!/usr/bin/env python3
"""Deterministic seed runner for SankatMitra Grid.

Runs Mode A (nearest-agent baseline) vs Mode B (multi-agent auction/consensus +
dynamic re-planner) on identical seeded scenarios, verifies SHA-256 determinism,
and optionally writes JSON reports.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from app.scenarios import list_scenario_ids, load_scenario
from app.simulator import compare_modes


def main() -> int:
    parser = argparse.ArgumentParser(description="SankatMitra deterministic seed runner")
    parser.add_argument(
        "--scenario",
        default="all",
        help="Scenario ID (without .json) or 'all'",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Override scenario default_seed",
    )
    parser.add_argument(
        "--verify-determinism",
        action="store_true",
        help="Run each scenario twice and assert identical SHA-256 determinism digests",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Optional directory to write comparison JSON reports",
    )
    args = parser.parse_args()

    scenario_ids = list_scenario_ids() if args.scenario == "all" else [args.scenario]
    if not scenario_ids:
        print("No scenarios found.", file=sys.stderr)
        return 1

    if args.out is not None:
        args.out.mkdir(parents=True, exist_ok=True)

    header = (
        f"{'SCENARIO':<28} {'SEED':>4} {'MODE':<7} {'RES/TOT':>7} "
        f"{'MEAN_ETA':>9} {'SLA%':>7} {'PRESERVED':>9} {'SHA256[:10]':>12}"
    )
    print(header)
    print("-" * len(header))

    all_ok = True
    for sid in scenario_ids:
        scenario = load_scenario(sid)
        seed = scenario.default_seed if args.seed is None else args.seed
        res1 = compare_modes(scenario, seed=seed, include_traces=True, include_snapshots=False)

        for m in (res1.mode_a, res1.mode_b):
            print(
                f"{sid:<28} {seed:>4} {m.mode.value:<7} "
                f"{m.resolved_incidents:>3}/{m.total_incidents:<3} "
                f"{m.mean_eta_s:>8.2f}s {m.sla_compliance_rate * 100:>6.1f}% "
                f"{m.cumulative_preserved_ratio:>9.4f} {m.determinism_sha256[:10]:>12}"
            )

        if args.verify_determinism:
            res2 = compare_modes(scenario, seed=seed, include_traces=False, include_snapshots=False)
            ok_a = res1.mode_a.determinism_sha256 == res2.mode_a.determinism_sha256
            ok_b = res1.mode_b.determinism_sha256 == res2.mode_b.determinism_sha256
            if not (ok_a and ok_b):
                print(f"[FAIL] Determinism mismatch for {sid} (seed={seed})", file=sys.stderr)
                all_ok = False
            else:
                print(f"  [OK] Determinism verified (Mode A & Mode B SHA-256 matched)")

        if args.out is not None:
            out_file = args.out / f"{sid}_seed{seed}.json"
            out_file.write_text(
                json.dumps(res1.model_dump(mode="json"), indent=2),
                encoding="utf-8",
            )

    return 0 if all_ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
