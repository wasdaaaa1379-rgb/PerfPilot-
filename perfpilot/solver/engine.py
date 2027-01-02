"""Placement-routing feedback-loop solver engine (M4)."""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence

from perfpilot import geometry_kernel as gk
from perfpilot.drc import (
    compute_bare_trace_bend_stats,
    compute_craft_tiebreak_score,
    compute_fast_metrics,
    compute_placement_bbox_grids,
    compute_unclamped_overall_score,
    evaluate_candidate,
    rank_candidates,
)
from perfpilot.drc.grid_state import count_path_bends
from perfpilot.ingestion import check_verification_gate
from perfpilot.models.common import GridPoint, RectMM, RotationDeg
from perfpilot.models.constraints import EdgePreference
from perfpilot.models.layout import (
    FailureReason,
    LayoutCandidate,
    PlacementItem,
    RoutingSolution,
    StrategyProfile,
)
from perfpilot.models.project import ProjectDocument, compute_candidate_content_hash
from perfpilot.solver.placement import (
    _build_effective_pin_nets,
    _candidate_pin_swaps,
    _candidate_variants,
    _pin_swap_net_signature,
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


def _fast_count_routing_bridge_risks(
    project: ProjectDocument,
    placements: Sequence[PlacementItem],
    routing: RoutingSolution,
) -> int:
    """Lightweight grid-only count of routing_solder_bridge_risk pairs (aligned with checks.py)."""
    bare_by_net: dict[str, set[tuple[int, int]]] = {}
    bare_touch_count: dict[tuple[int, int], int] = {}
    solder_bridge_cells: set[tuple[int, int]] = set()
    soldered_cells: set[tuple[int, int]] = set()

    for tr in routing.bottom_bare_traces:
        pts = bare_by_net.setdefault(tr.net_id, set())
        exp = [(p.x, p.y) for p in gk.expand_ortho_grid_path(tr.path_points)]
        pts.update(exp)
        soldered_cells.add((tr.start_pad.x, tr.start_pad.y))
        soldered_cells.add((tr.end_pad.x, tr.end_pad.y))
        if exp:
            soldered_cells.add(exp[0])
            soldered_cells.add(exp[-1])
        seen_tr = set(exp)
        for xy in seen_tr:
            bare_touch_count[xy] = bare_touch_count.get(xy, 0) + 1
        if tr.routing_method == "solder_bridge":
            solder_bridge_cells.update(seen_tr)
            soldered_cells.update(seen_tr)

    for br in routing.bent_lead_bridges:
        pts = bare_by_net.setdefault(br.net_id, set())
        exp = [(p.x, p.y) for p in gk.expand_ortho_grid_path(br.path_points)]
        pts.update(exp)
        if exp:
            soldered_cells.add(exp[0])
            soldered_cells.add(exp[-1])
        soldered_cells.add((br.target_pad.x, br.target_pad.y))
        seen_br = set(exp)
        for xy in seen_br:
            bare_touch_count[xy] = bare_touch_count.get(xy, 0) + 1

    if not bare_by_net:
        return 0

    for xy, cnt in bare_touch_count.items():
        if cnt >= 2:
            soldered_cells.add(xy)

    pad_exposed: dict[tuple[int, int], set[str]] = {}
    for nid, pts in bare_by_net.items():
        for xy in pts:
            pad_exposed.setdefault(xy, set()).add(nid)

    pl_by_ref = {pl.refdes: pl for pl in placements}
    for net in project.netlist.nets:
        if net.net_status == "single_pin_floating":
            continue
        for nd in net.nodes:
            pl = pl_by_ref.get(nd.refdes)
            if pl is not None and nd.logical_pin in pl.pin_grid_map:
                pt = pl.pin_grid_map[nd.logical_pin]
                xy = (pt.x, pt.y)
                pad_exposed.setdefault(xy, set()).add(net.net_id)
                soldered_cells.add(xy)

    same_comp_pairs: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    for pl in placements:
        pcoords = [(pt.x, pt.y) for pt in pl.pin_grid_map.values()]
        for i in range(len(pcoords)):
            ax, ay = pcoords[i]
            for j in range(i + 1, len(pcoords)):
                bx, by = pcoords[j]
                if abs(ax - bx) + abs(ay - by) == 1:
                    a, b = (pcoords[i], pcoords[j]) if pcoords[i] < pcoords[j] else (pcoords[j], pcoords[i])
                    same_comp_pairs.add((a, b))

    single_pad_exempt: dict[tuple[int, int], set[str]] = {}
    real_by_tie = {r.tie_id: r for r in routing.net_tie_realizations}
    for tie in project.netlist.net_ties:
        if tie.confirmed_by_user and tie.implementation == "single_pad_bridge":
            real = real_by_tie.get(tie.tie_id)
            anchor = (real.pad if real and real.pad is not None else None) or tie.anchor_pad
            if anchor is not None:
                single_pad_exempt[(anchor.x, anchor.y)] = set(tie.connected_nets)

    cand_by_nets: dict[tuple[str, str], set[tuple[tuple[int, int], tuple[int, int]]]] = {}
    for na, pts in bare_by_net.items():
        for pa in pts:
            ex_a = single_pad_exempt.get(pa)
            px, py = pa
            for pb in ((px + 1, py), (px - 1, py), (px, py + 1), (px, py - 1)):
                nb_nets = pad_exposed.get(pb)
                if not nb_nets:
                    continue
                pair_xy = (pa, pb) if pa < pb else (pb, pa)
                if pair_xy in same_comp_pairs:
                    continue
                ex_b = single_pad_exempt.get(pb)
                for nb in nb_nets:
                    if nb == na:
                        continue
                    if (ex_a and na in ex_a and nb in ex_a) or (ex_b and na in ex_b and nb in ex_b):
                        continue
                    if na < nb:
                        cand_by_nets.setdefault((na, nb), set()).add((pa, pb))
                    else:
                        cand_by_nets.setdefault((nb, na), set()).add((pb, pa))

    risk_pairs: set[tuple[str, str, tuple[int, int], tuple[int, int]]] = set()
    for (n1, n2), directed_pairs in cand_by_nets.items():
        pair_list = list(directed_pairs)
        for p1, p2 in pair_list:
            if (p1 in soldered_cells and p2 in soldered_cells) or (
                p1 in solder_bridge_cells or p2 in solder_bridge_cells
            ):
                a, b = (p1, p2) if p1 < p2 else (p2, p1)
                risk_pairs.add((n1, n2, a, b))
        if len(pair_list) >= 3:
            n_p = len(pair_list)
            visited = [False] * n_p
            for i in range(n_p):
                if visited[i]:
                    continue
                comp_idx = [i]
                visited[i] = True
                head = 0
                while head < len(comp_idx):
                    cur = comp_idx[head]
                    head += 1
                    a1, b1 = pair_list[cur]
                    for j in range(n_p):
                        if visited[j]:
                            continue
                        a2, b2 = pair_list[j]
                        dax = abs(a1[0] - a2[0])
                        day = abs(a1[1] - a2[1])
                        dbx = abs(b1[0] - b2[0])
                        dby = abs(b1[1] - b2[1])
                        if max(dax, day) <= 1 and max(dbx, dby) <= 1 and (dax + day + dbx + dby) <= 2:
                            visited[j] = True
                            comp_idx.append(j)
                if len(comp_idx) >= 3:
                    for idx_c in comp_idx:
                        p1, p2 = pair_list[idx_c]
                        a, b = (p1, p2) if p1 < p2 else (p2, p1)
                        risk_pairs.add((n1, n2, a, b))
    return len(risk_pairs)


def _dip_orient_consistent(
    project: ProjectDocument,
    placements: Sequence[PlacementItem],
) -> bool:
    """Return True if all non-locked DIP ICs on the board share a uniform rotation."""
    locked_refs = {lp.refdes for lp in project.constraints.locked_placements}
    comp_by_ref = {c.refdes: c for c in project.netlist.components}
    rots: set[int] = set()
    for pl in placements:
        if pl.refdes in locked_refs:
            continue
        comp = comp_by_ref.get(pl.refdes)
        if comp is not None and comp.footprint_id in project.footprints:
            if project.footprints[comp.footprint_id].category == "dip":
                rots.add(pl.rotation)
    return len(rots) <= 1


def _fast_estimate_routing_score(
    project: ProjectDocument,
    placements: Sequence[PlacementItem],
    routing: RoutingSolution,
    strategy_profile: StrategyProfile = "easy_solder",
    *,
    bridge_risk_pairs: int | None = None,
) -> float:
    """Dead-zone-free, scale-normalized fast score backed by drc.scoring (no 0-score floor)."""
    if bridge_risk_pairs is None:
        bridge_risk_pairs = _fast_count_routing_bridge_risks(project, placements, routing)

    metrics = compute_fast_metrics(
        project.board,
        project.netlist,
        project.constraints,
        placements,
        routing,
        routing_bridge_risk_pairs=bridge_risk_pairs,
    )
    score = compute_unclamped_overall_score(
        metrics,
        strategy_profile,
        project.scoring_config,
    )
    if routing.unrouted_nets:
        return -10000.0 - 1000.0 * len(routing.unrouted_nets) + score
    return score


def _count_solder_access_body_blocks(
    project: ProjectDocument,
    placements: Sequence[PlacementItem],
) -> tuple[int, set[str]]:
    """Count body-to-solder_access_zone obstructions and involved refdes (exact parity with DRC)."""
    board = project.board
    comp_by_refdes = {c.refdes: c for c in project.netlist.components}
    footprints = project.footprints
    count = 0
    involved: set[str] = set()
    for pl in placements:
        comp = comp_by_refdes.get(pl.refdes)
        if comp is None or comp.footprint_id not in footprints:
            continue
        fp = footprints[comp.footprint_id]
        variant = next((v for v in fp.mounting_variants if v.variant_id == pl.variant_id), None)
        if variant is None or not variant.solder_access_zones:
            continue
        for zone in variant.solder_access_zones:
            pad_pt = gk.place_local_pin_to_grid(
                pl.origin, zone.pad_offset.x, zone.pad_offset.y, pl.rotation
            )
            pad_mm = gk.grid_to_mm(pad_pt, board)
            rot_side = gk.rotate_approach_cone_side(zone.approach_cone_side, pl.rotation)
            pad_r = zone.min_clear_radius_mm + 0.2
            px_mm, py_mm = pad_mm.x_mm, pad_mm.y_mm
            for other_pl in placements:
                if other_pl.refdes == pl.refdes:
                    continue
                blocked = False
                for rect in other_pl.occupied_body_rects_mm:
                    if (
                        px_mm < rect.x_min - pad_r
                        or px_mm > rect.x_max + pad_r
                        or py_mm < rect.y_min - pad_r
                        or py_mm > rect.y_max + pad_r
                    ):
                        continue
                    if gk.solder_access_zone_blocked_by_rect_mm(
                        pad_mm, rot_side, zone.min_clear_radius_mm, rect
                    ):
                        blocked = True
                        break
                if blocked:
                    count += 1
                    involved.add(pl.refdes)
                    involved.add(other_pl.refdes)
    return count, involved


def _solver_candidate_rank_key(
    project: ProjectDocument,
    cand: LayoutCandidate,
    strategy_profile: StrategyProfile,
    *,
    routable_cnt: int | None = None,
    bare_hdr_groups: Mapping[str, Sequence[str]] | None = None,
    edge_pref_map: Mapping[str, EdgePreference] | None = None,
    prox_max_req: float | None = None,
    require_tight_dec: bool = False,
    include_zero_br: bool = True,
    include_is_clean: bool = True,
    include_dip_cons: bool = True,
    include_zero_fly: bool = True,
    include_ok_pen: bool = True,
    ok_target: int | None = None,
    small_board_craft: bool | None = None,
    hdr_soft_penalty: bool = False,
    include_bare_bends_tie: bool = False,
) -> tuple[bool, int, int, int, int, int, int, int, int, int, int, float, int, int, int, float]:
    """Unified solver candidate rank key backed by scoring.compute_craft_tiebreak_score."""
    ev = cand.evaluation
    m = ev.metrics
    n_comp = len(project.netlist.components)
    r_cnt = (
        routable_cnt
        if routable_cnt is not None
        else sum(
            1
            for n in project.netlist.nets
            if n.net_status != "single_pin_floating" and len(n.nodes) >= 2
        )
    )
    eff_ok_target = (
        ok_target
        if ok_target is not None
        else (2 if n_comp <= 18 else (4 if n_comp <= 24 else 6))
    )
    br_cnt = m.routing_solder_bridge_risk_pairs if m is not None else 999
    ok_cnt = m.bottom_ok_wire_count if m is not None else 999
    jp_cnt = m.top_jumper_count if m is not None else 999
    max_dec = m.max_decoupling_dist_grids if m is not None else 0.0
    bare_bends = m.bare_trace_bend_count if m is not None else 0

    zero_br = (1 if br_cnt == 0 else 0) if include_zero_br else 1
    is_clean = (1 if ev.solderability_status == "pass_clean" else 0) if include_is_clean else 0
    dip_cons = (
        (1 if _dip_orient_consistent(project, cand.placements) else 0)
        if include_dip_cons
        else 1
    )
    zero_fly = (
        1
        if (
            include_zero_fly
            and r_cnt <= 8
            and strategy_profile == "easy_solder"
            and ok_cnt == 0
            and jp_cnt == 0
        )
        else 0
    )
    prox_within = (
        1 if (prox_max_req is None or (m is not None and max_dec <= prox_max_req)) else 0
    )
    dec_tight = (
        1 if (not require_tight_dec or (m is not None and max_dec <= 1.0)) else 0
    )
    ok_pen = -max(0, ok_cnt - eff_ok_target) if (include_ok_pen and n_comp <= 24) else 0

    if bare_hdr_groups:
        ep_map = (
            edge_pref_map
            if edge_pref_map is not None
            else {ep.refdes: ep for ep in project.constraints.edge_preferences}
        )
        hdr_w5, hdr_ex5, hdr_ex3, hdr_perp = _bare_header_sibling_summary(
            bare_hdr_groups, cand.placements, ep_map
        )
    else:
        hdr_w5, hdr_ex5, hdr_ex3, hdr_perp = True, 0, 0, 0

    sc = ev.overall_score if ev.overall_score is not None else -1.0
    use_small = (
        small_board_craft
        if small_board_craft is not None
        else (n_comp <= 18 and ok_cnt <= eff_ok_target)
    )
    sc_adj = (
        compute_craft_tiebreak_score(m, sc, small_board=use_small)
        if m is not None
        else sc
    )
    if hdr_soft_penalty and bare_hdr_groups:
        sc_adj -= 0.15 * hdr_ex3 + 0.15 * hdr_perp

    solder_blk_cnt = sum(1 for v in ev.violations if v.code == "solder_access_blocked")

    return (
        ev.software_solderable,
        zero_br,
        is_clean,
        dip_cons,
        zero_fly,
        prox_within,
        dec_tight,
        ok_pen,
        1 if hdr_w5 else 0,
        -hdr_ex5,
        -solder_blk_cnt,
        sc_adj,
        -ok_cnt,
        -jp_cnt,
        -bare_bends if include_bare_bends_tie else 0,
        sc,
    )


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
    buffer_sec = (
        min(0.7, 0.20 * timeout_sec)
        if (len(project.netlist.components) >= 25 and timeout_sec >= 12.0)
        else (
            min(1.2, 0.20 * timeout_sec)
            if (len(project.netlist.components) <= 18 and timeout_sec >= 12.0)
            else min(2.0, 0.20 * timeout_sec)
        )
    )
    hard_deadline = start_time + max(0.2, timeout_sec - buffer_sec)
    best_repulsion: dict[str, float] = {}
    candidates: list[LayoutCandidate] = []
    best_valid_cand: LayoutCandidate | None = None
    best_valid_seed: int = seed
    best_screen_rt: RoutingSolution | None = None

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

    routable_cnt = sum(1 for n in project.netlist.nets if n.net_status != "single_pin_floating" and len(n.nodes) >= 2)
    bare_hdr_groups_sp = _bare_header_sibling_groups(project)
    edge_pref_map_sp = (
        {ep.refdes: ep for ep in project.constraints.edge_preferences}
        if bare_hdr_groups_sp
        else {}
    )

    def _update_best_valid(cand_obj: LayoutCandidate, cand_seed: int = seed) -> None:
        nonlocal best_valid_cand, best_valid_seed, best_repulsion
        if not cand_obj.evaluation.software_solderable:
            if best_valid_cand is None:
                best_repulsion = _compute_repulsion(cand_obj)
            return

        def _valid_key(c_o: LayoutCandidate) -> tuple:
            return _solver_candidate_rank_key(
                project,
                c_o,
                strategy_profile,
                routable_cnt=routable_cnt,
                bare_hdr_groups=bare_hdr_groups_sp,
                edge_pref_map=edge_pref_map_sp,
                include_dip_cons=False,
                include_ok_pen=False,
                small_board_craft=False,
            )

        if best_valid_cand is None or _valid_key(cand_obj) > _valid_key(best_valid_cand):
            best_valid_cand = cand_obj
            best_valid_seed = cand_seed
            best_repulsion = _compute_repulsion(cand_obj)

    n_comp = len(project.netlist.components)
    if n_comp >= 10 and timeout_sec >= 8.0:
        # Stage 1: Fast multi-start placement screening
        if n_comp <= 18:
            reserve_deep = 5.2
            n_screen = 5
            base_sa_b = 0.65
        elif n_comp <= 24:
            reserve_deep = 1.6
            n_screen = 12
            base_sa_b = 0.65
        else:
            high_net_lg = routable_cnt >= 45
            reserve_deep = (
                6.2 if (high_net_lg and timeout_sec < 25.0) else (5.5 if timeout_sec < 25.0 else 8.0)
            )
            n_screen = 2 if timeout_sec < 25.0 else 4
            base_sa_b = 0.65 if high_net_lg else 1.2
        screen_deadline = hard_deadline - reserve_deep
        screened: list[tuple[LayoutCandidate, int]] = []
        screened_raw: list[tuple[tuple[int, int, int, float], float, list[PlacementItem], RoutingSolution, int, int]] = []
        blocked_early = False
        best_raw_ok = 999

        def _fast_est_score(pls_obj: Sequence[PlacementItem], rt_obj: RoutingSolution) -> tuple[float, int]:
            br_c = _fast_count_routing_bridge_risks(project, pls_obj, rt_obj)
            est = _fast_estimate_routing_score(
                project, pls_obj, rt_obj, strategy_profile=strategy_profile, bridge_risk_pairs=br_c
            )
            return est, br_c

        for k in range(n_screen):
            now = time.monotonic()
            if k > 0 and now >= screen_deadline - (0.1 if 19 <= n_comp <= 24 else 0.5):
                break
            iter_seed = seed + k * 37
            pl_prof = strategy_profile
            if n_comp <= 18:
                use_warm = False
                has_lr_ep = any(ep.preferred_edge == "left" for ep in project.constraints.edge_preferences) and any(
                    ep.preferred_edge == "right" for ep in project.constraints.edge_preferences
                )
                has_multi_dip_or_rail = (
                    sum(
                        1
                        for c in project.netlist.components
                        if c.footprint_id in project.footprints
                        and project.footprints[c.footprint_id].category == "dip"
                    )
                    >= 2
                    or sum(
                        1
                        for n in project.netlist.nets
                        if n.net_class == "power" and len(n.nodes) >= 4
                    )
                    >= 2
                )
                pl_prof = (
                    strategy_profile,
                    strategy_profile,
                    "signal_layout_first",
                    strategy_profile,
                    strategy_profile,
                    "signal_layout_first",
                )[k] if k < 6 else strategy_profile
                rot_hint = (
                    (
                        (3, 3, 3, 3, 1, 0)[k]
                        if (has_lr_ep and has_multi_dip_or_rail)
                        else ((1, 3, 0, 1, 1, 2)[k] if has_lr_ep else (3, 1, 0, 3, 2, None)[k])
                    )
                    if k < 6
                    else None
                )
                jitter = (0.0, 0.25, 0.0, 0.20, 0.35, 0.25)[k] if k < 6 else 0.0
                sa_b = base_sa_b
                scr_rr = 1
            elif n_comp <= 24:
                use_warm = False
                pl_prof = (
                    strategy_profile,
                    strategy_profile,
                    strategy_profile,
                    "signal_layout_first",
                    strategy_profile,
                    strategy_profile,
                    strategy_profile,
                    strategy_profile,
                    "signal_layout_first",
                    strategy_profile,
                    strategy_profile,
                    "signal_layout_first",
                )[k] if k < 12 else strategy_profile
                rot_hint = None
                jitter = (0.0, 0.35, 0.55, 0.35, 0.55, 0.25, 0.45, 0.35, 0.55, 0.15, 0.65, 0.25)[k] if k < 12 else 0.35
                sa_b = base_sa_b
                scr_rr = 4
            else:
                use_warm = False
                pl_prof = (
                    strategy_profile,
                    strategy_profile,
                    strategy_profile,
                    "signal_layout_first",
                    strategy_profile,
                    strategy_profile,
                    strategy_profile,
                )[k] if k < 7 else strategy_profile
                has_lr_lg = any(
                    ep.preferred_edge in ("left", "right") for ep in project.constraints.edge_preferences
                )
                horiz_lg = has_lr_lg or (project.board.cols >= project.board.rows)
                rot_hint = (
                    ((3, 1, 2, 0, None, None, 3)[k] if horiz_lg else (0, 3, 1, 2, None, None, 1)[k])
                    if k < 7
                    else None
                )
                jitter = (0.25, 0.25, 0.0, 0.25, 0.45, 0.65, 0.10)[k] if k < 7 else 0.35
                sa_b = base_sa_b
                scr_rr = 5
            if use_warm:
                warm_pls = best_valid_cand.placements  # type: ignore[union-attr]
                iter_rep = dict(best_repulsion)
            else:
                warm_pls = None
                iter_rep = {}
            pl_dl = (
                (
                    min(hard_deadline - 5.0, now + 2.2)
                    if routable_cnt >= 45
                    else min(hard_deadline - 3.0, now + 4.8)
                )
                if n_comp >= 25
                else min(screen_deadline, now + sa_b + 1.1)
            )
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
                sa_max_steps=1100 if n_comp >= 25 else (1000 if n_comp <= 18 else 300),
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
            rt_scr_dl = (
                (
                    min(hard_deadline - 4.5, time.monotonic() + 2.8)
                    if routable_cnt >= 45
                    else min(hard_deadline - 2.0, time.monotonic() + 3.5)
                )
                if n_comp >= 25
                else min(screen_deadline, time.monotonic() + 2.5)
            )
            rt_scr = route_board(
                project,
                pl_res.placements,
                strategy_profile=strategy_profile,
                seed=iter_seed,
                deadline=rt_scr_dl,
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
            if n_comp >= 25:
                # Defer full 1.1s DRC evaluation until Stage 2 while keeping exact bridge-risk & scale-normalized rank.
                est_sc, br_c = _fast_est_score(pl_res.placements, rt_scr)
                ok_c = len(rt_scr.bottom_insulated_wires)
                if not rt_scr.unrouted_nets:
                    rank_k = (1, 1 if br_c == 0 else 0, 1 if ok_c <= 10 else 0, est_sc - 2.0 * max(0, ok_c - 8))
                    screened_raw.append((rank_k, est_sc, pl_res.placements, rt_scr, iter_seed, k))
                    best_raw_ok = min(best_raw_ok, ok_c)
                elif not any(item[0][0] == 1 for item in screened_raw):
                    rank_k = (0, 0, 0, -1000.0 - len(rt_scr.unrouted_nets))
                    screened_raw.append((rank_k, est_sc, pl_res.placements, rt_scr, iter_seed, k))
                continue
            if (
                n_comp >= 19
                and best_valid_cand is not None
                and not rt_scr.unrouted_nets
                and len(rt_scr.bottom_insulated_wires) > best_raw_ok + (1 if n_comp <= 24 else 2)
            ):
                continue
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
            _update_best_valid(cand_scr, iter_seed)
            if not rt_scr.unrouted_nets and cand_scr.evaluation.software_solderable:
                best_raw_ok = min(best_raw_ok, len(rt_scr.bottom_insulated_wires))
            screened.append((cand_scr, iter_seed))
            if (
                cand_scr.solve_status == "success"
                and cand_scr.evaluation.software_solderable
                and cand_scr.evaluation.solderability_status == "pass_clean"
                and (cand_scr.evaluation.overall_score or 0.0) >= 90.0
            ):
                break

        # Stage 2: Fast iterative 2-pin passive polish on Top screened placement (zero duplicate rr=4 work), then single full DRC.
        if not blocked_early and n_comp >= 25 and screened_raw:
            screened_raw.sort(key=lambda item: item[0], reverse=True)
            _rank_k, _est_sc, sc_pls, sc_rt, sc_seed, sc_k = screened_raw[0]
            chosen_pls = sc_pls
            chosen_rt = sc_rt
            chosen_id = f"cand_{strategy_profile}_deep1_s{sc_k + 1}"

            # Iterative bounded-step 2-pin passive polish (zero mid-loop DRC calls)
            if not chosen_rt.unrouted_nets and time.monotonic() < hard_deadline - 2.2:
                pol_pls, pol_rt = _fast_polish_large_board(
                    project=project,
                    base_pls=sc_pls,
                    base_fast_rt=sc_rt,
                    base_deep_rt=chosen_rt,
                    strategy_profile=strategy_profile,
                    seed=sc_seed,
                    hard_deadline=hard_deadline,
                    fast_est_fn=_fast_est_score,
                )
                if pol_rt is not None and not pol_rt.unrouted_nets:
                    chosen_pls = pol_pls
                    chosen_rt = pol_rt
                    chosen_id = f"cand_{strategy_profile}_polish_final"

            # Deep retry for partial high-density layouts if spare budget remains before final DRC reserve
            partial_drc_reserve = 6.5 if routable_cnt >= 45 else 1.8
            if chosen_rt.unrouted_nets and time.monotonic() < hard_deadline - partial_drc_reserve:
                rt_deep_un = route_board(
                    project,
                    chosen_pls,
                    strategy_profile=strategy_profile,
                    seed=sc_seed,
                    deadline=min(hard_deadline - (5.8 if routable_cnt >= 45 else 1.0), time.monotonic() + 2.2),
                    max_rr_rounds=8,
                )
                if len(rt_deep_un.unrouted_nets) < len(chosen_rt.unrouted_nets):
                    chosen_rt = rt_deep_un

            if (
                not chosen_rt.unrouted_nets
                and len(chosen_rt.bottom_insulated_wires) > 9
                and time.monotonic() < hard_deadline - 1.1
            ):
                rt_deep_lg = route_board(
                    project,
                    chosen_pls,
                    strategy_profile=strategy_profile,
                    seed=sc_seed,
                    deadline=min(hard_deadline - 0.15, time.monotonic() + 2.8),
                    max_rr_rounds=9,
                )
                if not rt_deep_lg.unrouted_nets:
                    lg_est, lg_br = _fast_est_score(chosen_pls, rt_deep_lg)
                    ch_est, ch_br = _fast_est_score(chosen_pls, chosen_rt)
                    if lg_br <= ch_br and (
                        len(rt_deep_lg.bottom_insulated_wires) < len(chosen_rt.bottom_insulated_wires)
                        or (
                            len(rt_deep_lg.bottom_insulated_wires) == len(chosen_rt.bottom_insulated_wires)
                            and lg_est > ch_est
                        )
                    ):
                        chosen_rt = rt_deep_lg

            deep_reasons: list[FailureReason] = []
            if chosen_rt.unrouted_nets:
                deep_reasons.append(
                    FailureReason(
                        code="insufficient_channels",
                        detail=f"{len(chosen_rt.unrouted_nets)} net(s) could not be routed",
                        involved_nets=[u.net_id for u in chosen_rt.unrouted_nets],
                    )
                )
            cand_deep = _make_candidate(
                project=project,
                candidate_id=chosen_id,
                strategy_profile=strategy_profile,
                solve_status="success" if not chosen_rt.unrouted_nets else "partial",
                placements=chosen_pls,
                routing=chosen_rt,
                failure_reasons=deep_reasons,
            )
            candidates.append(cand_deep)
            _update_best_valid(cand_deep, sc_seed)
            best_screen_rt = sc_rt
        elif not blocked_early and screened:
            prox_max_req = (
                max(pr.max_manhattan_dist for pr in project.constraints.proximity_rules)
                if project.constraints.proximity_rules
                else None
            )
            ok_target_scr = 2 if n_comp <= 18 else (4 if n_comp <= 24 else 10)
            screened.sort(
                key=lambda item: _solver_candidate_rank_key(
                    project,
                    item[0],
                    strategy_profile,
                    routable_cnt=routable_cnt,
                    bare_hdr_groups=bare_hdr_groups_sp,
                    edge_pref_map=edge_pref_map_sp,
                    prox_max_req=prox_max_req,
                    include_ok_pen=True,
                    ok_target=ok_target_scr,
                    small_board_craft=(n_comp <= 18),
                ),
                reverse=True,
            )
            top_by_ok = min(
                screened,
                key=lambda item: (
                    0 if item[0].evaluation.software_solderable else 1,
                    0 if (item[0].evaluation.metrics is not None and item[0].evaluation.metrics.routing_solder_bridge_risk_pairs == 0) else 1,
                    0 if _dip_orient_consistent(project, item[0].placements) else 1,
                    item[0].evaluation.metrics.bottom_ok_wire_count if item[0].evaluation.metrics else 999,
                    item[0].evaluation.metrics.top_jumper_count if item[0].evaluation.metrics else 999,
                    -(item[0].evaluation.overall_score or -1.0),
                ),
            )
            deep_picks: list[tuple[LayoutCandidate, int]] = [screened[0]]
            if n_comp < 25:
                if top_by_ok[0].candidate_id != screened[0][0].candidate_id:
                    deep_picks.append(top_by_ok)
                elif len(screened) > 1:
                    deep_picks.append(screened[1])
            elif len(screened) > 1:
                deep_picks.append(screened[1])

            for idx_d, (sc_cand, sc_seed) in enumerate(deep_picks):
                if (
                    sc_cand.evaluation.solderability_status == "pass_clean"
                    and (sc_cand.evaluation.overall_score or 0.0) >= 90.0
                    and (
                        n_comp > 18
                        or (
                            sc_cand.evaluation.metrics is not None
                            and sc_cand.evaluation.metrics.bottom_ok_wire_count == 0
                            and sc_cand.evaluation.metrics.top_jumper_count == 0
                        )
                    )
                ):
                    break
                now_d = time.monotonic()
                if idx_d > 0 and n_comp <= 18 and (
                    (screened[0][0].evaluation.overall_score or 0.0) - (sc_cand.evaluation.overall_score or 0.0) > 3.0
                ):
                    break
                if idx_d > 0 and n_comp >= 19 and (hard_deadline - now_d) < 3.0:
                    break
                if now_d >= hard_deadline - 1.2:
                    break
                if n_comp <= 18:
                    rt_dl = min(hard_deadline - 4.0, now_d + 1.4)
                    deep_rr = 6
                elif n_comp <= 24:
                    rt_dl = min(hard_deadline - 2.2, now_d + 3.0)
                    deep_rr = 6
                else:
                    rt_dl = min(hard_deadline - 1.2, now_d + (4.0 if idx_d == 0 else 2.4))
                    deep_rr = 5 if idx_d == 0 else 3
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
                _update_best_valid(cand_deep, sc_seed)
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
            _update_best_valid(cand, iter_seed)

            score = cand.evaluation.overall_score or 0.0
            if cand.solve_status == "success" and cand.evaluation.software_solderable:
                if (
                    cand.evaluation.solderability_status == "pass_clean"
                    and score >= 96.5
                    and cand.evaluation.metrics.bottom_ok_wire_count == 0
                    and cand.evaluation.metrics.top_jumper_count == 0
                ):
                    break
                if (
                    cand.evaluation.solderability_status == "pass_clean"
                    and score >= 95.5
                    and cand.evaluation.metrics.bottom_ok_wire_count == 0
                    and cand.evaluation.metrics.top_jumper_count == 0
                    and cand.evaluation.metrics.routing_solder_bridge_risk_pairs == 0
                    and it >= 2
                ):
                    break

    min_polish_rem = 0.6 if n_comp >= 25 else (2.0 if n_comp >= 19 else 0.5)

    def _pick_best_final(c_list: Sequence[LayoutCandidate]) -> LayoutCandidate:
        return max(
            c_list,
            key=lambda c: _solver_candidate_rank_key(
                project,
                c,
                strategy_profile,
                routable_cnt=routable_cnt,
                bare_hdr_groups=bare_hdr_groups_sp,
                edge_pref_map=edge_pref_map_sp,
                include_zero_br=False,
                include_is_clean=False,
                include_dip_cons=False,
                include_zero_fly=False,
                include_ok_pen=False,
                small_board_craft=False,
            ),
        )

    polish_base = best_valid_cand
    if n_comp <= 18 and best_valid_cand is not None:
        ok2_cands = [
            c
            for c in candidates
            if c.evaluation.software_solderable
            and c.evaluation.metrics.routing_solder_bridge_risk_pairs == 0
            and c.evaluation.metrics.bottom_ok_wire_count <= 2
            and (c.evaluation.overall_score or 0.0) >= (best_valid_cand.evaluation.overall_score or 0.0) - 5.0
        ]
        if ok2_cands:
            prox_max_pb = (
                max(pr.max_manhattan_dist for pr in project.constraints.proximity_rules)
                if project.constraints.proximity_rules
                else None
            )
            polish_base = max(
                ok2_cands,
                key=lambda c: _solver_candidate_rank_key(
                    project,
                    c,
                    strategy_profile,
                    routable_cnt=routable_cnt,
                    bare_hdr_groups=bare_hdr_groups_sp,
                    edge_pref_map=edge_pref_map_sp,
                    prox_max_req=prox_max_pb,
                    small_board_craft=True,
                ),
            )
    elif 19 <= n_comp <= 24 and best_valid_cand is not None:
        ok4_cands = [
            c
            for c in candidates
            if c.evaluation.software_solderable
            and c.evaluation.metrics.bottom_ok_wire_count <= 4
            and (c.evaluation.overall_score or 0.0) >= (best_valid_cand.evaluation.overall_score or 0.0) - 4.0
        ]
        if ok4_cands:
            polish_base = _pick_best_final(ok4_cands)
    polish_base_hdr_stretched = bool(
        bare_hdr_groups_sp
        and polish_base is not None
        and not _bare_header_sibling_summary(
            bare_hdr_groups_sp, polish_base.placements, edge_pref_map_sp
        )[0]
    )
    polish_base_solder_blocked = bool(
        polish_base is not None
        and any(v.code == "solder_access_blocked" for v in polish_base.evaluation.violations)
    )
    if (
        n_comp < 25
        and polish_base is not None
        and polish_base.evaluation.overall_score is not None
        and (
            polish_base.evaluation.overall_score < 96.0
            or polish_base.evaluation.metrics.bottom_ok_wire_count > 1
            or polish_base_hdr_stretched
            or polish_base_solder_blocked
        )
        and time.monotonic() < hard_deadline - min_polish_rem
    ):
        polished = _polish_placement_by_routing(
            project=project,
            base_cand=polish_base,
            strategy_profile=strategy_profile,
            seed=best_valid_seed if polish_base is best_valid_cand else seed,
            hard_deadline=hard_deadline,
            base_fast_rt=best_screen_rt if polish_base is best_valid_cand else None,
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

    if routable_cnt <= 8:
        clean_cands = [c for c in candidates if c.evaluation.software_solderable and c.evaluation.solderability_status == "pass_clean"]
        if clean_cands:
            if strategy_profile == "easy_solder":
                zero_fly_clean = [
                    c
                    for c in clean_cands
                    if c.evaluation.metrics.bottom_ok_wire_count == 0
                    and c.evaluation.metrics.top_jumper_count == 0
                ]
                if zero_fly_clean:
                    return _pick_best_final(zero_fly_clean)
            return _pick_best_final(clean_cands)
    if n_comp <= 18:
        low_ok_cands = [
            c
            for c in candidates
            if c.evaluation.software_solderable
            and c.evaluation.metrics.routing_solder_bridge_risk_pairs == 0
            and c.evaluation.metrics.bottom_ok_wire_count <= 2
            and (c.evaluation.overall_score or 0.0) >= 65.0
        ]
        if low_ok_cands:
            dip_cons_cands = [c for c in low_ok_cands if _dip_orient_consistent(project, c.placements)]
            pool = dip_cons_cands if dip_cons_cands else low_ok_cands
            prox_max_fin = (
                max(pr.max_manhattan_dist for pr in project.constraints.proximity_rules)
                if project.constraints.proximity_rules
                else None
            )

            def _pick_cleanest_small(c_list: list[LayoutCandidate]) -> LayoutCandidate:
                return max(
                    c_list,
                    key=lambda c: _solver_candidate_rank_key(
                        project,
                        c,
                        strategy_profile,
                        routable_cnt=routable_cnt,
                        bare_hdr_groups=bare_hdr_groups_sp,
                        edge_pref_map=edge_pref_map_sp,
                        prox_max_req=prox_max_fin,
                        include_dip_cons=False,
                        small_board_craft=True,
                        include_bare_bends_tie=True,
                    ),
                )

            if project.constraints.proximity_rules:
                tight_low_ok = [
                    c for c in pool if c.evaluation.metrics.max_decoupling_dist_grids <= 1.0
                ]
                if tight_low_ok:
                    return _pick_cleanest_small(tight_low_ok)
            return _pick_cleanest_small(pool)
        zero_br_cands = [
            c
            for c in candidates
            if c.evaluation.software_solderable
            and c.evaluation.metrics.routing_solder_bridge_risk_pairs == 0
            and _dip_orient_consistent(project, c.placements)
        ]
        if zero_br_cands:
            clean_zbr = [c for c in zero_br_cands if c.evaluation.solderability_status == "pass_clean"]
            return _pick_best_final(clean_zbr if clean_zbr else zero_br_cands)
    elif 19 <= n_comp <= 24:
        low_ok_t3 = [
            c
            for c in candidates
            if c.evaluation.software_solderable
            and c.evaluation.metrics.bottom_ok_wire_count <= 4
            and (c.evaluation.overall_score or 0.0) >= 58.0
        ]
        if low_ok_t3:
            return _pick_best_final(low_ok_t3)
    return _pick_best_final(candidates)


def _fast_polish_large_board(
    project: ProjectDocument,
    base_pls: Sequence[PlacementItem],
    base_fast_rt: RoutingSolution,
    base_deep_rt: RoutingSolution,
    strategy_profile: StrategyProfile,
    seed: int,
    hard_deadline: float,
    fast_est_fn,
) -> tuple[list[PlacementItem], RoutingSolution | None]:
    """Fast rr=1 hill-climb on OK-involved 2-pin passives with zero mid-loop DRC overhead."""
    board = project.board
    netlist = project.netlist
    comp_by_refdes = {c.refdes: c for c in netlist.components}
    locked_set = {lp.refdes for lp in project.constraints.locked_placements}
    forbidden_holes: set[tuple[int, int]] = {(mh.x, mh.y) for mh in board.mounting_holes}
    for kz in board.keepout_zones:
        for x in range(kz.x_min, kz.x_max + 1):
            for y in range(kz.y_min, kz.y_max + 1):
                forbidden_holes.add((x, y))
    for tie in netlist.net_ties:
        if tie.confirmed_by_user and tie.implementation == "single_pad_bridge" and tie.anchor_pad is not None:
            forbidden_holes.add((tie.anchor_pad.x, tie.anchor_pad.y))

    net_comps = {n.net_id: {nd.refdes for nd in n.nodes} for n in netlist.nets}
    prox_rule_map: dict[str, list] = {}
    prox_by_target: dict[str, list] = {}
    for pr in project.constraints.proximity_rules:
        if pr.confirmed_by_user:
            prox_rule_map.setdefault(pr.source_refdes, []).append(pr)
            prox_by_target.setdefault(pr.target_refdes, []).append(pr)
    edge_pref_map = {ep.refdes: ep for ep in project.constraints.edge_preferences}
    fg_members = {fg.group_id: set(fg.member_refdes) for fg in project.constraints.functional_groups}
    iso_rules_ref: list[tuple[set[str], set[str], int]] = []
    for ir in project.constraints.isolation_rules:
        ga = fg_members.get(ir.group_a_id, set())
        gb = fg_members.get(ir.group_b_id, set())
        if ga and gb:
            iso_rules_ref.append((ga, gb, ir.min_gap_grids))

    cur_pls = list(base_pls)
    cur_rt = base_deep_rt
    cur_est, cur_br = fast_est_fn(cur_pls, cur_rt)
    cur_ok = len(cur_rt.bottom_insulated_wires)
    improved_any = False
    stop_dl = hard_deadline - 2.0
    max_trials = 14
    trials_used = 0

    def _build_shifted(
        pls_src: list[PlacementItem],
        idx_c: int,
        dx: int,
        dy: int,
        rot_delta: int = 0,
    ) -> PlacementItem | None:
        pl_old = pls_src[idx_c]
        ref = pl_old.refdes
        comp = comp_by_refdes[ref]
        part = project.parts[comp.part_def_id]
        fp = project.footprints[comp.footprint_id]
        var = next((v for v in fp.mounting_variants if v.variant_id == pl_old.variant_id), None)
        if var is None:
            return None
        nrot: RotationDeg = ((pl_old.rotation + rot_delta) % 360)  # type: ignore[assignment]
        orig = GridPoint(x=pl_old.origin.x + dx, y=pl_old.origin.y + dy)
        phys_pts = {p.physical_pin: gk.place_local_pin_to_grid(orig, p.dx, p.dy, nrot) for p in var.pins}
        other_pins: set[tuple[int, int]] = set()
        other_bodies: list[RectMM] = []
        other_keepouts: list[RectMM] = []
        for j, opl in enumerate(pls_src):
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
        for pt in phys_pts.values():
            if not gk.is_in_bounds(pt, board) or (pt.x, pt.y) in forbidden_holes or (pt.x, pt.y) in other_pins:
                return None
        body_rects = [gk.transform_local_rect_to_board_mm(r, orig, nrot, board) for r in var.body_rects_mm]
        if gk.rect_sets_overlap(body_rects, other_bodies) or gk.rect_sets_overlap(body_rects, other_keepouts):
            return None
        if var.clearance_keepout_mm is not None:
            krect = gk.transform_local_rect_to_board_mm(var.clearance_keepout_mm, orig, nrot, board)
            if gk.rect_sets_overlap([krect], other_bodies):
                return None
        court = gk.transform_local_rect_to_board_mm(var.courtyard_mm, orig, nrot, board)
        logical_pins = [p.logical_pin for p in part.pins]
        p_map = {lp: phys_pts[pl_old.pin_swap_map.get(lp, lp)] for lp in logical_pins}
        prs = prox_rule_map.get(ref)
        if prs:
            for pr in prs:
                tgt = next((p for p in pls_src if p.refdes == pr.target_refdes), None)
                if tgt is not None:
                    tpts = [tgt.pin_grid_map[tp] for tp in pr.target_pins if tp in tgt.pin_grid_map] or list(tgt.pin_grid_map.values())
                    if min(gk.manhattan_distance(a, b) for a in p_map.values() for b in tpts) > pr.max_manhattan_dist:
                        return None
        prs_t = prox_by_target.get(ref)
        if prs_t:
            for pr in prs_t:
                src = next((p for p in pls_src if p.refdes == pr.source_refdes), None)
                if src is not None:
                    tpts = [p_map[tp] for tp in pr.target_pins if tp in p_map] or list(p_map.values())
                    if min(gk.manhattan_distance(a, b) for a in src.pin_grid_map.values() for b in tpts) > pr.max_manhattan_dist:
                        return None
        if iso_rules_ref:
            new_pts = list(p_map.values())
            for ga, gb, min_gap in iso_rules_ref:
                opp_grp = gb if ref in ga else (ga if ref in gb else None)
                if opp_grp is None:
                    continue
                for opl in pls_src:
                    if opl.refdes in opp_grp:
                        opts = list(opl.pin_grid_map.values())
                        if new_pts and opts and min(gk.manhattan_distance(a, b) for a in new_pts for b in opts) < min_gap:
                            return None
        return pl_old.model_copy(
            update={
                "origin": orig,
                "rotation": nrot,
                "pin_grid_map": p_map,
                "occupied_body_rects_mm": body_rects,
                "occupied_courtyard_mm": court,
                "board_access_edge": gk.rotate_side(fp.access_keepout_side, nrot),
            }
        )

    def _is_better_large(new_ok: int, new_br: int, new_est: float) -> bool:
        if new_br > cur_br:
            return False
        if new_br < cur_br:
            return True
        if cur_ok > 10:
            # While OK count is high, prioritize strictly reducing OK wires without wasting restarts on same-OK moves
            return new_ok < cur_ok and new_est >= cur_est - 4.5
        if new_ok < cur_ok and new_est >= cur_est - 0.3:
            return True
        if new_ok <= cur_ok and new_est > cur_est + 0.3:
            return True
        return False

    tried_keys: set[tuple[str, int, int, int]] = set()
    sens_net_ids = {n.net_id for n in netlist.nets if n.net_class in ("analog_sensitive", "high_freq")}

    # Iterative greedy hill-climb (round-robin pin-clearance moves, step-capped for determinism)
    for _pass in range(2):
        if trials_used >= max_trials or time.monotonic() >= stop_dl:
            break
        pass_improved = False
        trouble: dict[str, float] = {
            c.refdes: 0.0
            for c in netlist.components
            if c.refdes not in locked_set and len(project.parts[c.part_def_id].pins) == 2 and c.refdes not in edge_pref_map
        }
        pin_comp_size: dict[tuple[int, int], int] = {}
        pin_owner: dict[tuple[int, int], str] = {}
        for pl_s in cur_pls:
            n_pins_s = len(project.parts[comp_by_refdes[pl_s.refdes].part_def_id].pins)
            for pt_s in pl_s.pin_grid_map.values():
                pin_comp_size[(pt_s.x, pt_s.y)] = n_pins_s
                pin_owner[(pt_s.x, pt_s.y)] = pl_s.refdes

        ok_end_coords: list[tuple[int, int]] = []
        direct_ok_pins_by_comp: dict[str, list[tuple[int, int]]] = {}
        for okw in cur_rt.bottom_insulated_wires:
            for ox_, oy_ in ((okw.start_pad.x, okw.start_pad.y), (okw.end_pad.x, okw.end_pad.y)):
                ok_end_coords.append((ox_, oy_))
                owner = pin_owner.get((ox_, oy_))
                if owner is not None:
                    direct_ok_pins_by_comp.setdefault(owner, []).append((ox_, oy_))
            mh_ok = abs(okw.start_pad.x - okw.end_pad.x) + abs(okw.start_pad.y - okw.end_pad.y)
            w_boost = (4.0 if okw.net_id in sens_net_ids else 2.5) + (3.0 if mh_ok <= 4 else 0.0)
            for ref in net_comps.get(okw.net_id, ()):
                if ref in trouble:
                    trouble[ref] += w_boost

        # Also allow nudging heavily congested multi-pin ICs/modules (>=4 pins, >=3 direct OK endpoints)
        blocked_oks_for: dict[str, list[tuple[int, int]]] = {}
        for pl_m in cur_pls:
            rm = pl_m.refdes
            if rm in locked_set or rm in edge_pref_map or rm in trouble:
                continue
            n_pins_m = len(project.parts[comp_by_refdes[rm].part_def_id].pins)
            d_oks = direct_ok_pins_by_comp.get(rm, [])
            if n_pins_m >= 4 and len(d_oks) >= 3:
                trouble[rm] = 9.0 * len(d_oks)
                # Push congested IC/module away from nearby foreign pins crowding its OK-wire exits
                nearby_foreign: list[tuple[int, int]] = []
                for ox_, oy_ in d_oks:
                    for (fx_, fy_), fowner in pin_owner.items():
                        if fowner != rm and abs(fx_ - ox_) + abs(fy_ - oy_) <= 3:
                            nearby_foreign.append((fx_, fy_))
                if nearby_foreign:
                    blocked_oks_for[rm] = nearby_foreign

        if ok_end_coords:
            for pl_t in cur_pls:
                if pl_t.refdes not in trouble or pl_t.refdes in direct_ok_pins_by_comp and len(project.parts[comp_by_refdes[pl_t.refdes].part_def_id].pins) >= 4:
                    continue
                pts_t = list(pl_t.pin_grid_map.values())
                for ox_, oy_ in ok_end_coords:
                    d_min = min(abs(pt.x - ox_) + abs(pt.y - oy_) for pt in pts_t)
                    if 0 < d_min <= 2:
                        trouble[pl_t.refdes] += 12.0 if pin_comp_size.get((ox_, oy_), 0) >= 3 else 6.0
                        blocked_oks_for.setdefault(pl_t.refdes, []).append((ox_, oy_))

        ranked_refs = [r for r in sorted(trouble.keys(), key=lambda r: (-trouble[r], r)) if trouble[r] > 0.0][:16]
        idx_by_ref = {p.refdes: i for i, p in enumerate(cur_pls)}

        # Build round-robin move queue: 1st-best pin-clearance move across all ranked blockers, then 2nd-best
        cand_moves: list[tuple[int, float, str, int, tuple[str, int, int, int], PlacementItem]] = []
        for ref in ranked_refs:
            idx_c = idx_by_ref.get(ref, -1)
            if idx_c < 0:
                continue
            b_pts = blocked_oks_for.get(ref, [])
            ref_items: list[tuple[int, tuple[str, int, int, int], PlacementItem]] = []
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                cand_item = _build_shifted(cur_pls, idx_c, dx, dy, 0)
                if cand_item is None:
                    continue
                tkey = (ref, cand_item.origin.x, cand_item.origin.y, cand_item.rotation)
                if tkey in tried_keys:
                    continue
                clear_sc = (
                    sum(
                        min(abs(pt.x - ox_) + abs(pt.y - oy_) for pt in cand_item.pin_grid_map.values())
                        for ox_, oy_ in b_pts
                    )
                    if b_pts
                    else 0
                )
                ref_items.append((clear_sc, tkey, cand_item))
            ref_items.sort(key=lambda it: -it[0])
            for m_rank, (_clr, tkey, cand_item) in enumerate(ref_items[:2]):
                cand_moves.append((m_rank, -trouble[ref], ref, idx_c, tkey, cand_item))
        cand_moves.sort(key=lambda item: (item[0], item[1], item[2]))

        for _m_rank, _neg_tr, _ref, idx_c, tkey, cand_item in cand_moves:
            if trials_used >= max_trials or time.monotonic() >= stop_dl:
                break
            tried_keys.add(tkey)
            trial_pls = list(cur_pls)
            trial_pls[idx_c] = cand_item
            trials_used += 1
            t_rt = route_board(
                project,
                trial_pls,
                strategy_profile=strategy_profile,
                seed=seed,
                deadline=min(hard_deadline - 1.2, time.monotonic() + 2.5),
                max_rr_rounds=4,
            )
            if not t_rt.unrouted_nets:
                t_est, t_br = fast_est_fn(trial_pls, t_rt)
                t_ok = len(t_rt.bottom_insulated_wires)
                if _is_better_large(t_ok, t_br, t_est):
                    cur_pls = trial_pls
                    cur_rt = t_rt
                    cur_est = t_est
                    cur_br = t_br
                    cur_ok = t_ok
                    improved_any = True
                    pass_improved = True
                    break
        if not pass_improved:
            break

    if not improved_any:
        return list(base_pls), None
    return cur_pls, cur_rt


def _bare_header_sibling_groups(project: ProjectDocument) -> dict[str, list[str]]:
    """Group bare_clip header components by non-empty header_group_id, keeping groups with >= 2 members."""
    grouped: dict[str, list[str]] = {}
    for comp in project.netlist.components:
        if not comp.header_group_id or comp.header_interface_mode != "bare_clip":
            continue
        fp = project.footprints.get(comp.footprint_id)
        if fp is None or fp.category != "header":
            continue
        grouped.setdefault(comp.header_group_id, []).append(comp.refdes)
    return {gid: refs for gid, refs in grouped.items() if len(refs) >= 2}


def _group_mst_stats(
    refs: Sequence[str],
    pl_by_ref: Mapping[str, PlacementItem],
    edge_pref_map: Mapping[str, EdgePreference],
) -> tuple[int, int, int, int, set[str]]:
    """Compute Prim MST stats over a split bare-header sibling group (aligned with placement.py)."""
    present = [r for r in refs if r in pl_by_ref and pl_by_ref[r].pin_grid_map]
    k_g = len(present)
    if k_g < 2:
        return (0, 0, 0, 0, set())

    pts_g = [tuple(pl_by_ref[r].pin_grid_map.values()) for r in present]
    in_mst = [False] * k_g
    in_mst[0] = True
    max_edge = 0
    excess_over_5 = 0
    excess_over_3 = 0
    perp_diff_sum = 0
    stretched_refs: set[str] = set()

    for _ in range(k_g - 1):
        best_len = 10**9
        best_u = -1
        best_v = -1
        best_pair: tuple[GridPoint, GridPoint] | None = None
        for ui in range(k_g):
            if not in_mst[ui]:
                continue
            pts_u = pts_g[ui]
            for vi in range(k_g):
                if in_mst[vi]:
                    continue
                pts_v = pts_g[vi]
                for pa in pts_u:
                    for pb in pts_v:
                        d_uv = abs(pa.x - pb.x) + abs(pa.y - pb.y)
                        if d_uv < best_len:
                            best_len = d_uv
                            best_u = ui
                            best_v = vi
                            best_pair = (pa, pb)
        if best_v < 0 or best_pair is None:
            break
        in_mst[best_v] = True
        if best_len > max_edge:
            max_edge = best_len
        if best_len > 5:
            excess_over_5 += best_len - 5
            stretched_refs.add(present[best_u])
            stretched_refs.add(present[best_v])
        if best_len > 3:
            excess_over_3 += best_len - 3
        ep_u = edge_pref_map.get(present[best_u])
        ep_v = edge_pref_map.get(present[best_v])
        if (
            ep_u is not None
            and ep_v is not None
            and ep_u.preferred_edge != "any"
            and ep_u.preferred_edge == ep_v.preferred_edge
        ):
            pa_m, pb_m = best_pair
            perp_diff_sum += (
                abs(pa_m.x - pb_m.x)
                if ep_u.preferred_edge in ("left", "right")
                else abs(pa_m.y - pb_m.y)
            )
    return (max_edge, excess_over_5, excess_over_3, perp_diff_sum, stretched_refs)


def _bare_header_sibling_summary(
    groups: Mapping[str, Sequence[str]],
    placements: Sequence[PlacementItem],
    edge_pref_map: Mapping[str, EdgePreference],
) -> tuple[bool, int, int, int]:
    """Summarize split bare-header sibling MST pairing across all groups."""
    if not groups:
        return (True, 0, 0, 0)
    pl_by_ref = {p.refdes: p for p in placements}
    all_within_5 = True
    total_excess_over_5 = 0
    total_excess_over_3 = 0
    total_perp_diff = 0
    for refs in groups.values():
        max_edge, ex5, ex3, perp_diff, _ = _group_mst_stats(refs, pl_by_ref, edge_pref_map)
        if max_edge > 5:
            all_within_5 = False
        total_excess_over_5 += ex5
        total_excess_over_3 += ex3
        total_perp_diff += perp_diff
    return (all_within_5, total_excess_over_5, total_excess_over_3, total_perp_diff)


def _polish_placement_by_routing(
    project: ProjectDocument,
    base_cand: LayoutCandidate,
    strategy_profile: StrategyProfile,
    seed: int,
    hard_deadline: float,
    base_fast_rt: RoutingSolution | None = None,
) -> LayoutCandidate | None:
    """Hill-climb directly on fast 1-round routing + DRC evaluation for top troublemakers."""
    board = project.board
    netlist = project.netlist
    comp_by_refdes = {c.refdes: c for c in netlist.components}
    pin_net_lookup: dict[tuple[str, str], str] = {}
    for net_p in netlist.nets:
        for node_p in net_p.nodes:
            pin_net_lookup[(node_p.refdes, node_p.logical_pin)] = net_p.net_id
    locked_set = {lp.refdes for lp in project.constraints.locked_placements}
    allow_upright = project.constraints.craft_preferences.allow_upright_axial
    routable_nets = [n for n in netlist.nets if n.net_status != "single_pin_floating" and len(n.nodes) >= 2]
    ok_target = 2 if len(netlist.components) <= 18 else (4 if len(netlist.components) <= 24 else 6)

    forbidden_holes: set[tuple[int, int]] = {(mh.x, mh.y) for mh in board.mounting_holes}
    for kz in board.keepout_zones:
        for x in range(kz.x_min, kz.x_max + 1):
            for y in range(kz.y_min, kz.y_max + 1):
                forbidden_holes.add((x, y))
    for tie in netlist.net_ties:
        if tie.confirmed_by_user and tie.implementation == "single_pad_bridge" and tie.anchor_pad is not None:
            forbidden_holes.add((tie.anchor_pad.x, tie.anchor_pad.y))

    prox_rule_map: dict[str, list] = {}
    prox_by_target: dict[str, list] = {}
    for pr in project.constraints.proximity_rules:
        if pr.confirmed_by_user:
            prox_rule_map.setdefault(pr.source_refdes, []).append(pr)
            prox_by_target.setdefault(pr.target_refdes, []).append(pr)

    non_locked_dip_refs = {
        c.refdes
        for c in netlist.components
        if c.refdes not in locked_set
        and c.footprint_id in project.footprints
        and project.footprints[c.footprint_id].category == "dip"
    }

    prox_max_req_p = (
        max(pr.max_manhattan_dist for prs in prox_rule_map.values() for pr in prs)
        if prox_rule_map
        else None
    )
    edge_pref_map = {ep.refdes: ep for ep in project.constraints.edge_preferences}
    bare_hdr_groups = _bare_header_sibling_groups(project)
    bare_hdr_group_of: dict[str, str] = {
        ref_g: gid_g for gid_g, refs_g in bare_hdr_groups.items() for ref_g in refs_g
    }

    def _cand_rank_key(
        c: LayoutCandidate,
    ) -> tuple[bool, int, int, int, int, int, int, int, int, int, int, float, int, int, int, float]:
        return _solver_candidate_rank_key(
            project,
            c,
            strategy_profile,
            routable_cnt=len(routable_nets),
            bare_hdr_groups=bare_hdr_groups,
            edge_pref_map=edge_pref_map,
            prox_max_req=prox_max_req_p,
            require_tight_dec=bool(prox_rule_map),
            include_is_clean=(len(routable_nets) <= 8),
            include_dip_cons=(len(non_locked_dip_refs) >= 2),
            include_ok_pen=True,
            ok_target=ok_target,
            small_board_craft=None,
            hdr_soft_penalty=True,
        )

    def _fast_est_p(pls_obj: Sequence[PlacementItem], rt_obj: RoutingSolution) -> float:
        return _fast_estimate_routing_score(
            project, pls_obj, rt_obj, strategy_profile=strategy_profile
        )

    polish_rr = 1 if len(netlist.components) <= 18 else (4 if len(netlist.components) <= 24 else 1)
    best_fast_est = -1.0
    if len(netlist.components) >= 25 and base_cand.solve_status == "success":
        best_cand = base_cand
        best_key = _cand_rank_key(base_cand)
        pbase_rt = (
            base_fast_rt
            if base_fast_rt is not None and not base_fast_rt.unrouted_nets
            else route_board(
                project,
                base_cand.placements,
                strategy_profile=strategy_profile,
                seed=seed,
                deadline=hard_deadline,
                max_rr_rounds=1,
            )
        )
        best_fast_est = _fast_est_p(base_cand.placements, pbase_rt) if not pbase_rt.unrouted_nets else -1.0
        if best_fast_est > -1.0 and bare_hdr_groups:
            best_fast_est -= 12.0 * _bare_header_sibling_summary(
                bare_hdr_groups, base_cand.placements, edge_pref_map
            )[1]
    elif len(netlist.components) <= 18 and base_cand.solve_status == "success":
        best_cand = base_cand
        best_key = _cand_rank_key(base_cand)
    else:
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
    best_est_sc = best_cand.evaluation.overall_score or 0.0
    best_fast_pls: list[PlacementItem] = list(best_cand.placements)
    best_fast_rt: RoutingSolution | None = None
    best_fast_cands: list[tuple[float, list[PlacementItem]]] = []
    improved_any = False

    # Rank movable components by trouble score
    net_comps: dict[str, set[str]] = {}
    net_class_map = {n.net_id: n.net_class for n in netlist.nets}
    for n in netlist.nets:
        net_comps[n.net_id] = {nd.refdes for nd in n.nodes}

    polish_stop_dl = hard_deadline - (1.0 if len(netlist.components) <= 18 else (2.5 if len(netlist.components) >= 25 else 0.8))
    max_polish_passes = 16 if len(netlist.components) <= 18 else 8
    for _polish_pass in range(max_polish_passes):
        if time.monotonic() >= polish_stop_dl:
            break
        pass_improved = False
        rerank_now = False
        trouble: dict[str, float] = {c.refdes: 0.0 for c in netlist.components if c.refdes not in locked_set}
        _pass_sb_cnt, pass_solder_blk_refs = _count_solder_access_body_blocks(project, best_cand.placements)
        solder_blk_viol_refs: set[str] = set()
        for viol in best_cand.evaluation.violations:
            if viol.code == "routing_solder_bridge_risk":
                for ref in viol.involved_refdes:
                    if ref in trouble:
                        trouble[ref] += 28.0
                for nid in viol.involved_nets:
                    for ref in net_comps.get(nid, ()):
                        if ref in trouble:
                            trouble[ref] += 20.0
            elif viol.code == "solder_access_blocked":
                for ref in viol.involved_refdes:
                    if ref in trouble:
                        trouble[ref] += 45.0
                        solder_blk_viol_refs.add(ref)
                for nid in viol.involved_nets:
                    for ref in net_comps.get(nid, ()):
                        if ref in trouble:
                            trouble[ref] += 18.0
        for ref in pass_solder_blk_refs:
            if ref in trouble and ref not in solder_blk_viol_refs:
                trouble[ref] += 45.0
        ok_end_coords: list[tuple[int, int]] = []
        ok_w_boost = 12.0 if (len(netlist.components) <= 18 and len(best_cand.routing.bottom_insulated_wires) > 2) else 4.0
        for okw in best_cand.routing.bottom_insulated_wires:
            ok_end_coords.append((okw.start_pad.x, okw.start_pad.y))
            ok_end_coords.append((okw.end_pad.x, okw.end_pad.y))
            for ref in net_comps.get(okw.net_id, ()):
                if ref in trouble:
                    trouble[ref] += ok_w_boost
        ok_blocker_nearest: dict[str, tuple[int, int]] = {}
        if ok_end_coords:
            blk_w_boost = 15.0 if (len(netlist.components) <= 18 and len(best_cand.routing.bottom_insulated_wires) > 2) else 5.0
            for pl_t in best_cand.placements:
                if pl_t.refdes not in trouble:
                    continue
                best_d_o = 999
                best_oxy: tuple[int, int] | None = None
                for pt_t in pl_t.pin_grid_map.values():
                    for ox_, oy_ in ok_end_coords:
                        d_o = abs(pt_t.x - ox_) + abs(pt_t.y - oy_)
                        if 0 < d_o <= 2 and d_o < best_d_o:
                            best_d_o = d_o
                            best_oxy = (ox_, oy_)
                if best_oxy is not None:
                    trouble[pl_t.refdes] += blk_w_boost
                    ok_blocker_nearest[pl_t.refdes] = best_oxy
        jp_end_coords: list[tuple[int, int]] = []
        for jp in best_cand.routing.top_insulated_jumpers:
            j_pts = jp.waypoints
            jp_end_coords.append((jp.start_hole.x, jp.start_hole.y))
            jp_end_coords.append((jp.end_hole.x, jp.end_hole.y))
            j_len = sum(abs(j_pts[k].x - j_pts[k + 1].x) + abs(j_pts[k].y - j_pts[k + 1].y) for k in range(len(j_pts) - 1))
            j_bends = count_path_bends(j_pts)
            jw = (4.5 if j_bends >= 2 else 3.0) if j_len >= 6 else (3.5 if j_bends >= 2 else 2.0)
            for ref in net_comps.get(jp.net_id, ()):
                if ref in trouble:
                    trouble[ref] += jw
        if jp_end_coords and len(netlist.components) <= 18:
            for pl_t in best_cand.placements:
                if pl_t.refdes not in trouble:
                    continue
                if any(
                    abs(pt_t.x - jx_) + abs(pt_t.y - jy_) <= 2
                    for pt_t in pl_t.pin_grid_map.values()
                    for jx_, jy_ in jp_end_coords
                ):
                    trouble[pl_t.refdes] += 6.0
        net_tot_len: dict[str, int] = {}
        for tr in best_cand.routing.bottom_bare_traces:
            pts = tr.path_points
            tlen = sum(abs(pts[k].x - pts[k + 1].x) + abs(pts[k].y - pts[k + 1].y) for k in range(len(pts) - 1))
            tbends = count_path_bends(pts)
            net_tot_len[tr.net_id] = net_tot_len.get(tr.net_id, 0) + tlen
            if len(netlist.components) < 10:
                for ref in net_comps.get(tr.net_id, ()):
                    if ref in trouble:
                        trouble[ref] += 0.25 * tlen + 0.6 * tbends
            elif net_class_map.get(tr.net_id) in ("analog_sensitive", "high_freq") and tlen > (4 if len(netlist.components) <= 18 else 5):
                for ref in net_comps.get(tr.net_id, ()):
                    if ref in trouble:
                        trouble[ref] += 2.0
            elif tlen > (5 if len(netlist.components) <= 18 else 8):
                for ref in net_comps.get(tr.net_id, ()):
                    if ref in trouble:
                        trouble[ref] += 1.5
            if len(netlist.components) <= 18 and tbends >= 2:
                for ref in net_comps.get(tr.net_id, ()):
                    if ref in trouble:
                        trouble[ref] += 0.8 * tbends
        if len(netlist.components) < 10 and best_cand.placements:
            min_bx = min(p.occupied_courtyard_mm.x_min for p in best_cand.placements)
            max_bx = max(p.occupied_courtyard_mm.x_max for p in best_cand.placements)
            min_by = min(p.occupied_courtyard_mm.y_min for p in best_cand.placements)
            max_by = max(p.occupied_courtyard_mm.y_max for p in best_cand.placements)
            for pl_b in best_cand.placements:
                if pl_b.refdes in trouble and (
                    pl_b.occupied_courtyard_mm.x_min <= min_bx + 1e-3
                    or pl_b.occupied_courtyard_mm.x_max >= max_bx - 1e-3
                    or pl_b.occupied_courtyard_mm.y_min <= min_by + 1e-3
                    or pl_b.occupied_courtyard_mm.y_max >= max_by - 1e-3
                ):
                    trouble[pl_b.refdes] += 1.5
        if len(netlist.components) <= 18:
            for nid_l, ltot in net_tot_len.items():
                if ltot > 25:
                    for ref in net_comps.get(nid_l, ()):
                        if ref in trouble:
                            trouble[ref] += 2.5
            pl_by_ref_t = {p_t.refdes: p_t for p_t in best_cand.placements}
            for src_r, prs_list in prox_rule_map.items():
                if src_r not in trouble or src_r not in pl_by_ref_t:
                    continue
                s_pts = list(pl_by_ref_t[src_r].pin_grid_map.values())
                for pr_t in prs_list:
                    t_pl = pl_by_ref_t.get(pr_t.target_refdes)
                    if t_pl is not None:
                        t_pts = [t_pl.pin_grid_map[tp] for tp in pr_t.target_pins if tp in t_pl.pin_grid_map] or list(t_pl.pin_grid_map.values())
                        if s_pts and t_pts:
                            d_cur = min(gk.manhattan_distance(a, b) for a in s_pts for b in t_pts)
                            if d_cur > pr_t.max_manhattan_dist:
                                trouble[src_r] += 30.0 * (d_cur - pr_t.max_manhattan_dist)
                            elif d_cur > 1:
                                trouble[src_r] += 6.0

        if bare_hdr_groups:
            pl_by_ref_h = {p_h.refdes: p_h for p_h in best_cand.placements}
            for _grefs in bare_hdr_groups.values():
                g_max_e, g_ex5, _, _, g_stretched = _group_mst_stats(_grefs, pl_by_ref_h, edge_pref_map)
                if g_ex5 > 0:
                    boost_h = 32.0 * max(1, g_max_e - 5) + 8.0 * g_ex5
                    for s_ref in g_stretched:
                        if s_ref in trouble:
                            trouble[s_ref] += boost_h

        # Prioritize <=8-pin troublemakers (resistors, caps, DIP-8, headers)
        if len(netlist.components) >= 25:
            # Prioritize 2-pin passives on large boards so ICs/headers don't starve fast rr=1 polish.
            ranked_refs = sorted(
                trouble.keys(),
                key=lambda r: (
                    0 if len(project.parts[comp_by_refdes[r].part_def_id].pins) == 2 else (1 if len(project.parts[comp_by_refdes[r].part_def_id].pins) <= 8 else 2),
                    -trouble[r],
                    r,
                ),
            )[:12]
        else:
            ranked_refs = sorted(
                trouble.keys(),
                key=lambda r: (
                    0 if (len(project.parts[comp_by_refdes[r].part_def_id].pins) <= 8 or r in pass_solder_blk_refs) else 1,
                    -trouble[r],
                    r,
                ),
            )[: (16 if len(netlist.components) <= 18 else 10)]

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
            other_header_pins: list[tuple[bool, int, int, str]] = []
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
                    if fp.category == "header" and ofp.category == "header":
                        obare = oc.header_interface_mode == "bare_clip"
                        onc = set(oc.nc_pins)
                        for olp, opt in opl.pin_grid_map.items():
                            if olp in onc:
                                continue
                            onid = pin_net_lookup.get((opl.refdes, olp))
                            if onid is not None:
                                other_header_pins.append((obare, opt.x, opt.y, onid))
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
                if fp.category == "header" and other_header_pins:
                    my_bare = comp.header_interface_mode == "bare_clip"
                    my_nc = set(comp.nc_pins)
                    for lp_h, pt_h in p_map.items():
                        if lp_h in my_nc:
                            continue
                        my_nid = pin_net_lookup.get((ref, lp_h))
                        if my_nid is None:
                            continue
                        for obare, ox_h, oy_h, onid in other_header_pins:
                            if not (my_bare or obare) or onid == my_nid:
                                continue
                            if max(abs(pt_h.x - ox_h), abs(pt_h.y - oy_h)) < 3:
                                return None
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
            comp_pin_nets = {
                lp: pin_net_lookup[(ref, lp)]
                for lp in logical_pins
                if (ref, lp) in pin_net_lookup
            }
            eff_pin_nets = _build_effective_pin_nets(part, comp_pin_nets)
            old_swap_sig = _pin_swap_net_signature(eff_pin_nets, pl_old.pin_swap_map)
            cand_swaps = _candidate_pin_swaps(
                comp, part, cur_var, pin_net_map=comp_pin_nets
            )
            # 1. Alternative legal pin_swap_map (e.g., 2-pin flip or DIP-8 subunit swap)
            for sm in cand_swaps:
                if _pin_swap_net_signature(eff_pin_nets, sm) != old_swap_sig:
                    cand_it = _try_build_item(pl_old.variant_id, pl_old.origin.x, pl_old.origin.y, pl_old.rotation, sm)
                    if cand_it is not None:
                        proposals.append(cand_it)
                        if len(proposals) >= 3:
                            break
            # 2. Center-preserving alternative rotations (180-deg flip first!)
            # Preserve uniform orientation across multi-DIP boards: do not rotate a single DIP out of sync
            preserve_dip_rot = (
                ref in non_locked_dip_refs
                and len(non_locked_dip_refs) >= 2
                and _dip_orient_consistent(project, cur_pls)
            )
            alt_swap = next(
                (sm for sm in cand_swaps if _pin_swap_net_signature(eff_pin_nets, sm) != old_swap_sig),
                None,
            )
            if not preserve_dip_rot:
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
            # 3. Alternative mounting variants (center-preserving; for violating decoupling caps, try compact offsets too)
            has_prox_viol = False
            if prox_rule_map.get(ref):
                for pr_v in prox_rule_map[ref]:
                    tpl_v = next((p for p in cur_pls if p.refdes == pr_v.target_refdes), None)
                    if tpl_v is not None:
                        tpts_v = [tpl_v.pin_grid_map[tp] for tp in pr_v.target_pins if tp in tpl_v.pin_grid_map] or list(tpl_v.pin_grid_map.values())
                        if tpts_v and min(gk.manhattan_distance(a, b) for a in pl_old.pin_grid_map.values() for b in tpts_v) > 1:
                            has_prox_viol = True
                            break
            alt_v_added = 0
            for alt_v in _candidate_variants(
                comp,
                fp,
                strategy_profile,
                allow_upright,
                allow_long_axial_bridge=(len(netlist.components) <= 18 and strategy_profile != "compact"),
            ):
                if alt_v.variant_id != pl_old.variant_id:
                    acx, acy = _var_rot_center(alt_v, pl_old.rotation)
                    base_ax = pl_old.origin.x + round(old_cx - acx)
                    base_ay = pl_old.origin.y + round(old_cy - acy)
                    cand_it = _try_build_item(alt_v.variant_id, base_ax, base_ay, pl_old.rotation, {})
                    if cand_it is not None:
                        proposals.append(cand_it)
                        alt_v_added += 1
                    if has_prox_viol and alt_v.variant_id == "compact_1grid":
                        prox_props: list[PlacementItem] = []
                        for adx, ady in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
                            cand_av = _try_build_item(alt_v.variant_id, base_ax + adx, base_ay + ady, pl_old.rotation, {})
                            if cand_av is not None:
                                prox_props.append(cand_av)
                        if alt_swap is not None:
                            for adx, ady in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
                                cand_av2 = _try_build_item(alt_v.variant_id, base_ax + adx, base_ay + ady, pl_old.rotation, alt_swap)
                                if cand_av2 is not None:
                                    prox_props.append(cand_av2)
                        proposals = [*prox_props[:6], *proposals]
                    alt_cap = 3 if (len(logical_pins) == 2 and len(netlist.components) <= 18) else (2 if len(logical_pins) == 2 else 1)
                    if alt_v_added >= alt_cap and not has_prox_viol:
                        break
            # 4. Nudge or center-aligned centroid-snap toward connected signal/sensitive neighbor pins
            wx, wy, wt = 0.0, 0.0, 0.0
            farthest_sig_pin: tuple[int, int, int] | None = None  # (dist, px, py)
            my_cur_pts = list(pl_old.pin_grid_map.values())
            pg_nw = 1.2 if len(netlist.components) <= 18 else 0.5
            for net in routable_nets:
                if ref not in net_comps.get(net.net_id, ()):
                    continue
                is_sig_n = net.net_class in ("analog_sensitive", "high_freq", "digital", "signal")
                nw = 4.0 if net.net_class in ("analog_sensitive", "high_freq") else (2.0 if net.net_class in ("digital", "signal") else pg_nw)
                for nd in net.nodes:
                    if nd.refdes != ref and (nd.refdes, nd.logical_pin) in pin_by_ref_lp:
                        px, py = pin_by_ref_lp[(nd.refdes, nd.logical_pin)]
                        wx += nw * px
                        wy += nw * py
                        wt += nw
                        if is_sig_n and len(logical_pins) == 2 and my_cur_pts:
                            d_cur_n = min(abs(mp.x - px) + abs(mp.y - py) for mp in my_cur_pts)
                            if d_cur_n >= 5 and (farthest_sig_pin is None or d_cur_n > farthest_sig_pin[0]):
                                farthest_sig_pin = (d_cur_n, px, py)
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
                    if farthest_sig_pin is not None and len(netlist.components) <= 18:
                        _, fx_, fy_ = farthest_sig_pin
                        far_props: list[PlacementItem] = []
                        for frot in (pl_old.rotation, rot_snap90, ((pl_old.rotation + 180) % 360), ((pl_old.rotation + 270) % 360)):  # type: ignore[assignment]
                            for fdx, fdy in ((0, -1), (0, 1), (-1, 0), (1, 0)):
                                cand_fp = _try_build_item(pl_old.variant_id, fx_ + fdx, fy_ + fdy, frot, pl_old.pin_swap_map)  # type: ignore[arg-type]
                                if cand_fp is not None:
                                    far_props.append(cand_fp)
                                if alt_swap is not None:
                                    cand_fp2 = _try_build_item(pl_old.variant_id, fx_ + fdx, fy_ + fdy, frot, alt_swap)  # type: ignore[arg-type]
                                    if cand_fp2 is not None:
                                        far_props.append(cand_fp2)
                        # Prioritize snapping a far-away 2-pin passive directly beside its farthest signal neighbor pin.
                        proposals = [*far_props[:8], *proposals]
                if len(logical_pins) <= 8:
                    nudges = sorted(
                        ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, -1), (-1, 1), (1, 1)),
                        key=lambda d: abs((pl_old.origin.x + d[0]) - tx) + abs((pl_old.origin.y + d[1]) - ty),
                    )
                    n_lim = 6 if len(netlist.components) <= 18 else 3
                    for dx, dy in (nudges[:n_lim] + nudges[-2:]):
                        cand_it = _try_build_item(pl_old.variant_id, pl_old.origin.x + dx, pl_old.origin.y + dy, pl_old.rotation, pl_old.pin_swap_map)
                        if cand_it is not None:
                            proposals.append(cand_it)
                    nudges2 = sorted(
                        ((-2, 0), (2, 0), (0, -2), (0, 2), (-2, -1), (2, -1), (-2, 1), (2, 1), (-1, -2), (1, -2), (-1, 2), (1, 2)),
                        key=lambda d: abs((pl_old.origin.x + d[0]) - tx) + abs((pl_old.origin.y + d[1]) - ty),
                    )
                    for dx, dy in nudges2[: (4 if len(netlist.components) <= 18 else 2)]:
                        cand_it = _try_build_item(pl_old.variant_id, pl_old.origin.x + dx, pl_old.origin.y + dy, pl_old.rotation, pl_old.pin_swap_map)
                        if cand_it is not None:
                            proposals.append(cand_it)

            if ref in ok_blocker_nearest and len(logical_pins) <= 4 and len(netlist.components) <= 24:
                ox_, oy_ = ok_blocker_nearest[ref]
                away_dirs = sorted(
                    ((1, 0), (-1, 0), (0, 1), (0, -1), (2, 0), (-2, 0), (0, 2), (0, -2)),
                    key=lambda d: -(abs((pl_old.origin.x + d[0]) - ox_) + abs((pl_old.origin.y + d[1]) - oy_)),
                )
                away_items = [
                    it
                    for dx, dy in away_dirs[:6]
                    if (it := _try_build_item(pl_old.variant_id, pl_old.origin.x + dx, pl_old.origin.y + dy, pl_old.rotation, pl_old.pin_swap_map)) is not None
                ]
                if away_items:
                    proposals = [*away_items, *proposals]

            if len(netlist.components) >= 25 and len(logical_pins) == 2:
                # For large-board 2-pin passives, try orthogonal ±1 nudges first for fast rr=1 coverage.
                ortho_nudges = sorted(
                    ((1, 0), (-1, 0), (0, 1), (0, -1)),
                    key=lambda d: abs((pl_old.origin.x + d[0]) - tx) + abs((pl_old.origin.y + d[1]) - ty) if wt > 0.0 else 0.0,
                )
                ortho_items = [
                    it
                    for dx, dy in ortho_nudges
                    if (it := _try_build_item(pl_old.variant_id, pl_old.origin.x + dx, pl_old.origin.y + dy, pl_old.rotation, pl_old.pin_swap_map)) is not None
                ]
                proposals = [*ortho_items, *proposals]

            gid_r = bare_hdr_group_of.get(ref)
            g_refs_r: Sequence[str] = ()
            pl_by_ref_cur: dict[str, PlacementItem] = {}
            cur_g_max = 0
            cur_g_ex5 = 0
            if gid_r is not None:
                g_refs_r = bare_hdr_groups[gid_r]
                pl_by_ref_cur = {p_cur.refdes: p_cur for p_cur in cur_pls}
                cur_g_max, cur_g_ex5, _, _, _ = _group_mst_stats(g_refs_r, pl_by_ref_cur, edge_pref_map)
                nearest_sib_d = 10**9
                nearest_sib_pt: tuple[int, int] | None = None
                far_sib_d = 10**9
                far_sib_pt: tuple[int, int] | None = None
                for sib_ref in g_refs_r:
                    if sib_ref == ref or sib_ref not in pl_by_ref_cur:
                        continue
                    sib_pts = list(pl_by_ref_cur[sib_ref].pin_grid_map.values())
                    for mp in my_cur_pts:
                        for sp in sib_pts:
                            d_sp = abs(mp.x - sp.x) + abs(mp.y - sp.y)
                            if d_sp < nearest_sib_d:
                                nearest_sib_d = d_sp
                                nearest_sib_pt = (sp.x, sp.y)
                            if d_sp > 5 and d_sp < far_sib_d:
                                far_sib_d = d_sp
                                far_sib_pt = (sp.x, sp.y)
                anchor_pt = nearest_sib_pt if nearest_sib_d > 5 else (far_sib_pt or nearest_sib_pt)
                if anchor_pt is not None and (nearest_sib_d > 5 or cur_g_ex5 > 0):
                    ax, ay = anchor_pt
                    ep_r = edge_pref_map.get(ref)
                    cand_coords: list[tuple[tuple[int, int, int, float], int, int]] = []
                    for d_man in (3, 4, 5):
                        for dx in range(-d_man, d_man + 1):
                            ady = d_man - abs(dx)
                            dys = (0,) if ady == 0 else (-ady, ady)
                            for dy in dys:
                                cx, cy = ax + dx, ay + dy
                                if not (0 <= cx < board.cols and 0 <= cy < board.rows):
                                    continue
                                dist_tie = (
                                    abs(cx - tx) + abs(cy - ty)
                                    if wt > 0.0
                                    else float(abs(cx - pl_old.origin.x) + abs(cy - pl_old.origin.y))
                                )
                                if ep_r is not None and ep_r.preferred_edge != "any":
                                    if ep_r.preferred_edge in ("left", "right"):
                                        perp_sib = abs(cx - ax)
                                        edge_dist = cx if ep_r.preferred_edge == "left" else (board.cols - 1) - cx
                                    else:
                                        perp_sib = abs(cy - ay)
                                        edge_dist = cy if ep_r.preferred_edge == "top" else (board.rows - 1) - cy
                                    perp_tier = 0 if perp_sib == 0 else (1 if perp_sib == 1 else 2)
                                    sort_k = (perp_tier, edge_dist, d_man, dist_tie)
                                else:
                                    sort_k = (0, 0, d_man, dist_tie)
                                cand_coords.append((sort_k, cx, cy))
                    cand_coords.sort(key=lambda item: item[0])
                    hdr_pull_props: list[PlacementItem] = []
                    for _, cx, cy in cand_coords:
                        ox_h = cx - round(old_cx)
                        oy_h = cy - round(old_cy)
                        cand_hp = _try_build_item(
                            pl_old.variant_id, ox_h, oy_h, pl_old.rotation, pl_old.pin_swap_map
                        )
                        if cand_hp is not None:
                            hdr_pull_props.append(cand_hp)
                            if len(hdr_pull_props) >= 10:
                                break
                    if hdr_pull_props:
                        proposals = [*hdr_pull_props, *proposals]

            cur_sb_cnt, cur_sb_refs = _count_solder_access_body_blocks(project, cur_pls)
            if cur_sb_cnt > 0 and ref in cur_sb_refs:
                for dx_sb, dy_sb in (
                    (-1, 0),
                    (1, 0),
                    (0, -1),
                    (0, 1),
                    (-1, -1),
                    (1, -1),
                    (-1, 1),
                    (1, 1),
                    (-2, 0),
                    (2, 0),
                    (0, -2),
                    (0, 2),
                ):
                    cand_sb = _try_build_item(
                        pl_old.variant_id,
                        pl_old.origin.x + dx_sb,
                        pl_old.origin.y + dy_sb,
                        pl_old.rotation,
                        pl_old.pin_swap_map,
                    )
                    if cand_sb is not None:
                        proposals.append(cand_sb)
                if not preserve_dip_rot:
                    for dr_sb in (90, 270, 180):
                        nrot_sb: RotationDeg = ((pl_old.rotation + dr_sb) % 360)  # type: ignore[assignment]
                        ncx_sb, ncy_sb = _var_rot_center(cur_var, nrot_sb)
                        ox_sb = pl_old.origin.x + round(old_cx - ncx_sb)
                        oy_sb = pl_old.origin.y + round(old_cy - ncy_sb)
                        for dx_sb, dy_sb in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                            cand_sb_r = _try_build_item(
                                pl_old.variant_id,
                                ox_sb + dx_sb,
                                oy_sb + dy_sb,
                                nrot_sb,
                                pl_old.pin_swap_map,
                            )
                            if cand_sb_r is not None:
                                proposals.append(cand_sb_r)

            seen_props: set[tuple[str, int, int, int, tuple[tuple[str, str], ...]]] = {
                (pl_old.variant_id, pl_old.origin.x, pl_old.origin.y, pl_old.rotation, tuple(sorted(pl_old.pin_swap_map.items())))
            }
            dedup_props: list[PlacementItem] = []
            for p_cand in proposals:
                pk = (p_cand.variant_id, p_cand.origin.x, p_cand.origin.y, p_cand.rotation, tuple(sorted(p_cand.pin_swap_map.items())))
                if pk not in seen_props:
                    seen_props.add(pk)
                    dedup_props.append(p_cand)

            if len(netlist.components) <= 18:
                # Cap proposals per component so U1 doesn't starve passive neighbors (C2/C4/C5/C6/R1..R6).
                prop_lim = 6 if len(logical_pins) >= 6 else 14
            elif len(netlist.components) >= 25:
                prop_lim = 2 if len(logical_pins) == 2 else 3
            else:
                prop_lim = 6 if len(logical_pins) >= 6 else 8
            ep_p = edge_pref_map.get(ref)
            prs_p = prox_rule_map.get(ref)
            prs_tgt = prox_by_target.get(ref)
            keep_dec_tight = bool(
                prox_rule_map
                and best_cand.evaluation.metrics is not None
                and best_cand.evaluation.metrics.max_decoupling_dist_grids <= 1.0
            )
            solder_improving_props: list[tuple[int, PlacementItem]] = []
            solder_neutral_props: list[PlacementItem] = []
            solder_improving_prop_ids: set[int] = set()
            hdr_tightening_prop_ids: set[int] = set()
            scan_all_for_solder = cur_sb_cnt > 0 and ref in cur_sb_refs
            for prop in dedup_props:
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
                if prs_p:
                    prox_ok = True
                    for pr in prs_p:
                        tgt_pl = next((p for p in cur_pls if p.refdes == pr.target_refdes), None)
                        if tgt_pl is not None:
                            tpts = [tgt_pl.pin_grid_map[tp] for tp in pr.target_pins if tp in tgt_pl.pin_grid_map] or list(tgt_pl.pin_grid_map.values())
                            d_pr = min(gk.manhattan_distance(a, b) for a in prop.pin_grid_map.values() for b in tpts)
                            max_allowed = 1 if keep_dec_tight else pr.max_manhattan_dist
                            if d_pr > max_allowed:
                                prox_ok = False
                                break
                    if not prox_ok:
                        continue
                if prs_tgt:
                    prox_ok = True
                    for pr in prs_tgt:
                        src_pl = next((p for p in cur_pls if p.refdes == pr.source_refdes), None)
                        if src_pl is not None:
                            tpts = [prop.pin_grid_map[tp] for tp in pr.target_pins if tp in prop.pin_grid_map] or list(prop.pin_grid_map.values())
                            d_pr = min(gk.manhattan_distance(a, b) for a in src_pl.pin_grid_map.values() for b in tpts)
                            max_allowed = 1 if keep_dec_tight else pr.max_manhattan_dist
                            if d_pr > max_allowed:
                                prox_ok = False
                                break
                    if not prox_ok:
                        continue
                if gid_r is not None:
                    trial_pl_map = dict(pl_by_ref_cur)
                    trial_pl_map[ref] = prop
                    new_g_max, new_g_ex5, _, _, _ = _group_mst_stats(
                        g_refs_r, trial_pl_map, edge_pref_map
                    )
                    if cur_g_max <= 5:
                        if new_g_max > 5:
                            continue
                    else:
                        if new_g_ex5 > cur_g_ex5 or new_g_max > cur_g_max:
                            continue
                        if new_g_ex5 < cur_g_ex5:
                            hdr_tightening_prop_ids.add(id(prop))
                trial_sb_pls = list(cur_pls)
                trial_sb_pls[idx_c] = prop
                prop_sb_cnt, _ = _count_solder_access_body_blocks(project, trial_sb_pls)
                if cur_sb_cnt == 0:
                    if prop_sb_cnt > 0:
                        continue
                    solder_neutral_props.append(prop)
                else:
                    if prop_sb_cnt > cur_sb_cnt:
                        continue
                    if prop_sb_cnt < cur_sb_cnt:
                        solder_improving_prop_ids.add(id(prop))
                        solder_improving_props.append((prop_sb_cnt, prop))
                    else:
                        solder_neutral_props.append(prop)
                if not scan_all_for_solder and len(solder_neutral_props) >= prop_lim:
                    break
            if solder_improving_props:
                solder_improving_props.sort(key=lambda item: item[0])
                valid_props = ([p for _, p in solder_improving_props] + solder_neutral_props)[:prop_lim]
            else:
                valid_props = solder_neutral_props[:prop_lim]

            for prop in valid_props:
                if time.monotonic() >= polish_stop_dl:
                    break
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
                if len(netlist.components) >= 25:
                    t_fest = _fast_est_p(trial_pls, trial_rt)
                    if bare_hdr_groups:
                        t_fest -= 12.0 * _bare_header_sibling_summary(
                            bare_hdr_groups, trial_pls, edge_pref_map
                        )[1]
                    if t_fest > best_fast_est + 0.05:
                        best_fast_est = t_fest
                        best_fast_pls = trial_pls
                        best_fast_rt = trial_rt
                        best_fast_cands.append((t_fest, trial_pls))
                        best_cand = best_cand.model_copy(update={"placements": trial_pls, "routing": trial_rt})
                        improved_any = True
                        pass_improved = True
                        rerank_now = True
                        break
                    continue
                if len(netlist.components) <= 18:
                    cur_best_br = best_cand.evaluation.metrics.routing_solder_bridge_risk_pairs if best_cand.evaluation.metrics else 999
                    cur_best_ok = best_cand.evaluation.metrics.bottom_ok_wire_count if best_cand.evaluation.metrics else 999
                    cur_best_jp = best_cand.evaluation.metrics.top_jumper_count if best_cand.evaluation.metrics else 999
                    cur_best_dec = best_cand.evaluation.metrics.max_decoupling_dist_grids if best_cand.evaluation.metrics else 0.0
                    tightening_prox = bool(prox_rule_map and cur_best_dec > 1.0 and ref in prox_rule_map)
                    tightening_hdr_pair = bool(gid_r is not None and id(prop) in hdr_tightening_prop_ids)
                    reducing_solder_blk = bool(id(prop) in solder_improving_prop_ids)
                    trial_ok = len(trial_rt.bottom_insulated_wires)
                    trial_jp = len(trial_rt.top_insulated_jumpers)
                    if not tightening_prox and not tightening_hdr_pair and not reducing_solder_blk:
                        if cur_best_br == 0 and trial_ok > max(cur_best_ok, ok_target):
                            continue
                        if cur_best_br == 0 and trial_ok > cur_best_ok and trial_jp >= cur_best_jp:
                            continue
                        if cur_best_br == 0 and trial_ok == cur_best_ok and len(netlist.components) >= 10:
                            if cur_best_ok > ok_target or trial_jp >= cur_best_jp:
                                cur_bm, cur_bb = compute_bare_trace_bend_stats(best_cand.routing)
                                tri_bm, tri_bb = compute_bare_trace_bend_stats(trial_rt)
                                cur_bw, cur_bh = compute_placement_bbox_grids(best_cand.placements)
                                tri_bw, tri_bh = compute_placement_bbox_grids(trial_pls)
                                if (
                                    tri_bm >= cur_bm
                                    and tri_bb >= cur_bb - 2
                                    and (tri_bw * tri_bh) >= (cur_bw * cur_bh) - 6
                                ):
                                    t_fast = _fast_est_p(trial_pls, trial_rt)
                                    cur_sc_ref = best_cand.evaluation.overall_score or 0.0
                                    if t_fast < cur_sc_ref - 0.5:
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
                    prev_ok_cnt = best_cand.evaluation.metrics.bottom_ok_wire_count if best_cand.evaluation.metrics else 999
                    prev_dec = best_cand.evaluation.metrics.max_decoupling_dist_grids if best_cand.evaluation.metrics else 0.0
                    prev_hdr_ex5 = (
                        _bare_header_sibling_summary(bare_hdr_groups, best_cand.placements, edge_pref_map)[1]
                        if bare_hdr_groups
                        else 0
                    )
                    new_ok_cnt = trial_cand.evaluation.metrics.bottom_ok_wire_count if trial_cand.evaluation.metrics else 999
                    new_dec = trial_cand.evaluation.metrics.max_decoupling_dist_grids if trial_cand.evaluation.metrics else 0.0
                    new_hdr_ex5 = (
                        _bare_header_sibling_summary(bare_hdr_groups, trial_cand.placements, edge_pref_map)[1]
                        if bare_hdr_groups
                        else 0
                    )
                    new_sb_cnt, _ = _count_solder_access_body_blocks(project, trial_cand.placements)
                    best_cand = trial_cand
                    best_key = t_key
                    best_est_sc = max(best_est_sc, trial_cand.evaluation.overall_score or 0.0)
                    improved_any = True
                    pass_improved = True
                    rerank_now = (
                        (len(netlist.components) <= 18 and (new_ok_cnt < prev_ok_cnt or new_dec > prev_dec))
                        or (new_hdr_ex5 < prev_hdr_ex5)
                        or (new_sb_cnt < cur_sb_cnt)
                    )
                    break

            if pass_improved and rerank_now:
                break

        if not pass_improved:
            break

    # Final 1-shot origin-anchored 180-deg flip on OK-touching 2-pin proximity-constrained parts (e.g. decoupling caps),
    # keeping the IC-adjacent pin fixed while swinging the far pin away from bottom congestion.
    if len(netlist.components) <= 18 and hard_deadline - time.monotonic() >= 0.45:
        ok_nids_fin = {w.net_id for w in best_cand.routing.bottom_insulated_wires}
        for ref in sorted(prox_rule_map.keys()):
            if ref in locked_set or not any(ref in net_comps.get(nid, ()) for nid in ok_nids_fin):
                continue
            comp_f = comp_by_refdes[ref]
            part_f = project.parts[comp_f.part_def_id]
            fp_f = project.footprints[comp_f.footprint_id]
            if len(part_f.pins) != 2:
                continue
            cur_pls_f = list(best_cand.placements)
            idx_f = next((i for i, p in enumerate(cur_pls_f) if p.refdes == ref), -1)
            if idx_f < 0:
                continue
            pl_f = cur_pls_f[idx_f]
            var_f = next((v for v in fp_f.mounting_variants if v.variant_id == pl_f.variant_id), None)
            if var_f is None:
                continue
            nrot_f: RotationDeg = ((pl_f.rotation + 180) % 360)  # type: ignore[assignment]
            phys_f = {p.physical_pin: gk.place_local_pin_to_grid(pl_f.origin, p.dx, p.dy, nrot_f) for p in var_f.pins}
            other_pins_f = {(pt.x, pt.y) for j, opl in enumerate(cur_pls_f) if j != idx_f for pt in opl.pin_grid_map.values()}
            other_bodies_f = [r for j, opl in enumerate(cur_pls_f) if j != idx_f for r in opl.occupied_body_rects_mm]
            if any(not gk.is_in_bounds(pt, board) or (pt.x, pt.y) in forbidden_holes or (pt.x, pt.y) in other_pins_f for pt in phys_f.values()):
                continue
            brects_f = [gk.transform_local_rect_to_board_mm(r, pl_f.origin, nrot_f, board) for r in var_f.body_rects_mm]
            if gk.rect_sets_overlap(brects_f, other_bodies_f):
                continue
            pmap_f = {p.logical_pin: phys_f[pl_f.pin_swap_map.get(p.logical_pin, p.logical_pin)] for p in part_f.pins}
            prox_ok_f = True
            for pr_f in prox_rule_map[ref]:
                tpl_f = next((p for p in cur_pls_f if p.refdes == pr_f.target_refdes), None)
                if tpl_f is not None:
                    tpts_f = [tpl_f.pin_grid_map[tp] for tp in pr_f.target_pins if tp in tpl_f.pin_grid_map] or list(tpl_f.pin_grid_map.values())
                    if min(gk.manhattan_distance(a, b) for a in pmap_f.values() for b in tpts_f) > pr_f.max_manhattan_dist:
                        prox_ok_f = False
                        break
            if not prox_ok_f:
                continue
            cand_f_item = pl_f.model_copy(
                update={
                    "rotation": nrot_f,
                    "pin_grid_map": pmap_f,
                    "occupied_body_rects_mm": brects_f,
                    "occupied_courtyard_mm": gk.transform_local_rect_to_board_mm(var_f.courtyard_mm, pl_f.origin, nrot_f, board),
                    "board_access_edge": gk.rotate_side(fp_f.access_keepout_side, nrot_f),
                }
            )
            trial_pls_f = list(cur_pls_f)
            trial_pls_f[idx_f] = cand_f_item
            rt_f = route_board(
                project,
                trial_pls_f,
                strategy_profile=strategy_profile,
                seed=seed,
                deadline=hard_deadline - 0.35,
                max_rr_rounds=1,
            )
            cur_best_ok_f = best_cand.evaluation.metrics.bottom_ok_wire_count if best_cand.evaluation.metrics else 999
            if not rt_f.unrouted_nets and len(rt_f.bottom_insulated_wires) < cur_best_ok_f:
                cand_f = _make_candidate(
                    project=project,
                    candidate_id=f"cand_{strategy_profile}_polish_flip",
                    strategy_profile=strategy_profile,
                    solve_status="success",
                    placements=trial_pls_f,
                    routing=rt_f,
                    failure_reasons=[],
                )
                if _cand_rank_key(cand_f) > best_key:
                    best_cand = cand_f
                    best_key = _cand_rank_key(cand_f)
                    improved_any = True
                    break

    if not improved_any:
        return None

    if len(netlist.components) >= 25:
        if hard_deadline - time.monotonic() >= 0.35:
            final_rt = route_board(
                project,
                best_fast_pls,
                strategy_profile=strategy_profile,
                seed=seed,
                deadline=hard_deadline,
                max_rr_rounds=4,
            )
            if not final_rt.unrouted_nets:
                final_cand = _make_candidate(
                    project=project,
                    candidate_id=f"cand_{strategy_profile}_polish_final",
                    strategy_profile=strategy_profile,
                    solve_status="success",
                    placements=best_fast_pls,
                    routing=final_rt,
                    failure_reasons=[],
                )
                if _cand_rank_key(final_cand) > _cand_rank_key(base_cand):
                    return final_cand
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
