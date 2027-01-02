"""Single-point interactive component editing, Copy-on-Edit derivation, and locking transactions."""

from __future__ import annotations

import math
import re
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, cast

from perfpilot import geometry_kernel as gk
from perfpilot.drc.evaluator import evaluate_candidate
from perfpilot.drc.grid_state import expand_routing_to_segments, project_board_state
from perfpilot.models.common import GridPoint, RectMM, RotationDeg
from perfpilot.models.constraints import LockedPlacement, normalize_pin_swap_map
from perfpilot.models.layout import (
    BareRoutingMethod,
    BottomBareTrace,
    BottomInsulatedWire,
    LayoutCandidate,
    PlacementItem,
    RoutingSolution,
    SolveStatus,
    TestPointPad,
    TopInsulatedJumper,
)
from perfpilot.models.project import (
    ProjectDocument,
    compute_candidate_content_hash,
    validate_pin_swap_map,
)
from perfpilot.solver.route_invalidation import (
    InvalidationResult,
    compute_ratsnest_edges,
    compute_unrouted_and_ratsnest,
    invalidate_routing_after_placement_edit,
)
from perfpilot.solver.router import route_board

_EDIT_CAND_SUFFIX_RE = re.compile(r"_edit(\d+)$")
_VALID_REROUTE_MODES = frozenset({"unrouted_only", "affected_nets", "full_keep_placements"})
_VALID_ADD_ROUTE_TYPES = frozenset({"bottom_bare", "top_insulated", "bottom_insulated"})
_VALID_DELETE_ROUTE_TYPES = frozenset(
    {"bottom_bare", "bent_lead", "top_insulated", "bottom_insulated"}
)
_VALID_BARE_METHODS = frozenset({"tinned_copper_wire", "solder_bridge"})


@dataclass
class ComponentEditResult:
    """Result of applying a single component geometry edit transaction."""

    doc: ProjectDocument
    candidate_id: str
    source_candidate_id: str | None
    invalidation: InvalidationResult
    ratsnest: list[dict[str, Any]]


@dataclass
class LockEditResult:
    """Result of locking or unlocking a component in the active candidate."""

    doc: ProjectDocument
    candidate_id: str
    source_candidate_id: str | None
    locked: bool
    ratsnest: list[dict[str, Any]]


@dataclass
class RerouteResult:
    """Result of applying an incremental or full-keep-placements reroute transaction."""

    doc: ProjectDocument
    candidate_id: str
    source_candidate_id: str | None
    mode: str
    rerouted_nets: list[str]
    preserved_nets: list[str]
    ratsnest: list[dict[str, Any]]


@dataclass
class RouteEditResult:
    """Result of manually adding or deleting a single route with Copy-on-Edit."""

    doc: ProjectDocument
    candidate_id: str
    source_candidate_id: str | None
    action: Literal["add", "delete"]
    route_type: str
    route_id: str
    net_id: str
    invalid_test_points: list[str]
    ratsnest: list[dict[str, Any]]


def is_edit_candidate_id(candidate_id: str) -> bool:
    """Return True if candidate_id follows the interactive edit derivation naming pattern."""
    return _EDIT_CAND_SUFFIX_RE.search(candidate_id) is not None


def infer_source_candidate_id(
    candidate_id: str,
    candidates: Sequence[LayoutCandidate],
) -> str | None:
    """Infer the base auto-solve candidate_id from an edit-derived candidate_id if present."""
    if not is_edit_candidate_id(candidate_id):
        return None
    base_id = _EDIT_CAND_SUFFIX_RE.sub("", candidate_id)
    if any(c.candidate_id == base_id for c in candidates):
        return base_id
    return None


def _resolve_active_candidate(
    doc: ProjectDocument,
    candidate_id: str | None = None,
) -> LayoutCandidate:
    if not doc.candidates:
        raise ValueError("当前工程尚无候选布局方案，请先执行求解。")
    target_id = candidate_id or doc.active_candidate_id
    if target_id is not None:
        for cand in doc.candidates:
            if cand.candidate_id == target_id:
                return cand
        raise ValueError(f"未找到候选方案: {target_id!r}")
    return doc.candidates[-1]


def _prepare_edit_candidate_slot(
    doc: ProjectDocument,
    active_cand: LayoutCandidate,
) -> tuple[str, bool, int, str | None]:
    """Copy-on-Edit slot resolution: never mutate non-edit historical candidates."""
    if is_edit_candidate_id(active_cand.candidate_id):
        return (
            active_cand.candidate_id,
            False,
            active_cand.candidate_revision + 1,
            infer_source_candidate_id(active_cand.candidate_id, doc.candidates),
        )
    existing_ids = {c.candidate_id for c in doc.candidates}
    idx = 1
    derived_id = f"{active_cand.candidate_id}_edit{idx}"
    while derived_id in existing_ids:
        idx += 1
        derived_id = f"{active_cand.candidate_id}_edit{idx}"
    return derived_id, True, 1, active_cand.candidate_id


def _parse_origin(origin: GridPoint | Mapping[str, Any]) -> GridPoint:
    if isinstance(origin, GridPoint):
        return origin
    if isinstance(origin, Mapping):
        if "x" not in origin or "y" not in origin:
            raise ValueError("origin 必须包含整型字段 x 和 y。")
        rx, ry = origin["x"], origin["y"]
        if isinstance(rx, bool) or isinstance(ry, bool) or not isinstance(rx, int) or not isinstance(ry, int):
            raise ValueError(f"origin 坐标必须为整数，收到: {origin!r}")
        return GridPoint(x=rx, y=ry)
    raise ValueError(f"不支持的 origin 参数格式: {origin!r}")


def _parse_rotation(rotation: Any) -> RotationDeg:
    if isinstance(rotation, bool) or not isinstance(rotation, int) or rotation not in (0, 90, 180, 270):
        raise ValueError(f"rotation 必须为 0/90/180/270，收到: {rotation!r}")
    return cast(RotationDeg, rotation)


def _parse_pin_swap_map(raw: Any) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        raise ValueError("pin_swap_map 必须为字符串键值映射对象。")
    out: dict[str, str] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not isinstance(v, str):
            raise ValueError("pin_swap_map 的键与值必须为字符串。")
        out[k] = v
    return out


def apply_component_edit(
    doc: ProjectDocument,
    *,
    refdes: str,
    origin: GridPoint | Mapping[str, Any] | None = None,
    rotation: int | None = None,
    variant_id: str | None = None,
    pin_swap_map: Mapping[str, str] | None = None,
    candidate_id: str | None = None,
) -> ComponentEditResult:
    """Validate and apply a single component edit with Copy-on-Edit, route invalidation, and live DRC."""
    if not isinstance(refdes, str) or not refdes.strip():
        raise ValueError("必须提供非空器件位号 refdes。")
    refdes = refdes.strip()

    active_cand = _resolve_active_candidate(doc, candidate_id=candidate_id)
    comp_by_ref = {c.refdes: c for c in doc.netlist.components}
    comp = comp_by_ref.get(refdes)
    if comp is None:
        raise ValueError(f"网表中不存在器件 {refdes!r}。")

    old_pl = next((pl for pl in active_cand.placements if pl.refdes == refdes), None)
    if old_pl is None:
        raise ValueError(f"当前候选方案 {active_cand.candidate_id!r} 中不存在已放置器件 {refdes!r}。")

    locked_refs = {lp.refdes for lp in doc.constraints.locked_placements}
    if old_pl.is_locked or refdes in locked_refs:
        raise ValueError(f"器件 {refdes} 已锁定，请先解锁后再移动或修改。")

    part_def = doc.parts[comp.part_def_id]
    fp_def = doc.footprints[comp.footprint_id]

    new_origin = _parse_origin(origin) if origin is not None else old_pl.origin
    new_rotation: RotationDeg = _parse_rotation(rotation) if rotation is not None else old_pl.rotation
    target_variant_id = variant_id.strip() if isinstance(variant_id, str) and variant_id.strip() else old_pl.variant_id
    if variant_id is not None and (not isinstance(variant_id, str) or not variant_id.strip()):
        raise ValueError("variant_id 必须为非空字符串。")

    new_variant = next((v for v in fp_def.mounting_variants if v.variant_id == target_variant_id), None)
    if new_variant is None:
        raise ValueError(
            f"封装 {fp_def.footprint_id!r} 不支持变体 {target_variant_id!r}。"
        )

    raw_swap = _parse_pin_swap_map(pin_swap_map) if pin_swap_map is not None else dict(old_pl.pin_swap_map)
    validate_pin_swap_map(part_def, new_variant, raw_swap, comp.instance_overrides)
    norm_swap = normalize_pin_swap_map(raw_swap)

    logical_pins = [p.logical_pin for p in part_def.pins]
    new_pin_grid_map, new_body_rects, new_courtyard = gk.compute_placement_geometry(
        new_variant,
        new_origin,
        new_rotation,
        doc.board,
        logical_pins=logical_pins,
        pin_swap_map=norm_swap,
    )

    if not gk.is_in_bounds(new_origin, doc.board):
        raise ValueError(
            f"器件 {refdes} 原点 {new_origin} 越出洞洞板范围 ({doc.board.cols}x{doc.board.rows})。"
        )
    for lpin, pt in new_pin_grid_map.items():
        if not gk.is_in_bounds(pt, doc.board):
            raise ValueError(
                f"器件 {refdes} 引脚 {lpin} 坐标 {pt} 越出洞洞板范围 ({doc.board.cols}x{doc.board.rows})。"
            )

    # Pre-commit pin-hole collision guard (protects ProjectDocument hole uniqueness invariant)
    other_pin_holes: dict[GridPoint, str] = {}
    for pl in active_cand.placements:
        if pl.refdes == refdes:
            continue
        for pt in pl.pin_grid_map.values():
            other_pin_holes[pt] = pl.refdes

    for lpin, pt in new_pin_grid_map.items():
        if pt in other_pin_holes:
            raise ValueError(
                f"器件 {refdes} 引脚 {lpin} 落点 {pt} 与已放置器件 {other_pin_holes[pt]} 引脚占孔冲突。"
            )

    access_edge = gk.rotate_side(fp_def.access_keepout_side, new_rotation)
    new_pl = PlacementItem(
        refdes=refdes,
        variant_id=new_variant.variant_id,
        origin=new_origin,
        rotation=new_rotation,
        pin_swap_map=norm_swap,
        pin_grid_map=new_pin_grid_map,
        occupied_body_rects_mm=new_body_rects,
        occupied_support_rects_mm=[],
        occupied_courtyard_mm=new_courtyard,
        under_body_clearance_mm=old_pl.under_body_clearance_mm,
        board_access_edge=access_edge,
        is_locked=False,
    )

    new_placements = [
        new_pl if pl.refdes == refdes else pl.model_copy(deep=True)
        for pl in active_cand.placements
    ]

    invalidation = invalidate_routing_after_placement_edit(
        doc,
        active_cand.placements,
        new_placements,
        active_cand.routing,
    )
    new_routing = invalidation.preserved_routing

    live_eval = evaluate_candidate(
        doc,
        new_placements,
        new_routing,
        strategy_profile=active_cand.strategy_profile,
        acknowledged_warning_ids=[],
    )
    solve_status: SolveStatus = (
        "partial"
        if (new_routing.unrouted_nets or not live_eval.drc_passed)
        else "success"
    )

    derived_id, is_new_derived, next_rev, source_cand_id = _prepare_edit_candidate_slot(
        doc, active_cand
    )
    draft_cand = LayoutCandidate(
        candidate_id=derived_id,
        candidate_revision=next_rev,
        candidate_content_hash="0" * 64,
        strategy_profile=active_cand.strategy_profile,
        solve_status=solve_status,
        failure_reasons=[],
        placements=new_placements,
        routing=new_routing,
        evaluation=live_eval,
        prototype_verification=None,
        prototype_verification_history=[],
    )
    new_hash = compute_candidate_content_hash(
        doc.board,
        doc.netlist,
        doc.parts,
        doc.footprints,
        draft_cand,
        doc.constraints,
    )
    final_cand = draft_cand.model_copy(update={"candidate_content_hash": new_hash})

    if is_new_derived:
        new_candidates = [*[c.model_copy(deep=True) for c in doc.candidates], final_cand]
    else:
        new_candidates = [
            final_cand if c.candidate_id == derived_id else c.model_copy(deep=True)
            for c in doc.candidates
        ]

    updated_guide = doc.soldering_guide.model_copy(deep=True) if doc.soldering_guide is not None else None
    if updated_guide is not None and updated_guide.candidate_content_hash != new_hash:
        updated_guide = updated_guide.model_copy(update={"is_outdated": True})

    new_doc = doc.model_copy(
        update={
            "candidates": new_candidates,
            "active_candidate_id": final_cand.candidate_id,
            "soldering_guide": updated_guide,
        }
    )
    new_doc._validate_project_invariants()

    return ComponentEditResult(
        doc=new_doc,
        candidate_id=final_cand.candidate_id,
        source_candidate_id=source_cand_id,
        invalidation=invalidation,
        ratsnest=invalidation.ratsnest_edges,
    )


def apply_lock_component(
    doc: ProjectDocument,
    *,
    refdes: str,
    locked: bool,
    candidate_id: str | None = None,
) -> LockEditResult:
    """Lock or unlock a component on an edit candidate while preserving historical auto candidates."""
    if not isinstance(refdes, str) or not refdes.strip():
        raise ValueError("必须提供非空器件位号 refdes。")
    if not isinstance(locked, bool):
        raise ValueError("locked 必须为布尔值。")
    refdes = refdes.strip()

    active_cand = _resolve_active_candidate(doc, candidate_id=candidate_id)
    if not any(c.refdes == refdes for c in doc.netlist.components):
        raise ValueError(f"网表中不存在器件 {refdes!r}。")

    target_pl = next((pl for pl in active_cand.placements if pl.refdes == refdes), None)
    if target_pl is None:
        raise ValueError(f"当前候选方案 {active_cand.candidate_id!r} 中不存在已放置器件 {refdes!r}。")

    new_locked_list = [
        lp.model_copy(deep=True)
        for lp in doc.constraints.locked_placements
        if lp.refdes != refdes
    ]
    if locked:
        new_locked_list.append(
            LockedPlacement(
                refdes=refdes,
                origin=target_pl.origin,
                rotation=target_pl.rotation,
                variant_id=target_pl.variant_id,
                pin_swap_map=normalize_pin_swap_map(target_pl.pin_swap_map),
            )
        )

    new_constraints = doc.constraints.model_copy(
        update={"locked_placements": new_locked_list}
    )
    new_placements = [
        pl.model_copy(update={"is_locked": locked}) if pl.refdes == refdes else pl.model_copy(deep=True)
        for pl in active_cand.placements
    ]
    new_routing = active_cand.routing.model_copy(deep=True)

    temp_doc = doc.model_copy(update={"constraints": new_constraints})
    live_eval = evaluate_candidate(
        temp_doc,
        new_placements,
        new_routing,
        strategy_profile=active_cand.strategy_profile,
        acknowledged_warning_ids=list(active_cand.evaluation.acknowledged_warning_ids),
    )
    solve_status: SolveStatus = (
        "partial"
        if (new_routing.unrouted_nets or not live_eval.drc_passed)
        else "success"
    )

    derived_id, is_new_derived, next_rev, source_cand_id = _prepare_edit_candidate_slot(
        doc, active_cand
    )
    draft_cand = LayoutCandidate(
        candidate_id=derived_id,
        candidate_revision=next_rev,
        candidate_content_hash="0" * 64,
        strategy_profile=active_cand.strategy_profile,
        solve_status=solve_status,
        failure_reasons=list(active_cand.failure_reasons) if not live_eval.drc_passed else [],
        placements=new_placements,
        routing=new_routing,
        evaluation=live_eval,
        prototype_verification=None,
        prototype_verification_history=[],
    )
    new_hash = compute_candidate_content_hash(
        doc.board,
        doc.netlist,
        doc.parts,
        doc.footprints,
        draft_cand,
        new_constraints,
    )
    final_cand = draft_cand.model_copy(update={"candidate_content_hash": new_hash})

    if is_new_derived:
        new_candidates = [*[c.model_copy(deep=True) for c in doc.candidates], final_cand]
    else:
        new_candidates = [
            final_cand if c.candidate_id == derived_id else c.model_copy(deep=True)
            for c in doc.candidates
        ]

    updated_guide = doc.soldering_guide.model_copy(deep=True) if doc.soldering_guide is not None else None
    if updated_guide is not None and updated_guide.candidate_content_hash != new_hash:
        updated_guide = updated_guide.model_copy(update={"is_outdated": True})

    new_doc = doc.model_copy(
        update={
            "constraints": new_constraints,
            "candidates": new_candidates,
            "active_candidate_id": final_cand.candidate_id,
            "soldering_guide": updated_guide,
        }
    )
    new_doc._validate_project_invariants()

    ratsnest = compute_ratsnest_edges(new_doc, final_cand)
    return LockEditResult(
        doc=new_doc,
        candidate_id=final_cand.candidate_id,
        source_candidate_id=source_cand_id,
        locked=locked,
        ratsnest=ratsnest,
    )


def apply_incremental_reroute(
    doc: ProjectDocument,
    *,
    mode: str = "unrouted_only",
    target_nets: Sequence[str] | None = None,
    timeout_sec: float = 5.0,
    candidate_id: str | None = None,
) -> RerouteResult:
    """Incrementally reroute unrouted/target nets (or full board keeping placements) with Copy-on-Edit."""
    if not isinstance(mode, str) or mode not in _VALID_REROUTE_MODES:
        raise ValueError(
            f"不支持的重布模式: {mode!r}；仅支持 {sorted(_VALID_REROUTE_MODES)}。"
        )
    if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, (int, float)):
        raise ValueError("timeout_sec 必须为数值。")
    timeout_val = float(timeout_sec)
    if not math.isfinite(timeout_val) or timeout_val < 0.5 or timeout_val > 60.0:
        raise ValueError("重布超时 timeout_sec 必须在 0.5 ~ 60.0 秒之间。")

    active_cand = _resolve_active_candidate(doc, candidate_id=candidate_id)
    valid_net_ids = {n.net_id for n in doc.netlist.nets}
    multi_pin_net_ids = {
        n.net_id
        for n in doc.netlist.nets
        if n.net_status != "single_pin_floating" and len(n.nodes) >= 2
    }
    new_placements = [pl.model_copy(deep=True) for pl in active_cand.placements]
    deadline = time.monotonic() + timeout_val

    if mode == "unrouted_only":
        unrouted_before, _ = compute_unrouted_and_ratsnest(
            doc, new_placements, active_cand.routing
        )
        target_set = {u.net_id for u in unrouted_before}
        if not target_set:
            new_routing = active_cand.routing.model_copy(deep=True)
            rerouted_nets: list[str] = []
            preserved_nets = sorted(multi_pin_net_ids)
        else:
            new_routing = route_board(
                doc,
                new_placements,
                strategy_profile=active_cand.strategy_profile,
                deadline=deadline,
                target_nets=target_set,
                fixed_routing=active_cand.routing,
            )
            rerouted_nets = sorted(target_set)
            preserved_nets = sorted(multi_pin_net_ids - target_set)
    elif mode == "affected_nets":
        if target_nets is None or isinstance(target_nets, (str, bytes)):
            raise ValueError("affected_nets 模式必须提供非空 target_nets 字符串列表。")
        cleaned_targets: list[str] = []
        for item in target_nets:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("target_nets 中的每个网络 ID 必须为非空字符串。")
            cleaned_targets.append(item.strip())
        if not cleaned_targets:
            raise ValueError("affected_nets 模式必须提供非空 target_nets 字符串列表。")
        target_set = set(cleaned_targets)
        unknown_nets = sorted(target_set - valid_net_ids)
        if unknown_nets:
            raise ValueError(f"网表中不存在目标网络: {unknown_nets}")

        stripped_fixed = RoutingSolution(
            bottom_bare_traces=[
                tr.model_copy(deep=True)
                for tr in active_cand.routing.bottom_bare_traces
                if tr.net_id not in target_set
            ],
            bent_lead_bridges=[
                br.model_copy(deep=True)
                for br in active_cand.routing.bent_lead_bridges
                if br.net_id not in target_set
            ],
            top_insulated_jumpers=[
                jp.model_copy(deep=True)
                for jp in active_cand.routing.top_insulated_jumpers
                if jp.net_id not in target_set
            ],
            bottom_insulated_wires=[
                w.model_copy(deep=True)
                for w in active_cand.routing.bottom_insulated_wires
                if w.net_id not in target_set
            ],
            net_tie_realizations=[
                nt.model_copy(deep=True) for nt in active_cand.routing.net_tie_realizations
            ],
            test_point_pads=[
                tp.model_copy(deep=True)
                for tp in active_cand.routing.test_point_pads
                if tp.net_id not in target_set
            ],
            unrouted_nets=[
                u.model_copy(deep=True)
                for u in active_cand.routing.unrouted_nets
                if u.net_id not in target_set
            ],
            physical_segments=[],
            solder_joints=[],
        )
        new_routing = route_board(
            doc,
            new_placements,
            strategy_profile=active_cand.strategy_profile,
            deadline=deadline,
            target_nets=target_set,
            fixed_routing=stripped_fixed,
        )
        rerouted_nets = sorted(target_set)
        preserved_nets = sorted(multi_pin_net_ids - target_set)
    else:  # full_keep_placements
        new_routing = route_board(
            doc,
            new_placements,
            strategy_profile=active_cand.strategy_profile,
            deadline=deadline,
            target_nets=None,
            fixed_routing=None,
        )
        rerouted_nets = sorted(multi_pin_net_ids)
        preserved_nets = []

    live_unrouted, ratsnest_after = compute_unrouted_and_ratsnest(
        doc, new_placements, new_routing
    )
    existing_reasons = {u.net_id: u.reason for u in new_routing.unrouted_nets}
    reconciled_unrouted = [
        u.model_copy(update={"reason": existing_reasons.get(u.net_id, u.reason)})
        for u in live_unrouted
    ]
    seen_u = {u.net_id for u in reconciled_unrouted}
    for u in new_routing.unrouted_nets:
        if u.net_id not in seen_u and not u.disconnected_components:
            reconciled_unrouted.append(u)
            seen_u.add(u.net_id)
    new_routing.unrouted_nets = reconciled_unrouted

    live_eval = evaluate_candidate(
        doc,
        new_placements,
        new_routing,
        strategy_profile=active_cand.strategy_profile,
        acknowledged_warning_ids=[],
    )
    solve_status: SolveStatus = (
        "partial"
        if (new_routing.unrouted_nets or not live_eval.drc_passed)
        else "success"
    )

    derived_id, is_new_derived, next_rev, source_cand_id = _prepare_edit_candidate_slot(
        doc, active_cand
    )
    draft_cand = LayoutCandidate(
        candidate_id=derived_id,
        candidate_revision=next_rev,
        candidate_content_hash="0" * 64,
        strategy_profile=active_cand.strategy_profile,
        solve_status=solve_status,
        failure_reasons=[],
        placements=new_placements,
        routing=new_routing,
        evaluation=live_eval,
        prototype_verification=None,
        prototype_verification_history=[],
    )
    new_hash = compute_candidate_content_hash(
        doc.board,
        doc.netlist,
        doc.parts,
        doc.footprints,
        draft_cand,
        doc.constraints,
    )
    final_cand = draft_cand.model_copy(update={"candidate_content_hash": new_hash})

    if is_new_derived:
        new_candidates = [*[c.model_copy(deep=True) for c in doc.candidates], final_cand]
    else:
        new_candidates = [
            final_cand if c.candidate_id == derived_id else c.model_copy(deep=True)
            for c in doc.candidates
        ]

    updated_guide = (
        doc.soldering_guide.model_copy(deep=True) if doc.soldering_guide is not None else None
    )
    if updated_guide is not None and updated_guide.candidate_content_hash != new_hash:
        updated_guide = updated_guide.model_copy(update={"is_outdated": True})

    new_doc = doc.model_copy(
        update={
            "candidates": new_candidates,
            "active_candidate_id": final_cand.candidate_id,
            "soldering_guide": updated_guide,
        }
    )
    new_doc._validate_project_invariants()

    return RerouteResult(
        doc=new_doc,
        candidate_id=final_cand.candidate_id,
        source_candidate_id=source_cand_id,
        mode=mode,
        rerouted_nets=rerouted_nets,
        preserved_nets=preserved_nets,
        ratsnest=ratsnest_after,
    )


def _next_unique_route_id(prefix: str, existing_ids: Iterable[str]) -> str:
    used = set(existing_ids)
    pat = re.compile(rf"^{re.escape(prefix)}(\d+)$")
    max_num = 0
    for eid in used:
        m = pat.match(eid)
        if m:
            max_num = max(max_num, int(m.group(1)))
    idx = max_num + 1
    cand = f"{prefix}{idx}"
    while cand in used:
        idx += 1
        cand = f"{prefix}{idx}"
    return cand


def _parse_route_points(
    doc: ProjectDocument,
    points: Sequence[GridPoint | Mapping[str, Any]],
    *,
    require_distinct_endpoints: bool,
) -> list[GridPoint]:
    if isinstance(points, (str, bytes)) or not isinstance(points, Sequence):
        raise ValueError("points 必须为坐标点列表，且至少包含 2 个板格坐标。")
    if len(points) < 2:
        raise ValueError("走线至少需要 2 个板格坐标点。")
    parsed: list[GridPoint] = []
    for idx, raw in enumerate(points):
        pt = _parse_origin(raw)
        if not gk.is_in_bounds(pt, doc.board):
            raise ValueError(
                f"走线第 {idx + 1} 个坐标 {pt} 越出洞洞板范围 ({doc.board.cols}x{doc.board.rows})。"
            )
        if parsed and parsed[-1] == pt:
            raise ValueError(f"走线第 {idx} 与第 {idx + 1} 个相邻坐标重复: {pt}。")
        parsed.append(pt)
    if require_distinct_endpoints and parsed[0] == parsed[-1]:
        raise ValueError(f"走线起点与终点不得重合: {parsed[0]}。")
    return parsed


def _compute_polyline_length_mm(doc: ProjectDocument, points: Sequence[GridPoint]) -> float:
    total = 0.0
    for i in range(len(points) - 1):
        p1 = gk.grid_to_mm(points[i], doc.board)
        p2 = gk.grid_to_mm(points[i + 1], doc.board)
        total += math.hypot(p2.x_mm - p1.x_mm, p2.y_mm - p1.y_mm)
    return round(max(total, 0.01), 2)


def _assign_stack_orders_for_routing(doc: ProjectDocument, routing: RoutingSolution) -> None:
    for layer_name in ("top_insulated", "bottom_insulated"):
        segs = [s for s in routing.physical_segments if s.layer == layer_name]
        if len(segs) < 2:
            continue
        stacks = gk.find_insulated_wire_stacks(
            [(s.waypoints, s.net_id, s.height_mm) for s in segs],
            doc.board,
        )
        for _pt, idxs, _tot_h in stacks:
            for order_rank, seg_i in enumerate(idxs):
                if segs[seg_i].stack_order < order_rank:
                    segs[seg_i].stack_order = order_rank


def _filter_valid_test_points_and_rebuild_routing(
    doc: ProjectDocument,
    placements: Sequence[PlacementItem],
    routing: RoutingSolution,
) -> tuple[RoutingSolution, list[str], list[dict[str, Any]]]:
    """Discard stale derived caches, drop invalid TestPointPads, and rebuild from 4 authoritative route lists."""
    board = doc.board
    mounting_set = set(board.mounting_holes)

    def _is_forbidden_cell(pt: GridPoint) -> bool:
        if not gk.is_in_bounds(pt, board) or pt in mounting_set:
            return True
        return any(
            kz.x_min <= pt.x <= kz.x_max and kz.y_min <= pt.y <= kz.y_max
            for kz in board.keepout_zones
        )

    provisional = RoutingSolution(
        bottom_bare_traces=[tr.model_copy(deep=True) for tr in routing.bottom_bare_traces],
        bent_lead_bridges=[br.model_copy(deep=True) for br in routing.bent_lead_bridges],
        top_insulated_jumpers=[jp.model_copy(deep=True) for jp in routing.top_insulated_jumpers],
        bottom_insulated_wires=[w.model_copy(deep=True) for w in routing.bottom_insulated_wires],
        net_tie_realizations=[nt.model_copy(deep=True) for nt in routing.net_tie_realizations],
        test_point_pads=[],
        physical_segments=[],
        solder_joints=[],
        unrouted_nets=[],
    )
    provisional_state = project_board_state(
        board,
        doc.netlist,
        doc.parts,
        doc.footprints,
        placements,
        provisional,
    )

    body_rects_only = [
        rect for pl in placements for rect in pl.occupied_body_rects_mm
    ]
    gnd_net_ids = {n.net_id for n in doc.netlist.nets if n.net_class == "ground"}
    kept_tps: list[TestPointPad] = []
    invalid_tps: list[str] = []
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
        return not any(gk.rects_overlap(box, body) for body in body_rects_only)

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
            kept_tps.append(tp.model_copy(deep=True))
            if tp.realization_mode == "dedicated_pin":
                claimed_dedicated_holes.add(tp.pad)
            if tp.paired_gnd_pad is not None and tp.paired_gnd_mode == "dedicated_pin":
                claimed_dedicated_holes.add(tp.paired_gnd_pad)
        else:
            invalid_tps.append(tp.label)

    provisional.test_point_pads = kept_tps
    provisional.physical_segments = expand_routing_to_segments(
        placements,
        provisional,
        doc.netlist,
        doc.parts,
        doc.footprints,
    )
    _assign_stack_orders_for_routing(doc, provisional)
    final_proj = project_board_state(
        board,
        doc.netlist,
        doc.parts,
        doc.footprints,
        placements,
        provisional,
    )
    provisional.solder_joints = sorted(
        final_proj.board_grid_state.solder_joint_occupancy.values(),
        key=lambda sj: (sj.coord.y, sj.coord.x),
    )

    unrouted_nets, ratsnest_edges = compute_unrouted_and_ratsnest(
        doc,
        placements,
        provisional,
        reason="manual_route_edit",
    )
    provisional.unrouted_nets = unrouted_nets
    return provisional, invalid_tps, ratsnest_edges


def _commit_manual_route_candidate(
    doc: ProjectDocument,
    active_cand: LayoutCandidate,
    updated_routing: RoutingSolution,
    *,
    action: Literal["add", "delete"],
    route_type: str,
    route_id: str,
    net_id: str,
) -> RouteEditResult:
    new_placements = [pl.model_copy(deep=True) for pl in active_cand.placements]
    rebuilt_routing, invalid_tps, ratsnest = _filter_valid_test_points_and_rebuild_routing(
        doc,
        new_placements,
        updated_routing,
    )
    live_eval = evaluate_candidate(
        doc,
        new_placements,
        rebuilt_routing,
        strategy_profile=active_cand.strategy_profile,
        acknowledged_warning_ids=[],
    )
    solve_status: SolveStatus = (
        "partial"
        if (rebuilt_routing.unrouted_nets or not live_eval.drc_passed)
        else "success"
    )

    derived_id, is_new_derived, next_rev, source_cand_id = _prepare_edit_candidate_slot(
        doc, active_cand
    )
    draft_cand = LayoutCandidate(
        candidate_id=derived_id,
        candidate_revision=next_rev,
        candidate_content_hash="0" * 64,
        strategy_profile=active_cand.strategy_profile,
        solve_status=solve_status,
        failure_reasons=[],
        placements=new_placements,
        routing=rebuilt_routing,
        evaluation=live_eval,
        prototype_verification=None,
        prototype_verification_history=[],
    )
    new_hash = compute_candidate_content_hash(
        doc.board,
        doc.netlist,
        doc.parts,
        doc.footprints,
        draft_cand,
        doc.constraints,
    )
    final_cand = draft_cand.model_copy(update={"candidate_content_hash": new_hash})

    if is_new_derived:
        new_candidates = [*[c.model_copy(deep=True) for c in doc.candidates], final_cand]
    else:
        new_candidates = [
            final_cand if c.candidate_id == derived_id else c.model_copy(deep=True)
            for c in doc.candidates
        ]

    updated_guide = (
        doc.soldering_guide.model_copy(deep=True) if doc.soldering_guide is not None else None
    )
    if updated_guide is not None and updated_guide.candidate_content_hash != new_hash:
        updated_guide = updated_guide.model_copy(update={"is_outdated": True})

    new_doc = doc.model_copy(
        update={
            "candidates": new_candidates,
            "active_candidate_id": final_cand.candidate_id,
            "soldering_guide": updated_guide,
        }
    )
    new_doc._validate_project_invariants()

    return RouteEditResult(
        doc=new_doc,
        candidate_id=final_cand.candidate_id,
        source_candidate_id=source_cand_id,
        action=action,
        route_type=route_type,
        route_id=route_id,
        net_id=net_id,
        invalid_test_points=invalid_tps,
        ratsnest=ratsnest,
    )


def apply_add_manual_route(
    doc: ProjectDocument,
    *,
    route_type: str,
    net_id: str,
    points: Sequence[GridPoint | Mapping[str, Any]],
    routing_method: str | None = None,
    candidate_id: str | None = None,
) -> RouteEditResult:
    """Add a manual bottom_bare, top_insulated, or bottom_insulated route with Copy-on-Edit and live DRC."""
    if not isinstance(route_type, str) or route_type not in _VALID_ADD_ROUTE_TYPES:
        raise ValueError(
            f"不支持的新增走线类型: {route_type!r}；仅支持 {sorted(_VALID_ADD_ROUTE_TYPES)}。"
        )
    if not isinstance(net_id, str) or not net_id.strip():
        raise ValueError("必须提供非空网络 ID net_id。")
    net_id = net_id.strip()

    net_obj = next((n for n in doc.netlist.nets if n.net_id == net_id), None)
    if net_obj is None:
        raise ValueError(f"网表中不存在网络 {net_id!r}。")

    active_cand = _resolve_active_candidate(doc, candidate_id=candidate_id)
    updated_routing = active_cand.routing.model_copy(deep=True)

    if route_type == "bottom_bare":
        method_raw = "tinned_copper_wire" if routing_method is None else routing_method
        if not isinstance(method_raw, str) or method_raw not in _VALID_BARE_METHODS:
            raise ValueError(
                f"bottom_bare 的 routing_method 仅支持 {sorted(_VALID_BARE_METHODS)}，收到: {routing_method!r}。"
            )
        pts = _parse_route_points(doc, points, require_distinct_endpoints=False)
        is_pwr = net_obj.net_class in ("power", "ground")
        route_id = _next_unique_route_id(
            "tr_",
            (tr.trace_id for tr in updated_routing.bottom_bare_traces),
        )
        updated_routing.bottom_bare_traces.append(
            BottomBareTrace(
                trace_id=route_id,
                net_id=net_id,
                start_pad=pts[0],
                end_pad=pts[-1],
                path_points=pts,
                routing_method=cast(BareRoutingMethod, method_raw),
                trace_width_mm=0.9 if is_pwr else 0.75,
                wire_diameter_mm=0.6 if is_pwr else 0.5,
                solder_joint_pads=[pts[0], pts[-1]],
                is_power_trunk=is_pwr,
                min_clearance_mm=0.3,
            )
        )
    elif route_type == "top_insulated":
        pts = _parse_route_points(doc, points, require_distinct_endpoints=True)
        route_id = _next_unique_route_id(
            "jp_",
            (jp.jumper_id for jp in updated_routing.top_insulated_jumpers),
        )
        updated_routing.top_insulated_jumpers.append(
            TopInsulatedJumper(
                jumper_id=route_id,
                net_id=net_id,
                start_hole=pts[0],
                end_hole=pts[-1],
                waypoints=pts,
                wire_spec="insulated_solid_24awg",
                wire_outer_diameter_mm=1.0,
                height_mm=1.0,
                length_mm=_compute_polyline_length_mm(doc, pts),
            )
        )
    else:  # bottom_insulated
        pts = _parse_route_points(doc, points, require_distinct_endpoints=True)
        route_id = _next_unique_route_id(
            "ok_",
            (w.wire_id for w in updated_routing.bottom_insulated_wires),
        )
        inner_pts = set(gk.expand_ortho_grid_path(pts)[1:-1])
        crossed_ids = sorted(
            {
                tr.trace_id
                for tr in updated_routing.bottom_bare_traces
                if inner_pts & set(gk.expand_ortho_grid_path(tr.path_points))
            }
        )
        updated_routing.bottom_insulated_wires.append(
            BottomInsulatedWire(
                wire_id=route_id,
                net_id=net_id,
                start_pad=pts[0],
                end_pad=pts[-1],
                waypoints=pts,
                wire_spec="ok_wire_30awg",
                wire_outer_diameter_mm=0.55,
                height_mm=0.55,
                crossed_trace_ids=crossed_ids,
                length_mm=_compute_polyline_length_mm(doc, pts),
            )
        )

    return _commit_manual_route_candidate(
        doc,
        active_cand,
        updated_routing,
        action="add",
        route_type=route_type,
        route_id=route_id,
        net_id=net_id,
    )


def apply_delete_manual_route(
    doc: ProjectDocument,
    *,
    route_type: str,
    route_id: str,
    candidate_id: str | None = None,
) -> RouteEditResult:
    """Delete a single authoritative route (any of the 4 classes) with Copy-on-Edit and live DRC."""
    if not isinstance(route_type, str) or route_type not in _VALID_DELETE_ROUTE_TYPES:
        raise ValueError(
            f"不支持的删除走线类型: {route_type!r}；仅支持 {sorted(_VALID_DELETE_ROUTE_TYPES)}。"
        )
    if not isinstance(route_id, str) or not route_id.strip():
        raise ValueError("必须提供非空走线 ID route_id。")
    route_id = route_id.strip()

    active_cand = _resolve_active_candidate(doc, candidate_id=candidate_id)
    updated_routing = active_cand.routing.model_copy(deep=True)
    deleted_net_id: str | None = None

    if route_type == "bottom_bare":
        kept_bare: list[BottomBareTrace] = []
        for tr in updated_routing.bottom_bare_traces:
            if tr.trace_id == route_id and deleted_net_id is None:
                deleted_net_id = tr.net_id
            else:
                kept_bare.append(tr)
        updated_routing.bottom_bare_traces = kept_bare
    elif route_type == "bent_lead":
        kept_bent = []
        for br in updated_routing.bent_lead_bridges:
            if br.bridge_id == route_id and deleted_net_id is None:
                deleted_net_id = br.net_id
            else:
                kept_bent.append(br)
        updated_routing.bent_lead_bridges = kept_bent
    elif route_type == "top_insulated":
        kept_jp: list[TopInsulatedJumper] = []
        for jp in updated_routing.top_insulated_jumpers:
            if jp.jumper_id == route_id and deleted_net_id is None:
                deleted_net_id = jp.net_id
            else:
                kept_jp.append(jp)
        updated_routing.top_insulated_jumpers = kept_jp
    else:  # bottom_insulated
        kept_ok: list[BottomInsulatedWire] = []
        for w in updated_routing.bottom_insulated_wires:
            if w.wire_id == route_id and deleted_net_id is None:
                deleted_net_id = w.net_id
            else:
                kept_ok.append(w)
        updated_routing.bottom_insulated_wires = kept_ok

    if deleted_net_id is None:
        raise ValueError(
            f"当前候选方案 {active_cand.candidate_id!r} 的 {route_type} 列表中未找到走线 {route_id!r}。"
        )

    return _commit_manual_route_candidate(
        doc,
        active_cand,
        updated_routing,
        action="delete",
        route_type=route_type,
        route_id=route_id,
        net_id=deleted_net_id,
    )
