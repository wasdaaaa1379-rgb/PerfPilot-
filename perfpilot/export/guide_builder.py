"""Step 1: Dependency-DAG SolderingGuide and multimeter continuity checklist builder."""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Sequence

from perfpilot import geometry_kernel as gk
from perfpilot.drc import evaluate_candidate
from perfpilot.models.board import BoardSpec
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
from perfpilot.models.project import ProjectDocument, compute_candidate_content_hash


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


def _compute_bend_dir(src_pt: GridPoint, next_pt: GridPoint, cols: int) -> str:
    """Describe bend direction in front coordinates and mirrored back-view coordinates."""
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
    src_back = gk.front_to_back_grid(src_pt, cols)
    next_back = gk.front_to_back_grid(next_pt, cols)
    return f"正面{front_dir} / 镜像背面{back_dir} ({src_back.x},{src_back.y})->({next_back.x},{next_back.y})"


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
    grouped: dict[tuple[str, str, str, str | None], list[str]] = defaultdict(list)
    for comp in project.netlist.components:
        grouped[(comp.part_def_id, comp.footprint_id, comp.value, comp.part_number)].append(comp.refdes)

    bom: list[BomItem] = []
    for (part_id, fp_id, value, part_number), refs in sorted(grouped.items()):
        part_def = project.parts.get(part_id)
        fp_def = project.footprints.get(fp_id)
        part_name = part_def.name if part_def else part_id
        fp_name = fp_def.name if fp_def else fp_id
        spec = f"{value} ({fp_name})" + (f" [{part_number}]" if part_number else "")
        bom.append(
            BomItem(
                item_type="component",
                name=part_name,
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
    """Build multimeter continuity (must_be_connected) and short-circuit (must_not_short) checks."""
    checks: list[ContinuityCheck] = []
    pl_by_refdes = {pl.refdes: pl for pl in cand.placements}
    comp_by_refdes = {c.refdes: c for c in project.netlist.components}

    # 1. must_be_connected for every multi-pin net
    for net in project.netlist.nets:
        pad_labels: list[tuple[GridPoint, str]] = []
        for node in net.nodes:
            pl = pl_by_refdes.get(node.refdes)
            if pl is None:
                continue
            pt = pl.pin_grid_map.get(node.logical_pin)
            if pt is None:
                continue
            ppin = pl.pin_swap_map.get(node.logical_pin, node.logical_pin)
            pad_labels.append((pt, format_pin_label(node.refdes, ppin, node.logical_pin)))
        if len(pad_labels) >= 2:
            pa, la = pad_labels[0]
            pb, lb = pad_labels[-1]
            if pa != pb:
                checks.append(
                    ContinuityCheck(
                        check_type="must_be_connected",
                        risk_origin="actual_contact",
                        label=f"网络 {net.name}: {la} <-> {lb}",
                        pad_a=pa,
                        pad_b=pb,
                        reason=f"验证网络 {net.name} ({net.net_class}) 导通",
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
                        label=f"NetTie {tie.tie_id} 单焊盘汇接 ({' + '.join(tie.connected_nets)})",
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
                        label=f"NetTie {tie.tie_id} 0Ω 电阻 {tie.bound_resistor_refdes}",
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
            la = (
                f"{' / '.join(pad_pin_labels[pa])} ({pa.x},{pa.y})"
                if pad_pin_labels.get(pa)
                else f"({pa.x},{pa.y})"
            )
            lb = (
                f"{' / '.join(pad_pin_labels[pb])} ({pb.x},{pb.y})"
                if pad_pin_labels.get(pb)
                else f"({pb.x},{pb.y})"
            )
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

    # 4. Explicit power vs ground check if not yet covered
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
    if power_pads and ground_pads:
        p_id, p_pt = power_pads[0]
        g_id, g_pt = ground_pads[0]
        if p_pt != g_pt and frozenset((p_pt, g_pt)) not in seen_pairs:
            checks.append(
                ContinuityCheck(
                    check_type="must_not_short",
                    risk_origin="package_inherent",
                    label=f"电源-地防短路 ({p_id} vs {g_id})",
                    pad_a=p_pt,
                    pad_b=g_pt,
                    reason="上电前必须用蜂鸣档确认电源与地之间无短路",
                )
            )

    return checks


def _build_soldering_guide_with_live_eval(
    project: ProjectDocument,
    candidate_id: str | None = None,
    guide_revision: int | None = None,
) -> tuple[SolderingGuide, LayoutCandidate]:
    """Build a dependency-DAG SolderingGuide against live DRC and return (guide, live_candidate)."""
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
        jumper_desc = "; ".join(
            f"{j.jumper_id}({j.net_id}: ({j.start_hole.x},{j.start_hole.y})->({j.end_hole.x},{j.end_hole.y}))"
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

        for ref in refs:
            pl = pl_by_refdes[ref]
            comp = comp_by_refdes[ref]
            fp = project.footprints[comp.footprint_id]
            swap_notes.extend(_format_component_pin_swaps(pl))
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
                bend_dir = _compute_bend_dir(src_pt, next_pt, project.board.cols)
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
            bend_dir = _compute_bend_dir(br.path_points[0], br.path_points[1], project.board.cols)
            target_back = gk.front_to_back_grid(br.target_pad, project.board.cols)
            fold_keep_pins.append(
                KeepLeadPin(
                    refdes=br.source_refdes,
                    physical_pin=br.source_physical_pin,
                    logical_pin=lpin,
                    action="keep_and_fold_now",
                    keep_length_mm=round(br.bend_length_grids * project.board.pitch_mm + 2.0, 2),
                    bend_dir=bend_dir,
                    target_pad=br.target_pad,
                    note=f"弯折至背面孔 ({target_back.x},{target_back.y}) 焊接",
                )
            )
            fold_descs.append(f"{pin_label} -> 背面({target_back.x},{target_back.y}) [{br.net_id}]")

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
                anchor_back = gk.front_to_back_grid(anchor, project.board.cols)
                _add_step(
                    phase="net_tie_bridge",
                    view_side="bottom_mirror",
                    title=f"NetTie 单焊盘星型汇接 ({tie.tie_id})",
                    instruction=(
                        f"单焊盘星型汇接点（{nets_str} 仅在正面孔 ({anchor.x},{anchor.y}) / "
                        f"背面镜像孔 ({anchor_back.x},{anchor_back.y}) 汇接，其余位置严禁短接）。"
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

    if power_traces:
        trace_desc = "; ".join(
            f"{tr.trace_id}({tr.net_id}: 背面({gk.front_to_back_grid(tr.start_pad, project.board.cols).x},"
            f"{gk.front_to_back_grid(tr.start_pad, project.board.cols).y})->"
            f"({gk.front_to_back_grid(tr.end_pad, project.board.cols).x},"
            f"{gk.front_to_back_grid(tr.end_pad, project.board.cols).y}))"
            for tr in power_traces
        )
        _add_step(
            phase="power_bus",
            view_side="bottom_mirror",
            title="背面焊接电源与地干线",
            instruction=f"在镜像背面使用镀锡铜线或拖锡完成电源/地干线：{trace_desc}",
            depends_on=[last_step_idx] if last_step_idx is not None else all_install_steps,
            highlight_ids=[tr.trace_id for tr in power_traces],
        )

    # Phase 8: Bare signal traces
    if signal_traces:
        sig_desc = "; ".join(
            f"{tr.trace_id}({tr.net_id})" for tr in signal_traces
        )
        _add_step(
            phase="bare_signal_trace",
            view_side="bottom_mirror",
            title="背面焊接信号裸线",
            instruction=f"在镜像背面完成信号裸线走线（注意与相邻异网焊盘保持间距防连锡）：{sig_desc}",
            depends_on=[last_step_idx] if last_step_idx is not None else all_install_steps,
            highlight_ids=[tr.trace_id for tr in signal_traces],
        )

    # Phase 9: Bottom 30AWG OK wires
    if cand.routing.bottom_insulated_wires:
        ok_desc = "; ".join(
            f"{w.wire_id}({w.net_id}: 背面({gk.front_to_back_grid(w.start_pad, project.board.cols).x},"
            f"{gk.front_to_back_grid(w.start_pad, project.board.cols).y})->"
            f"({gk.front_to_back_grid(w.end_pad, project.board.cols).x},"
            f"{gk.front_to_back_grid(w.end_pad, project.board.cols).y}))"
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
        tp_desc = "; ".join(
            f"{tp.label}({tp.net_id} @ ({tp.pad.x},{tp.pad.y})"
            + (f", GND @ ({tp.paired_gnd_pad.x},{tp.paired_gnd_pad.y})" if tp.paired_gnd_pad else "")
            + ")"
            for tp in cand.routing.test_point_pads
        )
        _add_step(
            phase="test_point",
            view_side="top",
            title="焊接测试点表笔座",
            instruction=f"正面插装并焊接测试点（及配对地测试针）：{tp_desc}",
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
