"""Unit tests verifying EmergencyWorldState invariants, ChaosInjector, and live API endpoints."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app
from app.models import AgentStatus, AgentType, ReasonCode, SimMode
from app.scenarios import load_scenario
from sim import ChaosInjector, EmergencyWorldState


def _build_world(scenario_id: str = "flood_hospital_surge", mode: SimMode = SimMode.MODE_B):
    sc = load_scenario(scenario_id)
    world = EmergencyWorldState(sc, mode=mode, seed=sc.default_seed)
    chaos = ChaosInjector(world)
    return world, chaos


def test_endurance_drains_and_blocks_low_battery_dispatch() -> None:
    world, chaos = _build_world("collapse_drone_recon")
    # Advance so agents start moving
    world.step(chaos=chaos)
    moving = [a for a in world.agents.values() if a.status == AgentStatus.EN_ROUTE]
    assert len(moving) > 0
    initial_fuel = {a.agent_id: a.fuel_or_battery for a in moving}

    world.step(chaos=chaos)
    for a in moving:
        assert a.fuel_or_battery < initial_fuel[a.agent_id], f"{a.agent_id} should consume endurance"

    # Drain an idle agent below minimum dispatch threshold and verify can_agent_serve rejects it
    idle_ag = next(a for a in world.agents.values() if a.status == AgentStatus.IDLE)
    idle_ag.fuel_or_battery = 0.01
    sample_inc = next(iter(world.incidents.values()))
    ok, reason = world.can_agent_serve(idle_ag, sample_inc, idle_ag.capabilities[0])
    assert not ok
    assert reason == "low_endurance"


def test_depot_recharge_for_idle_agents() -> None:
    world, _ = _build_world("flood_hospital_surge")
    depot_agent = next(
        a for a in world.agents.values()
        if world.routing.nodes[a.current_node].is_depot
    )
    depot_agent.status = AgentStatus.IDLE
    depot_agent.fuel_or_battery = 0.5
    world.step()
    assert depot_agent.fuel_or_battery > 0.5


def test_capability_and_capacity_invariants() -> None:
    world, _ = _build_world("flood_hospital_surge")
    amb = next(a for a in world.agents.values() if a.agent_type == AgentType.AMBULANCE)
    inc = next(i for i in world.incidents.values() if i.requires_hospital_bed)

    ok_cap, reason = world.can_agent_serve(amb, inc, "fire_suppression")
    assert not ok_cap and reason == "missing_capability"

    amb.capacity = 1
    ok_med, reason_med = world.can_agent_serve(amb, inc, "medical")
    assert ok_med and reason_med == "ok"


def test_chaos_injector_all_six_events_no_hard_reset() -> None:
    world, chaos = _build_world("industrial_fire_gridlock")
    # Advance several ticks so missions are active
    for _ in range(5):
        world.step(chaos=chaos)

    active_before = world.active_mission_pairs()
    assert len(active_before) > 0
    time_before = world.sim_time_s

    # 1. inject_incident
    t1 = chaos.inject_incident(
        incident_id="inc-chaos-99",
        node_id="N9",
        severity=3,
        category="road_accident",
        required_capabilities={"medical": 1},
        requires_hospital_bed=True,
        patient_count=1,
    )
    assert "inc-chaos-99" in world.incidents
    assert world.sim_time_s == time_before  # no clock reset
    assert 0.0 <= t1.preserved_active_missions_ratio <= 1.0

    # 2. block_road
    t2 = chaos.block_road(edge_id="E1", blocked=True)
    assert world.routing.edges["E1"].blocked is True
    assert world.sim_time_s == time_before
    assert 0.0 <= t2.preserved_active_missions_ratio <= 1.0

    # 3. set_congestion
    t3 = chaos.set_congestion(edge_id="E2", multiplier=3.2)
    assert world.routing.edges["E2"].congestion_multiplier == 3.2
    assert world.sim_time_s == time_before
    assert 0.0 <= t3.preserved_active_missions_ratio <= 1.0

    # 4. agent_down & restore
    target_agent = next(iter(sorted(active_before.keys())))
    t4 = chaos.agent_down(agent_id=target_agent, restore=False)
    assert world.agents[target_agent].status == AgentStatus.OFFLINE
    assert t4.reason_code == ReasonCode.AGENT_OFFLINE_REASSIGN
    chaos.agent_down(agent_id=target_agent, restore=True)
    assert world.agents[target_agent].status != AgentStatus.OFFLINE

    # 5. escalate_severity
    t5 = chaos.escalate_severity(incident_id="inc-minor-01", new_severity=4, sla_reduction_s=30.0)
    assert world.incidents["inc-minor-01"].severity == 4
    assert t5.reason_code == ReasonCode.CONFLICT_RESOLVED_SEVERITY

    # 6. hospital_capacity_update
    hosp_id = next(iter(sorted(world.hospitals.keys())))
    t6 = chaos.hospital_capacity_update(
        hospital_id=hosp_id,
        added_occupied_beds=100,
        divert_active=True,
    )
    h = world.hospitals[hosp_id]
    assert h.occupied_beds <= h.total_beds
    assert h.available_beds == max(0, h.total_beds - h.occupied_beds - h.reserved_beds)
    assert h.divert_active is True
    assert t6.hospital_id == hosp_id


def test_live_session_fastapi_endpoints() -> None:
    client = TestClient(app)

    res_load = client.post(
        "/api/sim/load",
        json={"scenario_id": "flood_hospital_surge", "mode": "MODE_B", "seed": 101},
    )
    assert res_load.status_code == 200
    assert res_load.json()["tick_count"] == 0

    res_step = client.post("/api/sim/step", json={"ticks": 3})
    assert res_step.status_code == 200
    assert res_step.json()["tick_count"] == 3

    res_play = client.post("/api/sim/play", json={"interval_ms": 500})
    assert res_play.status_code == 200
    assert res_play.json()["playing"] is True

    res_pause = client.post("/api/sim/pause")
    assert res_pause.status_code == 200
    assert res_pause.json()["playing"] is False

    res_state = client.get("/api/sim/state")
    assert res_state.status_code == 200

    assert client.post(
        "/api/sim/chaos/block_road",
        json={"edge_id": "E1", "blocked": True},
    ).status_code == 200

    assert client.post(
        "/api/sim/chaos/set_congestion",
        json={"edge_id": "E2", "multiplier": 2.4},
    ).status_code == 200

    assert client.post(
        "/api/sim/chaos/inject_incident",
        json={
            "node_id": "N3",
            "severity": 4,
            "category": "medical_emergency",
            "required_capabilities": {"medical": 1},
            "requires_hospital_bed": True,
        },
    ).status_code == 200

    assert client.post(
        "/api/sim/chaos/escalate_severity",
        json={"incident_id": "inc-flood-01", "new_severity": 4},
    ).status_code == 200

    assert client.post(
        "/api/sim/chaos/agent_down",
        json={"agent_id": "pol-01", "restore": False},
    ).status_code == 200

    assert client.post(
        "/api/sim/chaos/hospital_capacity_update",
        json={"hospital_id": "hosp-city-gen", "added_occupied_beds": 2, "divert_active": True},
    ).status_code == 200
