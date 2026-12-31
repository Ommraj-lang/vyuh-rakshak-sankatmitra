"""Mode B Solver: Multi-agent auction/consensus coordinator + incremental re-planner.

Implements SPEC.md Section 4.2:
- Explicit sealed-bid auction with decomposed scoring terms balancing:
  1. urgency (severity + remaining SLA ratio)
  2. capability fit (specialist preservation / scarcity)
  3. ETA (live road graph travel time or drone airspace time)
  4. hospital capacity (headroom, ICU beds, turnaround ETA)
  5. travel cost (distance & congestion)
  6. fairness (workload balancing across fleet)
  7. duplicate-dispatch penalties
- Explicit deterministic priority policy for scarce-resource contention:
  `(-severity, remaining_sla_s, created_at_s, incident_id)`
  Logs `CONFLICT_RESOLUTION` explaining why any competing incident was delayed.
- Incremental re-planning on disruption events preserving unaffected committed
  missions and recording both `replan_ms` and `preserved_missions_pct`.
"""

from __future__ import annotations

import math
import time
from dataclasses import asdict, dataclass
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


# Explicit deterministic scoring weights
W_ETA = 1.0
W_TRAVEL_COST = 0.015
W_CAPABILITY_FIT = 6.0
W_FAIRNESS = 8.0
W_DUPLICATE_DISPATCH = 45.0
W_HOSPITAL_TURNAROUND = 0.25
W_PREEMPT_BASE = 35.0
PREEMPT_GAIN_THRESHOLD = 15.0
REASSIGN_ETA_IMPROVEMENT_THRESHOLD_S = 12.0


@dataclass(frozen=True)
class BidBreakdown:
    """Decomposed deterministic bid cost (lower is better)."""

    agent_id: str
    incident_id: str
    capability: str
    urgency_term: float
    capability_fit_term: float
    eta_term: float
    hospital_capacity_term: float
    travel_cost_term: float
    fairness_term: float
    duplicate_dispatch_penalty: float
    preemption_penalty: float
    total_cost: float

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


def compute_bid_breakdown(
    *,
    eta_s: float,
    distance_m: float,
    agent: Agent,
    incident: Incident,
    sim_time_s: float,
    incidents: Dict[str, Incident],
    agents: Dict[str, Agent],
    hospital: Optional[Hospital] = None,
    hospital_eta_s: float = 0.0,
) -> BidBreakdown:
    """Compute a transparent, deterministic bid score for `(agent, incident)`."""
    elapsed = max(0.0, sim_time_s - incident.created_at_s)
    remaining_sla = max(1.0, incident.sla_deadline_s - elapsed)
    urgency_ratio = min(3.0, eta_s / remaining_sla)
    urgency_term = round(urgency_ratio * (10.0 * incident.severity) - (incident.severity - 1) * 18.0, 6)

    # Preserve multi-capability specialists for complex incidents
    extra_caps = max(0, len(agent.capabilities) - 1)
    capability_fit_term = round(W_CAPABILITY_FIT * extra_caps * (0.5 if incident.severity < 3 else 0.15), 6)

    eta_term = round(W_ETA * eta_s, 6)
    travel_cost_term = round(W_TRAVEL_COST * (distance_m if math.isfinite(distance_m) else 0.0), 6)

    # Hospital capacity & turnaround term (only applies to ambulance bed-requiring incidents)
    if incident.requires_hospital_bed and agent.agent_type == AgentType.AMBULANCE:
        if hospital is not None and hospital.available_beds > 0:
            headroom_discount = min(30.0, hospital.available_beds * 3.0)
            icu_discount = 12.0 if (incident.severity == 4 and hospital.icu_beds_available > 0) else 0.0
            hosp_eta_cost = W_HOSPITAL_TURNAROUND * (hospital_eta_s if math.isfinite(hospital_eta_s) else 0.0)
            hospital_capacity_term = round(hosp_eta_cost - headroom_discount - icu_discount, 6)
        else:
            hospital_capacity_term = 90.0
    else:
        hospital_capacity_term = 0.0

    # Fairness: mildly penalize agents that already completed many missions
    fairness_term = round(W_FAIRNESS * agent.completed_missions, 6)

    # Duplicate-dispatch penalty: discourage dispatching an extra unit of same type to an incident
    same_type_on_inc = sum(
        1
        for a_id in incident.assigned_agent_ids
        if a_id != agent.agent_id
        and a_id in agents
        and agents[a_id].agent_type == agent.agent_type
    )
    duplicate_dispatch_penalty = round(W_DUPLICATE_DISPATCH * same_type_on_inc, 6)

    # Preemption penalty when pulling an unlocked EN_ROUTE agent from a lower-severity mission
    preemption_penalty = 0.0
    if agent.status == AgentStatus.EN_ROUTE and agent.assigned_incident_id is not None:
        other = incidents.get(agent.assigned_incident_id)
        if other is not None:
            preemption_penalty = round(W_PREEMPT_BASE + (other.severity * 25.0), 6)

    total_cost = round(
        urgency_term
        + capability_fit_term
        + eta_term
        + hospital_capacity_term
        + travel_cost_term
        + fairness_term
        + duplicate_dispatch_penalty
        + preemption_penalty,
        6,
    )
    return BidBreakdown(
        agent_id=agent.agent_id,
        incident_id=incident.incident_id,
        capability="",
        urgency_term=urgency_term,
        capability_fit_term=capability_fit_term,
        eta_term=eta_term,
        hospital_capacity_term=hospital_capacity_term,
        travel_cost_term=travel_cost_term,
        fairness_term=fairness_term,
        duplicate_dispatch_penalty=duplicate_dispatch_penalty,
        preemption_penalty=preemption_penalty,
        total_cost=total_cost,
    )


def select_best_hospital_mode_b(
    routing: RoutingGraph,
    source_node: str,
    hospitals: Dict[str, Hospital],
    agent_type: AgentType,
    speed_factor: float,
    severity: int,
) -> Tuple[Optional[Hospital], Optional[List[str]], float]:
    """Select hospital balancing ETA, headroom, and ICU specialization."""
    candidates: List[Tuple[float, float, str, Hospital, List[str]]] = []
    for h_id in sorted(hospitals.keys()):
        h = hospitals[h_id]
        if h.divert_active or h.available_beds <= 0:
            continue
        path, eta_s, _ = routing.shortest_path(source_node, h.node_id, agent_type, speed_factor)
        if path is None or not math.isfinite(eta_s):
            continue
        headroom_bonus = min(40.0, h.available_beds * 4.0)
        icu_bonus = 20.0 if (severity == 4 and h.icu_beds_available > 0) else 0.0
        cost = round(eta_s - headroom_bonus - icu_bonus, 6)
        candidates.append((cost, round(eta_s, 6), h_id, h, path))
    if not candidates:
        return None, None, float("inf")
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    _, eta_s, _, best_h, best_path = candidates[0]
    return best_h, best_path, eta_s


class MultiAgentCoordinator:
    """Mode B auction/consensus coordinator with explicit contention logging & incremental re-planning."""

    mode: SimMode = SimMode.MODE_B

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
        """Run sealed-bid auction with scarce-resource contention resolution."""
        t0 = time.perf_counter()
        new_assignments: List[Assignment] = []
        new_traces: List[DecisionTrace] = []

        open_incidents = [
            incidents[i_id]
            for i_id in sorted(incidents.keys())
            if incidents[i_id].created_at_s <= sim_time_s
            and incidents[i_id].status in (IncidentStatus.PENDING, IncidentStatus.PARTIALLY_ASSIGNED)
        ]
        # Explicit priority policy: severity desc, remaining SLA asc, created_at asc, incident_id asc
        open_incidents.sort(
            key=lambda inc: (
                -inc.severity,
                round(inc.sla_deadline_s - (sim_time_s - inc.created_at_s), 6),
                inc.created_at_s,
                inc.incident_id,
            )
        )

        # Record scarce-resource contention: map capability -> competing incident list
        cap_demand: Dict[str, List[Incident]] = {}
        for inc in open_incidents:
            for cap, needed in sorted(inc.required_capabilities.items()):
                deficit = needed - len(inc.assigned_slots.get(cap, []))
                if deficit > 0:
                    cap_demand.setdefault(cap, []).append(inc)

        for cap, competing in sorted(cap_demand.items()):
            if len(competing) < 2:
                continue
            capable_idle = sum(
                1 for a in agents.values() if a.status == AgentStatus.IDLE and cap in a.capabilities
            )
            if capable_idle < len(competing):
                winner = competing[0]
                for delayed in competing[1:]:
                    if winner.severity > delayed.severity:
                        rc = ReasonCode.CONFLICT_RESOLVED_SEVERITY
                        policy = f"severity_priority({winner.severity}>{delayed.severity})"
                    elif (winner.sla_deadline_s - (sim_time_s - winner.created_at_s)) < (
                        delayed.sla_deadline_s - (sim_time_s - delayed.created_at_s)
                    ):
                        rc = ReasonCode.CONFLICT_RESOLVED_SLA
                        policy = "tighter_remaining_sla"
                    else:
                        rc = ReasonCode.CONFLICT_RESOLVED_TIEBREAK
                        policy = "deterministic_incident_id_tiebreak"
                    conflict_key = f"conflict:{cap}:{winner.incident_id}:{delayed.incident_id}:{rc.value}"
                    if not telemetry.should_emit_throttled(conflict_key, sim_time_s, min_interval_s=30.0):
                        continue
                    replan_ms = round((time.perf_counter() - t0) * 1000.0, 4)
                    trace = telemetry.log(
                        sim_time_s=sim_time_s,
                        event_type=EventType.CONFLICT_RESOLUTION,
                        reason_code=rc,
                        incident_id=delayed.incident_id,
                        replan_latency_ms=replan_ms,
                        preserved_active_missions_ratio=preserved_ratio,
                        details={
                            "capability": cap,
                            "winner_incident_id": winner.incident_id,
                            "delayed_incident_id": delayed.incident_id,
                            "priority_policy": policy,
                            "capable_idle_count": capable_idle,
                            "replan_ms": replan_ms,
                            "preserved_missions_pct": round(preserved_ratio * 100.0, 2),
                        },
                    )
                    new_traces.append(trace)

        for inc in open_incidents:
            for cap in sorted(inc.required_capabilities.keys()):
                needed = inc.required_capabilities[cap]
                deficit = needed - len(inc.assigned_slots.get(cap, []))
                for _ in range(max(0, deficit)):
                    bids: List[Tuple[float, float, str, List[str], Optional[Hospital], BidBreakdown, bool]] = []
                    for a_id in sorted(agents.keys()):
                        ag = agents[a_id]
                        if cap not in ag.capabilities:
                            continue
                        is_preempt = False
                        if ag.status == AgentStatus.IDLE:
                            pass
                        elif (
                            ag.status == AgentStatus.EN_ROUTE
                            and not ag.mission_lock
                            and ag.assigned_incident_id is not None
                            and ag.assigned_incident_id != inc.incident_id
                            and ag.route_remaining_s > 25.0
                        ):
                            other = incidents.get(ag.assigned_incident_id)
                            # Anti-thrashing guard: only preempt for strictly higher urgency (>= 2 tiers)
                            if other is None or inc.severity < 3 or (inc.severity - other.severity) < 2:
                                continue
                            is_preempt = True
                        else:
                            continue

                        path, eta_s, dist_m = routing.route_for_agent(ag, inc.node_id)
                        if path is None or not math.isfinite(eta_s):
                            continue

                        hosp: Optional[Hospital] = None
                        hosp_eta = 0.0
                        if inc.requires_hospital_bed and ag.agent_type == AgentType.AMBULANCE:
                            hosp, _, hosp_eta = select_best_hospital_mode_b(
                                routing, inc.node_id, hospitals, ag.agent_type, ag.speed_factor, inc.severity
                            )

                        bd = compute_bid_breakdown(
                            eta_s=eta_s,
                            distance_m=dist_m,
                            agent=ag,
                            incident=inc,
                            sim_time_s=sim_time_s,
                            incidents=incidents,
                            agents=agents,
                            hospital=hosp,
                            hospital_eta_s=hosp_eta,
                        )
                        bids.append((bd.total_cost, round(eta_s, 6), a_id, path, hosp, bd, is_preempt))

                    if not bids:
                        diag = diagnose_unassignable(routing, agents, inc.node_id, cap)
                        throttle_key = f"unassignable:{inc.incident_id}:{cap}:{diag['cause']}"
                        if telemetry.should_emit_throttled(throttle_key, sim_time_s, min_interval_s=30.0):
                            replan_ms = round((time.perf_counter() - t0) * 1000.0, 4)
                            new_traces.append(
                                telemetry.log(
                                    sim_time_s=sim_time_s,
                                    event_type=EventType.MISSION_FAILED,
                                    reason_code=ReasonCode.UNASSIGNABLE_NO_CAPABLE_AGENT,
                                    incident_id=inc.incident_id,
                                    replan_latency_ms=replan_ms,
                                    preserved_active_missions_ratio=preserved_ratio,
                                    details={
                                        **diag,
                                        "replan_ms": replan_ms,
                                        "preserved_missions_pct": round(preserved_ratio * 100.0, 2),
                                    },
                                )
                            )
                        continue

                    bids.sort(key=lambda item: (item[0], item[1], item[2]))
                    win_cost, win_eta, win_id, win_path, win_hosp, win_bd, was_preempt = bids[0]
                    ag = agents[win_id]

                    if len(bids) >= 2 and abs(bids[0][0] - bids[1][0]) < 1e-6:
                        replan_ms = round((time.perf_counter() - t0) * 1000.0, 4)
                        new_traces.append(
                            telemetry.log(
                                sim_time_s=sim_time_s,
                                event_type=EventType.CONFLICT_RESOLUTION,
                                reason_code=ReasonCode.CONFLICT_RESOLVED_TIEBREAK,
                                incident_id=inc.incident_id,
                                agent_id=win_id,
                                replan_latency_ms=replan_ms,
                                preserved_active_missions_ratio=preserved_ratio,
                                details={
                                    "runner_up_agent_id": bids[1][2],
                                    "bid_cost": win_cost,
                                    "replan_ms": replan_ms,
                                    "preserved_missions_pct": round(preserved_ratio * 100.0, 2),
                                },
                            )
                        )
                    elif was_preempt:
                        idle_bids = [b for b in bids if not b[6]]
                        if idle_bids:
                            win_cost, win_eta, win_id, win_path, win_hosp, win_bd, was_preempt = idle_bids[0]
                            ag = agents[win_id]
                        elif win_eta > inc.sla_deadline_s:
                            # Do not thrash/preempt if the preempted unit cannot even make the SLA
                            continue

                    displaced_inc_id: Optional[str] = None
                    if was_preempt and ag.assigned_incident_id is not None:
                        displaced_inc_id = ag.assigned_incident_id
                        prev_inc = incidents.get(displaced_inc_id)
                        if ag.assigned_hospital_id and ag.assigned_hospital_id in hospitals:
                            h_old = hospitals[ag.assigned_hospital_id]
                            if h_old.reserved_beds > 0:
                                h_old.reserved_beds -= 1
                        if prev_inc is not None:
                            prev_cap = ag.assigned_capability
                            if prev_cap and prev_cap in prev_inc.assigned_slots:
                                if ag.agent_id in prev_inc.assigned_slots[prev_cap]:
                                    prev_inc.assigned_slots[prev_cap].remove(ag.agent_id)
                            if ag.agent_id in prev_inc.assigned_agent_ids:
                                prev_inc.assigned_agent_ids.remove(ag.agent_id)
                            if prev_inc.status == IncidentStatus.ASSIGNED:
                                prev_inc.status = IncidentStatus.PARTIALLY_ASSIGNED
                            if sum(len(v) for v in prev_inc.assigned_slots.values()) == 0:
                                prev_inc.status = IncidentStatus.PENDING

                        replan_ms = round((time.perf_counter() - t0) * 1000.0, 4)
                        new_traces.append(
                            telemetry.log(
                                sim_time_s=sim_time_s,
                                event_type=EventType.PREEMPTION,
                                reason_code=ReasonCode.PREEMPT_HIGHER_SEVERITY,
                                incident_id=inc.incident_id,
                                previous_agent_id=ag.agent_id,
                                agent_id=ag.agent_id,
                                replan_latency_ms=replan_ms,
                                preserved_active_missions_ratio=preserved_ratio,
                                eta_after_s=win_eta,
                                details={
                                    "displaced_incident_id": displaced_inc_id,
                                    "bid_cost": win_cost,
                                    "replan_ms": replan_ms,
                                    "preserved_missions_pct": round(preserved_ratio * 100.0, 2),
                                },
                            )
                        )
                        for prev_a in reversed(assignments):
                            if prev_a.active and prev_a.agent_id == ag.agent_id:
                                prev_a.active = False
                                break

                    chosen_hospital_id: Optional[str] = None
                    if inc.requires_hospital_bed and ag.agent_type == AgentType.AMBULANCE:
                        if win_hosp is not None and win_hosp.available_beds > 0:
                            win_hosp.reserved_beds += 1
                            chosen_hospital_id = win_hosp.hospital_id
                        else:
                            replan_ms = round((time.perf_counter() - t0) * 1000.0, 4)
                            new_traces.append(
                                telemetry.log(
                                    sim_time_s=sim_time_s,
                                    event_type=EventType.HOSPITAL_OVERFLOW,
                                    reason_code=ReasonCode.HOSPITAL_OVERFLOW,
                                    incident_id=inc.incident_id,
                                    agent_id=ag.agent_id,
                                    replan_latency_ms=replan_ms,
                                    preserved_active_missions_ratio=preserved_ratio,
                                    details={
                                        "replan_ms": replan_ms,
                                        "preserved_missions_pct": round(preserved_ratio * 100.0, 2),
                                    },
                                )
                            )

                    ag.status = AgentStatus.EN_ROUTE
                    ag.assigned_incident_id = inc.incident_id
                    ag.assigned_capability = cap
                    ag.assigned_hospital_id = chosen_hospital_id
                    ag.target_node = inc.node_id
                    ag.route = list(win_path)
                    ag.route_remaining_s = win_eta
                    ag.mission_lock = False

                    inc.assigned_slots.setdefault(cap, []).append(ag.agent_id)
                    inc.assigned_slots[cap].sort()
                    if ag.agent_id not in inc.assigned_agent_ids:
                        inc.assigned_agent_ids.append(ag.agent_id)
                        inc.assigned_agent_ids.sort()

                    used_reason = reason_override or ReasonCode.AUCTION_WINNER
                    assignment_counter[0] += 1
                    asgn = Assignment(
                        assignment_id=f"asgn-b-{assignment_counter[0]:05d}",
                        sim_time_s=round(sim_time_s, 3),
                        mode=SimMode.MODE_B,
                        incident_id=inc.incident_id,
                        agent_id=ag.agent_id,
                        capability=cap,
                        hospital_id=chosen_hospital_id,
                        route=list(win_path),
                        eta_s=win_eta,
                        bid_cost=win_cost,
                        reason_code=used_reason,
                        active=True,
                    )
                    assignments.append(asgn)
                    new_assignments.append(asgn)

                    replan_ms = round((time.perf_counter() - t0) * 1000.0, 4)
                    new_traces.append(
                        telemetry.log(
                            sim_time_s=sim_time_s,
                            event_type=EventType.ASSIGNMENT,
                            reason_code=used_reason,
                            incident_id=inc.incident_id,
                            agent_id=ag.agent_id,
                            hospital_id=chosen_hospital_id,
                            replan_latency_ms=replan_ms,
                            preserved_active_missions_ratio=preserved_ratio,
                            eta_after_s=win_eta,
                            details={
                                "capability": cap,
                                "bidders": len(bids),
                                "bid_breakdown": win_bd.to_dict(),
                                "replan_ms": replan_ms,
                                "preserved_missions_pct": round(preserved_ratio * 100.0, 2),
                            },
                        )
                    )

            _refresh_incident_status(inc)

        # Dynamic opportunistic re-balancing: swap slow EN_ROUTE unit with a significantly faster IDLE unit
        rebalance_traces = self._rebalance_en_route(
            sim_time_s=sim_time_s,
            routing=routing,
            agents=agents,
            incidents=incidents,
            hospitals=hospitals,
            assignments=assignments,
            telemetry=telemetry,
            assignment_counter=assignment_counter,
            t0=t0,
        )
        new_traces.extend(rebalance_traces)

        telemetry.record_hospital_snapshot(list(hospitals.values()))
        return new_assignments, new_traces

    def _rebalance_en_route(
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
        t0: float,
    ) -> List[DecisionTrace]:
        """Swap an unlocked EN_ROUTE agent with a strictly faster IDLE capable agent (ETA gain >= 10s)."""
        traces: List[DecisionTrace] = []
        min_gain_s = 10.0

        before_pairs = {
            a_id: ag.assigned_incident_id
            for a_id, ag in sorted(agents.items())
            if ag.status in (AgentStatus.EN_ROUTE, AgentStatus.ON_SCENE, AgentStatus.TRANSPORTING)
            and ag.assigned_incident_id is not None
        }

        def _ratio() -> float:
            if not before_pairs:
                return 1.0
            after = {
                a_id: ag.assigned_incident_id
                for a_id, ag in sorted(agents.items())
                if ag.status in (AgentStatus.EN_ROUTE, AgentStatus.ON_SCENE, AgentStatus.TRANSPORTING)
                and ag.assigned_incident_id is not None
            }
            kept = sum(1 for k, v in before_pairs.items() if after.get(k) == v)
            return round(kept / len(before_pairs), 6)

        en_route = [
            agents[a_id]
            for a_id in sorted(agents.keys())
            if agents[a_id].status == AgentStatus.EN_ROUTE
            and not agents[a_id].mission_lock
            and agents[a_id].assigned_incident_id is not None
            and agents[a_id].assigned_capability is not None
        ]
        # Rebalance highest-severity missions first
        en_route.sort(
            key=lambda ag: (
                -(incidents[ag.assigned_incident_id].severity if ag.assigned_incident_id in incidents else 1),
                -ag.route_remaining_s,
                ag.agent_id,
            )
        )

        for ag in en_route:
            inc = incidents.get(ag.assigned_incident_id or "")
            cap = ag.assigned_capability
            if inc is None or cap is None:
                continue
            best_idle: Optional[Tuple[float, str, List[str]]] = None
            for other_id in sorted(agents.keys()):
                other = agents[other_id]
                if other.status != AgentStatus.IDLE or cap not in other.capabilities:
                    continue
                path, alt_eta, _ = routing.route_for_agent(other, inc.node_id)
                if path is None or not math.isfinite(alt_eta):
                    continue
                if alt_eta + min_gain_s < ag.route_remaining_s:
                    cand = (round(alt_eta, 6), other_id, path)
                    if best_idle is None or (cand[0], cand[1]) < (best_idle[0], best_idle[1]):
                        best_idle = cand

            if best_idle is None:
                continue

            new_eta, new_id, new_path = best_idle
            new_ag = agents[new_id]
            old_eta = ag.route_remaining_s
            old_id = ag.agent_id
            old_hosp_id = ag.assigned_hospital_id

            _release_slot(ag, incidents, hospitals, assignments)
            ag.status = AgentStatus.IDLE

            chosen_hosp_id: Optional[str] = None
            if inc.requires_hospital_bed and new_ag.agent_type == AgentType.AMBULANCE:
                hosp, _, _ = select_best_hospital_mode_b(
                    routing, inc.node_id, hospitals, new_ag.agent_type, new_ag.speed_factor, inc.severity
                )
                if hosp is not None and hosp.available_beds > 0:
                    hosp.reserved_beds += 1
                    chosen_hosp_id = hosp.hospital_id
            elif old_hosp_id and old_hosp_id in hospitals and new_ag.agent_type == AgentType.AMBULANCE:
                h = hospitals[old_hosp_id]
                if h.available_beds > 0:
                    h.reserved_beds += 1
                    chosen_hosp_id = h.hospital_id

            new_ag.status = AgentStatus.EN_ROUTE
            new_ag.assigned_incident_id = inc.incident_id
            new_ag.assigned_capability = cap
            new_ag.assigned_hospital_id = chosen_hosp_id
            new_ag.target_node = inc.node_id
            new_ag.route = list(new_path)
            new_ag.route_remaining_s = new_eta
            new_ag.mission_lock = False

            inc.assigned_slots.setdefault(cap, []).append(new_ag.agent_id)
            inc.assigned_slots[cap].sort()
            if new_ag.agent_id not in inc.assigned_agent_ids:
                inc.assigned_agent_ids.append(new_ag.agent_id)
                inc.assigned_agent_ids.sort()
            _refresh_incident_status(inc)

            assignment_counter[0] += 1
            assignments.append(
                Assignment(
                    assignment_id=f"asgn-b-{assignment_counter[0]:05d}",
                    sim_time_s=round(sim_time_s, 3),
                    mode=SimMode.MODE_B,
                    incident_id=inc.incident_id,
                    agent_id=new_ag.agent_id,
                    capability=cap,
                    hospital_id=chosen_hosp_id,
                    route=list(new_path),
                    eta_s=new_eta,
                    bid_cost=round(new_eta, 6),
                    reason_code=ReasonCode.CONGESTION_REASSIGN,
                    active=True,
                )
            )
            ratio = _ratio()
            replan_ms = round((time.perf_counter() - t0) * 1000.0, 4)
            traces.append(
                telemetry.log(
                    sim_time_s=sim_time_s,
                    event_type=EventType.REASSIGNMENT,
                    reason_code=ReasonCode.CONGESTION_REASSIGN,
                    incident_id=inc.incident_id,
                    previous_agent_id=old_id,
                    agent_id=new_ag.agent_id,
                    hospital_id=chosen_hosp_id,
                    replan_latency_ms=replan_ms,
                    preserved_active_missions_ratio=ratio,
                    eta_before_s=old_eta,
                    eta_after_s=new_eta,
                    details={
                        "reason": "opportunistic_faster_unit_swap",
                        "eta_saved_s": round(old_eta - new_eta, 3),
                        "replan_ms": replan_ms,
                        "preserved_missions_pct": round(ratio * 100.0, 2),
                    },
                )
            )

        return traces

    def replan_on_edge_disruption(
        self,
        *,
        edge_id: str,
        sim_time_s: float,
        routing: RoutingGraph,
        agents: Dict[str, Agent],
        incidents: Dict[str, Incident],
        hospitals: Dict[str, Hospital],
        assignments: List[Assignment],
        telemetry: TelemetryRecorder,
        assignment_counter: List[int],
        reroute_reason: ReasonCode = ReasonCode.EDGE_BLOCK_REROUTE,
        reassign_reason: ReasonCode = ReasonCode.EDGE_BLOCK_REASSIGN,
    ) -> List[DecisionTrace]:
        """Incrementally re-plan only missions traversing `edge_id`, preserving all others."""
        t0 = time.perf_counter()
        before_pairs = {
            a_id: ag.assigned_incident_id
            for a_id, ag in sorted(agents.items())
            if ag.status in (AgentStatus.EN_ROUTE, AgentStatus.ON_SCENE, AgentStatus.TRANSPORTING)
            and ag.assigned_incident_id is not None
        }
        traces: List[DecisionTrace] = []

        def _ratio() -> float:
            if not before_pairs:
                return 1.0
            after = {
                a_id: ag.assigned_incident_id
                for a_id, ag in sorted(agents.items())
                if ag.status in (AgentStatus.EN_ROUTE, AgentStatus.ON_SCENE, AgentStatus.TRANSPORTING)
                and ag.assigned_incident_id is not None
            }
            kept = sum(1 for k, v in before_pairs.items() if after.get(k) == v)
            return round(kept / len(before_pairs), 6)

        affected = [
            ag
            for _, ag in sorted(agents.items())
            if ag.status in (AgentStatus.EN_ROUTE, AgentStatus.TRANSPORTING)
            and ag.agent_type != AgentType.DRONE
            and routing.path_uses_edge(ag.route, edge_id)
            and ag.target_node is not None
        ]

        for ag in affected:
            eta_before = ag.route_remaining_s
            new_path, new_eta, _ = routing.route_for_agent(ag, ag.target_node)  # type: ignore[arg-type]
            if new_path is not None and math.isfinite(new_eta):
                # Keep committed agent if alternate path is competitive (preserves active missions)
                alt_better_id: Optional[str] = None
                alt_better_eta = new_eta
                if not ag.mission_lock and ag.assigned_capability:
                    cap = ag.assigned_capability
                    for other_id in sorted(agents.keys()):
                        other = agents[other_id]
                        if other.status != AgentStatus.IDLE or cap not in other.capabilities:
                            continue
                        _, cand_eta, _ = routing.route_for_agent(other, ag.target_node)  # type: ignore[arg-type]
                        if cand_eta + REASSIGN_ETA_IMPROVEMENT_THRESHOLD_S < alt_better_eta:
                            alt_better_eta = cand_eta
                            alt_better_id = other_id

                if alt_better_id is None:
                    ag.route = new_path
                    ag.route_remaining_s = new_eta
                    ratio = _ratio()
                    replan_ms = round((time.perf_counter() - t0) * 1000.0, 4)
                    traces.append(
                        telemetry.log(
                            sim_time_s=sim_time_s,
                            event_type=EventType.REASSIGNMENT,
                            reason_code=reroute_reason,
                            incident_id=ag.assigned_incident_id,
                            agent_id=ag.agent_id,
                            replan_latency_ms=replan_ms,
                            preserved_active_missions_ratio=ratio,
                            eta_before_s=eta_before,
                            eta_after_s=new_eta,
                            details={
                                "edge_id": edge_id,
                                "replan_ms": replan_ms,
                                "preserved_missions_pct": round(ratio * 100.0, 2),
                            },
                        )
                    )
                    continue

                # Reassign to significantly faster alternate unit
                inc_id = ag.assigned_incident_id
                _release_slot(ag, incidents, hospitals, assignments)
                ag.status = AgentStatus.IDLE
                self.solve(
                    sim_time_s=sim_time_s,
                    routing=routing,
                    agents=agents,
                    incidents=incidents,
                    hospitals=hospitals,
                    assignments=assignments,
                    telemetry=telemetry,
                    assignment_counter=assignment_counter,
                    reason_override=reassign_reason,
                    preserved_ratio=_ratio(),
                )
                ratio = _ratio()
                replan_ms = round((time.perf_counter() - t0) * 1000.0, 4)
                traces.append(
                    telemetry.log(
                        sim_time_s=sim_time_s,
                        event_type=EventType.REASSIGNMENT,
                        reason_code=reassign_reason,
                        incident_id=inc_id,
                        previous_agent_id=ag.agent_id,
                        agent_id=alt_better_id,
                        replan_latency_ms=replan_ms,
                        preserved_active_missions_ratio=ratio,
                        eta_before_s=eta_before,
                        eta_after_s=alt_better_eta,
                        details={
                            "edge_id": edge_id,
                            "replan_ms": replan_ms,
                            "preserved_missions_pct": round(ratio * 100.0, 2),
                        },
                    )
                )
            else:
                inc_id = ag.assigned_incident_id
                _release_slot(ag, incidents, hospitals, assignments)
                ag.status = AgentStatus.IDLE
                self.solve(
                    sim_time_s=sim_time_s,
                    routing=routing,
                    agents=agents,
                    incidents=incidents,
                    hospitals=hospitals,
                    assignments=assignments,
                    telemetry=telemetry,
                    assignment_counter=assignment_counter,
                    reason_override=reassign_reason,
                    preserved_ratio=_ratio(),
                )
                ratio = _ratio()
                replan_ms = round((time.perf_counter() - t0) * 1000.0, 4)
                traces.append(
                    telemetry.log(
                        sim_time_s=sim_time_s,
                        event_type=EventType.REASSIGNMENT,
                        reason_code=reassign_reason,
                        incident_id=inc_id,
                        previous_agent_id=ag.agent_id,
                        replan_latency_ms=replan_ms,
                        preserved_active_missions_ratio=ratio,
                        eta_before_s=eta_before,
                        details={
                            "edge_id": edge_id,
                            "reason": "no_alternate_path",
                            "replan_ms": replan_ms,
                            "preserved_missions_pct": round(ratio * 100.0, 2),
                        },
                    )
                )

        return traces


def _release_slot(
    ag: Agent,
    incidents: Dict[str, Incident],
    hospitals: Dict[str, Hospital],
    assignments: List[Assignment],
) -> None:
    if ag.assigned_hospital_id and ag.assigned_hospital_id in hospitals:
        h = hospitals[ag.assigned_hospital_id]
        if h.reserved_beds > 0:
            h.reserved_beds -= 1
    if ag.assigned_incident_id and ag.assigned_incident_id in incidents:
        inc = incidents[ag.assigned_incident_id]
        if ag.assigned_capability and ag.assigned_capability in inc.assigned_slots:
            if ag.agent_id in inc.assigned_slots[ag.assigned_capability]:
                inc.assigned_slots[ag.assigned_capability].remove(ag.agent_id)
        if ag.agent_id in inc.assigned_agent_ids:
            inc.assigned_agent_ids.remove(ag.agent_id)
        if inc.status not in (IncidentStatus.RESOLVED, IncidentStatus.EXPIRED):
            total_assigned = sum(len(v) for v in inc.assigned_slots.values())
            inc.status = IncidentStatus.PENDING if total_assigned == 0 else IncidentStatus.PARTIALLY_ASSIGNED
    for asgn in reversed(assignments):
        if asgn.active and asgn.agent_id == ag.agent_id:
            asgn.active = False
            break
    ag.assigned_incident_id = None
    ag.assigned_capability = None
    ag.assigned_hospital_id = None
    ag.target_node = None
    ag.route = []
    ag.route_remaining_s = 0.0
    ag.mission_lock = False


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


def solve_multi_agent_auction(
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
    new_assignments, _ = MultiAgentCoordinator().solve(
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
