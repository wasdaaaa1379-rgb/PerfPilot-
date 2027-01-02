"""Four-layer hard-gated DRC checks: geometry, electrical, soldering, and craft_sequence."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import networkx as nx

from perfpilot import geometry_kernel as gk
from perfpilot.drc.grid_state import ProjectedBoardState
from perfpilot.models.board import BoardSpec
from perfpilot.models.common import GridPoint, PointMM, RectMM
from perfpilot.models.constraints import DesignConstraints, normalize_pin_swap_map
from perfpilot.models.guide import SolderingGuide, format_pin_label
from perfpilot.models.layout import (
    ActionLevel,
    DrcLayer,
    DrcViolation,
    PhysicalSegment,
    PlacementItem,
    RiskOrigin,
    RoutingSolution,
    ScoringConfig,
    ViolationSeverity,
)
from perfpilot.models.netlist import CanonicalNetlist, ComponentInstance, NetTieDef
from perfpilot.models.parts import (
    FootprintDef,
    MountingVariant,
    PartDefinition,
    is_symmetric_nonpolar_2pin,
)
from perfpilot.models.project import find_structural_netlist_errors


BARE_HEADER_MIN_CHEBYSHEV_GRIDS = 3  # >= 2 empty holes (7.62mm center-to-center on 2.54mm pitch)


class _ViolationFactory:
    def __init__(self) -> None:
        self._seq = 0

    def make(
        self,
        *,
        code: str,
        severity: ViolationSeverity,
        action_level: ActionLevel,
        drc_layer: DrcLayer,
        risk_origin: RiskOrigin,
        category: str,
        message: str,
        coords: Sequence[GridPoint] = (),
        involved_refdes: Sequence[str] = (),
        involved_nets: Sequence[str] = (),
        fix_hint: str | None = None,
    ) -> DrcViolation:
        self._seq += 1
        return DrcViolation(
            violation_id=f"drc_{drc_layer}_{self._seq:04d}",
            code=code,
            severity=severity,
            action_level=action_level,
            drc_layer=drc_layer,
            risk_origin=risk_origin,
            category=category,
            message=message,
            coords=list(coords),
            involved_refdes=list(involved_refdes),
            involved_nets=list(involved_nets),
            fix_hint=fix_hint,
        )


def _get_placement_variant(
    pl: PlacementItem,
    comp_by_refdes: Mapping[str, ComponentInstance],
    footprints: Mapping[str, FootprintDef],
) -> MountingVariant | None:
    comp = comp_by_refdes.get(pl.refdes)
    if comp is None or comp.footprint_id not in footprints:
        return None
    fp = footprints[comp.footprint_id]
    return next((v for v in fp.mounting_variants if v.variant_id == pl.variant_id), None)


def _effective_clearance_mm(pl: PlacementItem, variant: MountingVariant | None) -> float:
    if pl.under_body_clearance_mm > 0.0:
        return pl.under_body_clearance_mm
    return variant.under_body_clearance_mm if variant is not None else 0.0


def _effective_support_rects_mm(
    pl: PlacementItem,
    variant: MountingVariant | None,
    board: BoardSpec,
) -> list[RectMM]:
    if pl.occupied_support_rects_mm:
        return list(pl.occupied_support_rects_mm)
    if variant is not None and variant.support_rects_mm:
        return [
            gk.transform_local_rect_to_board_mm(sr, pl.origin, pl.rotation, board)
            for sr in variant.support_rects_mm
        ]
    return list(pl.occupied_body_rects_mm)


def _confirmed_single_pad_ties(
    netlist: CanonicalNetlist, routing: RoutingSolution
) -> list[tuple[frozenset[str], GridPoint, NetTieDef]]:
    realization_by_id = {r.tie_id: r for r in routing.net_tie_realizations}
    result: list[tuple[frozenset[str], GridPoint, NetTieDef]] = []
    for tie in netlist.net_ties:
        if tie.confirmed_by_user and tie.implementation == "single_pad_bridge":
            real = realization_by_id.get(tie.tie_id)
            pad = real.pad if (real is not None and real.pad is not None) else tie.anchor_pad
            if pad is not None:
                result.append((frozenset(tie.connected_nets), pad, tie))
    return result


def _is_exempt_single_pad_contact(
    net_a: str,
    net_b: str,
    pt: GridPoint,
    single_pad_ties: Sequence[tuple[frozenset[str], GridPoint, NetTieDef]],
) -> bool:
    for net_set, anchor_pad, _ in single_pad_ties:
        if pt == anchor_pad and net_a in net_set and net_b in net_set:
            return True
    return False


def _sub_segments_mm(seg: PhysicalSegment, board: BoardSpec) -> list[tuple[PointMM, PointMM]]:
    pts = [gk.grid_to_mm(wp, board) for wp in seg.waypoints]
    return [(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]


def run_geometry_drc(
    board: BoardSpec,
    netlist: CanonicalNetlist,
    parts: Mapping[str, PartDefinition],
    footprints: Mapping[str, FootprintDef],
    constraints: DesignConstraints,
    placements: Sequence[PlacementItem],
    routing: RoutingSolution,
    state: ProjectedBoardState,
) -> list[DrcViolation]:
    """Layer 1: Geometry DRC (bounds, overlaps, hole capacity, bare clearance, insulated stack)."""
    vf = _ViolationFactory()
    violations: list[DrcViolation] = []
    tol = board.manufacturing_tolerance_mm + 1e-6
    single_pad_ties = _confirmed_single_pad_ties(netlist, routing)
    net_clearance = {
        n.net_id: (n.electrical_spec.min_clearance_mm if n.electrical_spec and n.electrical_spec.min_clearance_mm is not None else 0.0)
        for n in netlist.nets
    }

    # 1. Placement bounds, mounting holes, keepout zones
    for pl in placements:
        for lpin, pt in pl.pin_grid_map.items():
            if not gk.is_in_bounds(pt, board):
                violations.append(
                    vf.make(
                        code="out_of_bounds",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="geometry",
                        risk_origin="actual_contact",
                        category="bounds",
                        message=f"{pl.refdes}.{lpin} at {pt} is outside board {board.cols}x{board.rows}",
                        coords=[pt],
                        involved_refdes=[pl.refdes],
                    )
                )
            elif any(gk.in_grid_rect(pt, kz) for kz in board.keepout_zones):
                violations.append(
                    vf.make(
                        code="keepout_zone_conflict",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="geometry",
                        risk_origin="actual_contact",
                        category="keepout",
                        message=f"{pl.refdes}.{lpin} at {pt} lands inside a board keepout zone",
                        coords=[pt],
                        involved_refdes=[pl.refdes],
                    )
                )

        # Check non-overhang body edges against board_size_mm
        overhang_edge = gk.side_to_board_edge(pl.board_access_edge)
        for rect in pl.occupied_body_rects_mm:
            exceeds = (
                (rect.x_min < -tol and overhang_edge != "left")
                or (rect.x_max > board.board_size_mm.width_mm + tol and overhang_edge != "right")
                or (rect.y_min < -tol and overhang_edge != "top")
                or (rect.y_max > board.board_size_mm.height_mm + tol and overhang_edge != "bottom")
            )
            if exceeds:
                violations.append(
                    vf.make(
                        code="out_of_bounds",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="geometry",
                        risk_origin="actual_contact",
                        category="bounds",
                        message=f"Component {pl.refdes} body {rect} extends outside board dimensions",
                        coords=[pl.origin],
                        involved_refdes=[pl.refdes],
                    )
                )
                break

    # 2. Routing bounds, endpoint consistency & keepout zones
    for tr in routing.bottom_bare_traces:
        if tr.start_pad != tr.path_points[0] or tr.end_pad != tr.path_points[-1]:
            violations.append(
                vf.make(
                    code="routing_endpoint_mismatch",
                    severity="error",
                    action_level="blocking_error",
                    drc_layer="geometry",
                    risk_origin="actual_contact",
                    category="routing_integrity",
                    message=(
                        f"BottomBareTrace {tr.trace_id} endpoints ({tr.start_pad}->{tr.end_pad}) "
                        f"contradict path_points ({tr.path_points[0]}->{tr.path_points[-1]})"
                    ),
                    coords=[tr.start_pad, tr.end_pad, tr.path_points[0], tr.path_points[-1]],
                    involved_nets=[tr.net_id],
                )
            )
    for br in routing.bent_lead_bridges:
        if br.target_pad != br.path_points[-1]:
            violations.append(
                vf.make(
                    code="routing_endpoint_mismatch",
                    severity="error",
                    action_level="blocking_error",
                    drc_layer="geometry",
                    risk_origin="actual_contact",
                    category="routing_integrity",
                    message=(
                        f"BentLeadBridge {br.bridge_id} target_pad ({br.target_pad}) "
                        f"contradicts path_points[-1] ({br.path_points[-1]})"
                    ),
                    coords=[br.target_pad, br.path_points[-1]],
                    involved_refdes=[br.source_refdes],
                    involved_nets=[br.net_id],
                )
            )
    for jp in routing.top_insulated_jumpers:
        if jp.start_hole != jp.waypoints[0] or jp.end_hole != jp.waypoints[-1]:
            violations.append(
                vf.make(
                    code="routing_endpoint_mismatch",
                    severity="error",
                    action_level="blocking_error",
                    drc_layer="geometry",
                    risk_origin="actual_contact",
                    category="routing_integrity",
                    message=(
                        f"TopInsulatedJumper {jp.jumper_id} endpoints ({jp.start_hole}->{jp.end_hole}) "
                        f"contradict waypoints ({jp.waypoints[0]}->{jp.waypoints[-1]})"
                    ),
                    coords=[jp.start_hole, jp.end_hole, jp.waypoints[0], jp.waypoints[-1]],
                    involved_nets=[jp.net_id],
                )
            )
    for wire in routing.bottom_insulated_wires:
        if wire.start_pad != wire.waypoints[0] or wire.end_pad != wire.waypoints[-1]:
            violations.append(
                vf.make(
                    code="routing_endpoint_mismatch",
                    severity="error",
                    action_level="blocking_error",
                    drc_layer="geometry",
                    risk_origin="actual_contact",
                    category="routing_integrity",
                    message=(
                        f"BottomInsulatedWire {wire.wire_id} endpoints ({wire.start_pad}->{wire.end_pad}) "
                        f"contradict waypoints ({wire.waypoints[0]}->{wire.waypoints[-1]})"
                    ),
                    coords=[wire.start_pad, wire.end_pad, wire.waypoints[0], wire.waypoints[-1]],
                    involved_nets=[wire.net_id],
                )
            )

    for seg in state.segments:
        for wp in seg.waypoints:
            if not gk.is_in_bounds(wp, board):
                violations.append(
                    vf.make(
                        code="out_of_bounds",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="geometry",
                        risk_origin="actual_contact",
                        category="bounds",
                        message=f"Segment {seg.source_routing_id} waypoint {wp} is out of board bounds",
                        coords=[wp],
                        involved_nets=[seg.net_id],
                    )
                )
            elif seg.layer == "top_insulated" and wp in (seg.waypoints[0], seg.waypoints[-1]):
                if any(gk.in_grid_rect(wp, kz) for kz in board.keepout_zones):
                    violations.append(
                        vf.make(
                            code="keepout_zone_conflict",
                            severity="error",
                            action_level="blocking_error",
                            drc_layer="geometry",
                            risk_origin="actual_contact",
                            category="keepout",
                            message=f"Top jumper {seg.source_routing_id} hole {wp} is inside a keepout zone",
                            coords=[wp],
                            involved_nets=[seg.net_id],
                        )
                    )

    # 3. Pairwise component body, courtyard, and clearance_keepout_mm overlaps
    # Strictly planar 2D "one cell, one component" high-wall rule: no 2.5D nesting under socketed modules.
    comp_by_refdes = {c.refdes: c for c in netlist.components}
    keepout_by_refdes: dict[str, RectMM] = {}
    variant_by_refdes: dict[str, MountingVariant | None] = {}
    for pl in placements:
        variant = _get_placement_variant(pl, comp_by_refdes, footprints)
        variant_by_refdes[pl.refdes] = variant
        if variant is not None and variant.clearance_keepout_mm is not None:
            keepout_by_refdes[pl.refdes] = gk.transform_local_rect_to_board_mm(
                variant.clearance_keepout_mm, pl.origin, pl.rotation, board
            )

    for i in range(len(placements)):
        for j in range(i + 1, len(placements)):
            pa = placements[i]
            pb = placements[j]

            if gk.rect_sets_overlap(pa.occupied_body_rects_mm, pb.occupied_body_rects_mm):
                violations.append(
                    vf.make(
                        code="body_overlap",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="geometry",
                        risk_origin="actual_contact",
                        category="collision",
                        message=f"Component body collision between {pa.refdes} and {pb.refdes}",
                        coords=[pa.origin, pb.origin],
                        involved_refdes=[pa.refdes, pb.refdes],
                    )
                )
            elif gk.rects_overlap(pa.occupied_courtyard_mm, pb.occupied_courtyard_mm):
                violations.append(
                    vf.make(
                        code="courtyard_overlap",
                        severity="warning",
                        action_level="advisory",
                        drc_layer="geometry",
                        risk_origin="process_congestion",
                        category="courtyard",
                        message=f"Courtyard proximity warning between {pa.refdes} and {pb.refdes}",
                        coords=[pa.origin, pb.origin],
                        involved_refdes=[pa.refdes, pb.refdes],
                    )
                )

            ka = keepout_by_refdes.get(pa.refdes)
            kb = keepout_by_refdes.get(pb.refdes)
            if (ka is not None and gk.rect_sets_overlap([ka], pb.occupied_body_rects_mm)) or (
                kb is not None and gk.rect_sets_overlap([kb], pa.occupied_body_rects_mm)
            ):
                violations.append(
                    vf.make(
                        code="clearance_keepout_conflict",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="geometry",
                        risk_origin="actual_contact",
                        category="keepout",
                        message=f"Clearance keepout conflict between {pa.refdes} and {pb.refdes}",
                        coords=[pa.origin, pb.origin],
                        involved_refdes=[pa.refdes, pb.refdes],
                    )
                )

    # 3b. Bare pin-header alligator-clip safety rules:
    #   (1) A contiguous bare_clip header strip may carry at most 1 connected net.
    #   (2) Different-net pins involving any bare_clip header must have Chebyshev distance >= 3
    #       (at least 2 empty perfboard holes, >= 7.62mm center-to-center).
    pin_net_by_ref_lp: dict[tuple[str, str], str] = {}
    for net in netlist.nets:
        for node in net.nodes:
            pin_net_by_ref_lp[(node.refdes, node.logical_pin)] = net.net_id

    header_pin_entries: list[tuple[PlacementItem, ComponentInstance, list[tuple[str, GridPoint, str]]]] = []
    for pl in placements:
        comp = comp_by_refdes.get(pl.refdes)
        if comp is None or comp.footprint_id not in footprints:
            continue
        fp = footprints[comp.footprint_id]
        if fp.category != "header":
            continue
        nc_set = set(comp.nc_pins)
        connected_pins: list[tuple[str, GridPoint, str]] = []
        distinct_nets: list[str] = []
        for lpin, pt in pl.pin_grid_map.items():
            if lpin in nc_set:
                continue
            nid = pin_net_by_ref_lp.get((pl.refdes, lpin))
            if nid is None:
                continue
            connected_pins.append((lpin, pt, nid))
            if nid not in distinct_nets:
                distinct_nets.append(nid)
        header_pin_entries.append((pl, comp, connected_pins))

        if comp.header_interface_mode == "bare_clip" and len(distinct_nets) > 1:
            violations.append(
                vf.make(
                    code="bare_header_mixed_nets",
                    severity="error",
                    action_level="blocking_error",
                    drc_layer="geometry",
                    risk_origin="actual_contact",
                    category="header_clearance",
                    message=(
                        f"Bare pin header {pl.refdes} ({comp.footprint_id}) carries multiple nets "
                        f"({', '.join(distinct_nets)}) on contiguous 2.54mm pins; alligator clips can short adjacent pins"
                    ),
                    coords=[pt for _, pt, _ in connected_pins],
                    involved_refdes=[pl.refdes],
                    involved_nets=distinct_nets,
                    fix_hint=(
                        "Split into single-net headers (e.g. header_1x1) spaced >= 2 empty holes (7.62mm) apart, "
                        "or set header_interface_mode='mated_plug' if using an insulated housing plug"
                    ),
                )
            )

    for i in range(len(header_pin_entries)):
        pl_a, comp_a, pins_a = header_pin_entries[i]
        for j in range(i + 1, len(header_pin_entries)):
            pl_b, comp_b, pins_b = header_pin_entries[j]
            if comp_a.header_interface_mode != "bare_clip" and comp_b.header_interface_mode != "bare_clip":
                continue
            closest: tuple[int, GridPoint, GridPoint, str, str] | None = None
            for _, pta, na in pins_a:
                for _, ptb, nb in pins_b:
                    if na == nb:
                        continue
                    cheb = max(abs(pta.x - ptb.x), abs(pta.y - ptb.y))
                    if cheb < BARE_HEADER_MIN_CHEBYSHEV_GRIDS:
                        if closest is None or cheb < closest[0]:
                            closest = (cheb, pta, ptb, na, nb)
            if closest is not None:
                cheb, pta, ptb, na, nb = closest
                empty_holes = max(0, cheb - 1)
                req_empty = BARE_HEADER_MIN_CHEBYSHEV_GRIDS - 1
                req_mm = BARE_HEADER_MIN_CHEBYSHEV_GRIDS * board.pitch_mm
                violations.append(
                    vf.make(
                        code="bare_header_insufficient_clearance",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="geometry",
                        risk_origin="actual_contact",
                        category="header_clearance",
                        message=(
                            f"Bare pin headers {pl_a.refdes} ({na}) and {pl_b.refdes} ({nb}) have only "
                            f"{empty_holes} empty hole(s) separation (Chebyshev={cheb} grids); "
                            f"must leave >= {req_empty} empty holes (>={req_mm:.2f}mm) for alligator-clip safety"
                        ),
                        coords=[pta, ptb],
                        involved_refdes=[pl_a.refdes, pl_b.refdes],
                        involved_nets=[na, nb],
                        fix_hint=(
                            f"Move {pl_a.refdes} or {pl_b.refdes} so different-net bare header pins have "
                            f"Chebyshev distance >= {BARE_HEADER_MIN_CHEBYSHEV_GRIDS} grids (>= {req_empty} empty holes)"
                        ),
                    )
                )

    # 4. Locked placement compliance
    for lp in constraints.locked_placements:
        pl = state.placement_by_refdes.get(lp.refdes)
        swap_mismatch = (
            pl is not None
            and lp.pin_swap_map is not None
            and normalize_pin_swap_map(pl.pin_swap_map) != normalize_pin_swap_map(lp.pin_swap_map)
        )
        if (
            pl is None
            or pl.origin != lp.origin
            or pl.rotation != lp.rotation
            or pl.variant_id != lp.variant_id
            or swap_mismatch
        ):
            msg = (
                f"Locked placement pin_swap_map violated for {lp.refdes}"
                if swap_mismatch
                else f"Locked placement constraint violated for {lp.refdes}"
            )
            violations.append(
                vf.make(
                    code="locked_placement_violation",
                    severity="error",
                    action_level="blocking_error",
                    drc_layer="geometry",
                    risk_origin="actual_contact",
                    category="locked_constraint",
                    message=msg,
                    coords=[lp.origin],
                    involved_refdes=[lp.refdes],
                )
            )

    # 5. Single-hole capacity <= 1
    for pt, occs in state.hole_occupants.items():
        if len(occs) > board.hole_capacity_default:
            violations.append(
                vf.make(
                    code="hole_overload",
                    severity="error",
                    action_level="blocking_error",
                    drc_layer="geometry",
                    risk_origin="actual_contact",
                    category="hole_capacity",
                    message=f"Hole {pt} has {len(occs)} mechanical occupants (capacity {board.hole_capacity_default})",
                    coords=[pt],
                )
            )

    # 5b. TestPointPad physical occupancy, body clearance, and net membership checks
    if routing.test_point_pads:
        mounting_set = set(board.mounting_holes)

        def _is_forbidden_tp_hole(pt: GridPoint) -> bool:
            return pt in mounting_set or any(
                kz.x_min <= pt.x <= kz.x_max and kz.y_min <= pt.y <= kz.y_max
                for kz in board.keepout_zones
            )

        gnd_net_ids = {n.net_id for n in netlist.nets if n.net_class == "ground"}
        all_comp_bodies = [(pl.refdes, rect) for pl in placements for rect in pl.occupied_body_rects_mm]
        for tp in routing.test_point_pads:
            if not gk.is_in_bounds(tp.pad, board) or tp.net_id not in state.pad_nets.get(tp.pad, set()):
                violations.append(
                    vf.make(
                        code="test_point_net_mismatch",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="geometry",
                        risk_origin="actual_contact",
                        category="test_point",
                        message=f"TestPointPad {tp.label!r} at {tp.pad} is out of bounds or not electrically connected to net {tp.net_id!r}",
                        coords=[tp.pad],
                        involved_nets=[tp.net_id],
                    )
                )
            if tp.realization_mode == "dedicated_pin":
                if _is_forbidden_tp_hole(tp.pad) or len(state.hole_occupants.get(tp.pad, [])) > board.hole_capacity_default:
                    violations.append(
                        vf.make(
                            code="test_point_hole_conflict",
                            severity="error",
                            action_level="blocking_error",
                            drc_layer="geometry",
                            risk_origin="actual_contact",
                            category="hole_capacity",
                            message=(
                                f"Dedicated TestPointPad {tp.label!r} at {tp.pad} conflicts with a forbidden or "
                                f"already-occupied through-hole ({len(state.hole_occupants.get(tp.pad, []))} occupants)"
                            ),
                            coords=[tp.pad],
                            involved_nets=[tp.net_id],
                            fix_hint="Relocate dedicated test pin to an unoccupied hole on the net or use probe_existing_pad mode",
                        )
                    )
                if gk.is_in_bounds(tp.pad, board):
                    tp_mm = gk.grid_to_mm(tp.pad, board)
                    tp_box = RectMM(
                        x_min=tp_mm.x_mm - 0.65,
                        y_min=tp_mm.y_mm - 0.65,
                        x_max=tp_mm.x_mm + 0.65,
                        y_max=tp_mm.y_mm + 0.65,
                    )
                    for ref_b, body_r in all_comp_bodies:
                        if gk.rects_overlap(tp_box, body_r):
                            violations.append(
                                vf.make(
                                    code="test_point_body_conflict",
                                    severity="error",
                                    action_level="blocking_error",
                                    drc_layer="geometry",
                                    risk_origin="actual_contact",
                                    category="collision",
                                    message=f"Dedicated TestPointPad {tp.label!r} at {tp.pad} collides with component body {ref_b}",
                                    coords=[tp.pad],
                                    involved_refdes=[ref_b],
                                    involved_nets=[tp.net_id],
                                )
                            )
                            break

            if tp.paired_gnd_pad is not None:
                if not gk.is_in_bounds(tp.paired_gnd_pad, board) or not (
                    state.pad_nets.get(tp.paired_gnd_pad, set()) & gnd_net_ids
                ):
                    violations.append(
                        vf.make(
                            code="test_point_gnd_mismatch",
                            severity="error",
                            action_level="blocking_error",
                            drc_layer="geometry",
                            risk_origin="actual_contact",
                            category="test_point",
                            message=f"TestPointPad {tp.label!r} paired_gnd_pad {tp.paired_gnd_pad} is not on a ground net",
                            coords=[tp.paired_gnd_pad],
                        )
                    )
                elif tp.paired_gnd_mode == "dedicated_pin":
                    if (
                        _is_forbidden_tp_hole(tp.paired_gnd_pad)
                        or len(state.hole_occupants.get(tp.paired_gnd_pad, [])) > board.hole_capacity_default
                    ):
                        violations.append(
                            vf.make(
                                code="test_point_hole_conflict",
                                severity="error",
                                action_level="blocking_error",
                                drc_layer="geometry",
                                risk_origin="actual_contact",
                                category="hole_capacity",
                                message=(
                                    f"Dedicated GND test pin for {tp.label!r} at {tp.paired_gnd_pad} conflicts with a "
                                    f"forbidden or already-occupied through-hole"
                                ),
                                coords=[tp.paired_gnd_pad],
                            )
                        )
                    gp_mm = gk.grid_to_mm(tp.paired_gnd_pad, board)
                    gp_box = RectMM(
                        x_min=gp_mm.x_mm - 0.65,
                        y_min=gp_mm.y_mm - 0.65,
                        x_max=gp_mm.x_mm + 0.65,
                        y_max=gp_mm.y_mm + 0.65,
                    )
                    for ref_b, body_r in all_comp_bodies:
                        if gk.rects_overlap(gp_box, body_r):
                            violations.append(
                                vf.make(
                                    code="test_point_body_conflict",
                                    severity="error",
                                    action_level="blocking_error",
                                    drc_layer="geometry",
                                    risk_origin="actual_contact",
                                    category="collision",
                                    message=f"Dedicated GND test pin for {tp.label!r} at {tp.paired_gnd_pad} collides with component body {ref_b}",
                                    coords=[tp.paired_gnd_pad],
                                    involved_refdes=[ref_b],
                                )
                            )
                            break

    # 6. Bare conductor crossing & capsule clearance
    bare_segs = [s for s in state.segments if s.layer in ("bottom_bare", "bottom_bent_lead")]
    for i in range(len(bare_segs)):
        for j in range(i + 1, len(bare_segs)):
            sa = bare_segs[i]
            sb = bare_segs[j]
            if sa.net_id == sb.net_id:
                continue
            ra = sa.width_or_diameter_mm / 2.0
            rb = sb.width_or_diameter_mm / 2.0
            req = max(
                sa.required_clearance_mm,
                sb.required_clearance_mm,
                net_clearance.get(sa.net_id, 0.0),
                net_clearance.get(sb.net_id, 0.0),
            )
            subs_a = _sub_segments_mm(sa, board)
            subs_b = _sub_segments_mm(sb, board)
            min_dist = min(
                gk.segment_to_segment_distance_mm(a1, a2, b1, b2)
                for a1, a2 in subs_a
                for b1, b2 in subs_b
            )
            # Check if the only contact is an exempted single_pad_bridge anchor_pad
            if min_dist <= ra + rb + 1e-6:
                shared_pts = set(gk.expand_ortho_grid_path(sa.waypoints)) & set(
                    gk.expand_ortho_grid_path(sb.waypoints)
                )
                if len(shared_pts) == 1 and _is_exempt_single_pad_contact(
                    sa.net_id, sb.net_id, next(iter(shared_pts)), single_pad_ties
                ):
                    continue
                violations.append(
                    vf.make(
                        code="bare_conductor_crossing",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="geometry",
                        risk_origin="actual_contact",
                        category="bare_clearance",
                        message=f"Bare conductor contact/crossing between {sa.source_routing_id} ({sa.net_id}) and {sb.source_routing_id} ({sb.net_id})",
                        coords=list(shared_pts) or [sa.waypoints[0], sb.waypoints[0]],
                        involved_nets=[sa.net_id, sb.net_id],
                    )
                )
            elif min_dist < ra + rb + req - 1e-6:
                # Ignore legitimate single_pad_bridge approach near anchor_pad
                shared_pts = set(gk.expand_ortho_grid_path(sa.waypoints)) & set(
                    gk.expand_ortho_grid_path(sb.waypoints)
                )
                if shared_pts and all(
                    _is_exempt_single_pad_contact(sa.net_id, sb.net_id, p, single_pad_ties) for p in shared_pts
                ):
                    continue
                violations.append(
                    vf.make(
                        code="bare_conductor_clearance",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="geometry",
                        risk_origin="routing_introduced",
                        category="bare_clearance",
                        message=(
                            f"Bare conductor clearance {min_dist - ra - rb:.2f}mm < required {req:.2f}mm "
                            f"between {sa.source_routing_id} ({sa.net_id}) and {sb.source_routing_id} ({sb.net_id})"
                        ),
                        coords=[sa.waypoints[0], sb.waypoints[0]],
                        involved_nets=[sa.net_id, sb.net_id],
                    )
                )

    # 7. Insulated wire stacking count & total height limits (discrete segment + interval scan)
    # Top insulated jumpers are strictly planar (max 1 layer: zero crossing or overlapping).
    craft = constraints.craft_preferences
    for layer_name, max_h, max_wires in (
        ("top_insulated", craft.max_top_wire_stack_height_mm, 1),
        ("bottom_insulated", craft.max_bottom_wire_stack_height_mm, craft.max_stacked_insulated_wires),
    ):
        layer_segs = [s for s in state.segments if s.layer == layer_name]
        if len(layer_segs) < 2:
            continue
        stacks = gk.find_insulated_wire_stacks(
            [(s.waypoints, s.net_id, s.height_mm) for s in layer_segs],
            board,
        )
        for sample_pt, seg_indices, total_h in stacks:
            clique_segs = [layer_segs[k] for k in seg_indices]
            if len(clique_segs) > max_wires:
                violations.append(
                    vf.make(
                        code="insulated_stack_overload",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="geometry",
                        risk_origin="process_congestion",
                        category="wire_stacking",
                        message=(
                            f"{layer_name} has {len(clique_segs)} stacked/crossing wires at {sample_pt}, "
                            f"exceeding limit {max_wires}"
                        ),
                        coords=[sample_pt],
                        involved_nets=sorted({s.net_id for s in clique_segs}),
                    )
                )
            if total_h > max_h + 1e-6:
                violations.append(
                    vf.make(
                        code="insulated_stack_height_exceeded",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="geometry",
                        risk_origin="process_congestion",
                        category="wire_stacking",
                        message=(
                            f"{layer_name} total stack height {total_h:.2f}mm at {sample_pt} "
                            f"exceeds limit {max_h:.2f}mm"
                        ),
                        coords=[sample_pt],
                        involved_nets=sorted({s.net_id for s in clique_segs}),
                    )
                )

    # 8. Confirmed functional group isolation rules (pin-grid Manhattan distance)
    group_by_id = {g.group_id: g for g in constraints.functional_groups}
    for ir in constraints.isolation_rules:
        if not ir.confirmed_by_user:
            continue
        ga = group_by_id.get(ir.group_a_id)
        gb = group_by_id.get(ir.group_b_id)
        if ga is None or gb is None:
            continue
        pts_a = [
            pt
            for ref in ga.member_refdes
            if ref in state.placement_by_refdes
            for pt in state.placement_by_refdes[ref].pin_grid_map.values()
        ]
        pts_b = [
            pt
            for ref in gb.member_refdes
            if ref in state.placement_by_refdes
            for pt in state.placement_by_refdes[ref].pin_grid_map.values()
        ]
        if not pts_a or not pts_b:
            continue
        best_dist: int | None = None
        best_pair: list[GridPoint] = []
        for pa in pts_a:
            for pb in pts_b:
                d = gk.manhattan_distance(pa, pb)
                if best_dist is None or d < best_dist:
                    best_dist = d
                    best_pair = [pa, pb]
        if best_dist is not None and best_dist < ir.min_gap_grids:
            violations.append(
                vf.make(
                    code="isolation_gap_violation",
                    severity="warning",
                    action_level="confirm_required",
                    drc_layer="geometry",
                    risk_origin="process_congestion",
                    category="isolation",
                    message=(
                        f"Isolation gap between {ir.group_a_id} and {ir.group_b_id} is "
                        f"{best_dist} grids (< required {ir.min_gap_grids})"
                    ),
                    coords=best_pair,
                    involved_refdes=sorted(set(ga.member_refdes) | set(gb.member_refdes)),
                )
            )

    # 9. Net routing rules: forbid_top_jumper, forbid_bottom_ok_wire, max_length_grids
    for nr in constraints.net_routing_rules:
        if nr.forbid_top_jumper:
            top_jps = [jp for jp in routing.top_insulated_jumpers if jp.net_id == nr.net_id]
            if top_jps:
                violations.append(
                    vf.make(
                        code="net_forbid_top_jumper",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="geometry",
                        risk_origin="process_congestion",
                        category="net_rule",
                        message=f"Net {nr.net_id} forbids top insulated jumpers (found {len(top_jps)})",
                        coords=[jp.start_hole for jp in top_jps[:4]],
                        involved_nets=[nr.net_id],
                    )
                )

        if nr.forbid_bottom_ok_wire:
            bot_oks = [w for w in routing.bottom_insulated_wires if w.net_id == nr.net_id]
            if bot_oks:
                violations.append(
                    vf.make(
                        code="net_forbid_bottom_ok_wire",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="geometry",
                        risk_origin="process_congestion",
                        category="net_rule",
                        message=f"Net {nr.net_id} forbids bottom insulated OK wires (found {len(bot_oks)})",
                        coords=[w.start_pad for w in bot_oks[:4]],
                        involved_nets=[nr.net_id],
                    )
                )

        if nr.max_length_grids is not None:
            total_grids = 0.0
            for tr in routing.bottom_bare_traces:
                if tr.net_id == nr.net_id:
                    for k in range(len(tr.path_points) - 1):
                        total_grids += gk.manhattan_distance(tr.path_points[k], tr.path_points[k + 1])
            for br in routing.bent_lead_bridges:
                if br.net_id == nr.net_id:
                    for k in range(len(br.path_points) - 1):
                        total_grids += gk.manhattan_distance(br.path_points[k], br.path_points[k + 1])
            for jp in routing.top_insulated_jumpers:
                if jp.net_id == nr.net_id:
                    pts = jp.waypoints if len(jp.waypoints) >= 2 else [jp.start_hole, jp.end_hole]
                    for k in range(len(pts) - 1):
                        total_grids += (
                            gk.euclidean_distance_mm(gk.grid_to_mm(pts[k], board), gk.grid_to_mm(pts[k + 1], board))
                            / board.pitch_mm
                        )
            for w in routing.bottom_insulated_wires:
                if w.net_id == nr.net_id:
                    pts = w.waypoints if len(w.waypoints) >= 2 else [w.start_pad, w.end_pad]
                    for k in range(len(pts) - 1):
                        total_grids += (
                            gk.euclidean_distance_mm(gk.grid_to_mm(pts[k], board), gk.grid_to_mm(pts[k + 1], board))
                            / board.pitch_mm
                        )
            if total_grids > nr.max_length_grids + 1e-6:
                violations.append(
                    vf.make(
                        code="net_max_length_exceeded",
                        severity="warning",
                        action_level="confirm_required",
                        drc_layer="geometry",
                        risk_origin="process_congestion",
                        category="net_rule",
                        message=(
                            f"Net {nr.net_id} routed length {total_grids:.2f} grids "
                            f"exceeds max_length_grids {nr.max_length_grids}"
                        ),
                        involved_nets=[nr.net_id],
                    )
                )

    return violations


def run_electrical_drc(
    board: BoardSpec,
    netlist: CanonicalNetlist,
    parts: Mapping[str, PartDefinition],
    placements: Sequence[PlacementItem],
    routing: RoutingSolution,
    state: ProjectedBoardState,
    constraints: DesignConstraints | None = None,
) -> list[DrcViolation]:
    """Layer 2: Electrical DRC with strict dual-graph NetTie & short/open checks."""
    vf = _ViolationFactory()
    violations: list[DrcViolation] = []

    for err_msg in find_structural_netlist_errors(netlist, parts):
        violations.append(
            vf.make(
                code="netlist_structural_error",
                severity="error",
                action_level="blocking_error",
                drc_layer="electrical",
                risk_origin="actual_contact",
                category="netlist_integrity",
                message=err_msg,
            )
        )

    conductive_graph = nx.Graph()
    for grp in board.preconnected_groups:
        for i in range(len(grp) - 1):
            conductive_graph.add_edge(grp[i], grp[i + 1])

    for pt in state.pad_nets:
        conductive_graph.add_node(pt)

    # Add internal shorted pin-group edges inside components (e.g., 4-pin tact switch 1-2 and 3-4)
    comp_by_refdes_elec = {c.refdes: c for c in netlist.components}
    for pl in placements:
        comp_e = comp_by_refdes_elec.get(pl.refdes)
        if comp_e is None or comp_e.part_def_id not in parts:
            continue
        pdef = parts[comp_e.part_def_id]
        for grp in pdef.internal_shorted_pin_groups:
            pts = [pl.pin_grid_map[lp] for lp in grp if lp in pl.pin_grid_map]
            for idx in range(len(pts) - 1):
                conductive_graph.add_edge(pts[idx], pts[idx + 1])

    for tr in routing.bottom_bare_traces:
        exp = gk.expand_ortho_grid_path(tr.path_points)
        for i in range(len(exp) - 1):
            conductive_graph.add_edge(exp[i], exp[i + 1])
    for br in routing.bent_lead_bridges:
        exp = gk.expand_ortho_grid_path(br.path_points)
        for i in range(len(exp) - 1):
            conductive_graph.add_edge(exp[i], exp[i + 1])
    for jp in routing.top_insulated_jumpers:
        conductive_graph.add_edge(jp.start_hole, jp.end_hole)
    for wire in routing.bottom_insulated_wires:
        conductive_graph.add_edge(wire.start_pad, wire.end_pad)

    component_terminal_graph = conductive_graph.copy()
    for tie in netlist.net_ties:
        if tie.confirmed_by_user and tie.implementation == "zero_ohm_resistor" and tie.bound_resistor_refdes:
            pl = state.placement_by_refdes.get(tie.bound_resistor_refdes)
            if pl is not None and len(pl.pin_grid_map) >= 2:
                pts = list(pl.pin_grid_map.values())
                component_terminal_graph.add_edge(pts[0], pts[1], tie_id=tie.tie_id)

    # Precompute pad sets per net
    pads_by_net: dict[str, set[GridPoint]] = {n.net_id: set() for n in netlist.nets}
    for pt, nets in state.pad_nets.items():
        for nid in nets:
            pads_by_net.setdefault(nid, set()).add(pt)

    single_pad_ties = _confirmed_single_pad_ties(netlist, routing)

    # Validate confirmed single_pad_bridge ties
    for net_set, anchor_pad, tie in single_pad_ties:
        for nid in tie.connected_nets:
            if nid not in state.pad_nets.get(anchor_pad, set()):
                violations.append(
                    vf.make(
                        code="net_tie_open",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="electrical",
                        risk_origin="actual_contact",
                        category="net_tie",
                        message=f"single_pad_bridge {tie.tie_id} anchor {anchor_pad} is not connected to {nid}",
                        coords=[anchor_pad],
                        involved_nets=list(tie.connected_nets),
                    )
                )

    # Validate confirmed zero_ohm_resistor ties
    for tie in netlist.net_ties:
        if tie.confirmed_by_user and tie.implementation == "zero_ohm_resistor":
            pl = state.placement_by_refdes.get(tie.bound_resistor_refdes or "")
            if pl is None:
                violations.append(
                    vf.make(
                        code="net_tie_invalid",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="electrical",
                        risk_origin="actual_contact",
                        category="net_tie",
                        message=f"zero_ohm_resistor {tie.bound_resistor_refdes} for {tie.tie_id} is not placed",
                        involved_nets=list(tie.connected_nets),
                    )
                )
            else:
                r_nets = set()
                for pt in pl.pin_grid_map.values():
                    r_nets.update(state.pad_nets.get(pt, set()))
                if not set(tie.connected_nets).issubset(r_nets):
                    violations.append(
                        vf.make(
                            code="net_tie_open",
                            severity="error",
                            action_level="blocking_error",
                            drc_layer="electrical",
                            risk_origin="actual_contact",
                            category="net_tie",
                            message=f"0-ohm resistor {pl.refdes} does not bridge all nets of {tie.tie_id}",
                            coords=list(pl.pin_grid_map.values()),
                            involved_refdes=[pl.refdes],
                            involved_nets=list(tie.connected_nets),
                        )
                    )

    # Short-circuit check between every pair of distinct nets
    net_ids = [n.net_id for n in netlist.nets]
    for i in range(len(net_ids)):
        for j in range(i + 1, len(net_ids)):
            na, nb = net_ids[i], net_ids[j]
            pads_a = pads_by_net.get(na, set())
            pads_b = pads_by_net.get(nb, set())
            if not pads_a or not pads_b:
                continue

            matching_ties = [
                anchor for net_set, anchor, _ in single_pad_ties if na in net_set and nb in net_set
            ]
            if matching_ties:
                anchor = matching_ties[0]
                g_wo_anchor = conductive_graph.copy()
                if anchor in g_wo_anchor:
                    g_wo_anchor.remove_node(anchor)
                other_a = pads_a - {anchor}
                other_b = pads_b - {anchor}
                short_pads = other_a & other_b
                if not short_pads:
                    for comp_nodes in nx.connected_components(g_wo_anchor):
                        if (comp_nodes & other_a) and (comp_nodes & other_b):
                            short_pads = (comp_nodes & other_a) | (comp_nodes & other_b)
                            break
                if short_pads:
                    violations.append(
                        vf.make(
                            code="short_circuit",
                            severity="error",
                            action_level="blocking_error",
                            drc_layer="electrical",
                            risk_origin="actual_contact",
                            category="short",
                            message=f"Short circuit between {na} and {nb} outside single_pad_bridge anchor {anchor}",
                            coords=sorted(short_pads, key=lambda p: (p.x, p.y))[:4],
                            involved_nets=[na, nb],
                        )
                    )
            else:
                # Zero copper exemption (including zero_ohm_resistor mode)
                short_pads = pads_a & pads_b
                if not short_pads:
                    for comp_nodes in nx.connected_components(conductive_graph):
                        if (comp_nodes & pads_a) and (comp_nodes & pads_b):
                            short_pads = (comp_nodes & pads_a) | (comp_nodes & pads_b)
                            break
                if short_pads:
                    violations.append(
                        vf.make(
                            code="short_circuit",
                            severity="error",
                            action_level="blocking_error",
                            drc_layer="electrical",
                            risk_origin="actual_contact",
                            category="short",
                            message=f"Electrical short circuit between {na} and {nb}",
                            coords=sorted(short_pads, key=lambda p: (p.x, p.y))[:4],
                            involved_nets=[na, nb],
                        )
                    )

    # Open-circuit check for all normal nets + unrouted_nets
    tp_net_ids = (
        {tp.net_id for tp in constraints.test_points} if constraints is not None else set()
    )
    open_nets_reported: set[str] = set()
    for net in netlist.nets:
        if net.net_status == "single_pin_floating":
            pin_pts = [
                state.placement_by_refdes[node.refdes].pin_grid_map[node.logical_pin]
                for node in net.nodes
                if node.refdes in state.placement_by_refdes
                and node.logical_pin in state.placement_by_refdes[node.refdes].pin_grid_map
            ]
            if (
                net.net_class in ("power", "ground")
                and not net.external_supply_confirmed
                and net.net_id not in tp_net_ids
            ):
                violations.append(
                    vf.make(
                        code="single_pin_floating_power_net",
                        severity="warning",
                        action_level="confirm_required",
                        drc_layer="electrical",
                        risk_origin="process_congestion",
                        category="floating_net",
                        message=(
                            f"Power/ground net {net.net_id} has only 1 connected pin and no confirmed "
                            "external supply (set external_supply_confirmed=True or add a power header/TestPointReq)"
                        ),
                        coords=pin_pts,
                        involved_nets=[net.net_id],
                    )
                )
            else:
                violations.append(
                    vf.make(
                        code="single_pin_floating_net",
                        severity="info",
                        action_level="advisory",
                        drc_layer="electrical",
                        risk_origin="package_inherent",
                        category="floating_net",
                        message=f"Net {net.net_id} is a single-pin floating/test net",
                        coords=pin_pts,
                        involved_nets=[net.net_id],
                    )
                )
            continue

        pin_pts: list[GridPoint] = []
        missing = False
        for node in net.nodes:
            pl = state.placement_by_refdes.get(node.refdes)
            if pl is None or node.logical_pin not in pl.pin_grid_map:
                missing = True
            else:
                pin_pts.append(pl.pin_grid_map[node.logical_pin])

        if missing or len(pin_pts) < len(net.nodes):
            open_nets_reported.add(net.net_id)
            violations.append(
                vf.make(
                    code="open_circuit",
                    severity="error",
                    action_level="blocking_error",
                    drc_layer="electrical",
                    risk_origin="actual_contact",
                    category="open",
                    message=f"Net {net.net_id} has unplaced component pins",
                    coords=pin_pts,
                    involved_nets=[net.net_id],
                )
            )
            continue

        anchor = pin_pts[0]
        if anchor not in conductive_graph:
            disconnected = True
        else:
            comp_nodes = nx.node_connected_component(conductive_graph, anchor)
            disconnected = any(pt not in comp_nodes for pt in pin_pts[1:])

        if disconnected:
            open_nets_reported.add(net.net_id)
            violations.append(
                vf.make(
                    code="open_circuit",
                    severity="error",
                    action_level="blocking_error",
                    drc_layer="electrical",
                    risk_origin="actual_contact",
                    category="open",
                    message=f"Net {net.net_id} is not fully connected in conductive_graph",
                    coords=pin_pts,
                    involved_nets=[net.net_id],
                )
            )

    for unrouted in routing.unrouted_nets:
        if unrouted.net_id not in open_nets_reported:
            open_nets_reported.add(unrouted.net_id)
            violations.append(
                vf.make(
                    code="open_circuit",
                    severity="error",
                    action_level="blocking_error",
                    drc_layer="electrical",
                    risk_origin="actual_contact",
                    category="open",
                    message=f"Unrouted net {unrouted.net_id}: {unrouted.reason}",
                    involved_nets=[unrouted.net_id],
                )
            )

    # Confirmed grounding rules (forbidden connections & single_point_connection topology)
    if constraints is not None:
        for gr in constraints.grounding_rules:
            if not gr.confirmed_by_user:
                continue

            for na, nb in gr.forbidden_connections:
                pads_a = pads_by_net.get(na, set())
                pads_b = pads_by_net.get(nb, set())
                if not pads_a or not pads_b:
                    continue
                hit_pads = pads_a & pads_b
                if not hit_pads:
                    for comp_nodes in nx.connected_components(conductive_graph):
                        if (comp_nodes & pads_a) and (comp_nodes & pads_b):
                            hit_pads = (comp_nodes & pads_a) | (comp_nodes & pads_b)
                            break
                if hit_pads:
                    violations.append(
                        vf.make(
                            code="grounding_forbidden_connection",
                            severity="error",
                            action_level="blocking_error",
                            drc_layer="electrical",
                            risk_origin="actual_contact",
                            category="grounding",
                            message=f"Grounding rule forbids direct connection between {na} and {nb}",
                            coords=sorted(hit_pads, key=lambda p: (p.x, p.y))[:4],
                            involved_nets=[na, nb],
                        )
                    )

            if gr.topology == "single_point_connection" and len(gr.ground_nets) >= 2:
                gset = set(gr.ground_nets)
                matching_ties = [
                    tie
                    for tie in netlist.net_ties
                    if tie.confirmed_by_user and len(set(tie.connected_nets) & gset) >= 2
                ]
                if len(matching_ties) != 1:
                    violations.append(
                        vf.make(
                            code="grounding_topology_violation",
                            severity="warning",
                            action_level="confirm_required",
                            drc_layer="electrical",
                            risk_origin="process_congestion",
                            category="grounding",
                            message=(
                                f"single_point_connection grounding rule for {gr.ground_nets} expects "
                                f"exactly 1 confirmed NetTie bridge, found {len(matching_ties)}"
                            ),
                            involved_nets=list(gr.ground_nets),
                        )
                    )

    return violations


def run_soldering_drc(
    board: BoardSpec,
    netlist: CanonicalNetlist,
    parts: Mapping[str, PartDefinition],
    footprints: Mapping[str, FootprintDef],
    placements: Sequence[PlacementItem],
    routing: RoutingSolution,
    state: ProjectedBoardState,
    scoring_config: ScoringConfig,
) -> tuple[list[DrcViolation], int, int]:
    """Layer 3: Soldering DRC (3-tier solder-bridge risk, joint load, OK-wire count)."""
    vf = _ViolationFactory()
    violations: list[DrcViolation] = []
    single_pad_ties = _confirmed_single_pad_ties(netlist, routing)
    net_by_id = {n.net_id: n for n in netlist.nets}

    # 1. Package-inherent adjacent pins (info / advisory only)
    package_high_risk_pairs = 0
    comp_by_refdes_sold = {c.refdes: c for c in netlist.components}
    for pl in placements:
        comp_s = comp_by_refdes_sold.get(pl.refdes)
        pdef_s = parts.get(comp_s.part_def_id) if comp_s else None
        fp_s = footprints.get(comp_s.footprint_id) if comp_s else None
        sup_swap = is_symmetric_nonpolar_2pin(pdef_s, fp_s) if pdef_s else False
        pin_items = list(pl.pin_grid_map.items())
        for i in range(len(pin_items)):
            for j in range(i + 1, len(pin_items)):
                lpin_a, pt_a = pin_items[i]
                lpin_b, pt_b = pin_items[j]
                if gk.manhattan_distance(pt_a, pt_b) != 1:
                    continue
                na = state.pin_net_by_refdes_pin.get((pl.refdes, lpin_a))
                nb = state.pin_net_by_refdes_pin.get((pl.refdes, lpin_b))
                if not na or not nb or na == nb:
                    continue
                if (
                    na in net_by_id
                    and nb in net_by_id
                    and net_by_id[na].net_status == "single_pin_floating"
                    and net_by_id[nb].net_status == "single_pin_floating"
                ):
                    continue
                high_risk = any(
                    net_by_id[nid].net_class in ("power", "ground", "analog_sensitive")
                    for nid in (na, nb)
                    if nid in net_by_id
                )
                if high_risk:
                    package_high_risk_pairs += 1
                ppin_a = pl.pin_swap_map.get(lpin_a, lpin_a)
                ppin_b = pl.pin_swap_map.get(lpin_b, lpin_b)
                lbl_a = format_pin_label(pl.refdes, ppin_a, lpin_a, suppress_swap=sup_swap)
                lbl_b = format_pin_label(pl.refdes, ppin_b, lpin_b, suppress_swap=sup_swap)
                violations.append(
                    vf.make(
                        code="package_inherent_adjacent_pins",
                        severity="info",
                        action_level="advisory",
                        drc_layer="soldering",
                        risk_origin="package_inherent",
                        category="adjacent_pins",
                        message=(
                            f"Package-inherent adjacent pins {lbl_a} ({na}) and "
                            f"{lbl_b} ({nb}); verify no solder bridge with multimeter"
                        ),
                        coords=[pt_a, pt_b],
                        involved_refdes=[pl.refdes],
                        involved_nets=[na, nb],
                    )
                )

    # 2. Routing-introduced solder-bridge risk (warning / confirm_required)
    # Distinguish soldered / high-risk cells (pins, solder_bridge, trace/lead endpoints, T/cross junctions)
    # from unsoldered 0.5mm silver-wire pass-through empty holes.
    bare_routed_by_net: dict[str, set[GridPoint]] = {}
    bare_touch_count: dict[GridPoint, int] = {}
    solder_bridge_cells: set[GridPoint] = set()
    soldered_cells: set[GridPoint] = set(state.pin_pad_nets.keys())

    for tr in routing.bottom_bare_traces:
        exp_pts = gk.expand_ortho_grid_path(tr.path_points)
        bare_routed_by_net.setdefault(tr.net_id, set()).update(exp_pts)
        soldered_cells.add(tr.start_pad)
        soldered_cells.add(tr.end_pad)
        if exp_pts:
            soldered_cells.add(exp_pts[0])
            soldered_cells.add(exp_pts[-1])
        seen_tr = set(exp_pts)
        for pt in seen_tr:
            bare_touch_count[pt] = bare_touch_count.get(pt, 0) + 1
        if tr.routing_method == "solder_bridge":
            solder_bridge_cells.update(seen_tr)
            soldered_cells.update(seen_tr)

    for br in routing.bent_lead_bridges:
        exp_pts = gk.expand_ortho_grid_path(br.path_points)
        bare_routed_by_net.setdefault(br.net_id, set()).update(exp_pts)
        if exp_pts:
            soldered_cells.add(exp_pts[0])
            soldered_cells.add(exp_pts[-1])
        soldered_cells.add(br.target_pad)
        seen_br = set(exp_pts)
        for pt in seen_br:
            bare_touch_count[pt] = bare_touch_count.get(pt, 0) + 1

    for pt, cnt in bare_touch_count.items():
        if cnt >= 2:
            soldered_cells.add(pt)
    for pt, atts in state.solder_attachments.items():
        if len(atts) >= 2:
            soldered_cells.add(pt)

    pad_to_exposed_nets: dict[GridPoint, set[str]] = {}
    for nid, pts in bare_routed_by_net.items():
        for pt in pts:
            pad_to_exposed_nets.setdefault(pt, set()).add(nid)
    for pt, nets in state.pin_pad_nets.items():
        pad_to_exposed_nets.setdefault(pt, set()).update(nets)

    # Exclude pure pin-to-pin inherent adjacency (both pads are pins on the same component)
    same_comp_pin_pairs: set[frozenset[GridPoint]] = set()
    for pl in placements:
        pts = list(pl.pin_grid_map.values())
        for i in range(len(pts)):
            for j in range(i + 1, len(pts)):
                if gk.manhattan_distance(pts[i], pts[j]) == 1:
                    same_comp_pin_pairs.add(frozenset((pts[i], pts[j])))

    cand_pairs_by_nets: dict[tuple[str, str], set[tuple[GridPoint, GridPoint]]] = {}
    for na, bare_pts in sorted(bare_routed_by_net.items()):
        for pa in bare_pts:
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                pb = GridPoint(x=pa.x + dx, y=pa.y + dy)
                for nb in pad_to_exposed_nets.get(pb, ()):
                    if nb == na:
                        continue
                    pair = frozenset((pa, pb))
                    if pair in same_comp_pin_pairs:
                        continue
                    if _is_exempt_single_pad_contact(na, nb, pa, single_pad_ties) or _is_exempt_single_pad_contact(
                        na, nb, pb, single_pad_ties
                    ):
                        continue
                    if na < nb:
                        cand_pairs_by_nets.setdefault((na, nb), set()).add((pa, pb))
                    else:
                        cand_pairs_by_nets.setdefault((nb, na), set()).add((pb, pa))

    risk_pairs: set[tuple[str, str, frozenset[GridPoint]]] = set()
    for (n1, n2), directed_pairs in cand_pairs_by_nets.items():
        pair_list = list(directed_pairs)
        # Condition 1: both cells are soldered; Condition 2: either cell belongs to a solder_bridge
        for p1, p2 in pair_list:
            if (p1 in soldered_cells and p2 in soldered_cells) or (
                p1 in solder_bridge_cells or p2 in solder_bridge_cells
            ):
                risk_pairs.add((n1, n2, frozenset((p1, p2))))
        # Condition 3: >= 3 contiguous/adjacent 4-adjacent pairs along bare conductors for the same net pair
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
                        da = abs(a1.x - a2.x) + abs(a1.y - a2.y)
                        db = abs(b1.x - b2.x) + abs(b1.y - b2.y)
                        if (
                            max(abs(a1.x - a2.x), abs(a1.y - a2.y)) <= 1
                            and max(abs(b1.x - b2.x), abs(b1.y - b2.y)) <= 1
                            and (da + db) <= 2
                        ):
                            visited[j] = True
                            comp_idx.append(j)
                if len(comp_idx) >= 3:
                    for idx_c in comp_idx:
                        p1, p2 = pair_list[idx_c]
                        risk_pairs.add((n1, n2, frozenset((p1, p2))))

    for na, nb, pair in sorted(risk_pairs, key=lambda x: (x[0], x[1])):
        pts = sorted(pair, key=lambda p: (p.x, p.y))
        violations.append(
            vf.make(
                code="routing_solder_bridge_risk",
                severity="warning",
                action_level="confirm_required",
                drc_layer="soldering",
                risk_origin="routing_introduced",
                category="solder_bridge_risk",
                message=f"Parallel/adjacent bare traces {na} and {nb} at {pts[0]}~{pts[1]} introduce solder-bridge risk",
                coords=pts,
                involved_nets=[na, nb],
                fix_hint="Reroute one trace with >=1 grid gap or switch to bottom OK wire",
            )
        )

    # 3. Solder joint attachment load
    for pt, atts in state.solder_attachments.items():
        n_att = len(atts)
        if n_att > board.solder_joint_max_attachments:
            violations.append(
                vf.make(
                    code="solder_joint_overload",
                    severity="error",
                    action_level="blocking_error",
                    drc_layer="soldering",
                    risk_origin="process_congestion",
                    category="solder_joint_load",
                    message=f"SolderJoint at {pt} has {n_att} attachments, exceeding hard limit {board.solder_joint_max_attachments}",
                    coords=[pt],
                )
            )
        elif n_att >= scoring_config.critical_solder_attachments:
            violations.append(
                vf.make(
                    code="solder_joint_at_limit",
                    severity="warning",
                    action_level="confirm_required",
                    drc_layer="soldering",
                    risk_origin="process_congestion",
                    category="solder_joint_load",
                    message=f"SolderJoint at {pt} has {n_att} attachments (at critical limit {scoring_config.critical_solder_attachments})",
                    coords=[pt],
                )
            )

    # 4. Excessive bottom OK wires
    if len(routing.bottom_insulated_wires) > scoring_config.max_recommended_ok_wires:
        violations.append(
            vf.make(
                code="excessive_bottom_ok_wires",
                severity="warning",
                action_level="confirm_required",
                drc_layer="soldering",
                risk_origin="process_congestion",
                category="ok_wire_count",
                message=(
                    f"{len(routing.bottom_insulated_wires)} bottom OK wires exceed recommended "
                    f"limit {scoring_config.max_recommended_ok_wires}"
                ),
            )
        )

    # 5. Soldering iron access clearance (solder_access_zones)
    comp_by_refdes = {c.refdes: c for c in netlist.components}
    wire_pts_mm = [
        (wire, [gk.grid_to_mm(wp, board) for wp in wire.waypoints]) for wire in routing.bottom_insulated_wires
    ]
    for pl in placements:
        variant = _get_placement_variant(pl, comp_by_refdes, footprints)
        if variant is None or not variant.solder_access_zones:
            continue
        for zone in variant.solder_access_zones:
            pad_pt = gk.place_local_pin_to_grid(pl.origin, zone.pad_offset.x, zone.pad_offset.y, pl.rotation)
            pad_mm = gk.grid_to_mm(pad_pt, board)
            rot_side = gk.rotate_approach_cone_side(zone.approach_cone_side, pl.rotation)
            for other_pl in placements:
                if other_pl.refdes == pl.refdes:
                    continue
                if any(
                    gk.solder_access_zone_blocked_by_rect_mm(pad_mm, rot_side, zone.min_clear_radius_mm, rect)
                    for rect in other_pl.occupied_body_rects_mm
                ):
                    violations.append(
                        vf.make(
                            code="solder_access_blocked",
                            severity="warning",
                            action_level="confirm_required",
                            drc_layer="soldering",
                            risk_origin="process_congestion",
                            category="solder_access",
                            message=(
                                f"Soldering iron access for {pl.refdes} pad {pad_pt} "
                                f"is obstructed by {other_pl.refdes} body"
                            ),
                            coords=[pad_pt],
                            involved_refdes=[pl.refdes, other_pl.refdes],
                        )
                    )
            for wire, pts_mm in wire_pts_mm:
                if pad_pt in (wire.start_pad, wire.end_pad):
                    continue
                if any(
                    gk.solder_access_zone_blocked_by_segment_mm(
                        pad_mm, rot_side, zone.min_clear_radius_mm, pts_mm[k], pts_mm[k + 1]
                    )
                    for k in range(len(pts_mm) - 1)
                ):
                    violations.append(
                        vf.make(
                            code="solder_access_blocked",
                            severity="warning",
                            action_level="confirm_required",
                            drc_layer="soldering",
                            risk_origin="process_congestion",
                            category="solder_access",
                            message=(
                                f"Soldering iron access for {pl.refdes} pad {pad_pt} "
                                f"is obstructed by bottom OK wire {wire.wire_id}"
                            ),
                            coords=[pad_pt],
                            involved_refdes=[pl.refdes],
                            involved_nets=[wire.net_id],
                        )
                    )

    return violations, len(risk_pairs), package_high_risk_pairs


def run_craft_sequence_drc(
    board: BoardSpec,
    netlist: CanonicalNetlist,
    parts: Mapping[str, PartDefinition],
    footprints: Mapping[str, FootprintDef],
    placements: Sequence[PlacementItem],
    routing: RoutingSolution,
    state: ProjectedBoardState,
    soldering_guide: SolderingGuide | None = None,
) -> list[DrcViolation]:
    """Layer 4: Craft & sequence DRC (flush/adjustable jumper conflicts, bent-lead rules, DAG order)."""
    vf = _ViolationFactory()
    violations: list[DrcViolation] = []
    comp_by_refdes = {c.refdes: c for c in netlist.components}

    # 1. Top jumper vs ALL placed components (strict planar high-wall rule: body + pin holes + clearance_keepout_mm)
    # No exemptions for is_flush_mounted=False or under_body_clearance_mm > 0.
    pin_guard_half_mm = 0.9
    for jp in routing.top_insulated_jumpers:
        wps = jp.waypoints if len(jp.waypoints) >= 2 else [jp.start_hole, jp.end_hole]
        pts_mm = [gk.grid_to_mm(wp, board) for wp in wps]
        for pl in placements:
            comp = comp_by_refdes.get(pl.refdes)
            fp = footprints.get(comp.footprint_id) if (comp and comp.footprint_id in footprints) else None
            variant = _get_placement_variant(pl, comp_by_refdes, footprints)

            wall_rects: list[RectMM] = list(pl.occupied_body_rects_mm)
            for pin_pt in pl.pin_grid_map.values():
                pm = gk.grid_to_mm(pin_pt, board)
                wall_rects.append(
                    RectMM(
                        x_min=pm.x_mm - pin_guard_half_mm,
                        y_min=pm.y_mm - pin_guard_half_mm,
                        x_max=pm.x_mm + pin_guard_half_mm,
                        y_max=pm.y_mm + pin_guard_half_mm,
                    )
                )

            ko_rect: RectMM | None = None
            if variant is not None and variant.clearance_keepout_mm is not None:
                ko_rect = gk.transform_local_rect_to_board_mm(
                    variant.clearance_keepout_mm, pl.origin, pl.rotation, board
                )

            wall_hit = False
            ko_hit = False
            for i in range(len(pts_mm) - 1):
                p1, p2 = pts_mm[i], pts_mm[i + 1]
                if not wall_hit:
                    for rect in wall_rects:
                        if gk.segment_intersects_rect_mm(p1, p2, rect):
                            wall_hit = True
                            break
                if ko_rect is not None and not ko_hit:
                    if gk.segment_intersects_rect_mm(p1, p2, ko_rect):
                        ko_hit = True
                if wall_hit and (ko_rect is None or ko_hit):
                    break

            if wall_hit:
                if fp is not None and fp.is_adjustable:
                    code = "jumper_adjustable_conflict"
                    msg = f"Top jumper {jp.jumper_id} passes over adjustable component {pl.refdes}"
                else:
                    code = "jumper_flush_conflict"
                    msg = f"Top jumper {jp.jumper_id} collides with component body/pin high wall of {pl.refdes}"
                violations.append(
                    vf.make(
                        code=code,
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="craft_sequence",
                        risk_origin="actual_contact",
                        category="jumper_clearance",
                        message=msg,
                        coords=[jp.start_hole, jp.end_hole],
                        involved_refdes=[pl.refdes],
                        involved_nets=[jp.net_id],
                    )
                )
            elif ko_hit:
                violations.append(
                    vf.make(
                        code="clearance_keepout_conflict",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="craft_sequence",
                        risk_origin="actual_contact",
                        category="jumper_clearance",
                        message=f"Top jumper {jp.jumper_id} enters clearance_keepout_mm of {pl.refdes}",
                        coords=[jp.start_hole, jp.end_hole],
                        involved_refdes=[pl.refdes],
                        involved_nets=[jp.net_id],
                    )
                )

    # 2. Bare trace & bent lead orthogonality and bent-lead constraints
    for tr in routing.bottom_bare_traces:
        for i in range(len(tr.path_points) - 1):
            p1, p2 = tr.path_points[i], tr.path_points[i + 1]
            if p1.x != p2.x and p1.y != p2.y:
                violations.append(
                    vf.make(
                        code="bare_non_orthogonal",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="craft_sequence",
                        risk_origin="routing_introduced",
                        category="bend_geometry",
                        message=f"Bare trace {tr.trace_id} has diagonal segment {p1}->{p2}",
                        coords=[p1, p2],
                        involved_nets=[tr.net_id],
                    )
                )

    seen_bent_sources: set[tuple[str, str]] = set()
    for br in routing.bent_lead_bridges:
        key = (br.source_refdes, br.source_physical_pin)
        if key in seen_bent_sources:
            violations.append(
                vf.make(
                    code="bent_lead_branching",
                    severity="error",
                    action_level="blocking_error",
                    drc_layer="craft_sequence",
                    risk_origin="routing_introduced",
                    category="bent_lead",
                    message=f"Bent lead {br.source_refdes}.{br.source_physical_pin} cannot branch",
                    coords=[br.target_pad],
                    involved_refdes=[br.source_refdes],
                    involved_nets=[br.net_id],
                )
            )
        seen_bent_sources.add(key)

        # Verify bent-lead source_refdes & source_physical_pin actually match path_points[0] and net_id
        src_pl = state.placement_by_refdes.get(br.source_refdes)
        if src_pl is None:
            violations.append(
                vf.make(
                    code="bent_lead_source_mismatch",
                    severity="error",
                    action_level="blocking_error",
                    drc_layer="craft_sequence",
                    risk_origin="actual_contact",
                    category="bent_lead",
                    message=f"BentLeadBridge {br.bridge_id} source_refdes {br.source_refdes} is not placed",
                    coords=[br.path_points[0]],
                    involved_refdes=[br.source_refdes],
                    involved_nets=[br.net_id],
                )
            )
        else:
            matched_lpins = [
                lpin
                for lpin in src_pl.pin_grid_map
                if src_pl.pin_swap_map.get(lpin, lpin) == br.source_physical_pin
            ]
            if not matched_lpins:
                violations.append(
                    vf.make(
                        code="bent_lead_source_mismatch",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="craft_sequence",
                        risk_origin="actual_contact",
                        category="bent_lead",
                        message=(
                            f"BentLeadBridge {br.bridge_id} source {br.source_refdes} physical pin "
                            f"{br.source_physical_pin} not found in placement"
                        ),
                        coords=[br.path_points[0]],
                        involved_refdes=[br.source_refdes],
                        involved_nets=[br.net_id],
                    )
                )
            else:
                src_coord = src_pl.pin_grid_map[matched_lpins[0]]
                src_nets = {
                    state.pin_net_by_refdes_pin[(br.source_refdes, lp)]
                    for lp in matched_lpins
                    if (br.source_refdes, lp) in state.pin_net_by_refdes_pin
                }
                if src_coord != br.path_points[0]:
                    violations.append(
                        vf.make(
                            code="bent_lead_source_mismatch",
                            severity="error",
                            action_level="blocking_error",
                            drc_layer="craft_sequence",
                            risk_origin="actual_contact",
                            category="bent_lead",
                            message=(
                                f"BentLeadBridge {br.bridge_id} source {br.source_refdes} physical pin "
                                f"{br.source_physical_pin} is at {src_coord}, not path_points[0] ({br.path_points[0]})"
                            ),
                            coords=[src_coord, br.path_points[0]],
                            involved_refdes=[br.source_refdes],
                            involved_nets=[br.net_id],
                        )
                    )
                elif br.net_id not in src_nets:
                    violations.append(
                        vf.make(
                            code="bent_lead_source_mismatch",
                            severity="error",
                            action_level="blocking_error",
                            drc_layer="craft_sequence",
                            risk_origin="actual_contact",
                            category="bent_lead",
                            message=(
                                f"BentLeadBridge {br.bridge_id} source {br.source_refdes} physical pin "
                                f"{br.source_physical_pin} belongs to {sorted(src_nets)}, not {br.net_id}"
                            ),
                            coords=[src_coord],
                            involved_refdes=[br.source_refdes],
                            involved_nets=[br.net_id],
                        )
                    )

        # Verify bent-lead orthogonality and actual path length
        br_is_ortho = True
        for i in range(len(br.path_points) - 1):
            p1, p2 = br.path_points[i], br.path_points[i + 1]
            if p1.x != p2.x and p1.y != p2.y:
                br_is_ortho = False
                violations.append(
                    vf.make(
                        code="bare_non_orthogonal",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="craft_sequence",
                        risk_origin="routing_introduced",
                        category="bend_geometry",
                        message=f"BentLeadBridge {br.bridge_id} has diagonal segment {p1}->{p2}",
                        coords=[p1, p2],
                        involved_refdes=[br.source_refdes],
                        involved_nets=[br.net_id],
                    )
                )

        actual_len_grids = sum(
            gk.manhattan_distance(br.path_points[i], br.path_points[i + 1])
            for i in range(len(br.path_points) - 1)
        )
        if br_is_ortho and actual_len_grids != br.bend_length_grids:
            violations.append(
                vf.make(
                    code="bent_lead_length_mismatch",
                    severity="error",
                    action_level="blocking_error",
                    drc_layer="craft_sequence",
                    risk_origin="actual_contact",
                    category="bent_lead",
                    message=(
                        f"BentLeadBridge {br.bridge_id} declared bend_length_grids={br.bend_length_grids} "
                        f"contradicts actual path length {actual_len_grids}"
                    ),
                    coords=[br.path_points[0], br.target_pad],
                    involved_refdes=[br.source_refdes],
                    involved_nets=[br.net_id],
                )
            )

        comp = comp_by_refdes.get(br.source_refdes)
        if comp and comp.footprint_id in footprints:
            fp = footprints[comp.footprint_id]
            if not fp.allow_bent_lead:
                violations.append(
                    vf.make(
                        code="bent_lead_illegal",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="craft_sequence",
                        risk_origin="actual_contact",
                        category="bent_lead",
                        message=f"Component {br.source_refdes} ({fp.footprint_id}) does not allow bent leads",
                        coords=[br.target_pad],
                        involved_refdes=[br.source_refdes],
                        involved_nets=[br.net_id],
                    )
                )
            max_b = fp.max_bent_lead_grids if fp.max_bent_lead_grids is not None else 2
            eff_len = max(br.bend_length_grids, actual_len_grids)
            if eff_len > max_b:
                violations.append(
                    vf.make(
                        code="bent_lead_too_long",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="craft_sequence",
                        risk_origin="actual_contact",
                        category="bent_lead",
                        message=(
                            f"Bent lead {br.bridge_id} length {eff_len} "
                            f"(declared={br.bend_length_grids}, actual={actual_len_grids}) > max {max_b}"
                        ),
                        coords=[br.target_pad],
                        involved_refdes=[br.source_refdes],
                        involved_nets=[br.net_id],
                    )
                )

        # Intermediate waypoint blocking another component's pin hole
        for wp in gk.expand_ortho_grid_path(br.path_points)[1:-1]:
            if wp in state.hole_occupants:
                violations.append(
                    vf.make(
                        code="sequence_conflict",
                        severity="error",
                        action_level="blocking_error",
                        drc_layer="craft_sequence",
                        risk_origin="actual_contact",
                        category="sequence",
                        message=f"BentLeadBridge {br.bridge_id} crosses occupied hole {wp}",
                        coords=[wp],
                        involved_refdes=[br.source_refdes],
                        involved_nets=[br.net_id],
                    )
                )

    # 3. SolderingGuide DAG sequence validation for bent-lead folding
    if soldering_guide is not None and routing.bent_lead_bridges:
        dag = nx.DiGraph()
        step_by_idx = {s.step_index: s for s in soldering_guide.steps}
        for s in soldering_guide.steps:
            dag.add_node(s.step_index)
            for dep in s.depends_on_steps:
                dag.add_edge(dep, s.step_index)

        # Find which component owns target_pad
        pad_to_refdes: dict[GridPoint, set[str]] = {}
        for pl in placements:
            for pt in pl.pin_grid_map.values():
                pad_to_refdes.setdefault(pt, set()).add(pl.refdes)

        for br in routing.bent_lead_bridges:
            target_refs = set(pad_to_refdes.get(br.target_pad, set()))
            if br.target_refdes_pin and "." in br.target_refdes_pin:
                target_refs.add(br.target_refdes_pin.split(".", 1)[0])
            target_refs.discard(br.source_refdes)
            if not target_refs:
                continue

            fold_steps = [
                s
                for s in soldering_guide.steps
                if s.phase == "bent_lead_fold_and_solder"
                and (br.bridge_id in s.highlight_ids or any(kp.target_pad == br.target_pad for kp in s.keep_lead_pins))
            ]
            for fs in fold_steps:
                ancestors = nx.ancestors(dag, fs.step_index)
                for tref in target_refs:
                    install_steps = [
                        s.step_index
                        for s in soldering_guide.steps
                        if s.phase in ("low_component", "ic_socket_header", "tall_module")
                        and tref in s.highlight_ids
                    ]
                    if install_steps and not any(ist in ancestors for ist in install_steps):
                        violations.append(
                            vf.make(
                                code="sequence_conflict",
                                severity="error",
                                action_level="blocking_error",
                                drc_layer="craft_sequence",
                                risk_origin="actual_contact",
                                category="sequence",
                                message=(
                                    f"Step {fs.step_index} folds bent lead {br.bridge_id} onto {tref} pad "
                                    f"{br.target_pad} before {tref} is installed (steps {install_steps})"
                                ),
                                coords=[br.target_pad],
                                involved_refdes=[br.source_refdes, tref],
                                involved_nets=[br.net_id],
                            )
                        )

    return violations
