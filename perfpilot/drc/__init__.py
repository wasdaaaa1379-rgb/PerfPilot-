"""Four-layer hard-gated DRC evaluator and configurable scoring (M5)."""

from perfpilot.drc.evaluator import evaluate_candidate, rank_candidates
from perfpilot.drc.grid_state import ProjectedBoardState, expand_routing_to_segments, project_board_state
from perfpilot.drc.scoring import (
    compute_bare_trace_bend_stats,
    compute_craft_tiebreak_score,
    compute_fast_metrics,
    compute_metrics,
    compute_overall_score,
    compute_placement_bbox_grids,
    compute_sub_scores,
    compute_sub_scores_raw,
    compute_unclamped_overall_score,
    count_multi_bend_top_jumpers,
)

__all__ = [
    "ProjectedBoardState",
    "compute_bare_trace_bend_stats",
    "compute_craft_tiebreak_score",
    "compute_fast_metrics",
    "compute_metrics",
    "compute_overall_score",
    "compute_placement_bbox_grids",
    "compute_sub_scores",
    "compute_sub_scores_raw",
    "compute_unclamped_overall_score",
    "count_multi_bend_top_jumpers",
    "evaluate_candidate",
    "expand_routing_to_segments",
    "project_board_state",
    "rank_candidates",
]
