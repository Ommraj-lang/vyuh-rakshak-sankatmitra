"""Mode A facade delegating directly to `solvers.baseline_nearest`."""

from __future__ import annotations

from typing import Dict, List, Optional

from .graph import RoutingGraph
from .models import Agent, Assignment, Hospital, Incident, ReasonCode
from .telemetry import TelemetryRecorder
from solvers.baseline_nearest import select_nearest_hospital, solve_nearest_baseline


def assign_open_incidents_mode_a(
    *,
    sim_time_s: float,
    routing: RoutingGraph,
    agents: Dict[str, Agent],
    incidents: Dict[str, Incident],
    hospitals: Dict[str, Hospital],
    assignments: List[Assignment],
    telemetry: TelemetryRecorder,
    assignment_counter: List[int],
    reason_override: Optional[ReasonCode] = None,
    preserved_ratio: float = 1.0,
) -> int:
    return solve_nearest_baseline(
        sim_time_s=sim_time_s,
        routing=routing,
        agents=agents,
        incidents=incidents,
        hospitals=hospitals,
        assignments=assignments,
        telemetry=telemetry,
        assignment_counter=assignment_counter,
        reason_override=reason_override,
        preserved_ratio=preserved_ratio,
    )


__all__ = ["assign_open_incidents_mode_a", "select_nearest_hospital"]
