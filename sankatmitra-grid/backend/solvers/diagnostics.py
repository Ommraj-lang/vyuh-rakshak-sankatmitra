"""Diagnostic helpers for capability matching and unassignable slot explanations."""

from __future__ import annotations

import math
from typing import Dict

from app.graph import RoutingGraph
from app.models import Agent, AgentStatus

MIN_DISPATCH_ENDURANCE = 0.05


def diagnose_unassignable(
    routing: RoutingGraph,
    agents: Dict[str, Agent],
    target_node: str,
    capability: str,
) -> Dict[str, object]:
    """Return a structured diagnostic explaining why no agent could be assigned."""
    capable_total = 0
    busy = 0
    offline = 0
    low_endurance = 0
    unreachable = 0

    for a_id in sorted(agents.keys()):
        ag = agents[a_id]
        if capability not in ag.capabilities:
            continue
        capable_total += 1
        if ag.status == AgentStatus.OFFLINE:
            offline += 1
        elif ag.status in (
            AgentStatus.EN_ROUTE,
            AgentStatus.ON_SCENE,
            AgentStatus.TRANSPORTING,
            AgentStatus.RETURNING,
        ):
            busy += 1
        elif ag.status == AgentStatus.IDLE:
            if ag.fuel_or_battery < MIN_DISPATCH_ENDURANCE:
                low_endurance += 1
            else:
                path, eta_s, _ = routing.route_for_agent(ag, target_node)
                if path is None or not math.isfinite(eta_s):
                    unreachable += 1

    if capable_total == 0:
        cause = "no_capable_unit_in_fleet"
        message = f"No unit in fleet has capability '{capability}'"
    elif busy > 0 and offline == 0 and low_endurance == 0 and unreachable == 0:
        cause = "all_busy"
        message = f"All {busy} '{capability}' unit(s) currently busy on active missions"
    elif offline == capable_total:
        cause = "all_offline"
        message = f"All {offline} '{capability}' unit(s) are offline"
    elif low_endurance > 0 and busy == 0:
        cause = "low_endurance"
        message = f"{low_endurance} idle '{capability}' unit(s) below minimum battery/fuel"
    elif unreachable > 0 and busy == 0:
        cause = "unreachable"
        message = f"{unreachable} idle '{capability}' unit(s) cannot reach {target_node} (road blocked)"
    else:
        cause = "temporarily_unavailable"
        message = (
            f"'{capability}' unavailable: busy={busy}, offline={offline}, "
            f"low_batt={low_endurance}, unreachable={unreachable}"
        )

    return {
        "capability": capability,
        "cause": cause,
        "message": message,
        "capable_total": capable_total,
        "busy": busy,
        "offline": offline,
        "low_endurance": low_endurance,
        "unreachable": unreachable,
    }
