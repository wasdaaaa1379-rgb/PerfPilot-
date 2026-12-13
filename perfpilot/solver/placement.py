"""Automatic 2D perfboard component placement solver (M4)."""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from perfpilot import geometry_kernel as gk
from perfpilot.models.board import BoardSpec
from perfpilot.models.common import GridPoint, GridRect, RectMM, RotationDeg
from perfpilot.models.layout import FailureReason, PlacementItem, StrategyProfile
from perfpilot.models.netlist import ComponentInstance
from perfpilot.models.parts import FootprintDef, MountingVariant, PartDefinition
from perfpilot.models.project import ProjectDocument, validate_pin_swap_map


@dataclass
class PlacementResult:
    """Output of the automatic placer."""

    placements: list[PlacementItem] = field(default_factory=list)
    failure_reasons: list[FailureReason] = field(default_factory=list)


def _in_grid_rect(pt: GridPoint, rect: GridRect) -> bool:
    return rect.x_min <= pt.x <= rect.x_max and rect.y_min <= pt.y <= rect.y_max


def _is_body_tuples_within_board(
    body_tuples: Sequence[tuple[float, float, float, float]],
    board: BoardSpec,
    overhang: str | None,
) -> bool:
    tol = board.manufacturing_tolerance_mm + 1e-6
    w = board.board_size_mm.width_mm
    h = board.board_size_mm.height_mm
    for xmin, ymin, xmax, ymax in body_tuples:
        if xmin < -tol and overhang != "left":
            return False
        if xmax > w + tol and overhang != "right":
            return False
        if ymin < -tol and overhang != "top":
            return False
        if ymax > h + tol and overhang != "bottom":
            return False
    return True


def _tuple_sets_overlap(
    a_list: Sequence[tuple[float, float, float, float]],
    b_list: Sequence[tuple[float, float, float, float]],
    eps: float = 1e-9,
) -> bool:
    for ax0, ay0, ax1, ay1 in a_list:
        for bx0, by0, bx1, by1 in b_list:
            if not (ax1 <= bx0 + eps or bx1 <= ax0 + eps or ay1 <= by0 + eps or by1 <= ay0 + eps):
                return True
    return False


def _rotate_rect_tuple(r: RectMM, rot: RotationDeg) -> tuple[float, float, float, float]:
    corners = ((r.x_min, r.y_min), (r.x_min, r.y_max), (r.x_max, r.y_min), (r.x_max, r.y_max))
    rc = [gk.rotate_mm_offset(cx, cy, rot) for cx, cy in corners]
    xs = [p[0] for p in rc]
    ys = [p[1] for p in rc]
    return (min(xs), min(ys), max(xs), max(ys))


def _candidate_variants(
    comp: ComponentInstance,
    fp: FootprintDef,
    strategy_profile: StrategyProfile,
    allow_upright: bool,
) -> list[MountingVariant]:
    if comp.preferred_variant_id:
        match = [v for v in fp.mounting_variants if v.variant_id == comp.preferred_variant_id]
        if match:
            return match
    if fp.category == "axial":
        if strategy_profile == "compact" and allow_upright:
            order = ["axial_upright_2", "axial_flat_3", "axial_flat_4"]
        else:
            order = ["axial_flat_3", "axial_flat_4", "axial_upright_2"]
        by_id = {v.variant_id: v for v in fp.mounting_variants}
        res = [by_id[vid] for vid in order if vid in by_id]
        return res or [fp.mounting_variants[0]]
    return [fp.mounting_variants[0]]


def _candidate_pin_swaps(
    comp: ComponentInstance,
    part: PartDefinition,
    variant: MountingVariant,
) -> list[dict[str, str]]:
    swaps: list[dict[str, str]] = [{}]
    ovr = comp.instance_overrides
    disable_pin = ovr.disable_pin_swap if ovr else False
    disable_sub = ovr.disable_subunit_swap if ovr else False

    if not disable_pin and part.swappable_pin_groups:
        grp = part.swappable_pin_groups[0]
        if len(grp) == 2:
            cand = {grp[0]: grp[1], grp[1]: grp[0]}
            try:
                validate_pin_swap_map(part, variant, cand, ovr)
                swaps.append(cand)
            except ValueError:
                pass

    if not disable_sub and part.swappable_subunits:
        sg = part.swappable_subunits[0]
        if len(sg.units) >= 2:
            u0, u1 = sg.units[0], sg.units[1]
            cand = {}
            for a, b in zip(u0.ordered_pins, u1.ordered_pins, strict=True):
                cand[a] = b
                cand[b] = a
            try:
                validate_pin_swap_map(part, variant, cand, ovr)
                swaps.append(cand)
            except ValueError:
                pass

    return swaps


def place_components(
    project: ProjectDocument,
    strategy_profile: StrategyProfile = "easy_solder",
    congestion_repulsion: Mapping[str, float] | None = None,
    seed: int = 42,
    order_jitter: float = 0.0,
) -> PlacementResult:
    """Place all components onto the perfboard respecting hard constraints and soft goals."""
    board = project.board
    netlist = project.netlist
    constraints = project.constraints
    rng = random.Random(seed)
    repulsion = congestion_repulsion or {}

    comp_by_refdes = {c.refdes: c for c in netlist.components}
    forbidden_holes: set[GridPoint] = set(board.mounting_holes)
    occupied_holes: set[GridPoint] = set(board.mounting_holes)
    placed_items: list[PlacementItem] = []
    placed_body_tuples: list[list[tuple[float, float, float, float]]] = []
    placed_courtyard_tuples: list[tuple[float, float, float, float]] = []
    placed_by_refdes: dict[str, PlacementItem] = {}

    # Build net adjacency for wirelength estimation
    net_members: dict[str, list[tuple[str, str]]] = {}
    comp_nets: dict[str, list[str]] = {c.refdes: [] for c in netlist.components}
    sensitive_nets: set[str] = set()
    for net in netlist.nets:
        if net.net_status == "single_pin_floating":
            continue
        if net.net_class in ("analog_sensitive", "high_freq"):
            sensitive_nets.add(net.net_id)
        for node in net.nodes:
            net_members.setdefault(net.net_id, []).append((node.refdes, node.logical_pin))
            comp_nets.setdefault(node.refdes, []).append(net.net_id)

    edge_pref_map = {ep.refdes: ep for ep in constraints.edge_preferences}
    prox_by_src: dict[str, list] = {}
    for pr in constraints.proximity_rules:
        prox_by_src.setdefault(pr.source_refdes, []).append(pr)

    group_by_refdes: dict[str, str] = {}
    for grp in constraints.functional_groups:
        if grp.confirmed_by_user:
            for r in grp.member_refdes:
                group_by_refdes[r] = grp.group_id

    # 1. Place and validate LockedPlacements first
    for lp in constraints.locked_placements:
        comp = comp_by_refdes.get(lp.refdes)
        if comp is None:
            return PlacementResult(
                failure_reasons=[
                    FailureReason(
                        code="locked_conflict",
                        detail=f"Locked component {lp.refdes!r} not found in netlist",
                        involved_refdes=[lp.refdes],
                    )
                ]
            )
        part = project.parts[comp.part_def_id]
        fp = project.footprints[comp.footprint_id]
        variant = next((v for v in fp.mounting_variants if v.variant_id == lp.variant_id), None)
        if variant is None:
            return PlacementResult(
                failure_reasons=[
                    FailureReason(
                        code="locked_conflict",
                        detail=f"Locked variant {lp.variant_id!r} not found for {lp.refdes}",
                        involved_refdes=[lp.refdes],
                    )
                ]
            )
        pin_map, body_rects, courtyard = gk.compute_placement_geometry(
            variant=variant,
            origin=lp.origin,
            rotation=lp.rotation,
            board=board,
            logical_pins=[p.logical_pin for p in part.pins],
        )
        access_edge = gk.rotate_side(fp.access_keepout_side, lp.rotation)

        # Hard checks for locked placement
        for pt in pin_map.values():
            if (
                not gk.is_in_bounds(pt, board)
                or pt in occupied_holes
                or any(_in_grid_rect(pt, kz) for kz in board.keepout_zones)
            ):
                return PlacementResult(
                    failure_reasons=[
                        FailureReason(
                            code="locked_conflict",
                            detail=f"Locked placement {lp.refdes} pin at {pt} is out of bounds or collides",
                            involved_refdes=[lp.refdes],
                        )
                    ]
                )
        body_tuples = [(r.x_min, r.y_min, r.x_max, r.y_max) for r in body_rects]
        if not _is_body_tuples_within_board(body_tuples, board, gk.side_to_board_edge(access_edge)):
            return PlacementResult(
                failure_reasons=[
                    FailureReason(
                        code="locked_conflict",
                        detail=f"Locked placement {lp.refdes} body extends outside board",
                        involved_refdes=[lp.refdes],
                    )
                ]
            )
        for prev in placed_items:
            if gk.rect_sets_overlap(body_rects, prev.occupied_body_rects_mm):
                return PlacementResult(
                    failure_reasons=[
                        FailureReason(
                            code="locked_conflict",
                            detail=f"Locked placement {lp.refdes} overlaps {prev.refdes}",
                            involved_refdes=[lp.refdes, prev.refdes],
                        )
                    ]
                )

        item = PlacementItem(
            refdes=lp.refdes,
            variant_id=lp.variant_id,
            origin=lp.origin,
            rotation=lp.rotation,
            pin_grid_map=pin_map,
            occupied_body_rects_mm=body_rects,
            occupied_courtyard_mm=courtyard,
            board_access_edge=access_edge,
            is_locked=True,
        )
        placed_items.append(item)
        placed_body_tuples.append(body_tuples)
        placed_courtyard_tuples.append((courtyard.x_min, courtyard.y_min, courtyard.x_max, courtyard.y_max))
        placed_by_refdes[lp.refdes] = item
        occupied_holes.update(pin_map.values())

    # 2. Order remaining components
    remaining = [c for c in netlist.components if c.refdes not in placed_by_refdes]

    def _order_key(c: ComponentInstance) -> tuple[int, int, int, float]:
        part = project.parts[c.part_def_id]
        fp = project.footprints[c.footprint_id]
        is_big_mod = 0 if (fp.category == "module" or len(part.pins) >= 8) else 1
        is_edge = 0 if c.refdes in edge_pref_map else 1
        degree = -len(comp_nets.get(c.refdes, []))
        jitter = rng.random() * order_jitter
        return (is_big_mod, is_edge, degree, jitter)

    remaining.sort(key=_order_key)

    # Pull proximity-rule decoupling caps right after their target IC if possible
    ordered: list[ComponentInstance] = []
    seen_ref: set[str] = set()
    for c in remaining:
        if c.refdes in seen_ref:
            continue
        ordered.append(c)
        seen_ref.add(c.refdes)
        for pr in constraints.proximity_rules:
            if pr.target_refdes == c.refdes and pr.source_refdes not in seen_ref and pr.source_refdes not in placed_by_refdes:
                src_comp = comp_by_refdes.get(pr.source_refdes)
                if src_comp is not None:
                    ordered.append(src_comp)
                    seen_ref.add(src_comp.refdes)

    # 3. Search best legal placement for each component
    rotations: tuple[RotationDeg, ...] = (0, 90, 180, 270)
    allow_upright = constraints.craft_preferences.allow_upright_axial
    channel_weight = 3.0 if strategy_profile == "easy_solder" else (0.5 if strategy_profile == "compact" else 1.5)
    sig_mult = 2.2 if strategy_profile == "signal_layout_first" else 1.0

    for comp in ordered:
        part = project.parts[comp.part_def_id]
        fp = project.footprints[comp.footprint_id]
        variants = _candidate_variants(comp, fp, strategy_profile, allow_upright)
        logical_pins = [p.logical_pin for p in part.pins]

        best_score = float("inf")
        best_choice: tuple[
            MountingVariant,
            RotationDeg,
            GridPoint,
            dict[str, str],
            dict[str, GridPoint],
            list[tuple[float, float, float, float]],
            tuple[float, float, float, float],
            str | None,
        ] | None = None

        # Precompute already-placed connected pin coordinates for wirelength scoring
        connected_targets: list[tuple[str, str, GridPoint, float]] = []
        for nid in comp_nets.get(comp.refdes, []):
            w = 2.0 * sig_mult if nid in sensitive_nets else 1.0
            for other_ref, other_lpin in net_members.get(nid, []):
                if other_ref == comp.refdes or other_ref not in placed_by_refdes:
                    continue
                other_pt = placed_by_refdes[other_ref].pin_grid_map.get(other_lpin)
                if other_pt is not None:
                    connected_targets.append((nid, other_ref, other_pt, w))

        rep_factor = 1.0 + repulsion.get(comp.refdes, 0.0)

        for variant in variants:
            swaps = _candidate_pin_swaps(comp, part, variant)
            phys_pins = variant.pins

            for rot in rotations:
                # Pre-rotate physical pin offsets for super-fast integer bounds & hole checks
                rot_offsets = [
                    (p.physical_pin, *gk.rotate_grid_offset(p.dx, p.dy, rot))
                    for p in phys_pins
                ]
                min_dx = min(dx for _, dx, _ in rot_offsets)
                max_dx = max(dx for _, dx, _ in rot_offsets)
                min_dy = min(dy for _, _, dy in rot_offsets)
                max_dy = max(dy for _, _, dy in rot_offsets)

                x_lo = max(0, -min_dx)
                x_hi = min(board.cols - 1, board.cols - 1 - max_dx)
                y_lo = max(0, -min_dy)
                y_hi = min(board.rows - 1, board.rows - 1 - max_dy)
                if x_lo > x_hi or y_lo > y_hi:
                    continue

                access_edge = gk.rotate_side(fp.access_keepout_side, rot)
                overhang_edge = gk.side_to_board_edge(access_edge)
                rot_body_local = [_rotate_rect_tuple(r, rot) for r in variant.body_rects_mm]
                rot_court_local = _rotate_rect_tuple(variant.courtyard_mm, rot)

                for ox in range(x_lo, x_hi + 1):
                    ox_mm = board.edge_margin_mm.left + ox * board.pitch_mm
                    for oy in range(y_lo, y_hi + 1):
                        oy_mm = board.edge_margin_mm.top + oy * board.pitch_mm

                        # Fast integer hole collision & keepout check
                        hole_ok = True
                        phys_pts: dict[str, GridPoint] = {}
                        for ppin, dx, dy in rot_offsets:
                            pt = GridPoint(x=ox + dx, y=oy + dy)
                            if pt in occupied_holes or pt in forbidden_holes:
                                hole_ok = False
                                break
                            if board.keepout_zones and any(_in_grid_rect(pt, kz) for kz in board.keepout_zones):
                                hole_ok = False
                                break
                            phys_pts[ppin] = pt
                        if not hole_ok:
                            continue

                        # Fast float-tuple body bounds & overlap check
                        body_tuples = [
                            (x0 + ox_mm, y0 + oy_mm, x1 + ox_mm, y1 + oy_mm)
                            for x0, y0, x1, y1 in rot_body_local
                        ]
                        if not _is_body_tuples_within_board(body_tuples, board, overhang_edge):
                            continue
                        if any(_tuple_sets_overlap(body_tuples, prev_bt) for prev_bt in placed_body_tuples):
                            continue

                        cx0, cy0, cx1, cy1 = rot_court_local
                        court_tuple = (cx0 + ox_mm, cy0 + oy_mm, cx1 + ox_mm, cy1 + oy_mm)
                        origin = GridPoint(x=ox, y=oy)

                        # Evaluate each legal pin_swap_map at this valid position
                        for swap_map in swaps:
                            pin_map = {
                                lpin: phys_pts[swap_map.get(lpin, lpin)]
                                for lpin in logical_pins
                            }

                            cost = 0.0
                            # 1. Wirelength to connected placed pins
                            for nid in comp_nets.get(comp.refdes, []):
                                my_pts = [
                                    pin_map[lp]
                                    for r, lp in net_members.get(nid, [])
                                    if r == comp.refdes and lp in pin_map
                                ]
                                if not my_pts:
                                    continue
                                w = 2.0 * sig_mult if nid in sensitive_nets else 1.0
                                for r, lp in net_members.get(nid, []):
                                    if r == comp.refdes or r not in placed_by_refdes:
                                        continue
                                    opt = placed_by_refdes[r].pin_grid_map.get(lp)
                                    if opt is not None:
                                        cost += w * min(gk.manhattan_distance(mp, opt) for mp in my_pts)

                            # 2. Proximity rules (e.g., decoupling caps)
                            for pr in prox_by_src.get(comp.refdes, []):
                                tgt_pl = placed_by_refdes.get(pr.target_refdes)
                                if tgt_pl is not None:
                                    tgt_pts = (
                                        [tgt_pl.pin_grid_map[p] for p in pr.target_pins if p in tgt_pl.pin_grid_map]
                                        if pr.target_pins
                                        else list(tgt_pl.pin_grid_map.values())
                                    )
                                    if tgt_pts:
                                        d = min(
                                            gk.manhattan_distance(a, b)
                                            for a in pin_map.values()
                                            for b in tgt_pts
                                        )
                                        if d > pr.max_manhattan_dist:
                                            cost += 40.0 * (d - pr.max_manhattan_dist)
                                        else:
                                            cost += 1.5 * d

                            # 3. Edge preferences
                            ep = edge_pref_map.get(comp.refdes)
                            if ep is not None and ep.preferred_edge != "any":
                                xs = [pt.x for pt in pin_map.values()]
                                ys = [pt.y for pt in pin_map.values()]
                                if ep.preferred_edge == "left":
                                    cost += 6.0 * min(xs)
                                elif ep.preferred_edge == "right":
                                    cost += 6.0 * (board.cols - 1 - max(xs))
                                elif ep.preferred_edge == "top":
                                    cost += 6.0 * min(ys)
                                elif ep.preferred_edge == "bottom":
                                    cost += 6.0 * (board.rows - 1 - max(ys))
                                if ep.face_outward and access_edge is not None:
                                    if gk.side_to_board_edge(access_edge) != ep.preferred_edge:
                                        cost += 15.0

                            # 4. Courtyard spacing / routing channel preference
                            courtyard_hits = sum(
                                1 for prev_ct in placed_courtyard_tuples if _tuple_sets_overlap((court_tuple,), (prev_ct,))
                            )
                            cost += channel_weight * rep_factor * 12.0 * courtyard_hits

                            # Leave a 1-2 grid perimeter channel unless edge-preferred
                            if ep is None and board.cols >= 14 and board.rows >= 14:
                                if ox < 2 or oy < 2 or ox > board.cols - 3 or oy > board.rows - 3:
                                    cost += 8.0 * channel_weight

                            # 5. Functional group cohesion & compact bias
                            my_grp = group_by_refdes.get(comp.refdes)
                            if my_grp:
                                for other_r, other_pl in placed_by_refdes.items():
                                    if group_by_refdes.get(other_r) == my_grp:
                                        cost += 0.5 * gk.manhattan_distance(origin, other_pl.origin)

                            if strategy_profile == "compact":
                                cx, cy = board.cols / 2.0, board.rows / 2.0
                                cost += 0.25 * (abs(ox - cx) + abs(oy - cy))
                            else:
                                cost += 0.02 * (ox + oy)

                            if order_jitter > 0.0:
                                cost += rng.random() * 0.5 * order_jitter

                            if cost < best_score:
                                best_score = cost
                                best_choice = (
                                    variant,
                                    rot,
                                    origin,
                                    swap_map,
                                    pin_map,
                                    body_tuples,
                                    court_tuple,
                                    access_edge,
                                )

        if best_choice is None:
            return PlacementResult(
                placements=placed_items,
                failure_reasons=[
                    FailureReason(
                        code="board_overflow",
                        detail=f"No legal non-overlapping placement found for {comp.refdes} on {board.cols}x{board.rows} board",
                        involved_refdes=[comp.refdes],
                    )
                ],
            )

        b_var, b_rot, b_orig, b_swap, b_pmap, b_btuples, b_ctuple, b_edge = best_choice
        best_item = PlacementItem(
            refdes=comp.refdes,
            variant_id=b_var.variant_id,
            origin=b_orig,
            rotation=b_rot,
            pin_swap_map=b_swap,
            pin_grid_map=b_pmap,
            occupied_body_rects_mm=[
                RectMM(x_min=x0, y_min=y0, x_max=x1, y_max=y1) for x0, y0, x1, y1 in b_btuples
            ],
            occupied_courtyard_mm=RectMM(
                x_min=b_ctuple[0], y_min=b_ctuple[1], x_max=b_ctuple[2], y_max=b_ctuple[3]
            ),
            board_access_edge=b_edge,  # type: ignore[arg-type]
            is_locked=False,
        )
        placed_items.append(best_item)
        placed_body_tuples.append(b_btuples)
        placed_courtyard_tuples.append(b_ctuple)
        placed_by_refdes[comp.refdes] = best_item
        occupied_holes.update(best_item.pin_grid_map.values())

    return PlacementResult(placements=placed_items)
