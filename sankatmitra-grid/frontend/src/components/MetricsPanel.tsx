import type { BenchmarkMetrics } from '../types/sankatmitra';

interface MetricsPanelProps {
  modeA: BenchmarkMetrics | null;
  modeB: BenchmarkMetrics | null;
}

interface RowDef {
  label: string;
  a: string;
  b: string;
  highlight?: 'lower' | 'higher';
  rawA?: number;
  rawB?: number;
}

export function MetricsPanel({ modeA, modeB }: MetricsPanelProps) {
  if (!modeA && !modeB) {
    return (
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 text-sm text-slate-400">
        Run a comparison to inspect Mode A vs Mode B deterministic KPIs.
      </div>
    );
  }

  const rows: RowDef[] = [
    {
      label: 'Resolved / Total',
      a: modeA ? `${modeA.resolved_incidents} / ${modeA.total_incidents}` : '—',
      b: modeB ? `${modeB.resolved_incidents} / ${modeB.total_incidents}` : '—',
      highlight: 'higher',
      rawA: modeA?.resolved_incidents,
      rawB: modeB?.resolved_incidents,
    },
    {
      label: 'Mean ETA (s)',
      a: modeA ? `${modeA.mean_eta_s.toFixed(1)}s` : '—',
      b: modeB ? `${modeB.mean_eta_s.toFixed(1)}s` : '—',
      highlight: 'lower',
      rawA: modeA?.mean_eta_s,
      rawB: modeB?.mean_eta_s,
    },
    {
      label: 'P95 ETA (s)',
      a: modeA ? `${modeA.p95_eta_s.toFixed(1)}s` : '—',
      b: modeB ? `${modeB.p95_eta_s.toFixed(1)}s` : '—',
      highlight: 'lower',
      rawA: modeA?.p95_eta_s,
      rawB: modeB?.p95_eta_s,
    },
    {
      label: 'Severity-Weighted (s)',
      a: modeA ? `${modeA.severity_weighted_response_s.toFixed(1)}s` : '—',
      b: modeB ? `${modeB.severity_weighted_response_s.toFixed(1)}s` : '—',
      highlight: 'lower',
      rawA: modeA?.severity_weighted_response_s,
      rawB: modeB?.severity_weighted_response_s,
    },
    {
      label: 'SLA Compliance',
      a: modeA ? `${(modeA.sla_compliance_rate * 100).toFixed(1)}%` : '—',
      b: modeB ? `${(modeB.sla_compliance_rate * 100).toFixed(1)}%` : '—',
      highlight: 'higher',
      rawA: modeA?.sla_compliance_rate,
      rawB: modeB?.sla_compliance_rate,
    },
    {
      label: 'Preserved Ratio',
      a: modeA ? `${(modeA.cumulative_preserved_ratio * 100).toFixed(1)}%` : '—',
      b: modeB ? `${(modeB.cumulative_preserved_ratio * 100).toFixed(1)}%` : '—',
      highlight: 'higher',
      rawA: modeA?.cumulative_preserved_ratio,
      rawB: modeB?.cumulative_preserved_ratio,
    },
    {
      label: 'Re-plan Latency (avg)',
      a: modeA ? `${modeA.mean_replan_latency_ms.toFixed(2)} ms` : '—',
      b: modeB ? `${modeB.mean_replan_latency_ms.toFixed(2)} ms` : '—',
    },
    {
      label: 'Reassignments / Preempts',
      a: modeA ? `${modeA.total_reassignments} / ${modeA.total_preemptions}` : '—',
      b: modeB ? `${modeB.total_reassignments} / ${modeB.total_preemptions}` : '—',
    },
    {
      label: 'Hospital Diverts / Overflows',
      a: modeA ? `${modeA.hospital_diverts} / ${modeA.hospital_overflows}` : '—',
      b: modeB ? `${modeB.hospital_diverts} / ${modeB.hospital_overflows}` : '—',
    },
  ];

  const bBetter = (r: RowDef) => {
    if (r.rawA === undefined || r.rawB === undefined || !r.highlight) return false;
    return r.highlight === 'lower' ? r.rawB < r.rawA : r.rawB > r.rawA;
  };

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 shadow-lg">
      <h2 className="mb-3 text-sm font-semibold text-slate-200">
        Benchmark Comparison (Mode A Baseline vs Mode B Auction/Re-planner)
      </h2>
      <div className="overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead>
            <tr className="border-b border-slate-800 text-slate-400">
              <th className="py-1.5 pr-2 font-medium">Metric</th>
              <th className="py-1.5 px-2 font-medium">Mode A (Nearest)</th>
              <th className="py-1.5 pl-2 font-medium">Mode B (Auction)</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/60">
            {rows.map((r) => (
              <tr key={r.label}>
                <td className="py-1.5 pr-2 text-slate-300">{r.label}</td>
                <td className="py-1.5 px-2 font-mono text-slate-300">{r.a}</td>
                <td
                  className={`py-1.5 pl-2 font-mono ${
                    bBetter(r) ? 'font-semibold text-emerald-400' : 'text-sky-300'
                  }`}
                >
                  {r.b}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {(modeA || modeB) && (
        <div className="mt-3 space-y-1 border-t border-slate-800 pt-2 text-[10px] font-mono text-slate-400">
          {modeA && <div>Mode A SHA-256: {modeA.determinism_sha256.slice(0, 16)}…</div>}
          {modeB && <div>Mode B SHA-256: {modeB.determinism_sha256.slice(0, 16)}…</div>}
        </div>
      )}
    </div>
  );
}
