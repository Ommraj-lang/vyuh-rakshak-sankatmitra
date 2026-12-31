"""Unit tests for Mode B MultiAgentCoordinator."""

from __future__ import annotations

from app.models import (
    AgentStatus,
    Assignment,
    DecisionTrace,
    EventType,
    Incident,
    ReasonCode,
    SimMode,
)
from app.scenarios import load_scenario
from sim import EmergencyWorldState
from solvers.multi_agent_coordinator import MultiAgentCoordinator, compute_bid_breakdown


def test_bid_breakdown_includes_all_required_scoring_terms() -> None:
    sc = load_scenario("flood_hospital_surge")
    world = EmergencyWorldState(sc, mode=SimMode.MODE_B, seed=101)
    amb = world.agents["amb-01"]
    inc = world.incidents["inc-med-02"]
    hosp = world.hospitals["hosp-metro-trauma"]

    bd = compute_bid_breakdown(
        eta_s=45.0,
        distance_m=600.0,
        agent=amb,
        incident=inc,
        sim_time_s=5.0,
        incidents=world.incidents,
        agents=world.agents,
        hospital=hosp,
        hospital_eta_s=50.0,
    )
    d = bd.to_dict()
    for key in (
        "urgency_term",
        "capability_fit_term",
        "eta_term",
        "hospital_capacity_term",
        "travel_cost_term",
        "fairness_term",
        "duplicate_dispatch_penalty",
        "total_cost",
    ):
        assert key in d

    # Duplicate-dispatch penalty activates when same-type agent is already assigned
    inc.assigned_agent_ids.append("amb-02")
    bd_dup = compute_bid_breakdown(
        eta_s=45.0,
        distance_m=600.0,
        agent=amb,
        incident=inc,
        sim_time_s=5.0,
        incidents=world.incidents,
        agents=world.agents,
        hospital=hosp,
        hospital_eta_s=50.0,
    )
    assert bd_dup.duplicate_dispatch_penalty > bd.duplicate_dispatch_penalty


def test_contention_resolution_logs_delayed_incident_reason() -> None:
    sc = load_scenario("flood_hospital_surge")
    world = EmergencyWorldState(sc, mode=SimMode.MODE_B, seed=101)
    # Leave only 1 ambulance available for 2 competing medical incidents
    world.agents["amb-02"].status = AgentStatus.OFFLINE
    world.agents["amb-03"].status = AgentStatus.OFFLINE

    world.incidents["inc-low-99"] = Incident(
        incident_id="inc-low-99",
        node_id="N1",
        created_at_s=0.0,
        severity=1,
        category="medical_emergency",
        required_capabilities={"medical": 1},
        requires_hospital_bed=True,
        sla_deadline_s=240.0,
    )

    coord = MultiAgentCoordinator()
    new_asgns, new_traces = coord.solve(
        sim_time_s=10.0,
        routing=world.routing,
        agents=world.agents,
        incidents=world.incidents,
        hospitals=world.hospitals,
        assignments=world.assignments,
        telemetry=world.telemetry,
        assignment_counter=world._assignment_counter,
    )

    assert all(isinstance(a, Assignment) and a.mode == SimMode.MODE_B for a in new_asgns)
    assert all(isinstance(t, DecisionTrace) and t.mode == SimMode.MODE_B for t in new_traces)

    conflict_traces = [t for t in new_traces if t.event_type == EventType.CONFLICT_RESOLUTION]
    assert len(conflict_traces) >= 1
    ct = conflict_traces[0]
    assert ct.reason_code in (
        ReasonCode.CONFLICT_RESOLVED_SEVERITY,
        ReasonCode.CONFLICT_RESOLVED_SLA,
        ReasonCode.CONFLICT_RESOLVED_TIEBREAK,
    )
    assert "winner_incident_id" in ct.details
    assert "delayed_incident_id" in ct.details
    assert "priority_policy" in ct.details
    assert "replan_ms" in ct.details
    assert "preserved_missions_pct" in ct.details


def test_incremental_replan_preserves_unaffected_missions_and_logs_metrics() -> None:
    sc = load_scenario("collapse_drone_recon")
    world = EmergencyWorldState(sc, mode=SimMode.MODE_B, seed=303)
    coord = MultiAgentCoordinator()

    coord.solve(
        sim_time_s=0.0,
        routing=world.routing,
        agents=world.agents,
        incidents=world.incidents,
        hospitals=world.hospitals,
        assignments=world.assignments,
        telemetry=world.telemetry,
        assignment_counter=world._assignment_counter,
    )
    world.routing.edges["E4"].blocked = True
    world.routing.update_edge("E4")

    replan_traces = coord.replan_on_edge_disruption(
        edge_id="E4",
        sim_time_s=10.0,
        routing=world.routing,
        agents=world.agents,
        incidents=world.incidents,
        hospitals=world.hospitals,
        assignments=world.assignments,
        telemetry=world.telemetry,
        assignment_counter=world._assignment_counter,
    )
    for rt in replan_traces:
        assert "replan_ms" in rt.details
        assert "preserved_missions_pct" in rt.details
        assert 0.0 <= rt.details["preserved_missions_pct"] <= 100.0
