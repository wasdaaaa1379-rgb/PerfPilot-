"""Clean modular routing orchestrator (M4): NetTie setup, PathFinder routing, Lead-Routing, TestPoints, and SolderJoints."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from perfpilot import geometry_kernel as gk
from perfpilot.drc.grid_state import expand_routing_to_segments, project_board_state
from perfpilot.models.common import GridPoint, RectMM
from perfpilot.models.layout import (
    BentLeadBridge,
    BottomBareTrace,
    NetTieRealization,
    PlacementItem,
    RoutingSolution,
    StrategyProfile,
    TestPointMode,
    TestPointPad,
)
from perfpilot.models.project import ProjectDocument
from perfpilot.solver.lead_router import promote_traces_to_bent_leads
from perfpilot.solver.pathfinder import run_pathfinder_routing
from perfpilot.solver.route_invalidation import compute_unrouted_and_ratsnest


def _max_prefixed_index(prefix: str, ids: Iterable[str]) -> int:
    pat = re.compile(rf"^{re.escape(prefix)}(\d+)$")
    best = 0
    for item in ids:
        m = pat.match(item)
        if m is not None:
            val = int(m.group(1))
            if val > best:
                best = val
    return best


def _assign_stack_orders(routing: RoutingSolution, project: ProjectDocument) -> None:
    """Assign ascending stack_order (0, 1, ...) to crossing insulated segments on the same layer."""
    for layer_name in ("top_insulated", "bottom_insulated"):
        segs = [s for s in routing.physical_segments if s.layer == layer_name]
        if len(segs) < 2:
            continue
        stacks = gk.find_insulated_wire_stacks(
            [(s.waypoints, s.net_id, s.height_mm) for s in segs],
            project.board,
        )
        for _pt, idxs, _tot_h in stacks:
            for order_rank, seg_i in enumerate(idxs):
                if segs[seg_i].stack_order < order_rank:
                    segs[seg_i].stack_order = order_rank


def _realize_net_ties(project: ProjectDocument) -> list[NetTieRealization]:
    out: list[NetTieRealization] = []
    for tie in project.netlist.net_ties:
        if not tie.confirmed_by_user:
            continue
        if tie.implementation == "single_pad_bridge":
            out.append(
                NetTieRealization(
                    tie_id=tie.tie_id,
                    implementation="single_pad_bridge",
                    pad=tie.anchor_pad,
                )
            )
        else:
            out.append(
                NetTieRealization(
                    tie_id=tie.tie_id,
                    implementation="zero_ohm_resistor",
                    bound_resistor_refdes=tie.bound_resistor_refdes,
                )
            )
    return out


def _realize_test_points(
    project: ProjectDocument,
    placements: Sequence[PlacementItem],
    routing: RoutingSolution,
    *,
    preserved_test_points: Sequence[TestPointPad] | None = None,
) -> list[TestPointPad]:
    if not project.constraints.test_points:
        return []
    state = project_board_state(
        project.board,
        project.netlist,
        project.parts,
        project.footprints,
        placements,
        routing,
    )
    board = project.board
    mounting_set = set(board.mounting_holes)

    def _is_forbidden_hole(pt: GridPoint) -> bool:
        return pt in mounting_set or any(
            kz.x_min <= pt.x <= kz.x_max and kz.y_min <= pt.y <= kz.y_max
            for kz in board.keepout_zones
        )

    all_bodies = [rect for pl in placements for rect in pl.occupied_body_rects_mm]
    max_att = board.solder_joint_max_attachments
    crit_att = project.scoring_config.critical_solder_attachments
    safe_att_cap = min(max_att, max(2, crit_att - 1))
    gnd_nets = {n.net_id for n in project.netlist.nets if n.net_class == "ground"}
    gnd_pads = [pt for pt, nets in state.pad_nets.items() if nets & gnd_nets]

    # Precompute already-soldered cells (pins, trace/lead ends, junctions) to avoid creating new solder-bridge risk
    soldered_by_net: dict[GridPoint, set[str]] = {}
    for pt, nets in state.pin_pad_nets.items():
        soldered_by_net.setdefault(pt, set()).update(nets)
    for tr in routing.bottom_bare_traces:
        for end_pt in (tr.start_pad, tr.end_pad):
            soldered_by_net.setdefault(end_pt, set()).add(tr.net_id)
        if tr.routing_method == "solder_bridge":
            for pt in gk.expand_ortho_grid_path(tr.path_points):
                soldered_by_net.setdefault(pt, set()).add(tr.net_id)
    for br in routing.bent_lead_bridges:
        if br.path_points:
            soldered_by_net.setdefault(br.path_points[0], set()).add(br.net_id)
            soldered_by_net.setdefault(br.path_points[-1], set()).add(br.net_id)
    for pt, atts in state.solder_attachments.items():
        if len(atts) >= 2:
            soldered_by_net.setdefault(pt, set()).update(state.pad_nets.get(pt, set()))

    def _has_adjacent_foreign_soldered(pt: GridPoint, net_id: str) -> bool:
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nb = GridPoint(x=pt.x + dx, y=pt.y + dy)
            nb_nets = soldered_by_net.get(nb)
            if nb_nets and any(n != net_id for n in nb_nets):
                return True
        return False

    def _is_clean_dedicated_hole(pt: GridPoint, net_id: str, claimed: set[GridPoint]) -> bool:
        if not gk.is_in_bounds(pt, board) or _is_forbidden_hole(pt) or pt in claimed:
            return False
        if len(state.hole_occupants.get(pt, [])) > 0:
            return False
        pmm = gk.grid_to_mm(pt, board)
        box = RectMM(
            x_min=pmm.x_mm - 0.65,
            y_min=pmm.y_mm - 0.65,
            x_max=pmm.x_mm + 0.65,
            y_max=pmm.y_mm + 0.65,
        )
        if any(gk.rects_overlap(box, body) for body in all_bodies):
            return False
        cur_att = len(state.solder_attachments.get(pt, []))
        proj_att = (cur_att + 2) if cur_att == 0 else (cur_att + 1)
        if proj_att > safe_att_cap:
            return False
        if _has_adjacent_foreign_soldered(pt, net_id):
            return False
        return True

    def _is_preserved_dedicated_valid(pt: GridPoint, claimed: set[GridPoint]) -> bool:
        if not gk.is_in_bounds(pt, board) or _is_forbidden_hole(pt) or pt in claimed:
            return False
        if len(state.hole_occupants.get(pt, [])) >= board.hole_capacity_default:
            return False
        pmm = gk.grid_to_mm(pt, board)
        box = RectMM(
            x_min=pmm.x_mm - 0.65,
            y_min=pmm.y_mm - 0.65,
            x_max=pmm.x_mm + 0.65,
            y_max=pmm.y_mm + 0.65,
        )
        if any(gk.rects_overlap(box, body) for body in all_bodies):
            return False
        cur_att = len(state.solder_attachments.get(pt, []))
        proj_att = (cur_att + 2) if cur_att == 0 else (cur_att + 1)
        if proj_att > max_att:
            return False
        return True

    claimed_dedicated: set[GridPoint] = set()
    kept_by_req_key: dict[tuple[str, str], TestPointPad] = {}

    if preserved_test_points:
        req_by_key = {(req.net_id, req.label): req for req in project.constraints.test_points}
        for tp in preserved_test_points:
            req_key = (tp.net_id, tp.label)
            req = req_by_key.get(req_key)
            if req is None or req_key in kept_by_req_key:
                continue
            if not gk.is_in_bounds(tp.pad, board) or tp.net_id not in state.pad_nets.get(tp.pad, set()):
                continue
            if tp.realization_mode == "dedicated_pin" and not _is_preserved_dedicated_valid(tp.pad, claimed_dedicated):
                continue
            if req.require_adjacent_gnd and gnd_pads and tp.paired_gnd_pad is None:
                continue
            if tp.paired_gnd_pad is not None:
                if not gk.is_in_bounds(tp.paired_gnd_pad, board) or not (
                    state.pad_nets.get(tp.paired_gnd_pad, set()) & gnd_nets
                ):
                    continue
                if tp.paired_gnd_mode == "dedicated_pin":
                    if tp.paired_gnd_pad == tp.pad and tp.realization_mode == "dedicated_pin":
                        continue
                    if not _is_preserved_dedicated_valid(tp.paired_gnd_pad, claimed_dedicated):
                        continue
            kept_by_req_key[req_key] = tp.model_copy(deep=True)
            if tp.realization_mode == "dedicated_pin":
                claimed_dedicated.add(tp.pad)
                soldered_by_net.setdefault(tp.pad, set()).add(tp.net_id)
            if tp.paired_gnd_pad is not None and tp.paired_gnd_mode == "dedicated_pin":
                claimed_dedicated.add(tp.paired_gnd_pad)
                soldered_by_net.setdefault(tp.paired_gnd_pad, set()).update(
                    state.pad_nets.get(tp.paired_gnd_pad, set()) & gnd_nets
                )

    out: list[TestPointPad] = []
    for req in project.constraints.test_points:
        existing_tp = kept_by_req_key.get((req.net_id, req.label))
        if existing_tp is not None:
            out.append(existing_tp)
            continue
        net_pads = sorted(
            (pt for pt, nets in state.pad_nets.items() if req.net_id in nets),
            key=lambda p: (p.y, p.x),
        )
        if not net_pads:
            continue
        free_net_pads = [pt for pt in net_pads if _is_clean_dedicated_hole(pt, req.net_id, claimed_dedicated)]
        tp_mode: TestPointMode = "dedicated_pin" if free_net_pads else "probe_existing_pad"
        cand_net_pads = free_net_pads if free_net_pads else net_pads

        best_pad = cand_net_pads[0]
        paired_gnd: GridPoint | None = None
        paired_gnd_mode: TestPointMode = "probe_existing_pad"

        if req.require_adjacent_gnd and gnd_pads:
            free_gnd_pads = [
                gp
                for gp in gnd_pads
                if _is_clean_dedicated_hole(
                    gp,
                    next((n for n in state.pad_nets.get(gp, set()) if n in gnd_nets), "GND"),
                    claimed_dedicated,
                )
            ]
            # Prefer a dedicated GND hole separated by >= 2 empty holes (Chebyshev >= 3) when pairing with a dedicated pin
            spaced_free_pairs = [
                (p, gp)
                for p in cand_net_pads
                for gp in free_gnd_pads
                if p != gp and (tp_mode != "dedicated_pin" or max(abs(p.x - gp.x), abs(p.y - gp.y)) >= 3)
            ]
            if spaced_free_pairs:
                best_pad, paired_gnd = min(
                    spaced_free_pairs,
                    key=lambda pair: (gk.manhattan_distance(pair[0], pair[1]), pair[0].y, pair[0].x, pair[1].y, pair[1].x),
                )
                paired_gnd_mode = "dedicated_pin"
            else:
                best_pad, paired_gnd = min(
                    ((p, gp) for p in cand_net_pads for gp in gnd_pads if p != gp),
                    key=lambda pair: (gk.manhattan_distance(pair[0], pair[1]), pair[0].y, pair[0].x, pair[1].y, pair[1].x),
                )
                paired_gnd_mode = "probe_existing_pad"

        if tp_mode == "dedicated_pin":
            claimed_dedicated.add(best_pad)
            soldered_by_net.setdefault(best_pad, set()).add(req.net_id)
        if paired_gnd is not None and paired_gnd_mode == "dedicated_pin":
            claimed_dedicated.add(paired_gnd)
            soldered_by_net.setdefault(paired_gnd, set()).update(state.pad_nets.get(paired_gnd, set()) & gnd_nets)

        out.append(
            TestPointPad(
                net_id=req.net_id,
                label=req.label,
                pad=best_pad,
                paired_gnd_pad=paired_gnd,
                realization_mode=tp_mode,
                paired_gnd_mode=paired_gnd_mode,
            )
        )
    return out


def route_board(
    project: ProjectDocument,
    placements: Sequence[PlacementItem],
    strategy_profile: StrategyProfile = "easy_solder",
    seed: int = 42,
    *,
    deadline: float | None = None,
    max_rr_rounds: int = 12,
    target_nets: set[str] | None = None,
    fixed_routing: RoutingSolution | None = None,
) -> RoutingSolution:
    """Route all nets (or incremental target_nets while preserving fixed_routing) onto the 7-layer perfboard model."""
    _ = seed  # deterministic PathFinder tie-breaking
    if target_nets is None and fixed_routing is None:
        pf = run_pathfinder_routing(
            board=project.board,
            netlist=project.netlist,
            parts=project.parts,
            footprints=project.footprints,
            constraints=project.constraints,
            placements=placements,
            strategy_profile=strategy_profile,
            critical_solder_attachments=project.scoring_config.critical_solder_attachments,
            deadline=deadline,
            max_negotiation_iters=max(4, max_rr_rounds),
        )

        bare_traces, bent_bridges = promote_traces_to_bent_leads(
            bare_traces=pf.bare_traces,
            placements=placements,
            netlist=project.netlist,
            footprints=project.footprints,
            craft=project.constraints.craft_preferences,
            occupied_holes=pf.occupied_holes,
        )

        routing = RoutingSolution(
            bottom_bare_traces=bare_traces,
            bent_lead_bridges=bent_bridges,
            top_insulated_jumpers=pf.top_jumpers,
            bottom_insulated_wires=pf.bottom_ok_wires,
            net_tie_realizations=_realize_net_ties(project),
            unrouted_nets=pf.unrouted_nets,
        )

        routing.test_point_pads = _realize_test_points(project, placements, routing)
    else:
        target_net_set = set(target_nets) if target_nets is not None else None
        pf = run_pathfinder_routing(
            board=project.board,
            netlist=project.netlist,
            parts=project.parts,
            footprints=project.footprints,
            constraints=project.constraints,
            placements=placements,
            strategy_profile=strategy_profile,
            critical_solder_attachments=project.scoring_config.critical_solder_attachments,
            deadline=deadline,
            max_negotiation_iters=max(4, max_rr_rounds),
            target_nets=target_net_set,
            fixed_routing=fixed_routing,
        )

        if fixed_routing is not None and target_net_set is not None:
            preserved_bare = [
                tr.model_copy(deep=True)
                for tr in fixed_routing.bottom_bare_traces
                if tr.net_id not in target_net_set
            ]
            preserved_bent = [
                br.model_copy(deep=True)
                for br in fixed_routing.bent_lead_bridges
                if br.net_id not in target_net_set
            ]
            preserved_jumpers = [
                jp.model_copy(deep=True)
                for jp in fixed_routing.top_insulated_jumpers
                if jp.net_id not in target_net_set
            ]
            preserved_ok = [
                w.model_copy(deep=True)
                for w in fixed_routing.bottom_insulated_wires
                if w.net_id not in target_net_set
            ]
            preserved_tps = [
                tp.model_copy(deep=True)
                for tp in fixed_routing.test_point_pads
                if tp.net_id not in target_net_set
            ]
        else:
            preserved_bare = []
            preserved_bent = []
            preserved_jumpers = []
            preserved_ok = []
            preserved_tps = []

        # Promote ONLY newly generated bare traces, passing full occupied_holes (pins + preserved + new jumpers + preserved dedicated TPs)
        new_bare_raw = list(pf.bare_traces)
        new_bare_promoted, new_bent_raw = promote_traces_to_bent_leads(
            bare_traces=new_bare_raw,
            placements=placements,
            netlist=project.netlist,
            footprints=project.footprints,
            craft=project.constraints.craft_preferences,
            occupied_holes=pf.occupied_holes,
        )

        # Protect against BentLeadBridge ID collisions and duplicate (source_refdes, source_physical_pin) with preserved bridges
        preserved_bent_sources = {
            (br.source_refdes, br.source_physical_pin) for br in preserved_bent
        }
        used_bridge_ids = {br.bridge_id for br in preserved_bent}
        next_bl_seq = (_max_prefixed_index("bl_", used_bridge_ids) + 1) if used_bridge_ids else 1

        kept_new_trace_ids = {tr.trace_id for tr in new_bare_promoted}
        promoted_src_traces = [tr for tr in new_bare_raw if tr.trace_id not in kept_new_trace_ids]

        final_new_bare: list[BottomBareTrace] = list(new_bare_promoted)
        final_new_bent: list[BentLeadBridge] = []
        for idx_br, br in enumerate(new_bent_raw):
            if (br.source_refdes, br.source_physical_pin) in preserved_bent_sources:
                if idx_br < len(promoted_src_traces):
                    final_new_bare.append(promoted_src_traces[idx_br])
                continue
            bid = br.bridge_id
            if bid in used_bridge_ids or used_bridge_ids:
                cand_id = f"bl_{next_bl_seq:04d}"
                while cand_id in used_bridge_ids:
                    next_bl_seq += 1
                    cand_id = f"bl_{next_bl_seq:04d}"
                bid = cand_id
                next_bl_seq += 1
            used_bridge_ids.add(bid)
            final_new_bent.append(
                br.model_copy(update={"bridge_id": bid}) if bid != br.bridge_id else br
            )

        routing = RoutingSolution(
            bottom_bare_traces=[*preserved_bare, *final_new_bare],
            bent_lead_bridges=[*preserved_bent, *final_new_bent],
            top_insulated_jumpers=[*preserved_jumpers, *pf.top_jumpers],
            bottom_insulated_wires=[*preserved_ok, *pf.bottom_ok_wires],
            net_tie_realizations=_realize_net_ties(project),
            unrouted_nets=[],
        )

        # Keep unrouted_nets strictly consistent with the merged conductive graph
        reason_by_net: dict[str, str] = {}
        if fixed_routing is not None and target_net_set is not None:
            for u in fixed_routing.unrouted_nets:
                if u.net_id not in target_net_set:
                    reason_by_net[u.net_id] = u.reason
        for u in pf.unrouted_nets:
            reason_by_net[u.net_id] = u.reason

        live_unrouted, _ = compute_unrouted_and_ratsnest(project, placements, routing)
        merged_unrouted = [
            u.model_copy(update={"reason": reason_by_net.get(u.net_id, u.reason)})
            for u in live_unrouted
        ]
        seen_unrouted_ids = {u.net_id for u in merged_unrouted}
        for u in pf.unrouted_nets:
            if u.net_id not in seen_unrouted_ids:
                merged_unrouted.append(u)
                seen_unrouted_ids.add(u.net_id)
        routing.unrouted_nets = merged_unrouted

        routing.test_point_pads = _realize_test_points(
            project,
            placements,
            routing,
            preserved_test_points=preserved_tps if preserved_tps else None,
        )

    routing.physical_segments = expand_routing_to_segments(
        placements,
        routing,
        project.netlist,
        project.parts,
        project.footprints,
    )
    _assign_stack_orders(routing, project)

    projected = project_board_state(
        project.board,
        project.netlist,
        project.parts,
        project.footprints,
        placements,
        routing,
    )
    routing.solder_joints = sorted(
        projected.board_grid_state.solder_joint_occupancy.values(),
        key=lambda sj: (sj.coord.y, sj.coord.x),
    )
    return routing
