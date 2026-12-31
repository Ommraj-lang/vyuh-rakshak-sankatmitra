"""Unit tests for Mode A BaselineNearestSolver."""

from __future__ import annotations

from app.models import (
    AgentStatus,
    Assignment,
    DecisionTrace,
    Incident,
    IncidentStatus,
    ReasonCode,
    SimMode,
)
from app.scenarios import load_scenario
from sim import EmergencyWorldState
from solvers.baseline_nearest import BaselineNearestSolver


def test_baseline_filters_capability_and_picks_nearest() -> None:
    sc = load_scenario("flood_hospital_surge")
    world = EmergencyWorldState(sc, mode=SimMode.MODE_A, seed=101)
    solver = BaselineNearestSolver()

    # Make one ambulance offline even if close
    world.agents["amb-02"].status = AgentStatus.OFFLINE

    new_asgns, new_traces = solver.solve(
        sim_time_s=10.0,
        routing=world.routing,
        agents=world.agents,
        incidents=world.incidents,
        hospitals=world.hospitals,
        assignments=world.assignments,
        telemetry=world.telemetry,
        assignment_counter=world._assignment_counter,
    )

    assert len(new_asgns) > 0
    assert len(new_traces) >= len(new_asgns)
    for a in new_asgns:
        assert isinstance(a, Assignment)
        assert a.mode == SimMode.MODE_A
        assert a.reason_code == ReasonCode.INITIAL_BASELINE_NEAREST
        assert a.agent_id != "amb-02"
        assert a.capability in world.agents[a.agent_id].capabilities

    for t in new_traces:
        assert isinstance(t, DecisionTrace)
        assert t.mode == SimMode.MODE_A
        assert t.replan_latency_ms >= 0.0
        assert 0.0 <= t.preserved_active_missions_ratio <= 1.0


def test_baseline_does_not_preempt_for_higher_severity() -> None:
    sc = load_scenario("industrial_fire_gridlock")
    world = EmergencyWorldState(sc, mode=SimMode.MODE_A, seed=202)
    solver = BaselineNearestSolver()

    # Solve at t=0 so inc-minor-01 (severity 1) claims nearest fire truck
    solver.solve(
        sim_time_s=0.0,
        routing=world.routing,
        agents=world.agents,
        incidents=world.incidents,
        hospitals=world.hospitals,
        assignments=world.assignments,
        telemetry=world.telemetry,
        assignment_counter=world._assignment_counter,
    )
    minor_agents = list(world.incidents["inc-minor-01"].assigned_agent_ids)
    assert len(minor_agents) == 1

    # Add a severity 4 incident needing fire_suppression at t=1 and re-solve
    world.incidents["inc-crit-99"] = Incident(
        incident_id="inc-crit-99",
        node_id="N6",
        created_at_s=1.0,
        severity=4,
        category="fire",
        required_capabilities={"fire_suppression": 1},
        sla_deadline_s=60.0,
    )
    solver.solve(
        sim_time_s=1.0,
        routing=world.routing,
        agents=world.agents,
        incidents=world.incidents,
        hospitals=world.hospitals,
        assignments=world.assignments,
        telemetry=world.telemetry,
        assignment_counter=world._assignment_counter,
    )
    # Mode A must NOT preempt the agent already assigned to inc-minor-01
    assert world.incidents["inc-minor-01"].assigned_agent_ids == minor_agents
    assert world.incidents["inc-crit-99"].status == IncidentStatus.ASSIGNED
    assert minor_agents[0] not in world.incidents["inc-crit-99"].assigned_agent_ids
