"""Top-level FastAPI entrypoint for SankatMitra Grid (`uvicorn main:app`).

Re-exports the primary FastAPI `app` from `app.main` (covering live simulation,
ChaosInjector, Mode A `baseline_nearest`, Mode B `multi_agent_coordinator`,
90s scripted demo, WebSocket `/ws/sim` & `/ws/sim/live`, and SSE
`/api/sim/stream` & `/api/sim/live/stream`) and adds explicit REST endpoints
for `routing.planner.RiskAwareRoutePlanner` and `metrics.evaluator.BenchmarkEvaluator`.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Optional

from fastapi import HTTPException
from pydantic import BaseModel, Field

from app.main import app, session_manager
from app.models import AgentType
from app.scenarios import load_scenario
from metrics.evaluator import BenchmarkEvaluator
from routing.planner import RiskAwareRoutePlanner


class RoutePlanRequest(BaseModel):
    source_node: str = Field(..., min_length=1)
    target_node: str = Field(..., min_length=1)
    agent_type: AgentType = AgentType.AMBULANCE
    speed_factor: float = Field(default=1.0, gt=0.0)
    risk_aware: bool = True
    scenario_id: Optional[str] = None
    hazard_penalties: Optional[Dict[str, float]] = None


class EvaluateRequest(BaseModel):
    scenario_id: str = Field(..., min_length=1)
    seed: Optional[int] = None


class SwitchModeRequest(BaseModel):
    mode: str = Field(..., pattern="^(MODE_A|MODE_B|SIDE_BY_SIDE)$")
    reload_scenario: bool = True


_active_view_mode: str = "MODE_B"


@app.post("/api/sim/reset")
async def reset_sim_scenario(
    scenario_id: Optional[str] = None,
    seed: Optional[int] = None,
) -> Dict[str, Any]:
    """Reset the active simulation session cleanly from the scenario seed."""
    if scenario_id is None:
        if session_manager.world is None:
            raise HTTPException(status_code=400, detail="No scenario loaded. Provide scenario_id.")
        scenario_id = session_manager.world.scenario.scenario_id
        if seed is None:
            seed = session_manager.world.seed
    try:
        scenario = load_scenario(scenario_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    mode_enum = session_manager.world.mode if session_manager.world is not None else AgentType and None
    from app.models import SimMode as _SimMode
    target_mode = mode_enum if isinstance(mode_enum, _SimMode) else _SimMode.MODE_B
    await session_manager.load(scenario, mode=target_mode, seed=seed)
    return session_manager.state_payload()


@app.post("/api/sim/mode")
async def switch_sim_mode(req: SwitchModeRequest) -> Dict[str, Any]:
    """Switch active mode between MODE_A, MODE_B, and SIDE_BY_SIDE."""
    global _active_view_mode
    from app.models import SimMode as _SimMode

    _active_view_mode = req.mode
    if session_manager.world is not None and req.reload_scenario and req.mode in ("MODE_A", "MODE_B"):
        sc = session_manager.world.scenario
        seed = session_manager.world.seed
        await session_manager.load(sc, mode=_SimMode(req.mode), seed=seed)
    return {
        "view_mode": _active_view_mode,
        "loaded": session_manager.world is not None,
        "state": session_manager.state_payload() if session_manager.world is not None else None,
    }


@app.get("/api/sim/traces")
def get_decision_traces(limit: int = 200) -> Dict[str, Any]:
    """Fetch decision traces from the active simulation session."""
    if session_manager.world is None:
        raise HTTPException(status_code=409, detail="No scenario loaded. Call POST /api/sim/load first.")
    traces = session_manager.world.telemetry.traces
    sliced = traces[-max(1, limit):] if limit > 0 else traces
    return {
        "run_id": session_manager.world.run_id,
        "mode": session_manager.world.mode.value,
        "total_traces": len(traces),
        "traces": [t.model_dump(mode="json") for t in sliced],
    }


@app.get("/api/sim/metrics")
def get_benchmark_metrics() -> Dict[str, Any]:
    """Read live benchmark metrics from the active simulation session."""
    if session_manager.world is None:
        raise HTTPException(status_code=409, detail="No scenario loaded. Call POST /api/sim/load first.")
    return {
        "view_mode": _active_view_mode,
        "metrics": session_manager.metrics().model_dump(mode="json"),
    }


@app.get("/api/solvers")
def list_solvers() -> Dict[str, Any]:
    """List available deterministic allocation solvers."""
    return {
        "solvers": [
            {
                "mode": "MODE_A",
                "name": "baseline_nearest",
                "module": "solvers.baseline_nearest.BaselineNearestSolver",
                "description": "Capability-filtered nearest-agent FIFO baseline (no preemption or global conflict resolution).",
            },
            {
                "mode": "MODE_B",
                "name": "multi_agent_coordinator",
                "module": "solvers.multi_agent_coordinator.MultiAgentCoordinator",
                "description": "Sealed-bid multi-agent auction/consensus with explicit contention priority and incremental re-planning.",
            },
        ]
    }


@app.post("/api/routing/plan")
def plan_route(req: RoutePlanRequest) -> Dict[str, Any]:
    """Compute a live shortest/risk-aware path using RiskAwareRoutePlanner (NetworkX)."""
    if req.scenario_id is not None:
        try:
            scenario = load_scenario(req.scenario_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        planner = RiskAwareRoutePlanner(
            scenario.nodes,
            scenario.edges,
            drone_cruise_speed_mps=scenario.drone_cruise_speed_mps,
            hazard_penalties=req.hazard_penalties,
        )
    elif session_manager.world is not None:
        world = session_manager.world
        planner = RiskAwareRoutePlanner(
            list(world.routing.nodes.values()),
            list(world.routing.edges.values()),
            drone_cruise_speed_mps=world.routing.drone_cruise_speed_mps,
            hazard_penalties=req.hazard_penalties,
        )
    else:
        raise HTTPException(
            status_code=400,
            detail="Provide `scenario_id` or call POST /api/sim/load first.",
        )

    res = planner.plan_path(
        source=req.source_node,
        target=req.target_node,
        agent_type=req.agent_type,
        speed_factor=req.speed_factor,
        risk_aware=req.risk_aware,
    )
    return {
        "path": res.path,
        "travel_time_s": res.travel_time_s if math.isfinite(res.travel_time_s) else None,
        "risk_cost": res.risk_cost if math.isfinite(res.risk_cost) else None,
        "distance_m": res.distance_m if math.isfinite(res.distance_m) else None,
        "strategy": res.strategy,
        "fallback_used": res.fallback_used,
        "reason": res.reason,
    }


@app.post("/api/evaluate")
def evaluate_benchmark(req: EvaluateRequest) -> Dict[str, Any]:
    """Run BenchmarkEvaluator comparing Mode A (baseline_nearest) vs Mode B (multi_agent_coordinator)."""
    try:
        scenario = load_scenario(req.scenario_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    report = BenchmarkEvaluator().evaluate_scenario(scenario, seed=req.seed)
    return report.to_dict()


__all__ = ["app"]
