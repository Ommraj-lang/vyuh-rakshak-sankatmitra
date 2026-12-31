"""Verification suite covering SPEC.md & AGENTS.md invariants."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models import AgentType, ReasonCode, SimMode
from app.scenarios import list_scenario_ids, load_scenario
from app.simulator import SankatMitraSimulator, compare_modes


SCENARIO_IDS = [
    "flood_hospital_surge",
    "industrial_fire_gridlock",
    "collapse_drone_recon",
]


def test_all_required_scenarios_exist() -> None:
    found = list_scenario_ids()
    for sid in SCENARIO_IDS:
        assert sid in found, f"Missing scenario {sid}"


@pytest.mark.parametrize("scenario_id", SCENARIO_IDS)
def test_determinism_hash_identical_across_runs(scenario_id: str) -> None:
    scenario = load_scenario(scenario_id)
    r1 = compare_modes(scenario, seed=scenario.default_seed, include_traces=True, include_snapshots=False)
    r2 = compare_modes(scenario, seed=scenario.default_seed, include_traces=True, include_snapshots=False)

    assert r1.mode_a.determinism_sha256 == r2.mode_a.determinism_sha256
    assert r1.mode_b.determinism_sha256 == r2.mode_b.determinism_sha256


@pytest.mark.parametrize("scenario_id", SCENARIO_IDS)
def test_mode_a_and_mode_b_parity_and_audit_completeness(scenario_id: str) -> None:
    scenario = load_scenario(scenario_id)
    res = compare_modes(scenario, seed=scenario.default_seed, include_traces=True, include_snapshots=True)

    assert res.mode_a.total_incidents == res.mode_b.total_incidents
    valid_reasons = {r.value for r in ReasonCode}

    for traces in (res.mode_a_traces, res.mode_b_traces):
        assert len(traces) > 0
        for t in traces:
            assert t.reason_code.value in valid_reasons
            assert 0.0 <= t.preserved_active_missions_ratio <= 1.0
            assert t.replan_latency_ms >= 0.0
            assert t.sim_time_s >= 0.0

    # Hospital capacity invariant
    for snap in (res.mode_a_final_snapshot, res.mode_b_final_snapshot):
        assert snap is not None
        for h in snap.hospitals:
            assert h.occupied_beds + h.reserved_beds <= h.total_beds
            assert h.available_beds == max(0, h.total_beds - h.occupied_beds - h.reserved_beds)


def test_drone_ignores_blocked_road_edges() -> None:
    scenario = load_scenario("collapse_drone_recon")
    sim = SankatMitraSimulator(scenario, mode=SimMode.MODE_B, seed=303)
    # Block every ground edge
    for edge in sim.routing.edges.values():
        edge.blocked = True
        sim.routing.update_edge(edge.edge_id)

    drone = next(a for a in sim.agents.values() if a.agent_type == AgentType.DRONE)
    ground = next(a for a in sim.agents.values() if a.agent_type == AgentType.AMBULANCE)

    d_path, d_eta, _ = sim.routing.route_for_agent(drone, "N5")
    g_path, g_eta, _ = sim.routing.route_for_agent(ground, "N5")

    assert d_path is not None and d_eta < float("inf")
    assert g_path is None and g_eta == float("inf")


def test_fastapi_endpoints_no_llm() -> None:
    client = TestClient(app)
    h = client.get("/api/health")
    assert h.status_code == 200
    assert h.json()["llm_enabled"] is False

    sc_list = client.get("/api/scenarios")
    assert sc_list.status_code == 200
    assert set(SCENARIO_IDS).issubset(set(sc_list.json()))

    cmp_res = client.post("/api/compare?scenario_id=flood_hospital_surge&seed=101")
    assert cmp_res.status_code == 200
    body = cmp_res.json()
    assert body["mode_a"]["mode"] == "MODE_A"
    assert body["mode_b"]["mode"] == "MODE_B"
