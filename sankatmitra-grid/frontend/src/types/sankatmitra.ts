/**
 * Strict TypeScript interfaces matching backend/app/models.py (Pydantic v2).
 * Single source of truth: SPEC.md (Chakravyuh 2.0, PS ID: GITACVPS003).
 */

export type AgentType =
  | 'ambulance'
  | 'fire'
  | 'drone'
  | 'rescue_team'
  | 'police'
  | 'supply';

export type AgentStatus =
  | 'IDLE'
  | 'EN_ROUTE'
  | 'ON_SCENE'
  | 'TRANSPORTING'
  | 'RETURNING'
  | 'OFFLINE';

export type IncidentStatus =
  | 'PENDING'
  | 'PARTIALLY_ASSIGNED'
  | 'ASSIGNED'
  | 'IN_PROGRESS'
  | 'RESOLVED'
  | 'EXPIRED';

export type DisruptionType =
  | 'EDGE_BLOCK'
  | 'EDGE_UNBLOCK'
  | 'CONGESTION_SPIKE'
  | 'AGENT_OFFLINE'
  | 'AGENT_ONLINE'
  | 'HOSPITAL_SURGE'
  | 'NEW_INCIDENT';

export type SimMode = 'MODE_A' | 'MODE_B';

export type EventType =
  | 'ASSIGNMENT'
  | 'CONFLICT_RESOLUTION'
  | 'REASSIGNMENT'
  | 'PREEMPTION'
  | 'DISRUPTION_APPLIED'
  | 'HOSPITAL_DIVERT'
  | 'HOSPITAL_OVERFLOW'
  | 'MISSION_PRESERVED'
  | 'MISSION_COMPLETED'
  | 'MISSION_FAILED';

export type ReasonCode =
  | 'INITIAL_BASELINE_NEAREST'
  | 'AUCTION_WINNER'
  | 'CONFLICT_RESOLVED_SEVERITY'
  | 'CONFLICT_RESOLVED_SLA'
  | 'CONFLICT_RESOLVED_TIEBREAK'
  | 'PREEMPT_HIGHER_SEVERITY'
  | 'PREEMPT_DISPLACED_REAUCTION'
  | 'EDGE_BLOCK_REROUTE'
  | 'EDGE_BLOCK_REASSIGN'
  | 'CONGESTION_REROUTE'
  | 'CONGESTION_REASSIGN'
  | 'AGENT_OFFLINE_REASSIGN'
  | 'HOSPITAL_DIVERT_REROUTE'
  | 'HOSPITAL_OVERFLOW'
  | 'UNASSIGNABLE_NO_CAPABLE_AGENT'
  | 'MISSION_PRESERVED'
  | 'MISSION_COMPLETED'
  | 'MISSION_EXPIRED';

export interface GraphNode {
  node_id: string;
  x: number;
  y: number;
  zone: string;
  label: string;
  is_hospital: boolean;
  is_depot: boolean;
}

export interface RoadEdge {
  edge_id: string;
  from_node: string;
  to_node: string;
  distance_m: number;
  base_speed_mps: number;
  congestion_multiplier: number;
  blocked: boolean;
  blocked_until_s: number | null;
  bidirectional: boolean;
  effective_travel_time_s: number;
}

export interface Agent {
  agent_id: string;
  agent_type: AgentType;
  capabilities: string[];
  current_node: string;
  target_node: string | null;
  route: string[];
  route_remaining_s: number;
  status: AgentStatus;
  assigned_incident_id: string | null;
  assigned_capability: string | null;
  assigned_hospital_id: string | null;
  mission_lock: boolean;
  speed_factor: number;
  fuel_or_battery: number;
  capacity: number;
  completed_missions: number;
  total_travel_time_s: number;
  total_distance_m: number;
  scene_remaining_s: number;
}

export interface Incident {
  incident_id: string;
  node_id: string;
  created_at_s: number;
  severity: 1 | 2 | 3 | 4;
  category: string;
  required_capabilities: Record<string, number>;
  requires_hospital_bed: boolean;
  patient_count: number;
  sla_deadline_s: number;
  service_duration_s: number;
  status: IncidentStatus;
  assigned_agent_ids: string[];
  assigned_slots: Record<string, string[]>;
  first_arrival_s: number | null;
  resolved_at_s: number | null;
}

export interface Hospital {
  hospital_id: string;
  name: string;
  node_id: string;
  total_beds: number;
  occupied_beds: number;
  reserved_beds: number;
  icu_beds_available: number;
  divert_active: boolean;
  intake_rate_per_min: number;
  available_beds: number;
}

export interface DisruptionEvent {
  disruption_id: string;
  sim_time_s: number;
  type: DisruptionType;
  payload: Record<string, unknown>;
  description: string;
}

export interface Assignment {
  assignment_id: string;
  sim_time_s: number;
  mode: SimMode;
  incident_id: string;
  agent_id: string;
  capability: string;
  hospital_id: string | null;
  route: string[];
  eta_s: number;
  bid_cost: number | null;
  reason_code: ReasonCode;
  active: boolean;
}

export interface DecisionTrace {
  event_id: string;
  seq: number;
  sim_time_s: number;
  run_id: string;
  mode: SimMode;
  event_type: EventType;
  reason_code: ReasonCode;
  incident_id: string | null;
  previous_agent_id: string | null;
  agent_id: string | null;
  hospital_id: string | null;
  replan_latency_ms: number;
  preserved_active_missions_ratio: number;
  eta_before_s: number | null;
  eta_after_s: number | null;
  details: Record<string, unknown>;
}

export interface BenchmarkMetrics {
  run_id: string;
  scenario_id: string;
  seed: number;
  mode: SimMode;
  determinism_sha256: string;
  total_incidents: number;
  resolved_incidents: number;
  expired_incidents: number;
  unassigned_slots: number;
  mean_eta_s: number;
  p95_eta_s: number;
  max_eta_s: number;
  severity_weighted_response_s: number;
  sla_compliance_rate: number;
  mean_replan_latency_ms: number;
  max_replan_latency_ms: number;
  cumulative_preserved_ratio: number;
  min_preserved_ratio: number;
  total_reassignments: number;
  total_preemptions: number;
  hospital_diverts: number;
  hospital_overflows: number;
  peak_hospital_occupancy_ratio: number;
  total_travel_time_s: number;
  total_distance_m: number;
  utilization_by_type: Record<string, number>;
}

export interface ScenarioDefinition {
  scenario_id: string;
  title: string;
  description: string;
  default_seed: number;
  max_sim_time_s: number;
  tick_s: number;
  drone_cruise_speed_mps: number;
  nodes: GraphNode[];
  edges: RoadEdge[];
  hospitals: Hospital[];
  agents: Agent[];
  incidents: Incident[];
  disruptions: DisruptionEvent[];
}

export interface SimulationSnapshot {
  run_id: string;
  scenario_id: string;
  seed: number;
  mode: SimMode;
  sim_time_s: number;
  nodes: GraphNode[];
  edges: RoadEdge[];
  hospitals: Hospital[];
  agents: Agent[];
  incidents: Incident[];
  assignments: Assignment[];
  recent_traces: DecisionTrace[];
}

export interface ComparisonResult {
  scenario_id: string;
  seed: number;
  mode_a: BenchmarkMetrics;
  mode_b: BenchmarkMetrics;
  mode_a_traces: DecisionTrace[];
  mode_b_traces: DecisionTrace[];
  mode_a_final_snapshot: SimulationSnapshot | null;
  mode_b_final_snapshot: SimulationSnapshot | null;
}
