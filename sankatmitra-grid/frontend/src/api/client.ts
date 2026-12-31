import type {
  BenchmarkMetrics,
  ComparisonResult,
  DecisionTrace,
  ScenarioDefinition,
  SimMode,
  SimulationSnapshot,
} from '../types/sankatmitra';

export interface LiveStateResponse {
  playing: boolean;
  interval_ms: number;
  tick_count: number;
  done: boolean;
  snapshot: SimulationSnapshot;
  metrics: BenchmarkMetrics;
  mode_a_snapshot?: SimulationSnapshot;
  mode_b_snapshot?: SimulationSnapshot;
  mode_a_metrics?: BenchmarkMetrics;
  mode_b_metrics?: BenchmarkMetrics;
}

export interface StreamSnapshotPayload {
  type: 'snapshot';
  data: SimulationSnapshot;
  metrics?: BenchmarkMetrics;
  mode_a_snapshot?: SimulationSnapshot;
  mode_b_snapshot?: SimulationSnapshot;
  mode_a_metrics?: BenchmarkMetrics;
  mode_b_metrics?: BenchmarkMetrics;
}

export interface ChaosResponse {
  trace: DecisionTrace;
  snapshot: SimulationSnapshot;
  metrics?: BenchmarkMetrics;
  state?: LiveStateResponse;
  mode_a_snapshot?: SimulationSnapshot;
  mode_b_snapshot?: SimulationSnapshot;
  mode_a_metrics?: BenchmarkMetrics;
  mode_b_metrics?: BenchmarkMetrics;
}

export async function fetchScenarios(): Promise<string[]> {
  const res = await fetch('/api/scenarios');
  if (!res.ok) throw new Error(`Failed to fetch scenarios: ${res.status}`);
  return res.json();
}

export async function fetchScenario(scenarioId: string): Promise<ScenarioDefinition> {
  const res = await fetch(`/api/scenarios/${encodeURIComponent(scenarioId)}`);
  if (!res.ok) throw new Error(`Failed to fetch scenario '${scenarioId}': ${res.status}`);
  return res.json();
}

export async function runComparison(
  scenarioId: string,
  seed?: number
): Promise<ComparisonResult> {
  const params = new URLSearchParams({ scenario_id: scenarioId, include_traces: 'true' });
  if (seed !== undefined) params.set('seed', String(seed));
  const res = await fetch(`/api/compare?${params.toString()}`, { method: 'POST' });
  if (!res.ok) throw new Error(`Comparison failed: ${res.status}`);
  return res.json();
}

export async function loadSim(
  scenarioId: string,
  mode: SimMode,
  seed?: number
): Promise<LiveStateResponse> {
  const res = await fetch('/api/sim/load', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ scenario_id: scenarioId, mode, seed }),
  });
  if (!res.ok) throw new Error(`Load failed: ${res.status}`);
  return res.json();
}

export async function stepSim(ticks = 1): Promise<LiveStateResponse> {
  const res = await fetch('/api/sim/step', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ticks }),
  });
  if (!res.ok) throw new Error(`Step failed: ${res.status}`);
  return res.json();
}

export async function playSim(intervalMs = 350): Promise<{ playing: boolean }> {
  const res = await fetch('/api/sim/play', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ interval_ms: intervalMs }),
  });
  if (!res.ok) throw new Error(`Play failed: ${res.status}`);
  return res.json();
}

export async function pauseSim(): Promise<{ playing: boolean }> {
  const res = await fetch('/api/sim/pause', { method: 'POST' });
  if (!res.ok) throw new Error(`Pause failed: ${res.status}`);
  return res.json();
}

export async function chaosBlockRoad(edgeId: string): Promise<ChaosResponse> {
  const res = await fetch('/api/sim/chaos/block_road', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ edge_id: edgeId, blocked: true, description: 'Operator 1-click road block' }),
  });
  if (!res.ok) throw new Error(`Block road failed: ${res.status}`);
  return res.json();
}

export async function chaosAgentDown(agentId: string): Promise<ChaosResponse> {
  const res = await fetch('/api/sim/chaos/agent_down', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ agent_id: agentId, restore: false, description: 'Operator 1-click agent offline' }),
  });
  if (!res.ok) throw new Error(`Agent down failed: ${res.status}`);
  return res.json();
}

export async function chaosInjectIncident(
  nodeId: string,
  severity: 1 | 2 | 3 | 4 = 4
): Promise<ChaosResponse> {
  const res = await fetch('/api/sim/chaos/inject_incident', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      node_id: nodeId,
      severity,
      category: 'medical_emergency',
      required_capabilities: { medical: 1 },
      requires_hospital_bed: true,
      patient_count: 2,
      sla_deadline_s: 90,
      service_duration_s: 20,
      description: 'Operator 1-click critical incident',
    }),
  });
  if (!res.ok) throw new Error(`Inject incident failed: ${res.status}`);
  return res.json();
}

export async function chaosEscalateSeverity(
  incidentId: string,
  newSeverity: 1 | 2 | 3 | 4 = 4
): Promise<ChaosResponse> {
  const res = await fetch('/api/sim/chaos/escalate_severity', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      incident_id: incidentId,
      new_severity: newSeverity,
      sla_reduction_s: 25,
      description: 'Operator 1-click severity escalation',
    }),
  });
  if (!res.ok) throw new Error(`Escalate severity failed: ${res.status}`);
  return res.json();
}

export async function loadDemo90s(
  mode: SimMode = 'MODE_B',
  seed = 42
): Promise<LiveStateResponse> {
  const params = new URLSearchParams({ mode, seed: String(seed) });
  const res = await fetch(`/api/demo/load?${params.toString()}`, { method: 'POST' });
  if (!res.ok) throw new Error(`Demo load failed: ${res.status}`);
  return res.json();
}

export function subscribeLiveSSE(handlers: {
  onState: (state: LiveStateResponse) => void;
  onSnapshot: (msg: StreamSnapshotPayload) => void;
  onChaos: (payload: ChaosResponse) => void;
  onError: (err: unknown) => void;
}): () => void {
  let closed = false;
  let retries = 0;
  let timer: number | undefined;
  let source: EventSource | null = null;

  const connect = () => {
    if (closed) return;
    source = new EventSource('/api/sim/live/stream');
    source.onopen = () => {
      retries = 0;
    };
    source.addEventListener('state', (ev) => {
      const outer = JSON.parse((ev as MessageEvent).data) as LiveStateResponse | { data: LiveStateResponse };
      handlers.onState('data' in outer ? outer.data : outer);
    });
    source.addEventListener('snapshot', (ev) => {
      const msg = JSON.parse((ev as MessageEvent).data) as StreamSnapshotPayload;
      handlers.onSnapshot(msg);
    });
    source.addEventListener('chaos', (ev) => {
      const msg = JSON.parse((ev as MessageEvent).data) as ChaosResponse;
      handlers.onChaos(msg);
    });
    source.onerror = (err) => {
      source?.close();
      if (closed) return;
      if (retries < 5) {
        const delayMs = Math.min(8000, 500 * Math.pow(2, retries));
        retries += 1;
        timer = window.setTimeout(connect, delayMs);
      } else {
        handlers.onError(err);
      }
    };
  };

  connect();
  return () => {
    closed = true;
    if (timer !== undefined) window.clearTimeout(timer);
    source?.close();
  };
}

export function subscribeLiveWS(handlers: {
  onState: (state: LiveStateResponse) => void;
  onSnapshot: (snap: SimulationSnapshot) => void;
  onChaos: (payload: ChaosResponse) => void;
  onError: (err: unknown) => void;
}): () => void {
  let closed = false;
  let retries = 0;
  let timer: number | undefined;
  let ws: WebSocket | null = null;

  const connect = () => {
    if (closed) return;
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    ws = new WebSocket(`${proto}//${window.location.host}/ws/sim/live`);
    ws.onopen = () => {
      retries = 0;
    };
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data) as { type: string; data?: unknown; trace?: DecisionTrace; snapshot?: SimulationSnapshot };
      if (msg.type === 'state' && msg.data) handlers.onState(msg.data as LiveStateResponse);
      else if (msg.type === 'snapshot' && msg.data) handlers.onSnapshot(msg.data as SimulationSnapshot);
      else if (msg.type === 'chaos' && msg.trace && msg.snapshot) {
        handlers.onChaos({ trace: msg.trace, snapshot: msg.snapshot });
      }
    };
    ws.onerror = (err) => {
      if (retries >= 5) handlers.onError(err);
    };
    ws.onclose = () => {
      if (closed) return;
      if (retries < 5) {
        const delayMs = Math.min(8000, 500 * Math.pow(2, retries));
        retries += 1;
        timer = window.setTimeout(connect, delayMs);
      }
    };
  };

  connect();
  return () => {
    closed = true;
    if (timer !== undefined) window.clearTimeout(timer);
    ws?.close();
  };
}
