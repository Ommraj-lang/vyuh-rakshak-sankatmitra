"""Unit tests for RiskAwareRoutePlanner (NetworkX)."""

from __future__ import annotations

from app.models import AgentStatus, AgentType, EventType, ReasonCode, SimMode
from app.scenarios import load_scenario
from app.telemetry import TelemetryRecorder
from routing.planner import RiskAwareRoutePlanner
from sim import EmergencyWorldState


def test_risk_aware_weight_avoids_high_hazard_and_blocked_edges() -> None:
    sc = load_scenario("flood_hospital_surge")
    planner = RiskAwareRoutePlanner(sc.nodes, sc.edges, sc.drone_cruise_speed_mps)

    direct = planner.plan_path("N1", "N5", AgentType.AMBULANCE, risk_aware=True)
    assert direct.path is not None

    # Apply extreme hazard penalty on E4 (N2-N5); planner should detour
    planner.set_edge_hazard("E4", 10.0)
    detour = planner.plan_path("N2", "N5", AgentType.AMBULANCE, risk_aware=True)
    assert detour.path is not None
    assert detour.path != ["N2", "N5"]

    # Blocking E4 makes it unusable even when risk_aware=False
    planner.set_edge_blocked("E4", True)
    time_only = planner.plan_path("N2", "N5", AgentType.AMBULANCE, risk_aware=False)
    assert time_only.path is not None
    assert time_only.path != ["N2", "N5"]


def test_in_transit_reroute_preserves_progress_without_teleporting() -> None:
    sc = load_scenario("flood_hospital_surge")
    world = EmergencyWorldState(sc, mode=SimMode.MODE_B, seed=101)
    planner = RiskAwareRoutePlanner(sc.nodes, sc.edges, sc.drone_cruise_speed_mps)
    amb = world.agents["amb-02"]
    amb.current_node = "N5"
    amb.status = AgentStatus.EN_ROUTE
    amb.assigned_incident_id = "inc-med-02"

    # Halfway along E9 (N5 -> N8), then E9 becomes blocked ahead
    planner.set_edge_blocked("E9", True)
    res, trace = planner.reroute_in_transit(
        agent=amb,
        target_node="N8",
        edge_progress_0_to_1=0.5,
        current_edge_id="E9",
        telemetry=world.telemetry,
        sim_time_s=15.0,
    )
    assert res.path is not None
    assert res.path[0] == "N5"  # Did not teleport to N8
    assert res.preserved_progress_ratio == 0.5
    assert res.strategy == "reroute"
    assert trace is not None
    assert trace.reason_code == ReasonCode.EDGE_BLOCK_REROUTE


def test_disconnected_fallback_hold_and_escalate_trace() -> None:
    sc = load_scenario("collapse_drone_recon")
    planner = RiskAwareRoutePlanner(sc.nodes, sc.edges, sc.drone_cruise_speed_mps)
    # Disconnect node N5 completely for ground agents
    for e_id, e in planner.edges.items():
        if "N5" in (e.from_node, e.to_node):
            planner.set_edge_blocked(e_id, True)

    world = EmergencyWorldState(sc, mode=SimMode.MODE_B, seed=303)
    telemetry = TelemetryRecorder("test-run", sc.scenario_id, 303, SimMode.MODE_B)
    res_agent = world.agents["res-01"]
    res_agent.current_node = "N1"
    res_agent.assigned_incident_id = "inc-collapse-01"

    # Hold fallback
    hold_res, hold_trace = planner.reroute_in_transit(
        agent=res_agent,
        target_node="N5",
        telemetry=telemetry,
        sim_time_s=20.0,
        hold_count=0,
    )
    assert hold_res.strategy == "hold"
    assert hold_res.fallback_used is True
    assert hold_trace is not None
    assert hold_trace.details["strategy"] == "hold"

    # Escalate fallback
    esc_res, esc_trace = planner.reroute_in_transit(
        agent=res_agent,
        target_node="N5",
        telemetry=telemetry,
        sim_time_s=25.0,
        hold_count=2,
    )
    assert esc_res.strategy == "escalate"
    assert esc_trace is not None
    assert esc_trace.event_type == EventType.MISSION_FAILED
    assert esc_trace.reason_code == ReasonCode.EDGE_BLOCK_REASSIGN

    # Drone remains unaffected by ground disconnection
    drone = world.agents["drn-01"]
    drone_res, _ = planner.reroute_in_transit(
        agent=drone,
        target_node="N5",
        edge_progress_0_to_1=0.25,
        telemetry=telemetry,
        sim_time_s=25.0,
    )
    assert drone_res.strategy == "airspace"
    assert drone_res.path == ["N1", "N5"]
