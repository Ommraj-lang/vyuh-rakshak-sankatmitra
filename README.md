# SankatMitra Grid

**Chakravyuh 2.0 • Problem Statement ID: `GITACVPS003`**  
A **pure-software, deterministic multi-agent emergency response optimization system** comparing a capability-filtered nearest-agent baseline (**Mode A**) against a multi-agent auction/consensus coordinator with incremental re-planning (**Mode B**) on identical seeded scenarios.

See [SPEC.md](./SPEC.md) for canonical schemas/reason codes and [AGENTS.md](./AGENTS.md) for coding invariants.

---

## Architecture Diagram

```mermaid
flowchart LR
    SC["scenarios/*.json<br/>(flood, fire, collapse, demo_90s)"] --> SIM["sim/world_state.py<br/>EmergencyWorldState"]
    CH["sim/chaos.py<br/>ChaosInjector<br/>(no hard reset)"] --> SIM
    SIM --> MA["solvers/baseline_nearest.py<br/>Mode A (Nearest FIFO)"]
    SIM --> MB["solvers/multi_agent_coordinator.py<br/>Mode B (Auction + Re-planner)"]
    MA --> RT["routing/planner.py<br/>RiskAwareRoutePlanner (NetworkX)"]
    MB --> RT
    SIM --> EV["metrics/evaluator.py<br/>BenchmarkEvaluator (JSON/CSV)"]
    SIM --> API["app/main.py<br/>FastAPI (REST + SSE + WS)"]
    API --> UI["frontend/src/<br/>React + Vite + Tailwind Dashboard"]
    EV -.-> LLM["Optional Read-Only LLM<br/>(strictly outside core loop)"]
```

---

## Core Algorithm Formulas

### 1. Live Edge Weights (`routing/planner.py`)
For ground agents (`ambulance`, `fire`, `rescue_team`, `police`, `supply`):

$$\text{time\_weight}(e) = \frac{\text{distance\_m}(e)}{\text{base\_speed\_mps}(e)} \times \text{congestion\_multiplier}(e)$$

$$\text{risk\_weight}(e) = \text{time\_weight}(e) \times \text{hazard\_penalty}(e)$$

Blocked edges (`blocked = true`) are excluded from the live NetworkX graph.  
For `drone` agents, routing uses **Euclidean airspace distance / cruise speed**, unaffected by road blocks, congestion, or ground hazards.

### 2. Mode B Bid Scoring (`solvers/multi_agent_coordinator.py`)
Every eligible `(agent, incident)` bid is deterministically scored (lower is better):

$$\text{bid\_cost} = \text{urgency} + \text{capability\_fit} + \text{eta} + \text{hospital\_capacity} + \text{travel\_cost} + \text{fairness} + \text{duplicate\_penalty} + \text{preempt\_penalty}$$

- **Tie-breaking:** strictly by `(round(bid_cost, 6), eta_s, agent_id)`.
- **Contention Priority Policy:** `(-severity, remaining_sla_s, created_at_s, incident_id)`. Any delayed competing incident is explicitly recorded with `CONFLICT_RESOLUTION` (`winner_incident_id`, `delayed_incident_id`, `priority_policy`).

### 3. Preserved Active Missions Ratio
On every disruption/re-plan event:

$$\text{preserved\_ratio} = \frac{|\{\text{active } (a, i) \text{ pairs unchanged}\}|}{\max(1, |\text{active } (a, i) \text{ pairs before event}|)}$$

### 4. Hospital Capacity Invariant
$$\text{available\_beds} = \max(0, \text{total\_beds} - \text{occupied\_beds} - \text{reserved\_beds})$$

Reservations are released automatically on preemption, agent failure, or diversion.

---

## 90-Second Scripted Demo (`demo_90s.json`)

Click **90s Demo** in the dashboard (or call `POST /api/demo/load?mode=MODE_B&seed=42`) to run a guaranteed deterministic showcase:

| Time | Event | Visible Behavior |
| :--- | :--- | :--- |
| `t = 0s` | Competing S1 & S4 incidents | Scarce-resource conflict resolution logged (`delayed_incident_id`) |
| `t = 10s` | `CONGESTION_SPIKE` on `E4` (`3.2x`) | Amber edge highlight & live travel cost increase |
| `t = 18s` | `EDGE_BLOCK` on `E4` | Ground units re-route; `drn-01` continues via dashed violet airspace |
| `t = 32s` | `AGENT_OFFLINE` (`fir-01`) | Incremental reassignment to `fir-02` with zero hard reset |
| `t = 45s` | `HOSPITAL_SURGE` (`hosp-north`) | Live `DIVERT` badge; ambulance redirected to Metro Trauma |
| `t = 58s` | `NEW_INCIDENT` (`inc-demo-aftershock`, S4) | Auction assigns scarce fleet & logs `replan_ms` / `preserved_missions_pct` |

---

## Assumptions & Limitations

### Assumptions
- All simulation runs are **pure software** and seeded (`random.Random(seed)`) for deterministic reproduction across `(scenario_id, seed, mode)`.
- Grid coordinates (`0..100`) scale proportionally for drone airspace Euclidean distance checks.
- Wall-clock monotonic timers are used **solely** to record `replan_latency_ms` in telemetry and never influence decisions.
- Optional LLM summaries are strictly disabled in the core dispatch/routing/simulation loop.

### Limitations
- Single-process in-memory session manager (`SimulationSessionManager`) is designed for single-operator/demo usage rather than multi-tenant production clusters.
- The interactive SVG graph canvas displays node-level agent grouping rather than full GIS street tiles (kept lightweight and offline-safe for hackathon reliability).
- `drain_rate` endurance parameters are simplified linear approximations per agent type.

---

## Exact Run Commands

### 1. Backend (Install, Verify Determinism, Benchmark, Tests, Server)

```powershell
cd sankatmitra-grid/backend
pip install -r requirements.txt

# Run deterministic seed comparison across all scenarios (including demo_90s)
python run_seed.py --scenario all --verify-determinism

# Run evaluator CLI and export JSON + CSV reports
python benchmark_cli.py --scenario all --verify-determinism --out-dir outputs

# Run unit & invariant test suite
pytest

# Start FastAPI server (REST + SSE + WebSocket, including /api/routing/plan & /api/evaluate)
uvicorn main:app --reload --port 8000
```

### 2. Frontend (React + Vite + Tailwind)

```powershell
cd sankatmitra-grid/frontend
npm install
npm run dev
```

Open **[http://localhost:5173](http://localhost:5173)** and click **90s Demo** or **Compare A vs B**.  
Vite proxies `/api` and `/ws` directly to `http://127.0.0.1:8000`.
