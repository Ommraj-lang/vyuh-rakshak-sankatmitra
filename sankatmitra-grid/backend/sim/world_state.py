"""Tick-based deterministic emergency world state for SankatMitra.

Enforces:
- Agent movement respecting speed (`speed_factor`, live edge travel time, drone airspace speed).
- Battery / fuel / endurance consumption during movement & on-scene work, with recharge at depots.
- Capacity constraints (`patient_count` / payload vs `agent.capacity`).
- Strict capability matching for every assigned slot.
- Incremental state updates with zero hard resets.
"""

from __future__ import annotations

import copy
import math
import random
from typing import Dict, List, Optional, Tuple

from app.graph import RoutingGraph
from app.mode_a import assign_open_incidents_mode_a, select_nearest_hospital
from app.mode_b import assign_open_incidents_mode_b, select_best_hospital_mode_b
from app.models import (
    Agent,
    AgentStatus,
    AgentType,
    Assignment,
    BenchmarkMetrics,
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
from app.telemetry import TelemetryRecorder


# Endurance drain rates per simulated second (fraction of full tank/battery)
DRAIN_RATE_MOVE: Dict[AgentType, float] = {
    AgentType.DRONE: 0.0045,       # ~222s endurance per full charge
    AgentType.AMBULANCE: 0.0012,
    AgentType.FIRE: 0.0015,
    AgentType.RESCUE_TEAM: 0.0010,
    AgentType.POLICE: 0.0012,
    AgentType.SUPPLY: 0.0014,
}
DRAIN_RATE_SCENE_FACTOR = 0.5
DEPOT_RECHARGE_RATE_PER_S = 0.02
MIN_DISPATCH_ENDURANCE = 0.05


class EmergencyWorldState:
    """Mutable, deterministic tick-based emergency world state."""

    def __init__(
        self,
        scenario: ScenarioDefinition,
        mode: SimMode = SimMode.MODE_B,
        seed: Optional[int] = None,
    ) -> None:
        self.scenario = copy.deepcopy(scenario)
        self.mode = mode
        self.seed = scenario.default_seed if seed is None else seed
        self.rng = random.Random(self.seed)
        self.run_id = f"{self.scenario.scenario_id}_seed{self.seed}_{self.mode.value.lower()}"

        self.sim_time_s: float = 0.0
        self.tick_s: float = self.scenario.tick_s
        self.max_sim_time_s: float = self.scenario.max_sim_time_s
        self.tick_count: int = 0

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

    def active_mission_pairs(self) -> Dict[str, str]:
        """Return mapping of active agent_id -> assigned_incident_id."""
        return {
            a_id: ag.assigned_incident_id
            for a_id, ag in sorted(self.agents.items())
            if ag.status in (AgentStatus.EN_ROUTE, AgentStatus.ON_SCENE, AgentStatus.TRANSPORTING)
            and ag.assigned_incident_id is not None
        }

    def preserved_ratio(self, before: Dict[str, str]) -> float:
        if not before:
            return 1.0
        after = self.active_mission_pairs()
        preserved = sum(1 for a_id, inc_id in before.items() if after.get(a_id) == inc_id)
        return round(preserved / len(before), 6)

    def can_agent_serve(self, ag: Agent, inc: Incident, capability: str) -> Tuple[bool, str]:
        """Check capability, endurance/battery, and capacity invariants."""
        if ag.status == AgentStatus.OFFLINE:
            return False, "offline"
        if capability not in ag.capabilities:
            return False, "missing_capability"
        if ag.fuel_or_battery < MIN_DISPATCH_ENDURANCE:
            return False, "low_endurance"
        # Ensure agent has enough endurance to reach the incident
        path, eta_s, _ = self.routing.route_for_agent(ag, inc.node_id)
        if path is None or not math.isfinite(eta_s):
            return False, "unreachable"
        est_drain = eta_s * DRAIN_RATE_MOVE.get(ag.agent_type, 0.0012)
        if ag.fuel_or_battery < est_drain:
            return False, "insufficient_endurance_for_route"
        # For ambulances handling hospital-transport incidents, verify capacity > 0
        if inc.requires_hospital_bed and ag.agent_type == AgentType.AMBULANCE and ag.capacity < 1:
            return False, "zero_capacity"
        return True, "ok"

    def dispatch_open(
        self,
        reason_override: Optional[ReasonCode] = None,
        preserved_ratio: float = 1.0,
    ) -> int:
        # Temporarily exclude low-endurance agents from IDLE dispatch without mutating their status
        parked: List[Agent] = []
        for ag in self.agents.values():
            if ag.status == AgentStatus.IDLE and ag.fuel_or_battery < MIN_DISPATCH_ENDURANCE:
                ag.status = AgentStatus.OFFLINE
                parked.append(ag)
        try:
            if self.mode == SimMode.MODE_A:
                return assign_open_incidents_mode_a(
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
            return assign_open_incidents_mode_b(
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
        finally:
            for ag in parked:
                ag.status = AgentStatus.IDLE

    def release_agent_mission(self, ag: Agent, release_bed: bool = True) -> Optional[str]:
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

    def select_hospital_for(
        self,
        source_node: str,
        agent: Agent,
        severity: int = 2,
    ) -> Tuple[Optional[Hospital], Optional[List[str]], float]:
        if self.mode == SimMode.MODE_B:
            return select_best_hospital_mode_b(
                self.routing, source_node, self.hospitals, agent.agent_type, agent.speed_factor, severity
            )
        return select_nearest_hospital(
            self.routing, source_node, self.hospitals, agent.agent_type, agent.speed_factor
        )

    def _consume_endurance(self, ag: Agent, dt: float, factor: float = 1.0) -> bool:
        """Consume fuel/battery; return True if agent still has endurance > 0."""
        drain = DRAIN_RATE_MOVE.get(ag.agent_type, 0.0012) * dt * factor
        ag.fuel_or_battery = max(0.0, round(ag.fuel_or_battery - drain, 6))
        if ag.fuel_or_battery <= 0.0:
            inc_id = self.release_agent_mission(ag, release_bed=True)
            ag.status = AgentStatus.OFFLINE
            self.telemetry.log(
                sim_time_s=self.sim_time_s,
                event_type=EventType.DISRUPTION_APPLIED,
                reason_code=ReasonCode.AGENT_OFFLINE_REASSIGN,
                incident_id=inc_id,
                previous_agent_id=ag.agent_id,
                details={"cause": "endurance_depleted", "agent_type": ag.agent_type.value},
            )
            return False
        return True

    def _recharge_if_idle_at_depot(self, ag: Agent, dt: float) -> None:
        if ag.status != AgentStatus.IDLE:
            return
        node = self.routing.nodes.get(ag.current_node)
        if node is not None and (node.is_depot or node.is_hospital) and ag.fuel_or_battery < 1.0:
            ag.fuel_or_battery = min(1.0, round(ag.fuel_or_battery + DEPOT_RECHARGE_RATE_PER_S * dt, 6))

    def _advance_agents(self) -> None:
        dt = self.tick_s
        for a_id in sorted(self.agents.keys()):
            ag = self.agents[a_id]
            if ag.status == AgentStatus.IDLE:
                continue

            if ag.status == AgentStatus.EN_ROUTE:
                if not self._consume_endurance(ag, dt, factor=1.0):
                    continue
                ag.total_travel_time_s = round(ag.total_travel_time_s + dt, 3)
                ag.route_remaining_s = max(0.0, round(ag.route_remaining_s - dt, 6))
                if ag.route_remaining_s <= 1e-6:
                    _, dist_m = self.routing.path_remaining_time_and_distance(
                        ag.route, ag.agent_type, ag.speed_factor
                    )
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
                if not self._consume_endurance(ag, dt, factor=DRAIN_RATE_SCENE_FACTOR):
                    continue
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
                if not self._consume_endurance(ag, dt, factor=1.0):
                    continue
                ag.total_travel_time_s = round(ag.total_travel_time_s + dt, 3)
                ag.route_remaining_s = max(0.0, round(ag.route_remaining_s - dt, 6))
                if ag.route_remaining_s <= 1e-6:
                    _, dist_m = self.routing.path_remaining_time_and_distance(
                        ag.route, ag.agent_type, ag.speed_factor
                    )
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
            if inc.first_arrival_s is None and (self.sim_time_s - inc.created_at_s) > (inc.sla_deadline_s * 2.0):
                inc.status = IncidentStatus.EXPIRED
                self.telemetry.log(
                    sim_time_s=self.sim_time_s,
                    event_type=EventType.MISSION_FAILED,
                    reason_code=ReasonCode.MISSION_EXPIRED,
                    incident_id=inc.incident_id,
                )

    def step(self, chaos: Optional["ChaosInjector"] = None) -> SimulationSnapshot:
        """Advance world state by one tick (no hard reset)."""
        if chaos is not None:
            while self.pending_disruptions and self.pending_disruptions[0].sim_time_s <= self.sim_time_s + 1e-9:
                ev = self.pending_disruptions.pop(0)
                chaos.apply_disruption_event(ev)

        # Top up IDLE agents at depots/hospitals before dispatch so they recharge cleanly
        for a_id in sorted(self.agents.keys()):
            self._recharge_if_idle_at_depot(self.agents[a_id], self.tick_s)

        self.dispatch_open()
        self._advance_agents()
        self._check_expirations()
        self.telemetry.record_hospital_snapshot(list(self.hospitals.values()))

        self.sim_time_s = round(self.sim_time_s + self.tick_s, 3)
        self.tick_count += 1

        new_traces = self.telemetry.traces[self._last_trace_idx :]
        self._last_trace_idx = len(self.telemetry.traces)
        return self.snapshot(recent_traces=new_traces)

    def is_done(self) -> bool:
        if self.sim_time_s > self.max_sim_time_s:
            return True
        if self.pending_disruptions:
            return False
        return all(
            inc.status in (IncidentStatus.RESOLVED, IncidentStatus.EXPIRED)
            for inc in self.incidents.values()
        )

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

    def metrics(self) -> BenchmarkMetrics:
        return self.telemetry.build_metrics(
            incidents=list(self.incidents.values()),
            agents=list(self.agents.values()),
        )
