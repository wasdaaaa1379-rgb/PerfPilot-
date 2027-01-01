"""Automated tests for perfpilot.geometry_kernel."""

from __future__ import annotations

import pytest

from perfpilot import geometry_kernel as gk
from perfpilot.models import (
    BoardSizeMM,
    BoardSpec,
    EdgeMarginMM,
    GridPoint,
    MountingVariant,
    PhysicalPinSpec,
    PointMM,
    RectMM,
)


def _make_board(
    cols: int = 10,
    rows: int = 8,
    left: float = 2.0,
    right: float = 2.0,
    top: float = 2.0,
    bottom: float = 2.0,
) -> BoardSpec:
    pitch = 2.54
    w = left + (cols - 1) * pitch + right
    h = top + (rows - 1) * pitch + bottom
    return BoardSpec(
        preset_id="test_board",
        cols=cols,
        rows=rows,
        pitch_mm=pitch,
        board_size_mm=BoardSizeMM(width_mm=w, height_mm=h),
        edge_margin_mm=EdgeMarginMM(top=top, bottom=bottom, left=left, right=right),
    )


def test_grid_to_mm_and_back() -> None:
    board = _make_board(cols=10, rows=8, left=3.0, right=2.0, top=2.5, bottom=1.5)
    p00 = gk.grid_to_mm(GridPoint(x=0, y=0), board)
    assert p00.x_mm == pytest.approx(3.0)
    assert p00.y_mm == pytest.approx(2.5)

    p34 = gk.grid_to_mm(GridPoint(x=3, y=4), board)
    assert p34.x_mm == pytest.approx(3.0 + 3 * 2.54)
    assert p34.y_mm == pytest.approx(2.5 + 4 * 2.54)

    assert gk.mm_to_grid(p34, board) == GridPoint(x=3, y=4)
    assert gk.mm_to_grid(PointMM(x_mm=p34.x_mm + 0.1, y_mm=p34.y_mm - 0.1), board, snap=False) == GridPoint(
        x=3, y=4
    )

    with pytest.raises(ValueError, match="tolerance"):
        gk.mm_to_grid(PointMM(x_mm=p34.x_mm + 0.5, y_mm=p34.y_mm), board, snap=False)


def test_is_in_bounds() -> None:
    board = _make_board(cols=5, rows=4)
    assert gk.is_in_bounds(GridPoint(x=0, y=0), board) is True
    assert gk.is_in_bounds(GridPoint(x=4, y=3), board) is True
    assert gk.is_in_bounds(GridPoint(x=-1, y=0), board) is False
    assert gk.is_in_bounds(GridPoint(x=5, y=0), board) is False
    assert gk.is_in_bounds(GridPoint(x=0, y=4), board) is False


def test_cw_rotations_grid_and_closure() -> None:
    # In (+x right, +y down): (1, 0) rotated CW -> 90:(0,1), 180:(-1,0), 270:(0,-1)
    assert gk.rotate_grid_offset(1, 0, 0) == (1, 0)
    assert gk.rotate_grid_offset(1, 0, 90) == (0, 1)
    assert gk.rotate_grid_offset(1, 0, 180) == (-1, 0)
    assert gk.rotate_grid_offset(1, 0, 270) == (0, -1)

    # DIP-8 pin 8 at (3, 0) relative to pin 1 at (0, 0)
    origin = GridPoint(x=4, y=4)
    assert gk.place_local_pin_to_grid(origin, 3, 0, 90) == GridPoint(x=4, y=7)
    assert gk.place_local_pin_to_grid(origin, 3, 0, 180) == GridPoint(x=1, y=4)
    assert gk.place_local_pin_to_grid(origin, 3, 0, 270) == GridPoint(x=4, y=1)

    # 4x 90 deg closure
    dx, dy = 3, -2
    cur = (dx, dy)
    for _ in range(4):
        cur = gk.rotate_grid_offset(cur[0], cur[1], 90)
    assert cur == (dx, dy)

    # 90 + 270 = identity
    r90 = gk.rotate_grid_offset(dx, dy, 90)
    assert gk.rotate_grid_offset(r90[0], r90[1], 270) == (dx, dy)


def test_rotate_side_and_rect() -> None:
    assert gk.rotate_side("north", 0) == "north"
    assert gk.rotate_side("north", 90) == "east"
    assert gk.rotate_side("north", 180) == "south"
    assert gk.rotate_side("north", 270) == "west"
    assert gk.rotate_side("top", 180) == "top"
    assert gk.rotate_side(None, 90) is None
    assert gk.side_to_board_edge("west") == "left"
    assert gk.side_to_board_edge("top") is None

    board = _make_board(cols=10, rows=10)
    origin = GridPoint(x=5, y=5)
    om = gk.grid_to_mm(origin, board)
    local = RectMM(x_min=-1.0, y_min=-2.0, x_max=5.0, y_max=2.0)

    r0 = gk.transform_local_rect_to_board_mm(local, origin, 0, board)
    assert r0.x_min == pytest.approx(om.x_mm - 1.0)
    assert r0.x_max == pytest.approx(om.x_mm + 5.0)

    # 90 deg CW: x' = -y, y' = x -> x' in [-2, 2], y' in [-1, 5]
    r90 = gk.transform_local_rect_to_board_mm(local, origin, 90, board)
    assert r90.x_min == pytest.approx(om.x_mm - 2.0)
    assert r90.x_max == pytest.approx(om.x_mm + 2.0)
    assert r90.y_min == pytest.approx(om.y_mm - 1.0)
    assert r90.y_max == pytest.approx(om.y_mm + 5.0)


def test_book_page_mirror_involution_and_asymmetric_margins() -> None:
    # Test both symmetric and asymmetric margins
    board = _make_board(cols=10, rows=8, left=1.5, right=3.5, top=2.0, bottom=2.0)
    front_pt = GridPoint(x=2, y=5)
    back_pt = gk.front_to_back_grid(front_pt, board.cols)
    assert back_pt == GridPoint(x=7, y=5)
    assert gk.back_to_front_grid(back_pt, board.cols) == front_pt

    front_mm = gk.grid_to_mm(front_pt, board)
    back_mm = gk.front_to_back_mm(front_mm, board)
    assert gk.back_to_front_mm(back_mm, board).x_mm == pytest.approx(front_mm.x_mm)
    assert gk.back_grid_to_back_mm(back_pt, board).x_mm == pytest.approx(back_mm.x_mm)
    assert gk.back_grid_to_back_mm(back_pt, board).y_mm == pytest.approx(back_mm.y_mm)

    rect = RectMM(x_min=2.0, y_min=3.0, x_max=6.0, y_max=8.0)
    back_rect = gk.front_to_back_rect_mm(rect, board)
    round_rect = gk.back_to_front_rect_mm(back_rect, board)
    assert round_rect.x_min == pytest.approx(rect.x_min)
    assert round_rect.x_max == pytest.approx(rect.x_max)
    assert round_rect.y_min == pytest.approx(rect.y_min)
    assert round_rect.y_max == pytest.approx(rect.y_max)

    assert gk.mirror_side_horizontal("east") == "west"
    assert gk.mirror_side_horizontal("west") == "east"
    assert gk.mirror_side_horizontal("north") == "north"


def test_rect_overlap_and_distances() -> None:
    a1 = RectMM(x_min=0.0, y_min=0.0, x_max=4.0, y_max=4.0)
    a2 = RectMM(x_min=4.0, y_min=4.0, x_max=8.0, y_max=8.0)
    b1 = RectMM(x_min=3.0, y_min=3.0, x_max=5.0, y_max=5.0)
    c1 = RectMM(x_min=10.0, y_min=10.0, x_max=12.0, y_max=12.0)

    # Touching edges only -> no positive-area overlap
    assert gk.rects_overlap(a1, a2) is False
    assert gk.rect_sets_overlap([a1, a2], [b1]) is True
    assert gk.rect_sets_overlap([a1, a2], [c1]) is False

    assert gk.manhattan_distance(GridPoint(x=1, y=2), GridPoint(x=4, y=6)) == 7
    assert gk.euclidean_distance_mm(PointMM(x_mm=0.0, y_mm=0.0), PointMM(x_mm=3.0, y_mm=4.0)) == pytest.approx(5.0)

    # Intersecting segments -> 0.0
    assert (
        gk.segment_to_segment_distance_mm(
            PointMM(x_mm=0.0, y_mm=0.0),
            PointMM(x_mm=4.0, y_mm=4.0),
            PointMM(x_mm=0.0, y_mm=4.0),
            PointMM(x_mm=4.0, y_mm=0.0),
        )
        == pytest.approx(0.0)
    )

    # Parallel segments 2mm apart
    assert (
        gk.segment_to_segment_distance_mm(
            PointMM(x_mm=0.0, y_mm=0.0),
            PointMM(x_mm=5.0, y_mm=0.0),
            PointMM(x_mm=0.0, y_mm=2.0),
            PointMM(x_mm=5.0, y_mm=2.0),
        )
        == pytest.approx(2.0)
    )


def test_compute_placement_geometry() -> None:
    board = _make_board(cols=12, rows=12)
    variant = MountingVariant(
        variant_id="axial_flat_3",
        mounting_style="axial_flat",
        span_grids=3,
        pins=[
            PhysicalPinSpec(physical_pin="1", dx=0, dy=0, lead_diameter_mm=0.6),
            PhysicalPinSpec(physical_pin="2", dx=3, dy=0, lead_diameter_mm=0.6),
        ],
        body_rects_mm=[RectMM(x_min=1.0, y_min=-1.2, x_max=6.62, y_max=1.2)],
        courtyard_mm=RectMM(x_min=-0.8, y_min=-1.6, x_max=8.42, y_max=1.6),
        height_mm=2.5,
    )
    pin_map, body_rects, courtyard = gk.compute_placement_geometry(
        variant=variant,
        origin=GridPoint(x=2, y=3),
        rotation=90,
        board=board,
        logical_pins=["1", "2"],
        pin_swap_map={"1": "2", "2": "1"},
    )
    assert pin_map["1"] == GridPoint(x=2, y=6)
    assert pin_map["2"] == GridPoint(x=2, y=3)
    assert len(body_rects) == 1
    assert courtyard.x_min < courtyard.x_max


def test_unified_kernel_paths_intersections_stacks_and_numpy_batch() -> None:
    board = _make_board(cols=16, rows=26)

    # 1. expand_ortho_grid_path: orthogonal + diagonal safety
    ortho = gk.expand_ortho_grid_path([GridPoint(x=0, y=0), GridPoint(x=3, y=0), GridPoint(x=3, y=2)])
    assert ortho == [
        GridPoint(x=0, y=0),
        GridPoint(x=1, y=0),
        GridPoint(x=2, y=0),
        GridPoint(x=3, y=0),
        GridPoint(x=3, y=1),
        GridPoint(x=3, y=2),
    ]
    diag = gk.expand_ortho_grid_path([GridPoint(x=0, y=0), GridPoint(x=2, y=2)])
    assert diag == [GridPoint(x=0, y=0), GridPoint(x=2, y=2)]

    # 2. segment_intersects_rect_mm & segment_intersection_point_mm
    rect = RectMM(x_min=5.0, y_min=5.0, x_max=10.0, y_max=10.0)
    assert gk.segment_intersects_rect_mm(PointMM(x_mm=0.0, y_mm=7.0), PointMM(x_mm=12.0, y_mm=7.0), rect) is True
    assert gk.segment_intersects_rect_mm(PointMM(x_mm=0.0, y_mm=1.0), PointMM(x_mm=12.0, y_mm=1.0), rect) is False
    ix = gk.segment_intersection_point_mm(
        PointMM(x_mm=0.0, y_mm=0.0),
        PointMM(x_mm=4.0, y_mm=4.0),
        PointMM(x_mm=0.0, y_mm=4.0),
        PointMM(x_mm=4.0, y_mm=0.0),
    )
    assert ix is not None and ix.x_mm == pytest.approx(2.0) and ix.y_mm == pytest.approx(2.0)

    # 3. find_insulated_wire_stacks: 3 collinear staggered wires + same-net shared terminal exemption
    stacks = gk.find_insulated_wire_stacks(
        [
            ([GridPoint(x=0, y=22), GridPoint(x=10, y=22)], "N1", 0.4),
            ([GridPoint(x=0, y=22), GridPoint(x=8, y=22)], "N2", 0.4),
            ([GridPoint(x=2, y=22), GridPoint(x=10, y=22)], "N3", 0.4),
        ],
        board,
    )
    assert any(len(idxs) == 3 and total_h == pytest.approx(1.2) for _, idxs, total_h in stacks)

    same_net_terminal_only = gk.find_insulated_wire_stacks(
        [
            ([GridPoint(x=1, y=1), GridPoint(x=1, y=4)], "VCC", 0.5),
            ([GridPoint(x=1, y=4), GridPoint(x=4, y=4)], "VCC", 0.5),
        ],
        board,
    )
    assert same_net_terminal_only == []

    # 4. NumPy batch rect overlap APIs
    arr = gk.rect_tuples_to_array([(0.0, 0.0, 4.0, 4.0), (10.0, 10.0, 14.0, 14.0)])
    assert gk.any_rect_overlaps_array([(3.0, 3.0, 5.0, 5.0)], arr) is True
    assert gk.any_rect_overlaps_array([(5.0, 5.0, 9.0, 9.0)], arr) is False
    assert gk.count_rect_overlaps_array((2.0, 2.0, 12.0, 12.0), arr) == 2


def test_geometry_kernel_module_boundaries() -> None:
    """Guard against reverse drc.checks imports in router and duplicate geometry helpers in placement."""
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    router_src = (root / "perfpilot" / "solver" / "router.py").read_text(encoding="utf-8")
    assert "drc.checks" not in router_src

    placement_tree = ast.parse((root / "perfpilot" / "solver" / "placement.py").read_text(encoding="utf-8"))
    func_names = {node.name for node in ast.walk(placement_tree) if isinstance(node, ast.FunctionDef)}
    assert "_rotate_rect_tuple" not in func_names
    assert "_tuple_sets_overlap" not in func_names
    assert "_is_body_tuples_within_board" not in func_names


def test_unified_printed_grid_labels_bijective_and_large_boards() -> None:
    """Printed grid labels are bijective across large boards (>=26 rows) and consistent across label styles."""
    from perfpilot.library import get_board_preset

    b57 = get_board_preset("perf_5x7cm")
    assert gk.format_grid_label(GridPoint(x=0, y=0), b57) == "A1"
    assert gk.format_grid_label(GridPoint(x=1, y=6), b57) == "G2"
    assert gk.format_grid_label(GridPoint(x=17, y=23), b57) == "X18"

    # Large board (>26 rows): row 26 must be AA (not A1, which would collide with row A col 11!)
    b915 = get_board_preset("perf_9x15cm")
    assert gk.format_row_label(25, "A-Z") == "Z"
    assert gk.format_row_label(26, "A-Z") == "AA"
    assert gk.format_row_label(51, "A-Z") == "AZ"
    assert gk.format_row_label(52, "A-Z") == "BA"
    all_labels = [
        gk.format_grid_label(GridPoint(x=x, y=y), b915)
        for y in range(b915.rows)
        for x in range(b915.cols)
    ]
    assert len(all_labels) == len(set(all_labels))

    # Alternate col=A-Z / row=1-N style
    alt_board = b57.model_copy(
        update={"coordinate_labels": b57.coordinate_labels.model_copy(update={"col_style": "A-Z", "row_style": "1-N"})}
    )
    assert gk.format_grid_label(GridPoint(x=1, y=6), alt_board) == "B7"
