# SankatMitra — Project Specification

- **Hackathon / Track:** Chakravyuh 2.0
- **Problem Statement ID:** `GITACVPS003`
- **Project Name:** SankatMitra (Multi-Agent Emergency Response Optimization System)
- **Repository:** `vyuh-rakshak`
- **Status:** Draft v1.0

---

## 1. Overview & Objectives

SankatMitra is a **pure-software, deterministic multi-agent emergency response simulation and optimization system**. It models dynamic urban/regional emergencies involving heterogeneous responder units, evolving road disruptions, and constrained hospital capacities.

The system's primary goal is to quantitatively demonstrate and audit how a **multi-agent auction/consensus coordinator with dynamic incremental re-planning (Mode B)** outperforms a **capability-filtered nearest-agent baseline (Mode A)** when run on **identical seeded scenarios**—without ever resetting simulation state on disruptions.

---

## 2. Non-Negotiable Invariants

1. **Pure Software & Deterministic Simulation:**
   - Every simulation run is strictly reproducible from `(scenario_id, seed, mode)`.
   - All stochastic elements (if any, such as incident arrival jitter or initial placement) MUST use a dedicated, explicitly seeded PRNG instance passed into the engine.
   - Core allocation, routing, tie-breaking, and conflict resolution MUST NOT use global unseeded randomness, wall-clock timestamps, hash-randomized iteration order, or non-deterministic concurrency.
   - Given identical `(scenario_id, seed, mode)`, two runs MUST produce byte-identical audit logs (excluding wall-clock `replan_latency_ms` when computing the determinism digest).

2. **No Hard Reset on Disruptions:**
   - Disruptions (road blocks, congestion spikes, agent breakdowns, hospital surges, secondary incidents) mutate the live world state incrementally in-place.
   - The system MUST NOT restart, wipe assignments, or re-solve the entire simulation from `t = 0` when a disruption occurs.
   - Unaffected active missions remain intact and continue executing.

3. **Identical Scenario Parity (Mode A vs. Mode B):**
   - Both modes MUST execute against deep-cloned copies of the exact same initial world state, road graph, agent fleet, hospital inventory, and chronological disruption/incident event stream.
   - Mode A must be implemented honestly as a competent capability-filtered nearest-agent baseline—never artificially crippled.

4. **Full Auditability:**
   - Every assignment, conflict resolution, preemption, re-assignment, hospital diversion, and disruption handling event MUST be logged with structured reason codes, simulation timestamps, re-plan latency (ms), and preserved active missions ratio.

5. **Strict Deterministic Core / Optional LLM Boundary:**
   - All routing, bidding, consensus, capacity checks, and re-planning are 100% deterministic algorithms.
   - Optional LLM integration is restricted **strictly** to post-mortem analysis and human-readable operator summaries.
   - The system MUST run end-to-end, pass all tests, and generate complete metrics with LLM integration disabled (default).

---

## 3. Domain Model & Core Entities

### 3.1 Heterogeneous Agents
The simulation tracks six canonical agent types:

| `agent_type` | Primary Capabilities | Routing Domain | Hospital Interaction |
| :--- | :--- | :--- | :--- |
| `ambulance` | `medical`, `patient_transport` | Road graph | Reserves/occupies hospital bed on transport |
| `fire` | `fire_suppression`, `hazmat`, `extrication` | Road graph | None |
| `drone` | `recon`, `aerial_relay`, `light_drop` | Airspace (straight-line / node-to-node; unaffected by road blocks & congestion) | None |
| `rescue_team` | `search_rescue`, `extrication`, `structural` | Road graph | None (stabilizes on-site for `ambulance` pickup if needed) |
| `police` | `traffic_control`, `perimeter`, `escort` | Road graph | None (optional congestion mitigation aura on edges) |
| `supply` | `medical_supply`, `water_power`, `shelter` | Road graph | Optional hospital resupply |

**Agent Fields:**
- `agent_id`: string (unique, canonical sort key for deterministic tie-breaking)
- `agent_type`: enum (`ambulance` | `fire` | `drone` | `rescue_team` | `police` | `supply`)
- `capabilities`: sorted list of capability strings
- `current_node`: node ID (or interpolated edge position `(edge_id, progress_0_to_1)`)
- `status`: enum (`IDLE` | `EN_ROUTE` | `ON_SCENE` | `TRANSPORTING` | `RETURNING` | `OFFLINE`)
- `assigned_incident_id`: string \| null
- `assigned_hospital_id`: string \| null (for `ambulance` transport)
- `mission_lock`: boolean (true when non-preemptable, e.g., `TRANSPORTING` a critical patient)
- `speed_factor`: float (> 0)
- `fuel_or_battery`: float (`0.0` to `1.0`)
- `capacity`: int (e.g., patients or payload units)

### 3.2 Incidents
**Incident Fields:**
- `incident_id`: string (unique)
- `node_id`: node ID on graph
- `created_at_s`: float (simulation time)
- `severity`: int (`1` = Low, `2` = Medium, `3` = High, `4` = Critical)
- `category`: string (e.g., `fire`, `road_accident`, `building_collapse`, `medical_emergency`, `flood_isolation`)
- `required_capabilities`: map of `{ capability: required_unit_count }` (supports multi-agent, multi-type incidents)
- `requires_hospital_bed`: boolean
- `patient_count`: int (>= 0)
- `sla_deadline_s`: float (target response time from `created_at_s`)
- `service_duration_s`: float (on-scene work duration per unit or combined)
- `status`: enum (`PENDING` | `PARTIALLY_ASSIGNED` | `ASSIGNED` | `IN_PROGRESS` | `RESOLVED` | `EXPIRED`)
- `assigned_agent_ids`: sorted list of string

### 3.3 Road Graph & Edges
- **Nodes:** `node_id`, `x`, `y`, `zone`, `is_hospital`, `is_depot`
- **Edges:**
  - `edge_id`: string
  - `from_node`, `to_node`: node IDs (directed or explicit bidirectional pair)
  - `distance_m`: float
  - `base_speed_mps`: float
  - `congestion_multiplier`: float (>= `1.0`; `1.0` = free flow)
  - `blocked`: boolean (if `true`, impassable for ground agents; effective travel time = ∞)
  - `blocked_until_s`: float \| null (optional timed recovery)
  - `effective_travel_time_s`: `(distance_m / base_speed_mps) * congestion_multiplier` when not `blocked`
- **Airspace (`drone`):** Uses Euclidean distance divided by drone cruise speed; unaffected by `blocked` or `congestion_multiplier`.

### 3.4 Hospitals & Capacities
**Hospital Fields:**
- `hospital_id`: string
- `node_id`: node ID
- `total_beds`: int
- `occupied_beds`: int
- `reserved_beds`: int (held by en-route/assigned `ambulance` units)
- `available_beds`: derived = `max(0, total_beds - occupied_beds - reserved_beds)`
- `icu_beds_available`: int (optional specialization for `severity == 4`)
- `divert_active`: boolean (manual or surge-triggered diversion flag)
- `intake_rate_per_min`: float (optional discharge/turnover rate)

**Reservation Lifecycle:**
1. When an `ambulance` is assigned to a hospital-requiring incident, reserve a bed (`reserved_beds += 1`) at the chosen hospital if `available_beds > 0`.
2. On patient drop-off: `reserved_beds -= 1`, `occupied_beds += 1`.
3. On preemption, agent failure, or diversion: release old reservation (`reserved_beds -= 1`) and reserve at alternate hospital (or log `HOSPITAL_OVERFLOW` if none available).

### 3.5 Disruptions (Incremental Live Events)
Every disruption has `disruption_id`, `sim_time_s`, `type`, `payload`:
- `EDGE_BLOCK`: sets `edge.blocked = true` (optional `blocked_until_s`).
- `EDGE_UNBLOCK`: sets `edge.blocked = false`.
- `CONGESTION_SPIKE`: multiplies or sets `edge.congestion_multiplier`.
- `AGENT_OFFLINE`: sets `agent.status = OFFLINE`, clears/triggers recovery for its active mission.
- `AGENT_ONLINE`: restores an offline agent to `IDLE`.
- `HOSPITAL_SURGE`: increases `occupied_beds` or sets `divert_active = true`.
- `NEW_INCIDENT`: injects a new (possibly cascading/secondary) incident.

---

## 4. Allocation & Routing Modes

### 4.1 Mode A — Capability-Filtered Nearest-Agent Baseline
- Triggered on new incident arrival or when an assigned agent goes `OFFLINE`.
- For each unsatisfied capability slot on the incident:
  1. Filter `IDLE` agents that possess the required capability.
  2. Compute shortest-path travel time using current road graph weights (Dijkstra / A* on ground graph; Euclidean for `drone`).
  3. Pick the agent with minimum `(eta_s, agent_id)`.
- For `ambulance` transport, select the nearest hospital with `available_beds > 0 && !divert_active` (tie-break by `hospital_id`).
- **Limitations (realistic baseline behavior):**
  - No auction or global conflict resolution across simultaneous incidents.
  - No opportunistic preemption of low-severity en-route units for critical incidents.
  - No proactive re-routing/re-assignment of already-dispatched units unless their assigned path is completely blocked (in which case re-route on the live graph without hard reset) or the agent goes `OFFLINE`.

### 4.2 Mode B — Multi-Agent Auction / Consensus + Dynamic Re-planner
- **Coordination Mechanism (CBBA / Sealed-Bid Consensus):**
  - For each open/affected incident slot, eligible agents compute a deterministic bid cost:
    ```text
    bid_cost = w_eta * eta_s
             + w_severity * severity_urgency_penalty(incident, eta_s)
             + w_scarcity * capability_scarcity_penalty(agent)
             + w_hospital * hospital_turnaround_cost(agent, incident)
             + w_preempt * preemption_penalty(agent)
             + w_balance * workload_penalty(agent)
    ```
  - **Eligibility:** `IDLE` agents, plus `EN_ROUTE` agents that are NOT `mission_lock`ed and are assigned to strictly lower-severity incidents (when preemption gain exceeds threshold).
  - **Deterministic Tie-Breaking:** strictly by `(round(bid_cost, 6), eta_s, agent_id)`.
  - **Consensus / Conflict Resolution:**
    - When two or more incidents contend for the same agent, the incident yielding the highest marginal utility (lowest normalized bid cost / highest severity-weighted SLA gain) wins the agent.
    - Displaced incidents immediately run another bidding round among remaining eligible agents within the same tick.
    - When multiple `ambulance` units compete for the last bed at a hospital, conflict resolution assigns the bed to the highest-severity / earliest-SLA-deadline patient and routes the other to the next-best available hospital.
- **Dynamic Incremental Re-planner:**
  - Triggered immediately upon any disruption (`EDGE_BLOCK`, `CONGESTION_SPIKE`, `AGENT_OFFLINE`, `HOSPITAL_SURGE`, `NEW_INCIDENT`).
  - Computes the **impacted subset** only:
    - Agents whose active route traverses a blocked/heavily congested edge.
    - Missions whose assigned agent went `OFFLINE`.
    - Ambulances bound for a diverted/full hospital.
    - High/Critical new incidents that can safely preempt a low-severity `EN_ROUTE` agent.
  - **Preserves unaffected active missions** untouched.
  - If an impacted agent can simply re-route on the live graph faster than reassigning another unit, it keeps the mission (`REASON_ROUTE_REPLANNED`); otherwise the slot is re-auctioned (`REASON_REASSIGNED_*`).

---

## 5. Simulation Engine & Determinism Rules

- **Clock:** Discrete simulation time `sim_time_s` advancing in fixed ticks (e.g., `tick_s = 1.0`) or event-driven steps.
- **PRNG:** Single seeded generator (e.g., Python `random.Random(seed)` or equivalent deterministic PRNG) initialized per run.
- **Ordering:** Always sort dictionary keys/sets before iterating over agents, incidents, edges, or hospitals when making decisions.
- **Latency Measurement:** Measure `replan_latency_ms` using a monotonic wall-clock timer strictly for observability/logging. It MUST NEVER affect branching, timeouts, or decisions inside the simulator.
- **Preserved Active Missions Ratio:**
  On every disruption/re-plan cycle `k`:
  ```text
  preserved_active_missions_ratio =
      count(active missions before event k that kept the same (agent_id, incident_id) after event k)
      / max(1, count(active missions before event k))
  ```
  (Also tracked cumulatively over the full run.)

---

## 6. Audit Log & Reason Codes

Every decision event is appended to an ordered audit log (JSONL recommended for streaming and diffing).

### 6.1 Required Event Fields
```json
{
  "event_id": "evt-000142",
  "seq": 142,
  "sim_time_s": 245.0,
  "run_id": "scenario_01_seed42_modeB",
  "mode": "MODE_B",
  "event_type": "REASSIGNMENT",
  "reason_code": "EDGE_BLOCK_REASSIGN",
  "incident_id": "inc-009",
  "previous_agent_id": "amb-02",
  "agent_id": "amb-05",
  "hospital_id": "hosp-01",
  "replan_latency_ms": 1.42,
  "preserved_active_missions_ratio": 0.875,
  "eta_before_s": 412.0,
  "eta_after_s": 198.0,
  "details": {}
}
```

### 6.2 Canonical Reason Codes
| `reason_code` | Meaning |
| :--- | :--- |
| `INITIAL_BASELINE_NEAREST` | Mode A capability-filtered nearest-agent dispatch |
| `AUCTION_WINNER` | Mode B winning bid in multi-agent auction |
| `CONFLICT_RESOLVED_SEVERITY` | Tie/contention resolved in favor of higher severity |
| `CONFLICT_RESOLVED_SLA` | Tie/contention resolved by tighter SLA deadline / utility |
| `CONFLICT_RESOLVED_TIEBREAK` | Exact tie broken deterministically by `agent_id` |
| `PREEMPT_HIGHER_SEVERITY` | Unlocked en-route agent preempted for critical incident |
| `PREEMPT_DISPLACED_REAUCTION` | Incident displaced by preemption and re-assigned |
| `EDGE_BLOCK_REROUTE` | Same agent kept mission via alternate live-graph path |
| `EDGE_BLOCK_REASSIGN` | Mission reassigned because new ETA exceeded alternate bidder |
| `CONGESTION_REROUTE` | Same agent switched to faster path after congestion spike |
| `CONGESTION_REASSIGN` | Mission reassigned due to severe congestion degradation |
| `AGENT_OFFLINE_REASSIGN` | Assigned agent went offline; mission reassigned |
| `HOSPITAL_DIVERT_REROUTE` | Ambulance redirected due to hospital surge/capacity limit |
| `HOSPITAL_OVERFLOW` | No hospital bed currently available (queued/flagged) |
| `UNASSIGNABLE_NO_CAPABLE_AGENT` | No eligible agent available with required capability |
| `MISSION_PRESERVED` | Active mission explicitly verified unaffected during re-plan |
| `MISSION_COMPLETED` | Incident resolved and resources released |
| `MISSION_EXPIRED` | Incident passed SLA/max wait without resolution |

---

## 7. Comparison Metrics & Evaluation Output

Running a comparison executes `(scenario_id, seed)` on both **Mode A** and **Mode B** and outputs a side-by-side summary (JSON + human-readable table):

- **Response Performance:** Mean ETA, P95 ETA, max ETA, severity-weighted response time (s)
- **Service Quality:** Incidents resolved, SLA compliance rate (%), expired/unassigned count
- **Resilience & Stability:** Mean/max `replan_latency_ms`, cumulative & min `preserved_active_missions_ratio`, total re-assignments, total preemptions
- **Hospital Health:** Peak occupancy ratio, bed reservation conflicts resolved, diversion count, overflow events
- **Fleet Efficiency:** Total travel distance/time, utilization by `agent_type`
- **Determinism Digest:** SHA-256 hash of canonicalized decisions & metrics (excluding wall-clock latency)

---

## 8. Optional LLM Integration (Post-Mortem & Operator Summaries Only)

- **Flag:** Disabled by default (e.g., `--enable-llm` or explicit module call).
- **Allowed Scope:**
  - Generate post-mortem narratives comparing Mode A vs. Mode B from the finished audit log and metrics JSON.
  - Generate concise operator sitrep summaries from a read-only snapshot of the current audit log.
- **Prohibited Scope:**
  - MUST NOT choose agents, compute bids, break ties, select routes, allocate hospital beds, or modify simulation state.
  - Failures, missing API keys, or timeouts in the LLM adapter MUST degrade gracefully without failing the simulation or evaluation pipeline.

---

## 9. Recommended Repository Structure

```text
vyuh-rakshak/
├── SPEC.md                 # This specification
├── AGENTS.md               # Rules & guidelines for coding agents
├── src/
│   ├── core/               # Pure deterministic simulation engine
│   │   ├── models.py       # Agents, incidents, graph, hospitals, disruptions, audit events
│   │   ├── graph.py        # Road graph + airspace routing (Dijkstra/A*, live edge weights)
│   │   ├── simulator.py    # Fixed-tick / event-driven engine (no hard resets)
│   │   ├── mode_a.py       # Capability-filtered nearest-agent baseline
│   │   ├── mode_b.py       # Multi-agent auction/consensus + dynamic incremental re-planner
│   │   └── telemetry.py    # Audit log writer, determinism hash, KPI aggregation
│   ├── scenarios/          # Seeded, JSON/YAML scenario definitions
│   ├── llm/                # Optional post-mortem & operator summary adapter (strictly read-only)
│   └── cli.py              # Run single mode, compare A vs B, verify determinism
├── tests/                  # Determinism, parity, disruption-preservation, capacity tests
└── outputs/                # Generated audit logs & comparison reports (gitignored)
```

*(Exact language/framework can be chosen during implementation, preserving these strict module boundaries.)*

---

## 10. Acceptance Criteria

1. Running the same `(scenario_id, seed, mode)` twice yields an identical determinism digest.
2. Comparing Mode A vs. Mode B runs both on identical deep-cloned initial state and disruption timelines.
3. All six agent types (`ambulance`, `fire`, `drone`, `rescue_team`, `police`, `supply`) are supported with distinct capabilities and drone airspace routing.
4. Hospital capacities are enforced via reserve/occupy/release/divert lifecycle.
5. Disruptions mutate live state incrementally with **zero hard resets** and report `preserved_active_missions_ratio`.
6. Every assignment, conflict resolution, and re-assignment writes a complete audit log entry with `reason_code`, `sim_time_s`, `replan_latency_ms`, and `preserved_active_missions_ratio`.
7. Core simulation and comparison tests pass cleanly with LLM integration disabled (and with no LLM API keys configured).
