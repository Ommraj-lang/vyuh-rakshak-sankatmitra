"""Comparative Benchmark Evaluator: Baseline (Mode A) vs Multi-Agent (Mode B).

Runs deep-cloned identical scenario state, seed, and disruption scripts across
both modes and computes judge-ready KPIs:
- avg / worst response time (s)
- time to first intervention (s)
- coverage %
- mission completion rate %
- agent utilization % & total idle time (s)
- constraint violations count
- avg / max re-plan latency (ms)
- preserved active missions ratio & determinism SHA-256 digest

Exports comparison JSON and flat CSV for charts and judge verification.
"""

from __future__ import annotations

import copy
import csv
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Optional

from app.models import AgentStatus, IncidentStatus, ScenarioDefinition, SimMode
from sim import ChaosInjector, EmergencyWorldState


@dataclass(frozen=True)
class ModeEvalReport:
    scenario_id: str
    seed: int
    mode: str
    determinism_sha256: str
    sim_duration_s: float
    total_incidents: int
    resolved_incidents: int
    covered_incidents: int
    avg_response_time_s: float
    worst_response_time_s: float
    time_to_first_intervention_s: float
    coverage_pct: float
    mission_completion_rate_pct: float
    sla_compliance_pct: float
    agent_utilization_pct: float
    total_agent_idle_time_s: float
    constraint_violations: int
    avg_replan_latency_ms: float
    max_replan_latency_ms: float
    cumulative_preserved_ratio: float
    total_reassignments: int
    total_preemptions: int
    hospital_diverts: int
    hospital_overflows: int

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class PairwiseBenchmarkReport:
    scenario_id: str
    seed: int
    baseline: ModeEvalReport
    multi_agent: ModeEvalReport
    deltas: Dict[str, float]

    def to_dict(self) -> Dict[str, object]:
        return {
            "scenario_id": self.scenario_id,
            "seed": self.seed,
            "baseline": self.baseline.to_dict(),
            "multi_agent": self.multi_agent.to_dict(),
            "deltas": self.deltas,
        }


class BenchmarkEvaluator:
    """Runs identical seeded scenarios across Mode A and Mode B and exports JSON/CSV."""

    def _run_single(
        self,
        scenario: ScenarioDefinition,
        mode: SimMode,
        seed: int,
    ) -> ModeEvalReport:
        world = EmergencyWorldState(copy.deepcopy(scenario), mode=mode, seed=seed)
        chaos = ChaosInjector(world)

        busy_time_by_agent: Dict[str, float] = {a_id: 0.0 for a_id in world.agents}
        idle_time_by_agent: Dict[str, float] = {a_id: 0.0 for a_id in world.agents}
        constraint_violations = 0
        covered_ids: set[str] = set()

        while not world.is_done():
            world.step(chaos=chaos)
            dt = world.tick_s

            # Track utilization / idle time and audit hard constraints every tick
            for a_id, ag in world.agents.items():
                if ag.status in (AgentStatus.EN_ROUTE, AgentStatus.ON_SCENE, AgentStatus.TRANSPORTING):
                    busy_time_by_agent[a_id] += dt
                elif ag.status == AgentStatus.IDLE:
                    idle_time_by_agent[a_id] += dt

                if ag.fuel_or_battery < -1e-9:
                    constraint_violations += 1
                if ag.assigned_capability and ag.assigned_capability not in ag.capabilities:
                    constraint_violations += 1

            for h in world.hospitals.values():
                if h.occupied_beds + h.reserved_beds > h.total_beds:
                    constraint_violations += 1

            for inc in world.incidents.values():
                if inc.assigned_agent_ids or inc.first_arrival_s is not None:
                    covered_ids.add(inc.incident_id)

        bm = world.metrics()
        sim_duration = max(world.tick_s, world.sim_time_s)
        total_inc = len(world.incidents)
        resolved = sum(1 for i in world.incidents.values() if i.status == IncidentStatus.RESOLVED)

        response_times = [
            max(0.0, inc.first_arrival_s - inc.created_at_s)
            for inc in world.incidents.values()
            if inc.first_arrival_s is not None
        ]
        avg_resp = sum(response_times) / len(response_times) if response_times else 0.0
        worst_resp = max(response_times) if response_times else 0.0
        first_intervention = min(response_times) if response_times else 0.0

        coverage_pct = (len(covered_ids) / total_inc * 100.0) if total_inc > 0 else 0.0
        completion_pct = (resolved / total_inc * 100.0) if total_inc > 0 else 0.0

        total_busy = sum(busy_time_by_agent.values())
        total_idle = sum(idle_time_by_agent.values())
        denom = max(1e-9, total_busy + total_idle)
        utilization_pct = (total_busy / denom) * 100.0

        return ModeEvalReport(
            scenario_id=scenario.scenario_id,
            seed=seed,
            mode=mode.value,
            determinism_sha256=bm.determinism_sha256,
            sim_duration_s=round(sim_duration, 3),
            total_incidents=total_inc,
            resolved_incidents=resolved,
            covered_incidents=len(covered_ids),
            avg_response_time_s=round(avg_resp, 3),
            worst_response_time_s=round(worst_resp, 3),
            time_to_first_intervention_s=round(first_intervention, 3),
            coverage_pct=round(coverage_pct, 2),
            mission_completion_rate_pct=round(completion_pct, 2),
            sla_compliance_pct=round(bm.sla_compliance_rate * 100.0, 2),
            agent_utilization_pct=round(utilization_pct, 2),
            total_agent_idle_time_s=round(total_idle, 3),
            constraint_violations=constraint_violations,
            avg_replan_latency_ms=round(bm.mean_replan_latency_ms, 4),
            max_replan_latency_ms=round(bm.max_replan_latency_ms, 4),
            cumulative_preserved_ratio=round(bm.cumulative_preserved_ratio, 4),
            total_reassignments=bm.total_reassignments,
            total_preemptions=bm.total_preemptions,
            hospital_diverts=bm.hospital_diverts,
            hospital_overflows=bm.hospital_overflows,
        )

    def evaluate_scenario(
        self,
        scenario: ScenarioDefinition,
        seed: Optional[int] = None,
    ) -> PairwiseBenchmarkReport:
        chosen_seed = scenario.default_seed if seed is None else seed
        base = self._run_single(scenario, SimMode.MODE_A, chosen_seed)
        multi = self._run_single(scenario, SimMode.MODE_B, chosen_seed)
        deltas = {
            "avg_response_time_s_diff": round(multi.avg_response_time_s - base.avg_response_time_s, 3),
            "worst_response_time_s_diff": round(multi.worst_response_time_s - base.worst_response_time_s, 3),
            "time_to_first_intervention_s_diff": round(
                multi.time_to_first_intervention_s - base.time_to_first_intervention_s, 3
            ),
            "coverage_pct_diff": round(multi.coverage_pct - base.coverage_pct, 2),
            "mission_completion_rate_pct_diff": round(
                multi.mission_completion_rate_pct - base.mission_completion_rate_pct, 2
            ),
            "sla_compliance_pct_diff": round(multi.sla_compliance_pct - base.sla_compliance_pct, 2),
            "agent_utilization_pct_diff": round(multi.agent_utilization_pct - base.agent_utilization_pct, 2),
            "constraint_violations_diff": float(multi.constraint_violations - base.constraint_violations),
            "avg_replan_latency_ms_diff": round(multi.avg_replan_latency_ms - base.avg_replan_latency_ms, 4),
        }
        return PairwiseBenchmarkReport(
            scenario_id=scenario.scenario_id,
            seed=chosen_seed,
            baseline=base,
            multi_agent=multi,
            deltas=deltas,
        )

    @staticmethod
    def export_json(reports: List[PairwiseBenchmarkReport], out_path: Path) -> Path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "report_count": len(reports),
            "reports": [r.to_dict() for r in reports],
        }
        out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return out_path

    @staticmethod
    def export_csv(reports: List[PairwiseBenchmarkReport], out_path: Path) -> Path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        rows: List[Dict[str, object]] = []
        for r in reports:
            rows.append(r.baseline.to_dict())
            rows.append(r.multi_agent.to_dict())
        if not rows:
            out_path.write_text("", encoding="utf-8")
            return out_path
        fieldnames = list(rows[0].keys())
        with out_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        return out_path
