"""Unit tests for BenchmarkEvaluator and JSON/CSV exports."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from app.scenarios import load_scenario
from metrics.evaluator import BenchmarkEvaluator


def test_evaluator_runs_identical_seeds_and_exports_json_csv(tmp_path: Path) -> None:
    sc = load_scenario("flood_hospital_surge")
    ev = BenchmarkEvaluator()

    rep1 = ev.evaluate_scenario(sc, seed=101)
    rep2 = ev.evaluate_scenario(sc, seed=101)

    assert rep1.baseline.determinism_sha256 == rep2.baseline.determinism_sha256
    assert rep1.multi_agent.determinism_sha256 == rep2.multi_agent.determinism_sha256
    assert rep1.baseline.total_incidents == rep1.multi_agent.total_incidents
    assert rep1.baseline.constraint_violations == 0
    assert rep1.multi_agent.constraint_violations == 0
    assert 0.0 <= rep1.baseline.coverage_pct <= 100.0
    assert 0.0 <= rep1.multi_agent.mission_completion_rate_pct <= 100.0

    json_path = ev.export_json([rep1], tmp_path / "out.json")
    csv_path = ev.export_csv([rep1], tmp_path / "out.csv")

    parsed = json.loads(json_path.read_text(encoding="utf-8"))
    assert parsed["report_count"] == 1
    assert "deltas" in parsed["reports"][0]

    with csv_path.open("r", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 2
    assert {rows[0]["mode"], rows[1]["mode"]} == {"MODE_A", "MODE_B"}
