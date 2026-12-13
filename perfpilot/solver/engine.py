"""Placement-routing feedback-loop solver engine (M4)."""

from __future__ import annotations

import time
from collections.abc import Sequence

from perfpilot.drc import evaluate_candidate, rank_candidates
from perfpilot.ingestion import check_verification_gate
from perfpilot.models.layout import (
    FailureReason,
    LayoutCandidate,
    RoutingSolution,
    StrategyProfile,
)
from perfpilot.models.project import ProjectDocument, compute_candidate_content_hash
from perfpilot.solver.placement import place_components
from perfpilot.solver.router import route_board


class VerificationGateError(ValueError):
    """Raised when attempting to solve an unverified netlist without confirm_verified=True."""

    def __init__(self, blocking_reasons: list[str]) -> None:
        self.blocking_reasons = blocking_reasons
        super().__init__(
            "Netlist failed mandatory verification gate: " + "; ".join(blocking_reasons)
        )


def _make_candidate(
    project: ProjectDocument,
    candidate_id: str,
    strategy_profile: StrategyProfile,
    solve_status: str,
    placements: list,
    routing: RoutingSolution,
    failure_reasons: list[FailureReason],
) -> LayoutCandidate:
    evaluation = evaluate_candidate(
        project,
        placements,
        routing,
        strategy_profile=strategy_profile,
    )
    if solve_status == "success" and not evaluation.software_solderable:
        solve_status = "partial"
    placeholder = LayoutCandidate(
        candidate_id=candidate_id,
        candidate_revision=1,
        candidate_content_hash="0" * 64,
        strategy_profile=strategy_profile,
        solve_status=solve_status,  # type: ignore[arg-type]
        failure_reasons=failure_reasons,
        placements=placements,
        routing=routing,
        evaluation=evaluation,
    )
    content_hash = compute_candidate_content_hash(
        project.board,
        project.netlist,
        project.parts,
        project.footprints,
        placeholder,
        project.constraints,
    )
    return placeholder.model_copy(update={"candidate_content_hash": content_hash})


def solve_project(
    project: ProjectDocument,
    strategy_profile: StrategyProfile = "easy_solder",
    max_iterations: int = 5,
    timeout_sec: float = 15.0,
    seed: int = 42,
    confirm_verified: bool = False,
) -> LayoutCandidate:
    """Solve placement + 7-layer routing with iterative congestion-feedback refinement."""
    gate = check_verification_gate(
        project.netlist, project.parts, confirm_verified=confirm_verified
    )
    if not gate.passed:
        raise VerificationGateError(gate.blocking_reasons)

    start_time = time.monotonic()
    congestion_repulsion: dict[str, float] = {}
    candidates: list[LayoutCandidate] = []

    for it in range(max_iterations):
        if it > 0 and (time.monotonic() - start_time) >= timeout_sec:
            break

        pl_res = place_components(
            project,
            strategy_profile=strategy_profile,
            congestion_repulsion=congestion_repulsion,
            seed=seed + it,
            order_jitter=0.0 if it == 0 else 0.3 * it,
        )

        if pl_res.failure_reasons:
            failed_cand = _make_candidate(
                project=project,
                candidate_id=f"cand_{strategy_profile}_it{it + 1}",
                strategy_profile=strategy_profile,
                solve_status="failed",
                placements=pl_res.placements,
                routing=RoutingSolution(),
                failure_reasons=pl_res.failure_reasons,
            )
            candidates.append(failed_cand)
            # Locked conflicts or board overflows cannot be fixed by congestion repulsion
            if any(r.code in ("locked_conflict", "board_overflow") for r in pl_res.failure_reasons):
                break
            continue

        routing = route_board(
            project,
            pl_res.placements,
            strategy_profile=strategy_profile,
            seed=seed + it,
        )

        failure_reasons: list[FailureReason] = []
        if routing.unrouted_nets:
            failure_reasons.append(
                FailureReason(
                    code="insufficient_channels",
                    detail=f"{len(routing.unrouted_nets)} net(s) could not be routed",
                    involved_nets=[u.net_id for u in routing.unrouted_nets],
                )
            )

        cand = _make_candidate(
            project=project,
            candidate_id=f"cand_{strategy_profile}_it{it + 1}",
            strategy_profile=strategy_profile,
            solve_status="success" if not routing.unrouted_nets else "partial",
            placements=pl_res.placements,
            routing=routing,
            failure_reasons=failure_reasons,
        )
        candidates.append(cand)

        if (
            cand.solve_status == "success"
            and cand.evaluation.software_solderable
            and (
                cand.evaluation.solderability_status == "pass_clean"
                or it >= 1
            )
        ):
            break

        # Feed DRC/unrouted congestion back to placer for next iteration
        for v in cand.evaluation.violations:
            if v.severity == "error" or v.action_level == "confirm_required":
                for ref in v.involved_refdes:
                    congestion_repulsion[ref] = congestion_repulsion.get(ref, 0.0) + 1.5
                for nid in v.involved_nets:
                    for net in project.netlist.nets:
                        if net.net_id == nid:
                            for node in net.nodes:
                                congestion_repulsion[node.refdes] = (
                                    congestion_repulsion.get(node.refdes, 0.0) + 0.8
                                )
        for un in routing.unrouted_nets:
            for net in project.netlist.nets:
                if net.net_id == un.net_id:
                    for node in net.nodes:
                        congestion_repulsion[node.refdes] = (
                            congestion_repulsion.get(node.refdes, 0.0) + 2.0
                        )

    if not candidates:
        return _make_candidate(
            project=project,
            candidate_id=f"cand_{strategy_profile}_timeout",
            strategy_profile=strategy_profile,
            solve_status="failed",
            placements=[],
            routing=RoutingSolution(),
            failure_reasons=[FailureReason(code="timeout", detail="Solver budget exhausted")],
        )

    return rank_candidates(candidates)[0]


def solve_multi_strategy(
    project: ProjectDocument,
    profiles: Sequence[StrategyProfile] = ("easy_solder", "signal_layout_first", "compact"),
    max_iterations: int = 3,
    timeout_sec: float = 15.0,
    seed: int = 42,
    confirm_verified: bool = False,
) -> list[LayoutCandidate]:
    """Generate and rank candidates across multiple strategy profiles."""
    results = [
        solve_project(
            project,
            strategy_profile=prof,
            max_iterations=max_iterations,
            timeout_sec=timeout_sec,
            seed=seed,
            confirm_verified=confirm_verified,
        )
        for prof in profiles
    ]
    return rank_candidates(results)
