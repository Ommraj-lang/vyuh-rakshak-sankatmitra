"""Mode B facade delegating directly to `solvers.multi_agent_coordinator`."""

from __future__ import annotations

from typing import Dict, List, Optional

from .graph import RoutingGraph
from .models import Agent, Assignment, Hospital, Incident, ReasonCode
from .telemetry import TelemetryRecorder
from solvers.multi_agent_coordinator import (
    select_best_hospital_mode_b,
    solve_multi_agent_auction,
)


def assign_open_incidents_mode_b(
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
    return solve_multi_agent_auction(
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


__all__ = ["assign_open_incidents_mode_b", "select_best_hospital_mode_b"]
