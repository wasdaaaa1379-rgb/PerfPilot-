"""Step 1: Dependency-DAG SolderingGuide and multimeter continuity checklist builder."""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Sequence

from perfpilot import geometry_kernel as gk
from perfpilot.drc import evaluate_candidate
from perfpilot.drc.grid_state import ProjectedBoardState, project_board_state
from perfpilot.ingestion import (
    _GENERIC_DIODE_VALUES,
    _PART_MODEL_CANONICAL_TOKENS,
    _is_smd_footprint,
)
from perfpilot.models.board import BoardSpec, LeadTerminal, WireTerminal
from perfpilot.models.common import GridPoint
from perfpilot.models.guide import (
    BomItem,
    ContinuityCheck,
    KeepLeadPin,
    MirrorSpec,
    PrintCalibrationSpec,
    SolderingGuide,
    SolderingPhase,
    SolderingStep,
    format_pin_label,
)
from perfpilot.models.layout import (
    BentLeadBridge,
    DrcViolation,
    LayoutCandidate,
    PlacementItem,
)
from perfpilot.models.netlist import ComponentInstance, NetTieDef
from perfpilot.models.parts import FootprintDef, MountingVariant, PartDefinition
from perfpilot.models.project import (
    ProjectDocument,
    compute_candidate_content_hash,
    find_structural_netlist_errors,
)


class ExportBlockedError(ValueError):
    """Raised when attempting to export a candidate that failed hard-gated DRC."""


def resolve_candidate(
    project: ProjectDocument,
    candidate_id: str | None = None,
) -> LayoutCandidate:
    """Resolve target LayoutCandidate by explicit ID or active_candidate_id."""
    target_id = candidate_id or project.active_candidate_id
    if not target_id:
        raise ValueError("No candidate_id specified and project.active_candidate_id is None")
    for cand in project.candidates:
        if cand.candidate_id == target_id:
            return cand
    raise KeyError(f"Candidate {target_id!r} not found in project {project.project_id!r}")


def _classify_component_phase(fp: FootprintDef, variant: MountingVariant) -> SolderingPhase:
    """Classify component into low_component, ic_socket_header, or tall_module."""
    if fp.category == "axial":
        return "low_component"
    if fp.category in ("dip", "header", "connector", "trimmer"):
        return "ic_socket_header"
    if fp.category == "module" or variant.height_mm > 12.0:
        return "tall_module"
    if variant.height_mm <= 6.5:
        return "low_component"
    return "ic_socket_header"


def _compute_bend_dir(src_pt: GridPoint, next_pt: GridPoint, board: BoardSpec) -> str:
    """Describe bend direction using unified front/back printed board labels."""
    dx = next_pt.x - src_pt.x
    dy = next_pt.y - src_pt.y
    if dx > 0:
        front_dir, back_dir = "右(+X)", "左"
    elif dx < 0:
        front_dir, back_dir = "左(-X)", "右"
    elif dy > 0:
        front_dir, back_dir = "下(+Y)", "下"
    elif dy < 0:
        front_dir, back_dir = "上(-Y)", "上"
    else:
        front_dir, back_dir = "原地", "原地"
    src_lbl = gk.format_grid_label(src_pt, board)
    next_lbl = gk.format_grid_label(next_pt, board)
    return f"正面{front_dir} / 镜像背面{back_dir} ({src_lbl}→{next_lbl})"


def _format_path_labels(points: Sequence[GridPoint], board: BoardSpec) -> str:
    """Format polyline waypoints using unified printed board labels (start → turns → end)."""
    return " → ".join(gk.format_grid_label(pt, board) for pt in points)


def _format_intermediate_nodes(
    route_id: str,
    state: ProjectedBoardState,
    board: BoardSpec,
) -> str:
    """Format intermediate soldered junctions along a bare/bent route from shared ProjectedBoardState."""
    mid_pads = state.intermediate_solder_pads_by_route.get(route_id, [])
    if not mid_pads:
        return ""
    entries: list[str] = []
    for pt in mid_pads:
        partners: list[str] = []
        for term in state.solder_attachments.get(pt, []):
            if isinstance(term, LeadTerminal):
                partners.append(format_pin_label(term.refdes, term.physical_pin, term.logical_pin))
            elif isinstance(term, WireTerminal) and term.routing_id != route_id:
                partners.append(term.routing_id)
        pad_lbl = gk.format_grid_label(pt, board)
        if partners:
            entries.append(f"{pad_lbl}({', '.join(partners)})")
        else:
            entries.append(pad_lbl)
    return f" [沿途必焊: {'；'.join(entries)}]"


def _format_component_pin_swaps(pl: PlacementItem) -> list[str]:
    """Return formatted physical pin labels for every swapped pin on a component."""
    labels: list[str] = []
    for lpin, ppin in sorted(pl.pin_swap_map.items()):
        if ppin != lpin:
            labels.append(format_pin_label(pl.refdes, ppin, lpin))
    return labels


def _logical_pin_for_physical(pl: PlacementItem, physical_pin: str) -> str:
    """Find logical_pin mapped to physical_pin on placement, falling back to physical_pin."""
    for lpin, ppin in pl.pin_swap_map.items():
        if ppin == physical_pin:
            return lpin
    return physical_pin


def _build_bom_summary(
    project: ProjectDocument,
    cand: LayoutCandidate,
) -> list[BomItem]:
    """Build BOM summary including components and estimated wire material lengths."""
    grouped: dict[tuple[str, str, str, str | None, str | None], list[str]] = defaultdict(list)
    for comp in project.netlist.components:
        grouped[
            (comp.part_def_id, comp.footprint_id, comp.value, comp.part_number, comp.source_footprint)
        ].append(comp.refdes)

    bom: list[BomItem] = []
    for (part_id, fp_id, value, part_number, source_fp), refs in sorted(
        grouped.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2], kv[0][3] or "", kv[0][4] or "")
    ):
        part_def = project.parts.get(part_id)
        fp_def = project.footprints.get(fp_id)
        part_name = part_def.name if part_def else part_id
        fp_name = fp_def.name if fp_def else fp_id

        canonical_tokens = _PART_MODEL_CANONICAL_TOKENS.get(part_id)
        orig_model = (part_number or "").strip()
        if not orig_model and part_id.startswith(("ic_", "reg_", "npn_", "pnp_", "nmos_", "diode_")):
            cand_val = value.strip()
            if cand_val and cand_val.upper() not in _GENERIC_DIODE_VALUES:
                orig_model = cand_val

        bom_name = part_name
        if canonical_tokens and orig_model:
            upper_orig = orig_model.upper()
            if upper_orig not in _GENERIC_DIODE_VALUES and not any(
                tok in upper_orig for tok in canonical_tokens
            ):
                bom_name = f"{orig_model} (替代模型: {part_name})"

        spec = f"{value} ({fp_name})" + (f" [{part_number}]" if part_number else "")
        if source_fp and _is_smd_footprint(source_fp) and not _is_smd_footprint(fp_id):
            spec += f"；源封装 {source_fp} (SMD->直插转接/替代)"

        bom.append(
            BomItem(
                item_type="component",
                name=bom_name,
                value_or_spec=spec,
                quantity=len(refs),
                refdes_list=sorted(refs),
            )
        )

    routing = cand.routing
    if routing.top_insulated_jumpers:
        total_top_mm = sum(j.length_mm for j in routing.top_insulated_jumpers) * 1.15
        bom.append(
            BomItem(
                item_type="wire_material",
                name="正面绝缘跳线 (24AWG)",
                value_or_spec="insulated_solid_24awg (含15%裁剪余量)",
                quantity=len(routing.top_insulated_jumpers),
                estimated_length_mm=round(total_top_mm, 1),
            )
        )

    if routing.bottom_bare_traces:
        tinned_traces = [tr for tr in routing.bottom_bare_traces if tr.routing_method != "solder_bridge"]
        solder_bridges = [tr for tr in routing.bottom_bare_traces if tr.routing_method == "solder_bridge"]
        if tinned_traces:
            bare_mm = 0.0
            for tr in tinned_traces:
                for i in range(len(tr.path_points) - 1):
                    p1 = gk.grid_to_mm(tr.path_points[i], project.board)
                    p2 = gk.grid_to_mm(tr.path_points[i + 1], project.board)
                    bare_mm += gk.euclidean_distance_mm(p1, p2)
            bom.append(
                BomItem(
                    item_type="wire_material",
                    name="背面镀锡铜线",
                    value_or_spec="tinned_copper_wire (含15%余量)",
                    quantity=len(tinned_traces),
                    estimated_length_mm=round(bare_mm * 1.15, 1),
                )
            )
        if solder_bridges:
            bom.append(
                BomItem(
                    item_type="wire_material",
                    name="背面 1 格拖锡连接",
                    value_or_spec="solder_bridge (直接拖锡，无需剪线)",
                    quantity=len(solder_bridges),
                    estimated_length_mm=None,
                )
            )

    if routing.bottom_insulated_wires:
        ok_mm = sum(w.length_mm for w in routing.bottom_insulated_wires) * 1.15
        bom.append(
            BomItem(
                item_type="wire_material",
                name="背面 30AWG OK 绝缘飞线",
                value_or_spec="ok_wire_30awg (含15%余量)",
                quantity=len(routing.bottom_insulated_wires),
                estimated_length_mm=round(ok_mm, 1),
            )
        )

    return bom


def _build_multimeter_checks(
    project: ProjectDocument,
    cand: LayoutCandidate,
) -> list[ContinuityCheck]:
    """Build full physical-endpoint continuity (must_be_connected) and short-circuit (must_not_short) checks."""
    checks: list[ContinuityCheck] = []
    board = project.board
    pl_by_refdes = {pl.refdes: pl for pl in cand.placements}

    # 1. must_be_connected spanning star covering EVERY physical terminal of every multi-pin net
    for net in project.netlist.nets:
        if net.net_status == "single_pin_floating":
            continue
        pad_order: list[GridPoint] = []
        labels_by_pad: dict[GridPoint, list[str]] = {}
        for node in net.nodes:
            pl = pl_by_refdes.get(node.refdes)
            if pl is None:
                continue
            pt = pl.pin_grid_map.get(node.logical_pin)
            if pt is None:
                continue
            ppin = pl.pin_swap_map.get(node.logical_pin, node.logical_pin)
            lbl = format_pin_label(node.refdes, ppin, node.logical_pin)
            if pt not in labels_by_pad:
                pad_order.append(pt)
                labels_by_pad[pt] = [lbl]
            elif lbl not in labels_by_pad[pt]:
                labels_by_pad[pt].append(lbl)
        if len(pad_order) >= 2:
            pa = pad_order[0]
            la = " / ".join(labels_by_pad[pa])
            grid_a = gk.format_grid_label(pa, board)
            for pb in pad_order[1:]:
                lb = " / ".join(labels_by_pad[pb])
                grid_b = gk.format_grid_label(pb, board)
                checks.append(
                    ContinuityCheck(
                        check_type="must_be_connected",
                        risk_origin="actual_contact",
                        label=f"网络 {net.name}: {la} ({grid_a}) <-> {lb} ({grid_b})",
                        pad_a=pa,
                        pad_b=pb,
                        reason=f"验证网络 {net.name} ({net.net_class}) 端点导通",
                    )
                )

    # 2. must_be_connected for confirmed NetTies
    realization_by_tie = {r.tie_id: r for r in cand.routing.net_tie_realizations}
    for tie in project.netlist.net_ties:
        if not tie.confirmed_by_user:
            continue
        real = realization_by_tie.get(tie.tie_id)
        if tie.implementation == "single_pad_bridge":
            anchor = (real.pad if real else None) or tie.anchor_pad
            if anchor is not None:
                checks.append(
                    ContinuityCheck(
                        check_type="must_be_connected",
                        risk_origin="actual_contact",
                        label=(
                            f"NetTie {tie.tie_id} 单焊盘汇接 ({' + '.join(tie.connected_nets)}) "
                            f"@ {gk.format_grid_label(anchor, board)}"
                        ),
                        pad_a=anchor,
                        pad_b=anchor,
                        reason="确认星型单焊盘汇接点导通",
                    )
                )
        elif tie.implementation == "zero_ohm_resistor" and tie.bound_resistor_refdes:
            pl = pl_by_refdes.get(tie.bound_resistor_refdes)
            if pl and len(pl.pin_grid_map) >= 2:
                pts = list(pl.pin_grid_map.values())
                checks.append(
                    ContinuityCheck(
                        check_type="must_be_connected",
                        risk_origin="actual_contact",
                        label=(
                            f"NetTie {tie.tie_id} 0Ω 电阻 {tie.bound_resistor_refdes} "
                            f"({gk.format_grid_label(pts[0], board)} <-> {gk.format_grid_label(pts[1], board)})"
                        ),
                        pad_a=pts[0],
                        pad_b=pts[1],
                        reason=f"确认 0Ω 电阻已可靠桥接 {' + '.join(tie.connected_nets)}",
                    )
                )

    # 3. must_not_short from DRC violations (package_inherent & routing_introduced)
    pad_pin_labels: dict[GridPoint, list[str]] = defaultdict(list)
    for pl in cand.placements:
        for lpin, pt in pl.pin_grid_map.items():
            ppin = pl.pin_swap_map.get(lpin, lpin)
            pad_pin_labels[pt].append(format_pin_label(pl.refdes, ppin, lpin))

    seen_pairs: set[frozenset[GridPoint]] = set()
    for v in cand.evaluation.violations:
        if v.code in ("package_inherent_adjacent_pins", "routing_solder_bridge_risk") and len(v.coords) >= 2:
            pa, pb = v.coords[0], v.coords[1]
            pair_key = frozenset((pa, pb))
            if pair_key in seen_pairs:
                continue
            seen_pairs.add(pair_key)
            ga = gk.format_grid_label(pa, board)
            gb = gk.format_grid_label(pb, board)
            la = f"{' / '.join(pad_pin_labels[pa])} ({ga})" if pad_pin_labels.get(pa) else ga
            lb = f"{' / '.join(pad_pin_labels[pb])} ({gb})" if pad_pin_labels.get(pb) else gb
            checks.append(
                ContinuityCheck(
                    check_type="must_not_short",
                    risk_origin=v.risk_origin,
                    label=f"防连锡必测: {la} vs {lb} ({', '.join(v.involved_nets)})",
                    pad_a=pa,
                    pad_b=pb,
                    reason=v.message,
                )
            )

    # 4. Explicit power-vs-ground and power-vs-power rail short checks if not yet covered
    power_pads: list[tuple[str, GridPoint]] = []
    ground_pads: list[tuple[str, GridPoint]] = []
    for net in project.netlist.nets:
        for node in net.nodes:
            pl = pl_by_refdes.get(node.refdes)
            if pl is None:
                continue
            pt = pl.pin_grid_map.get(node.logical_pin)
            if pt is None:
                continue
            if net.net_class == "power":
                power_pads.append((net.net_id, pt))
            elif net.net_class == "ground":
                ground_pads.append((net.net_id, pt))
            break
    for p_id, p_pt in power_pads:
        for g_id, g_pt in ground_pads:
            pair_key = frozenset((p_pt, g_pt))
            if p_pt != g_pt and pair_key not in seen_pairs:
                seen_pairs.add(pair_key)
                checks.append(
                    ContinuityCheck(
                        check_type="must_not_short",
                        risk_origin="package_inherent",
                        label=(
                            f"电源-地防短路 ({p_id} @ {gk.format_grid_label(p_pt, board)} "
                            f"vs {g_id} @ {gk.format_grid_label(g_pt, board)})"
                        ),
                        pad_a=p_pt,
                        pad_b=g_pt,
                        reason="上电前必须用蜂鸣档确认电源与地之间无短路",
                    )
                )
    for i in range(len(power_pads)):
        for j in range(i + 1, len(power_pads)):
            p_id_a, p_pt_a = power_pads[i]
            p_id_b, p_pt_b = power_pads[j]
            pair_key = frozenset((p_pt_a, p_pt_b))
            if p_pt_a != p_pt_b and pair_key not in seen_pairs:
                seen_pairs.add(pair_key)
                checks.append(
                    ContinuityCheck(
                        check_type="must_not_short",
                        risk_origin="package_inherent",
                        label=(
                            f"电源轨间防短路 ({p_id_a} @ {gk.format_grid_label(p_pt_a, board)} "
                            f"vs {p_id_b} @ {gk.format_grid_label(p_pt_b, board)})"
                        ),
                        pad_a=p_pt_a,
                        pad_b=p_pt_b,
                        reason="上电前必须用蜂鸣档确认不同电源轨之间无短路",
                    )
                )

    return checks


def _build_soldering_guide_with_live_eval(
    project: ProjectDocument,
    candidate_id: str | None = None,
    guide_revision: int | None = None,
) -> tuple[SolderingGuide, LayoutCandidate]:
    """Build a dependency-DAG SolderingGuide against live DRC and return (guide, live_candidate)."""
    structural_errors = find_structural_netlist_errors(project.netlist, project.parts)
    if structural_errors:
        raise ExportBlockedError(
            "Netlist has unresolved structural error(s); export is blocked: "
            + "; ".join(structural_errors)
        )

    cand = resolve_candidate(project, candidate_id=candidate_id)
    live_eval = evaluate_candidate(
        project,
        cand.placements,
        cand.routing,
        strategy_profile=cand.strategy_profile,
        acknowledged_warning_ids=cand.evaluation.acknowledged_warning_ids,
    )
    if not live_eval.software_solderable or live_eval.solderability_status == "blocked_invalid":
        hard_codes = sorted({v.code for v in live_eval.violations if v.severity == "error"})
        unrouted = [u.net_id for u in cand.routing.unrouted_nets]
        detail_parts: list[str] = []
        if hard_codes:
            detail_parts.append(f"hard_errors={hard_codes}")
        if unrouted:
            detail_parts.append(f"unrouted_nets={unrouted}")
        detail = (", " + ", ".join(detail_parts)) if detail_parts else ""
        raise ExportBlockedError(
            f"Candidate {cand.candidate_id!r} failed live hard-gated DRC "
            f"(status={live_eval.solderability_status}{detail}); export is blocked."
        )

    live_cand = cand.model_copy(update={"evaluation": live_eval})
    proj_state = project_board_state(
        project.board,
        project.netlist,
        project.parts,
        project.footprints,
        live_cand.placements,
        live_cand.routing,
    )

    content_hash = compute_candidate_content_hash(
        project.board,
        project.netlist,
        project.parts,
        project.footprints,
        live_cand,
        project.constraints,
    )

    ack_ids = set(live_eval.acknowledged_warning_ids)
    unacknowledged_risks: list[DrcViolation] = [
        v
        for v in live_eval.violations
        if v.action_level == "confirm_required" and v.violation_id not in ack_ids
    ]

    bom_summary = _build_bom_summary(project, live_cand)

    pl_by_refdes = {pl.refdes: pl for pl in cand.placements}
    comp_by_refdes = {c.refdes: c for c in project.netlist.components}
    pad_to_refdes: dict[GridPoint, set[str]] = defaultdict(set)
    for pl in cand.placements:
        for pt in pl.pin_grid_map.values():
            pad_to_refdes[pt].add(pl.refdes)

    # Classify components into installation phases
    phase_components: dict[SolderingPhase, list[str]] = {
        "low_component": [],
        "ic_socket_header": [],
        "tall_module": [],
    }
    comp_phase: dict[str, SolderingPhase] = {}
    for pl in cand.placements:
        comp = comp_by_refdes[pl.refdes]
        fp = project.footprints[comp.footprint_id]
        variant = next(v for v in fp.mounting_variants if v.variant_id == pl.variant_id)
        ph = _classify_component_phase(fp, variant)
        phase_components[ph].append(pl.refdes)
        comp_phase[pl.refdes] = ph

    phase_order = {"low_component": 1, "ic_socket_header": 2, "tall_module": 3}

    # Map bent-lead bridges by source_refdes
    bridges_by_source: dict[str, list[BentLeadBridge]] = defaultdict(list)
    bridge_target_refs: dict[str, set[str]] = {}
    for br in cand.routing.bent_lead_bridges:
        bridges_by_source[br.source_refdes].append(br)
        trefs = set(pad_to_refdes.get(br.target_pad, set()))
        if br.target_refdes_pin and "." in br.target_refdes_pin:
            trefs.add(br.target_refdes_pin.split(".", 1)[0])
        trefs.discard(br.source_refdes)
        bridge_target_refs[br.bridge_id] = trefs

    steps: list[SolderingStep] = []
    comp_install_step: dict[str, int] = {}
    last_step_idx: int | None = None

    def _add_step(
        phase: SolderingPhase,
        view_side: str,
        title: str,
        instruction: str,
        depends_on: list[int],
        highlight_ids: list[str] | None = None,
        keep_lead_pins: list[KeepLeadPin] | None = None,
    ) -> int:
        nonlocal last_step_idx
        idx = len(steps)
        steps.append(
            SolderingStep(
                step_index=idx,
                depends_on_steps=sorted(set(depends_on)),
                phase=phase,
                view_side=view_side,  # type: ignore[arg-type]
                title=title,
                instruction=instruction,
                highlight_ids=highlight_ids or [],
                keep_lead_pins=keep_lead_pins or [],
            )
        )
        last_step_idx = idx
        return idx

    # Phase 1: Top insulated jumpers (before flush/low components)
    if cand.routing.top_insulated_jumpers:
        jumper_desc = "；".join(
            f"{j.jumper_id}[{j.net_id} | 24AWG正面绝缘跨线]: {_format_path_labels(j.waypoints, project.board)}"
            for j in cand.routing.top_insulated_jumpers
        )
        _add_step(
            phase="top_jumper",
            view_side="top",
            title="正面预装绝缘跳线 (24AWG)",
            instruction=f"先在正面插入并固定以下绝缘跳线（避免后续被贴板器件压住）：{jumper_desc}",
            depends_on=[],
            highlight_ids=[j.jumper_id for j in cand.routing.top_insulated_jumpers],
        )

    # Phase 2..4: Component installation from low to tall
    phase_titles: dict[SolderingPhase, str] = {
        "low_component": "插装低矮贴板器件（电阻 / 瓷片电容 / 卧式与矮立式元件）",
        "ic_socket_header": "插装中等高度器件（IC 座 / 排针 / 接插件 / 按键 / LED / 电解电容）",
        "tall_module": "插装高大模块与超高器件（开发板 / 显示屏 / 电源模块 / 高立式器件）",
    }
    for ph in ("low_component", "ic_socket_header", "tall_module"):
        refs = sorted(phase_components[ph])
        if not refs:
            continue
        keep_pins: list[KeepLeadPin] = []
        swap_notes: list[str] = []
        polarity_notes: list[str] = []
        mated_plug_notes: list[str] = []
        bare_clip_refs: list[str] = []

        pin_net_by_ref_lp: dict[tuple[str, str], str] = {}
        for net_h in project.netlist.nets:
            for node_h in net_h.nodes:
                pin_net_by_ref_lp[(node_h.refdes, node_h.logical_pin)] = net_h.net_id

        for ref in refs:
            pl = pl_by_refdes[ref]
            comp = comp_by_refdes[ref]
            fp = project.footprints[comp.footprint_id]
            swap_notes.extend(_format_component_pin_swaps(pl))
            if fp.category == "header":
                nc_set_h = set(comp.nc_pins)
                hdr_nets = sorted(
                    {
                        pin_net_by_ref_lp[(ref, lp)]
                        for lp in pl.pin_grid_map
                        if lp not in nc_set_h and (ref, lp) in pin_net_by_ref_lp
                    }
                )
                if comp.header_interface_mode == "mated_plug" and len(hdr_nets) >= 2:
                    mated_plug_notes.append(f"{ref}({comp.value})")
                elif comp.header_interface_mode == "bare_clip":
                    bare_clip_refs.append(ref)
            if fp.polarity_marker is not None:
                rot_side = gk.rotate_side(fp.polarity_marker.local_side, pl.rotation)
                polarity_notes.append(
                    f"{ref}({fp.polarity_marker.type} @ {rot_side}, Pin {fp.polarity_marker.physical_pin})"
                )

            for br in bridges_by_source.get(ref, []):
                trefs = bridge_target_refs.get(br.bridge_id, set())
                deferred = any(
                    phase_order.get(comp_phase.get(tr, ph), 99) > phase_order[ph]
                    for tr in trefs
                )
                lpin = _logical_pin_for_physical(pl, br.source_physical_pin)
                src_pt = br.path_points[0]
                next_pt = br.path_points[1]
                bend_dir = _compute_bend_dir(src_pt, next_pt, project.board)
                keep_len = round(br.bend_length_grids * project.board.pitch_mm + 3.0, 2)
                note = (
                    f"目标孔器件({', '.join(sorted(trefs))})尚未插装，引脚留长勿剪、暂不弯折以防堵孔"
                    if deferred
                    else "引脚留长勿剪，待进入背面弯脚步骤时统一弯折焊接"
                )
                keep_pins.append(
                    KeepLeadPin(
                        refdes=ref,
                        physical_pin=br.source_physical_pin,
                        logical_pin=lpin,
                        action="keep_untrimmed_defer_fold",
                        keep_length_mm=keep_len,
                        bend_dir=bend_dir,
                        target_pad=br.target_pad,
                        note=note,
                    )
                )

        parts_desc = [f"{r}({comp_by_refdes[r].value})" for r in refs]
        inst_lines = [f"正面插装：{', '.join(parts_desc)}。"]
        if polarity_notes:
            inst_lines.append("极性/缺口方向确认：" + "；".join(polarity_notes) + "。")
        if swap_notes:
            inst_lines.append("引脚互换注意（按物理引脚焊接）：" + "；".join(swap_notes) + "。")
        if mated_plug_notes:
            inst_lines.append(
                "固定插头排针安全提示（相邻 2.54mm 异网排针严禁裸鳄鱼夹直接夹持，须使用带绝缘胶壳的杜邦线/整体插头连接）："
                + "、".join(mated_plug_notes)
                + "。"
            )
        if bare_clip_refs:
            inst_lines.append(
                "裸排针防短路确认（"
                + "、".join(bare_clip_refs)
                + "）：单排连针仅接同一网络，异网排针已至少间隔 2 个空孔（中心距 >= 7.62mm）。"
            )
        if keep_pins:
            inst_lines.append("两段式留脚提示：下列引脚暂留长勿剪短，也勿提前弯折。")

        deps = [last_step_idx] if last_step_idx is not None else []
        step_idx = _add_step(
            phase=ph,  # type: ignore[arg-type]
            view_side="top",
            title=phase_titles[ph],
            instruction=" ".join(inst_lines),
            depends_on=deps,
            highlight_ids=refs,
            keep_lead_pins=keep_pins,
        )
        for ref in refs:
            comp_install_step[ref] = step_idx

    all_install_steps = sorted(set(comp_install_step.values()))

    # Phase 5: Bent lead fold and solder (depends on BOTH source & target install steps!)
    if cand.routing.bent_lead_bridges:
        fold_keep_pins: list[KeepLeadPin] = []
        fold_deps: set[int] = set()
        fold_descs: list[str] = []
        for br in cand.routing.bent_lead_bridges:
            if br.source_refdes in comp_install_step:
                fold_deps.add(comp_install_step[br.source_refdes])
            for tref in bridge_target_refs.get(br.bridge_id, set()):
                if tref in comp_install_step:
                    fold_deps.add(comp_install_step[tref])
            pl = pl_by_refdes[br.source_refdes]
            lpin = _logical_pin_for_physical(pl, br.source_physical_pin)
            pin_label = format_pin_label(br.source_refdes, br.source_physical_pin, lpin)
            bend_dir = _compute_bend_dir(br.path_points[0], br.path_points[1], project.board)
            path_lbl = _format_path_labels(br.path_points, project.board)
            target_lbl = gk.format_grid_label(br.target_pad, project.board)
            mid_str = _format_intermediate_nodes(br.bridge_id, proj_state, project.board)
            fold_keep_pins.append(
                KeepLeadPin(
                    refdes=br.source_refdes,
                    physical_pin=br.source_physical_pin,
                    logical_pin=lpin,
                    action="keep_and_fold_now",
                    keep_length_mm=round(br.bend_length_grids * project.board.pitch_mm + 2.0, 2),
                    bend_dir=bend_dir,
                    target_pad=br.target_pad,
                    note=f"沿 {path_lbl} 弯折至孔位 {target_lbl} 焊接{mid_str}",
                )
            )
            fold_descs.append(f"{br.bridge_id}[{br.net_id} | 背面弯脚]: {pin_label} ({path_lbl}){mid_str}")

        _add_step(
            phase="bent_lead_fold_and_solder",
            view_side="bottom_mirror",
            title="背面弯脚搭接与剪脚",
            instruction="确认目标孔器件已插装固定后，在镜像背面将留长引脚弯折搭接并焊接：" + "；".join(fold_descs),
            depends_on=sorted(fold_deps) if fold_deps else ([last_step_idx] if last_step_idx is not None else []),
            highlight_ids=[br.bridge_id for br in cand.routing.bent_lead_bridges],
            keep_lead_pins=fold_keep_pins,
        )

    # Phase 6: Explicit NetTie bridge steps
    real_by_tie = {r.tie_id: r for r in cand.routing.net_tie_realizations}
    for tie in project.netlist.net_ties:
        if not tie.confirmed_by_user:
            continue
        nets_str = " + ".join(tie.connected_nets)
        real = real_by_tie.get(tie.tie_id)
        if tie.implementation == "single_pad_bridge":
            anchor = (real.pad if real else None) or tie.anchor_pad
            if anchor is not None:
                anchor_lbl = gk.format_grid_label(anchor, project.board)
                _add_step(
                    phase="net_tie_bridge",
                    view_side="bottom_mirror",
                    title=f"NetTie 单焊盘星型汇接 ({tie.tie_id})",
                    instruction=(
                        f"单焊盘星型汇接点（{nets_str} 仅在纸模孔位 {anchor_lbl} 汇接，其余位置严禁短接）。"
                    ),
                    depends_on=all_install_steps or ([last_step_idx] if last_step_idx is not None else []),
                    highlight_ids=[tie.tie_id],
                )
        elif tie.implementation == "zero_ohm_resistor" and tie.bound_resistor_refdes:
            deps = (
                [comp_install_step[tie.bound_resistor_refdes]]
                if tie.bound_resistor_refdes in comp_install_step
                else all_install_steps
            )
            _add_step(
                phase="net_tie_bridge",
                view_side="top",
                title=f"NetTie 0Ω 桥接电阻 ({tie.bound_resistor_refdes})",
                instruction=(
                    f"插装并焊接 0Ω 桥接电阻 {tie.bound_resistor_refdes}，实现 {nets_str} 单点桥接"
                    "（两网络铜箔在背面保持物理隔离）。"
                ),
                depends_on=deps,
                highlight_ids=[tie.tie_id, tie.bound_resistor_refdes],
            )

    # Phase 7: Power & ground bare trunks
    net_by_id = {n.net_id: n for n in project.netlist.nets}
    power_traces = [
        tr
        for tr in cand.routing.bottom_bare_traces
        if tr.is_power_trunk
        or (tr.net_id in net_by_id and net_by_id[tr.net_id].net_class in ("power", "ground"))
    ]
    signal_traces = [tr for tr in cand.routing.bottom_bare_traces if tr not in power_traces]

    def _format_bare_trace_desc(tr) -> str:
        mat = "背面1格拖锡" if tr.routing_method == "solder_bridge" else "背面镀锡铜线"
        path_lbl = _format_path_labels(tr.path_points, project.board)
        mid_str = _format_intermediate_nodes(tr.trace_id, proj_state, project.board)
        return f"{tr.trace_id}[{tr.net_id} | {mat}]: {path_lbl}{mid_str}"

    if power_traces:
        trace_desc = "；".join(_format_bare_trace_desc(tr) for tr in power_traces)
        _add_step(
            phase="power_bus",
            view_side="bottom_mirror",
            title="背面焊接电源与地干线",
            instruction=f"在镜像背面按纸模行列号完成电源/地干线（直线经过的空孔无需逐孔上锡，方括号内为沿途必焊交点）：{trace_desc}",
            depends_on=[last_step_idx] if last_step_idx is not None else all_install_steps,
            highlight_ids=[tr.trace_id for tr in power_traces],
        )

    # Phase 8: Bare signal traces
    if signal_traces:
        sig_desc = "；".join(_format_bare_trace_desc(tr) for tr in signal_traces)
        _add_step(
            phase="bare_signal_trace",
            view_side="bottom_mirror",
            title="背面焊接信号裸线与拖锡",
            instruction=f"在镜像背面按纸模行列号完成信号裸线与1格拖锡（注意与相邻异网焊盘保持间距防连锡）：{sig_desc}",
            depends_on=[last_step_idx] if last_step_idx is not None else all_install_steps,
            highlight_ids=[tr.trace_id for tr in signal_traces],
        )

    # Phase 9: Bottom 30AWG OK wires
    if cand.routing.bottom_insulated_wires:
        ok_desc = "；".join(
            f"{w.wire_id}[{w.net_id} | 背面30AWG OK绝缘线]: {_format_path_labels(w.waypoints, project.board)}"
            for w in cand.routing.bottom_insulated_wires
        )
        _add_step(
            phase="bottom_ok_wire",
            view_side="bottom_mirror",
            title="背面飞线 (30AWG 绝缘 OK 线)",
            instruction=f"在裸线焊接完成后，表贴焊接背面 30AWG 绝缘 OK 线（控叠层≤2）：{ok_desc}",
            depends_on=[last_step_idx] if last_step_idx is not None else all_install_steps,
            highlight_ids=[w.wire_id for w in cand.routing.bottom_insulated_wires],
        )

    # Phase 10: Test points
    if cand.routing.test_point_pads:
        gnd_net_ids = {n.net_id for n in project.netlist.nets if n.net_class == "ground"}
        dedicated_descs: list[str] = []
        probe_descs: list[str] = []
        for tp in cand.routing.test_point_pads:
            pad_lbl = gk.format_grid_label(tp.pad, project.board)
            main_entry = f"{tp.label}({tp.net_id} @ {pad_lbl})"
            if tp.realization_mode == "dedicated_pin":
                dedicated_descs.append(main_entry)
            else:
                probe_descs.append(main_entry)
            if tp.paired_gnd_pad is not None:
                gnd_lbl = gk.format_grid_label(tp.paired_gnd_pad, project.board)
                matched_gnd = next(
                    (nid for nid in sorted(proj_state.pad_nets.get(tp.paired_gnd_pad, set())) if nid in gnd_net_ids),
                    "GND",
                )
                if tp.paired_gnd_mode == "dedicated_pin":
                    dedicated_descs.append(f"{tp.label} 配对独立地针({matched_gnd} @ {gnd_lbl})")
                else:
                    probe_descs.append(f"{tp.label} 参考地焊盘({matched_gnd} @ {gnd_lbl})")

        inst_parts: list[str] = []
        if dedicated_descs:
            inst_parts.append("正面空孔插装并焊接独立测试针：" + "；".join(dedicated_descs) + "。")
        if probe_descs:
            inst_parts.append("背面已有焊盘直接搭表笔测量（孔已被器件/跨线占用，勿另插表笔座）：" + "；".join(probe_descs) + "。")
        step_title = "安装与核对测试点" if dedicated_descs else "核对背面直测测试点"
        _add_step(
            phase="test_point",
            view_side="top" if dedicated_descs else "bottom_mirror",
            title=step_title,
            instruction=" ".join(inst_parts),
            depends_on=[last_step_idx] if last_step_idx is not None else all_install_steps,
            highlight_ids=[tp.label for tp in cand.routing.test_point_pads],
        )

    multimeter_checks = _build_multimeter_checks(project, live_cand)
    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    rev = guide_revision if guide_revision is not None else (
        (project.soldering_guide.guide_revision + 1) if project.soldering_guide else 1
    )

    guide = SolderingGuide(
        candidate_id=live_cand.candidate_id,
        candidate_revision=live_cand.candidate_revision,
        guide_revision=rev,
        generated_at=now_iso,
        candidate_content_hash=content_hash,
        is_outdated=False,
        unacknowledged_risks=unacknowledged_risks,
        mirror_spec=MirrorSpec(),
        print_calibration=PrintCalibrationSpec(pitch_mm=project.board.pitch_mm),
        bom_summary=bom_summary,
        steps=steps,
        multimeter_checks=multimeter_checks,
    )

    # Secondary DRC verification of craft_sequence DAG and overall solderability
    recheck = evaluate_candidate(
        project,
        live_cand.placements,
        live_cand.routing,
        strategy_profile=live_cand.strategy_profile,
        acknowledged_warning_ids=live_eval.acknowledged_warning_ids,
        soldering_guide=guide,
    )
    seq_conflicts = [v for v in recheck.violations if v.code == "sequence_conflict"]
    if seq_conflicts:
        raise RuntimeError(
            "Generated SolderingGuide failed craft_sequence DRC: "
            + "; ".join(v.message for v in seq_conflicts)
        )
    if not recheck.software_solderable or recheck.solderability_status == "blocked_invalid":
        hard_codes = sorted({v.code for v in recheck.violations if v.severity == "error"})
        raise ExportBlockedError(
            f"Candidate {live_cand.candidate_id!r} failed post-guide live DRC "
            f"(status={recheck.solderability_status}, hard_errors={hard_codes}); export is blocked."
        )

    recheck_ack_ids = set(recheck.acknowledged_warning_ids)
    recheck_unacked = [
        v
        for v in recheck.violations
        if v.action_level == "confirm_required" and v.violation_id not in recheck_ack_ids
    ]
    if recheck_unacked != guide.unacknowledged_risks:
        guide = guide.model_copy(update={"unacknowledged_risks": recheck_unacked})

    live_cand = live_cand.model_copy(update={"evaluation": recheck})
    return guide, live_cand


def build_soldering_guide(
    project: ProjectDocument,
    candidate_id: str | None = None,
    guide_revision: int | None = None,
) -> SolderingGuide:
    """Build a dependency-DAG SolderingGuide and verify 0 sequence_conflict via live DRC."""
    guide, _ = _build_soldering_guide_with_live_eval(
        project,
        candidate_id=candidate_id,
        guide_revision=guide_revision,
    )
    return guide
