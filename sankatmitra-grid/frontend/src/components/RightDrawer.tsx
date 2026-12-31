import type { BenchmarkMetrics, DecisionTrace } from '../types/sankatmitra';
import { DeltaChart } from './DeltaChart';

interface RightDrawerProps {
  activeMetrics: BenchmarkMetrics | null;
  modeA: BenchmarkMetrics | null;
  modeB: BenchmarkMetrics | null;
  traces: DecisionTrace[];
}

const BADGE_CLASS: Record<string, string> = {
  ASSIGNMENT: 'bg-sky-500/15 text-sky-300 border-sky-500/30',
  CONFLICT_RESOLUTION: 'bg-violet-500/15 text-violet-300 border-violet-500/30',
  REASSIGNMENT: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
  PREEMPTION: 'bg-fuchsia-500/15 text-fuchsia-300 border-fuchsia-500/30',
  DISRUPTION_APPLIED: 'bg-red-500/15 text-red-300 border-red-500/30',
  HOSPITAL_DIVERT: 'bg-orange-500/15 text-orange-300 border-orange-500/30',
  HOSPITAL_OVERFLOW: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  MISSION_COMPLETED: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
  MISSION_FAILED: 'bg-red-600/20 text-red-300 border-red-600/40',
};

function explainTrace(t: DecisionTrace): string {
  const d = t.details ?? {};
  if (typeof d.message === 'string' && d.message.length > 0) {
    return d.message;
  }
  if (typeof d.delayed_incident_id === 'string' && typeof d.winner_incident_id === 'string') {
    return `Delayed ${d.delayed_incident_id} for ${d.winner_incident_id} (${String(d.priority_policy ?? 'priority')})`;
  }
  if (typeof d.description === 'string' && d.description.length > 0) {
    return d.description;
  }
  if (t.event_type === 'PREEMPTION' && typeof d.displaced_incident_id === 'string') {
    return `Preempted ${t.agent_id ?? 'unit'} from ${d.displaced_incident_id} → ${t.incident_id ?? ''}`;
  }
  if (t.event_type === 'ASSIGNMENT') {
    return `Assigned ${t.agent_id ?? 'unit'} to ${t.incident_id ?? ''}${t.eta_after_s !== null ? ` (ETA ${t.eta_after_s.toFixed(0)}s)` : ''}`;
  }
  if (t.event_type === 'REASSIGNMENT') {
    return `Re-routed/reassigned ${t.agent_id ?? t.previous_agent_id ?? 'unit'} on ${t.incident_id ?? ''}`;
  }
  if (t.event_type === 'HOSPITAL_DIVERT') {
    return `Diverted ${t.agent_id ?? 'amb'} → ${t.hospital_id ?? 'alt hospital'}`;
  }
  return t.reason_code;
}

export function RightDrawer({ activeMetrics, modeA, modeB, traces }: RightDrawerProps) {
  const m = activeMetrics ?? modeB ?? modeA;

  return (
    <aside className="flex flex-col gap-3 rounded-xl border border-slate-800 bg-slate-900/70 p-3 shadow-lg">
      {/* Live KPI Cards */}
      <div className="grid grid-cols-2 gap-2">
        <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-2.5">
          <div className="text-[10px] uppercase tracking-wider text-slate-400">Resolved</div>
          <div className="mt-0.5 font-mono text-base font-bold text-slate-100">
            {m ? `${m.resolved_incidents}/${m.total_incidents}` : '—'}
          </div>
        </div>
        <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-2.5">
          <div className="text-[10px] uppercase tracking-wider text-slate-400">Mean ETA</div>
          <div className="mt-0.5 font-mono text-base font-bold text-sky-300">
            {m ? `${m.mean_eta_s.toFixed(1)}s` : '—'}
          </div>
        </div>
        <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-2.5">
          <div className="text-[10px] uppercase tracking-wider text-slate-400">SLA %</div>
          <div className="mt-0.5 font-mono text-base font-bold text-emerald-400">
            {m ? `${(m.sla_compliance_rate * 100).toFixed(0)}%` : '—'}
          </div>
        </div>
        <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-2.5">
          <div className="text-[10px] uppercase tracking-wider text-slate-400">Preserved</div>
          <div className="mt-0.5 font-mono text-base font-bold text-violet-300">
            {m ? `${(m.cumulative_preserved_ratio * 100).toFixed(0)}%` : '—'}
          </div>
        </div>
      </div>

      {/* Baseline vs Multi-Agent Delta Chart */}
      <DeltaChart modeA={modeA} modeB={modeB} />

      {/* Decision Trace Feed */}
      <div className="flex flex-1 flex-col rounded-lg border border-slate-800 bg-slate-950/60 p-2.5">
        <div className="mb-2 flex items-center justify-between">
          <h3 className="text-xs font-semibold text-slate-200">Decision Trace Feed</h3>
          <span className="font-mono text-[10px] text-slate-400">{traces.length} events</span>
        </div>
        <div className="max-h-[300px] space-y-1.5 overflow-y-auto pr-1 text-[11px]">
          {traces.length === 0 ? (
            <div className="py-6 text-center text-slate-500">
              Press Play, Step, or Compare to stream decision traces.
            </div>
          ) : (
            traces
              .slice()
              .reverse()
              .map((t) => (
                <div
                  key={t.event_id}
                  className="space-y-1 rounded-md border border-slate-800/80 bg-slate-900/70 px-2 py-1.5"
                >
                  <div className="flex items-center justify-between gap-1">
                    <span
                      className={`rounded border px-1.5 py-0.5 text-[9px] font-semibold ${
                        BADGE_CLASS[t.event_type] ?? 'bg-slate-700/40 text-slate-300 border-slate-600'
                      }`}
                    >
                      {t.reason_code}
                    </span>
                    <span className="font-mono text-[9.5px] text-slate-400">
                      t={t.sim_time_s.toFixed(0)}s
                    </span>
                  </div>
                  <div className="text-[10.5px] text-slate-200">{explainTrace(t)}</div>
                  <div className="flex items-center justify-between font-mono text-[9px] text-slate-500">
                    <span>replan {t.replan_latency_ms.toFixed(2)}ms</span>
                    <span>keep {(t.preserved_active_missions_ratio * 100).toFixed(0)}%</span>
                  </div>
                </div>
              ))
          )}
        </div>
      </div>
    </aside>
  );
}
