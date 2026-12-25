"""PathFinder Negotiated-Congestion Multi-Layer Router for PerfPilot (M4).

Implements iterative negotiated-congestion rip-up and reroute across:
  - Layer 0: Bottom bare conductor pads/traces (solder bridge <=2 grids, tinned copper wire >2 grids)
  - Layer 1: Top orthogonal insulated jumpers (inserted via empty through-holes, respecting 2.5D socket supports)
with controlled fallback to Layer 2 (Bottom 30AWG insulated OK wires) only when bare + top jumper channels saturate.
"""

from __future__ import annotations

import heapq
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from perfpilot import geometry_kernel as gk
from perfpilot.models.board import BoardSpec
from perfpilot.models.common import GridPoint, RectMM
from perfpilot.models.constraints import DesignConstraints, NetRule
from perfpilot.models.layout import (
    BottomBareTrace,
    BottomInsulatedWire,
    PlacementItem,
    StrategyProfile,
    TopInsulatedJumper,
    UnroutedNet,
)
from perfpilot.models.netlist import CanonicalNetlist, NetDef
from perfpilot.models.parts import ApproachConeSide, FootprintDef, MountingVariant, PartDefinition

_DIRS: tuple[tuple[int, int], ...] = ((1, 0), (-1, 0), (0, 1), (0, -1))


def compress_grid_waypoints(cells: Sequence[int], cols: int) -> list[GridPoint]:
    """Convert flat cell indices into corner-compressed orthogonal GridPoint waypoints."""
    if not cells:
        return []
    pts = [GridPoint(x=c % cols, y=c // cols) for c in cells]
    if len(pts) <= 2:
        return pts
    out: list[GridPoint] = [pts[0]]
    for i in range(1, len(pts) - 1):
        p0, p1, p2 = out[-1], pts[i], pts[i + 1]
        if (p1.x - p0.x == 0 and p2.x - p1.x == 0) or (p1.y - p0.y == 0 and p2.y - p1.y == 0):
            continue
        out.append(p1)
    if pts[-1] != out[-1]:
        out.append(pts[-1])
    return out


@dataclass
class _NetSegmentPlan:
    """One routed 2-layer connection segment within a net's Steiner tree."""

    layer: int  # 0 = bottom_bare, 1 = top_jumper
    cells: list[int]  # consecutive unit-grid flat cell indices


@dataclass
class _NetRoutePlan:
    net_id: str
    segments: list[_NetSegmentPlan] = field(default_factory=list)
    ok_wires: list[list[int]] = field(default_factory=list)  # consecutive flat cells on bottom_insulated
    connected: bool = False
    disconnected_groups: list[list[int]] = field(default_factory=list)


@dataclass
class PathfinderResult:
    bare_traces: list[BottomBareTrace]
    top_jumpers: list[TopInsulatedJumper]
    bottom_ok_wires: list[BottomInsulatedWire]
    unrouted_nets: list[UnroutedNet]
    occupied_holes: set[tuple[int, int]]


def _effective_variant(
    pl: PlacementItem,
    comp_fp_id: str,
    footprints: Mapping[str, FootprintDef],
) -> MountingVariant | None:
    fp = footprints.get(comp_fp_id)
    if fp is None:
        return None
    return next((v for v in fp.mounting_variants if v.variant_id == pl.variant_id), None)


def _build_top_blocking_rects(
    board: BoardSpec,
    netlist: CanonicalNetlist,
    footprints: Mapping[str, FootprintDef],
    placements: Sequence[PlacementItem],
    jumper_height_mm: float = 1.0,
) -> list[RectMM]:
    """Collect exact 2D board rects that block top-side flat insulated jumpers.

    Strictly enforces the planar "one cell, one thing — high wall" rule:
    every placed component's full body rects, ±0.9mm pin-hole protection boxes,
    and clearance_keepout_mm unconditionally block top-side jumpers (no exemptions
    for is_flush_mounted=False or under_body_clearance_mm > 0).
    """
    comp_by_refdes = {c.refdes: c for c in netlist.components}
    pin_guard_half_mm = 0.9
    rects: list[RectMM] = []
    for pl in placements:
        rects.extend(pl.occupied_body_rects_mm)
        for pin_pt in pl.pin_grid_map.values():
            pm = gk.grid_to_mm(pin_pt, board)
            rects.append(
                RectMM(
                    x_min=pm.x_mm - pin_guard_half_mm,
                    y_min=pm.y_mm - pin_guard_half_mm,
                    x_max=pm.x_mm + pin_guard_half_mm,
                    y_max=pm.y_mm + pin_guard_half_mm,
                )
            )
        comp = comp_by_refdes.get(pl.refdes)
        if comp is None or comp.footprint_id not in footprints:
            continue
        variant = _effective_variant(pl, comp.footprint_id, footprints)
        if variant is not None and variant.clearance_keepout_mm is not None:
            rects.append(
                gk.transform_local_rect_to_board_mm(
                    variant.clearance_keepout_mm, pl.origin, pl.rotation, board
                )
            )
    return rects


def _precompute_top_edge_mask(
    board: BoardSpec,
    blocking_rects: Sequence[RectMM],
) -> list[tuple[bool, bool, bool, bool]]:
    """Precompute O(1) unit-step legality on Layer 1 (top jumper) for all 4 directions."""
    rows, cols = board.rows, board.cols
    n_cells = rows * cols
    pts_mm = [
        gk.grid_to_mm(GridPoint(x=c % cols, y=c // cols), board)
        for c in range(n_cells)
    ]
    rect_bounds = [(r.x_min, r.x_max, r.y_min, r.y_max, r) for r in blocking_rects]
    flags_arr: list[list[bool]] = [[False, False, False, False] for _ in range(n_cells)]
    # Only evaluate undirected edges once (right: d=0, down: d=2) and mirror to opposite dir (left: d=1, up: d=3)
    for c in range(n_cells):
        x, y = c % cols, c // cols
        p1 = pts_mm[c]
        if x + 1 < cols:
            nc = c + 1
            p2 = pts_mm[nc]
            min_x, max_x = (p1.x_mm, p2.x_mm) if p1.x_mm <= p2.x_mm else (p2.x_mm, p1.x_mm)
            py = p1.y_mm
            blocked = False
            for rx0, rx1, ry0, ry1, r in rect_bounds:
                if max_x >= rx0 - 1e-6 and min_x <= rx1 + 1e-6 and ry0 - 1e-6 <= py <= ry1 + 1e-6:
                    if gk.segment_intersects_rect_mm(p1, p2, r):
                        blocked = True
                        break
            if not blocked:
                flags_arr[c][0] = True
                flags_arr[nc][1] = True
        if y + 1 < rows:
            nc = c + cols
            p2 = pts_mm[nc]
            min_y, max_y = (p1.y_mm, p2.y_mm) if p1.y_mm <= p2.y_mm else (p2.y_mm, p1.y_mm)
            px = p1.x_mm
            blocked = False
            for rx0, rx1, ry0, ry1, r in rect_bounds:
                if rx0 - 1e-6 <= px <= rx1 + 1e-6 and max_y >= ry0 - 1e-6 and min_y <= ry1 + 1e-6:
                    if gk.segment_intersects_rect_mm(p1, p2, r):
                        blocked = True
                        break
            if not blocked:
                flags_arr[c][2] = True
                flags_arr[nc][3] = True
    return [(f[0], f[1], f[2], f[3]) for f in flags_arr]


def _split_2layer_path(states: Sequence[int], n_cells: int) -> list[_NetSegmentPlan]:
    """Split a unified 2-layer state sequence (0..N-1 = bare, N..2N-1 = top) into layer segments."""
    if len(states) < 2:
        return []
    segs: list[_NetSegmentPlan] = []
    cur_layer = 0 if states[0] < n_cells else 1
    cur_cells: list[int] = [states[0] % n_cells]

    for s in states[1:]:
        lyr = 0 if s < n_cells else 1
        cell = s % n_cells
        if lyr == cur_layer:
            if cell != cur_cells[-1]:
                cur_cells.append(cell)
        else:
            # Via transition at the same cell
            if len(cur_cells) >= 2:
                segs.append(_NetSegmentPlan(layer=cur_layer, cells=cur_cells))
            cur_layer = lyr
            cur_cells = [cell]
    if len(cur_cells) >= 2:
        segs.append(_NetSegmentPlan(layer=cur_layer, cells=cur_cells))
    return segs


def run_pathfinder_routing(
    board: BoardSpec,
    netlist: CanonicalNetlist,
    parts: Mapping[str, PartDefinition],
    footprints: Mapping[str, FootprintDef],
    constraints: DesignConstraints,
    placements: Sequence[PlacementItem],
    strategy_profile: StrategyProfile = "easy_solder",
    *,
    critical_solder_attachments: int | None = None,
    deadline: float | None = None,
    max_negotiation_iters: int = 14,
) -> PathfinderResult:
    """Execute PathFinder negotiated-congestion routing across all normal nets."""
    rows, cols = board.rows, board.cols
    n_cells = rows * cols
    craft = constraints.craft_preferences
    max_att = board.solder_joint_max_attachments
    crit_att = critical_solder_attachments if critical_solder_attachments is not None else max_att
    max_top_stack = 1
    max_ok_stack = min(
        craft.max_stacked_insulated_wires,
        max(1, int(craft.max_bottom_wire_stack_height_mm // 0.55 + 1e-9)),
    )

    pl_by_refdes = {pl.refdes: pl for pl in placements}
    comp_by_refdes = {c.refdes: c for c in netlist.components}
    net_rules: dict[str, NetRule] = {r.net_id: r for r in constraints.net_routing_rules}

    # Keepouts and mechanical holes
    keepout_cells: set[int] = set()
    pin_holes: set[int] = set()
    for mh in board.mounting_holes:
        if 0 <= mh.x < cols and 0 <= mh.y < rows:
            idx = mh.y * cols + mh.x
            keepout_cells.add(idx)
            pin_holes.add(idx)
    for kz in board.keepout_zones:
        for ky in range(max(0, kz.y_min), min(rows, kz.y_max + 1)):
            for kx in range(max(0, kz.x_min), min(cols, kz.x_max + 1)):
                keepout_cells.add(ky * cols + kx)

    # Map pin ownership & internal shorted groups
    direct_pin_net: dict[tuple[str, str], str] = {}
    for net in netlist.nets:
        for node in net.nodes:
            direct_pin_net[(node.refdes, node.logical_pin)] = net.net_id

    fixed_pad_nets: dict[int, set[str]] = {}
    pin_nets_at: list[set[str]] = [set() for _ in range(n_cells)]
    blocked_nc_pads: set[int] = set()
    base_pin_att = [0] * n_cells
    internal_equiv_groups: list[tuple[str | None, list[int]]] = []
    solder_access_zones: list[tuple[int, GridPoint, ApproachConeSide, float]] = []
    all_body_rects: list[RectMM] = []
    _same_comp_nb_sets: list[set[int]] = [set() for _ in range(n_cells)]

    for pl in placements:
        all_body_rects.extend(pl.occupied_body_rects_mm)
        comp = comp_by_refdes.get(pl.refdes)
        pdef = parts.get(comp.part_def_id) if comp else None
        variant = _effective_variant(pl, comp.footprint_id, footprints) if comp else None
        if variant is not None:
            if variant.clearance_keepout_mm is not None:
                all_body_rects.append(
                    gk.transform_local_rect_to_board_mm(
                        variant.clearance_keepout_mm, pl.origin, pl.rotation, board
                    )
                )
            for z in variant.solder_access_zones:
                pad_pt = gk.place_local_pin_to_grid(pl.origin, z.pad_offset.x, z.pad_offset.y, pl.rotation)
                if gk.is_in_bounds(pad_pt, board):
                    rot_side = gk.rotate_approach_cone_side(z.approach_cone_side, pl.rotation)
                    solder_access_zones.append((pad_pt.y * cols + pad_pt.x, pad_pt, rot_side, z.min_clear_radius_mm))

        # Record same-component adjacent pin pairs (exempt from routing_solder_bridge_risk in DRC)
        in_bounds_pin_pts = [pt for pt in pl.pin_grid_map.values() if gk.is_in_bounds(pt, board)]
        for i in range(len(in_bounds_pin_pts)):
            ci = in_bounds_pin_pts[i].y * cols + in_bounds_pin_pts[i].x
            for j in range(i + 1, len(in_bounds_pin_pts)):
                if gk.manhattan_distance(in_bounds_pin_pts[i], in_bounds_pin_pts[j]) == 1:
                    cj = in_bounds_pin_pts[j].y * cols + in_bounds_pin_pts[j].x
                    _same_comp_nb_sets[ci].add(cj)
                    _same_comp_nb_sets[cj].add(ci)

        # Propagate nets across internal_shorted_pin_groups
        lpin_nets: dict[str, set[str]] = {}
        for lpin in pl.pin_grid_map:
            nid = direct_pin_net.get((pl.refdes, lpin))
            if nid:
                lpin_nets.setdefault(lpin, set()).add(nid)
        if pdef is not None:
            for grp in pdef.internal_shorted_pin_groups:
                g_nets: set[str] = set()
                for gp in grp:
                    g_nets.update(lpin_nets.get(gp, set()))
                grp_cells = [
                    pl.pin_grid_map[gp].y * cols + pl.pin_grid_map[gp].x
                    for gp in grp
                    if gp in pl.pin_grid_map and gk.is_in_bounds(pl.pin_grid_map[gp], board)
                ]
                if len(grp_cells) >= 2:
                    only_nid = next(iter(g_nets)) if len(g_nets) == 1 else None
                    internal_equiv_groups.append((only_nid, grp_cells))
                if g_nets:
                    for gp in grp:
                        lpin_nets.setdefault(gp, set()).update(g_nets)

        seen_phys_at_comp: set[int] = set()
        for lpin, pt in pl.pin_grid_map.items():
            if not gk.is_in_bounds(pt, board):
                continue
            c = pt.y * cols + pt.x
            pin_holes.add(c)
            if c not in seen_phys_at_comp:
                seen_phys_at_comp.add(c)
                base_pin_att[c] += 1
            eff_n = lpin_nets.get(lpin)
            if eff_n:
                pin_nets_at[c].update(eff_n)
                fixed_pad_nets.setdefault(c, set()).update(eff_n)
            else:
                blocked_nc_pads.add(c)

    same_comp_nb: list[frozenset[int]] = [
        frozenset(s) if s else frozenset() for s in _same_comp_nb_sets
    ]
    cell_x: list[int] = [c % cols for c in range(n_cells)]
    cell_y: list[int] = [c // cols for c in range(n_cells)]
    cell_neighbors: list[tuple[int, ...]] = []
    cell_dir_neighbors: list[tuple[tuple[int, int], ...]] = []
    for c in range(n_cells):
        cx, cy = cell_x[c], cell_y[c]
        nbs: list[int] = []
        dnbs: list[tuple[int, int]] = []
        for d_idx, (dx, dy) in enumerate(_DIRS):
            nx_, ny_ = cx + dx, cy + dy
            if 0 <= nx_ < cols and 0 <= ny_ < rows:
                nc = ny_ * cols + nx_
                nbs.append(nc)
                dnbs.append((d_idx, nc))
        cell_neighbors.append(tuple(nbs))
        cell_dir_neighbors.append(tuple(dnbs))

    # Precompute general pin-escape courtesy table:
    # For each non-pin cell `c`, record constrained foreign pin nets whose empty escape pad `e` is 4-adjacent to `c`.
    # Avoiding `c` lets adjacent IC/header/edge pins fan out cleanly on Layer 0 without needing OK wires.
    _escape_choke_tmp: list[dict[str, float]] = [{} for _ in range(n_cells)]
    for p_cell in pin_holes:
        p_nets = pin_nets_at[p_cell]
        if not p_nets:
            continue
        empty_exits = [nb for nb in cell_neighbors[p_cell] if nb not in pin_holes and nb not in blocked_nc_pads]
        n_exits = len(empty_exits)
        if n_exits == 0:
            continue
        # Only protect genuinely constrained pins (<=2 free empty exits: IC/header interiors & board-edge pins)
        if n_exits <= 2:
            w_choke = 2.2
        else:
            continue
        for exit_c in empty_exits:
            for adj_c in cell_neighbors[exit_c]:
                if adj_c == p_cell or adj_c in pin_holes:
                    continue
                d_ch = _escape_choke_tmp[adj_c]
                for pn in p_nets:
                    if w_choke > d_ch.get(pn, 0.0):
                        d_ch[pn] = w_choke
    escape_choke_at: list[tuple[tuple[str, float], ...]] = [
        tuple(d.items()) if d else () for d in _escape_choke_tmp
    ]

    # Precompute unit-edge intersections with soldering iron access zones (for OK-wire avoidance)
    ok_edge_access_blocks: dict[tuple[int, int], tuple[int, ...]] = {}
    if solder_access_zones:
        zone_geom = [
            (pad_c, gk.grid_to_mm(pad_pt, board), rot_side, min_r)
            for pad_c, pad_pt, rot_side, min_r in solder_access_zones
        ]
        pts_mm_all = [gk.grid_to_mm(GridPoint(x=cell_x[c], y=cell_y[c]), board) for c in range(n_cells)]
        for c in range(n_cells):
            p1 = pts_mm_all[c]
            for nc in cell_neighbors[c]:
                if nc < c:
                    continue
                p2 = pts_mm_all[nc]
                min_x, max_x = (p1.x_mm, p2.x_mm) if p1.x_mm <= p2.x_mm else (p2.x_mm, p1.x_mm)
                min_y, max_y = (p1.y_mm, p2.y_mm) if p1.y_mm <= p2.y_mm else (p2.y_mm, p1.y_mm)
                blocked_pads_list: list[int] = []
                for pad_c, pad_mm, rot_side, min_r in zone_geom:
                    if (
                        pad_mm.x_mm < min_x - min_r - 0.5
                        or pad_mm.x_mm > max_x + min_r + 0.5
                        or pad_mm.y_mm < min_y - min_r - 0.5
                        or pad_mm.y_mm > max_y + min_r + 0.5
                    ):
                        continue
                    if gk.solder_access_zone_blocked_by_segment_mm(pad_mm, rot_side, min_r, p1, p2):
                        blocked_pads_list.append(pad_c)
                if blocked_pads_list:
                    bp = tuple(blocked_pads_list)
                    ok_edge_access_blocks[(c, nc)] = bp
                    ok_edge_access_blocks[(nc, c)] = bp

    # Confirmed single_pad_bridge anchors
    single_pad_exempt: dict[int, set[str]] = {}
    net_extra_anchors: dict[str, list[int]] = {}
    for tie in netlist.net_ties:
        if tie.confirmed_by_user and tie.implementation == "single_pad_bridge" and tie.anchor_pad is not None:
            ap = tie.anchor_pad
            if gk.is_in_bounds(ap, board):
                ac = ap.y * cols + ap.x
                tset = set(tie.connected_nets)
                single_pad_exempt[ac] = tset
                fixed_pad_nets.setdefault(ac, set()).update(tset)
                for nid in tie.connected_nets:
                    net_extra_anchors.setdefault(nid, []).append(ac)

    # Star-ground preferred center hints
    star_centers: dict[str, int] = {}
    for gr in constraints.grounding_rules:
        if gr.confirmed_by_user and gr.topology == "star_ground" and gr.preferred_connection_points:
            pt = gr.preferred_connection_points[0]
            if gk.is_in_bounds(pt, board):
                sc = pt.y * cols + pt.x
                for gn in gr.ground_nets:
                    star_centers[gn] = sc

    top_blocking_rects = _build_top_blocking_rects(board, netlist, footprints, placements)
    top_edge_ok = _precompute_top_edge_mask(board, top_blocking_rects)
    top_cell_blocked: list[bool] = [False] * n_cells
    if top_blocking_rects:
        _top_rb = [(r.x_min - 1e-6, r.x_max + 1e-6, r.y_min - 1e-6, r.y_max + 1e-6) for r in top_blocking_rects]
        for c in range(n_cells):
            pm = gk.grid_to_mm(GridPoint(x=cell_x[c], y=cell_y[c]), board)
            px_m, py_m = pm.x_mm, pm.y_mm
            for rx0, rx1, ry0, ry1 in _top_rb:
                if rx0 <= px_m <= rx1 and ry0 <= py_m <= ry1:
                    top_cell_blocked[c] = True
                    break

    # Build terminal groups for each routable net
    # Note: pins in an internal_shorted_pin_groups equivalence class are already internally connected!
    routable_nets: list[NetDef] = []
    net_terminal_groups: dict[str, list[list[int]]] = {}
    unrouted_initial: list[UnroutedNet] = []

    for net in netlist.nets:
        if net.net_status == "single_pin_floating":
            continue
        raw_cells: list[int] = []
        missing = False
        for node in net.nodes:
            pl = pl_by_refdes.get(node.refdes)
            if pl is None or node.logical_pin not in pl.pin_grid_map:
                missing = True
                break
            pt = pl.pin_grid_map[node.logical_pin]
            if not gk.is_in_bounds(pt, board):
                missing = True
                break
            c = pt.y * cols + pt.x
            if c not in raw_cells:
                raw_cells.append(c)
        for ac in net_extra_anchors.get(net.net_id, ()):
            if ac not in raw_cells:
                raw_cells.append(ac)

        if missing:
            unrouted_initial.append(
                UnroutedNet(net_id=net.net_id, disconnected_components=[], reason="Unplaced or out-of-bounds pin")
            )
            continue
        if len(raw_cells) <= 1:
            continue

        # Merge terminals that belong to the same internal shorted pin group
        groups: list[list[int]] = [[c] for c in raw_cells]
        for eq_nid, eq_cells in internal_equiv_groups:
            if eq_nid != net.net_id:
                continue
            eq_set = set(eq_cells)
            hit_indices = [gi for gi, g in enumerate(groups) if any(c in eq_set for c in g)]
            if hit_indices:
                merged: list[int] = list(eq_cells)
                for gi in reversed(hit_indices):
                    for c in groups.pop(gi):
                        if c not in merged:
                            merged.append(c)
                groups.append(merged)
        if len(groups) <= 1:
            continue
        routable_nets.append(net)
        net_terminal_groups[net.net_id] = groups

    # Order nets: constrained/short sensitive nets & multi-pin nets in clean negotiation order
    def _net_order_key(n: NetDef) -> tuple[int, int, int]:
        rule = net_rules.get(n.net_id)
        constrained = 0 if (rule and (rule.max_length_grids or rule.forbid_top_jumper or rule.forbid_bottom_ok_wire)) else 1
        cls_pri = {
            "analog_sensitive": 0,
            "high_freq": 1,
            "signal": 2,
            "digital": 2,
            "power": 3,
            "ground": 4,
        }.get(n.net_class, 2)
        return (constrained, cls_pri, len(net_terminal_groups[n.net_id]))

    routable_nets.sort(key=_net_order_key)

    # PathFinder occupancy & history tables
    pad_users: list[dict[str, int]] = [{} for _ in range(n_cells)]  # cell -> {net_id: seg_ref_count}
    hole_via_users: list[dict[str, int]] = [{} for _ in range(n_cells)]  # empty hole -> {net_id: jumper_endpoint_count}
    top_cell_users: list[int] = [0] * n_cells  # total top jumper segments touching cell
    top_cell_owners: list[dict[str, int]] = [{} for _ in range(n_cells)]  # cell -> {net_id: top_seg_count}
    ok_cell_users: list[int] = [0] * n_cells  # total bottom OK wire segments touching cell
    extra_att_count: list[int] = [0] * n_cells  # non-pin wire attachments at pad

    hist_pad = [0.0] * n_cells
    hist_bridge = [0.0] * n_cells
    hist_hole = [0.0] * n_cells
    hist_top = [0.0] * n_cells

    # Reusable generation-stamped flat A* scratch buffers (zero per-call allocation)
    _n_states = 2 * n_cells
    _astar_gen = 0
    _astar_seen = [0] * _n_states
    _astar_g = [0.0] * _n_states
    _astar_par = [-1] * _n_states
    _astar_pdir = [-1] * _n_states

    # Per-phase deadline budgeting so Phase 4 / 4.5 are never starved
    _start_time = time.monotonic()
    if deadline is not None:
        _total_budget = max(0.05, deadline - _start_time)
        phase1_bridge_deadline: float | None = _start_time + 0.48 * _total_budget
        phase1_hard_deadline: float | None = _start_time + 0.68 * _total_budget
        phase3_deadline: float | None = _start_time + 0.84 * _total_budget
    else:
        phase1_bridge_deadline = None
        phase1_hard_deadline = None
        phase3_deadline = None

    plans: dict[str, _NetRoutePlan] = {n.net_id: _NetRoutePlan(net_id=n.net_id) for n in routable_nets}
    net_order_index: dict[str, int] = {n.net_id: idx for idx, n in enumerate(routable_nets)}

    def _can_pad_ever_host(cell: int, nid: str) -> bool:
        if cell in blocked_nc_pads:
            return False
        fnets = fixed_pad_nets.get(cell)
        if not fnets:
            return True
        if fnets == {nid}:
            return True
        exempt = single_pad_exempt.get(cell)
        if exempt is not None and nid in exempt and fnets.issubset(exempt):
            return True
        return False

    # Precompute static pad legality per net for O(1) A* speed
    static_pad_ok: dict[str, bytearray] = {}
    for n in routable_nets:
        nid = n.net_id
        arr = bytearray(n_cells)
        for c in range(n_cells):
            if c in blocked_nc_pads:
                continue
            fnets = fixed_pad_nets.get(c)
            if not fnets or fnets == {nid}:
                arr[c] = 1
            else:
                exempt = single_pad_exempt.get(c)
                if exempt is not None and nid in exempt and fnets.issubset(exempt):
                    arr[c] = 1
        static_pad_ok[nid] = arr

    def _apply_plan(plan: _NetRoutePlan, delta: int) -> None:
        nid = plan.net_id
        for seg in plan.segments:
            if seg.layer == 0:
                for c in seg.cells:
                    d = pad_users[c]
                    nv = d.get(nid, 0) + delta
                    if nv <= 0:
                        d.pop(nid, None)
                    else:
                        d[nid] = nv
                for end_c in (seg.cells[0], seg.cells[-1]):
                    extra_att_count[end_c] += delta
            else:
                for c in seg.cells:
                    top_cell_users[c] += delta
                    td = top_cell_owners[c]
                    tnv = td.get(nid, 0) + delta
                    if tnv <= 0:
                        td.pop(nid, None)
                    else:
                        td[nid] = tnv
                for end_c in (seg.cells[0], seg.cells[-1]):
                    d = hole_via_users[end_c]
                    nv = d.get(nid, 0) + delta
                    if nv <= 0:
                        d.pop(nid, None)
                    else:
                        d[nid] = nv
                    extra_att_count[end_c] += delta
        for ok_path in plan.ok_wires:
            for c in ok_path:
                ok_cell_users[c] += delta
            extra_att_count[ok_path[0]] += delta
            extra_att_count[ok_path[-1]] += delta

    def _pad_has_foreign_usage(cell: int, nid: str) -> int:
        users = pad_users[cell]
        if not users:
            return 0
        exempt = single_pad_exempt.get(cell)
        cnt = 0
        for u_nid in users:
            if u_nid == nid:
                continue
            if exempt is not None and nid in exempt and u_nid in exempt:
                continue
            cnt += 1
        return cnt

    def _cell_bridge_risk_count(cell: int, nid: str) -> int:
        """Count distinct DRC-aligned routing_solder_bridge_risk neighbors for bare cell `cell` on `nid`."""
        exempt_here = single_pad_exempt.get(cell)
        sc_nb = same_comp_nb[cell]
        risk = 0
        for nc in cell_neighbors[cell]:
            if sc_nb and nc in sc_nb:
                continue
            fnets = pin_nets_at[nc]
            unets = pad_users[nc]
            if not fnets and not unets:
                continue
            exempt_nb = single_pad_exempt.get(nc)
            if not unets:
                for other in fnets:
                    if other == nid:
                        continue
                    if (exempt_here and nid in exempt_here and other in exempt_here) or (
                        exempt_nb and nid in exempt_nb and other in exempt_nb
                    ):
                        continue
                    risk += 1
            elif not fnets:
                for other in unets:
                    if other == nid:
                        continue
                    if (exempt_here and nid in exempt_here and other in exempt_here) or (
                        exempt_nb and nid in exempt_nb and other in exempt_nb
                    ):
                        continue
                    risk += 1
            else:
                seen_other: set[str] = set()
                for other in fnets:
                    if other != nid:
                        seen_other.add(other)
                for other in unets:
                    if other != nid:
                        seen_other.add(other)
                for other in seen_other:
                    if (exempt_here and nid in exempt_here and other in exempt_here) or (
                        exempt_nb and nid in exempt_nb and other in exempt_nb
                    ):
                        continue
                    risk += 1
        return risk

    def _adjacent_bridge_penalty(cell: int, nid: str, base_pen: float) -> float:
        if base_pen <= 0.0:
            return 0.0
        return base_pen * _cell_bridge_risk_count(cell, nid)

    def _net_bridge_risk_pairs(nid: str, plan: _NetRoutePlan) -> int:
        """Exact count of DRC routing_solder_bridge_risk pairs touching `plan`'s Layer 0 bare cells."""
        bare_cells: set[int] = set()
        for s in plan.segments:
            if s.layer == 0:
                bare_cells.update(s.cells)
        if not bare_cells:
            return 0
        pairs: set[tuple[str, int, int]] = set()
        for c in bare_cells:
            exempt_here = single_pad_exempt.get(c)
            sc_nb = same_comp_nb[c]
            for nc in cell_neighbors[c]:
                if sc_nb and nc in sc_nb:
                    continue
                fnets = pin_nets_at[nc]
                unets = pad_users[nc]
                if not fnets and not unets:
                    continue
                exempt_nb = single_pad_exempt.get(nc)
                lo, hi = (c, nc) if c < nc else (nc, c)
                for other in fnets:
                    if other == nid:
                        continue
                    if (exempt_here and nid in exempt_here and other in exempt_here) or (
                        exempt_nb and nid in exempt_nb and other in exempt_nb
                    ):
                        continue
                    pairs.add((other, lo, hi))
                for other in unets:
                    if other == nid:
                        continue
                    if (exempt_here and nid in exempt_here and other in exempt_here) or (
                        exempt_nb and nid in exempt_nb and other in exempt_nb
                    ):
                        continue
                    pairs.add((other, lo, hi))
        return len(pairs)

    # Prioritize bottom bare silver-plated copper wires (Layer 0) strongly over top plastic-insulated
    # jumpers (Layer 1), while keeping solder-bridge risk strictly above a clean planar top jumper.
    top_base_via = 7.0 if strategy_profile == "easy_solder" else 5.8
    top_step_cost = 1.48
    adj_risk_weight = 20.0 if strategy_profile == "easy_solder" else 15.0
    crit_att_penalty = 8.0 if strategy_profile == "easy_solder" else 5.5

    def _att_penalty(resulting_att: int, pres_fac_val: float) -> float:
        pen = 0.0
        if resulting_att >= crit_att:
            pen += crit_att_penalty
        if resulting_att > max_att:
            pen += pres_fac_val * 4.0 * (resulting_att - max_att)
        return pen

    def _astar_2layer_connect(
        nid: str,
        tree_layer0: set[int],
        bare_cells_in_tree: set[int],
        target_grp: Sequence[int],
        allow_top: bool,
        pres_fac: float,
        local_via_holes: set[int],
        local_att: Mapping[int, int],
        local_top_cells: set[int],
        risk_cache: list[int],
        *,
        strict: bool,
        hard_zero_bridge_risk: bool,
        adj_w: float,
        use_bridge_hist: bool = False,
        h_weight: float = 1.0,
        local_bare_ends: Mapping[int, int] | None = None,
        top_via_cost: float | None = None,
        prefer_clean_top_jumper: bool = False,
    ) -> list[_NetSegmentPlan] | None:
        nonlocal _astar_gen
        _astar_gen += 1
        gen = _astar_gen
        seen = _astar_seen
        g_arr = _astar_g
        par_arr = _astar_par
        pdir_arr = _astar_pdir

        pad_ok = static_pad_ok[nid]
        target_set0 = set(target_grp)
        single_tgt = len(target_grp) == 1
        if single_tgt:
            tx0 = cell_x[target_grp[0]]
            ty0 = cell_y[target_grp[0]]
            t_coords: list[tuple[int, int]] = []
        else:
            tx0 = ty0 = 0
            t_coords = [(cell_x[c], cell_y[c]) for c in target_grp]

        def _get_risk(c: int) -> int:
            v = risk_cache[c]
            if v == -1:
                v = _cell_bridge_risk_count(c, nid)
                risk_cache[c] = v
            return v

        def _top_seg_stats(st: int) -> tuple[int, int]:
            """Trace current contiguous Layer 1 top-jumper segment along par_arr.

            Returns (top_bends, cur_arm_len): number of 90-deg bends already taken on
            the current top segment, and grid length of the most recent straight arm.
            """
            d0 = pdir_arr[st]
            if d0 < 0 or d0 >= 4:
                return 0, 0
            bends = 0
            cur_arm = 0
            counting_cur_arm = True
            prev_d = d0
            cur_s = st
            while cur_s >= n_cells:
                cd = pdir_arr[cur_s]
                if cd < 0 or cd >= 4:
                    break
                if cd == prev_d:
                    if counting_cur_arm:
                        cur_arm += 1
                else:
                    bends += 1
                    counting_cur_arm = False
                    prev_d = cd
                cur_s = par_arr[cur_s]
            return bends, cur_arm

        pq: list[tuple[float, int]] = []
        heappush = heapq.heappush
        heappop = heapq.heappop

        for tc in sorted(tree_layer0):
            if not pad_ok[tc]:
                continue
            if tc in target_set0:
                seen[tc] = gen
                g_arr[tc] = 0.0
                par_arr[tc] = -1
                pdir_arr[tc] = -1
                heappush(pq, (0.0, tc))
                continue
            can_merge_src = (
                local_bare_ends is not None
                and local_bare_ends.get(tc, 0) == 1
                and local_att.get(tc, 0) == 1
                and extra_att_count[tc] == 0
                and tc not in single_pad_exempt
            )
            src_att = (
                base_pin_att[tc]
                if can_merge_src
                else (base_pin_att[tc] + extra_att_count[tc] + local_att.get(tc, 0) + 1)
            )
            if strict and src_att > max_att:
                continue
            src_risk_pen = 0.0
            if tc not in bare_cells_in_tree:
                src_risk = _get_risk(tc)
                if hard_zero_bridge_risk and src_risk > 0:
                    continue
                src_risk_pen = adj_w * src_risk + (hist_bridge[tc] if use_bridge_hist else 0.0)
            src_pen = _att_penalty(src_att, pres_fac) + src_risk_pen
            seen[tc] = gen
            g_arr[tc] = src_pen
            par_arr[tc] = -1
            pdir_arr[tc] = -1
            h_val = (
                abs(cell_x[tc] - tx0) + abs(cell_y[tc] - ty0)
                if single_tgt
                else min(abs(cell_x[tc] - tx) + abs(cell_y[tc] - ty) for tx, ty in t_coords)
            )
            heappush(pq, (src_pen + h_weight * h_val, tc))

        goal_state: int | None = None
        while pq:
            f_cur, state = heappop(pq)
            cur_g = g_arr[state]
            lyr = 0 if state < n_cells else 1
            cell = state if lyr == 0 else (state - n_cells)
            h_cur = (
                abs(cell_x[cell] - tx0) + abs(cell_y[cell] - ty0)
                if single_tgt
                else min(abs(cell_x[cell] - tx) + abs(cell_y[cell] - ty) for tx, ty in t_coords)
            )
            if f_cur > cur_g + h_weight * h_cur + 1e-7:
                continue

            if lyr == 0 and cell in target_set0:
                goal_state = state
                break

            pdir = pdir_arr[state]

            if lyr == 0:
                # 1. Step along bottom_bare (Layer 0 -> Layer 0)
                for d_idx, nc in cell_dir_neighbors[cell]:
                    if not pad_ok[nc]:
                        continue
                    if nc in tree_layer0 and nc not in target_set0:
                        continue
                    foreign = _pad_has_foreign_usage(nc, nid)
                    if strict and foreign > 0:
                        continue
                    att_soft = 0.0
                    if nc in target_set0:
                        can_merge_tgt = (
                            local_bare_ends is not None
                            and local_bare_ends.get(nc, 0) == 1
                            and local_att.get(nc, 0) == 1
                            and extra_att_count[nc] == 0
                            and nc not in single_pad_exempt
                        )
                        tot_att = (
                            base_pin_att[nc]
                            if can_merge_tgt
                            else (base_pin_att[nc] + extra_att_count[nc] + local_att.get(nc, 0) + 1)
                        )
                        if strict and tot_att > max_att:
                            continue
                        att_soft = _att_penalty(tot_att, pres_fac)

                    nc_risk = _get_risk(nc)
                    if hard_zero_bridge_risk and nc_risk > 0:
                        continue
                    adj_pen = adj_w * nc_risk + (hist_bridge[nc] if use_bridge_hist else 0.0)
                    # General pin-escape courtesy cost: avoid choking escape pads of constrained foreign pins
                    choke_pen = 0.0
                    ch_items = escape_choke_at[nc]
                    if ch_items:
                        for ch_nid, ch_w in ch_items:
                            if ch_nid != nid:
                                choke_pen += ch_w

                    pres = 1.0 + pres_fac * foreign
                    bend_pen = 0.22 if (pdir != -1 and pdir != d_idx and pdir < 4) else 0.0
                    step_c = (1.0 + hist_pad[nc]) * pres + bend_pen + adj_pen + choke_pen + att_soft
                    ng = cur_g + step_c
                    if seen[nc] != gen or ng + 1e-9 < g_arr[nc]:
                        seen[nc] = gen
                        g_arr[nc] = ng
                        par_arr[nc] = state
                        pdir_arr[nc] = d_idx
                        h_nc = (
                            abs(cell_x[nc] - tx0) + abs(cell_y[nc] - ty0)
                            if single_tgt
                            else min(abs(cell_x[nc] - tx) + abs(cell_y[nc] - ty) for tx, ty in t_coords)
                        )
                        heappush(pq, (ng + h_weight * h_nc, nc))

                # 2. Via transition UP to top_jumper (Layer 0 -> Layer 1) at empty unblocked hole `cell`
                if (
                    allow_top
                    and not top_cell_blocked[cell]
                    and cell not in pin_holes
                    and cell not in keepout_cells
                    and cell not in local_via_holes
                ):
                    hole_occ_cnt = sum(hole_via_users[cell].values()) if hole_via_users[cell] else 0
                    added_att = 1 + (1 if (par_arr[state] != -1 and par_arr[state] < n_cells) else 0)
                    tot_att = base_pin_att[cell] + extra_att_count[cell] + local_att.get(cell, 0) + added_att
                    top_occ = top_cell_users[cell] + (1 if cell in local_top_cells else 0)
                    if not (strict and (hole_occ_cnt > 0 or tot_att > max_att or top_occ >= max_top_stack)):
                        over_hole = max(0, hole_occ_cnt) + (1 if tot_att > max_att else 0)
                        over_top = max(0, top_occ + 1 - max_top_stack)
                        pres_v = 1.0 + pres_fac * (over_hole + over_top)
                        via_base = top_via_cost if top_via_cost is not None else top_base_via
                        via_c = (via_base + hist_hole[cell] + hist_top[cell]) * pres_v + (
                            crit_att_penalty if tot_att >= crit_att else 0.0
                        )
                        st_up = n_cells + cell
                        ng = cur_g + via_c
                        if seen[st_up] != gen or ng + 1e-9 < g_arr[st_up]:
                            seen[st_up] = gen
                            g_arr[st_up] = ng
                            par_arr[st_up] = state
                            pdir_arr[st_up] = 4
                            heappush(pq, (ng + h_weight * h_cur, st_up))
            else:
                # Layer 1 (top_jumper)
                top_bends = 0
                cur_arm_len = 0
                if pdir != -1 and pdir < 4:
                    top_bends, cur_arm_len = _top_seg_stats(state)
                edge_flags = top_edge_ok[cell]
                for d_idx, nc in cell_dir_neighbors[cell]:
                    if not edge_flags[d_idx]:
                        continue
                    top_occ = top_cell_users[nc] + (1 if nc in local_top_cells else 0)
                    if strict and top_occ >= max_top_stack:
                        continue
                    over_top = max(0, top_occ + 1 - max_top_stack)
                    pres_t = 1.0 + pres_fac * over_top
                    if pdir != -1 and pdir < 4 and pdir != d_idx:
                        if prefer_clean_top_jumper:
                            bend_pen = 2.4 + (4.8 * top_bends if top_bends >= 1 else 0.0)
                            if cur_arm_len <= 1:
                                bend_pen += 3.5
                        else:
                            bend_pen = 0.65 + (1.1 * top_bends if top_bends >= 1 else 0.0)
                            if cur_arm_len <= 1:
                                bend_pen += 0.8
                    else:
                        bend_pen = 0.0
                    step_c = (top_step_cost + hist_top[nc]) * pres_t + bend_pen
                    st_next = n_cells + nc
                    ng = cur_g + step_c
                    if seen[st_next] != gen or ng + 1e-9 < g_arr[st_next]:
                        seen[st_next] = gen
                        g_arr[st_next] = ng
                        par_arr[st_next] = state
                        pdir_arr[st_next] = d_idx
                        h_nc = (
                            abs(cell_x[nc] - tx0) + abs(cell_y[nc] - ty0)
                            if single_tgt
                            else min(abs(cell_x[nc] - tx) + abs(cell_y[nc] - ty) for tx, ty in t_coords)
                        )
                        heappush(pq, (ng + h_weight * h_nc, st_next))

                # Via transition DOWN to bottom_bare (Layer 1 -> Layer 0) at empty unblocked hole `cell`
                if (
                    par_arr[state] >= n_cells
                    and pad_ok[cell]
                    and not top_cell_blocked[cell]
                    and cell not in pin_holes
                    and cell not in keepout_cells
                    and cell not in local_via_holes
                ):
                    foreign = _pad_has_foreign_usage(cell, nid)
                    hole_occ_cnt = sum(hole_via_users[cell].values()) if hole_via_users[cell] else 0
                    added_att = 1 if cell in target_set0 else 2
                    tot_att = base_pin_att[cell] + extra_att_count[cell] + local_att.get(cell, 0) + added_att
                    down_risk = 0 if cell in target_set0 else _get_risk(cell)
                    if hard_zero_bridge_risk and down_risk > 0:
                        continue
                    if not (strict and (foreign > 0 or hole_occ_cnt > 0 or tot_att > max_att)):
                        over = foreign + hole_occ_cnt + (1 if tot_att > max_att else 0)
                        pres_d = 1.0 + pres_fac * over
                        short_land_pen = (
                            (3.0 if prefer_clean_top_jumper else 0.6)
                            if (top_bends >= 1 and cur_arm_len <= 1)
                            else 0.0
                        )
                        down_c = (
                            (1.2 + hist_hole[cell] + hist_pad[cell]) * pres_d
                            + adj_w * down_risk
                            + (hist_bridge[cell] if (use_bridge_hist and cell not in target_set0) else 0.0)
                            + (crit_att_penalty if tot_att >= crit_att else 0.0)
                            + short_land_pen
                        )
                        ng = cur_g + down_c
                        if seen[cell] != gen or ng + 1e-9 < g_arr[cell]:
                            seen[cell] = gen
                            g_arr[cell] = ng
                            par_arr[cell] = state
                            pdir_arr[cell] = 5
                            heappush(pq, (ng + h_weight * h_cur, cell))

        if goal_state is None:
            return None

        rev_states: list[int] = [goal_state]
        cur_s = par_arr[goal_state]
        while cur_s != -1:
            rev_states.append(cur_s)
            cur_s = par_arr[cur_s]
        rev_states.reverse()
        return _split_2layer_path(rev_states, n_cells)

    def _route_single_net_2layer(
        net: NetDef,
        pres_fac: float,
        *,
        strict: bool,
        hard_zero_bridge_risk: bool = False,
        adj_risk_override: float | None = None,
        use_bridge_hist: bool = False,
        top_via_override: float | None = None,
        prefer_clean_top_jumper: bool = False,
    ) -> _NetRoutePlan:
        nid = net.net_id
        rule = net_rules.get(nid)
        allow_top = not (rule and rule.forbid_top_jumper)
        max_len_budget = rule.max_length_grids if (rule and rule.max_length_grids) else None
        pad_ok = static_pad_ok[nid]
        adj_w = adj_risk_override if adj_risk_override is not None else adj_risk_weight
        risk_cache = [-1] * n_cells
        h_w = 1.0 if n_cells <= 350 else (1.05 if hard_zero_bridge_risk else 1.25)

        def _get_r(c: int) -> int:
            v = risk_cache[c]
            if v == -1:
                v = _cell_bridge_risk_count(c, nid)
                risk_cache[c] = v
            return v

        raw_groups = [list(g) for g in net_terminal_groups[nid]]
        # Fast-reject impossible zero-bridge-risk 2-layer nets before running any A*
        if hard_zero_bridge_risk:
            for g in raw_groups:
                can_touch = False
                for c in g:
                    if not pad_ok[c] or _get_r(c) > 0:
                        continue
                    for nc in cell_neighbors[c]:
                        if pad_ok[nc] and _pad_has_foreign_usage(nc, nid) == 0 and _get_r(nc) == 0:
                            can_touch = True
                            break
                    if can_touch:
                        break
                if not can_touch:
                    return _NetRoutePlan(
                        net_id=nid,
                        segments=[],
                        connected=False,
                        disconnected_groups=[list(gr) for gr in raw_groups],
                    )

        sc_hint = star_centers.get(nid)
        if sc_hint is not None and pad_ok[sc_hint] and all(sc_hint not in g for g in raw_groups):
            if not hard_zero_bridge_risk or _get_r(sc_hint) == 0:
                raw_groups.insert(0, [sc_hint])

        remaining = raw_groups[1:]
        tree_layer0: set[int] = set(raw_groups[0])
        bare_cells_in_tree: set[int] = set()
        chosen_segments: list[_NetSegmentPlan] = []
        used_len = 0

        local_via_holes: set[int] = set()
        local_att: dict[int, int] = {}
        local_bare_ends: dict[int, int] = {}
        local_top_cells: set[int] = set()

        while remaining:
            best_gi = 0
            best_md = 10**9
            for gi, grp in enumerate(remaining):
                for gc in grp:
                    gx, gy = cell_x[gc], cell_y[gc]
                    for tc in tree_layer0:
                        d = abs(gx - cell_x[tc]) + abs(gy - cell_y[tc])
                        if d < best_md:
                            best_md = d
                            best_gi = gi
            target_grp = remaining.pop(best_gi)

            new_segs = _astar_2layer_connect(
                nid,
                tree_layer0,
                bare_cells_in_tree,
                target_grp,
                allow_top,
                pres_fac,
                local_via_holes,
                local_att,
                local_top_cells,
                risk_cache,
                strict=strict,
                hard_zero_bridge_risk=hard_zero_bridge_risk,
                adj_w=adj_w,
                use_bridge_hist=use_bridge_hist,
                h_weight=h_w,
                local_bare_ends=local_bare_ends,
                top_via_cost=top_via_override,
                prefer_clean_top_jumper=prefer_clean_top_jumper,
            )
            if new_segs is None:
                disc = [list(target_grp), *[list(g) for g in remaining]]
                return _NetRoutePlan(
                    net_id=nid,
                    segments=chosen_segments,
                    connected=False,
                    disconnected_groups=[list(tree_layer0), *disc],
                )

            added_len = sum(len(s.cells) - 1 for s in new_segs)
            if strict and max_len_budget is not None and used_len + added_len > max_len_budget:
                disc = [list(target_grp), *[list(g) for g in remaining]]
                return _NetRoutePlan(
                    net_id=nid,
                    segments=chosen_segments,
                    connected=False,
                    disconnected_groups=[list(tree_layer0), *disc],
                )

            used_len += added_len
            for s in new_segs:
                chosen_segments.append(s)
                if s.layer == 0:
                    tree_layer0.update(s.cells)
                    bare_cells_in_tree.update(s.cells)
                    local_att[s.cells[0]] = local_att.get(s.cells[0], 0) + 1
                    local_att[s.cells[-1]] = local_att.get(s.cells[-1], 0) + 1
                    local_bare_ends[s.cells[0]] = local_bare_ends.get(s.cells[0], 0) + 1
                    local_bare_ends[s.cells[-1]] = local_bare_ends.get(s.cells[-1], 0) + 1
                else:
                    tree_layer0.add(s.cells[0])
                    tree_layer0.add(s.cells[-1])
                    local_top_cells.update(s.cells)
                    local_via_holes.add(s.cells[0])
                    local_via_holes.add(s.cells[-1])
                    local_att[s.cells[0]] = local_att.get(s.cells[0], 0) + 1
                    local_att[s.cells[-1]] = local_att.get(s.cells[-1], 0) + 1

            tree_layer0.update(target_grp)

        return _NetRoutePlan(net_id=nid, segments=chosen_segments, connected=True)

    # === Phase 1: PathFinder Negotiated-Congestion + Bridge-Risk Negotiation ===
    pres_fac = 1.4
    max_bridge_neg_it = min(5, max(2, max_negotiation_iters - 1))
    for it in range(max_negotiation_iters):
        if phase1_hard_deadline is not None and time.monotonic() >= phase1_hard_deadline:
            break

        if it == 0:
            for net in routable_nets:
                if phase1_hard_deadline is not None and time.monotonic() >= phase1_hard_deadline:
                    break
                plan = _route_single_net_2layer(net, pres_fac, strict=False, use_bridge_hist=False)
                plans[net.net_id] = plan
                _apply_plan(plan, +1)
        else:
            hard_conflicted_nids: set[str] = set()
            for c in range(n_cells):
                users = pad_users[c]
                if len(users) > 1:
                    exempt = single_pad_exempt.get(c)
                    if exempt is None or not set(users).issubset(exempt):
                        hard_conflicted_nids.update(users)
                        hist_pad[c] += 1.2
                v_users = hole_via_users[c]
                if v_users and sum(v_users.values()) > 1:
                    hard_conflicted_nids.update(v_users)
                    hist_hole[c] += 1.8
                if base_pin_att[c] + extra_att_count[c] > max_att:
                    hard_conflicted_nids.update(users)
                    hard_conflicted_nids.update(v_users)
                    hist_pad[c] += 1.5
                    hist_hole[c] += 1.5
                if top_cell_users[c] > max_top_stack:
                    hist_top[c] += 1.8
                    hard_conflicted_nids.update(top_cell_owners[c])

            for net in routable_nets:
                if not plans[net.net_id].connected:
                    hard_conflicted_nids.add(net.net_id)

            bridge_conflicted_nids: set[str] = set()
            if it <= max_bridge_neg_it and (phase1_bridge_deadline is None or time.monotonic() < phase1_bridge_deadline):
                for c in range(n_cells):
                    users = pad_users[c]
                    if not users:
                        continue
                    cell_hit = False
                    for u_nid in users:
                        if _cell_bridge_risk_count(c, u_nid) > 0:
                            bridge_conflicted_nids.add(u_nid)
                            cell_hit = True
                    if cell_hit:
                        hist_bridge[c] += 1.4

            conflicted_nids = hard_conflicted_nids | bridge_conflicted_nids
            if not conflicted_nids:
                break

            # Rip-up & reroute conflicted nets (skip bridge-only nets whose risk already cleared)
            for net in routable_nets:
                nid = net.net_id
                if nid not in conflicted_nids:
                    continue
                if phase1_hard_deadline is not None and time.monotonic() >= phase1_hard_deadline:
                    break
                if nid not in hard_conflicted_nids and _net_bridge_risk_pairs(nid, plans[nid]) == 0:
                    continue
                _apply_plan(plans[nid], -1)
                new_plan = _route_single_net_2layer(net, pres_fac, strict=False, use_bridge_hist=True)
                plans[nid] = new_plan
                _apply_plan(new_plan, +1)

            if hard_conflicted_nids:
                pres_fac = min(64.0, pres_fac * 1.65)
            continue

        pres_fac = min(64.0, pres_fac * 1.65)

    # === Phase 2: Strict Legalization + Exact Insulated Stack Check ===
    def _has_illegal_sharing(nid: str) -> bool:
        pl = plans[nid]
        if not pl.connected:
            return True
        rule = net_rules.get(nid)
        if rule and rule.max_length_grids is not None:
            tot_l = sum(len(s.cells) - 1 for s in pl.segments)
            if tot_l > rule.max_length_grids:
                return True
        for s in pl.segments:
            if s.layer == 0:
                for c in s.cells:
                    if _pad_has_foreign_usage(c, nid) > 0:
                        return True
                for ec in (s.cells[0], s.cells[-1]):
                    if base_pin_att[ec] + extra_att_count[ec] > max_att:
                        return True
            else:
                for c in s.cells:
                    if top_cell_users[c] > max_top_stack:
                        return True
                for ec in (s.cells[0], s.cells[-1]):
                    if sum(hole_via_users[ec].values()) > 1 or base_pin_att[ec] + extra_att_count[ec] > max_att:
                        return True
        return False

    for net in routable_nets:
        if _has_illegal_sharing(net.net_id):
            _apply_plan(plans[net.net_id], -1)
            strict_plan = _route_single_net_2layer(net, pres_fac, strict=True)
            plans[net.net_id] = strict_plan
            _apply_plan(strict_plan, +1)

    # Double-check exact interval-scan top jumper stacks via geometry_kernel
    def _check_top_stacks_exact(candidate_plan: _NetRoutePlan | None = None) -> set[str]:
        # Fast-path: if checking a newly applied candidate_plan whose top cells have no overlap with other jumpers, skip scan
        if candidate_plan is not None:
            has_shared_top = any(
                top_cell_users[c] > 1
                for s in candidate_plan.segments
                if s.layer == 1
                for c in s.cells
            )
            if not has_shared_top:
                return set()
        top_items: list[tuple[str, tuple[list[GridPoint], str, float]]] = []
        for nid, pl in plans.items():
            for s in pl.segments:
                if s.layer == 1:
                    wps = compress_grid_waypoints(s.cells, cols)
                    top_items.append((nid, (wps, nid, 1.0)))
        if len(top_items) < 2:
            return set()
        stacks = gk.find_insulated_wire_stacks([it[1] for it in top_items], board)
        bad_nids: set[str] = set()
        for _pt, idxs, tot_h in stacks:
            if len(idxs) > max_top_stack or tot_h > craft.max_top_wire_stack_height_mm + 1e-6:
                bad_nids.add(top_items[idxs[-1]][0])
        return bad_nids

    for _ in range(3):
        bad_top = _check_top_stacks_exact()
        if not bad_top:
            break
        for nid in sorted(bad_top):
            net_obj = next(n for n in routable_nets if n.net_id == nid)
            # Mark currently doubly-occupied top cells saturated and re-route strictly
            _apply_plan(plans[nid], -1)
            re_plan = _route_single_net_2layer(net_obj, pres_fac, strict=True)
            plans[nid] = re_plan
            _apply_plan(re_plan, +1)

    # === Phase 3: Pure 2-Layer Bridge-Risk Polish (0 OK wires, multi-pass) ===
    for polish_pass in range(2):
        if phase3_deadline is not None and time.monotonic() >= phase3_deadline:
            break
        risky_nets: list[tuple[int, int, NetDef]] = []
        for net in routable_nets:
            nid = net.net_id
            pl = plans[nid]
            if not pl.connected:
                continue
            r_cnt = _net_bridge_risk_pairs(nid, pl)
            if r_cnt > 0:
                risky_nets.append((r_cnt, net_order_index[nid], net))
        if not risky_nets:
            break
        # Polish highest-risk nets first (tie-break deterministically by net order)
        risky_nets.sort(key=lambda item: (-item[0], item[1]))
        any_improved = False

        for _r_init, _idx, net in risky_nets:
            if phase3_deadline is not None and time.monotonic() >= phase3_deadline:
                break
            nid = net.net_id
            pl = plans[nid]
            if not pl.connected:
                continue
            old_risk = _net_bridge_risk_pairs(nid, pl)
            if old_risk == 0:
                continue
            old_jp = sum(1 for s in pl.segments if s.layer == 1)

            _apply_plan(pl, -1)
            clean_pl = _route_single_net_2layer(net, pres_fac, strict=True, hard_zero_bridge_risk=True)
            accepted = False
            if clean_pl.connected:
                new_jp = sum(1 for s in clean_pl.segments if s.layer == 1)
                max_added_jp = max(2, min(4, old_risk))
                if new_jp <= old_jp + max_added_jp:
                    plans[nid] = clean_pl
                    _apply_plan(clean_pl, +1)
                    if not _check_top_stacks_exact(clean_pl):
                        accepted = True
                        any_improved = True
                    else:
                        _apply_plan(clean_pl, -1)
                        plans[nid] = pl

            if not accepted:
                _apply_plan(pl, +1)

        if not any_improved:
            break

    # === Phase 4: Controlled Bottom 30AWG OK-Wire Helper & Disconnected Fallback ===
    def _current_ok_tuples(exclude_nid: str | None = None, extra_ok: Sequence[tuple[list[int], str]] = ()) -> list[tuple[list[GridPoint], str, float]]:
        out: list[tuple[list[GridPoint], str, float]] = []
        for k_nid, k_pl in plans.items():
            if k_nid == exclude_nid:
                continue
            for ok_cells in k_pl.ok_wires:
                out.append((compress_grid_waypoints(ok_cells, cols), k_nid, 0.55))
        for ok_cells, e_nid in extra_ok:
            out.append((compress_grid_waypoints(ok_cells, cols), e_nid, 0.55))
        return out

    def _route_bottom_ok_between(
        nid: str,
        comp_a: Sequence[int],
        comp_b: Sequence[int],
        max_len: int | None,
        *,
        local_att_map: Mapping[int, int] | None = None,
        local_ok_cells: Mapping[int, int] | None = None,
        exclude_nid_from_stacks: str | None = None,
        extra_ok_for_stacks: Sequence[tuple[list[int], str]] = (),
    ) -> list[int] | None:
        def _cur_att(cell: int) -> int:
            return base_pin_att[cell] + extra_att_count[cell] + (local_att_map.get(cell, 0) if local_att_map else 0)

        def _cur_ok_occ(cell: int) -> int:
            return ok_cell_users[cell] + (local_ok_cells.get(cell, 0) if local_ok_cells else 0)

        srcs = [c for c in comp_a if _cur_att(c) < max_att]
        tgts = {c for c in comp_b if _cur_att(c) < max_att}
        if not srcs or not tgts:
            return None
        srcs.sort()
        t_xy = [(c % cols, c // cols) for c in sorted(tgts)]
        src_set = set(srcs)

        def _h_ok(c: int) -> float:
            cx, cy = c % cols, c // cols
            return float(min(abs(cx - tx) + abs(cy - ty) for tx, ty in t_xy))

        INF = 1e18
        g_ok: dict[int, float] = {}
        par_ok: dict[int, int] = {}
        pdir_ok: dict[int, int] = {}
        pq_ok: list[tuple[float, int]] = []
        ok_crit_pen = crit_att_penalty * 1.8
        for sc in srcs:
            att_pen = ok_crit_pen if (_cur_att(sc) + 1 >= crit_att) else 0.0
            g_ok[sc] = att_pen
            heapq.heappush(pq_ok, (att_pen + _h_ok(sc), sc))

        goal_c: int | None = None
        while pq_ok:
            f_v, cur = heapq.heappop(pq_ok)
            cg = g_ok.get(cur, INF)
            if f_v > cg + _h_ok(cur) + 1e-7:
                continue
            if cur in tgts:
                goal_c = cur
                break
            pd = pdir_ok.get(cur, -1)
            for d_idx, nc in cell_dir_neighbors[cur]:
                if _cur_ok_occ(nc) >= max_ok_stack:
                    continue
                bend = 0.35 if (pd != -1 and pd != d_idx) else 0.0
                pin_pen = 0.4 if nc in pin_holes else 0.0
                access_pen = 0.0
                if ok_edge_access_blocks:
                    blk_pads = ok_edge_access_blocks.get((cur, nc))
                    if blk_pads:
                        for bp in blk_pads:
                            if bp not in src_set and bp not in tgts:
                                access_pen += 15.0
                tgt_att_pen = ok_crit_pen if (nc in tgts and _cur_att(nc) + 1 >= crit_att) else 0.0
                ng = cg + 1.0 + bend + pin_pen + access_pen + tgt_att_pen
                if ng + 1e-9 < g_ok.get(nc, INF):
                    g_ok[nc] = ng
                    par_ok[nc] = cur
                    pdir_ok[nc] = d_idx
                    heapq.heappush(pq_ok, (ng + _h_ok(nc), nc))

        if goal_c is None:
            return None
        path: list[int] = [goal_c]
        cc = goal_c
        while cc in par_ok:
            cc = par_ok[cc]
            path.append(cc)
        path.reverse()
        if max_len is not None and (len(path) - 1) > max_len:
            return None
        # Fast-path: if no cell along `path` overlaps any existing OK wire, exact stack check cannot fail
        if any(_cur_ok_occ(c) > 0 for c in path):
            wps = compress_grid_waypoints(path, cols)
            trial = [*_current_ok_tuples(exclude_nid=exclude_nid_from_stacks, extra_ok=extra_ok_for_stacks), (wps, nid, 0.55)]
            if len(trial) >= 2:
                for _pt, idxs, tot_h in gk.find_insulated_wire_stacks(trial, board):
                    if len(idxs) > craft.max_stacked_insulated_wires or tot_h > craft.max_bottom_wire_stack_height_mm + 1e-6:
                        return None
        return path

    def _route_net_zero_risk_hybrid(net: NetDef, pres_fac_val: float) -> _NetRoutePlan | None:
        """Build a maximal zero-bridge-risk 2-layer forest and bridge only trapped terminals via OK wires."""
        nid = net.net_id
        rule = net_rules.get(nid)
        allow_top = not (rule and rule.forbid_top_jumper)
        allow_ok = craft.allow_bottom_insulated_wire and not (rule and rule.forbid_bottom_ok_wire)
        max_len_budget = rule.max_length_grids if (rule and rule.max_length_grids) else None
        risk_cache = [-1] * n_cells

        def _get_r(c: int) -> int:
            v = risk_cache[c]
            if v == -1:
                v = _cell_bridge_risk_count(c, nid)
                risk_cache[c] = v
            return v

        raw_groups = [set(g) for g in net_terminal_groups[nid]]
        pad_ok = static_pad_ok[nid]
        clean_comps: list[set[int]] = []
        trapped_comps: list[set[int]] = []
        for g in raw_groups:
            can_exit = False
            for c in g:
                if not pad_ok[c] or _get_r(c) > 0:
                    continue
                for nc in cell_neighbors[c]:
                    if pad_ok[nc] and _pad_has_foreign_usage(nc, nid) == 0 and _get_r(nc) == 0:
                        can_exit = True
                        break
                if can_exit:
                    break
            if can_exit:
                clean_comps.append(g)
            else:
                trapped_comps.append(g)

        chosen_segments: list[_NetSegmentPlan] = []
        bare_cells_in_net: set[int] = set()
        local_via_holes: set[int] = set()
        local_att: dict[int, int] = {}
        local_bare_ends: dict[int, int] = {}
        local_top_cells: set[int] = set()
        used_len = 0

        # Greedily grow zero-bridge-risk 2-layer trees among clean terminal groups
        # (never retry a component that already proved unreachable from the same tree)
        built_trees: list[set[int]] = []
        unmerged: list[tuple[int, set[int]]] = list(enumerate(clean_comps))
        while unmerged:
            _root_id, tree0 = unmerged.pop(0)
            failed_ids: set[int] = set()
            progress = True
            while progress and unmerged:
                progress = False
                scored_idxs: list[tuple[int, int]] = []
                for gi, (cid, grp) in enumerate(unmerged):
                    if cid in failed_ids:
                        continue
                    best_d = min(
                        abs(cell_x[gc] - cell_x[tc]) + abs(cell_y[gc] - cell_y[tc])
                        for gc in grp
                        for tc in tree0
                    )
                    scored_idxs.append((best_d, gi))
                scored_idxs.sort()
                for _d, gi in scored_idxs:
                    cid, grp = unmerged[gi]
                    target_grp = sorted(grp)
                    new_segs = _astar_2layer_connect(
                        nid,
                        tree0,
                        bare_cells_in_net,
                        target_grp,
                        allow_top,
                        pres_fac_val,
                        local_via_holes,
                        local_att,
                        local_top_cells,
                        risk_cache,
                        strict=True,
                        hard_zero_bridge_risk=True,
                        adj_w=adj_risk_weight,
                        h_weight=1.05,
                        local_bare_ends=local_bare_ends,
                    )
                    if new_segs is None:
                        failed_ids.add(cid)
                        continue
                    added_len = sum(len(s.cells) - 1 for s in new_segs)
                    if max_len_budget is not None and used_len + added_len > max_len_budget:
                        failed_ids.add(cid)
                        continue
                    used_len += added_len
                    for s in new_segs:
                        chosen_segments.append(s)
                        if s.layer == 0:
                            tree0.update(s.cells)
                            bare_cells_in_net.update(s.cells)
                            local_att[s.cells[0]] = local_att.get(s.cells[0], 0) + 1
                            local_att[s.cells[-1]] = local_att.get(s.cells[-1], 0) + 1
                            local_bare_ends[s.cells[0]] = local_bare_ends.get(s.cells[0], 0) + 1
                            local_bare_ends[s.cells[-1]] = local_bare_ends.get(s.cells[-1], 0) + 1
                        else:
                            tree0.add(s.cells[0])
                            tree0.add(s.cells[-1])
                            local_top_cells.update(s.cells)
                            local_via_holes.add(s.cells[0])
                            local_via_holes.add(s.cells[-1])
                            local_att[s.cells[0]] = local_att.get(s.cells[0], 0) + 1
                            local_att[s.cells[-1]] = local_att.get(s.cells[-1], 0) + 1
                    tree0.update(target_grp)
                    unmerged.pop(gi)
                    progress = True
                    break
            built_trees.append(tree0)

        all_comps: list[set[int]] = [*built_trees, *trapped_comps]
        chosen_ok_wires: list[list[int]] = []
        local_ok_cells: dict[int, int] = {}
        extra_ok_tuples: list[tuple[list[int], str]] = []

        if len(all_comps) > 1:
            if not allow_ok:
                return None
            while len(all_comps) > 1:
                pair_candidates: list[tuple[int, int, int]] = []
                for i in range(len(all_comps)):
                    for j in range(i + 1, len(all_comps)):
                        md = min(
                            abs(cell_x[ca] - cell_x[cb]) + abs(cell_y[ca] - cell_y[cb])
                            for ca in all_comps[i]
                            for cb in all_comps[j]
                        )
                        pair_candidates.append((md, i, j))
                pair_candidates.sort()
                bridged = False
                rem_len = (max_len_budget - used_len) if max_len_budget is not None else None
                for _md, i, j in pair_candidates:
                    ok_path = _route_bottom_ok_between(
                        nid,
                        sorted(all_comps[i]),
                        sorted(all_comps[j]),
                        rem_len,
                        local_att_map=local_att,
                        local_ok_cells=local_ok_cells,
                        exclude_nid_from_stacks=nid,
                        extra_ok_for_stacks=extra_ok_tuples,
                    )
                    if ok_path is not None:
                        chosen_ok_wires.append(ok_path)
                        extra_ok_tuples.append((ok_path, nid))
                        for c in ok_path:
                            local_ok_cells[c] = local_ok_cells.get(c, 0) + 1
                        local_att[ok_path[0]] = local_att.get(ok_path[0], 0) + 1
                        local_att[ok_path[-1]] = local_att.get(ok_path[-1], 0) + 1
                        used_len += len(ok_path) - 1
                        all_comps[i] |= all_comps.pop(j)
                        bridged = True
                        break
                if not bridged:
                    return None

        return _NetRoutePlan(
            net_id=nid,
            segments=chosen_segments,
            ok_wires=chosen_ok_wires,
            connected=True,
        )

    unrouted_final: list[UnroutedNet] = list(unrouted_initial)

    # Phase 4 always finishes connecting any disconnected nets so we never leave open circuits on deadline
    for net in routable_nets:
        nid = net.net_id
        pl = plans[nid]
        if pl.connected:
            continue
        rule = net_rules.get(nid)
        allow_ok = craft.allow_bottom_insulated_wire and not (rule and rule.forbid_bottom_ok_wire)
        rem_budget = None
        if rule and rule.max_length_grids is not None:
            rem_budget = max(0, rule.max_length_grids - sum(len(s.cells) - 1 for s in pl.segments))

        groups = [set(g) for g in net_terminal_groups[nid]]
        for s in pl.segments:
            if s.layer == 0:
                sc_set = set(s.cells)
                hit = [i for i, g in enumerate(groups) if g & sc_set]
                if hit:
                    merged = set(sc_set)
                    for i in reversed(hit):
                        merged |= groups.pop(i)
                    groups.append(merged)
                else:
                    groups.append(sc_set)
            else:
                ends = {s.cells[0], s.cells[-1]}
                hit = [i for i, g in enumerate(groups) if g & ends]
                if len(hit) >= 2:
                    merged = set()
                    for i in reversed(hit):
                        merged |= groups.pop(i)
                    groups.append(merged)

        if allow_ok:
            while len(groups) > 1:
                g0 = sorted(groups[0])
                bridged = False
                for gi in range(1, len(groups)):
                    ok_path = _route_bottom_ok_between(nid, g0, sorted(groups[gi]), rem_budget)
                    if ok_path is not None:
                        pl.ok_wires.append(ok_path)
                        for c in ok_path:
                            ok_cell_users[c] += 1
                        extra_att_count[ok_path[0]] += 1
                        extra_att_count[ok_path[-1]] += 1
                        if rem_budget is not None:
                            rem_budget -= len(ok_path) - 1
                        groups[0] |= groups.pop(gi)
                        bridged = True
                        break
                if not bridged:
                    break

        if len(groups) == 1:
            pl.connected = True
        else:
            disc_pts = [
                [GridPoint(x=cell_x[c], y=cell_y[c]) for c in sorted(g) if c in {tc for tg in net_terminal_groups[nid] for tc in tg}]
                or [GridPoint(x=cell_x[next(iter(g))], y=cell_y[next(iter(g))])]
                for g in groups
            ]
            unrouted_final.append(
                UnroutedNet(
                    net_id=nid,
                    disconnected_components=disc_pts,
                    reason="Congested channels or routing rule restriction prevented full connection",
                )
            )

    # === Phase 4.5: Controlled Bridge-Risk Cleanup (intruder-first 2-layer retry -> minimal OK-wire fallback) ===
    def _non_pin_intrusion_count(nid: str, plan: _NetRoutePlan) -> int:
        cnt = 0
        seen_c: set[int] = set()
        for s in plan.segments:
            if s.layer != 0:
                continue
            for c in s.cells:
                if c in seen_c or c in pin_holes:
                    continue
                seen_c.add(c)
                if _cell_bridge_risk_count(c, nid) > 0:
                    cnt += 1
        return cnt

    # Always run at least passes 0..1 of Phase 4.5 so tight screening deadlines never emit uncleaned bridge risks
    for hybrid_pass in range(3):
        if hybrid_pass >= 2 and deadline is not None and time.monotonic() >= deadline:
            break
        risky_after: list[tuple[int, int, int, NetDef]] = []
        for net in routable_nets:
            nid = net.net_id
            pl = plans[nid]
            if not pl.connected:
                continue
            r_cnt = _net_bridge_risk_pairs(nid, pl)
            if r_cnt > 0:
                intr = _non_pin_intrusion_count(nid, pl)
                risky_after.append((intr, r_cnt, net_order_index[nid], net))
        if not risky_after:
            break
        # Prioritize nets whose non-pin bare traces intrude on foreign pins/traces, then highest total risk
        risky_after.sort(key=lambda item: (-item[0], -item[1], item[2]))
        any_cleaned = False

        for _intr, _r_init, _idx, net in risky_after:
            if hybrid_pass >= 2 and deadline is not None and time.monotonic() >= deadline:
                break
            nid = net.net_id
            pl = plans[nid]
            if not pl.connected:
                continue
            old_risk = _net_bridge_risk_pairs(nid, pl)
            if old_risk == 0:
                continue
            old_jp = sum(1 for s in pl.segments if s.layer == 1)
            old_ok = len(pl.ok_wires)

            _apply_plan(pl, -1)
            replaced = False

            # 1. Always try pure 2-layer zero-risk first (0 OK wires)
            clean_2l = _route_single_net_2layer(net, pres_fac, strict=True, hard_zero_bridge_risk=True)
            if clean_2l.connected:
                new_jp = sum(1 for s in clean_2l.segments if s.layer == 1)
                if new_jp <= old_jp + max(2, old_risk):
                    plans[nid] = clean_2l
                    _apply_plan(clean_2l, +1)
                    if not _check_top_stacks_exact(clean_2l):
                        replaced = True
                        any_cleaned = True
                    else:
                        _apply_plan(clean_2l, -1)
                        plans[nid] = pl

            # 2. Controlled hybrid fallback: pass 0 prefers <=1 added OK wire so blockers clear before multi-OK nets
            if not replaced:
                rule = net_rules.get(nid)
                allow_ok = craft.allow_bottom_insulated_wire and not (rule and rule.forbid_bottom_ok_wire)
                if allow_ok:
                    hyb_pl = _route_net_zero_risk_hybrid(net, pres_fac)
                    if hyb_pl is not None and hyb_pl.connected:
                        new_jp = sum(1 for s in hyb_pl.segments if s.layer == 1)
                        new_ok = len(hyb_pl.ok_wires)
                        added_ok = max(0, new_ok - old_ok)
                        ok_cap = 1 if hybrid_pass == 0 else (max(1, old_risk) if hybrid_pass == 1 else max(3, old_risk + 2))
                        jp_cap = old_jp + (max(2, old_risk) if hybrid_pass < 2 else max(4, old_risk + 2))
                        if (
                            _net_bridge_risk_pairs(nid, hyb_pl) == 0
                            and added_ok <= ok_cap
                            and new_jp <= jp_cap
                        ):
                            plans[nid] = hyb_pl
                            _apply_plan(hyb_pl, +1)
                            if not _check_top_stacks_exact(hyb_pl):
                                replaced = True
                                any_cleaned = True
                            else:
                                _apply_plan(hyb_pl, -1)
                                plans[nid] = pl

            if not replaced:
                _apply_plan(pl, +1)

        if not any_cleaned and hybrid_pass > 0:
            break

    # === Phase 4.6: OK-Wire Recovery & 1-Blocker Rip-Up Re-Order ===
    routable_by_id = {n.net_id: n for n in routable_nets}
    ok_nets = [net for net in routable_nets if plans[net.net_id].connected and plans[net.net_id].ok_wires]
    ok_nets.sort(key=lambda n: (-len(plans[n.net_id].ok_wires), net_order_index[n.net_id]))
    for net in ok_nets:
        if deadline is not None and time.monotonic() >= deadline:
            break
        nid = net.net_id
        pl = plans[nid]
        old_ok = len(pl.ok_wires)
        if old_ok == 0:
            continue
        old_jp = sum(1 for s in pl.segments if s.layer == 1)
        _apply_plan(pl, -1)
        recovered = False

        # 1. Try direct pure 2-layer zero-risk upgrade (0 OK wires)
        clean_2l = _route_single_net_2layer(net, pres_fac, strict=True, hard_zero_bridge_risk=True)
        if clean_2l.connected and _net_bridge_risk_pairs(nid, clean_2l) == 0:
            new_jp = sum(1 for s in clean_2l.segments if s.layer == 1)
            if new_jp <= old_jp + old_ok + 1:
                plans[nid] = clean_2l
                _apply_plan(clean_2l, +1)
                if not _check_top_stacks_exact(clean_2l):
                    recovered = True
                else:
                    _apply_plan(clean_2l, -1)
                    plans[nid] = pl

        # 2. If still >= 2 OK wires, try hybrid zero-risk forest for strictly fewer OK wires
        if not recovered and old_ok >= 2:
            hyb_pl = _route_net_zero_risk_hybrid(net, pres_fac)
            if (
                hyb_pl is not None
                and hyb_pl.connected
                and len(hyb_pl.ok_wires) < old_ok
                and _net_bridge_risk_pairs(nid, hyb_pl) == 0
            ):
                new_jp = sum(1 for s in hyb_pl.segments if s.layer == 1)
                if new_jp <= old_jp + (old_ok - len(hyb_pl.ok_wires)) + 1:
                    plans[nid] = hyb_pl
                    _apply_plan(hyb_pl, +1)
                    if not _check_top_stacks_exact(hyb_pl):
                        recovered = True
                    else:
                        _apply_plan(hyb_pl, -1)
                        plans[nid] = pl

        if not recovered:
            _apply_plan(pl, +1)

    # Phase 4.6b: 1-Blocker Rip-Up Re-Order to eliminate OK wires caused by pin-exit ordering pinches
    for _reorder_pass in range(2):
        if deadline is not None and time.monotonic() >= deadline:
            break
        rem_ok_nets = [net for net in routable_nets if plans[net.net_id].connected and plans[net.net_id].ok_wires]
        if not rem_ok_nets:
            break
        rem_ok_nets.sort(key=lambda n: (len(plans[n.net_id].ok_wires), net_order_index[n.net_id]))
        any_reordered = False
        for net in rem_ok_nets:
            if deadline is not None and time.monotonic() >= deadline:
                break
            nid = net.net_id
            pl = plans[nid]
            old_ok = len(pl.ok_wires)
            if old_ok == 0:
                continue
            # Collect nearby bare/top-jumper blocker nets along the OK wire and around its endpoints
            blocker_scores: dict[str, int] = {}
            ok_end_cells: set[int] = set()
            ok_path_cells: set[int] = set()
            for okw in pl.ok_wires:
                ok_end_cells.add(okw[0])
                ok_end_cells.add(okw[-1])
                ok_path_cells.update(okw)
            for pc in ok_path_cells:
                w_hit = 2 if pc in ok_end_cells else 1
                for u in pad_users[pc]:
                    if u != nid and u in routable_by_id:
                        blocker_scores[u] = blocker_scores.get(u, 0) + w_hit
                for u in top_cell_owners[pc]:
                    if u != nid and u in routable_by_id:
                        blocker_scores[u] = blocker_scores.get(u, 0) + w_hit + 1
                for u in hole_via_users[pc]:
                    if u != nid and u in routable_by_id:
                        blocker_scores[u] = blocker_scores.get(u, 0) + w_hit
            for ec in ok_end_cells:
                for nb1 in cell_neighbors[ec]:
                    for u in pad_users[nb1]:
                        if u != nid and u in routable_by_id:
                            blocker_scores[u] = blocker_scores.get(u, 0) + 2
                    for u in hole_via_users[nb1]:
                        if u != nid and u in routable_by_id:
                            blocker_scores[u] = blocker_scores.get(u, 0) + 2
                    for u in top_cell_owners[nb1]:
                        if u != nid and u in routable_by_id:
                            blocker_scores[u] = blocker_scores.get(u, 0) + 2
                    for nb2 in cell_neighbors[nb1]:
                        if nb2 == ec:
                            continue
                        for u in pad_users[nb2]:
                            if u != nid and u in routable_by_id:
                                blocker_scores[u] = blocker_scores.get(u, 0) + 1
                        for u in hole_via_users[nb2]:
                            if u != nid and u in routable_by_id:
                                blocker_scores[u] = blocker_scores.get(u, 0) + 1
                        for u in top_cell_owners[nb2]:
                            if u != nid and u in routable_by_id:
                                blocker_scores[u] = blocker_scores.get(u, 0) + 1
            cand_blockers = sorted(blocker_scores, key=lambda b: (-blocker_scores[b], net_order_index[b]))[:6]
            for blk_nid in cand_blockers:
                if deadline is not None and time.monotonic() >= deadline:
                    break
                blk_net = routable_by_id[blk_nid]
                blk_pl = plans[blk_nid]
                if not blk_pl.connected:
                    continue
                old_pair_ok = len(pl.ok_wires) + len(blk_pl.ok_wires)
                old_pair_jp = sum(1 for s in pl.segments if s.layer == 1) + sum(1 for s in blk_pl.segments if s.layer == 1)

                _apply_plan(pl, -1)
                _apply_plan(blk_pl, -1)

                # Route OK-wire net first; if normal Layer-0 preference pinches blocker, also retry with
                # low top-via cost so OK-wire net can hop onto a planar top jumper and free the bottom alley.
                reordered_pair = False
                for via_ovr in (None, 1.5):
                    new_pl = _route_single_net_2layer(
                        net, pres_fac, strict=True, hard_zero_bridge_risk=True, top_via_override=via_ovr
                    )
                    if not new_pl.connected and old_ok >= 2 and via_ovr is None:
                        hyb_new = _route_net_zero_risk_hybrid(net, pres_fac)
                        if hyb_new is not None and hyb_new.connected and len(hyb_new.ok_wires) < old_ok:
                            new_pl = hyb_new

                    if new_pl.connected and _net_bridge_risk_pairs(nid, new_pl) == 0:
                        plans[nid] = new_pl
                        _apply_plan(new_pl, +1)
                        new_blk = _route_single_net_2layer(blk_net, pres_fac, strict=True, hard_zero_bridge_risk=True)
                        if not new_blk.connected and len(new_pl.ok_wires) < old_pair_ok - 1:
                            hyb_blk = _route_net_zero_risk_hybrid(blk_net, pres_fac)
                            if hyb_blk is not None and hyb_blk.connected:
                                new_blk = hyb_blk
                        if new_blk.connected and _net_bridge_risk_pairs(blk_nid, new_blk) == 0:
                            new_pair_ok = len(new_pl.ok_wires) + len(new_blk.ok_wires)
                            new_pair_jp = sum(1 for s in new_pl.segments if s.layer == 1) + sum(1 for s in new_blk.segments if s.layer == 1)
                            if new_pair_ok < old_pair_ok and new_pair_jp <= old_pair_jp + 2:
                                plans[blk_nid] = new_blk
                                _apply_plan(new_blk, +1)
                                if not _check_top_stacks_exact(new_pl) and not _check_top_stacks_exact(new_blk):
                                    pl = new_pl
                                    any_reordered = True
                                    reordered_pair = True
                                    break
                                _apply_plan(new_blk, -1)
                                plans[blk_nid] = blk_pl
                        _apply_plan(new_pl, -1)
                        plans[nid] = pl
                if reordered_pair:
                    break

                _apply_plan(pl, +1)
                _apply_plan(blk_pl, +1)

            # Fast 2-blocker pair rip-up re-order when a pin/corridor is pinched between two neighbors
            if len(pl.ok_wires) == old_ok and len(cand_blockers) >= 2:
                pair_improved = False
                top_b = cand_blockers[:3]
                for bi in range(len(top_b)):
                    if pair_improved or (deadline is not None and time.monotonic() >= deadline):
                        break
                    for bj in range(bi + 1, len(top_b)):
                        if deadline is not None and time.monotonic() >= deadline:
                            break
                        b1_nid, b2_nid = top_b[bi], top_b[bj]
                        b1_net, b2_net = routable_by_id[b1_nid], routable_by_id[b2_nid]
                        b1_pl, b2_pl = plans[b1_nid], plans[b2_nid]
                        if not (b1_pl.connected and b2_pl.connected):
                            continue
                        old_tri_ok = len(pl.ok_wires) + len(b1_pl.ok_wires) + len(b2_pl.ok_wires)
                        old_tri_jp = (
                            sum(1 for s in pl.segments if s.layer == 1)
                            + sum(1 for s in b1_pl.segments if s.layer == 1)
                            + sum(1 for s in b2_pl.segments if s.layer == 1)
                        )
                        _apply_plan(pl, -1)
                        _apply_plan(b1_pl, -1)
                        _apply_plan(b2_pl, -1)
                        new_pl = _route_single_net_2layer(net, pres_fac, strict=True, hard_zero_bridge_risk=True)
                        if new_pl.connected and _net_bridge_risk_pairs(nid, new_pl) == 0:
                            plans[nid] = new_pl
                            _apply_plan(new_pl, +1)
                            new_b1 = _route_single_net_2layer(b1_net, pres_fac, strict=True, hard_zero_bridge_risk=True)
                            if not new_b1.connected and len(new_pl.ok_wires) < old_tri_ok - 1:
                                hyb_b1 = _route_net_zero_risk_hybrid(b1_net, pres_fac)
                                if hyb_b1 is not None and hyb_b1.connected:
                                    new_b1 = hyb_b1
                            if new_b1.connected and _net_bridge_risk_pairs(b1_nid, new_b1) == 0:
                                plans[b1_nid] = new_b1
                                _apply_plan(new_b1, +1)
                                new_b2 = _route_single_net_2layer(b2_net, pres_fac, strict=True, hard_zero_bridge_risk=True)
                                if not new_b2.connected and (len(new_pl.ok_wires) + len(new_b1.ok_wires)) < old_tri_ok - 1:
                                    hyb_b2 = _route_net_zero_risk_hybrid(b2_net, pres_fac)
                                    if hyb_b2 is not None and hyb_b2.connected:
                                        new_b2 = hyb_b2
                                if new_b2.connected and _net_bridge_risk_pairs(b2_nid, new_b2) == 0:
                                    new_tri_ok = len(new_pl.ok_wires) + len(new_b1.ok_wires) + len(new_b2.ok_wires)
                                    new_tri_jp = (
                                        sum(1 for s in new_pl.segments if s.layer == 1)
                                        + sum(1 for s in new_b1.segments if s.layer == 1)
                                        + sum(1 for s in new_b2.segments if s.layer == 1)
                                    )
                                    if new_tri_ok < old_tri_ok and new_tri_jp <= old_tri_jp + 3:
                                        plans[b2_nid] = new_b2
                                        _apply_plan(new_b2, +1)
                                        if (
                                            not _check_top_stacks_exact(new_pl)
                                            and not _check_top_stacks_exact(new_b1)
                                            and not _check_top_stacks_exact(new_b2)
                                        ):
                                            pl = new_pl
                                            any_reordered = True
                                            pair_improved = True
                                            break
                                        _apply_plan(new_b2, -1)
                                        plans[b2_nid] = b2_pl
                                _apply_plan(new_b1, -1)
                                plans[b1_nid] = b1_pl
                            _apply_plan(new_pl, -1)
                            plans[nid] = pl
                        _apply_plan(pl, +1)
                        _apply_plan(b1_pl, +1)
                        _apply_plan(b2_pl, +1)
        if not any_reordered:
            break

    # Phase 4.6c: Top-Jumper Reduction & Geometry Simplification Pass
    def _top_jumper_complexity(plan: _NetRoutePlan) -> tuple[int, int, int]:
        dupont_cnt = 0
        bend_sum = 0
        top_len = 0
        for seg in plan.segments:
            if seg.layer != 1:
                continue
            top_len += max(0, len(seg.cells) - 1)
            wps = compress_grid_waypoints(seg.cells, cols)
            bends = max(0, len(wps) - 2)
            bend_sum += bends
            if bends >= 2:
                dupont_cnt += 1
            elif bends == 1:
                min_arm = min(
                    abs(wps[i].x - wps[i - 1].x) + abs(wps[i].y - wps[i - 1].y)
                    for i in range(1, len(wps))
                )
                if min_arm <= 1:
                    dupont_cnt += 1
        return (dupont_cnt, bend_sum, top_len)

    jp_nets = [
        net
        for net in routable_nets
        if plans[net.net_id].connected
        and not plans[net.net_id].ok_wires
        and any(s.layer == 1 for s in plans[net.net_id].segments)
    ]
    jp_nets.sort(
        key=lambda n: (-sum(1 for s in plans[n.net_id].segments if s.layer == 1), net_order_index[n.net_id])
    )
    for net in jp_nets:
        if deadline is not None and time.monotonic() >= deadline:
            break
        nid = net.net_id
        pl = plans[nid]
        old_jp = sum(1 for s in pl.segments if s.layer == 1)
        if old_jp == 0 or pl.ok_wires:
            continue
        old_cplx = _top_jumper_complexity(pl)
        _apply_plan(pl, -1)
        cand_pl = _route_single_net_2layer(
            net,
            pres_fac,
            strict=True,
            hard_zero_bridge_risk=True,
            prefer_clean_top_jumper=True,
        )
        accepted_jp = False
        if cand_pl.connected and not cand_pl.ok_wires and _net_bridge_risk_pairs(nid, cand_pl) == 0:
            new_jp = sum(1 for s in cand_pl.segments if s.layer == 1)
            if new_jp < old_jp or (new_jp == old_jp and _top_jumper_complexity(cand_pl) < old_cplx):
                plans[nid] = cand_pl
                _apply_plan(cand_pl, +1)
                if not _check_top_stacks_exact(cand_pl):
                    accepted_jp = True
                else:
                    _apply_plan(cand_pl, -1)
                    plans[nid] = pl
        if not accepted_jp:
            _apply_plan(pl, +1)

    # === Phase 5: Merge Continuous Degree-2 Bare Segments & Materialize Pydantic Routing Objects ===
    def _merge_bare_segments(plan: _NetRoutePlan) -> list[_NetSegmentPlan]:
        bare_list: list[list[int]] = [list(s.cells) for s in plan.segments if s.layer == 0 and len(s.cells) >= 2]
        top_list: list[_NetSegmentPlan] = [s for s in plan.segments if s.layer == 1]
        if len(bare_list) < 2:
            return list(plan.segments)

        other_ends: dict[int, int] = {}
        for ts in top_list:
            other_ends[ts.cells[0]] = other_ends.get(ts.cells[0], 0) + 1
            other_ends[ts.cells[-1]] = other_ends.get(ts.cells[-1], 0) + 1
        for okw in plan.ok_wires:
            other_ends[okw[0]] = other_ends.get(okw[0], 0) + 1
            other_ends[okw[-1]] = other_ends.get(okw[-1], 0) + 1

        merged_any = True
        while merged_any and len(bare_list) >= 2:
            merged_any = False
            end_map: dict[int, list[tuple[int, int]]] = {}
            for idx, cells in enumerate(bare_list):
                end_map.setdefault(cells[0], []).append((idx, 0))
                end_map.setdefault(cells[-1], []).append((idx, -1))
            for shared_c in sorted(end_map):
                if shared_c in single_pad_exempt:
                    continue
                refs = end_map[shared_c]
                if len(refs) < 2:
                    continue
                tot_att_c = base_pin_att[shared_c] + len(refs) + other_ends.get(shared_c, 0)
                is_clean_deg2 = other_ends.get(shared_c, 0) == 0 and len(refs) == 2
                if not (tot_att_c >= crit_att or is_clean_deg2):
                    continue
                # Find a pair of distinct segments meeting at shared_c with disjoint interiors
                did_pair = False
                for a_k in range(len(refs)):
                    i_idx, i_end = refs[a_k]
                    seg_i = bare_list[i_idx]
                    c_i = seg_i if i_end == -1 else list(reversed(seg_i))
                    set_i = set(c_i[:-1])
                    for b_k in range(a_k + 1, len(refs)):
                        j_idx, j_end = refs[b_k]
                        if i_idx == j_idx:
                            continue
                        seg_j = bare_list[j_idx]
                        c_j = seg_j if j_end == 0 else list(reversed(seg_j))
                        if set_i.isdisjoint(c_j[1:]):
                            combined = c_i + c_j[1:]
                            hi_idx, lo_idx = (i_idx, j_idx) if i_idx > j_idx else (j_idx, i_idx)
                            bare_list[lo_idx] = combined
                            bare_list.pop(hi_idx)
                            merged_any = True
                            did_pair = True
                            break
                    if did_pair:
                        break
                if did_pair:
                    break

        return [*[_NetSegmentPlan(layer=0, cells=c) for c in bare_list], *top_list]

    net_by_id = {n.net_id: n for n in netlist.nets}
    bare_traces: list[BottomBareTrace] = []
    top_jumpers: list[TopInsulatedJumper] = []
    bottom_ok_wires: list[BottomInsulatedWire] = []
    occupied_holes_xy: set[tuple[int, int]] = {(cell_x[c], cell_y[c]) for c in pin_holes}

    tr_idx = 1
    jp_idx = 1
    ok_idx = 1

    # Map cells -> bare trace IDs for crossed_trace_ids attribution on OK wires
    cell_bare_ids: dict[int, list[str]] = {}

    for net in routable_nets:
        nid = net.net_id
        n_obj = net_by_id[nid]
        is_pwr = n_obj.net_class in ("power", "ground")
        req_clr = (
            n_obj.electrical_spec.min_clearance_mm
            if (n_obj.electrical_spec and n_obj.electrical_spec.min_clearance_mm is not None)
            else 0.3
        )
        pl = plans[nid]
        final_segments = _merge_bare_segments(pl)
        for s in final_segments:
            wps = compress_grid_waypoints(s.cells, cols)
            grid_steps = len(s.cells) - 1
            if s.layer == 0:
                tid = f"tr_{tr_idx:04d}"
                tr_idx += 1
                method = "solder_bridge" if grid_steps <= 2 else "tinned_copper_wire"
                bare_traces.append(
                    BottomBareTrace(
                        trace_id=tid,
                        net_id=nid,
                        start_pad=wps[0],
                        end_pad=wps[-1],
                        path_points=wps,
                        routing_method=method,  # type: ignore[arg-type]
                        trace_width_mm=0.9 if is_pwr else 0.75,
                        wire_diameter_mm=0.6 if is_pwr else 0.5,
                        solder_joint_pads=[wps[0], wps[-1]],
                        is_power_trunk=is_pwr,
                        min_clearance_mm=req_clr,
                    )
                )
                for c in s.cells:
                    cell_bare_ids.setdefault(c, []).append(tid)
            else:
                jid = f"jp_{jp_idx:04d}"
                jp_idx += 1
                occupied_holes_xy.add((wps[0].x, wps[0].y))
                occupied_holes_xy.add((wps[-1].x, wps[-1].y))
                top_jumpers.append(
                    TopInsulatedJumper(
                        jumper_id=jid,
                        net_id=nid,
                        start_hole=wps[0],
                        end_hole=wps[-1],
                        waypoints=wps,
                        wire_spec="insulated_solid_24awg",
                        wire_outer_diameter_mm=1.0,
                        height_mm=1.0,
                        length_mm=round(grid_steps * board.pitch_mm, 2),
                    )
                )

    for net in routable_nets:
        nid = net.net_id
        pl = plans[nid]
        for ok_cells in pl.ok_wires:
            wid = f"ok_{ok_idx:04d}"
            ok_idx += 1
            wps = compress_grid_waypoints(ok_cells, cols)
            crossed = sorted(
                {
                    tid
                    for c in ok_cells[1:-1]
                    for tid in cell_bare_ids.get(c, ())
                }
            )
            bottom_ok_wires.append(
                BottomInsulatedWire(
                    wire_id=wid,
                    net_id=nid,
                    start_pad=wps[0],
                    end_pad=wps[-1],
                    waypoints=wps,
                    wire_spec="ok_wire_30awg",
                    wire_outer_diameter_mm=0.55,
                    height_mm=0.55,
                    crossed_trace_ids=crossed,
                    length_mm=round((len(ok_cells) - 1) * board.pitch_mm, 2),
                )
            )

    return PathfinderResult(
        bare_traces=bare_traces,
        top_jumpers=top_jumpers,
        bottom_ok_wires=bottom_ok_wires,
        unrouted_nets=unrouted_final,
        occupied_holes=occupied_holes_xy,
    )

