"""Audit logging, determinism SHA-256 hashing, and BenchmarkMetrics computation."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Dict, List, Optional

from .models import (
    Agent,
    BenchmarkMetrics,
    DecisionTrace,
    EventType,
    Hospital,
    Incident,
    IncidentStatus,
    ReasonCode,
    SimMode,
)


class TelemetryRecorder:
    def __init__(self, run_id: str, scenario_id: str, seed: int, mode: SimMode) -> None:
        self.run_id = run_id
        self.scenario_id = scenario_id
        self.seed = seed
        self.mode = mode
        self._seq = 0
        self.traces: List[DecisionTrace] = []
        self.replan_latencies_ms: List[float] = []
        self.preserved_ratios: List[float] = []
        self.etas_recorded: List[float] = []
        self.severity_weighted_numerator = 0.0
        self.severity_weighted_denominator = 0.0
        self.peak_hospital_occupancy_ratio = 0.0
        self.hospital_diverts = 0
        self.hospital_overflows = 0
        self.total_reassignments = 0
        self.total_preemptions = 0
        self.unassigned_slots = 0
        self._throttle_last_s: Dict[str, float] = {}

    def should_emit_throttled(self, key: str, sim_time_s: float, min_interval_s: float = 30.0) -> bool:
        """Deduplicate repeated diagnostic/wait traces deterministically by sim_time_s."""
        last = self._throttle_last_s.get(key)
        if last is None or (sim_time_s - last) >= min_interval_s - 1e-9:
            self._throttle_last_s[key] = sim_time_s
            return True
        return False

    def log(
        self,
        *,
        sim_time_s: float,
        event_type: EventType,
        reason_code: ReasonCode,
        incident_id: Optional[str] = None,
        previous_agent_id: Optional[str] = None,
        agent_id: Optional[str] = None,
        hospital_id: Optional[str] = None,
        replan_latency_ms: float = 0.0,
        preserved_active_missions_ratio: float = 1.0,
        eta_before_s: Optional[float] = None,
        eta_after_s: Optional[float] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> DecisionTrace:
        self._seq += 1
        trace = DecisionTrace(
            event_id=f"evt-{self._seq:06d}",
            seq=self._seq,
            sim_time_s=round(sim_time_s, 3),
            run_id=self.run_id,
            mode=self.mode,
            event_type=event_type,
            reason_code=reason_code,
            incident_id=incident_id,
            previous_agent_id=previous_agent_id,
            agent_id=agent_id,
            hospital_id=hospital_id,
            replan_latency_ms=round(max(0.0, replan_latency_ms), 4),
            preserved_active_missions_ratio=round(max(0.0, min(1.0, preserved_active_missions_ratio)), 6),
            eta_before_s=round(eta_before_s, 3) if eta_before_s is not None and math.isfinite(eta_before_s) else None,
            eta_after_s=round(eta_after_s, 3) if eta_after_s is not None and math.isfinite(eta_after_s) else None,
            details=details or {},
        )
        self.traces.append(trace)

        if replan_latency_ms > 0.0:
            self.replan_latencies_ms.append(replan_latency_ms)
        if event_type in (EventType.DISRUPTION_APPLIED, EventType.REASSIGNMENT, EventType.PREEMPTION):
            self.preserved_ratios.append(trace.preserved_active_missions_ratio)
        if event_type == EventType.REASSIGNMENT:
            self.total_reassignments += 1
        if event_type == EventType.PREEMPTION:
            self.total_preemptions += 1
        if event_type == EventType.HOSPITAL_DIVERT:
            self.hospital_diverts += 1
        if event_type == EventType.HOSPITAL_OVERFLOW:
            self.hospital_overflows += 1
        if reason_code == ReasonCode.UNASSIGNABLE_NO_CAPABLE_AGENT:
            self.unassigned_slots += 1
        return trace

    def record_hospital_snapshot(self, hospitals: List[Hospital]) -> None:
        for h in hospitals:
            if h.total_beds > 0:
                ratio = (h.occupied_beds + h.reserved_beds) / h.total_beds
                if ratio > self.peak_hospital_occupancy_ratio:
                    self.peak_hospital_occupancy_ratio = ratio

    def record_incident_arrival(self, incident: Incident, arrival_s: float) -> None:
        response_s = max(0.0, arrival_s - incident.created_at_s)
        self.etas_recorded.append(response_s)
        weight = float(incident.severity)
        self.severity_weighted_numerator += response_s * weight
        self.severity_weighted_denominator += weight

    def compute_determinism_hash(self) -> str:
        """SHA-256 over canonical decision records, excluding wall-clock latency."""
        canonical = []
        for t in self.traces:
            # Strip any wall-clock timing keys nested in details so hashes are 100% seed-deterministic
            clean_details = {
                k: v
                for k, v in sorted(t.details.items())
                if k not in ("replan_ms", "replan_latency_ms")
            }
            canonical.append(
                {
                    "seq": t.seq,
                    "sim_time_s": t.sim_time_s,
                    "mode": t.mode.value,
                    "event_type": t.event_type.value,
                    "reason_code": t.reason_code.value,
                    "incident_id": t.incident_id,
                    "previous_agent_id": t.previous_agent_id,
                    "agent_id": t.agent_id,
                    "hospital_id": t.hospital_id,
                    "preserved_active_missions_ratio": t.preserved_active_missions_ratio,
                    "eta_before_s": t.eta_before_s,
                    "eta_after_s": t.eta_after_s,
                    "details": clean_details,
                }
            )
        payload = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def build_metrics(
        self,
        incidents: List[Incident],
        agents: List[Agent],
    ) -> BenchmarkMetrics:
        total_inc = len(incidents)
        resolved = sum(1 for i in incidents if i.status == IncidentStatus.RESOLVED)
        expired = sum(1 for i in incidents if i.status == IncidentStatus.EXPIRED)

        sla_met = 0
        for inc in incidents:
            if inc.first_arrival_s is not None and (inc.first_arrival_s - inc.created_at_s) <= inc.sla_deadline_s:
                sla_met += 1
        sla_rate = (sla_met / total_inc) if total_inc > 0 else 0.0

        sorted_etas = sorted(self.etas_recorded)
        if sorted_etas:
            mean_eta = sum(sorted_etas) / len(sorted_etas)
            p95_idx = min(len(sorted_etas) - 1, int(math.ceil(0.95 * len(sorted_etas))) - 1)
            p95_eta = sorted_etas[p95_idx]
            max_eta = sorted_etas[-1]
        else:
            mean_eta = p95_eta = max_eta = 0.0

        sev_weighted = (
            self.severity_weighted_numerator / self.severity_weighted_denominator
            if self.severity_weighted_denominator > 0
            else 0.0
        )

        if self.replan_latencies_ms:
            mean_lat = sum(self.replan_latencies_ms) / len(self.replan_latencies_ms)
            max_lat = max(self.replan_latencies_ms)
        else:
            mean_lat = max_lat = 0.0

        if self.preserved_ratios:
            cum_preserved = sum(self.preserved_ratios) / len(self.preserved_ratios)
            min_preserved = min(self.preserved_ratios)
        else:
            cum_preserved = min_preserved = 1.0

        by_type_missions: Dict[str, List[int]] = {}
        total_time = 0.0
        total_dist = 0.0
        for a in sorted(agents, key=lambda x: x.agent_id):
            total_time += a.total_travel_time_s
            total_dist += a.total_distance_m
            key = a.agent_type.value
            by_type_missions.setdefault(key, []).append(1 if a.completed_missions > 0 else 0)

        utilization = {
            k: round(sum(vals) / len(vals), 4) if vals else 0.0
            for k, vals in sorted(by_type_missions.items())
        }

        return BenchmarkMetrics(
            run_id=self.run_id,
            scenario_id=self.scenario_id,
            seed=self.seed,
            mode=self.mode,
            determinism_sha256=self.compute_determinism_hash(),
            total_incidents=total_inc,
            resolved_incidents=resolved,
            expired_incidents=expired,
            unassigned_slots=self.unassigned_slots,
            mean_eta_s=round(mean_eta, 3),
            p95_eta_s=round(p95_eta, 3),
            max_eta_s=round(max_eta, 3),
            severity_weighted_response_s=round(sev_weighted, 3),
            sla_compliance_rate=round(sla_rate, 4),
            mean_replan_latency_ms=round(mean_lat, 4),
            max_replan_latency_ms=round(max_lat, 4),
            cumulative_preserved_ratio=round(cum_preserved, 4),
            min_preserved_ratio=round(min_preserved, 4),
            total_reassignments=self.total_reassignments,
            total_preemptions=self.total_preemptions,
            hospital_diverts=self.hospital_diverts,
            hospital_overflows=self.hospital_overflows,
            peak_hospital_occupancy_ratio=round(min(1.5, self.peak_hospital_occupancy_ratio), 4),
            total_travel_time_s=round(total_time, 3),
            total_distance_m=round(total_dist, 3),
            utilization_by_type=utilization,
        )
