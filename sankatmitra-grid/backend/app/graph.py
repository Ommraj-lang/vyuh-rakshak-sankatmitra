"""NetworkX road graph and airspace routing for SankatMitra.

Ground agents traverse the live road graph honoring `blocked` and
`congestion_multiplier`. Drone agents use Euclidean airspace distance
unaffected by road blocks or congestion.
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Tuple

import networkx as nx

from .models import Agent, AgentType, GraphNode, RoadEdge


class RoutingGraph:
    def __init__(
        self,
        nodes: List[GraphNode],
        edges: List[RoadEdge],
        drone_cruise_speed_mps: float = 22.0,
    ) -> None:
        self.nodes: Dict[str, GraphNode] = {n.node_id: n for n in sorted(nodes, key=lambda x: x.node_id)}
        self.edges: Dict[str, RoadEdge] = {e.edge_id: e for e in sorted(edges, key=lambda x: x.edge_id)}
        self.drone_cruise_speed_mps = drone_cruise_speed_mps
        self.graph: nx.DiGraph = nx.DiGraph()
        self._build()

    def _build(self) -> None:
        self.graph.clear()
        for node_id in sorted(self.nodes.keys()):
            n = self.nodes[node_id]
            self.graph.add_node(node_id, x=n.x, y=n.y)
        for edge_id in sorted(self.edges.keys()):
            e = self.edges[edge_id]
            self._sync_edge(e)

    def _sync_edge(self, e: RoadEdge) -> None:
        pairs = [(e.from_node, e.to_node)]
        if e.bidirectional:
            pairs.append((e.to_node, e.from_node))
        for u, v in pairs:
            if e.blocked:
                if self.graph.has_edge(u, v):
                    self.graph.remove_edge(u, v)
            else:
                weight = (e.distance_m / e.base_speed_mps) * e.congestion_multiplier
                self.graph.add_edge(
                    u,
                    v,
                    edge_id=e.edge_id,
                    weight=round(weight, 6),
                    distance_m=e.distance_m,
                )

    def update_edge(self, edge_id: str) -> None:
        if edge_id in self.edges:
            self._sync_edge(self.edges[edge_id])

    def route_for_agent(self, agent: Agent, target_node: str) -> Tuple[Optional[List[str]], float, float]:
        """Return (node_path, travel_time_s, distance_m). Returns (None, inf, inf) if unreachable."""
        return self.shortest_path(
            source=agent.current_node,
            target=target_node,
            agent_type=agent.agent_type,
            speed_factor=agent.speed_factor,
        )

    def shortest_path(
        self,
        source: str,
        target: str,
        agent_type: AgentType,
        speed_factor: float = 1.0,
    ) -> Tuple[Optional[List[str]], float, float]:
        if source == target:
            return [source], 0.0, 0.0

        if source not in self.nodes or target not in self.nodes:
            return None, float("inf"), float("inf")

        if agent_type == AgentType.DRONE:
            n1, n2 = self.nodes[source], self.nodes[target]
            dist = math.hypot(n2.x - n1.x, n2.y - n1.y)
            # Scale coordinate units to meters if coords are small (e.g. 0..100 grid -> *10m)
            dist_m = max(1.0, dist * 10.0)
            speed = max(1.0, self.drone_cruise_speed_mps * speed_factor)
            return [source, target], round(dist_m / speed, 6), round(dist_m, 3)

        try:
            path = nx.shortest_path(self.graph, source=source, target=target, weight="weight")
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return None, float("inf"), float("inf")

        total_time = 0.0
        total_dist = 0.0
        for u, v in zip(path[:-1], path[1:]):
            data = self.graph.get_edge_data(u, v)
            total_time += float(data["weight"])
            total_dist += float(data["distance_m"])

        adj_time = round(total_time / max(0.1, speed_factor), 6)
        return path, adj_time, round(total_dist, 3)

    def path_uses_edge(self, route: List[str], edge_id: str) -> bool:
        edge = self.edges.get(edge_id)
        if edge is None or len(route) < 2:
            return False
        for u, v in zip(route[:-1], route[1:]):
            if u == edge.from_node and v == edge.to_node:
                return True
            if edge.bidirectional and u == edge.to_node and v == edge.from_node:
                return True
        return False

    def path_remaining_time_and_distance(
        self,
        route: List[str],
        agent_type: AgentType,
        speed_factor: float = 1.0,
    ) -> Tuple[float, float]:
        if len(route) < 2:
            return 0.0, 0.0
        if agent_type == AgentType.DRONE:
            return self.shortest_path(route[0], route[-1], AgentType.DRONE, speed_factor)[1:]
        total_time = 0.0
        total_dist = 0.0
        for u, v in zip(route[:-1], route[1:]):
            if not self.graph.has_edge(u, v):
                return float("inf"), float("inf")
            data = self.graph.get_edge_data(u, v)
            total_time += float(data["weight"])
            total_dist += float(data["distance_m"])
        return round(total_time / max(0.1, speed_factor), 6), round(total_dist, 3)
