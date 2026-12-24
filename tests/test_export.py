"""Stage 5 tests: SolderingGuide DAG, 1:1 SVGs, book-page mirroring, pin swaps, and sandbox."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import networkx as nx
import pytest

from perfpilot import geometry_kernel as gk
from perfpilot.benchmarks import (
    build_t1_divider_led,
    build_t2_ne5532_filter,
    build_t3_stm32_oled_system,
    build_t4_mixed_signal_board,
    build_t5_conflict_adversarial,
)
from perfpilot.drc import evaluate_candidate
from perfpilot.export import (
    ExportBlockedError,
    ExportPathError,
    build_soldering_guide,
    export_manufacturing_package,
    render_back_mirror_svg,
    render_front_svg,
)
from perfpilot.models.board import LeadTerminal
from perfpilot.models.common import GridPoint
from perfpilot.models.layout import BentLeadBridge, PhysicalSegment
from perfpilot.solver import solve_project

SVG_NS = "{http://www.w3.org/2000/svg}"


def _solve_and_attach(project, strategy: str = "easy_solder"):
    cand = solve_project(project, strategy_profile=strategy)
    return project.model_copy(
        update={"candidates": [cand], "active_candidate_id": cand.candidate_id}
    ), cand


def test_t1_to_t4_export_bundle_and_1to1_svg_calibration(tmp_path: Path) -> None:
    """T1~T4 solve, build DAG SolderingGuide, pass DRC recheck, and render 1:1 calibrated SVGs."""
    projects = [
        build_t1_divider_led(),
        build_t2_ne5532_filter(),
        build_t3_stm32_oled_system(),
        build_t4_mixed_signal_board("single_pad_bridge"),
        build_t4_mixed_signal_board("zero_ohm_resistor"),
    ]
    for base_proj in projects:
        proj, cand = _solve_and_attach(base_proj)
        assert cand.solve_status == "success"
        assert cand.evaluation.software_solderable is True

        bundle = export_manufacturing_package(proj, workspace_root=tmp_path)
        assert bundle.front_svg_path.exists()
        assert bundle.back_mirror_svg_path.exists()
        assert bundle.guide_md_path.exists()
        assert bundle.guide_json_path.exists()
        assert bundle.export_dir == (tmp_path / "exports" / proj.project_id).resolve()

        # Verify SVG XML structure and 1:1 calibration rulers
        for svg_path, expected_fiducial in (
            (bundle.front_svg_path, "TOP-L"),
            (bundle.back_mirror_svg_path, "TOP-L-MIRRORED"),
        ):
            text = svg_path.read_text(encoding="utf-8")
            root = ET.fromstring(text)
            assert root.attrib["width"].endswith("mm")
            assert root.attrib["height"].endswith("mm")
            w_mm = float(root.attrib["width"][:-2])
            h_mm = float(root.attrib["height"][:-2])
            vb = [float(v) for v in root.attrib["viewBox"].split()]
            assert vb == pytest.approx([0.0, 0.0, w_mm, h_mm], abs=1e-2)

            # Verbatim scale warning
            assert bundle.guide.print_calibration.no_fit_to_page_warning in text

            # X 50mm ruler
            rx = root.find(f".//{SVG_NS}g[@data-role='ruler-x-50mm']")
            assert rx is not None
            x_line = rx.find(f"{SVG_NS}line")
            assert x_line is not None
            assert float(x_line.attrib["x2"]) - float(x_line.attrib["x1"]) == pytest.approx(50.0, abs=1e-3)

            # Y 50mm ruler
            ry = root.find(f".//{SVG_NS}g[@data-role='ruler-y-50mm']")
            assert ry is not None
            y_line = ry.find(f"{SVG_NS}line")
            assert y_line is not None
            assert float(y_line.attrib["y2"]) - float(y_line.attrib["y1"]) == pytest.approx(50.0, abs=1e-3)

            # 10-interval (11-hole = 25.40mm) pitch-check ruler
            pr = root.find(f".//{SVG_NS}g[@data-role='pitch-check-ruler']")
            assert pr is not None
            holes = pr.findall(f"{SVG_NS}circle")
            assert len(holes) == 11
            first_cx = float(holes[0].attrib["cx"])
            last_cx = float(holes[-1].attrib["cx"])
            assert last_cx - first_cx == pytest.approx(25.40, abs=1e-3)

            # Fiducial marker
            fid = root.find(f".//{SVG_NS}g[@data-fiducial='{expected_fiducial}']")
            assert fid is not None


def test_back_mirror_svg_coordinates_match_geometry_kernel() -> None:
    """Verify every pad and polarity marker on back_mirror SVG matches geometry_kernel exactly."""
    proj, cand = _solve_and_attach(build_t2_ne5532_filter())
    guide = build_soldering_guide(proj)
    back_svg = render_back_mirror_svg(proj, cand, guide)
    root = ET.fromstring(back_svg)
    bx, by = [float(v) for v in root.attrib["data-board-origin-mm"].split(",")]

    # Check pad coordinate transformation for several front points
    for fx, fy in ((0, 0), (1, 2), (proj.board.cols - 1, proj.board.rows - 1)):
        front_pt = GridPoint(x=fx, y=fy)
        back_pt = gk.front_to_back_grid(front_pt, proj.board.cols)
        expected_mm = gk.front_to_back_mm(gk.grid_to_mm(front_pt, proj.board), proj.board)
        pad_g = root.find(f".//{SVG_NS}g[@data-front-grid='{fx},{fy}']")
        assert pad_g is not None
        assert pad_g.attrib["data-back-grid"] == f"{back_pt.x},{back_pt.y}"
        circle = pad_g.find(f"{SVG_NS}circle")
        assert circle is not None
        assert float(circle.attrib["cx"]) - bx == pytest.approx(expected_mm.x_mm, abs=1e-3)
        assert float(circle.attrib["cy"]) - by == pytest.approx(expected_mm.y_mm, abs=1e-3)

    # Check U1 (NE5532) polarity marker side mirroring
    u1_pl = next(p for p in cand.placements if p.refdes == "U1")
    u1_fp = proj.footprints[next(c for c in proj.netlist.components if c.refdes == "U1").footprint_id]
    assert u1_fp.polarity_marker is not None
    expected_side = gk.mirror_side_horizontal(
        gk.rotate_side(u1_fp.polarity_marker.local_side, u1_pl.rotation)
    )
    u1_group = root.find(f".//{SVG_NS}g[@data-component='U1']")
    assert u1_group is not None
    pol_g = u1_group.find(f".//{SVG_NS}g[@data-polarity-marker='pin1_notch']")
    assert pol_g is not None
    assert pol_g.attrib["data-polarity-side"] == str(expected_side)


def test_pin_swap_renders_physical_pin_labels(tmp_path: Path) -> None:
    """When pin_swap_map is active, guide, Markdown, and SVGs highlight physical pin numbers."""
    proj, cand = _solve_and_attach(build_t1_divider_led())
    r1_idx = next(i for i, p in enumerate(cand.placements) if p.refdes == "R1")
    r1 = cand.placements[r1_idx]
    swapped_map = {"1": "2", "2": "1"}
    r1_comp = next(c for c in proj.netlist.components if c.refdes == "R1")
    r1_fp = proj.footprints[r1_comp.footprint_id]
    r1_var = next(v for v in r1_fp.mounting_variants if v.variant_id == r1.variant_id)
    new_grid_map, new_body, new_court = gk.compute_placement_geometry(
        r1_var, r1.origin, r1.rotation, proj.board, logical_pins=["1", "2"], pin_swap_map=swapped_map
    )
    new_r1 = r1.model_copy(
        update={
            "pin_swap_map": swapped_map,
            "pin_grid_map": new_grid_map,
            "occupied_body_rects_mm": new_body,
            "occupied_courtyard_mm": new_court,
        }
    )
    new_pls = list(cand.placements)
    new_pls[r1_idx] = new_r1
    # Re-evaluate with clean routing (keep valid placements)
    from perfpilot.solver.router import route_board

    new_routing = route_board(proj, new_pls, strategy_profile="easy_solder")
    new_eval = evaluate_candidate(proj, new_pls, new_routing, strategy_profile="easy_solder")
    new_cand = cand.model_copy(
        update={"placements": new_pls, "routing": new_routing, "evaluation": new_eval}
    )
    proj2 = proj.model_copy(update={"candidates": [new_cand], "active_candidate_id": new_cand.candidate_id})

    bundle = export_manufacturing_package(proj2, workspace_root=tmp_path)
    md_text = bundle.guide_md_path.read_text(encoding="utf-8")
    front_svg = bundle.front_svg_path.read_text(encoding="utf-8")
    assert "R1 物理 2 脚（原网表 Pin 1）" in md_text
    assert "R1 物理 1 脚（原网表 Pin 2）" in md_text
    assert "R1 物理 2 脚（原网表 Pin 1）" in front_svg


def test_two_stage_bent_lead_dag_passes_craft_sequence_drc() -> None:
    """BentLeadBridge from low_component to later ic_socket_header emits defer-fold & 0 sequence_conflict."""
    proj, cand = _solve_and_attach(build_t2_ne5532_filter())
    # Find a low_component resistor and an IC/header sharing a net, or attach a synthetic BentLeadBridge
    r1_pl = next(p for p in cand.placements if p.refdes == "R1")
    u1_pl = next(p for p in cand.placements if p.refdes == "U1")
    src_pt = r1_pl.pin_grid_map["1"]
    dst_pt = u1_pl.pin_grid_map["1"]
    # Ensure a legal 1-grid or direct bridge model for DAG verification
    adj_pt = GridPoint(x=src_pt.x + 1, y=src_pt.y)
    # Use a real shared net / test target_refdes_pin pointing to U1.1
    br = BentLeadBridge(
        bridge_id="br_test_dag",
        net_id="VCC_9V",
        source_refdes="R1",
        source_physical_pin="1",
        target_pad=dst_pt,
        target_refdes_pin="U1.1",
        path_points=[src_pt, dst_pt],
        lead_diameter_mm=0.6,
        bend_length_grids=1,
    )
    seg = PhysicalSegment(
        segment_id="seg_br_test_dag",
        source_routing_id="br_test_dag",
        net_id="VCC_9V",
        layer="bottom_bent_lead",
        start_terminal=LeadTerminal(
            refdes="R1", physical_pin="1", logical_pin="1", hole_coord=src_pt, lead_diameter_mm=0.6
        ),
        end_terminal=LeadTerminal(
            refdes="U1", physical_pin="1", logical_pin="1", hole_coord=dst_pt, lead_diameter_mm=0.6
        ),
        waypoints=[src_pt, dst_pt],
        width_or_diameter_mm=0.6,
        height_mm=0.6,
        is_insulated=False,
    )
    routing2 = cand.routing.model_copy(
        update={
            "bent_lead_bridges": [*cand.routing.bent_lead_bridges, br],
            "physical_segments": [*cand.routing.physical_segments, seg],
        }
    )
    # Force valid evaluation shell so build_soldering_guide runs DAG builder & DRC recheck
    cand2 = cand.model_copy(update={"routing": routing2})
    proj2 = proj.model_copy(update={"candidates": [cand2], "active_candidate_id": cand2.candidate_id})

    guide = build_soldering_guide(proj2)
    low_step = next(s for s in guide.steps if s.phase == "low_component")
    fold_step = next(s for s in guide.steps if s.phase == "bent_lead_fold_and_solder")
    u1_step = next(s for s in guide.steps if "U1" in s.highlight_ids)

    assert any(
        kp.refdes == "R1" and kp.action == "keep_untrimmed_defer_fold" for kp in low_step.keep_lead_pins
    )
    dag = nx.DiGraph()
    for s in guide.steps:
        dag.add_node(s.step_index)
        for d in s.depends_on_steps:
            dag.add_edge(d, s.step_index)
    assert nx.is_directed_acyclic_graph(dag)
    assert low_step.step_index in nx.ancestors(dag, fold_step.step_index)
    assert u1_step.step_index in nx.ancestors(dag, fold_step.step_index)

    recheck = evaluate_candidate(proj2, cand2.placements, cand2.routing, soldering_guide=guide)
    assert not [v for v in recheck.violations if v.code == "sequence_conflict"]


def test_t4_nettie_explicit_steps_and_multimeter_checks() -> None:
    """T4 NetTie guides explicitly document single_pad_bridge vs zero_ohm_resistor and multimeter checks."""
    proj_sp, _ = _solve_and_attach(build_t4_mixed_signal_board("single_pad_bridge"))
    guide_sp = build_soldering_guide(proj_sp)
    assert any("单焊盘星型汇接点" in s.instruction for s in guide_sp.steps if s.phase == "net_tie_bridge")
    assert any(c.check_type == "must_be_connected" for c in guide_sp.multimeter_checks)
    assert any(c.check_type == "must_not_short" for c in guide_sp.multimeter_checks)

    proj_zr, _ = _solve_and_attach(build_t4_mixed_signal_board("zero_ohm_resistor"))
    guide_zr = build_soldering_guide(proj_zr)
    assert any("0Ω 桥接电阻" in s.instruction for s in guide_zr.steps if s.phase == "net_tie_bridge")


def test_content_hash_staleness_and_hard_gate_and_sandbox(tmp_path: Path) -> None:
    """Stale hash is detected, blocked_invalid T5 export is refused, and path escape/overwrite are enforced."""
    proj, cand = _solve_and_attach(build_t1_divider_led())
    guide = build_soldering_guide(proj)
    proj_with_guide = proj.model_copy(update={"soldering_guide": guide})
    assert proj_with_guide.is_soldering_guide_outdated() is False

    # Mutate placement -> hash mismatch -> is_soldering_guide_outdated() == True
    moved_r1 = cand.placements[1].model_copy(update={"origin": GridPoint(x=10, y=10)})
    cand_mut = cand.model_copy(update={"placements": [cand.placements[0], moved_r1, *cand.placements[2:]]})
    proj_mut = proj_with_guide.model_copy(update={"candidates": [cand_mut]})
    assert proj_mut.is_soldering_guide_outdated() is True

    # T5 blocked_invalid cannot be exported
    t5_proj, t5_cand = _solve_and_attach(build_t5_conflict_adversarial())
    assert t5_cand.evaluation.software_solderable is False
    with pytest.raises(ExportBlockedError):
        export_manufacturing_package(t5_proj, workspace_root=tmp_path)

    # Path traversal blocked
    bad_proj = proj.model_copy(update={"project_id": "../escape"})
    with pytest.raises(ExportPathError):
        export_manufacturing_package(bad_proj, workspace_root=tmp_path)

    # Overwrite policies
    b1 = export_manufacturing_package(proj, workspace_root=tmp_path, overwrite_policy="versioned_filename")
    b2 = export_manufacturing_package(proj, workspace_root=tmp_path, overwrite_policy="versioned_filename")
    assert b1.front_svg_path.name == "front_top_1to1.svg"
    assert b2.front_svg_path.name == "front_top_1to1_v2.svg"

    with pytest.raises(FileExistsError):
        export_manufacturing_package(proj, workspace_root=tmp_path, overwrite_policy="fail_if_exists")

    b3 = export_manufacturing_package(
        proj, workspace_root=tmp_path, overwrite_policy="overwrite_within_export_dir"
    )
    assert b3.front_svg_path == b1.front_svg_path


def _parse_translate(transform: str) -> tuple[float, float]:
    inner = transform.split("translate(", 1)[1].split(")", 1)[0]
    parts = [float(p.strip()) for p in inner.split(",")]
    return parts[0], parts[1]


def test_svg_long_title_and_multi_risk_banner_stay_within_bounds() -> None:
    """Long titles and multi-risk banners (e.g. T3 8 risks) wrap safely without right clipping or board overlap."""
    from perfpilot.export.svg_renderer import _estimate_text_width_mm

    proj, cand = _solve_and_attach(build_t3_stm32_oled_system())
    proj = proj.model_copy(
        update={
            "name": "T3 STM32F103C8T6 + 0.96-inch I2C OLED + Power & Button Extended Benchmark Title"
        }
    )
    guide = build_soldering_guide(proj)
    assert len(guide.unacknowledged_risks) >= 4

    for svg_str in (render_front_svg(proj, cand, guide), render_back_mirror_svg(proj, cand, guide)):
        root = ET.fromstring(svg_str)
        canvas_w = float(root.attrib["width"][:-2])
        _, by = [float(v) for v in root.attrib["data-board-origin-mm"].split(",")]

        # Header title texts must stay within [8, canvas_w - 8]
        header_title = root.find(f".//{SVG_NS}g[@data-role='header-title']")
        assert header_title is not None
        for t in header_title.findall(f"{SVG_NS}text"):
            x = float(t.attrib["x"])
            fs = float(t.attrib["font-size"])
            w = _estimate_text_width_mm(t.text or "", fs, bold=t.attrib.get("font-weight") == "bold")
            assert x + w <= canvas_w - 7.5, f"Header title overflow: {t.text!r}"

        # Risks banner must wrap within banner rect and stay strictly above board top edge
        banner = root.find(f".//{SVG_NS}g[@data-role='unacknowledged-risks-banner']")
        assert banner is not None
        tx, ty = _parse_translate(banner.attrib["transform"])
        rect = banner.find(f"{SVG_NS}rect")
        assert rect is not None
        bw = float(rect.attrib["width"])
        bh = float(rect.attrib["height"])
        assert tx + bw <= canvas_w - 7.5
        assert ty + bh < by - 1.5, f"Banner bottom {ty + bh} overlaps board origin by={by}"

        banner_texts = [t.text or "" for t in banner.findall(f"{SVG_NS}text")]
        assert len(banner_texts) >= 4
        assert any("soldering_guide.md" in line for line in banner_texts)
        for t in banner.findall(f"{SVG_NS}text"):
            x = float(t.attrib["x"])
            fs = float(t.attrib["font-size"])
            w = _estimate_text_width_mm(t.text or "", fs, bold=t.attrib.get("font-weight") == "bold")
            assert x + w <= bw - 1.0, f"Banner text overflow: {t.text!r}"

        # Polarity marker cathode_band / flat_edge bar direction: east/west -> vertical, north/south -> horizontal
        for pol in root.findall(f".//{SVG_NS}g[@data-polarity-marker]"):
            mtype = pol.attrib["data-polarity-marker"]
            side = pol.attrib["data-polarity-side"]
            if mtype in ("cathode_band", "flat_edge"):
                line = pol.find(f"{SVG_NS}line")
                assert line is not None
                x1, y1 = float(line.attrib["x1"]), float(line.attrib["y1"])
                x2, y2 = float(line.attrib["x2"]), float(line.attrib["y2"])
                if side in ("east", "west"):
                    assert x1 == pytest.approx(x2, abs=1e-3)
                    assert abs(y2 - y1) > 1.0
                elif side in ("north", "south"):
                    assert y1 == pytest.approx(y2, abs=1e-3)
                    assert abs(x2 - x1) > 1.0


def test_t2_pin_swap_svg_legend_no_overlap_and_must_not_short_physical_pins() -> None:
    """T2 swapped IC shows non-overlapping board short tags, full pin-swap-legend, and physical pins in DRC/guide."""
    from perfpilot.export.svg_renderer import _estimate_text_width_mm
    from perfpilot.models.guide import format_pin_label

    proj, cand = _solve_and_attach(build_t2_ne5532_filter())
    u1_pl = next(p for p in cand.placements if p.refdes == "U1")
    swapped_u1 = {lp: pp for lp, pp in u1_pl.pin_swap_map.items() if pp != lp}
    assert swapped_u1, "Expected T2 NE5532 U1 to perform legal subunit/pin swap"

    guide = build_soldering_guide(proj)

    # 1. SVG checks: pin-swap-legend present with full format_pin_label, canvas_h accommodates it, board tags don't collide
    for svg_str in (render_front_svg(proj, cand, guide), render_back_mirror_svg(proj, cand, guide)):
        root = ET.fromstring(svg_str)
        canvas_h = float(root.attrib["height"][:-2])
        legend = root.find(f".//{SVG_NS}g[@data-role='pin-swap-legend']")
        assert legend is not None
        _, ly = _parse_translate(legend.attrib["transform"])
        lrect = legend.find(f"{SVG_NS}rect")
        assert lrect is not None
        assert ly + float(lrect.attrib["height"]) <= canvas_h - 1.0

        legend_text = "\n".join(t.text or "" for t in legend.findall(f"{SVG_NS}text"))
        for lpin, ppin in swapped_u1.items():
            assert format_pin_label("U1", ppin, lpin) in legend_text

        # Board-side compact labels must not overlap each other
        boxes: list[tuple[float, float, float, float, str]] = []
        for t in root.findall(f".//{SVG_NS}text[@data-pin-swap='true']"):
            txt = t.text or ""
            assert txt.startswith("P") and "←" in txt
            cx = float(t.attrib["x"])
            y_base = float(t.attrib["y"])
            fs = float(t.attrib["font-size"])
            w = _estimate_text_width_mm(txt, fs, bold=False)
            boxes.append((cx - w / 2.0, y_base - fs * 0.9, cx + w / 2.0, y_base, txt))
        assert len(boxes) >= len(swapped_u1)
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                ax1, ay1, ax2, ay2, at = boxes[i]
                bx1, by1, bx2, by2, bt = boxes[j]
                overlap_x = min(ax2, bx2) - max(ax1, bx1)
                overlap_y = min(ay2, by2) - max(ay1, by1)
                assert not (overlap_x > 0.05 and overlap_y > 0.05), (
                    f"Board pin-swap labels overlap: {at!r} {boxes[i][:4]} vs {bt!r} {boxes[j][:4]}"
                )

    # 2. DRC package_inherent_adjacent_pins & guide must_not_short use physical pin labels, not raw logical U1.1
    u1_adj = [
        v
        for v in cand.evaluation.violations
        if v.code == "package_inherent_adjacent_pins" and "U1" in v.involved_refdes
    ]
    assert u1_adj
    for v in u1_adj:
        assert "U1." not in v.message, f"Raw logical pin leaked in DRC message: {v.message}"
        assert "U1 物理 " in v.message

    u1_mns = [
        chk
        for chk in guide.multimeter_checks
        if chk.check_type == "must_not_short" and "U1" in chk.reason
    ]
    assert u1_mns
    for chk in u1_mns:
        assert "U1." not in chk.reason
        assert "U1 物理 " in chk.reason
        assert "U1 物理 " in chk.label
