"""Route invalidation after interactive placement edits and live Prim MST ratsnest."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import networkx as nx

from perfpilot import geometry_kernel as gk
from perfpilot.drc.grid_state import expand_routing_to_segments, project_board_state
from perfpilot.models.common import GridPoint, RectMM
from perfpilot.models.constraints import normalize_pin_swap_map
from perfpilot.models.layout import (
    BentLeadBridge,
    BottomBareTrace,
    BottomInsulatedWire,
    LayoutCandidate,
    PlacementItem,
    RoutingSolution,
    TestPointPad,
    TopInsulatedJumper,
    UnroutedNet,
)
from perfpilot.models.project import ProjectDocument


@dataclass
class InvalidationResult:
    """Result of invalidating routing and test points after a placement edit."""

    preserved_routing: RoutingSolution
    affected_nets: set[str] = field(default_factory=set)
    removed_route_ids: list[str] = field(default_factory=list)
    invalid_test_points: list[str] = field(default_factory=list)
    ratsnest_edges: list[dict[str, Any]] = field(default_factory=list)
    changed_refdes: set[str] = field(default_factory=set)
    had_geometry_change: bool = False


def _assign_stack_orders_in_place(routing: RoutingSolution, project: ProjectDocument) -> None:
    """Assign ascending stack_order (0, 1, ...) to crossing insulated segments on each layer."""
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


def _rebuild_derived_caches(
    project: ProjectDocument,
    placements: Sequence[PlacementItem],
    routing: RoutingSolution,
) -> RoutingSolution:
    """Discard stale physical_segments/solder_joints and rebuild from 4 authoritative lists."""
    clean = RoutingSolution(
        bottom_bare_traces=list(routing.bottom_bare_traces),
        bent_lead_bridges=list(routing.bent_lead_bridges),
        top_insulated_jumpers=list(routing.top_insulated_jumpers),
        bottom_insulated_wires=list(routing.bottom_insulated_wires),
        solder_joints=[],
        physical_segments=[],
        net_tie_realizations=list(routing.net_tie_realizations),
        test_point_pads=list(routing.test_point_pads),
        unrouted_nets=list(routing.unrouted_nets),
    )
    clean.physical_segments = expand_routing_to_segments(
        placements,
        clean,
        project.netlist,
        project.parts,
        project.footprints,
    )
    _assign_stack_orders_in_place(clean, project)
    projected = project_board_state(
        project.board,
        project.netlist,
        project.parts,
        project.footprints,
        placements,
        clean,
    )
    clean.solder_joints = sorted(
        projected.board_grid_state.solder_joint_occupancy.values(),
        key=lambda sj: (sj.coord.y, sj.coord.x),
    )
    return clean


def _build_pin_nets_by_ref_lpin(project: ProjectDocument) -> dict[tuple[str, str], set[str]]:
    pin_nets: dict[tuple[str, str], set[str]] = {}
    for net in project.netlist.nets:
        for node in net.nodes:
            pin_nets.setdefault((node.refdes, node.logical_pin), set()).add(net.net_id)
    for comp in project.netlist.components:
        pdef = project.parts.get(comp.part_def_id)
        if pdef is None:
            continue
        for grp in pdef.internal_shorted_pin_groups:
            grp_nets: set[str] = set()
            for gp in grp:
                grp_nets.update(pin_nets.get((comp.refdes, gp), set()))
            if grp_nets:
                for gp in grp:
                    pin_nets.setdefault((comp.refdes, gp), set()).update(grp_nets)
    return pin_nets


def _build_conductive_graph(
    project: ProjectDocument,
    placements: Sequence[PlacementItem],
    routing: RoutingSolution,
) -> nx.Graph:
    """Build conductive graph matching run_electrical_drc (checks.py L926-967)."""
    g = nx.Graph()
    for grp in project.board.preconnected_groups:
        for i in range(len(grp) - 1):
            g.add_edge(grp[i], grp[i + 1])

    comp_by_ref = {c.refdes: c for c in project.netlist.components}
    for pl in placements:
        for pt in pl.pin_grid_map.values():
            g.add_node(pt)
        comp = comp_by_ref.get(pl.refdes)
        if comp is None or comp.part_def_id not in project.parts:
            continue
        pdef = project.parts[comp.part_def_id]
        for grp in pdef.internal_shorted_pin_groups:
            pts = [pl.pin_grid_map[lp] for lp in grp if lp in pl.pin_grid_map]
            for idx in range(len(pts) - 1):
                g.add_edge(pts[idx], pts[idx + 1])

    for tr in routing.bottom_bare_traces:
        exp = gk.expand_ortho_grid_path(tr.path_points)
        for i in range(len(exp) - 1):
            g.add_edge(exp[i], exp[i + 1])
    for br in routing.bent_lead_bridges:
        exp = gk.expand_ortho_grid_path(br.path_points)
        for i in range(len(exp) - 1):
            g.add_edge(exp[i], exp[i + 1])
    for jp in routing.top_insulated_jumpers:
        g.add_edge(jp.start_hole, jp.end_hole)
    for wire in routing.bottom_insulated_wires:
        g.add_edge(wire.start_pad, wire.end_pad)

    return g


def _prim_mst_between_components(
    net_id: str,
    components: Sequence[Sequence[GridPoint]],
    project: ProjectDocument,
) -> list[dict[str, Any]]:
    """Connect disconnected pin components using Prim's Manhattan MST."""
    n = len(components)
    if n < 2:
        return []

    board = project.board
    visited = {0}
    edges: list[dict[str, Any]] = []
    while len(visited) < n:
        best_key: tuple[int, int, int, int, int] | None = None
        best_pair: tuple[int, GridPoint, GridPoint] | None = None
        for vi in sorted(visited):
            for uj in range(n):
                if uj in visited:
                    continue
                for pa in components[vi]:
                    for pb in components[uj]:
                        dist = gk.manhattan_distance(pa, pb)
                        key = (dist, pa.y, pa.x, pb.y, pb.x)
                        if best_key is None or key < best_key:
                            best_key = key
                            best_pair = (uj, pa, pb)
        if best_pair is None:
            break
        uj, pa, pb = best_pair
        visited.add(uj)
        f_from = gk.grid_to_mm(pa, board)
        f_to = gk.grid_to_mm(pb, board)
        b_from = gk.front_to_back_mm(f_from, board)
        b_to = gk.front_to_back_mm(f_to, board)
        edges.append(
            {
                "net_id": net_id,
                "from_grid": {"x": pa.x, "y": pa.y},
                "to_grid": {"x": pb.x, "y": pb.y},
                "from_front_mm": {"x_mm": round(f_from.x_mm, 3), "y_mm": round(f_from.y_mm, 3)},
                "to_front_mm": {"x_mm": round(f_to.x_mm, 3), "y_mm": round(f_to.y_mm, 3)},
                "from_back_mm": {"x_mm": round(b_from.x_mm, 3), "y_mm": round(b_from.y_mm, 3)},
                "to_back_mm": {"x_mm": round(b_to.x_mm, 3), "y_mm": round(b_to.y_mm, 3)},
            }
        )
    return edges


def compute_unrouted_and_ratsnest(
    project: ProjectDocument,
    placements: Sequence[PlacementItem],
    routing: RoutingSolution,
    *,
    reason: str = "interactive_edit_invalidated",
) -> tuple[list[UnroutedNet], list[dict[str, Any]]]:
    """Compute disconnected multi-pin nets and Prim Manhattan MST ratsnest edges."""
    g = _build_conductive_graph(project, placements, routing)
    pl_by_ref = {pl.refdes: pl for pl in placements}
    existing_reasons = {u.net_id: u.reason for u in routing.unrouted_nets}

    unrouted_out: list[UnroutedNet] = []
    ratsnest_out: list[dict[str, Any]] = []

    for net in project.netlist.nets:
        if net.net_status == "single_pin_floating" or len(net.nodes) < 2:
            continue
        pin_pts_set: set[GridPoint] = set()
        for node in net.nodes:
            pl = pl_by_ref.get(node.refdes)
            if pl is not None and node.logical_pin in pl.pin_grid_map:
                pin_pts_set.add(pl.pin_grid_map[node.logical_pin])
        if len(pin_pts_set) < 2:
            continue

        pin_pts_sorted = sorted(pin_pts_set, key=lambda p: (p.y, p.x))
        assigned: set[GridPoint] = set()
        components: list[list[GridPoint]] = []
        for pt in pin_pts_sorted:
            if pt in assigned:
                continue
            comp_nodes = nx.node_connected_component(g, pt) if pt in g else {pt}
            c_pins = [p for p in pin_pts_sorted if p in comp_nodes]
            assigned.update(c_pins)
            components.append(c_pins)

        if len(components) >= 2:
            unrouted_out.append(
                UnroutedNet(
                    net_id=net.net_id,
                    disconnected_components=components,
                    reason=existing_reasons.get(net.net_id, reason),
                )
            )
            ratsnest_out.extend(_prim_mst_between_components(net.net_id, components, project))

    return unrouted_out, ratsnest_out


def compute_ratsnest_edges(
    project: ProjectDocument,
    candidate: LayoutCandidate,
) -> list[dict[str, Any]]:
    """Pure helper computing live Prim Manhattan MST ratsnest edges for any candidate."""
    _, ratsnest = compute_unrouted_and_ratsnest(
        project,
        candidate.placements,
        candidate.routing,
    )
    return ratsnest


def _confirmed_single_pad_anchors(
    project: ProjectDocument,
    routing: RoutingSolution,
) -> list[tuple[set[str], GridPoint]]:
    real_by_tie = {r.tie_id: r for r in routing.net_tie_realizations}
    out: list[tuple[set[str], GridPoint]] = []
    for tie in project.netlist.net_ties:
        if tie.confirmed_by_user and tie.implementation == "single_pad_bridge":
            real = real_by_tie.get(tie.tie_id)
            anchor = (real.pad if real is not None and real.pad is not None else None) or tie.anchor_pad
            if anchor is not None:
                out.append((set(tie.connected_nets), anchor))
    return out


def invalidate_routing_after_placement_edit(
    project: ProjectDocument,
    old_placements: Sequence[PlacementItem],
    new_placements: Sequence[PlacementItem],
    routing: RoutingSolution,
) -> InvalidationResult:
    """Invalidate broken or colliding routes/test points using the 4 authoritative routing classes."""
    board = project.board
    comp_by_ref = {c.refdes: c for c in project.netlist.components}
    old_by_ref = {pl.refdes: pl for pl in old_placements}
    new_by_ref = {pl.refdes: pl for pl in new_placements}

    geometry_changed_refdes: set[str] = set()
    pin_moved_refdes: set[str] = set()
    for ref in set(old_by_ref) | set(new_by_ref):
        old_pl = old_by_ref.get(ref)
        new_pl = new_by_ref.get(ref)
        if old_pl is None or new_pl is None:
            geometry_changed_refdes.add(ref)
            pin_moved_refdes.add(ref)
            continue
        if old_pl.pin_grid_map != new_pl.pin_grid_map:
            geometry_changed_refdes.add(ref)
            pin_moved_refdes.add(ref)
        elif (
            old_pl.variant_id != new_pl.variant_id
            or old_pl.origin != new_pl.origin
            or old_pl.rotation != new_pl.rotation
            or normalize_pin_swap_map(old_pl.pin_swap_map) != normalize_pin_swap_map(new_pl.pin_swap_map)
            or old_pl.occupied_body_rects_mm != new_pl.occupied_body_rects_mm
        ):
            geometry_changed_refdes.add(ref)

    if not geometry_changed_refdes:
        rebuilt = _rebuild_derived_caches(project, new_placements, routing)
        unrouted, ratsnest = compute_unrouted_and_ratsnest(project, new_placements, rebuilt)
        rebuilt.unrouted_nets = unrouted
        return InvalidationResult(
            preserved_routing=rebuilt,
            affected_nets=set(),
            removed_route_ids=[],
            invalid_test_points=[],
            ratsnest_edges=ratsnest,
            changed_refdes=set(),
            had_geometry_change=False,
        )

    pin_nets_by_ref_lpin = _build_pin_nets_by_ref_lpin(project)
    pin_moved_nets: set[str] = set()
    for ref in pin_moved_refdes:
        old_pl = old_by_ref.get(ref)
        new_pl = new_by_ref.get(ref)
        if old_pl is not None and new_pl is not None:
            all_lpins = set(old_pl.pin_grid_map) | set(new_pl.pin_grid_map)
            for lpin in all_lpins:
                if old_pl.pin_grid_map.get(lpin) != new_pl.pin_grid_map.get(lpin):
                    pin_moved_nets.update(pin_nets_by_ref_lpin.get((ref, lpin), set()))
        else:
            ref_pl = new_pl or old_pl
            if ref_pl is not None:
                for lpin in ref_pl.pin_grid_map:
                    pin_moved_nets.update(pin_nets_by_ref_lpin.get((ref, lpin), set()))

    # Build new-layout physical obstacle structures
    mounting_set = set(board.mounting_holes)

    def _is_forbidden_cell(pt: GridPoint) -> bool:
        if not gk.is_in_bounds(pt, board):
            return True
        if pt in mounting_set:
            return True
        return any(
            kz.x_min <= pt.x <= kz.x_max and kz.y_min <= pt.y <= kz.y_max
            for kz in board.keepout_zones
        )

    new_all_pin_holes: set[GridPoint] = set()
    new_pin_hole_nets: dict[GridPoint, set[str]] = {}
    new_body_rects_only: list[RectMM] = []
    high_wall_rects: list[RectMM] = []
    pin_guard_half_mm = 0.9

    for pl in new_placements:
        new_body_rects_only.extend(pl.occupied_body_rects_mm)
        high_wall_rects.extend(pl.occupied_body_rects_mm)
        for lpin, pt in pl.pin_grid_map.items():
            new_all_pin_holes.add(pt)
            nets_here = pin_nets_by_ref_lpin.get((pl.refdes, lpin), set())
            new_pin_hole_nets.setdefault(pt, set()).update(nets_here)
            pm = gk.grid_to_mm(pt, board)
            high_wall_rects.append(
                RectMM(
                    x_min=pm.x_mm - pin_guard_half_mm,
                    y_min=pm.y_mm - pin_guard_half_mm,
                    x_max=pm.x_mm + pin_guard_half_mm,
                    y_max=pm.y_mm + pin_guard_half_mm,
                )
            )
        comp = comp_by_ref.get(pl.refdes)
        if comp is not None and comp.footprint_id in project.footprints:
            fp = project.footprints[comp.footprint_id]
            var = next((v for v in fp.mounting_variants if v.variant_id == pl.variant_id), None)
            if var is not None and var.clearance_keepout_mm is not None:
                high_wall_rects.append(
                    gk.transform_local_rect_to_board_mm(
                        var.clearance_keepout_mm, pl.origin, pl.rotation, board
                    )
                )

    single_pad_anchors = _confirmed_single_pad_anchors(project, routing)

    def _is_foreign_or_nc_pin_hole(pt: GridPoint, net_id: str) -> bool:
        if pt not in new_all_pin_holes:
            return False
        hole_nets = new_pin_hole_nets.get(pt, set())
        if not hole_nets:
            return True
        for hn in hole_nets:
            if hn == net_id:
                continue
            exempt = any(
                pt == anchor and net_id in nset and hn in nset
                for nset, anchor in single_pad_anchors
            )
            if not exempt:
                return True
        return False

    collided_nets: set[str] = set()
    removed_route_ids: list[str] = []

    # 1. Filter BottomBareTrace
    kept_bare: list[BottomBareTrace] = []
    for tr in routing.bottom_bare_traces:
        if tr.net_id in pin_moved_nets:
            removed_route_ids.append(tr.trace_id)
            continue
        exp = gk.expand_ortho_grid_path(tr.path_points)
        hit = any(_is_forbidden_cell(pt) or _is_foreign_or_nc_pin_hole(pt, tr.net_id) for pt in exp)
        if hit:
            removed_route_ids.append(tr.trace_id)
            collided_nets.add(tr.net_id)
        else:
            kept_bare.append(tr)

    # 2. Filter TopInsulatedJumper (strict planar high-wall + empty-hole enforcement)
    kept_jumpers: list[TopInsulatedJumper] = []
    kept_jumper_holes: set[GridPoint] = set()
    for jp in routing.top_insulated_jumpers:
        if jp.net_id in pin_moved_nets:
            removed_route_ids.append(jp.jumper_id)
            continue
        hole_bad = (
            _is_forbidden_cell(jp.start_hole)
            or _is_forbidden_cell(jp.end_hole)
            or jp.start_hole in new_all_pin_holes
            or jp.end_hole in new_all_pin_holes
        )
        wall_hit = False
        if not hole_bad:
            wps = jp.waypoints if len(jp.waypoints) >= 2 else [jp.start_hole, jp.end_hole]
            pts_mm = [gk.grid_to_mm(wp, board) for wp in wps]
            for i in range(len(pts_mm) - 1):
                p1, p2 = pts_mm[i], pts_mm[i + 1]
                if any(gk.segment_intersects_rect_mm(p1, p2, rect) for rect in high_wall_rects):
                    wall_hit = True
                    break
        if hole_bad or wall_hit:
            removed_route_ids.append(jp.jumper_id)
            collided_nets.add(jp.net_id)
        else:
            kept_jumpers.append(jp)
            kept_jumper_holes.add(jp.start_hole)
            kept_jumper_holes.add(jp.end_hole)

    # 3. Filter BentLeadBridge (must clear any source/length/blocked-hole/foreign-pin break before ProjectDocument validation)
    kept_bent: list[BentLeadBridge] = []
    for br in routing.bent_lead_bridges:
        if br.net_id in pin_moved_nets:
            removed_route_ids.append(br.bridge_id)
            continue
        valid = True
        src_pl = new_by_ref.get(br.source_refdes)
        comp = comp_by_ref.get(br.source_refdes)
        fp = project.footprints.get(comp.footprint_id) if (comp and comp.footprint_id in project.footprints) else None
        if src_pl is None or fp is None or not fp.allow_bent_lead:
            valid = False
        else:
            max_b = fp.max_bent_lead_grids if fp.max_bent_lead_grids is not None else 2
            if br.bend_length_grids > max_b:
                valid = False
            else:
                matched_lpins = [
                    lp
                    for lp in src_pl.pin_grid_map
                    if src_pl.pin_swap_map.get(lp, lp) == br.source_physical_pin
                ]
                if not matched_lpins:
                    valid = False
                else:
                    src_coord = src_pl.pin_grid_map[matched_lpins[0]]
                    src_nets: set[str] = set()
                    for lp in matched_lpins:
                        src_nets.update(pin_nets_by_ref_lpin.get((br.source_refdes, lp), set()))
                    if src_coord != br.path_points[0] or br.net_id not in src_nets:
                        valid = False

        if valid:
            exp = gk.expand_ortho_grid_path(br.path_points)
            if any(_is_forbidden_cell(pt) or _is_foreign_or_nc_pin_hole(pt, br.net_id) for pt in exp):
                valid = False
            elif any(
                pt in new_all_pin_holes or pt in mounting_set or pt in kept_jumper_holes
                for pt in exp[1:-1]
            ):
                valid = False

        if valid:
            kept_bent.append(br)
        else:
            removed_route_ids.append(br.bridge_id)
            collided_nets.add(br.net_id)

    # 4. Filter BottomInsulatedWire
    kept_bottom_wires: list[BottomInsulatedWire] = []
    for wire in routing.bottom_insulated_wires:
        if wire.net_id in pin_moved_nets:
            removed_route_ids.append(wire.wire_id)
            continue
        bad = any(
            _is_forbidden_cell(end_pt) or _is_foreign_or_nc_pin_hole(end_pt, wire.net_id)
            for end_pt in (wire.start_pad, wire.end_pad)
        )
        if bad:
            removed_route_ids.append(wire.wire_id)
            collided_nets.add(wire.net_id)
        else:
            kept_bottom_wires.append(wire)

    affected_nets = pin_moved_nets | collided_nets

    # 5. Filter TestPointPad against projected remaining pads & new bodies/holes
    provisional_routing = RoutingSolution(
        bottom_bare_traces=kept_bare,
        bent_lead_bridges=kept_bent,
        top_insulated_jumpers=kept_jumpers,
        bottom_insulated_wires=kept_bottom_wires,
        net_tie_realizations=list(routing.net_tie_realizations),
        test_point_pads=[],
        physical_segments=[],
        solder_joints=[],
        unrouted_nets=[],
    )
    provisional_state = project_board_state(
        board,
        project.netlist,
        project.parts,
        project.footprints,
        new_placements,
        provisional_routing,
    )
    gnd_net_ids = {n.net_id for n in project.netlist.nets if n.net_class == "ground"}
    kept_tps: list[TestPointPad] = []
    invalid_test_points: list[str] = []
    claimed_dedicated_holes: set[GridPoint] = set()

    def _dedicated_pin_valid(pt: GridPoint) -> bool:
        if _is_forbidden_cell(pt) or pt in claimed_dedicated_holes:
            return False
        if len(provisional_state.hole_occupants.get(pt, [])) >= board.hole_capacity_default:
            return False
        pmm = gk.grid_to_mm(pt, board)
        box = RectMM(
            x_min=pmm.x_mm - 0.65,
            y_min=pmm.y_mm - 0.65,
            x_max=pmm.x_mm + 0.65,
            y_max=pmm.y_mm + 0.65,
        )
        return not any(gk.rects_overlap(box, body) for body in new_body_rects_only)

    for tp in routing.test_point_pads:
        tp_ok = gk.is_in_bounds(tp.pad, board) and (
            tp.net_id in provisional_state.pad_nets.get(tp.pad, set())
        )
        if tp_ok and tp.realization_mode == "dedicated_pin":
            tp_ok = _dedicated_pin_valid(tp.pad)
        if tp_ok and tp.paired_gnd_pad is not None:
            gnd_ok = gk.is_in_bounds(tp.paired_gnd_pad, board) and bool(
                provisional_state.pad_nets.get(tp.paired_gnd_pad, set()) & gnd_net_ids
            )
            if gnd_ok and tp.paired_gnd_mode == "dedicated_pin":
                gnd_ok = _dedicated_pin_valid(tp.paired_gnd_pad) and (
                    tp.paired_gnd_pad != tp.pad or tp.realization_mode != "dedicated_pin"
                )
            tp_ok = gnd_ok

        if tp_ok:
            kept_tps.append(tp)
            if tp.realization_mode == "dedicated_pin":
                claimed_dedicated_holes.add(tp.pad)
            if tp.paired_gnd_pad is not None and tp.paired_gnd_mode == "dedicated_pin":
                claimed_dedicated_holes.add(tp.paired_gnd_pad)
        else:
            invalid_test_points.append(tp.label)
            affected_nets.add(tp.net_id)

    provisional_routing.test_point_pads = kept_tps

    # 6. Rebuild physical_segments & solder_joints strictly from 4 authoritative lists
    rebuilt_routing = _rebuild_derived_caches(project, new_placements, provisional_routing)

    # 7. Compute unrouted_nets & live ratsnest from conductive_graph
    unrouted_nets, ratsnest_edges = compute_unrouted_and_ratsnest(
        project,
        new_placements,
        rebuilt_routing,
        reason="interactive_edit_invalidated",
    )
    rebuilt_routing.unrouted_nets = unrouted_nets

    return InvalidationResult(
        preserved_routing=rebuilt_routing,
        affected_nets=affected_nets,
        removed_route_ids=removed_route_ids,
        invalid_test_points=invalid_test_points,
        ratsnest_edges=ratsnest_edges,
        changed_refdes=geometry_changed_refdes,
        had_geometry_change=True,
    )
