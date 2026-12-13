"""Unique coordinate, rotation, book-page mirror, and 2D geometry kernel for PerfPilot.

All grid <-> mm conversions, clockwise rotations (0/90/180/270 deg),
front <-> back book-page mirroring, and 2D bounding/distance checks MUST
go through this module.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Literal

from perfpilot.models.board import BoardSpec
from perfpilot.models.common import GridPoint, LocalSide, PointMM, RectMM, RotationDeg
from perfpilot.models.parts import MountingVariant

_SIDE_CYCLE: tuple[LocalSide, ...] = ("north", "east", "south", "west")


def is_in_bounds(coord: GridPoint, board: BoardSpec) -> bool:
    """Return True if coord is inside [0, cols) x [0, rows)."""
    return 0 <= coord.x < board.cols and 0 <= coord.y < board.rows


def grid_to_mm(coord: GridPoint, board: BoardSpec) -> PointMM:
    """Convert front-up grid coordinate (x, y) to millimeter position from top-left board corner."""
    x_mm = board.edge_margin_mm.left + coord.x * board.pitch_mm
    y_mm = board.edge_margin_mm.top + coord.y * board.pitch_mm
    return PointMM(x_mm=x_mm, y_mm=y_mm)


def mm_to_grid_float(point: PointMM, board: BoardSpec) -> tuple[float, float]:
    """Convert millimeter position to continuous (fractional) grid coordinates."""
    gx = (point.x_mm - board.edge_margin_mm.left) / board.pitch_mm
    gy = (point.y_mm - board.edge_margin_mm.top) / board.pitch_mm
    return gx, gy


def mm_to_grid(
    point: PointMM,
    board: BoardSpec,
    snap: bool = True,
    tolerance_mm: float | None = None,
) -> GridPoint:
    """Convert millimeter position to integer GridPoint.

    If snap is False or tolerance_mm is provided, verifies that the Euclidean
    distance from the nearest hole center does not exceed tolerance_mm
    (defaults to board.manufacturing_tolerance_mm when snap=False).
    """
    gx, gy = mm_to_grid_float(point, board)
    ix = int(round(gx))
    iy = int(round(gy))
    snapped = GridPoint(x=ix, y=iy)

    tol = tolerance_mm if tolerance_mm is not None else (None if snap else board.manufacturing_tolerance_mm)
    if tol is not None:
        center = grid_to_mm(snapped, board)
        dist = euclidean_distance_mm(point, center)
        if dist > tol + 1e-9:
            raise ValueError(
                f"Point {point} is {dist:.4f}mm away from nearest grid {snapped}, exceeding tolerance {tol:.4f}mm"
            )
    return snapped


def rotate_grid_offset(dx: int, dy: int, rotation: RotationDeg) -> tuple[int, int]:
    """Rotate integer grid offset (dx, dy) clockwise in (+x right, +y down) coordinates."""
    if rotation == 0:
        return dx, dy
    if rotation == 90:
        return -dy, dx
    if rotation == 180:
        return -dx, -dy
    if rotation == 270:
        return dy, -dx
    raise ValueError(f"Unsupported rotation: {rotation!r}")


def rotate_mm_offset(x_mm: float, y_mm: float, rotation: RotationDeg) -> tuple[float, float]:
    """Rotate millimeter offset (x_mm, y_mm) clockwise in (+x right, +y down) coordinates."""
    if rotation == 0:
        return x_mm, y_mm
    if rotation == 90:
        return -y_mm, x_mm
    if rotation == 180:
        return -x_mm, -y_mm
    if rotation == 270:
        return y_mm, -x_mm
    raise ValueError(f"Unsupported rotation: {rotation!r}")


def place_local_pin_to_grid(
    origin: GridPoint,
    dx: int,
    dy: int,
    rotation: RotationDeg,
) -> GridPoint:
    """Transform a local pin offset (dx, dy) to board GridPoint given origin and CW rotation."""
    rx, ry = rotate_grid_offset(dx, dy, rotation)
    return GridPoint(x=origin.x + rx, y=origin.y + ry)


def transform_local_rect_to_board_mm(
    local_rect: RectMM,
    origin: GridPoint,
    rotation: RotationDeg,
    board: BoardSpec,
) -> RectMM:
    """Rotate a local RectMM (relative to component origin) CW and translate to board mm."""
    origin_mm = grid_to_mm(origin, board)
    corners = [
        (local_rect.x_min, local_rect.y_min),
        (local_rect.x_min, local_rect.y_max),
        (local_rect.x_max, local_rect.y_min),
        (local_rect.x_max, local_rect.y_max),
    ]
    rotated_corners = [rotate_mm_offset(cx, cy, rotation) for cx, cy in corners]
    xs = [origin_mm.x_mm + rx for rx, _ in rotated_corners]
    ys = [origin_mm.y_mm + ry for _, ry in rotated_corners]
    return RectMM(x_min=min(xs), y_min=min(ys), x_max=max(xs), y_max=max(ys))


def rotate_side(side: LocalSide | None, rotation: RotationDeg) -> LocalSide | None:
    """Rotate a LocalSide clockwise by 0/90/180/270 degrees."""
    if side is None or side == "top":
        return side
    idx = _SIDE_CYCLE.index(side)
    steps = rotation // 90
    return _SIDE_CYCLE[(idx + steps) % 4]


def side_to_board_edge(side: LocalSide | None) -> Literal["top", "bottom", "left", "right"] | None:
    """Convert a rotated LocalSide to a board edge name."""
    if side is None or side == "top":
        return None
    mapping: dict[LocalSide, Literal["top", "bottom", "left", "right"]] = {
        "north": "top",
        "south": "bottom",
        "west": "left",
        "east": "right",
    }
    return mapping[side]


def front_to_back_grid(coord: GridPoint, cols: int) -> GridPoint:
    """Book-page horizontal flip from front-up grid to back-view grid: x_back = cols - 1 - x_front."""
    if cols <= 0:
        raise ValueError(f"cols must be > 0, got {cols}")
    return GridPoint(x=cols - 1 - coord.x, y=coord.y)


def back_to_front_grid(coord: GridPoint, cols: int) -> GridPoint:
    """Book-page horizontal flip from back-view grid to front-up grid (exact involution)."""
    return front_to_back_grid(coord, cols)


def front_to_back_mm(point: PointMM, board: BoardSpec) -> PointMM:
    """Book-page horizontal flip of millimeter coordinate across vertical board centerline."""
    return PointMM(x_mm=board.board_size_mm.width_mm - point.x_mm, y_mm=point.y_mm)


def back_to_front_mm(point: PointMM, board: BoardSpec) -> PointMM:
    """Book-page horizontal flip from back-view mm to front-up mm (exact involution)."""
    return front_to_back_mm(point, board)


def front_to_back_rect_mm(rect: RectMM, board: BoardSpec) -> RectMM:
    """Book-page horizontal flip of a millimeter bounding box."""
    w = board.board_size_mm.width_mm
    return RectMM(x_min=w - rect.x_max, y_min=rect.y_min, x_max=w - rect.x_min, y_max=rect.y_max)


def back_to_front_rect_mm(rect: RectMM, board: BoardSpec) -> RectMM:
    """Book-page horizontal flip from back-view RectMM to front-up RectMM (exact involution)."""
    return front_to_back_rect_mm(rect, board)


def back_grid_to_back_mm(back_coord: GridPoint, board: BoardSpec) -> PointMM:
    """Convert a back-view grid coordinate to back-view millimeter coordinate."""
    front_coord = back_to_front_grid(back_coord, board.cols)
    front_mm = grid_to_mm(front_coord, board)
    return front_to_back_mm(front_mm, board)


def mirror_side_horizontal(side: LocalSide | None) -> LocalSide | None:
    """Mirror a LocalSide across the vertical axis (book-page flip): east <-> west."""
    if side == "east":
        return "west"
    if side == "west":
        return "east"
    return side


def rects_overlap(a: RectMM, b: RectMM, eps: float = 1e-9) -> bool:
    """Return True if two axis-aligned RectMM boxes have positive-area overlap (within eps)."""
    if a.x_max <= b.x_min + eps or b.x_max <= a.x_min + eps:
        return False
    if a.y_max <= b.y_min + eps or b.y_max <= a.y_min + eps:
        return False
    return True


def rect_sets_overlap(rects_a: Sequence[RectMM], rects_b: Sequence[RectMM], eps: float = 1e-9) -> bool:
    """Union-of-rectangles overlap check (4.11 #3): True if any rect in A overlaps any rect in B."""
    for ra in rects_a:
        for rb in rects_b:
            if rects_overlap(ra, rb, eps=eps):
                return True
    return False


def manhattan_distance(a: GridPoint, b: GridPoint) -> int:
    """Manhattan distance in grid units."""
    return abs(a.x - b.x) + abs(a.y - b.y)


def euclidean_distance_mm(a: PointMM, b: PointMM) -> float:
    """Euclidean distance in millimeters."""
    return math.hypot(a.x_mm - b.x_mm, a.y_mm - b.y_mm)


def point_to_segment_distance_mm(p: PointMM, a: PointMM, b: PointMM) -> float:
    """Minimum Euclidean distance in mm from point p to closed line segment [a, b]."""
    vx = b.x_mm - a.x_mm
    vy = b.y_mm - a.y_mm
    len_sq = vx * vx + vy * vy
    if len_sq <= 1e-18:
        return euclidean_distance_mm(p, a)
    t = ((p.x_mm - a.x_mm) * vx + (p.y_mm - a.y_mm) * vy) / len_sq
    t = max(0.0, min(1.0, t))
    proj = PointMM(x_mm=a.x_mm + t * vx, y_mm=a.y_mm + t * vy)
    return euclidean_distance_mm(p, proj)


def _orient2d(ax: float, ay: float, bx: float, by: float, cx: float, cy: float) -> float:
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def _on_segment(ax: float, ay: float, bx: float, by: float, px: float, py: float, eps: float = 1e-12) -> bool:
    return (
        min(ax, bx) - eps <= px <= max(ax, bx) + eps
        and min(ay, by) - eps <= py <= max(ay, by) + eps
    )


def _segments_intersect(a1: PointMM, a2: PointMM, b1: PointMM, b2: PointMM, eps: float = 1e-12) -> bool:
    d1 = _orient2d(b1.x_mm, b1.y_mm, b2.x_mm, b2.y_mm, a1.x_mm, a1.y_mm)
    d2 = _orient2d(b1.x_mm, b1.y_mm, b2.x_mm, b2.y_mm, a2.x_mm, a2.y_mm)
    d3 = _orient2d(a1.x_mm, a1.y_mm, a2.x_mm, a2.y_mm, b1.x_mm, b1.y_mm)
    d4 = _orient2d(a1.x_mm, a1.y_mm, a2.x_mm, a2.y_mm, b2.x_mm, b2.y_mm)

    if ((d1 > eps and d2 < -eps) or (d1 < -eps and d2 > eps)) and (
        (d3 > eps and d4 < -eps) or (d3 < -eps and d4 > eps)
    ):
        return True
    if abs(d1) <= eps and _on_segment(b1.x_mm, b1.y_mm, b2.x_mm, b2.y_mm, a1.x_mm, a1.y_mm, eps):
        return True
    if abs(d2) <= eps and _on_segment(b1.x_mm, b1.y_mm, b2.x_mm, b2.y_mm, a2.x_mm, a2.y_mm, eps):
        return True
    if abs(d3) <= eps and _on_segment(a1.x_mm, a1.y_mm, a2.x_mm, a2.y_mm, b1.x_mm, b1.y_mm, eps):
        return True
    if abs(d4) <= eps and _on_segment(a1.x_mm, a1.y_mm, a2.x_mm, a2.y_mm, b2.x_mm, b2.y_mm, eps):
        return True
    return False


def segment_to_segment_distance_mm(
    a1: PointMM,
    a2: PointMM,
    b1: PointMM,
    b2: PointMM,
) -> float:
    """Minimum Euclidean distance in mm between closed segments [a1, a2] and [b1, b2]."""
    if _segments_intersect(a1, a2, b1, b2):
        return 0.0
    return min(
        point_to_segment_distance_mm(a1, b1, b2),
        point_to_segment_distance_mm(a2, b1, b2),
        point_to_segment_distance_mm(b1, a1, a2),
        point_to_segment_distance_mm(b2, a1, a2),
    )


def compute_placement_geometry(
    variant: MountingVariant,
    origin: GridPoint,
    rotation: RotationDeg,
    board: BoardSpec,
    logical_pins: Sequence[str] | None = None,
    pin_swap_map: Mapping[str, str] | None = None,
) -> tuple[dict[str, GridPoint], list[RectMM], RectMM]:
    """Compute pin_grid_map, occupied_body_rects_mm, and occupied_courtyard_mm for a placement."""
    phys_by_id = {p.physical_pin: p for p in variant.pins}
    swap = pin_swap_map or {}
    pin_keys = list(logical_pins) if logical_pins is not None else [p.physical_pin for p in variant.pins]

    pin_grid_map: dict[str, GridPoint] = {}
    for lpin in pin_keys:
        ppin = swap.get(lpin, lpin)
        if ppin not in phys_by_id:
            raise ValueError(f"Physical pin {ppin!r} (for logical pin {lpin!r}) not found in variant {variant.variant_id!r}")
        spec = phys_by_id[ppin]
        pin_grid_map[lpin] = place_local_pin_to_grid(origin, spec.dx, spec.dy, rotation)

    occupied_body_rects_mm = [
        transform_local_rect_to_board_mm(r, origin, rotation, board) for r in variant.body_rects_mm
    ]
    occupied_courtyard_mm = transform_local_rect_to_board_mm(variant.courtyard_mm, origin, rotation, board)
    return pin_grid_map, occupied_body_rects_mm, occupied_courtyard_mm
