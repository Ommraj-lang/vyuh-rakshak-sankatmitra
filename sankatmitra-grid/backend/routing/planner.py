"""NetworkX risk-aware live route planner for SankatMitra.

Features:
- Computes shortest or risk-aware paths using live edge weights:
  `live_weight = (distance_m / base_speed_mps) * congestion_multiplier * hazard_penalty`
  while strictly excluding blocked edges.
- Supports drone airspace routing (Euclidean distance / cruise speed),
  unaffected by road blocks, congestion, or ground hazards.
- Re-routes in-transit agents WITHOUT teleporting or discarding elapsed progress
  (evaluates continuing to the next node vs backtracking to the previous node
  preserving exact fractional edge progress).
- Provides explicit fallback handling when a destination is temporarily
  disconnected: `reroute` (relaxed hazard weight) -> `hold` -> `escalate` trace.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Literal, Optional, Tuple

import networkx as nx

from app.models import (
    Agent,
    AgentType,
    DecisionTrace,
    EventType,
    GraphNode,
    ReasonCode,
    RoadEdge,
)
from app.telemetry import TelemetryRecorder


RouteStrategy = Literal["direct", "airspace", "reroute", "hold", "escalate"]


@dataclass(frozen=True)
class RouteResult:
    path: Optional[List[str]]
    travel_time_s: float
    risk_cost: float
    distance_m: float
    strategy: RouteStrategy
    fallback_used: bool
    preserved_progress_ratio: float = 0.0
    reason: str = ""


class RiskAwareRoutePlanner:
    """Live NetworkX route planner with hazard penalties, progress-preserving reroutes, and fallbacks."""

    def __init__(
        self,
        nodes: List[GraphNode],
        edges: List[RoadEdge],
        drone_cruise_speed_mps: float = 22.0,
        hazard_penalties: Optional[Dict[str, float]] = None,
    ) -> None:
        self.nodes: Dict[str, GraphNode] = {n.node_id: n for n in sorted(nodes, key=lambda x: x.node_id)}
        self.edges: Dict[str, RoadEdge] = {e.edge_id: e for e in sorted(edges, key=lambda x: x.edge_id)}
        self.drone_cruise_speed_mps = drone_cruise_speed_mps
        self.hazard_penalties: Dict[str, float] = {
            e_id: max(1.0, float(hazard_penalties.get(e_id, 1.0))) if hazard_penalties else 1.0
            for e_id in self.edges
        }
        self.graph: nx.DiGraph = nx.DiGraph()
        self._rebuild()

    def _rebuild(self) -> None:
        self.graph.clear()
        for node_id in sorted(self.nodes.keys()):
            n = self.nodes[node_id]
            self.graph.add_node(node_id, x=n.x, y=n.y)
        for edge_id in sorted(self.edges.keys()):
            self.sync_edge(edge_id)

    def set_edge_hazard(self, edge_id: str, hazard_penalty: float) -> None:
        """Set hazard multiplier (>= 1.0) on an edge and refresh live NetworkX weight."""
        if edge_id not in self.edges:
            raise ValueError(f"Unknown edge_id '{edge_id}'")
        self.hazard_penalties[edge_id] = max(1.0, round(hazard_penalty, 4))
        self.sync_edge(edge_id)

    def set_edge_blocked(self, edge_id: str, blocked: bool) -> None:
        if edge_id not in self.edges:
            raise ValueError(f"Unknown edge_id '{edge_id}'")
        self.edges[edge_id].blocked = blocked
        self.sync_edge(edge_id)

    def set_edge_congestion(self, edge_id: str, congestion_multiplier: float) -> None:
        if edge_id not in self.edges:
            raise ValueError(f"Unknown edge_id '{edge_id}'")
        self.edges[edge_id].congestion_multiplier = max(1.0, round(congestion_multiplier, 4))
        self.sync_edge(edge_id)

    def sync_edge(self, edge_id: str) -> None:
        edge = self.edges[edge_id]
        pairs = [(edge.from_node, edge.to_node)]
        if edge.bidirectional:
            pairs.append((edge.to_node, edge.from_node))

        hazard = self.hazard_penalties.get(edge_id, 1.0)
        base_time_s = edge.distance_m / edge.base_speed_mps
        time_weight = round(base_time_s * edge.congestion_multiplier, 6)
        risk_weight = round(base_time_s * edge.congestion_multiplier * hazard, 6)

        for u, v in pairs:
            if edge.blocked:
                if self.graph.has_edge(u, v):
                    self.graph.remove_edge(u, v)
            else:
                self.graph.add_edge(
                    u,
                    v,
                    edge_id=edge.edge_id,
                    base_travel_time_s=round(base_time_s, 6),
                    congestion_multiplier=edge.congestion_multiplier,
                    hazard_penalty=hazard,
                    time_weight=time_weight,
                    risk_weight=risk_weight,
                    distance_m=edge.distance_m,
                )

    def plan_path(
        self,
        source: str,
        target: str,
        agent_type: AgentType,
        speed_factor: float = 1.0,
        risk_aware: bool = True,
    ) -> RouteResult:
        """Compute shortest or risk-aware live path from `source` to `target`."""
        if source == target:
            return RouteResult(
                path=[source],
                travel_time_s=0.0,
                risk_cost=0.0,
                distance_m=0.0,
                strategy="airspace" if agent_type == AgentType.DRONE else "direct",
                fallback_used=False,
                reason="already_at_target",
            )

        if source not in self.nodes or target not in self.nodes:
            return RouteResult(
                path=None,
                travel_time_s=float("inf"),
                risk_cost=float("inf"),
                distance_m=float("inf"),
                strategy="escalate",
                fallback_used=True,
                reason="unknown_node",
            )

        if agent_type == AgentType.DRONE:
            n1, n2 = self.nodes[source], self.nodes[target]
            dist_m = max(1.0, math.hypot(n2.x - n1.x, n2.y - n1.y) * 10.0)
            speed = max(1.0, self.drone_cruise_speed_mps * speed_factor)
            eta = round(dist_m / speed, 6)
            return RouteResult(
                path=[source, target],
                travel_time_s=eta,
                risk_cost=eta,
                distance_m=round(dist_m, 3),
                strategy="airspace",
                fallback_used=False,
                reason="airspace_direct",
            )

        weight_key = "risk_weight" if risk_aware else "time_weight"
        try:
            path = nx.shortest_path(self.graph, source=source, target=target, weight=weight_key)
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return RouteResult(
                path=None,
                travel_time_s=float("inf"),
                risk_cost=float("inf"),
                distance_m=float("inf"),
                strategy="hold",
                fallback_used=True,
                reason="disconnected_graph",
            )

        travel_time = 0.0
        risk_cost = 0.0
        distance_m = 0.0
        for u, v in zip(path[:-1], path[1:]):
            data = self.graph.get_edge_data(u, v)
            travel_time += float(data["time_weight"])
            risk_cost += float(data["risk_weight"])
            distance_m += float(data["distance_m"])

        sf = max(0.1, speed_factor)
        return RouteResult(
            path=path,
            travel_time_s=round(travel_time / sf, 6),
            risk_cost=round(risk_cost / sf, 6),
            distance_m=round(distance_m, 3),
            strategy="direct" if risk_aware else "reroute",
            fallback_used=False,
            reason="risk_aware_shortest" if risk_aware else "time_shortest",
        )

    def reroute_in_transit(
        self,
        *,
        agent: Agent,
        target_node: str,
        edge_progress_0_to_1: float = 0.0,
        current_edge_id: Optional[str] = None,
        telemetry: Optional[TelemetryRecorder] = None,
        sim_time_s: float = 0.0,
        escalate_on_disconnect: bool = False,
        hold_count: int = 0,
    ) -> Tuple[RouteResult, Optional[DecisionTrace]]:
        """Re-route an in-transit agent WITHOUT teleporting or losing elapsed progress.

        - If `current_edge_id` is supplied and `0 < edge_progress_0_to_1 < 1`, compares:
          1. Completing the forward portion of the current edge (`1 - progress`) and routing onward.
          2. Backtracking the elapsed portion (`progress`) to the previous node and routing onward.
          The agent is never snapped/teleported to the destination or start node.
        - If the graph is temporarily disconnected, applies fallback:
          `reroute` (time-only, ignoring hazard penalties) -> `hold` -> `escalate` trace.
        """
        progress = max(0.0, min(1.0, edge_progress_0_to_1))

        # Drone airspace is unaffected by ground edge blocks
        if agent.agent_type == AgentType.DRONE:
            res = self.plan_path(agent.current_node, target_node, AgentType.DRONE, agent.speed_factor)
            remaining = round(res.travel_time_s * (1.0 - progress), 6)
            out = RouteResult(
                path=res.path,
                travel_time_s=remaining,
                risk_cost=remaining,
                distance_m=round(res.distance_m * (1.0 - progress), 3),
                strategy="airspace",
                fallback_used=False,
                preserved_progress_ratio=progress,
                reason="drone_airspace_unaffected",
            )
            return out, None

        candidates: List[Tuple[float, float, RouteResult]] = []

        # Case 1: Agent is mid-edge on a known ground edge
        if current_edge_id and current_edge_id in self.edges and 0.0 < progress < 1.0:
            edge = self.edges[current_edge_id]
            base_seg_s = (edge.distance_m / edge.base_speed_mps) * edge.congestion_multiplier / max(0.1, agent.speed_factor)
            hazard = self.hazard_penalties.get(current_edge_id, 1.0)

            # Determine forward/backward endpoints relative to agent.current_node
            back_node = agent.current_node if agent.current_node in (edge.from_node, edge.to_node) else edge.from_node
            fwd_node = edge.to_node if back_node == edge.from_node else edge.from_node

            # Option A: continue forward to fwd_node (only if edge is not blocked ahead)
            if not edge.blocked:
                rem_fwd_s = base_seg_s * (1.0 - progress)
                tail = self.plan_path(fwd_node, target_node, agent.agent_type, agent.speed_factor, risk_aware=True)
                if tail.path is not None and math.isfinite(tail.travel_time_s):
                    path = [back_node] + tail.path
                    total_t = round(rem_fwd_s + tail.travel_time_s, 6)
                    total_r = round(rem_fwd_s * hazard + tail.risk_cost, 6)
                    total_d = round(edge.distance_m * (1.0 - progress) + tail.distance_m, 3)
                    candidates.append(
                        (
                            total_r,
                            total_t,
                            RouteResult(
                                path=path,
                                travel_time_s=total_t,
                                risk_cost=total_r,
                                distance_m=total_d,
                                strategy="reroute",
                                fallback_used=False,
                                preserved_progress_ratio=progress,
                                reason="continue_forward_preserving_progress",
                            ),
                        )
                    )

            # Option B: backtrack elapsed distance back to back_node and route around
            rem_back_s = base_seg_s * progress
            alt = self.plan_path(back_node, target_node, agent.agent_type, agent.speed_factor, risk_aware=True)
            if alt.path is not None and math.isfinite(alt.travel_time_s):
                total_t = round(rem_back_s + alt.travel_time_s, 6)
                total_r = round(rem_back_s * hazard + alt.risk_cost, 6)
                total_d = round(edge.distance_m * progress + alt.distance_m, 3)
                candidates.append(
                    (
                        total_r,
                        total_t,
                        RouteResult(
                            path=alt.path,
                            travel_time_s=total_t,
                            risk_cost=total_r,
                            distance_m=total_d,
                            strategy="reroute",
                            fallback_used=True,
                            preserved_progress_ratio=progress,
                            reason="backtrack_and_reroute_preserving_progress",
                        ),
                    )
                )
        else:
            # Case 2: At node boundary (no mid-edge backtrack needed)
            res = self.plan_path(agent.current_node, target_node, agent.agent_type, agent.speed_factor, risk_aware=True)
            if res.path is not None and math.isfinite(res.travel_time_s):
                candidates.append(
                    (
                        res.risk_cost,
                        res.travel_time_s,
                        RouteResult(
                            path=res.path,
                            travel_time_s=res.travel_time_s,
                            risk_cost=res.risk_cost,
                            distance_m=res.distance_m,
                            strategy="reroute",
                            fallback_used=False,
                            preserved_progress_ratio=progress,
                            reason="node_boundary_reroute",
                        ),
                    )
                )

        if candidates:
            candidates.sort(key=lambda item: (item[0], item[1]))
            best = candidates[0][2]
            trace = None
            if telemetry is not None:
                trace = telemetry.log(
                    sim_time_s=sim_time_s,
                    event_type=EventType.REASSIGNMENT,
                    reason_code=ReasonCode.EDGE_BLOCK_REROUTE,
                    incident_id=agent.assigned_incident_id,
                    agent_id=agent.agent_id,
                    eta_before_s=agent.route_remaining_s,
                    eta_after_s=best.travel_time_s,
                    details={
                        "strategy": best.strategy,
                        "reason": best.reason,
                        "preserved_progress_ratio": best.preserved_progress_ratio,
                        "risk_cost": best.risk_cost,
                    },
                )
            return best, trace

        # Fallback 1: relax hazard penalties (shortest unblocked path)
        relaxed = self.plan_path(agent.current_node, target_node, agent.agent_type, agent.speed_factor, risk_aware=False)
        if relaxed.path is not None and math.isfinite(relaxed.travel_time_s):
            res = RouteResult(
                path=relaxed.path,
                travel_time_s=relaxed.travel_time_s,
                risk_cost=relaxed.risk_cost,
                distance_m=relaxed.distance_m,
                strategy="reroute",
                fallback_used=True,
                preserved_progress_ratio=progress,
                reason="relaxed_hazard_fallback_reroute",
            )
            trace = None
            if telemetry is not None:
                trace = telemetry.log(
                    sim_time_s=sim_time_s,
                    event_type=EventType.REASSIGNMENT,
                    reason_code=ReasonCode.EDGE_BLOCK_REROUTE,
                    incident_id=agent.assigned_incident_id,
                    agent_id=agent.agent_id,
                    eta_before_s=agent.route_remaining_s,
                    eta_after_s=res.travel_time_s,
                    details={"strategy": "reroute", "reason": res.reason},
                )
            return res, trace

        # Fallback 2: temporarily disconnected -> HOLD or ESCALATE
        should_escalate = escalate_on_disconnect or hold_count >= 2
        strategy: RouteStrategy = "escalate" if should_escalate else "hold"
        fallback_res = RouteResult(
            path=[],
            travel_time_s=float("inf"),
            risk_cost=float("inf"),
            distance_m=0.0,
            strategy=strategy,
            fallback_used=True,
            preserved_progress_ratio=progress,
            reason="temporarily_disconnected_escalate" if should_escalate else "temporarily_disconnected_hold",
        )
        trace = None
        if telemetry is not None:
            trace = telemetry.log(
                sim_time_s=sim_time_s,
                event_type=EventType.MISSION_FAILED if should_escalate else EventType.REASSIGNMENT,
                reason_code=ReasonCode.EDGE_BLOCK_REASSIGN if should_escalate else ReasonCode.MISSION_PRESERVED,
                incident_id=agent.assigned_incident_id,
                agent_id=agent.agent_id,
                eta_before_s=agent.route_remaining_s,
                details={
                    "strategy": strategy,
                    "reason": fallback_res.reason,
                    "hold_count": hold_count,
                    "preserved_progress_ratio": progress,
                },
            )
        return fallback_res, trace
