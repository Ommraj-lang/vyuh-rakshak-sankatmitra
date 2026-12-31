"""Live dual-world simulation session manager for Mode A, Mode B, and Side-by-Side sync.

Maintains both the primary active `world` and a lockstep `partner_world`
running the opposite mode on a deep-cloned identical scenario and seed.
Every load, step, play tick, and ChaosInjector mutation updates both worlds
incrementally so Side-by-Side panels NEVER drift or freeze.
"""

from __future__ import annotations

import asyncio
import copy
from typing import Any, Callable, Dict, List, Optional

from app.models import (
    BenchmarkMetrics,
    DecisionTrace,
    ScenarioDefinition,
    SimMode,
    SimulationSnapshot,
)

from .chaos import ChaosInjector
from .world_state import EmergencyWorldState


class SimulationSessionManager:
    """Manages lockstep Mode A + Mode B live sessions for FastAPI endpoints."""

    def __init__(self) -> None:
        self.world: Optional[EmergencyWorldState] = None
        self.chaos: Optional[ChaosInjector] = None
        self.mode_a_world: Optional[EmergencyWorldState] = None
        self.mode_a_chaos: Optional[ChaosInjector] = None
        self.mode_b_world: Optional[EmergencyWorldState] = None
        self.mode_b_chaos: Optional[ChaosInjector] = None
        self.playing: bool = False
        self.interval_ms: int = 250
        self._play_task: Optional[asyncio.Task[None]] = None
        self._subscribers: List[asyncio.Queue[Dict[str, Any]]] = []

    def require_world(self) -> tuple[EmergencyWorldState, ChaosInjector]:
        if self.world is None or self.chaos is None:
            raise RuntimeError("No scenario loaded. Call POST /api/sim/load first.")
        return self.world, self.chaos

    async def load(
        self,
        scenario: ScenarioDefinition,
        mode: SimMode = SimMode.MODE_B,
        seed: Optional[int] = None,
    ) -> SimulationSnapshot:
        await self.pause()
        self.mode_a_world = EmergencyWorldState(copy.deepcopy(scenario), mode=SimMode.MODE_A, seed=seed)
        self.mode_a_chaos = ChaosInjector(self.mode_a_world)
        self.mode_b_world = EmergencyWorldState(copy.deepcopy(scenario), mode=SimMode.MODE_B, seed=seed)
        self.mode_b_chaos = ChaosInjector(self.mode_b_world)

        if mode == SimMode.MODE_A:
            self.world, self.chaos = self.mode_a_world, self.mode_a_chaos
        else:
            self.world, self.chaos = self.mode_b_world, self.mode_b_chaos

        payload = self.state_payload()
        await self._broadcast({"type": "state", "data": payload})
        return self.world.snapshot()

    async def step(self, ticks: int = 1) -> SimulationSnapshot:
        world, _ = self.require_world()
        assert self.mode_a_world is not None and self.mode_a_chaos is not None
        assert self.mode_b_world is not None and self.mode_b_chaos is not None

        for _ in range(max(1, ticks)):
            if self.mode_a_world.is_done() and self.mode_b_world.is_done():
                break
            if not self.mode_a_world.is_done():
                self.mode_a_world.step(chaos=self.mode_a_chaos)
            if not self.mode_b_world.is_done():
                self.mode_b_world.step(chaos=self.mode_b_chaos)
            snap = world.snapshot(recent_traces=world.telemetry.traces[-25:])
            await self._broadcast(
                {
                    "type": "snapshot",
                    "data": snap.model_dump(mode="json"),
                    "metrics": world.metrics().model_dump(mode="json"),
                    "mode_a_snapshot": self.mode_a_world.snapshot(
                        recent_traces=self.mode_a_world.telemetry.traces[-25:]
                    ).model_dump(mode="json"),
                    "mode_b_snapshot": self.mode_b_world.snapshot(
                        recent_traces=self.mode_b_world.telemetry.traces[-25:]
                    ).model_dump(mode="json"),
                    "mode_a_metrics": self.mode_a_world.metrics().model_dump(mode="json"),
                    "mode_b_metrics": self.mode_b_world.metrics().model_dump(mode="json"),
                }
            )
        if self.mode_a_world.is_done() and self.mode_b_world.is_done() and self.playing:
            self.playing = False
        return world.snapshot()

    async def play(self, interval_ms: int = 250) -> None:
        self.require_world()
        self.interval_ms = max(20, min(5000, interval_ms))
        if self.playing and self._play_task is not None and not self._play_task.done():
            return
        self.playing = True
        self._play_task = asyncio.create_task(self._run_loop())

    async def pause(self) -> None:
        self.playing = False
        if self._play_task is not None and not self._play_task.done():
            self._play_task.cancel()
            try:
                await self._play_task
            except asyncio.CancelledError:
                pass
        self._play_task = None

    async def _run_loop(self) -> None:
        try:
            while self.playing and self.world is not None:
                a_done = self.mode_a_world.is_done() if self.mode_a_world else True
                b_done = self.mode_b_world.is_done() if self.mode_b_world else True
                if a_done and b_done:
                    break
                await self.step(ticks=1)
                await asyncio.sleep(self.interval_ms / 1000.0)
        except asyncio.CancelledError:
            return
        finally:
            self.playing = False

    def apply_chaos_both(
        self,
        fn: Callable[[ChaosInjector], DecisionTrace],
    ) -> DecisionTrace:
        """Apply a ChaosInjector operation identically to BOTH Mode A and Mode B worlds."""
        world, primary_chaos = self.require_world()
        trace_primary = fn(primary_chaos)
        other_chaos = self.mode_a_chaos if primary_chaos is self.mode_b_chaos else self.mode_b_chaos
        if other_chaos is not None:
            try:
                fn(other_chaos)
            except ValueError:
                # If the partner world already resolved/diverged on that entity, skip cleanly
                pass
        return trace_primary

    async def broadcast_chaos(self, trace: DecisionTrace) -> SimulationSnapshot:
        world, _ = self.require_world()
        snap = world.snapshot(recent_traces=[trace])
        payload: Dict[str, Any] = {
            "type": "chaos",
            "trace": trace.model_dump(mode="json"),
            "snapshot": snap.model_dump(mode="json"),
            "metrics": world.metrics().model_dump(mode="json"),
        }
        if self.mode_a_world is not None and self.mode_b_world is not None:
            payload["mode_a_snapshot"] = self.mode_a_world.snapshot(
                recent_traces=self.mode_a_world.telemetry.traces[-10:]
            ).model_dump(mode="json")
            payload["mode_b_snapshot"] = self.mode_b_world.snapshot(
                recent_traces=self.mode_b_world.telemetry.traces[-10:]
            ).model_dump(mode="json")
            payload["mode_a_metrics"] = self.mode_a_world.metrics().model_dump(mode="json")
            payload["mode_b_metrics"] = self.mode_b_world.metrics().model_dump(mode="json")
        await self._broadcast(payload)
        return snap

    def state_payload(self) -> Dict[str, Any]:
        world, _ = self.require_world()
        data: Dict[str, Any] = {
            "playing": self.playing,
            "interval_ms": self.interval_ms,
            "tick_count": world.tick_count,
            "done": world.is_done(),
            "snapshot": world.snapshot().model_dump(mode="json"),
            "metrics": world.metrics().model_dump(mode="json"),
        }
        if self.mode_a_world is not None and self.mode_b_world is not None:
            data["mode_a_snapshot"] = self.mode_a_world.snapshot().model_dump(mode="json")
            data["mode_b_snapshot"] = self.mode_b_world.snapshot().model_dump(mode="json")
            data["mode_a_metrics"] = self.mode_a_world.metrics().model_dump(mode="json")
            data["mode_b_metrics"] = self.mode_b_world.metrics().model_dump(mode="json")
        return data

    def metrics(self) -> BenchmarkMetrics:
        world, _ = self.require_world()
        return world.metrics()

    def subscribe(self) -> asyncio.Queue[Dict[str, Any]]:
        q: asyncio.Queue[Dict[str, Any]] = asyncio.Queue(maxsize=64)
        self._subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[Dict[str, Any]]) -> None:
        if q in self._subscribers:
            self._subscribers.remove(q)

    async def _broadcast(self, message: Dict[str, Any]) -> None:
        for q in list(self._subscribers):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(message)
            except asyncio.QueueFull:
                pass
