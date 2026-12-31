"""Strict Pydantic v2 domain models for SankatMitra (GITACVPS003).

All models enforce strict validation and canonical serialization for
deterministic hashing and API parity with frontend TypeScript interfaces.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class AgentType(str, Enum):
    AMBULANCE = "ambulance"
    FIRE = "fire"
    DRONE = "drone"
    RESCUE_TEAM = "rescue_team"
    POLICE = "police"
    SUPPLY = "supply"


class AgentStatus(str, Enum):
    IDLE = "IDLE"
    EN_ROUTE = "EN_ROUTE"
    ON_SCENE = "ON_SCENE"
    TRANSPORTING = "TRANSPORTING"
    RETURNING = "RETURNING"
    OFFLINE = "OFFLINE"


class IncidentStatus(str, Enum):
    PENDING = "PENDING"
    PARTIALLY_ASSIGNED = "PARTIALLY_ASSIGNED"
    ASSIGNED = "ASSIGNED"
    IN_PROGRESS = "IN_PROGRESS"
    RESOLVED = "RESOLVED"
    EXPIRED = "EXPIRED"


class DisruptionType(str, Enum):
    EDGE_BLOCK = "EDGE_BLOCK"
    EDGE_UNBLOCK = "EDGE_UNBLOCK"
    CONGESTION_SPIKE = "CONGESTION_SPIKE"
    AGENT_OFFLINE = "AGENT_OFFLINE"
    AGENT_ONLINE = "AGENT_ONLINE"
    HOSPITAL_SURGE = "HOSPITAL_SURGE"
    NEW_INCIDENT = "NEW_INCIDENT"


class SimMode(str, Enum):
    MODE_A = "MODE_A"
    MODE_B = "MODE_B"


class EventType(str, Enum):
    ASSIGNMENT = "ASSIGNMENT"
    CONFLICT_RESOLUTION = "CONFLICT_RESOLUTION"
    REASSIGNMENT = "REASSIGNMENT"
    PREEMPTION = "PREEMPTION"
    DISRUPTION_APPLIED = "DISRUPTION_APPLIED"
    HOSPITAL_DIVERT = "HOSPITAL_DIVERT"
    HOSPITAL_OVERFLOW = "HOSPITAL_OVERFLOW"
    MISSION_PRESERVED = "MISSION_PRESERVED"
    MISSION_COMPLETED = "MISSION_COMPLETED"
    MISSION_FAILED = "MISSION_FAILED"


class ReasonCode(str, Enum):
    INITIAL_BASELINE_NEAREST = "INITIAL_BASELINE_NEAREST"
    AUCTION_WINNER = "AUCTION_WINNER"
    CONFLICT_RESOLVED_SEVERITY = "CONFLICT_RESOLVED_SEVERITY"
    CONFLICT_RESOLVED_SLA = "CONFLICT_RESOLVED_SLA"
    CONFLICT_RESOLVED_TIEBREAK = "CONFLICT_RESOLVED_TIEBREAK"
    PREEMPT_HIGHER_SEVERITY = "PREEMPT_HIGHER_SEVERITY"
    PREEMPT_DISPLACED_REAUCTION = "PREEMPT_DISPLACED_REAUCTION"
    EDGE_BLOCK_REROUTE = "EDGE_BLOCK_REROUTE"
    EDGE_BLOCK_REASSIGN = "EDGE_BLOCK_REASSIGN"
    CONGESTION_REROUTE = "CONGESTION_REROUTE"
    CONGESTION_REASSIGN = "CONGESTION_REASSIGN"
    AGENT_OFFLINE_REASSIGN = "AGENT_OFFLINE_REASSIGN"
    HOSPITAL_DIVERT_REROUTE = "HOSPITAL_DIVERT_REROUTE"
    HOSPITAL_OVERFLOW = "HOSPITAL_OVERFLOW"
    UNASSIGNABLE_NO_CAPABLE_AGENT = "UNASSIGNABLE_NO_CAPABLE_AGENT"
    MISSION_PRESERVED = "MISSION_PRESERVED"
    MISSION_COMPLETED = "MISSION_COMPLETED"
    MISSION_EXPIRED = "MISSION_EXPIRED"


class GraphNode(StrictModel):
    node_id: str = Field(..., min_length=1)
    x: float
    y: float
    zone: str = "central"
    label: str = ""
    is_hospital: bool = False
    is_depot: bool = False


class RoadEdge(StrictModel):
    edge_id: str = Field(..., min_length=1)
    from_node: str = Field(..., min_length=1)
    to_node: str = Field(..., min_length=1)
    distance_m: float = Field(..., gt=0)
    base_speed_mps: float = Field(default=12.0, gt=0)
    congestion_multiplier: float = Field(default=1.0, ge=1.0)
    blocked: bool = False
    blocked_until_s: Optional[float] = Field(default=None, ge=0.0)
    bidirectional: bool = True

    @computed_field
    @property
    def effective_travel_time_s(self) -> float:
        if self.blocked:
            return float("inf")
        return round((self.distance_m / self.base_speed_mps) * self.congestion_multiplier, 6)


class Agent(StrictModel):
    agent_id: str = Field(..., min_length=1)
    agent_type: AgentType
    capabilities: List[str] = Field(default_factory=list)
    current_node: str = Field(..., min_length=1)
    target_node: Optional[str] = None
    route: List[str] = Field(default_factory=list)
    route_remaining_s: float = Field(default=0.0, ge=0.0)
    status: AgentStatus = AgentStatus.IDLE
    assigned_incident_id: Optional[str] = None
    assigned_capability: Optional[str] = None
    assigned_hospital_id: Optional[str] = None
    mission_lock: bool = False
    speed_factor: float = Field(default=1.0, gt=0.0)
    fuel_or_battery: float = Field(default=1.0, ge=0.0, le=1.0)
    capacity: int = Field(default=1, ge=1)
    completed_missions: int = Field(default=0, ge=0)
    total_travel_time_s: float = Field(default=0.0, ge=0.0)
    total_distance_m: float = Field(default=0.0, ge=0.0)
    scene_remaining_s: float = Field(default=0.0, ge=0.0)

    @model_validator(mode="after")
    def sort_capabilities(self) -> "Agent":
        object.__setattr__(self, "capabilities", sorted(set(self.capabilities)))
        return self


class Incident(StrictModel):
    incident_id: str = Field(..., min_length=1)
    node_id: str = Field(..., min_length=1)
    created_at_s: float = Field(..., ge=0.0)
    severity: Literal[1, 2, 3, 4]
    category: str = Field(..., min_length=1)
    required_capabilities: Dict[str, int] = Field(default_factory=dict)
    requires_hospital_bed: bool = False
    patient_count: int = Field(default=0, ge=0)
    sla_deadline_s: float = Field(..., gt=0.0)
    service_duration_s: float = Field(default=30.0, ge=0.0)
    status: IncidentStatus = IncidentStatus.PENDING
    assigned_agent_ids: List[str] = Field(default_factory=list)
    assigned_slots: Dict[str, List[str]] = Field(default_factory=dict)
    first_arrival_s: Optional[float] = Field(default=None, ge=0.0)
    resolved_at_s: Optional[float] = Field(default=None, ge=0.0)

    @model_validator(mode="after")
    def normalize_fields(self) -> "Incident":
        for cap, count in self.required_capabilities.items():
            if count < 1:
                raise ValueError(f"Capability count for '{cap}' must be >= 1")
        object.__setattr__(self, "assigned_agent_ids", sorted(set(self.assigned_agent_ids)))
        return self


class Hospital(StrictModel):
    hospital_id: str = Field(..., min_length=1)
    name: str = ""
    node_id: str = Field(..., min_length=1)
    total_beds: int = Field(..., ge=0)
    occupied_beds: int = Field(default=0, ge=0)
    reserved_beds: int = Field(default=0, ge=0)
    icu_beds_available: int = Field(default=0, ge=0)
    divert_active: bool = False
    intake_rate_per_min: float = Field(default=0.0, ge=0.0)

    @computed_field
    @property
    def available_beds(self) -> int:
        return max(0, self.total_beds - self.occupied_beds - self.reserved_beds)


class DisruptionEvent(StrictModel):
    disruption_id: str = Field(..., min_length=1)
    sim_time_s: float = Field(..., ge=0.0)
    type: DisruptionType
    payload: Dict[str, Any] = Field(default_factory=dict)
    description: str = ""


class Assignment(StrictModel):
    assignment_id: str = Field(..., min_length=1)
    sim_time_s: float = Field(..., ge=0.0)
    mode: SimMode
    incident_id: str = Field(..., min_length=1)
    agent_id: str = Field(..., min_length=1)
    capability: str = Field(..., min_length=1)
    hospital_id: Optional[str] = None
    route: List[str] = Field(default_factory=list)
    eta_s: float = Field(..., ge=0.0)
    bid_cost: Optional[float] = None
    reason_code: ReasonCode
    active: bool = True


class DecisionTrace(StrictModel):
    event_id: str = Field(..., min_length=1)
    seq: int = Field(..., ge=1)
    sim_time_s: float = Field(..., ge=0.0)
    run_id: str = Field(..., min_length=1)
    mode: SimMode
    event_type: EventType
    reason_code: ReasonCode
    incident_id: Optional[str] = None
    previous_agent_id: Optional[str] = None
    agent_id: Optional[str] = None
    hospital_id: Optional[str] = None
    replan_latency_ms: float = Field(default=0.0, ge=0.0)
    preserved_active_missions_ratio: float = Field(default=1.0, ge=0.0, le=1.0)
    eta_before_s: Optional[float] = None
    eta_after_s: Optional[float] = None
    details: Dict[str, Any] = Field(default_factory=dict)


class BenchmarkMetrics(StrictModel):
    run_id: str
    scenario_id: str
    seed: int
    mode: SimMode
    determinism_sha256: str
    total_incidents: int = Field(..., ge=0)
    resolved_incidents: int = Field(..., ge=0)
    expired_incidents: int = Field(..., ge=0)
    unassigned_slots: int = Field(..., ge=0)
    mean_eta_s: float = Field(default=0.0, ge=0.0)
    p95_eta_s: float = Field(default=0.0, ge=0.0)
    max_eta_s: float = Field(default=0.0, ge=0.0)
    severity_weighted_response_s: float = Field(default=0.0, ge=0.0)
    sla_compliance_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    mean_replan_latency_ms: float = Field(default=0.0, ge=0.0)
    max_replan_latency_ms: float = Field(default=0.0, ge=0.0)
    cumulative_preserved_ratio: float = Field(default=1.0, ge=0.0, le=1.0)
    min_preserved_ratio: float = Field(default=1.0, ge=0.0, le=1.0)
    total_reassignments: int = Field(default=0, ge=0)
    total_preemptions: int = Field(default=0, ge=0)
    hospital_diverts: int = Field(default=0, ge=0)
    hospital_overflows: int = Field(default=0, ge=0)
    peak_hospital_occupancy_ratio: float = Field(default=0.0, ge=0.0, le=1.5)
    total_travel_time_s: float = Field(default=0.0, ge=0.0)
    total_distance_m: float = Field(default=0.0, ge=0.0)
    utilization_by_type: Dict[str, float] = Field(default_factory=dict)


class ScenarioDefinition(StrictModel):
    scenario_id: str = Field(..., min_length=1)
    title: str
    description: str = ""
    default_seed: int = 42
    max_sim_time_s: float = Field(default=600.0, gt=0.0)
    tick_s: float = Field(default=1.0, gt=0.0)
    drone_cruise_speed_mps: float = Field(default=22.0, gt=0.0)
    nodes: List[GraphNode]
    edges: List[RoadEdge]
    hospitals: List[Hospital]
    agents: List[Agent]
    incidents: List[Incident]
    disruptions: List[DisruptionEvent] = Field(default_factory=list)


class SimulationSnapshot(StrictModel):
    run_id: str
    scenario_id: str
    seed: int
    mode: SimMode
    sim_time_s: float
    nodes: List[GraphNode]
    edges: List[RoadEdge]
    hospitals: List[Hospital]
    agents: List[Agent]
    incidents: List[Incident]
    assignments: List[Assignment]
    recent_traces: List[DecisionTrace] = Field(default_factory=list)


class ComparisonResult(StrictModel):
    scenario_id: str
    seed: int
    mode_a: BenchmarkMetrics
    mode_b: BenchmarkMetrics
    mode_a_traces: List[DecisionTrace] = Field(default_factory=list)
    mode_b_traces: List[DecisionTrace] = Field(default_factory=list)
    mode_a_final_snapshot: Optional[SimulationSnapshot] = None
    mode_b_final_snapshot: Optional[SimulationSnapshot] = None
