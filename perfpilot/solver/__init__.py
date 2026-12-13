"""PerfPilot automatic placement, 7-layer routing, and feedback-loop solver (M4)."""

from perfpilot.solver.engine import VerificationGateError, solve_multi_strategy, solve_project
from perfpilot.solver.placement import PlacementResult, place_components
from perfpilot.solver.router import route_board

__all__ = [
    "PlacementResult",
    "VerificationGateError",
    "place_components",
    "route_board",
    "solve_multi_strategy",
    "solve_project",
]
