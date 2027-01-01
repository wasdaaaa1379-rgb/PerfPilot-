"""Configurable heuristic scoring and objective metrics for PerfPilot DRC and solver evaluation."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence

from perfpilot import geometry_kernel as gk
from perfpilot.drc.grid_state import ProjectedBoardState, count_path_bends
from perfpilot.models.board import BoardSpec
from perfpilot.models.common import GridPoint
from perfpilot.models.constraints import DesignConstraints
from perfpilot.models.layout import (
    PlacementItem,
    RoutingSolution,
    ScoreMetrics,
    ScoringConfig,
    StrategyProfile,
    StrategyWeights,
    SubScores,
)
from perfpilot.models.netlist import CanonicalNetlist


def _clamp100(val: float) -> float:
    return max(0.0, min(100.0, round(val, 2)))


def _simplify_ortho_corners(pts: Sequence[GridPoint]) -> list[GridPoint]:
    """Collapse collinear intermediate grid points while preserving endpoints and turns."""
    if len(pts) <= 2:
        return list(pts)
    out = [pts[0]]
    for i in range(1, len(pts) - 1):
        dx1 = pts[i].x - out[-1].x
        dy1 = pts[i].y - out[-1].y
        dx2 = pts[i + 1].x - pts[i].x
        dy2 = pts[i + 1].y - pts[i].y
        if dx1 * dy2 == dy1 * dx2 and (dx1 * dx2 + dy1 * dy2) > 0:
            continue
        out.append(pts[i])
    out.append(pts[-1])
    return out


def count_multi_bend_top_jumpers(routing: RoutingSolution) -> int:
    """Count top-side insulated jumpers with >= 2 bends."""
    return sum(
        1 for jp in routing.top_insulated_jumpers if count_path_bends(jp.waypoints) >= 2
    )


def compute_bare_trace_bend_stats(routing: RoutingSolution) -> tuple[int, int]:
    """Return (micro_stair_bends, total_bends) across all bottom bare traces."""
    micro = 0
    total = 0
    for tr in routing.bottom_bare_traces:
        pts = _simplify_ortho_corners(tr.path_points)
        if len(pts) < 3:
            continue
        arms = [
            abs(pts[i].x - pts[i - 1].x) + abs(pts[i].y - pts[i - 1].y)
            for i in range(1, len(pts))
        ]
        total += len(arms) - 1
        for k in range(1, len(arms) - 1):
            if arms[k] <= 1:
                micro += 1
    return micro, total


def compute_placement_bbox_grids(placements: Sequence[PlacementItem]) -> tuple[int, int]:
    """Return (width_holes, height_holes) of the active pin bounding box."""
    xs = [pt.x for pl in placements for pt in pl.pin_grid_map.values()]
    ys = [pt.y for pl in placements for pt in pl.pin_grid_map.values()]
    if not xs:
        return (0, 0)
    return (max(xs) - min(xs) + 1, max(ys) - min(ys) + 1)


def _compute_routing_length_and_bends(
    routing: RoutingSolution,
    netlist: CanonicalNetlist,
) -> tuple[float, int, float]:
    """Compute (total_len_grids, total_bends, sensitive_len_grids) strictly from the 4 authoritative routing classes."""
    sensitive_net_ids = {
        n.net_id for n in netlist.nets if n.net_class in ("analog_sensitive", "high_freq")
    }
    total_len = 0.0
    total_bends = 0
    sensitive_len = 0.0
    for net_id, pts in (
        *((tr.net_id, tr.path_points) for tr in routing.bottom_bare_traces),
        *((br.net_id, br.path_points) for br in routing.bent_lead_bridges),
        *((jp.net_id, jp.waypoints) for jp in routing.top_insulated_jumpers),
        *((ow.net_id, ow.waypoints) for ow in routing.bottom_insulated_wires),
    ):
        total_bends += count_path_bends(pts)
        seg_len = 0.0
        for i in range(len(pts) - 1):
            seg_len += float(gk.manhattan_distance(pts[i], pts[i + 1]))
        total_len += seg_len
        if net_id in sensitive_net_ids:
            sensitive_len += seg_len
    return total_len, total_bends, sensitive_len


def _compute_max_decoupling_dist(
    constraints: DesignConstraints,
    placement_by_refdes: Mapping[str, PlacementItem],
) -> float:
    """Compute maximum minimum-pin Manhattan distance across all proximity rules."""
    max_decoupling_dist = 0.0
    for rule in constraints.proximity_rules:
        src_pl = placement_by_refdes.get(rule.source_refdes)
        tgt_pl = placement_by_refdes.get(rule.target_refdes)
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
    return max_decoupling_dist


def _compute_edge_connector_ratio(
    board: BoardSpec,
    constraints: DesignConstraints,
    placement_by_refdes: Mapping[str, PlacementItem],
) -> float:
    """Compute fraction of edge preferences satisfied by current placements."""
    if not constraints.edge_preferences:
        return 1.0
    matched = 0
    for ep in constraints.edge_preferences:
        pl = placement_by_refdes.get(ep.refdes)
        if pl is None:
            continue
        if ep.preferred_edge == "any" or gk.side_to_board_edge(pl.board_access_edge) == ep.preferred_edge:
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
    return matched / len(constraints.edge_preferences)


def _compute_area_and_packing_stats(
    board: BoardSpec,
    placements: Sequence[PlacementItem],
) -> tuple[float, float, int]:
    """Compute (board_area_utilization, component_packing_efficiency, placement_bbox_area_grids)."""
    bw, bh = compute_placement_bbox_grids(placements)
    bbox_area_grids = bw * bh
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
    return utilization, packing_eff, bbox_area_grids


def _count_active_connections(netlist: CanonicalNetlist) -> int:
    return max(
        1,
        sum(max(0, len(n.nodes) - 1) for n in netlist.nets if n.net_status == "normal"),
    )


def _build_score_metrics(
    board: BoardSpec,
    netlist: CanonicalNetlist,
    constraints: DesignConstraints,
    placements: Sequence[PlacementItem],
    routing: RoutingSolution,
    placement_by_refdes: Mapping[str, PlacementItem],
    routing_bridge_risk_pairs: int,
    package_adjacent_high_risk_pairs: int,
    max_solder_joint_attachments: int,
) -> ScoreMetrics:
    total_len, total_bends, sensitive_len = _compute_routing_length_and_bends(routing, netlist)
    max_decoupling_dist = _compute_max_decoupling_dist(constraints, placement_by_refdes)
    edge_ratio = _compute_edge_connector_ratio(board, constraints, placement_by_refdes)
    utilization, packing_eff, bbox_area_grids = _compute_area_and_packing_stats(board, placements)
    active_conns = _count_active_connections(netlist)
    multi_bend_top_jumpers = count_multi_bend_top_jumpers(routing)
    bare_micro_bends, bare_total_bends = compute_bare_trace_bend_stats(routing)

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
        max_solder_joint_attachments=max_solder_joint_attachments,
        board_area_utilization=round(utilization, 4),
        active_connection_count=active_conns,
        component_packing_efficiency=round(packing_eff, 4),
        multi_bend_top_jumper_count=multi_bend_top_jumpers,
        bare_trace_bend_count=bare_total_bends,
        bare_trace_micro_bend_count=bare_micro_bends,
        placement_bbox_area_grids=bbox_area_grids,
    )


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
    """Compute all objective physical metrics for full DRC evaluation."""
    max_attachments = max((len(atts) for atts in state.solder_attachments.values()), default=0)
    return _build_score_metrics(
        board=board,
        netlist=netlist,
        constraints=constraints,
        placements=placements,
        routing=routing,
        placement_by_refdes=state.placement_by_refdes,
        routing_bridge_risk_pairs=routing_bridge_risk_pairs,
        package_adjacent_high_risk_pairs=package_adjacent_high_risk_pairs,
        max_solder_joint_attachments=max_attachments,
    )


def compute_fast_metrics(
    board: BoardSpec,
    netlist: CanonicalNetlist,
    constraints: DesignConstraints,
    placements: Sequence[PlacementItem],
    routing: RoutingSolution,
    routing_bridge_risk_pairs: int,
    package_adjacent_high_risk_pairs: int = 0,
    max_solder_joint_attachments: int | None = None,
) -> ScoreMetrics:
    """Lightweight metrics entry point sharing all pure metric helpers with compute_metrics."""
    if max_solder_joint_attachments is None:
        max_solder_joint_attachments = max(
            (len(sj.attached_terminals) for sj in routing.solder_joints),
            default=0,
        )
    placement_by_refdes = {pl.refdes: pl for pl in placements}
    return _build_score_metrics(
        board=board,
        netlist=netlist,
        constraints=constraints,
        placements=placements,
        routing=routing,
        placement_by_refdes=placement_by_refdes,
        routing_bridge_risk_pairs=routing_bridge_risk_pairs,
        package_adjacent_high_risk_pairs=package_adjacent_high_risk_pairs,
        max_solder_joint_attachments=max_solder_joint_attachments,
    )


def compute_sub_scores_raw(
    metrics: ScoreMetrics,
    scoring_config: ScoringConfig | None = None,
) -> tuple[float, float, float, float]:
    """Compute 4 scale-normalized heuristic sub-scores upper-capped at 100.0 with no 0.0 lower floor."""
    conns = max(1, metrics.active_connection_count)
    avg_len = metrics.total_wire_length_grids / conns
    avg_bends = metrics.total_bends / conns
    fly_ratio = (metrics.bottom_ok_wire_count + 0.6 * metrics.top_jumper_count) / conns
    lead_ratio = metrics.bent_lead_saved_count / conns
    crit_att = scoring_config.critical_solder_attachments if scoring_config is not None else 3

    solderability = min(
        100.0,
        100.0
        - 12.0 * metrics.routing_solder_bridge_risk_pairs
        - 24.0 * fly_ratio
        - 1.5 * metrics.bottom_ok_wire_count
        - 0.8 * metrics.top_jumper_count
        - 1.0 * metrics.multi_bend_top_jumper_count
        - 4.0 * max(0, metrics.max_solder_joint_attachments - (crit_att - 1))
        + min(6.0, 8.0 * lead_ratio),
    )
    sens_scaled = metrics.sensitive_net_length_grids / math.sqrt(conns)
    signal_layout = min(
        100.0,
        100.0
        - 3.5 * max(0.0, metrics.max_decoupling_dist_grids - 1.0)
        - 1.2 * sens_scaled
        - 15.0 * (1.0 - metrics.edge_connector_ratio),
    )
    neatness = min(
        100.0,
        100.0
        * math.exp(
            -0.045 * max(0.0, avg_len - 2.0)
            - 0.09 * avg_bends
            - 0.35 * fly_ratio
        )
        - 0.5 * metrics.bottom_ok_wire_count
        - 0.3 * metrics.top_jumper_count
        - 0.8 * metrics.multi_bend_top_jumper_count
        - 1.2 * metrics.bare_trace_micro_bend_count,
    )
    eff_packing = min(1.0, metrics.component_packing_efficiency / 0.42)
    compactness = min(
        100.0,
        (72.0 + 28.0 * eff_packing)
        * math.exp(-0.028 * max(0.0, avg_len - 3.0)),
    )
    return (solderability, signal_layout, neatness, compactness)


def compute_sub_scores(
    metrics: ScoreMetrics,
    scoring_config: ScoringConfig | None = None,
) -> SubScores:
    """Compute 4 scale-normalized heuristic sub-scores clamped to [0, 100]."""
    solderability, signal_layout, neatness, compactness = compute_sub_scores_raw(
        metrics, scoring_config
    )
    return SubScores(
        solderability=_clamp100(solderability),
        signal_layout_score=_clamp100(signal_layout),
        neatness=_clamp100(neatness),
        compactness=_clamp100(compactness),
    )


def _resolve_strategy_weights(
    strategy_profile: StrategyProfile,
    scoring_config: ScoringConfig,
) -> StrategyWeights:
    weights = scoring_config.strategy_weights.get(strategy_profile)
    if weights is None:
        weights = scoring_config.strategy_weights["easy_solder"]
    return weights


def _weighted_sub_scores(
    solderability: float,
    signal_layout: float,
    neatness: float,
    compactness: float,
    strategy_profile: StrategyProfile,
    scoring_config: ScoringConfig,
) -> float:
    weights = _resolve_strategy_weights(strategy_profile, scoring_config)
    return (
        weights.solderability * solderability
        + weights.signal_layout_score * signal_layout
        + weights.neatness * neatness
        + weights.compactness * compactness
    )


def compute_overall_score(
    sub_scores: SubScores,
    strategy_profile: StrategyProfile,
    scoring_config: ScoringConfig,
) -> float:
    """Compute weighted overall score in [0, 100] from ScoringConfig."""
    score = _weighted_sub_scores(
        sub_scores.solderability,
        sub_scores.signal_layout_score,
        sub_scores.neatness,
        sub_scores.compactness,
        strategy_profile,
        scoring_config,
    )
    return _clamp100(score)


def compute_unclamped_overall_score(
    metrics: ScoreMetrics,
    strategy_profile: StrategyProfile,
    scoring_config: ScoringConfig,
) -> float:
    """Compute weighted overall score without 0-floor clamping for monotonic solver optimization."""
    solderability, signal_layout, neatness, compactness = compute_sub_scores_raw(
        metrics, scoring_config
    )
    return _weighted_sub_scores(
        solderability,
        signal_layout,
        neatness,
        compactness,
        strategy_profile,
        scoring_config,
    )


def compute_craft_tiebreak_score(
    metrics: ScoreMetrics,
    overall_score: float,
    *,
    small_board: bool = False,
) -> float:
    """Compute hand-solderability tie-break score purely from ScoreMetrics and overall_score."""
    if not small_board:
        return overall_score
    zero_fly_bonus = (
        3.5
        if (metrics.bottom_ok_wire_count == 0 and metrics.top_jumper_count == 0)
        else 0.0
    )
    return (
        overall_score
        + zero_fly_bonus
        - 4.0 * metrics.bottom_ok_wire_count
        - 2.2 * metrics.top_jumper_count
        - 1.0 * metrics.multi_bend_top_jumper_count
        - 0.24 * metrics.bare_trace_bend_count
        - 0.45 * metrics.bare_trace_micro_bend_count
        - 0.012 * metrics.placement_bbox_area_grids
        - 1.5 * metrics.board_area_utilization
    )
