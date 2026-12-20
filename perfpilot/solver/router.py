"""7-layer grid router (bottom_bare, bent_lead, top_insulated, bottom_insulated) with R&R for PerfPilot (M4)."""

from __future__ import annotations

import heapq
import time
from collections import deque
from collections.abc import Sequence

import numpy as np

from perfpilot import geometry_kernel as gk
from perfpilot.drc.grid_state import count_path_bends, project_board_state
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
from perfpilot.models.parts import ApproachConeSide
from perfpilot.models.project import ProjectDocument

_DIRS: tuple[tuple[int, int], ...] = ((1, 0), (-1, 0), (0, 1), (0, -1))


def _compress_ortho_xy(points: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    if len(points) <= 2:
        return list(points)
    out = [points[0]]
    for i in range(1, len(points) - 1):
        px, py = out[-1]
        cx, cy = points[i]
        nx_, ny_ = points[i + 1]
        if (cx - px == 0 and nx_ - cx == 0) or (cy - py == 0 and ny_ - cy == 0):
            continue
        out.append((cx, cy))
    out.append(points[-1])
    return out


def _expand_ortho_xy(waypoints: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    if not waypoints:
        return []
    pts = [waypoints[0]]
    for i in range(len(waypoints) - 1):
        ax, ay = waypoints[i]
        bx, by = waypoints[i + 1]
        if (ax, ay) == (bx, by):
            continue
        if ax != bx and ay != by:
            pts.append((bx, by))
            continue
        dx = 0 if bx == ax else (1 if bx > ax else -1)
        dy = 0 if by == ay else (1 if by > ay else -1)
        cx, cy = ax, ay
        while (cx, cy) != (bx, by):
            cx += dx
            cy += dy
            pts.append((cx, cy))
    return pts


def _xy_to_gps(pts: Sequence[tuple[int, int]]) -> list[GridPoint]:
    return [GridPoint(x=x, y=y) for x, y in pts]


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


def _make_dummy_top_segment(
    jumper_id: str, net_id: str, waypoints: list[GridPoint], height_mm: float = 1.0
) -> PhysicalSegment:
    return PhysicalSegment(
        segment_id=f"tmp_{jumper_id}",
        source_routing_id=jumper_id,
        net_id=net_id,
        layer="top_insulated",
        start_terminal=WireTerminal(
            routing_id=jumper_id,
            net_id=net_id,
            termination_mode="through_hole",
            coord=waypoints[0],
            wire_diameter_mm=height_mm,
        ),
        end_terminal=WireTerminal(
            routing_id=jumper_id,
            net_id=net_id,
            termination_mode="through_hole",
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


def _build_bare_astar_tables(
    net_idx: int,
    rows: int,
    cols: int,
    bare_net_grid: np.ndarray,
    pin_net_grid: np.ndarray,
    pin_comp_grid: np.ndarray,
    exempt_anchors: dict[tuple[int, int], set[int]],
) -> tuple[list[list[bool]], list[list[int]]]:
    """Vectorized exact precomputation of allowed_bare and foreign_adj_count grids."""
    allowed = (bare_net_grid == -1) | (bare_net_grid == net_idx)
    if exempt_anchors:
        for (ex_x, ex_y), ex_set in exempt_anchors.items():
            if 0 <= ex_x < cols and 0 <= ex_y < rows:
                allowed[ex_y, ex_x] = net_idx in ex_set

    eff_net = np.where(bare_net_grid >= 0, bare_net_grid, pin_net_grid)
    is_foreign = (eff_net >= 0) & (eff_net != net_idx)
    adj = np.zeros((rows, cols), dtype=np.int16)

    if cols > 1:
        same_h = (pin_comp_grid[:, :-1] >= 0) & (pin_comp_grid[:, :-1] == pin_comp_grid[:, 1:])
        adj[:, :-1] += is_foreign[:, 1:] & (~same_h)
        adj[:, 1:] += is_foreign[:, :-1] & (~same_h)
    if rows > 1:
        same_v = (pin_comp_grid[:-1, :] >= 0) & (pin_comp_grid[:-1, :] == pin_comp_grid[1:, :])
        adj[:-1, :] += is_foreign[1:, :] & (~same_v)
        adj[1:, :] += is_foreign[:-1, :] & (~same_v)

    if exempt_anchors:
        recompute_cells: set[tuple[int, int]] = set()
        for ex_x, ex_y in exempt_anchors:
            if 0 <= ex_x < cols and 0 <= ex_y < rows:
                recompute_cells.add((ex_x, ex_y))
                for dx, dy in _DIRS:
                    ax, ay = ex_x + dx, ex_y + dy
                    if 0 <= ax < cols and 0 <= ay < rows:
                        recompute_cells.add((ax, ay))
        for cx, cy in recompute_cells:
            my_comp = int(pin_comp_grid[cy, cx])
            ex_here = exempt_anchors.get((cx, cy))
            cnt = 0
            for dx, dy in _DIRS:
                ax, ay = cx + dx, cy + dy
                if not (0 <= ax < cols and 0 <= ay < rows):
                    continue
                onet = int(bare_net_grid[ay, ax])
                if onet == -1:
                    onet = int(pin_net_grid[ay, ax])
                if onet == -1:
                    ex_there = exempt_anchors.get((ax, ay))
                    if ex_there is not None and net_idx not in ex_there:
                        cnt += len(ex_there)
                    continue
                if onet == net_idx:
                    continue
                if my_comp >= 0 and int(pin_comp_grid[ay, ax]) == my_comp:
                    continue
                if ex_here is not None and net_idx in ex_here and onet in ex_here:
                    continue
                ex_there = exempt_anchors.get((ax, ay))
                if ex_there is not None and net_idx in ex_there and onet in ex_there:
                    continue
                cnt += 1
            adj[cy, cx] = cnt

    return allowed.tolist(), adj.tolist()


def _build_manhattan_h_table(
    target_list: Sequence[tuple[int, int]],
    rows: int,
    cols: int,
) -> list[list[int]]:
    """Vectorized exact Manhattan distance grid to target_list."""
    row_idx = np.arange(rows, dtype=np.int32)
    col_idx = np.arange(cols, dtype=np.int32)
    if len(target_list) == 1:
        tx, ty = target_list[0]
        h_mat = np.abs(col_idx - tx)[None, :] + np.abs(row_idx - ty)[:, None]
        return h_mat.tolist()
    txs = np.asarray([t[0] for t in target_list], dtype=np.int32)
    tys = np.asarray([t[1] for t in target_list], dtype=np.int32)
    h_mat = np.full((rows, cols), 10**6, dtype=np.int32)
    for i in range(0, len(txs), 16):
        tx_c = txs[i : i + 16, None, None]
        ty_c = tys[i : i + 16, None, None]
        d_c = np.abs(col_idx[None, None, :] - tx_c) + np.abs(row_idx[None, :, None] - ty_c)
        np.minimum(h_mat, d_c.min(axis=0), out=h_mat)
    return h_mat.tolist()


def _astar_unified_2layer(
    sources: Sequence[tuple[int, int]],
    targets: set[tuple[int, int]],
    net_id: str,
    net_idx: int,
    rows: int,
    cols: int,
    max_att: int,
    bare_net_grid: np.ndarray,
    pin_net_grid: np.ndarray,
    pin_comp_grid: np.ndarray,
    hole_occ_grid: np.ndarray,
    top_hole_blocked_grid: np.ndarray,
    anchor_grid: np.ndarray,
    exempt_anchors: dict[tuple[int, int], set[int]],
    solder_att_grid: np.ndarray,
    congestion_hist: np.ndarray,
    top_h_blocked: np.ndarray,
    top_v_blocked: np.ndarray,
    top_cell_count: np.ndarray,
    existing_top_segs: Sequence[PhysicalSegment],
    board: BoardSpec,
    max_stack: int,
    max_top_height_mm: float,
    bridge_penalty: float,
    bend_penalty: float,
    allow_top: bool = True,
    allow_bridge_risk: bool = True,
    max_pops: int = 8000,
    max_top_steps: int = 12,
    pin_side_guard: np.ndarray | None = None,
    pin_diag_guard: np.ndarray | None = None,
    unrouted_halo: np.ndarray | None = None,
    pin_parity_guard: dict[tuple[int, int], set[tuple[int, int]]] | None = None,
    top_entry_cost: float = 5.5,
    att2_pen: float = 40.0,
    deadline: float | None = None,
    corner_esc_cells: dict[tuple[int, int], set[int]] | None = None,
    routed_nets: set[int] | None = None,
    max_total_steps: int | None = None,
    d2_threat_at: list[list[list[tuple[int, int, int]]]] | None = None,
    cur_esc_mask: list[int] | None = None,
) -> tuple[
    tuple[int, int],
    tuple[int, int],
    list[tuple[int, int]] | None,
    list[tuple[int, int]] | None,
    list[tuple[int, int]] | None,
    int,
] | None:
    """Unified 2-layer A* on bottom_bare (layer=0) + short top_insulated bridge hop (layer=1)."""
    if not sources or not targets:
        return None

    allowed_list, adj_list = _build_bare_astar_tables(
        net_idx, rows, cols, bare_net_grid, pin_net_grid, pin_comp_grid, exempt_anchors
    )
    bare_list = bare_net_grid.tolist()
    att_list = solder_att_grid.tolist()
    hole_list = hole_occ_grid.tolist()
    top_blk_list = top_hole_blocked_grid.tolist()
    anchor_list = anchor_grid.tolist()
    cong_list = congestion_hist.tolist()
    top_h_list = top_h_blocked.tolist()
    top_v_list = top_v_blocked.tolist()
    top_cnt_list = top_cell_count.tolist()
    side_guard_list = pin_side_guard.tolist() if pin_side_guard is not None else None
    diag_guard_list = pin_diag_guard.tolist() if pin_diag_guard is not None else None
    halo_list = unrouted_halo.tolist() if unrouted_halo is not None else None

    def _can_reach_zero_risk(px: int, py: int) -> bool:
        if (
            not hole_list[py][px]
            and not top_blk_list[py][px]
            and not anchor_list[py][px]
            and att_list[py][px] + 1 <= max_att
        ):
            return True
        if adj_list[py][px] > 0:
            return False
        for dx, dy in _DIRS:
            nx_, ny_ = px + dx, py + dy
            if 0 <= nx_ < cols and 0 <= ny_ < rows and allowed_list[ny_][nx_] and (
                bare_list[ny_][nx_] == net_idx or adj_list[ny_][nx_] == 0
            ):
                return True
        return False

    target_list = [t for t in targets if 0 <= t[0] < cols and 0 <= t[1] < rows and allowed_list[t[1]][t[0]]]
    if not allow_bridge_risk:
        target_list = [t for t in target_list if _can_reach_zero_risk(t[0], t[1])]
    if not target_list:
        return None
    target_set = set(target_list)
    h_list = _build_manhattan_h_table(target_list, rows, cols)

    # State: (x, y, layer, d_prev, hops)
    StateKey = tuple[int, int, int, int, int]
    heap: list[tuple[float, float, int, int, int, int, int, int, int]] = []
    best_g: dict[StateKey, float] = {}
    parent: dict[StateKey, StateKey | None] = {}
    origin_src: dict[StateKey, tuple[int, int]] = {}
    risk_cnt_map: dict[StateKey, int] = {}

    for sx, sy in sources:
        if not (0 <= sx < cols and 0 <= sy < rows and allowed_list[sy][sx]):
            continue
        if not allow_bridge_risk and not _can_reach_zero_risk(sx, sy):
            continue
        if (sx, sy) in target_set:
            return (sx, sy), (sx, sy), [(sx, sy), (sx, sy)], None, None, 0
        att = att_list[sy][sx]
        g0 = 0.0 if att == 0 else (2.0 if att == 1 else att2_pen)
        if (sx, sy) in exempt_anchors and att >= 2:
            g0 += 12.0
        k0: StateKey = (sx, sy, 0, -1, 0)
        if g0 < best_g.get(k0, float("inf")):
            best_g[k0] = g0
            parent[k0] = None
            origin_src[k0] = (sx, sy)
            risk_cnt_map[k0] = 0
            heapq.heappush(heap, (g0 + 1.25 * h_list[sy][sx], g0, sx, sy, 0, -1, 0, 0, 0))

        # 0-grid direct jumper entry from an empty unblocked source pad
        if (
            allow_top
            and not hole_list[sy][sx]
            and not top_blk_list[sy][sx]
            and not anchor_list[sy][sx]
            and att + 1 <= max_att
        ):
            k1: StateKey = (sx, sy, 1, -1, 1)
            g1 = g0 + top_entry_cost
            if g1 < best_g.get(k1, float("inf")):
                best_g[k1] = g1
                parent[k1] = None
                origin_src[k1] = (sx, sy)
                risk_cnt_map[k1] = 0
                heapq.heappush(heap, (g1 + 1.25 * h_list[sy][sx], g1, sx, sy, 1, -1, 1, 0, 0))

    parity_pen = 12.0 if rows * cols <= 500 else (15.0 if rows * cols > 1000 else 8.0)
    last_esc_pen = 18.0 if rows * cols <= 500 else (22.0 if rows * cols > 1000 else 14.0)
    one_esc_pen = 3.5 if rows * cols <= 500 else (4.0 if rows * cols > 1000 else 3.0)

    pops = 0
    while heap and pops < max_pops:
        pops += 1
        if pops & 127 == 0 and deadline is not None and time.monotonic() >= deadline:
            return None

        _, g, x, y, layer, d_prev, hops, top_steps, steps = heapq.heappop(heap)
        state_here: StateKey = (x, y, layer, d_prev, hops)
        if g > best_g.get(state_here, float("inf")) + 1e-9:
            continue

        src_xy = origin_src[state_here]
        here_risk = risk_cnt_map[state_here]

        if layer == 0 and (x, y) in target_set:
            seq: list[tuple[int, int, int]] = []
            cur: StateKey | None = state_here
            while cur is not None:
                seq.append((cur[0], cur[1], cur[2]))
                cur = parent[cur]
            seq.reverse()

            pre_pts: list[tuple[int, int]] = []
            top_pts: list[tuple[int, int]] = []
            suf_pts: list[tuple[int, int]] = []
            saw_top = False
            for px, py, pl in seq:
                if pl == 1:
                    saw_top = True
                    top_pts.append((px, py))
                elif not saw_top:
                    pre_pts.append((px, py))
                else:
                    suf_pts.append((px, py))

            pre_comp = _compress_ortho_xy(pre_pts) if len(pre_pts) >= 2 else None
            top_comp = _compress_ortho_xy(top_pts) if len(top_pts) >= 2 else None
            suf_comp = _compress_ortho_xy(suf_pts) if len(suf_pts) >= 2 else None

            if pre_comp is not None and suf_comp is not None:
                if set(_expand_ortho_xy(pre_comp)) & set(_expand_ortho_xy(suf_comp)):
                    continue

            if top_comp is not None:
                if top_comp[0] == top_comp[-1]:
                    continue
                ok, _ = gk.check_candidate_wire_stack(
                    cand_waypoints=_xy_to_gps(top_comp),
                    cand_net_id=net_id,
                    cand_height_mm=1.0,
                    existing_wires=[(s.waypoints, s.net_id, s.height_mm) for s in existing_top_segs],
                    board=board,
                    max_stack=max_stack,
                    max_height_mm=max_top_height_mm,
                )
                if not ok:
                    continue

            return src_xy, (x, y), pre_comp, top_comp, suf_comp, here_risk

        if max_total_steps is not None and steps >= max_total_steps:
            continue

        if layer == 0:
            for d_idx, (dx, dy) in enumerate(_DIRS):
                nx_, ny_ = x + dx, y + dy
                if not (0 <= nx_ < cols and 0 <= ny_ < rows and allowed_list[ny_][nx_]):
                    continue
                step_cost = 1.0 + cong_list[ny_][nx_]
                if d_prev != -1 and d_prev != d_idx:
                    step_cost += bend_penalty

                adj_risk = 0
                if (nx_, ny_) not in target_set:
                    if bare_list[ny_][nx_] != net_idx:
                        if d_prev == -1:
                            if side_guard_list is not None:
                                step_cost += side_guard_list[ny_][nx_]
                            if pin_parity_guard is not None and (nx_, ny_) in pin_parity_guard.get((x, y), ()):
                                step_cost += parity_pen
                        if d2_threat_at is not None and cur_esc_mask is not None:
                            for p_id, p_net, kill_bits in d2_threat_at[ny_][nx_]:
                                if p_net == net_idx:
                                    continue
                                cur_m = cur_esc_mask[p_id]
                                if cur_m == 0:
                                    continue
                                rem_m = cur_m & ~kill_bits
                                if rem_m == 0:
                                    step_cost += last_esc_pen
                                elif rem_m != cur_m:
                                    if (rem_m & (rem_m - 1)) == 0:
                                        step_cost += one_esc_pen
                                    else:
                                        step_cost += 0.2
                        if halo_list is not None:
                            hv = min(3.5, halo_list[ny_][nx_])
                            if hv > 0.0 and (abs(nx_ - src_xy[0]) + abs(ny_ - src_xy[1]) > 2) and h_list[ny_][nx_] > 2:
                                step_cost += 0.25 * hv
                        if diag_guard_list is not None:
                            step_cost += diag_guard_list[ny_][nx_]
                        if corner_esc_cells is not None:
                            ce = corner_esc_cells.get((nx_, ny_))
                            if ce is not None and any(cn != net_idx and (routed_nets is None or cn not in routed_nets) for cn in ce):
                                step_cost += 14.0
                    adj_risk = adj_list[ny_][nx_]
                    if adj_risk > 0:
                        if not allow_bridge_risk and bare_list[ny_][nx_] != net_idx:
                            continue
                        step_cost += bridge_penalty * adj_risk
                else:
                    if not allow_bridge_risk and adj_list[ny_][nx_] > 0:
                        continue
                    if bare_list[y][x] != net_idx:
                        if side_guard_list is not None:
                            step_cost += side_guard_list[y][x]
                        if pin_parity_guard is not None and (x, y) in pin_parity_guard.get((nx_, ny_), ()):
                            step_cost += parity_pen
                    if att_list[ny_][nx_] >= 2:
                        step_cost += att2_pen

                ng = g + step_cost
                nkey: StateKey = (nx_, ny_, 0, d_idx, hops)
                if ng < best_g.get(nkey, float("inf")) - 1e-9:
                    best_g[nkey] = ng
                    parent[nkey] = state_here
                    origin_src[nkey] = src_xy
                    risk_cnt_map[nkey] = here_risk + adj_risk
                    heapq.heappush(heap, (ng + 1.25 * h_list[ny_][nx_], ng, nx_, ny_, 0, d_idx, hops, top_steps, steps + 1))

            if (
                allow_top
                and hops == 0
                and not hole_list[y][x]
                and not top_blk_list[y][x]
                and not anchor_list[y][x]
                and att_list[y][x] + (2 if (x, y) != src_xy else 1) <= max_att
            ):
                if allow_bridge_risk or bare_list[y][x] == net_idx or adj_list[y][x] == 0:
                    ce_pen = 0.0
                    if corner_esc_cells is not None:
                        ce = corner_esc_cells.get((x, y))
                        if ce is not None and any(cn != net_idx and (routed_nets is None or cn not in routed_nets) for cn in ce):
                            ce_pen = 18.0
                    ng = g + top_entry_cost + ce_pen
                    nkey = (x, y, 1, -1, 1)
                    if ng < best_g.get(nkey, float("inf")) - 1e-9:
                        best_g[nkey] = ng
                        parent[nkey] = state_here
                        origin_src[nkey] = src_xy
                        risk_cnt_map[nkey] = here_risk
                        heapq.heappush(heap, (ng + 1.25 * h_list[y][x], ng, x, y, 1, -1, 1, 0, steps))
        else:
            if top_steps < max_top_steps:
                for d_idx, (dx, dy) in enumerate(_DIRS):
                    nx_, ny_ = x + dx, y + dy
                    if not (0 <= nx_ < cols and 0 <= ny_ < rows):
                        continue
                    if dx != 0 and top_h_list[y][min(x, nx_)]:
                        continue
                    if dy != 0 and top_v_list[min(y, ny_)][x]:
                        continue
                    cnt = top_cnt_list[ny_][nx_]
                    if cnt >= max_stack:
                        continue
                    step_cost = 1.1 + (0.8 if (d_prev != -1 and d_prev != d_idx) else 0.0) + 28.0 * cnt
                    ng = g + step_cost
                    nkey = (nx_, ny_, 1, d_idx, 1)
                    if ng < best_g.get(nkey, float("inf")) - 1e-9:
                        best_g[nkey] = ng
                        parent[nkey] = state_here
                        origin_src[nkey] = src_xy
                        risk_cnt_map[nkey] = here_risk
                        heapq.heappush(heap, (ng + 1.25 * h_list[ny_][nx_], ng, nx_, ny_, 1, d_idx, 1, top_steps + 1, steps + 1))

            if (
                d_prev != -1
                and allowed_list[y][x]
                and not hole_list[y][x]
                and not top_blk_list[y][x]
                and not anchor_list[y][x]
            ):
                needed_att = 1 if (x, y) in target_set else 2
                if att_list[y][x] + needed_att <= max_att:
                    if (
                        allow_bridge_risk
                        or (x, y) in target_set
                        or bare_list[y][x] == net_idx
                        or adj_list[y][x] == 0
                    ):
                        ce_pen = 0.0
                        if corner_esc_cells is not None:
                            ce = corner_esc_cells.get((x, y))
                            if ce is not None and any(cn != net_idx and (routed_nets is None or cn not in routed_nets) for cn in ce):
                                ce_pen = 16.0
                        ng = g + 2.0 + ce_pen
                        nkey = (x, y, 0, -1, 1)
                        if ng < best_g.get(nkey, float("inf")) - 1e-9:
                            best_g[nkey] = ng
                            parent[nkey] = state_here
                            origin_src[nkey] = src_xy
                            risk_cnt_map[nkey] = here_risk
                            heapq.heappush(heap, (ng + 1.25 * h_list[y][x], ng, x, y, 0, -1, 1, top_steps, steps))

    return None


def _astar_bottom_bare_multi(
    sources: Sequence[tuple[int, int]],
    targets: set[tuple[int, int]],
    net_idx: int,
    rows: int,
    cols: int,
    bare_net_grid: np.ndarray,
    pin_net_grid: np.ndarray,
    pin_comp_grid: np.ndarray,
    exempt_anchors: dict[tuple[int, int], set[int]],
    solder_att_grid: np.ndarray,
    congestion_hist: np.ndarray,
    bridge_penalty: float,
    bend_penalty: float,
    allow_bridge_risk: bool = True,
    max_path_steps: int | None = None,
    pin_side_guard: np.ndarray | None = None,
    pin_diag_guard: np.ndarray | None = None,
    unrouted_halo: np.ndarray | None = None,
    pin_parity_guard: dict[tuple[int, int], set[tuple[int, int]]] | None = None,
    att2_pen: float = 40.0,
    deadline: float | None = None,
    corner_esc_cells: dict[tuple[int, int], set[int]] | None = None,
    routed_nets: set[int] | None = None,
    d2_threat_at: list[list[list[tuple[int, int, int]]]] | None = None,
    cur_esc_mask: list[int] | None = None,
) -> tuple[tuple[int, int], tuple[int, int], list[tuple[int, int]], int] | None:
    """Multi-source, multi-target orthogonal A* on bottom_bare using NumPy grids."""
    if not sources or not targets:
        return None

    allowed_list, adj_list = _build_bare_astar_tables(
        net_idx, rows, cols, bare_net_grid, pin_net_grid, pin_comp_grid, exempt_anchors
    )
    bare_list = bare_net_grid.tolist()
    att_list = solder_att_grid.tolist()
    cong_list = congestion_hist.tolist()
    side_guard_list = pin_side_guard.tolist() if pin_side_guard is not None else None
    diag_guard_list = pin_diag_guard.tolist() if pin_diag_guard is not None else None
    halo_list = unrouted_halo.tolist() if unrouted_halo is not None else None

    def _has_clean_bare_exit(tx: int, ty: int) -> bool:
        if adj_list[ty][tx] > 0:
            return False
        for dx, dy in _DIRS:
            nx_, ny_ = tx + dx, ty + dy
            if 0 <= nx_ < cols and 0 <= ny_ < rows and allowed_list[ny_][nx_] and (
                bare_list[ny_][nx_] == net_idx or adj_list[ny_][nx_] == 0
            ):
                return True
        return False

    target_list = [t for t in targets if 0 <= t[0] < cols and 0 <= t[1] < rows and allowed_list[t[1]][t[0]]]
    if not allow_bridge_risk:
        target_list = [t for t in target_list if _has_clean_bare_exit(t[0], t[1])]
    if not target_list:
        return None
    target_set = set(target_list)
    h_list = _build_manhattan_h_table(target_list, rows, cols)

    heap: list[tuple[float, float, int, int, int, int]] = []
    best_g: dict[tuple[int, int, int], float] = {}
    parent: dict[tuple[int, int, int], tuple[int, int, int] | None] = {}
    origin_src: dict[tuple[int, int, int], tuple[int, int]] = {}
    risk_cnt_map: dict[tuple[int, int, int], int] = {}

    for sx, sy in sources:
        if not (0 <= sx < cols and 0 <= sy < rows and allowed_list[sy][sx]):
            continue
        if not allow_bridge_risk and adj_list[sy][sx] > 0:
            continue
        if (sx, sy) in target_set:
            return (sx, sy), (sx, sy), [(sx, sy), (sx, sy)], 0
        att = att_list[sy][sx]
        g0 = 0.0 if att == 0 else (2.0 if att == 1 else att2_pen)
        if (sx, sy) in exempt_anchors and att >= 2:
            g0 += 12.0
        key = (sx, sy, -1)
        if g0 < best_g.get(key, float("inf")):
            best_g[key] = g0
            parent[key] = None
            origin_src[key] = (sx, sy)
            risk_cnt_map[key] = 0
            heapq.heappush(heap, (g0 + h_list[sy][sx], g0, 0, sx, sy, -1))

    parity_pen = 12.0 if rows * cols <= 500 else (15.0 if rows * cols > 1000 else 8.0)
    last_esc_pen = 18.0 if rows * cols <= 500 else (22.0 if rows * cols > 1000 else 14.0)
    one_esc_pen = 3.5 if rows * cols <= 500 else (4.0 if rows * cols > 1000 else 3.0)

    pops = 0
    while heap:
        pops += 1
        if pops & 127 == 0 and deadline is not None and time.monotonic() >= deadline:
            return None

        _, g, steps, x, y, d_prev = heapq.heappop(heap)
        if (x, y) in target_set:
            path: list[tuple[int, int]] = []
            cur: tuple[int, int, int] | None = (x, y, d_prev)
            src_xy = origin_src[(x, y, d_prev)]
            total_risk = risk_cnt_map[(x, y, d_prev)]
            while cur is not None:
                path.append((cur[0], cur[1]))
                cur = parent[cur]
            path.reverse()
            return src_xy, (x, y), _compress_ortho_xy(path), total_risk

        state_here = (x, y, d_prev)
        if g > best_g.get(state_here, float("inf")) + 1e-9:
            continue

        if max_path_steps is not None and steps >= max_path_steps:
            continue

        src_xy = origin_src[state_here]
        here_risk = risk_cnt_map[state_here]
        for d_idx, (dx, dy) in enumerate(_DIRS):
            nx_, ny_ = x + dx, y + dy
            if not (0 <= nx_ < cols and 0 <= ny_ < rows and allowed_list[ny_][nx_]):
                continue

            step_cost = 1.0 + cong_list[ny_][nx_]
            if d_prev != -1 and d_prev != d_idx:
                step_cost += bend_penalty

            adj_risk = 0
            if (nx_, ny_) not in target_set:
                if bare_list[ny_][nx_] != net_idx:
                    if d_prev == -1:
                        if side_guard_list is not None:
                            step_cost += side_guard_list[ny_][nx_]
                        if pin_parity_guard is not None and (nx_, ny_) in pin_parity_guard.get((x, y), ()):
                            step_cost += parity_pen
                    if d2_threat_at is not None and cur_esc_mask is not None:
                        for p_id, p_net, kill_bits in d2_threat_at[ny_][nx_]:
                            if p_net == net_idx:
                                continue
                            cur_m = cur_esc_mask[p_id]
                            if cur_m == 0:
                                continue
                            rem_m = cur_m & ~kill_bits
                            if rem_m == 0:
                                step_cost += last_esc_pen
                            elif rem_m != cur_m:
                                if (rem_m & (rem_m - 1)) == 0:
                                    step_cost += one_esc_pen
                                else:
                                    step_cost += 0.2
                    if halo_list is not None:
                        hv = min(3.5, halo_list[ny_][nx_])
                        if hv > 0.0 and (abs(nx_ - src_xy[0]) + abs(ny_ - src_xy[1]) > 2) and h_list[ny_][nx_] > 2:
                            step_cost += 0.25 * hv
                    if steps <= 2 and diag_guard_list is not None:
                        step_cost += diag_guard_list[ny_][nx_]
                    if corner_esc_cells is not None:
                        ce = corner_esc_cells.get((nx_, ny_))
                        if ce is not None and any(cn != net_idx and (routed_nets is None or cn not in routed_nets) for cn in ce):
                            step_cost += 14.0
                adj_risk = adj_list[ny_][nx_]
                if adj_risk > 0:
                    if not allow_bridge_risk and bare_list[ny_][nx_] != net_idx:
                        continue
                    step_cost += bridge_penalty * adj_risk
            else:
                if not allow_bridge_risk and adj_list[ny_][nx_] > 0:
                    continue
                if bare_list[y][x] != net_idx:
                    if side_guard_list is not None:
                        step_cost += side_guard_list[y][x]
                    if pin_parity_guard is not None and (x, y) in pin_parity_guard.get((nx_, ny_), ()):
                        step_cost += parity_pen
                tgt_att = att_list[ny_][nx_]
                if tgt_att >= 2:
                    step_cost += att2_pen

            ng = g + step_cost
            nkey = (nx_, ny_, d_idx)
            if ng < best_g.get(nkey, float("inf")) - 1e-9:
                best_g[nkey] = ng
                parent[nkey] = state_here
                origin_src[nkey] = src_xy
                risk_cnt_map[nkey] = here_risk + adj_risk
                heapq.heappush(heap, (ng + h_list[ny_][nx_], ng, steps + 1, nx_, ny_, d_idx))

    return None


def _find_jumper_entry_holes(
    elig_pads: Sequence[tuple[int, int]],
    net_idx: int,
    rows: int,
    cols: int,
    max_att: int,
    hole_occ_grid: np.ndarray,
    top_hole_blocked_grid: np.ndarray,
    anchor_grid: np.ndarray,
    bare_net_grid: np.ndarray,
    pin_net_grid: np.ndarray,
    pin_comp_grid: np.ndarray,
    exempt_anchors: dict[tuple[int, int], set[int]],
    solder_att_grid: np.ndarray,
    allow_stub_risk: bool = True,
    max_entries: int = 16,
    toward_pts: Sequence[tuple[int, int]] | None = None,
    corner_esc_cells: dict[tuple[int, int], set[int]] | None = None,
    routed_nets: set[int] | None = None,
    d2_threat_at: list[list[list[tuple[int, int, int]]]] | None = None,
    cur_esc_mask: list[int] | None = None,
    pin_side_guard: np.ndarray | None = None,
    pin_parity_guard: dict[tuple[int, int], set[tuple[int, int]]] | None = None,
    max_blocked_depth: int = 10,
) -> list[tuple[tuple[int, int], list[tuple[int, int]], float]]:
    """Find candidate empty through-holes within 0~2 grids of elig_pads for TopInsulatedJumper."""
    best_by_hole: dict[tuple[int, int], tuple[list[tuple[int, int]], float]] = {}

    def _cell_adj_risk(x: int, y: int) -> int:
        my_comp = int(pin_comp_grid[y, x])
        ex_here = exempt_anchors.get((x, y))
        cnt = 0
        for adx, ady in _DIRS:
            ax, ay = x + adx, y + ady
            if not (0 <= ax < cols and 0 <= ay < rows):
                continue
            onet = int(bare_net_grid[ay, ax])
            if onet == -1:
                onet = int(pin_net_grid[ay, ax])
            if onet == -1:
                ex_there = exempt_anchors.get((ax, ay))
                if ex_there is not None and net_idx not in ex_there:
                    cnt += len(ex_there)
                continue
            if onet == net_idx:
                continue
            if my_comp >= 0 and int(pin_comp_grid[ay, ax]) == my_comp:
                continue
            if ex_here is not None and net_idx in ex_here and onet in ex_here:
                continue
            ex_there = exempt_anchors.get((ax, ay))
            if ex_there is not None and net_idx in ex_there and onet in ex_there:
                continue
            cnt += 1
        return cnt

    for px, py in elig_pads:
        att = int(solder_att_grid[py, px])
        if att >= max_att:
            continue

        # 0-grid direct reuse (e.g. intermediate bare-trace pad on an empty unblocked hole)
        if (
            not hole_occ_grid[py, px]
            and not top_hole_blocked_grid[py, px]
            and not anchor_grid[py, px]
        ):
            cost0 = 0.5 * att
            if pin_side_guard is not None:
                cost0 += float(pin_side_guard[py, px])
            if corner_esc_cells is not None:
                ce = corner_esc_cells.get((px, py))
                if ce is not None and any(cn != net_idx and (routed_nets is None or cn not in routed_nets) for cn in ce):
                    cost0 += 12.0
            prev = best_by_hole.get((px, py))
            if prev is None or cost0 < prev[1]:
                best_by_hole[(px, py)] = ([], cost0)

        if not allow_stub_risk and _cell_adj_risk(px, py) > 0:
            continue

        # 1~2 grid short bare-trace BFS
        q: deque[tuple[int, int, list[tuple[int, int]], float]] = deque([(px, py, [(px, py)], 1.5 * att)])
        visited_dist: dict[tuple[int, int], int] = {(px, py): 0}
        while q:
            cx, cy, path, cur_c = q.popleft()
            depth = len(path) - 1
            max_d_here = max_blocked_depth if bool(top_hole_blocked_grid[cy, cx]) else 3
            if depth >= max_d_here:
                continue
            for dx, dy in _DIRS:
                nx_, ny_ = cx + dx, cy + dy
                if not (0 <= nx_ < cols and 0 <= ny_ < rows):
                    continue
                if anchor_grid[ny_, nx_]:
                    continue
                owner = int(bare_net_grid[ny_, nx_])
                if owner != -1 and owner != net_idx:
                    continue
                nd = depth + 1
                if visited_dist.get((nx_, ny_), 99) <= nd:
                    continue
                visited_dist[(nx_, ny_)] = nd

                adj_cnt = _cell_adj_risk(nx_, ny_)
                if not allow_stub_risk and adj_cnt > 0:
                    continue

                npath = [*path, (nx_, ny_)]
                nc = cur_c + 1.5 + 20.0 * adj_cnt
                if pin_side_guard is not None:
                    nc += float(pin_side_guard[ny_, nx_])
                if pin_parity_guard is not None and (nx_, ny_) in pin_parity_guard.get((cx, cy), ()):
                    nc += 25.0

                if (
                    not hole_occ_grid[ny_, nx_]
                    and not top_hole_blocked_grid[ny_, nx_]
                    and int(solder_att_grid[ny_, nx_]) + 2 <= max_att
                ):
                    hc_val = nc
                    if d2_threat_at is not None and cur_esc_mask is not None:
                        for p_id, p_net, kill_bits in d2_threat_at[ny_][nx_]:
                            if p_net == net_idx:
                                continue
                            cur_m = cur_esc_mask[p_id]
                            if cur_m != 0 and (cur_m & ~kill_bits) == 0:
                                hc_val += 12.0
                    if corner_esc_cells is not None:
                        ce = corner_esc_cells.get((nx_, ny_))
                        if ce is not None and any(cn != net_idx and (routed_nets is None or cn not in routed_nets) for cn in ce):
                            hc_val += 12.0
                    prev = best_by_hole.get((nx_, ny_))
                    if prev is None or hc_val < prev[1]:
                        best_by_hole[(nx_, ny_)] = (_compress_ortho_xy(npath), hc_val)

                q.append((nx_, ny_, npath, nc))

    entries = [(h, sp, sc) for h, (sp, sc) in best_by_hole.items()]
    if toward_pts:
        t_list = list(toward_pts)
        entries.sort(
            key=lambda item: item[2]
            + 0.8 * min(abs(item[0][0] - tx) + abs(item[0][1] - ty) for tx, ty in t_list)
        )
    else:
        entries.sort(key=lambda item: item[2])
    return entries[:max_entries]


def _astar_top_jumper_multi(
    src_entries: Sequence[tuple[tuple[int, int], list[tuple[int, int]], float]],
    dst_entries: Sequence[tuple[tuple[int, int], list[tuple[int, int]], float]],
    net_id: str,
    rows: int,
    cols: int,
    top_h_blocked: np.ndarray,
    top_v_blocked: np.ndarray,
    top_cell_count: np.ndarray,
    existing_top_segs: Sequence[PhysicalSegment],
    board: BoardSpec,
    max_stack: int,
    max_height_mm: float,
    max_path_steps: int | None = None,
    max_pops: int = 2500,
    deadline: float | None = None,
) -> tuple[
    tuple[int, int],
    list[tuple[int, int]],
    tuple[int, int],
    list[tuple[int, int]],
    list[tuple[int, int]],
] | None:
    """Multi-source, multi-target orthogonal A* on top_insulated avoiding flush/adjustable bodies."""
    if not src_entries or not dst_entries:
        return None

    dst_by_hole = {h: (sp, sc) for h, sp, sc in dst_entries}
    dst_holes = list(dst_by_hole.keys())
    dst_set = set(dst_holes)

    def _h(x: int, y: int) -> int:
        return min(abs(x - tx) + abs(y - ty) for tx, ty in dst_holes)

    src_by_hole = {h: sp for h, sp, _ in src_entries}

    heap: list[tuple[float, float, int, int, int, int]] = []
    best_g: dict[tuple[int, int, int], float] = {}
    parent: dict[tuple[int, int, int], tuple[int, int, int] | None] = {}
    origin_src: dict[tuple[int, int, int], tuple[int, int]] = {}

    for h1, _, sc1 in src_entries:
        key = (h1[0], h1[1], -1)
        if sc1 < best_g.get(key, float("inf")):
            best_g[key] = sc1
            parent[key] = None
            origin_src[key] = h1
            heapq.heappush(heap, (sc1 + 1.15 * _h(h1[0], h1[1]), sc1, 0, h1[0], h1[1], -1))

    pops = 0
    best_sol: tuple[
        tuple[int, int],
        list[tuple[int, int]],
        tuple[int, int],
        list[tuple[int, int]],
        list[tuple[int, int]],
    ] | None = None
    best_sol_cost = float("inf")
    while heap and pops < max_pops:
        pops += 1
        if pops & 127 == 0 and deadline is not None and time.monotonic() >= deadline:
            return best_sol

        f_pop, g, steps, x, y, d_prev = heapq.heappop(heap)
        if f_pop >= best_sol_cost:
            break
        state_here = (x, y, d_prev)
        if g > best_g.get(state_here, float("inf")) + 1e-9:
            continue

        h1 = origin_src[state_here]
        if (x, y) in dst_set and (x, y) != h1:
            stub1 = src_by_hole[h1]
            stub2, sc2 = dst_by_hole[(x, y)]
            total_c = g + sc2
            if total_c < best_sol_cost and not (set(_expand_ortho_xy(stub1)) & set(_expand_ortho_xy(stub2))):
                path: list[tuple[int, int]] = []
                cur: tuple[int, int, int] | None = state_here
                while cur is not None:
                    path.append((cur[0], cur[1]))
                    cur = parent[cur]
                path.reverse()
                wps_xy = _compress_ortho_xy(path)
                if len(wps_xy) >= 2:
                    ok, _ = gk.check_candidate_wire_stack(
                        cand_waypoints=_xy_to_gps(wps_xy),
                        cand_net_id=net_id,
                        cand_height_mm=1.0,
                        existing_wires=[(s.waypoints, s.net_id, s.height_mm) for s in existing_top_segs],
                        board=board,
                        max_stack=max_stack,
                        max_height_mm=max_height_mm,
                    )
                    if ok:
                        best_sol = (h1, stub1, (x, y), stub2, wps_xy)
                        best_sol_cost = total_c
            continue

        if max_path_steps is not None and steps >= max_path_steps:
            continue

        for d_idx, (dx, dy) in enumerate(_DIRS):
            nx_, ny_ = x + dx, y + dy
            if not (0 <= nx_ < cols and 0 <= ny_ < rows):
                continue
            if dx != 0 and top_h_blocked[y, min(x, nx_)]:
                continue
            if dy != 0 and top_v_blocked[min(y, ny_), x]:
                continue

            cnt = int(top_cell_count[ny_, nx_])
            if (nx_, ny_) not in dst_set and cnt >= max_stack:
                continue

            step_cost = 1.0 + (0.8 if (d_prev != -1 and d_prev != d_idx) else 0.0) + 25.0 * cnt

            ng = g + step_cost
            nkey = (nx_, ny_, d_idx)
            if ng < best_g.get(nkey, float("inf")) - 1e-9:
                best_g[nkey] = ng
                parent[nkey] = state_here
                origin_src[nkey] = h1
                heapq.heappush(heap, (ng + 1.15 * _h(nx_, ny_), ng, steps + 1, nx_, ny_, d_idx))

    return best_sol


def _astar_ok_wire_multi(
    sources: Sequence[tuple[int, int]],
    targets: set[tuple[int, int]],
    net_idx: int,
    rows: int,
    cols: int,
    ok_cell_count: np.ndarray,
    pin_net_grid: np.ndarray,
    solder_access_mask: np.ndarray,
    solder_att_grid: np.ndarray,
    max_stack: int,
    att2_pen: float = 40.0,
    max_pops: int = 1200,
    deadline: float | None = None,
) -> tuple[tuple[int, int], tuple[int, int], list[tuple[int, int]]] | None:
    """Multi-source, multi-target orthogonal A* for bottom_insulated OK wire."""
    if not sources or not targets:
        return None
    target_list = list(targets)

    def _h(x: int, y: int) -> int:
        return min(abs(x - tx) + abs(y - ty) for tx, ty in target_list)

    heap: list[tuple[float, float, int, int, int]] = []
    best_g: dict[tuple[int, int, int], float] = {}
    parent: dict[tuple[int, int, int], tuple[int, int, int] | None] = {}
    origin_src: dict[tuple[int, int, int], tuple[int, int]] = {}

    for sx, sy in sources:
        att = int(solder_att_grid[sy, sx])
        g0 = 2.0 * att + (att2_pen if att >= 2 else 0.0)
        key = (sx, sy, -1)
        if g0 < best_g.get(key, float("inf")):
            best_g[key] = g0
            parent[key] = None
            origin_src[key] = (sx, sy)
            heapq.heappush(heap, (g0 + _h(sx, sy), g0, sx, sy, -1))

    pops = 0
    while heap and pops < max_pops:
        pops += 1
        if pops & 127 == 0 and deadline is not None and time.monotonic() >= deadline:
            return None

        _, g, x, y, d_prev = heapq.heappop(heap)
        if (x, y) in targets:
            path: list[tuple[int, int]] = []
            cur: tuple[int, int, int] | None = (x, y, d_prev)
            src_xy = origin_src[(x, y, d_prev)]
            while cur is not None:
                path.append((cur[0], cur[1]))
                cur = parent[cur]
            path.reverse()
            return src_xy, (x, y), _compress_ortho_xy(path)

        state_here = (x, y, d_prev)
        if g > best_g.get(state_here, float("inf")) + 1e-9:
            continue

        src_xy = origin_src[state_here]
        for d_idx, (dx, dy) in enumerate(_DIRS):
            nx_, ny_ = x + dx, y + dy
            if not (0 <= nx_ < cols and 0 <= ny_ < rows):
                continue
            cnt = int(ok_cell_count[ny_, nx_])
            if (nx_, ny_) not in targets and cnt >= max_stack:
                continue

            step_cost = 1.0 + (0.3 if (d_prev != -1 and d_prev != d_idx) else 0.0)
            if (nx_, ny_) not in targets:
                if cnt > 0:
                    step_cost += 4.0 * cnt
                pnet = int(pin_net_grid[ny_, nx_])
                if pnet >= 0 and pnet != net_idx:
                    step_cost += 20.0
                if solder_access_mask[ny_, nx_]:
                    step_cost += 15.0
            elif int(solder_att_grid[ny_, nx_]) >= 2:
                step_cost += att2_pen

            ng = g + step_cost
            nkey = (nx_, ny_, d_idx)
            if ng < best_g.get(nkey, float("inf")) - 1e-9:
                best_g[nkey] = ng
                parent[nkey] = state_here
                origin_src[nkey] = src_xy
                heapq.heappush(heap, (ng + _h(nx_, ny_), ng, nx_, ny_, d_idx))
    return None


def _find_ok_wire_multi(
    sources: Sequence[tuple[int, int]],
    targets: set[tuple[int, int]],
    net_id: str,
    net_idx: int,
    existing_ok_segs: Sequence[PhysicalSegment],
    ok_cell_count: np.ndarray,
    pin_net_grid: np.ndarray,
    solder_access_mask: np.ndarray,
    solder_att_grid: np.ndarray,
    board: BoardSpec,
    max_stack: int,
    max_height_mm: float,
    max_path_steps: int | None = None,
    att2_pen: float = 40.0,
    deadline: float | None = None,
) -> tuple[tuple[int, int], tuple[int, int], list[tuple[int, int]]] | None:
    rows, cols = board.rows, board.cols
    pair_list = sorted(
        (
            (
                abs(sx - tx)
                + abs(sy - ty)
                + (20 if (att2_pen > 10.0 and int(solder_att_grid[sy, sx]) >= 2) else 2 * int(solder_att_grid[sy, sx])),
                abs(sx - tx) + abs(sy - ty),
                (sx, sy),
                (tx, ty),
            )
            for sx, sy in sources
            for tx, ty in targets
        ),
        key=lambda x: (x[0], x[1]),
    )
    for _, _, src, dst in pair_list[:6]:
        l_cands = (
            [[src, dst]]
            if (src[0] == dst[0] or src[1] == dst[1])
            else [[src, (dst[0], src[1]), dst], [src, (src[0], dst[1]), dst]]
        )
        for wps in l_cands:
            wps_gps = _xy_to_gps(wps)
            ok, cross_cnt = gk.check_candidate_wire_stack(
                cand_waypoints=wps_gps,
                cand_net_id=net_id,
                cand_height_mm=0.55,
                existing_wires=[(s.waypoints, s.net_id, s.height_mm) for s in existing_ok_segs],
                board=board,
                max_stack=max_stack,
                max_height_mm=max_height_mm,
            )
            if ok and cross_cnt == 0:
                expanded = _expand_ortho_xy(wps)
                if not any(
                    (
                        (int(pin_net_grid[y, x]) >= 0 and int(pin_net_grid[y, x]) != net_idx)
                        or bool(solder_access_mask[y, x])
                    )
                    and (x, y) != src
                    and (x, y) != dst
                    for x, y in expanded
                ):
                    return src, dst, wps

    astar_res = _astar_ok_wire_multi(
        sources,
        targets,
        net_idx,
        rows,
        cols,
        ok_cell_count,
        pin_net_grid,
        solder_access_mask,
        solder_att_grid,
        max_stack,
        att2_pen=att2_pen,
        deadline=deadline,
    )
    if astar_res is not None:
        src_xy, dst_xy, wps = astar_res
        if len(wps) >= 2:
            ok, _ = gk.check_candidate_wire_stack(
                cand_waypoints=_xy_to_gps(wps),
                cand_net_id=net_id,
                cand_height_mm=0.55,
                existing_wires=[(s.waypoints, s.net_id, s.height_mm) for s in existing_ok_segs],
                board=board,
                max_stack=max_stack,
                max_height_mm=max_height_mm,
            )
            if ok:
                return src_xy, dst_xy, wps

    for _, _, src, dst in pair_list[:10]:
        if deadline is not None and time.monotonic() >= deadline:
            break
        cands: list[list[tuple[int, int]]] = []
        if src[0] == dst[0] or src[1] == dst[1]:
            cands.append([src, dst])
        else:
            cands.append([src, (dst[0], src[1]), dst])
            cands.append([src, (src[0], dst[1]), dst])
            for offset in (1, -1, 2, -2, 4, -4):
                mx = src[0] + offset
                if 0 <= mx < cols:
                    cands.append([src, (mx, src[1]), (mx, dst[1]), dst])
                my = src[1] + offset
                if 0 <= my < rows:
                    cands.append([src, (src[0], my), (dst[0], my), dst])
        for wps in cands:
            wps_clean = _compress_ortho_xy(wps)
            if len(wps_clean) < 2:
                continue
            ok, _ = gk.check_candidate_wire_stack(
                cand_waypoints=_xy_to_gps(wps_clean),
                cand_net_id=net_id,
                cand_height_mm=0.55,
                existing_wires=[(s.waypoints, s.net_id, s.height_mm) for s in existing_ok_segs],
                board=board,
                max_stack=max_stack,
                max_height_mm=max_height_mm,
            )
            if ok:
                return src, dst, wps_clean

    return None


def route_board(
    project: ProjectDocument,
    placements: Sequence[PlacementItem],
    strategy_profile: StrategyProfile = "easy_solder",
    seed: int = 42,
    *,
    deadline: float | None = None,
    max_rr_rounds: int = 5,
) -> RoutingSolution:
    """Route all nets onto the 7-layer perfboard model with TopInsulatedJumper A* and R&R."""
    board = project.board
    netlist = project.netlist
    craft = project.constraints.craft_preferences
    max_att = board.solder_joint_max_attachments
    rows, cols = board.rows, board.cols

    placement_by_refdes = {pl.refdes: pl for pl in placements}
    comp_by_refdes = {c.refdes: c for c in netlist.components}
    comp_idx_by_refdes = {c.refdes: idx for idx, c in enumerate(netlist.components)}
    net_idx_by_id = {n.net_id: idx for idx, n in enumerate(netlist.nets)}
    net_rules = {r.net_id: r for r in project.constraints.net_routing_rules}
    star_centers: dict[str, tuple[int, int]] = {}
    for gr in project.constraints.grounding_rules:
        if gr.confirmed_by_user and gr.topology == "star_ground" and gr.preferred_connection_points:
            pt = gr.preferred_connection_points[0]
            for gn in gr.ground_nets:
                star_centers[gn] = (pt.x, pt.y)

    # Static NumPy grids
    base_hole_occ = np.zeros((rows, cols), dtype=bool)
    for mh in board.mounting_holes:
        base_hole_occ[mh.y, mh.x] = True
    for kz in board.keepout_zones:
        base_hole_occ[kz.y_min : kz.y_max + 1, kz.x_min : kz.x_max + 1] = True

    base_solder_att = np.zeros((rows, cols), dtype=np.int16)
    pin_net_grid = np.full((rows, cols), -1, dtype=np.int32)
    pin_comp_grid = np.full((rows, cols), -1, dtype=np.int32)
    pin_owner: dict[tuple[int, int], tuple[str, str]] = {}

    all_body_keepout_rects: list[RectMM] = []
    flush_adj_rects: list[RectMM] = []
    access_zones: list[tuple[GridPoint, ApproachConeSide, float]] = []

    for pl in placements:
        comp = comp_by_refdes.get(pl.refdes)
        c_idx = comp_idx_by_refdes.get(pl.refdes, -1)
        all_body_keepout_rects.extend(pl.occupied_body_rects_mm)
        if comp and comp.footprint_id in project.footprints:
            fp = project.footprints[comp.footprint_id]
            variant = next((v for v in fp.mounting_variants if v.variant_id == pl.variant_id), None)
            if variant is not None and variant.clearance_keepout_mm is not None:
                krect = gk.transform_local_rect_to_board_mm(
                    variant.clearance_keepout_mm, pl.origin, pl.rotation, board
                )
                all_body_keepout_rects.append(krect)
                if fp.is_flush_mounted or fp.is_adjustable:
                    flush_adj_rects.append(krect)
            if fp.is_flush_mounted or fp.is_adjustable:
                flush_adj_rects.extend(pl.occupied_body_rects_mm)
            if variant is not None:
                for z in variant.solder_access_zones:
                    pad_pt = gk.place_local_pin_to_grid(pl.origin, z.pad_offset.x, z.pad_offset.y, pl.rotation)
                    rot_side = gk.rotate_approach_cone_side(z.approach_cone_side, pl.rotation)
                    access_zones.append((pad_pt, rot_side, z.min_clear_radius_mm))

        for lpin, pt in pl.pin_grid_map.items():
            base_hole_occ[pt.y, pt.x] = True
            base_solder_att[pt.y, pt.x] = 1
            pin_comp_grid[pt.y, pt.x] = c_idx
            ppin = pl.pin_swap_map.get(lpin, lpin)
            pin_owner[(pt.x, pt.y)] = (pl.refdes, ppin)

    net_terminals: dict[str, list[tuple[int, int]]] = {}
    for n_idx, net in enumerate(netlist.nets):
        pts: list[tuple[int, int]] = []
        for node in net.nodes:
            pl = placement_by_refdes.get(node.refdes)
            if pl and node.logical_pin in pl.pin_grid_map:
                pt = pl.pin_grid_map[node.logical_pin]
                pin_net_grid[pt.y, pt.x] = n_idx
                xy = (pt.x, pt.y)
                if xy not in pts:
                    pts.append(xy)
        net_terminals[net.net_id] = pts

    # NetTie realization
    net_tie_realizations: list[NetTieRealization] = []
    exempt_anchors: dict[tuple[int, int], set[int]] = {}
    anchor_grid = np.zeros((rows, cols), dtype=bool)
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
            if anchor is None or not gk.is_in_bounds(anchor, board) or base_hole_occ[anchor.y, anchor.x]:
                all_pts = [pt for nid in tie.connected_nets for pt in net_terminals.get(nid, [])]
                cx = round(sum(p[0] for p in all_pts) / max(1, len(all_pts)))
                cy = round(sum(p[1] for p in all_pts) / max(1, len(all_pts)))
                found_xy = next(
                    (
                        (x, y)
                        for r in range(max(cols, rows))
                        for x in range(max(0, cx - r), min(cols, cx + r + 1))
                        for y in range(max(0, cy - r), min(rows, cy + r + 1))
                        if not base_hole_occ[y, x]
                    ),
                    (0, 0),
                )
                anchor = GridPoint(x=found_xy[0], y=found_xy[1])
            axy = (anchor.x, anchor.y)
            anchor_grid[anchor.y, anchor.x] = True
            exempt_anchors[axy] = {net_idx_by_id[nid] for nid in tie.connected_nets if nid in net_idx_by_id}
            for nid in tie.connected_nets:
                pts = net_terminals.setdefault(nid, [])
                if axy not in pts:
                    pts.append(axy)
            net_tie_realizations.append(
                NetTieRealization(
                    tie_id=tie.tie_id,
                    implementation="single_pad_bridge",
                    pad=anchor,
                )
            )

    # Precompute top-jumper & solder-access masks via geometry_kernel
    top_hole_blocked_grid = gk.build_rect_grid_mask(flush_adj_rects, board)
    top_h_blocked, top_v_blocked = gk.build_ortho_edge_block_masks(flush_adj_rects, board)
    solder_access_mask = gk.build_solder_access_mask(access_zones, board)

    # Precompute IC/module pin escape guards, interior pins, and alternating parity escapes
    pin_side_guard = np.zeros((rows, cols), dtype=np.float32)
    pin_diag_guard = np.zeros((rows, cols), dtype=np.float32)
    interior_pins: set[tuple[int, int]] = set()
    multipin_pin_set: set[tuple[int, int]] = set()
    pin_parity_guard: dict[tuple[int, int], set[tuple[int, int]]] = {}
    corner_esc_cells: dict[tuple[int, int], set[int]] = {}
    for pl in placements:
        p_set = {(pt.x, pt.y) for pt in pl.pin_grid_map.values()}
        if len(p_set) < 3:
            continue
        multipin_pin_set.update(p_set)
        for px, py in p_set:
            same_adj = sum(1 for dx, dy in _DIRS if (px + dx, py + dy) in p_set)
            if same_adj >= 2:
                interior_pins.add((px, py))
            for ddx, ddy in ((-1, -1), (-1, 1), (1, -1), (1, 1)):
                gx, gy = px + ddx, py + ddy
                if 0 <= gx < cols and 0 <= gy < rows and not base_hole_occ[gy, gx]:
                    pin_diag_guard[gy, gx] = min(3.0, pin_diag_guard[gy, gx] + 1.5)
            for dx, dy in _DIRS:
                bx, by = px + dx, py + dy
                if (bx, by) not in p_set:
                    continue
                if (px - dx, py - dy) not in p_set:
                    ex, ey = px - dx, py - dy
                    c_net = int(pin_net_grid[py, px])
                    if c_net >= 0 and len(p_set) >= 4 and 0 <= ex < cols and 0 <= ey < rows and not base_hole_occ[ey, ex]:
                        for gx, gy in ((ex, ey), (ex - dx, ey - dy)):
                            if 0 <= gx < cols and 0 <= gy < rows and (gx, gy) != (px, py) and (gx, gy) not in p_set:
                                corner_esc_cells.setdefault((gx, gy), set()).add(c_net)
                        if dx == 0:
                            for sx_g in (px - 1, px + 1):
                                if 0 <= sx_g < cols and not base_hole_occ[py, sx_g]:
                                    pin_side_guard[py, sx_g] = max(float(pin_side_guard[py, sx_g]), 10.0)
                        else:
                            for sy_g in (py - 1, py + 1):
                                if 0 <= sy_g < rows and not base_hole_occ[sy_g, px]:
                                    pin_side_guard[sy_g, px] = max(float(pin_side_guard[sy_g, px]), 10.0)
        if len(p_set) >= 4:
            cx_p = sum(px for px, _ in p_set) / len(p_set)
            cy_p = sum(py for _, py in p_set) / len(p_set)
            routable_net_idxs_g = {
                net_idx_by_id[n.net_id]
                for n in netlist.nets
                if len(net_terminals.get(n.net_id, [])) >= 2
            }
            by_x: dict[int, list[int]] = {}
            by_y: dict[int, list[int]] = {}
            for px, py in p_set:
                if int(pin_net_grid[py, px]) in routable_net_idxs_g:
                    by_x.setdefault(px, []).append(py)
                    by_y.setdefault(py, []).append(px)
            for px, ys_col in by_x.items():
                if len(ys_col) >= 2:
                    ys_col.sort()
                    runs_y: list[list[int]] = [[ys_col[0]]]
                    for yv in ys_col[1:]:
                        if yv == runs_y[-1][-1] + 1:
                            runs_y[-1].append(yv)
                        else:
                            runs_y.append([yv])
                    out_dx = 1 if px >= cx_p else -1
                    for run in runs_y:
                        if len(run) < 2:
                            continue
                        for k, py in enumerate(run):
                            if (k == 0 or k == len(run) - 1) and (px, py) not in interior_pins:
                                continue
                            disc_x = (px - out_dx) if (k % 2 == 0) else (px + out_dx)
                            opp_x = 2 * px - disc_x
                            opp2_x = opp_x + (opp_x - px)
                            if (
                                0 <= disc_x < cols
                                and not base_hole_occ[py, disc_x]
                                and 0 <= opp_x < cols
                                and not base_hole_occ[py, opp_x]
                                and not any(
                                    (opp2_x + adx, py + ady) in p_set
                                    for adx, ady in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1))
                                )
                            ):
                                pin_parity_guard.setdefault((px, py), set()).add((disc_x, py))
            for py, xs_row in by_y.items():
                if len(xs_row) >= 2:
                    xs_row.sort()
                    runs_x: list[list[int]] = [[xs_row[0]]]
                    for xv in xs_row[1:]:
                        if xv == runs_x[-1][-1] + 1:
                            runs_x[-1].append(xv)
                        else:
                            runs_x.append([xv])
                    out_dy = 1 if py >= cy_p else -1
                    for run in runs_x:
                        if len(run) < 2:
                            continue
                        for k, px in enumerate(run):
                            if (k == 0 or k == len(run) - 1) and (px, py) not in interior_pins:
                                continue
                            disc_y = (py - out_dy) if (k % 2 == 0) else (py + out_dy)
                            opp_y = 2 * py - disc_y
                            opp2_y = opp_y + (opp_y - py)
                            if (
                                0 <= disc_y < rows
                                and not base_hole_occ[disc_y, px]
                                and 0 <= opp_y < rows
                                and not base_hole_occ[opp_y, px]
                                and not any(
                                    (px + adx, opp2_y + ady) in p_set
                                    for adx, ady in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1))
                                )
                            ):
                                pin_parity_guard.setdefault((px, py), set()).add((px, disc_y))

    class_prio = {
        "analog_sensitive": 0,
        "high_freq": 1,
        "digital": 2,
        "signal": 3,
        "power": 5,
        "ground": 4,
    }

    def _base_net_sort_key(n: NetDef) -> tuple[int, int, int, int, str]:
        pts = net_terminals.get(n.net_id, [])
        rule = net_rules.get(n.net_id)
        has_max_len = 0 if (rule and rule.max_length_grids is not None) else 1
        span = 0
        if len(pts) >= 2:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            span = (max(xs) - min(xs)) + (max(ys) - min(ys))
        is_pg = n.net_class in ("power", "ground")
        pin_order = -len(pts) if is_pg else len(pts)
        return (has_max_len, class_prio.get(n.net_class, 5), pin_order, span, n.net_id)

    base_routable_nets = [n for n in netlist.nets if len(net_terminals.get(n.net_id, [])) >= 2]
    base_routable_nets.sort(key=_base_net_sort_key)

    bridge_penalty = 24.0 if strategy_profile == "easy_solder" else 14.0
    bend_penalty = 0.8 if strategy_profile == "easy_solder" else 0.5
    att2_pen = 40.0 if len(base_routable_nets) <= 8 else 3.0
    is_small_netlist = len(base_routable_nets) <= 14 and rows * cols <= 500
    is_med_small_netlist = 9 <= len(base_routable_nets) <= 14 and rows * cols <= 500
    top_entry_cost = 22.0 if is_med_small_netlist else (24.0 if is_small_netlist else 18.0)
    _dist2_halo_offsets = ((2, 0), (-2, 0), (0, 2), (0, -2), (1, 1), (1, -1), (-1, 1), (-1, -1))
    bendable_pin_set = {
        xy
        for xy, (ref, _) in pin_owner.items()
        if ref in comp_by_refdes
        and comp_by_refdes[ref].footprint_id in project.footprints
        and project.footprints[comp_by_refdes[ref].footprint_id].allow_bent_lead
    }
    congestion_hist = np.zeros((rows, cols), dtype=np.float32)

    def _run_routing_pass(
        ordered_nets: Sequence[NetDef],
        power_bend_penalty: float | None = None,
    ) -> tuple[
        list[BottomBareTrace],
        list[TopInsulatedJumper],
        list[BottomInsulatedWire],
        list[UnroutedNet],
        np.ndarray,
        np.ndarray,
        set[str],
        int,
        float,
    ]:
        hole_occ = base_hole_occ.copy()
        bare_net = pin_net_grid.copy()
        solder_att = base_solder_att.copy()
        ok_cnt = np.zeros((rows, cols), dtype=np.int16)
        top_cnt = np.zeros((rows, cols), dtype=np.int16)

        bare_traces: list[BottomBareTrace] = []
        top_jumpers: list[TopInsulatedJumper] = []
        bottom_ok_wires: list[BottomInsulatedWire] = []
        existing_ok_segs: list[PhysicalSegment] = []
        existing_top_segs: list[PhysicalSegment] = []
        unrouted_nets: list[UnroutedNet] = []

        troubled_nets: set[str] = set()
        total_bridge_risks = 0
        total_bends = 0
        total_len = 0.0
        sensitive_len = 0.0
        trace_seq = 0
        ok_seq = 0
        jp_seq = 0

        unrouted_halo = np.zeros((rows, cols), dtype=np.float32)
        for o_net in ordered_nets:
            for px, py in net_terminals.get(o_net.net_id, []):
                w_h = 1.6 if (px, py) in multipin_pin_set else 0.7
                for dx, dy in _dist2_halo_offsets:
                    hx, hy = px + dx, py + dy
                    if 0 <= hx < cols and 0 <= hy < rows:
                        unrouted_halo[hy, hx] += w_h
        routed_net_idxs: set[int] = set()

        # Global Short-Edge Pre-Pass: lock in 1~2 grid straight zero-risk BentLeadBridge paths
        net_comps: dict[str, list[list[tuple[int, int]]]] = {
            o_net.net_id: [[t] for t in net_terminals.get(o_net.net_id, [])]
            for o_net in ordered_nets
        }
        short_cands: list[tuple[int, int, str, int, NetDef, tuple[int, int], tuple[int, int]]] = []
        for o_net in ordered_nets:
            terms_o = net_terminals.get(o_net.net_id, [])
            if len(terms_o) < 2:
                continue
            ni_o = net_idx_by_id[o_net.net_id]
            cp_o = class_prio.get(o_net.net_class, 5)
            for ia in range(len(terms_o)):
                p1 = terms_o[ia]
                if anchor_grid[p1[1], p1[0]]:
                    continue
                for ib in range(ia + 1, len(terms_o)):
                    p2 = terms_o[ib]
                    if anchor_grid[p2[1], p2[0]]:
                        continue
                    if p1[0] != p2[0] and p1[1] != p2[1]:
                        continue
                    d_o = abs(p1[0] - p2[0]) + abs(p1[1] - p2[1])
                    if 1 <= d_o <= 2 and (p1 in bendable_pin_set or p2 in bendable_pin_set or d_o == 1):
                        short_cands.append((d_o, cp_o, o_net.net_id, ni_o, o_net, p1, p2))
        short_cands.sort(key=lambda item: (item[0], item[1], item[2]))

        def _cell_zero_risk(cx: int, cy: int, ni_c: int) -> bool:
            my_comp = int(pin_comp_grid[cy, cx])
            ex_here = exempt_anchors.get((cx, cy))
            for adx, ady in _DIRS:
                ax, ay = cx + adx, cy + ady
                if not (0 <= ax < cols and 0 <= ay < rows):
                    continue
                onet = int(bare_net[ay, ax])
                if onet == -1:
                    onet = int(pin_net_grid[ay, ax])
                if onet == -1:
                    ex_there = exempt_anchors.get((ax, ay))
                    if ex_there is not None and ni_c not in ex_there:
                        return False
                    continue
                if onet == ni_c:
                    continue
                if my_comp >= 0 and int(pin_comp_grid[ay, ax]) == my_comp:
                    continue
                if ex_here is not None and ni_c in ex_here and onet in ex_here:
                    continue
                ex_there = exempt_anchors.get((ax, ay))
                if ex_there is not None and ni_c in ex_there and onet in ex_there:
                    continue
                return False
            return True

        # Precompute DIP-8 interior pins (>= 2 same-component 4-neighbors on an 8-pin part)
        dip8_interior_pins: set[tuple[int, int]] = set()
        comp_pin_coords: dict[int, list[tuple[int, int]]] = {}
        ys_p, xs_p = np.where(pin_comp_grid >= 0)
        for py_c, px_c in zip(ys_p.tolist(), xs_p.tolist()):
            c_id = int(pin_comp_grid[py_c, px_c])
            comp_pin_coords.setdefault(c_id, []).append((px_c, py_c))
        for c_id, c_pts in comp_pin_coords.items():
            if len(c_pts) != 8:
                continue
            for px_c, py_c in c_pts:
                same_nb = 0
                for adx, ady in _DIRS:
                    nx_c, ny_c = px_c + adx, py_c + ady
                    if 0 <= nx_c < cols and 0 <= ny_c < rows and int(pin_comp_grid[ny_c, nx_c]) == c_id:
                        same_nb += 1
                if same_nb >= 2:
                    dip8_interior_pins.add((px_c, py_c))

        # Dynamic Last-Escape Protection: track clean 4-neighbor escapes of unrouted pins
        tracked_pins: list[tuple[int, int, int]] = []
        for o_net in ordered_nets:
            ni_t = net_idx_by_id[o_net.net_id]
            for px, py in net_terminals.get(o_net.net_id, []):
                if (px, py) in dip8_interior_pins:
                    continue
                if not anchor_grid[py, px] and int(pin_net_grid[py, px]) == ni_t:
                    tracked_pins.append((px, py, ni_t))

        d2_threat_at: list[list[list[tuple[int, int, int]]]] = [[[] for _ in range(cols)] for _ in range(rows)]
        for p_id, (px, py, p_net) in enumerate(tracked_pins):
            for dx, dy in _dist2_halo_offsets:
                hx, hy = px + dx, py + dy
                if 0 <= hx < cols and 0 <= hy < rows:
                    kill_bits = 0
                    for b_i, (edx, edy) in enumerate(_DIRS):
                        if abs((px + edx) - hx) + abs((py + edy) - hy) == 1:
                            kill_bits |= 1 << b_i
                    if kill_bits:
                        d2_threat_at[hy][hx].append((p_id, p_net, kill_bits))

        def _refresh_esc_masks(active_net_set: set[int]) -> list[int]:
            masks = [0] * len(tracked_pins)
            for p_id, (px, py, p_net) in enumerate(tracked_pins):
                if p_net not in active_net_set or not _cell_zero_risk(px, py, p_net):
                    continue
                m_bits = 0
                for b_i, (edx, edy) in enumerate(_DIRS):
                    ex, ey = px + edx, py + edy
                    if 0 <= ex < cols and 0 <= ey < rows:
                        ow = int(bare_net[ey, ex])
                        if ow == p_net:
                            m_bits |= 1 << b_i
                        elif ow == -1 and not hole_occ[ey, ex] and _cell_zero_risk(ex, ey, p_net):
                            can_step = False
                            for fdx, fdy in _DIRS:
                                fx, fy = ex + fdx, ey + fdy
                                if (fx, fy) != (px, py) and 0 <= fx < cols and 0 <= fy < rows:
                                    fow = int(bare_net[fy, fx])
                                    if fow == p_net or (fow == -1 and _cell_zero_risk(fx, fy, p_net)):
                                        can_step = True
                                        break
                            if can_step:
                                m_bits |= 1 << b_i
                masks[p_id] = m_bits
            return masks

        unrouted_net_set = {net_idx_by_id[o_net.net_id] for o_net in ordered_nets}
        cur_esc_mask = _refresh_esc_masks(unrouted_net_set)

        for d_o, _, nid_o, ni_o, o_net, p1, p2 in short_cands:
            att_cap_o = 2 if att2_pen > 10.0 else max_att
            if int(solder_att[p1[1], p1[0]]) >= att_cap_o or int(solder_att[p2[1], p2[0]]) >= att_cap_o:
                continue
            c_list = net_comps[nid_o]
            c1 = next((idx_c for idx_c, pts_c in enumerate(c_list) if p1 in pts_c), -1)
            c2 = next((idx_c for idx_c, pts_c in enumerate(c_list) if p2 in pts_c), -1)
            if c1 < 0 or c2 < 0 or c1 == c2:
                continue
            exp_pts = _expand_ortho_xy([p1, p2])
            mid_ok = True
            for ex, ey in exp_pts[1:-1]:
                if hole_occ[ey, ex] or anchor_grid[ey, ex] or int(bare_net[ey, ex]) not in (-1, ni_o):
                    mid_ok = False
                    break
            if not mid_ok:
                continue
            if any(
                p_net != ni_o and cur_esc_mask[p_id] != 0 and (cur_esc_mask[p_id] & ~kb) == 0
                for ex, ey in exp_pts[1:-1]
                for p_id, p_net, kb in d2_threat_at[ey][ex]
            ):
                continue
            if any(float(pin_side_guard[ey, ex]) > 0.0 for ex, ey in exp_pts):
                continue
            if len(exp_pts) >= 2 and (
                exp_pts[1] in pin_parity_guard.get(p1, ())
                or exp_pts[-2] in pin_parity_guard.get(p2, ())
            ):
                continue
            if not all(_cell_zero_risk(ex, ey, ni_o) for ex, ey in exp_pts):
                continue
            trace_seq += 1
            wps_gps = _xy_to_gps([p1, p2])
            bare_traces.append(
                BottomBareTrace(
                    trace_id=f"tr_{trace_seq:04d}",
                    net_id=nid_o,
                    start_pad=GridPoint(x=p1[0], y=p1[1]),
                    end_pad=GridPoint(x=p2[0], y=p2[1]),
                    path_points=wps_gps,
                    routing_method="tinned_copper_wire",
                    trace_width_mm=0.6,
                    wire_diameter_mm=0.6,
                    is_power_trunk=o_net.net_class in ("power", "ground"),
                )
            )
            for ex, ey in exp_pts:
                if not anchor_grid[ey, ex]:
                    bare_net[ey, ex] = ni_o
            solder_att[p1[1], p1[0]] += 1
            solder_att[p2[1], p2[0]] += 1
            total_len += d_o
            if o_net.net_class in ("analog_sensitive", "high_freq"):
                sensitive_len += d_o
            keep_ci, drop_ci = (c1, c2) if c1 < c2 else (c2, c1)
            for pt_m in (*c_list[drop_ci], *exp_pts):
                if pt_m not in c_list[keep_ci]:
                    c_list[keep_ci].append(pt_m)
            c_list.pop(drop_ci)
            cur_esc_mask = _refresh_esc_masks(unrouted_net_set)

        for net in ordered_nets:
            unrouted_net_set.discard(net_idx_by_id[net.net_id])
            cur_esc_mask = _refresh_esc_masks(unrouted_net_set)
            for px, py in net_terminals.get(net.net_id, []):
                w_h = 1.6 if (px, py) in multipin_pin_set else 0.7
                for dx, dy in _dist2_halo_offsets:
                    hx, hy = px + dx, py + dy
                    if 0 <= hx < cols and 0 <= hy < rows:
                        unrouted_halo[hy, hx] = max(0.0, float(unrouted_halo[hy, hx]) - w_h)

            if deadline is not None and time.monotonic() >= deadline:
                rem_pts = net_terminals.get(net.net_id, [])
                if len(rem_pts) >= 2:
                    unrouted_nets.append(
                        UnroutedNet(
                            net_id=net.net_id,
                            disconnected_components=[_xy_to_gps(rem_pts)],
                            reason="Routing deadline reached",
                        )
                    )
                    troubled_nets.add(net.net_id)
                continue

            terminals = list(net_terminals[net.net_id])
            if len(terminals) < 2:
                continue
            n_idx = net_idx_by_id[net.net_id]
            rule = net_rules.get(net.net_id)
            allow_ok = craft.allow_bottom_insulated_wire and not (rule and rule.forbid_bottom_ok_wire)
            allow_top = not (rule and rule.forbid_top_jumper)
            net_bend_pen = (
                power_bend_penalty
                if (power_bend_penalty is not None and net.net_class in ("power", "ground"))
                else bend_penalty
            )

            # 2-Phase Union-Find Component Merging (starting from short-edge pre-pass components)
            comps: list[list[tuple[int, int]]] = net_comps[net.net_id]
            net_len = 0.0
            failed_pts: list[tuple[int, int]] = []

            def _elig_src(comp: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
                raw = [s for s in comp if int(solder_att[s[1], s[0]]) < max_att]
                non_hog = [
                    s for s in raw if not (bool(anchor_grid[s[1], s[0]]) and int(solder_att[s[1], s[0]]) >= 1)
                ]
                return non_hog if non_hog else raw

            def _find_comp_idx(pt: tuple[int, int], exclude_ci: int) -> int:
                for idx_c, c_pts in enumerate(comps):
                    if idx_c != exclude_ci and pt in c_pts:
                        return idx_c
                return -1

            def _commit_u_res(
                u_res_val: tuple[
                    tuple[int, int],
                    tuple[int, int],
                    list[tuple[int, int]] | None,
                    list[tuple[int, int]] | None,
                    list[tuple[int, int]] | None,
                    int,
                ],
                src_ci: int,
                dst_ci: int,
            ) -> None:
                nonlocal trace_seq, jp_seq, net_len, total_len, sensitive_len, total_bends, total_bridge_risks
                _, _, pre_xy, top_xy, suf_xy, risk_cnt = u_res_val
                added_pts: list[tuple[int, int]] = []
                for bare_part in (pre_xy, suf_xy):
                    if bare_part is not None and len(bare_part) >= 2:
                        trace_seq += 1
                        wps_gps = _xy_to_gps(bare_part)
                        bare_traces.append(
                            BottomBareTrace(
                                trace_id=f"tr_{trace_seq:04d}",
                                net_id=net.net_id,
                                start_pad=GridPoint(x=bare_part[0][0], y=bare_part[0][1]),
                                end_pad=GridPoint(x=bare_part[-1][0], y=bare_part[-1][1]),
                                path_points=wps_gps,
                                routing_method="tinned_copper_wire",
                                trace_width_mm=0.6,
                                wire_diameter_mm=0.6,
                                is_power_trunk=net.net_class in ("power", "ground"),
                            )
                        )
                        for ex, ey in _expand_ortho_xy(bare_part):
                            if not anchor_grid[ey, ex]:
                                bare_net[ey, ex] = n_idx
                            added_pts.append((ex, ey))
                        solder_att[bare_part[0][1], bare_part[0][0]] += 1
                        solder_att[bare_part[-1][1], bare_part[-1][0]] += 1
                        seg_len = sum(abs(bare_part[i][0] - bare_part[i + 1][0]) + abs(bare_part[i][1] - bare_part[i + 1][1]) for i in range(len(bare_part) - 1))
                        net_len += seg_len
                        total_len += seg_len
                        if net.net_class in ("analog_sensitive", "high_freq"):
                            sensitive_len += seg_len
                        total_bends += count_path_bends(wps_gps)

                if top_xy is not None and len(top_xy) >= 2:
                    h1, h2 = top_xy[0], top_xy[-1]
                    jp_seq += 1
                    jid = f"jp_{jp_seq:04d}"
                    wps_gps = _xy_to_gps(top_xy)
                    jp_len_mm = sum(
                        gk.euclidean_distance_mm(gk.grid_to_mm(wps_gps[i], board), gk.grid_to_mm(wps_gps[i + 1], board))
                        for i in range(len(wps_gps) - 1)
                    )
                    top_jumpers.append(
                        TopInsulatedJumper(
                            jumper_id=jid,
                            net_id=net.net_id,
                            start_hole=GridPoint(x=h1[0], y=h1[1]),
                            end_hole=GridPoint(x=h2[0], y=h2[1]),
                            waypoints=wps_gps,
                            length_mm=max(0.5, round(jp_len_mm, 2)),
                        )
                    )
                    existing_top_segs.append(_make_dummy_top_segment(jid, net.net_id, wps_gps))
                    hole_occ[h1[1], h1[0]] = True
                    hole_occ[h2[1], h2[0]] = True
                    bare_net[h1[1], h1[0]] = n_idx
                    bare_net[h2[1], h2[0]] = n_idx
                    solder_att[h1[1], h1[0]] += 1
                    solder_att[h2[1], h2[0]] += 1
                    for ex, ey in _expand_ortho_xy(top_xy):
                        top_cnt[ey, ex] += 1
                    added_pts.extend((h1, h2))
                    troubled_nets.add(net.net_id)
                    seg_len = sum(abs(top_xy[i][0] - top_xy[i + 1][0]) + abs(top_xy[i][1] - top_xy[i + 1][1]) for i in range(len(top_xy) - 1))
                    net_len += seg_len
                    total_len += seg_len
                    if net.net_class in ("analog_sensitive", "high_freq"):
                        sensitive_len += seg_len
                    total_bends += count_path_bends(wps_gps)

                total_bridge_risks += risk_cnt
                if risk_cnt > 0:
                    troubled_nets.add(net.net_id)

                keep_ci, drop_ci = (src_ci, dst_ci) if src_ci < dst_ci else (dst_ci, src_ci)
                for pt_m in (*comps[drop_ci], *added_pts):
                    if pt_m not in comps[keep_ci]:
                        comps[keep_ci].append(pt_m)
                comps.pop(drop_ci)

            def _commit_ok(ok_val: tuple[tuple[int, int], tuple[int, int], list[tuple[int, int]]], src_ci: int, dst_ci: int) -> None:
                nonlocal ok_seq, net_len, total_len, sensitive_len, total_bends
                src, dst, wps_xy = ok_val
                ok_seq += 1
                wid = f"ok_{ok_seq:04d}"
                wps_gps = _xy_to_gps(wps_xy)
                length_mm = sum(
                    gk.euclidean_distance_mm(gk.grid_to_mm(wps_gps[i], board), gk.grid_to_mm(wps_gps[i + 1], board))
                    for i in range(len(wps_gps) - 1)
                )
                bottom_ok_wires.append(
                    BottomInsulatedWire(
                        wire_id=wid,
                        net_id=net.net_id,
                        start_pad=GridPoint(x=src[0], y=src[1]),
                        end_pad=GridPoint(x=dst[0], y=dst[1]),
                        waypoints=wps_gps,
                        length_mm=max(0.5, round(length_mm, 2)),
                    )
                )
                existing_ok_segs.append(_make_dummy_ok_segment(wid, net.net_id, wps_gps))
                for ex, ey in _expand_ortho_xy(wps_xy):
                    ok_cnt[ey, ex] += 1
                solder_att[src[1], src[0]] += 1
                solder_att[dst[1], dst[0]] += 1
                troubled_nets.add(net.net_id)
                seg_len = sum(abs(wps_xy[i][0] - wps_xy[i + 1][0]) + abs(wps_xy[i][1] - wps_xy[i + 1][1]) for i in range(len(wps_xy) - 1))
                net_len += seg_len
                total_len += seg_len
                if net.net_class in ("analog_sensitive", "high_freq"):
                    sensitive_len += seg_len
                total_bends += count_path_bends(wps_gps)
                keep_ci, drop_ci = (src_ci, dst_ci) if src_ci < dst_ci else (dst_ci, src_ci)
                for pt_m in comps[drop_ci]:
                    if pt_m not in comps[keep_ci]:
                        comps[keep_ci].append(pt_m)
                comps.pop(drop_ci)

            def _has_bare_escape(pt: tuple[int, int], net_i: int) -> bool:
                px, py = pt
                my_comp = int(pin_comp_grid[py, px])
                ex_here = exempt_anchors.get(pt)
                for dx, dy in _DIRS:
                    ax, ay = px + dx, py + dy
                    if not (0 <= ax < cols and 0 <= ay < rows):
                        continue
                    onet = int(bare_net[ay, ax])
                    if onet == -1:
                        onet = int(pin_net_grid[ay, ax])
                    if onet != -1 and onet != net_i:
                        if not (my_comp >= 0 and int(pin_comp_grid[ay, ax]) == my_comp) and not (
                            ex_here is not None and net_i in ex_here and onet in ex_here
                        ):
                            return False
                for dx, dy in _DIRS:
                    nx_, ny_ = px + dx, py + dy
                    if not (0 <= nx_ < cols and 0 <= ny_ < rows):
                        continue
                    ex_n = exempt_anchors.get((nx_, ny_))
                    if ex_n is not None:
                        if net_i in ex_n:
                            return True
                        continue
                    owner = int(bare_net[ny_, nx_])
                    if owner == net_i:
                        return True
                    if owner == -1:
                        n_ok = True
                        for adx, ady in _DIRS:
                            ax, ay = nx_ + adx, ny_ + ady
                            if 0 <= ax < cols and 0 <= ay < rows:
                                onet = int(bare_net[ay, ax])
                                if onet == -1:
                                    onet = int(pin_net_grid[ay, ax])
                                if onet != -1 and onet != net_i:
                                    n_ok = False
                                    break
                        if n_ok:
                            return True
                return False

            # Phase 1: Fast pure layer-0 zero-risk bare merging across closest escapable components
            bare_stuck: set[int] = set()
            while len(comps) > 1:
                if deadline is not None and time.monotonic() >= deadline:
                    break
                best_pair_ci = None
                best_pair_d = 10**9
                for ci_a in range(len(comps)):
                    if id(comps[ci_a]) in bare_stuck:
                        continue
                    src_a = [p for p in _elig_src(comps[ci_a]) if _has_bare_escape(p, n_idx)]
                    if not src_a:
                        bare_stuck.add(id(comps[ci_a]))
                        continue
                    for ci_b in range(len(comps)):
                        if ci_a == ci_b:
                            continue
                        tgt_b = [t for t in comps[ci_b] if int(solder_att[t[1], t[0]]) < max_att and _has_bare_escape(t, n_idx)]
                        if not tgt_b:
                            continue
                        d_ab = min(abs(ax - bx) + abs(ay - by) for ax, ay in src_a for bx, by in tgt_b)
                        if d_ab < best_pair_d:
                            best_pair_d = d_ab
                            best_pair_ci = ci_a
                if best_pair_ci is None:
                    break

                ci = best_pair_ci
                elig_sources = [p for p in _elig_src(comps[ci]) if _has_bare_escape(p, n_idx)]
                elig_targets = {
                    t
                    for k, c_pts in enumerate(comps)
                    if k != ci
                    for t in c_pts
                    if int(solder_att[t[1], t[0]]) < max_att and _has_bare_escape(t, n_idx)
                }
                if not elig_sources or not elig_targets:
                    bare_stuck.add(id(comps[ci]))
                    continue

                min_h = min(abs(sx - tx) + abs(sy - ty) for sx, sy in elig_sources for tx, ty in elig_targets)
                if rows * cols > 1000:
                    if net.net_class == "analog_sensitive":
                        step1a_cap = min_h + 8
                    elif net.net_class == "high_freq":
                        step1a_cap = min_h + 8 if len(terminals) == 2 else min_h + 12
                    elif net.net_class in ("power", "ground"):
                        step1a_cap = min_h + 70
                    else:
                        step1a_cap = min_h + 32
                elif rows * cols > 600:
                    if net.net_class in ("analog_sensitive", "high_freq"):
                        step1a_cap = min_h + 14
                    elif net.net_class in ("power", "ground"):
                        step1a_cap = min_h + 70
                    else:
                        step1a_cap = min_h + 32
                else:
                    if net.net_class in ("analog_sensitive", "high_freq"):
                        step1a_cap = min_h + 10
                    elif net.net_class in ("digital", "signal"):
                        step1a_cap = min_h + (24 if rows * cols >= 500 else 14)
                    elif len(terminals) <= 4:
                        step1a_cap = min_h + (14 if is_med_small_netlist else 16)
                    else:
                        step1a_cap = min_h + (14 if is_med_small_netlist else 24)

                bare_res = _astar_bottom_bare_multi(
                    elig_sources,
                    elig_targets,
                    n_idx,
                    rows,
                    cols,
                    bare_net,
                    pin_net_grid,
                    pin_comp_grid,
                    exempt_anchors,
                    solder_att,
                    congestion_hist,
                    bridge_penalty,
                    net_bend_pen,
                    allow_bridge_risk=False,
                    max_path_steps=step1a_cap,
                    pin_side_guard=pin_side_guard,
                    pin_diag_guard=pin_diag_guard,
                    unrouted_halo=unrouted_halo,
                    pin_parity_guard=pin_parity_guard,
                    att2_pen=att2_pen,
                    deadline=deadline,
                    corner_esc_cells=corner_esc_cells, routed_nets=routed_net_idxs,
                    d2_threat_at=d2_threat_at, cur_esc_mask=cur_esc_mask,
                )
                if bare_res is not None:
                    dst_ci = _find_comp_idx(bare_res[1], ci)
                    if dst_ci >= 0:
                        _commit_u_res((bare_res[0], bare_res[1], bare_res[2], None, None, bare_res[3]), ci, dst_ci)
                        bare_stuck.clear()
                        continue
                bare_stuck.add(id(comps[ci]))

            def _comp_can_hop(c_pts: Sequence[tuple[int, int]]) -> bool:
                return any(
                    (
                        int(solder_att[p[1], p[0]]) < max_att
                        and (
                            (
                                not hole_occ[p[1], p[0]]
                                and not top_hole_blocked_grid[p[1], p[0]]
                                and not anchor_grid[p[1], p[0]]
                            )
                            or _has_bare_escape(p, n_idx)
                        )
                    )
                    for p in c_pts
                )

            # Phase 2: Bridge remaining disconnected trees (escapable closest-first, trapped last)
            merged_in_phase2 = False
            while len(comps) > 1:
                escapable_ids = [idx_c for idx_c in range(len(comps)) if _comp_can_hop(comps[idx_c])]
                if len(escapable_ids) >= 2:
                    ci = min(
                        escapable_ids,
                        key=lambda idx_c: (
                            min(
                                abs(a[0] - b[0]) + abs(a[1] - b[1])
                                for a in comps[idx_c]
                                for k in escapable_ids
                                if k != idx_c
                                for b in comps[k]
                            ),
                            len(comps[idx_c]),
                        ),
                    )
                else:
                    ci = min(range(len(comps)), key=lambda idx_c: len(comps[idx_c]))
                elig_sources = _elig_src(comps[ci])
                elig_targets = {
                    t
                    for k, c_pts in enumerate(comps)
                    if k != ci
                    for t in c_pts
                    if int(solder_att[t[1], t[0]]) < max_att
                }
                if not elig_sources or not elig_targets:
                    for k, c_pts in enumerate(comps):
                        if k != ci:
                            failed_pts.extend(c_pts)
                    break

                min_h = min(abs(sx - tx) + abs(sy - ty) for sx, sy in elig_sources for tx, ty in elig_targets)
                u_res = None
                hop_pops = 8000 if rows * cols > 600 else 5000
                src_can_hop = any(
                    (
                        not hole_occ[p[1], p[0]]
                        and not top_hole_blocked_grid[p[1], p[0]]
                        and not anchor_grid[p[1], p[0]]
                    )
                    or _has_bare_escape(p, n_idx)
                    for p in elig_sources
                )
                tgt_can_hop = any(
                    (
                        not hole_occ[t[1], t[0]]
                        and not top_hole_blocked_grid[t[1], t[0]]
                        and not anchor_grid[t[1], t[0]]
                    )
                    or _has_bare_escape(t, n_idx)
                    for t in elig_targets
                )

                # Post-merge zero-risk bare retry if prior Phase 2 bridges added new pads
                if merged_in_phase2 and src_can_hop and tgt_can_hop:
                    if rows * cols > 1000:
                        if net.net_class == "analog_sensitive":
                            p2_cap = min_h + 12
                        elif net.net_class == "high_freq":
                            p2_cap = min_h + 12 if len(terminals) == 2 else min_h + 18
                        elif net.net_class in ("power", "ground"):
                            p2_cap = min_h + 70
                        else:
                            p2_cap = min_h + 32
                    elif rows * cols > 600:
                        if net.net_class in ("analog_sensitive", "high_freq"):
                            p2_cap = min_h + 20
                        elif net.net_class in ("power", "ground"):
                            p2_cap = min_h + 70
                        else:
                            p2_cap = min_h + 32
                    else:
                        if net.net_class in ("analog_sensitive", "high_freq"):
                            p2_cap = min_h + 18
                        elif net.net_class in ("digital", "signal"):
                            p2_cap = min_h + 16
                        elif len(terminals) <= 4:
                            p2_cap = min_h + (14 if is_med_small_netlist else 18)
                        else:
                            p2_cap = min_h + (12 if is_med_small_netlist else 26)
                    bare_p2 = _astar_bottom_bare_multi(
                        elig_sources,
                        elig_targets,
                        n_idx,
                        rows,
                        cols,
                        bare_net,
                        pin_net_grid,
                        pin_comp_grid,
                        exempt_anchors,
                        solder_att,
                        congestion_hist,
                        bridge_penalty,
                        net_bend_pen,
                        allow_bridge_risk=False,
                        max_path_steps=p2_cap,
                        pin_side_guard=pin_side_guard,
                        pin_diag_guard=pin_diag_guard,
                        unrouted_halo=unrouted_halo,
                        pin_parity_guard=pin_parity_guard,
                        att2_pen=att2_pen,
                        deadline=deadline,
                        corner_esc_cells=corner_esc_cells, routed_nets=routed_net_idxs,
                        d2_threat_at=d2_threat_at, cur_esc_mask=cur_esc_mask,
                    )
                    if bare_p2 is not None:
                        u_res = (bare_p2[0], bare_p2[1], bare_p2[2], None, None, bare_p2[3])

                # Step 1b: Bounded 2-layer zero-risk hop A* (bare + <=18/26 grid top_insulated bridge)
                if u_res is None and allow_top and src_can_hop and tgt_can_hop:
                    is_sens_here = net.net_class in ("analog_sensitive", "high_freq")
                    pg_top_cost = 26.0 if (rows * cols > 600 and net.net_class in ("power", "ground")) else top_entry_cost
                    m_top_st = (min(18, min_h + 10) if (rows * cols > 1000 and is_sens_here) else (26 if rows * cols > 600 else 18))
                    m_tot_st = (min_h + 16) if (rows * cols > 1000 and is_sens_here) else None
                    u_res = _astar_unified_2layer(
                        elig_sources,
                        elig_targets,
                        net.net_id,
                        n_idx,
                        rows,
                        cols,
                        max_att,
                        bare_net,
                        pin_net_grid,
                        pin_comp_grid,
                        hole_occ,
                        top_hole_blocked_grid,
                        anchor_grid,
                        exempt_anchors,
                        solder_att,
                        congestion_hist,
                        top_h_blocked,
                        top_v_blocked,
                        top_cnt,
                        existing_top_segs,
                        board,
                        craft.max_stacked_insulated_wires,
                        craft.max_top_wire_stack_height_mm,
                        bridge_penalty,
                        net_bend_pen,
                        allow_top=True,
                        allow_bridge_risk=False,
                        max_pops=hop_pops,
                        max_top_steps=m_top_st,
                        pin_side_guard=pin_side_guard,
                        pin_diag_guard=pin_diag_guard,
                        unrouted_halo=unrouted_halo,
                        pin_parity_guard=pin_parity_guard,
                        top_entry_cost=pg_top_cost,
                        att2_pen=att2_pen,
                        deadline=deadline,
                        corner_esc_cells=corner_esc_cells, routed_nets=routed_net_idxs,
                        max_total_steps=m_tot_st,
                        d2_threat_at=d2_threat_at, cur_esc_mask=cur_esc_mask,
                    )

                # Step 1c: Dedicated TopInsulatedJumper with 0~3 grid empty-hole stubs
                if u_res is None and allow_top and src_can_hop and tgt_can_hop:
                    is_sens_1c = net.net_class in ("analog_sensitive", "high_freq")
                    mbd_1c = 7 if (rows * cols > 1000 and is_sens_1c) else 10
                    src_entries = _find_jumper_entry_holes(
                        elig_sources,
                        n_idx,
                        rows,
                        cols,
                        max_att,
                        hole_occ,
                        top_hole_blocked_grid,
                        anchor_grid,
                        bare_net,
                        pin_net_grid,
                        pin_comp_grid,
                        exempt_anchors,
                        solder_att,
                        allow_stub_risk=False,
                        max_entries=32,
                        toward_pts=list(elig_targets),
                        corner_esc_cells=corner_esc_cells, routed_nets=routed_net_idxs,
                        d2_threat_at=d2_threat_at, cur_esc_mask=cur_esc_mask,
                        pin_side_guard=pin_side_guard, pin_parity_guard=pin_parity_guard,
                        max_blocked_depth=mbd_1c,
                    )
                    dst_entries = _find_jumper_entry_holes(
                        list(elig_targets),
                        n_idx,
                        rows,
                        cols,
                        max_att,
                        hole_occ,
                        top_hole_blocked_grid,
                        anchor_grid,
                        bare_net,
                        pin_net_grid,
                        pin_comp_grid,
                        exempt_anchors,
                        solder_att,
                        allow_stub_risk=False,
                        max_entries=32,
                        toward_pts=elig_sources,
                        corner_esc_cells=corner_esc_cells, routed_nets=routed_net_idxs,
                        d2_threat_at=d2_threat_at, cur_esc_mask=cur_esc_mask,
                        pin_side_guard=pin_side_guard, pin_parity_guard=pin_parity_guard,
                        max_blocked_depth=mbd_1c,
                    )
                    if src_entries and dst_entries:
                        jp_res = _astar_top_jumper_multi(
                            src_entries,
                            dst_entries,
                            net.net_id,
                            rows,
                            cols,
                            top_h_blocked,
                            top_v_blocked,
                            top_cnt,
                            existing_top_segs,
                            board,
                            craft.max_stacked_insulated_wires,
                            craft.max_top_wire_stack_height_mm,
                            max_path_steps=min_h + (10 if (rows * cols > 1000 and is_sens_1c) else 24),
                            deadline=deadline,
                        )
                        if jp_res is not None:
                            h1, stub1, h2, stub2, top_wps = jp_res
                            pre_s = stub1 if len(stub1) >= 2 else None
                            suf_s = list(reversed(stub2)) if len(stub2) >= 2 else None
                            src_p = stub1[0] if stub1 else h1
                            dst_p = stub2[0] if stub2 else h2
                            u_res = (src_p, dst_p, pre_s, top_wps, suf_s, 0)

                ok_res_pre = None

                # Step 2: Clean BottomInsulatedWire (0 bridge risk) BEFORE bridge-risk Step 3
                if u_res is None and allow_ok:
                    ok_res_pre = _find_ok_wire_multi(
                        elig_sources,
                        elig_targets,
                        net.net_id,
                        n_idx,
                        existing_ok_segs,
                        ok_cnt,
                        pin_net_grid,
                        solder_access_mask,
                        solder_att,
                        board,
                        craft.max_stacked_insulated_wires,
                        craft.max_bottom_wire_stack_height_mm,
                        att2_pen=att2_pen,
                        deadline=deadline,
                    )

                # Step 3: Score-optimal fallback when ok_cap reached or allow_ok=False
                if u_res is None and ok_res_pre is None:
                    bare_fb = _astar_bottom_bare_multi(
                        elig_sources,
                        elig_targets,
                        n_idx,
                        rows,
                        cols,
                        bare_net,
                        pin_net_grid,
                        pin_comp_grid,
                        exempt_anchors,
                        solder_att,
                        congestion_hist,
                        bridge_penalty=24.0,
                        bend_penalty=net_bend_pen,
                        allow_bridge_risk=True,
                        max_path_steps=min_h + 16,
                        pin_side_guard=pin_side_guard,
                        pin_diag_guard=pin_diag_guard,
                        unrouted_halo=unrouted_halo,
                        pin_parity_guard=pin_parity_guard,
                        att2_pen=att2_pen,
                        deadline=deadline,
                        corner_esc_cells=corner_esc_cells, routed_nets=routed_net_idxs,
                        d2_threat_at=d2_threat_at, cur_esc_mask=cur_esc_mask,
                    )
                    if bare_fb is not None and (bare_fb[3] == 0 or (not allow_ok and bare_fb[3] <= 1 and total_bridge_risks < 2)):
                        u_res = (bare_fb[0], bare_fb[1], bare_fb[2], None, None, bare_fb[3])
                    else:
                        top_fb = None
                        if allow_top:
                            top_cand = _astar_unified_2layer(
                                elig_sources,
                                elig_targets,
                                net.net_id,
                                n_idx,
                                rows,
                                cols,
                                max_att,
                                bare_net,
                                pin_net_grid,
                                pin_comp_grid,
                                hole_occ,
                                top_hole_blocked_grid,
                                anchor_grid,
                                exempt_anchors,
                                solder_att,
                                congestion_hist,
                                top_h_blocked,
                                top_v_blocked,
                                top_cnt,
                                existing_top_segs,
                                board,
                                craft.max_stacked_insulated_wires,
                                craft.max_top_wire_stack_height_mm,
                                bridge_penalty=24.0,
                                bend_penalty=net_bend_pen,
                                allow_top=True,
                                allow_bridge_risk=not allow_ok,
                                max_pops=hop_pops,
                                max_top_steps=14,
                                pin_side_guard=pin_side_guard,
                                pin_diag_guard=pin_diag_guard,
                                unrouted_halo=unrouted_halo,
                                pin_parity_guard=pin_parity_guard,
                                top_entry_cost=top_entry_cost,
                                att2_pen=att2_pen,
                                deadline=deadline,
                                d2_threat_at=d2_threat_at, cur_esc_mask=cur_esc_mask,
                            )
                            if top_cand is not None:
                                if top_cand[5] == 0 or (not allow_ok and top_cand[5] <= 1 and total_bridge_risks < 2):
                                    u_res = top_cand
                                else:
                                    top_fb = top_cand

                        if u_res is None and allow_ok:
                            ok_res_pre = _find_ok_wire_multi(
                                elig_sources,
                                elig_targets,
                                net.net_id,
                                n_idx,
                                existing_ok_segs,
                                ok_cnt,
                                pin_net_grid,
                                solder_access_mask,
                                solder_att,
                                board,
                                craft.max_stacked_insulated_wires,
                                craft.max_bottom_wire_stack_height_mm,
                                att2_pen=att2_pen,
                                deadline=deadline,
                            )

                        if u_res is None and ok_res_pre is None:
                            if top_fb is not None:
                                u_res = top_fb
                            elif bare_fb is not None:
                                u_res = (bare_fb[0], bare_fb[1], bare_fb[2], None, None, bare_fb[3])
                            else:
                                bare_unb = _astar_bottom_bare_multi(
                                    elig_sources,
                                    elig_targets,
                                    n_idx,
                                    rows,
                                    cols,
                                    bare_net,
                                    pin_net_grid,
                                    pin_comp_grid,
                                    exempt_anchors,
                                    solder_att,
                                    congestion_hist,
                                    bridge_penalty=24.0,
                                    bend_penalty=net_bend_pen,
                                    allow_bridge_risk=True,
                                    max_path_steps=None,
                                    att2_pen=att2_pen,
                                    deadline=deadline,
                                )
                                if bare_unb is not None:
                                    u_res = (bare_unb[0], bare_unb[1], bare_unb[2], None, None, bare_unb[3])

                if u_res is not None:
                    dst_ci = _find_comp_idx(u_res[1], ci)
                    if dst_ci >= 0:
                        _commit_u_res(u_res, ci, dst_ci)
                        merged_in_phase2 = True
                        continue

                if ok_res_pre is not None:
                    dst_ci = _find_comp_idx(ok_res_pre[1], ci)
                    if dst_ci >= 0:
                        _commit_ok(ok_res_pre, ci, dst_ci)
                        merged_in_phase2 = True
                        continue

                for k, c_pts in enumerate(comps):
                    if k != ci:
                        failed_pts.extend(c_pts)
                break

            if failed_pts:
                troubled_nets.add(net.net_id)
                unrouted_nets.append(
                    UnroutedNet(
                        net_id=net.net_id,
                        disconnected_components=[_xy_to_gps(comps[0]), _xy_to_gps(failed_pts)],
                        reason=f"Could not route {len(failed_pts)} terminal(s) without violating layer/attachment constraints",
                    )
                )
            elif rule and rule.max_length_grids is not None and net_len > rule.max_length_grids:
                troubled_nets.add(net.net_id)
            routed_net_idxs.add(n_idx)

        max_att_seen = int(np.max(solder_att)) if solder_att.size else 0
        ok_cap_pass = 2 if len(base_routable_nets) <= 14 else 4
        ok_over = max(0, len(bottom_ok_wires) - ok_cap_pass) if len(base_routable_nets) <= 22 else 0
        bent_pins_used: set[tuple[int, int]] = set()
        for tr in bare_traces:
            if len(tr.path_points) >= 2:
                p_s = (tr.start_pad.x, tr.start_pad.y)
                p_e = (tr.end_pad.x, tr.end_pad.y)
                if p_s in bendable_pin_set:
                    bent_pins_used.add(p_s)
                if p_e in bendable_pin_set:
                    bent_pins_used.add(p_e)
        est_bent = min(len(bendable_pin_set), int(round(0.85 * len(bent_pins_used))))
        # Proxy mirrors scoring.py easy_solder weighted sub-scores + continuous gradient
        sold_sc = min(
            100.0,
            max(
                0.0,
                100.0
                - 12.0 * total_bridge_risks
                - 5.0 * len(bottom_ok_wires)
                - 3.0 * len(top_jumpers)
                - 4.0 * max(0, max_att_seen - 2)
                + 2.0 * est_bent,
            ),
        )
        sig_sc = max(0.0, 100.0 - 0.6 * sensitive_len)
        neat_sc = max(0.0, 100.0 - 1.5 * total_bends - 0.4 * total_len - 4.0 * len(top_jumpers) - 6.0 * len(bottom_ok_wires))
        comp_sc = max(0.0, 100.0 - 0.3 * total_len)
        raw_grad = (
            5.0 * len(bottom_ok_wires)
            + 3.0 * len(top_jumpers)
            + 12.0 * total_bridge_risks
            - 1.5 * est_bent
            + 0.15 * total_len
            + 0.25 * sensitive_len
            + 0.35 * total_bends
        )
        grad_w = 0.02 if len(base_routable_nets) > 22 else 0.20
        if len(base_routable_nets) > 22:
            raw_grad = (
                5.0 * len(bottom_ok_wires)
                + 3.0 * len(top_jumpers)
                + 12.0 * total_bridge_risks
                - 1.8 * est_bent
                + 0.45 * sensitive_len
            )
        proxy_cost = (
            len(unrouted_nets) * 10000.0
            + 15.0 * ok_over
            - (0.45 * sold_sc + 0.20 * sig_sc + 0.25 * neat_sc + 0.10 * comp_sc)
            + grad_w * raw_grad
        )
        return (
            bare_traces,
            top_jumpers,
            bottom_ok_wires,
            unrouted_nets,
            hole_occ,
            bare_net,
            troubled_nets,
            total_bridge_risks,
            proxy_cost,
        )

    # Rip-up & Reroute (R&R) loop
    best_result = None
    best_proxy = float("inf")
    alt_result = None
    best_alt_key: tuple[int, int, int, float] = (10**9, 10**9, 10**9, float("inf"))
    cur_nets = list(base_routable_nets)

    for rr in range(max(1, max_rr_rounds)):
        if rr > 0 and deadline is not None and time.monotonic() >= deadline:
            break

        pwr_bp = 1.6 if rr in (1, 3, 6) else (1.8 if rr == 5 else (1.4 if rr == 4 else None))
        res = _run_routing_pass(cur_nets, power_bend_penalty=pwr_bp)
        (
            bare_traces,
            top_jumpers,
            bottom_ok_wires,
            unrouted_nets,
            hole_occ,
            _,
            troubled_nets,
            bridge_risks,
            proxy_cost,
        ) = res

        if proxy_cost < best_proxy:
            best_proxy = proxy_cost
            best_result = res

        if not unrouted_nets:
            alt_k = (
                len(bottom_ok_wires) if len(base_routable_nets) <= 22 else (len(bottom_ok_wires) * 5 + len(top_jumpers) * 3),
                len(bottom_ok_wires),
                len(top_jumpers),
                proxy_cost,
            )
            if alt_k < best_alt_key:
                best_alt_key = alt_k
                alt_result = res

        if not unrouted_nets and not bottom_ok_wires and not top_jumpers and bridge_risks == 0:
            break

        # PathFinder congestion escalation
        # For <=22 nets (T2/T3), skip on rr==0 so rr==1 is a clean power-first baseline.
        # For >22 nets (T4), start escalating on rr==0 so rr==1 tackles troubled signals.
        if rr >= 1 or len(base_routable_nets) > 22:
            ok_end_pts = [
                p
                for okw in bottom_ok_wires
                for p in ((okw.start_pad.x, okw.start_pad.y), (okw.end_pad.x, okw.end_pad.y))
            ]
            ok_boxes = [
                (
                    min(okw.start_pad.x, okw.end_pad.x) - 1,
                    min(okw.start_pad.y, okw.end_pad.y) - 1,
                    max(okw.start_pad.x, okw.end_pad.x) + 1,
                    max(okw.start_pad.y, okw.end_pad.y) + 1,
                )
                for okw in bottom_ok_wires
            ]
            for tr in bare_traces:
                pts_tr = _expand_ortho_xy([(p.x, p.y) for p in tr.path_points])
                blocks_ok = bool(ok_end_pts) and any(
                    any(abs(px - ox) + abs(py - oy) <= 2 for ox, oy in ok_end_pts)
                    or any(bx0 <= px <= bx1 and by0 <= py <= by1 for bx0, by0, bx1, by1 in ok_boxes)
                    for px, py in pts_tr
                )
                c_inc = 2.5 if blocks_ok else (1.0 if tr.net_id not in troubled_nets else 0.4)
                for px, py in pts_tr:
                    congestion_hist[py, px] = min(25.0, float(congestion_hist[py, px]) + c_inc)

        def _pwr_first_order(troubled_front: bool) -> list[NetDef]:
            pwr_gnd = sorted(
                [n for n in base_routable_nets if n.net_class in ("power", "ground")],
                key=lambda n: (0 if n.net_class == "ground" else 1, -len(net_terminals.get(n.net_id, [])), n.net_id),
            )
            if troubled_front:
                front_sig = [n for n in base_routable_nets if n.net_id in troubled_nets and n.net_class not in ("power", "ground")]
                back_sig = [n for n in base_routable_nets if n.net_id not in troubled_nets and n.net_class not in ("power", "ground")]
                return pwr_gnd + front_sig + back_sig
            others = [n for n in base_routable_nets if n.net_class not in ("power", "ground")]
            return pwr_gnd + others

        def _troubled_sig_first_order() -> list[NetDef]:
            for t_nid in troubled_nets:
                for px, py in net_terminals.get(t_nid, []):
                    for dx in range(-2, 3):
                        for dy in range(-2, 3):
                            if 1 <= abs(dx) + abs(dy) <= 2:
                                hx, hy = px + dx, py + dy
                                if 0 <= hx < cols and 0 <= hy < rows:
                                    congestion_hist[hy, hx] = min(25.0, float(congestion_hist[hy, hx]) + 2.0)
            front_sig = [n for n in base_routable_nets if n.net_id in troubled_nets and n.net_class not in ("power", "ground")]
            back_sig = [n for n in base_routable_nets if n.net_id not in troubled_nets and n.net_class not in ("power", "ground")]
            pwr_all = sorted(
                [n for n in base_routable_nets if n.net_class in ("power", "ground")],
                key=lambda n: (0 if n.net_class == "ground" else 1, -len(net_terminals.get(n.net_id, [])), n.net_id),
            )
            return front_sig + back_sig + pwr_all

        def _span_key(n: NetDef) -> tuple[int, int, int, int, str]:
            pts = net_terminals.get(n.net_id, [])
            sp = (max(p[0] for p in pts) - min(p[0] for p in pts) + max(p[1] for p in pts) - min(p[1] for p in pts)) if len(pts) >= 2 else 0
            is_pwr = 1 if n.net_class in ("power", "ground") else 0
            pin_o = -len(pts) if is_pwr else len(pts)
            return (is_pwr, class_prio.get(n.net_class, 5), pin_o, sp, n.net_id)

        if len(base_routable_nets) <= 22:
            if rr == 0:
                cur_nets = _pwr_first_order(troubled_front=False)
            elif rr in (1, 6):
                cur_nets = _troubled_sig_first_order()
            elif rr in (2, 5):
                cur_nets = _pwr_first_order(troubled_front=True)
            else:
                cur_nets = sorted(base_routable_nets, key=_span_key)
        else:
            if rr == 0:
                cur_nets = _troubled_sig_first_order()
            elif rr == 1:
                short_sig = [
                    n for n in base_routable_nets
                    if n.net_class not in ("power", "ground") and len(net_terminals.get(n.net_id, [])) <= 2
                ]
                long_sig = [
                    n for n in base_routable_nets
                    if n.net_class not in ("power", "ground") and len(net_terminals.get(n.net_id, [])) > 2
                ]
                pwr_ord = sorted(
                    [n for n in base_routable_nets if n.net_class in ("power", "ground")],
                    key=lambda n: (0 if n.net_class == "ground" else 1, -len(net_terminals.get(n.net_id, [])), n.net_id),
                )
                cur_nets = short_sig + pwr_ord + long_sig
            elif rr == 2:
                cur_nets = _pwr_first_order(troubled_front=True)
            elif rr == 3:
                sens_ord = sorted(
                    [n for n in base_routable_nets if n.net_class in ("analog_sensitive", "high_freq")],
                    key=_span_key,
                )
                pwr_ord2 = sorted(
                    [n for n in base_routable_nets if n.net_class in ("power", "ground")],
                    key=lambda n: (0 if n.net_class == "ground" else 1, -len(net_terminals.get(n.net_id, [])), n.net_id),
                )
                rest_ord = [
                    n for n in base_routable_nets
                    if n.net_class not in ("analog_sensitive", "high_freq", "power", "ground")
                ]
                cur_nets = sens_ord + pwr_ord2 + rest_ord
            else:
                cur_nets = sorted(base_routable_nets, key=_span_key)

    assert best_result is not None
    bare_traces, top_jumpers, bottom_ok_wires, unrouted_nets, hole_occ, _, _, _, _ = best_result

    if not unrouted_nets and (deadline is None or time.monotonic() < deadline):
        full_polish = max_rr_rounds >= 3
        bare_traces = list(bare_traces)
        top_jumpers = list(top_jumpers)
        bottom_ok_wires = list(bottom_ok_wires)
        hole_occ = hole_occ.copy()

        p_bare_net = np.full((rows, cols), -1, dtype=np.int32)
        p_bare_ref = np.zeros((rows, cols), dtype=np.int16)
        p_att = base_solder_att.copy()
        p_top_cnt = np.zeros((rows, cols), dtype=np.int16)
        p_ok_cnt = np.zeros((rows, cols), dtype=np.int16)
        zero_cong = np.zeros((rows, cols), dtype=np.float32)

        pin_mask = (pin_net_grid >= 0) & (~anchor_grid)
        p_bare_net[pin_mask] = pin_net_grid[pin_mask]
        p_bare_ref[pin_mask] = 1

        def _p_add_bare(tr_obj: BottomBareTrace) -> None:
            ni = net_idx_by_id[tr_obj.net_id]
            for ex, ey in _expand_ortho_xy([(p.x, p.y) for p in tr_obj.path_points]):
                if not anchor_grid[ey, ex]:
                    p_bare_ref[ey, ex] += 1
                    p_bare_net[ey, ex] = ni
            p_att[tr_obj.start_pad.y, tr_obj.start_pad.x] += 1
            p_att[tr_obj.end_pad.y, tr_obj.end_pad.x] += 1

        def _p_rem_bare(tr_obj: BottomBareTrace) -> None:
            for ex, ey in _expand_ortho_xy([(p.x, p.y) for p in tr_obj.path_points]):
                if not anchor_grid[ey, ex] and p_bare_ref[ey, ex] > 0:
                    p_bare_ref[ey, ex] -= 1
                    if p_bare_ref[ey, ex] == 0:
                        p_bare_net[ey, ex] = -1
            p_att[tr_obj.start_pad.y, tr_obj.start_pad.x] -= 1
            p_att[tr_obj.end_pad.y, tr_obj.end_pad.x] -= 1

        def _p_add_jp(jp_obj: TopInsulatedJumper) -> None:
            ni = net_idx_by_id[jp_obj.net_id]
            for h_pt in (jp_obj.start_hole, jp_obj.end_hole):
                hx, hy = h_pt.x, h_pt.y
                hole_occ[hy, hx] = True
                if not anchor_grid[hy, hx]:
                    p_bare_ref[hy, hx] += 1
                    p_bare_net[hy, hx] = ni
                p_att[hy, hx] += 1
            for ex, ey in _expand_ortho_xy([(p.x, p.y) for p in jp_obj.waypoints]):
                p_top_cnt[ey, ex] += 1

        def _p_rem_jp(jp_obj: TopInsulatedJumper) -> None:
            for h_pt in (jp_obj.start_hole, jp_obj.end_hole):
                hx, hy = h_pt.x, h_pt.y
                hole_occ[hy, hx] = False
                if not anchor_grid[hy, hx] and p_bare_ref[hy, hx] > 0:
                    p_bare_ref[hy, hx] -= 1
                    if p_bare_ref[hy, hx] == 0:
                        p_bare_net[hy, hx] = -1
                p_att[hy, hx] -= 1
            for ex, ey in _expand_ortho_xy([(p.x, p.y) for p in jp_obj.waypoints]):
                if p_top_cnt[ey, ex] > 0:
                    p_top_cnt[ey, ex] -= 1

        def _p_add_ok(ok_obj: BottomInsulatedWire) -> None:
            p_att[ok_obj.start_pad.y, ok_obj.start_pad.x] += 1
            p_att[ok_obj.end_pad.y, ok_obj.end_pad.x] += 1
            for ex, ey in _expand_ortho_xy([(p.x, p.y) for p in ok_obj.waypoints]):
                p_ok_cnt[ey, ex] += 1

        def _p_rem_ok(ok_obj: BottomInsulatedWire) -> None:
            p_att[ok_obj.start_pad.y, ok_obj.start_pad.x] -= 1
            p_att[ok_obj.end_pad.y, ok_obj.end_pad.x] -= 1
            for ex, ey in _expand_ortho_xy([(p.x, p.y) for p in ok_obj.waypoints]):
                if p_ok_cnt[ey, ex] > 0:
                    p_ok_cnt[ey, ex] -= 1

        def _has_interior_junction(tr_obj: BottomBareTrace) -> bool:
            pts_exp = _expand_ortho_xy([(p.x, p.y) for p in tr_obj.path_points])
            if len(pts_exp) <= 2:
                return False
            return any(int(p_bare_ref[ey, ex]) > 1 or int(p_att[ey, ex]) > 0 for ex, ey in pts_exp[1:-1])

        for tr in bare_traces:
            _p_add_bare(tr)
        for jp in top_jumpers:
            _p_add_jp(jp)
        for okw in bottom_ok_wires:
            _p_add_ok(okw)

        def _rebuild_top_segs() -> list[PhysicalSegment]:
            return [
                _make_dummy_top_segment(jp_o.jumper_id, jp_o.net_id, jp_o.waypoints)
                for jp_o in top_jumpers
            ]

        def _rebuild_ok_segs() -> list[PhysicalSegment]:
            return [
                _make_dummy_ok_segment(ok_o.wire_id, ok_o.net_id, ok_o.waypoints)
                for ok_o in bottom_ok_wires
            ]

        p_net_by_id = {n.net_id: n for n in netlist.nets}
        p_top_segs = _rebuild_top_segs()
        p_ok_segs = _rebuild_ok_segs()
        p_seq = 5000

        def _split_net_components(
            net_id: str,
            excl_tr_ids: set[str],
            excl_jp_ids: set[str],
            excl_ok_ids: set[str],
        ) -> list[list[tuple[int, int]]]:
            uf: dict[tuple[int, int], tuple[int, int]] = {}

            def _find(u: tuple[int, int]) -> tuple[int, int]:
                while uf[u] != u:
                    uf[u] = uf[uf[u]]
                    u = uf[u]
                return u

            def _union(u: tuple[int, int], v: tuple[int, int]) -> None:
                uf.setdefault(u, u)
                uf.setdefault(v, v)
                ru, rv = _find(u), _find(v)
                if ru != rv:
                    uf[rv] = ru

            for pt in net_terminals.get(net_id, []):
                uf.setdefault(pt, pt)
            for tr_o in bare_traces:
                if tr_o.net_id == net_id and tr_o.trace_id not in excl_tr_ids:
                    pts_exp = _expand_ortho_xy([(p.x, p.y) for p in tr_o.path_points])
                    for idx_p in range(1, len(pts_exp)):
                        _union(pts_exp[0], pts_exp[idx_p])
            for jp_o in top_jumpers:
                if jp_o.net_id == net_id and jp_o.jumper_id not in excl_jp_ids:
                    _union((jp_o.start_hole.x, jp_o.start_hole.y), (jp_o.end_hole.x, jp_o.end_hole.y))
            for ok_o in bottom_ok_wires:
                if ok_o.net_id == net_id and ok_o.wire_id not in excl_ok_ids:
                    _union((ok_o.start_pad.x, ok_o.start_pad.y), (ok_o.end_pad.x, ok_o.end_pad.y))

            groups: dict[tuple[int, int], list[tuple[int, int]]] = {}
            for pt in uf:
                groups.setdefault(_find(pt), []).append(pt)
            return list(groups.values())

        def _pass_a_straighten(rounds: int) -> None:
            for _ in range(rounds):
                order_idx = sorted(
                    range(len(bare_traces)),
                    key=lambda idx_t: -(
                        count_path_bends(bare_traces[idx_t].path_points) * 3
                        + sum(
                            abs(bare_traces[idx_t].path_points[k].x - bare_traces[idx_t].path_points[k + 1].x)
                            + abs(bare_traces[idx_t].path_points[k].y - bare_traces[idx_t].path_points[k + 1].y)
                            for k in range(len(bare_traces[idx_t].path_points) - 1)
                        )
                    ),
                )
                for idx_t in order_idx:
                    if deadline is not None and time.monotonic() >= deadline:
                        return
                    tr_o = bare_traces[idx_t]
                    pts_o = tr_o.path_points
                    old_len = sum(
                        abs(pts_o[k].x - pts_o[k + 1].x) + abs(pts_o[k].y - pts_o[k + 1].y)
                        for k in range(len(pts_o) - 1)
                    )
                    old_bends = count_path_bends(pts_o)
                    manh = abs(tr_o.start_pad.x - tr_o.end_pad.x) + abs(tr_o.start_pad.y - tr_o.end_pad.y)
                    if (old_bends == 0 and old_len == manh) or _has_interior_junction(tr_o):
                        continue
                    _p_rem_bare(tr_o)
                    res_s = _astar_bottom_bare_multi(
                        [(tr_o.start_pad.x, tr_o.start_pad.y)],
                        {(tr_o.end_pad.x, tr_o.end_pad.y)},
                        net_idx_by_id[tr_o.net_id],
                        rows,
                        cols,
                        p_bare_net,
                        pin_net_grid,
                        pin_comp_grid,
                        exempt_anchors,
                        p_att,
                        zero_cong,
                        bridge_penalty=24.0,
                        bend_penalty=2.0 if rows * cols <= 600 else 1.8,
                        allow_bridge_risk=False,
                        max_path_steps=old_len,
                        att2_pen=att2_pen,
                        deadline=deadline,
                    )
                    if res_s is not None:
                        new_wps = _xy_to_gps(res_s[2])
                        new_len = sum(
                            abs(new_wps[k].x - new_wps[k + 1].x) + abs(new_wps[k].y - new_wps[k + 1].y)
                            for k in range(len(new_wps) - 1)
                        )
                        new_bends = count_path_bends(new_wps)
                        if new_len + 2.5 * new_bends < old_len + 2.5 * old_bends - 0.1:
                            new_tr = tr_o.model_copy(update={"path_points": new_wps})
                            bare_traces[idx_t] = new_tr
                            _p_add_bare(new_tr)
                            continue
                    _p_add_bare(tr_o)

        # Pass A: Bare Trace Straightener
        _pass_a_straighten(2 if full_polish else 1)

        # Pass B: Top Jumper -> Clean Bare Trace Upgrade
        for jp_o in list(top_jumpers):
            if deadline is not None and time.monotonic() >= deadline:
                break
            nid = jp_o.net_id
            term_set = set(net_terminals.get(nid, []))
            h1_xy = (jp_o.start_hole.x, jp_o.start_hole.y)
            h2_xy = (jp_o.end_hole.x, jp_o.end_hole.y)
            stub_trs: list[BottomBareTrace] = []
            for h_xy in (h1_xy, h2_xy):
                if h_xy in term_set:
                    continue
                deg_tr = [
                    tr_o
                    for tr_o in bare_traces
                    if tr_o.net_id == nid
                    and ((tr_o.start_pad.x, tr_o.start_pad.y) == h_xy or (tr_o.end_pad.x, tr_o.end_pad.y) == h_xy)
                ]
                has_other_jp_ok = any(
                    o.jumper_id != jp_o.jumper_id
                    and o.net_id == nid
                    and ((o.start_hole.x, o.start_hole.y) == h_xy or (o.end_hole.x, o.end_hole.y) == h_xy)
                    for o in top_jumpers
                ) or any(
                    ok_o.net_id == nid
                    and ((ok_o.start_pad.x, ok_o.start_pad.y) == h_xy or (ok_o.end_pad.x, ok_o.end_pad.y) == h_xy)
                    for ok_o in bottom_ok_wires
                )
                if len(deg_tr) == 1 and not has_other_jp_ok and not _has_interior_junction(deg_tr[0]):
                    stub_trs.append(deg_tr[0])

            stub_ids = {s.trace_id for s in stub_trs}
            comp_sets = _split_net_components(nid, stub_ids, {jp_o.jumper_id}, set())
            if len(comp_sets) != 2:
                continue

            _p_rem_jp(jp_o)
            for s_tr in stub_trs:
                _p_rem_bare(s_tr)

            elig_a = [p for p in comp_sets[0] if int(p_att[p[1], p[0]]) < max_att]
            elig_b = {p for p in comp_sets[1] if int(p_att[p[1], p[0]]) < max_att}
            bare_up = None
            if elig_a and elig_b:
                min_h = min(abs(ax - bx) + abs(ay - by) for ax, ay in elig_a for bx, by in elig_b)
                is_pg_b = p_net_by_id[nid].net_class in ("power", "ground")
                is_sens_b = p_net_by_id[nid].net_class in ("analog_sensitive", "high_freq")
                b_cap = (
                    min_h + 6
                    if (rows * cols > 1000 and is_sens_b)
                    else (
                        min_h + 8
                        if is_med_small_netlist
                        else (min_h + (55 if (rows * cols > 600 and is_pg_b) else (18 if rows * cols > 600 else 12)))
                    )
                )
                bare_up = _astar_bottom_bare_multi(
                    elig_a,
                    elig_b,
                    net_idx_by_id[nid],
                    rows,
                    cols,
                    p_bare_net,
                    pin_net_grid,
                    pin_comp_grid,
                    exempt_anchors,
                    p_att,
                    zero_cong,
                    bridge_penalty=24.0,
                    bend_penalty=1.5,
                    allow_bridge_risk=False,
                    max_path_steps=b_cap,
                    att2_pen=att2_pen,
                    deadline=deadline,
                )
            if bare_up is not None:
                p_seq += 1
                wps_gps = _xy_to_gps(bare_up[2])
                new_tr = BottomBareTrace(
                    trace_id=f"tr_{p_seq:04d}",
                    net_id=nid,
                    start_pad=GridPoint(x=bare_up[0][0], y=bare_up[0][1]),
                    end_pad=GridPoint(x=bare_up[1][0], y=bare_up[1][1]),
                    path_points=wps_gps,
                    routing_method="tinned_copper_wire",
                    trace_width_mm=0.6,
                    wire_diameter_mm=0.6,
                    is_power_trunk=p_net_by_id[nid].net_class in ("power", "ground"),
                )
                _p_add_bare(new_tr)
                bare_traces = [tr_o for tr_o in bare_traces if tr_o.trace_id not in stub_ids]
                bare_traces.append(new_tr)
                top_jumpers = [j for j in top_jumpers if j.jumper_id != jp_o.jumper_id]
                p_top_segs = _rebuild_top_segs()
            else:
                swapped_jp = False
                if full_polish and elig_a and elig_b:
                    jbx0, jbx1 = min(h1_xy[0], h2_xy[0]) - 1, max(h1_xy[0], h2_xy[0]) + 1
                    jby0, jby1 = min(h1_xy[1], h2_xy[1]) - 1, max(h1_xy[1], h2_xy[1]) + 1
                    blockers_jp: list[tuple[BottomBareTrace, list[tuple[int, int]], set[tuple[int, int]]]] = []
                    for tr_b in bare_traces:
                        if tr_b.net_id == nid:
                            continue
                        pts_exp = _expand_ortho_xy([(p.x, p.y) for p in tr_b.path_points])
                        if any(
                            abs(px - h1_xy[0]) + abs(py - h1_xy[1]) <= 3
                            or abs(px - h2_xy[0]) + abs(py - h2_xy[1]) <= 3
                            or (jbx0 <= px <= jbx1 and jby0 <= py <= jby1)
                            for px, py in pts_exp
                        ):
                            b_comps_jp = _split_net_components(tr_b.net_id, {tr_b.trace_id}, set(), set())
                            if len(b_comps_jp) == 2:
                                e_ba = [p for p in b_comps_jp[0] if int(p_att[p[1], p[0]]) < max_att]
                                e_bb = {p for p in b_comps_jp[1] if int(p_att[p[1], p[0]]) < max_att}
                                if e_ba and e_bb:
                                    blockers_jp.append((tr_b, e_ba, e_bb))
                                    if len(blockers_jp) >= (12 if rows * cols > 1000 else 8):
                                        break
                    for tr_b, e_ba, e_bb in blockers_jp:
                        if deadline is not None and time.monotonic() >= deadline:
                            break
                        _p_rem_bare(tr_b)
                        min_h_b = min(abs(ax - bx) + abs(ay - by) for ax, ay in elig_a for bx, by in elig_b)
                        is_pg_b2 = p_net_by_id[nid].net_class in ("power", "ground")
                        bare_j2 = _astar_bottom_bare_multi(
                            elig_a,
                            elig_b,
                            net_idx_by_id[nid],
                            rows,
                            cols,
                            p_bare_net,
                            pin_net_grid,
                            pin_comp_grid,
                            exempt_anchors,
                            p_att,
                            zero_cong,
                            bridge_penalty=24.0,
                            bend_penalty=1.5,
                            allow_bridge_risk=False,
                            max_path_steps=min_h_b + (55 if (rows * cols > 600 and is_pg_b2) else 16),
                            att2_pen=att2_pen,
                            deadline=deadline,
                        )
                        if bare_j2 is not None:
                            p_seq += 1
                            new_tr_j = BottomBareTrace(
                                trace_id=f"tr_{p_seq:04d}",
                                net_id=nid,
                                start_pad=GridPoint(x=bare_j2[0][0], y=bare_j2[0][1]),
                                end_pad=GridPoint(x=bare_j2[1][0], y=bare_j2[1][1]),
                                path_points=_xy_to_gps(bare_j2[2]),
                                routing_method="tinned_copper_wire",
                                trace_width_mm=0.6,
                                wire_diameter_mm=0.6,
                                is_power_trunk=p_net_by_id[nid].net_class in ("power", "ground"),
                            )
                            _p_add_bare(new_tr_j)
                            old_b_len = sum(
                                abs(tr_b.path_points[k].x - tr_b.path_points[k + 1].x)
                                + abs(tr_b.path_points[k].y - tr_b.path_points[k + 1].y)
                                for k in range(len(tr_b.path_points) - 1)
                            )
                            re_b = _astar_bottom_bare_multi(
                                e_ba,
                                e_bb,
                                net_idx_by_id[tr_b.net_id],
                                rows,
                                cols,
                                p_bare_net,
                                pin_net_grid,
                                pin_comp_grid,
                                exempt_anchors,
                                p_att,
                                zero_cong,
                                bridge_penalty=24.0,
                                bend_penalty=1.5,
                                allow_bridge_risk=False,
                                max_path_steps=old_b_len + (45 if (rows * cols > 600 and p_net_by_id[tr_b.net_id].net_class in ("power", "ground")) else 16),
                                att2_pen=att2_pen,
                                deadline=deadline,
                            )
                            if re_b is not None:
                                p_seq += 1
                                new_b = BottomBareTrace(
                                    trace_id=f"tr_{p_seq:04d}",
                                    net_id=tr_b.net_id,
                                    start_pad=GridPoint(x=re_b[0][0], y=re_b[0][1]),
                                    end_pad=GridPoint(x=re_b[1][0], y=re_b[1][1]),
                                    path_points=_xy_to_gps(re_b[2]),
                                    routing_method="tinned_copper_wire",
                                    trace_width_mm=0.6,
                                    wire_diameter_mm=0.6,
                                    is_power_trunk=tr_b.is_power_trunk,
                                )
                                _p_add_bare(new_b)
                                bare_traces = [
                                    new_b if x.trace_id == tr_b.trace_id else x
                                    for x in bare_traces
                                    if x.trace_id not in stub_ids
                                ]
                                bare_traces.append(new_tr_j)
                                top_jumpers = [j for j in top_jumpers if j.jumper_id != jp_o.jumper_id]
                                p_top_segs = _rebuild_top_segs()
                                swapped_jp = True
                                break
                            _p_rem_bare(new_tr_j)
                        _p_add_bare(tr_b)
                if not swapped_jp and elig_a and elig_b and full_polish:
                    old_total_len = sum(
                        abs(s_tr.path_points[k].x - s_tr.path_points[k + 1].x)
                        + abs(s_tr.path_points[k].y - s_tr.path_points[k + 1].y)
                        for s_tr in stub_trs
                        for k in range(len(s_tr.path_points) - 1)
                    ) + sum(
                        abs(jp_o.waypoints[k].x - jp_o.waypoints[k + 1].x)
                        + abs(jp_o.waypoints[k].y - jp_o.waypoints[k + 1].y)
                        for k in range(len(jp_o.waypoints) - 1)
                    )
                    if old_total_len >= 6:
                        p_top_segs_wo = [s for s in p_top_segs if s.segment_id != jp_o.jumper_id]
                        u2 = _astar_unified_2layer(
                            elig_a,
                            elig_b,
                            nid,
                            net_idx_by_id[nid],
                            rows,
                            cols,
                            max_att,
                            p_bare_net,
                            pin_net_grid,
                            pin_comp_grid,
                            hole_occ,
                            top_hole_blocked_grid,
                            anchor_grid,
                            exempt_anchors,
                            p_att,
                            zero_cong,
                            top_h_blocked,
                            top_v_blocked,
                            p_top_cnt,
                            p_top_segs_wo,
                            board,
                            craft.max_stacked_insulated_wires,
                            craft.max_top_wire_stack_height_mm,
                            bridge_penalty=24.0,
                            bend_penalty=1.4,
                            allow_top=True,
                            allow_bridge_risk=False,
                            max_pops=4000,
                            max_top_steps=16,
                            top_entry_cost=top_entry_cost,
                            att2_pen=att2_pen,
                            deadline=deadline,
                        )
                        if u2 is not None and u2[5] == 0:
                            pre_xy, top_xy, suf_xy = u2[2], u2[3], u2[4]
                            def _xy_len(pts_xy: list[tuple[int, int]] | None) -> int:
                                if not pts_xy or len(pts_xy) < 2:
                                    return 0
                                return sum(abs(pts_xy[k][0] - pts_xy[k + 1][0]) + abs(pts_xy[k][1] - pts_xy[k + 1][1]) for k in range(len(pts_xy) - 1))
                            new_total_len = _xy_len(pre_xy) + _xy_len(top_xy) + _xy_len(suf_xy)
                            top_valid = (top_xy is None) or (len(top_xy) >= 2 and top_xy[0] != top_xy[-1])
                            if top_valid and (top_xy is None or new_total_len <= old_total_len - 2):
                                bare_traces = [tr_o for tr_o in bare_traces if tr_o.trace_id not in stub_ids]
                                top_jumpers = [j for j in top_jumpers if j.jumper_id != jp_o.jumper_id]
                                for b_xy in (pre_xy, suf_xy):
                                    if b_xy is not None and len(b_xy) >= 2:
                                        p_seq += 1
                                        tr_n = BottomBareTrace(
                                            trace_id=f"tr_{p_seq:04d}",
                                            net_id=nid,
                                            start_pad=GridPoint(x=b_xy[0][0], y=b_xy[0][1]),
                                            end_pad=GridPoint(x=b_xy[-1][0], y=b_xy[-1][1]),
                                            path_points=_xy_to_gps(b_xy),
                                            routing_method="tinned_copper_wire",
                                            trace_width_mm=0.6,
                                            wire_diameter_mm=0.6,
                                            is_power_trunk=p_net_by_id[nid].net_class in ("power", "ground"),
                                        )
                                        _p_add_bare(tr_n)
                                        bare_traces.append(tr_n)
                                if top_xy is not None:
                                    p_seq += 1
                                    t_gps = _xy_to_gps(top_xy)
                                    t_len_mm = sum(
                                        gk.euclidean_distance_mm(gk.grid_to_mm(t_gps[k], board), gk.grid_to_mm(t_gps[k + 1], board))
                                        for k in range(len(t_gps) - 1)
                                    )
                                    jp_n = TopInsulatedJumper(
                                        jumper_id=f"jp_{p_seq:04d}",
                                        net_id=nid,
                                        start_hole=t_gps[0],
                                        end_hole=t_gps[-1],
                                        waypoints=t_gps,
                                        length_mm=max(0.5, round(t_len_mm, 2)),
                                    )
                                    _p_add_jp(jp_n)
                                    top_jumpers.append(jp_n)
                                p_top_segs = _rebuild_top_segs()
                                swapped_jp = True
                if not swapped_jp:
                    for s_tr in stub_trs:
                        _p_add_bare(s_tr)
                    _p_add_jp(jp_o)

        # Pass C: OK Wire Upgrade (Direct + 2-Net Single-Blocker Swap)
        def _try_route_pair_clean(
            nid: str,
            elig_a: list[tuple[int, int]],
            elig_b: set[tuple[int, int]],
            allow_top_here: bool,
            allow_2layer: bool = True,
        ) -> tuple[list[BottomBareTrace], TopInsulatedJumper | None] | None:
            nonlocal p_seq
            if not elig_a or not elig_b:
                return None
            if len(elig_a) > len(elig_b):
                elig_a, elig_b = list(elig_b), set(elig_a)
            ni = net_idx_by_id[nid]
            min_h = min(abs(ax - bx) + abs(ay - by) for ax, ay in elig_a for bx, by in elig_b)
            is_pg_c = p_net_by_id[nid].net_class in ("power", "ground")
            is_sens_c = p_net_by_id[nid].net_class in ("analog_sensitive", "high_freq")
            c_step_cap = (
                min_h + 10
                if (rows * cols > 1000 and is_sens_c)
                else (min_h + 55 if (rows * cols > 600 and is_pg_c) else (min_h + (24 if rows * cols > 600 else 14)))
            )
            b_res = _astar_bottom_bare_multi(
                elig_a,
                elig_b,
                ni,
                rows,
                cols,
                p_bare_net,
                pin_net_grid,
                pin_comp_grid,
                exempt_anchors,
                p_att,
                zero_cong,
                bridge_penalty=24.0,
                bend_penalty=1.4,
                allow_bridge_risk=False,
                max_path_steps=c_step_cap,
                att2_pen=att2_pen,
                deadline=deadline,
            )
            if b_res is not None:
                p_seq += 1
                wps_gps = _xy_to_gps(b_res[2])
                return (
                    [
                        BottomBareTrace(
                            trace_id=f"tr_{p_seq:04d}",
                            net_id=nid,
                            start_pad=GridPoint(x=b_res[0][0], y=b_res[0][1]),
                            end_pad=GridPoint(x=b_res[1][0], y=b_res[1][1]),
                            path_points=wps_gps,
                            routing_method="tinned_copper_wire",
                            trace_width_mm=0.6,
                            wire_diameter_mm=0.6,
                            is_power_trunk=p_net_by_id[nid].net_class in ("power", "ground"),
                        )
                    ],
                    None,
                )
            if allow_top_here and allow_2layer:
                u2 = _astar_unified_2layer(
                    elig_a,
                    elig_b,
                    nid,
                    ni,
                    rows,
                    cols,
                    max_att,
                    p_bare_net,
                    pin_net_grid,
                    pin_comp_grid,
                    hole_occ,
                    top_hole_blocked_grid,
                    anchor_grid,
                    exempt_anchors,
                    p_att,
                    zero_cong,
                    top_h_blocked,
                    top_v_blocked,
                    p_top_cnt,
                    p_top_segs,
                    board,
                    craft.max_stacked_insulated_wires,
                    craft.max_top_wire_stack_height_mm,
                    bridge_penalty=24.0,
                    bend_penalty=1.4,
                    allow_top=True,
                    allow_bridge_risk=False,
                    max_pops=4000,
                    max_top_steps=(min(16, min_h + 8) if (rows * cols > 1000 and is_sens_c) else 20),
                    top_entry_cost=6.0,
                    att2_pen=att2_pen,
                    deadline=deadline,
                    max_total_steps=(min_h + 12) if (rows * cols > 1000 and is_sens_c) else None,
                )
                if u2 is not None and (u2[2] is not None or u2[3] is not None):
                    new_trs2: list[BottomBareTrace] = []
                    is_pwr2 = p_net_by_id[nid].net_class in ("power", "ground")
                    for bp_xy in (u2[2], u2[4]):
                        if bp_xy is not None and len(bp_xy) >= 2:
                            p_seq += 1
                            new_trs2.append(
                                BottomBareTrace(
                                    trace_id=f"tr_{p_seq:04d}",
                                    net_id=nid,
                                    start_pad=GridPoint(x=bp_xy[0][0], y=bp_xy[0][1]),
                                    end_pad=GridPoint(x=bp_xy[-1][0], y=bp_xy[-1][1]),
                                    path_points=_xy_to_gps(bp_xy),
                                    routing_method="tinned_copper_wire",
                                    trace_width_mm=0.6,
                                    wire_diameter_mm=0.6,
                                    is_power_trunk=is_pwr2,
                                )
                            )
                    new_jp2: TopInsulatedJumper | None = None
                    if u2[3] is not None and len(u2[3]) >= 2:
                        p_seq += 1
                        wps_gps2 = _xy_to_gps(u2[3])
                        jp_len_mm2 = sum(
                            gk.euclidean_distance_mm(gk.grid_to_mm(wps_gps2[k], board), gk.grid_to_mm(wps_gps2[k + 1], board))
                            for k in range(len(wps_gps2) - 1)
                        )
                        new_jp2 = TopInsulatedJumper(
                            jumper_id=f"jp_{p_seq:04d}",
                            net_id=nid,
                            start_hole=GridPoint(x=u2[3][0][0], y=u2[3][0][1]),
                            end_hole=GridPoint(x=u2[3][-1][0], y=u2[3][-1][1]),
                            waypoints=wps_gps2,
                            length_mm=max(0.5, round(jp_len_mm2, 2)),
                        )
                    return new_trs2, new_jp2
            if allow_top_here:
                mbd_pc = 7 if (rows * cols > 1000 and is_sens_c) else 10
                src_e = _find_jumper_entry_holes(
                    elig_a,
                    ni,
                    rows,
                    cols,
                    max_att,
                    hole_occ,
                    top_hole_blocked_grid,
                    anchor_grid,
                    p_bare_net,
                    pin_net_grid,
                    pin_comp_grid,
                    exempt_anchors,
                    p_att,
                    allow_stub_risk=False,
                    max_entries=32,
                    toward_pts=list(elig_b),
                    corner_esc_cells=None,
                    pin_side_guard=pin_side_guard,
                    pin_parity_guard=pin_parity_guard,
                    max_blocked_depth=mbd_pc,
                )
                dst_e = _find_jumper_entry_holes(
                    list(elig_b),
                    ni,
                    rows,
                    cols,
                    max_att,
                    hole_occ,
                    top_hole_blocked_grid,
                    anchor_grid,
                    p_bare_net,
                    pin_net_grid,
                    pin_comp_grid,
                    exempt_anchors,
                    p_att,
                    allow_stub_risk=False,
                    max_entries=32,
                    toward_pts=elig_a,
                    corner_esc_cells=None,
                    pin_side_guard=pin_side_guard,
                    pin_parity_guard=pin_parity_guard,
                    max_blocked_depth=mbd_pc,
                )
                if src_e and dst_e:
                    jp_r = _astar_top_jumper_multi(
                        src_e,
                        dst_e,
                        nid,
                        rows,
                        cols,
                        top_h_blocked,
                        top_v_blocked,
                        p_top_cnt,
                        p_top_segs,
                        board,
                        craft.max_stacked_insulated_wires,
                        craft.max_top_wire_stack_height_mm,
                        max_path_steps=min_h + (10 if (rows * cols > 1000 and is_sens_c) else 24),
                        max_pops=3000,
                        deadline=deadline,
                    )
                    if jp_r is not None:
                        _, stub1, _, stub2, top_wps = jp_r
                        new_trs: list[BottomBareTrace] = []
                        is_pwr = p_net_by_id[nid].net_class in ("power", "ground")
                        for stub_xy in (stub1, list(reversed(stub2))):
                            if len(stub_xy) >= 2:
                                p_seq += 1
                                new_trs.append(
                                    BottomBareTrace(
                                        trace_id=f"tr_{p_seq:04d}",
                                        net_id=nid,
                                        start_pad=GridPoint(x=stub_xy[0][0], y=stub_xy[0][1]),
                                        end_pad=GridPoint(x=stub_xy[-1][0], y=stub_xy[-1][1]),
                                        path_points=_xy_to_gps(stub_xy),
                                        routing_method="tinned_copper_wire",
                                        trace_width_mm=0.6,
                                        wire_diameter_mm=0.6,
                                        is_power_trunk=is_pwr,
                                    )
                                )
                        p_seq += 1
                        wps_gps = _xy_to_gps(top_wps)
                        jp_len_mm = sum(
                            gk.euclidean_distance_mm(gk.grid_to_mm(wps_gps[k], board), gk.grid_to_mm(wps_gps[k + 1], board))
                            for k in range(len(wps_gps) - 1)
                        )
                        new_jp = TopInsulatedJumper(
                            jumper_id=f"jp_{p_seq:04d}",
                            net_id=nid,
                            start_hole=GridPoint(x=top_wps[0][0], y=top_wps[0][1]),
                            end_hole=GridPoint(x=top_wps[-1][0], y=top_wps[-1][1]),
                            waypoints=wps_gps,
                            length_mm=max(0.5, round(jp_len_mm, 2)),
                        )
                        return new_trs, new_jp
            return None

        def _has_static_pin_escape(pts: Sequence[tuple[int, int]], ni_chk: int) -> bool:
            for px, py in pts:
                if not base_hole_occ[py, px] and not top_hole_blocked_grid[py, px] and not anchor_grid[py, px]:
                    return True
                my_c = int(pin_comp_grid[py, px])
                ex_h = exempt_anchors.get((px, py))
                pin_blocked = False
                for dx, dy in _DIRS:
                    ax, ay = px + dx, py + dy
                    if 0 <= ax < cols and 0 <= ay < rows:
                        on = int(pin_net_grid[ay, ax])
                        if on >= 0 and on != ni_chk:
                            if not (my_c >= 0 and int(pin_comp_grid[ay, ax]) == my_c) and not (
                                ex_h is not None and ni_chk in ex_h and on in ex_h
                            ):
                                pin_blocked = True
                                break
                if pin_blocked:
                    continue
                for dx, dy in _DIRS:
                    nx_, ny_ = px + dx, py + dy
                    if not (0 <= nx_ < cols and 0 <= ny_ < rows):
                        continue
                    ex_n = exempt_anchors.get((nx_, ny_))
                    if ex_n is not None:
                        if ni_chk in ex_n:
                            return True
                        continue
                    on = int(pin_net_grid[ny_, nx_])
                    if on == ni_chk:
                        return True
                    if on == -1:
                        ok_n = True
                        for adx, ady in _DIRS:
                            ax, ay = nx_ + adx, ny_ + ady
                            if 0 <= ax < cols and 0 <= ay < rows:
                                aon = int(pin_net_grid[ay, ax])
                                if aon >= 0 and aon != ni_chk:
                                    ok_n = False
                                    break
                        if ok_n:
                            return True
            return False

        for _pc_round in range(3):
            if not bottom_ok_wires or (deadline is not None and time.monotonic() >= deadline):
                break
            pc_upgraded = False
            for okw in list(bottom_ok_wires):
                if deadline is not None and time.monotonic() >= deadline:
                    break
                nid = okw.net_id
                ni_ok = net_idx_by_id[nid]
                rule_ok = net_rules.get(nid)
                allow_top_ok = not (rule_ok and rule_ok.forbid_top_jumper)
                comp_sets = _split_net_components(nid, set(), set(), {okw.wire_id})
                if len(comp_sets) != 2:
                    continue
                _p_rem_ok(okw)
                elig_a = [p for p in comp_sets[0] if int(p_att[p[1], p[0]]) < max_att]
                elig_b = {p for p in comp_sets[1] if int(p_att[p[1], p[0]]) < max_att}

                if not _has_static_pin_escape(elig_a, ni_ok) or not _has_static_pin_escape(list(elig_b), ni_ok):
                    _p_add_ok(okw)
                    continue

                up_res = _try_route_pair_clean(nid, elig_a, elig_b, allow_top_ok)
                if up_res is not None:
                    add_trs, add_jp = up_res
                    for t_add in add_trs:
                        _p_add_bare(t_add)
                        bare_traces.append(t_add)
                    if add_jp is not None:
                        _p_add_jp(add_jp)
                        top_jumpers.append(add_jp)
                        p_top_segs = _rebuild_top_segs()
                    bottom_ok_wires = [w for w in bottom_ok_wires if w.wire_id != okw.wire_id]
                    p_ok_segs = _rebuild_ok_segs()
                    pc_upgraded = True
                    continue

                # Step C2: 2-Net Single-Blocker Swap (supports junction traces & OK->Top-Jumper trade)
                if not full_polish:
                    _p_add_ok(okw)
                    continue
                sx, sy = okw.start_pad.x, okw.start_pad.y
                ex, ey = okw.end_pad.x, okw.end_pad.y
                bx0, bx1 = min(sx, ex) - 1, max(sx, ex) + 1
                by0, by1 = min(sy, ey) - 1, max(sy, ey) + 1
                blocker_cands: list[tuple[int, int, int, BottomBareTrace, list[tuple[int, int]], set[tuple[int, int]]]] = []
                for tr_b in bare_traces:
                    if tr_b.net_id == nid:
                        continue
                    pts_exp = _expand_ortho_xy([(p.x, p.y) for p in tr_b.path_points])
                    min_end_d = min(
                        min(abs(px - sx) + abs(py - sy), abs(px - ex) + abs(py - ey))
                        for px, py in pts_exp
                    )
                    in_box = any(bx0 <= px <= bx1 and by0 <= py <= by1 for px, py in pts_exp)
                    if min_end_d > 2 and not in_box:
                        continue
                    b_comps = _split_net_components(tr_b.net_id, {tr_b.trace_id}, set(), set())
                    if len(b_comps) != 2:
                        continue
                    e_ba = [p for p in b_comps[0] if int(p_att[p[1], p[0]]) < max_att]
                    e_bb = {p for p in b_comps[1] if int(p_att[p[1], p[0]]) < max_att}
                    if not e_ba or not e_bb:
                        continue
                    is_pwr_b = 0 if p_net_by_id[tr_b.net_id].net_class in ("power", "ground") else 1
                    blocker_cands.append((0 if min_end_d <= 2 else 1, is_pwr_b, min_end_d, tr_b, e_ba, e_bb))

                blocker_cands.sort(key=lambda item: (item[0], item[1], item[2]))
                swapped = False
                for _, _, min_end_d_b, tr_b, e_ba, e_bb in blocker_cands[: (12 if rows * cols > 1000 else 8)]:
                    if deadline is not None and time.monotonic() >= deadline:
                        break
                    _p_rem_bare(tr_b)
                    up_b = _try_route_pair_clean(nid, elig_a, elig_b, allow_top_ok, allow_2layer=True)
                    if up_b is not None:
                        add_trs, add_jp = up_b
                        for t_add in add_trs:
                            _p_add_bare(t_add)
                        if add_jp is not None:
                            _p_add_jp(add_jp)
                            p_top_segs = _rebuild_top_segs() + [_make_dummy_top_segment(add_jp.jumper_id, add_jp.net_id, add_jp.waypoints)]

                        old_b_len = sum(
                            abs(tr_b.path_points[k].x - tr_b.path_points[k + 1].x)
                            + abs(tr_b.path_points[k].y - tr_b.path_points[k + 1].y)
                            for k in range(len(tr_b.path_points) - 1)
                        )
                        re_trs: list[BottomBareTrace] = []
                        re_jp: TopInsulatedJumper | None = None
                        if len(e_ba) > len(e_bb):
                            e_ba_s, e_bb_s = list(e_bb), set(e_ba)
                        else:
                            e_ba_s, e_bb_s = e_ba, e_bb
                        re_b = _astar_bottom_bare_multi(
                            e_ba_s,
                            e_bb_s,
                            net_idx_by_id[tr_b.net_id],
                            rows,
                            cols,
                            p_bare_net,
                            pin_net_grid,
                            pin_comp_grid,
                            exempt_anchors,
                            p_att,
                            zero_cong,
                            bridge_penalty=24.0,
                            bend_penalty=1.5,
                            allow_bridge_risk=False,
                            max_path_steps=old_b_len + (45 if (rows * cols > 600 and p_net_by_id[tr_b.net_id].net_class in ("power", "ground")) else 16),
                            att2_pen=att2_pen,
                            deadline=deadline,
                        )
                        if re_b is not None:
                            p_seq += 1
                            re_trs = [
                                BottomBareTrace(
                                    trace_id=f"tr_{p_seq:04d}",
                                    net_id=tr_b.net_id,
                                    start_pad=GridPoint(x=re_b[0][0], y=re_b[0][1]),
                                    end_pad=GridPoint(x=re_b[1][0], y=re_b[1][1]),
                                    path_points=_xy_to_gps(re_b[2]),
                                    routing_method="tinned_copper_wire",
                                    trace_width_mm=0.6,
                                    wire_diameter_mm=0.6,
                                    is_power_trunk=tr_b.is_power_trunk,
                                )
                            ]
                        elif add_jp is None or (
                            500 < rows * cols <= 1000
                            and min_end_d_b <= 2
                            and len(bottom_ok_wires) > 4
                        ):
                            rule_b = net_rules.get(tr_b.net_id)
                            if not (rule_b and rule_b.forbid_top_jumper):
                                up_re = _try_route_pair_clean(tr_b.net_id, e_ba, e_bb, allow_top_here=True, allow_2layer=True)
                                if up_re is not None:
                                    re_trs, re_jp = up_re

                        if re_trs or re_jp is not None:
                            for t_re in re_trs:
                                _p_add_bare(t_re)
                            if re_jp is not None:
                                _p_add_jp(re_jp)
                            bare_traces = [x for x in bare_traces if x.trace_id != tr_b.trace_id]
                            bare_traces.extend(add_trs)
                            bare_traces.extend(re_trs)
                            if add_jp is not None:
                                top_jumpers.append(add_jp)
                            if re_jp is not None:
                                top_jumpers.append(re_jp)
                            if add_jp is not None or re_jp is not None:
                                p_top_segs = _rebuild_top_segs()
                            bottom_ok_wires = [w for w in bottom_ok_wires if w.wire_id != okw.wire_id]
                            p_ok_segs = _rebuild_ok_segs()
                            swapped = True
                            pc_upgraded = True
                            break

                        # Stub+jumper pair reroute: if blocker is a short stub feeding a top jumper,
                        # rip both so the blocker net can relocate its jumper entry hole away from okw.
                        if rows * cols > 1000 and old_b_len <= 4 and not (net_rules.get(tr_b.net_id) and net_rules[tr_b.net_id].forbid_top_jumper):
                            tr_ends = {
                                (tr_b.start_pad.x, tr_b.start_pad.y),
                                (tr_b.end_pad.x, tr_b.end_pad.y),
                            }
                            jp_b_cands = [
                                jb for jb in top_jumpers
                                if jb.net_id == tr_b.net_id
                                and (
                                    (jb.start_hole.x, jb.start_hole.y) in tr_ends
                                    or (jb.end_hole.x, jb.end_hole.y) in tr_ends
                                )
                            ]
                            for jp_b in jp_b_cands[:2]:
                                j_comps = _split_net_components(tr_b.net_id, {tr_b.trace_id}, {jp_b.jumper_id}, set())
                                if len(j_comps) != 2:
                                    continue
                                e_ja = [p for p in j_comps[0] if int(p_att[p[1], p[0]]) < max_att]
                                e_jb = {p for p in j_comps[1] if int(p_att[p[1], p[0]]) < max_att}
                                if not e_ja or not e_jb:
                                    continue
                                _p_rem_jp(jp_b)
                                p_top_segs = [s for s in _rebuild_top_segs() if s.source_routing_id != jp_b.jumper_id]
                                if add_jp is not None:
                                    p_top_segs.append(_make_dummy_top_segment(add_jp.jumper_id, add_jp.net_id, add_jp.waypoints))
                                up_j = _try_route_pair_clean(tr_b.net_id, e_ja, e_jb, allow_top_here=True, allow_2layer=True)
                                if up_j is not None and (add_jp is None or up_j[1] is None):
                                    j_trs, j_jp = up_j
                                    for t_j in j_trs:
                                        _p_add_bare(t_j)
                                    if j_jp is not None:
                                        _p_add_jp(j_jp)
                                    bare_traces = [x for x in bare_traces if x.trace_id != tr_b.trace_id]
                                    bare_traces.extend(add_trs)
                                    bare_traces.extend(j_trs)
                                    top_jumpers = [x for x in top_jumpers if x.jumper_id != jp_b.jumper_id]
                                    if add_jp is not None:
                                        top_jumpers.append(add_jp)
                                    if j_jp is not None:
                                        top_jumpers.append(j_jp)
                                    p_top_segs = _rebuild_top_segs()
                                    bottom_ok_wires = [w for w in bottom_ok_wires if w.wire_id != okw.wire_id]
                                    p_ok_segs = _rebuild_ok_segs()
                                    swapped = True
                                    pc_upgraded = True
                                    break
                                _p_add_jp(jp_b)
                                p_top_segs = _rebuild_top_segs()
                                if add_jp is not None:
                                    p_top_segs.append(_make_dummy_top_segment(add_jp.jumper_id, add_jp.net_id, add_jp.waypoints))
                            if swapped:
                                break

                        if add_jp is not None:
                            _p_rem_jp(add_jp)
                            p_top_segs = _rebuild_top_segs()
                        for t_add in add_trs:
                            _p_rem_bare(t_add)
                    _p_add_bare(tr_b)

                # Step C3: 2-Blocker Swap if single-blocker swap failed
                if not swapped and full_polish and len(blocker_cands) >= 2:
                    pairs_tried = 0
                    c3_lim = 7 if rows * cols > 1000 else 5
                    c3_max_pairs = 8 if rows * cols > 1000 else 4
                    for i_b1 in range(min(c3_lim, len(blocker_cands))):
                        if swapped or (deadline is not None and time.monotonic() >= deadline):
                            break
                        tr_b1 = blocker_cands[i_b1][3]
                        for i_b2 in range(i_b1 + 1, min(c3_lim, len(blocker_cands))):
                            if pairs_tried >= c3_max_pairs or (deadline is not None and time.monotonic() >= deadline):
                                break
                            tr_b2 = blocker_cands[i_b2][3]
                            if tr_b1.net_id == tr_b2.net_id:
                                continue
                            bc1 = _split_net_components(tr_b1.net_id, {tr_b1.trace_id}, set(), set())
                            bc2 = _split_net_components(tr_b2.net_id, {tr_b2.trace_id}, set(), set())
                            if len(bc1) != 2 or len(bc2) != 2:
                                continue
                            e_1a = [p for p in bc1[0] if int(p_att[p[1], p[0]]) < max_att]
                            e_1b = {p for p in bc1[1] if int(p_att[p[1], p[0]]) < max_att}
                            e_2a = [p for p in bc2[0] if int(p_att[p[1], p[0]]) < max_att]
                            e_2b = {p for p in bc2[1] if int(p_att[p[1], p[0]]) < max_att}
                            if not e_1a or not e_1b or not e_2a or not e_2b:
                                continue
                            pairs_tried += 1
                            _p_rem_bare(tr_b1)
                            _p_rem_bare(tr_b2)
                            up2 = _try_route_pair_clean(nid, elig_a, elig_b, allow_top_ok, allow_2layer=True)
                            if up2 is None:
                                _p_add_bare(tr_b1)
                                _p_add_bare(tr_b2)
                                continue
                            add_trs2, add_jp2 = up2
                            for t_a in add_trs2:
                                _p_add_bare(t_a)
                            if add_jp2 is not None:
                                _p_add_jp(add_jp2)
                                p_top_segs = _rebuild_top_segs() + [_make_dummy_top_segment(add_jp2.jumper_id, add_jp2.net_id, add_jp2.waypoints)]
                            new_jp_budget = 0 if add_jp2 is not None else 1

                            def _reroute_blocker(tr_blk: BottomBareTrace, ea: list[tuple[int, int]], eb: set[tuple[int, int]], allow_jp: bool) -> tuple[list[BottomBareTrace], TopInsulatedJumper | None] | None:
                                nonlocal p_seq
                                ob_len = sum(
                                    abs(tr_blk.path_points[k].x - tr_blk.path_points[k + 1].x)
                                    + abs(tr_blk.path_points[k].y - tr_blk.path_points[k + 1].y)
                                    for k in range(len(tr_blk.path_points) - 1)
                                )
                                rb = _astar_bottom_bare_multi(
                                    ea, eb, net_idx_by_id[tr_blk.net_id], rows, cols, p_bare_net, pin_net_grid,
                                    pin_comp_grid, exempt_anchors, p_att, zero_cong, bridge_penalty=24.0,
                                    bend_penalty=1.5, allow_bridge_risk=False,
                                    max_path_steps=ob_len + (45 if (rows * cols > 600 and p_net_by_id[tr_blk.net_id].net_class in ("power", "ground")) else 16),
                                    att2_pen=att2_pen, deadline=deadline,
                                )
                                if rb is not None:
                                    p_seq += 1
                                    return [BottomBareTrace(
                                        trace_id=f"tr_{p_seq:04d}", net_id=tr_blk.net_id,
                                        start_pad=GridPoint(x=rb[0][0], y=rb[0][1]), end_pad=GridPoint(x=rb[1][0], y=rb[1][1]),
                                        path_points=_xy_to_gps(rb[2]), routing_method="tinned_copper_wire",
                                        trace_width_mm=0.6, wire_diameter_mm=0.6, is_power_trunk=tr_blk.is_power_trunk,
                                    )], None
                                if allow_jp:
                                    rule_blk = net_rules.get(tr_blk.net_id)
                                    if not (rule_blk and rule_blk.forbid_top_jumper):
                                        return _try_route_pair_clean(tr_blk.net_id, ea, eb, allow_top_here=True, allow_2layer=True)
                                return None

                            res_1 = _reroute_blocker(tr_b1, e_1a, e_1b, new_jp_budget > 0)
                            if res_1 is not None:
                                r1_trs, r1_jp = res_1
                                for t_r1 in r1_trs:
                                    _p_add_bare(t_r1)
                                if r1_jp is not None:
                                    _p_add_jp(r1_jp)
                                    new_jp_budget -= 1
                                    p_top_segs = p_top_segs + [_make_dummy_top_segment(r1_jp.jumper_id, r1_jp.net_id, r1_jp.waypoints)]
                                res_2 = _reroute_blocker(tr_b2, e_2a, e_2b, new_jp_budget > 0)
                                if res_2 is not None:
                                    r2_trs, r2_jp = res_2
                                    for t_r2 in r2_trs:
                                        _p_add_bare(t_r2)
                                    if r2_jp is not None:
                                        _p_add_jp(r2_jp)
                                    drop_ids = {tr_b1.trace_id, tr_b2.trace_id}
                                    bare_traces = [x for x in bare_traces if x.trace_id not in drop_ids]
                                    bare_traces.extend(add_trs2)
                                    bare_traces.extend(r1_trs)
                                    bare_traces.extend(r2_trs)
                                    for jp_n in (add_jp2, r1_jp, r2_jp):
                                        if jp_n is not None:
                                            top_jumpers.append(jp_n)
                                    p_top_segs = _rebuild_top_segs()
                                    bottom_ok_wires = [w for w in bottom_ok_wires if w.wire_id != okw.wire_id]
                                    p_ok_segs = _rebuild_ok_segs()
                                    swapped = True
                                    pc_upgraded = True
                                    break
                                if r1_jp is not None:
                                    _p_rem_jp(r1_jp)
                                for t_r1 in r1_trs:
                                    _p_rem_bare(t_r1)
                            if add_jp2 is not None:
                                _p_rem_jp(add_jp2)
                            p_top_segs = _rebuild_top_segs()
                            for t_a in add_trs2:
                                _p_rem_bare(t_a)
                            _p_add_bare(tr_b1)
                            _p_add_bare(tr_b2)

                if not swapped:
                    _p_add_ok(okw)

            if not pc_upgraded:
                break

        # Post-Pass-C jumper-to-bare cleanup (strip degree-1 stubs + optional 1-blocker swap)
        for jp_o in list(top_jumpers):
            if deadline is not None and time.monotonic() >= deadline:
                break
            nid = jp_o.net_id
            term_set_c = set(net_terminals.get(nid, []))
            h1_c = (jp_o.start_hole.x, jp_o.start_hole.y)
            h2_c = (jp_o.end_hole.x, jp_o.end_hole.y)
            stub_trs_c: list[BottomBareTrace] = []
            for h_xy in (h1_c, h2_c):
                if h_xy in term_set_c:
                    continue
                deg_tr = [
                    tr_o
                    for tr_o in bare_traces
                    if tr_o.net_id == nid
                    and ((tr_o.start_pad.x, tr_o.start_pad.y) == h_xy or (tr_o.end_pad.x, tr_o.end_pad.y) == h_xy)
                ]
                has_other_jp_ok = any(
                    o.jumper_id != jp_o.jumper_id
                    and o.net_id == nid
                    and ((o.start_hole.x, o.start_hole.y) == h_xy or (o.end_hole.x, o.end_hole.y) == h_xy)
                    for o in top_jumpers
                ) or any(
                    ok_o.net_id == nid
                    and ((ok_o.start_pad.x, ok_o.start_pad.y) == h_xy or (ok_o.end_pad.x, ok_o.end_pad.y) == h_xy)
                    for ok_o in bottom_ok_wires
                )
                if len(deg_tr) == 1 and not has_other_jp_ok and not _has_interior_junction(deg_tr[0]):
                    stub_trs_c.append(deg_tr[0])
            stub_ids_c = {s.trace_id for s in stub_trs_c}
            comp_sets = _split_net_components(nid, stub_ids_c, {jp_o.jumper_id}, set())
            if len(comp_sets) != 2:
                continue
            _p_rem_jp(jp_o)
            for s_tr in stub_trs_c:
                _p_rem_bare(s_tr)
            elig_a = [p for p in comp_sets[0] if int(p_att[p[1], p[0]]) < max_att]
            elig_b = {p for p in comp_sets[1] if int(p_att[p[1], p[0]]) < max_att}
            bare_c = _try_route_pair_clean(nid, elig_a, elig_b, allow_top_here=False, allow_2layer=False) if (elig_a and elig_b) else None
            if bare_c is not None:
                for t_add in bare_c[0]:
                    _p_add_bare(t_add)
                bare_traces = [tr_o for tr_o in bare_traces if tr_o.trace_id not in stub_ids_c]
                bare_traces.extend(bare_c[0])
                top_jumpers = [j for j in top_jumpers if j.jumper_id != jp_o.jumper_id]
                p_top_segs = _rebuild_top_segs()
                continue

            swapped_c = False
            if full_polish and elig_a and elig_b:
                blockers_c: list[tuple[BottomBareTrace, list[tuple[int, int]], set[tuple[int, int]]]] = []
                for tr_b in bare_traces:
                    if tr_b.net_id == nid or tr_b.trace_id in stub_ids_c:
                        continue
                    pts_exp = _expand_ortho_xy([(p.x, p.y) for p in tr_b.path_points])
                    if any(
                        abs(px - h1_c[0]) + abs(py - h1_c[1]) <= 3
                        or abs(px - h2_c[0]) + abs(py - h2_c[1]) <= 3
                        for px, py in pts_exp
                    ):
                        bc_jp = _split_net_components(tr_b.net_id, {tr_b.trace_id}, set(), set())
                        if len(bc_jp) == 2:
                            e_ba = [p for p in bc_jp[0] if int(p_att[p[1], p[0]]) < max_att]
                            e_bb = {p for p in bc_jp[1] if int(p_att[p[1], p[0]]) < max_att}
                            if e_ba and e_bb:
                                blockers_c.append((tr_b, e_ba, e_bb))
                                if len(blockers_c) >= 4:
                                    break
                for tr_b, e_ba, e_bb in blockers_c:
                    if deadline is not None and time.monotonic() >= deadline:
                        break
                    _p_rem_bare(tr_b)
                    bare_c2 = _try_route_pair_clean(nid, elig_a, elig_b, allow_top_here=False, allow_2layer=False)
                    if bare_c2 is not None:
                        for t_add in bare_c2[0]:
                            _p_add_bare(t_add)
                        ob_len = sum(
                            abs(tr_b.path_points[k].x - tr_b.path_points[k + 1].x)
                            + abs(tr_b.path_points[k].y - tr_b.path_points[k + 1].y)
                            for k in range(len(tr_b.path_points) - 1)
                        )
                        if len(e_ba) > len(e_bb):
                            e_bc_s, e_bd_s = list(e_bb), set(e_ba)
                        else:
                            e_bc_s, e_bd_s = e_ba, e_bb
                        re_bc = _astar_bottom_bare_multi(
                            e_bc_s, e_bd_s, net_idx_by_id[tr_b.net_id], rows, cols, p_bare_net, pin_net_grid,
                            pin_comp_grid, exempt_anchors, p_att, zero_cong, bridge_penalty=24.0,
                            bend_penalty=1.5, allow_bridge_risk=False, max_path_steps=ob_len + 12,
                            att2_pen=att2_pen, deadline=deadline,
                        )
                        if re_bc is not None:
                            p_seq += 1
                            new_bc = BottomBareTrace(
                                trace_id=f"tr_{p_seq:04d}", net_id=tr_b.net_id,
                                start_pad=GridPoint(x=re_bc[0][0], y=re_bc[0][1]),
                                end_pad=GridPoint(x=re_bc[1][0], y=re_bc[1][1]),
                                path_points=_xy_to_gps(re_bc[2]), routing_method="tinned_copper_wire",
                                trace_width_mm=0.6, wire_diameter_mm=0.6, is_power_trunk=tr_b.is_power_trunk,
                            )
                            _p_add_bare(new_bc)
                            bare_traces = [new_bc if x.trace_id == tr_b.trace_id else x for x in bare_traces if x.trace_id not in stub_ids_c]
                            bare_traces.extend(bare_c2[0])
                            top_jumpers = [j for j in top_jumpers if j.jumper_id != jp_o.jumper_id]
                            p_top_segs = _rebuild_top_segs()
                            swapped_c = True
                            break
                        for t_add in bare_c2[0]:
                            _p_rem_bare(t_add)
                    _p_add_bare(tr_b)

            if not swapped_c:
                for s_tr in stub_trs_c:
                    _p_add_bare(s_tr)
                _p_add_jp(jp_o)

        # Pass D: Single-Net Full Rip-Up & Clean Re-Tree (<=30 routable nets)
        pre_d_ok_ids = {w.wire_id for w in bottom_ok_wires}
        if full_polish and len(base_routable_nets) <= 30 and (deadline is None or deadline - time.monotonic() >= 0.4):
            def _net_cost_fn(nid_c: str) -> tuple[float, int, int]:
                ok_l = [w for w in bottom_ok_wires if w.net_id == nid_c]
                jp_l = [j for j in top_jumpers if j.net_id == nid_c]
                tr_l = [t for t in bare_traces if t.net_id == nid_c]
                ln = 0
                bn = 0
                for t in tr_l:
                    bn += count_path_bends(t.path_points)
                    ln += sum(abs(t.path_points[k].x - t.path_points[k + 1].x) + abs(t.path_points[k].y - t.path_points[k + 1].y) for k in range(len(t.path_points) - 1))
                for j in jp_l:
                    bn += count_path_bends(j.waypoints)
                    ln += sum(abs(j.waypoints[k].x - j.waypoints[k + 1].x) + abs(j.waypoints[k].y - j.waypoints[k + 1].y) for k in range(len(j.waypoints) - 1))
                for w in ok_l:
                    bn += count_path_bends(w.waypoints)
                    ln += sum(abs(w.waypoints[k].x - w.waypoints[k + 1].x) + abs(w.waypoints[k].y - w.waypoints[k + 1].y) for k in range(len(w.waypoints) - 1))
                if rows * cols > 1000:
                    is_sens_n = p_net_by_id[nid_c].net_class in ("analog_sensitive", "high_freq")
                    sc_n = 15.0 * len(ok_l) + 7.5 * len(jp_l) + (1.8 if is_sens_n else 0.15) * ln + (0.4 if is_sens_n else 0.1) * bn
                else:
                    sc_n = 12.0 * len(ok_l) + 6.0 * len(jp_l) + 0.6 * ln + 1.8 * bn
                return sc_n, len(ok_l), len(jp_l)

            cand_rip_nets = []
            for n_obj in base_routable_nets:
                sc_n, ok_n, jp_n = _net_cost_fn(n_obj.net_id)
                if ok_n + jp_n > 0 or sc_n >= 10.0:
                    cand_rip_nets.append((sc_n, n_obj.net_id))
            cand_rip_nets.sort(reverse=True)

            for old_sc, nid_d in cand_rip_nets[: (14 if rows * cols > 1000 else (8 if rows * cols > 600 else 4))]:
                if deadline is not None and time.monotonic() >= deadline:
                    break
                terms_d = list(net_terminals.get(nid_d, []))
                if len(terms_d) < 2:
                    continue
                old_trs = [t for t in bare_traces if t.net_id == nid_d]
                old_jps = [j for j in top_jumpers if j.net_id == nid_d]
                old_oks = [w for w in bottom_ok_wires if w.net_id == nid_d]
                old_ok_cnt = len(old_oks)

                for t in old_trs:
                    _p_rem_bare(t)
                for j in old_jps:
                    _p_rem_jp(j)
                for w in old_oks:
                    _p_rem_ok(w)
                bare_traces = [t for t in bare_traces if t.net_id != nid_d]
                top_jumpers = [j for j in top_jumpers if j.net_id != nid_d]
                bottom_ok_wires = [w for w in bottom_ok_wires if w.net_id != nid_d]
                p_top_segs = _rebuild_top_segs()
                p_ok_segs = _rebuild_ok_segs()

                ni_d = net_idx_by_id[nid_d]
                net_d = p_net_by_id[nid_d]
                rule_d = net_rules.get(nid_d)
                allow_ok_d = craft.allow_bottom_insulated_wire and not (rule_d and rule_d.forbid_bottom_ok_wire)
                allow_top_d = not (rule_d and rule_d.forbid_top_jumper)
                b_pen_d = 2.0 if rows * cols <= 600 else 1.5

                d_comps: list[list[tuple[int, int]]] = [[t] for t in terms_d]
                new_trs_d: list[BottomBareTrace] = []
                new_jps_d: list[TopInsulatedJumper] = []
                new_oks_d: list[BottomInsulatedWire] = []
                d_failed = False

                def _d_add_u(u_v: tuple[tuple[int, int], tuple[int, int], list[tuple[int, int]] | None, list[tuple[int, int]] | None, list[tuple[int, int]] | None, int], ci_s: int, ci_t: int) -> None:
                    nonlocal p_seq, p_top_segs
                    _, _, pre_xy, top_xy, suf_xy, _ = u_v
                    added_pts_d: list[tuple[int, int]] = []
                    for bp in (pre_xy, suf_xy):
                        if bp is not None and len(bp) >= 2:
                            p_seq += 1
                            tr_n = BottomBareTrace(
                                trace_id=f"tr_{p_seq:04d}", net_id=nid_d,
                                start_pad=GridPoint(x=bp[0][0], y=bp[0][1]),
                                end_pad=GridPoint(x=bp[-1][0], y=bp[-1][1]),
                                path_points=_xy_to_gps(bp), routing_method="tinned_copper_wire",
                                trace_width_mm=0.6, wire_diameter_mm=0.6,
                                is_power_trunk=net_d.net_class in ("power", "ground"),
                            )
                            _p_add_bare(tr_n)
                            new_trs_d.append(tr_n)
                            added_pts_d.extend(_expand_ortho_xy(bp))
                    if top_xy is not None and len(top_xy) >= 2:
                        p_seq += 1
                        wps_g = _xy_to_gps(top_xy)
                        t_mm = sum(gk.euclidean_distance_mm(gk.grid_to_mm(wps_g[k], board), gk.grid_to_mm(wps_g[k + 1], board)) for k in range(len(wps_g) - 1))
                        jp_n = TopInsulatedJumper(
                            jumper_id=f"jp_{p_seq:04d}", net_id=nid_d,
                            start_hole=wps_g[0], end_hole=wps_g[-1],
                            waypoints=wps_g, length_mm=max(0.5, round(t_mm, 2)),
                        )
                        _p_add_jp(jp_n)
                        new_jps_d.append(jp_n)
                        p_top_segs.append(_make_dummy_top_segment(jp_n.jumper_id, nid_d, wps_g))
                        added_pts_d.extend((top_xy[0], top_xy[-1]))
                    keep_c, drop_c = (ci_s, ci_t) if ci_s < ci_t else (ci_t, ci_s)
                    for pt_m in (*d_comps[drop_c], *added_pts_d):
                        if pt_m not in d_comps[keep_c]:
                            d_comps[keep_c].append(pt_m)
                    d_comps.pop(drop_c)

                # Phase 1: bare-first MST-like merges
                d_stuck: set[int] = set()
                while len(d_comps) > 1:
                    if deadline is not None and time.monotonic() >= deadline:
                        break
                    best_ci_d = None
                    best_dist_d = 10**9
                    for ca in range(len(d_comps)):
                        if id(d_comps[ca]) in d_stuck:
                            continue
                        sa = [p for p in d_comps[ca] if int(p_att[p[1], p[0]]) < max_att]
                        if not sa:
                            d_stuck.add(id(d_comps[ca]))
                            continue
                        for cb in range(len(d_comps)):
                            if ca == cb:
                                continue
                            tb = [p for p in d_comps[cb] if int(p_att[p[1], p[0]]) < max_att]
                            if tb:
                                dd = min(abs(ax - bx) + abs(ay - by) for ax, ay in sa for bx, by in tb)
                                if dd < best_dist_d:
                                    best_dist_d = dd
                                    best_ci_d = ca
                    if best_ci_d is None:
                        break
                    ea = [p for p in d_comps[best_ci_d] if int(p_att[p[1], p[0]]) < max_att]
                    eb = {p for k, cp in enumerate(d_comps) if k != best_ci_d for p in cp if int(p_att[p[1], p[0]]) < max_att}
                    mh = min(abs(ax - bx) + abs(ay - by) for ax, ay in ea for bx, by in eb)
                    d_bare_cap = (
                        mh + 12
                        if is_med_small_netlist
                        else (
                            mh + 10
                            if (rows * cols > 1000 and net_d.net_class in ("analog_sensitive", "high_freq"))
                            else (mh + 60 if (rows * cols > 600 and net_d.net_class in ("power", "ground")) else mh + 24)
                        )
                    )
                    res_b = _astar_bottom_bare_multi(
                        ea, eb, ni_d, rows, cols, p_bare_net, pin_net_grid, pin_comp_grid,
                        exempt_anchors, p_att, zero_cong, bridge_penalty=24.0, bend_penalty=b_pen_d,
                        allow_bridge_risk=False, max_path_steps=d_bare_cap, att2_pen=att2_pen, deadline=deadline,
                    )
                    if res_b is not None:
                        dst_c = next((k for k, cp in enumerate(d_comps) if k != best_ci_d and res_b[1] in cp), -1)
                        if dst_c >= 0:
                            _d_add_u((res_b[0], res_b[1], res_b[2], None, None, res_b[3]), best_ci_d, dst_c)
                            d_stuck.clear()
                            continue
                    d_stuck.add(id(d_comps[best_ci_d]))

                # Phase 2: 2-layer / top / OK
                while len(d_comps) > 1:
                    if deadline is not None and time.monotonic() >= deadline:
                        d_failed = True
                        break
                    ci_d = min(range(len(d_comps)), key=lambda idx_c: len(d_comps[idx_c]))
                    ea = [p for p in d_comps[ci_d] if int(p_att[p[1], p[0]]) < max_att]
                    eb = {p for k, cp in enumerate(d_comps) if k != ci_d for p in cp if int(p_att[p[1], p[0]]) < max_att}
                    if not ea or not eb:
                        d_failed = True
                        break
                    up_d = _try_route_pair_clean(nid_d, ea, eb, allow_top_d, allow_2layer=True)
                    if up_d is not None:
                        trs_u, jp_u = up_d
                        added_u: list[tuple[int, int]] = []
                        dst_pt = None
                        for t_u in trs_u:
                            _p_add_bare(t_u)
                            new_trs_d.append(t_u)
                            added_u.extend(_expand_ortho_xy([(p.x, p.y) for p in t_u.path_points]))
                            for ep_u in ((t_u.start_pad.x, t_u.start_pad.y), (t_u.end_pad.x, t_u.end_pad.y)):
                                if ep_u in eb:
                                    dst_pt = ep_u
                        if jp_u is not None:
                            _p_add_jp(jp_u)
                            new_jps_d.append(jp_u)
                            p_top_segs.append(_make_dummy_top_segment(jp_u.jumper_id, nid_d, jp_u.waypoints))
                            added_u.extend(((jp_u.start_hole.x, jp_u.start_hole.y), (jp_u.end_hole.x, jp_u.end_hole.y)))
                            for ep_u in ((jp_u.start_hole.x, jp_u.start_hole.y), (jp_u.end_hole.x, jp_u.end_hole.y)):
                                if ep_u in eb:
                                    dst_pt = ep_u
                        dst_c = next((k for k, cp in enumerate(d_comps) if k != ci_d and dst_pt in cp), -1)
                        if dst_c < 0:
                            d_failed = True
                            break
                        keep_c, drop_c = (ci_d, dst_c) if ci_d < dst_c else (dst_c, ci_d)
                        for pt_m in (*d_comps[drop_c], *added_u):
                            if pt_m not in d_comps[keep_c]:
                                d_comps[keep_c].append(pt_m)
                        d_comps.pop(drop_c)
                        continue
                    if allow_ok_d:
                        ok_d = _find_ok_wire_multi(
                            ea, eb, nid_d, ni_d, p_ok_segs, p_ok_cnt, pin_net_grid, solder_access_mask,
                            p_att, board, craft.max_stacked_insulated_wires, craft.max_bottom_wire_stack_height_mm,
                            att2_pen=att2_pen, deadline=deadline,
                        )
                        if ok_d is not None:
                            p_seq += 1
                            wps_o = _xy_to_gps(ok_d[2])
                            o_mm = sum(gk.euclidean_distance_mm(gk.grid_to_mm(wps_o[k], board), gk.grid_to_mm(wps_o[k + 1], board)) for k in range(len(wps_o) - 1))
                            ok_obj = BottomInsulatedWire(
                                wire_id=f"ok_{p_seq:04d}", net_id=nid_d,
                                start_pad=GridPoint(x=ok_d[0][0], y=ok_d[0][1]),
                                end_pad=GridPoint(x=ok_d[1][0], y=ok_d[1][1]),
                                waypoints=wps_o, length_mm=max(0.5, round(o_mm, 2)),
                            )
                            _p_add_ok(ok_obj)
                            new_oks_d.append(ok_obj)
                            p_ok_segs.append(_make_dummy_ok_segment(ok_obj.wire_id, nid_d, wps_o))
                            dst_c = next((k for k, cp in enumerate(d_comps) if k != ci_d and ok_d[1] in cp), -1)
                            if dst_c < 0:
                                d_failed = True
                                break
                            keep_c, drop_c = (ci_d, dst_c) if ci_d < dst_c else (dst_c, ci_d)
                            for pt_m in d_comps[drop_c]:
                                if pt_m not in d_comps[keep_c]:
                                    d_comps[keep_c].append(pt_m)
                            d_comps.pop(drop_c)
                            continue
                    d_failed = True
                    break

                keep_new = False
                if not d_failed and len(d_comps) == 1 and len(new_oks_d) <= old_ok_cnt:
                    bare_traces.extend(new_trs_d)
                    top_jumpers.extend(new_jps_d)
                    bottom_ok_wires.extend(new_oks_d)
                    new_sc, _, _ = _net_cost_fn(nid_d)
                    if new_sc < old_sc - 0.5:
                        keep_new = True
                    else:
                        bare_traces = [t for t in bare_traces if t.net_id != nid_d]
                        top_jumpers = [j for j in top_jumpers if j.net_id != nid_d]
                        bottom_ok_wires = [w for w in bottom_ok_wires if w.net_id != nid_d]

                if not keep_new:
                    for t in new_trs_d:
                        _p_rem_bare(t)
                    for j in new_jps_d:
                        _p_rem_jp(j)
                    for w in new_oks_d:
                        _p_rem_ok(w)
                    for t in old_trs:
                        _p_add_bare(t)
                    for j in old_jps:
                        _p_add_jp(j)
                    for w in old_oks:
                        _p_add_ok(w)
                    bare_traces.extend(old_trs)
                    top_jumpers.extend(old_jps)
                    bottom_ok_wires.extend(old_oks)
                p_top_segs = _rebuild_top_segs()
                p_ok_segs = _rebuild_ok_segs()

        # Pass C-post: retry C1/C2 on any OK wire newly introduced by Pass D
        post_d_oks = [w for w in bottom_ok_wires if w.wire_id not in pre_d_ok_ids]
        for okw in post_d_oks:
            if deadline is not None and time.monotonic() >= deadline:
                break
            nid = okw.net_id
            ni_ok = net_idx_by_id[nid]
            rule_ok = net_rules.get(nid)
            allow_top_ok = not (rule_ok and rule_ok.forbid_top_jumper)
            comp_sets = _split_net_components(nid, set(), set(), {okw.wire_id})
            if len(comp_sets) != 2:
                continue
            _p_rem_ok(okw)
            elig_a = [p for p in comp_sets[0] if int(p_att[p[1], p[0]]) < max_att]
            elig_b = {p for p in comp_sets[1] if int(p_att[p[1], p[0]]) < max_att}
            if not _has_static_pin_escape(elig_a, ni_ok) or not _has_static_pin_escape(list(elig_b), ni_ok):
                _p_add_ok(okw)
                continue
            up_res = _try_route_pair_clean(nid, elig_a, elig_b, allow_top_ok)
            if up_res is not None:
                add_trs, add_jp = up_res
                for t_add in add_trs:
                    _p_add_bare(t_add)
                    bare_traces.append(t_add)
                if add_jp is not None:
                    _p_add_jp(add_jp)
                    top_jumpers.append(add_jp)
                    p_top_segs = _rebuild_top_segs()
                bottom_ok_wires = [w for w in bottom_ok_wires if w.wire_id != okw.wire_id]
                p_ok_segs = _rebuild_ok_segs()
                continue
            sx, sy = okw.start_pad.x, okw.start_pad.y
            ex, ey = okw.end_pad.x, okw.end_pad.y
            bx0, bx1 = min(sx, ex) - 1, max(sx, ex) + 1
            by0, by1 = min(sy, ey) - 1, max(sy, ey) + 1
            b_cands_p = []
            for tr_b in bare_traces:
                if tr_b.net_id == nid:
                    continue
                pts_exp = _expand_ortho_xy([(p.x, p.y) for p in tr_b.path_points])
                min_end_d = min(min(abs(px - sx) + abs(py - sy), abs(px - ex) + abs(py - ey)) for px, py in pts_exp)
                in_box = any(bx0 <= px <= bx1 and by0 <= py <= by1 for px, py in pts_exp)
                if min_end_d > 2 and not in_box:
                    continue
                b_comps = _split_net_components(tr_b.net_id, {tr_b.trace_id}, set(), set())
                if len(b_comps) != 2:
                    continue
                e_ba = [p for p in b_comps[0] if int(p_att[p[1], p[0]]) < max_att]
                e_bb = {p for p in b_comps[1] if int(p_att[p[1], p[0]]) < max_att}
                if e_ba and e_bb:
                    is_pwr_b = 0 if p_net_by_id[tr_b.net_id].net_class in ("power", "ground") else 1
                    b_cands_p.append((0 if min_end_d <= 2 else 1, is_pwr_b, min_end_d, tr_b, e_ba, e_bb))
            b_cands_p.sort(key=lambda item: (item[0], item[1], item[2]))
            swapped_p = False
            for _, _, min_end_d_p, tr_b, e_ba, e_bb in b_cands_p[:8]:
                if deadline is not None and time.monotonic() >= deadline:
                    break
                _p_rem_bare(tr_b)
                up_b = _try_route_pair_clean(nid, elig_a, elig_b, allow_top_ok, allow_2layer=True)
                if up_b is not None:
                    add_trs, add_jp = up_b
                    for t_add in add_trs:
                        _p_add_bare(t_add)
                    if add_jp is not None:
                        _p_add_jp(add_jp)
                        p_top_segs = _rebuild_top_segs() + [_make_dummy_top_segment(add_jp.jumper_id, add_jp.net_id, add_jp.waypoints)]
                    old_b_len = sum(abs(tr_b.path_points[k].x - tr_b.path_points[k + 1].x) + abs(tr_b.path_points[k].y - tr_b.path_points[k + 1].y) for k in range(len(tr_b.path_points) - 1))
                    re_trs_p: list[BottomBareTrace] = []
                    re_jp_p: TopInsulatedJumper | None = None
                    e_ba_p, e_bb_p = (list(e_bb), set(e_ba)) if len(e_ba) > len(e_bb) else (e_ba, e_bb)
                    re_b_p = _astar_bottom_bare_multi(
                        e_ba_p, e_bb_p, net_idx_by_id[tr_b.net_id], rows, cols, p_bare_net, pin_net_grid,
                        pin_comp_grid, exempt_anchors, p_att, zero_cong, bridge_penalty=24.0,
                        bend_penalty=1.5, allow_bridge_risk=False,
                        max_path_steps=old_b_len + (45 if (rows * cols > 600 and p_net_by_id[tr_b.net_id].net_class in ("power", "ground")) else 16),
                        att2_pen=att2_pen, deadline=deadline,
                    )
                    if re_b_p is not None:
                        p_seq += 1
                        re_trs_p = [BottomBareTrace(
                            trace_id=f"tr_{p_seq:04d}", net_id=tr_b.net_id,
                            start_pad=GridPoint(x=re_b_p[0][0], y=re_b_p[0][1]),
                            end_pad=GridPoint(x=re_b_p[1][0], y=re_b_p[1][1]),
                            path_points=_xy_to_gps(re_b_p[2]), routing_method="tinned_copper_wire",
                            trace_width_mm=0.6, wire_diameter_mm=0.6, is_power_trunk=tr_b.is_power_trunk,
                        )]
                    elif add_jp is None or (500 < rows * cols <= 1000 and min_end_d_p <= 2 and len(bottom_ok_wires) > 4):
                        rule_b = net_rules.get(tr_b.net_id)
                        if not (rule_b and rule_b.forbid_top_jumper):
                            up_re_p = _try_route_pair_clean(tr_b.net_id, e_ba, e_bb, allow_top_here=True, allow_2layer=True)
                            if up_re_p is not None:
                                re_trs_p, re_jp_p = up_re_p
                    if re_trs_p or re_jp_p is not None:
                        for t_re in re_trs_p:
                            _p_add_bare(t_re)
                        if re_jp_p is not None:
                            _p_add_jp(re_jp_p)
                        bare_traces = [x for x in bare_traces if x.trace_id != tr_b.trace_id]
                        bare_traces.extend(add_trs)
                        bare_traces.extend(re_trs_p)
                        if add_jp is not None:
                            top_jumpers.append(add_jp)
                        if re_jp_p is not None:
                            top_jumpers.append(re_jp_p)
                        if add_jp is not None or re_jp_p is not None:
                            p_top_segs = _rebuild_top_segs()
                        bottom_ok_wires = [w for w in bottom_ok_wires if w.wire_id != okw.wire_id]
                        p_ok_segs = _rebuild_ok_segs()
                        swapped_p = True
                        break
                    if add_jp is not None:
                        _p_rem_jp(add_jp)
                        p_top_segs = _rebuild_top_segs()
                    for t_add in add_trs:
                        _p_rem_bare(t_add)
                _p_add_bare(tr_b)
            if not swapped_p:
                _p_add_ok(okw)

        # Pass D-sens: after Pass C-post / B2, replace egregiously detoured sensitive/high_freq
        # top-jumper+stub chains (saving >=8 grids strictly beats 1 jp->ok trade on easy_solder).
        if full_polish and rows * cols > 1000 and craft.allow_bottom_insulated_wire:
            for jp_s in list(top_jumpers):
                if deadline is not None and time.monotonic() >= deadline:
                    break
                nid_s = jp_s.net_id
                net_s = p_net_by_id[nid_s]
                if net_s.net_class not in ("analog_sensitive", "high_freq"):
                    continue
                rule_s = net_rules.get(nid_s)
                if rule_s and rule_s.forbid_bottom_ok_wire:
                    continue
                term_set_s = set(net_terminals.get(nid_s, []))
                stub_trs_s: list[BottomBareTrace] = []
                for h_xy in ((jp_s.start_hole.x, jp_s.start_hole.y), (jp_s.end_hole.x, jp_s.end_hole.y)):
                    if h_xy in term_set_s:
                        continue
                    deg_tr_s = [
                        tr_o for tr_o in bare_traces
                        if tr_o.net_id == nid_s
                        and ((tr_o.start_pad.x, tr_o.start_pad.y) == h_xy or (tr_o.end_pad.x, tr_o.end_pad.y) == h_xy)
                    ]
                    has_other_s = any(
                        o.jumper_id != jp_s.jumper_id and o.net_id == nid_s
                        and ((o.start_hole.x, o.start_hole.y) == h_xy or (o.end_hole.x, o.end_hole.y) == h_xy)
                        for o in top_jumpers
                    ) or any(
                        ok_o.net_id == nid_s
                        and ((ok_o.start_pad.x, ok_o.start_pad.y) == h_xy or (ok_o.end_pad.x, ok_o.end_pad.y) == h_xy)
                        for ok_o in bottom_ok_wires
                    )
                    if len(deg_tr_s) == 1 and not has_other_s and not _has_interior_junction(deg_tr_s[0]):
                        stub_trs_s.append(deg_tr_s[0])
                old_chain_len = sum(
                    abs(jp_s.waypoints[k].x - jp_s.waypoints[k + 1].x) + abs(jp_s.waypoints[k].y - jp_s.waypoints[k + 1].y)
                    for k in range(len(jp_s.waypoints) - 1)
                ) + sum(
                    abs(s_tr.path_points[k].x - s_tr.path_points[k + 1].x) + abs(s_tr.path_points[k].y - s_tr.path_points[k + 1].y)
                    for s_tr in stub_trs_s
                    for k in range(len(s_tr.path_points) - 1)
                )
                if old_chain_len < 12:
                    continue
                stub_ids_s = {s_tr.trace_id for s_tr in stub_trs_s}
                comp_sets_s = _split_net_components(nid_s, stub_ids_s, {jp_s.jumper_id}, set())
                if len(comp_sets_s) != 2:
                    continue
                ea_s = [p for p in comp_sets_s[0] if int(p_att[p[1], p[0]]) < max_att]
                eb_s = {p for p in comp_sets_s[1] if int(p_att[p[1], p[0]]) < max_att}
                if not ea_s or not eb_s:
                    continue
                if len(ea_s) > len(eb_s):
                    ea_s, eb_s = list(eb_s), set(ea_s)
                mh_s = min(abs(ax - bx) + abs(ay - by) for ax, ay in ea_s for bx, by in eb_s)
                if old_chain_len - mh_s < 8:
                    continue
                _p_rem_jp(jp_s)
                for s_tr in stub_trs_s:
                    _p_rem_bare(s_tr)
                ok_s = _find_ok_wire_multi(
                    ea_s, eb_s, nid_s, net_idx_by_id[nid_s], p_ok_segs, p_ok_cnt, pin_net_grid,
                    solder_access_mask, p_att, board, craft.max_stacked_insulated_wires,
                    craft.max_bottom_wire_stack_height_mm, att2_pen=att2_pen, deadline=deadline,
                )
                if ok_s is not None:
                    ok_len_s = sum(
                        abs(ok_s[2][k][0] - ok_s[2][k + 1][0]) + abs(ok_s[2][k][1] - ok_s[2][k + 1][1])
                        for k in range(len(ok_s[2]) - 1)
                    )
                    if old_chain_len - ok_len_s >= 8:
                        p_seq += 1
                        wps_os = _xy_to_gps(ok_s[2])
                        o_mm_s = sum(
                            gk.euclidean_distance_mm(gk.grid_to_mm(wps_os[k], board), gk.grid_to_mm(wps_os[k + 1], board))
                            for k in range(len(wps_os) - 1)
                        )
                        ok_obj_s = BottomInsulatedWire(
                            wire_id=f"ok_{p_seq:04d}", net_id=nid_s,
                            start_pad=GridPoint(x=ok_s[0][0], y=ok_s[0][1]),
                            end_pad=GridPoint(x=ok_s[1][0], y=ok_s[1][1]),
                            waypoints=wps_os, length_mm=max(0.5, round(o_mm_s, 2)),
                        )
                        _p_add_ok(ok_obj_s)
                        bottom_ok_wires.append(ok_obj_s)
                        top_jumpers = [j for j in top_jumpers if j.jumper_id != jp_s.jumper_id]
                        bare_traces = [tr_o for tr_o in bare_traces if tr_o.trace_id not in stub_ids_s]
                        p_top_segs = _rebuild_top_segs()
                        p_ok_segs = _rebuild_ok_segs()
                        continue
                for s_tr in stub_trs_s:
                    _p_add_bare(s_tr)
                _p_add_jp(jp_s)

        # Pass B2: Quick post-Pass C/D bare-only sweep to retire newly freed top jumpers
        if full_polish and top_jumpers and (deadline is None or time.monotonic() < deadline):
            for jp_o in list(top_jumpers):
                if deadline is not None and time.monotonic() >= deadline:
                    break
                nid_b2 = jp_o.net_id
                h1_b2 = (jp_o.start_hole.x, jp_o.start_hole.y)
                h2_b2 = (jp_o.end_hole.x, jp_o.end_hole.y)
                stub_b2 = [
                    tr_o
                    for tr_o in bare_traces
                    if tr_o.net_id == nid_b2
                    and (
                        ((tr_o.start_pad.x, tr_o.start_pad.y) in (h1_b2, h2_b2) and int(p_att[tr_o.start_pad.y, tr_o.start_pad.x]) <= 2)
                        or ((tr_o.end_pad.x, tr_o.end_pad.y) in (h1_b2, h2_b2) and int(p_att[tr_o.end_pad.y, tr_o.end_pad.x]) <= 2)
                    )
                ]
                stub_ids_b2 = {s.trace_id for s in stub_b2}
                c_sets_b2 = _split_net_components(nid_b2, stub_ids_b2, {jp_o.jumper_id}, set())
                if len(c_sets_b2) != 2:
                    continue
                _p_rem_jp(jp_o)
                for s_tr in stub_b2:
                    _p_rem_bare(s_tr)
                ea_b2 = [p for p in c_sets_b2[0] if int(p_att[p[1], p[0]]) < max_att]
                eb_b2 = {p for p in c_sets_b2[1] if int(p_att[p[1], p[0]]) < max_att}
                bare_b2 = None
                if ea_b2 and eb_b2:
                    mh_b2 = min(abs(ax - bx) + abs(ay - by) for ax, ay in ea_b2 for bx, by in eb_b2)
                    is_pg_b2 = p_net_by_id[nid_b2].net_class in ("power", "ground")
                    is_sens_b2 = p_net_by_id[nid_b2].net_class in ("analog_sensitive", "high_freq")
                    cap_b2 = (
                        mh_b2 + 6
                        if (rows * cols > 1000 and is_sens_b2)
                        else (mh_b2 + 8 if is_med_small_netlist else (mh_b2 + 55 if (rows * cols > 600 and is_pg_b2) else mh_b2 + 16))
                    )
                    if len(ea_b2) > len(eb_b2):
                        ea_b2, eb_b2 = list(eb_b2), set(ea_b2)
                    bare_b2 = _astar_bottom_bare_multi(
                        ea_b2, eb_b2, net_idx_by_id[nid_b2], rows, cols, p_bare_net, pin_net_grid,
                        pin_comp_grid, exempt_anchors, p_att, zero_cong, bridge_penalty=24.0,
                        bend_penalty=1.5, allow_bridge_risk=False, max_path_steps=cap_b2,
                        att2_pen=att2_pen, deadline=deadline,
                    )
                if bare_b2 is not None:
                    p_seq += 1
                    new_tr_b2 = BottomBareTrace(
                        trace_id=f"tr_{p_seq:04d}", net_id=nid_b2,
                        start_pad=GridPoint(x=bare_b2[0][0], y=bare_b2[0][1]),
                        end_pad=GridPoint(x=bare_b2[1][0], y=bare_b2[1][1]),
                        path_points=_xy_to_gps(bare_b2[2]), routing_method="tinned_copper_wire",
                        trace_width_mm=0.6, wire_diameter_mm=0.6,
                        is_power_trunk=p_net_by_id[nid_b2].net_class in ("power", "ground"),
                    )
                    _p_add_bare(new_tr_b2)
                    bare_traces = [tr_o for tr_o in bare_traces if tr_o.trace_id not in stub_ids_b2]
                    bare_traces.append(new_tr_b2)
                    top_jumpers = [j for j in top_jumpers if j.jumper_id != jp_o.jumper_id]
                    p_top_segs = _rebuild_top_segs()
                else:
                    for s_tr in stub_b2:
                        _p_add_bare(s_tr)
                    _p_add_jp(jp_o)

        _pass_a_straighten(1)

    # Opportunistic bidirectional BentLeadBridge conversion (full 2-pt + multi-segment first/last leg split)
    bent_bridges: list[BentLeadBridge] = []
    if craft.allow_bent_lead_reuse:
        post_att = base_solder_att.copy()
        for tr in bare_traces:
            post_att[tr.start_pad.y, tr.start_pad.x] += 1
            post_att[tr.end_pad.y, tr.end_pad.x] += 1
        for jp in top_jumpers:
            post_att[jp.start_hole.y, jp.start_hole.x] += 1
            post_att[jp.end_hole.y, jp.end_hole.x] += 1
        for okw in bottom_ok_wires:
            post_att[okw.start_pad.y, okw.start_pad.x] += 1
            post_att[okw.end_pad.y, okw.end_pad.x] += 1

        board_already_att3 = bool(post_att.size and int(np.max(post_att)) >= 3)
        used_bent_pins: set[tuple[str, str]] = set()
        kept_bare: list[BottomBareTrace] = []
        br_seq = 0

        def _try_convert_endpoint(
            start_pt: GridPoint,
            end_pt: GridPoint,
            pts: list[GridPoint],
            net_id: str,
        ) -> BentLeadBridge | None:
            sxy = (start_pt.x, start_pt.y)
            if sxy not in pin_owner:
                return None
            dist = sum(gk.manhattan_distance(pts[k], pts[k + 1]) for k in range(len(pts) - 1))
            refdes, ppin = pin_owner[sxy]
            if (refdes, ppin) in used_bent_pins:
                return None
            comp = comp_by_refdes.get(refdes)
            if not comp or comp.footprint_id not in project.footprints:
                return None
            fp = project.footprints[comp.footprint_id]
            max_b = fp.max_bent_lead_grids if fp.max_bent_lead_grids is not None else 2
            if not fp.allow_bent_lead or not (1 <= dist <= max_b):
                return None
            expanded = gk.expand_ortho_grid_path(pts)
            if any(bool(hole_occ[ep.y, ep.x]) or bool(anchor_grid[ep.y, ep.x]) for ep in expanded[1:-1]):
                return None
            used_bent_pins.add((refdes, ppin))
            exy = (end_pt.x, end_pt.y)
            target_info = f"{pin_owner[exy][0]}.{pin_owner[exy][1]}" if exy in pin_owner else None
            return BentLeadBridge(
                bridge_id=f"br_{br_seq + 1:04d}",
                net_id=net_id,
                source_refdes=refdes,
                source_physical_pin=ppin,
                target_pad=end_pt,
                target_refdes_pin=target_info,
                path_points=pts,
                lead_diameter_mm=0.6,
                bend_length_grids=dist,
            )

        def _try_split_leg(
            p0: GridPoint,
            p1: GridPoint,
            net_id: str,
        ) -> tuple[BentLeadBridge, GridPoint] | None:
            sxy = (p0.x, p0.y)
            if sxy not in pin_owner:
                return None
            refdes, ppin = pin_owner[sxy]
            if (refdes, ppin) in used_bent_pins:
                return None
            comp = comp_by_refdes.get(refdes)
            if not comp or comp.footprint_id not in project.footprints:
                return None
            fp = project.footprints[comp.footprint_id]
            max_b = fp.max_bent_lead_grids if fp.max_bent_lead_grids is not None else 2
            if not fp.allow_bent_lead or max_b < 1:
                return None
            leg_d = gk.manhattan_distance(p0, p1)
            if leg_d < 1:
                return None
            dx = 0 if p1.x == p0.x else (1 if p1.x > p0.x else -1)
            dy = 0 if p1.y == p0.y else (1 if p1.y > p0.y else -1)
            for step_d in range(min(leg_d, max_b), 0, -1):
                b_pt = GridPoint(x=p0.x + dx * step_d, y=p0.y + dy * step_d)
                att_here = int(post_att[b_pt.y, b_pt.x])
                if bool(hole_occ[b_pt.y, b_pt.x]) or not (
                    att_here == 0 or (board_already_att3 and att_here + 2 <= max_att)
                ):
                    continue
                leg_pts = [p0, b_pt]
                expanded = gk.expand_ortho_grid_path(leg_pts)
                if any(bool(hole_occ[ep.y, ep.x]) for ep in expanded[1:-1]):
                    continue
                used_bent_pins.add((refdes, ppin))
                post_att[b_pt.y, b_pt.x] += 2
                br_obj = BentLeadBridge(
                    bridge_id=f"br_{br_seq + 1:04d}",
                    net_id=net_id,
                    source_refdes=refdes,
                    source_physical_pin=ppin,
                    target_pad=b_pt,
                    target_refdes_pin=None,
                    path_points=leg_pts,
                    lead_diameter_mm=0.6,
                    bend_length_grids=step_d,
                )
                return br_obj, b_pt
            return None

        for tr in bare_traces:
            if len(tr.path_points) == 2 and (
                tr.start_pad.x == tr.end_pad.x or tr.start_pad.y == tr.end_pad.y
            ):
                d_tr = gk.manhattan_distance(tr.start_pad, tr.end_pad)
                sxy_b = (tr.start_pad.x, tr.start_pad.y)
                exy_b = (tr.end_pad.x, tr.end_pad.y)
                if 2 <= d_tr <= 4 and sxy_b in pin_owner and exy_b in pin_owner:
                    r_s, p_s = pin_owner[sxy_b]
                    r_e, p_e = pin_owner[exy_b]
                    if (r_s, p_s) not in used_bent_pins and (r_e, p_e) not in used_bent_pins and (r_s, p_s) != (r_e, p_e):
                        cs_b = comp_by_refdes.get(r_s)
                        ce_b = comp_by_refdes.get(r_e)
                        fps_b = project.footprints.get(cs_b.footprint_id) if cs_b else None
                        fpe_b = project.footprints.get(ce_b.footprint_id) if ce_b else None
                        if fps_b and fpe_b and fps_b.allow_bent_lead and fpe_b.allow_bent_lead:
                            mbs = fps_b.max_bent_lead_grids if fps_b.max_bent_lead_grids is not None else 2
                            mbe = fpe_b.max_bent_lead_grids if fpe_b.max_bent_lead_grids is not None else 2
                            if 1 <= mbs and 1 <= mbe and d_tr <= mbs + mbe:
                                step_s = min(mbs, d_tr // 2)
                                step_e = d_tr - step_s
                                if step_e > mbe:
                                    step_e = mbe
                                    step_s = d_tr - step_e
                                if 1 <= step_s <= mbs and 1 <= step_e <= mbe:
                                    dx_b = 0 if tr.end_pad.x == tr.start_pad.x else (1 if tr.end_pad.x > tr.start_pad.x else -1)
                                    dy_b = 0 if tr.end_pad.y == tr.start_pad.y else (1 if tr.end_pad.y > tr.start_pad.y else -1)
                                    mid_pt = GridPoint(x=tr.start_pad.x + dx_b * step_s, y=tr.start_pad.y + dy_b * step_s)
                                    exp_full = gk.expand_ortho_grid_path([tr.start_pad, tr.end_pad])
                                    att_mid = int(post_att[mid_pt.y, mid_pt.x])
                                    if (
                                        not bool(hole_occ[mid_pt.y, mid_pt.x])
                                        and not bool(anchor_grid[mid_pt.y, mid_pt.x])
                                        and (att_mid == 0 or (board_already_att3 and att_mid + 2 <= max_att))
                                        and not any(bool(hole_occ[ep.y, ep.x]) for ep in exp_full[1:-1])
                                    ):
                                        used_bent_pins.add((r_s, p_s))
                                        used_bent_pins.add((r_e, p_e))
                                        post_att[mid_pt.y, mid_pt.x] += 2
                                        br_seq += 1
                                        bent_bridges.append(
                                            BentLeadBridge(
                                                bridge_id=f"br_{br_seq:04d}",
                                                net_id=tr.net_id,
                                                source_refdes=r_s,
                                                source_physical_pin=p_s,
                                                target_pad=mid_pt,
                                                target_refdes_pin=None,
                                                path_points=[tr.start_pad, mid_pt],
                                                lead_diameter_mm=0.6,
                                                bend_length_grids=step_s,
                                            )
                                        )
                                        br_seq += 1
                                        bent_bridges.append(
                                            BentLeadBridge(
                                                bridge_id=f"br_{br_seq:04d}",
                                                net_id=tr.net_id,
                                                source_refdes=r_e,
                                                source_physical_pin=p_e,
                                                target_pad=mid_pt,
                                                target_refdes_pin=None,
                                                path_points=[tr.end_pad, mid_pt],
                                                lead_diameter_mm=0.6,
                                                bend_length_grids=step_e,
                                            )
                                        )
                                        continue
                br = _try_convert_endpoint(tr.start_pad, tr.end_pad, list(tr.path_points), tr.net_id)
                if br is None:
                    br = _try_convert_endpoint(
                        tr.end_pad, tr.start_pad, list(reversed(tr.path_points)), tr.net_id
                    )
                if br is not None:
                    br_seq += 1
                    bent_bridges.append(br)
                    continue
            elif len(tr.path_points) == 3:
                p0_l, p1_l, p2_l = tr.path_points[0], tr.path_points[1], tr.path_points[2]
                sxy_l = (p0_l.x, p0_l.y)
                exy_l = (p2_l.x, p2_l.y)
                d1_l = gk.manhattan_distance(p0_l, p1_l)
                d2_l = gk.manhattan_distance(p1_l, p2_l)
                if sxy_l in pin_owner and exy_l in pin_owner and sxy_l != exy_l:
                    r_sl, p_sl = pin_owner[sxy_l]
                    r_el, p_el = pin_owner[exy_l]
                    if (r_sl, p_sl) not in used_bent_pins and (r_el, p_el) not in used_bent_pins and (r_sl, p_sl) != (r_el, p_el):
                        c_sl = comp_by_refdes.get(r_sl)
                        c_el = comp_by_refdes.get(r_el)
                        fp_sl = project.footprints.get(c_sl.footprint_id) if c_sl else None
                        fp_el = project.footprints.get(c_el.footprint_id) if c_el else None
                        if fp_sl and fp_el and fp_sl.allow_bent_lead and fp_el.allow_bent_lead:
                            mbs_l = fp_sl.max_bent_lead_grids if fp_sl.max_bent_lead_grids is not None else 2
                            mbe_l = fp_el.max_bent_lead_grids if fp_el.max_bent_lead_grids is not None else 2
                            att_c = int(post_att[p1_l.y, p1_l.x])
                            if (
                                1 <= d1_l <= mbs_l
                                and 1 <= d2_l <= mbe_l
                                and not bool(hole_occ[p1_l.y, p1_l.x])
                                and not bool(anchor_grid[p1_l.y, p1_l.x])
                                and (att_c == 0 or (board_already_att3 and att_c + 2 <= max_att))
                            ):
                                exp_l1 = gk.expand_ortho_grid_path([p0_l, p1_l])
                                exp_l2 = gk.expand_ortho_grid_path([p2_l, p1_l])
                                if not any(bool(hole_occ[ep.y, ep.x]) for ep in exp_l1[1:-1]) and not any(
                                    bool(hole_occ[ep.y, ep.x]) for ep in exp_l2[1:-1]
                                ):
                                    used_bent_pins.add((r_sl, p_sl))
                                    used_bent_pins.add((r_el, p_el))
                                    post_att[p1_l.y, p1_l.x] += 2
                                    br_seq += 1
                                    bent_bridges.append(
                                        BentLeadBridge(
                                            bridge_id=f"br_{br_seq:04d}",
                                            net_id=tr.net_id,
                                            source_refdes=r_sl,
                                            source_physical_pin=p_sl,
                                            target_pad=p1_l,
                                            target_refdes_pin=None,
                                            path_points=[p0_l, p1_l],
                                            lead_diameter_mm=0.6,
                                            bend_length_grids=d1_l,
                                        )
                                    )
                                    br_seq += 1
                                    bent_bridges.append(
                                        BentLeadBridge(
                                            bridge_id=f"br_{br_seq:04d}",
                                            net_id=tr.net_id,
                                            source_refdes=r_el,
                                            source_physical_pin=p_el,
                                            target_pad=p1_l,
                                            target_refdes_pin=None,
                                            path_points=[p2_l, p1_l],
                                            lead_diameter_mm=0.6,
                                            bend_length_grids=d2_l,
                                        )
                                    )
                                    continue
                br = _try_convert_endpoint(tr.start_pad, tr.end_pad, list(tr.path_points), tr.net_id)
                if br is None:
                    br = _try_convert_endpoint(
                        tr.end_pad, tr.start_pad, list(reversed(tr.path_points)), tr.net_id
                    )
                if br is not None:
                    br_seq += 1
                    bent_bridges.append(br)
                    continue
            if len(tr.path_points) >= 2:
                pts_rem = list(tr.path_points)
                split_s = _try_split_leg(pts_rem[0], pts_rem[1], tr.net_id)
                if split_s is not None:
                    br_obj, b_pt = split_s
                    br_seq += 1
                    bent_bridges.append(br_obj)
                    pts_rem = [b_pt, *pts_rem[2:]] if b_pt == pts_rem[1] else [b_pt, *pts_rem[1:]]
                if len(pts_rem) >= 3 or (
                    len(pts_rem) == 2 and gk.manhattan_distance(pts_rem[0], pts_rem[1]) >= 2
                ):
                    split_e = _try_split_leg(pts_rem[-1], pts_rem[-2], tr.net_id)
                    if split_e is not None:
                        br_obj, b_pt = split_e
                        br_seq += 1
                        bent_bridges.append(br_obj)
                        pts_rem = [*pts_rem[:-2], b_pt] if b_pt == pts_rem[-2] else [*pts_rem[:-1], b_pt]
                if len(pts_rem) == 2 and (pts_rem[0].x == pts_rem[1].x or pts_rem[0].y == pts_rem[1].y):
                    br = _try_convert_endpoint(pts_rem[0], pts_rem[1], pts_rem, tr.net_id)
                    if br is None:
                        br = _try_convert_endpoint(pts_rem[1], pts_rem[0], list(reversed(pts_rem)), tr.net_id)
                    if br is not None:
                        br_seq += 1
                        bent_bridges.append(br)
                        continue
                if len(pts_rem) >= 2:
                    kept_bare.append(
                        tr.model_copy(
                            update={"start_pad": pts_rem[0], "end_pad": pts_rem[-1], "path_points": pts_rem}
                        )
                    )
                continue
            kept_bare.append(tr)
        bare_traces = kept_bare

    test_point_pads: list[TestPointPad] = []
    gnd_pads = [
        GridPoint(x=xy[0], y=xy[1])
        for nid, pts in net_terminals.items()
        if "GND" in nid.upper()
        for xy in pts
    ]
    for tp in project.constraints.test_points:
        pts = net_terminals.get(tp.net_id, [])
        if not pts:
            continue
        pad = GridPoint(x=pts[0][0], y=pts[0][1])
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
    projected = project_board_state(
        board, netlist, project.parts, project.footprints, placements, routing
    )
    routing.physical_segments = projected.segments
    routing.solder_joints = sorted(
        projected.board_grid_state.solder_joint_occupancy.values(),
        key=lambda sj: (sj.coord.x, sj.coord.y),
    )
    return routing
