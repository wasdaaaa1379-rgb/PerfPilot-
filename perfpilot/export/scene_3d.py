"""3D scene data builder for PerfPilot offline interactive WebGL viewer.

All grid-to-millimeter conversions, rotations, and side rotations strictly go
through ``perfpilot.geometry_kernel`` so 3D geometry matches 1:1 SVGs and DRC.
"""

from __future__ import annotations

import math
from typing import Any

from perfpilot import geometry_kernel as gk
from perfpilot.drc.grid_state import project_board_state
from perfpilot.models.board import LeadTerminal, WireTerminal
from perfpilot.models.common import PointMM, RectMM
from perfpilot.models.guide import SolderingGuide, SolderingPhase
from perfpilot.models.layout import LayoutCandidate
from perfpilot.models.parts import FootprintDef, MountingVariant
from perfpilot.models.project import ProjectDocument

DEFAULT_BOARD_THICKNESS_MM = 1.6


def _clean_float(val: float, digits: int = 4) -> float:
    fval = float(val)
    if not math.isfinite(fval):
        raise ValueError(f"Non-finite coordinate value encountered in 3D scene data: {val!r}")
    rounded = round(fval, digits)
    return 0.0 if rounded == 0.0 else rounded


def _point_mm_dict(pt: PointMM) -> dict[str, float]:
    return {
        "x_mm": _clean_float(pt.x_mm),
        "y_mm": _clean_float(pt.y_mm),
    }


def _rect_mm_dict(rect: RectMM) -> dict[str, float]:
    return {
        "x_min": _clean_float(rect.x_min),
        "y_min": _clean_float(rect.y_min),
        "x_max": _clean_float(rect.x_max),
        "y_max": _clean_float(rect.y_max),
    }


def _classify_component_phase(fp: FootprintDef, variant: MountingVariant) -> SolderingPhase:
    """Mirror guide_builder component phase classification for step_index fallback."""
    if fp.category == "axial":
        return "low_component"
    if fp.category in ("dip", "header", "connector", "trimmer"):
        return "ic_socket_header"
    if fp.category == "module" or variant.height_mm > 12.0:
        return "tall_module"
    if variant.height_mm <= 6.5:
        return "low_component"
    return "ic_socket_header"


def build_scene_3d_data(
    project: ProjectDocument,
    candidate: LayoutCandidate,
    guide: SolderingGuide,
    *,
    board_thickness_mm: float = DEFAULT_BOARD_THICKNESS_MM,
) -> dict[str, Any]:
    """Build a compact, JSON-serializable 3D scene payload strictly derived from geometry_kernel."""
    board = project.board
    comp_by_refdes = {c.refdes: c for c in project.netlist.components}
    net_by_id = {n.net_id: n for n in project.netlist.nets}

    # Map (refdes, logical_pin) -> net_id
    pin_net_map: dict[tuple[str, str], str] = {}
    for net in project.netlist.nets:
        for node in net.nodes:
            pin_net_map[(node.refdes, node.logical_pin)] = net.net_id

    # Map guide highlight_ids and phases -> step_index
    install_phases: set[str] = {"low_component", "ic_socket_header", "tall_module"}
    comp_step_by_refdes: dict[str, int] = {}
    wire_step_by_id: dict[str, int] = {}
    phase_step: dict[str, int] = {}
    for step in guide.steps:
        phase_step.setdefault(step.phase, step.step_index)
        for hid in step.highlight_ids:
            if step.phase in install_phases:
                comp_step_by_refdes.setdefault(hid, step.step_index)
            else:
                wire_step_by_id.setdefault(hid, step.step_index)
    # Fallback: if a component only appeared in a non-install step highlight_ids
    for step in guide.steps:
        for hid in step.highlight_ids:
            if hid in comp_by_refdes and hid not in comp_step_by_refdes:
                comp_step_by_refdes[hid] = step.step_index

    default_step_idx = guide.steps[0].step_index if guide.steps else 0

    # Re-project live physical segments & solder joints from authoritative placements and 4 routing classes
    projected_state = project_board_state(
        board,
        project.netlist,
        project.parts,
        project.footprints,
        candidate.placements,
        candidate.routing,
    )

    # Map live physical segments by source_routing_id -> (max stack_order, height_mm)
    seg_stack_by_source: dict[str, int] = {}
    seg_height_by_source: dict[str, float] = {}
    for seg in projected_state.segments:
        prev = seg_stack_by_source.get(seg.source_routing_id, 0)
        seg_stack_by_source[seg.source_routing_id] = max(prev, int(seg.stack_order))
        seg_height_by_source.setdefault(seg.source_routing_id, float(seg.height_mm))

    # 1. Meta
    meta = {
        "project_id": project.project_id,
        "name": project.name,
        "candidate_id": candidate.candidate_id,
        "strategy_profile": candidate.strategy_profile,
        "overall_score": (
            _clean_float(candidate.evaluation.overall_score, 2)
            if candidate.evaluation.overall_score is not None
            else None
        ),
        "solderability_status": candidate.evaluation.solderability_status,
        "unacked_risk_count": len(guide.unacknowledged_risks),
        "board_thickness_mm": _clean_float(board_thickness_mm),
    }

    # 2. Board
    board_data = {
        "cols": board.cols,
        "rows": board.rows,
        "pitch_mm": _clean_float(board.pitch_mm),
        "width_mm": _clean_float(board.board_size_mm.width_mm),
        "height_mm": _clean_float(board.board_size_mm.height_mm),
        "edge_margin_mm": {
            "top": _clean_float(board.edge_margin_mm.top),
            "bottom": _clean_float(board.edge_margin_mm.bottom),
            "left": _clean_float(board.edge_margin_mm.left),
            "right": _clean_float(board.edge_margin_mm.right),
        },
        "hole_diameter_mm": _clean_float(board.hole_diameter_mm),
        "pad_outer_diameter_mm": _clean_float(board.pad_outer_diameter_mm),
        "col_style": board.coordinate_labels.col_style,
        "row_style": board.coordinate_labels.row_style,
        "mounting_holes_mm": [
            _point_mm_dict(gk.grid_to_mm(pt, board)) for pt in board.mounting_holes
        ],
    }

    # 3. Components
    components_data: list[dict[str, Any]] = []
    for pl in sorted(candidate.placements, key=lambda p: p.refdes):
        comp = comp_by_refdes[pl.refdes]
        part_def = project.parts[comp.part_def_id]
        fp = project.footprints[comp.footprint_id]
        variant = next(v for v in fp.mounting_variants if v.variant_id == pl.variant_id)

        origin_mm = gk.grid_to_mm(pl.origin, board)
        body_rects_mm = [
            _rect_mm_dict(gk.transform_local_rect_to_board_mm(r, pl.origin, pl.rotation, board))
            for r in variant.body_rects_mm
        ]
        support_rects_mm = [
            _rect_mm_dict(gk.transform_local_rect_to_board_mm(r, pl.origin, pl.rotation, board))
            for r in variant.support_rects_mm
        ]

        # Build reverse map physical_pin -> logical_pin(s)
        logical_name_by_pin = {lp.logical_pin: lp.pin_name for lp in part_def.pins}
        phys_to_logical: dict[str, list[str]] = {}
        for lp in part_def.pins:
            mapped_ppin = pl.pin_swap_map.get(lp.logical_pin, lp.logical_pin)
            phys_to_logical.setdefault(mapped_ppin, []).append(lp.logical_pin)

        pins_data: list[dict[str, Any]] = []
        for pspec in variant.pins:
            pin_grid = gk.place_local_pin_to_grid(pl.origin, pspec.dx, pspec.dy, pl.rotation)
            pin_mm = gk.grid_to_mm(pin_grid, board)
            lpins = phys_to_logical.get(pspec.physical_pin) or [pspec.physical_pin]
            # Prefer a connected logical pin when multiple share a physical pin
            chosen_lpin = next(
                (lp for lp in lpins if (pl.refdes, lp) in pin_net_map),
                lpins[0],
            )
            net_id = pin_net_map.get((pl.refdes, chosen_lpin))
            pins_data.append(
                {
                    "physical_pin": pspec.physical_pin,
                    "logical_pin": chosen_lpin,
                    "pin_name": logical_name_by_pin.get(chosen_lpin, chosen_lpin),
                    "swapped": chosen_lpin != pspec.physical_pin,
                    "net_id": net_id,
                    "grid": [pin_grid.x, pin_grid.y],
                    "x_mm": _clean_float(pin_mm.x_mm),
                    "y_mm": _clean_float(pin_mm.y_mm),
                    "lead_diameter_mm": _clean_float(pspec.lead_diameter_mm),
                }
            )

        polarity_data: dict[str, Any] | None = None
        if fp.polarity_marker is not None:
            pol_spec = next(p for p in variant.pins if p.physical_pin == fp.polarity_marker.physical_pin)
            pol_grid = gk.place_local_pin_to_grid(pl.origin, pol_spec.dx, pol_spec.dy, pl.rotation)
            pol_mm = gk.grid_to_mm(pol_grid, board)
            polarity_data = {
                "type": fp.polarity_marker.type,
                "rotated_side": gk.rotate_side(fp.polarity_marker.local_side, pl.rotation),
                "physical_pin": fp.polarity_marker.physical_pin,
                "pin_mm": _point_mm_dict(pol_mm),
            }

        fallback_phase = _classify_component_phase(fp, variant)
        step_idx = comp_step_by_refdes.get(
            pl.refdes,
            phase_step.get(fallback_phase, default_step_idx),
        )
        under_clear = (
            pl.under_body_clearance_mm
            if pl.under_body_clearance_mm > 0.0
            else variant.under_body_clearance_mm
        )

        components_data.append(
            {
                "refdes": pl.refdes,
                "value": comp.value,
                "part_family": part_def.part_family,
                "footprint_id": comp.footprint_id,
                "category": fp.category,
                "mounting_style": variant.mounting_style,
                "variant_id": pl.variant_id,
                "rotation": pl.rotation,
                "origin_mm": _point_mm_dict(origin_mm),
                "body_rects_mm": body_rects_mm,
                "support_rects_mm": support_rects_mm,
                "height_mm": _clean_float(variant.height_mm),
                "under_body_clearance_mm": _clean_float(under_clear),
                "socket_bom_spec": variant.socket_bom_spec,
                "is_polarized": part_def.is_polarized,
                "polarity_marker": polarity_data,
                "pins": pins_data,
                "step_index": step_idx,
            }
        )

    # 4. Wires (all 4 physical routing classes)
    wires_data: list[dict[str, Any]] = []

    for tr in candidate.routing.bottom_bare_traces:
        net_obj = net_by_id.get(tr.net_id)
        is_pwr = tr.is_power_trunk or (
            net_obj is not None and net_obj.net_class in ("power", "ground")
        )
        fallback_phase = "power_bus" if is_pwr else "bare_signal_trace"
        diam = tr.trace_width_mm if tr.routing_method == "solder_bridge" else tr.wire_diameter_mm
        wires_data.append(
            {
                "id": tr.trace_id,
                "kind": "bottom_bare",
                "net_id": tr.net_id,
                "spec": tr.routing_method,
                "diameter_mm": _clean_float(diam),
                "height_mm": _clean_float(seg_height_by_source.get(tr.trace_id, diam)),
                "stack_order": seg_stack_by_source.get(tr.trace_id, 0),
                "points_mm": [_point_mm_dict(gk.grid_to_mm(wp, board)) for wp in tr.path_points],
                "step_index": wire_step_by_id.get(
                    tr.trace_id,
                    phase_step.get(fallback_phase, default_step_idx),
                ),
            }
        )

    for br in candidate.routing.bent_lead_bridges:
        wires_data.append(
            {
                "id": br.bridge_id,
                "kind": "bottom_bent_lead",
                "net_id": br.net_id,
                "spec": f"bent_lead:{br.source_refdes}.{br.source_physical_pin}",
                "diameter_mm": _clean_float(br.lead_diameter_mm),
                "height_mm": _clean_float(seg_height_by_source.get(br.bridge_id, br.lead_diameter_mm)),
                "stack_order": seg_stack_by_source.get(br.bridge_id, 0),
                "points_mm": [_point_mm_dict(gk.grid_to_mm(wp, board)) for wp in br.path_points],
                "step_index": wire_step_by_id.get(
                    br.bridge_id,
                    phase_step.get("bent_lead_fold_and_solder", default_step_idx),
                ),
            }
        )

    for jp in candidate.routing.top_insulated_jumpers:
        wires_data.append(
            {
                "id": jp.jumper_id,
                "kind": "top_insulated",
                "net_id": jp.net_id,
                "spec": jp.wire_spec,
                "diameter_mm": _clean_float(jp.wire_outer_diameter_mm),
                "height_mm": _clean_float(seg_height_by_source.get(jp.jumper_id, jp.height_mm)),
                "stack_order": seg_stack_by_source.get(jp.jumper_id, 0),
                "points_mm": [_point_mm_dict(gk.grid_to_mm(wp, board)) for wp in jp.waypoints],
                "step_index": wire_step_by_id.get(
                    jp.jumper_id,
                    phase_step.get("top_jumper", default_step_idx),
                ),
            }
        )

    for okw in candidate.routing.bottom_insulated_wires:
        wires_data.append(
            {
                "id": okw.wire_id,
                "kind": "bottom_insulated",
                "net_id": okw.net_id,
                "spec": okw.wire_spec,
                "diameter_mm": _clean_float(okw.wire_outer_diameter_mm),
                "height_mm": _clean_float(seg_height_by_source.get(okw.wire_id, okw.height_mm)),
                "stack_order": seg_stack_by_source.get(okw.wire_id, 0),
                "points_mm": [_point_mm_dict(gk.grid_to_mm(wp, board)) for wp in okw.waypoints],
                "step_index": wire_step_by_id.get(
                    okw.wire_id,
                    phase_step.get("bottom_ok_wire", default_step_idx),
                ),
            }
        )

    # 5. Solder joints (live-projected from placements & authoritative routing)
    critical_threshold = project.scoring_config.critical_solder_attachments
    live_solder_joints = sorted(
        projected_state.board_grid_state.solder_joint_occupancy.values(),
        key=lambda sj: (sj.coord.y, sj.coord.x),
    )
    solder_joints_data: list[dict[str, Any]] = []
    for sj in live_solder_joints:
        pt_mm = gk.grid_to_mm(sj.coord, board)
        net_ids_set: set[str] = set()
        for term in sj.attached_terminals:
            if isinstance(term, WireTerminal):
                net_ids_set.add(term.net_id)
            elif isinstance(term, LeadTerminal):
                nid = pin_net_map.get((term.refdes, term.logical_pin))
                if nid is not None:
                    net_ids_set.add(nid)
        att_count = len(sj.attached_terminals)
        solder_joints_data.append(
            {
                "x_mm": _clean_float(pt_mm.x_mm),
                "y_mm": _clean_float(pt_mm.y_mm),
                "grid": [sj.coord.x, sj.coord.y],
                "attachment_count": att_count,
                "net_ids": sorted(net_ids_set),
                "is_critical": att_count >= critical_threshold,
                "fillet_radius_mm": _clean_float(sj.estimated_fillet_radius_mm),
            }
        )

    # 6. DRC markers
    drc_markers_data: list[dict[str, Any]] = []
    for v in candidate.evaluation.violations:
        drc_markers_data.append(
            {
                "violation_id": v.violation_id,
                "code": v.code,
                "severity": v.severity,
                "action_level": v.action_level,
                "risk_origin": v.risk_origin,
                "message": v.message,
                "coords_mm": [_point_mm_dict(gk.grid_to_mm(pt, board)) for pt in v.coords],
                "involved_refdes": list(v.involved_refdes),
                "involved_nets": list(v.involved_nets),
            }
        )

    # 7. Steps
    steps_data: list[dict[str, Any]] = [
        {
            "step_index": s.step_index,
            "phase": s.phase,
            "view_side": s.view_side,
            "title": s.title,
            "instruction": s.instruction,
            "highlight_ids": list(s.highlight_ids),
        }
        for s in guide.steps
    ]

    # 8. Nets metadata (compact summary for deterministic coloring & sidebar net picker)
    nets_data: list[dict[str, Any]] = [
        {
            "net_id": n.net_id,
            "name": n.name,
            "net_class": n.net_class,
        }
        for n in project.netlist.nets
    ]

    return {
        "meta": meta,
        "board": board_data,
        "components": components_data,
        "wires": wires_data,
        "solder_joints": solder_joints_data,
        "drc_markers": drc_markers_data,
        "steps": steps_data,
        "nets": nets_data,
    }
