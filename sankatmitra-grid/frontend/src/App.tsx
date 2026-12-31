import { useEffect, useRef, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  Ban,
  BarChart3,
  Flame,
  Pause,
  Play,
  SkipForward,
  WifiOff,
  Zap,
} from 'lucide-react';
import {
  chaosAgentDown,
  chaosBlockRoad,
  chaosEscalateSeverity,
  chaosInjectIncident,
  fetchScenario,
  fetchScenarios,
  loadDemo90s,
  loadSim,
  pauseSim,
  playSim,
  runComparison,
  stepSim,
  subscribeLiveSSE,
} from './api/client';
import { NetworkCanvas } from './components/NetworkCanvas';
import { RightDrawer } from './components/RightDrawer';
import type {
  BenchmarkMetrics,
  ComparisonResult,
  DecisionTrace,
  ScenarioDefinition,
  SimMode,
  SimulationSnapshot,
} from './types/sankatmitra';

type ViewMode = 'MODE_A' | 'MODE_B' | 'SIDE_BY_SIDE';

export default function App() {
  const [scenarioIds, setScenarioIds] = useState<string[]>([]);
  const [selectedScenarioId, setSelectedScenarioId] = useState<string>('');
  const [seed, setSeed] = useState<number>(101);
  const [viewMode, setViewMode] = useState<ViewMode>('MODE_B');
  const [scenario, setScenario] = useState<ScenarioDefinition | null>(null);
  const [liveSnapshot, setLiveSnapshot] = useState<SimulationSnapshot | null>(null);
  const [liveMetrics, setLiveMetrics] = useState<BenchmarkMetrics | null>(null);
  const [modeASnap, setModeASnap] = useState<SimulationSnapshot | null>(null);
  const [modeBSnap, setModeBSnap] = useState<SimulationSnapshot | null>(null);
  const [modeAMetrics, setModeAMetrics] = useState<BenchmarkMetrics | null>(null);
  const [modeBMetrics, setModeBMetrics] = useState<BenchmarkMetrics | null>(null);
  const [comparison, setComparison] = useState<ComparisonResult | null>(null);
  const [traces, setTraces] = useState<DecisionTrace[]>([]);
  const [playing, setPlaying] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const stopStreamRef = useRef<(() => void) | null>(null);

  const activeSimMode: SimMode = viewMode === 'MODE_A' ? 'MODE_A' : 'MODE_B';

  useEffect(() => {
    fetchScenarios()
      .then((ids) => {
        setScenarioIds(ids);
        if (ids.length > 0) setSelectedScenarioId(ids[0]);
      })
      .catch((e) => setError(String(e)));
  }, []);

  const applyDualState = (payload: {
    snapshot?: SimulationSnapshot;
    metrics?: BenchmarkMetrics;
    mode_a_snapshot?: SimulationSnapshot;
    mode_b_snapshot?: SimulationSnapshot;
    mode_a_metrics?: BenchmarkMetrics;
    mode_b_metrics?: BenchmarkMetrics;
  }) => {
    if (payload.snapshot) setLiveSnapshot(payload.snapshot);
    if (payload.metrics) setLiveMetrics(payload.metrics);
    if (payload.mode_a_snapshot) setModeASnap(payload.mode_a_snapshot);
    if (payload.mode_b_snapshot) setModeBSnap(payload.mode_b_snapshot);
    if (payload.mode_a_metrics) setModeAMetrics(payload.mode_a_metrics);
    if (payload.mode_b_metrics) setModeBMetrics(payload.mode_b_metrics);
  };

  useEffect(() => {
    if (!selectedScenarioId) return;
    stopStreamRef.current?.();
    stopStreamRef.current = null;
    setPlaying(false);
    setComparison(null);
    setTraces([]);
    setLiveSnapshot(null);
    setLiveMetrics(null);
    setModeASnap(null);
    setModeBSnap(null);
    setModeAMetrics(null);
    setModeBMetrics(null);
    fetchScenario(selectedScenarioId)
      .then(async (sc) => {
        setScenario(sc);
        setSeed(sc.default_seed);
        setError(null);
        // Pre-load live session quietly if backend is up
        try {
          const st = await loadSim(selectedScenarioId, activeSimMode, sc.default_seed);
          applyDualState(st);
        } catch {
          // Ignore until user triggers action
        }
      })
      .catch((e) => setError(String(e)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedScenarioId]);

  const ensureLoadedAndSubscribe = async () => {
    if (!liveSnapshot) {
      const st = await loadSim(selectedScenarioId, activeSimMode, seed);
      applyDualState(st);
    }
    if (!stopStreamRef.current) {
      stopStreamRef.current = subscribeLiveSSE({
        onState: (st) => {
          applyDualState(st);
          setPlaying(st.playing);
        },
        onSnapshot: (msg) => {
          applyDualState({
            snapshot: msg.data,
            metrics: msg.metrics,
            mode_a_snapshot: msg.mode_a_snapshot,
            mode_b_snapshot: msg.mode_b_snapshot,
            mode_a_metrics: msg.mode_a_metrics,
            mode_b_metrics: msg.mode_b_metrics,
          });
          if (msg.data.recent_traces.length > 0) {
            setTraces((prev) => {
              const seen = new Set(prev.map((x) => x.event_id));
              const fresh = msg.data.recent_traces.filter((x) => !seen.has(x.event_id));
              return fresh.length > 0 ? [...prev, ...fresh] : prev;
            });
          }
        },
        onChaos: (payload) => {
          applyDualState(payload);
          setTraces((prev) => [...prev, payload.trace]);
        },
        onError: () => {
          stopStreamRef.current = null;
        },
      });
    }
  };

  const handleStartDemo90s = async () => {
    try {
      setError(null);
      stopStreamRef.current?.();
      stopStreamRef.current = null;
      setSelectedScenarioId('demo_90s');
      setViewMode('MODE_B');
      setTraces([]);
      const st = await loadDemo90s('MODE_B', 42);
      applyDualState(st);
      setSeed(42);
      await ensureLoadedAndSubscribe();
      await playSim(450);
      setPlaying(true);
    } catch (e) {
      setError(String(e));
    }
  };

  const handlePlayPause = async () => {
    try {
      setError(null);
      if (playing) {
        await pauseSim();
        setPlaying(false);
      } else {
        await ensureLoadedAndSubscribe();
        await playSim(350);
        setPlaying(true);
      }
    } catch (e) {
      setError(String(e));
    }
  };

  const handleStep = async () => {
    try {
      setError(null);
      await ensureLoadedAndSubscribe();
      const st = await stepSim(5);
      applyDualState(st);
      if (st.snapshot.recent_traces.length > 0) {
        setTraces((prev) => {
          const seen = new Set(prev.map((x) => x.event_id));
          const fresh = st.snapshot.recent_traces.filter((x) => !seen.has(x.event_id));
          return fresh.length > 0 ? [...prev, ...fresh] : prev;
        });
      }
    } catch (e) {
      setError(String(e));
    }
  };

  const handleCompare = async () => {
    if (!selectedScenarioId) return;
    setLoading(true);
    setError(null);
    try {
      await pauseSim().catch(() => undefined);
      setPlaying(false);
      const res = await runComparison(selectedScenarioId, seed);
      setComparison(res);
      setTraces(activeSimMode === 'MODE_A' ? res.mode_a_traces : res.mode_b_traces);
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  };

  // 1-Click Chaos Handlers (never reset world state)
  const onBlockRoad = async () => {
    const edge = (liveSnapshot?.edges ?? scenario?.edges ?? []).find((e) => !e.blocked);
    if (!edge) return;
    try {
      await ensureLoadedAndSubscribe();
      const res = await chaosBlockRoad(edge.edge_id);
      applyDualState(res.state ?? res);
      setTraces((prev) => [...prev, res.trace]);
    } catch (e) {
      setError(String(e));
    }
  };

  const onAgentOffline = async () => {
    const ag = (liveSnapshot?.agents ?? scenario?.agents ?? []).find(
      (a) => a.status !== 'OFFLINE'
    );
    if (!ag) return;
    try {
      await ensureLoadedAndSubscribe();
      const res = await chaosAgentDown(ag.agent_id);
      applyDualState(res.state ?? res);
      setTraces((prev) => [...prev, res.trace]);
    } catch (e) {
      setError(String(e));
    }
  };

  const onNewCriticalIncident = async () => {
    const nodes = liveSnapshot?.nodes ?? scenario?.nodes ?? [];
    if (nodes.length === 0) return;
    const node = nodes[Math.floor(nodes.length / 2)];
    try {
      await ensureLoadedAndSubscribe();
      const res = await chaosInjectIncident(node.node_id, 4);
      applyDualState(res.state ?? res);
      setTraces((prev) => [...prev, res.trace]);
    } catch (e) {
      setError(String(e));
    }
  };

  const onEscalateSeverity = async () => {
    const inc = (liveSnapshot?.incidents ?? scenario?.incidents ?? []).find(
      (i) => i.status !== 'RESOLVED' && i.severity < 4
    );
    if (!inc) return;
    try {
      await ensureLoadedAndSubscribe();
      const res = await chaosEscalateSeverity(inc.incident_id, 4);
      applyDualState(res.state ?? res);
      setTraces((prev) => [...prev, res.trace]);
    } catch (e) {
      setError(String(e));
    }
  };

  const displaySnap = liveSnapshot;
  const nodes = displaySnap?.nodes ?? scenario?.nodes ?? [];
  const edges = displaySnap?.edges ?? scenario?.edges ?? [];
  const hospitals = displaySnap?.hospitals ?? scenario?.hospitals ?? [];
  const agents = displaySnap?.agents ?? scenario?.agents ?? [];
  const incidents = displaySnap?.incidents ?? scenario?.incidents ?? [];

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      {/* Top Control Bar */}
      <header className="sticky top-0 z-20 border-b border-slate-800 bg-slate-900/90 px-4 py-2.5 backdrop-blur">
        <div className="mx-auto flex max-w-[1600px] flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-sky-500/20 text-sky-400">
              <Activity className="h-4.5 w-4.5" />
            </div>
            <div>
              <h1 className="text-sm font-bold tracking-tight text-slate-100">SankatMitra Grid</h1>
              <p className="text-[10px] text-slate-400">Chakravyuh 2.0 • GITACVPS003</p>
            </div>
          </div>

          {/* Scenario, Seed, Mode Toggle, Play/Pause/Step */}
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <select
              value={selectedScenarioId}
              onChange={(e) => setSelectedScenarioId(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-slate-200 focus:border-sky-500 focus:outline-none"
            >
              {scenarioIds.map((id) => (
                <option key={id} value={id}>
                  {id}
                </option>
              ))}
            </select>

            <label className="flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-slate-300">
              <span className="text-[10px] uppercase text-slate-500">Seed</span>
              <input
                type="number"
                value={seed}
                onChange={(e) => setSeed(Number(e.target.value) || 0)}
                className="w-14 bg-transparent font-mono text-slate-100 focus:outline-none"
              />
            </label>

            <div className="flex overflow-hidden rounded-lg border border-slate-700">
              {([
                ['MODE_A', 'Mode A'],
                ['MODE_B', 'Mode B'],
                ['SIDE_BY_SIDE', 'Side-by-Side'],
              ] as [ViewMode, string][]).map(([vm, label]) => (
                <button
                  key={vm}
                  onClick={() => setViewMode(vm)}
                  className={`px-2.5 py-1.5 font-semibold transition ${
                    viewMode === vm
                      ? 'bg-sky-600 text-white'
                      : 'bg-slate-950 text-slate-400 hover:text-slate-200'
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>

            <button
              onClick={handlePlayPause}
              className={`flex items-center gap-1 rounded-lg px-2.5 py-1.5 font-semibold text-white ${
                playing ? 'bg-amber-600 hover:bg-amber-500' : 'bg-emerald-600 hover:bg-emerald-500'
              }`}
            >
              {playing ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
              {playing ? 'Pause' : 'Play'}
            </button>

            <button
              onClick={handleStep}
              className="flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-slate-200 hover:border-slate-500"
            >
              <SkipForward className="h-3.5 w-3.5" />
              Step
            </button>

            <button
              onClick={handleStartDemo90s}
              className="flex items-center gap-1 rounded-lg bg-violet-600 px-2.5 py-1.5 font-semibold text-white hover:bg-violet-500"
            >
              <Zap className="h-3.5 w-3.5" />
              90s Demo
            </button>

            <button
              onClick={handleCompare}
              disabled={loading || !selectedScenarioId}
              className="flex items-center gap-1 rounded-lg bg-indigo-600 px-2.5 py-1.5 font-semibold text-white hover:bg-indigo-500 disabled:opacity-50"
            >
              <BarChart3 className="h-3.5 w-3.5" />
              {loading ? 'Running…' : 'Compare A vs B'}
            </button>
          </div>

          {/* 1-Click Chaos Buttons */}
          <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
            <span className="mr-1 text-[10px] font-semibold uppercase tracking-wider text-rose-400">
              Chaos:
            </span>
            <button
              onClick={onBlockRoad}
              className="flex items-center gap-1 rounded-md border border-red-500/40 bg-red-950/60 px-2 py-1 text-red-200 hover:bg-red-900/70"
            >
              <Ban className="h-3 w-3" /> Block Road
            </button>
            <button
              onClick={onAgentOffline}
              className="flex items-center gap-1 rounded-md border border-slate-600 bg-slate-800/80 px-2 py-1 text-slate-200 hover:bg-slate-700"
            >
              <WifiOff className="h-3 w-3" /> Agent Offline
            </button>
            <button
              onClick={onNewCriticalIncident}
              className="flex items-center gap-1 rounded-md border border-orange-500/40 bg-orange-950/60 px-2 py-1 text-orange-200 hover:bg-orange-900/70"
            >
              <Flame className="h-3 w-3" /> Critical Incident
            </button>
            <button
              onClick={onEscalateSeverity}
              className="flex items-center gap-1 rounded-md border border-amber-500/40 bg-amber-950/60 px-2 py-1 text-amber-200 hover:bg-amber-900/70"
            >
              <AlertTriangle className="h-3 w-3" /> Escalate
            </button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-[1600px] space-y-3 px-4 py-4">
        {error && (
          <div className="rounded-lg border border-red-500/40 bg-red-950/50 px-3 py-2 text-xs text-red-200">
            {error}
          </div>
        )}

        <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
          {/* Map / Graph Stage */}
          <div className="xl:col-span-8">
            {viewMode === 'SIDE_BY_SIDE' ? (
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                <div className="space-y-2">
                  <NetworkCanvas
                    title="Mode A (Nearest Baseline)"
                    nodes={(modeASnap ?? comparison?.mode_a_final_snapshot)?.nodes ?? nodes}
                    edges={(modeASnap ?? comparison?.mode_a_final_snapshot)?.edges ?? edges}
                    hospitals={(modeASnap ?? comparison?.mode_a_final_snapshot)?.hospitals ?? hospitals}
                    agents={(modeASnap ?? comparison?.mode_a_final_snapshot)?.agents ?? agents}
                    incidents={(modeASnap ?? comparison?.mode_a_final_snapshot)?.incidents ?? incidents}
                    simTimeS={(modeASnap ?? comparison?.mode_a_final_snapshot)?.sim_time_s ?? 0}
                    compact
                  />
                  <div className="grid grid-cols-4 gap-1.5 rounded-lg border border-slate-800 bg-slate-900/70 p-2 text-center text-[10px]">
                    <div><div className="text-slate-500">RES</div><div className="font-mono font-bold text-slate-200">{(modeAMetrics ?? comparison?.mode_a) ? `${(modeAMetrics ?? comparison!.mode_a).resolved_incidents}/${(modeAMetrics ?? comparison!.mode_a).total_incidents}` : '—'}</div></div>
                    <div><div className="text-slate-500">ETA</div><div className="font-mono font-bold text-sky-300">{(modeAMetrics ?? comparison?.mode_a) ? `${(modeAMetrics ?? comparison!.mode_a).mean_eta_s.toFixed(1)}s` : '—'}</div></div>
                    <div><div className="text-slate-500">SLA</div><div className="font-mono font-bold text-emerald-400">{(modeAMetrics ?? comparison?.mode_a) ? `${((modeAMetrics ?? comparison!.mode_a).sla_compliance_rate * 100).toFixed(0)}%` : '—'}</div></div>
                    <div><div className="text-slate-500">KEEP</div><div className="font-mono font-bold text-violet-300">{(modeAMetrics ?? comparison?.mode_a) ? `${((modeAMetrics ?? comparison!.mode_a).cumulative_preserved_ratio * 100).toFixed(0)}%` : '—'}</div></div>
                  </div>
                </div>
                <div className="space-y-2">
                  <NetworkCanvas
                    title="Mode B (Multi-Agent Auction)"
                    nodes={(modeBSnap ?? comparison?.mode_b_final_snapshot)?.nodes ?? nodes}
                    edges={(modeBSnap ?? comparison?.mode_b_final_snapshot)?.edges ?? edges}
                    hospitals={(modeBSnap ?? comparison?.mode_b_final_snapshot)?.hospitals ?? hospitals}
                    agents={(modeBSnap ?? comparison?.mode_b_final_snapshot)?.agents ?? agents}
                    incidents={(modeBSnap ?? comparison?.mode_b_final_snapshot)?.incidents ?? incidents}
                    simTimeS={(modeBSnap ?? comparison?.mode_b_final_snapshot)?.sim_time_s ?? 0}
                    compact
                  />
                  <div className="grid grid-cols-4 gap-1.5 rounded-lg border border-slate-800 bg-slate-900/70 p-2 text-center text-[10px]">
                    <div><div className="text-slate-500">RES</div><div className="font-mono font-bold text-slate-200">{(modeBMetrics ?? comparison?.mode_b) ? `${(modeBMetrics ?? comparison!.mode_b).resolved_incidents}/${(modeBMetrics ?? comparison!.mode_b).total_incidents}` : '—'}</div></div>
                    <div><div className="text-slate-500">ETA</div><div className="font-mono font-bold text-sky-300">{(modeBMetrics ?? comparison?.mode_b) ? `${(modeBMetrics ?? comparison!.mode_b).mean_eta_s.toFixed(1)}s` : '—'}</div></div>
                    <div><div className="text-slate-500">SLA</div><div className="font-mono font-bold text-emerald-400">{(modeBMetrics ?? comparison?.mode_b) ? `${((modeBMetrics ?? comparison!.mode_b).sla_compliance_rate * 100).toFixed(0)}%` : '—'}</div></div>
                    <div><div className="text-slate-500">KEEP</div><div className="font-mono font-bold text-violet-300">{(modeBMetrics ?? comparison?.mode_b) ? `${((modeBMetrics ?? comparison!.mode_b).cumulative_preserved_ratio * 100).toFixed(0)}%` : '—'}</div></div>
                  </div>
                </div>
              </div>
            ) : (
              <NetworkCanvas
                title={viewMode === 'MODE_A' ? 'Mode A — Baseline Nearest' : 'Mode B — Multi-Agent Coordinator'}
                nodes={(viewMode === 'MODE_A' ? (modeASnap ?? comparison?.mode_a_final_snapshot) : (modeBSnap ?? comparison?.mode_b_final_snapshot))?.nodes ?? nodes}
                edges={(viewMode === 'MODE_A' ? (modeASnap ?? comparison?.mode_a_final_snapshot) : (modeBSnap ?? comparison?.mode_b_final_snapshot))?.edges ?? edges}
                hospitals={(viewMode === 'MODE_A' ? (modeASnap ?? comparison?.mode_a_final_snapshot) : (modeBSnap ?? comparison?.mode_b_final_snapshot))?.hospitals ?? hospitals}
                agents={(viewMode === 'MODE_A' ? (modeASnap ?? comparison?.mode_a_final_snapshot) : (modeBSnap ?? comparison?.mode_b_final_snapshot))?.agents ?? agents}
                incidents={(viewMode === 'MODE_A' ? (modeASnap ?? comparison?.mode_a_final_snapshot) : (modeBSnap ?? comparison?.mode_b_final_snapshot))?.incidents ?? incidents}
                simTimeS={(viewMode === 'MODE_A' ? modeASnap?.sim_time_s : modeBSnap?.sim_time_s) ?? displaySnap?.sim_time_s ?? 0}
              />
            )}
          </div>

          {/* Right Drawer: KPIs + Delta Chart + Decision Trace Feed */}
          <div className="xl:col-span-4">
            <RightDrawer
              activeMetrics={viewMode === 'MODE_A' ? (modeAMetrics ?? liveMetrics) : (modeBMetrics ?? liveMetrics)}
              modeA={modeAMetrics ?? comparison?.mode_a ?? null}
              modeB={modeBMetrics ?? comparison?.mode_b ?? null}
              traces={traces}
            />
          </div>
        </div>
      </main>
    </div>
  );
}
