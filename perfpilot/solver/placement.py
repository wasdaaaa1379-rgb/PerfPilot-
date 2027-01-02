"""Automatic 2D perfboard component placement solver with Simulated Annealing (M4)."""

from __future__ import annotations

import itertools
import math
import random
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

import networkx as nx
import numpy as np

from perfpilot import geometry_kernel as gk
from perfpilot.models.board import BoardSpec
from perfpilot.models.common import GridPoint, LocalSide, PointMM, RectMM, RotationDeg
from perfpilot.models.constraints import normalize_pin_swap_map
from perfpilot.models.layout import FailureReason, PlacementItem, StrategyProfile
from perfpilot.models.netlist import ComponentInstance
from perfpilot.models.parts import ApproachConeSide, FootprintDef, MountingVariant, PartDefinition
from perfpilot.models.project import ProjectDocument, validate_pin_swap_map


@dataclass
class PlacementResult:
    """Output of the automatic placer."""

    placements: list[PlacementItem] = field(default_factory=list)
    failure_reasons: list[FailureReason] = field(default_factory=list)


def _candidate_variants(
    comp: ComponentInstance,
    fp: FootprintDef,
    strategy_profile: StrategyProfile,
    allow_upright: bool,
    prefer_compact_cap: bool = True,
    allow_long_axial_bridge: bool = False,
) -> list[MountingVariant]:
    def _is_upright(v: MountingVariant) -> bool:
        return v.mounting_style == "axial_upright" or v.variant_id.startswith("axial_upright")

    if comp.preferred_variant_id:
        match = [v for v in fp.mounting_variants if v.variant_id == comp.preferred_variant_id]
        if match and (allow_upright or not _is_upright(match[0])):
            return match
    if fp.category == "axial":
        if strategy_profile == "compact" and allow_upright:
            order = ["axial_upright_2", "axial_flat_3"]
        elif allow_upright:
            order = (
                ["axial_flat_3", "axial_upright_2", "axial_flat_4", "axial_flat_5"]
                if allow_long_axial_bridge
                else ["axial_flat_3", "axial_upright_2", "axial_flat_4"]
            )
        else:
            order = (
                ["axial_flat_3", "axial_flat_4", "axial_flat_5"]
                if allow_long_axial_bridge
                else ["axial_flat_3", "axial_flat_4"]
            )
        by_id = {v.variant_id: v for v in fp.mounting_variants}
        res = [by_id[vid] for vid in order if vid in by_id and (allow_upright or not _is_upright(by_id[vid]))]
        if res:
            return res
        flat_fallback = [v for v in fp.mounting_variants if allow_upright or not _is_upright(v)]
        return flat_fallback or list(fp.mounting_variants)
    if fp.footprint_id == "radial_cap_ceramic":
        by_id = {v.variant_id: v for v in fp.mounting_variants}
        order = ("compact_1grid", "standard") if prefer_compact_cap else ("standard", "compact_1grid")
        res = [by_id[vid] for vid in order if vid in by_id]
        return res or list(fp.mounting_variants)
    return list(fp.mounting_variants)


def _build_effective_pin_nets(
    part: PartDefinition,
    pin_net_map: Mapping[str, str],
) -> dict[str, frozenset[str]]:
    """Build logical-pin effective net sets, propagating along internal_shorted_pin_groups."""
    eff: dict[str, set[str]] = {
        p.logical_pin: ({pin_net_map[p.logical_pin]} if p.logical_pin in pin_net_map else set())
        for p in part.pins
    }
    for grp in part.internal_shorted_pin_groups:
        grp_nets: set[str] = set()
        for lp in grp:
            grp_nets.update(eff.get(lp, set()))
        if grp_nets:
            for lp in grp:
                if lp in eff:
                    eff[lp] = set(grp_nets)
    return {lp: frozenset(nids) for lp, nids in eff.items()}


def _pin_swap_net_signature(
    eff_pin_nets: Mapping[str, frozenset[str]],
    swap_map: Mapping[str, str],
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Canonical physical-pin -> net-set signature for active pins under swap_map."""
    phys_nets: dict[str, set[str]] = {}
    for lp, nets in eff_pin_nets.items():
        if not nets:
            continue
        pp = swap_map.get(lp, lp)
        phys_nets.setdefault(pp, set()).update(nets)
    return tuple(sorted((pp, tuple(sorted(nids))) for pp, nids in phys_nets.items()))


def _candidate_pin_swaps(
    comp: ComponentInstance,
    part: PartDefinition,
    variant: MountingVariant,
    max_candidates: int = 64,
    *,
    pin_net_map: Mapping[str, str] | None = None,
) -> list[dict[str, str]]:
    """Enumerate legal pin_swap_map combinations across swappable_subunits and swappable_pin_groups.

    When pin_net_map is provided, inline-deduplicates swaps that produce identical physical-pin
    effective net mappings (propagating across part.internal_shorted_pin_groups).
    """
    ovr = comp.instance_overrides
    disable_pin = ovr.disable_pin_swap if ovr else False
    disable_sub = ovr.disable_subunit_swap if ovr else False
    nc_set = set(comp.nc_pins)

    subunit_pins_all: set[str] = {
        p
        for sg in part.swappable_subunits
        for u in sg.units
        for p in u.ordered_pins
    }

    subunit_choices_per_group: list[list[dict[str, str]]] = []
    if not disable_sub and part.swappable_subunits:
        for sg in part.swappable_subunits:
            group_maps: list[dict[str, str]] = []
            seen_g: set[tuple[tuple[str, str], ...]] = set()
            for perm in itertools.islice(itertools.permutations(sg.units), 24):
                cand: dict[str, str] = {}
                for u_src, u_dst in zip(sg.units, perm, strict=True):
                    for a, b in zip(u_src.ordered_pins, u_dst.ordered_pins, strict=True):
                        if a != b:
                            cand[a] = b
                key = tuple(sorted(cand.items()))
                if key not in seen_g:
                    seen_g.add(key)
                    group_maps.append(cand)
            if group_maps:
                subunit_choices_per_group.append(group_maps)

    intra_pin_groups: list[list[str]] = []
    ext_pin_choices_per_group: list[list[dict[str, str]]] = []
    if not disable_pin and part.swappable_pin_groups:
        active_intra: list[list[str]] = []
        inactive_intra: list[list[str]] = []
        for grp in part.swappable_pin_groups:
            if len(grp) < 2:
                continue
            if any(p in subunit_pins_all for p in grp):
                if any(p not in nc_set for p in grp):
                    active_intra.append(list(grp))
                else:
                    inactive_intra.append(list(grp))
            else:
                group_maps = []
                seen_g = set()
                for perm in itertools.islice(itertools.permutations(grp), 24):
                    cand = {a: b for a, b in zip(grp, perm, strict=True) if a != b}
                    key = tuple(sorted(cand.items()))
                    if key not in seen_g:
                        seen_g.add(key)
                        group_maps.append(cand)
                if group_maps:
                    ext_pin_choices_per_group.append(group_maps)
        intra_pin_groups = [*active_intra, *inactive_intra]

    if not subunit_choices_per_group and not ext_pin_choices_per_group and not intra_pin_groups:
        return [{}]

    eff_pin_nets: dict[str, frozenset[str]] | None = (
        _build_effective_pin_nets(part, pin_net_map) if pin_net_map is not None else None
    )

    swaps: list[dict[str, str]] = [{}]
    seen_all: set[tuple[tuple[str, str], ...]] = {()}
    seen_sigs: set[tuple[tuple[str, tuple[str, ...]], ...]] = (
        {_pin_swap_net_signature(eff_pin_nets, {})} if eff_pin_nets is not None else set()
    )

    def _try_add(cand: dict[str, str]) -> tuple[bool, bool]:
        """Try adding cand. Returns (added, has_room_for_more)."""
        if len(swaps) >= max_candidates:
            return False, False
        cleaned = {k: v for k, v in cand.items() if k != v}
        key = tuple(sorted(cleaned.items()))
        if key in seen_all:
            return False, True
        sig: tuple[tuple[str, tuple[str, ...]], ...] | None = None
        if eff_pin_nets is not None:
            sig = _pin_swap_net_signature(eff_pin_nets, cleaned)
            if sig in seen_sigs:
                return False, True
        try:
            validate_pin_swap_map(part, variant, cleaned, ovr)
        except ValueError:
            return False, True
        seen_all.add(key)
        if sig is not None:
            seen_sigs.add(sig)
        swaps.append(cleaned)
        return True, len(swaps) < max_candidates

    def _compose_maps(outer: Mapping[str, str], inner: Mapping[str, str]) -> dict[str, str]:
        keys = set(outer.keys()) | set(inner.keys())
        out: dict[str, str] = {}
        for k in keys:
            mid = inner.get(k, k)
            dst = outer.get(mid, mid)
            if dst != k:
                out[k] = dst
        return out

    # 1. Single intra-unit pin-group swaps first (e.g. 74HC00 gate input swaps 1<->2, 4<->5, ...)
    single_intra_maps: list[dict[str, str]] = []
    for grp in intra_pin_groups:
        for perm in itertools.islice(itertools.permutations(grp), 24):
            cand = {a: b for a, b in zip(grp, perm, strict=True) if a != b}
            if cand:
                added, has_room = _try_add(cand)
                if added:
                    single_intra_maps.append(cand)
                if not has_room:
                    return swaps

    # 2. Pure subunit permutations + external pin-group combinations
    pure_subunit_maps: list[dict[str, str]] = []
    base_choices = [*subunit_choices_per_group, *ext_pin_choices_per_group]
    if base_choices:
        for combo in itertools.islice(itertools.product(*base_choices), max_candidates * 2):
            merged: dict[str, str] = {}
            for part_map in combo:
                merged.update(part_map)
            added, has_room = _try_add(merged)
            if added and merged:
                pure_subunit_maps.append(merged)
            if not has_room:
                return swaps

    # 3. Combined subunit permutation + active intra-unit pin swap
    if subunit_choices_per_group and single_intra_maps:
        for sub_map in pure_subunit_maps:
            for intra_map in single_intra_maps:
                _, has_room = _try_add(_compose_maps(sub_map, intra_map))
                if not has_room:
                    return swaps

    # 4. Multi-group intra-unit pin swaps (e.g. swapping inputs on 2+ gates simultaneously)
    if len(intra_pin_groups) >= 2:
        intra_choices_per_group: list[list[dict[str, str]]] = []
        for grp in intra_pin_groups[:6]:
            g_maps: list[dict[str, str]] = [{}]
            for perm in itertools.islice(itertools.permutations(grp), 6):
                cand = {a: b for a, b in zip(grp, perm, strict=True) if a != b}
                if cand and cand not in g_maps:
                    g_maps.append(cand)
            intra_choices_per_group.append(g_maps)
        for combo in itertools.islice(itertools.product(*intra_choices_per_group), max_candidates * 2):
            merged = {}
            for part_map in combo:
                merged.update(part_map)
            _, has_room = _try_add(merged)
            if not has_room:
                return swaps

    return swaps


@dataclass(slots=True)
class _RotData:
    rot: RotationDeg
    rot_offsets: list[tuple[str, int, int]]
    x_lo: int
    x_hi: int
    y_lo: int
    y_hi: int
    access_edge: LocalSide | None
    overhang_edge: str | None
    rot_body_local: list[tuple[float, float, float, float]]
    rot_court_local: tuple[float, float, float, float]
    rot_keepout_local: tuple[float, float, float, float] | None
    rot_solder_zones_local: list[tuple[int, int, ApproachConeSide, float]]
    center_dx: float
    center_dy: float


@dataclass
class _CompMeta:
    idx: int
    comp: ComponentInstance
    part: PartDefinition
    fp: FootprintDef
    is_locked: bool
    logical_pins: list[str]
    variants: list[MountingVariant]
    swaps_per_var: list[list[dict[str, str]]]
    rot_data: list[list[_RotData]]


@dataclass(slots=True)
class _PlacedSlot:
    comp_idx: int
    var_idx: int
    rot_idx: int
    ox: int
    oy: int
    swap_idx: int
    phys_pts_xy: dict[str, tuple[int, int]]
    pin_coords: dict[str, tuple[int, int]]
    body_tuples: list[tuple[float, float, float, float]]
    court_tuple: tuple[float, float, float, float]
    keepout_tuple: tuple[float, float, float, float] | None
    solder_zones_mm: tuple[tuple[float, float, ApproachConeSide, float], ...] = ()


def _build_comp_meta(
    idx: int,
    comp: ComponentInstance,
    part: PartDefinition,
    fp: FootprintDef,
    board: BoardSpec,
    strategy_profile: StrategyProfile,
    allow_upright: bool,
    is_locked: bool,
    locked_variant_id: str | None = None,
    locked_pin_swap_map: Mapping[str, str] | None = None,
    allow_long_axial_bridge: bool = False,
    pin_net_map: Mapping[str, str] | None = None,
) -> _CompMeta:
    if is_locked and locked_variant_id is not None:
        variants = [v for v in fp.mounting_variants if v.variant_id == locked_variant_id]
    else:
        prefer_compact_cap = (strategy_profile == "compact") or (board.cols * board.rows <= 500)
        variants = _candidate_variants(
            comp,
            fp,
            strategy_profile,
            allow_upright,
            prefer_compact_cap=prefer_compact_cap,
            allow_long_axial_bridge=allow_long_axial_bridge,
        )

    rotations: tuple[RotationDeg, ...] = (0, 90, 180, 270)
    swaps_per_var: list[list[dict[str, str]]] = []
    rot_data: list[list[_RotData]] = []
    norm_locked_swap = normalize_pin_swap_map(locked_pin_swap_map)

    for var in variants:
        swaps_per_var.append(
            [dict(norm_locked_swap)]
            if is_locked
            else _candidate_pin_swaps(comp, part, var, pin_net_map=pin_net_map)
        )
        var_rots: list[_RotData] = []
        for rot in rotations:
            rot_offsets = [
                (p.physical_pin, *gk.rotate_grid_offset(p.dx, p.dy, rot))
                for p in var.pins
            ]
            min_dx = min(dx for _, dx, _ in rot_offsets)
            max_dx = max(dx for _, dx, _ in rot_offsets)
            min_dy = min(dy for _, _, dy in rot_offsets)
            max_dy = max(dy for _, _, dy in rot_offsets)
            x_lo = max(0, -min_dx)
            x_hi = min(board.cols - 1, board.cols - 1 - max_dx)
            y_lo = max(0, -min_dy)
            y_hi = min(board.rows - 1, board.rows - 1 - max_dy)

            access_edge = gk.rotate_side(fp.access_keepout_side, rot)
            overhang_edge = gk.side_to_board_edge(access_edge)
            rot_body_local = [gk.rotate_local_rect_tuple(r, rot) for r in var.body_rects_mm]
            rot_court_local = gk.rotate_local_rect_tuple(var.courtyard_mm, rot)
            rot_keepout_local = (
                gk.rotate_local_rect_tuple(var.clearance_keepout_mm, rot)
                if var.clearance_keepout_mm is not None
                else None
            )
            rot_solder_zones_local = [
                (
                    *gk.rotate_grid_offset(z.pad_offset.x, z.pad_offset.y, rot),
                    gk.rotate_approach_cone_side(z.approach_cone_side, rot),
                    z.min_clear_radius_mm,
                )
                for z in var.solder_access_zones
            ]
            var_rots.append(
                _RotData(
                    rot=rot,
                    rot_offsets=rot_offsets,
                    x_lo=x_lo,
                    x_hi=x_hi,
                    y_lo=y_lo,
                    y_hi=y_hi,
                    access_edge=access_edge,
                    overhang_edge=overhang_edge,
                    rot_body_local=rot_body_local,
                    rot_court_local=rot_court_local,
                    rot_keepout_local=rot_keepout_local,
                    rot_solder_zones_local=rot_solder_zones_local,
                    center_dx=0.5 * (min_dx + max_dx),
                    center_dy=0.5 * (min_dy + max_dy),
                )
            )
        rot_data.append(var_rots)

    return _CompMeta(
        idx=idx,
        comp=comp,
        part=part,
        fp=fp,
        is_locked=is_locked,
        logical_pins=[p.logical_pin for p in part.pins],
        variants=variants,
        swaps_per_var=swaps_per_var,
        rot_data=rot_data,
    )


def _check_slot_geometry(
    ox: int,
    oy: int,
    rdata: _RotData,
    hole_occ_grid: np.ndarray,
    forbidden_grid: np.ndarray,
    other_body_arr: np.ndarray,
    other_keepout_arr: np.ndarray,
    board: BoardSpec,
    x_axes_mm: np.ndarray,
    y_axes_mm: np.ndarray,
) -> tuple[
    dict[str, tuple[int, int]],
    list[tuple[float, float, float, float]],
    tuple[float, float, float, float],
    tuple[float, float, float, float] | None,
] | None:
    if ox < rdata.x_lo or ox > rdata.x_hi or oy < rdata.y_lo or oy > rdata.y_hi:
        return None

    phys_pts_xy: dict[str, tuple[int, int]] = {}
    for ppin, dx, dy in rdata.rot_offsets:
        px, py = ox + dx, oy + dy
        if forbidden_grid[py, px] or hole_occ_grid[py, px] >= 0:
            return None
        phys_pts_xy[ppin] = (px, py)

    ox_mm = float(x_axes_mm[ox])
    oy_mm = float(y_axes_mm[oy])
    body_tuples = gk.translate_rect_tuples(rdata.rot_body_local, ox_mm, oy_mm)
    if not gk.rect_tuples_within_board(body_tuples, board, rdata.overhang_edge):  # type: ignore[arg-type]
        return None
    if gk.any_rect_overlaps_array(body_tuples, other_body_arr):
        return None
    if gk.any_rect_overlaps_array(body_tuples, other_keepout_arr):
        return None

    keepout_tuple: tuple[float, float, float, float] | None = None
    if rdata.rot_keepout_local is not None:
        keepout_tuple = gk.translate_rect_tuple(rdata.rot_keepout_local, ox_mm, oy_mm)
        if gk.any_rect_overlaps_array((keepout_tuple,), other_body_arr):
            return None

    court_tuple = gk.translate_rect_tuple(rdata.rot_court_local, ox_mm, oy_mm)
    return phys_pts_xy, body_tuples, court_tuple, keepout_tuple


def _resolve_pin_coords(
    logical_pins: Sequence[str],
    phys_pts_xy: Mapping[str, tuple[int, int]],
    swap_map: Mapping[str, str],
) -> dict[str, tuple[int, int]]:
    return {lpin: phys_pts_xy[swap_map.get(lpin, lpin)] for lpin in logical_pins}


def _translate_solder_zones_mm(
    ox: int,
    oy: int,
    rdata: _RotData,
    board: BoardSpec,
    x_axes_mm: np.ndarray,
    y_axes_mm: np.ndarray,
) -> tuple[tuple[float, float, ApproachConeSide, float], ...]:
    if not rdata.rot_solder_zones_local:
        return ()
    cols = board.cols
    rows = board.rows
    x_off = board.edge_margin_mm.left
    y_off = board.edge_margin_mm.top
    pitch = board.pitch_mm
    out: list[tuple[float, float, ApproachConeSide, float]] = []
    for dx, dy, rot_side, min_r in rdata.rot_solder_zones_local:
        px = ox + dx
        py = oy + dy
        px_mm = float(x_axes_mm[px]) if 0 <= px < cols else (x_off + px * pitch)
        py_mm = float(y_axes_mm[py]) if 0 <= py < rows else (y_off + py * pitch)
        out.append((px_mm, py_mm, rot_side, min_r))
    return tuple(out)


def _count_directed_solder_blocks(
    zones_mm: Sequence[tuple[float, float, ApproachConeSide, float]],
    other_body_tuples: Sequence[tuple[float, float, float, float]],
) -> int:
    if not zones_mm or not other_body_tuples:
        return 0
    blocks = 0
    for px_mm, py_mm, rot_side, min_r in zones_mm:
        pad_r = min_r + 0.2
        pad_pt_mm: PointMM | None = None
        for x0, y0, x1, y1 in other_body_tuples:
            if px_mm < x0 - pad_r or px_mm > x1 + pad_r or py_mm < y0 - pad_r or py_mm > y1 + pad_r:
                continue
            if pad_pt_mm is None:
                pad_pt_mm = PointMM(x_mm=px_mm, y_mm=py_mm)
            if gk.solder_access_zone_blocked_by_rect_mm(
                pad_pt_mm,
                rot_side,
                min_r,
                RectMM(x_min=x0, y_min=y0, x_max=x1, y_max=y1),
            ):
                blocks += 1
                break
    return blocks


def _count_pair_solder_blocks(
    zones_a: Sequence[tuple[float, float, ApproachConeSide, float]],
    bodies_a: Sequence[tuple[float, float, float, float]],
    zones_b: Sequence[tuple[float, float, ApproachConeSide, float]],
    bodies_b: Sequence[tuple[float, float, float, float]],
) -> int:
    return (
        _count_directed_solder_blocks(zones_a, bodies_b)
        + _count_directed_solder_blocks(zones_b, bodies_a)
    )


def _count_slot_solder_blocks_fast(
    sl: _PlacedSlot,
    sl_list: Sequence[_PlacedSlot],
    zoned_indices: Sequence[int],
    max_zone_pad_r: float,
    exclude_b: int = -1,
) -> int:
    if not zoned_indices:
        return 0
    ci_s = sl.comp_idx
    my_zones = sl.solder_zones_mm
    my_bodies = sl.body_tuples
    total = 0
    if my_zones:
        for px_m, py_m, rot_side, min_r in my_zones:
            pr = min_r + 0.2
            px_lo = px_m - pr
            px_hi = px_m + pr
            py_lo = py_m - pr
            py_hi = py_m + pr
            pad_pt_mm: PointMM | None = None
            for other in sl_list:
                oi = other.comp_idx
                if oi == ci_s or oi == exclude_b:
                    continue
                for bx0, by0, bx1, by1 in other.body_tuples:
                    if bx1 < px_lo or bx0 > px_hi or by1 < py_lo or by0 > py_hi:
                        continue
                    if pad_pt_mm is None:
                        pad_pt_mm = PointMM(x_mm=px_m, y_mm=py_m)
                    if gk.solder_access_zone_blocked_by_rect_mm(
                        pad_pt_mm,
                        rot_side,
                        min_r,
                        RectMM(x_min=bx0, y_min=by0, x_max=bx1, y_max=by1),
                    ):
                        total += 1
                        break
    if my_bodies:
        if len(my_bodies) == 1:
            mbx0, mby0, mbx1, mby1 = my_bodies[0]
        else:
            mbx0 = my_bodies[0][0]
            mby0 = my_bodies[0][1]
            mbx1 = my_bodies[0][2]
            mby1 = my_bodies[0][3]
            for r_b in my_bodies[1:]:
                if r_b[0] < mbx0:
                    mbx0 = r_b[0]
                if r_b[1] < mby0:
                    mby0 = r_b[1]
                if r_b[2] > mbx1:
                    mbx1 = r_b[2]
                if r_b[3] > mby1:
                    mby1 = r_b[3]
        eb_x0 = mbx0 - max_zone_pad_r
        eb_y0 = mby0 - max_zone_pad_r
        eb_x1 = mbx1 + max_zone_pad_r
        eb_y1 = mby1 + max_zone_pad_r
        for zi in zoned_indices:
            if zi == ci_s or zi == exclude_b:
                continue
            oz = sl_list[zi].solder_zones_mm
            if not oz:
                continue
            for px_z, py_z, rot_side, min_r in oz:
                if eb_x0 <= px_z <= eb_x1 and eb_y0 <= py_z <= eb_y1:
                    pr = min_r + 0.2
                    pad_pt_mm = None
                    for bx0, by0, bx1, by1 in my_bodies:
                        if px_z < bx0 - pr or px_z > bx1 + pr or py_z < by0 - pr or py_z > by1 + pr:
                            continue
                        if pad_pt_mm is None:
                            pad_pt_mm = PointMM(x_mm=px_z, y_mm=py_z)
                        if gk.solder_access_zone_blocked_by_rect_mm(
                            pad_pt_mm,
                            rot_side,
                            min_r,
                            RectMM(x_min=bx0, y_min=by0, x_max=bx1, y_max=by1),
                        ):
                            total += 1
                            break
    return total


def _total_solder_blocks_fast(
    sl_list: Sequence[_PlacedSlot],
    zoned_indices: Sequence[int],
) -> int:
    if not zoned_indices:
        return 0
    tot = 0
    for zi in zoned_indices:
        sl_z = sl_list[zi]
        if not sl_z.solder_zones_mm:
            continue
        for oi, sl_o in enumerate(sl_list):
            if oi == zi:
                continue
            tot += _count_directed_solder_blocks(sl_z.solder_zones_mm, sl_o.body_tuples)
    return tot


class _GreedySolderHalo:
    """Compact 2D-bitboard spatial index for fast bidirectional solder_access_zones checking in greedy placement."""

    __slots__ = (
        "board",
        "x_axes_mm",
        "y_axes_mm",
        "max_zone_pad_r",
        "weight",
        "x_off",
        "y_off",
        "inv_pitch",
        "pad_x",
        "pad_y",
        "stride",
        "body_halo_grid",
        "zone_cell_grid",
        "body_halo_bb",
        "zone_bb",
        "comp_masks",
    )

    def __init__(
        self,
        board: BoardSpec,
        x_axes_mm: np.ndarray,
        y_axes_mm: np.ndarray,
        metas: Sequence[_CompMeta],
        max_zone_pad_r: float,
        weight: float,
    ) -> None:
        self.board = board
        self.x_axes_mm = x_axes_mm
        self.y_axes_mm = y_axes_mm
        self.max_zone_pad_r = max_zone_pad_r
        self.weight = weight
        self.x_off = board.edge_margin_mm.left
        self.y_off = board.edge_margin_mm.top
        self.inv_pitch = 1.0 / max(1e-6, board.pitch_mm)
        self.body_halo_grid: list[list[list[int]]] = [
            [[] for _ in range(board.cols)] for _ in range(board.rows)
        ]
        self.zone_cell_grid: list[list[list[int]]] = [
            [[] for _ in range(board.cols)] for _ in range(board.rows)
        ]
        self.body_halo_bb: int = 0
        self.zone_bb: int = 0

        inv_p = self.inv_pitch
        raw_bounds: list[list[list[tuple[int, int, int, int]]]] = []
        min_dx = 0
        max_dx = 0
        min_dy = 0
        for m_b in metas:
            v_b: list[list[tuple[int, int, int, int]]] = []
            for v_rots in m_b.rot_data:
                r_b: list[tuple[int, int, int, int]] = []
                for rd_b in v_rots:
                    min_rx0 = min(r[0] for r in rd_b.rot_body_local)
                    min_ry0 = min(r[1] for r in rd_b.rot_body_local)
                    max_rx1 = max(r[2] for r in rd_b.rot_body_local)
                    max_ry1 = max(r[3] for r in rd_b.rot_body_local)
                    bdx0 = math.floor((min_rx0 - max_zone_pad_r) * inv_p)
                    bdx1 = math.ceil((max_rx1 + max_zone_pad_r) * inv_p)
                    bdy0 = math.floor((min_ry0 - max_zone_pad_r) * inv_p)
                    bdy1 = math.ceil((max_ry1 + max_zone_pad_r) * inv_p)
                    if bdx0 < min_dx:
                        min_dx = bdx0
                    if bdx1 > max_dx:
                        max_dx = bdx1
                    if bdy0 < min_dy:
                        min_dy = bdy0
                    for zdx, zdy, _, _ in rd_b.rot_solder_zones_local:
                        if zdx < min_dx:
                            min_dx = zdx
                        if zdx > max_dx:
                            max_dx = zdx
                        if zdy < min_dy:
                            min_dy = zdy
                    r_b.append((bdx0, bdx1, bdy0, bdy1))
                v_b.append(r_b)
            raw_bounds.append(v_b)

        pad_x = max(1, -min_dx)
        pad_y = max(1, -min_dy)
        stride = board.cols + pad_x + max(0, max_dx) + 1
        self.pad_x = pad_x
        self.pad_y = pad_y
        self.stride = stride

        comp_masks: list[list[list[tuple[int, int]]]] = []
        for mi, m_b in enumerate(metas):
            v_masks: list[list[tuple[int, int]]] = []
            for vi, v_rots in enumerate(m_b.rot_data):
                r_masks: list[tuple[int, int]] = []
                for ri, rd_b in enumerate(v_rots):
                    z_mask = 0
                    for zdx, zdy, _, _ in rd_b.rot_solder_zones_local:
                        z_mask |= 1 << ((zdy + pad_y) * stride + (zdx + pad_x))
                    bdx0, bdx1, bdy0, bdy1 = raw_bounds[mi][vi][ri]
                    row_span = ((1 << (bdx1 - bdx0 + 1)) - 1) << (bdx0 + pad_x)
                    b_mask = 0
                    for bdy in range(bdy0, bdy1 + 1):
                        b_mask |= row_span << ((bdy + pad_y) * stride)
                    r_masks.append((z_mask, b_mask))
                v_masks.append(r_masks)
            comp_masks.append(v_masks)
        self.comp_masks = comp_masks

    def stamp(self, ci: int, sl: _PlacedSlot, rdata: _RotData) -> None:
        cols = self.board.cols
        rows = self.board.rows
        pad_r = self.max_zone_pad_r
        x_off = self.x_off
        y_off = self.y_off
        inv_p = self.inv_pitch
        pad_x = self.pad_x
        pad_y = self.pad_y
        stride = self.stride
        body_bb = self.body_halo_bb
        for bx0, by0, bx1, by1 in sl.body_tuples:
            gx0 = max(0, math.floor((bx0 - pad_r - x_off) * inv_p))
            gx1 = min(cols - 1, math.ceil((bx1 + pad_r - x_off) * inv_p))
            gy0 = max(0, math.floor((by0 - pad_r - y_off) * inv_p))
            gy1 = min(rows - 1, math.ceil((by1 + pad_r - y_off) * inv_p))
            if gx0 <= gx1 and gy0 <= gy1:
                row_bits = ((1 << (gx1 - gx0 + 1)) - 1) << (gx0 + pad_x)
                for gy in range(gy0, gy1 + 1):
                    body_bb |= row_bits << ((gy + pad_y) * stride)
                    row_h = self.body_halo_grid[gy]
                    for gx in range(gx0, gx1 + 1):
                        if ci not in row_h[gx]:
                            row_h[gx].append(ci)
        self.body_halo_bb = body_bb
        if rdata.rot_solder_zones_local:
            zone_bb = self.zone_bb
            for dx, dy, _, _ in rdata.rot_solder_zones_local:
                zx = sl.ox + dx
                zy = sl.oy + dy
                if 0 <= zx < cols and 0 <= zy < rows:
                    zone_bb |= 1 << ((zy + pad_y) * stride + (zx + pad_x))
                    if ci not in self.zone_cell_grid[zy][zx]:
                        self.zone_cell_grid[zy][zx].append(ci)
            self.zone_bb = zone_bb

    def eval_penalty(
        self,
        comp_idx: int,
        v_idx: int,
        r_idx: int,
        ox: int,
        oy: int,
        rdata: _RotData,
        body_tuples: Sequence[tuple[float, float, float, float]],
        slots: Sequence[_PlacedSlot | None],
    ) -> float:
        z_mask, b_mask = self.comp_masks[comp_idx][v_idx][r_idx]
        stride = self.stride
        shift = oy * stride + ox
        if shift >= 0:
            hit_a = ((self.body_halo_bb >> shift) & z_mask) if z_mask else 0
            hit_b = ((self.zone_bb >> shift) & b_mask) if self.zone_bb else 0
        else:
            lsh = -shift
            hit_a = ((self.body_halo_bb << lsh) & z_mask) if z_mask else 0
            hit_b = ((self.zone_bb << lsh) & b_mask) if self.zone_bb else 0
        if not (hit_a | hit_b):
            return 0.0

        sb_cnt = 0
        pad_x = self.pad_x
        pad_y = self.pad_y
        if hit_a:
            near_bodies: set[int] = set()
            bhg = self.body_halo_grid
            h = hit_a
            while h:
                lsb = h & -h
                bpos = lsb.bit_length() - 1
                gy = (bpos // stride) - pad_y + oy
                gx = (bpos % stride) - pad_x + ox
                near_bodies.update(bhg[gy][gx])
                h ^= lsb
            if near_bodies:
                zones_mm = _translate_solder_zones_mm(
                    ox, oy, rdata, self.board, self.x_axes_mm, self.y_axes_mm
                )
                for pi in near_bodies:
                    osl = slots[pi]
                    if osl is not None:
                        sb_cnt += _count_directed_solder_blocks(zones_mm, osl.body_tuples)
        if hit_b:
            near_zones: set[int] = set()
            zcg = self.zone_cell_grid
            h = hit_b
            while h:
                lsb = h & -h
                bpos = lsb.bit_length() - 1
                gy = (bpos // stride) - pad_y + oy
                gx = (bpos % stride) - pad_x + ox
                near_zones.update(zcg[gy][gx])
                h ^= lsb
            for pi in near_zones:
                osl = slots[pi]
                if osl is not None:
                    sb_cnt += _count_directed_solder_blocks(osl.solder_zones_mm, body_tuples)
        return self.weight * sb_cnt if sb_cnt else 0.0


def _slot_to_placement_item(meta: _CompMeta, slot: _PlacedSlot) -> PlacementItem:
    var = meta.variants[slot.var_idx]
    rdata = meta.rot_data[slot.var_idx][slot.rot_idx]
    swap_map = meta.swaps_per_var[slot.var_idx][slot.swap_idx]
    return PlacementItem(
        refdes=meta.comp.refdes,
        variant_id=var.variant_id,
        origin=GridPoint(x=slot.ox, y=slot.oy),
        rotation=rdata.rot,
        pin_swap_map=dict(swap_map),
        pin_grid_map={lp: GridPoint(x=xy[0], y=xy[1]) for lp, xy in slot.pin_coords.items()},
        occupied_body_rects_mm=[
            RectMM(x_min=x0, y_min=y0, x_max=x1, y_max=y1) for x0, y0, x1, y1 in slot.body_tuples
        ],
        occupied_courtyard_mm=RectMM(
            x_min=slot.court_tuple[0],
            y_min=slot.court_tuple[1],
            x_max=slot.court_tuple[2],
            y_max=slot.court_tuple[3],
        ),
        board_access_edge=rdata.access_edge,
        is_locked=meta.is_locked,
    )


def _manhattan_mst_len(pts: Sequence[tuple[int, int]]) -> int:
    n = len(pts)
    if n <= 1:
        return 0
    if n == 2:
        return abs(pts[0][0] - pts[1][0]) + abs(pts[0][1] - pts[1][1])
    in_tree = [False] * n
    in_tree[0] = True
    min_d = [abs(pts[0][0] - pts[i][0]) + abs(pts[0][1] - pts[i][1]) for i in range(n)]
    total = 0
    for _ in range(n - 1):
        best_i = -1
        best_v = 10**9
        for i in range(1, n):
            if not in_tree[i] and min_d[i] < best_v:
                best_v = min_d[i]
                best_i = i
        if best_i < 0:
            break
        in_tree[best_i] = True
        total += best_v
        bx, by = pts[best_i]
        for i in range(1, n):
            if not in_tree[i]:
                d = abs(bx - pts[i][0]) + abs(by - pts[i][1])
                if d < min_d[i]:
                    min_d[i] = d
    return total


def _slot_corner_escape_cells(
    pin_coords: dict[str, tuple[int, int]],
    cols: int,
    rows: int,
) -> list[tuple[tuple[int, int], str]]:
    """Return 2-cell straight-ahead axial escape zone ((gx, gy), lpin) for end pins of >=4-pin components."""
    if len(pin_coords) < 4:
        return []
    pt_to_lpin = {xy: lp for lp, xy in pin_coords.items()}
    p_set = set(pt_to_lpin.keys())
    esc: list[tuple[tuple[int, int], str]] = []
    seen: set[tuple[int, int]] = set()
    for px, py in p_set:
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            if (px + dx, py + dy) in p_set and (px - dx, py - dy) not in p_set:
                ex, ey = px - dx, py - dy
                lpin = pt_to_lpin[(px, py)]
                for gx, gy in ((ex, ey), (ex - dx, ey - dy)):
                    if 0 <= gx < cols and 0 <= gy < rows and (gx, gy) not in p_set and (gx, gy) not in seen:
                        seen.add((gx, gy))
                        esc.append(((gx, gy), lpin))
    return esc


def _empty_cell_clean_fast(
    cx: int,
    cy: int,
    my_n: int,
    pin_net_list: list[list[int]],
    hole_occ_list: list[list[int]],
    cols: int,
    rows: int,
) -> bool:
    if hole_occ_list[cy][cx] >= 0:
        return False
    row_n = pin_net_list[cy]
    if cx > 0:
        on = row_n[cx - 1]
        if on >= 0 and on != my_n:
            return False
    if cx + 1 < cols:
        on = row_n[cx + 1]
        if on >= 0 and on != my_n:
            return False
    if cy > 0:
        on = pin_net_list[cy - 1][cx]
        if on >= 0 and on != my_n:
            return False
    if cy + 1 < rows:
        on = pin_net_list[cy + 1][cx]
        if on >= 0 and on != my_n:
            return False
    return True


def _count_clean_pin_escapes(
    px: int,
    py: int,
    my_n: int,
    pin_net_list: list[list[int]],
    hole_occ_list: list[list[int]],
    cols: int,
    rows: int,
    my_comp_idx: int,
    my_pin_nets: Mapping[tuple[int, int], int] | None = None,
    stop_at: int = 1,
    require_empty_escape: bool = False,
) -> int:
    """Count clean zero-risk 2-step bare-wire escapes for a pin at (px, py) on net my_n."""
    if my_pin_nets is None:
        clean = 0
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx_, ny_ = px + dx, py + dy
            if not (0 <= nx_ < cols and 0 <= ny_ < rows):
                continue
            if hole_occ_list[ny_][nx_] >= 0:
                if pin_net_list[ny_][nx_] == my_n:
                    if not require_empty_escape:
                        clean += 1
                        if clean >= stop_at:
                            return clean
                    else:
                        has_2nd_occ = False
                        for bdx, bdy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                            bx, by = nx_ + bdx, ny_ + bdy
                            if (bx, by) == (px, py) or not (0 <= bx < cols and 0 <= by < rows):
                                continue
                            if hole_occ_list[by][bx] >= 0:
                                if pin_net_list[by][bx] == my_n:
                                    has_2nd_occ = True
                                    break
                            elif _empty_cell_clean_fast(bx, by, my_n, pin_net_list, hole_occ_list, cols, rows):
                                for cdx, cdy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                                    cx_, cy_ = bx + cdx, by + cdy
                                    if (cx_, cy_) == (nx_, ny_) or (cx_, cy_) == (px, py):
                                        continue
                                    if not (0 <= cx_ < cols and 0 <= cy_ < rows):
                                        continue
                                    if hole_occ_list[cy_][cx_] >= 0:
                                        if pin_net_list[cy_][cx_] == my_n:
                                            has_2nd_occ = True
                                            break
                                    elif _empty_cell_clean_fast(cx_, cy_, my_n, pin_net_list, hole_occ_list, cols, rows):
                                        has_2nd_occ = True
                                        break
                                if has_2nd_occ:
                                    break
                        if has_2nd_occ:
                            clean += 1
                            if clean >= stop_at:
                                return clean
                continue
            if not _empty_cell_clean_fast(nx_, ny_, my_n, pin_net_list, hole_occ_list, cols, rows):
                continue
            has_2nd = False
            for bdx, bdy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                bx, by = nx_ + bdx, ny_ + bdy
                if (bx, by) == (px, py) or not (0 <= bx < cols and 0 <= by < rows):
                    continue
                if hole_occ_list[by][bx] >= 0:
                    if pin_net_list[by][bx] == my_n:
                        has_2nd = True
                        break
                elif _empty_cell_clean_fast(bx, by, my_n, pin_net_list, hole_occ_list, cols, rows):
                    has_2nd = True
                    break
            if has_2nd:
                clean += 1
                if clean >= stop_at:
                    return clean
        return clean

    def _cell_net(x: int, y: int) -> int:
        if (x, y) in my_pin_nets:
            return my_pin_nets[(x, y)]
        return pin_net_list[y][x]

    def _cell_occ(x: int, y: int) -> bool:
        if (x, y) in my_pin_nets:
            return True
        return hole_occ_list[y][x] >= 0

    def _empty_cell_clean(cx: int, cy: int) -> bool:
        if _cell_occ(cx, cy):
            return False
        if cx > 0:
            on = _cell_net(cx - 1, cy)
            if on >= 0 and on != my_n:
                return False
        if cx + 1 < cols:
            on = _cell_net(cx + 1, cy)
            if on >= 0 and on != my_n:
                return False
        if cy > 0:
            on = _cell_net(cx, cy - 1)
            if on >= 0 and on != my_n:
                return False
        if cy + 1 < rows:
            on = _cell_net(cx, cy + 1)
            if on >= 0 and on != my_n:
                return False
        return True

    clean = 0
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        nx_, ny_ = px + dx, py + dy
        if not (0 <= nx_ < cols and 0 <= ny_ < rows):
            continue
        if _cell_occ(nx_, ny_):
            if _cell_net(nx_, ny_) == my_n:
                if not require_empty_escape:
                    clean += 1
                    if clean >= stop_at:
                        return clean
                else:
                    # For >=3-terminal nets, touching one same-net pin only counts as an escape
                    # if that neighbor itself has a clean empty exit or connects to a 3rd same-net pin.
                    has_2nd_occ = False
                    for bdx, bdy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                        bx, by = nx_ + bdx, ny_ + bdy
                        if (bx, by) == (px, py) or not (0 <= bx < cols and 0 <= by < rows):
                            continue
                        if _cell_occ(bx, by):
                            if _cell_net(bx, by) == my_n:
                                has_2nd_occ = True
                                break
                        elif _empty_cell_clean(bx, by):
                            # Ensure (bx, by) is not a 1-cell dead-end pocket (e.g. between DIP pin rows)
                            for cdx, cdy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                                cx_, cy_ = bx + cdx, by + cdy
                                if (cx_, cy_) == (nx_, ny_) or (cx_, cy_) == (px, py):
                                    continue
                                if not (0 <= cx_ < cols and 0 <= cy_ < rows):
                                    continue
                                if _cell_occ(cx_, cy_):
                                    if _cell_net(cx_, cy_) == my_n:
                                        has_2nd_occ = True
                                        break
                                elif _empty_cell_clean(cx_, cy_):
                                    has_2nd_occ = True
                                    break
                            if has_2nd_occ:
                                break
                    if has_2nd_occ:
                        clean += 1
                        if clean >= stop_at:
                            return clean
            continue
        if not _empty_cell_clean(nx_, ny_):
            continue
        has_2nd = False
        for bdx, bdy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            bx, by = nx_ + bdx, ny_ + bdy
            if (bx, by) == (px, py) or not (0 <= bx < cols and 0 <= by < rows):
                continue
            if _cell_occ(bx, by):
                if _cell_net(bx, by) == my_n:
                    has_2nd = True
                    break
            elif _empty_cell_clean(bx, by):
                has_2nd = True
                break
        if has_2nd:
            clean += 1
            if clean >= stop_at:
                return clean
    return clean


def _bare_header_sibling_eval_cost(
    cur_bare_sibs: Sequence[int],
    pin_coords: Mapping[str, tuple[int, int]],
    ep: EdgePreference | None,
    slots: Sequence[_PlacedSlot | None],
    edge_pref_by_idx: Mapping[int, EdgePreference],
) -> float:
    """Soft pairing cost for a split bare_clip header against already-placed siblings."""
    best_sib_d: int | None = None
    best_sib_idx = -1
    best_sib_pair: tuple[tuple[int, int], tuple[int, int]] | None = None
    my_hdr_pts = tuple(pin_coords.values())
    for sib_idx in cur_bare_sibs:
        sib_sl = slots[sib_idx]
        if sib_sl is None:
            continue
        for pa in my_hdr_pts:
            for pb in sib_sl.pin_coords.values():
                d_ab = abs(pa[0] - pb[0]) + abs(pa[1] - pb[1])
                if best_sib_d is None or d_ab < best_sib_d:
                    best_sib_d = d_ab
                    best_sib_idx = sib_idx
                    best_sib_pair = (pa, pb)
    if best_sib_d is None or best_sib_pair is None:
        return 0.0
    cost = 18.0 * max(0, best_sib_d - 5) + 1.5 * max(0, best_sib_d - 3)
    ep_sib = edge_pref_by_idx.get(best_sib_idx)
    if (
        ep is not None
        and ep_sib is not None
        and ep.preferred_edge != "any"
        and ep.preferred_edge == ep_sib.preferred_edge
    ):
        pa_b, pb_b = best_sib_pair
        perp_diff = (
            abs(pa_b[0] - pb_b[0])
            if ep.preferred_edge in ("left", "right")
            else abs(pa_b[1] - pb_b[1])
        )
        cost += 1.5 * perp_diff
    return cost


def _bare_header_sibling_mst_energy(
    bare_header_sibling_groups: Sequence[Sequence[int]],
    sl_list: Sequence[_PlacedSlot],
    edge_pref_by_idx: Mapping[int, EdgePreference],
) -> float:
    """SA energy Section 3.7c: Prim MST soft pairing (3..5 grids) + same-edge alignment for split bare headers."""
    energy = 0.0
    for grp in bare_header_sibling_groups:
        k_g = len(grp)
        pts_g = [tuple(sl_list[ci].pin_coords.values()) for ci in grp]
        in_mst = [False] * k_g
        in_mst[0] = True
        for _ in range(k_g - 1):
            best_len = 10**9
            best_u = -1
            best_v = -1
            best_pair: tuple[tuple[int, int], tuple[int, int]] | None = None
            for ui in range(k_g):
                if not in_mst[ui]:
                    continue
                pts_u = pts_g[ui]
                for vi in range(k_g):
                    if in_mst[vi]:
                        continue
                    pts_v = pts_g[vi]
                    for pa in pts_u:
                        for pb in pts_v:
                            d_uv = abs(pa[0] - pb[0]) + abs(pa[1] - pb[1])
                            if d_uv < best_len:
                                best_len = d_uv
                                best_u = ui
                                best_v = vi
                                best_pair = (pa, pb)
            if best_v < 0 or best_pair is None:
                break
            in_mst[best_v] = True
            e_len = float(best_len)
            energy += 18.0 * max(0.0, e_len - 5.0) + 1.5 * max(0.0, e_len - 3.0)
            ep_u = edge_pref_by_idx.get(grp[best_u])
            ep_v = edge_pref_by_idx.get(grp[best_v])
            if (
                ep_u is not None
                and ep_v is not None
                and ep_u.preferred_edge != "any"
                and ep_u.preferred_edge == ep_v.preferred_edge
            ):
                pa_m, pb_m = best_pair
                perp_diff = (
                    abs(pa_m[0] - pb_m[0])
                    if ep_u.preferred_edge in ("left", "right")
                    else abs(pa_m[1] - pb_m[1])
                )
                energy += 1.5 * perp_diff
    return energy


def place_components(
    project: ProjectDocument,
    strategy_profile: StrategyProfile = "easy_solder",
    congestion_repulsion: Mapping[str, float] | None = None,
    seed: int = 42,
    order_jitter: float = 0.0,
    *,
    deadline: float | None = None,
    initial_placements: Sequence[PlacementItem] | None = None,
    sa_budget_sec: float | None = None,
    anchor_rot_hint: int | None = None,
    sa_max_steps: int | None = None,
) -> PlacementResult:
    """Place all components onto the perfboard using fast vectorized init + Simulated Annealing."""
    board = project.board
    netlist = project.netlist
    constraints = project.constraints
    rng = random.Random(seed)
    repulsion = congestion_repulsion or {}
    x_axes_mm, y_axes_mm = gk.grid_axes_mm(board)

    comp_by_refdes = {c.refdes: c for c in netlist.components}
    locked_by_refdes = {lp.refdes: lp for lp in constraints.locked_placements}

    # Build forbidden hole grid (mounting holes, keepout zones, confirmed single_pad_bridge anchor pads)
    forbidden_grid = np.zeros((board.rows, board.cols), dtype=bool)
    for mh in board.mounting_holes:
        forbidden_grid[mh.y, mh.x] = True
    for kz in board.keepout_zones:
        forbidden_grid[kz.y_min : kz.y_max + 1, kz.x_min : kz.x_max + 1] = True
    single_pad_anchors: list[tuple[frozenset[str], tuple[int, int]]] = []
    tie_resistors: dict[str, frozenset[str]] = {}
    for tie in netlist.net_ties:
        if not tie.confirmed_by_user:
            continue
        if tie.implementation == "single_pad_bridge" and tie.anchor_pad is not None:
            ap = tie.anchor_pad
            if gk.is_in_bounds(ap, board):
                forbidden_grid[ap.y, ap.x] = True
                single_pad_anchors.append((frozenset(tie.connected_nets), (ap.x, ap.y)))
        elif tie.implementation == "zero_ohm_resistor" and tie.bound_resistor_refdes:
            tie_resistors[tie.bound_resistor_refdes] = frozenset(tie.connected_nets)

    hole_occ_grid = np.full((board.rows, board.cols), -1, dtype=np.int32)
    pin_net_grid = np.full((board.rows, board.cols), -1, dtype=np.int32)
    pin_comp_grid = np.full((board.rows, board.cols), -1, dtype=np.int32)

    # Validate locked placements immediately (hard gate for T5)
    placed_body_rects_flat: list[tuple[float, float, float, float]] = []
    placed_keepout_rects_flat: list[tuple[float, float, float, float]] = []
    placed_body_arr = gk.rect_tuples_to_array(placed_body_rects_flat)
    placed_keepout_arr = gk.rect_tuples_to_array(placed_keepout_rects_flat)
    locked_slots_by_refdes: dict[str, tuple[_CompMeta, _PlacedSlot]] = {}

    metas: list[_CompMeta] = []
    meta_by_refdes: dict[str, _CompMeta] = {}
    allow_upright = constraints.craft_preferences.allow_upright_axial
    pin_nets_by_ref: dict[str, dict[str, str]] = {}
    for net in netlist.nets:
        for node in net.nodes:
            pin_nets_by_ref.setdefault(node.refdes, {})[node.logical_pin] = net.net_id

    for idx, comp in enumerate(netlist.components):
        part = project.parts[comp.part_def_id]
        fp = project.footprints[comp.footprint_id]
        lp = locked_by_refdes.get(comp.refdes)
        meta = _build_comp_meta(
            idx=idx,
            comp=comp,
            part=part,
            fp=fp,
            board=board,
            strategy_profile=strategy_profile,
            allow_upright=allow_upright,
            is_locked=lp is not None,
            locked_variant_id=lp.variant_id if lp is not None else None,
            locked_pin_swap_map=lp.pin_swap_map if lp is not None else None,
            allow_long_axial_bridge=(len(netlist.components) <= 18 and strategy_profile != "compact"),
            pin_net_map=pin_nets_by_ref.get(comp.refdes, {}),
        )
        metas.append(meta)
        meta_by_refdes[comp.refdes] = meta

    # 1. Place & validate LockedPlacements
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
        meta = meta_by_refdes[lp.refdes]
        if not meta.variants:
            return PlacementResult(
                failure_reasons=[
                    FailureReason(
                        code="locked_conflict",
                        detail=f"Locked variant {lp.variant_id!r} not found for {lp.refdes}",
                        involved_refdes=[lp.refdes],
                    )
                ]
            )
        rot_idx = next((i for i, rd in enumerate(meta.rot_data[0]) if rd.rot == lp.rotation), 0)
        rdata = meta.rot_data[0][rot_idx]
        chk = _check_slot_geometry(
            lp.origin.x,
            lp.origin.y,
            rdata,
            hole_occ_grid,
            forbidden_grid,
            placed_body_arr,
            placed_keepout_arr,
            board,
            x_axes_mm,
            y_axes_mm,
        )
        if chk is None:
            return PlacementResult(
                failure_reasons=[
                    FailureReason(
                        code="locked_conflict",
                        detail=f"Locked placement {lp.refdes} at {lp.origin} collides or is out of bounds",
                        involved_refdes=[lp.refdes],
                    )
                ]
            )
        phys_pts_xy, body_tuples, court_tuple, keepout_tuple = chk
        locked_swap = meta.swaps_per_var[0][0]
        pin_coords = _resolve_pin_coords(meta.logical_pins, phys_pts_xy, locked_swap)
        slot = _PlacedSlot(
            comp_idx=meta.idx,
            var_idx=0,
            rot_idx=rot_idx,
            ox=lp.origin.x,
            oy=lp.origin.y,
            swap_idx=0,
            phys_pts_xy=phys_pts_xy,
            pin_coords=pin_coords,
            body_tuples=body_tuples,
            court_tuple=court_tuple,
            keepout_tuple=keepout_tuple,
            solder_zones_mm=_translate_solder_zones_mm(
                lp.origin.x, lp.origin.y, rdata, board, x_axes_mm, y_axes_mm
            ),
        )
        locked_slots_by_refdes[lp.refdes] = (meta, slot)
        for px, py in phys_pts_xy.values():
            hole_occ_grid[py, px] = meta.idx
        placed_body_rects_flat.extend(body_tuples)
        placed_body_arr = gk.rect_tuples_to_array(placed_body_rects_flat)
        if keepout_tuple is not None:
            placed_keepout_rects_flat.append(keepout_tuple)
            placed_keepout_arr = gk.rect_tuples_to_array(placed_keepout_rects_flat)

    # Build net tables
    net_idx_by_id = {net.net_id: i for i, net in enumerate(netlist.nets)}
    net_rule_by_id = {r.net_id: r for r in constraints.net_routing_rules}
    pin_net_idx: dict[tuple[int, str], int] = {}
    routable_nets: list[tuple[int, str, float, int | None, list[tuple[int, str]]]] = []
    comp_nets: dict[int, list[int]] = {m.idx: [] for m in metas}
    comp_neighbors: dict[int, set[int]] = {m.idx: set() for m in metas}
    sig_mult = 2.2 if strategy_profile == "signal_layout_first" else 1.0

    est_area_grids = sum(
        (m.variants[0].courtyard_mm.x_max - m.variants[0].courtyard_mm.x_min)
        * (m.variants[0].courtyard_mm.y_max - m.variants[0].courtyard_mm.y_min)
        for m in metas
        if m.variants
    ) / max(1e-6, board.pitch_mm ** 2)
    board_area_grids = max(1.0, float(board.cols * board.rows))
    area_fill_ratio = est_area_grids / board_area_grids
    spacious_large = (
        len(metas) >= 22
        and board_area_grids >= 900.0
        and area_fill_ratio <= 0.30
        and strategy_profile != "compact"
    )

    for n_idx, net in enumerate(netlist.nets):
        for node in net.nodes:
            m = meta_by_refdes.get(node.refdes)
            if m is not None:
                pin_net_idx[(m.idx, node.logical_pin)] = n_idx
        if net.net_status == "single_pin_floating" or len(net.nodes) < 2:
            continue
        rule = net_rule_by_id.get(net.net_id)
        if net.net_class in ("analog_sensitive", "high_freq"):
            w = (14.0 if len(metas) <= 22 else (13.0 if spacious_large else 18.0)) * sig_mult
        elif net.net_class in ("digital", "signal"):
            w = 4.5 if len(metas) <= 22 else (3.8 if spacious_large else 5.0)
        elif net.net_class in ("power", "ground") and len(net.nodes) >= 6:
            w = 5.5 if 10 <= len(metas) <= 18 else (3.8 if len(metas) <= 18 else (1.8 if len(metas) <= 22 else (1.0 if spacious_large else 1.4)))
        elif net.net_class in ("power", "ground"):
            w = 5.5 if 10 <= len(metas) <= 18 else (3.8 if len(metas) <= 18 else (3.0 if len(metas) <= 22 else (2.4 if spacious_large else 3.2)))
        else:
            w = 3.0 if len(metas) <= 22 else 2.2
        if rule is not None:
            w *= rule.weight
        max_len = rule.max_length_grids if rule is not None else None
        members: list[tuple[int, str]] = []
        comp_ids_in_net: list[int] = []
        for node in net.nodes:
            m = meta_by_refdes.get(node.refdes)
            if m is not None:
                members.append((m.idx, node.logical_pin))
                comp_ids_in_net.append(m.idx)
                if n_idx not in comp_nets[m.idx]:
                    comp_nets[m.idx].append(n_idx)
        for a in comp_ids_in_net:
            for b in comp_ids_in_net:
                if a != b:
                    comp_neighbors[a].add(b)
        routable_nets.append((n_idx, net.net_id, w, max_len, members))

    net_members_by_idx = {n_idx: members for n_idx, _, _, _, members in routable_nets}
    net_weight_by_idx = {n_idx: w for n_idx, _, w, _, _ in routable_nets}
    small_net_indices = [
        n_idx
        for n_idx, _, _, _, members in routable_nets
        if 2 <= len(members) <= 4 and netlist.nets[n_idx].net_class in ("analog_sensitive", "high_freq")
    ][:14]

    # Signal-priority pin-accurate links for centroid-guided SA moves
    comp_has_small_net = {
        m.idx: any(
            not (netlist.nets[n_idx].net_class in ("power", "ground") and len(netlist.nets[n_idx].nodes) >= 6)
            for n_idx in comp_nets[m.idx]
        )
        for m in metas
    }
    comp_pin_links: dict[int, list[tuple[int, str, float]]] = {m.idx: [] for m in metas}
    for n_idx, _, w, _, members in routable_nets:
        is_big_pg = netlist.nets[n_idx].net_class in ("power", "ground") and len(members) >= 6
        for m_a, _ in members:
            if is_big_pg and comp_has_small_net[m_a]:
                continue
            for m_b, lp_b in members:
                if m_b != m_a:
                    comp_pin_links[m_a].append((m_b, lp_b, w))

    # Bare pin-header alligator-clip safety lookup (Chebyshev >= 3 grids = >= 2 empty holes / 7.62mm)
    _BARE_HDR_MIN_CHEB = 3
    is_header_comp = [m.fp.category == "header" for m in metas]
    is_bare_clip_header = [
        (m.fp.category == "header" and m.comp.header_interface_mode == "bare_clip")
        for m in metas
    ]
    header_comp_indices = [m.idx for m in metas if m.fp.category == "header"]
    header_pin_net: list[dict[str, str]] = [{} for _ in metas]
    for net in netlist.nets:
        for node in net.nodes:
            m_h = meta_by_refdes.get(node.refdes)
            if m_h is not None and is_header_comp[m_h.idx] and node.logical_pin not in m_h.comp.nc_pins:
                header_pin_net[m_h.idx][node.logical_pin] = net.net_id

    # Same-origin split bare_clip header sibling groups (soft pairing within 3..5 grids)
    _hdr_grp_map: dict[str, list[int]] = {}
    for m in metas:
        if is_bare_clip_header[m.idx] and m.comp.header_group_id:
            _hdr_grp_map.setdefault(m.comp.header_group_id, []).append(m.idx)
    bare_header_sibling_groups: list[list[int]] = [
        grp for grp in _hdr_grp_map.values() if len(grp) >= 2
    ]
    bare_header_siblings_by_idx: dict[int, list[int]] = {}
    for grp in bare_header_sibling_groups:
        for idx_i in grp:
            bare_header_siblings_by_idx[idx_i] = [idx_j for idx_j in grp if idx_j != idx_i]

    def _violates_bare_header_clearance(
        ci: int,
        pin_coords: dict[str, tuple[int, int]],
        slots_ref: Sequence[_PlacedSlot | None],
        *,
        exclude_a: int = -1,
        exclude_b: int = -1,
        extra_slot: _PlacedSlot | None = None,
    ) -> bool:
        if not is_header_comp[ci]:
            return False
        my_nets = header_pin_net[ci]
        if not my_nets:
            return False
        ci_bare = is_bare_clip_header[ci]

        def _pair_hits(oj: int, o_coords: dict[str, tuple[int, int]]) -> bool:
            if not (ci_bare or is_bare_clip_header[oj]):
                return False
            o_nets = header_pin_net[oj]
            if not o_nets:
                return False
            for lp_a, (ax, ay) in pin_coords.items():
                na = my_nets.get(lp_a)
                if na is None:
                    continue
                for lp_b, (bx, by) in o_coords.items():
                    nb = o_nets.get(lp_b)
                    if nb is None or nb == na:
                        continue
                    if max(abs(ax - bx), abs(ay - by)) < _BARE_HDR_MIN_CHEB:
                        return True
            return False

        for oj in header_comp_indices:
            if oj == ci or oj == exclude_a or oj == exclude_b:
                continue
            osl = slots_ref[oj]
            if osl is not None and _pair_hits(oj, osl.pin_coords):
                return True
        if extra_slot is not None and is_header_comp[extra_slot.comp_idx]:
            if _pair_hits(extra_slot.comp_idx, extra_slot.pin_coords):
                return True
        return False

    # Constraints lookup
    edge_pref_by_idx = {
        meta_by_refdes[ep.refdes].idx: ep
        for ep in constraints.edge_preferences
        if ep.refdes in meta_by_refdes
    }
    primary_ic_idx = next(
        (m.idx for m in metas if not m.is_locked and len(m.part.pins) >= 6 and m.idx not in edge_pref_by_idx),
        -1,
    )
    anchor_adj_nets: dict[tuple[int, int], set[int]] = {}
    anchor_cheb2_guard: set[tuple[int, int]] = set()
    tie_net_sets: list[set[int]] = []
    for tnets, (ax, ay) in single_pad_anchors:
        allowed_ni = {net_idx_by_id[nid] for nid in tnets if nid in net_idx_by_id}
        tie_net_sets.append(allowed_ni)
        for dx in range(-2, 3):
            for dy in range(-2, 3):
                nx_, ny_ = ax + dx, ay + dy
                if 0 <= nx_ < board.cols and 0 <= ny_ < board.rows:
                    anchor_cheb2_guard.add((nx_, ny_))
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx_, ny_ = ax + dx, ay + dy
            if 0 <= nx_ < board.cols and 0 <= ny_ < board.rows:
                anchor_adj_nets.setdefault((nx_, ny_), set()).update(allowed_ni)
    comp_only_in_tie = [
        bool(comp_nets[m.idx]) and any(set(comp_nets[m.idx]).issubset(tns) for tns in tie_net_sets)
        for m in metas
    ]
    has_top_ep = any(ep.preferred_edge == "top" for ep in edge_pref_by_idx.values())
    has_bot_ep = any(ep.preferred_edge == "bottom" for ep in edge_pref_by_idx.values())
    has_left_ep = any(ep.preferred_edge == "left" for ep in edge_pref_by_idx.values())
    has_right_ep = any(ep.preferred_edge == "right" for ep in edge_pref_by_idx.values())

    # 1b. Generic main signal-flow axis, oriented DIP/IC sets, and directed topological flow ranks
    total_pins = sum(len(m.part.pins) for m in metas)
    pin_density = total_pins / board_area_grids
    dense_placement = (
        area_fill_ratio > 0.30
        or pin_density >= 0.12
        or len(routable_nets) >= 35
    )
    dip_ic_indices = [
        m.idx for m in metas if not m.is_locked and m.fp.category == "dip"
    ]
    dip_ic_set = set(dip_ic_indices)
    oriented_ic_indices = [
        m.idx
        for m in metas
        if not m.is_locked
        and m.idx not in edge_pref_by_idx
        and (
            m.fp.category == "dip"
            or (
                m.fp.category not in ("header", "connector")
                and m.fp.orientation_sensitive
                and len(m.part.pins) >= 6
            )
        )
    ]
    power_net_indices = [
        n_idx
        for n_idx, _, _, _, members in routable_nets
        if netlist.nets[n_idx].net_class == "power"
    ]
    ground_net_indices = [
        n_idx
        for n_idx, _, _, _, members in routable_nets
        if netlist.nets[n_idx].net_class == "ground"
    ]
    multi_rail_power = (
        len([ni for ni in power_net_indices if len(net_members_by_idx[ni]) >= 4]) >= 2
    )
    has_lr_any = has_left_ep or has_right_ep
    has_tb_any = has_top_ep or has_bot_ep
    if has_lr_any:
        flow_axis = "x"
    elif has_tb_any:
        flow_axis = "y"
    elif constraints.isolation_rules and board.rows > board.cols:
        flow_axis = "y"
    elif (not dense_placement and len(dip_ic_indices) >= 2) or board.cols >= board.rows:
        flow_axis = "x"
    else:
        flow_axis = "y"
    strong_rail_strat = (
        (not spacious_large)
        and (not dense_placement)
        and (
            len(dip_ic_indices) >= 2
            or (multi_rail_power and flow_axis == "x")
        )
    )
    small_compact_board = (
        (not spacious_large)
        and (not dense_placement)
        and len(metas) <= 18
    )
    oversized_small = (
        small_compact_board
        and (not strong_rail_strat)
        and len(metas) <= 14
        and area_fill_ratio <= 0.16
        and not (has_top_ep and has_left_ep and has_right_ep)
        and (board.cols >= 16 or board.rows >= 16)
    )

    multi_ic_horiz_band = (
        flow_axis == "x"
        and has_top_ep
        and not has_bot_ep
        and has_lr_any
        and (len(dip_ic_indices) >= 2 or (multi_rail_power and board.rows >= 26))
    )
    edge_cy = (
        min(board.rows / 2.0, 10.5 if multi_ic_horiz_band else (5.0 if len(metas) <= 18 else 6.0))
        if (has_top_ep and not has_bot_ep)
        else (max(board.rows / 2.0, board.rows - 7.0) if (has_bot_ep and not has_top_ep) else board.rows / 2.0)
    )
    edge_cx = (
        min(board.cols / 2.0, 6.0)
        if (has_left_ep and not has_right_ep)
        else (max(board.cols / 2.0, board.cols - 7.0) if (has_right_ep and not has_left_ep) else board.cols / 2.0)
    )
    prox_rules = [
        (
            meta_by_refdes[pr.source_refdes].idx,
            meta_by_refdes[pr.target_refdes].idx,
            list(pr.target_pins),
            pr.max_manhattan_dist,
            pr.priority,
        )
        for pr in constraints.proximity_rules
        if pr.confirmed_by_user
        and pr.source_refdes in meta_by_refdes
        and pr.target_refdes in meta_by_refdes
    ]
    prox_pair_set: set[tuple[int, int]] = set()
    for pr in prox_rules:
        prox_pair_set.add((pr[0], pr[1]))
        prox_pair_set.add((pr[1], pr[0]))
    prox_by_src: dict[int, list] = {}
    for pr in prox_rules:
        prox_by_src.setdefault(pr[0], []).append(pr)

    func_groups: dict[str, tuple[float, list[int]]] = {}
    group_by_comp: dict[int, str] = {}
    for grp in constraints.functional_groups:
        if grp.confirmed_by_user:
            m_idxs = [meta_by_refdes[r].idx for r in grp.member_refdes if r in meta_by_refdes]
            if m_idxs:
                func_groups[grp.group_id] = (grp.cohesion_weight, m_idxs)
                for mi in m_idxs:
                    group_by_comp[mi] = grp.group_id

    isolation_rules = [
        (
            func_groups[ir.group_a_id][1],
            func_groups[ir.group_b_id][1],
            ir.min_gap_grids,
        )
        for ir in constraints.isolation_rules
        if ir.confirmed_by_user
        and ir.group_a_id in func_groups
        and ir.group_b_id in func_groups
    ]
    grounding_rules = [gr for gr in constraints.grounding_rules if gr.confirmed_by_user]

    # Precompute component-level ground net membership (excluding 0-ohm tie resistors)
    ground_net_comp_pins: dict[str, list[tuple[int, str]]] = {}
    for gr in grounding_rules:
        for gn in gr.ground_nets:
            if gn in net_idx_by_id and gn not in ground_net_comp_pins:
                nid_idx = net_idx_by_id[gn]
                pts_list: list[tuple[int, str]] = []
                for m_idx, lpin in net_members_by_idx.get(nid_idx, []):
                    ref = metas[m_idx].comp.refdes
                    if ref in tie_resistors and gn in tie_resistors[ref]:
                        continue
                    pts_list.append((m_idx, lpin))
                ground_net_comp_pins[gn] = pts_list

    # Generic pure-signal graph, directed signal flow ranks, DIP orientation/rail alignment, and passive tidiness metadata
    sig_g_only = nx.Graph()
    sig_dir = nx.DiGraph()
    pin_etype_by_comp: dict[tuple[int, str], str] = {}
    for m_et in metas:
        for p_et in m_et.part.pins:
            pin_etype_by_comp[(m_et.idx, p_et.logical_pin)] = p_et.electrical_type

    in_ports = [
        mi
        for mi, ep in edge_pref_by_idx.items()
        if ep.preferred_edge == ("left" if flow_axis == "x" else "top")
    ]
    out_ports = [
        mi
        for mi, ep in edge_pref_by_idx.items()
        if ep.preferred_edge == ("right" if flow_axis == "x" else "bottom")
    ]
    in_port_set = set(in_ports)
    out_port_set = set(out_ports)
    sig_edge_sensitive: set[tuple[int, int]] = set()

    for n_idx, _, _, _, members in routable_nets:
        n_cls = netlist.nets[n_idx].net_class
        if n_cls in ("power", "ground"):
            continue
        cids = list({m_idx for m_idx, _ in members})
        is_sens_n = n_cls in ("analog_sensitive", "high_freq")
        for ia in range(len(cids)):
            for ib in range(ia + 1, len(cids)):
                u_s, v_s = cids[ia], cids[ib]
                sig_g_only.add_edge(u_s, v_s)
                if is_sens_n:
                    sig_edge_sensitive.add((u_s, v_s))
                    sig_edge_sensitive.add((v_s, u_s))
        drivers: set[int] = set()
        receivers: set[int] = set()
        passives_n: set[int] = set()
        for m_idx, lp in members:
            etype = pin_etype_by_comp.get((m_idx, lp), "passive")
            if m_idx in in_port_set:
                drivers.add(m_idx)
            elif m_idx in out_port_set:
                receivers.add(m_idx)
            elif etype == "output":
                drivers.add(m_idx)
            elif etype == "input":
                receivers.add(m_idx)
            else:
                passives_n.add(m_idx)
        receivers -= drivers
        passives_n -= drivers
        passives_n -= receivers
        if drivers:
            for u_d in drivers:
                for v_d in receivers | passives_n:
                    if u_d != v_d:
                        sig_dir.add_edge(u_d, v_d)
            for u_d in passives_n:
                for v_d in receivers:
                    if u_d != v_d:
                        sig_dir.add_edge(u_d, v_d)
            for u_d in passives_n:
                for v_d in passives_n:
                    if u_d != v_d:
                        sig_dir.add_edge(u_d, v_d)
        else:
            for u_d in passives_n:
                for v_d in receivers | passives_n:
                    if u_d != v_d:
                        sig_dir.add_edge(u_d, v_d)

    def _bfs_graph(g_obj: nx.Graph, starts: Sequence[int]) -> dict[int, int]:
        dmap: dict[int, int] = {s: 0 for s in starts if s in g_obj}
        q_bfs = list(dmap.keys())
        for u_b in q_bfs:
            du = dmap[u_b]
            for v_b in g_obj.neighbors(u_b):
                if v_b not in dmap:
                    dmap[v_b] = du + 1
                    q_bfs.append(v_b)
        return dmap

    flow_rank: dict[int, float] = {}
    if in_ports or out_ports:
        d_in_dir = _bfs_graph(sig_dir, in_ports) if in_ports else {}
        d_in_undir = _bfs_graph(sig_g_only, in_ports) if in_ports else {}
        sig_dir_rev = sig_dir.reverse(copy=False)
        d_out_dir = _bfs_graph(sig_dir_rev, out_ports) if out_ports else {}
        d_out_undir = _bfs_graph(sig_g_only, out_ports) if out_ports else {}

        if in_ports and out_ports:
            for ni in sig_g_only.nodes():
                if ni in in_port_set:
                    flow_rank[ni] = 0.0
                elif ni in out_port_set:
                    flow_rank[ni] = 1.0
                else:
                    di = d_in_dir.get(ni, d_in_undir.get(ni))
                    do = d_out_dir.get(ni, d_out_undir.get(ni))
                    if di is not None and do is not None and (di + do) > 0:
                        flow_rank[ni] = float(di) / float(di + do)
        elif in_ports:
            d_in_eff = {ni: d_in_dir.get(ni, d_in_undir[ni]) for ni in d_in_undir}
            max_di = max(d_in_eff.values(), default=0)
            if max_di > 0:
                for ni, di in d_in_eff.items():
                    flow_rank[ni] = float(di) / float(max_di)
        elif out_ports:
            d_out_eff = {ni: d_out_dir.get(ni, d_out_undir[ni]) for ni in d_out_undir}
            max_do = max(d_out_eff.values(), default=0)
            if max_do > 0:
                for ni, do in d_out_eff.items():
                    flow_rank[ni] = 1.0 - float(do) / float(max_do)

    def _pair_is_isolated(ca: int, cb: int) -> bool:
        return any((ca in ga and cb in gb) or (ca in gb and cb in ga) for ga, gb, _ in isolation_rules)

    # Directed monotonic flow pairs: (upstream_idx, downstream_idx, min_margin_grids, weight)
    flow_ordered_pairs: list[tuple[int, int, float, float]] = []
    seen_flow_pairs: set[tuple[int, int]] = set()
    large_mod_set = {
        m.idx for m in metas if m.fp.category == "module" or len(m.part.pins) >= 12
    }
    if (not dense_placement) and flow_rank and (strong_rail_strat or len(oriented_ic_indices) >= 2):
        for u_e, v_e in sig_g_only.edges():
            if u_e not in flow_rank or v_e not in flow_rank:
                continue
            if _pair_is_isolated(u_e, v_e):
                continue
            ru, rv = flow_rank[u_e], flow_rank[v_e]
            if ru > rv:
                u_e, v_e, ru, rv = v_e, u_e, rv, ru
            if (rv - ru) < 0.15:
                continue
            # Do not push 2-pin passives past the midpoint of a large multi-row module whose pins span the board
            if (u_e in large_mod_set and len(metas[v_e].part.pins) <= 2) or (
                v_e in large_mod_set and len(metas[u_e].part.pins) <= 2
            ):
                continue
            # Exclude pure reverse feedback edges (downstream drives upstream, not vice versa)
            if sig_dir.has_edge(v_e, u_e) and not sig_dir.has_edge(u_e, v_e):
                continue
            if (u_e, v_e) not in seen_flow_pairs:
                seen_flow_pairs.add((u_e, v_e))
                if strong_rail_strat:
                    w_fl = 24.0 if (u_e, v_e) in sig_edge_sensitive else 12.0
                else:
                    w_fl = 1.5 if (u_e, v_e) in sig_edge_sensitive else 1.0
                flow_ordered_pairs.append((u_e, v_e, 0.5, w_fl))
        # Direct stage-to-stage monotonic cascade between multi-pin non-edge ICs
        axis_len_flow = board.cols if flow_axis == "x" else board.rows
        for ia in range(len(oriented_ic_indices)):
            ua = oriented_ic_indices[ia]
            if ua not in flow_rank:
                continue
            for ib in range(ia + 1, len(oriented_ic_indices)):
                ub = oriented_ic_indices[ib]
                if ub not in flow_rank or _pair_is_isolated(ua, ub):
                    continue
                ra, rb = flow_rank[ua], flow_rank[ub]
                u_lo, u_hi, r_lo, r_hi = (ua, ub, ra, rb) if ra <= rb else (ub, ua, rb, ra)
                if (r_hi - r_lo) >= 0.15:
                    seen_flow_pairs.add((u_lo, u_hi))
                    k_between = sum(
                        1
                        for ni_b, r_b in flow_rank.items()
                        if ni_b != u_lo
                        and ni_b != u_hi
                        and ni_b not in edge_pref_by_idx
                        and (r_lo + 0.05) <= r_b <= (r_hi - 0.05)
                    )
                    if flow_axis == "x" and k_between >= 2 and axis_len_flow >= 22:
                        ic_sep = min(8.0, 6.0 + 0.5 * min(4, k_between))
                    else:
                        ic_sep = 5.5 if flow_axis == "x" else 4.5
                    ic_flow_w = 95.0 if strong_rail_strat else (8.0 if spacious_large else 35.0)
                    flow_ordered_pairs.append((u_lo, u_hi, ic_sep, ic_flow_w))
    ic_flow_targets: dict[int, float] = {}
    if (not dense_placement) and len(oriented_ic_indices) >= 2 and flow_rank and not isolation_rules:
        ax_lo_f = 3.0
        ax_hi_f = float(max(6, (board.cols if flow_axis == "x" else board.rows) - 4))
        ranked_ics = sorted(
            [ci_ft for ci_ft in oriented_ic_indices if ci_ft in flow_rank],
            key=lambda ci_ft: (flow_rank[ci_ft], ci_ft),
        )
        n_rics = len(ranked_ics)
        for pos_i, ci_ft in enumerate(ranked_ics):
            even_f = 0.28 + 0.50 * (pos_i / max(1, n_rics - 1)) if n_rics >= 2 else flow_rank[ci_ft]
            eff_f = 0.50 * flow_rank[ci_ft] + 0.50 * even_f
            ic_flow_targets[ci_ft] = ax_lo_f + eff_f * (ax_hi_f - ax_lo_f)
    flow_pairs_by_comp: dict[int, list[tuple[int, int, float, float]]] = {}
    for fp_item in flow_ordered_pairs:
        flow_pairs_by_comp.setdefault(fp_item[0], []).append(fp_item)
        flow_pairs_by_comp.setdefault(fp_item[1], []).append(fp_item)

    # Generic power/ground corridor side assignment (-1 = top/upper corridor, +1 = bottom/lower corridor)
    rail_side_by_net: dict[int, int] = {}
    if flow_axis == "x":
        # 1. Inspect top/bottom edge power connectors (lower pin index -> first/positive rail = upper corridor)
        pwr_set = set(power_net_indices)
        gnd_set = set(ground_net_indices)
        ordered_pwr_rails: list[int] = []
        for ep_i, ep_obj in edge_pref_by_idx.items():
            if ep_obj.preferred_edge not in ("top", "bottom"):
                continue
            ep_pins_sorted = sorted(
                metas[ep_i].logical_pins,
                key=lambda p: (0, int(p)) if p.isdigit() else (1, p),
            )
            ep_pwrs: list[int] = []
            for lp in ep_pins_sorted:
                ni = pin_net_idx.get((ep_i, lp), -1)
                if ni in pwr_set and ni not in ep_pwrs:
                    ep_pwrs.append(ni)
            if len(ep_pwrs) >= 2:
                ordered_pwr_rails = ep_pwrs if ep_obj.preferred_edge == "top" else list(reversed(ep_pwrs))
                break
        if len(ordered_pwr_rails) >= 2:
            rail_side_by_net[ordered_pwr_rails[0]] = -1
            rail_side_by_net[ordered_pwr_rails[-1]] = +1
        else:
            # Fallback: inspect DIP-IC classic rot=270 (notch-left) top-row vs bottom-row power split
            for ci in dip_ic_indices:
                rd270 = metas[ci].rot_data[0][3]
                ys270 = [dy for _, _, dy in rd270.rot_offsets]
                if not ys270 or min(ys270) == max(ys270):
                    continue
                ymin_d, ymax_d = min(ys270), max(ys270)
                top_p = [
                    pin_net_idx.get((ci, pp), -1)
                    for pp, _, dy in rd270.rot_offsets
                    if dy == ymin_d and pin_net_idx.get((ci, pp), -1) in pwr_set
                ]
                bot_p = [
                    pin_net_idx.get((ci, pp), -1)
                    for pp, _, dy in rd270.rot_offsets
                    if dy == ymax_d and pin_net_idx.get((ci, pp), -1) in pwr_set
                ]
                if top_p and bot_p and top_p[0] != bot_p[0]:
                    rail_side_by_net.setdefault(top_p[0], -1)
                    rail_side_by_net.setdefault(bot_p[0], +1)
        if not rail_side_by_net and power_net_indices:
            for ni in power_net_indices:
                rail_side_by_net[ni] = -1
            for ni in ground_net_indices:
                rail_side_by_net[ni] = +1
        elif len(power_net_indices) == 1 and ground_net_indices:
            rail_side_by_net.setdefault(power_net_indices[0], -1)
            for ni in ground_net_indices:
                rail_side_by_net.setdefault(ni, +1)

    # Generic per-DIP rotation penalty table (aligns pin rows with flow axis, power rails, and classic notch-left)
    dip_rot_pen: dict[int, list[float]] = {}
    for ci in (() if dense_placement else dip_ic_indices):
        m_dip = metas[ci]
        pens_r = [0.0, 0.0, 0.0, 0.0]
        if m_dip.rot_data and len(m_dip.rot_data[0]) == 4:
            pwr_set_d = set(power_net_indices)
            gnd_set_d = set(ground_net_indices)
            for r_idx in range(4):
                rd = m_dip.rot_data[0][r_idx]
                offs_map = {pp: (dx, dy) for pp, dx, dy in rd.rot_offsets}
                p1_xy = offs_map.get("1")
                p2_xy = offs_map.get("2")
                if p1_xy is None or p2_xy is None:
                    continue
                rows_horiz = (p1_xy[1] == p2_xy[1])
                notch_local = m_dip.fp.polarity_marker.local_side if m_dip.fp.polarity_marker else None
                notch_rot = gk.rotate_side(notch_local, rd.rot) if notch_local else None
                pen = 0.0
                if flow_axis == "x":
                    axis_pen = 120.0 if strong_rail_strat else 3.0
                    pol_pen = 95.0 if strong_rail_strat else 2.0
                    notch_pen = 26.0 if strong_rail_strat else 1.0
                    if not rows_horiz:
                        pen += axis_pen
                    else:
                        ys_r = [dy for _, _, dy in rd.rot_offsets]
                        ymin_r, ymax_r = min(ys_r), max(ys_r)
                        top_nets = {pin_net_idx.get((ci, pp), -1) for pp, _, dy in rd.rot_offsets if dy == ymin_r}
                        bot_nets = {pin_net_idx.get((ci, pp), -1) for pp, _, dy in rd.rot_offsets if dy == ymax_r}
                        top_upper = any(rail_side_by_net.get(ni) == -1 for ni in top_nets if ni >= 0)
                        bot_upper = any(rail_side_by_net.get(ni) == -1 for ni in bot_nets if ni >= 0)
                        top_lower = any(rail_side_by_net.get(ni) == +1 for ni in top_nets if ni >= 0)
                        bot_lower = any(rail_side_by_net.get(ni) == +1 for ni in bot_nets if ni >= 0)
                        top_is_pwr = bool(top_nets & pwr_set_d)
                        bot_is_pwr = bool(bot_nets & pwr_set_d)
                        top_is_gnd = bool(top_nets & gnd_set_d)
                        bot_is_gnd = bool(bot_nets & gnd_set_d)
                        if bot_upper and not top_upper:
                            pen += pol_pen
                        if top_lower and not bot_lower:
                            pen += pol_pen
                        if (not multi_rail_power) and top_is_gnd and not top_is_pwr and bot_is_pwr and not bot_is_gnd:
                            pen += pol_pen
                        if notch_rot is not None and notch_rot != "west":
                            pen += notch_pen
                else:
                    if not spacious_large:
                        if rows_horiz:
                            pen += 25.0 if strong_rail_strat else 10.0
                        elif notch_rot is not None and notch_rot != "north":
                            pen += 8.0
                pens_r[r_idx] = pen
        dip_rot_pen[ci] = pens_r

    # Generic IC orientation consistency pairs (same-category DIPs or same-footprint oriented >=6-pin ICs)
    ic_orient_pairs: list[tuple[int, int]] = []
    if not dense_placement:
        for ia in range(len(oriented_ic_indices)):
            ua = oriented_ic_indices[ia]
            for ib in range(ia + 1, len(oriented_ic_indices)):
                ub = oriented_ic_indices[ib]
                same_dip = metas[ua].fp.category == "dip" and metas[ub].fp.category == "dip"
                same_fp = metas[ua].fp.footprint_id == metas[ub].fp.footprint_id
                if same_dip or same_fp:
                    ic_orient_pairs.append((ua, ub))
    ic_orient_peers: dict[int, list[int]] = {}
    for ua, ub in ic_orient_pairs:
        ic_orient_peers.setdefault(ua, []).append(ub)
        ic_orient_peers.setdefault(ub, []).append(ua)

    # Generic multi-IC spine center alignment pairs (non-isolated >=6-pin non-edge ICs)
    ic_align_pairs: list[tuple[int, int]] = []
    if not dense_placement:
        for ia in range(len(oriented_ic_indices)):
            ua = oriented_ic_indices[ia]
            for ib in range(ia + 1, len(oriented_ic_indices)):
                ub = oriented_ic_indices[ib]
                if not _pair_is_isolated(ua, ub):
                    ic_align_pairs.append((ua, ub))
    ic_align_peers: dict[int, list[int]] = {}
    for ua, ub in ic_align_pairs:
        ic_align_peers.setdefault(ua, []).append(ub)
        ic_align_peers.setdefault(ub, []).append(ua)

    # Generic 2-pin passive classification: pure power/ground bulk filter, decoupling cap, shunt, or series signal
    passive_kind: dict[int, str] = {}
    passive_rail_side: dict[int, int] = {}
    passive_pg_pin: dict[int, str] = {}
    decoupling_target: dict[int, tuple[int, list[str]]] = {}
    if (not dense_placement) and (strong_rail_strat or (flow_axis == "x" and dip_ic_indices)):
        for m_p in metas:
            if m_p.is_locked or m_p.idx in edge_pref_by_idx or len(m_p.part.pins) != 2:
                continue
            if m_p.fp.category not in ("axial", "radial"):
                continue
            lp0, lp1 = m_p.logical_pins[0], m_p.logical_pins[1]
            n0 = pin_net_idx.get((m_p.idx, lp0), -1)
            n1 = pin_net_idx.get((m_p.idx, lp1), -1)
            c0 = netlist.nets[n0].net_class if n0 >= 0 else None
            c1 = netlist.nets[n1].net_class if n1 >= 0 else None
            pg0 = c0 in ("power", "ground")
            pg1 = c1 in ("power", "ground")
            if pg0 and pg1:
                is_dec = (m_p.idx in prox_by_src) or (m_p.comp.role_hint == "decoupling_cap")
                passive_kind[m_p.idx] = "decoupling" if is_dec else "bulk_pg"
                # Pick power rail side over ground if available
                rs = 0
                pg_lp = lp0
                if c0 == "power" and n0 in rail_side_by_net:
                    rs = rail_side_by_net[n0]
                    pg_lp = lp0
                elif c1 == "power" and n1 in rail_side_by_net:
                    rs = rail_side_by_net[n1]
                    pg_lp = lp1
                elif n0 in rail_side_by_net:
                    rs = rail_side_by_net[n0]
                    pg_lp = lp0
                elif n1 in rail_side_by_net:
                    rs = rail_side_by_net[n1]
                    pg_lp = lp1
                if rs != 0:
                    passive_rail_side[m_p.idx] = rs
                    passive_pg_pin[m_p.idx] = pg_lp
                if is_dec and m_p.idx in prox_by_src:
                    pr0 = prox_by_src[m_p.idx][0]
                    decoupling_target[m_p.idx] = (pr0[1], list(pr0[2]))
            elif pg0 != pg1:
                if strong_rail_strat:
                    passive_kind[m_p.idx] = "shunt_pg"
                    pg_lp = lp0 if pg0 else lp1
                    pg_n = n0 if pg0 else n1
                    passive_pg_pin[m_p.idx] = pg_lp
                    if pg_n in rail_side_by_net:
                        passive_rail_side[m_p.idx] = rail_side_by_net[pg_n]
            elif n0 >= 0 and n1 >= 0 and strong_rail_strat:
                passive_kind[m_p.idx] = "series_sig"
    decoupling_guard_targets: list[tuple[int, tuple[str, ...]]] = []
    if decoupling_target:
        seen_dg: set[tuple[int, tuple[str, ...]]] = set()
        for tgt_ic_i, tgt_pins_d in decoupling_target.values():
            key_dg = (tgt_ic_i, tuple(tgt_pins_d))
            if key_dg not in seen_dg:
                seen_dg.add(key_dg)
                decoupling_guard_targets.append(key_dg)
    pwr_net_set_g = set(power_net_indices)
    power_edge_by_side: dict[int, list[int]] = {-1: [], 1: []}
    for ep_i, ep_obj in edge_pref_by_idx.items():
        if any(ni in pwr_net_set_g for ni in comp_nets[ep_i]):
            if ep_obj.preferred_edge == "top":
                power_edge_by_side[-1].append(ep_i)
            elif ep_obj.preferred_edge == "bottom":
                power_edge_by_side[1].append(ep_i)
    ic_align_w_eff = 75.0 if (not spacious_large and strong_rail_strat) else (0.0 if spacious_large else 14.0)
    need_sa_centers = bool(
        (ic_align_pairs and ic_align_w_eff > 0.0)
        or flow_ordered_pairs
        or ic_flow_targets
        or passive_kind
    )

    slots: list[_PlacedSlot | None] = [None] * len(metas)
    for ref, (m, slot) in locked_slots_by_refdes.items():
        slots[m.idx] = slot
        for lpin, xy in slot.pin_coords.items():
            pin_comp_grid[xy[1], xy[0]] = m.idx
            n_idx = pin_net_idx.get((m.idx, lpin), -1)
            if n_idx >= 0:
                pin_net_grid[xy[1], xy[0]] = n_idx

    placed_corner_esc: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for _ref, (m, slot) in locked_slots_by_refdes.items():
        if len(slot.pin_coords) >= 3:
            for cell, lpin_c in _slot_corner_escape_cells(slot.pin_coords, board.cols, board.rows):
                c_net = pin_net_idx.get((m.idx, lpin_c), -1)
                placed_corner_esc.setdefault(cell, []).append((m.idx, c_net))

    channel_weight = 1.5 if strategy_profile == "easy_solder" else (0.4 if strategy_profile == "compact" else 1.0)
    adj_weight = 220.0 if strategy_profile == "easy_solder" else 140.0
    solder_access_weight = 320.0
    max_zone_pad_r = max(
        (
            z.min_clear_radius_mm + 0.2
            for m in metas
            for v in m.variants
            for z in v.solder_access_zones
        ),
        default=0.0,
    )
    is_multipin = [len(m.part.pins) >= 3 for m in metas]
    routable_net_idx_set = {n_idx for n_idx, _, _, _, _ in routable_nets}
    bare_only_multi_net_set = {
        n_idx
        for n_idx, nid, _, _, members in routable_nets
        if len(members) >= 3
        and nid in net_rule_by_id
        and net_rule_by_id[nid].forbid_top_jumper
        and net_rule_by_id[nid].forbid_bottom_ok_wire
    }
    rep_mult = [1.0 + 0.35 * repulsion.get(m.comp.refdes, 0.0) for m in metas]
    multipin3_set = {m.idx for m in metas if len(m.part.pins) >= 4 and len(comp_nets[m.idx]) > 0}
    multipin3_list = sorted(multipin3_set)
    large_board = (board.cols * board.rows) > 600
    ic_diag_weight = (16.0 if spacious_large else 9.0) if strategy_profile == "easy_solder" else (10.0 if spacious_large else 4.5)
    passive_diag_weight = (3.0 if spacious_large else 1.0) if strategy_profile == "easy_solder" else (1.5 if spacious_large else 0.4)
    ic_ortho2_weight = (18.0 if spacious_large else 4.5) if strategy_profile == "easy_solder" else (10.0 if spacious_large else 1.5)
    passive_ortho2_weight = (2.0 if spacious_large else 0.0) if strategy_profile == "easy_solder" else (1.0 if spacious_large else 0.0)
    mp_min_cheb = 6 if spacious_large else (5 if (strong_rail_strat and len(dip_ic_indices) >= 2 and board.cols >= 22) else 3)
    mp_cheb_pen = 65.0 if spacious_large else (150.0 if strong_rail_strat else 45.0)
    breathing_pad_mm = 2.6 if spacious_large else 0.0
    breathing_weight = 4.5 if spacious_large else 0.0
    _diag_offsets = ((1, 1), (1, -1), (-1, 1), (-1, -1))
    _ortho2_offsets = ((2, 0), (-2, 0), (0, 2), (0, -2))

    # 2. Initial Placement (warm-start if provided, else fast vectorized greedy)
    if initial_placements:
        pl_map = {pl.refdes: pl for pl in initial_placements}
        valid_warm = True
        for m in metas:
            if m.is_locked:
                continue
            pl = pl_map.get(m.comp.refdes)
            if pl is None:
                valid_warm = False
                break
            v_idx = next((i for i, v in enumerate(m.variants) if v.variant_id == pl.variant_id), 0)
            r_idx = next((i for i, rd in enumerate(m.rot_data[v_idx]) if rd.rot == pl.rotation), 0)
            norm_pl_swap = normalize_pin_swap_map(pl.pin_swap_map)
            s_idx = next(
                (i for i, sm in enumerate(m.swaps_per_var[v_idx]) if sm == norm_pl_swap),
                None,
            )
            if s_idx is None:
                eff_nets = _build_effective_pin_nets(
                    m.part, pin_nets_by_ref.get(m.comp.refdes, {})
                )
                target_sig = _pin_swap_net_signature(eff_nets, norm_pl_swap)
                s_idx = next(
                    (
                        i
                        for i, sm in enumerate(m.swaps_per_var[v_idx])
                        if _pin_swap_net_signature(eff_nets, sm) == target_sig
                    ),
                    0,
                )
            rdata = m.rot_data[v_idx][r_idx]
            chk = _check_slot_geometry(
                pl.origin.x,
                pl.origin.y,
                rdata,
                hole_occ_grid,
                forbidden_grid,
                placed_body_arr,
                placed_keepout_arr,
                board,
                x_axes_mm,
                y_axes_mm,
            )
            if chk is None:
                valid_warm = False
                break
            phys_pts_xy, body_tuples, court_tuple, keepout_tuple = chk
            swap_map = m.swaps_per_var[v_idx][s_idx]
            pin_coords = _resolve_pin_coords(m.logical_pins, phys_pts_xy, swap_map)
            slot = _PlacedSlot(
                comp_idx=m.idx,
                var_idx=v_idx,
                rot_idx=r_idx,
                ox=pl.origin.x,
                oy=pl.origin.y,
                swap_idx=s_idx,
                phys_pts_xy=phys_pts_xy,
                pin_coords=pin_coords,
                body_tuples=body_tuples,
                court_tuple=court_tuple,
                keepout_tuple=keepout_tuple,
                solder_zones_mm=_translate_solder_zones_mm(
                    pl.origin.x, pl.origin.y, rdata, board, x_axes_mm, y_axes_mm
                ),
            )
            slots[m.idx] = slot
            for xy in phys_pts_xy.values():
                hole_occ_grid[xy[1], xy[0]] = m.idx
            for lpin, xy in pin_coords.items():
                pin_comp_grid[xy[1], xy[0]] = m.idx
                n_idx = pin_net_idx.get((m.idx, lpin), -1)
                if n_idx >= 0:
                    pin_net_grid[xy[1], xy[0]] = n_idx
            placed_body_rects_flat.extend(body_tuples)
            placed_body_arr = gk.rect_tuples_to_array(placed_body_rects_flat)
            if keepout_tuple is not None:
                placed_keepout_rects_flat.append(keepout_tuple)
                placed_keepout_arr = gk.rect_tuples_to_array(placed_keepout_rects_flat)

        if not valid_warm:
            # Reset non-locked and fall back to fresh greedy init
            hole_occ_grid.fill(-1)
            pin_net_grid.fill(-1)
            pin_comp_grid.fill(-1)
            placed_body_rects_flat.clear()
            placed_keepout_rects_flat.clear()
            for m in metas:
                if not m.is_locked:
                    slots[m.idx] = None
                else:
                    sl = slots[m.idx]
                    assert sl is not None
                    for xy in sl.phys_pts_xy.values():
                        hole_occ_grid[xy[1], xy[0]] = m.idx
                    for lpin, xy in sl.pin_coords.items():
                        pin_comp_grid[xy[1], xy[0]] = m.idx
                        n_idx = pin_net_idx.get((m.idx, lpin), -1)
                        if n_idx >= 0:
                            pin_net_grid[xy[1], xy[0]] = n_idx
                    placed_body_rects_flat.extend(sl.body_tuples)
                    if sl.keepout_tuple is not None:
                        placed_keepout_rects_flat.append(sl.keepout_tuple)
            placed_body_arr = gk.rect_tuples_to_array(placed_body_rects_flat)
            placed_keepout_arr = gk.rect_tuples_to_array(placed_keepout_rects_flat)

    if any(sl is None for sl in slots):
        # Compute force-directed global target coordinates via nx.spring_layout
        spring_targets: dict[int, tuple[float, float]] = {}
        g_spring = nx.Graph()
        active_nodes = [
            m.idx
            for m in metas
            if comp_nets[m.idx] or m.idx in edge_pref_by_idx or m.idx in group_by_comp
        ]
        if len(active_nodes) >= 2:
            for ni in active_nodes:
                g_spring.add_node(ni)
            for n_idx, _, _, _, members in routable_nets:
                net_obj = netlist.nets[n_idx]
                cids = list({m_idx for m_idx, _ in members})
                if net_obj.net_class in ("analog_sensitive", "high_freq") and len(members) <= 4:
                    ew = 8.0
                elif net_obj.net_class in ("digital", "signal") and len(members) <= 4:
                    ew = 3.5
                elif len(cids) >= 5:
                    ew = 0.12 / max(1, len(cids) - 1)
                else:
                    ew = 0.4
                for ia in range(len(cids)):
                    for ib in range(ia + 1, len(cids)):
                        u, v = cids[ia], cids[ib]
                        if g_spring.has_edge(u, v):
                            g_spring[u][v]["weight"] += ew
                        else:
                            g_spring.add_edge(u, v, weight=ew)
            # Add 2-hop signal chain edges through 2-pin passives
            for mid_m in metas:
                if len(mid_m.part.pins) != 2 or mid_m.idx not in g_spring:
                    continue
                sig_nbs: set[int] = set()
                for n_idx in comp_nets[mid_m.idx]:
                    if netlist.nets[n_idx].net_class in ("power", "ground"):
                        continue
                    for m2, _ in net_members_by_idx[n_idx]:
                        if m2 != mid_m.idx and (len(metas[m2].part.pins) >= 3 or m2 in edge_pref_by_idx):
                            sig_nbs.add(m2)
                nb_list = list(sig_nbs)
                for ia in range(len(nb_list)):
                    for ib in range(ia + 1, len(nb_list)):
                        u, v = nb_list[ia], nb_list[ib]
                        if u in g_spring and v in g_spring:
                            w_prev = g_spring[u][v]["weight"] if g_spring.has_edge(u, v) else 0.0
                            g_spring.add_edge(u, v, weight=w_prev + 4.0)
            for src_idx, tgt_idx, _, _, _ in prox_rules:
                if src_idx in g_spring and tgt_idx in g_spring:
                    w_prev = g_spring[src_idx][tgt_idx]["weight"] if g_spring.has_edge(src_idx, tgt_idx) else 0.0
                    g_spring.add_edge(src_idx, tgt_idx, weight=w_prev + 8.0)
            for _, g_members in func_groups.values():
                for ia in range(len(g_members)):
                    for ib in range(ia + 1, len(g_members)):
                        u, v = g_members[ia], g_members[ib]
                        if u in g_spring and v in g_spring:
                            w_prev = g_spring[u][v]["weight"] if g_spring.has_edge(u, v) else 0.0
                            g_spring.add_edge(u, v, weight=w_prev + 1.5)
            # Soft virtual bridge across single_pad_bridge tied net domains so spring_layout stays cohesive,
            # while strictly respecting isolation_rules (never pull isolated functional groups together).
            for tnets, _ in single_pad_anchors:
                dom_reps: list[list[int]] = []
                for nid_t in sorted(tnets):
                    ni_t = net_idx_by_id.get(nid_t)
                    if ni_t is not None:
                        reps_t = [
                            m_i
                            for m_i, _ in net_members_by_idx.get(ni_t, [])
                            if m_i in g_spring and len(metas[m_i].part.pins) >= 4
                        ]
                        if reps_t:
                            dom_reps.append(list(dict.fromkeys(reps_t))[:3])
                for ia in range(len(dom_reps)):
                    for ib in range(ia + 1, len(dom_reps)):
                        for u in dom_reps[ia]:
                            for v in dom_reps[ib]:
                                if u != v and not any(
                                    (u in ga and v in gb) or (u in gb and v in ga)
                                    for ga, gb, _ in isolation_rules
                                ):
                                    w_prev = g_spring[u][v]["weight"] if g_spring.has_edge(u, v) else 0.0
                                    g_spring.add_edge(u, v, weight=w_prev + 0.6)
            # Multi-hop signal-graph balance between edge connectors and non-edge >=6-pin ICs
            for ep_idx in edge_pref_by_idx:
                if ep_idx not in sig_g_only:
                    continue
                for ic_m in metas:
                    if ic_m.idx in edge_pref_by_idx or len(ic_m.part.pins) < 6 or ic_m.idx not in sig_g_only:
                        continue
                    try:
                        d_hop = nx.shortest_path_length(sig_g_only, ep_idx, ic_m.idx)
                    except nx.NetworkXNoPath:
                        d_hop = 0
                    if d_hop in (2, 3) and ep_idx in g_spring and ic_m.idx in g_spring:
                        w_prev = g_spring[ep_idx][ic_m.idx]["weight"] if g_spring.has_edge(ep_idx, ic_m.idx) else 0.0
                        g_spring.add_edge(ep_idx, ic_m.idx, weight=w_prev + 5.0 / d_hop)

            # Multi-hop signal-graph edges between >=4-pin anchors for clean chain ordering
            anchor_sig_nodes = [m.idx for m in metas if len(m.part.pins) >= 4 and m.idx in sig_g_only]
            for ia in range(len(anchor_sig_nodes)):
                ua = anchor_sig_nodes[ia]
                for ib in range(ia + 1, len(anchor_sig_nodes)):
                    ub = anchor_sig_nodes[ib]
                    try:
                        d_hop = nx.shortest_path_length(sig_g_only, ua, ub)
                    except nx.NetworkXNoPath:
                        d_hop = 0
                    if d_hop in (2, 3) and ua in g_spring and ub in g_spring:
                        w_prev = g_spring[ua][ub]["weight"] if g_spring.has_edge(ua, ub) else 0.0
                        g_spring.add_edge(ua, ub, weight=w_prev + 4.0 / d_hop)

            iso_dist_a: dict[int, int] = {}
            iso_dist_b: dict[int, int] = {}
            if isolation_rules:
                def _bfs_hops(starts: list[int]) -> dict[int, int]:
                    dmap: dict[int, int] = {s: 0 for s in starts}
                    q_b = list(starts)
                    for u_b in q_b:
                        du = dmap[u_b]
                        for v_b in sig_g_only.neighbors(u_b):
                            if v_b not in dmap:
                                dmap[v_b] = du + 1
                                q_b.append(v_b)
                    return dmap
                ga_s = [ni for ni in isolation_rules[0][0] if ni in sig_g_only]
                gb_s = [ni for ni in isolation_rules[0][1] if ni in sig_g_only]
                if ga_s:
                    iso_dist_a = _bfs_hops(ga_s)
                if gb_s:
                    iso_dist_b = _bfs_hops(gb_s)

            pos_init: dict[int, tuple[float, float]] = {}
            fixed_nodes: list[int] = []
            edge_pos_map = {
                "left": (-1.0, 0.0),
                "right": (1.0, 0.0),
                "top": (-0.35 if (has_left_ep and not has_right_ep) else (0.35 if (has_right_ep and not has_left_ep) else 0.0), -1.0),
                "bottom": (-0.35 if (has_left_ep and not has_right_ep) else (0.35 if (has_right_ep and not has_left_ep) else 0.0), 1.0),
            }
            tall_iso_split = (
                spacious_large
                and bool(isolation_rules)
                and board.rows > board.cols * 1.15
                and not has_top_ep
                and not has_bot_ep
            )
            for idx_n, ni in enumerate(active_nodes):
                ep = edge_pref_by_idx.get(ni)
                if ep is not None and ep.preferred_edge != "any":
                    pos_init[ni] = edge_pos_map[ep.preferred_edge]
                    fixed_nodes.append(ni)
                elif isolation_rules:
                    da_i = iso_dist_a.get(ni, 99)
                    db_i = iso_dist_b.get(ni, 99)
                    x_j = (((idx_n % 7) - 3.0) / 3.0) * 0.65
                    if tall_iso_split:
                        if ni in isolation_rules[0][0] or (da_i < db_i):
                            pos_init[ni] = (x_j, -0.25 - 0.20 * min(5, db_i))
                        elif ni in isolation_rules[0][1] or (db_i < da_i):
                            pos_init[ni] = (x_j, 0.25 + 0.20 * min(5, da_i))
                        else:
                            pos_init[ni] = (x_j, 0.0)
                    else:
                        if ni in isolation_rules[0][0] or (da_i < db_i):
                            pos_init[ni] = (-0.25 - 0.25 * min(6, db_i), 0.0)
                        elif ni in isolation_rules[0][1] or (db_i < da_i):
                            pos_init[ni] = (0.25 + 0.25 * min(6, da_i), 0.0)
                        else:
                            pos_init[ni] = (0.0, 0.0)
                elif strong_rail_strat and ni in flow_rank:
                    r_val = 2.0 * flow_rank[ni] - 1.0
                    pos_init[ni] = (r_val, 0.0) if flow_axis == "x" else (0.0, r_val)
                else:
                    pos_init[ni] = (0.0, 0.0)

            fixed_arg = fixed_nodes if len(fixed_nodes) >= 2 else None
            pos = nx.spring_layout(
                g_spring, pos=pos_init, fixed=fixed_arg, weight="weight", iterations=45 if isolation_rules else 60, seed=seed
            )
            if isolation_rules:
                ga = [ni for ni in isolation_rules[0][0] if ni in pos]
                gb = [ni for ni in isolation_rules[0][1] if ni in pos]
                if ga and gb:
                    if tall_iso_split:
                        mean_a = sum(pos[ni][1] for ni in ga) / len(ga)
                        mean_b = sum(pos[ni][1] for ni in gb) / len(gb)
                        if mean_a > mean_b:
                            pos = {ni: (float(xy[0]), -float(xy[1])) for ni, xy in pos.items()}
                    else:
                        mean_a = sum(pos[ni][0] for ni in ga) / len(ga)
                        mean_b = sum(pos[ni][0] for ni in gb) / len(gb)
                        if mean_a > mean_b:
                            pos = {ni: (-float(xy[0]), float(xy[1])) for ni, xy in pos.items()}

            xs_raw = [float(xy[0]) for xy in pos.values()]
            ys_raw = [float(xy[1]) for xy in pos.values()]
            x_min_r, x_max_r = min(xs_raw), max(xs_raw)
            y_min_r, y_max_r = min(ys_raw), max(ys_raw)
            x_span = max(1e-6, x_max_r - x_min_r)
            y_span = max(1e-6, y_max_r - y_min_r)

            has_lr = any(ep.preferred_edge in ("left", "right") for ep in edge_pref_by_idx.values())
            has_top = any(ep.preferred_edge == "top" for ep in edge_pref_by_idx.values())
            has_bot = any(ep.preferred_edge == "bottom" for ep in edge_pref_by_idx.values())

            est_area = est_area_grids
            target_side = max(10.0, math.sqrt(est_area * (3.8 if spacious_large else 2.4)))
            cx_pref = board.cols / 2.0
            cy_pref = board.rows / 2.0

            if has_lr:
                if oversized_small and has_left_ep and has_right_ep:
                    bw_os = float(min(board.cols - 5, max(10.0, target_side * 1.15)))
                    bx0, bx1 = 2.0, min(float(max(3, board.cols - 3)), 2.0 + bw_os)
                else:
                    bx0, bx1 = 2.0, float(max(3, board.cols - 3))
            elif spacious_large:
                bw = float(min(board.cols - 6, max(target_side * 1.15, board.cols * 0.72)))
                bx0 = max(3.0, min(float(board.cols - 4) - bw, cx_pref - bw / 2.0))
                bx1 = min(float(board.cols - 4), bx0 + bw)
            else:
                bw = float(min(board.cols - 4, target_side * 1.15))
                bx0 = max(2.0, min(float(board.cols - 3) - bw, cx_pref - bw / 2.0))
                bx1 = min(float(board.cols - 3), bx0 + bw)

            if has_top and has_bot:
                if oversized_small:
                    bh_os = float(min(board.rows - 5, max(10.0, target_side * 1.15)))
                    by0, by1 = 2.0, min(float(max(3, board.rows - 3)), 2.0 + bh_os)
                else:
                    by0, by1 = 2.0, float(max(3, board.rows - 3))
            elif has_top:
                by0 = 2.0
                if multi_ic_horiz_band:
                    by1 = float(min(board.rows - 5, max(16.0, board.rows * 0.60)))
                elif len(metas) <= 18 and has_lr:
                    by1 = float(min(board.rows - 4, 7.5))
                else:
                    by1 = float(min(board.rows - 4, max(9.0, target_side * 0.90)))
            elif has_bot:
                bh = float(min(board.rows - 4, max(12.0, target_side * 1.15)))
                by1 = float(board.rows - 3)
                by0 = max(2.0, by1 - bh)
            elif spacious_large:
                bh = float(min(board.rows - 8, max(target_side * 1.30, board.rows * 0.72)))
                by0 = max(4.0, min(float(board.rows - 5) - bh, cy_pref - bh / 2.0))
                by1 = min(float(board.rows - 5), by0 + bh)
            else:
                bh = float(min(board.rows - 4, target_side * 1.15))
                by0 = max(2.0, min(float(board.rows - 3) - bh, cy_pref - bh / 2.0))
                if large_board:
                    by0 = max(6.0, by0)
                by1 = min(float(board.rows - 3), by0 + bh)

            for ni, xy in pos.items():
                tx = bx0 + ((float(xy[0]) - x_min_r) / x_span) * (bx1 - bx0)
                ty = by0 + ((float(xy[1]) - y_min_r) / y_span) * (by1 - by0)
                if strong_rail_strat and ni in flow_rank and ni not in edge_pref_by_idx and not isolation_rules:
                    if flow_axis == "x":
                        if ni in ic_flow_targets:
                            tx_flow = ic_flow_targets[ni]
                            fl_blend = 0.90
                        else:
                            bx0_fl = 3.0
                            bx1_fl = float(max(6, board.cols - 4))
                            tx_flow = bx0_fl + flow_rank[ni] * (bx1_fl - bx0_fl)
                            fl_blend = 0.65
                        tx = (1.0 - fl_blend) * tx + fl_blend * tx_flow
                        if multi_ic_horiz_band and ni in oriented_ic_indices:
                            ty = edge_cy
                    elif not (in_port_set & large_mod_set):
                        ty_flow = by0 + flow_rank[ni] * (by1 - by0)
                        fl_blend = 0.80 if ni in oriented_ic_indices else 0.55
                        ty = (1.0 - fl_blend) * ty + fl_blend * ty_flow
                spring_targets[ni] = (tx, ty)

        # Dynamic connectivity-aware ordering
        unplaced = {m.idx for m in metas if slots[m.idx] is None}
        placed_set = {m.idx for m in metas if slots[m.idx] is not None}
        solder_halo: _GreedySolderHalo | None = (
            _GreedySolderHalo(board, x_axes_mm, y_axes_mm, metas, max_zone_pad_r, solder_access_weight)
            if max_zone_pad_r > 0.0
            else None
        )
        if solder_halo is not None:
            for pi_init in placed_set:
                sl_init = slots[pi_init]
                if sl_init is not None:
                    solder_halo.stamp(
                        pi_init, sl_init, metas[pi_init].rot_data[sl_init.var_idx][sl_init.rot_idx]
                    )
        placed_courtyard_tuples: list[tuple[float, float, float, float]] = [
            slots[i].court_tuple for i in placed_set if slots[i] is not None
        ]
        placed_courtyard_arr = gk.rect_tuples_to_array(placed_courtyard_tuples)

        sig_neighbors: dict[int, set[int]] = {m.idx: set() for m in metas}
        for mi, links in comp_pin_links.items():
            for ob_idx, _, _ in links:
                sig_neighbors[mi].add(ob_idx)
        for src_i, tgt_i, _, _, _ in prox_rules:
            sig_neighbors[src_i].add(tgt_i)
            sig_neighbors[tgt_i].add(src_i)
        has_sensitive = {
            m.idx: (
                m.idx in prox_by_src
                or any(
                    netlist.nets[ni].net_class in ("analog_sensitive", "high_freq")
                    for ni in comp_nets[m.idx]
                )
            )
            for m in metas
        }

        pin_net_list_g = pin_net_grid.tolist()
        hole_occ_list_g = hole_occ_grid.tolist()

        while unplaced:
            def _pick_key(mi: int) -> tuple[int, int, int, int, int, int, int, int, float]:
                m = metas[mi]
                has_routable = 0 if len(comp_nets[mi]) > 0 else 1
                is_module = 0 if m.fp.category == "module" else 1
                is_anchor = 0 if (m.fp.category == "module" or len(m.part.pins) >= 8 or mi in edge_pref_by_idx) else 1
                is_edge = 0 if mi in edge_pref_by_idx else 1
                is_prox_ready = 0 if (mi in prox_by_src and any(pr[1] in placed_set for pr in prox_by_src[mi])) else 1
                sig_conn = -sum(1 for nb in sig_neighbors[mi] if nb in placed_set)
                prio_sig = 0 if (has_sensitive[mi] and sig_conn < 0) else (1 if sig_conn < 0 else 2)
                deg = -len(comp_nets[mi])
                jit = rng.random() * order_jitter
                return (has_routable, is_module, is_anchor, is_edge, is_prox_ready, prio_sig, sig_conn, deg, jit)

            comp_idx = min(unplaced, key=_pick_key)
            unplaced.remove(comp_idx)
            meta = metas[comp_idx]
            rep_factor = 1.0 + repulsion.get(meta.comp.refdes, 0.0)

            best_score = float("inf")
            best_slot: _PlacedSlot | None = None

            wx_c, wy_c, wt_c = 0.0, 0.0, 0.0
            for ob_idx, ob_lpin, lw in comp_pin_links[comp_idx]:
                ob_sl = slots[ob_idx]
                if ob_sl is not None:
                    oxy = ob_sl.pin_coords.get(ob_lpin)
                    if oxy is not None:
                        wx_c += lw * oxy[0]
                        wy_c += lw * oxy[1]
                        wt_c += lw
            for _, tgt_idx, tgt_pins, _, prio in prox_by_src.get(comp_idx, []):
                tgt_sl = slots[tgt_idx]
                if tgt_sl is not None:
                    tpts = (
                        [tgt_sl.pin_coords[p] for p in tgt_pins if p in tgt_sl.pin_coords]
                        if tgt_pins
                        else list(tgt_sl.pin_coords.values())
                    )
                    for tx_, ty_ in tpts:
                        pw_ = 4.0 * prio
                        wx_c += pw_ * tx_
                        wy_c += pw_ * ty_
                        wt_c += pw_
            placed_pin_centroid = (wx_c / wt_c, wy_c / wt_c) if wt_c > 0.0 else None

            is_floating_comp = (len(comp_nets[comp_idx]) == 0 and comp_idx not in edge_pref_by_idx)
            active_bbox: tuple[int, int, int, int] | None = None
            if is_floating_comp:
                act_pts = [
                    xy
                    for pi in placed_set
                    if len(comp_nets[pi]) > 0 and slots[pi] is not None
                    for xy in slots[pi].pin_coords.values()  # type: ignore[union-attr]
                ]
                if act_pts:
                    active_bbox = (
                        min(p[0] for p in act_pts),
                        min(p[1] for p in act_pts),
                        max(p[0] for p in act_pts),
                        max(p[1] for p in act_pts),
                    )

            cur_bare_sibs = bare_header_siblings_by_idx.get(comp_idx)

            def _eval_origin(
                v_idx: int, r_idx: int, ox: int, oy: int, rdata: _RotData
            ) -> tuple[float, _PlacedSlot] | None:
                chk = _check_slot_geometry(
                    ox,
                    oy,
                    rdata,
                    hole_occ_grid,
                    forbidden_grid,
                    placed_body_arr,
                    placed_keepout_arr,
                    board,
                    x_axes_mm,
                    y_axes_mm,
                )
                if chk is None:
                    return None
                phys_pts_xy, body_tuples, court_tuple, keepout_tuple = chk
                court_hits = gk.count_rect_overlaps_array(court_tuple, placed_courtyard_arr)
                base_cost = channel_weight * rep_factor * (18.0 if spacious_large else 12.0) * court_hits
                if solder_halo is not None:
                    base_cost += solder_halo.eval_penalty(
                        comp_idx, v_idx, r_idx, ox, oy, rdata, body_tuples, slots
                    )
                if spacious_large and breathing_pad_mm > 0.0 and placed_courtyard_arr.size:
                    exp_court = (
                        court_tuple[0] - breathing_pad_mm,
                        court_tuple[1] - breathing_pad_mm,
                        court_tuple[2] + breathing_pad_mm,
                        court_tuple[3] + breathing_pad_mm,
                    )
                    breath_hits = gk.count_rect_overlaps_array(exp_court, placed_courtyard_arr)
                    if breath_hits > court_hits:
                        base_cost += breathing_weight * (breath_hits - court_hits)
                ep = edge_pref_by_idx.get(comp_idx)
                if ep is None and board.cols >= 14 and board.rows >= 14:
                    pxs = [pt[0] for pt in phys_pts_xy.values()]
                    pys = [pt[1] for pt in phys_pts_xy.values()]
                    if pxs:
                        is_ic_m = strong_rail_strat and len(meta.part.pins) >= 6
                        if min(pxs) < 2 or min(pys) < (3 if is_ic_m else 2) or max(pxs) > board.cols - 3 or max(pys) > board.rows - 3:
                            base_cost += 160.0 if is_ic_m else 35.0
                        if len(comp_nets[comp_idx]) > 0 and (
                            min(pxs) == 0 or min(pys) == 0 or max(pxs) == board.cols - 1 or max(pys) == board.rows - 1
                        ):
                            base_cost += 360.0 if is_ic_m else 80.0
                        if multi_ic_horiz_band and is_ic_m and min(pys) < 6:
                            base_cost += 22.0 * (6 - min(pys))
                if is_floating_comp and active_bbox is not None:
                    ax0, ay0, ax1, ay1 = active_bbox
                    for px, py in phys_pts_xy.values():
                        if ax0 - 1 <= px <= ax1 + 1 and ay0 - 1 <= py <= ay1 + 1:
                            base_cost += 12.0
                        dx_b = max(0, ax0 - px, px - ax1)
                        dy_b = max(0, ay0 - py, py - ay1)
                        base_cost += 1.2 * (dx_b + dy_b)
                if meta.variants[v_idx].variant_id == "axial_flat_4" and not large_board and len(metas) > 18:
                    base_cost += 2.0
                elif meta.fp.footprint_id == "radial_cap_ceramic" and meta.variants[v_idx].variant_id == "standard":
                    base_cost += 2.0

                non_edge_nbs = [nb for nb in comp_neighbors[comp_idx] if nb not in edge_pref_by_idx]
                placed_non_edge_nbs = sum(1 for nb in non_edge_nbs if slots[nb] is not None)
                damp_edge_ic = (
                    ep is None
                    and len(meta.part.pins) >= 6
                    and placed_non_edge_nbs < max(1, len(non_edge_nbs) // 2)
                )

                local_best_s = float("inf")
                local_best_sl: _PlacedSlot | None = None
                for s_idx, swap_map in enumerate(meta.swaps_per_var[v_idx]):
                    pin_coords = _resolve_pin_coords(meta.logical_pins, phys_pts_xy, swap_map)
                    if _violates_bare_header_clearance(comp_idx, pin_coords, slots):
                        continue
                    cost = base_cost

                    # Wirelength to already placed neighbors
                    for n_idx in comp_nets[comp_idx]:
                        my_pts = [
                            pin_coords[lp]
                            for m2, lp in net_members_by_idx[n_idx]
                            if m2 == comp_idx and lp in pin_coords
                        ]
                        if not my_pts:
                            continue
                        w = net_weight_by_idx[n_idx]
                        members_n = net_members_by_idx[n_idx]
                        if len(members_n) >= 5:
                            bus_dists = [
                                abs(mp[0] - slots[m2].pin_coords[lp2][0]) + abs(mp[1] - slots[m2].pin_coords[lp2][1])  # type: ignore[union-attr]
                                for m2, lp2 in members_n
                                if m2 != comp_idx and slots[m2] is not None and lp2 in slots[m2].pin_coords  # type: ignore[union-attr]
                                for mp in my_pts
                            ]
                            if bus_dists:
                                cost += w * min(bus_dists)
                        else:
                            for m2, lp2 in members_n:
                                if m2 == comp_idx:
                                    continue
                                if slots[m2] is None:
                                    if ep is None and m2 in spring_targets and 3 <= len(meta.part.pins) <= 10:
                                        stx, sty = spring_targets[m2]
                                        cost += 0.30 * w * min(abs(mp[0] - stx) + abs(mp[1] - sty) for mp in my_pts)
                                    continue
                                opt = slots[m2].pin_coords.get(lp2)  # type: ignore[union-attr]
                                if opt is not None:
                                    w_eff = (0.25 * w) if (damp_edge_ic and m2 in edge_pref_by_idx) else w
                                    cost += w_eff * min(abs(mp[0] - opt[0]) + abs(mp[1] - opt[1]) for mp in my_pts)

                    # Proximity rules
                    for _, tgt_idx, tgt_pins, max_d, prio in prox_by_src.get(comp_idx, []):
                        tgt_sl = slots[tgt_idx]
                        if tgt_sl is not None:
                            tpts = (
                                [tgt_sl.pin_coords[p] for p in tgt_pins if p in tgt_sl.pin_coords]
                                if tgt_pins
                                else list(tgt_sl.pin_coords.values())
                            )
                            if tpts:
                                d = min(
                                    abs(a[0] - b[0]) + abs(a[1] - b[1])
                                    for a in pin_coords.values()
                                    for b in tpts
                                )
                                prox_w_ov = 105.0 if strong_rail_strat else 80.0
                                cost += (prox_w_ov * prio * (d - max_d)) if d > max_d else (10.0 * prio * d)

                    # Same-origin split bare_clip header soft pairing (keep within 3..5 grids)
                    if cur_bare_sibs:
                        cost += _bare_header_sibling_eval_cost(
                            cur_bare_sibs, pin_coords, ep, slots, edge_pref_by_idx
                        )

                    # Edge preference (small connectors may float to dist<=2; modules stay at dist==0)
                    if ep is not None and ep.preferred_edge != "any":
                        xs = [p[0] for p in pin_coords.values()]
                        ys = [p[1] for p in pin_coords.values()]
                        c_w = (
                            1.8
                            if (ep.preferred_edge == "top" and has_left_ep and has_right_ep and len(metas) <= 18)
                            else (1.5 if (len(metas) <= 18 and ep.preferred_edge in ("left", "right")) else (0.3 if len(meta.part.pins) >= 8 else 0.5))
                        )
                        if ep.preferred_edge == "left":
                            d_edge = min(xs)
                            c_pen = (8.0 if multi_ic_horiz_band else c_w) * abs((sum(ys) / len(ys)) - edge_cy)
                        elif ep.preferred_edge == "right":
                            d_edge = board.cols - 1 - max(xs)
                            c_pen = (8.0 if multi_ic_horiz_band else c_w) * abs((sum(ys) / len(ys)) - edge_cy)
                        elif ep.preferred_edge == "top":
                            d_edge = min(ys)
                            c_pen = c_w * abs((sum(xs) / len(xs)) - edge_cx)
                        else:
                            d_edge = board.rows - 1 - max(ys)
                            c_pen = c_w * abs((sum(xs) / len(xs)) - edge_cx)
                        if board.cols >= 14 and board.rows >= 14 and meta.fp.category != "module" and len(meta.part.pins) <= 4:
                            e_pen = 45.0 * max(0, d_edge - 2) + (3.0 * max(0, 2 - d_edge) if len(metas) <= 18 else 0.0)
                        else:
                            e_pen = 8.0 * d_edge
                        cost += e_pen + c_pen
                        if ep.face_outward and rdata.access_edge is not None:
                            edge_side = gk.side_to_board_edge(rdata.access_edge)
                            if edge_side is not None and edge_side != ep.preferred_edge:
                                cost += 45.0
                    elif comp_idx in spring_targets:
                        tx, ty = spring_targets[comp_idx]
                        is_anc = meta.fp.category == "module" or len(meta.part.pins) >= 8 or not any(
                            slots[nb] is not None for nb in comp_neighbors[comp_idx]
                        )
                        sp_w = (
                            (28.0 if (strong_rail_strat and comp_idx in oriented_ic_indices) else (12.0 if damp_edge_ic else (6.5 if spacious_large else 2.8)))
                            if is_anc
                            else (0.5 if placed_pin_centroid is None else (0.6 if spacious_large else 0.0))
                        )
                        if sp_w > 0.0:
                            if strong_rail_strat and comp_idx in oriented_ic_indices:
                                cost += sp_w * (abs((ox + rdata.center_dx) - tx) + abs((oy + rdata.center_dy) - ty))
                            else:
                                cost += sp_w * (abs(ox - tx) + abs(oy - ty))

                    # Foreign-net pin 4-adjacency & split diagonal/ortho-2 channel breathing
                    adj_cnt = 0
                    d2_pen = 0.0
                    me_multi = is_multipin[comp_idx]
                    for lpin, (px, py) in pin_coords.items():
                        my_n = pin_net_idx.get((comp_idx, lpin), -1)
                        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                            nx_, ny_ = px + dx, py + dy
                            if 0 <= nx_ < board.cols and 0 <= ny_ < board.rows:
                                onet = int(pin_net_grid[ny_, nx_])
                                if onet >= 0 and onet != my_n and int(pin_comp_grid[ny_, nx_]) != comp_idx:
                                    adj_cnt += 1
                        for dx, dy in _diag_offsets:
                            nx_, ny_ = px + dx, py + dy
                            if 0 <= nx_ < board.cols and 0 <= ny_ < board.rows:
                                onet = int(pin_net_grid[ny_, nx_])
                                oc = int(pin_comp_grid[ny_, nx_])
                                if onet >= 0 and onet != my_n and oc >= 0 and oc != comp_idx:
                                    rm = rep_mult[comp_idx] if rep_mult[comp_idx] >= rep_mult[oc] else rep_mult[oc]
                                    w_d = (min(ic_diag_weight, 5.5) if (comp_idx, oc) in prox_pair_set else ic_diag_weight) if (me_multi or is_multipin[oc]) else passive_diag_weight
                                    d2_pen += rm * w_d
                        for dx, dy in _ortho2_offsets:
                            nx_, ny_ = px + dx, py + dy
                            if 0 <= nx_ < board.cols and 0 <= ny_ < board.rows:
                                onet = int(pin_net_grid[ny_, nx_])
                                oc = int(pin_comp_grid[ny_, nx_])
                                if onet >= 0 and onet != my_n and oc >= 0 and oc != comp_idx:
                                    rm = rep_mult[comp_idx] if rep_mult[comp_idx] >= rep_mult[oc] else rep_mult[oc]
                                    w_o = (min(ic_ortho2_weight, 1.5) if (comp_idx, oc) in prox_pair_set else ic_ortho2_weight) if (me_multi or is_multipin[oc]) else passive_ortho2_weight
                                    d2_pen += rm * w_o
                    cost += adj_weight * adj_cnt + d2_pen

                    # Corner-escape & trapped-pin guards
                    for lpin, (px, py) in pin_coords.items():
                        esc_list = placed_corner_esc.get((px, py))
                        if esc_list:
                            my_n = pin_net_idx.get((comp_idx, lpin), -1)
                            for owner_c, c_net in esc_list:
                                if owner_c != comp_idx and (my_n < 0 or c_net < 0 or c_net != my_n):
                                    cost += 65.0
                    if len(pin_coords) >= 4:
                        for (ex, ey), lpin_c in _slot_corner_escape_cells(pin_coords, board.cols, board.rows):
                            occ_e = int(hole_occ_grid[ey, ex])
                            if occ_e >= 0 and occ_e != comp_idx:
                                c_net = pin_net_idx.get((comp_idx, lpin_c), -1)
                                o_net = int(pin_net_grid[ey, ex])
                                if c_net < 0 or o_net < 0 or o_net != c_net:
                                    cost += 65.0
                    # Fast trapped-pin check skipped in greedy (handled accurately in SA)
                    pass

                    # Enforce >= mp_min_cheb Chebyshev separation between active >=3-pin components
                    if comp_idx in multipin3_set:
                        my_p_list = list(pin_coords.values())
                        if my_p_list:
                            my_x0 = min(p[0] for p in my_p_list)
                            my_x1 = max(p[0] for p in my_p_list)
                            my_y0 = min(p[1] for p in my_p_list)
                            my_y1 = max(p[1] for p in my_p_list)
                            for om in multipin3_list:
                                if om == comp_idx or slots[om] is None:
                                    continue
                                o_p_list = list(slots[om].pin_coords.values())  # type: ignore[union-attr]
                                if o_p_list:
                                    ox0 = min(p[0] for p in o_p_list)
                                    ox1 = max(p[0] for p in o_p_list)
                                    oy0 = min(p[1] for p in o_p_list)
                                    oy1 = max(p[1] for p in o_p_list)
                                    bbox_cheb = max(
                                        0,
                                        ox0 - my_x1,
                                        my_x0 - ox1,
                                        oy0 - my_y1,
                                        my_y0 - oy1,
                                    )
                                    if bbox_cheb >= mp_min_cheb:
                                        continue
                                    min_cheb = min(
                                        max(abs(px - ox_), abs(py - oy_))
                                        for px, py in my_p_list
                                        for ox_, oy_ in o_p_list
                                    )
                                    if min_cheb < mp_min_cheb:
                                        cost += mp_cheb_pen * (mp_min_cheb - min_cheb)

                    # Group cohesion & isolation rules
                    my_grp = group_by_comp.get(comp_idx)
                    if my_grp:
                        cw, g_members = func_groups[my_grp]
                        for om in g_members:
                            if om != comp_idx and slots[om] is not None:
                                cost += 0.5 * cw * (abs(ox - slots[om].ox) + abs(oy - slots[om].oy))  # type: ignore[union-attr]
                    for grp_a, grp_b, min_gap in isolation_rules:
                        other_grp = grp_b if comp_idx in grp_a else (grp_a if comp_idx in grp_b else None)
                        if other_grp:
                            other_pts = [
                                xy
                                for om in other_grp
                                if slots[om] is not None
                                for xy in slots[om].pin_coords.values()  # type: ignore[union-attr]
                            ]
                            if other_pts:
                                my_pts_iso = list(pin_coords.values())
                                ax0 = min(p[0] for p in my_pts_iso)
                                ax1 = max(p[0] for p in my_pts_iso)
                                ay0 = min(p[1] for p in my_pts_iso)
                                ay1 = max(p[1] for p in my_pts_iso)
                                bx0 = min(p[0] for p in other_pts)
                                bx1 = max(p[0] for p in other_pts)
                                by0 = min(p[1] for p in other_pts)
                                by1 = max(p[1] for p in other_pts)
                                if max(0, bx0 - ax1, ax0 - bx1) + max(0, by0 - ay1, ay0 - by1) >= min_gap:
                                    continue
                                gap = min(
                                    abs(px - opx) + abs(py - opy)
                                    for px, py in my_pts_iso
                                    for opx, opy in other_pts
                                )
                                if gap < min_gap:
                                    cost += 90.0 * (min_gap - gap)

                    if anchor_adj_nets:
                        for lpin, (px, py) in pin_coords.items():
                            allowed_a = anchor_adj_nets.get((px, py))
                            if allowed_a is not None and pin_net_idx.get((comp_idx, lpin), -1) not in allowed_a:
                                cost += 80.0
                    if anchor_cheb2_guard and not comp_only_in_tie[comp_idx]:
                        for px, py in pin_coords.values():
                            if (px, py) in anchor_cheb2_guard:
                                cost += 30.0
                    if bare_only_multi_net_set and len(pin_coords) >= 4:
                        my_p_set_e = set(pin_coords.values())
                        for lp_b, (px_b, py_b) in pin_coords.items():
                            if pin_net_idx.get((comp_idx, lp_b), -1) in bare_only_multi_net_set:
                                flank_sr = sum(
                                    1
                                    for ddx, ddy in ((1, 0), (-1, 0), (0, 1), (0, -1))
                                    if (px_b + ddx, py_b + ddy) in my_p_set_e
                                )
                                if flank_sr >= 2:
                                    cost += 120.0
                    if (
                        anchor_rot_hint is not None
                        and (comp_idx == primary_ic_idx or (not dense_placement and comp_idx in dip_ic_set))
                        and r_idx != (anchor_rot_hint % 4)
                    ):
                        cost += 120.0
                    # Generic DIP orientation/rail alignment, multi-IC orientation consistency & spine alignment
                    if comp_idx in dip_rot_pen:
                        cost += dip_rot_pen[comp_idx][r_idx]
                    if comp_idx in ic_orient_peers:
                        for peer_ic in ic_orient_peers[comp_idx]:
                            peer_sl = slots[peer_ic]
                            if peer_sl is not None and peer_sl.rot_idx != r_idx:
                                cost += 900.0
                    my_cx = ox + rdata.center_dx
                    my_cy = oy + rdata.center_dy
                    if comp_idx in ic_align_peers:
                        ic_align_w = 75.0 if (not spacious_large and strong_rail_strat) else (0.0 if spacious_large else 14.0)
                        if ic_align_w > 0.0:
                            for peer_ic in ic_align_peers[comp_idx]:
                                peer_sl = slots[peer_ic]
                                if peer_sl is not None:
                                    prd = metas[peer_ic].rot_data[peer_sl.var_idx][peer_sl.rot_idx]
                                    p_cx = peer_sl.ox + prd.center_dx
                                    p_cy = peer_sl.oy + prd.center_dy
                                    cost += ic_align_w * (abs(my_cy - p_cy) if flow_axis == "x" else abs(my_cx - p_cx))
                    # Generic monotonic signal flow ordering
                    if comp_idx in ic_flow_targets:
                        my_ax_t = my_cx if flow_axis == "x" else my_cy
                        dev_ft = abs(my_ax_t - ic_flow_targets[comp_idx]) - 2.4
                        if dev_ft > 0.0:
                            cost += 28.0 * dev_ft
                    if comp_idx in flow_pairs_by_comp:
                        my_ax = my_cx if flow_axis == "x" else my_cy
                        for u_fl, v_fl, fl_margin, fl_w in flow_pairs_by_comp[comp_idx]:
                            other_fl = v_fl if u_fl == comp_idx else u_fl
                            osl = slots[other_fl]
                            if osl is None:
                                continue
                            ord_fl = metas[other_fl].rot_data[osl.var_idx][osl.rot_idx]
                            o_ax = (osl.ox + ord_fl.center_dx) if flow_axis == "x" else (osl.oy + ord_fl.center_dy)
                            if u_fl == comp_idx:
                                viol = my_ax - (o_ax - fl_margin)
                            else:
                                viol = (o_ax + fl_margin) - my_ax
                            if viol > 0.0:
                                cost += fl_w * viol
                    # Generic outer power/ground corridors & 2-pin passive orientation tidiness
                    p_kind = passive_kind.get(comp_idx)
                    if p_kind is not None:
                        p_vals = list(pin_coords.values())
                        is_horiz_p = (len(p_vals) == 2 and p_vals[0][1] == p_vals[1][1])
                        is_vert_p = (len(p_vals) == 2 and p_vals[0][0] == p_vals[1][0])
                        if p_kind == "decoupling":
                            dec_info = decoupling_target.get(comp_idx)
                            if dec_info is not None and flow_axis == "x" and strong_rail_strat:
                                tgt_ic_i, tgt_pins_d = dec_info
                                tgt_sl_d = slots[tgt_ic_i]
                                if tgt_sl_d is not None:
                                    trd_d = metas[tgt_ic_i].rot_data[tgt_sl_d.var_idx][tgt_sl_d.rot_idx]
                                    tcy_d = tgt_sl_d.oy + trd_d.center_dy
                                    tpts_d = [tgt_sl_d.pin_coords[tp] for tp in tgt_pins_d if tp in tgt_sl_d.pin_coords]
                                    if tpts_d:
                                        ty_pin = sum(p[1] for p in tpts_d) / len(tpts_d)
                                        if abs(ty_pin - tcy_d) >= 0.8:
                                            side_d = -1 if ty_pin < tcy_d else +1
                                            inward = ((ty_pin + 1.4 * side_d) - my_cy) * side_d
                                            if inward > 0.0:
                                                cost += 34.0 * inward
                                            if not is_vert_p:
                                                cost += 8.0
                                            pg_lp_d = passive_pg_pin.get(comp_idx)
                                            if pg_lp_d is not None and pg_lp_d in pin_coords and is_vert_p:
                                                other_lp_d = meta.logical_pins[1] if meta.logical_pins[0] == pg_lp_d else meta.logical_pins[0]
                                                if other_lp_d in pin_coords:
                                                    if (pin_coords[other_lp_d][1] - pin_coords[pg_lp_d][1]) * side_d > 0:
                                                        cost -= 4.0
                        elif p_kind == "bulk_pg" and flow_axis == "x":
                            placed_dips = [ci_d for ci_d in dip_ic_indices if slots[ci_d] is not None]
                            if placed_dips:
                                d_xs = [xy[0] for ci_d in placed_dips for xy in slots[ci_d].pin_coords.values()]  # type: ignore[union-attr]
                                d_ys = [xy[1] for ci_d in placed_dips for xy in slots[ci_d].pin_coords.values()]  # type: ignore[union-attr]
                                dx0_d, dx1_d = min(d_xs), max(d_xs)
                                dy0_d, dy1_d = min(d_ys), max(d_ys)
                                if len(placed_dips) >= 2 and (dx0_d - 1.0 <= my_cx <= dx1_d + 1.0) and (dy0_d - 1.0 <= my_cy <= dy1_d + 1.0):
                                    cost += 45.0
                                rs_b = passive_rail_side.get(comp_idx, 0)
                                if rs_b == -1 and my_cy > dy0_d - 1.0:
                                    cost += 16.0 * (my_cy - (dy0_d - 1.0))
                                elif rs_b == +1 and my_cy < dy1_d + 1.0:
                                    cost += 16.0 * ((dy1_d + 1.0) - my_cy)
                            if strong_rail_strat and decoupling_guard_targets:
                                for tgt_ic_g, tgt_pins_g in decoupling_guard_targets:
                                    tgt_sl_g = slots[tgt_ic_g]
                                    if tgt_sl_g is None:
                                        continue
                                    tpts_g = [tgt_sl_g.pin_coords[tp] for tp in tgt_pins_g if tp in tgt_sl_g.pin_coords]
                                    if tpts_g:
                                        d_dg = min(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a in p_vals for b in tpts_g)
                                        if d_dg <= 2:
                                            cost += 85.0 * (3 - d_dg)
                            rs_pe = passive_rail_side.get(comp_idx, 0)
                            if strong_rail_strat and rs_pe in power_edge_by_side and power_edge_by_side[rs_pe]:
                                pwr_dists = []
                                for pe_i in power_edge_by_side[rs_pe]:
                                    pe_sl = slots[pe_i]
                                    if pe_sl is not None:
                                        pe_rd = metas[pe_i].rot_data[pe_sl.var_idx][pe_sl.rot_idx]
                                        pwr_dists.append(abs(my_cx - (pe_sl.ox + pe_rd.center_dx)) + abs(my_cy - (pe_sl.oy + pe_rd.center_dy)))
                                if pwr_dists:
                                    cost += 1.5 * min(pwr_dists)
                        elif p_kind == "shunt_pg" and strong_rail_strat and not (in_port_set & large_mod_set):
                            want_vert = (flow_axis == "x")
                            if (want_vert and not is_vert_p) or ((not want_vert) and not is_horiz_p):
                                cost += 5.5
                            rs_s = passive_rail_side.get(comp_idx, 0)
                            pg_lp_s = passive_pg_pin.get(comp_idx)
                            if flow_axis == "x" and rs_s != 0 and pg_lp_s in pin_coords and is_vert_p:
                                other_lp_s = meta.logical_pins[1] if meta.logical_pins[0] == pg_lp_s else meta.logical_pins[0]
                                if other_lp_s in pin_coords and (pin_coords[pg_lp_s][1] - pin_coords[other_lp_s][1]) * rs_s > 0:
                                    cost -= 2.5
                        elif p_kind == "series_sig" and strong_rail_strat and not (in_port_set & large_mod_set):
                            want_horiz = (flow_axis == "x")
                            nb_pts_s: list[tuple[int, int]] = []
                            for ni_s in comp_nets[comp_idx]:
                                for m2_s, lp2_s in net_members_by_idx[ni_s]:
                                    if m2_s != comp_idx and slots[m2_s] is not None and lp2_s in slots[m2_s].pin_coords:  # type: ignore[union-attr]
                                        nb_pts_s.append(slots[m2_s].pin_coords[lp2_s])  # type: ignore[union-attr]
                            if len(nb_pts_s) >= 2:
                                nb_dx = max(p[0] for p in nb_pts_s) - min(p[0] for p in nb_pts_s)
                                nb_dy = max(p[1] for p in nb_pts_s) - min(p[1] for p in nb_pts_s)
                                if flow_axis == "x" and nb_dy >= nb_dx + 2:
                                    want_horiz = False
                                elif flow_axis == "y" and nb_dx >= nb_dy + 2:
                                    want_horiz = True
                            if (want_horiz and not is_horiz_p) or ((not want_horiz) and not is_vert_p):
                                cost += 4.5
                    if order_jitter > 0.0:
                        cost += rng.random() * 0.5 * order_jitter

                    if cost < local_best_s:
                        local_best_s = cost
                        local_best_sl = _PlacedSlot(
                            comp_idx=comp_idx,
                            var_idx=v_idx,
                            rot_idx=r_idx,
                            ox=ox,
                            oy=oy,
                            swap_idx=s_idx,
                            phys_pts_xy=phys_pts_xy,
                            pin_coords=pin_coords,
                            body_tuples=body_tuples,
                            court_tuple=court_tuple,
                            keepout_tuple=keepout_tuple,
                        )
                if local_best_sl is None:
                    return None
                return local_best_s, local_best_sl

            ep_cur = edge_pref_by_idx.get(comp_idx)
            band_edge_cur: str | None = None
            if ep_cur is not None and ep_cur.preferred_edge != "any":
                win_target = None
                stride = 2 if (board.cols * board.rows >= 250) else 1
                win_rad = 0
                if large_board:
                    band_edge_cur = ep_cur.preferred_edge
            elif large_board:
                if is_floating_comp and active_bbox is not None:
                    ax0, ay0, ax1, ay1 = active_bbox
                    win_target = (0.5 * (ax0 + ax1), float(min(board.rows - 4, ay1 + 4)))
                    stride = 2
                    win_rad = 12
                elif strong_rail_strat and comp_idx in oriented_ic_indices and comp_idx in spring_targets:
                    win_target = spring_targets[comp_idx]
                    stride = 2
                    win_rad = 10
                elif placed_pin_centroid is not None:
                    win_target = placed_pin_centroid
                    stride = 2
                    win_rad = 10 if spacious_large else 6
                else:
                    win_target = spring_targets.get(comp_idx)
                    stride = 3
                    win_rad = 14 if spacious_large else 10
            elif board.cols * board.rows >= 250:
                win_target = None
                stride = 2
                win_rad = 0
            else:
                win_target = None
                stride = 1
                win_rad = 0

            def _scan_origins(wt: tuple[float, float] | None, st: int, wr: int, band_edge: str | None = None) -> None:
                nonlocal best_score, best_slot
                for v_idx in range(len(meta.variants)):
                    if len(meta.variants) > 1 and meta.variants[v_idx].variant_id == "axial_flat_5":
                        continue
                    for r_idx, rdata in enumerate(meta.rot_data[v_idx]):
                        if rdata.x_lo > rdata.x_hi or rdata.y_lo > rdata.y_hi:
                            continue
                        top_coarse: list[tuple[float, int, int]] = []
                        if wt is not None:
                            x0_s = max(rdata.x_lo, int(wt[0]) - wr)
                            x1_s = min(rdata.x_hi, int(wt[0]) + wr)
                            y0_s = max(rdata.y_lo, int(wt[1]) - wr)
                            y1_s = min(rdata.y_hi, int(wt[1]) + wr)
                        else:
                            x0_s, x1_s, y0_s, y1_s = rdata.x_lo, rdata.x_hi, rdata.y_lo, rdata.y_hi
                            if band_edge == "left":
                                x1_s = min(x1_s, rdata.x_lo + 5)
                            elif band_edge == "right":
                                x0_s = max(x0_s, rdata.x_hi - 5)
                            elif band_edge == "top":
                                y1_s = min(y1_s, rdata.y_lo + 5)
                            elif band_edge == "bottom":
                                y0_s = max(y0_s, rdata.y_hi - 5)
                        for ox in range(x0_s, x1_s + 1, st):
                            if deadline is not None and time.monotonic() >= deadline and best_slot is not None:
                                break
                            for oy in range(y0_s, y1_s + 1, st):
                                res = _eval_origin(v_idx, r_idx, ox, oy, rdata)
                                if res is not None:
                                    sc, sl = res
                                    if st > 1:
                                        top_coarse.append((sc, ox, oy))
                                    if sc < best_score:
                                        best_score = sc
                                        best_slot = sl
                        if st > 1 and top_coarse:
                            top_coarse.sort(key=lambda item: item[0])
                            seen_fine: set[tuple[int, int]] = set()
                            fine_rad = 1 if st == 2 else 2
                            n_top_c = 2 if large_board else 3
                            for _, cx, cy in top_coarse[:n_top_c]:
                                for fx in range(max(rdata.x_lo, cx - fine_rad), min(rdata.x_hi, cx + fine_rad) + 1):
                                    for fy in range(max(rdata.y_lo, cy - fine_rad), min(rdata.y_hi, cy + fine_rad) + 1):
                                        if (fx, fy) in seen_fine:
                                            continue
                                        seen_fine.add((fx, fy))
                                        res = _eval_origin(v_idx, r_idx, fx, fy, rdata)
                                        if res is not None and res[0] < best_score:
                                            best_score = res[0]
                                            best_slot = res[1]

            _scan_origins(win_target, stride, win_rad, band_edge_cur)
            if (win_target is not None or band_edge_cur is not None) and best_slot is None:
                _scan_origins(None, 3, 0, None)

            # Fallback full stride-1 scan if coarse missed a tight spot
            if best_slot is None and (stride > 1 or win_target is not None):
                for v_idx in range(len(meta.variants)):
                    for r_idx, rdata in enumerate(meta.rot_data[v_idx]):
                        for ox in range(rdata.x_lo, rdata.x_hi + 1):
                            for oy in range(rdata.y_lo, rdata.y_hi + 1):
                                res = _eval_origin(v_idx, r_idx, ox, oy, rdata)
                                if res is not None:
                                    best_score, best_slot = res
                                    break
                            if best_slot is not None:
                                break
                        if best_slot is not None:
                            break
                    if best_slot is not None:
                        break

            if best_slot is None:
                placed_items = [_slot_to_placement_item(metas[i], slots[i]) for i in range(len(metas)) if slots[i] is not None]  # type: ignore[arg-type]
                return PlacementResult(
                    placements=placed_items,
                    failure_reasons=[
                        FailureReason(
                            code="board_overflow",
                            detail=f"No legal non-overlapping placement found for {meta.comp.refdes} on {board.cols}x{board.rows} board",
                            involved_refdes=[meta.comp.refdes],
                        )
                    ],
                )

            best_rd = meta.rot_data[best_slot.var_idx][best_slot.rot_idx]
            if best_rd.rot_solder_zones_local:
                best_slot.solder_zones_mm = _translate_solder_zones_mm(
                    best_slot.ox, best_slot.oy, best_rd, board, x_axes_mm, y_axes_mm
                )
            slots[comp_idx] = best_slot
            placed_set.add(comp_idx)
            if solder_halo is not None:
                solder_halo.stamp(comp_idx, best_slot, best_rd)
            for xy in best_slot.phys_pts_xy.values():
                hole_occ_grid[xy[1], xy[0]] = comp_idx
                hole_occ_list_g[xy[1]][xy[0]] = comp_idx
            for lpin, xy in best_slot.pin_coords.items():
                pin_comp_grid[xy[1], xy[0]] = comp_idx
                n_idx = pin_net_idx.get((comp_idx, lpin), -1)
                if n_idx >= 0:
                    pin_net_grid[xy[1], xy[0]] = n_idx
                    pin_net_list_g[xy[1]][xy[0]] = n_idx
            placed_body_rects_flat.extend(best_slot.body_tuples)
            placed_body_arr = gk.rect_tuples_to_array(placed_body_rects_flat)
            if best_slot.keepout_tuple is not None:
                placed_keepout_rects_flat.append(best_slot.keepout_tuple)
                placed_keepout_arr = gk.rect_tuples_to_array(placed_keepout_rects_flat)
            placed_courtyard_tuples.append(best_slot.court_tuple)
            placed_courtyard_arr = gk.rect_tuples_to_array(placed_courtyard_tuples)
            if len(best_slot.pin_coords) >= 4:
                for cell, lpin_c in _slot_corner_escape_cells(best_slot.pin_coords, board.cols, board.rows):
                    c_net = pin_net_idx.get((comp_idx, lpin_c), -1)
                    placed_corner_esc.setdefault(cell, []).append((comp_idx, c_net))

    # 3. Simulated Annealing (SA) Optimization
    cur_slots: list[_PlacedSlot] = [s for s in slots if s is not None]
    movable_indices = [m.idx for m in metas if not m.is_locked]
    floating_indices = [
        m.idx for m in metas if not m.is_locked and len(comp_nets[m.idx]) == 0 and m.idx not in edge_pref_by_idx
    ]
    active_comp_indices = [m.idx for m in metas if len(comp_nets[m.idx]) > 0]

    if movable_indices and (deadline is None or time.monotonic() < deadline - 0.05):
        # Build owner-tagged rect arrays for O(1)-slice collision checking
        def _rebuild_rect_arrays(sl_list: Sequence[_PlacedSlot]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
            b_rects: list[tuple[float, float, float, float]] = []
            b_own: list[int] = []
            k_rects: list[tuple[float, float, float, float]] = []
            k_own: list[int] = []
            for sl in sl_list:
                for bt in sl.body_tuples:
                    b_rects.append(bt)
                    b_own.append(sl.comp_idx)
                if sl.keepout_tuple is not None:
                    k_rects.append(sl.keepout_tuple)
                    k_own.append(sl.comp_idx)
            return (
                gk.rect_tuples_to_array(b_rects),
                np.asarray(b_own, dtype=np.int32),
                gk.rect_tuples_to_array(k_rects),
                np.asarray(k_own, dtype=np.int32),
            )

        small_sig_align_nets: list[list[tuple[int, str]]] = (
            [
                members
                for n_idx, _, _, _, members in routable_nets
                if netlist.nets[n_idx].net_class not in ("power", "ground") and 2 <= len(members) <= 3
            ]
            if (not spacious_large and len(metas) <= 18)
            else []
        )

        def _compute_energy(sl_list: Sequence[_PlacedSlot]) -> float:
            energy = 0.0
            net_bboxes: dict[int, tuple[int, int, int, int]] = {}

            # 3.1 Weighted MST/HPWL & NetRule.max_length_grids
            for n_idx, _, w, max_len, members in routable_nets:
                pts_net: list[tuple[int, int]] = []
                for m_idx, lp in members:
                    xy = sl_list[m_idx].pin_coords.get(lp)
                    if xy is not None:
                        pts_net.append(xy)
                if len(pts_net) >= 2:
                    min_x = min(p[0] for p in pts_net)
                    max_x = max(p[0] for p in pts_net)
                    min_y = min(p[1] for p in pts_net)
                    max_y = max(p[1] for p in pts_net)
                    hpwl = (max_x - min_x) + (max_y - min_y)
                    wl_net = _manhattan_mst_len(pts_net) if len(pts_net) >= 4 else hpwl
                    energy += w * wl_net
                    if netlist.nets[n_idx].net_class in ("power", "ground") and len(members) >= 4:
                        rail_w = 3.0 if len(metas) <= 18 else 2.5
                        energy += rail_w * min(max_x - min_x, max_y - min_y)
                    if max_len is not None and hpwl > max_len:
                        energy += 50.0 * (hpwl - max_len)
                    if len(members) <= 4:
                        net_bboxes[n_idx] = (min_x, min_y, max_x, max_y)
                    if len(members) <= 8:
                        # BentLeadBridge alignment bonus for 2-pin bendable passives
                        for idx_a in range(len(members)):
                            ma, lpa = members[idx_a]
                            if not metas[ma].fp.allow_bent_lead or len(metas[ma].part.pins) != 2:
                                continue
                            pa = sl_list[ma].pin_coords.get(lpa)
                            if pa is None:
                                continue
                            for idx_b in range(len(members)):
                                if idx_b == idx_a:
                                    continue
                                mb, lpb = members[idx_b]
                                pb = sl_list[mb].pin_coords.get(lpb)
                                if pb is None:
                                    continue
                                d_ab = abs(pa[0] - pb[0]) + abs(pa[1] - pb[1])
                                if (pa[0] == pb[0] or pa[1] == pb[1]) and 1 <= d_ab <= 2:
                                    energy -= 2.5 if d_ab == 1 else 1.5
                                    # Gentle 1-grid solder-bridge docking bonus for safe 2-pin series passives on small/medium boards
                                    if (
                                        small_compact_board
                                        and d_ab == 1
                                        and idx_a < idx_b
                                        and 2 <= len(members) <= 3
                                        and len(metas[mb].part.pins) == 2
                                        and metas[ma].fp.category in ("axial", "radial")
                                        and metas[mb].fp.category in ("axial", "radial")
                                    ):
                                        safe_dock = True
                                        for c_chk in (ma, mb):
                                            for lp_c, (px_c, py_c) in sl_list[c_chk].pin_coords.items():
                                                my_nc = pin_net_idx.get((c_chk, lp_c), -1)
                                                for ddx_d, ddy_d in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                                                    nx_d, ny_d = px_c + ddx_d, py_c + ddy_d
                                                    if 0 <= nx_d < board.cols and 0 <= ny_d < board.rows:
                                                        occ_d = hole_occ_list_sa[ny_d][nx_d]
                                                        if occ_d >= 0 and occ_d != c_chk:
                                                            on_d = pin_net_list_sa[ny_d][nx_d]
                                                            if on_d >= 0 and on_d != my_nc:
                                                                safe_dock = False
                                                                break
                                                if not safe_dock:
                                                    break
                                            if not safe_dock:
                                                break
                                        if safe_dock:
                                            energy -= 3.5
                                    break

            # 3.1b Small-signal pin row/col direct alignment bonus (small/medium boards only)
            if small_sig_align_nets:
                for members in small_sig_align_nets:
                    n_m = len(members)
                    for idx_a in range(n_m):
                        ma, lpa = members[idx_a]
                        pa = sl_list[ma].pin_coords.get(lpa)
                        if pa is None:
                            continue
                        for idx_b in range(idx_a + 1, n_m):
                            mb, lpb = members[idx_b]
                            if ma == mb:
                                continue
                            pb = sl_list[mb].pin_coords.get(lpb)
                            if pb is None:
                                continue
                            if pa[0] == pb[0]:
                                d_ab = abs(pa[1] - pb[1])
                                if 1 <= d_ab <= 5:
                                    energy -= 1.5
                            elif pa[1] == pb[1]:
                                d_ab = abs(pa[0] - pb[0])
                                if 1 <= d_ab <= 5:
                                    energy -= 1.5

            # 3.2 Small-net bounding-box crossing proxy
            for a_i in range(len(small_net_indices)):
                na = small_net_indices[a_i]
                ba = net_bboxes.get(na)
                if ba is None:
                    continue
                for b_i in range(a_i + 1, len(small_net_indices)):
                    nb = small_net_indices[b_i]
                    bb = net_bboxes.get(nb)
                    if bb is None:
                        continue
                    if ba[0] < bb[2] and bb[0] < ba[2] and ba[1] < bb[3] and bb[1] < ba[3]:
                        energy += 2.5

            # 3.3 Incremental O(k)-maintained foreign-net pin 4-adjacency, split dist-2 breathing & solder_access_zones
            energy += adj_weight * cur_adj_pairs + cur_d2_cost
            if cur_solder_blocks:
                energy += solder_access_weight * cur_solder_blocks

            # 3.3a Corner-escape, anchor-adjacency & trapped-pin guards
            for sl in sl_list:
                if anchor_adj_nets:
                    for lpin, (px, py) in sl.pin_coords.items():
                        allowed_a = anchor_adj_nets.get((px, py))
                        if allowed_a is not None and pin_net_idx.get((sl.comp_idx, lpin), -1) not in allowed_a:
                            energy += 80.0
                if anchor_cheb2_guard and not comp_only_in_tie[sl.comp_idx]:
                    for px, py in sl.pin_coords.values():
                        if (px, py) in anchor_cheb2_guard:
                            energy += 30.0
                if len(sl.pin_coords) >= 4:
                    for (ex, ey), lpin_c in _slot_corner_escape_cells(sl.pin_coords, board.cols, board.rows):
                        occ_e = hole_occ_list_sa[ey][ex]
                        if occ_e >= 0 and occ_e != sl.comp_idx:
                            c_net = pin_net_idx.get((sl.comp_idx, lpin_c), -1)
                            o_net = pin_net_list_sa[ey][ex]
                            if c_net < 0 or o_net < 0 or o_net != c_net:
                                energy += 65.0
                if len(sl.pin_coords) <= 10:
                    my_p_set_sa = set(sl.pin_coords.values()) if (bare_only_multi_net_set and len(sl.pin_coords) >= 4) else None
                    for lpin, (px, py) in sl.pin_coords.items():
                        my_n = pin_net_idx.get((sl.comp_idx, lpin), -1)
                        if my_n in bare_only_multi_net_set:
                            if my_p_set_sa is not None:
                                flank_sr = sum(
                                    1
                                    for ddx, ddy in ((1, 0), (-1, 0), (0, 1), (0, -1))
                                    if (px + ddx, py + ddy) in my_p_set_sa
                                )
                                if flank_sr >= 2:
                                    energy += 120.0
                            n_esc = _count_clean_pin_escapes(
                                px,
                                py,
                                my_n,
                                pin_net_list_sa,
                                hole_occ_list_sa,
                                board.cols,
                                board.rows,
                                sl.comp_idx,
                                stop_at=2,
                                require_empty_escape=True,
                            )
                            if n_esc == 0:
                                energy += 260.0
                            elif n_esc == 1 and len(sl.pin_coords) >= 4:
                                energy += 55.0
                        elif my_n in routable_net_idx_set:
                            if (
                                _count_clean_pin_escapes(
                                    px,
                                    py,
                                    my_n,
                                    pin_net_list_sa,
                                    hole_occ_list_sa,
                                    board.cols,
                                    board.rows,
                                    sl.comp_idx,
                                    stop_at=1,
                                )
                                == 0
                            ):
                                energy += 95.0

            # 3.3b Active >=3-pin component Chebyshev separation (>=mp_min_cheb grids) with bbox early-exit
            if len(multipin3_list) >= 2:
                mp_boxes: list[tuple[int, int, int, int, list[tuple[int, int]]]] = []
                for ca in multipin3_list:
                    pts_c = list(sl_list[ca].pin_coords.values())
                    if pts_c:
                        xs_c = [p[0] for p in pts_c]
                        ys_c = [p[1] for p in pts_c]
                        mp_boxes.append((min(xs_c), min(ys_c), max(xs_c), max(ys_c), pts_c))
                for i_a in range(len(mp_boxes)):
                    ax0, ay0, ax1, ay1, pts_a = mp_boxes[i_a]
                    for i_b in range(i_a + 1, len(mp_boxes)):
                        bx0, by0, bx1, by1, pts_b = mp_boxes[i_b]
                        if max(bx0 - ax1, ax0 - bx1, by0 - ay1, ay0 - by1) >= mp_min_cheb:
                            continue
                        min_cheb = 999
                        for px_a, py_a in pts_a:
                            for px_b, py_b in pts_b:
                                d_c = max(abs(px_a - px_b), abs(py_a - py_b))
                                if d_c < min_cheb:
                                    min_cheb = d_c
                                    if min_cheb == 0:
                                        break
                            if min_cheb == 0:
                                break
                        if min_cheb < mp_min_cheb:
                            energy += mp_cheb_pen * (mp_min_cheb - min_cheb)

            # 3.4 Vectorized Courtyard overlaps, repulsion, and variant span penalty
            if court_arr_cache.shape[0] > 1:
                cx0 = court_arr_cache[:, 0]
                cy0 = court_arr_cache[:, 1]
                cx1 = court_arr_cache[:, 2]
                cy1 = court_arr_cache[:, 3]
                ov = (
                    (cx1[:, None] > cx0[None, :] + 1e-9)
                    & (cx1[None, :] > cx0[:, None] + 1e-9)
                    & (cy1[:, None] > cy0[None, :] + 1e-9)
                    & (cy1[None, :] > cy0[:, None] + 1e-9)
                )
                np.fill_diagonal(ov, False)
                hit_counts = np.count_nonzero(ov, axis=1)
                court_w = 4.5 if spacious_large else (1.5 if len(metas) <= 20 else 1.0)
                for ci_h in range(len(sl_list)):
                    hc = int(hit_counts[ci_h])
                    if hc:
                        rep = 1.0 + repulsion.get(metas[ci_h].comp.refdes, 0.0)
                        energy += channel_weight * rep * court_w * hc
                if spacious_large and breathing_pad_mm > 0.0:
                    b_ov = (
                        (cx1[:, None] + breathing_pad_mm > cx0[None, :] + 1e-9)
                        & (cx1[None, :] + breathing_pad_mm > cx0[:, None] + 1e-9)
                        & (cy1[:, None] + breathing_pad_mm > cy0[None, :] + 1e-9)
                        & (cy1[None, :] + breathing_pad_mm > cy0[:, None] + 1e-9)
                    )
                    np.fill_diagonal(b_ov, False)
                    if prox_pair_set:
                        for pa_i, pb_i in prox_pair_set:
                            b_ov[pa_i, pb_i] = False
                    b_only = b_ov & (~ov)
                    energy += 0.5 * breathing_weight * float(np.count_nonzero(b_only))
            for sl in sl_list:
                vid = metas[sl.comp_idx].variants[sl.var_idx].variant_id
                if vid in ("axial_flat_4", "axial_flat_5") and not large_board and len(metas) > 18:
                    energy += 2.0
                elif small_compact_board and vid in ("axial_flat_4", "axial_flat_5"):
                    # Mild default span preference, offset by a bridge bonus when straddling a foreign-net corridor
                    energy += 0.4 if vid == "axial_flat_4" else 0.8
                    p_xy_vals = list(sl.pin_coords.values())
                    if len(p_xy_vals) == 2:
                        (ax0_b, ay0_b), (ax1_b, ay1_b) = p_xy_vals
                        my_nets_b = set(comp_nets[sl.comp_idx])
                        straddles_foreign = False
                        if ax0_b == ax1_b:
                            ylo_b, yhi_b = (ay0_b, ay1_b) if ay0_b < ay1_b else (ay1_b, ay0_b)
                            for iy_b in range(ylo_b + 1, yhi_b):
                                for dx_b in (-1, 0, 1):
                                    nx_b = ax0_b + dx_b
                                    if 0 <= nx_b < board.cols:
                                        fn_b = pin_net_list_sa[iy_b][nx_b]
                                        if fn_b >= 0 and fn_b not in my_nets_b:
                                            straddles_foreign = True
                                            break
                                if straddles_foreign:
                                    break
                        elif ay0_b == ay1_b:
                            xlo_b, xhi_b = (ax0_b, ax1_b) if ax0_b < ax1_b else (ax1_b, ax0_b)
                            for ix_b in range(xlo_b + 1, xhi_b):
                                for dy_b in (-1, 0, 1):
                                    ny_b = ay0_b + dy_b
                                    if 0 <= ny_b < board.rows:
                                        fn_b = pin_net_list_sa[ny_b][ix_b]
                                        if fn_b >= 0 and fn_b not in my_nets_b:
                                            straddles_foreign = True
                                            break
                                if straddles_foreign:
                                    break
                        if straddles_foreign:
                            energy -= 2.2
                elif metas[sl.comp_idx].fp.footprint_id == "radial_cap_ceramic" and vid == "standard":
                    energy += 2.0
                elif strategy_profile == "compact" and vid == "standard" and metas[sl.comp_idx].fp.footprint_id == "radial_cap_ceramic":
                    energy += 1.5
                if not metas[sl.comp_idx].is_locked and sl.comp_idx not in edge_pref_by_idx and board.cols >= 14 and board.rows >= 14:
                    pxs = [pt[0] for pt in sl.phys_pts_xy.values()]
                    pys = [pt[1] for pt in sl.phys_pts_xy.values()]
                    if pxs:
                        is_ic_m = strong_rail_strat and len(metas[sl.comp_idx].part.pins) >= 6
                        if min(pxs) < 2 or min(pys) < (3 if is_ic_m else 2) or max(pxs) > board.cols - 3 or max(pys) > board.rows - 3:
                            energy += 160.0 if is_ic_m else 35.0
                        if len(comp_nets[sl.comp_idx]) > 0 and (
                            min(pxs) == 0 or min(pys) == 0 or max(pxs) == board.cols - 1 or max(pys) == board.rows - 1
                        ):
                            energy += 360.0 if is_ic_m else 80.0
                        if multi_ic_horiz_band and is_ic_m and min(pys) < 6:
                            energy += 22.0 * (6 - min(pys))

            # 3.5 Proximity rules
            for src_idx, tgt_idx, tgt_pins, max_d, prio in prox_rules:
                src_pts = sl_list[src_idx].pin_coords.values()
                tgt_sl = sl_list[tgt_idx]
                tpts = (
                    [tgt_sl.pin_coords[p] for p in tgt_pins if p in tgt_sl.pin_coords]
                    if tgt_pins
                    else list(tgt_sl.pin_coords.values())
                )
                if tpts:
                    d = min(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a in src_pts for b in tpts)
                    prox_w_ov_sa = 105.0 if strong_rail_strat else 80.0
                    energy += (prox_w_ov_sa * prio * (d - max_d)) if d > max_d else (10.0 * prio * d)

            # 3.6 Edge preferences
            if oversized_small and edge_pref_by_idx:
                non_ep_xs = [
                    p[0]
                    for sl_o in sl_list
                    if sl_o.comp_idx not in edge_pref_by_idx
                    for p in sl_o.pin_coords.values()
                ]
                non_ep_ys = [
                    p[1]
                    for sl_o in sl_list
                    if sl_o.comp_idx not in edge_pref_by_idx
                    for p in sl_o.pin_coords.values()
                ]
                cluster_x_max = max(non_ep_xs) if non_ep_xs else 0
                cluster_y_max = max(non_ep_ys) if non_ep_ys else 0
            else:
                cluster_x_max = 0
                cluster_y_max = 0
            for m_idx, ep in edge_pref_by_idx.items():
                if ep.preferred_edge == "any":
                    continue
                sl = sl_list[m_idx]
                xs = [p[0] for p in sl.pin_coords.values()]
                ys = [p[1] for p in sl.pin_coords.values()]
                c_w = (
                    1.8
                    if (ep.preferred_edge == "top" and has_left_ep and has_right_ep and len(metas) <= 18)
                    else (1.5 if (len(metas) <= 18 and ep.preferred_edge in ("left", "right")) else (0.3 if len(metas[m_idx].part.pins) >= 8 else 0.4))
                )
                if ep.preferred_edge == "left":
                    dist = min(xs)
                    center_pen = c_w * abs((sum(ys) / len(ys)) - edge_cy)
                elif ep.preferred_edge == "right":
                    dist = board.cols - 1 - max(xs)
                    center_pen = c_w * abs((sum(ys) / len(ys)) - edge_cy)
                elif ep.preferred_edge == "top":
                    dist = min(ys)
                    center_pen = c_w * abs((sum(xs) / len(xs)) - edge_cx)
                else:
                    dist = board.rows - 1 - max(ys)
                    center_pen = c_w * abs((sum(xs) / len(xs)) - edge_cx)
                # On oversized small boards with opposing edge connectors, keep the anchor side at the board edge
                # and soften the opposite connector so it sits on the far perimeter of the compact cluster
                # rather than dragging 8-10 grids of dead wire across blank perfboard.
                is_soft_opposite = oversized_small and (
                    (ep.preferred_edge == "right" and has_left_ep)
                    or (ep.preferred_edge == "bottom" and has_top_ep)
                )
                if is_soft_opposite:
                    e_pen = 2.0 * max(0, dist - 2)
                    if ep.preferred_edge == "right":
                        my_cx_e = sum(xs) / len(xs)
                        if my_cx_e < cluster_x_max:
                            e_pen += 12.0 * (cluster_x_max - my_cx_e)
                    else:
                        my_cy_e = sum(ys) / len(ys)
                        if my_cy_e < cluster_y_max:
                            e_pen += 12.0 * (cluster_y_max - my_cy_e)
                    center_pen *= 0.4
                elif board.cols >= 14 and board.rows >= 14 and metas[m_idx].fp.category != "module" and len(metas[m_idx].part.pins) <= 4:
                    e_pen = 45.0 * max(0, dist - 2) + (3.0 * max(0, 2 - dist) if len(metas) <= 18 else 0.0)
                else:
                    e_pen = 2.0 * dist + (15.0 * max(0, dist - 2))
                energy += e_pen + center_pen
                if ep.face_outward:
                    acc = metas[m_idx].rot_data[sl.var_idx][sl.rot_idx].access_edge
                    edge_side = gk.side_to_board_edge(acc) if acc is not None else None
                    if edge_side is not None and edge_side != ep.preferred_edge:
                        energy += 45.0

            # 3.7 Functional group cohesion & Isolation rules (NumPy pairwise distance)
            for cw, g_members in func_groups.values():
                if len(g_members) >= 2:
                    cx = sum(sl_list[mi].ox for mi in g_members) / len(g_members)
                    cy = sum(sl_list[mi].oy for mi in g_members) / len(g_members)
                    for mi in g_members:
                        energy += 0.4 * cw * (abs(sl_list[mi].ox - cx) + abs(sl_list[mi].oy - cy))

            for grp_a, grp_b, min_gap in isolation_rules:
                pts_a = [xy for mi in grp_a for xy in sl_list[mi].pin_coords.values()]
                pts_b = [xy for mi in grp_b for xy in sl_list[mi].pin_coords.values()]
                if pts_a and pts_b:
                    ax0 = min(p[0] for p in pts_a)
                    ax1 = max(p[0] for p in pts_a)
                    ay0 = min(p[1] for p in pts_a)
                    ay1 = max(p[1] for p in pts_a)
                    bx0 = min(p[0] for p in pts_b)
                    bx1 = max(p[0] for p in pts_b)
                    by0 = min(p[1] for p in pts_b)
                    by1 = max(p[1] for p in pts_b)
                    bbox_gap = max(0, bx0 - ax1, ax0 - bx1) + max(0, by0 - ay1, ay0 - by1)
                    if bbox_gap >= min_gap:
                        continue
                    gap = min(abs(pa[0] - pb[0]) + abs(pa[1] - pb[1]) for pa in pts_a for pb in pts_b)
                    if gap < min_gap:
                        energy += 90.0 * (min_gap - gap)

            # 3.7b Bare pin-header alligator-clip spacing hard penalty (Chebyshev >= 3 grids)
            if len(header_comp_indices) >= 2:
                for hi_pos in range(len(header_comp_indices)):
                    hi = header_comp_indices[hi_pos]
                    nets_hi = header_pin_net[hi]
                    if not nets_hi:
                        continue
                    bare_hi = is_bare_clip_header[hi]
                    coords_hi = sl_list[hi].pin_coords
                    for hj_pos in range(hi_pos + 1, len(header_comp_indices)):
                        hj = header_comp_indices[hj_pos]
                        if not (bare_hi or is_bare_clip_header[hj]):
                            continue
                        nets_hj = header_pin_net[hj]
                        if not nets_hj:
                            continue
                        coords_hj = sl_list[hj].pin_coords
                        for lpa, (ax, ay) in coords_hi.items():
                            na = nets_hi.get(lpa)
                            if na is None:
                                continue
                            for lpb, (bx, by) in coords_hj.items():
                                nb = nets_hj.get(lpb)
                                if nb is None or nb == na:
                                    continue
                                cheb = max(abs(ax - bx), abs(ay - by))
                                if cheb < _BARE_HDR_MIN_CHEB:
                                    energy += 5000.0 * (_BARE_HDR_MIN_CHEB - cheb)

            # 3.7c Same-origin split bare-header soft pairing (MST 3..5 grids + same-edge alignment)
            if bare_header_sibling_groups:
                energy += _bare_header_sibling_mst_energy(
                    bare_header_sibling_groups, sl_list, edge_pref_by_idx
                )

            # 3.8 Grounding rules (split/single-point/star/forbidden)
            for gr in grounding_rules:
                if gr.topology in ("single_point_connection", "split_ground") and len(gr.ground_nets) >= 2:
                    g_coords: dict[str, list[tuple[int, int]]] = {}
                    g_bboxes: dict[str, tuple[int, int, int, int]] = {}
                    for gn in gr.ground_nets:
                        coords = [
                            sl_list[mi].pin_coords[lp]
                            for mi, lp in ground_net_comp_pins.get(gn, [])
                            if lp in sl_list[mi].pin_coords
                        ]
                        if coords:
                            g_coords[gn] = coords
                            g_bboxes[gn] = (
                                min(p[0] for p in coords),
                                min(p[1] for p in coords),
                                max(p[0] for p in coords),
                                max(p[1] for p in coords),
                            )
                    g_keys = list(g_coords.keys())
                    for i in range(len(g_keys)):
                        ax0, ay0, ax1, ay1 = g_bboxes[g_keys[i]]
                        ca_pts = g_coords[g_keys[i]]
                        for j in range(i + 1, len(g_keys)):
                            bx0, by0, bx1, by1 = g_bboxes[g_keys[j]]
                            if max(0, bx0 - ax1, ax0 - bx1) + max(0, by0 - ay1, ay0 - by1) >= 3:
                                continue
                            cb_pts = g_coords[g_keys[j]]
                            gap = min(abs(pa[0] - pb[0]) + abs(pa[1] - pb[1]) for pa in ca_pts for pb in cb_pts)
                            if gap < 3:
                                energy += 25.0 * (3 - gap)

                    # Pull 0-ohm tie resistor toward midpoint between ground centroids
                    for r_ref, r_nets in tie_resistors.items():
                        if r_ref in meta_by_refdes and len(r_nets & set(g_keys)) >= 2:
                            r_sl = sl_list[meta_by_refdes[r_ref].idx]
                            rx = sum(p[0] for p in r_sl.pin_coords.values()) / max(1, len(r_sl.pin_coords))
                            ry = sum(p[1] for p in r_sl.pin_coords.values()) / max(1, len(r_sl.pin_coords))
                            cents = [
                                (sum(p[0] for p in g_coords[gn]) / len(g_coords[gn]), sum(p[1] for p in g_coords[gn]) / len(g_coords[gn]))
                                for gn in r_nets
                                if gn in g_coords
                            ]
                            if len(cents) >= 2:
                                mx = sum(c[0] for c in cents) / len(cents)
                                my = sum(c[1] for c in cents) / len(cents)
                                energy += 2.5 * (abs(rx - mx) + abs(ry - my))

                    # Pull ground nets toward preferred connection points / anchor_pad
                    anchor_pts = [(p.x, p.y) for p in gr.preferred_connection_points]
                    for tnets, ap_xy in single_pad_anchors:
                        if tnets & set(g_keys):
                            anchor_pts.append(ap_xy)
                    if anchor_pts:
                        ax, ay = anchor_pts[0]
                        for coords in g_coords.values():
                            d_anchor = min(abs(px - ax) + abs(py - ay) for px, py in coords)
                            energy += 0.15 * d_anchor

                elif gr.topology == "star_ground" and gr.ground_nets:
                    gn = gr.ground_nets[0]
                    coords = [
                        sl_list[mi].pin_coords[lp]
                        for mi, lp in ground_net_comp_pins.get(gn, [])
                        if lp in sl_list[mi].pin_coords
                    ]
                    if coords:
                        cx = gr.preferred_connection_points[0].x if gr.preferred_connection_points else sum(p[0] for p in coords) / len(coords)
                        cy = gr.preferred_connection_points[0].y if gr.preferred_connection_points else sum(p[1] for p in coords) / len(coords)
                        for px, py in coords:
                            energy += 0.5 * (abs(px - cx) + abs(py - cy))

                for na, nb in gr.forbidden_connections:
                    ia, ib = net_idx_by_id.get(na), net_idx_by_id.get(nb)
                    if ia is None or ib is None:
                        continue
                    pa = [sl_list[mi].pin_coords[lp] for mi, lp in net_members_by_idx.get(ia, []) if lp in sl_list[mi].pin_coords]
                    pb = [sl_list[mi].pin_coords[lp] for mi, lp in net_members_by_idx.get(ib, []) if lp in sl_list[mi].pin_coords]
                    if pa and pb:
                        d_forb = min(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a in pa for b in pb)
                        if d_forb < 3:
                            energy += 40.0 * (3 - d_forb)

            # 3.9 Bounding-box compactness & floating test-point header hygiene
            if floating_indices and active_comp_indices:
                act_xs = [xy[0] for ai in active_comp_indices for xy in sl_list[ai].pin_coords.values()]
                act_ys = [xy[1] for ai in active_comp_indices for xy in sl_list[ai].pin_coords.values()]
                if act_xs:
                    ax0, ax1 = min(act_xs), max(act_xs)
                    ay0, ay1 = min(act_ys), max(act_ys)
                    for fi in floating_indices:
                        for px, py in sl_list[fi].pin_coords.values():
                            if ax0 - 1 <= px <= ax1 + 1 and ay0 - 1 <= py <= ay1 + 1:
                                energy += 10.0
                            dx_b = max(0, ax0 - px, px - ax1)
                            dy_b = max(0, ay0 - py, py - ay1)
                            energy += 0.8 * (dx_b + dy_b)
            if sl_list:
                all_x0 = min(sl.court_tuple[0] for sl in sl_list)
                all_y0 = min(sl.court_tuple[1] for sl in sl_list)
                all_x1 = max(sl.court_tuple[2] for sl in sl_list)
                all_y1 = max(sl.court_tuple[3] for sl in sl_list)
                board_area = max(1.0, board.board_size_mm.width_mm * board.board_size_mm.height_mm)
                bbox_ratio = max(0.0, (all_x1 - all_x0) * (all_y1 - all_y0)) / board_area
                if spacious_large:
                    if bbox_ratio < 0.52:
                        energy += 160.0 * (0.52 - bbox_ratio)
                        if bbox_ratio < 0.42:
                            energy += 550.0 * (0.42 - bbox_ratio)
                    elif bbox_ratio > 0.78:
                        energy += 15.0 * (bbox_ratio - 0.78)
                else:
                    comp_w = (
                        45.0
                        if strategy_profile == "compact"
                        else (
                            24.0
                            if multi_ic_horiz_band
                            else (50.0 if 10 <= len(metas) <= 18 else (38.0 if len(metas) <= 18 else 28.0))
                        )
                    )
                    energy += comp_w * bbox_ratio
                    if small_compact_board:
                        bw_g = max(0.0, (all_x1 - all_x0) / max(1e-6, board.pitch_mm))
                        bh_g = max(0.0, (all_y1 - all_y0) / max(1e-6, board.pitch_mm))
                        if strong_rail_strat:
                            energy += 0.35 * (bw_g + bh_g)
                        else:
                            energy += 1.6 * (bw_g + bh_g) + 0.14 * (bw_g * bh_g)

            # 3.10 Generic directed signal flow, DIP/IC orientation consistency, spine alignment, power corridors & passive tidiness
            if dip_rot_pen:
                for ci_d, pens_r in dip_rot_pen.items():
                    energy += pens_r[sl_list[ci_d].rot_idx]
            if ic_orient_pairs:
                for ua, ub in ic_orient_pairs:
                    if sl_list[ua].rot_idx != sl_list[ub].rot_idx:
                        energy += 900.0
            if need_sa_centers:
                comp_centers = [
                    (
                        sl.ox + metas[sl.comp_idx].rot_data[sl.var_idx][sl.rot_idx].center_dx,
                        sl.oy + metas[sl.comp_idx].rot_data[sl.var_idx][sl.rot_idx].center_dy,
                    )
                    for sl in sl_list
                ]
                if ic_align_w_eff > 0.0:
                    for ua, ub in ic_align_pairs:
                        ca_x, ca_y = comp_centers[ua]
                        cb_x, cb_y = comp_centers[ub]
                        energy += ic_align_w_eff * (abs(ca_y - cb_y) if flow_axis == "x" else abs(ca_x - cb_x))
                for u_fl, v_fl, fl_margin, fl_w in flow_ordered_pairs:
                    u_ax = comp_centers[u_fl][0] if flow_axis == "x" else comp_centers[u_fl][1]
                    v_ax = comp_centers[v_fl][0] if flow_axis == "x" else comp_centers[v_fl][1]
                    viol = u_ax - (v_ax - fl_margin)
                    if viol > 0.0:
                        energy += fl_w * viol
                if ic_flow_targets:
                    for ci_ft, tgt_ax in ic_flow_targets.items():
                        c_ax = comp_centers[ci_ft][0] if flow_axis == "x" else comp_centers[ci_ft][1]
                        dev_ft = abs(c_ax - tgt_ax) - 2.4
                        if dev_ft > 0.0:
                            energy += 28.0 * dev_ft
                if passive_kind:
                    dip_bbox: tuple[int, int, int, int] | None = None
                    if dip_ic_indices and flow_axis == "x":
                        d_xs = [xy[0] for ci_d in dip_ic_indices for xy in sl_list[ci_d].pin_coords.values()]
                        d_ys = [xy[1] for ci_d in dip_ic_indices for xy in sl_list[ci_d].pin_coords.values()]
                        if d_xs:
                            dip_bbox = (min(d_xs), min(d_ys), max(d_xs), max(d_ys))
                    for ci_p, p_kind in passive_kind.items():
                        sl_p = sl_list[ci_p]
                        pcx, pcy = comp_centers[ci_p]
                        p_vals = list(sl_p.pin_coords.values())
                        is_horiz_p = (len(p_vals) == 2 and p_vals[0][1] == p_vals[1][1])
                        is_vert_p = (len(p_vals) == 2 and p_vals[0][0] == p_vals[1][0])
                        if p_kind == "decoupling":
                            dec_info = decoupling_target.get(ci_p)
                            if dec_info is not None and flow_axis == "x" and strong_rail_strat:
                                tgt_ic_i, tgt_pins_d = dec_info
                                tgt_sl_d = sl_list[tgt_ic_i]
                                tcy_d = comp_centers[tgt_ic_i][1]
                                tpts_d = [tgt_sl_d.pin_coords[tp] for tp in tgt_pins_d if tp in tgt_sl_d.pin_coords]
                                if tpts_d:
                                    ty_pin = sum(p[1] for p in tpts_d) / len(tpts_d)
                                    if abs(ty_pin - tcy_d) >= 0.8:
                                        side_d = -1 if ty_pin < tcy_d else +1
                                        inward = ((ty_pin + 1.4 * side_d) - pcy) * side_d
                                        if inward > 0.0:
                                            energy += 34.0 * inward
                                        if not is_vert_p:
                                            energy += 8.0
                                        pg_lp_d = passive_pg_pin.get(ci_p)
                                        if pg_lp_d is not None and pg_lp_d in sl_p.pin_coords and is_vert_p:
                                            lps_p = metas[ci_p].logical_pins
                                            other_lp_d = lps_p[1] if lps_p[0] == pg_lp_d else lps_p[0]
                                            if other_lp_d in sl_p.pin_coords:
                                                if (sl_p.pin_coords[other_lp_d][1] - sl_p.pin_coords[pg_lp_d][1]) * side_d > 0:
                                                    energy -= 4.0
                        elif p_kind == "bulk_pg" and dip_bbox is not None:
                            dx0_d, dy0_d, dx1_d, dy1_d = dip_bbox
                            if len(dip_ic_indices) >= 2 and (dx0_d - 1.0 <= pcx <= dx1_d + 1.0) and (dy0_d - 1.0 <= pcy <= dy1_d + 1.0):
                                energy += 45.0
                            rs_b = passive_rail_side.get(ci_p, 0)
                            if rs_b == -1 and pcy > dy0_d - 1.0:
                                energy += 16.0 * (pcy - (dy0_d - 1.0))
                            elif rs_b == +1 and pcy < dy1_d + 1.0:
                                energy += 16.0 * ((dy1_d + 1.0) - pcy)
                            if strong_rail_strat and decoupling_guard_targets:
                                for tgt_ic_g, tgt_pins_g in decoupling_guard_targets:
                                    tgt_sl_g = sl_list[tgt_ic_g]
                                    tpts_g = [tgt_sl_g.pin_coords[tp] for tp in tgt_pins_g if tp in tgt_sl_g.pin_coords]
                                    if tpts_g:
                                        d_dg = min(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a in p_vals for b in tpts_g)
                                        if d_dg <= 2:
                                            energy += 85.0 * (3 - d_dg)
                            if strong_rail_strat and rs_b in power_edge_by_side and power_edge_by_side[rs_b]:
                                pwr_dists = [
                                    abs(pcx - comp_centers[pe_i][0]) + abs(pcy - comp_centers[pe_i][1])
                                    for pe_i in power_edge_by_side[rs_b]
                                ]
                                if pwr_dists:
                                    energy += 1.5 * min(pwr_dists)
                        elif p_kind == "shunt_pg" and strong_rail_strat and not (in_port_set & large_mod_set):
                            want_vert = (flow_axis == "x")
                            if (want_vert and not is_vert_p) or ((not want_vert) and not is_horiz_p):
                                energy += 5.5
                            rs_s = passive_rail_side.get(ci_p, 0)
                            pg_lp_s = passive_pg_pin.get(ci_p)
                            if flow_axis == "x" and rs_s != 0 and pg_lp_s in sl_p.pin_coords and is_vert_p:
                                lps_p = metas[ci_p].logical_pins
                                other_lp_s = lps_p[1] if lps_p[0] == pg_lp_s else lps_p[0]
                                if other_lp_s in sl_p.pin_coords and (sl_p.pin_coords[pg_lp_s][1] - sl_p.pin_coords[other_lp_s][1]) * rs_s > 0:
                                    energy -= 2.5
                        elif p_kind == "series_sig" and strong_rail_strat and not (in_port_set & large_mod_set):
                            want_horiz = (flow_axis == "x")
                            nb_pts_s: list[tuple[int, int]] = []
                            for ni_s in comp_nets[ci_p]:
                                for m2_s, lp2_s in net_members_by_idx[ni_s]:
                                    if m2_s != ci_p and lp2_s in sl_list[m2_s].pin_coords:
                                        nb_pts_s.append(sl_list[m2_s].pin_coords[lp2_s])
                            if len(nb_pts_s) >= 2:
                                nb_dx = max(p[0] for p in nb_pts_s) - min(p[0] for p in nb_pts_s)
                                nb_dy = max(p[1] for p in nb_pts_s) - min(p[1] for p in nb_pts_s)
                                if flow_axis == "x" and nb_dy >= nb_dx + 2:
                                    want_horiz = False
                                elif flow_axis == "y" and nb_dx >= nb_dy + 2:
                                    want_horiz = True
                            if (want_horiz and not is_horiz_p) or ((not want_horiz) and not is_vert_p):
                                energy += 4.5

            return energy

        def _count_slot_adj(sl: _PlacedSlot) -> tuple[int, float]:
            adj_c = 0
            d2_c = 0.0
            me_multi = is_multipin[sl.comp_idx]
            for lpin, (px, py) in sl.pin_coords.items():
                my_n = pin_net_idx.get((sl.comp_idx, lpin), -1)
                if my_n < 0:
                    continue
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    ax, ay = px + dx, py + dy
                    if 0 <= ax < board.cols and 0 <= ay < board.rows:
                        on = int(pin_net_grid[ay, ax])
                        if on >= 0 and on != my_n and int(pin_comp_grid[ay, ax]) != sl.comp_idx:
                            adj_c += 1
                for dx, dy in _diag_offsets:
                    ax, ay = px + dx, py + dy
                    if 0 <= ax < board.cols and 0 <= ay < board.rows:
                        on = int(pin_net_grid[ay, ax])
                        oc = int(pin_comp_grid[ay, ax])
                        if on >= 0 and on != my_n and oc >= 0 and oc != sl.comp_idx:
                            rm = rep_mult[sl.comp_idx] if rep_mult[sl.comp_idx] >= rep_mult[oc] else rep_mult[oc]
                            w_d = (min(ic_diag_weight, 5.5) if (sl.comp_idx, oc) in prox_pair_set else ic_diag_weight) if (me_multi or is_multipin[oc]) else passive_diag_weight
                            d2_c += rm * w_d
                for dx, dy in _ortho2_offsets:
                    ax, ay = px + dx, py + dy
                    if 0 <= ax < board.cols and 0 <= ay < board.rows:
                        on = int(pin_net_grid[ay, ax])
                        oc = int(pin_comp_grid[ay, ax])
                        if on >= 0 and on != my_n and oc >= 0 and oc != sl.comp_idx:
                            rm = rep_mult[sl.comp_idx] if rep_mult[sl.comp_idx] >= rep_mult[oc] else rep_mult[oc]
                            w_o = (min(ic_ortho2_weight, 1.5) if (sl.comp_idx, oc) in prox_pair_set else ic_ortho2_weight) if (me_multi or is_multipin[oc]) else passive_ortho2_weight
                            d2_c += rm * w_o
            return adj_c, d2_c

        zoned_possible_indices = [
            m.idx
            for m in metas
            if any(bool(rd.rot_solder_zones_local) for v_rots in m.rot_data for rd in v_rots)
        ]

        cur_adj_pairs = 0
        cur_d2_cost = 0.0
        for sl in cur_slots:
            a_c, d_c = _count_slot_adj(sl)
            cur_adj_pairs += a_c
            cur_d2_cost += d_c
        cur_adj_pairs //= 2
        cur_d2_cost *= 0.5
        cur_solder_blocks = _total_solder_blocks_fast(cur_slots, zoned_possible_indices)

        pin_net_list_sa = pin_net_grid.tolist()
        hole_occ_list_sa = hole_occ_grid.tolist()

        def _set_grid_slot(sl: _PlacedSlot, add: bool) -> None:
            nonlocal cur_adj_pairs, cur_d2_cost
            if not add:
                a_c, d_c = _count_slot_adj(sl)
                cur_adj_pairs -= a_c
                cur_d2_cost -= d_c
            c_idx = sl.comp_idx if add else -1
            for px, py in sl.phys_pts_xy.values():
                hole_occ_grid[py, px] = c_idx
                hole_occ_list_sa[py][px] = c_idx
            for lpin, (px, py) in sl.pin_coords.items():
                pin_comp_grid[py, px] = c_idx
                if add:
                    n_idx = pin_net_idx.get((sl.comp_idx, lpin), -1)
                    if n_idx >= 0:
                        pin_net_grid[py, px] = n_idx
                        pin_net_list_sa[py][px] = n_idx
                else:
                    pin_net_grid[py, px] = -1
                    pin_net_list_sa[py][px] = -1
            if add:
                a_c, d_c = _count_slot_adj(sl)
                cur_adj_pairs += a_c
                cur_d2_cost += d_c

        all_body_arr, body_own, all_keepout_arr, keepout_own = _rebuild_rect_arrays(cur_slots)
        court_arr_cache = gk.rect_tuples_to_array([sl.court_tuple for sl in cur_slots])
        cur_energy = _compute_energy(cur_slots)
        best_slots = [sl for sl in cur_slots]
        best_energy = cur_energy

        n_mov = len(movable_indices)
        max_steps = (
            min(3600, max(2200, 180 * n_mov))
            if 10 <= n_mov <= 18
            else (min(1400, max(900, 65 * n_mov)) if n_mov < 18 else (min(1500, 75 * n_mov) if n_mov < 25 else 1100))
        )
        t_start = 45.0 if 10 <= n_mov <= 18 else (24.0 if n_mov < 18 else (32.0 if n_mov < 25 else 30.0))
        t_end = 0.25
        cooling = (t_end / t_start) ** (1.0 / max(1, max_steps))
        temp = t_start
        if sa_max_steps is not None:
            max_steps = min(max_steps, sa_max_steps)

        sa_start = time.monotonic()
        sa_deadline = deadline
        if sa_budget_sec is not None:
            budget_dl = sa_start + sa_budget_sec
            sa_deadline = min(sa_deadline, budget_dl) if sa_deadline is not None else budget_dl
        sa_total_span = max(0.05, (sa_deadline - sa_start)) if sa_deadline is not None else 1.5
        sa_loop_dl = (sa_start + 0.84 * sa_total_span) if sa_deadline is not None else None

        def _best_swap_for_slot(
            ci: int,
            v_idx: int,
            phys_pts_xy: Mapping[str, tuple[int, int]],
            sl_list: Sequence[_PlacedSlot],
        ) -> int:
            swaps = metas[ci].swaps_per_var[v_idx]
            if len(swaps) <= 1:
                return 0
            lpins = metas[ci].logical_pins
            best_s = 0
            best_wl = float("inf")
            for s_idx, smap in enumerate(swaps[:24]):
                pcoords = _resolve_pin_coords(lpins, phys_pts_xy, smap)
                wl = 0.0
                for n_idx in comp_nets[ci]:
                    w = net_weight_by_idx[n_idx]
                    my_pts = [pcoords[lp] for m2, lp in net_members_by_idx[n_idx] if m2 == ci and lp in pcoords]
                    if not my_pts:
                        continue
                    for m2, lp2 in net_members_by_idx[n_idx]:
                        if m2 == ci:
                            continue
                        opt = sl_list[m2].pin_coords.get(lp2)
                        if opt is not None:
                            wl += w * min(abs(mp[0] - opt[0]) + abs(mp[1] - opt[1]) for mp in my_pts)
                if bare_only_multi_net_set and len(pcoords) >= 4:
                    my_p_set = set(pcoords.values())
                    for lp_b, (px_b, py_b) in pcoords.items():
                        ni_b = pin_net_idx.get((ci, lp_b), -1)
                        if ni_b in bare_only_multi_net_set:
                            # Prefer corner/end IC pins over interior pins flanked on both sides by foreign pins
                            flank_same_row = sum(
                                1 for ddx, ddy in ((1, 0), (-1, 0), (0, 1), (0, -1))
                                if (px_b + ddx, py_b + ddy) in my_p_set
                            )
                            if flank_same_row >= 2:
                                wl += 150.0
                if wl < best_wl:
                    best_wl = wl
                    best_s = s_idx
            return best_s

        # Weighted component sampling (bias toward high repulsion components)
        mov_weights = [1.0 + 0.8 * repulsion.get(metas[mi].comp.refdes, 0.0) for mi in movable_indices]

        for step in range(max_steps):
            if step & 31 == 0 and sa_loop_dl is not None and time.monotonic() >= sa_loop_dl:
                break

            roll = rng.random()
            if roll < 0.85 or n_mov < 2:
                # Single-component move (shift / jump / rotate / variant / pin-swap)
                ci = rng.choices(movable_indices, weights=mov_weights, k=1)[0]
                meta = metas[ci]
                old_sl = cur_slots[ci]

                new_v = old_sl.var_idx
                new_r = old_sl.rot_idx
                new_ox = old_sl.ox
                new_oy = old_sl.oy
                new_s = old_sl.swap_idx

                if roll < 0.38 and (comp_pin_links[ci] or prox_by_src.get(ci)):
                    # Pin-accurate connected-pin centroid guided move
                    wx_sum = 0.0
                    wy_sum = 0.0
                    w_tot = 0.0
                    for ob_idx, ob_lpin, lw in comp_pin_links[ci]:
                        oxy = cur_slots[ob_idx].pin_coords.get(ob_lpin)
                        if oxy is not None:
                            wx_sum += lw * oxy[0]
                            wy_sum += lw * oxy[1]
                            w_tot += lw
                    for _, tgt_idx, tgt_pins, _, prio in prox_by_src.get(ci, []):
                        tgt_sl = cur_slots[tgt_idx]
                        tpts = (
                            [tgt_sl.pin_coords[p] for p in tgt_pins if p in tgt_sl.pin_coords]
                            if tgt_pins
                            else list(tgt_sl.pin_coords.values())
                        )
                        for tx, ty in tpts:
                            pw = 4.0 * prio
                            wx_sum += pw * tx
                            wy_sum += pw * ty
                            w_tot += pw
                    if w_tot > 0.0:
                        new_r = rng.randrange(4)
                        nrd = meta.rot_data[new_v][new_r]
                        rad_c = (6 if spacious_large else 4) if len(meta.part.pins) >= 4 else (4 if spacious_large else 2)
                        new_ox = round(wx_sum / w_tot - nrd.center_dx) + rng.randint(-rad_c, rad_c)
                        new_oy = round(wy_sum / w_tot - nrd.center_dy) + rng.randint(-rad_c, rad_c)
                elif roll < 0.54:
                    # Local shift
                    shift_r = 4 if spacious_large else 3
                    new_ox += rng.randint(-shift_r, shift_r)
                    new_oy += rng.randint(-shift_r, shift_r)
                elif roll < 0.58:
                    # Global jump
                    rd = meta.rot_data[new_v][new_r]
                    if rd.x_lo <= rd.x_hi and rd.y_lo <= rd.y_hi:
                        new_ox = rng.randint(rd.x_lo, rd.x_hi)
                        new_oy = rng.randint(rd.y_lo, rd.y_hi)
                elif roll < 0.70:
                    # Center-preserving 90/180/270-deg rotation (+ optional +-1 nudge)
                    new_r = (old_sl.rot_idx + rng.choice((1, 2, 3))) % 4
                    old_rd = meta.rot_data[old_sl.var_idx][old_sl.rot_idx]
                    new_rd = meta.rot_data[new_v][new_r]
                    new_ox = old_sl.ox + round(old_rd.center_dx - new_rd.center_dx)
                    new_oy = old_sl.oy + round(old_rd.center_dy - new_rd.center_dy)
                    if rng.random() < 0.35:
                        new_ox += rng.randint(-1, 1)
                        new_oy += rng.randint(-1, 1)
                elif roll < 0.77:
                    # Center-preserving variant toggle (e.g. axial_flat_3/4/upright or radial compact_1grid)
                    if len(meta.variants) > 1:
                        new_v = rng.randrange(len(meta.variants))
                        new_s = 0
                        old_rd = meta.rot_data[old_sl.var_idx][old_sl.rot_idx]
                        new_rd = meta.rot_data[new_v][new_r]
                        new_ox = old_sl.ox + round(old_rd.center_dx - new_rd.center_dx)
                        new_oy = old_sl.oy + round(old_rd.center_dy - new_rd.center_dy)
                    else:
                        new_ox += rng.randint(-2, 2)
                        new_oy += rng.randint(-2, 2)
                else:
                    # Pin/subunit swap toggle
                    n_swaps = len(meta.swaps_per_var[new_v])
                    if n_swaps > 1:
                        new_s = rng.randrange(n_swaps)
                    else:
                        new_ox += rng.randint(-2, 2)
                        new_oy += rng.randint(-2, 2)

                rdata = meta.rot_data[new_v][new_r]
                _set_grid_slot(old_sl, False)
                other_b = all_body_arr[body_own != ci] if body_own.size else all_body_arr
                other_k = all_keepout_arr[keepout_own != ci] if keepout_own.size else all_keepout_arr
                chk = _check_slot_geometry(
                    new_ox,
                    new_oy,
                    rdata,
                    hole_occ_grid,
                    forbidden_grid,
                    other_b,
                    other_k,
                    board,
                    x_axes_mm,
                    y_axes_mm,
                )
                if chk is None:
                    _set_grid_slot(old_sl, True)
                    temp *= cooling
                    continue

                phys_pts_xy, body_tuples, court_tuple, keepout_tuple = chk
                if roll < 0.77 and len(meta.swaps_per_var[new_v]) > 1:
                    new_s = _best_swap_for_slot(ci, new_v, phys_pts_xy, cur_slots)
                swap_map = meta.swaps_per_var[new_v][new_s]
                pin_coords = _resolve_pin_coords(meta.logical_pins, phys_pts_xy, swap_map)
                if _violates_bare_header_clearance(ci, pin_coords, cur_slots, exclude_a=ci):
                    _set_grid_slot(old_sl, True)
                    temp *= cooling
                    continue
                new_sl = _PlacedSlot(
                    comp_idx=ci,
                    var_idx=new_v,
                    rot_idx=new_r,
                    ox=new_ox,
                    oy=new_oy,
                    swap_idx=new_s,
                    phys_pts_xy=phys_pts_xy,
                    pin_coords=pin_coords,
                    body_tuples=body_tuples,
                    court_tuple=court_tuple,
                    keepout_tuple=keepout_tuple,
                    solder_zones_mm=_translate_solder_zones_mm(
                        new_ox, new_oy, rdata, board, x_axes_mm, y_axes_mm
                    ),
                )
                old_solder_blocks = cur_solder_blocks
                if zoned_possible_indices:
                    old_sb_one = (
                        _count_slot_solder_blocks_fast(
                            old_sl, cur_slots, zoned_possible_indices, max_zone_pad_r
                        )
                        if old_solder_blocks > 0
                        else 0
                    )
                    cur_solder_blocks = (
                        old_solder_blocks
                        - old_sb_one
                        + _count_slot_solder_blocks_fast(
                            new_sl, cur_slots, zoned_possible_indices, max_zone_pad_r
                        )
                    )
                _set_grid_slot(new_sl, True)
                cur_slots[ci] = new_sl
                old_court_row = court_arr_cache[ci].copy()
                court_arr_cache[ci] = new_sl.court_tuple
                new_energy = _compute_energy(cur_slots)
                delta = new_energy - cur_energy
                if delta <= 0.0 or rng.random() < math.exp(-delta / max(temp, 1e-6)):
                    cur_energy = new_energy
                    all_body_arr, body_own, all_keepout_arr, keepout_own = _rebuild_rect_arrays(cur_slots)
                    if new_energy < best_energy:
                        best_energy = new_energy
                        best_slots = list(cur_slots)
                else:
                    _set_grid_slot(new_sl, False)
                    _set_grid_slot(old_sl, True)
                    cur_slots[ci] = old_sl
                    court_arr_cache[ci] = old_court_row
                    cur_solder_blocks = old_solder_blocks

            else:
                # Two-component swap move
                ca, cb = rng.sample(movable_indices, 2)
                ma, mb = metas[ca], metas[cb]
                old_a, old_b = cur_slots[ca], cur_slots[cb]

                _set_grid_slot(old_a, False)
                _set_grid_slot(old_b, False)
                excl = (body_own != ca) & (body_own != cb)
                other_b = all_body_arr[excl] if body_own.size else all_body_arr
                excl_k = (keepout_own != ca) & (keepout_own != cb)
                other_k = all_keepout_arr[excl_k] if keepout_own.size else all_keepout_arr

                # Place A near B's old origin (with small +-1 nudge)
                ra = ma.rot_data[old_a.var_idx][old_a.rot_idx]
                chk_a = None
                nudge_ox, nudge_oy = old_b.ox, old_b.oy
                for dx, dy in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
                    chk_a = _check_slot_geometry(
                        old_b.ox + dx,
                        old_b.oy + dy,
                        ra,
                        hole_occ_grid,
                        forbidden_grid,
                        other_b,
                        other_k,
                        board,
                        x_axes_mm,
                        y_axes_mm,
                    )
                    if chk_a is not None:
                        nudge_ox, nudge_oy = old_b.ox + dx, old_b.oy + dy
                        break

                if chk_a is None:
                    _set_grid_slot(old_a, True)
                    _set_grid_slot(old_b, True)
                    temp *= cooling
                    continue

                phys_a, body_a, court_a, ko_a = chk_a
                best_sa = _best_swap_for_slot(ca, old_a.var_idx, phys_a, cur_slots)
                swap_a = ma.swaps_per_var[old_a.var_idx][best_sa]
                pin_coords_a = _resolve_pin_coords(ma.logical_pins, phys_a, swap_a)
                if _violates_bare_header_clearance(ca, pin_coords_a, cur_slots, exclude_a=ca, exclude_b=cb):
                    _set_grid_slot(old_a, True)
                    _set_grid_slot(old_b, True)
                    temp *= cooling
                    continue
                new_a = _PlacedSlot(
                    comp_idx=ca,
                    var_idx=old_a.var_idx,
                    rot_idx=old_a.rot_idx,
                    ox=nudge_ox,
                    oy=nudge_oy,
                    swap_idx=best_sa,
                    phys_pts_xy=phys_a,
                    pin_coords=pin_coords_a,
                    body_tuples=body_a,
                    court_tuple=court_a,
                    keepout_tuple=ko_a,
                    solder_zones_mm=_translate_solder_zones_mm(
                        nudge_ox, nudge_oy, ra, board, x_axes_mm, y_axes_mm
                    ),
                )
                _set_grid_slot(new_a, True)

                b_with_a = np.vstack([other_b, gk.rect_tuples_to_array(body_a)]) if other_b.size else gk.rect_tuples_to_array(body_a)
                k_with_a = (
                    np.vstack([other_k, gk.rect_tuples_to_array([ko_a])])
                    if (ko_a is not None and other_k.size)
                    else (gk.rect_tuples_to_array([ko_a]) if ko_a is not None else other_k)
                )

                rb = mb.rot_data[old_b.var_idx][old_b.rot_idx]
                chk_b = None
                nudge_bx, nudge_by = old_a.ox, old_a.oy
                for dx, dy in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
                    chk_b = _check_slot_geometry(
                        old_a.ox + dx,
                        old_a.oy + dy,
                        rb,
                        hole_occ_grid,
                        forbidden_grid,
                        b_with_a,
                        k_with_a,
                        board,
                        x_axes_mm,
                        y_axes_mm,
                    )
                    if chk_b is not None:
                        nudge_bx, nudge_by = old_a.ox + dx, old_a.oy + dy
                        break

                if chk_b is None:
                    _set_grid_slot(new_a, False)
                    _set_grid_slot(old_a, True)
                    _set_grid_slot(old_b, True)
                    temp *= cooling
                    continue

                phys_b, body_b, court_b, ko_b = chk_b
                best_sb = _best_swap_for_slot(cb, old_b.var_idx, phys_b, cur_slots)
                swap_b = mb.swaps_per_var[old_b.var_idx][best_sb]
                pin_coords_b = _resolve_pin_coords(mb.logical_pins, phys_b, swap_b)
                if _violates_bare_header_clearance(
                    cb, pin_coords_b, cur_slots, exclude_a=ca, exclude_b=cb, extra_slot=new_a
                ):
                    _set_grid_slot(new_a, False)
                    _set_grid_slot(old_a, True)
                    _set_grid_slot(old_b, True)
                    temp *= cooling
                    continue
                new_b = _PlacedSlot(
                    comp_idx=cb,
                    var_idx=old_b.var_idx,
                    rot_idx=old_b.rot_idx,
                    ox=nudge_bx,
                    oy=nudge_by,
                    swap_idx=best_sb,
                    phys_pts_xy=phys_b,
                    pin_coords=pin_coords_b,
                    body_tuples=body_b,
                    court_tuple=court_b,
                    keepout_tuple=ko_b,
                    solder_zones_mm=_translate_solder_zones_mm(
                        nudge_bx, nudge_by, rb, board, x_axes_mm, y_axes_mm
                    ),
                )
                old_solder_blocks = cur_solder_blocks
                if zoned_possible_indices:
                    old_ab_sb = (
                        (
                            _count_slot_solder_blocks_fast(
                                old_a, cur_slots, zoned_possible_indices, max_zone_pad_r, exclude_b=cb
                            )
                            + _count_slot_solder_blocks_fast(
                                old_b, cur_slots, zoned_possible_indices, max_zone_pad_r, exclude_b=ca
                            )
                            + _count_pair_solder_blocks(
                                old_a.solder_zones_mm,
                                old_a.body_tuples,
                                old_b.solder_zones_mm,
                                old_b.body_tuples,
                            )
                        )
                        if old_solder_blocks > 0
                        else 0
                    )
                    new_ab_sb = (
                        _count_slot_solder_blocks_fast(
                            new_a, cur_slots, zoned_possible_indices, max_zone_pad_r, exclude_b=cb
                        )
                        + _count_slot_solder_blocks_fast(
                            new_b, cur_slots, zoned_possible_indices, max_zone_pad_r, exclude_b=ca
                        )
                        + _count_pair_solder_blocks(
                            new_a.solder_zones_mm,
                            new_a.body_tuples,
                            new_b.solder_zones_mm,
                            new_b.body_tuples,
                        )
                    )
                    cur_solder_blocks = old_solder_blocks - old_ab_sb + new_ab_sb
                _set_grid_slot(new_b, True)
                cur_slots[ca] = new_a
                cur_slots[cb] = new_b
                old_court_a = court_arr_cache[ca].copy()
                old_court_b = court_arr_cache[cb].copy()
                court_arr_cache[ca] = new_a.court_tuple
                court_arr_cache[cb] = new_b.court_tuple
                new_energy = _compute_energy(cur_slots)
                delta = new_energy - cur_energy
                if delta <= 0.0 or rng.random() < math.exp(-delta / max(temp, 1e-6)):
                    cur_energy = new_energy
                    all_body_arr, body_own, all_keepout_arr, keepout_own = _rebuild_rect_arrays(cur_slots)
                    if new_energy < best_energy:
                        best_energy = new_energy
                        best_slots = list(cur_slots)
                else:
                    _set_grid_slot(new_a, False)
                    _set_grid_slot(new_b, False)
                    _set_grid_slot(old_a, True)
                    _set_grid_slot(old_b, True)
                    cur_slots[ca] = old_a
                    cur_slots[cb] = old_b
                    court_arr_cache[ca] = old_court_a
                    court_arr_cache[cb] = old_court_b
                    cur_solder_blocks = old_solder_blocks

            temp *= cooling

        # Post-SA local coordinate-descent polish
        cur_slots = list(best_slots)
        hole_occ_grid.fill(-1)
        pin_net_grid.fill(-1)
        pin_comp_grid.fill(-1)
        for ry in range(board.rows):
            hole_occ_list_sa[ry] = [-1] * board.cols
            pin_net_list_sa[ry] = [-1] * board.cols
        cur_adj_pairs = 0
        cur_d2_cost = 0.0
        for sl in cur_slots:
            _set_grid_slot(sl, True)
        cur_solder_blocks = _total_solder_blocks_fast(cur_slots, zoned_possible_indices)
        all_body_arr, body_own, all_keepout_arr, keepout_own = _rebuild_rect_arrays(cur_slots)
        court_arr_cache = gk.rect_tuples_to_array([sl.court_tuple for sl in cur_slots])
        cur_energy = _compute_energy(cur_slots)

        for _ in range(1 if sa_max_steps is not None else 2):
            if sa_deadline is not None and time.monotonic() >= sa_deadline:
                break
            improved = False
            for ci in movable_indices:
                if sa_deadline is not None and time.monotonic() >= sa_deadline:
                    break
                meta = metas[ci]
                old_sl = cur_slots[ci]
                _set_grid_slot(old_sl, False)
                other_b = all_body_arr[body_own != ci] if body_own.size else all_body_arr
                other_k = all_keepout_arr[keepout_own != ci] if keepout_own.size else all_keepout_arr

                best_local_sl: _PlacedSlot | None = None
                best_local_e = cur_energy - 1e-6
                base_sb_ci = (
                    _count_slot_solder_blocks_fast(
                        old_sl, cur_slots, zoned_possible_indices, max_zone_pad_r
                    )
                    if (zoned_possible_indices and cur_solder_blocks > 0)
                    else 0
                )
                saved_solder_blocks = cur_solder_blocks
                best_local_sb = cur_solder_blocks

                old_rd_p = meta.rot_data[old_sl.var_idx][old_sl.rot_idx]
                cand_moves: list[tuple[int, int, int, int]] = []
                for r_idx in (old_sl.rot_idx, (old_sl.rot_idx + 1) % 4, (old_sl.rot_idx + 2) % 4, (old_sl.rot_idx + 3) % 4):
                    new_rd_p = meta.rot_data[old_sl.var_idx][r_idx]
                    ox_r = old_sl.ox + round(old_rd_p.center_dx - new_rd_p.center_dx)
                    oy_r = old_sl.oy + round(old_rd_p.center_dy - new_rd_p.center_dy)
                    for dx, dy in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
                        if not (r_idx == old_sl.rot_idx and dx == 0 and dy == 0):
                            cand_moves.append((old_sl.var_idx, r_idx, ox_r + dx, oy_r + dy))
                for alt_v in range(len(meta.variants)):
                    if alt_v != old_sl.var_idx:
                        new_rd_v = meta.rot_data[alt_v][old_sl.rot_idx]
                        cand_moves.append((
                            alt_v,
                            old_sl.rot_idx,
                            old_sl.ox + round(old_rd_p.center_dx - new_rd_v.center_dx),
                            old_sl.oy + round(old_rd_p.center_dy - new_rd_v.center_dy),
                        ))

                for v_idx, r_idx, nx_, ny_ in cand_moves:
                    rdata = meta.rot_data[v_idx][r_idx]
                    chk = _check_slot_geometry(
                        nx_, ny_, rdata, hole_occ_grid, forbidden_grid, other_b, other_k, board, x_axes_mm, y_axes_mm
                    )
                    if chk is None:
                        continue
                    phys_pts_xy, body_tuples, court_tuple, keepout_tuple = chk
                    s_idx = _best_swap_for_slot(ci, v_idx, phys_pts_xy, cur_slots)
                    swap_map = meta.swaps_per_var[v_idx][s_idx]
                    pin_coords = _resolve_pin_coords(meta.logical_pins, phys_pts_xy, swap_map)
                    if _violates_bare_header_clearance(ci, pin_coords, cur_slots, exclude_a=ci):
                        continue
                    cand_sl = _PlacedSlot(
                        comp_idx=ci,
                        var_idx=v_idx,
                        rot_idx=r_idx,
                        ox=nx_,
                        oy=ny_,
                        swap_idx=s_idx,
                        phys_pts_xy=phys_pts_xy,
                        pin_coords=pin_coords,
                        body_tuples=body_tuples,
                        court_tuple=court_tuple,
                        keepout_tuple=keepout_tuple,
                        solder_zones_mm=_translate_solder_zones_mm(
                            nx_, ny_, rdata, board, x_axes_mm, y_axes_mm
                        ),
                    )
                    if zoned_possible_indices:
                        cur_solder_blocks = (
                            saved_solder_blocks
                            - base_sb_ci
                            + _count_slot_solder_blocks_fast(
                                cand_sl, cur_slots, zoned_possible_indices, max_zone_pad_r
                            )
                        )
                    _set_grid_slot(cand_sl, True)
                    cur_slots[ci] = cand_sl
                    old_crow = court_arr_cache[ci].copy()
                    court_arr_cache[ci] = cand_sl.court_tuple
                    cand_e = _compute_energy(cur_slots)
                    _set_grid_slot(cand_sl, False)
                    court_arr_cache[ci] = old_crow
                    if cand_e < best_local_e:
                        best_local_e = cand_e
                        best_local_sl = cand_sl
                        best_local_sb = cur_solder_blocks
                    cur_solder_blocks = saved_solder_blocks

                if best_local_sl is not None:
                    _set_grid_slot(best_local_sl, True)
                    cur_slots[ci] = best_local_sl
                    court_arr_cache[ci] = best_local_sl.court_tuple
                    cur_solder_blocks = best_local_sb
                    all_body_arr, body_own, all_keepout_arr, keepout_own = _rebuild_rect_arrays(cur_slots)
                    cur_energy = best_local_e
                    improved = True
                else:
                    _set_grid_slot(old_sl, True)
                    cur_slots[ci] = old_sl
                    cur_solder_blocks = saved_solder_blocks
            if not improved:
                break

        final_slots = cur_slots
    else:
        final_slots = cur_slots

    placed_items = [_slot_to_placement_item(metas[sl.comp_idx], sl) for sl in final_slots]
    return PlacementResult(placements=placed_items)
