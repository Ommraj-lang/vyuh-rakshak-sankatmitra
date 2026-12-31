"""Mode A Solver: Capability-filtered nearest-agent greedy baseline.

Strict baseline semantics (SPEC.md Section 4.1):
- Processes open incidents in deterministic arrival (FIFO) order.
- For each unsatisfied capability slot, filters available (`IDLE`) agents
  possessing that capability and selects the closest reachable agent by
  current live graph travel time (tie-break strictly by `agent_id`).
- Performs NO global conflict resolution, NO bidding/consensus, NO preemption,
  and NO proactive re-balancing across competing incidents.
- Outputs the exact same `Assignment` and `DecisionTrace` schema as Mode B
  so benchmark metrics are directly comparable.
"""

from __future__ import annotations

import math
import time
from typing import Dict, List, Optional, Tuple

from app.graph import RoutingGraph
from app.models import (
    Agent,
    AgentStatus,
    AgentType,
    Assignment,
    DecisionTrace,
    EventType,
    Hospital,
    Incident,
    IncidentStatus,
    ReasonCode,
    SimMode,
)
from app.telemetry import TelemetryRecorder

from .diagnostics import diagnose_unassignable


def select_nearest_hospital(
    routing: RoutingGraph,
    source_node: str,
    hospitals: Dict[str, Hospital],
    agent_type: AgentType,
    speed_factor: float,
) -> Tuple[Optional[Hospital], Optional[List[str]], float]:
    """Return the nearest non-diverted hospital with available_beds > 0."""
    candidates: List[Tuple[float, str, Hospital, List[str]]] = []
    for h_id in sorted(hospitals.keys()):
        h = hospitals[h_id]
        if h.divert_active or h.available_beds <= 0:
            continue
        path, eta_s, _ = routing.shortest_path(source_node, h.node_id, agent_type, speed_factor)
        if path is not None and math.isfinite(eta_s):
            candidates.append((round(eta_s, 6), h_id, h, path))
    if not candidates:
        return None, None, float("inf")
    candidates.sort(key=lambda item: (item[0], item[1]))
    eta_s, _, best_h, best_path = candidates[0]
    return best_h, best_path, eta_s


class BaselineNearestSolver:
    """Stateless Mode A solver producing canonical Assignment & DecisionTrace outputs."""

    mode: SimMode = SimMode.MODE_A

    def solve(
        self,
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
    ) -> Tuple[List[Assignment], List[DecisionTrace]]:
        """Assign open capability slots using greedy nearest-agent dispatch.

        Returns `(new_assignments, new_traces)` emitted during this solve pass.
        """
        t0 = time.perf_counter()
        new_assignments: List[Assignment] = []
        new_traces: List[DecisionTrace] = []

        open_incidents = [
            incidents[i_id]
            for i_id in sorted(incidents.keys())
            if incidents[i_id].created_at_s <= sim_time_s
            and incidents[i_id].status in (IncidentStatus.PENDING, IncidentStatus.PARTIALLY_ASSIGNED)
        ]
        # Deterministic FIFO order: arrival time, then incident_id (no global severity re-ranking)
        open_incidents.sort(key=lambda inc: (inc.created_at_s, inc.incident_id))

        for inc in open_incidents:
            for cap in sorted(inc.required_capabilities.keys()):
                needed = inc.required_capabilities[cap]
                currently_assigned = inc.assigned_slots.get(cap, [])
                deficit = needed - len(currently_assigned)

                for _ in range(max(0, deficit)):
                    best = self._pick_nearest_capable(routing, agents, inc.node_id, cap)
                    if best is None:
                        diag = diagnose_unassignable(routing, agents, inc.node_id, cap)
                        throttle_key = f"unassignable:{inc.incident_id}:{cap}:{diag['cause']}"
                        if telemetry.should_emit_throttled(throttle_key, sim_time_s, min_interval_s=30.0):
                            trace = telemetry.log(
                                sim_time_s=sim_time_s,
                                event_type=EventType.MISSION_FAILED,
                                reason_code=ReasonCode.UNASSIGNABLE_NO_CAPABLE_AGENT,
                                incident_id=inc.incident_id,
                                replan_latency_ms=(time.perf_counter() - t0) * 1000.0,
                                preserved_active_missions_ratio=preserved_ratio,
                                details={**diag, "solver": "baseline_nearest"},
                            )
                            new_traces.append(trace)
                        continue

                    eta_s, best_id, best_path = best
                    ag = agents[best_id]

                    chosen_hospital_id: Optional[str] = None
                    if inc.requires_hospital_bed and ag.agent_type == AgentType.AMBULANCE:
                        hosp, _, _ = select_nearest_hospital(
                            routing, inc.node_id, hospitals, ag.agent_type, ag.speed_factor
                        )
                        if hosp is not None:
                            hosp.reserved_beds += 1
                            chosen_hospital_id = hosp.hospital_id
                        else:
                            overflow_trace = telemetry.log(
                                sim_time_s=sim_time_s,
                                event_type=EventType.HOSPITAL_OVERFLOW,
                                reason_code=ReasonCode.HOSPITAL_OVERFLOW,
                                incident_id=inc.incident_id,
                                agent_id=ag.agent_id,
                                replan_latency_ms=(time.perf_counter() - t0) * 1000.0,
                                preserved_active_missions_ratio=preserved_ratio,
                                details={"solver": "baseline_nearest"},
                            )
                            new_traces.append(overflow_trace)

                    # Commit agent directly (no preemption, no global re-balancing)
                    ag.status = AgentStatus.EN_ROUTE
                    ag.assigned_incident_id = inc.incident_id
                    ag.assigned_capability = cap
                    ag.assigned_hospital_id = chosen_hospital_id
                    ag.target_node = inc.node_id
                    ag.route = list(best_path)
                    ag.route_remaining_s = eta_s
                    ag.mission_lock = False

                    inc.assigned_slots.setdefault(cap, []).append(ag.agent_id)
                    inc.assigned_slots[cap].sort()
                    if ag.agent_id not in inc.assigned_agent_ids:
                        inc.assigned_agent_ids.append(ag.agent_id)
                        inc.assigned_agent_ids.sort()

                    used_reason = reason_override or ReasonCode.INITIAL_BASELINE_NEAREST
                    assignment_counter[0] += 1
                    asgn = Assignment(
                        assignment_id=f"asgn-a-{assignment_counter[0]:05d}",
                        sim_time_s=round(sim_time_s, 3),
                        mode=SimMode.MODE_A,
                        incident_id=inc.incident_id,
                        agent_id=ag.agent_id,
                        capability=cap,
                        hospital_id=chosen_hospital_id,
                        route=list(best_path),
                        eta_s=eta_s,
                        bid_cost=None,
                        reason_code=used_reason,
                        active=True,
                    )
                    assignments.append(asgn)
                    new_assignments.append(asgn)

                    trace = telemetry.log(
                        sim_time_s=sim_time_s,
                        event_type=EventType.ASSIGNMENT,
                        reason_code=used_reason,
                        incident_id=inc.incident_id,
                        agent_id=ag.agent_id,
                        hospital_id=chosen_hospital_id,
                        replan_latency_ms=(time.perf_counter() - t0) * 1000.0,
                        preserved_active_missions_ratio=preserved_ratio,
                        eta_after_s=eta_s,
                        details={"capability": cap, "solver": "baseline_nearest"},
                    )
                    new_traces.append(trace)

            _refresh_incident_status(inc)

        telemetry.record_hospital_snapshot(list(hospitals.values()))
        return new_assignments, new_traces

    @staticmethod
    def _pick_nearest_capable(
        routing: RoutingGraph,
        agents: Dict[str, Agent],
        target_node: str,
        capability: str,
    ) -> Optional[Tuple[float, str, List[str]]]:
        candidates: List[Tuple[float, str, List[str]]] = []
        for a_id in sorted(agents.keys()):
            ag = agents[a_id]
            if ag.status != AgentStatus.IDLE:
                continue
            if capability not in ag.capabilities:
                continue
            path, eta_s, _ = routing.route_for_agent(ag, target_node)
            if path is None or not math.isfinite(eta_s):
                continue
            candidates.append((round(eta_s, 6), a_id, path))
        if not candidates:
            return None
        candidates.sort(key=lambda item: (item[0], item[1]))
        return candidates[0]


def _refresh_incident_status(inc: Incident) -> None:
    total_needed = sum(inc.required_capabilities.values())
    total_assigned = sum(len(v) for v in inc.assigned_slots.values())
    if inc.status in (IncidentStatus.IN_PROGRESS, IncidentStatus.RESOLVED, IncidentStatus.EXPIRED):
        return
    if total_assigned == 0:
        inc.status = IncidentStatus.PENDING
    elif total_assigned < total_needed:
        inc.status = IncidentStatus.PARTIALLY_ASSIGNED
    else:
        inc.status = IncidentStatus.ASSIGNED


def solve_nearest_baseline(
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
    """Functional wrapper returning count of new assignments created."""
    new_assignments, _ = BaselineNearestSolver().solve(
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
    return len(new_assignments)
