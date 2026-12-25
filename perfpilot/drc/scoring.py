"""Configurable heuristic scoring and objective metrics for PerfPilot DRC evaluation."""

from __future__ import annotations

import math
from collections.abc import Sequence

from perfpilot import geometry_kernel as gk
from perfpilot.drc.grid_state import ProjectedBoardState, count_path_bends
from perfpilot.models.board import BoardSpec
from perfpilot.models.constraints import DesignConstraints
from perfpilot.models.layout import (
    PlacementItem,
    RoutingSolution,
    ScoreMetrics,
    ScoringConfig,
    StrategyProfile,
    SubScores,
)
from perfpilot.models.netlist import CanonicalNetlist


def _clamp100(val: float) -> float:
    return max(0.0, min(100.0, round(val, 2)))


def compute_metrics(
    board: BoardSpec,
    netlist: CanonicalNetlist,
    constraints: DesignConstraints,
    placements: Sequence[PlacementItem],
    routing: RoutingSolution,
    state: ProjectedBoardState,
    routing_bridge_risk_pairs: int,
    package_adjacent_high_risk_pairs: int,
) -> ScoreMetrics:
    """Compute all 12 objective metrics for a candidate layout & routing."""
    total_len = 0.0
    total_bends = 0
    for seg in state.segments:
        total_bends += count_path_bends(seg.waypoints)
        for i in range(len(seg.waypoints) - 1):
            total_len += float(gk.manhattan_distance(seg.waypoints[i], seg.waypoints[i + 1]))

    # Max decoupling cap distance (role_hint == 'decoupling_cap' or ProximityRule)
    max_decoupling_dist = 0.0
    for rule in constraints.proximity_rules:
        src_pl = state.placement_by_refdes.get(rule.source_refdes)
        tgt_pl = state.placement_by_refdes.get(rule.target_refdes)
        if src_pl and tgt_pl:
            src_pts = list(src_pl.pin_grid_map.values())
            tgt_pts = (
                [tgt_pl.pin_grid_map[p] for p in rule.target_pins if p in tgt_pl.pin_grid_map]
                if rule.target_pins
                else list(tgt_pl.pin_grid_map.values())
            )
            if src_pts and tgt_pts:
                d = min(gk.manhattan_distance(a, b) for a in src_pts for b in tgt_pts)
                max_decoupling_dist = max(max_decoupling_dist, float(d))

    # Sensitive net length
    sensitive_net_ids = {
        n.net_id for n in netlist.nets if n.net_class in ("analog_sensitive", "high_freq")
    }
    sensitive_len = 0.0
    for seg in state.segments:
        if seg.net_id in sensitive_net_ids:
            for i in range(len(seg.waypoints) - 1):
                sensitive_len += float(gk.manhattan_distance(seg.waypoints[i], seg.waypoints[i + 1]))

    # Edge connector compliance ratio
    if constraints.edge_preferences:
        matched = 0
        for ep in constraints.edge_preferences:
            pl = state.placement_by_refdes.get(ep.refdes)
            if pl is None:
                continue
            if ep.preferred_edge == "any":
                matched += 1
            elif gk.side_to_board_edge(pl.board_access_edge) == ep.preferred_edge:
                matched += 1
            else:
                xs = [pt.x for pt in pl.pin_grid_map.values()]
                ys = [pt.y for pt in pl.pin_grid_map.values()]
                if (
                    (ep.preferred_edge == "left" and xs and min(xs) <= 2)
                    or (ep.preferred_edge == "right" and xs and max(xs) >= board.cols - 3)
                    or (ep.preferred_edge == "top" and ys and min(ys) <= 2)
                    or (ep.preferred_edge == "bottom" and ys and max(ys) >= board.rows - 3)
                ):
                    matched += 1
        edge_ratio = matched / len(constraints.edge_preferences)
    else:
        edge_ratio = 1.0

    max_attachments = max((len(atts) for atts in state.solder_attachments.values()), default=0)

    # Board area utilization & true component packing efficiency
    total_board_area = board.board_size_mm.width_mm * board.board_size_mm.height_mm
    if placements and total_board_area > 0:
        min_x = min(pl.occupied_courtyard_mm.x_min for pl in placements)
        min_y = min(pl.occupied_courtyard_mm.y_min for pl in placements)
        max_x = max(pl.occupied_courtyard_mm.x_max for pl in placements)
        max_y = max(pl.occupied_courtyard_mm.y_max for pl in placements)
        bbox_area = max(1e-6, (max_x - min_x) * (max_y - min_y))
        utilization = min(1.0, bbox_area / total_board_area)
        part_area_sum = sum(
            max(0.0, (pl.occupied_courtyard_mm.x_max - pl.occupied_courtyard_mm.x_min))
            * max(0.0, (pl.occupied_courtyard_mm.y_max - pl.occupied_courtyard_mm.y_min))
            for pl in placements
        )
        packing_eff = min(1.0, max(0.05, part_area_sum / max(part_area_sum, bbox_area)))
    else:
        utilization = 0.0
        packing_eff = 0.5

    active_conns = max(
        1,
        sum(max(0, len(n.nodes) - 1) for n in netlist.nets if n.net_status == "normal"),
    )

    return ScoreMetrics(
        top_jumper_count=len(routing.top_insulated_jumpers),
        bottom_ok_wire_count=len(routing.bottom_insulated_wires),
        total_wire_length_grids=round(total_len, 2),
        total_bends=total_bends,
        bent_lead_saved_count=len(routing.bent_lead_bridges),
        max_decoupling_dist_grids=round(max_decoupling_dist, 2),
        sensitive_net_length_grids=round(sensitive_len, 2),
        edge_connector_ratio=round(edge_ratio, 4),
        routing_solder_bridge_risk_pairs=routing_bridge_risk_pairs,
        package_adjacent_high_risk_pairs=package_adjacent_high_risk_pairs,
        max_solder_joint_attachments=max_attachments,
        board_area_utilization=round(utilization, 4),
        active_connection_count=active_conns,
        component_packing_efficiency=round(packing_eff, 4),
    )


def compute_sub_scores(metrics: ScoreMetrics) -> SubScores:
    """Compute 4 scale-normalized heuristic sub-scores in [0, 100] with zero 0-score dead zones."""
    conns = max(1, metrics.active_connection_count)
    avg_len = metrics.total_wire_length_grids / conns
    avg_bends = metrics.total_bends / conns
    fly_ratio = (metrics.bottom_ok_wire_count + 0.6 * metrics.top_jumper_count) / conns
    lead_ratio = metrics.bent_lead_saved_count / conns

    solderability = _clamp100(
        100.0
        - 12.0 * metrics.routing_solder_bridge_risk_pairs
        - 24.0 * fly_ratio
        - 1.5 * metrics.bottom_ok_wire_count
        - 0.8 * metrics.top_jumper_count
        - 4.0 * max(0, metrics.max_solder_joint_attachments - 2)
        + min(6.0, 8.0 * lead_ratio)
    )
    sens_scaled = metrics.sensitive_net_length_grids / math.sqrt(conns)
    signal_layout = _clamp100(
        100.0
        - 3.5 * max(0.0, metrics.max_decoupling_dist_grids - 1.0)
        - 1.2 * sens_scaled
        - 15.0 * (1.0 - metrics.edge_connector_ratio)
    )
    neatness = _clamp100(
        100.0
        * math.exp(
            -0.045 * max(0.0, avg_len - 2.0)
            - 0.09 * avg_bends
            - 0.35 * fly_ratio
        )
        - 0.5 * metrics.bottom_ok_wire_count
        - 0.3 * metrics.top_jumper_count
    )
    eff_packing = min(1.0, metrics.component_packing_efficiency / 0.42)
    compactness = _clamp100(
        (72.0 + 28.0 * eff_packing)
        * math.exp(-0.028 * max(0.0, avg_len - 3.0))
    )
    return SubScores(
        solderability=solderability,
        signal_layout_score=signal_layout,
        neatness=neatness,
        compactness=compactness,
    )


def compute_overall_score(
    sub_scores: SubScores,
    strategy_profile: StrategyProfile,
    scoring_config: ScoringConfig,
) -> float:
    """Compute weighted overall score in [0, 100] from ScoringConfig."""
    weights = scoring_config.strategy_weights.get(strategy_profile)
    if weights is None:
        weights = scoring_config.strategy_weights["easy_solder"]
    score = (
        weights.solderability * sub_scores.solderability
        + weights.signal_layout_score * sub_scores.signal_layout_score
        + weights.neatness * sub_scores.neatness
        + weights.compactness * sub_scores.compactness
    )
    return _clamp100(score)
