# AGENTS.md — Coding Agent Rules for SankatMitra

This repository implements **SankatMitra** (Chakravyuh 2.0, PS ID: `GITACVPS003`), a multi-agent emergency response optimization system.

Always treat [SPEC.md](./SPEC.md) as the single source of truth for domain models, reason codes, metrics, and architecture.

---

## 1. Non-Negotiable Rules

1. **Deterministic Core Only:**
   - Every simulation run must be reproducible from `(scenario_id, seed, mode)`.
   - Never use global unseeded randomness (`random.*` module globals, `Math.random()`), wall-clock time (`time.time()`, `datetime.now()`), or unstable iteration order inside allocation, routing, tie-breaking, or simulation state transitions.
   - Pass an explicit seeded PRNG instance into the simulator.
   - Always use deterministic tie-breaking (e.g., `(round(score, 6), eta_s, agent_id)`).
   - Wall-clock monotonic timers are permitted **only** to record `replan_latency_ms` in telemetry and must never alter decision logic.

2. **No Hard Reset on Disruptions:**
   - Handle `EDGE_BLOCK`, `CONGESTION_SPIKE`, `AGENT_OFFLINE`, `HOSPITAL_SURGE`, and `NEW_INCIDENT` by mutating the live world state incrementally.
   - Never restart the simulation, wipe unaffected assignments, or re-solve from `t = 0`.
   - Always compute and preserve unaffected active missions.

3. **Honest Mode A vs. Mode B Parity:**
   - Mode A (capability-filtered nearest-agent baseline) and Mode B (multi-agent auction/consensus + dynamic re-planner) must run on deep-cloned copies of the exact same initial state and chronological event stream.
   - Do not degrade or handicap Mode A to make Mode B look better.

4. **Complete Audit Logging:**
   - Log every assignment, conflict resolution, preemption, re-assignment, hospital diversion, and disruption event.
   - Every decision record must include: `sim_time_s`, `mode`, `event_type`, `reason_code`, `replan_latency_ms`, `preserved_active_missions_ratio`, and relevant entity IDs (`incident_id`, `agent_id`, `previous_agent_id`, `hospital_id`).
   - Reuse the canonical reason codes defined in `SPEC.md` Section 6.2.

5. **Optional LLM Strictly Outside Core Loop:**
   - Never call an LLM or external network API from routing, bidding, consensus, conflict resolution, hospital allocation, or simulation tick loops.
   - Optional LLM integration lives strictly in a separate read-only adapter (e.g., `src/llm/`) for post-mortem reports and operator summaries.
   - The CLI, evaluator, and all tests must succeed with LLM disabled and no API credentials present.

---

## 2. Domain Conventions

- **Canonical agent types (all 6 must remain supported):**
  `ambulance`, `fire`, `drone`, `rescue_team`, `police`, `supply`.
- **Routing:**
  - Ground agents traverse the live road graph (respecting `blocked` and `congestion_multiplier`).
  - `drone` agents traverse airspace (Euclidean distance / cruise speed) unaffected by road blocks or congestion.
- **Hospital capacities:**
  - Enforce `available_beds = max(0, total_beds - occupied_beds - reserved_beds)`.
  - Always release a bed reservation on preemption, agent failure, or diversion.

---

## 3. Architecture Boundaries

Keep strict separation between:
- `src/core/` — Pure deterministic simulation, graph routing, Mode A, Mode B, telemetry. No network calls, no LLM imports, no UI code.
- `src/scenarios/` — Declarative, version-controlled scenario fixtures.
- `src/llm/` — Optional read-only post-mortem / operator summary adapter.
- `tests/` — Automated verification suites.

---

## 4. Required Verification Before Finishing Any Change

Whenever you modify core simulation, routing, allocation, or scenario code:
1. Run unit/integration tests covering:
   - **Determinism:** Same `(scenario_id, seed, mode)` run twice produces the same decision/metrics SHA-256 hash.
   - **Parity:** Mode A and Mode B start from identical cloned scenario state and disruption schedules.
   - **No Hard Reset:** Disruptions preserve unaffected active missions and report `preserved_active_missions_ratio` accurately.
   - **Hospital Capacity:** Reservations never allow `occupied_beds + reserved_beds > total_beds` without explicit overflow logging.
   - **Audit Log Completeness:** Every assignment/conflict/re-assignment record contains required fields and valid reason codes.
   - **No-LLM Execution:** Full comparison runs cleanly with LLM disabled.
2. If you change any entity schema, reason code, or KPI definition, update `SPEC.md` in the same change.
3. Keep changes focused and minimal; avoid introducing unnecessary dependencies.
