import type { DecisionTrace } from '../types/sankatmitra';

interface TraceLogProps {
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

export function TraceLog({ traces }: TraceLogProps) {
  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 shadow-lg">
      <div className="mb-2 flex items-center justify-between">
        <h2 className="text-sm font-semibold text-slate-200">DecisionTrace Audit Log</h2>
        <span className="text-xs text-slate-400">{traces.length} events</span>
      </div>
      <div className="max-h-64 space-y-1.5 overflow-y-auto pr-1 text-xs">
        {traces.length === 0 ? (
          <div className="py-6 text-center text-slate-500">No trace events recorded yet.</div>
        ) : (
          traces
            .slice()
            .reverse()
            .map((t) => (
              <div
                key={t.event_id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800/80 bg-slate-950/70 px-2.5 py-1.5"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-mono text-[11px] text-slate-400">
                    t={t.sim_time_s.toFixed(0)}s
                  </span>
                  <span
                    className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${
                      BADGE_CLASS[t.event_type] ?? 'bg-slate-700/40 text-slate-300 border-slate-600'
                    }`}
                  >
                    {t.reason_code}
                  </span>
                  {t.incident_id && (
                    <span className="font-mono text-slate-300">{t.incident_id}</span>
                  )}
                  {t.agent_id && (
                    <span className="font-mono text-sky-300">→ {t.agent_id}</span>
                  )}
                  {t.hospital_id && (
                    <span className="font-mono text-cyan-300">[{t.hospital_id}]</span>
                  )}
                </div>
                <div className="flex items-center gap-3 font-mono text-[10px] text-slate-400">
                  <span>lat {t.replan_latency_ms.toFixed(2)}ms</span>
                  <span>keep {(t.preserved_active_missions_ratio * 100).toFixed(0)}%</span>
                </div>
              </div>
            ))
        )}
      </div>
    </div>
  );
}
