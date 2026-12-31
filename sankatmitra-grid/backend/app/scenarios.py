"""Scenario loader and registry for SankatMitra JSON seeds."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List

from .models import ScenarioDefinition

SCENARIOS_DIR = Path(__file__).resolve().parents[2] / "scenarios"


def list_scenario_ids() -> List[str]:
    if not SCENARIOS_DIR.exists():
        return []
    return sorted(p.stem for p in SCENARIOS_DIR.glob("*.json"))


def load_scenario(scenario_id: str) -> ScenarioDefinition:
    path = SCENARIOS_DIR / f"{scenario_id}.json"
    if not path.exists():
        raise FileNotFoundError(f"Scenario '{scenario_id}' not found at {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    return ScenarioDefinition.model_validate(raw)


def load_all_scenarios() -> Dict[str, ScenarioDefinition]:
    return {sid: load_scenario(sid) for sid in list_scenario_ids()}
