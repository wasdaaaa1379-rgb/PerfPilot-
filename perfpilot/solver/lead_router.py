"""Factory long-lead bottom-side direct folding planner (Lead-Routing, 1..8 grids)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from perfpilot import geometry_kernel as gk
from perfpilot.drc.grid_state import count_path_bends
from perfpilot.models.common import GridPoint
from perfpilot.models.constraints import CraftPreferences
from perfpilot.models.layout import BentLeadBridge, BottomBareTrace, PlacementItem
from perfpilot.models.netlist import CanonicalNetlist
from perfpilot.models.parts import FootprintDef


def _compress_ortho(pts: Sequence[GridPoint]) -> list[GridPoint]:
    if len(pts) <= 2:
        return list(pts)
    out: list[GridPoint] = [pts[0]]
    for i in range(1, len(pts) - 1):
        prev_pt = out[-1]
        cur_pt = pts[i]
        nxt_pt = pts[i + 1]
        dx1, dy1 = cur_pt.x - prev_pt.x, cur_pt.y - prev_pt.y
        dx2, dy2 = nxt_pt.x - cur_pt.x, nxt_pt.y - cur_pt.y
        if (dx1 == 0 and dx2 == 0) or (dy1 == 0 and dy2 == 0):
            continue
        out.append(cur_pt)
    if pts[-1] != out[-1]:
        out.append(pts[-1])
    return out


def promote_traces_to_bent_leads(
    bare_traces: Sequence[BottomBareTrace],
    placements: Sequence[PlacementItem],
    netlist: CanonicalNetlist,
    footprints: Mapping[str, FootprintDef],
    craft: CraftPreferences,
    occupied_holes: set[tuple[int, int]],
) -> tuple[list[BottomBareTrace], list[BentLeadBridge]]:
    """Upgrade eligible short/medium bare traces originating at bendable component pins into BentLeadBridges.

    A trace can be realized by folding the component's own 25-28mm factory lead when:
    1. craft.allow_bent_lead_reuse is True.
    2. Either start_pad or end_pad is a component pin whose footprint has allow_bent_lead=True,
       and that (refdes, physical_pin) has not already been bent.
    3. Grid Manhattan path length is in [1, effective_max_bent_lead_grids] (up to 6..8 grids)
       and orthogonal bend count <= 2.
    4. Intermediate grid points path[1:-1] do not cross any occupied mechanical hole
       (preventing sequence_conflict blocking uninserted pins or jumper holes) and have no
       T-junction branch shared with other bare traces at intermediate cells.
    """
    if not craft.allow_bent_lead_reuse:
        return list(bare_traces), []

    comp_by_refdes = {c.refdes: c for c in netlist.components}
    # Map pad (x, y) -> (refdes, physical_pin, max_grids, lead_diam_mm, min_bend_r_mm)
    bendable_pin_at: dict[tuple[int, int], tuple[str, str, int, float, float]] = {}
    any_pin_at: dict[tuple[int, int], str] = {}

    for pl in placements:
        comp = comp_by_refdes.get(pl.refdes)
        if comp is None or comp.footprint_id not in footprints:
            continue
        fp = footprints[comp.footprint_id]
        variant = next((v for v in fp.mounting_variants if v.variant_id == pl.variant_id), None)
        if variant is None:
            continue
        phys_by_id = {p.physical_pin: p for p in variant.pins}
        for lpin, pt in pl.pin_grid_map.items():
            ppin = pl.pin_swap_map.get(lpin, lpin)
            any_pin_at[(pt.x, pt.y)] = f"{pl.refdes}.{ppin}"
            if not fp.allow_bent_lead:
                continue
            fp_max = fp.max_bent_lead_grids if fp.max_bent_lead_grids is not None else 2
            if craft.max_bent_lead_grids_override is not None:
                eff_max = min(fp_max, craft.max_bent_lead_grids_override)
            else:
                eff_max = fp_max
            if eff_max <= 0:
                continue
            spec = phys_by_id.get(ppin)
            ld = spec.lead_diameter_mm if spec is not None else 0.6
            br_mm = fp.min_lead_bend_radius_mm if fp.min_lead_bend_radius_mm is not None else 1.0
            bendable_pin_at[(pt.x, pt.y)] = (pl.refdes, ppin, eff_max, ld, br_mm)

    # Count how many trace endpoints/interiors touch each cell per net to avoid breaking T-junctions
    cell_touch_count: dict[tuple[int, int], int] = {}
    for tr in bare_traces:
        for pt in gk.expand_ortho_grid_path(tr.path_points):
            key = (pt.x, pt.y)
            cell_touch_count[key] = cell_touch_count.get(key, 0) + 1

    used_sources: set[tuple[str, str]] = set()
    kept_traces: list[BottomBareTrace] = []
    bridges: list[BentLeadBridge] = []
    bridge_seq = 1

    # Prefer shorter traces first so tight neighbor bridges claim their pins cleanly
    indexed_traces = list(enumerate(bare_traces))
    indexed_traces.sort(key=lambda item: len(gk.expand_ortho_grid_path(item[1].path_points)))

    promoted_indices: set[int] = set()
    promoted_by_idx: dict[int, BentLeadBridge] = {}

    for idx, tr in indexed_traces:
        # Keep safe 1-grid solder bridges directly as solder bridges (do not force-fold into 1-grid bent leads)
        if tr.routing_method == "solder_bridge":
            continue
        expanded = gk.expand_ortho_grid_path(tr.path_points)
        if len(expanded) < 2:
            continue
        grid_len = len(expanded) - 1
        if grid_len < 1 or grid_len > 8:
            continue

        # Reject non-monotonic U-turn / C-shaped detours and multi-bend mosquito-coil paths:
        # factory bent leads should stay straight (0 bends) or a clean single 90-degree L-bend (1 bend)
        # with zero unnecessary detour beyond Manhattan distance.
        manhattan_dist = abs(expanded[-1].x - expanded[0].x) + abs(expanded[-1].y - expanded[0].y)
        if grid_len > manhattan_dist:
            continue

        bends = count_path_bends(_compress_ortho(expanded))
        if bends > 1:
            continue

        interiors = [(p.x, p.y) for p in expanded[1:-1]]
        # Intermediate waypoints cannot cross any occupied hole or shared T-junction
        if any(xy in occupied_holes or cell_touch_count.get(xy, 0) > 1 for xy in interiors):
            continue

        start_xy = (expanded[0].x, expanded[0].y)
        end_xy = (expanded[-1].x, expanded[-1].y)

        chosen_dir: tuple[tuple[str, str, int, float, float], list[GridPoint]] | None = None
        for src_xy, ordered_pts in ((start_xy, expanded), (end_xy, list(reversed(expanded)))):
            cand_pin = bendable_pin_at.get(src_xy)
            if cand_pin is None:
                continue
            refdes, ppin, eff_max, ld, br_mm = cand_pin
            if (refdes, ppin) in used_sources:
                continue
            if grid_len > eff_max:
                continue
            # Source pad itself must not be an intermediate hub with >= 2 other bare traces
            # unless this lead is simply folding out of its own pin (touch_count == 1)
            if cell_touch_count.get(src_xy, 0) > 1:
                continue
            chosen_dir = (cand_pin, _compress_ortho(ordered_pts))
            break

        if chosen_dir is None:
            continue

        (refdes, ppin, _eff_max, ld, br_mm), comp_pts = chosen_dir
        target_pt = comp_pts[-1]
        target_pin_str = any_pin_at.get((target_pt.x, target_pt.y))
        used_sources.add((refdes, ppin))
        promoted_indices.add(idx)
        promoted_by_idx[idx] = BentLeadBridge(
            bridge_id=f"bl_{bridge_seq:04d}",
            net_id=tr.net_id,
            source_refdes=refdes,
            source_physical_pin=ppin,
            target_pad=target_pt,
            target_refdes_pin=target_pin_str,
            path_points=comp_pts,
            lead_diameter_mm=ld,
            min_bend_radius_mm=br_mm,
            bend_length_grids=grid_len,
        )
        bridge_seq += 1

    for idx, tr in enumerate(bare_traces):
        if idx in promoted_indices:
            bridges.append(promoted_by_idx[idx])
        else:
            kept_traces.append(tr)

    return kept_traces, bridges
