"""Four-layer hard-gated DRC evaluator and configurable scoring (M5)."""

from perfpilot.drc.evaluator import evaluate_candidate, rank_candidates
from perfpilot.drc.grid_state import ProjectedBoardState, expand_routing_to_segments, project_board_state
from perfpilot.drc.scoring import compute_metrics, compute_overall_score, compute_sub_scores

__all__ = [
    "ProjectedBoardState",
    "compute_metrics",
    "compute_overall_score",
    "compute_sub_scores",
    "evaluate_candidate",
    "expand_routing_to_segments",
    "project_board_state",
    "rank_candidates",
]
