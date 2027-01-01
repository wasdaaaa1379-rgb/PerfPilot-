"""Unique coordinate, rotation, book-page mirror, and 2D geometry kernel for PerfPilot.

All grid <-> mm conversions, clockwise rotations (0/90/180/270 deg),
front <-> back book-page mirroring, and 2D bounding/distance checks MUST
go through this module.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Literal

import numpy as np

from perfpilot.models.board import BoardSpec
from perfpilot.models.common import GridPoint, GridRect, LocalSide, PointMM, RectMM, RotationDeg
from perfpilot.models.parts import ApproachConeSide, MountingVariant

_SIDE_CYCLE: tuple[LocalSide, ...] = ("north", "east", "south", "west")


def _index_to_alpha(idx: int) -> str:
    """Convert 0-based index to bijective spreadsheet-style uppercase letters (0->A, 25->Z, 26->AA)."""
    if idx < 0:
        return f"?{idx}"
    chars: list[str] = []
    n = idx
    while True:
        chars.append(chr(ord("A") + (n % 26)))
        n = n // 26 - 1
        if n < 0:
            break
    return "".join(reversed(chars))


def format_col_label(col_idx: int, style: str = "1-N") -> str:
    """Format a 0-based front column index according to BoardSpec.coordinate_labels.col_style."""
    if style == "A-Z":
        return _index_to_alpha(col_idx)
    return str(col_idx + 1)


def format_row_label(row_idx: int, style: str = "A-Z") -> str:
    """Format a 0-based row index according to BoardSpec.coordinate_labels.row_style."""
    if style == "A-Z":
        return _index_to_alpha(row_idx)
    return str(row_idx + 1)


def format_grid_label(coord: GridPoint, board: BoardSpec) -> str:
    """Return the unified printed board hole label shared by front SVG, mirrored back SVG, and guides.

    Because the back-mirror SVG mirrors column positions while keeping each physical hole's printed
    row/column header unchanged, the same physical hole reads identically on both front and back views
    (e.g., row G + col 2 -> ``G2``).
    """
    col_style = board.coordinate_labels.col_style
    row_style = board.coordinate_labels.row_style
    col_lbl = format_col_label(coord.x, col_style)
    row_lbl = format_row_label(coord.y, row_style)
    if row_style == "A-Z" and col_style == "1-N":
        return f"{row_lbl}{col_lbl}"
    if col_style == "A-Z" and row_style == "1-N":
        return f"{col_lbl}{row_lbl}"
    return f"R{row_lbl}-C{col_lbl}"


def is_in_bounds(coord: GridPoint, board: BoardSpec) -> bool:
    """Return True if coord is inside [0, cols) x [0, rows)."""
    return 0 <= coord.x < board.cols and 0 <= coord.y < board.rows


def in_grid_rect(pt: GridPoint, rect: GridRect) -> bool:
    """Return True if GridPoint pt lies inside closed GridRect."""
    return rect.x_min <= pt.x <= rect.x_max and rect.y_min <= pt.y <= rect.y_max


def expand_ortho_grid_path(waypoints: Sequence[GridPoint]) -> list[GridPoint]:
    """Expand orthogonal polyline waypoints into consecutive unit-step GridPoints.

    For non-orthogonal (diagonal) steps, appends the endpoint directly without looping.
    """
    if not waypoints:
        return []
    pts: list[GridPoint] = [waypoints[0]]
    for i in range(len(waypoints) - 1):
        a, b = waypoints[i], waypoints[i + 1]
        if a == b:
            continue
        if a.x != b.x and a.y != b.y:
            pts.append(b)
            continue
        dx = 0 if b.x == a.x else (1 if b.x > a.x else -1)
        dy = 0 if b.y == a.y else (1 if b.y > a.y else -1)
        cx, cy = a.x, a.y
        while (cx, cy) != (b.x, b.y):
            cx += dx
            cy += dy
            pts.append(GridPoint(x=cx, y=cy))
    return pts


def grid_axes_mm(board: BoardSpec) -> tuple[np.ndarray, np.ndarray]:
    """Return 1D float64 NumPy arrays of board hole center coordinates (x_mm, y_mm)."""
    x_coords = board.edge_margin_mm.left + np.arange(board.cols, dtype=np.float64) * board.pitch_mm
    y_coords = board.edge_margin_mm.top + np.arange(board.rows, dtype=np.float64) * board.pitch_mm
    return x_coords, y_coords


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


def rotate_local_rect_tuple(local_rect: RectMM, rotation: RotationDeg) -> tuple[float, float, float, float]:
    """Rotate a local RectMM CW around (0, 0) and return (x_min, y_min, x_max, y_max)."""
    corners = (
        (local_rect.x_min, local_rect.y_min),
        (local_rect.x_min, local_rect.y_max),
        (local_rect.x_max, local_rect.y_min),
        (local_rect.x_max, local_rect.y_max),
    )
    rc = [rotate_mm_offset(cx, cy, rotation) for cx, cy in corners]
    xs = [p[0] for p in rc]
    ys = [p[1] for p in rc]
    return (min(xs), min(ys), max(xs), max(ys))


def translate_rect_tuple(
    rect_tuple: tuple[float, float, float, float],
    ox_mm: float,
    oy_mm: float,
) -> tuple[float, float, float, float]:
    """Translate a (x_min, y_min, x_max, y_max) tuple by (ox_mm, oy_mm)."""
    return (rect_tuple[0] + ox_mm, rect_tuple[1] + oy_mm, rect_tuple[2] + ox_mm, rect_tuple[3] + oy_mm)


def translate_rect_tuples(
    local_rects: Sequence[tuple[float, float, float, float]],
    ox_mm: float,
    oy_mm: float,
) -> list[tuple[float, float, float, float]]:
    """Translate a sequence of local rect tuples by (ox_mm, oy_mm)."""
    return [(x0 + ox_mm, y0 + oy_mm, x1 + ox_mm, y1 + oy_mm) for x0, y0, x1, y1 in local_rects]


def rect_tuples_within_board(
    rect_tuples: Sequence[tuple[float, float, float, float]],
    board: BoardSpec,
    overhang_edge: Literal["top", "bottom", "left", "right"] | None = None,
) -> bool:
    """Return True if all rect tuples lie within board_size_mm (exempting overhang_edge)."""
    tol = board.manufacturing_tolerance_mm + 1e-6
    w = board.board_size_mm.width_mm
    h = board.board_size_mm.height_mm
    for xmin, ymin, xmax, ymax in rect_tuples:
        if xmin < -tol and overhang_edge != "left":
            return False
        if xmax > w + tol and overhang_edge != "right":
            return False
        if ymin < -tol and overhang_edge != "top":
            return False
        if ymax > h + tol and overhang_edge != "bottom":
            return False
    return True


def rect_tuples_to_array(rect_tuples: Sequence[tuple[float, float, float, float]]) -> np.ndarray:
    """Convert rect tuples to an (N, 4) float64 NumPy array."""
    if not rect_tuples:
        return np.empty((0, 4), dtype=np.float64)
    return np.asarray(rect_tuples, dtype=np.float64)


def any_rect_overlaps_array(
    cand_rects: Sequence[tuple[float, float, float, float]],
    existing_rects_arr: np.ndarray,
    eps: float = 1e-9,
) -> bool:
    """Vectorized NumPy AABB overlap check against an (N, 4) array of existing rects."""
    if not cand_rects or existing_rects_arr.shape[0] == 0:
        return False
    x0 = existing_rects_arr[:, 0]
    y0 = existing_rects_arr[:, 1]
    x1 = existing_rects_arr[:, 2]
    y1 = existing_rects_arr[:, 3]
    for ax0, ay0, ax1, ay1 in cand_rects:
        mask = (ax1 > x0 + eps) & (x1 > ax0 + eps) & (ay1 > y0 + eps) & (y1 > ay0 + eps)
        if bool(np.any(mask)):
            return True
    return False


def count_rect_overlaps_array(
    cand_rect: tuple[float, float, float, float],
    existing_rects_arr: np.ndarray,
    eps: float = 1e-9,
) -> int:
    """Vectorized NumPy count of existing rects overlapping cand_rect."""
    if existing_rects_arr.shape[0] == 0:
        return 0
    ax0, ay0, ax1, ay1 = cand_rect
    mask = (
        (ax1 > existing_rects_arr[:, 0] + eps)
        & (existing_rects_arr[:, 2] > ax0 + eps)
        & (ay1 > existing_rects_arr[:, 1] + eps)
        & (existing_rects_arr[:, 3] > ay0 + eps)
    )
    return int(np.count_nonzero(mask))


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


def point_to_rect_distance_mm(p: PointMM, rect: RectMM) -> float:
    """Minimum Euclidean distance in mm from point p to closed axis-aligned RectMM."""
    dx = max(rect.x_min - p.x_mm, 0.0, p.x_mm - rect.x_max)
    dy = max(rect.y_min - p.y_mm, 0.0, p.y_mm - rect.y_max)
    return math.hypot(dx, dy)


def segment_intersects_rect_mm(a: PointMM, b: PointMM, rect: RectMM, eps: float = 1e-6) -> bool:
    """Return True if closed segment [a, b] intersects or lies inside axis-aligned RectMM."""
    for p in (a, b):
        if rect.x_min - eps <= p.x_mm <= rect.x_max + eps and rect.y_min - eps <= p.y_mm <= rect.y_max + eps:
            return True
    corners = (
        PointMM(x_mm=rect.x_min, y_mm=rect.y_min),
        PointMM(x_mm=rect.x_max, y_mm=rect.y_min),
        PointMM(x_mm=rect.x_max, y_mm=rect.y_max),
        PointMM(x_mm=rect.x_min, y_mm=rect.y_max),
    )
    for i in range(4):
        if segment_to_segment_distance_mm(a, b, corners[i], corners[(i + 1) % 4]) <= eps:
            return True
    return False


def segment_intersection_point_mm(
    a1: PointMM,
    a2: PointMM,
    b1: PointMM,
    b2: PointMM,
    eps: float = 1e-9,
) -> PointMM | None:
    """Return the intersection PointMM (or collinear overlap midpoint) of [a1, a2] and [b1, b2], or None."""
    if segment_to_segment_distance_mm(a1, a2, b1, b2) > eps:
        return None
    dx_a = a2.x_mm - a1.x_mm
    dy_a = a2.y_mm - a1.y_mm
    dx_b = b2.x_mm - b1.x_mm
    dy_b = b2.y_mm - b1.y_mm
    denom = dx_a * dy_b - dy_a * dx_b
    if abs(denom) > eps:
        t = ((b1.x_mm - a1.x_mm) * dy_b - (b1.y_mm - a1.y_mm) * dx_b) / denom
        return PointMM(x_mm=a1.x_mm + t * dx_a, y_mm=a1.y_mm + t * dy_a)
    return PointMM(
        x_mm=(max(min(a1.x_mm, a2.x_mm), min(b1.x_mm, b2.x_mm)) + min(max(a1.x_mm, a2.x_mm), max(b1.x_mm, b2.x_mm)))
        / 2.0,
        y_mm=(max(min(a1.y_mm, a2.y_mm), min(b1.y_mm, b2.y_mm)) + min(max(a1.y_mm, a2.y_mm), max(b1.y_mm, b2.y_mm)))
        / 2.0,
    )


def rotate_approach_cone_side(side: ApproachConeSide, rotation: RotationDeg) -> ApproachConeSide:
    """Rotate a SolderAccessZone approach_cone_side clockwise by 0/90/180/270 degrees."""
    if side == "any":
        return "any"
    rotated = rotate_side(side, rotation)
    assert rotated is not None and rotated != "top"
    return rotated


def solder_access_zone_rect_mm(
    pad_mm: PointMM,
    rotated_side: ApproachConeSide,
    min_clear_radius_mm: float,
) -> RectMM:
    """Return the 2D clearance bounding box for a SolderAccessZone centered at pad_mm."""
    r = min_clear_radius_mm
    px, py = pad_mm.x_mm, pad_mm.y_mm
    if rotated_side == "north":
        return RectMM(x_min=px - r, y_min=py - r, x_max=px + r, y_max=py)
    if rotated_side == "south":
        return RectMM(x_min=px - r, y_min=py, x_max=px + r, y_max=py + r)
    if rotated_side == "west":
        return RectMM(x_min=px - r, y_min=py - r, x_max=px, y_max=py + r)
    if rotated_side == "east":
        return RectMM(x_min=px, y_min=py - r, x_max=px + r, y_max=py + r)
    return RectMM(x_min=px - r, y_min=py - r, x_max=px + r, y_max=py + r)


def solder_access_zone_blocked_by_rect_mm(
    pad_mm: PointMM,
    rotated_side: ApproachConeSide,
    min_clear_radius_mm: float,
    rect: RectMM,
    eps: float = 1e-6,
) -> bool:
    """Return True if rect encroaches on the soldering iron approach zone."""
    if rotated_side == "any":
        return point_to_rect_distance_mm(pad_mm, rect) < min_clear_radius_mm - eps
    zone_rect = solder_access_zone_rect_mm(pad_mm, rotated_side, min_clear_radius_mm)
    return rects_overlap(zone_rect, rect, eps=eps)


def solder_access_zone_blocked_by_segment_mm(
    pad_mm: PointMM,
    rotated_side: ApproachConeSide,
    min_clear_radius_mm: float,
    seg_a: PointMM,
    seg_b: PointMM,
    eps: float = 1e-6,
) -> bool:
    """Return True if a wire segment encroaches on the soldering iron approach zone."""
    if rotated_side == "any":
        return point_to_segment_distance_mm(pad_mm, seg_a, seg_b) < min_clear_radius_mm - eps
    zone_rect = solder_access_zone_rect_mm(pad_mm, rotated_side, min_clear_radius_mm)
    return segment_intersects_rect_mm(seg_a, seg_b, zone_rect, eps=eps)


def find_insulated_wire_stacks(
    wires: Sequence[tuple[Sequence[GridPoint], str, float]],
    board: BoardSpec,
    eps: float = 1e-6,
) -> list[tuple[GridPoint, list[int], float]]:
    """Detect all wire stacking/crossing cliques by scanning discrete grid segments and 2D intersections.

    Each input entry is ``(waypoints, net_id, height_mm)``. Returns a deduplicated list of
    ``(approx_grid_coord, sorted_wire_indices, total_stack_height_mm)`` for every location where
    2 or more wires overlap (excluding same-net wires meeting solely at a shared terminal endpoint).
    """
    if len(wires) < 2:
        return []

    wire_pts_mm: list[list[PointMM]] = []
    wire_subs: list[list[tuple[PointMM, PointMM, tuple[float, float, float, float]]]] = []
    wire_bboxes: list[tuple[float, float, float, float]] = []
    sample_points: dict[tuple[int, int], PointMM] = {}

    def _add_sample(pt: PointMM) -> None:
        key = (round(pt.x_mm * 10000), round(pt.y_mm * 10000))
        if key not in sample_points:
            sample_points[key] = pt

    for wps, _, _ in wires:
        if len(wps) < 2:
            wire_pts_mm.append([])
            wire_subs.append([])
            wire_bboxes.append((0.0, 0.0, -1.0, -1.0))
            continue
        pts_mm = [grid_to_mm(wp, board) for wp in wps]
        wire_pts_mm.append(pts_mm)
        subs: list[tuple[PointMM, PointMM, tuple[float, float, float, float]]] = []
        for idx in range(len(wps) - 1):
            a_gp, b_gp = wps[idx], wps[idx + 1]
            a_mm, b_mm = pts_mm[idx], pts_mm[idx + 1]
            subs.append(
                (
                    a_mm,
                    b_mm,
                    (
                        min(a_mm.x_mm, b_mm.x_mm),
                        min(a_mm.y_mm, b_mm.y_mm),
                        max(a_mm.x_mm, b_mm.x_mm),
                        max(a_mm.y_mm, b_mm.y_mm),
                    ),
                )
            )
            if a_gp.x == b_gp.x or a_gp.y == b_gp.y:
                expanded = expand_ortho_grid_path([a_gp, b_gp])
                exp_mm = [grid_to_mm(gp, board) for gp in expanded]
                for p in exp_mm:
                    _add_sample(p)
                for r in range(len(exp_mm) - 1):
                    _add_sample(
                        PointMM(
                            x_mm=(exp_mm[r].x_mm + exp_mm[r + 1].x_mm) / 2.0,
                            y_mm=(exp_mm[r].y_mm + exp_mm[r + 1].y_mm) / 2.0,
                        )
                    )
            else:
                _add_sample(a_mm)
                _add_sample(b_mm)
                _add_sample(PointMM(x_mm=(a_mm.x_mm + b_mm.x_mm) / 2.0, y_mm=(a_mm.y_mm + b_mm.y_mm) / 2.0))

        wire_subs.append(subs)
        xs = [p.x_mm for p in pts_mm]
        ys = [p.y_mm for p in pts_mm]
        wire_bboxes.append((min(xs), min(ys), max(xs), max(ys)))

    # Pairwise 2D intersections & collinear interval midpoints (handles crossing & diagonal overlaps)
    for i in range(len(wires)):
        bi = wire_bboxes[i]
        if bi[2] < bi[0]:
            continue
        for j in range(i + 1, len(wires)):
            bj = wire_bboxes[j]
            if bj[2] < bj[0]:
                continue
            if bi[2] < bj[0] - eps or bj[2] < bi[0] - eps or bi[3] < bj[1] - eps or bj[3] < bi[1] - eps:
                continue
            for a1, a2, ba in wire_subs[i]:
                for b1, b2, bb in wire_subs[j]:
                    if ba[2] < bb[0] - eps or bb[2] < ba[0] - eps or ba[3] < bb[1] - eps or bb[3] < ba[1] - eps:
                        continue
                    ix = segment_intersection_point_mm(a1, a2, b1, b2, eps=eps)
                    if ix is not None:
                        _add_sample(ix)
                        # If collinear overlap, also sample elementary intervals among all collinear sub-segments
                        dx_a, dy_a = a2.x_mm - a1.x_mm, a2.y_mm - a1.y_mm
                        dx_b, dy_b = b2.x_mm - b1.x_mm, b2.y_mm - b1.y_mm
                        if abs(dx_a * dy_b - dy_a * dx_b) <= 1e-6:
                            seg_len = math.hypot(dx_a, dy_a)
                            if seg_len > 1e-9:
                                ux, uy = dx_a / seg_len, dy_a / seg_len
                                ts = sorted(
                                    {
                                        round((p.x_mm - a1.x_mm) * ux + (p.y_mm - a1.y_mm) * uy, 6)
                                        for k in range(len(wires))
                                        for s1, s2, _ in wire_subs[k]
                                        if point_to_segment_distance_mm(s1, a1, a2) <= eps
                                        or point_to_segment_distance_mm(s2, a1, a2) <= eps
                                        or point_to_segment_distance_mm(a1, s1, s2) <= eps
                                        for p in (s1, s2)
                                    }
                                )
                                for r in range(len(ts) - 1):
                                    tm = (ts[r] + ts[r + 1]) / 2.0
                                    _add_sample(PointMM(x_mm=a1.x_mm + tm * ux, y_mm=a1.y_mm + tm * uy))

    stacks_by_clique: dict[frozenset[int], tuple[GridPoint, list[int], float]] = {}
    for p in sample_points.values():
        covering: list[int] = []
        for k, subs in enumerate(wire_subs):
            if not subs:
                continue
            bk = wire_bboxes[k]
            if not (bk[0] - eps <= p.x_mm <= bk[2] + eps and bk[1] - eps <= p.y_mm <= bk[3] + eps):
                continue
            if any(point_to_segment_distance_mm(p, s1, s2) <= eps for s1, s2, _ in subs):
                covering.append(k)

        if len(covering) < 2:
            continue

        # Exempt same-net wires meeting solely at a shared terminal endpoint
        nets = {wires[k][1] for k in covering}
        if len(nets) == 1 and all(
            euclidean_distance_mm(p, wire_pts_mm[k][0]) <= eps
            or euclidean_distance_mm(p, wire_pts_mm[k][-1]) <= eps
            for k in covering
        ):
            continue

        clique_key = frozenset(covering)
        if clique_key not in stacks_by_clique:
            total_h = sum(wires[k][2] for k in covering)
            stacks_by_clique[clique_key] = (mm_to_grid(p, board, snap=True), covering, total_h)

    return list(stacks_by_clique.values())


def check_candidate_wire_stack(
    cand_waypoints: Sequence[GridPoint],
    cand_net_id: str,
    cand_height_mm: float,
    existing_wires: Sequence[tuple[Sequence[GridPoint], str, float]],
    board: BoardSpec,
    max_stack: int,
    max_height_mm: float,
    eps: float = 1e-6,
) -> tuple[bool, int]:
    """Check whether adding a candidate insulated wire stays within stack count and height limits."""
    all_wires = [*existing_wires, (cand_waypoints, cand_net_id, cand_height_mm)]
    cand_idx = len(existing_wires)
    stacks = find_insulated_wire_stacks(all_wires, board, eps=eps)
    cand_stacks = [item for item in stacks if cand_idx in item[1]]
    crossed_other = {k for _, idxs, _ in cand_stacks for k in idxs if k != cand_idx}
    for _, idxs, total_h in cand_stacks:
        if len(idxs) > max_stack or total_h > max_height_mm + eps:
            return False, len(crossed_other)
    return True, len(crossed_other)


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


def build_rect_grid_mask(
    rects_mm: Sequence[RectMM],
    board: BoardSpec,
    eps: float = 1e-6,
) -> np.ndarray:
    """Build a (rows, cols) bool NumPy mask where hole centers intersect any RectMM in rects_mm."""
    mask = np.zeros((board.rows, board.cols), dtype=bool)
    if not rects_mm:
        return mask
    x_mm, y_mm = grid_axes_mm(board)
    for r in rects_mm:
        x_hit = (x_mm >= r.x_min - eps) & (x_mm <= r.x_max + eps)
        if not np.any(x_hit):
            continue
        y_hit = (y_mm >= r.y_min - eps) & (y_mm <= r.y_max + eps)
        if not np.any(y_hit):
            continue
        mask[np.ix_(y_hit, x_hit)] = True
    return mask


def build_ortho_edge_block_masks(
    rects_mm: Sequence[RectMM],
    board: BoardSpec,
    eps: float = 1e-6,
) -> tuple[np.ndarray, np.ndarray]:
    """Build (h_blocked, v_blocked) bool NumPy masks for unit orthogonal segments vs RectMM obstacles.

    - ``h_blocked`` has shape ``(rows, max(0, cols - 1))``: ``h_blocked[y, x]`` is True iff
      the horizontal segment ``(x, y) <-> (x + 1, y)`` intersects any rect in ``rects_mm``.
    - ``v_blocked`` has shape ``(max(0, rows - 1), cols)``: ``v_blocked[y, x]`` is True iff
      the vertical segment ``(x, y) <-> (x, y + 1)`` intersects any rect in ``rects_mm``.
    """
    h_cols = max(0, board.cols - 1)
    v_rows = max(0, board.rows - 1)
    h_blocked = np.zeros((board.rows, h_cols), dtype=bool)
    v_blocked = np.zeros((v_rows, board.cols), dtype=bool)
    if not rects_mm:
        return h_blocked, v_blocked

    x_mm, y_mm = grid_axes_mm(board)
    hx0 = x_mm[:-1]
    hx1 = x_mm[1:]
    vy0 = y_mm[:-1]
    vy1 = y_mm[1:]

    for r in rects_mm:
        if h_cols > 0:
            y_hit = (y_mm >= r.y_min - eps) & (y_mm <= r.y_max + eps)
            x_hit = (hx1 >= r.x_min - eps) & (hx0 <= r.x_max + eps)
            if np.any(y_hit) and np.any(x_hit):
                h_blocked[np.ix_(y_hit, x_hit)] = True
        if v_rows > 0:
            x_hit = (x_mm >= r.x_min - eps) & (x_mm <= r.x_max + eps)
            y_hit = (vy1 >= r.y_min - eps) & (vy0 <= r.y_max + eps)
            if np.any(y_hit) and np.any(x_hit):
                v_blocked[np.ix_(y_hit, x_hit)] = True

    return h_blocked, v_blocked


def build_solder_access_mask(
    zones: Sequence[tuple[GridPoint, ApproachConeSide, float]],
    board: BoardSpec,
    eps: float = 1e-6,
) -> np.ndarray:
    """Build a (rows, cols) bool NumPy mask of grid pads encroaching on any SolderAccessZone."""
    mask = np.zeros((board.rows, board.cols), dtype=bool)
    if not zones:
        return mask
    x_mm, y_mm = grid_axes_mm(board)
    for pad_pt, rot_side, radius_mm in zones:
        pad_mm = grid_to_mm(pad_pt, board)
        if rot_side == "any":
            r_lim = max(0.0, radius_mm - eps)
            dx = x_mm[None, :] - pad_mm.x_mm
            dy = y_mm[:, None] - pad_mm.y_mm
            mask |= (dx * dx + dy * dy) < (r_lim * r_lim)
        else:
            zr = solder_access_zone_rect_mm(pad_mm, rot_side, radius_mm)
            x_hit = (x_mm >= zr.x_min - eps) & (x_mm <= zr.x_max + eps)
            y_hit = (y_mm >= zr.y_min - eps) & (y_mm <= zr.y_max + eps)
            if np.any(x_hit) and np.any(y_hit):
                mask[np.ix_(y_hit, x_hit)] = True
    return mask
