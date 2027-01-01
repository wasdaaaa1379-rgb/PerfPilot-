"""7-layer physical board occupancy projection for DRC and routing evaluation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from perfpilot import geometry_kernel as gk
from perfpilot.models.board import (
    AttachedTerminal,
    BoardGridState,
    BoardSpec,
    Hole,
    HoleOccupant,
    LeadTerminal,
    MountingHoleOccupant,
    Pad,
    SolderJoint,
    TestPinOccupant,
    WireTerminal,
)
from perfpilot.models.common import GridPoint
from perfpilot.models.layout import (
    BendInfo,
    PhysicalSegment,
    PlacementItem,
    RoutingSolution,
)
from perfpilot.models.netlist import CanonicalNetlist
from perfpilot.models.parts import FootprintDef, PartDefinition


def coord_key(pt: GridPoint) -> str:
    """Canonical string key for a GridPoint in BoardGridState dicts."""
    return f"{pt.x},{pt.y}"


def count_path_bends(waypoints: Sequence[GridPoint]) -> int:
    """Count direction changes along a polyline of GridPoints."""
    if len(waypoints) < 3:
        return 0
    bends = 0
    prev_dx = waypoints[1].x - waypoints[0].x
    prev_dy = waypoints[1].y - waypoints[0].y
    for i in range(1, len(waypoints) - 1):
        dx = waypoints[i + 1].x - waypoints[i].x
        dy = waypoints[i + 1].y - waypoints[i].y
        if (dx, dy) != (prev_dx, prev_dy):
            bends += 1
        prev_dx, prev_dy = dx, dy
    return bends


def _build_pin_net_map(netlist: CanonicalNetlist) -> dict[tuple[str, str], str]:
    pin_net: dict[tuple[str, str], str] = {}
    for net in netlist.nets:
        for node in net.nodes:
            pin_net[(node.refdes, node.logical_pin)] = net.net_id
    return pin_net


def _build_lead_diameter_map(
    placements: Sequence[PlacementItem],
    netlist: CanonicalNetlist,
    footprints: Mapping[str, FootprintDef],
) -> dict[tuple[str, str], float]:
    comp_fp = {c.refdes: c.footprint_id for c in netlist.components}
    lead_diams: dict[tuple[str, str], float] = {}
    for pl in placements:
        fp_id = comp_fp.get(pl.refdes)
        if fp_id is None or fp_id not in footprints:
            continue
        fp = footprints[fp_id]
        variant = next((v for v in fp.mounting_variants if v.variant_id == pl.variant_id), None)
        if variant is None:
            continue
        for p in variant.pins:
            lead_diams[(pl.refdes, p.physical_pin)] = p.lead_diameter_mm
    return lead_diams


def expand_routing_to_segments(
    placements: Sequence[PlacementItem],
    routing: RoutingSolution,
    netlist: CanonicalNetlist,
    parts: Mapping[str, PartDefinition],
    footprints: Mapping[str, FootprintDef],
) -> list[PhysicalSegment]:
    """Expand the 4 authoritative routing classes into unified PhysicalSegment primitives.

    Always rebuilds geometry from ``bottom_bare_traces``, ``bent_lead_bridges``,
    ``top_insulated_jumpers``, and ``bottom_insulated_wires``. Cached entries in
    ``routing.physical_segments`` may only contribute ``stack_order`` when
    ``(source_routing_id, layer, net_id, waypoints)`` matches identically.
    """
    cached_stack_by_geom: dict[tuple[str, str, str, tuple[tuple[int, int], ...]], int] = {}
    for cached_seg in routing.physical_segments:
        geom_key = (
            cached_seg.source_routing_id,
            cached_seg.layer,
            cached_seg.net_id,
            tuple((pt.x, pt.y) for pt in cached_seg.waypoints),
        )
        prev_stack = cached_stack_by_geom.get(geom_key)
        if prev_stack is None or cached_seg.stack_order > prev_stack:
            cached_stack_by_geom[geom_key] = cached_seg.stack_order

    def _resolve_stack_order(
        source_routing_id: str,
        layer: str,
        net_id: str,
        waypoints: Sequence[GridPoint],
        default_stack: int,
    ) -> int:
        geom_key = (
            source_routing_id,
            layer,
            net_id,
            tuple((pt.x, pt.y) for pt in waypoints),
        )
        return cached_stack_by_geom.get(geom_key, default_stack)

    segments: list[PhysicalSegment] = []
    lead_diams = _build_lead_diameter_map(placements, netlist, footprints)

    for tr in routing.bottom_bare_traces:
        segments.append(
            PhysicalSegment(
                segment_id=f"seg_{tr.trace_id}",
                source_routing_id=tr.trace_id,
                net_id=tr.net_id,
                layer="bottom_bare",
                start_terminal=WireTerminal(
                    routing_id=tr.trace_id,
                    net_id=tr.net_id,
                    termination_mode="bottom_pad_surface",
                    coord=tr.start_pad,
                    wire_diameter_mm=tr.wire_diameter_mm,
                ),
                end_terminal=WireTerminal(
                    routing_id=tr.trace_id,
                    net_id=tr.net_id,
                    termination_mode="bottom_pad_surface",
                    coord=tr.end_pad,
                    wire_diameter_mm=tr.wire_diameter_mm,
                ),
                waypoints=list(tr.path_points),
                width_or_diameter_mm=max(tr.trace_width_mm, tr.wire_diameter_mm),
                height_mm=max(0.4, tr.wire_diameter_mm),
                stack_order=_resolve_stack_order(
                    tr.trace_id, "bottom_bare", tr.net_id, tr.path_points, 0
                ),
                is_insulated=False,
                bend_info=BendInfo(bend_count=count_path_bends(tr.path_points), min_bend_radius_mm=0.5),
                required_clearance_mm=tr.min_clearance_mm,
            )
        )

    for br in routing.bent_lead_bridges:
        start_pt = br.path_points[0]
        ld = lead_diams.get((br.source_refdes, br.source_physical_pin), br.lead_diameter_mm)
        segments.append(
            PhysicalSegment(
                segment_id=f"seg_{br.bridge_id}",
                source_routing_id=br.bridge_id,
                net_id=br.net_id,
                layer="bottom_bent_lead",
                start_terminal=LeadTerminal(
                    refdes=br.source_refdes,
                    physical_pin=br.source_physical_pin,
                    logical_pin=br.source_physical_pin,
                    hole_coord=start_pt,
                    lead_diameter_mm=ld,
                    can_bend_tail=True,
                ),
                end_terminal=WireTerminal(
                    routing_id=br.bridge_id,
                    net_id=br.net_id,
                    termination_mode="bottom_pad_surface",
                    coord=br.target_pad,
                    wire_diameter_mm=br.lead_diameter_mm,
                ),
                waypoints=list(br.path_points),
                width_or_diameter_mm=br.lead_diameter_mm,
                height_mm=br.lead_diameter_mm,
                stack_order=_resolve_stack_order(
                    br.bridge_id, "bottom_bent_lead", br.net_id, br.path_points, 0
                ),
                is_insulated=False,
                bend_info=BendInfo(
                    bend_count=count_path_bends(br.path_points),
                    min_bend_radius_mm=br.min_bend_radius_mm,
                    max_allowed_bends=2,
                ),
                required_clearance_mm=0.3,
            )
        )

    for idx, jp in enumerate(routing.top_insulated_jumpers):
        segments.append(
            PhysicalSegment(
                segment_id=f"seg_{jp.jumper_id}",
                source_routing_id=jp.jumper_id,
                net_id=jp.net_id,
                layer="top_insulated",
                start_terminal=WireTerminal(
                    routing_id=jp.jumper_id,
                    net_id=jp.net_id,
                    termination_mode="through_hole",
                    coord=jp.start_hole,
                    wire_diameter_mm=jp.wire_outer_diameter_mm,
                ),
                end_terminal=WireTerminal(
                    routing_id=jp.jumper_id,
                    net_id=jp.net_id,
                    termination_mode="through_hole",
                    coord=jp.end_hole,
                    wire_diameter_mm=jp.wire_outer_diameter_mm,
                ),
                waypoints=list(jp.waypoints),
                width_or_diameter_mm=jp.wire_outer_diameter_mm,
                height_mm=jp.height_mm,
                stack_order=_resolve_stack_order(
                    jp.jumper_id, "top_insulated", jp.net_id, jp.waypoints, idx % 2
                ),
                is_insulated=True,
                bend_info=BendInfo(bend_count=count_path_bends(jp.waypoints), min_bend_radius_mm=1.0),
                required_clearance_mm=0.0,
            )
        )

    for idx, wire in enumerate(routing.bottom_insulated_wires):
        segments.append(
            PhysicalSegment(
                segment_id=f"seg_{wire.wire_id}",
                source_routing_id=wire.wire_id,
                net_id=wire.net_id,
                layer="bottom_insulated",
                start_terminal=WireTerminal(
                    routing_id=wire.wire_id,
                    net_id=wire.net_id,
                    termination_mode="bottom_pad_surface",
                    coord=wire.start_pad,
                    wire_diameter_mm=wire.wire_outer_diameter_mm,
                ),
                end_terminal=WireTerminal(
                    routing_id=wire.wire_id,
                    net_id=wire.net_id,
                    termination_mode="bottom_pad_surface",
                    coord=wire.end_pad,
                    wire_diameter_mm=wire.wire_outer_diameter_mm,
                ),
                waypoints=list(wire.waypoints),
                width_or_diameter_mm=wire.wire_outer_diameter_mm,
                height_mm=wire.height_mm,
                stack_order=_resolve_stack_order(
                    wire.wire_id, "bottom_insulated", wire.net_id, wire.waypoints, idx % 2
                ),
                is_insulated=True,
                bend_info=BendInfo(bend_count=count_path_bends(wire.waypoints), min_bend_radius_mm=1.0),
                required_clearance_mm=0.0,
            )
        )

    return segments


@dataclass
class ProjectedBoardState:
    """Complete 7-layer physical projection derived from placements and routing."""

    board_grid_state: BoardGridState
    hole_occupants: dict[GridPoint, list[HoleOccupant]] = field(default_factory=dict)
    pin_pad_nets: dict[GridPoint, set[str]] = field(default_factory=dict)
    pad_nets: dict[GridPoint, set[str]] = field(default_factory=dict)
    solder_attachments: dict[GridPoint, list[AttachedTerminal]] = field(default_factory=dict)
    intermediate_solder_pads_by_route: dict[str, list[GridPoint]] = field(default_factory=dict)
    segments: list[PhysicalSegment] = field(default_factory=list)
    placement_by_refdes: dict[str, PlacementItem] = field(default_factory=dict)
    pin_net_by_refdes_pin: dict[tuple[str, str], str] = field(default_factory=dict)


def project_board_state(
    board: BoardSpec,
    netlist: CanonicalNetlist,
    parts: Mapping[str, PartDefinition],
    footprints: Mapping[str, FootprintDef],
    placements: Sequence[PlacementItem],
    routing: RoutingSolution,
) -> ProjectedBoardState:
    """Project placements and 4-type routing onto the 7-layer physical perfboard model."""
    pin_net_map = _build_pin_net_map(netlist)
    comp_by_refdes = {c.refdes: c for c in netlist.components}
    placement_by_refdes = {pl.refdes: pl for pl in placements}
    segments = expand_routing_to_segments(placements, routing, netlist, parts, footprints)

    hole_occupants: dict[GridPoint, list[HoleOccupant]] = {}
    pin_pad_nets: dict[GridPoint, set[str]] = {}
    pad_nets: dict[GridPoint, set[str]] = {}
    solder_attachments: dict[GridPoint, list[AttachedTerminal]] = {}

    solder_attachment_keys: dict[GridPoint, set[tuple[str, str, str]]] = {}

    def _add_solder_attachment(coord: GridPoint, term: AttachedTerminal) -> bool:
        if isinstance(term, LeadTerminal):
            key = ("lead", term.refdes, term.physical_pin)
        else:
            key = ("wire", term.routing_id, "")
        seen = solder_attachment_keys.setdefault(coord, set())
        if key in seen:
            return False
        seen.add(key)
        solder_attachments.setdefault(coord, []).append(term)
        return True

    for mh in board.mounting_holes:
        hole_occupants.setdefault(mh, []).append(MountingHoleOccupant(note="board_mounting_hole"))

    for pl in placements:
        comp = comp_by_refdes.get(pl.refdes)
        if comp is None or comp.footprint_id not in footprints:
            continue
        fp = footprints[comp.footprint_id]
        part_def = parts.get(comp.part_def_id)
        variant = next((v for v in fp.mounting_variants if v.variant_id == pl.variant_id), None)
        if variant is None:
            continue
        phys_spec_by_id = {p.physical_pin: p for p in variant.pins}

        # Propagate net attribution across internal_shorted_pin_groups (e.g., 4-pin tact switch 1-2, 3-4)
        internal_nets_by_lpin: dict[str, set[str]] = {}
        for lpin in pl.pin_grid_map:
            direct_nid = pin_net_map.get((pl.refdes, lpin))
            if direct_nid:
                internal_nets_by_lpin.setdefault(lpin, set()).add(direct_nid)
        if part_def is not None:
            for grp in part_def.internal_shorted_pin_groups:
                grp_nets: set[str] = set()
                for gp in grp:
                    grp_nets.update(internal_nets_by_lpin.get(gp, set()))
                if grp_nets:
                    for gp in grp:
                        internal_nets_by_lpin.setdefault(gp, set()).update(grp_nets)

        for lpin, coord in pl.pin_grid_map.items():
            ppin = pl.pin_swap_map.get(lpin, lpin)
            spec = phys_spec_by_id.get(ppin)
            diam = spec.lead_diameter_mm if spec else 0.6
            lead = LeadTerminal(
                refdes=pl.refdes,
                physical_pin=ppin,
                logical_pin=lpin,
                hole_coord=coord,
                lead_diameter_mm=diam,
                can_bend_tail=fp.allow_bent_lead,
            )
            # Only add once per physical pin at this hole
            existing_leads = [
                occ
                for occ in hole_occupants.get(coord, [])
                if isinstance(occ, LeadTerminal) and occ.refdes == pl.refdes and occ.physical_pin == ppin
            ]
            if not existing_leads:
                hole_occupants.setdefault(coord, []).append(lead)
                _add_solder_attachment(coord, lead)

            eff_nets = internal_nets_by_lpin.get(lpin, set())
            for net_id in eff_nets:
                pin_pad_nets.setdefault(coord, set()).add(net_id)
                pad_nets.setdefault(coord, set()).add(net_id)
                if (pl.refdes, lpin) not in pin_net_map:
                    pin_net_map[(pl.refdes, lpin)] = net_id

    bare_expanded_by_id: list[tuple[str, str, float, list[GridPoint], bool]] = []
    bare_cover_ids: dict[GridPoint, set[str]] = {}

    for tr in routing.bottom_bare_traces:
        exp = gk.expand_ortho_grid_path(tr.path_points)
        bare_expanded_by_id.append((tr.trace_id, tr.net_id, tr.wire_diameter_mm, exp, False))
        for pt in exp:
            pad_nets.setdefault(pt, set()).add(tr.net_id)
            bare_cover_ids.setdefault(pt, set()).add(tr.trace_id)
        for end_pt in (tr.start_pad, tr.end_pad):
            _add_solder_attachment(
                end_pt,
                WireTerminal(
                    routing_id=tr.trace_id,
                    net_id=tr.net_id,
                    termination_mode="bottom_pad_surface",
                    coord=end_pt,
                    wire_diameter_mm=tr.wire_diameter_mm,
                ),
            )

    for br in routing.bent_lead_bridges:
        exp = gk.expand_ortho_grid_path(br.path_points)
        bare_expanded_by_id.append((br.bridge_id, br.net_id, br.lead_diameter_mm, exp, True))
        for pt in exp:
            pad_nets.setdefault(pt, set()).add(br.net_id)
            # Exclude source pin cell from extra wire coverage (source is the component's own LeadTerminal)
            if not exp or pt != exp[0]:
                bare_cover_ids.setdefault(pt, set()).add(br.bridge_id)
        _add_solder_attachment(
            br.target_pad,
            WireTerminal(
                routing_id=br.bridge_id,
                net_id=br.net_id,
                termination_mode="bottom_pad_surface",
                coord=br.target_pad,
                wire_diameter_mm=br.lead_diameter_mm,
            ),
        )

    for jp in routing.top_insulated_jumpers:
        for end_pt in (jp.start_hole, jp.end_hole):
            wt = WireTerminal(
                routing_id=jp.jumper_id,
                net_id=jp.net_id,
                termination_mode="through_hole",
                coord=end_pt,
                wire_diameter_mm=jp.wire_outer_diameter_mm,
            )
            hole_occupants.setdefault(end_pt, []).append(wt)
            pad_nets.setdefault(end_pt, set()).add(jp.net_id)
            _add_solder_attachment(end_pt, wt)

    for wire in routing.bottom_insulated_wires:
        for end_pt in (wire.start_pad, wire.end_pad):
            wt = WireTerminal(
                routing_id=wire.wire_id,
                net_id=wire.net_id,
                termination_mode="bottom_pad_surface",
                coord=end_pt,
                wire_diameter_mm=wire.wire_outer_diameter_mm,
            )
            pad_nets.setdefault(end_pt, set()).add(wire.net_id)
            _add_solder_attachment(end_pt, wt)

    gnd_net_ids = {n.net_id for n in netlist.nets if n.net_class == "ground"}
    for tp in routing.test_point_pads:
        if tp.realization_mode == "dedicated_pin":
            hole_occupants.setdefault(tp.pad, []).append(
                TestPinOccupant(label=tp.label, net_id=tp.net_id)
            )
            _add_solder_attachment(
                tp.pad,
                WireTerminal(
                    routing_id=f"tp_{tp.label}",
                    net_id=tp.net_id,
                    termination_mode="through_hole",
                    coord=tp.pad,
                    wire_diameter_mm=0.65,
                ),
            )
        if tp.paired_gnd_pad is not None and tp.paired_gnd_mode == "dedicated_pin":
            matched_gnd = next((nid for nid in pad_nets.get(tp.paired_gnd_pad, set()) if nid in gnd_net_ids), "GND")
            hole_occupants.setdefault(tp.paired_gnd_pad, []).append(
                TestPinOccupant(label=f"{tp.label}_GND", net_id=matched_gnd)
            )
            _add_solder_attachment(
                tp.paired_gnd_pad,
                WireTerminal(
                    routing_id=f"tp_{tp.label}_gnd",
                    net_id=matched_gnd,
                    termination_mode="through_hole",
                    coord=tp.paired_gnd_pad,
                    wire_diameter_mm=0.65,
                ),
            )

    # Single-source intermediate solder-joint derivation for passing bare traces & bent leads:
    # An interior pad of a bare/bent conductor is a real soldered junction iff at least one OTHER
    # physical conductor contacts that pad (component lead, other bare/bent conductor, top jumper
    # through-hole endpoint, bottom OK wire endpoint, or confirmed single_pad_bridge NetTie anchor).
    # Mid-span crossovers of insulated wires and pass-through empty holes are strictly excluded.
    real_by_tie = {r.tie_id: r for r in routing.net_tie_realizations}
    single_pad_anchors: set[GridPoint] = set()
    for tie in netlist.net_ties:
        if tie.confirmed_by_user and tie.implementation == "single_pad_bridge":
            real = real_by_tie.get(tie.tie_id)
            anchor = (real.pad if real is not None and real.pad is not None else None) or tie.anchor_pad
            if anchor is not None:
                single_pad_anchors.add(anchor)

    intermediate_solder_pads_by_route: dict[str, list[GridPoint]] = {}
    for route_id, net_id, diam_mm, exp_pts, _is_bent in bare_expanded_by_id:
        if len(exp_pts) < 3:
            continue
        end_set = {exp_pts[0], exp_pts[-1]}
        seen_interior: set[GridPoint] = set()
        mid_nodes: list[GridPoint] = []
        for pt in exp_pts[1:-1]:
            if pt in end_set or pt in seen_interior:
                continue
            seen_interior.add(pt)
            other_terminal_keys = {
                k for k in solder_attachment_keys.get(pt, set()) if k != ("wire", route_id, "")
            }
            other_bare_ids = {rid for rid in bare_cover_ids.get(pt, set()) if rid != route_id}
            if other_terminal_keys or other_bare_ids or pt in single_pad_anchors:
                _add_solder_attachment(
                    pt,
                    WireTerminal(
                        routing_id=route_id,
                        net_id=net_id,
                        termination_mode="bottom_pad_surface",
                        coord=pt,
                        wire_diameter_mm=diam_mm,
                    ),
                )
                mid_nodes.append(pt)
        if mid_nodes:
            intermediate_solder_pads_by_route[route_id] = mid_nodes

    # Merge only non-authoritative explicit terminals from routing.solder_joints
    # (ignores stale cached entries for moved/re-routed wires or placed pins,
    # while preserving synthetic explicit solder-joint overload fixtures).
    known_routing_ids: set[str] = (
        {tr.trace_id for tr in routing.bottom_bare_traces}
        | {br.bridge_id for br in routing.bent_lead_bridges}
        | {jp.jumper_id for jp in routing.top_insulated_jumpers}
        | {w.wire_id for w in routing.bottom_insulated_wires}
        | {f"tp_{tp.label}" for tp in routing.test_point_pads}
        | {f"tp_{tp.label}_gnd" for tp in routing.test_point_pads}
    )
    placed_leads: set[tuple[str, str]] = {
        (occ.refdes, occ.physical_pin)
        for occs in hole_occupants.values()
        for occ in occs
        if isinstance(occ, LeadTerminal)
    }
    for sj in routing.solder_joints:
        extra_terminals = [
            term
            for term in sj.attached_terminals
            if (
                (isinstance(term, WireTerminal) and term.routing_id not in known_routing_ids)
                or (
                    isinstance(term, LeadTerminal)
                    and (term.refdes, term.physical_pin) not in placed_leads
                )
            )
        ]
        if extra_terminals:
            solder_attachments.setdefault(sj.coord, []).extend(extra_terminals)

    # Populate BoardGridState summary
    grid_state = BoardGridState()
    for pt, occs in hole_occupants.items():
        grid_state.hole_occupancy[coord_key(pt)] = Hole(
            coord=pt, diameter_mm=board.hole_diameter_mm, occupant=occs[0]
        )
    for pt, nets in pad_nets.items():
        grid_state.bottom_pad_net[coord_key(pt)] = Pad(
            coord=pt, outer_diameter_mm=board.pad_outer_diameter_mm, net_ids=set(nets)
        )
    for pl in placements:
        grid_state.top_body_occupancy[pl.refdes] = list(pl.occupied_body_rects_mm)
    for seg in segments:
        if seg.layer == "top_insulated":
            grid_state.top_wire_occupancy.append(seg.segment_id)
        elif seg.layer in ("bottom_bare", "bottom_bent_lead"):
            grid_state.bottom_bare_occupancy.append(seg.segment_id)
        elif seg.layer == "bottom_insulated":
            grid_state.bottom_insulated_occupancy.append(seg.segment_id)
    for pt, atts in solder_attachments.items():
        grid_state.solder_joint_occupancy[coord_key(pt)] = SolderJoint(
            coord=pt,
            attached_terminals=list(atts),
            estimated_fillet_radius_mm=board.pad_outer_diameter_mm / 2.0,
        )

    return ProjectedBoardState(
        board_grid_state=grid_state,
        hole_occupants=hole_occupants,
        pin_pad_nets=pin_pad_nets,
        pad_nets=pad_nets,
        solder_attachments=solder_attachments,
        intermediate_solder_pads_by_route=intermediate_solder_pads_by_route,
        segments=segments,
        placement_by_refdes=placement_by_refdes,
        pin_net_by_refdes_pin=pin_net_map,
    )
