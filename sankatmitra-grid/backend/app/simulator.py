"""Deterministic discrete-tick simulator for SankatMitra.

Enforces:
- Explicit seeded PRNG (no global unseeded random).
- No hard reset on disruptions: live state mutates incrementally in-place.
- Honest Mode A vs Mode B parity on deep-cloned scenario copies.
- Complete audit logging via TelemetryRecorder.
"""

from __future__ import annotations

import copy
import math
import random
import time
from typing import Dict, Iterator, List, Optional, Tuple

from .graph import RoutingGraph
from .mode_a import assign_open_incidents_mode_a, select_nearest_hospital
from .mode_b import assign_open_incidents_mode_b, select_best_hospital_mode_b
from .models import (
    Agent,
    AgentStatus,
    AgentType,
    Assignment,
    BenchmarkMetrics,
    ComparisonResult,
    DecisionTrace,
    DisruptionEvent,
    DisruptionType,
    EventType,
    Hospital,
    Incident,
    IncidentStatus,
    ReasonCode,
    ScenarioDefinition,
    SimMode,
    SimulationSnapshot,
)
from .telemetry import TelemetryRecorder


class SankatMitraSimulator:
    def __init__(self, scenario: ScenarioDefinition, mode: SimMode, seed: Optional[int] = None) -> None:
        self.scenario = copy.deepcopy(scenario)
        self.mode = mode
        self.seed = scenario.default_seed if seed is None else seed
        self.rng = random.Random(self.seed)
        self.run_id = f"{self.scenario.scenario_id}_seed{self.seed}_{self.mode.value.lower()}"

        self.sim_time_s = 0.0
        self.tick_s = self.scenario.tick_s
        self.max_sim_time_s = self.scenario.max_sim_time_s

        self.routing = RoutingGraph(
            nodes=self.scenario.nodes,
            edges=self.scenario.edges,
            drone_cruise_speed_mps=self.scenario.drone_cruise_speed_mps,
        )
        self.hospitals: Dict[str, Hospital] = {
            h.hospital_id: h for h in sorted(self.scenario.hospitals, key=lambda x: x.hospital_id)
        }
        self.agents: Dict[str, Agent] = {
            a.agent_id: a for a in sorted(self.scenario.agents, key=lambda x: x.agent_id)
        }
        self.incidents: Dict[str, Incident] = {
            i.incident_id: i for i in sorted(self.scenario.incidents, key=lambda x: x.incident_id)
        }
        self.pending_disruptions: List[DisruptionEvent] = sorted(
            self.scenario.disruptions, key=lambda d: (d.sim_time_s, d.disruption_id)
        )
        self.assignments: List[Assignment] = []
        self._assignment_counter = [0]
        self.telemetry = TelemetryRecorder(self.run_id, self.scenario.scenario_id, self.seed, self.mode)
        self._last_trace_idx = 0

    def _active_mission_pairs(self) -> Dict[str, str]:
        return {
            a_id: ag.assigned_incident_id
            for a_id, ag in sorted(self.agents.items())
            if ag.status in (AgentStatus.EN_ROUTE, AgentStatus.ON_SCENE, AgentStatus.TRANSPORTING)
            and ag.assigned_incident_id is not None
        }

    def _preserved_ratio(self, before: Dict[str, str]) -> float:
        if not before:
            return 1.0
        after = self._active_mission_pairs()
        preserved = sum(1 for a_id, inc_id in before.items() if after.get(a_id) == inc_id)
        return round(preserved / len(before), 6)

    def _dispatch_open(self, reason_override: Optional[ReasonCode] = None, preserved_ratio: float = 1.0) -> None:
        if self.mode == SimMode.MODE_A:
            assign_open_incidents_mode_a(
                sim_time_s=self.sim_time_s,
                routing=self.routing,
                agents=self.agents,
                incidents=self.incidents,
                hospitals=self.hospitals,
                assignments=self.assignments,
                telemetry=self.telemetry,
                assignment_counter=self._assignment_counter,
                reason_override=reason_override,
                preserved_ratio=preserved_ratio,
            )
        else:
            assign_open_incidents_mode_b(
                sim_time_s=self.sim_time_s,
                routing=self.routing,
                agents=self.agents,
                incidents=self.incidents,
                hospitals=self.hospitals,
                assignments=self.assignments,
                telemetry=self.telemetry,
                assignment_counter=self._assignment_counter,
                reason_override=reason_override,
                preserved_ratio=preserved_ratio,
            )

    def _release_agent_mission(self, ag: Agent, release_bed: bool = True) -> Optional[str]:
        inc_id = ag.assigned_incident_id
        if release_bed and ag.assigned_hospital_id and ag.assigned_hospital_id in self.hospitals:
            h = self.hospitals[ag.assigned_hospital_id]
            if h.reserved_beds > 0:
                h.reserved_beds -= 1
        if inc_id and inc_id in self.incidents:
            inc = self.incidents[inc_id]
            if ag.assigned_capability and ag.assigned_capability in inc.assigned_slots:
                if ag.agent_id in inc.assigned_slots[ag.assigned_capability]:
                    inc.assigned_slots[ag.assigned_capability].remove(ag.agent_id)
            if ag.agent_id in inc.assigned_agent_ids:
                inc.assigned_agent_ids.remove(ag.agent_id)
            if inc.status not in (IncidentStatus.RESOLVED, IncidentStatus.EXPIRED):
                total_assigned = sum(len(v) for v in inc.assigned_slots.values())
                inc.status = IncidentStatus.PENDING if total_assigned == 0 else IncidentStatus.PARTIALLY_ASSIGNED
        for asgn in reversed(self.assignments):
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
        return inc_id

    def _apply_disruption(self, event: DisruptionEvent) -> None:
        """Mutate live world state incrementally (zero hard resets)."""
        t0 = time.perf_counter()
        before_pairs = self._active_mission_pairs()
        p = event.payload

        if event.type in (DisruptionType.EDGE_BLOCK, DisruptionType.EDGE_UNBLOCK):
            edge_id = str(p.get("edge_id", ""))
            edge = self.routing.edges.get(edge_id)
            if edge is not None:
                edge.blocked = event.type == DisruptionType.EDGE_BLOCK
                edge.blocked_until_s = p.get("blocked_until_s") if edge.blocked else None
                self.routing.update_edge(edge_id)
                if edge.blocked:
                    self._replan_affected_edge(edge_id, ReasonCode.EDGE_BLOCK_REROUTE, ReasonCode.EDGE_BLOCK_REASSIGN, before_pairs, t0)

        elif event.type == DisruptionType.CONGESTION_SPIKE:
            edge_id = str(p.get("edge_id", ""))
            edge = self.routing.edges.get(edge_id)
            if edge is not None:
                mult = float(p.get("multiplier", 2.5))
                edge.congestion_multiplier = max(1.0, round(mult, 4))
                self.routing.update_edge(edge_id)
                self._replan_affected_edge(edge_id, ReasonCode.CONGESTION_REROUTE, ReasonCode.CONGESTION_REASSIGN, before_pairs, t0)

        elif event.type == DisruptionType.AGENT_OFFLINE:
            a_id = str(p.get("agent_id", ""))
            ag = self.agents.get(a_id)
            if ag is not None:
                displaced_inc_id = self._release_agent_mission(ag, release_bed=True)
                ag.status = AgentStatus.OFFLINE
                if displaced_inc_id:
                    self._dispatch_open(
                        reason_override=ReasonCode.AGENT_OFFLINE_REASSIGN,
                        preserved_ratio=self._preserved_ratio(before_pairs),
                    )

        elif event.type == DisruptionType.AGENT_ONLINE:
            a_id = str(p.get("agent_id", ""))
            ag = self.agents.get(a_id)
            if ag is not None and ag.status == AgentStatus.OFFLINE:
                ag.status = AgentStatus.IDLE

        elif event.type == DisruptionType.HOSPITAL_SURGE:
            h_id = str(p.get("hospital_id", ""))
            hosp = self.hospitals.get(h_id)
            if hosp is not None:
                add_occ = int(p.get("added_occupied_beds", 0))
                hosp.occupied_beds = min(hosp.total_beds, hosp.occupied_beds + max(0, add_occ))
                if bool(p.get("divert_active", False)) or hosp.available_beds == 0:
                    hosp.divert_active = True
                self._handle_hospital_divert(hosp, before_pairs, t0)

        elif event.type == DisruptionType.NEW_INCIDENT:
            inc = Incident.model_validate(p["incident"])
            self.incidents[inc.incident_id] = inc
            self._dispatch_open(preserved_ratio=self._preserved_ratio(before_pairs))

        ratio = self._preserved_ratio(before_pairs)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        self.telemetry.log(
            sim_time_s=self.sim_time_s,
            event_type=EventType.DISRUPTION_APPLIED,
            reason_code=ReasonCode.MISSION_PRESERVED,
            replan_latency_ms=latency_ms,
            preserved_active_missions_ratio=ratio,
            details={"disruption_id": event.disruption_id, "type": event.type.value, "description": event.description},
        )
        self.telemetry.record_hospital_snapshot(list(self.hospitals.values()))

    def _replan_affected_edge(
        self,
        edge_id: str,
        reroute_reason: ReasonCode,
        reassign_reason: ReasonCode,
        before_pairs: Dict[str, str],
        t0: float,
    ) -> None:
        affected_agents = [
            ag
            for _, ag in sorted(self.agents.items())
            if ag.status in (AgentStatus.EN_ROUTE, AgentStatus.TRANSPORTING)
            and ag.agent_type != AgentType.DRONE
            and self.routing.path_uses_edge(ag.route, edge_id)
            and ag.target_node is not None
        ]
        for ag in affected_agents:
            eta_before = ag.route_remaining_s
            new_path, new_eta, _ = self.routing.route_for_agent(ag, ag.target_node)  # type: ignore[arg-type]
            if new_path is not None and math.isfinite(new_eta):
                # Mode B checks if an alternate IDLE agent is significantly faster
                if self.mode == SimMode.MODE_B and not ag.mission_lock and ag.assigned_capability:
                    cap = ag.assigned_capability
                    best_alt_eta = new_eta
                    best_alt_id: Optional[str] = None
                    for other_id in sorted(self.agents.keys()):
                        other = self.agents[other_id]
                        if other.status != AgentStatus.IDLE or cap not in other.capabilities:
                            continue
                        _, alt_eta, _ = self.routing.route_for_agent(other, ag.target_node)  # type: ignore[arg-type]
                        if alt_eta + 12.0 < best_alt_eta:
                            best_alt_eta = alt_eta
                            best_alt_id = other_id
                    if best_alt_id is not None:
                        inc_id = ag.assigned_incident_id
                        self._release_agent_mission(ag, release_bed=True)
                        ag.status = AgentStatus.IDLE
                        self._dispatch_open(
                            reason_override=reassign_reason,
                            preserved_ratio=self._preserved_ratio(before_pairs),
                        )
                        self.telemetry.log(
                            sim_time_s=self.sim_time_s,
                            event_type=EventType.REASSIGNMENT,
                            reason_code=reassign_reason,
                            incident_id=inc_id,
                            previous_agent_id=ag.agent_id,
                            agent_id=best_alt_id,
                            replan_latency_ms=(time.perf_counter() - t0) * 1000.0,
                            preserved_active_missions_ratio=self._preserved_ratio(before_pairs),
                            eta_before_s=eta_before,
                            eta_after_s=best_alt_eta,
                            details={"edge_id": edge_id},
                        )
                        continue
                ag.route = new_path
                ag.route_remaining_s = new_eta
                self.telemetry.log(
                    sim_time_s=self.sim_time_s,
                    event_type=EventType.REASSIGNMENT,
                    reason_code=reroute_reason,
                    incident_id=ag.assigned_incident_id,
                    agent_id=ag.agent_id,
                    replan_latency_ms=(time.perf_counter() - t0) * 1000.0,
                    preserved_active_missions_ratio=self._preserved_ratio(before_pairs),
                    eta_before_s=eta_before,
                    eta_after_s=new_eta,
                    details={"edge_id": edge_id},
                )
            else:
                # Edge completely disconnected this route; release & reassign
                inc_id = self._release_agent_mission(ag, release_bed=True)
                ag.status = AgentStatus.IDLE
                self._dispatch_open(
                    reason_override=reassign_reason,
                    preserved_ratio=self._preserved_ratio(before_pairs),
                )
                self.telemetry.log(
                    sim_time_s=self.sim_time_s,
                    event_type=EventType.REASSIGNMENT,
                    reason_code=reassign_reason,
                    incident_id=inc_id,
                    previous_agent_id=ag.agent_id,
                    replan_latency_ms=(time.perf_counter() - t0) * 1000.0,
                    preserved_active_missions_ratio=self._preserved_ratio(before_pairs),
                    eta_before_s=eta_before,
                    details={"edge_id": edge_id, "reason": "no_alternate_path"},
                )

    def _handle_hospital_divert(self, hosp: Hospital, before_pairs: Dict[str, str], t0: float) -> None:
        affected = [
            ag
            for _, ag in sorted(self.agents.items())
            if ag.assigned_hospital_id == hosp.hospital_id
            and ag.status in (AgentStatus.EN_ROUTE, AgentStatus.ON_SCENE, AgentStatus.TRANSPORTING)
        ]
        for ag in affected:
            if hosp.reserved_beds > 0:
                hosp.reserved_beds -= 1
            if self.mode == SimMode.MODE_B:
                inc = self.incidents.get(ag.assigned_incident_id or "")
                sev = inc.severity if inc else 2
                alt, alt_path, alt_eta = select_best_hospital_mode_b(
                    self.routing, ag.current_node, self.hospitals, ag.agent_type, ag.speed_factor, sev
                )
            else:
                alt, alt_path, alt_eta = select_nearest_hospital(
                    self.routing, ag.current_node, self.hospitals, ag.agent_type, ag.speed_factor
                )
            if alt is not None and alt.hospital_id != hosp.hospital_id:
                alt.reserved_beds += 1
                ag.assigned_hospital_id = alt.hospital_id
                if ag.status == AgentStatus.TRANSPORTING and alt_path is not None:
                    ag.target_node = alt.node_id
                    ag.route = alt_path
                    ag.route_remaining_s = alt_eta
                self.telemetry.log(
                    sim_time_s=self.sim_time_s,
                    event_type=EventType.HOSPITAL_DIVERT,
                    reason_code=ReasonCode.HOSPITAL_DIVERT_REROUTE,
                    incident_id=ag.assigned_incident_id,
                    agent_id=ag.agent_id,
                    hospital_id=alt.hospital_id,
                    replan_latency_ms=(time.perf_counter() - t0) * 1000.0,
                    preserved_active_missions_ratio=self._preserved_ratio(before_pairs),
                    details={"from_hospital_id": hosp.hospital_id},
                )
            else:
                ag.assigned_hospital_id = None
                self.telemetry.log(
                    sim_time_s=self.sim_time_s,
                    event_type=EventType.HOSPITAL_OVERFLOW,
                    reason_code=ReasonCode.HOSPITAL_OVERFLOW,
                    incident_id=ag.assigned_incident_id,
                    agent_id=ag.agent_id,
                    hospital_id=hosp.hospital_id,
                    replan_latency_ms=(time.perf_counter() - t0) * 1000.0,
                    preserved_active_missions_ratio=self._preserved_ratio(before_pairs),
                )

    def _advance_agents(self) -> None:
        dt = self.tick_s
        for a_id in sorted(self.agents.keys()):
            ag = self.agents[a_id]
            if ag.status == AgentStatus.EN_ROUTE:
                ag.total_travel_time_s = round(ag.total_travel_time_s + dt, 3)
                ag.route_remaining_s = max(0.0, round(ag.route_remaining_s - dt, 6))
                if ag.route_remaining_s <= 1e-6:
                    _, dist_m = self.routing.path_remaining_time_and_distance(ag.route, ag.agent_type, ag.speed_factor)
                    if math.isfinite(dist_m):
                        ag.total_distance_m = round(ag.total_distance_m + dist_m, 3)
                    if ag.target_node:
                        ag.current_node = ag.target_node
                    ag.status = AgentStatus.ON_SCENE
                    inc = self.incidents.get(ag.assigned_incident_id or "")
                    if inc is not None:
                        if inc.first_arrival_s is None:
                            inc.first_arrival_s = round(self.sim_time_s, 3)
                            self.telemetry.record_incident_arrival(inc, self.sim_time_s)
                        if inc.status not in (IncidentStatus.RESOLVED, IncidentStatus.EXPIRED):
                            inc.status = IncidentStatus.IN_PROGRESS
                        ag.scene_remaining_s = inc.service_duration_s
                    else:
                        ag.scene_remaining_s = 0.0

            elif ag.status == AgentStatus.ON_SCENE:
                ag.scene_remaining_s = max(0.0, round(ag.scene_remaining_s - dt, 6))
                if ag.scene_remaining_s <= 1e-6:
                    inc = self.incidents.get(ag.assigned_incident_id or "")
                    if (
                        inc is not None
                        and inc.requires_hospital_bed
                        and ag.agent_type == AgentType.AMBULANCE
                        and ag.assigned_hospital_id
                        and ag.assigned_hospital_id in self.hospitals
                    ):
                        hosp = self.hospitals[ag.assigned_hospital_id]
                        path, eta_s, _ = self.routing.route_for_agent(ag, hosp.node_id)
                        if path is not None and math.isfinite(eta_s):
                            ag.status = AgentStatus.TRANSPORTING
                            ag.mission_lock = True
                            ag.target_node = hosp.node_id
                            ag.route = path
                            ag.route_remaining_s = eta_s
                            continue
                    self._complete_agent_mission(ag)

            elif ag.status == AgentStatus.TRANSPORTING:
                ag.total_travel_time_s = round(ag.total_travel_time_s + dt, 3)
                ag.route_remaining_s = max(0.0, round(ag.route_remaining_s - dt, 6))
                if ag.route_remaining_s <= 1e-6:
                    _, dist_m = self.routing.path_remaining_time_and_distance(ag.route, ag.agent_type, ag.speed_factor)
                    if math.isfinite(dist_m):
                        ag.total_distance_m = round(ag.total_distance_m + dist_m, 3)
                    if ag.target_node:
                        ag.current_node = ag.target_node
                    if ag.assigned_hospital_id and ag.assigned_hospital_id in self.hospitals:
                        hosp = self.hospitals[ag.assigned_hospital_id]
                        if hosp.reserved_beds > 0:
                            hosp.reserved_beds -= 1
                        hosp.occupied_beds = min(hosp.total_beds, hosp.occupied_beds + 1)
                    self._complete_agent_mission(ag)

    def _complete_agent_mission(self, ag: Agent) -> None:
        inc_id = ag.assigned_incident_id
        hosp_id = ag.assigned_hospital_id
        ag.completed_missions += 1
        ag.mission_lock = False
        ag.assigned_incident_id = None
        ag.assigned_capability = None
        ag.assigned_hospital_id = None
        ag.target_node = None
        ag.route = []
        ag.route_remaining_s = 0.0
        ag.status = AgentStatus.IDLE

        for asgn in reversed(self.assignments):
            if asgn.active and asgn.agent_id == ag.agent_id:
                asgn.active = False
                break

        if inc_id and inc_id in self.incidents:
            inc = self.incidents[inc_id]
            still_working = any(
                other.assigned_incident_id == inc_id
                and other.status in (AgentStatus.EN_ROUTE, AgentStatus.ON_SCENE, AgentStatus.TRANSPORTING)
                for other in self.agents.values()
            )
            total_needed = sum(inc.required_capabilities.values())
            total_assigned = sum(len(v) for v in inc.assigned_slots.values())
            if not still_working and total_assigned >= total_needed and inc.status != IncidentStatus.RESOLVED:
                inc.status = IncidentStatus.RESOLVED
                inc.resolved_at_s = round(self.sim_time_s, 3)
                self.telemetry.log(
                    sim_time_s=self.sim_time_s,
                    event_type=EventType.MISSION_COMPLETED,
                    reason_code=ReasonCode.MISSION_COMPLETED,
                    incident_id=inc.incident_id,
                    agent_id=ag.agent_id,
                    hospital_id=hosp_id,
                )

    def _check_expirations(self) -> None:
        for i_id in sorted(self.incidents.keys()):
            inc = self.incidents[i_id]
            if inc.status in (IncidentStatus.RESOLVED, IncidentStatus.EXPIRED):
                continue
            if inc.created_at_s > self.sim_time_s:
                continue
            # Hard expire if unresolved beyond 2x SLA deadline and nobody arrived
            if inc.first_arrival_s is None and (self.sim_time_s - inc.created_at_s) > (inc.sla_deadline_s * 2.0):
                inc.status = IncidentStatus.EXPIRED
                self.telemetry.log(
                    sim_time_s=self.sim_time_s,
                    event_type=EventType.MISSION_FAILED,
                    reason_code=ReasonCode.MISSION_EXPIRED,
                    incident_id=inc.incident_id,
                )

    def _all_done(self) -> bool:
        if self.pending_disruptions:
            return False
        for inc in self.incidents.values():
            if inc.status not in (IncidentStatus.RESOLVED, IncidentStatus.EXPIRED):
                return False
        return True

    def step(self) -> SimulationSnapshot:
        # Process scheduled disruptions due at or before current sim_time_s
        while self.pending_disruptions and self.pending_disruptions[0].sim_time_s <= self.sim_time_s + 1e-9:
            ev = self.pending_disruptions.pop(0)
            self._apply_disruption(ev)

        # Dispatch any newly arrived or open incidents
        self._dispatch_open()

        # Advance agent positions and mission timers
        self._advance_agents()

        # Check SLA expirations
        self._check_expirations()

        # Advance clock
        self.sim_time_s = round(self.sim_time_s + self.tick_s, 3)

        new_traces = self.telemetry.traces[self._last_trace_idx :]
        self._last_trace_idx = len(self.telemetry.traces)
        return self.snapshot(recent_traces=new_traces)

    def snapshot(self, recent_traces: Optional[List[DecisionTrace]] = None) -> SimulationSnapshot:
        return SimulationSnapshot(
            run_id=self.run_id,
            scenario_id=self.scenario.scenario_id,
            seed=self.seed,
            mode=self.mode,
            sim_time_s=self.sim_time_s,
            nodes=[self.routing.nodes[k] for k in sorted(self.routing.nodes.keys())],
            edges=[self.routing.edges[k] for k in sorted(self.routing.edges.keys())],
            hospitals=[self.hospitals[k] for k in sorted(self.hospitals.keys())],
            agents=[self.agents[k] for k in sorted(self.agents.keys())],
            incidents=[self.incidents[k] for k in sorted(self.incidents.keys())],
            assignments=[a for a in self.assignments if a.active],
            recent_traces=recent_traces if recent_traces is not None else self.telemetry.traces[-25:],
        )

    def run_all(self) -> Tuple[BenchmarkMetrics, List[DecisionTrace], SimulationSnapshot]:
        while self.sim_time_s <= self.max_sim_time_s and not self._all_done():
            self.step()
        metrics = self.telemetry.build_metrics(
            incidents=list(self.incidents.values()),
            agents=list(self.agents.values()),
        )
        return metrics, self.telemetry.traces, self.snapshot()

    def iter_steps(self, max_steps: Optional[int] = None) -> Iterator[SimulationSnapshot]:
        steps = 0
        while self.sim_time_s <= self.max_sim_time_s and not self._all_done():
            if max_steps is not None and steps >= max_steps:
                break
            yield self.step()
            steps += 1


def compare_modes(
    scenario: ScenarioDefinition,
    seed: Optional[int] = None,
    include_traces: bool = True,
    include_snapshots: bool = True,
) -> ComparisonResult:
    """Run honest Mode A vs Mode B comparison on deep-cloned identical scenario state."""
    chosen_seed = scenario.default_seed if seed is None else seed
    sim_a = SankatMitraSimulator(copy.deepcopy(scenario), mode=SimMode.MODE_A, seed=chosen_seed)
    sim_b = SankatMitraSimulator(copy.deepcopy(scenario), mode=SimMode.MODE_B, seed=chosen_seed)

    metrics_a, traces_a, snap_a = sim_a.run_all()
    metrics_b, traces_b, snap_b = sim_b.run_all()

    return ComparisonResult(
        scenario_id=scenario.scenario_id,
        seed=chosen_seed,
        mode_a=metrics_a,
        mode_b=metrics_b,
        mode_a_traces=traces_a if include_traces else [],
        mode_b_traces=traces_b if include_traces else [],
        mode_a_final_snapshot=snap_a if include_snapshots else None,
        mode_b_final_snapshot=snap_b if include_snapshots else None,
    )
