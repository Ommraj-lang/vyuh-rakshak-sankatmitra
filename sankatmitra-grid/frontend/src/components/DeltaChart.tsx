import type { BenchmarkMetrics } from '../types/sankatmitra';

interface DeltaChartProps {
  modeA: BenchmarkMetrics | null;
  modeB: BenchmarkMetrics | null;
}

interface BarItem {
  label: string;
  aVal: number;
  bVal: number;
  unit: string;
  lowerIsBetter?: boolean;
}

export function DeltaChart({ modeA, modeB }: DeltaChartProps) {
  if (!modeA || !modeB) {
    return (
      <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3 text-xs text-slate-500">
        Click <span className="text-slate-300 font-semibold">Compare A vs B</span> to view Baseline vs Multi-Agent delta chart.
      </div>
    );
  }

  const items: BarItem[] = [
    { label: 'Mean ETA', aVal: modeA.mean_eta_s, bVal: modeB.mean_eta_s, unit: 's', lowerIsBetter: true },
    { label: 'P95 ETA', aVal: modeA.p95_eta_s, bVal: modeB.p95_eta_s, unit: 's', lowerIsBetter: true },
    {
      label: 'Sev-Weighted',
      aVal: modeA.severity_weighted_response_s,
      bVal: modeB.severity_weighted_response_s,
      unit: 's',
      lowerIsBetter: true,
    },
    {
      label: 'SLA Rate',
      aVal: modeA.sla_compliance_rate * 100,
      bVal: modeB.sla_compliance_rate * 100,
      unit: '%',
    },
    {
      label: 'Preserved',
      aVal: modeA.cumulative_preserved_ratio * 100,
      bVal: modeB.cumulative_preserved_ratio * 100,
      unit: '%',
    },
  ];

  return (
    <div className="space-y-2.5 rounded-lg border border-slate-800 bg-slate-950/60 p-3">
      <div className="flex items-center justify-between text-[11px]">
        <span className="font-semibold text-slate-200">Baseline (A) vs Multi-Agent (B)</span>
        <div className="flex items-center gap-2 text-[10px]">
          <span className="flex items-center gap-1 text-slate-400">
            <span className="inline-block h-2 w-2 rounded bg-slate-500" /> A
          </span>
          <span className="flex items-center gap-1 text-emerald-400">
            <span className="inline-block h-2 w-2 rounded bg-emerald-500" /> B
          </span>
        </div>
      </div>

      {items.map((item) => {
        const maxVal = Math.max(1, item.aVal, item.bVal);
        const wA = Math.min(100, (item.aVal / maxVal) * 100);
        const wB = Math.min(100, (item.bVal / maxVal) * 100);
        const delta = item.bVal - item.aVal;
        const improved = item.lowerIsBetter ? delta < 0 : delta > 0;
        const deltaStr = `${delta > 0 ? '+' : ''}${delta.toFixed(1)}${item.unit}`;

        return (
          <div key={item.label} className="space-y-1">
            <div className="flex items-center justify-between text-[10px]">
              <span className="text-slate-300">{item.label}</span>
              <span className={`font-mono ${improved ? 'text-emerald-400' : 'text-slate-400'}`}>
                {deltaStr}
              </span>
            </div>
            <div className="space-y-0.5">
              <div className="flex items-center gap-1.5">
                <div className="h-2 flex-1 overflow-hidden rounded bg-slate-900">
                  <div className="h-full rounded bg-slate-500" style={{ width: `${wA}%` }} />
                </div>
                <span className="w-11 text-right font-mono text-[9px] text-slate-400">
                  {item.aVal.toFixed(1)}
                  {item.unit}
                </span>
              </div>
              <div className="flex items-center gap-1.5">
                <div className="h-2 flex-1 overflow-hidden rounded bg-slate-900">
                  <div
                    className={`h-full rounded ${improved ? 'bg-emerald-500' : 'bg-sky-500'}`}
                    style={{ width: `${wB}%` }}
                  />
                </div>
                <span className="w-11 text-right font-mono text-[9px] text-slate-200">
                  {item.bVal.toFixed(1)}
                  {item.unit}
                </span>
              </div>
            </div>
          </div>
        );
      })}
    </div>
  );
}
