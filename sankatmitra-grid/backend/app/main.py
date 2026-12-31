"""FastAPI server for SankatMitra Grid.

Provides REST endpoints for scenarios and Mode A vs Mode B comparison,
plus real-time WebSocket (/ws/sim) and Server-Sent Events (/api/sim/stream) streams.
No LLM calls exist anywhere in the simulation core.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator, Dict, List, Literal, Optional

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from sim.session import SimulationSessionManager

from .models import ComparisonResult, ScenarioDefinition, SimMode
from .scenarios import list_scenario_ids, load_scenario
from .simulator import SankatMitraSimulator, compare_modes

session_manager = SimulationSessionManager()

app = FastAPI(
    title="SankatMitra Grid API",
    version="0.1.0",
    description="Deterministic Multi-Agent Emergency Response Optimization System (GITACVPS003)",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://localhost:5174",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:5174",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "service": "sankatmitra-grid", "llm_enabled": False}


@app.get("/api/scenarios", response_model=List[str])
def get_scenarios() -> List[str]:
    return list_scenario_ids()


@app.get("/api/scenarios/{scenario_id}", response_model=ScenarioDefinition)
def get_scenario(scenario_id: str) -> ScenarioDefinition:
    try:
        return load_scenario(scenario_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/compare", response_model=ComparisonResult)
def run_comparison(
    scenario_id: str = Query(..., min_length=1),
    seed: Optional[int] = Query(default=None),
    include_traces: bool = Query(default=True),
) -> ComparisonResult:
    try:
        scenario = load_scenario(scenario_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return compare_modes(scenario, seed=seed, include_traces=include_traces, include_snapshots=True)


@app.get("/api/sim/stream")
async def stream_simulation_sse(
    scenario_id: str = Query(..., min_length=1),
    mode: SimMode = Query(default=SimMode.MODE_B),
    seed: Optional[int] = Query(default=None),
    step_interval_ms: int = Query(default=120, ge=0, le=2000),
    sample_every: int = Query(default=3, ge=1, le=50),
) -> StreamingResponse:
    try:
        scenario = load_scenario(scenario_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    async def event_generator() -> AsyncIterator[str]:
        sim = SankatMitraSimulator(scenario, mode=mode, seed=seed)
        step_idx = 0
        for snap in sim.iter_steps():
            step_idx += 1
            if step_idx == 1 or step_idx % sample_every == 0 or snap.recent_traces:
                payload = json.dumps(snap.model_dump(mode="json"))
                yield f"event: snapshot\ndata: {payload}\n\n"
                if step_interval_ms > 0:
                    await asyncio.sleep(step_interval_ms / 1000.0)
        metrics = sim.telemetry.build_metrics(list(sim.incidents.values()), list(sim.agents.values()))
        yield f"event: metrics\ndata: {json.dumps(metrics.model_dump(mode='json'))}\n\n"
        yield "event: done\ndata: {}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@app.websocket("/ws/sim")
async def stream_simulation_ws(
    websocket: WebSocket,
    scenario_id: str = Query(..., min_length=1),
    mode: SimMode = Query(default=SimMode.MODE_B),
    seed: Optional[int] = Query(default=None),
    step_interval_ms: int = Query(default=120, ge=0, le=2000),
    sample_every: int = Query(default=3, ge=1, le=50),
) -> None:
    await websocket.accept()
    try:
        scenario = load_scenario(scenario_id)
    except FileNotFoundError as exc:
        await websocket.send_json({"type": "error", "detail": str(exc)})
        await websocket.close(code=1008)
        return

    sim = SankatMitraSimulator(scenario, mode=mode, seed=seed)
    try:
        step_idx = 0
        for snap in sim.iter_steps():
            step_idx += 1
            if step_idx == 1 or step_idx % sample_every == 0 or snap.recent_traces:
                await websocket.send_json({"type": "snapshot", "data": snap.model_dump(mode="json")})
                if step_interval_ms > 0:
                    await asyncio.sleep(step_interval_ms / 1000.0)
        metrics = sim.telemetry.build_metrics(list(sim.incidents.values()), list(sim.agents.values()))
        await websocket.send_json({"type": "metrics", "data": metrics.model_dump(mode="json")})
        await websocket.send_json({"type": "done"})
    except WebSocketDisconnect:
        return


# ---------------------------------------------------------------------------
# Live Tick-Based Session & ChaosInjector Control Endpoints (No Hard Reset)
# ---------------------------------------------------------------------------

class LoadScenarioRequest(BaseModel):
    scenario_id: str = Field(..., min_length=1)
    mode: SimMode = SimMode.MODE_B
    seed: Optional[int] = None


class StepRequest(BaseModel):
    ticks: int = Field(default=1, ge=1, le=200)


class PlayRequest(BaseModel):
    interval_ms: int = Field(default=250, ge=20, le=5000)


class InjectIncidentRequest(BaseModel):
    node_id: str = Field(..., min_length=1)
    severity: Literal[1, 2, 3, 4]
    category: str = Field(..., min_length=1)
    required_capabilities: Dict[str, int]
    incident_id: Optional[str] = None
    requires_hospital_bed: bool = False
    patient_count: int = Field(default=0, ge=0)
    sla_deadline_s: float = Field(default=150.0, gt=0.0)
    service_duration_s: float = Field(default=20.0, ge=0.0)
    description: str = ""


class BlockRoadRequest(BaseModel):
    edge_id: str = Field(..., min_length=1)
    blocked: bool = True
    blocked_until_s: Optional[float] = Field(default=None, ge=0.0)
    description: str = ""


class SetCongestionRequest(BaseModel):
    edge_id: str = Field(..., min_length=1)
    multiplier: float = Field(..., ge=1.0)
    description: str = ""


class AgentDownRequest(BaseModel):
    agent_id: str = Field(..., min_length=1)
    restore: bool = False
    description: str = ""


class EscalateSeverityRequest(BaseModel):
    incident_id: str = Field(..., min_length=1)
    new_severity: Literal[1, 2, 3, 4]
    sla_reduction_s: float = Field(default=0.0, ge=0.0)
    description: str = ""


class HospitalCapacityUpdateRequest(BaseModel):
    hospital_id: str = Field(..., min_length=1)
    occupied_beds: Optional[int] = Field(default=None, ge=0)
    added_occupied_beds: int = 0
    total_beds: Optional[int] = Field(default=None, ge=0)
    divert_active: Optional[bool] = None
    description: str = ""


def _require_chaos() -> Any:
    try:
        return session_manager.require_world()
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/demo/load")
async def load_demo_90s(
    mode: SimMode = Query(default=SimMode.MODE_B),
    seed: Optional[int] = Query(default=42),
) -> Dict[str, Any]:
    """Load the deterministic 90-second scripted hackathon demo scenario."""
    try:
        scenario = load_scenario("demo_90s")
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await session_manager.load(scenario, mode=mode, seed=seed)
    return session_manager.state_payload()


@app.post("/api/sim/load")
async def load_sim_scenario(req: LoadScenarioRequest) -> Dict[str, Any]:
    try:
        scenario = load_scenario(req.scenario_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await session_manager.load(scenario, mode=req.mode, seed=req.seed)
    return session_manager.state_payload()


@app.post("/api/sim/step")
async def step_sim(req: StepRequest = StepRequest()) -> Dict[str, Any]:
    _require_chaos()
    await session_manager.step(ticks=req.ticks)
    return session_manager.state_payload()


@app.post("/api/sim/play")
async def play_sim(req: PlayRequest = PlayRequest()) -> Dict[str, Any]:
    _require_chaos()
    await session_manager.play(interval_ms=req.interval_ms)
    return {"playing": session_manager.playing, "interval_ms": session_manager.interval_ms}


@app.post("/api/sim/pause")
async def pause_sim() -> Dict[str, Any]:
    await session_manager.pause()
    return {"playing": session_manager.playing}


@app.get("/api/sim/state")
def get_sim_state() -> Dict[str, Any]:
    _require_chaos()
    return session_manager.state_payload()


@app.post("/api/sim/chaos/inject_incident")
async def chaos_inject_incident(req: InjectIncidentRequest) -> Dict[str, Any]:
    _require_chaos()
    kwargs = req.model_dump()
    try:
        trace = session_manager.apply_chaos_both(lambda c: c.inject_incident(**kwargs))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    snap = await session_manager.broadcast_chaos(trace)
    return {"trace": trace.model_dump(mode="json"), "snapshot": snap.model_dump(mode="json"), "state": session_manager.state_payload()}


@app.post("/api/sim/chaos/block_road")
async def chaos_block_road(req: BlockRoadRequest) -> Dict[str, Any]:
    _require_chaos()
    kwargs = req.model_dump()
    try:
        trace = session_manager.apply_chaos_both(lambda c: c.block_road(**kwargs))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    snap = await session_manager.broadcast_chaos(trace)
    return {"trace": trace.model_dump(mode="json"), "snapshot": snap.model_dump(mode="json"), "state": session_manager.state_payload()}


@app.post("/api/sim/chaos/set_congestion")
async def chaos_set_congestion(req: SetCongestionRequest) -> Dict[str, Any]:
    _require_chaos()
    kwargs = req.model_dump()
    try:
        trace = session_manager.apply_chaos_both(lambda c: c.set_congestion(**kwargs))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    snap = await session_manager.broadcast_chaos(trace)
    return {"trace": trace.model_dump(mode="json"), "snapshot": snap.model_dump(mode="json"), "state": session_manager.state_payload()}


@app.post("/api/sim/chaos/agent_down")
async def chaos_agent_down(req: AgentDownRequest) -> Dict[str, Any]:
    _require_chaos()
    kwargs = req.model_dump()
    try:
        trace = session_manager.apply_chaos_both(lambda c: c.agent_down(**kwargs))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    snap = await session_manager.broadcast_chaos(trace)
    return {"trace": trace.model_dump(mode="json"), "snapshot": snap.model_dump(mode="json"), "state": session_manager.state_payload()}


@app.post("/api/sim/chaos/escalate_severity")
async def chaos_escalate_severity(req: EscalateSeverityRequest) -> Dict[str, Any]:
    _require_chaos()
    kwargs = req.model_dump()
    try:
        trace = session_manager.apply_chaos_both(lambda c: c.escalate_severity(**kwargs))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    snap = await session_manager.broadcast_chaos(trace)
    return {"trace": trace.model_dump(mode="json"), "snapshot": snap.model_dump(mode="json"), "state": session_manager.state_payload()}


@app.post("/api/sim/chaos/hospital_capacity_update")
async def chaos_hospital_capacity_update(req: HospitalCapacityUpdateRequest) -> Dict[str, Any]:
    _require_chaos()
    kwargs = req.model_dump()
    try:
        trace = session_manager.apply_chaos_both(lambda c: c.hospital_capacity_update(**kwargs))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    snap = await session_manager.broadcast_chaos(trace)
    return {"trace": trace.model_dump(mode="json"), "snapshot": snap.model_dump(mode="json"), "state": session_manager.state_payload()}


@app.get("/api/sim/live/stream")
async def stream_live_session_sse() -> StreamingResponse:
    _require_chaos()
    queue = session_manager.subscribe()

    async def event_gen() -> AsyncIterator[str]:
        try:
            initial = json.dumps(session_manager.state_payload())
            yield f"event: state\ndata: {initial}\n\n"
            while True:
                msg = await queue.get()
                ev_type = msg.get("type", "snapshot")
                yield f"event: {ev_type}\ndata: {json.dumps(msg)}\n\n"
        except asyncio.CancelledError:
            return
        finally:
            session_manager.unsubscribe(queue)

    return StreamingResponse(event_gen(), media_type="text/event-stream")


@app.websocket("/ws/sim/live")
async def stream_live_session_ws(websocket: WebSocket) -> None:
    await websocket.accept()
    if session_manager.world is None:
        await websocket.send_json({"type": "error", "detail": "No scenario loaded. Call POST /api/sim/load first."})
        await websocket.close(code=1008)
        return
    queue = session_manager.subscribe()
    try:
        await websocket.send_json({"type": "state", "data": session_manager.state_payload()})
        while True:
            msg = await queue.get()
            await websocket.send_json(msg)
    except WebSocketDisconnect:
        return
    finally:
        session_manager.unsubscribe(queue)
