"""Hard-gated DRC evaluator and candidate ranking entry point (M5)."""

from __future__ import annotations

from collections.abc import Sequence

from perfpilot.drc.checks import (
    run_craft_sequence_drc,
    run_electrical_drc,
    run_geometry_drc,
    run_soldering_drc,
)
from perfpilot.drc.grid_state import project_board_state
from perfpilot.drc.scoring import (
    compute_craft_tiebreak_score,
    compute_metrics,
    compute_overall_score,
    compute_sub_scores,
)
from perfpilot.models.guide import SolderingGuide
from perfpilot.models.layout import (
    DrcAndScoreReport,
    LayoutCandidate,
    PlacementItem,
    RankTier,
    RoutingSolution,
    SolderabilityStatus,
    StrategyProfile,
)
from perfpilot.models.project import ProjectDocument


def evaluate_candidate(
    project: ProjectDocument,
    placements: Sequence[PlacementItem],
    routing: RoutingSolution,
    strategy_profile: StrategyProfile = "easy_solder",
    acknowledged_warning_ids: Sequence[str] | None = None,
    soldering_guide: SolderingGuide | None = None,
) -> DrcAndScoreReport:
    """Run all 4 DRC layers + scoring and return a hard-gated DrcAndScoreReport."""
    state = project_board_state(
        project.board,
        project.netlist,
        project.parts,
        project.footprints,
        placements,
        routing,
    )

    v_geo = run_geometry_drc(
        project.board,
        project.netlist,
        project.parts,
        project.footprints,
        project.constraints,
        placements,
        routing,
        state,
    )
    v_elec = run_electrical_drc(
        project.board,
        project.netlist,
        project.parts,
        placements,
        routing,
        state,
        constraints=project.constraints,
    )
    v_sold, routing_bridge_risks, pkg_high_risks = run_soldering_drc(
        project.board,
        project.netlist,
        project.parts,
        project.footprints,
        placements,
        routing,
        state,
        project.scoring_config,
    )
    v_craft = run_craft_sequence_drc(
        project.board,
        project.netlist,
        project.parts,
        project.footprints,
        placements,
        routing,
        state,
        soldering_guide=soldering_guide,
    )

    violations = [*v_geo, *v_elec, *v_sold, *v_craft]
    drc_passed = not any(v.severity == "error" for v in violations)
    software_solderable = drc_passed and (len(routing.unrouted_nets) == 0)

    ack_ids = list(acknowledged_warning_ids or [])
    ack_set = set(ack_ids)
    unacked_confirm = [
        v for v in violations if v.action_level == "confirm_required" and v.violation_id not in ack_set
    ]
    requires_risk_ack = len(unacked_confirm) > 0

    if not software_solderable:
        solderability_status: SolderabilityStatus = "blocked_invalid"
        rank_tier: RankTier = "invalid"
    elif requires_risk_ack or any(v.action_level == "confirm_required" for v in violations):
        solderability_status = "pass_with_risk_confirmation"
        rank_tier = "valid"
    else:
        solderability_status = "pass_clean"
        rank_tier = "valid"

    metrics = compute_metrics(
        project.board,
        project.netlist,
        project.constraints,
        placements,
        routing,
        state,
        routing_bridge_risks,
        pkg_high_risks,
    )
    sub_scores = compute_sub_scores(metrics, project.scoring_config)
    overall_score = (
        compute_overall_score(sub_scores, strategy_profile, project.scoring_config)
        if rank_tier == "valid"
        else None
    )

    return DrcAndScoreReport(
        drc_passed=drc_passed,
        software_solderable=software_solderable,
        solderability_status=solderability_status,
        requires_risk_ack=requires_risk_ack,
        acknowledged_warning_ids=ack_ids,
        rank_tier=rank_tier,
        violations=violations,
        scoring_config_version=project.scoring_config.version,
        metrics=metrics,
        sub_scores=sub_scores,
        overall_score=overall_score,
    )


def rank_candidates(candidates: Sequence[LayoutCandidate]) -> list[LayoutCandidate]:
    """Rank valid candidates strictly ahead of invalid ones, then by descending overall_score."""

    def _rank_key(c: LayoutCandidate) -> tuple[int, float, int, int, float]:
        ev = c.evaluation
        score = ev.overall_score if ev.overall_score is not None else -1.0
        tiebreak = (
            compute_craft_tiebreak_score(ev.metrics, score, small_board=False)
            if ev.metrics is not None
            else score
        )
        return (
            0 if ev.rank_tier == "valid" else 1,
            -score,
            0 if ev.solderability_status == "pass_clean" else 1,
            ev.metrics.routing_solder_bridge_risk_pairs if ev.metrics is not None else 999,
            -tiebreak,
        )

    return sorted(candidates, key=_rank_key)
