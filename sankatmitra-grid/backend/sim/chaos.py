"""ChaosInjector: live incremental disruption injection with zero hard resets.

Supported live events:
- `inject_incident`
- `block_road`
- `set_congestion`
- `agent_down`
- `escalate_severity`
- `hospital_capacity_update`
"""

from __future__ import annotations

import math
import time
from typing import Dict, Literal, Optional

from app.models import (
    AgentStatus,
    AgentType,
    DecisionTrace,
    DisruptionEvent,
    DisruptionType,
    EventType,
    Hospital,
    Incident,
    IncidentStatus,
    ReasonCode,
    SimMode,
)

from .world_state import EmergencyWorldState


class ChaosInjector:
    """Applies live disruptions directly to an active EmergencyWorldState."""

    def __init__(self, world: EmergencyWorldState) -> None:
        self.world = world
        self._event_counter = 0

    def _next_id(self, prefix: str) -> str:
        self._event_counter += 1
        return f"{prefix}-{self._event_counter:04d}"

    def inject_incident(
        self,
        *,
        node_id: str,
        severity: Literal[1, 2, 3, 4],
        category: str,
        required_capabilities: Dict[str, int],
        incident_id: Optional[str] = None,
        requires_hospital_bed: bool = False,
        patient_count: int = 0,
        sla_deadline_s: float = 150.0,
        service_duration_s: float = 20.0,
        description: str = "",
    ) -> DecisionTrace:
        """Inject a new incident into the live world without resetting existing missions."""
        if node_id not in self.world.routing.nodes:
            raise ValueError(f"Unknown node_id '{node_id}'")
        t0 = time.perf_counter()
        before = self.world.active_mission_pairs()

        inc_id = incident_id or self._next_id("inc-live")
        if inc_id in self.world.incidents:
            raise ValueError(f"Incident '{inc_id}' already exists")

        inc = Incident(
            incident_id=inc_id,
            node_id=node_id,
            created_at_s=self.world.sim_time_s,
            severity=severity,
            category=category,
            required_capabilities=required_capabilities,
            requires_hospital_bed=requires_hospital_bed,
            patient_count=patient_count,
            sla_deadline_s=sla_deadline_s,
            service_duration_s=service_duration_s,
        )
        self.world.incidents[inc.incident_id] = inc
        self.world.dispatch_open(preserved_ratio=self.world.preserved_ratio(before))

        ratio = self.world.preserved_ratio(before)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        return self.world.telemetry.log(
            sim_time_s=self.world.sim_time_s,
            event_type=EventType.DISRUPTION_APPLIED,
            reason_code=ReasonCode.MISSION_PRESERVED,
            incident_id=inc.incident_id,
            replan_latency_ms=latency_ms,
            preserved_active_missions_ratio=ratio,
            details={
                "chaos_op": "inject_incident",
                "severity": severity,
                "category": category,
                "description": description,
            },
        )

    def block_road(
        self,
        *,
        edge_id: str,
        blocked: bool = True,
        blocked_until_s: Optional[float] = None,
        description: str = "",
    ) -> DecisionTrace:
        """Block or unblock a road edge; re-route/re-assign only affected ground agents."""
        edge = self.world.routing.edges.get(edge_id)
        if edge is None:
            raise ValueError(f"Unknown edge_id '{edge_id}'")
        t0 = time.perf_counter()
        before = self.world.active_mission_pairs()

        edge.blocked = blocked
        edge.blocked_until_s = blocked_until_s if blocked else None
        self.world.routing.update_edge(edge_id)

        affected_count = 0
        if blocked:
            affected_count = self._replan_affected_edge(
                edge_id,
                ReasonCode.EDGE_BLOCK_REROUTE,
                ReasonCode.EDGE_BLOCK_REASSIGN,
                before,
                t0,
            )

        ratio = self.world.preserved_ratio(before)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        return self.world.telemetry.log(
            sim_time_s=self.world.sim_time_s,
            event_type=EventType.DISRUPTION_APPLIED,
            reason_code=ReasonCode.MISSION_PRESERVED,
            replan_latency_ms=latency_ms,
            preserved_active_missions_ratio=ratio,
            details={
                "chaos_op": "block_road",
                "edge_id": edge_id,
                "blocked": blocked,
                "affected_agents": affected_count,
                "description": description,
            },
        )

    def set_congestion(
        self,
        *,
        edge_id: str,
        multiplier: float,
        description: str = "",
    ) -> DecisionTrace:
        """Update congestion multiplier on a road edge incrementally."""
        edge = self.world.routing.edges.get(edge_id)
        if edge is None:
            raise ValueError(f"Unknown edge_id '{edge_id}'")
        if multiplier < 1.0:
            raise ValueError("congestion multiplier must be >= 1.0")
        t0 = time.perf_counter()
        before = self.world.active_mission_pairs()

        prev_mult = edge.congestion_multiplier
        edge.congestion_multiplier = round(multiplier, 4)
        self.world.routing.update_edge(edge_id)

        affected_count = self._replan_affected_edge(
            edge_id,
            ReasonCode.CONGESTION_REROUTE,
            ReasonCode.CONGESTION_REASSIGN,
            before,
            t0,
        )

        ratio = self.world.preserved_ratio(before)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        return self.world.telemetry.log(
            sim_time_s=self.world.sim_time_s,
            event_type=EventType.DISRUPTION_APPLIED,
            reason_code=ReasonCode.MISSION_PRESERVED,
            replan_latency_ms=latency_ms,
            preserved_active_missions_ratio=ratio,
            details={
                "chaos_op": "set_congestion",
                "edge_id": edge_id,
                "previous_multiplier": prev_mult,
                "multiplier": edge.congestion_multiplier,
                "affected_agents": affected_count,
                "description": description,
            },
        )

    def agent_down(
        self,
        *,
        agent_id: str,
        restore: bool = False,
        description: str = "",
    ) -> DecisionTrace:
        """Take an agent OFFLINE (releasing bed & reassigning its mission) or restore it to IDLE."""
        ag = self.world.agents.get(agent_id)
        if ag is None:
            raise ValueError(f"Unknown agent_id '{agent_id}'")
        t0 = time.perf_counter()
        before = self.world.active_mission_pairs()

        displaced_inc_id: Optional[str] = None
        if restore:
            if ag.status == AgentStatus.OFFLINE:
                ag.status = AgentStatus.IDLE
                self.world.dispatch_open(preserved_ratio=self.world.preserved_ratio(before))
        else:
            displaced_inc_id = self.world.release_agent_mission(ag, release_bed=True)
            ag.status = AgentStatus.OFFLINE
            if displaced_inc_id is not None:
                self.world.dispatch_open(
                    reason_override=ReasonCode.AGENT_OFFLINE_REASSIGN,
                    preserved_ratio=self.world.preserved_ratio(before),
                )

        ratio = self.world.preserved_ratio(before)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        return self.world.telemetry.log(
            sim_time_s=self.world.sim_time_s,
            event_type=EventType.DISRUPTION_APPLIED,
            reason_code=ReasonCode.AGENT_OFFLINE_REASSIGN if not restore else ReasonCode.MISSION_PRESERVED,
            incident_id=displaced_inc_id,
            previous_agent_id=agent_id if not restore else None,
            agent_id=agent_id if restore else None,
            replan_latency_ms=latency_ms,
            preserved_active_missions_ratio=ratio,
            details={"chaos_op": "agent_down", "restore": restore, "description": description},
        )

    def escalate_severity(
        self,
        *,
        incident_id: str,
        new_severity: Literal[1, 2, 3, 4],
        sla_reduction_s: float = 0.0,
        description: str = "",
    ) -> DecisionTrace:
        """Escalate an existing incident's severity and optionally tighten SLA; triggers re-plan."""
        inc = self.world.incidents.get(incident_id)
        if inc is None:
            raise ValueError(f"Unknown incident_id '{incident_id}'")
        t0 = time.perf_counter()
        before = self.world.active_mission_pairs()

        old_sev = inc.severity
        inc.severity = new_severity
        if sla_reduction_s > 0.0:
            inc.sla_deadline_s = max(15.0, round(inc.sla_deadline_s - sla_reduction_s, 3))

        # In Mode B, open slots or escalations can trigger preemption/re-auction
        if inc.status in (IncidentStatus.PENDING, IncidentStatus.PARTIALLY_ASSIGNED):
            self.world.dispatch_open(
                reason_override=ReasonCode.CONFLICT_RESOLVED_SEVERITY,
                preserved_ratio=self.world.preserved_ratio(before),
            )

        ratio = self.world.preserved_ratio(before)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        return self.world.telemetry.log(
            sim_time_s=self.world.sim_time_s,
            event_type=EventType.DISRUPTION_APPLIED,
            reason_code=ReasonCode.CONFLICT_RESOLVED_SEVERITY,
            incident_id=incident_id,
            replan_latency_ms=latency_ms,
            preserved_active_missions_ratio=ratio,
            details={
                "chaos_op": "escalate_severity",
                "previous_severity": old_sev,
                "new_severity": new_severity,
                "new_sla_deadline_s": inc.sla_deadline_s,
                "description": description,
            },
        )

    def hospital_capacity_update(
        self,
        *,
        hospital_id: str,
        occupied_beds: Optional[int] = None,
        added_occupied_beds: int = 0,
        total_beds: Optional[int] = None,
        divert_active: Optional[bool] = None,
        description: str = "",
    ) -> DecisionTrace:
        """Update hospital bed inventory or diversion flag; diverts bound ambulances cleanly."""
        hosp = self.world.hospitals.get(hospital_id)
        if hosp is None:
            raise ValueError(f"Unknown hospital_id '{hospital_id}'")
        t0 = time.perf_counter()
        before = self.world.active_mission_pairs()

        if total_beds is not None:
            hosp.total_beds = max(0, total_beds)
        if occupied_beds is not None:
            hosp.occupied_beds = max(0, min(hosp.total_beds, occupied_beds))
        elif added_occupied_beds != 0:
            hosp.occupied_beds = max(0, min(hosp.total_beds, hosp.occupied_beds + added_occupied_beds))

        # Clamp reserved_beds to never exceed total_beds - occupied_beds
        max_reservable = max(0, hosp.total_beds - hosp.occupied_beds)
        excess = max(0, hosp.reserved_beds - max_reservable)

        if divert_active is not None:
            hosp.divert_active = divert_active
        elif hosp.available_beds == 0:
            hosp.divert_active = True

        diverted_count = 0
        if hosp.divert_active or excess > 0:
            diverted_count = self._divert_bound_ambulances(hosp, before, t0)

        self.world.telemetry.record_hospital_snapshot(list(self.world.hospitals.values()))
        ratio = self.world.preserved_ratio(before)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        return self.world.telemetry.log(
            sim_time_s=self.world.sim_time_s,
            event_type=EventType.DISRUPTION_APPLIED,
            reason_code=ReasonCode.HOSPITAL_DIVERT_REROUTE if diverted_count > 0 else ReasonCode.MISSION_PRESERVED,
            hospital_id=hospital_id,
            replan_latency_ms=latency_ms,
            preserved_active_missions_ratio=ratio,
            details={
                "chaos_op": "hospital_capacity_update",
                "total_beds": hosp.total_beds,
                "occupied_beds": hosp.occupied_beds,
                "reserved_beds": hosp.reserved_beds,
                "available_beds": hosp.available_beds,
                "divert_active": hosp.divert_active,
                "diverted_ambulances": diverted_count,
                "description": description,
            },
        )

    def apply_disruption_event(self, event: DisruptionEvent) -> Optional[DecisionTrace]:
        """Bridge scheduled scenario DisruptionEvents through ChaosInjector."""
        p = event.payload
        if event.type == DisruptionType.EDGE_BLOCK:
            return self.block_road(
                edge_id=str(p["edge_id"]),
                blocked=True,
                blocked_until_s=p.get("blocked_until_s"),
                description=event.description,
            )
        if event.type == DisruptionType.EDGE_UNBLOCK:
            return self.block_road(
                edge_id=str(p["edge_id"]),
                blocked=False,
                description=event.description,
            )
        if event.type == DisruptionType.CONGESTION_SPIKE:
            return self.set_congestion(
                edge_id=str(p["edge_id"]),
                multiplier=float(p.get("multiplier", 2.5)),
                description=event.description,
            )
        if event.type == DisruptionType.AGENT_OFFLINE:
            return self.agent_down(
                agent_id=str(p["agent_id"]),
                restore=False,
                description=event.description,
            )
        if event.type == DisruptionType.AGENT_ONLINE:
            return self.agent_down(
                agent_id=str(p["agent_id"]),
                restore=True,
                description=event.description,
            )
        if event.type == DisruptionType.HOSPITAL_SURGE:
            return self.hospital_capacity_update(
                hospital_id=str(p["hospital_id"]),
                added_occupied_beds=int(p.get("added_occupied_beds", 0)),
                divert_active=p.get("divert_active"),
                description=event.description,
            )
        if event.type == DisruptionType.NEW_INCIDENT:
            raw = p["incident"]
            return self.inject_incident(
                incident_id=raw.get("incident_id"),
                node_id=raw["node_id"],
                severity=raw["severity"],
                category=raw["category"],
                required_capabilities=raw["required_capabilities"],
                requires_hospital_bed=raw.get("requires_hospital_bed", False),
                patient_count=raw.get("patient_count", 0),
                sla_deadline_s=raw.get("sla_deadline_s", 150.0),
                service_duration_s=raw.get("service_duration_s", 20.0),
                description=event.description,
            )
        return None

    def _replan_affected_edge(
        self,
        edge_id: str,
        reroute_reason: ReasonCode,
        reassign_reason: ReasonCode,
        before_pairs: Dict[str, str],
        t0: float,
    ) -> int:
        affected_agents = [
            ag
            for _, ag in sorted(self.world.agents.items())
            if ag.status in (AgentStatus.EN_ROUTE, AgentStatus.TRANSPORTING)
            and ag.agent_type != AgentType.DRONE
            and self.world.routing.path_uses_edge(ag.route, edge_id)
            and ag.target_node is not None
        ]
        for ag in affected_agents:
            eta_before = ag.route_remaining_s
            new_path, new_eta, _ = self.world.routing.route_for_agent(ag, ag.target_node)  # type: ignore[arg-type]
            if new_path is not None and math.isfinite(new_eta):
                if self.world.mode == SimMode.MODE_B and not ag.mission_lock and ag.assigned_capability:
                    cap = ag.assigned_capability
                    best_alt_eta = new_eta
                    best_alt_id: Optional[str] = None
                    for other_id in sorted(self.world.agents.keys()):
                        other = self.world.agents[other_id]
                        if other.status != AgentStatus.IDLE or cap not in other.capabilities:
                            continue
                        _, alt_eta, _ = self.world.routing.route_for_agent(other, ag.target_node)  # type: ignore[arg-type]
                        if alt_eta + 12.0 < best_alt_eta:
                            best_alt_eta = alt_eta
                            best_alt_id = other_id
                    if best_alt_id is not None:
                        inc_id = ag.assigned_incident_id
                        self.world.release_agent_mission(ag, release_bed=True)
                        ag.status = AgentStatus.IDLE
                        self.world.dispatch_open(
                            reason_override=reassign_reason,
                            preserved_ratio=self.world.preserved_ratio(before_pairs),
                        )
                        self.world.telemetry.log(
                            sim_time_s=self.world.sim_time_s,
                            event_type=EventType.REASSIGNMENT,
                            reason_code=reassign_reason,
                            incident_id=inc_id,
                            previous_agent_id=ag.agent_id,
                            agent_id=best_alt_id,
                            replan_latency_ms=(time.perf_counter() - t0) * 1000.0,
                            preserved_active_missions_ratio=self.world.preserved_ratio(before_pairs),
                            eta_before_s=eta_before,
                            eta_after_s=best_alt_eta,
                            details={"edge_id": edge_id},
                        )
                        continue
                ag.route = new_path
                ag.route_remaining_s = new_eta
                self.world.telemetry.log(
                    sim_time_s=self.world.sim_time_s,
                    event_type=EventType.REASSIGNMENT,
                    reason_code=reroute_reason,
                    incident_id=ag.assigned_incident_id,
                    agent_id=ag.agent_id,
                    replan_latency_ms=(time.perf_counter() - t0) * 1000.0,
                    preserved_active_missions_ratio=self.world.preserved_ratio(before_pairs),
                    eta_before_s=eta_before,
                    eta_after_s=new_eta,
                    details={"edge_id": edge_id},
                )
            else:
                inc_id = self.world.release_agent_mission(ag, release_bed=True)
                ag.status = AgentStatus.IDLE
                self.world.dispatch_open(
                    reason_override=reassign_reason,
                    preserved_ratio=self.world.preserved_ratio(before_pairs),
                )
                self.world.telemetry.log(
                    sim_time_s=self.world.sim_time_s,
                    event_type=EventType.REASSIGNMENT,
                    reason_code=reassign_reason,
                    incident_id=inc_id,
                    previous_agent_id=ag.agent_id,
                    replan_latency_ms=(time.perf_counter() - t0) * 1000.0,
                    preserved_active_missions_ratio=self.world.preserved_ratio(before_pairs),
                    eta_before_s=eta_before,
                    details={"edge_id": edge_id, "reason": "no_alternate_path"},
                )
        return len(affected_agents)

    def _divert_bound_ambulances(self, hosp: Hospital, before_pairs: Dict[str, str], t0: float) -> int:
        affected = [
            ag
            for _, ag in sorted(self.world.agents.items())
            if ag.assigned_hospital_id == hosp.hospital_id
            and ag.status in (AgentStatus.EN_ROUTE, AgentStatus.ON_SCENE, AgentStatus.TRANSPORTING)
        ]
        diverted = 0
        for ag in affected:
            if hosp.reserved_beds > 0:
                hosp.reserved_beds -= 1
            inc = self.world.incidents.get(ag.assigned_incident_id or "")
            sev = inc.severity if inc else 2
            alt, alt_path, alt_eta = self.world.select_hospital_for(ag.current_node, ag, sev)
            if alt is not None and alt.hospital_id != hosp.hospital_id:
                alt.reserved_beds += 1
                ag.assigned_hospital_id = alt.hospital_id
                if ag.status == AgentStatus.TRANSPORTING and alt_path is not None:
                    ag.target_node = alt.node_id
                    ag.route = alt_path
                    ag.route_remaining_s = alt_eta
                diverted += 1
                self.world.telemetry.log(
                    sim_time_s=self.world.sim_time_s,
                    event_type=EventType.HOSPITAL_DIVERT,
                    reason_code=ReasonCode.HOSPITAL_DIVERT_REROUTE,
                    incident_id=ag.assigned_incident_id,
                    agent_id=ag.agent_id,
                    hospital_id=alt.hospital_id,
                    replan_latency_ms=(time.perf_counter() - t0) * 1000.0,
                    preserved_active_missions_ratio=self.world.preserved_ratio(before_pairs),
                    details={"from_hospital_id": hosp.hospital_id},
                )
            else:
                ag.assigned_hospital_id = None
                self.world.telemetry.log(
                    sim_time_s=self.world.sim_time_s,
                    event_type=EventType.HOSPITAL_OVERFLOW,
                    reason_code=ReasonCode.HOSPITAL_OVERFLOW,
                    incident_id=ag.assigned_incident_id,
                    agent_id=ag.agent_id,
                    hospital_id=hosp.hospital_id,
                    replan_latency_ms=(time.perf_counter() - t0) * 1000.0,
                    preserved_active_missions_ratio=self.world.preserved_ratio(before_pairs),
                )
        return diverted
