import { useMemo, useState } from 'react';
import type {
  Agent,
  AgentType,
  GraphNode,
  Hospital,
  Incident,
  RoadEdge,
} from '../types/sankatmitra';

interface NetworkCanvasProps {
  title?: string;
  nodes: GraphNode[];
  edges: RoadEdge[];
  hospitals: Hospital[];
  agents: Agent[];
  incidents: Incident[];
  simTimeS: number;
  compact?: boolean;
}

const AGENT_COLORS: Record<AgentType, string> = {
  ambulance: '#38bdf8',
  fire: '#f97316',
  drone: '#a78bfa',
  rescue_team: '#34d399',
  police: '#facc15',
  supply: '#94a3b8',
};

const AGENT_SHORT: Record<AgentType, string> = {
  ambulance: 'AMB',
  fire: 'FIR',
  drone: 'DRN',
  rescue_team: 'RES',
  police: 'POL',
  supply: 'SUP',
};

const SEVERITY_COLOR: Record<number, string> = {
  1: '#64748b',
  2: '#eab308',
  3: '#f97316',
  4: '#ef4444',
};

export function NetworkCanvas({
  title = 'Live Grid Canvas',
  nodes,
  edges,
  hospitals,
  agents,
  incidents,
  simTimeS,
  compact = false,
}: NetworkCanvasProps) {
  const [hoveredInfo, setHoveredInfo] = useState<string | null>(null);

  const nodeMap = useMemo(() => {
    const m = new Map<string, GraphNode>();
    for (const n of nodes) m.set(n.node_id, n);
    return m;
  }, [nodes]);

  const hospitalByNode = useMemo(() => {
    const m = new Map<string, Hospital>();
    for (const h of hospitals) m.set(h.node_id, h);
    return m;
  }, [hospitals]);

  const activeIncidentsByNode = useMemo(() => {
    const m = new Map<string, Incident[]>();
    for (const inc of incidents) {
      if (inc.status === 'RESOLVED') continue;
      const list = m.get(inc.node_id) ?? [];
      list.push(inc);
      m.set(inc.node_id, list);
    }
    return m;
  }, [incidents]);

  const px = (x: number) => 60 + (x / 100) * 780;
  const py = (y: number) => 45 + (y / 100) * 430;

  return (
    <div className="relative rounded-xl border border-slate-800 bg-slate-900/70 p-3 shadow-lg">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-400">
        <div className="flex flex-wrap items-center gap-3">
          <span className="font-semibold text-slate-100">{title}</span>
          {!compact && (
            <>
              <span className="flex items-center gap-1">
                <span className="inline-block h-2 w-4 rounded bg-slate-600" /> Clear
              </span>
              <span className="flex items-center gap-1">
                <span className="inline-block h-2 w-4 rounded bg-amber-500" /> Congested
              </span>
              <span className="flex items-center gap-1">
                <span className="inline-block h-2 w-4 rounded bg-red-500" /> Blocked
              </span>
              <span className="flex items-center gap-1">
                <span className="inline-block h-0.5 w-4 border-t-2 border-dashed border-violet-400" /> Drone
              </span>
            </>
          )}
        </div>
        <span className="rounded bg-slate-950 px-2 py-0.5 font-mono text-slate-200">
          t = {simTimeS.toFixed(0)}s
        </span>
      </div>

      <svg
        viewBox="0 0 900 520"
        className={`${compact ? 'h-[310px]' : 'h-[470px]'} w-full rounded-lg border border-slate-800/80 bg-slate-950`}
      >
        <defs>
          <pattern id={`grid-${title.replace(/\s+/g, '')}`} width="40" height="40" patternUnits="userSpaceOnUse">
            <path d="M 40 0 L 0 0 0 40" fill="none" stroke="#0f172a" strokeWidth="1" />
          </pattern>
        </defs>
        <rect width="900" height="520" fill={`url(#grid-${title.replace(/\s+/g, '')})`} />

        {/* Road Edges */}
        {edges.map((edge) => {
          const u = nodeMap.get(edge.from_node);
          const v = nodeMap.get(edge.to_node);
          if (!u || !v) return null;
          const x1 = px(u.x);
          const y1 = py(u.y);
          const x2 = px(v.x);
          const y2 = py(v.y);
          const mx = (x1 + x2) / 2;
          const my = (y1 + y2) / 2;
          const color = edge.blocked
            ? '#ef4444'
            : edge.congestion_multiplier > 1.2
              ? '#f59e0b'
              : '#475569';
          const strokeWidth = edge.blocked ? 4.5 : edge.congestion_multiplier > 1.2 ? 3.5 : 2.5;
          return (
            <g
              key={edge.edge_id}
              onMouseEnter={() =>
                setHoveredInfo(
                  `Edge ${edge.edge_id}: ${edge.from_node}↔${edge.to_node} | ${edge.distance_m}m | ` +
                    (edge.blocked
                      ? 'BLOCKED'
                      : `${edge.congestion_multiplier.toFixed(1)}x congestion (${edge.effective_travel_time_s.toFixed(1)}s)`)
                )
              }
              onMouseLeave={() => setHoveredInfo(null)}
              className="cursor-pointer"
            >
              <line
                x1={x1}
                y1={y1}
                x2={x2}
                y2={y2}
                stroke={color}
                strokeWidth={strokeWidth}
                strokeDasharray={edge.blocked ? '8 6' : undefined}
              />
              <rect
                x={mx - 19}
                y={my - 8}
                width="38"
                height="16"
                rx="4"
                fill={edge.blocked ? '#450a0a' : '#0f172a'}
                stroke={edge.blocked ? '#ef4444' : '#1e293b'}
              />
              <text
                x={mx}
                y={my + 3}
                textAnchor="middle"
                fontSize="8.5"
                fontWeight="bold"
                fill={edge.blocked ? '#fca5a5' : edge.congestion_multiplier > 1.2 ? '#fcd34d' : '#94a3b8'}
              >
                {edge.blocked
                  ? 'BLK'
                  : edge.congestion_multiplier > 1.2
                    ? `${edge.congestion_multiplier.toFixed(1)}x`
                    : edge.edge_id}
              </text>
            </g>
          );
        })}

        {/* Active Routes */}
        {agents.map((ag) => {
          if (ag.route.length < 2 || ag.status === 'IDLE' || ag.status === 'OFFLINE') return null;
          const color = AGENT_COLORS[ag.agent_type];
          const points = ag.route
            .map((nid) => {
              const n = nodeMap.get(nid);
              return n ? `${px(n.x)},${py(n.y)}` : null;
            })
            .filter(Boolean)
            .join(' ');
          return (
            <polyline
              key={`route-${ag.agent_id}`}
              points={points}
              fill="none"
              stroke={color}
              strokeWidth={ag.agent_type === 'drone' ? 2.5 : 3.5}
              strokeOpacity={0.78}
              strokeDasharray={ag.agent_type === 'drone' ? '7 5' : undefined}
            />
          );
        })}

        {/* Nodes, Hospitals & Incident Severity Badges */}
        {nodes.map((node) => {
          const x = px(node.x);
          const y = py(node.y);
          const hosp = hospitalByNode.get(node.node_id);
          const incs = activeIncidentsByNode.get(node.node_id) ?? [];
          const topSev = incs.length > 0 ? Math.max(...incs.map((i) => i.severity)) : 0;

          return (
            <g
              key={node.node_id}
              onMouseEnter={() => {
                const hText = hosp
                  ? ` | ${hosp.name}: ${hosp.available_beds}/${hosp.total_beds} free${hosp.divert_active ? ' (DIVERT)' : ''}`
                  : '';
                const iText =
                  incs.length > 0
                    ? ` | ${incs.map((i) => `${i.incident_id}(S${i.severity})`).join(', ')}`
                    : '';
                setHoveredInfo(`${node.node_id} (${node.label || node.zone})${hText}${iText}`);
              }}
              onMouseLeave={() => setHoveredInfo(null)}
              className="cursor-pointer"
            >
              {topSev > 0 && (
                <>
                  <circle
                    cx={x}
                    cy={y}
                    r={25}
                    fill={SEVERITY_COLOR[topSev]}
                    fillOpacity={0.22}
                    stroke={SEVERITY_COLOR[topSev]}
                    strokeWidth={2}
                  />
                  {/* Severity badge pill */}
                  <rect
                    x={x + 12}
                    y={y - 31}
                    width={26}
                    height={14}
                    rx={7}
                    fill={SEVERITY_COLOR[topSev]}
                  />
                  <text
                    x={x + 25}
                    y={y - 21}
                    textAnchor="middle"
                    fontSize="8.5"
                    fontWeight="bold"
                    fill="#ffffff"
                  >
                    S{topSev}
                  </text>
                </>
              )}
              {hosp && (
                <rect
                  x={x - 16}
                  y={y - 16}
                  width={32}
                  height={32}
                  rx={8}
                  fill={hosp.divert_active ? '#450a0a' : '#082f49'}
                  stroke={hosp.divert_active ? '#ef4444' : '#38bdf8'}
                  strokeWidth={2}
                />
              )}
              <circle
                cx={x}
                cy={y}
                r={10}
                fill={node.is_depot ? '#1e293b' : '#0f172a'}
                stroke={hosp ? '#38bdf8' : node.is_depot ? '#a3e635' : '#64748b'}
                strokeWidth={2}
              />
              <text x={x} y={y + 3} textAnchor="middle" fontSize="8" fontWeight="bold" fill="#e2e8f0">
                {node.node_id}
              </text>
              {/* Crisp pill label offset below orbiting agents so N1/N3/N9 never overlap */}
              {(() => {
                const labelText = node.label || node.node_id;
                const w = Math.max(44, labelText.length * 5.6 + 10);
                const labelY = y > 82 ? y + 40 : y + 42;
                const clampedX = Math.max(w / 2 + 4, Math.min(900 - w / 2 - 4, x));
                return (
                  <g>
                    <rect
                      x={clampedX - w / 2}
                      y={labelY - 10}
                      width={w}
                      height={14}
                      rx={4}
                      fill="#020617"
                      fillOpacity={0.92}
                      stroke="#1e293b"
                      strokeWidth={0.8}
                    />
                    <text
                      x={clampedX}
                      y={labelY}
                      textAnchor="middle"
                      fontSize="9"
                      fontWeight="500"
                      fill="#e2e8f0"
                    >
                      {labelText}
                    </text>
                  </g>
                );
              })()}
              {hosp && (() => {
                const badgeText = hosp.divert_active
                  ? 'DIVERT'
                  : `${hosp.available_beds}/${hosp.total_beds} BEDS`;
                const bw = badgeText.length * 5.4 + 10;
                const badgeY = Math.max(16, y - 38);
                return (
                  <g>
                    <rect
                      x={x - bw / 2}
                      y={badgeY - 10}
                      width={bw}
                      height={13}
                      rx={4}
                      fill={hosp.divert_active ? '#450a0a' : '#082f49'}
                      stroke={hosp.divert_active ? '#ef4444' : '#38bdf8'}
                      strokeWidth={0.8}
                    />
                    <text
                      x={x}
                      y={badgeY - 0.5}
                      textAnchor="middle"
                      fontSize="8"
                      fontWeight="bold"
                      fill={hosp.divert_active ? '#fca5a5' : '#7dd3fc'}
                    >
                      {badgeText}
                    </text>
                  </g>
                );
              })()}
            </g>
          );
        })}

        {/* Agents with status ring & battery/endurance bar */}
        {nodes.map((node) => {
          const here = agents.filter((a) => a.current_node === node.node_id);
          return here.map((ag, idx) => {
            const angle = (idx / Math.max(1, here.length)) * Math.PI * 2 - Math.PI / 2;
            const radius = here.length === 1 ? 20 : 25;
            const ax = px(node.x) + Math.cos(angle) * radius;
            const ay = py(node.y) + Math.sin(angle) * radius;
            const color = ag.status === 'OFFLINE' ? '#475569' : AGENT_COLORS[ag.agent_type];
            const pct = Math.max(0, Math.min(1, ag.fuel_or_battery));
            const battColor = pct > 0.5 ? '#22c55e' : pct > 0.2 ? '#eab308' : '#ef4444';
            return (
              <g
                key={ag.agent_id}
                onMouseEnter={() =>
                  setHoveredInfo(
                    `${ag.agent_id} (${ag.agent_type}) | ${ag.status} | Batt/Fuel ${Math.round(pct * 100)}%` +
                      (ag.assigned_incident_id ? ` → ${ag.assigned_incident_id}` : '') +
                      (ag.assigned_hospital_id ? ` [${ag.assigned_hospital_id}]` : '')
                  )
                }
                onMouseLeave={() => setHoveredInfo(null)}
                className="cursor-pointer"
              >
                <circle
                  cx={ax}
                  cy={ay}
                  r={10.5}
                  fill={ag.status === 'OFFLINE' ? '#1e293b' : '#0f172a'}
                  stroke={color}
                  strokeWidth={ag.status === 'EN_ROUTE' || ag.status === 'TRANSPORTING' ? 2.8 : 1.8}
                />
                <text x={ax} y={ay + 3} textAnchor="middle" fontSize="6.5" fontWeight="bold" fill={color}>
                  {AGENT_SHORT[ag.agent_type]}
                </text>
                {/* Mini battery/endurance bar */}
                <rect x={ax - 9} y={ay + 12} width={18} height={3} rx={1.5} fill="#1e293b" />
                <rect x={ax - 9} y={ay + 12} width={18 * pct} height={3} rx={1.5} fill={battColor} />
              </g>
            );
          });
        })}
      </svg>

      <div className="mt-2 flex h-5 items-center justify-between gap-2 text-[11px] text-slate-300">
        <span className="truncate">
          {hoveredInfo ?? 'Hover any node, edge, hospital, or agent for live status & battery.'}
        </span>
        {!compact && (
          <div className="flex shrink-0 items-center gap-2 text-[10px]">
            {(Object.keys(AGENT_COLORS) as AgentType[]).map((t) => (
              <span key={t} className="flex items-center gap-1" style={{ color: AGENT_COLORS[t] }}>
                <span className="inline-block h-2 w-2 rounded-full" style={{ backgroundColor: AGENT_COLORS[t] }} />
                {AGENT_SHORT[t]}
              </span>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
