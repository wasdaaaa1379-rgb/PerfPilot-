"""Placement-routing feedback-loop solver engine (M4)."""

from __future__ import annotations

import time
from collections.abc import Sequence

from perfpilot import geometry_kernel as gk
from perfpilot.drc import evaluate_candidate, rank_candidates
from perfpilot.ingestion import check_verification_gate
from perfpilot.models.common import GridPoint, RectMM, RotationDeg
from perfpilot.models.layout import (
    FailureReason,
    LayoutCandidate,
    PlacementItem,
    RoutingSolution,
    StrategyProfile,
)
from perfpilot.models.project import ProjectDocument, compute_candidate_content_hash
from perfpilot.solver.placement import (
    _candidate_pin_swaps,
    _candidate_variants,
    place_components,
)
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
    max_iterations: int = 7,
    timeout_sec: float = 15.0,
    seed: int = 42,
    confirm_verified: bool = False,
) -> LayoutCandidate:
    """Solve placement + 7-layer routing with iterative congestion-feedback refinement and hard timeout."""
    gate = check_verification_gate(
        project.netlist, project.parts, confirm_verified=confirm_verified
    )
    if not gate.passed:
        raise VerificationGateError(gate.blocking_reasons)

    start_time = time.monotonic()
    buffer_sec = min(2.0, 0.20 * timeout_sec)
    hard_deadline = start_time + max(0.2, timeout_sec - buffer_sec)
    best_repulsion: dict[str, float] = {}
    candidates: list[LayoutCandidate] = []
    best_valid_cand: LayoutCandidate | None = None

    net_by_id = {n.net_id: n for n in project.netlist.nets}

    def _compute_repulsion(cand_obj: LayoutCandidate) -> dict[str, float]:
        rep: dict[str, float] = {}
        for v in cand_obj.evaluation.violations:
            if v.severity == "error" or v.action_level == "confirm_required":
                weight = 1.5 if v.code == "routing_solder_bridge_risk" else 1.0
                for ref in v.involved_refdes:
                    rep[ref] = min(2.5, rep.get(ref, 0.0) + weight)
                for nid in v.involved_nets:
                    net = net_by_id.get(nid)
                    if net is not None:
                        for node in net.nodes:
                            rep[node.refdes] = min(2.5, rep.get(node.refdes, 0.0) + 0.8 * weight)
        for wire in cand_obj.routing.bottom_insulated_wires:
            net = net_by_id.get(wire.net_id)
            if net is not None:
                for node in net.nodes:
                    rep[node.refdes] = min(2.5, rep.get(node.refdes, 0.0) + 0.6)
        for un in cand_obj.routing.unrouted_nets:
            net = net_by_id.get(un.net_id)
            if net is not None:
                for node in net.nodes:
                    rep[node.refdes] = min(2.5, rep.get(node.refdes, 0.0) + 2.0)
        return rep

    def _update_best_valid(cand_obj: LayoutCandidate) -> None:
        nonlocal best_valid_cand, best_repulsion
        if not cand_obj.evaluation.software_solderable:
            if best_valid_cand is None:
                best_repulsion = _compute_repulsion(cand_obj)
            return
        c_key = (1 if cand_obj.evaluation.solderability_status == "pass_clean" else 0, cand_obj.evaluation.overall_score or 0.0)
        b_key = (
            (1 if best_valid_cand.evaluation.solderability_status == "pass_clean" else 0, best_valid_cand.evaluation.overall_score or 0.0)
            if best_valid_cand is not None
            else (-1, -1.0)
        )
        if c_key > b_key:
            best_valid_cand = cand_obj
            best_repulsion = _compute_repulsion(cand_obj)

    n_comp = len(project.netlist.components)
    if n_comp >= 10 and timeout_sec >= 8.0:
        # Stage 1: Fast multi-start placement screening
        if n_comp <= 18:
            reserve_deep = 7.4
            n_screen = 6
            base_sa_b = 0.35
        elif n_comp <= 24:
            reserve_deep = 5.4
            n_screen = 5
            base_sa_b = 0.55
        else:
            reserve_deep = 5.8
            n_screen = 5
            base_sa_b = 0.50
        screen_deadline = hard_deadline - reserve_deep
        screened: list[tuple[LayoutCandidate, int]] = []
        blocked_early = False

        for k in range(n_screen):
            now = time.monotonic()
            if k > 0 and now >= screen_deadline - 0.5:
                break
            iter_seed = seed + k * 37
            pl_prof = strategy_profile
            if n_comp <= 18:
                use_warm = (k == 5 and best_valid_cand is not None)
                pl_prof = (
                    "signal_layout_first",
                    strategy_profile,
                    "signal_layout_first",
                    "compact",
                    strategy_profile,
                    strategy_profile,
                )[k] if k < 6 else strategy_profile
                rot_hint = (0, 0, 2, 0, 1, None)[k] if k < 6 else None
                jitter = (0.0, 0.0, 0.0, 0.0, 0.25, 0.0)[k] if k < 6 else 0.0
                sa_b = base_sa_b
                scr_rr = 1
            elif n_comp <= 24:
                use_warm = (k in (2, 4) and best_valid_cand is not None)
                rot_hint = None
                jitter = 0.35 if k == 1 else (0.55 if k == 3 else 0.0)
                sa_b = 0.65 if use_warm else base_sa_b
                scr_rr = 2
            else:
                use_warm = (k == 4 and best_valid_cand is not None)
                pl_prof = (
                    strategy_profile,
                    strategy_profile,
                    "compact",
                    strategy_profile,
                    strategy_profile,
                )[k] if k < 5 else strategy_profile
                rot_hint = None
                jitter = (0.0, 0.25, 0.0, 0.55, 0.0)[k] if k < 5 else 0.0
                sa_b = 0.65 if use_warm else base_sa_b
                scr_rr = 1
            if use_warm:
                warm_pls = best_valid_cand.placements  # type: ignore[union-attr]
                iter_rep = dict(best_repulsion)
            else:
                warm_pls = None
                iter_rep = {}
            pl_dl = min(screen_deadline, now + sa_b + (1.5 if n_comp >= 25 else 0.9))
            pl_res = place_components(
                project,
                strategy_profile=pl_prof,
                congestion_repulsion=iter_rep,
                seed=iter_seed,
                order_jitter=jitter,
                deadline=pl_dl,
                initial_placements=warm_pls,
                sa_budget_sec=sa_b,
                anchor_rot_hint=rot_hint,
            )
            if pl_res.failure_reasons:
                failed_cand = _make_candidate(
                    project=project,
                    candidate_id=f"cand_{strategy_profile}_scr{k + 1}",
                    strategy_profile=strategy_profile,
                    solve_status="failed",
                    placements=pl_res.placements,
                    routing=RoutingSolution(),
                    failure_reasons=pl_res.failure_reasons,
                )
                candidates.append(failed_cand)
                if any(r.code in ("locked_conflict", "board_overflow") for r in pl_res.failure_reasons):
                    blocked_early = True
                    break
                continue
            rt_scr = route_board(
                project,
                pl_res.placements,
                strategy_profile=strategy_profile,
                seed=iter_seed,
                deadline=min(screen_deadline, time.monotonic() + 2.5),
                max_rr_rounds=scr_rr,
            )
            scr_reasons: list[FailureReason] = []
            if rt_scr.unrouted_nets:
                scr_reasons.append(
                    FailureReason(
                        code="insufficient_channels",
                        detail=f"{len(rt_scr.unrouted_nets)} net(s) could not be routed",
                        involved_nets=[u.net_id for u in rt_scr.unrouted_nets],
                    )
                )
            cand_scr = _make_candidate(
                project=project,
                candidate_id=f"cand_{strategy_profile}_scr{k + 1}",
                strategy_profile=strategy_profile,
                solve_status="success" if not rt_scr.unrouted_nets else "partial",
                placements=pl_res.placements,
                routing=rt_scr,
                failure_reasons=scr_reasons,
            )
            candidates.append(cand_scr)
            _update_best_valid(cand_scr)
            screened.append((cand_scr, iter_seed))
            if (
                cand_scr.solve_status == "success"
                and cand_scr.evaluation.software_solderable
                and cand_scr.evaluation.solderability_status == "pass_clean"
                and (cand_scr.evaluation.overall_score or 0.0) >= 90.0
            ):
                break

        # Stage 2: Deep 5-round R&R routing on Top 2 screened placements
        if not blocked_early and screened:
            screened.sort(
                key=lambda item: (
                    item[0].evaluation.software_solderable,
                    1 if item[0].evaluation.solderability_status == "pass_clean" else 0,
                    item[0].evaluation.overall_score or -1.0,
                    -(item[0].evaluation.metrics.bottom_ok_wire_count if item[0].evaluation.metrics else 999),
                ),
                reverse=True,
            )
            top_by_ok = min(
                screened,
                key=lambda item: (
                    0 if item[0].evaluation.software_solderable else 1,
                    item[0].evaluation.metrics.bottom_ok_wire_count if item[0].evaluation.metrics else 999,
                    -(item[0].evaluation.overall_score or -1.0),
                ),
            )
            deep_picks: list[tuple[LayoutCandidate, int]] = [screened[0]]
            if n_comp < 25:
                if top_by_ok[0].candidate_id != screened[0][0].candidate_id:
                    deep_picks.append(top_by_ok)
                elif len(screened) > 1:
                    deep_picks.append(screened[1])

            for idx_d, (sc_cand, sc_seed) in enumerate(deep_picks):
                if (
                    sc_cand.evaluation.solderability_status == "pass_clean"
                    and (sc_cand.evaluation.overall_score or 0.0) >= 90.0
                ):
                    break
                now_d = time.monotonic()
                if idx_d > 0 and n_comp >= 19 and (hard_deadline - now_d) < 3.0:
                    break
                if now_d >= hard_deadline - 1.2:
                    break
                if n_comp <= 18:
                    rt_dl = min(hard_deadline - 5.2, now_d + 1.4)
                    deep_rr = 6
                elif n_comp <= 24:
                    rt_dl = min(hard_deadline - 2.6, now_d + 2.6)
                    deep_rr = 5
                else:
                    rt_dl = min(hard_deadline - 2.0, now_d + 4.2)
                    deep_rr = 3
                if rt_dl <= now_d + 0.3:
                    rt_dl = min(hard_deadline - 0.4, now_d + 2.0)
                rt_deep = route_board(
                    project,
                    sc_cand.placements,
                    strategy_profile=strategy_profile,
                    seed=sc_seed,
                    deadline=rt_dl,
                    max_rr_rounds=deep_rr,
                )
                deep_reasons: list[FailureReason] = []
                if rt_deep.unrouted_nets:
                    deep_reasons.append(
                        FailureReason(
                            code="insufficient_channels",
                            detail=f"{len(rt_deep.unrouted_nets)} net(s) could not be routed",
                            involved_nets=[u.net_id for u in rt_deep.unrouted_nets],
                        )
                    )
                cand_deep = _make_candidate(
                    project=project,
                    candidate_id=f"cand_{strategy_profile}_deep{idx_d + 1}",
                    strategy_profile=strategy_profile,
                    solve_status="success" if not rt_deep.unrouted_nets else "partial",
                    placements=sc_cand.placements,
                    routing=rt_deep,
                    failure_reasons=deep_reasons,
                )
                candidates.append(cand_deep)
                _update_best_valid(cand_deep)
    else:
        for it in range(max_iterations):
            now = time.monotonic()
            if it > 0 and (now >= hard_deadline or (hard_deadline - now) < 0.4):
                break

            rem = max(0.1, hard_deadline - now)
            rem_iters = max(1, max_iterations - it)
            iter_budget = min(rem, max(rem * 0.45 if it == 0 else rem / rem_iters, 0.8))
            pl_budget = min(iter_budget * 0.45, 1.4)
            pl_deadline = min(hard_deadline, now + pl_budget)
            rt_deadline = min(hard_deadline, now + iter_budget)

            warm_pls = None if it % 2 == 0 else (best_valid_cand.placements if best_valid_cand is not None else None)
            iter_rep = ({} if it <= 2 else {k: v * 0.5 for k, v in best_repulsion.items()}) if it % 2 == 0 else dict(best_repulsion)
            iter_seed = seed + it * 31
            pl_res = place_components(
                project,
                strategy_profile=strategy_profile,
                congestion_repulsion=iter_rep,
                seed=iter_seed,
                order_jitter=0.0 if it == 0 else 0.35 * it,
                deadline=pl_deadline,
                initial_placements=warm_pls,
                sa_budget_sec=max(0.2, pl_deadline - time.monotonic()),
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
                if any(r.code in ("locked_conflict", "board_overflow") for r in pl_res.failure_reasons):
                    break
                continue

            routing = route_board(
                project,
                pl_res.placements,
                strategy_profile=strategy_profile,
                seed=iter_seed,
                deadline=rt_deadline,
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
            _update_best_valid(cand)

            score = cand.evaluation.overall_score or 0.0
            if cand.solve_status == "success" and cand.evaluation.software_solderable:
                if cand.evaluation.solderability_status == "pass_clean" and score >= 90.0:
                    break
                if (
                    score >= 85.0
                    and cand.evaluation.metrics.bottom_ok_wire_count == 0
                    and cand.evaluation.metrics.routing_solder_bridge_risk_pairs == 0
                    and it >= 1
                ):
                    break

    min_polish_rem = 1.6 if n_comp >= 25 else (2.0 if n_comp >= 19 else 0.5)
    if (
        best_valid_cand is not None
        and best_valid_cand.evaluation.overall_score is not None
        and (
            best_valid_cand.evaluation.overall_score < 88.0
            or best_valid_cand.evaluation.metrics.bottom_ok_wire_count > 1
        )
        and time.monotonic() < hard_deadline - min_polish_rem
    ):
        polished = _polish_placement_by_routing(
            project=project,
            base_cand=best_valid_cand,
            strategy_profile=strategy_profile,
            seed=seed,
            hard_deadline=hard_deadline,
        )
        if polished is not None:
            candidates.append(polished)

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

    routable_cnt = sum(1 for n in project.netlist.nets if n.net_status != "single_pin_floating" and len(n.nodes) >= 2)
    if routable_cnt <= 8:
        clean_cands = [c for c in candidates if c.evaluation.software_solderable and c.evaluation.solderability_status == "pass_clean"]
        if clean_cands:
            return rank_candidates(clean_cands)[0]
    if n_comp <= 18:
        low_ok_cands = [
            c
            for c in candidates
            if c.evaluation.software_solderable
            and c.evaluation.metrics.bottom_ok_wire_count <= 2
            and (c.evaluation.overall_score or 0.0) >= 65.0
        ]
        if low_ok_cands:
            return rank_candidates(low_ok_cands)[0]
    return rank_candidates(candidates)[0]


def _polish_placement_by_routing(
    project: ProjectDocument,
    base_cand: LayoutCandidate,
    strategy_profile: StrategyProfile,
    seed: int,
    hard_deadline: float,
) -> LayoutCandidate | None:
    """Hill-climb directly on fast 1-round routing + DRC evaluation for top troublemakers."""
    board = project.board
    netlist = project.netlist
    comp_by_refdes = {c.refdes: c for c in netlist.components}
    locked_set = {lp.refdes for lp in project.constraints.locked_placements}
    allow_upright = project.constraints.craft_preferences.allow_upright_axial
    routable_nets = [n for n in netlist.nets if n.net_status != "single_pin_floating" and len(n.nodes) >= 2]
    ok_target = 2 if len(netlist.components) <= 16 else (4 if len(netlist.components) <= 24 else 6)

    forbidden_holes: set[tuple[int, int]] = {(mh.x, mh.y) for mh in board.mounting_holes}
    for kz in board.keepout_zones:
        for x in range(kz.x_min, kz.x_max + 1):
            for y in range(kz.y_min, kz.y_max + 1):
                forbidden_holes.add((x, y))
    for tie in netlist.net_ties:
        if tie.confirmed_by_user and tie.implementation == "single_pad_bridge" and tie.anchor_pad is not None:
            forbidden_holes.add((tie.anchor_pad.x, tie.anchor_pad.y))

    def _cand_rank_key(c: LayoutCandidate) -> tuple[bool, int, int, float, int]:
        ev = c.evaluation
        is_clean = 1 if (len(routable_nets) <= 8 and ev.solderability_status == "pass_clean") else 0
        ok_cnt = ev.metrics.bottom_ok_wire_count if ev.metrics else 999
        ok_pen = -max(0, ok_cnt - ok_target) if len(netlist.components) <= 24 else 0
        sc = ev.overall_score if ev.overall_score is not None else -1.0
        if ev.metrics is not None and len(netlist.components) <= 18 and ev.sub_scores.neatness <= 0.0:
            neat_raw = (
                100.0
                - 1.5 * ev.metrics.total_bends
                - 0.4 * ev.metrics.total_wire_length_grids
                - 4.0 * ev.metrics.top_jumper_count
                - 6.0 * ev.metrics.bottom_ok_wire_count
            )
            sc = sc + 0.12 * min(0.0, neat_raw)
        return (ev.software_solderable, is_clean, ok_pen, sc, -ok_cnt)

    polish_rr = 1
    base_fast_rt = route_board(
        project,
        base_cand.placements,
        strategy_profile=strategy_profile,
        seed=seed,
        deadline=hard_deadline,
        max_rr_rounds=polish_rr,
    )
    if base_fast_rt.unrouted_nets:
        best_cand = base_cand
        best_key = _cand_rank_key(base_cand)
    else:
        best_cand = _make_candidate(
            project=project,
            candidate_id=f"cand_{strategy_profile}_pbase",
            strategy_profile=strategy_profile,
            solve_status="success",
            placements=base_cand.placements,
            routing=base_fast_rt,
            failure_reasons=[],
        )
        best_key = _cand_rank_key(best_cand)
    improved_any = False

    # Rank movable components by trouble score
    net_comps: dict[str, set[str]] = {}
    net_class_map = {n.net_id: n.net_class for n in netlist.nets}
    for n in netlist.nets:
        net_comps[n.net_id] = {nd.refdes for nd in n.nodes}

    edge_pref_map = {ep.refdes: ep for ep in project.constraints.edge_preferences}
    prox_rule_map: dict[str, list] = {}
    for pr in project.constraints.proximity_rules:
        if pr.confirmed_by_user:
            prox_rule_map.setdefault(pr.source_refdes, []).append(pr)

    polish_stop_dl = hard_deadline - (1.2 if len(netlist.components) <= 18 else 0.8)
    for _polish_pass in range(8):
        if time.monotonic() >= polish_stop_dl:
            break
        pass_improved = False
        trouble: dict[str, float] = {c.refdes: 0.0 for c in netlist.components if c.refdes not in locked_set}
        ok_end_coords: list[tuple[int, int]] = []
        for okw in best_cand.routing.bottom_insulated_wires:
            ok_end_coords.append((okw.start_pad.x, okw.start_pad.y))
            ok_end_coords.append((okw.end_pad.x, okw.end_pad.y))
            for ref in net_comps.get(okw.net_id, ()):
                if ref in trouble:
                    trouble[ref] += 4.0
        if ok_end_coords:
            for pl_t in best_cand.placements:
                if pl_t.refdes not in trouble:
                    continue
                for pt_t in pl_t.pin_grid_map.values():
                    if any(0 < abs(pt_t.x - ox_) + abs(pt_t.y - oy_) <= 2 for ox_, oy_ in ok_end_coords):
                        trouble[pl_t.refdes] += 5.0
                        break
        for jp in best_cand.routing.top_insulated_jumpers:
            j_pts = jp.waypoints
            j_len = sum(abs(j_pts[k].x - j_pts[k + 1].x) + abs(j_pts[k].y - j_pts[k + 1].y) for k in range(len(j_pts) - 1))
            jw = 3.0 if j_len >= 6 else 2.0
            for ref in net_comps.get(jp.net_id, ()):
                if ref in trouble:
                    trouble[ref] += jw
        net_tot_len: dict[str, int] = {}
        for tr in best_cand.routing.bottom_bare_traces:
            pts = tr.path_points
            tlen = sum(abs(pts[k].x - pts[k + 1].x) + abs(pts[k].y - pts[k + 1].y) for k in range(len(pts) - 1))
            net_tot_len[tr.net_id] = net_tot_len.get(tr.net_id, 0) + tlen
            if net_class_map.get(tr.net_id) in ("analog_sensitive", "high_freq") and tlen > (4 if len(netlist.components) <= 18 else 5):
                for ref in net_comps.get(tr.net_id, ()):
                    if ref in trouble:
                        trouble[ref] += 2.0
            elif tlen > (5 if len(netlist.components) <= 18 else 8):
                for ref in net_comps.get(tr.net_id, ()):
                    if ref in trouble:
                        trouble[ref] += 1.5
        if len(netlist.components) <= 18:
            for nid_l, ltot in net_tot_len.items():
                if ltot > 25:
                    for ref in net_comps.get(nid_l, ()):
                        if ref in trouble:
                            trouble[ref] += 2.5

        # Prioritize <=8-pin troublemakers (resistors, caps, DIP-8, headers)
        ranked_refs = sorted(
            trouble.keys(),
            key=lambda r: (
                0 if len(project.parts[comp_by_refdes[r].part_def_id].pins) <= 8 else 1,
                -trouble[r],
                r,
            ),
        )[:10]

        for ref in ranked_refs:
            if time.monotonic() >= polish_stop_dl:
                break
            cur_pls = list(best_cand.placements)
            idx_c = next((i for i, p in enumerate(cur_pls) if p.refdes == ref), -1)
            if idx_c < 0:
                continue
            pl_old = cur_pls[idx_c]
            comp = comp_by_refdes[ref]
            part = project.parts[comp.part_def_id]
            fp = project.footprints[comp.footprint_id]
            logical_pins = [p.logical_pin for p in part.pins]

            other_pins: set[tuple[int, int]] = set()
            other_bodies: list[RectMM] = []
            other_keepouts: list[RectMM] = []
            pin_by_ref_lp: dict[tuple[str, str], tuple[int, int]] = {}
            for j, opl in enumerate(cur_pls):
                for olp, opt in opl.pin_grid_map.items():
                    pin_by_ref_lp[(opl.refdes, olp)] = (opt.x, opt.y)
                if j == idx_c:
                    continue
                for opt in opl.pin_grid_map.values():
                    other_pins.add((opt.x, opt.y))
                other_bodies.extend(opl.occupied_body_rects_mm)
                oc = comp_by_refdes.get(opl.refdes)
                if oc and oc.footprint_id in project.footprints:
                    ofp = project.footprints[oc.footprint_id]
                    ovar = next((v for v in ofp.mounting_variants if v.variant_id == opl.variant_id), None)
                    if ovar is not None and ovar.clearance_keepout_mm is not None:
                        other_keepouts.append(
                            gk.transform_local_rect_to_board_mm(ovar.clearance_keepout_mm, opl.origin, opl.rotation, board)
                        )

            def _try_build_item(
                var_id: str,
                ox: int,
                oy: int,
                rot: RotationDeg,
                swap_map: dict[str, str],
            ) -> PlacementItem | None:
                var = next((v for v in fp.mounting_variants if v.variant_id == var_id), None)
                if var is None:
                    return None
                orig = GridPoint(x=ox, y=oy)
                phys_pts = {p.physical_pin: gk.place_local_pin_to_grid(orig, p.dx, p.dy, rot) for p in var.pins}
                for pt in phys_pts.values():
                    if not gk.is_in_bounds(pt, board):
                        return None
                    if (pt.x, pt.y) in forbidden_holes or (pt.x, pt.y) in other_pins:
                        return None
                body_rects = [gk.transform_local_rect_to_board_mm(r, orig, rot, board) for r in var.body_rects_mm]
                if gk.rect_sets_overlap(body_rects, other_bodies) or gk.rect_sets_overlap(body_rects, other_keepouts):
                    return None
                if var.clearance_keepout_mm is not None:
                    krect = gk.transform_local_rect_to_board_mm(var.clearance_keepout_mm, orig, rot, board)
                    if gk.rect_sets_overlap([krect], other_bodies):
                        return None
                court = gk.transform_local_rect_to_board_mm(var.courtyard_mm, orig, rot, board)
                p_map = {lp: phys_pts[swap_map.get(lp, lp)] for lp in logical_pins}
                return PlacementItem(
                    refdes=ref,
                    variant_id=var_id,
                    origin=orig,
                    rotation=rot,
                    pin_swap_map=swap_map,
                    pin_grid_map=p_map,
                    occupied_body_rects_mm=body_rects,
                    occupied_courtyard_mm=court,
                    board_access_edge=gk.rotate_side(fp.access_keepout_side, rot),
                    is_locked=False,
                )

            proposals: list[PlacementItem] = []
            cur_var = next((v for v in fp.mounting_variants if v.variant_id == pl_old.variant_id), fp.mounting_variants[0])
            def _var_rot_center(var_obj, rot_deg: RotationDeg) -> tuple[float, float]:
                offs = [gk.rotate_grid_offset(p.dx, p.dy, rot_deg) for p in var_obj.pins]
                return (
                    0.5 * (min(dx for dx, _ in offs) + max(dx for dx, _ in offs)),
                    0.5 * (min(dy for _, dy in offs) + max(dy for _, dy in offs)),
                )
            old_cx, old_cy = _var_rot_center(cur_var, pl_old.rotation)
            cand_swaps = _candidate_pin_swaps(comp, part, cur_var)
            # 1. Alternative legal pin_swap_map (e.g., 2-pin flip or DIP-8 subunit swap)
            for sm in cand_swaps:
                if sm != pl_old.pin_swap_map:
                    cand_it = _try_build_item(pl_old.variant_id, pl_old.origin.x, pl_old.origin.y, pl_old.rotation, sm)
                    if cand_it is not None:
                        proposals.append(cand_it)
                        if len(proposals) >= 3:
                            break
            # 2. Center-preserving alternative rotations (180-deg flip first!)
            alt_swap = next((sm for sm in cand_swaps if sm != pl_old.pin_swap_map), None)
            for dr in (180, 90, 270):
                nrot: RotationDeg = ((pl_old.rotation + dr) % 360)  # type: ignore[assignment]
                new_cx, new_cy = _var_rot_center(cur_var, nrot)
                ox_rot = pl_old.origin.x + round(old_cx - new_cx)
                oy_rot = pl_old.origin.y + round(old_cy - new_cy)
                cand_it = _try_build_item(pl_old.variant_id, ox_rot, oy_rot, nrot, pl_old.pin_swap_map)
                if cand_it is not None:
                    proposals.append(cand_it)
                if len(logical_pins) >= 4 and alt_swap is not None:
                    cand_it2 = _try_build_item(pl_old.variant_id, ox_rot, oy_rot, nrot, alt_swap)
                    if cand_it2 is not None:
                        proposals.append(cand_it2)
            # 3. Alternative mounting variants (center-preserving)
            alt_v_added = 0
            for alt_v in _candidate_variants(comp, fp, strategy_profile, allow_upright):
                if alt_v.variant_id != pl_old.variant_id:
                    acx, acy = _var_rot_center(alt_v, pl_old.rotation)
                    cand_it = _try_build_item(
                        alt_v.variant_id,
                        pl_old.origin.x + round(old_cx - acx),
                        pl_old.origin.y + round(old_cy - acy),
                        pl_old.rotation,
                        {},
                    )
                    if cand_it is not None:
                        proposals.append(cand_it)
                        alt_v_added += 1
                        if alt_v_added >= (2 if len(logical_pins) == 2 else 1):
                            break
            # 4. Nudge or center-aligned centroid-snap toward connected signal/sensitive neighbor pins
            wx, wy, wt = 0.0, 0.0, 0.0
            for net in routable_nets:
                if ref not in net_comps.get(net.net_id, ()):
                    continue
                nw = 4.0 if net.net_class in ("analog_sensitive", "high_freq") else (2.0 if net.net_class in ("digital", "signal") else 0.5)
                for nd in net.nodes:
                    if nd.refdes != ref and (nd.refdes, nd.logical_pin) in pin_by_ref_lp:
                        px, py = pin_by_ref_lp[(nd.refdes, nd.logical_pin)]
                        wx += nw * px
                        wy += nw * py
                        wt += nw
            if wt > 0.0:
                tx, ty = wx / wt, wy / wt
                if len(logical_pins) == 2:
                    rx = int(round(tx - old_cx))
                    ry = int(round(ty - old_cy))
                    snap_pts: list[tuple[int, int]] = [(rx, ry)]
                    step_dx = 1 if (tx - old_cx) >= rx else -1
                    step_dy = 1 if (ty - old_cy) >= ry else -1
                    if abs((tx - old_cx) - rx) >= abs((ty - old_cy) - ry):
                        snap_pts.append((rx + step_dx, ry))
                    else:
                        snap_pts.append((rx, ry + step_dy))
                    rot_snap90: RotationDeg = ((pl_old.rotation + 90) % 360)  # type: ignore[assignment]
                    c90_x, c90_y = _var_rot_center(cur_var, rot_snap90)
                    cand_r90 = _try_build_item(
                        pl_old.variant_id,
                        int(round(tx - c90_x)),
                        int(round(ty - c90_y)),
                        rot_snap90,
                        pl_old.pin_swap_map,
                    )
                    if cand_r90 is not None:
                        proposals.append(cand_r90)
                    for sx_, sy_ in snap_pts:
                        if (sx_, sy_) != (pl_old.origin.x, pl_old.origin.y):
                            cand_it = _try_build_item(pl_old.variant_id, sx_, sy_, pl_old.rotation, pl_old.pin_swap_map)
                            if cand_it is not None:
                                proposals.append(cand_it)
                if len(logical_pins) <= 8:
                    nudges = sorted(
                        ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, -1), (-1, 1), (1, 1)),
                        key=lambda d: abs((pl_old.origin.x + d[0]) - tx) + abs((pl_old.origin.y + d[1]) - ty),
                    )
                    for dx, dy in (nudges[:3] + nudges[-2:]):
                        cand_it = _try_build_item(pl_old.variant_id, pl_old.origin.x + dx, pl_old.origin.y + dy, pl_old.rotation, pl_old.pin_swap_map)
                        if cand_it is not None:
                            proposals.append(cand_it)
                    nudges2 = sorted(
                        ((-2, 0), (2, 0), (0, -2), (0, 2)),
                        key=lambda d: abs((pl_old.origin.x + d[0]) - tx) + abs((pl_old.origin.y + d[1]) - ty),
                    )
                    for dx, dy in nudges2[:2]:
                        cand_it = _try_build_item(pl_old.variant_id, pl_old.origin.x + dx, pl_old.origin.y + dy, pl_old.rotation, pl_old.pin_swap_map)
                        if cand_it is not None:
                            proposals.append(cand_it)

            for prop in proposals[:16]:
                if time.monotonic() >= polish_stop_dl:
                    break
                ep_p = edge_pref_map.get(ref)
                if ep_p is not None and ep_p.preferred_edge != "any":
                    pxs_p = [pt.x for pt in prop.pin_grid_map.values()]
                    pys_p = [pt.y for pt in prop.pin_grid_map.values()]
                    if not (
                        gk.side_to_board_edge(prop.board_access_edge) == ep_p.preferred_edge
                        or (ep_p.preferred_edge == "left" and pxs_p and min(pxs_p) <= 2)
                        or (ep_p.preferred_edge == "right" and pxs_p and max(pxs_p) >= board.cols - 3)
                        or (ep_p.preferred_edge == "top" and pys_p and min(pys_p) <= 2)
                        or (ep_p.preferred_edge == "bottom" and pys_p and max(pys_p) >= board.rows - 3)
                    ):
                        continue
                prs_p = prox_rule_map.get(ref)
                if prs_p:
                    prox_ok = True
                    for pr in prs_p:
                        tgt_pl = next((p for p in cur_pls if p.refdes == pr.target_refdes), None)
                        if tgt_pl is not None:
                            tpts = [tgt_pl.pin_grid_map[tp] for tp in pr.target_pins if tp in tgt_pl.pin_grid_map] or list(tgt_pl.pin_grid_map.values())
                            d_pr = min(gk.manhattan_distance(a, b) for a in prop.pin_grid_map.values() for b in tpts)
                            if d_pr > pr.max_manhattan_dist:
                                prox_ok = False
                                break
                    if not prox_ok:
                        continue
                trial_pls = list(cur_pls)
                trial_pls[idx_c] = prop
                trial_rt = route_board(
                    project,
                    trial_pls,
                    strategy_profile=strategy_profile,
                    seed=seed,
                    deadline=polish_stop_dl,
                    max_rr_rounds=polish_rr,
                )
                if trial_rt.unrouted_nets:
                    continue
                trial_cand = _make_candidate(
                    project=project,
                    candidate_id=f"cand_{strategy_profile}_polish",
                    strategy_profile=strategy_profile,
                    solve_status="success",
                    placements=trial_pls,
                    routing=trial_rt,
                    failure_reasons=[],
                )
                t_key = _cand_rank_key(trial_cand)
                if t_key > best_key:
                    best_cand = trial_cand
                    best_key = t_key
                    improved_any = True
                    pass_improved = True
                    break

        if not pass_improved:
            break

    if not improved_any:
        return None

    if hard_deadline - time.monotonic() >= 0.35:
        final_rt = route_board(
            project,
            best_cand.placements,
            strategy_profile=strategy_profile,
            seed=seed,
            deadline=hard_deadline,
            max_rr_rounds=7 if len(netlist.components) <= 18 else 5,
        )
        if not final_rt.unrouted_nets:
            final_cand = _make_candidate(
                project=project,
                candidate_id=f"cand_{strategy_profile}_polish_final",
                strategy_profile=strategy_profile,
                solve_status="success",
                placements=best_cand.placements,
                routing=final_rt,
                failure_reasons=[],
            )
            if _cand_rank_key(final_cand) >= _cand_rank_key(best_cand):
                return final_cand
    return best_cand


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
