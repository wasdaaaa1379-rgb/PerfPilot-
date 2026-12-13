"""7-layer grid router (bottom_bare, bent_lead, top_insulated, bottom_insulated) for PerfPilot (M4)."""

from __future__ import annotations

import heapq
from collections.abc import Sequence

import networkx as nx

from perfpilot import geometry_kernel as gk
from perfpilot.drc.checks import _segment_intersects_rect_mm, _segments_cross_at_non_shared_terminal
from perfpilot.drc.grid_state import expand_routing_to_segments
from perfpilot.models.board import BoardSpec
from perfpilot.models.common import GridPoint, RectMM
from perfpilot.models.layout import (
    BendInfo,
    BentLeadBridge,
    BottomBareTrace,
    BottomInsulatedWire,
    NetTieRealization,
    PhysicalSegment,
    PlacementItem,
    RoutingSolution,
    StrategyProfile,
    TestPointPad,
    TopInsulatedJumper,
    UnroutedNet,
    WireTerminal,
)
from perfpilot.models.netlist import NetDef
from perfpilot.models.project import ProjectDocument

_DIRS = ((1, 0), (-1, 0), (0, 1), (0, -1))


def _expand_ortho_points(waypoints: Sequence[GridPoint]) -> list[GridPoint]:
    if not waypoints:
        return []
    pts = [waypoints[0]]
    for i in range(len(waypoints) - 1):
        a, b = waypoints[i], waypoints[i + 1]
        dx = 0 if b.x == a.x else (1 if b.x > a.x else -1)
        dy = 0 if b.y == a.y else (1 if b.y > a.y else -1)
        cx, cy = a.x, a.y
        while (cx, cy) != (b.x, b.y):
            cx += dx
            cy += dy
            pts.append(GridPoint(x=cx, y=cy))
    return pts


def _compress_ortho_waypoints(points: Sequence[GridPoint]) -> list[GridPoint]:
    if len(points) <= 2:
        return list(points)
    out = [points[0]]
    for i in range(1, len(points) - 1):
        p_prev, p_cur, p_next = out[-1], points[i], points[i + 1]
        dx1, dy1 = p_cur.x - p_prev.x, p_cur.y - p_prev.y
        dx2, dy2 = p_next.x - p_cur.x, p_next.y - p_cur.y
        if (dx1 == 0 and dx2 == 0) or (dy1 == 0 and dy2 == 0):
            continue
        out.append(p_cur)
    out.append(points[-1])
    return out


def _astar_bottom_bare_multi(
    sources: Sequence[GridPoint],
    targets: set[GridPoint],
    net_id: str,
    board: BoardSpec,
    bare_pad_net: dict[GridPoint, str],
    exempt_anchors: dict[GridPoint, set[str]],
    solder_att_count: dict[GridPoint, int],
) -> tuple[GridPoint, GridPoint, list[GridPoint]] | None:
    """Multi-source, multi-target orthogonal A* on bottom_bare."""
    if not sources or not targets:
        return None

    def _allowed(pt: GridPoint) -> bool:
        if not (0 <= pt.x < board.cols and 0 <= pt.y < board.rows):
            return False
        owner = bare_pad_net.get(pt)
        if owner is None or owner == net_id:
            return True
        if pt in exempt_anchors and net_id in exempt_anchors[pt] and owner in exempt_anchors[pt]:
            return True
        return False

    target_list = [t for t in targets if _allowed(t)]
    if not target_list:
        return None
    target_set = set(target_list)

    def _h(pt: GridPoint) -> int:
        return min(abs(pt.x - t.x) + abs(pt.y - t.y) for t in target_list)

    heap: list[tuple[float, float, int, int, int]] = []
    best_g: dict[tuple[int, int, int], float] = {}
    parent: dict[tuple[int, int, int], tuple[int, int, int] | None] = {}
    origin_src: dict[tuple[int, int, int], GridPoint] = {}

    for src in sources:
        if not _allowed(src):
            continue
        if src in target_set:
            return src, src, [src, src]
        g0 = 2.0 * solder_att_count.get(src, 0)
        key = (src.x, src.y, -1)
        if g0 < best_g.get(key, float("inf")):
            best_g[key] = g0
            parent[key] = None
            origin_src[key] = src
            heapq.heappush(heap, (g0 + _h(src), g0, src.x, src.y, -1))

    while heap:
        _, g, x, y, d_prev = heapq.heappop(heap)
        cur_pt = GridPoint(x=x, y=y)
        if cur_pt in target_set:
            path: list[GridPoint] = []
            cur: tuple[int, int, int] | None = (x, y, d_prev)
            src_pt = origin_src[(x, y, d_prev)]
            while cur is not None:
                path.append(GridPoint(x=cur[0], y=cur[1]))
                cur = parent[cur]
            path.reverse()
            return src_pt, cur_pt, _compress_ortho_waypoints(path)

        if g > best_g.get((x, y, d_prev), float("inf")) + 1e-9:
            continue

        src_pt = origin_src[(x, y, d_prev)]
        for d_idx, (dx, dy) in enumerate(_DIRS):
            nx_, ny_ = x + dx, y + dy
            npt = GridPoint(x=nx_, y=ny_)
            if not _allowed(npt):
                continue

            step_cost = 1.0
            if d_prev != -1 and d_prev != d_idx:
                step_cost += 0.4

            if npt not in target_set:
                for adx, ady in _DIRS:
                    apt = GridPoint(x=nx_ + adx, y=ny_ + ady)
                    aowner = bare_pad_net.get(apt)
                    if aowner is not None and aowner != net_id:
                        step_cost += 3.0
                        break

            ng = g + step_cost
            state_key = (nx_, ny_, d_idx)
            if ng < best_g.get(state_key, float("inf")) - 1e-9:
                best_g[state_key] = ng
                parent[state_key] = (x, y, d_prev)
                origin_src[state_key] = src_pt
                heapq.heappush(heap, (ng + _h(npt), ng, nx_, ny_, d_idx))

    return None


def _make_dummy_ok_segment(
    wire_id: str, net_id: str, waypoints: list[GridPoint], height_mm: float = 0.55
) -> PhysicalSegment:
    return PhysicalSegment(
        segment_id=f"tmp_{wire_id}",
        source_routing_id=wire_id,
        net_id=net_id,
        layer="bottom_insulated",
        start_terminal=WireTerminal(
            routing_id=wire_id,
            net_id=net_id,
            termination_mode="bottom_pad_surface",
            coord=waypoints[0],
            wire_diameter_mm=height_mm,
        ),
        end_terminal=WireTerminal(
            routing_id=wire_id,
            net_id=net_id,
            termination_mode="bottom_pad_surface",
            coord=waypoints[-1],
            wire_diameter_mm=height_mm,
        ),
        waypoints=waypoints,
        width_or_diameter_mm=height_mm,
        height_mm=height_mm,
        stack_order=0,
        is_insulated=True,
        bend_info=BendInfo(bend_count=0, min_bend_radius_mm=1.0),
        required_clearance_mm=0.0,
    )


def _ok_wire_stack_valid(
    cand_waypoints: list[GridPoint],
    net_id: str,
    existing_ok_segs: Sequence[PhysicalSegment],
    board: BoardSpec,
    max_stack: int,
    max_height_mm: float,
) -> tuple[bool, int]:
    """Validate insulated OK-wire stacking per crossing point matching Layer 1 DRC."""
    cand_seg = _make_dummy_ok_segment("cand", net_id, cand_waypoints, height_mm=0.55)
    crossing_points: dict[GridPoint, list[PhysicalSegment]] = {}
    cross_count = 0
    for seg in existing_ok_segs:
        pt = _segments_cross_at_non_shared_terminal(cand_seg, seg, board)
        if pt is not None:
            cross_count += 1
            crossing_points.setdefault(pt, []).append(seg)
    if not crossing_points:
        return True, 0

    for pt, segs in crossing_points.items():
        # Include any existing wire that also passes through pt (within 0.001mm of pt)
        if 1 + len(segs) > max_stack:
            return False, cross_count
        if 0.55 + sum(s.height_mm for s in segs) > max_height_mm + 1e-6:
            return False, cross_count
    return True, cross_count


def _astar_ok_wire_multi(
    sources: Sequence[GridPoint],
    targets: set[GridPoint],
    ok_cell_count: dict[GridPoint, int],
    pin_owner: dict[GridPoint, tuple[str, str]],
    net_terminals_set: set[GridPoint],
    solder_att_count: dict[GridPoint, int],
    board: BoardSpec,
    max_stack: int,
) -> tuple[GridPoint, GridPoint, list[GridPoint]] | None:
    """Multi-source, multi-target orthogonal A* for bottom_insulated OK wire."""
    if not sources or not targets:
        return None
    target_list = list(targets)

    def _h(pt: GridPoint) -> int:
        return min(abs(pt.x - t.x) + abs(pt.y - t.y) for t in target_list)

    heap: list[tuple[float, float, int, int, int]] = []
    best_g: dict[tuple[int, int, int], float] = {}
    parent: dict[tuple[int, int, int], tuple[int, int, int] | None] = {}
    origin_src: dict[tuple[int, int, int], GridPoint] = {}

    for src in sources:
        g0 = 2.0 * solder_att_count.get(src, 0)
        key = (src.x, src.y, -1)
        if g0 < best_g.get(key, float("inf")):
            best_g[key] = g0
            parent[key] = None
            origin_src[key] = src
            heapq.heappush(heap, (g0 + _h(src), g0, src.x, src.y, -1))

    while heap:
        _, g, x, y, d_prev = heapq.heappop(heap)
        cur_pt = GridPoint(x=x, y=y)
        if cur_pt in targets:
            path: list[GridPoint] = []
            cur: tuple[int, int, int] | None = (x, y, d_prev)
            src_pt = origin_src[(x, y, d_prev)]
            while cur is not None:
                path.append(GridPoint(x=cur[0], y=cur[1]))
                cur = parent[cur]
            path.reverse()
            return src_pt, cur_pt, _compress_ortho_waypoints(path)

        if g > best_g.get((x, y, d_prev), float("inf")) + 1e-9:
            continue

        src_pt = origin_src[(x, y, d_prev)]
        for d_idx, (dx, dy) in enumerate(_DIRS):
            nx_, ny_ = x + dx, y + dy
            if not (0 <= nx_ < board.cols and 0 <= ny_ < board.rows):
                continue
            npt = GridPoint(x=nx_, y=ny_)
            cnt = ok_cell_count.get(npt, 0)
            if npt not in targets and cnt >= max_stack:
                continue

            step_cost = 1.0
            if d_prev != -1 and d_prev != d_idx:
                step_cost += 0.3
            if npt not in targets:
                if cnt > 0:
                    step_cost += 45.0 * cnt
                if npt in pin_owner and npt not in net_terminals_set:
                    step_cost += 20.0

            ng = g + step_cost
            state_key = (nx_, ny_, d_idx)
            if ng < best_g.get(state_key, float("inf")) - 1e-9:
                best_g[state_key] = ng
                parent[state_key] = (x, y, d_prev)
                origin_src[state_key] = src_pt
                heapq.heappush(heap, (ng + _h(npt), ng, nx_, ny_, d_idx))
    return None


def _find_ok_wire_multi(
    sources: Sequence[GridPoint],
    targets: set[GridPoint],
    net_id: str,
    existing_ok_segs: Sequence[PhysicalSegment],
    ok_cell_count: dict[GridPoint, int],
    pin_owner: dict[GridPoint, tuple[str, str]],
    net_terminals_set: set[GridPoint],
    solder_att_count: dict[GridPoint, int],
    board: BoardSpec,
    max_stack: int,
    max_height_mm: float,
) -> tuple[GridPoint, GridPoint, list[GridPoint]] | None:
    # 1. Quick 0-crossing L-bend check for nearest (src, dst) pairs
    pair_list = sorted(
        ((solder_att_count.get(s, 0), gk.manhattan_distance(s, t), s, t) for s in sources for t in targets),
        key=lambda x: (x[0], x[1]),
    )
    for _, _, src, dst in pair_list[:8]:
        l_cands = (
            [[src, dst]]
            if (src.x == dst.x or src.y == dst.y)
            else [[src, GridPoint(x=dst.x, y=src.y), dst], [src, GridPoint(x=src.x, y=dst.y), dst]]
        )
        for wps in l_cands:
            ok, cross_cnt = _ok_wire_stack_valid(
                wps, net_id, existing_ok_segs, board, max_stack, max_height_mm
            )
            if ok and cross_cnt == 0:
                expanded = _expand_ortho_points(wps)
                if not any(
                    pt in pin_owner and pt not in net_terminals_set and pt != src and pt != dst
                    for pt in expanded
                ):
                    return src, dst, wps

    # 2. Multi-source orthogonal A* avoiding existing OK wires and other-net pins
    astar_res = _astar_ok_wire_multi(
        sources, targets, ok_cell_count, pin_owner, net_terminals_set, solder_att_count, board, max_stack
    )
    if astar_res is not None:
        src_pt, dst_pt, wps = astar_res
        if len(wps) >= 2:
            ok, _ = _ok_wire_stack_valid(
                wps, net_id, existing_ok_segs, board, max_stack, max_height_mm
            )
            if ok:
                return src_pt, dst_pt, wps

    # 3. Fallback to any valid L/Z-bend within stack limits
    for _, _, src, dst in pair_list[:12]:
        cands: list[list[GridPoint]] = []
        if src.x == dst.x or src.y == dst.y:
            cands.append([src, dst])
        else:
            cands.append([src, GridPoint(x=dst.x, y=src.y), dst])
            cands.append([src, GridPoint(x=src.x, y=dst.y), dst])
            for offset in (1, -1, 2, -2, 4, -4):
                mx = src.x + offset
                if 0 <= mx < board.cols:
                    cands.append([src, GridPoint(x=mx, y=src.y), GridPoint(x=mx, y=dst.y), dst])
                my = src.y + offset
                if 0 <= my < board.rows:
                    cands.append([src, GridPoint(x=src.x, y=my), GridPoint(x=dst.x, y=my), dst])
        for wps in cands:
            wps_clean = _compress_ortho_waypoints(wps)
            if len(wps_clean) < 2:
                continue
            ok, _ = _ok_wire_stack_valid(
                wps_clean, net_id, existing_ok_segs, board, max_stack, max_height_mm
            )
            if ok:
                return src, dst, wps_clean

    return None


def route_board(
    project: ProjectDocument,
    placements: Sequence[PlacementItem],
    strategy_profile: StrategyProfile = "easy_solder",
    seed: int = 42,
) -> RoutingSolution:
    """Route all nets onto the 7-layer perfboard model."""
    board = project.board
    netlist = project.netlist
    craft = project.constraints.craft_preferences
    max_att = board.solder_joint_max_attachments

    placement_by_refdes = {pl.refdes: pl for pl in placements}
    comp_by_refdes = {c.refdes: c for c in netlist.components}
    net_rules = {r.net_id: r for r in project.constraints.net_routing_rules}

    hole_occupied: set[GridPoint] = set(board.mounting_holes)
    bare_pad_net: dict[GridPoint, str] = {}
    solder_att_count: dict[GridPoint, int] = {}
    pin_owner: dict[GridPoint, tuple[str, str]] = {}

    flush_or_adj_rects: list[RectMM] = []
    for pl in placements:
        comp = comp_by_refdes.get(pl.refdes)
        if comp and comp.footprint_id in project.footprints:
            fp = project.footprints[comp.footprint_id]
            if fp.is_flush_mounted or fp.is_adjustable:
                flush_or_adj_rects.extend(pl.occupied_body_rects_mm)
        for lpin, pt in pl.pin_grid_map.items():
            hole_occupied.add(pt)
            solder_att_count[pt] = 1
            ppin = pl.pin_swap_map.get(lpin, lpin)
            pin_owner[pt] = (pl.refdes, ppin)

    net_terminals: dict[str, list[GridPoint]] = {}
    for net in netlist.nets:
        pts: list[GridPoint] = []
        for node in net.nodes:
            pl = placement_by_refdes.get(node.refdes)
            if pl and node.logical_pin in pl.pin_grid_map:
                pt = pl.pin_grid_map[node.logical_pin]
                bare_pad_net[pt] = net.net_id
                if pt not in pts:
                    pts.append(pt)
        net_terminals[net.net_id] = pts

    net_tie_realizations: list[NetTieRealization] = []
    exempt_anchors: dict[GridPoint, set[str]] = {}
    for tie in netlist.net_ties:
        if not tie.confirmed_by_user:
            continue
        if tie.implementation == "zero_ohm_resistor":
            net_tie_realizations.append(
                NetTieRealization(
                    tie_id=tie.tie_id,
                    implementation="zero_ohm_resistor",
                    bound_resistor_refdes=tie.bound_resistor_refdes,
                )
            )
        elif tie.implementation == "single_pad_bridge":
            anchor = tie.anchor_pad
            if anchor is None or not gk.is_in_bounds(anchor, board) or anchor in hole_occupied:
                all_pts = [pt for nid in tie.connected_nets for pt in net_terminals.get(nid, [])]
                cx = round(sum(p.x for p in all_pts) / max(1, len(all_pts)))
                cy = round(sum(p.y for p in all_pts) / max(1, len(all_pts)))
                anchor = next(
                    (
                        GridPoint(x=x, y=y)
                        for r in range(max(board.cols, board.rows))
                        for x in range(max(0, cx - r), min(board.cols, cx + r + 1))
                        for y in range(max(0, cy - r), min(board.rows, cy + r + 1))
                        if GridPoint(x=x, y=y) not in hole_occupied
                    ),
                    GridPoint(x=0, y=0),
                )
            exempt_anchors[anchor] = set(tie.connected_nets)
            for nid in tie.connected_nets:
                pts = net_terminals.setdefault(nid, [])
                if anchor not in pts:
                    pts.append(anchor)
            net_tie_realizations.append(
                NetTieRealization(
                    tie_id=tie.tie_id,
                    implementation="single_pad_bridge",
                    pad=anchor,
                )
            )

    class_prio = {
        "analog_sensitive": 0,
        "high_freq": 1,
        "power": 2,
        "ground": 3,
        "digital": 4,
        "signal": 5,
    }

    def _net_sort_key(n: NetDef) -> tuple[int, int, str]:
        pts = net_terminals.get(n.net_id, [])
        span = 0
        if len(pts) >= 2:
            xs = [p.x for p in pts]
            ys = [p.y for p in pts]
            span = (max(xs) - min(xs)) + (max(ys) - min(ys))
        return (class_prio.get(n.net_class, 5), span, n.net_id)

    routable_nets = [n for n in netlist.nets if len(net_terminals.get(n.net_id, [])) >= 2]
    routable_nets.sort(key=_net_sort_key)

    bare_traces: list[BottomBareTrace] = []
    bent_bridges: list[BentLeadBridge] = []
    top_jumpers: list[TopInsulatedJumper] = []
    bottom_ok_wires: list[BottomInsulatedWire] = []
    existing_ok_segs: list[PhysicalSegment] = []
    ok_cell_count: dict[GridPoint, int] = {}
    existing_top_segs: list[PhysicalSegment] = []
    unrouted_nets: list[UnroutedNet] = []

    trace_seq = 0
    ok_seq = 0
    jp_seq = 0

    for net in routable_nets:
        terminals = list(net_terminals[net.net_id])
        if len(terminals) < 2:
            continue
        net_terminals_set = set(terminals)

        rule = net_rules.get(net.net_id)
        allow_ok = craft.allow_bottom_insulated_wire and not (rule and rule.forbid_bottom_ok_wire)
        allow_top = not (rule and rule.forbid_top_jumper)

        connected: list[GridPoint] = [terminals[0]]
        remaining = list(terminals[1:])
        failed_pts: list[GridPoint] = []

        while remaining:
            elig_sources = [s for s in connected if solder_att_count.get(s, 0) < max_att]
            elig_targets = {t for t in remaining if solder_att_count.get(t, 0) < max_att}
            if not elig_sources or not elig_targets:
                failed_pts.extend(remaining)
                break

            # Layer 1: Multi-source/multi-target bottom_bare A*
            bare_res = _astar_bottom_bare_multi(
                elig_sources,
                elig_targets,
                net.net_id,
                board,
                bare_pad_net,
                exempt_anchors,
                solder_att_count,
            )
            if bare_res is not None:
                src, dst, path_wps = bare_res
                trace_seq += 1
                bare_traces.append(
                    BottomBareTrace(
                        trace_id=f"tr_{trace_seq:04d}",
                        net_id=net.net_id,
                        start_pad=src,
                        end_pad=dst,
                        path_points=path_wps,
                        routing_method="tinned_copper_wire",
                        trace_width_mm=0.6,
                        wire_diameter_mm=0.6,
                        is_power_trunk=net.net_class in ("power", "ground"),
                    )
                )
                for ep in _expand_ortho_points(path_wps):
                    if ep not in exempt_anchors:
                        bare_pad_net[ep] = net.net_id
                    if ep not in connected:
                        connected.append(ep)
                solder_att_count[src] = solder_att_count.get(src, 0) + 1
                solder_att_count[dst] = solder_att_count.get(dst, 0) + 1
                remaining.remove(dst)
                continue

            # Layer 2: BottomInsulatedWire (30AWG OK wire)
            if allow_ok:
                ok_res = _find_ok_wire_multi(
                    elig_sources,
                    elig_targets,
                    net.net_id,
                    existing_ok_segs,
                    ok_cell_count,
                    pin_owner,
                    net_terminals_set,
                    solder_att_count,
                    board,
                    craft.max_stacked_insulated_wires,
                    craft.max_bottom_wire_stack_height_mm,
                )
                if ok_res is not None:
                    src, dst, wps = ok_res
                    ok_seq += 1
                    wid = f"ok_{ok_seq:04d}"
                    length_mm = sum(
                        gk.manhattan_distance(wps[i], wps[i + 1]) * board.pitch_mm
                        for i in range(len(wps) - 1)
                    )
                    bottom_ok_wires.append(
                        BottomInsulatedWire(
                            wire_id=wid,
                            net_id=net.net_id,
                            start_pad=src,
                            end_pad=dst,
                            waypoints=wps,
                            length_mm=max(0.5, round(length_mm, 2)),
                        )
                    )
                    existing_ok_segs.append(_make_dummy_ok_segment(wid, net.net_id, wps))
                    for ep in _expand_ortho_points(wps):
                        ok_cell_count[ep] = ok_cell_count.get(ep, 0) + 1
                    if dst not in connected:
                        connected.append(dst)
                    solder_att_count[src] = solder_att_count.get(src, 0) + 1
                    solder_att_count[dst] = solder_att_count.get(dst, 0) + 1
                    remaining.remove(dst)
                    continue

            # Layer 3: TopInsulatedJumper fallback
            routed_top = False
            if allow_top:
                pair_list = sorted(
                    (
                        (solder_att_count.get(s, 0), gk.manhattan_distance(s, t), s, t)
                        for s in elig_sources
                        for t in elig_targets
                    ),
                    key=lambda x: (x[0], x[1]),
                )
                for _, _, src, dst in pair_list[:12]:
                    h1 = next(
                        (
                            GridPoint(x=src.x + dx, y=src.y + dy)
                            for dx, dy in _DIRS
                            if 0 <= src.x + dx < board.cols
                            and 0 <= src.y + dy < board.rows
                            and GridPoint(x=src.x + dx, y=src.y + dy) not in hole_occupied
                            and bare_pad_net.get(GridPoint(x=src.x + dx, y=src.y + dy)) in (None, net.net_id)
                        ),
                        None,
                    )
                    h2 = next(
                        (
                            GridPoint(x=dst.x + dx, y=dst.y + dy)
                            for dx, dy in _DIRS
                            if 0 <= dst.x + dx < board.cols
                            and 0 <= dst.y + dy < board.rows
                            and GridPoint(x=dst.x + dx, y=dst.y + dy) not in hole_occupied
                            and bare_pad_net.get(GridPoint(x=dst.x + dx, y=dst.y + dy)) in (None, net.net_id)
                        ),
                        None,
                    )
                    if h1 is None or h2 is None or h1 == h2:
                        continue
                    p1_mm, p2_mm = gk.grid_to_mm(h1, board), gk.grid_to_mm(h2, board)
                    if any(_segment_intersects_rect_mm(p1_mm, p2_mm, r) for r in flush_or_adj_rects):
                        continue
                    cand_jp_seg = PhysicalSegment(
                        segment_id="tmp_jp",
                        source_routing_id="tmp_jp",
                        net_id=net.net_id,
                        layer="top_insulated",
                        start_terminal=WireTerminal(
                            routing_id="tmp_jp", net_id=net.net_id, termination_mode="through_hole", coord=h1, wire_diameter_mm=1.0
                        ),
                        end_terminal=WireTerminal(
                            routing_id="tmp_jp", net_id=net.net_id, termination_mode="through_hole", coord=h2, wire_diameter_mm=1.0
                        ),
                        waypoints=[h1, h2],
                        width_or_diameter_mm=1.0,
                        height_mm=1.0,
                        stack_order=0,
                        is_insulated=True,
                        required_clearance_mm=0.0,
                    )
                    crossings = [
                        s
                        for s in existing_top_segs
                        if _segments_cross_at_non_shared_terminal(cand_jp_seg, s, board) is not None
                    ]
                    if 1 + len(crossings) > craft.max_stacked_insulated_wires:
                        continue
                    if 1.0 + sum(s.height_mm for s in crossings) > craft.max_top_wire_stack_height_mm + 1e-6:
                        continue

                    trace_seq += 1
                    bare_traces.append(
                        BottomBareTrace(
                            trace_id=f"tr_{trace_seq:04d}",
                            net_id=net.net_id,
                            start_pad=src,
                            end_pad=h1,
                            path_points=[src, h1],
                            routing_method="tinned_copper_wire",
                            trace_width_mm=0.6,
                            wire_diameter_mm=0.6,
                        )
                    )
                    trace_seq += 1
                    bare_traces.append(
                        BottomBareTrace(
                            trace_id=f"tr_{trace_seq:04d}",
                            net_id=net.net_id,
                            start_pad=h2,
                            end_pad=dst,
                            path_points=[h2, dst],
                            routing_method="tinned_copper_wire",
                            trace_width_mm=0.6,
                            wire_diameter_mm=0.6,
                        )
                    )
                    jp_seq += 1
                    top_jumpers.append(
                        TopInsulatedJumper(
                            jumper_id=f"jp_{jp_seq:04d}",
                            net_id=net.net_id,
                            start_hole=h1,
                            end_hole=h2,
                            waypoints=[h1, h2],
                            length_mm=max(0.5, round(gk.euclidean_distance_mm(p1_mm, p2_mm), 2)),
                        )
                    )
                    hole_occupied.add(h1)
                    hole_occupied.add(h2)
                    bare_pad_net[h1] = net.net_id
                    bare_pad_net[h2] = net.net_id
                    existing_top_segs.append(cand_jp_seg)
                    connected.extend([h1, h2, dst])
                    solder_att_count[src] = solder_att_count.get(src, 0) + 1
                    solder_att_count[h1] = solder_att_count.get(h1, 0) + 2
                    solder_att_count[h2] = solder_att_count.get(h2, 0) + 2
                    solder_att_count[dst] = solder_att_count.get(dst, 0) + 1
                    remaining.remove(dst)
                    routed_top = True
                    break

            if not routed_top:
                failed_pts.extend(remaining)
                break

        if failed_pts:
            unrouted_nets.append(
                UnroutedNet(
                    net_id=net.net_id,
                    disconnected_components=[connected, failed_pts],
                    reason=f"Could not route {len(failed_pts)} terminal(s) without violating layer/attachment constraints",
                )
            )

    # Opportunistic BentLeadBridge conversion for short straight 1-2 grid traces
    if craft.allow_bent_lead_reuse:
        used_bent_pins: set[tuple[str, str]] = set()
        kept_bare: list[BottomBareTrace] = []
        br_seq = 0
        for tr in bare_traces:
            converted = False
            if (
                len(tr.path_points) == 2
                and (tr.start_pad.x == tr.end_pad.x or tr.start_pad.y == tr.end_pad.y)
                and tr.start_pad in pin_owner
            ):
                dist = gk.manhattan_distance(tr.start_pad, tr.end_pad)
                refdes, ppin = pin_owner[tr.start_pad]
                comp = comp_by_refdes.get(refdes)
                if comp and comp.footprint_id in project.footprints:
                    fp = project.footprints[comp.footprint_id]
                    max_b = fp.max_bent_lead_grids if fp.max_bent_lead_grids is not None else 2
                    if (
                        fp.allow_bent_lead
                        and 1 <= dist <= max_b
                        and (refdes, ppin) not in used_bent_pins
                    ):
                        expanded = _expand_ortho_points(tr.path_points)
                        if all(pt not in hole_occupied for pt in expanded[1:-1]):
                            br_seq += 1
                            used_bent_pins.add((refdes, ppin))
                            target_info = (
                                f"{pin_owner[tr.end_pad][0]}.{pin_owner[tr.end_pad][1]}"
                                if tr.end_pad in pin_owner
                                else None
                            )
                            bent_bridges.append(
                                BentLeadBridge(
                                    bridge_id=f"br_{br_seq:04d}",
                                    net_id=tr.net_id,
                                    source_refdes=refdes,
                                    source_physical_pin=ppin,
                                    target_pad=tr.end_pad,
                                    target_refdes_pin=target_info,
                                    path_points=list(tr.path_points),
                                    lead_diameter_mm=0.6,
                                    bend_length_grids=dist,
                                )
                            )
                            converted = True
            if not converted:
                kept_bare.append(tr)
        bare_traces = kept_bare

    test_point_pads: list[TestPointPad] = []
    gnd_pads = [pt for nid, pts in net_terminals.items() if "GND" in nid.upper() for pt in pts]
    for tp in project.constraints.test_points:
        pts = net_terminals.get(tp.net_id, [])
        if not pts:
            continue
        pad = pts[0]
        paired_gnd = None
        if tp.require_adjacent_gnd and gnd_pads:
            paired_gnd = min(gnd_pads, key=lambda gp: gk.manhattan_distance(pad, gp))
        test_point_pads.append(
            TestPointPad(net_id=tp.net_id, label=tp.label, pad=pad, paired_gnd_pad=paired_gnd)
        )

    routing = RoutingSolution(
        bottom_bare_traces=bare_traces,
        bent_lead_bridges=bent_bridges,
        top_insulated_jumpers=top_jumpers,
        bottom_insulated_wires=bottom_ok_wires,
        net_tie_realizations=net_tie_realizations,
        test_point_pads=test_point_pads,
        unrouted_nets=unrouted_nets,
    )
    routing.physical_segments = expand_routing_to_segments(
        placements, routing, netlist, project.parts, project.footprints
    )
    return routing
