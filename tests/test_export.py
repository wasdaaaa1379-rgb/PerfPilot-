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
    """BentLeadBridge from low_component to later ic_socket_header emits defer-fold & passes live DRC."""
    from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
    from perfpilot.models.common import SCHEMA_VERSION
    from perfpilot.models.layout import (
        BottomBareTrace,
        LayoutCandidate,
        PlacementItem,
        RoutingSolution,
    )
    from perfpilot.models.netlist import CanonicalNetlist, ComponentInstance, NetDef, NetNode
    from perfpilot.models.project import ProjectDocument, compute_candidate_content_hash

    board = get_board_preset("perf_5x7cm")
    netlist = CanonicalNetlist(
        source_type="manual",
        components=[
            ComponentInstance(
                refdes="U1",
                part_def_id="ic_ne5532",
                footprint_id="dip_8_socket",
                value="NE5532",
                nc_pins=["1", "2", "3", "5", "6", "7"],
                polarity_verified=True,
            ),
            ComponentInstance(
                refdes="R1",
                part_def_id="res_generic",
                footprint_id="axial_0.25w",
                value="10k",
                preferred_variant_id="axial_flat_3",
            ),
        ],
        nets=[
            NetDef(
                net_id="VCC_9V",
                name="VCC_9V",
                net_class="power",
                nodes=[NetNode(refdes="R1", logical_pin="1"), NetNode(refdes="U1", logical_pin="8")],
                verified_by_user=True,
            ),
            NetDef(
                net_id="GND",
                name="GND",
                net_class="ground",
                nodes=[NetNode(refdes="R1", logical_pin="2"), NetNode(refdes="U1", logical_pin="4")],
                verified_by_user=True,
            ),
        ],
    )
    parts, fps = resolve_libraries_for_netlist(netlist)
    base_proj = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="test-two-stage-bent-lead",
        name="Two-Stage Bent Lead Legal Fixture",
        created_at="2026-12-26T00:00:00+08:00",
        updated_at="2026-12-26T00:00:00+08:00",
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
    )

    def _make_pl(refdes: str, origin: GridPoint, rotation: int, variant_id: str) -> PlacementItem:
        comp = next(c for c in netlist.components if c.refdes == refdes)
        fp = fps[comp.footprint_id]
        part_def = parts[comp.part_def_id]
        var = next(v for v in fp.mounting_variants if v.variant_id == variant_id)
        active_pins = [p.logical_pin for p in part_def.pins if p.logical_pin not in comp.nc_pins]
        pin_map, body_rects, courtyard = gk.compute_placement_geometry(
            var, origin, rotation, board, logical_pins=active_pins
        )
        return PlacementItem(
            refdes=refdes,
            origin=origin,
            rotation=rotation,  # type: ignore[arg-type]
            variant_id=variant_id,
            pin_grid_map=pin_map,
            occupied_body_rects_mm=body_rects,
            occupied_courtyard_mm=courtyard,
            under_body_clearance_mm=var.under_body_clearance_mm,
        )

    # U1 DIP-8 at (8,4) rot=0 -> Pin 8 (VCC_9V) at (11,4), Pin 4 (GND) at (8,7)
    # R1 axial_flat_3 at (13,4) rot=90 -> Pin 1 (VCC_9V) at (13,4), Pin 2 (GND) at (13,7)
    u1_pl = _make_pl("U1", GridPoint(x=8, y=4), 0, fps["dip_8_socket"].mounting_variants[0].variant_id)
    r1_pl = _make_pl("R1", GridPoint(x=13, y=4), 90, "axial_flat_3")
    placements = [u1_pl, r1_pl]

    src_pt = r1_pl.pin_grid_map["1"]
    dst_pt = u1_pl.pin_grid_map["8"]
    gnd_src = r1_pl.pin_grid_map["2"]
    gnd_dst = u1_pl.pin_grid_map["4"]

    br = BentLeadBridge(
        bridge_id="br_test_dag",
        net_id="VCC_9V",
        source_refdes="R1",
        source_physical_pin="1",
        target_pad=dst_pt,
        target_refdes_pin="U1.8",
        path_points=[src_pt, dst_pt],
        lead_diameter_mm=0.6,
        bend_length_grids=2,
    )
    gnd_trace = BottomBareTrace(
        trace_id="tr_gnd_dag",
        net_id="GND",
        start_pad=gnd_src,
        end_pad=gnd_dst,
        path_points=[gnd_src, GridPoint(x=13, y=9), GridPoint(x=8, y=9), gnd_dst],
        routing_method="tinned_copper_wire",
        trace_width_mm=0.8,
        wire_diameter_mm=0.5,
        is_power_trunk=True,
    )
    routing2 = RoutingSolution(
        bottom_bare_traces=[gnd_trace],
        bent_lead_bridges=[br],
    )
    live_eval = evaluate_candidate(base_proj, placements, routing2)
    assert live_eval.software_solderable is True
    assert not [v for v in live_eval.violations if v.severity == "error"]

    cand2 = LayoutCandidate(
        candidate_id="cand_bent_dag",
        strategy_profile="easy_solder",
        solve_status="success",
        placements=placements,
        routing=routing2,
        evaluation=live_eval,
        candidate_content_hash="0" * 64,
    )
    cand2 = cand2.model_copy(
        update={
            "candidate_content_hash": compute_candidate_content_hash(
                base_proj.board,
                base_proj.netlist,
                base_proj.parts,
                base_proj.footprints,
                cand2,
                base_proj.constraints,
            )
        }
    )
    proj2 = base_proj.model_copy(
        update={"candidates": [cand2], "active_candidate_id": cand2.candidate_id}
    )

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
    assert recheck.software_solderable is True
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
    """Long titles and multi-risk banners wrap safely without right clipping or board overlap."""
    from perfpilot.export.svg_renderer import _estimate_text_width_mm
    from perfpilot.models.layout import DrcViolation

    proj, cand = _solve_and_attach(build_t3_stm32_oled_system())
    synthetic_risks = [
        DrcViolation(
            violation_id="SYNTH-RISK-01",
            code="ROUTING_BRIDGE_RISK",
            severity="warning",
            action_level="confirm_required",
            drc_layer="soldering",
            risk_origin="routing_introduced",
            category="solder_bridge",
            message="相邻焊盘间距较近，焊接电源线与信号线时请注意防锡桥短路 (U1 pin 3/4)",
        ),
        DrcViolation(
            violation_id="SYNTH-RISK-02",
            code="PACKAGE_FINE_PITCH",
            severity="warning",
            action_level="confirm_required",
            drc_layer="soldering",
            risk_origin="package_inherent",
            category="fine_pitch_header",
            message="OLED 排针焊盘间距紧凑，建议使用尖头烙铁分步点焊并复测通断",
        ),
        DrcViolation(
            violation_id="SYNTH-RISK-03",
            code="DECOUPLING_DISTANCE",
            severity="warning",
            action_level="confirm_required",
            drc_layer="electrical",
            risk_origin="routing_introduced",
            category="decoupling_loop",
            message="Decoupling capacitor C1 loop exceeds preferred 2-grid distance on 3V3 rail",
        ),
        DrcViolation(
            violation_id="SYNTH-RISK-04",
            code="JOINT_CONGESTION",
            severity="warning",
            action_level="confirm_required",
            drc_layer="craft_sequence",
            risk_origin="process_congestion",
            category="multi_wire_joint",
            message="GND 汇流焊点连接多条导线，请先完成底层走线再焊接顶部跳线",
        ),
        DrcViolation(
            violation_id="SYNTH-RISK-05",
            code="COURTYARD_TIGHT_FIT",
            severity="warning",
            action_level="confirm_required",
            drc_layer="geometry",
            risk_origin="process_congestion",
            category="mechanical_clearance",
            message="Button SW1 courtyard sits close to adjacent resistor lead; verify body clearance before soldering",
        ),
        DrcViolation(
            violation_id="SYNTH-RISK-06",
            code="OK_WIRE_STRAIN_RELIEF",
            severity="warning",
            action_level="confirm_required",
            drc_layer="craft_sequence",
            risk_origin="routing_introduced",
            category="ok_wire_routing",
            message="背面 30AWG OK 飞线跨越主芯片下方，焊接完成后请轻贴板面固定防拉扯",
        ),
    ]
    updated_eval = cand.evaluation.model_copy(
        update={
            "violations": [*cand.evaluation.violations, *synthetic_risks],
            "acknowledged_warning_ids": [],
            "requires_risk_ack": True,
            "solderability_status": (
                "pass_with_risk_confirmation"
                if cand.evaluation.software_solderable
                else cand.evaluation.solderability_status
            ),
        }
    )
    cand = cand.model_copy(update={"evaluation": updated_eval})
    proj = proj.model_copy(
        update={
            "name": "T3 STM32F103C8T6 + 0.96-inch I2C OLED + Power & Button Extended Benchmark Title",
            "candidates": [cand],
            "active_candidate_id": cand.candidate_id,
        }
    )
    guide = build_soldering_guide(proj)
    guide = guide.model_copy(
        update={"unacknowledged_risks": [*guide.unacknowledged_risks, *synthetic_risks]}
    )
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
    if not swapped_u1:
        from perfpilot.solver.router import route_board

        u1_idx = next(i for i, p in enumerate(cand.placements) if p.refdes == "U1")
        u1_comp = next(c for c in proj.netlist.components if c.refdes == "U1")
        u1_part = proj.parts[u1_comp.part_def_id]
        u1_fp = proj.footprints[u1_comp.footprint_id]
        u1_var = next(v for v in u1_fp.mounting_variants if v.variant_id == u1_pl.variant_id)
        ab_swap_map = {
            "1": "7",
            "2": "6",
            "3": "5",
            "4": "4",
            "5": "3",
            "6": "2",
            "7": "1",
            "8": "8",
        }
        logical_pins = [p.logical_pin for p in u1_part.pins if p.logical_pin not in u1_comp.nc_pins]
        new_grid_map, new_body, new_court = gk.compute_placement_geometry(
            u1_var,
            u1_pl.origin,
            u1_pl.rotation,
            proj.board,
            logical_pins=logical_pins,
            pin_swap_map=ab_swap_map,
        )
        new_u1 = u1_pl.model_copy(
            update={
                "pin_swap_map": ab_swap_map,
                "pin_grid_map": new_grid_map,
                "occupied_body_rects_mm": new_body,
                "occupied_courtyard_mm": new_court,
            }
        )
        new_pls = list(cand.placements)
        new_pls[u1_idx] = new_u1
        new_routing = route_board(proj, new_pls, strategy_profile=cand.strategy_profile)
        new_eval = evaluate_candidate(
            proj, new_pls, new_routing, strategy_profile=cand.strategy_profile
        )
        assert new_eval.software_solderable is True
        cand = cand.model_copy(
            update={"placements": new_pls, "routing": new_routing, "evaluation": new_eval}
        )
        proj = proj.model_copy(update={"candidates": [cand], "active_candidate_id": cand.candidate_id})
        u1_pl = new_u1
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


def test_scene_3d_data_t1_to_t4_geometry_wires_swaps_and_drc() -> None:
    """build_scene_3d_data aligns with geometry_kernel, preserves all 4 wire classes/stack_order, real swaps, and DRC."""
    from perfpilot.export import build_scene_3d_data
    from perfpilot.models.board import WireTerminal
    from perfpilot.models.layout import BottomInsulatedWire, TopInsulatedJumper

    projects = [
        build_t1_divider_led(),
        build_t2_ne5532_filter(),
        build_t3_stm32_oled_system(),
        build_t4_mixed_signal_board("zero_ohm_resistor"),
    ]

    for base_proj in projects:
        proj, cand = _solve_and_attach(base_proj)
        guide = build_soldering_guide(proj)
        scene = build_scene_3d_data(proj, cand, guide)

        # Basic top-level contract
        assert scene["meta"]["project_id"] == proj.project_id
        assert scene["meta"]["candidate_id"] == cand.candidate_id
        assert scene["meta"]["board_thickness_mm"] == pytest.approx(1.6)
        assert scene["board"]["cols"] == proj.board.cols
        assert scene["board"]["rows"] == proj.board.rows
        assert len(scene["components"]) == len(cand.placements)
        assert len(scene["drc_markers"]) == len(cand.evaluation.violations)
        assert len(scene["steps"]) == len(guide.steps)

        # Component & pin coordinates strictly match geometry_kernel.grid_to_mm
        comp_by_ref = {c["refdes"]: c for c in scene["components"]}
        for pl in cand.placements:
            c3d = comp_by_ref[pl.refdes]
            exp_origin = gk.grid_to_mm(pl.origin, proj.board)
            assert c3d["origin_mm"]["x_mm"] == pytest.approx(exp_origin.x_mm, abs=1e-3)
            assert c3d["origin_mm"]["y_mm"] == pytest.approx(exp_origin.y_mm, abs=1e-3)
            pin_by_phys = {p["physical_pin"]: p for p in c3d["pins"]}
            for lpin, grid_pt in pl.pin_grid_map.items():
                ppin = pl.pin_swap_map.get(lpin, lpin)
                p3d = pin_by_phys[ppin]
                exp_mm = gk.grid_to_mm(grid_pt, proj.board)
                assert p3d["grid"] == [grid_pt.x, grid_pt.y]
                assert p3d["x_mm"] == pytest.approx(exp_mm.x_mm, abs=1e-3)
                assert p3d["y_mm"] == pytest.approx(exp_mm.y_mm, abs=1e-3)
                if lpin != ppin:
                    assert p3d["swapped"] is True

        # Wires cover all 4 lists and stack_order aligns with physical_segments
        expected_wire_count = (
            len(cand.routing.bottom_bare_traces)
            + len(cand.routing.bent_lead_bridges)
            + len(cand.routing.top_insulated_jumpers)
            + len(cand.routing.bottom_insulated_wires)
        )
        assert len(scene["wires"]) == expected_wire_count
        seg_stack: dict[str, int] = {}
        for seg in cand.routing.physical_segments:
            seg_stack[seg.source_routing_id] = max(seg_stack.get(seg.source_routing_id, 0), seg.stack_order)
        for w3d in scene["wires"]:
            assert w3d["stack_order"] == seg_stack.get(w3d["id"], 0)
            assert len(w3d["points_mm"]) >= 2

        # DRC markers pass through all violation codes & coords
        for v, m3d in zip(cand.evaluation.violations, scene["drc_markers"], strict=True):
            assert m3d["violation_id"] == v.violation_id
            assert m3d["code"] == v.code
            assert m3d["severity"] == v.severity
            assert m3d["action_level"] == v.action_level
            assert m3d["risk_origin"] == v.risk_origin
            assert len(m3d["coords_mm"]) == len(v.coords)
            for gpt, cmm in zip(v.coords, m3d["coords_mm"], strict=True):
                exp = gk.grid_to_mm(gpt, proj.board)
                assert cmm["x_mm"] == pytest.approx(exp.x_mm, abs=1e-3)
                assert cmm["y_mm"] == pytest.approx(exp.y_mm, abs=1e-3)

    # Synthetic verification for all 4 wire kinds + explicit non-zero stack_order from physical_segments
    t1_proj, t1_cand = _solve_and_attach(build_t1_divider_led())
    t1_guide = build_soldering_guide(t1_proj)
    p0, p1, p2 = GridPoint(x=0, y=0), GridPoint(x=1, y=0), GridPoint(x=2, y=0)
    synth_top = TopInsulatedJumper(
        jumper_id="jp_synth_1",
        net_id="VCC_5V",
        start_hole=p0,
        end_hole=p1,
        waypoints=[p0, p1],
        length_mm=2.54,
    )
    synth_ok = BottomInsulatedWire(
        wire_id="ok_synth_1",
        net_id="GND",
        start_pad=p0,
        end_pad=p2,
        waypoints=[p0, p2],
        length_mm=5.08,
    )
    synth_br = BentLeadBridge(
        bridge_id="br_synth_1",
        net_id="V_DIV",
        source_refdes="R1",
        source_physical_pin="1",
        target_pad=p1,
        path_points=[p0, p1],
        lead_diameter_mm=0.6,
        bend_length_grids=1,
    )
    ok_seg = PhysicalSegment(
        segment_id="seg_ok_synth_1",
        source_routing_id="ok_synth_1",
        net_id="GND",
        layer="bottom_insulated",
        start_terminal=WireTerminal(
            routing_id="ok_synth_1",
            net_id="GND",
            termination_mode="bottom_pad_surface",
            coord=p0,
            wire_diameter_mm=0.55,
        ),
        end_terminal=WireTerminal(
            routing_id="ok_synth_1",
            net_id="GND",
            termination_mode="bottom_pad_surface",
            coord=p2,
            wire_diameter_mm=0.55,
        ),
        waypoints=[p0, p2],
        width_or_diameter_mm=0.55,
        height_mm=0.55,
        stack_order=2,
        is_insulated=True,
    )
    routing_all4 = t1_cand.routing.model_copy(
        update={
            "top_insulated_jumpers": [*t1_cand.routing.top_insulated_jumpers, synth_top],
            "bottom_insulated_wires": [*t1_cand.routing.bottom_insulated_wires, synth_ok],
            "bent_lead_bridges": [*t1_cand.routing.bent_lead_bridges, synth_br],
            "physical_segments": [*t1_cand.routing.physical_segments, ok_seg],
        }
    )
    cand_all4 = t1_cand.model_copy(update={"routing": routing_all4})
    scene_all4 = build_scene_3d_data(t1_proj, cand_all4, t1_guide)
    kinds = {w["kind"] for w in scene_all4["wires"]}
    assert kinds == {"bottom_bare", "bottom_bent_lead", "top_insulated", "bottom_insulated"}
    ok_entry = next(w for w in scene_all4["wires"] if w["id"] == "ok_synth_1")
    assert ok_entry["stack_order"] == 2


def test_scene_3d_data_fixed_pin_swap_fixture() -> None:
    """Dedicated fixed legal A/B subunit pin-swap fixture verifies 3D swapped=True display independently."""
    from perfpilot.export import build_scene_3d_data
    from perfpilot.solver.router import route_board

    proj, cand = _solve_and_attach(build_t2_ne5532_filter())
    u1_idx = next(i for i, p in enumerate(cand.placements) if p.refdes == "U1")
    u1_pl = cand.placements[u1_idx]
    u1_comp = next(c for c in proj.netlist.components if c.refdes == "U1")
    u1_part = proj.parts[u1_comp.part_def_id]
    u1_fp = proj.footprints[u1_comp.footprint_id]
    u1_var = next(v for v in u1_fp.mounting_variants if v.variant_id == u1_pl.variant_id)

    ab_swap_map = {
        "1": "7",
        "2": "6",
        "3": "5",
        "4": "4",
        "5": "3",
        "6": "2",
        "7": "1",
        "8": "8",
    }
    logical_pins = [p.logical_pin for p in u1_part.pins if p.logical_pin not in u1_comp.nc_pins]
    new_grid_map, new_body, new_court = gk.compute_placement_geometry(
        u1_var,
        u1_pl.origin,
        u1_pl.rotation,
        proj.board,
        logical_pins=logical_pins,
        pin_swap_map=ab_swap_map,
    )
    new_u1 = u1_pl.model_copy(
        update={
            "pin_swap_map": ab_swap_map,
            "pin_grid_map": new_grid_map,
            "occupied_body_rects_mm": new_body,
            "occupied_courtyard_mm": new_court,
        }
    )
    new_pls = list(cand.placements)
    new_pls[u1_idx] = new_u1
    new_routing = route_board(proj, new_pls, strategy_profile=cand.strategy_profile)
    new_eval = evaluate_candidate(
        proj, new_pls, new_routing, strategy_profile=cand.strategy_profile
    )
    assert new_eval.software_solderable is True
    swapped_cand = cand.model_copy(
        update={"placements": new_pls, "routing": new_routing, "evaluation": new_eval}
    )
    swapped_proj = proj.model_copy(
        update={"candidates": [swapped_cand], "active_candidate_id": swapped_cand.candidate_id}
    )

    guide = build_soldering_guide(swapped_proj)
    scene = build_scene_3d_data(swapped_proj, swapped_cand, guide)
    u1_3d = next(c for c in scene["components"] if c["refdes"] == "U1")
    pin_by_phys = {p["physical_pin"]: p for p in u1_3d["pins"]}
    swapped_pins = []
    for lpin, grid_pt in new_u1.pin_grid_map.items():
        ppin = ab_swap_map.get(lpin, lpin)
        p3d = pin_by_phys[ppin]
        exp_mm = gk.grid_to_mm(grid_pt, swapped_proj.board)
        assert p3d["grid"] == [grid_pt.x, grid_pt.y]
        assert p3d["x_mm"] == pytest.approx(exp_mm.x_mm, abs=1e-3)
        assert p3d["y_mm"] == pytest.approx(exp_mm.y_mm, abs=1e-3)
        if lpin != ppin:
            assert p3d["swapped"] is True
            swapped_pins.append(ppin)
        else:
            assert p3d["swapped"] is False
    assert swapped_pins, "Expected swapped=True pins on fixed T2 NE5532 A/B swap fixture"


def test_3d_viewer_html_offline_json_escape_and_export_gates(tmp_path: Path) -> None:
    """render_3d_viewer_html is 100% offline, safely escapes </script>, and respects export gates/overwrite policies."""
    import json
    import re

    from perfpilot.export import render_3d_viewer_html, render_scene_3d_html

    proj, cand = _solve_and_attach(build_t1_divider_led())
    # Inject hostile </script> payload into project name to verify safe JSON escaping
    hostile_name = "T1 </script><script>window.__xss=1</script> Board"
    proj_hostile = proj.model_copy(update={"name": hostile_name})
    guide = build_soldering_guide(proj_hostile)
    html_str = render_3d_viewer_html(proj_hostile, cand, guide)

    # 100% offline: zero external http:// or https:// references
    assert "http://" not in html_str.lower()
    assert "https://" not in html_str.lower()

    # Safe embedded JSON extraction & parsing
    match = re.search(
        r'<script id="perfpilot-scene-data" type="application/json">(.*?)</script>',
        html_str,
        flags=re.DOTALL,
    )
    assert match is not None
    raw_json = match.group(1)
    assert "</script>" not in raw_json.lower()
    parsed = json.loads(raw_json)
    assert parsed["meta"]["name"] == hostile_name

    # render_scene_3d_html direct check
    direct_html = render_scene_3d_html(parsed)
    assert "http://" not in direct_html.lower()
    assert "https://" not in direct_html.lower()

    # Export bundle includes board_3d.html by default, respects include_3d_viewer=False, overwrite_policy, and T5 gate
    b1 = export_manufacturing_package(proj, workspace_root=tmp_path, overwrite_policy="versioned_filename")
    assert b1.viewer_3d_html_path is not None
    assert b1.viewer_3d_html_path.name == "board_3d.html"
    assert b1.viewer_3d_html_path.exists()

    b2 = export_manufacturing_package(proj, workspace_root=tmp_path, overwrite_policy="versioned_filename")
    assert b2.viewer_3d_html_path is not None
    assert b2.viewer_3d_html_path.name == "board_3d_v2.html"

    with pytest.raises(FileExistsError):
        export_manufacturing_package(proj, workspace_root=tmp_path, overwrite_policy="fail_if_exists")

    b_ow = export_manufacturing_package(
        proj, workspace_root=tmp_path, overwrite_policy="overwrite_within_export_dir"
    )
    assert b_ow.viewer_3d_html_path == b1.viewer_3d_html_path

    b_no3d = export_manufacturing_package(
        proj,
        workspace_root=tmp_path,
        overwrite_policy="overwrite_within_export_dir",
        include_3d_viewer=False,
    )
    assert b_no3d.viewer_3d_html_path is None

    # T5 blocked_invalid cannot export 3D viewer either
    t5_proj, _ = _solve_and_attach(build_t5_conflict_adversarial())
    with pytest.raises(ExportBlockedError):
        export_manufacturing_package(t5_proj, workspace_root=tmp_path)


def test_3d_viewer_threejs_arcball_drawer_xray_and_drc_cone_filtering() -> None:
    """CMD-011/CMD-013: offline Three.js + ArcballControls, Dupont wires, spherical camera sync, and strict risk-only DRC cones."""
    from perfpilot.export import render_3d_viewer_html
    from perfpilot.models.layout import DrcViolation

    vendor_dir = Path(__file__).resolve().parents[1] / "perfpilot" / "export" / "vendor"
    assert (vendor_dir / "three_viewer_bundle.min.js").is_file()
    assert (vendor_dir / "THREE_LICENSE.txt").is_file()

    proj, cand = _solve_and_attach(build_t1_divider_led())
    info_violation = DrcViolation(
        violation_id="INFO-ADVISORY-01",
        code="PACKAGE_INHERENT_INFO",
        severity="info",
        action_level="advisory",
        drc_layer="soldering",
        risk_origin="package_inherent",
        category="advisory_note",
        message="常规封装参考提示，不应在 3D 视图中插黄色告警锥",
        coords=[GridPoint(x=2, y=2)],
    )
    warn_advisory_violation = DrcViolation(
        violation_id="WARN-ADVISORY-01",
        code="COURTYARD_OVERLAP",
        severity="warning",
        action_level="advisory",
        drc_layer="geometry",
        risk_origin="process_congestion",
        category="courtyard",
        message="器件紧邻参考提示（severity=warning 但 action_level=advisory），不应生成 3D 风险锥",
        coords=[GridPoint(x=3, y=3)],
    )
    cand_with_info = cand.model_copy(
        update={
            "evaluation": cand.evaluation.model_copy(
                update={"violations": [*cand.evaluation.violations, info_violation, warn_advisory_violation]}
            )
        }
    )
    proj2 = proj.model_copy(
        update={"candidates": [cand_with_info], "active_candidate_id": cand_with_info.candidate_id}
    )
    guide = build_soldering_guide(proj2)
    html_str = render_3d_viewer_html(proj2, cand_with_info, guide)

    # 1. 100% offline: zero http:// or https:// literals anywhere
    assert "http://" not in html_str.lower()
    assert "https://" not in html_str.lower()

    # 2. Inline Three.js + ArcballControls + RoomEnvironment + camera sync present
    assert "ArcballControls" in html_str
    assert "RoomEnvironment" in html_str
    assert "THREE_BUNDLE" in html_str
    assert "setGizmosVisible(false)" in html_str
    assert "controls.setCamera(camera)" in html_str

    # 3. Workbench drawer collapsed by default + explicit close button + topbar toggle
    assert 'class="drawer collapsed" id="drawer" data-default-collapsed="true"' in html_str
    assert 'id="btn-toggle-drawer"' in html_str
    assert 'id="btn-close-drawer"' in html_str

    # 4. Topbar one-click X-Ray toggle + inline slider
    assert 'id="btn-xray-toggle"' in html_str
    assert "X 光透视" in html_str
    assert 'id="topbar-xray-slider"' in html_str

    # 5. CMD-013: Dupont flying wire geometry & hand-soldering Chinese labels
    assert "杜邦飞线" in html_str
    assert "必需杜邦飞线（背面绝缘跨接）" in html_str
    assert "背面银包铜线" in html_str
    assert "背面银包铜细导线 / 拖锡" in html_str
    assert "正面跨线" in html_str
    assert "正面绝缘跨线（平面空道）" in html_str
    assert "背面弯脚直连" in html_str
    assert "buildDupontJumper" in html_str
    assert "dupontHousingMat" in html_str

    # 6. Only blocking_error / confirm_required / error build 3D cones; info & advisory (even warning) excluded
    assert (
        'Boolean(m && (m.severity === "error" || m.action_level === "blocking_error" || m.action_level === "confirm_required"))'
        in html_str
    )
    assert 'm.severity === "warning"' not in html_str
    assert "riskDrcMarkers.forEach" in html_str
    assert "INFO-ADVISORY-01" in html_str
    assert "WARN-ADVISORY-01" in html_str


def test_3d_viewer_rotation_speed_and_top_dupont_rendering() -> None:
    """CMD-015: 3D viewer supports 2.4x default rotateSpeed, 3-level sensitivity buttons, top Dupont classification/rendering, and 100% offline."""
    from perfpilot.export import render_3d_viewer_html

    proj, cand = _solve_and_attach(build_t1_divider_led())
    guide = build_soldering_guide(proj)
    html_str = render_3d_viewer_html(proj, cand, guide)

    assert "http://" not in html_str.lower()
    assert "https://" not in html_str.lower()
    assert "controls.rotateSpeed = 2.4" in html_str
    assert 'data-rot-speed="1.4"' in html_str
    assert 'data-rot-speed="2.4"' in html_str
    assert 'data-rot-speed="3.4"' in html_str
    assert "classifyTopJumperStyle" in html_str
    assert "buildTopDupontJumper" in html_str
    assert "正面杜邦飞线（多弯跨接，建议直接飞杜邦线）" in html_str
    assert "正面绝缘跨线（直线 / 大直角）" in html_str


def test_export_blocks_stale_solderable_report_when_live_drc_fails(tmp_path: Path) -> None:
    """Formal export entrypoints must re-run live DRC and block even if saved evaluation claims solderable=True."""
    from perfpilot.export import export_3d_viewer_file
    from perfpilot.models.common import GridRect
    from perfpilot.storage import load_project

    # 1. In-memory constraint mutation: add a keepout zone overlapping an existing component pin
    proj, cand = _solve_and_attach(build_t1_divider_led())
    assert cand.evaluation.software_solderable is True
    pin_pt = next(iter(cand.placements[0].pin_grid_map.values()))
    keepout_board = proj.board.model_copy(
        update={
            "keepout_zones": [
                *proj.board.keepout_zones,
                GridRect(x_min=pin_pt.x, y_min=pin_pt.y, x_max=pin_pt.x, y_max=pin_pt.y),
            ]
        }
    )
    # Deliberately keep stale cand.evaluation (software_solderable=True)
    stale_proj = proj.model_copy(update={"board": keepout_board})
    assert stale_proj.candidates[0].evaluation.software_solderable is True

    with pytest.raises(ExportBlockedError):
        build_soldering_guide(stale_proj)
    with pytest.raises(ExportBlockedError):
        export_manufacturing_package(stale_proj, workspace_root=tmp_path)
    with pytest.raises(ExportBlockedError):
        export_3d_viewer_file(stale_proj, workspace_root=tmp_path)

    stale_export_dir = tmp_path / "exports" / stale_proj.project_id
    assert not stale_export_dir.exists() or not list(stale_export_dir.iterdir())

    # 2. Verify live_eval score/status synchronization on valid export when saved score is stale
    stale_score_cand = cand.model_copy(
        update={"evaluation": cand.evaluation.model_copy(update={"overall_score": 1.23})}
    )
    stale_score_proj = proj.model_copy(
        update={"candidates": [stale_score_cand], "active_candidate_id": stale_score_cand.candidate_id}
    )
    live_ref = evaluate_candidate(
        stale_score_proj, stale_score_cand.placements, stale_score_cand.routing, strategy_profile=stale_score_cand.strategy_profile
    )
    bundle = export_manufacturing_package(stale_score_proj, workspace_root=tmp_path / "live_sync")
    md_text = bundle.guide_md_path.read_text(encoding="utf-8")
    assert f"(总分: {live_ref.overall_score})" in md_text
    assert "(总分: 1.23)" not in md_text

    # 3. Historical saved project regression: projects/t2.perfproj.json (saved solderable=True, live DRC invalid)
    t2_saved_path = Path(__file__).resolve().parents[1] / "projects" / "t2.perfproj.json"
    if t2_saved_path.is_file():
        t2_saved = load_project(t2_saved_path)
        t2_cand = next(c for c in t2_saved.candidates if c.candidate_id == t2_saved.active_candidate_id)
        t2_live = evaluate_candidate(
            t2_saved, t2_cand.placements, t2_cand.routing, strategy_profile=t2_cand.strategy_profile
        )
        if t2_cand.evaluation.software_solderable and not t2_live.software_solderable:
            with pytest.raises(ExportBlockedError):
                build_soldering_guide(t2_saved)
            with pytest.raises(ExportBlockedError):
                export_manufacturing_package(t2_saved, workspace_root=tmp_path / "hist_t2")
            with pytest.raises(ExportBlockedError):
                export_3d_viewer_file(t2_saved, workspace_root=tmp_path / "hist_t2")
            hist_dir = tmp_path / "hist_t2" / "exports" / t2_saved.project_id
            assert not hist_dir.exists() or not list(hist_dir.iterdir())


def test_export_blocks_tampered_wire_with_stale_physical_segments_cache(tmp_path: Path) -> None:
    """Tampering a bottom insulated wire waypoint to x=-5 must block export even with stale physical_segments."""
    from perfpilot.drc.grid_state import expand_routing_to_segments
    from perfpilot.models.layout import BottomInsulatedWire
    from perfpilot.models.project import ProjectDocument
    from perfpilot.storage import load_project

    # Self-contained case on solved T1: route 2-pin LED_A net via BottomInsulatedWire + cached physical_segments
    proj, cand = _solve_and_attach(build_t1_divider_led())
    pl_by_ref = {pl.refdes: pl for pl in cand.placements}
    p_start = pl_by_ref["R3"].pin_grid_map["2"]
    p_end = pl_by_ref["D1"].pin_grid_map["1"]
    valid_wire = BottomInsulatedWire(
        wire_id="ok_tamper_test",
        net_id="LED_A",
        start_pad=p_start,
        end_pad=p_end,
        waypoints=[p_start, GridPoint(x=p_start.x, y=p_end.y), p_end] if p_start.x != p_end.x and p_start.y != p_end.y else [p_start, p_end],
        length_mm=5.08,
    )
    base_routing = cand.routing.model_copy(
        update={
            "bottom_bare_traces": [t for t in cand.routing.bottom_bare_traces if t.net_id != "LED_A"],
            "bent_lead_bridges": [b for b in cand.routing.bent_lead_bridges if b.net_id != "LED_A"],
            "top_insulated_jumpers": [j for j in cand.routing.top_insulated_jumpers if j.net_id != "LED_A"],
            "bottom_insulated_wires": [
                *[w for w in cand.routing.bottom_insulated_wires if w.net_id != "LED_A"],
                valid_wire,
            ],
            "physical_segments": [],
        }
    )
    cached_segs = expand_routing_to_segments(
        cand.placements, base_routing, proj.netlist, proj.parts, proj.footprints
    )
    valid_routing = base_routing.model_copy(update={"physical_segments": cached_segs})
    valid_eval = evaluate_candidate(proj, cand.placements, valid_routing, strategy_profile=cand.strategy_profile)
    assert valid_eval.software_solderable is True

    # Tamper wire intermediate waypoints to x=-5 while keeping old in-bounds physical_segments cache
    tampered_wire = valid_wire.model_copy(
        update={
            "waypoints": [p_start, GridPoint(x=-5, y=p_start.y), GridPoint(x=-5, y=p_end.y), p_end]
        }
    )
    tampered_routing = valid_routing.model_copy(
        update={
            "bottom_insulated_wires": [
                *[w for w in valid_routing.bottom_insulated_wires if w.wire_id != "ok_tamper_test"],
                tampered_wire,
            ],
        }
    )
    assert len(tampered_routing.physical_segments) > 0
    tampered_cand = cand.model_copy(update={"routing": tampered_routing, "evaluation": valid_eval})
    tampered_proj = proj.model_copy(
        update={"candidates": [tampered_cand], "active_candidate_id": tampered_cand.candidate_id}
    )
    # Round-trip through full JSON serialization/validation
    tampered_proj = ProjectDocument.model_validate_json(tampered_proj.model_dump_json())

    with pytest.raises(ExportBlockedError, match="out_of_bounds"):
        export_manufacturing_package(tampered_proj, workspace_root=tmp_path / "self_contained")
    out_dir = tmp_path / "self_contained" / "exports" / tampered_proj.project_id
    assert not out_dir.exists() or not list(out_dir.iterdir())

    # Also verify against peak_detector_v24.perfproj.json when present
    peak_path = Path(__file__).resolve().parents[1] / "projects" / "peak_detector_v24.perfproj.json"
    if peak_path.is_file():
        peak_proj = load_project(peak_path)
        peak_cand = next(c for c in peak_proj.candidates if c.candidate_id == peak_proj.active_candidate_id)
        if peak_cand.routing.bottom_insulated_wires:
            wire0 = peak_cand.routing.bottom_insulated_wires[0]
            s0, e0 = wire0.start_pad, wire0.end_pad
            wire0.waypoints = [s0, GridPoint(x=-5, y=s0.y), GridPoint(x=-5, y=e0.y), e0]
            peak_proj = ProjectDocument.model_validate_json(peak_proj.model_dump_json())
            with pytest.raises(ExportBlockedError, match="out_of_bounds"):
                export_manufacturing_package(peak_proj, workspace_root=tmp_path / "peak_tamper")
            peak_out = tmp_path / "peak_tamper" / "exports" / peak_proj.project_id
            assert not peak_out.exists() or not list(peak_out.iterdir())


def test_3d_viewer_dupont_schematic_note_and_script_syntax(tmp_path: Path) -> None:
    """CMD-025: 3D viewer explicitly notes Dupont housing is schematic-only and all inline JS scripts pass node --check."""
    import re
    import subprocess
    from perfpilot.export import render_3d_viewer_html

    proj, cand = _solve_and_attach(build_t1_divider_led())
    guide = build_soldering_guide(proj)
    html_str = render_3d_viewer_html(proj, cand, guide)

    assert "dupont-schematic-note" in html_str
    assert "3D 杜邦胶壳为醒目示意外观" in html_str
    assert "30AWG OK 细线" in html_str
    assert "3D 杜邦胶壳仅为示意外观" in html_str

    scripts = [
        body
        for attrs, body in re.findall(r"<script([^>]*)>(.*?)</script>", html_str, flags=re.DOTALL | re.IGNORECASE)
        if 'type="application/json"' not in attrs.lower() and body.strip()
    ]
    assert len(scripts) >= 2
    for idx, script_body in enumerate(scripts):
        js_path = tmp_path / f"inline_script_{idx}.js"
        js_path.write_text(script_body, encoding="utf-8")
        proc = subprocess.run(
            ["node", "--check", str(js_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"Inline script #{idx} failed node --check: {proc.stderr}"


def test_guide_unified_labels_full_route_details_intermediate_nodes_and_svg_materials(
    tmp_path: Path,
) -> None:
    """Guide & SVG share unified printed labels, full per-net spanning checks, route materials, and intermediate solder nodes."""
    from perfpilot.drc.grid_state import project_board_state
    from perfpilot.ingestion import apply_confirm_verified
    from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
    from perfpilot.models.common import SCHEMA_VERSION
    from perfpilot.models.layout import (
        BottomBareTrace,
        LayoutCandidate,
        PlacementItem,
        RoutingSolution,
        TopInsulatedJumper,
    )
    from perfpilot.models.netlist import CanonicalNetlist, ComponentInstance, NetDef, NetNode
    from perfpilot.models.project import ProjectDocument, compute_candidate_content_hash

    board = get_board_preset("perf_5x7cm")
    netlist = apply_confirm_verified(
        CanonicalNetlist(
            source_type="manual",
            components=[
                ComponentInstance(
                    refdes="J1",
                    part_def_id="conn_header_2p",
                    footprint_id="header_1x2",
                    value="PWR",
                    header_interface_mode="mated_plug",
                ),
                ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="1k", preferred_variant_id="axial_flat_3"),
                ComponentInstance(refdes="R2", part_def_id="res_generic", footprint_id="axial_0.25w", value="2k", preferred_variant_id="axial_flat_3"),
                ComponentInstance(refdes="D1", part_def_id="led_generic", footprint_id="led_5mm", value="RED"),
            ],
            nets=[
                NetDef(
                    net_id="VCC_5V",
                    name="VCC_5V",
                    net_class="power",
                    nodes=[
                        NetNode(refdes="J1", logical_pin="1"),
                        NetNode(refdes="R1", logical_pin="1"),
                        NetNode(refdes="R2", logical_pin="1"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="MID",
                    name="MID",
                    net_class="signal",
                    nodes=[
                        NetNode(refdes="R1", logical_pin="2"),
                        NetNode(refdes="R2", logical_pin="2"),
                        NetNode(refdes="D1", logical_pin="1"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="GND",
                    name="GND",
                    net_class="ground",
                    nodes=[
                        NetNode(refdes="J1", logical_pin="2"),
                        NetNode(refdes="D1", logical_pin="2"),
                    ],
                    verified_by_user=True,
                ),
            ],
        )
    )
    parts, fps = resolve_libraries_for_netlist(netlist)
    base_proj = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="test-unified-guide",
        name="Unified Guide Verification",
        created_at="2026-12-29T00:00:00+08:00",
        updated_at="2026-12-29T00:00:00+08:00",
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
    )

    def _pl(ref: str, ox: int, oy: int, rot: int, vid: str) -> PlacementItem:
        comp = next(c for c in netlist.components if c.refdes == ref)
        fp = fps[comp.footprint_id]
        part = parts[comp.part_def_id]
        var = next(v for v in fp.mounting_variants if v.variant_id == vid)
        pmap, body, court = gk.compute_placement_geometry(
            var, GridPoint(x=ox, y=oy), rot, board, logical_pins=[p.logical_pin for p in part.pins]
        )
        return PlacementItem(
            refdes=ref,
            variant_id=vid,
            origin=GridPoint(x=ox, y=oy),
            rotation=rot,  # type: ignore[arg-type]
            pin_grid_map=pmap,
            occupied_body_rects_mm=body,
            occupied_courtyard_mm=court,
        )

    pls = [
        _pl("J1", 1, 2, 90, "standard"),
        _pl("R1", 4, 2, 0, "axial_flat_3"),
        _pl("R2", 4, 9, 0, "axial_flat_3"),
        _pl("D1", 8, 9, 0, "standard"),
    ]
    routing = RoutingSolution(
        bottom_bare_traces=[
            BottomBareTrace(
                trace_id="tr_vcc",
                net_id="VCC_5V",
                start_pad=GridPoint(x=1, y=2),
                end_pad=GridPoint(x=4, y=9),
                path_points=[GridPoint(x=1, y=2), GridPoint(x=4, y=2), GridPoint(x=4, y=9)],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.8,
                wire_diameter_mm=0.6,
                is_power_trunk=True,
            ),
            BottomBareTrace(
                trace_id="tr_mid_sb",
                net_id="MID",
                start_pad=GridPoint(x=7, y=9),
                end_pad=GridPoint(x=8, y=9),
                path_points=[GridPoint(x=7, y=9), GridPoint(x=8, y=9)],
                routing_method="solder_bridge",
                trace_width_mm=0.8,
                wire_diameter_mm=0.8,
            ),
            BottomBareTrace(
                trace_id="tr_mid_cu",
                net_id="MID",
                start_pad=GridPoint(x=7, y=2),
                end_pad=GridPoint(x=7, y=9),
                path_points=[
                    GridPoint(x=7, y=2),
                    GridPoint(x=10, y=2),
                    GridPoint(x=10, y=6),
                    GridPoint(x=7, y=6),
                    GridPoint(x=7, y=9),
                ],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.6,
                wire_diameter_mm=0.5,
            ),
            BottomBareTrace(
                trace_id="tr_gnd",
                net_id="GND",
                start_pad=GridPoint(x=1, y=3),
                end_pad=GridPoint(x=9, y=12),
                path_points=[GridPoint(x=1, y=3), GridPoint(x=1, y=12), GridPoint(x=9, y=12)],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.8,
                wire_diameter_mm=0.6,
                is_power_trunk=True,
            ),
        ],
        bent_lead_bridges=[
            BentLeadBridge(
                bridge_id="bl_gnd",
                net_id="GND",
                source_refdes="D1",
                source_physical_pin="2",
                target_pad=GridPoint(x=9, y=12),
                path_points=[GridPoint(x=9, y=9), GridPoint(x=9, y=12)],
                lead_diameter_mm=0.55,
                bend_length_grids=3,
            )
        ],
        top_insulated_jumpers=[
            TopInsulatedJumper(
                jumper_id="jp_vcc_tap",
                net_id="VCC_5V",
                start_hole=GridPoint(x=4, y=4),
                end_hole=GridPoint(x=12, y=4),
                waypoints=[GridPoint(x=4, y=4), GridPoint(x=12, y=4)],
                length_mm=20.32,
            )
        ],
    )
    ev = evaluate_candidate(base_proj, pls, routing)
    assert ev.software_solderable is True, ev.violations

    cand = LayoutCandidate(
        candidate_id="cand_unified",
        candidate_content_hash="0" * 64,
        solve_status="success",
        placements=pls,
        routing=routing,
        evaluation=ev,
    )
    cand = cand.model_copy(
        update={
            "candidate_content_hash": compute_candidate_content_hash(
                board, netlist, parts, fps, cand, base_proj.constraints
            )
        }
    )
    proj = base_proj.model_copy(update={"candidates": [cand], "active_candidate_id": cand.candidate_id})
    bundle = export_manufacturing_package(proj, workspace_root=tmp_path, include_3d_viewer=False)
    guide = bundle.guide
    md_text = bundle.guide_md_path.read_text(encoding="utf-8")
    back_svg = bundle.back_mirror_svg_path.read_text(encoding="utf-8")

    # 1. Per-net spanning connectivity graph covers EVERY physical terminal (and catches any dropped branch)
    pl_by_ref = {p.refdes: p for p in pls}
    pos_checks = [c for c in guide.multimeter_checks if c.check_type == "must_be_connected"]
    expected_min_pairs = sum(len(n.nodes) - 1 for n in netlist.nets)
    assert len(pos_checks) == expected_min_pairs  # 2 + 2 + 1 = 5
    for net in netlist.nets:
        net_pads = {pl_by_ref[nd.refdes].pin_grid_map[nd.logical_pin] for nd in net.nodes}
        g_net = nx.Graph()
        g_net.add_nodes_from(net_pads)
        for chk in pos_checks:
            if chk.pad_a in net_pads and chk.pad_b in net_pads:
                g_net.add_edge(chk.pad_a, chk.pad_b)
        assert nx.is_connected(g_net), f"Multimeter checks do not span all endpoints of net {net.net_id}"

    assert any(c.check_type == "must_not_short" for c in guide.multimeter_checks)

    # 2. Markdown uses unified printed grid labels (no 0-based 背面(x,y) false-match coordinates)
    assert "纸模统一坐标" in md_text
    assert "纸模孔位 A / B" in md_text
    assert "背面(" not in md_text
    assert "暂留长度" in md_text
    assert "成形参考长度" in md_text
    assert "背面1格拖锡" in md_text
    assert "背面镀锡铜线" in md_text
    assert "24AWG正面绝缘跨线" in md_text
    c5_lbl = gk.format_grid_label(GridPoint(x=4, y=2), board)  # C5
    e5_lbl = gk.format_grid_label(GridPoint(x=4, y=4), board)  # E5
    assert "沿途必焊" in md_text
    assert c5_lbl in md_text and "R1 物理 1 脚" in md_text
    assert e5_lbl in md_text and "jp_vcc_tap" in md_text

    # 3. Back SVG distinguishes solder_bridge vs tinned_copper_wire and renders shared intermediate solder nodes
    root = ET.fromstring(back_svg)
    assert root.find(f".//{SVG_NS}g[@data-legend='back-routing-materials']") is not None
    sb_lines = root.findall(f".//{SVG_NS}polyline[@data-method='solder_bridge']")
    cu_lines = root.findall(f".//{SVG_NS}polyline[@data-method='tinned_copper_wire']")
    assert len(sb_lines) == 1
    assert len(cu_lines) == 3
    assert sb_lines[0].attrib["stroke"] != cu_lines[0].attrib["stroke"]
    assert float(sb_lines[0].attrib["stroke-width"]) > float(cu_lines[0].attrib["stroke-width"])

    state = project_board_state(board, netlist, parts, fps, pls, routing)
    expected_mid_labels = {
        gk.format_grid_label(pt, board)
        for pts in state.intermediate_solder_pads_by_route.values()
        for pt in pts
    }
    svg_mid_labels = {
        el.attrib["data-grid-label"]
        for el in root.findall(f".//{SVG_NS}circle[@data-role='intermediate-solder-node']")
    }
    assert svg_mid_labels == expected_mid_labels
    assert {c5_lbl, e5_lbl}.issubset(svg_mid_labels)


def test_export_blocks_in_memory_mismatched_route_endpoints_and_bent_lead_source(
    tmp_path: Path,
) -> None:
    """In-memory route endpoint or bent-lead source tampering is hard-blocked at export with 0 files written."""
    from perfpilot.models.layout import TopInsulatedJumper

    proj, cand = _solve_and_attach(build_t1_divider_led())
    bad_jp = TopInsulatedJumper.model_construct(
        jumper_id="jp_inmem_bad",
        net_id="VCC_5V",
        start_hole=GridPoint(x=12, y=2),
        end_hole=GridPoint(x=14, y=2),
        waypoints=[GridPoint(x=0, y=0), GridPoint(x=1, y=0)],
        is_insulated=True,
        wire_spec="insulated_solid_24awg",
        wire_outer_diameter_mm=1.0,
        height_mm=1.0,
        length_mm=5.08,
    )
    mut_cand = cand.model_copy(
        update={"routing": cand.routing.model_copy(update={"top_insulated_jumpers": [bad_jp]})}
    )
    mut_proj = proj.model_copy(update={"candidates": [mut_cand], "active_candidate_id": mut_cand.candidate_id})
    with pytest.raises(ExportBlockedError, match="routing_endpoint_mismatch"):
        export_manufacturing_package(mut_proj, workspace_root=tmp_path / "bad_ep", include_3d_viewer=False)
    out_dir = tmp_path / "bad_ep" / "exports" / mut_proj.project_id
    assert not out_dir.exists() or not list(out_dir.iterdir())


def test_export_mated_plug_safety_warning_and_bare_header_1x1_bundle(tmp_path: Path) -> None:
    """mated_plug multi-net headers emit no-alligator-clip warnings; bare_clip header_1x1 exports cleanly with 3D."""
    import re
    import subprocess
    import tempfile
    from perfpilot.ingestion import apply_confirm_verified
    from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
    from perfpilot.models.common import SCHEMA_VERSION
    from perfpilot.models.constraints import DesignConstraints, EdgePreference
    from perfpilot.models.netlist import CanonicalNetlist, ComponentInstance, NetDef, NetNode
    from perfpilot.models.project import ProjectDocument

    # 1. T1 uses mated_plug J1 -> exported guide must warn against bare alligator clips
    t1_proj, _ = _solve_and_attach(build_t1_divider_led())
    t1_bundle = export_manufacturing_package(t1_proj, workspace_root=tmp_path / "t1_plug", include_3d_viewer=False)
    t1_md = t1_bundle.guide_md_path.read_text(encoding="utf-8")
    assert "固定插头排针防短路提示" in t1_md
    assert "严禁直接用裸金属鳄鱼夹夹持相邻针脚" in t1_md
    hdr_steps = [s for s in t1_bundle.guide.steps if s.phase == "ic_socket_header"]
    assert hdr_steps and "严禁裸鳄鱼夹直接夹持" in hdr_steps[0].instruction

    # 2. bare_clip header_1x1 circuit exports cleanly to SVG + MD/JSON + offline 3D HTML
    board = get_board_preset("perf_5x7cm")
    nl = apply_confirm_verified(
        CanonicalNetlist(
            source_type="manual",
            components=[
                ComponentInstance(refdes="J_VCC", part_def_id="conn_header_1p", footprint_id="header_1x1", value="5V", role_hint="connector"),
                ComponentInstance(refdes="J_GND", part_def_id="conn_header_1p", footprint_id="header_1x1", value="GND", role_hint="connector"),
                ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="1k"),
                ComponentInstance(refdes="D1", part_def_id="led_generic", footprint_id="led_5mm", value="RED"),
            ],
            nets=[
                NetDef(net_id="VCC", name="VCC", net_class="power", nodes=[NetNode(refdes="J_VCC", logical_pin="1"), NetNode(refdes="R1", logical_pin="1")], verified_by_user=True),
                NetDef(net_id="LED_A", name="LED_A", net_class="signal", nodes=[NetNode(refdes="R1", logical_pin="2"), NetNode(refdes="D1", logical_pin="1")], verified_by_user=True),
                NetDef(net_id="GND", name="GND", net_class="ground", nodes=[NetNode(refdes="J_GND", logical_pin="1"), NetNode(refdes="D1", logical_pin="2")], verified_by_user=True),
            ],
        )
    )
    parts, fps = resolve_libraries_for_netlist(nl)
    bare_proj = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="bare-hdr-1x1-export",
        name="Bare Header 1x1 Export",
        created_at="2026-12-29T00:00:00+08:00",
        updated_at="2026-12-29T00:00:00+08:00",
        board=board,
        netlist=nl,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(
            edge_preferences=[
                EdgePreference(refdes="J_VCC", preferred_edge="left", face_outward=True),
                EdgePreference(refdes="J_GND", preferred_edge="left", face_outward=True),
            ]
        ),
    )
    bare_proj, bare_cand = _solve_and_attach(bare_proj)
    assert bare_cand.evaluation.software_solderable is True
    pl_vcc = next(p for p in bare_cand.placements if p.refdes == "J_VCC").pin_grid_map["1"]
    pl_gnd = next(p for p in bare_cand.placements if p.refdes == "J_GND").pin_grid_map["1"]
    assert max(abs(pl_vcc.x - pl_gnd.x), abs(pl_vcc.y - pl_gnd.y)) >= 3

    bundle = export_manufacturing_package(bare_proj, workspace_root=tmp_path / "bare_exp", include_3d_viewer=True)
    md = bundle.guide_md_path.read_text(encoding="utf-8")
    assert "裸排针隔孔防短路规范" in md
    assert "7.62mm" in md
    assert bundle.viewer_3d_html_path is not None
    html = bundle.viewer_3d_html_path.read_text(encoding="utf-8")
    assert "http://" not in html and "https://" not in html
    for attrs, body in re.findall(r"<script([^>]*)>(.*?)</script>", html, flags=re.S | re.I):
        if "application/json" in attrs.lower():
            continue
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
            tf.write(body)
            tf_path = tf.name
        proc = subprocess.run(["node", "--check", tf_path], capture_output=True, text=True)
        Path(tf_path).unlink(missing_ok=True)
        assert proc.returncode == 0, proc.stderr


def test_guide_test_point_mixed_and_probe_modes() -> None:
    """Phase 10 test_point step separates dedicated front pins from back-side probe pads across all modes."""
    from perfpilot import geometry_kernel as gk
    from perfpilot.drc import evaluate_candidate
    from perfpilot.drc.grid_state import project_board_state
    from perfpilot.export.guide_builder import build_soldering_guide
    from perfpilot.models.common import GridPoint
    from perfpilot.models.layout import BottomBareTrace, TestPointPad

    # 1. Mixed mode A on real T1: main pad probe_existing_pad + paired GND dedicated_pin
    t1_proj, t1_cand = _solve_and_attach(build_t1_divider_led())
    assert len(t1_cand.routing.test_point_pads) == 1
    tp_a = t1_cand.routing.test_point_pads[0]
    assert tp_a.realization_mode == "probe_existing_pad"
    assert tp_a.paired_gnd_pad is not None
    assert tp_a.paired_gnd_mode == "dedicated_pin"

    guide_a = build_soldering_guide(t1_proj)
    tp_steps_a = [s for s in guide_a.steps if s.phase == "test_point"]
    assert len(tp_steps_a) == 1
    step_a = tp_steps_a[0]
    assert step_a.title == "安装与核对测试点"
    assert step_a.view_side == "top"
    assert "正面空孔插装并焊接独立测试针" in step_a.instruction
    assert "背面已有焊盘直接搭表笔测量" in step_a.instruction
    front_a, back_a = step_a.instruction.split("背面已有焊盘直接搭表笔测量", 1)
    pad_a_lbl = gk.format_grid_label(tp_a.pad, t1_proj.board)
    gnd_a_lbl = gk.format_grid_label(tp_a.paired_gnd_pad, t1_proj.board)
    assert f"{tp_a.label} 配对独立地针(GND @ {gnd_a_lbl})" in front_a
    assert f"{tp_a.label}({tp_a.net_id} @ {pad_a_lbl})" in back_a
    assert "独立地测试针" not in back_a
    assert "配对独立地针" not in back_a

    # 2. Mixed mode B: main pad dedicated_pin + paired GND probe_existing_pad
    state = project_board_state(
        t1_proj.board,
        t1_proj.netlist,
        t1_proj.parts,
        t1_proj.footprints,
        t1_cand.placements,
        t1_cand.routing,
    )
    occupied_or_net = set(state.hole_occupants.keys()) | set(state.pad_nets.keys())
    gnd_net_pads = [pt for pt, nets in state.pad_nets.items() if "GND" in nets and pt in state.hole_occupants]
    assert gnd_net_pads
    probe_gnd_pad = gnd_net_pads[0]

    ded_pad: GridPoint | None = None
    tp_b: TestPointPad | None = None
    routing_b = None
    eval_b = None
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        cand_pt = GridPoint(x=tp_a.pad.x + dx, y=tp_a.pad.y + dy)
        if not gk.is_in_bounds(cand_pt, t1_proj.board) or cand_pt in occupied_or_net:
            continue
        cand_tp = TestPointPad(
            net_id=tp_a.net_id,
            label=tp_a.label,
            pad=cand_pt,
            paired_gnd_pad=probe_gnd_pad,
            realization_mode="dedicated_pin",
            paired_gnd_mode="probe_existing_pad",
        )
        cand_routing = t1_cand.routing.model_copy(
            update={
                "bottom_bare_traces": [
                    *t1_cand.routing.bottom_bare_traces,
                    BottomBareTrace(
                        trace_id="TR_TP_DED_TEST",
                        net_id=tp_a.net_id,
                        start_pad=tp_a.pad,
                        end_pad=cand_pt,
                        path_points=[tp_a.pad, cand_pt],
                        routing_method="tinned_copper_wire",
                        trace_width_mm=0.8,
                        wire_diameter_mm=0.5,
                    ),
                ],
                "test_point_pads": [cand_tp],
            }
        )
        cand_eval = evaluate_candidate(t1_proj, t1_cand.placements, cand_routing, strategy_profile=t1_cand.strategy_profile)
        if cand_eval.software_solderable:
            ded_pad = cand_pt
            tp_b = cand_tp
            routing_b = cand_routing
            eval_b = cand_eval
            break
    assert ded_pad is not None and tp_b is not None and routing_b is not None and eval_b is not None, (
        "Expected an adjacent free hole for dedicated_pin test point on T1"
    )

    cand_b = t1_cand.model_copy(update={"routing": routing_b, "evaluation": eval_b})
    proj_b = t1_proj.model_copy(update={"candidates": [cand_b], "active_candidate_id": cand_b.candidate_id})
    guide_b = build_soldering_guide(proj_b)
    step_b = next(s for s in guide_b.steps if s.phase == "test_point")
    assert step_b.title == "安装与核对测试点"
    assert step_b.view_side == "top"
    front_b, back_b = step_b.instruction.split("背面已有焊盘直接搭表笔测量", 1)
    ded_pad_lbl = gk.format_grid_label(ded_pad, proj_b.board)
    probe_gnd_lbl = gk.format_grid_label(probe_gnd_pad, proj_b.board)
    assert f"{tp_b.label}({tp_b.net_id} @ {ded_pad_lbl})" in front_b
    assert f"{tp_b.label} 参考地焊盘(GND @ {probe_gnd_lbl})" in back_b
    assert "独立地测试针" not in back_b and "配对独立地针" not in back_b

    # 3. Pure back probe mode: both main pad and paired GND are probe_existing_pad
    tp_c = tp_a.model_copy(
        update={
            "realization_mode": "probe_existing_pad",
            "paired_gnd_pad": probe_gnd_pad,
            "paired_gnd_mode": "probe_existing_pad",
        }
    )
    routing_c = t1_cand.routing.model_copy(update={"test_point_pads": [tp_c]})
    eval_c = evaluate_candidate(t1_proj, t1_cand.placements, routing_c, strategy_profile=t1_cand.strategy_profile)
    cand_c = t1_cand.model_copy(update={"routing": routing_c, "evaluation": eval_c})
    proj_c = t1_proj.model_copy(update={"candidates": [cand_c], "active_candidate_id": cand_c.candidate_id})
    guide_c = build_soldering_guide(proj_c)
    step_c = next(s for s in guide_c.steps if s.phase == "test_point")
    assert step_c.title == "核对背面直测测试点"
    assert step_c.view_side == "bottom_mirror"
    assert "正面空孔插装" not in step_c.instruction
    assert "背面已有焊盘直接搭表笔测量" in step_c.instruction
    assert f"{tp_c.label}({tp_c.net_id} @ {pad_a_lbl})" in step_c.instruction
    assert f"{tp_c.label} 参考地焊盘(GND @ {probe_gnd_lbl})" in step_c.instruction


def test_bom_preserves_original_model_and_smd_adapter_and_export_blocks_structural_errors(
    tmp_path: Path,
) -> None:
    """BOM preserves original part model + substitute note + SMD source footprint separation; export blocks structural errors."""
    from perfpilot.export import export_3d_viewer_file
    from perfpilot.ingestion import (
        apply_confirm_verified,
        build_project_document,
        import_kicad_netlist,
    )
    from perfpilot.library import get_board_preset
    from perfpilot.models.netlist import UncertainItem
    from perfpilot.storage import load_project, save_project

    kicad_bom = """(export (version "E")
     (components
       (comp (ref D1) (value SS14) (footprint Diode_SMD:D_SMA) (libsource (lib Device) (part D_Schottky)))
       (comp (ref D2) (value 1N4001) (footprint Diode_THT:D_DO-41_SOD81_P10.16mm_Horizontal))
       (comp (ref D3) (value SS14) (footprint Diode_THT:D_DO-41_SOD81_P10.16mm_Horizontal)))
     (nets
       (net (code 1) (name VCC)
         (node (ref D1) (pin 1) (pinfunction K))
         (node (ref D2) (pin 1) (pinfunction K))
         (node (ref D3) (pin 1) (pinfunction K)))
       (net (code 2) (name GND)
         (node (ref D1) (pin 2) (pinfunction A))
         (node (ref D2) (pin 2) (pinfunction A))
         (node (ref D3) (pin 2) (pinfunction A)))))"""
    ing = import_kicad_netlist(kicad_bom)
    ing.netlist = apply_confirm_verified(ing.netlist)
    proj = build_project_document(ing, get_board_preset("perf_5x7cm"), "BOM Substitute & SMD Test")
    proj, _ = _solve_and_attach(proj)
    bundle = export_manufacturing_package(proj, workspace_root=tmp_path / "bom_ok")
    comp_bom = [b for b in bundle.guide.bom_summary if b.item_type == "component"]

    # D1 (SMD SS14) and D3 (THT SS14) must NOT merge into one BOM row because source_footprint differs
    d1_row = next(b for b in comp_bom if b.refdes_list == ["D1"])
    d2_row = next(b for b in comp_bom if b.refdes_list == ["D2"])
    d3_row = next(b for b in comp_bom if b.refdes_list == ["D3"])
    assert d1_row.name == "SS14 (替代模型: 1N5819 Schottky Barrier Diode)"
    assert "Diode_SMD:D_SMA" in d1_row.value_or_spec
    assert "SMD->直插转接/替代" in d1_row.value_or_spec
    assert d2_row.name == "1N4001 (替代模型: 1N4007 Rectifier Diode)"
    assert "SMD->直插转接/替代" not in d2_row.value_or_spec
    assert d3_row.name == "SS14 (替代模型: 1N5819 Schottky Barrier Diode)"
    assert "SMD->直插转接/替代" not in d3_row.value_or_spec

    # Structural error injected into an already-solved project must block export after save/reload with 0 files written
    bad_proj = proj.model_copy(
        update={
            "netlist": proj.netlist.model_copy(
                update={
                    "uncertain_items": [
                        UncertainItem(
                            item_id="unc_model_conflict_D1",
                            target_ref="D1",
                            message="simulated model conflict",
                            resolved=True,
                            blocking_kind="structural_error",
                        )
                    ]
                }
            )
        }
    )
    bad_path = tmp_path / "bad_export.perfproj.json"
    save_project(bad_proj, bad_path)
    reloaded_bad = load_project(bad_path)
    blocked_ws = tmp_path / "blocked_ws"
    blocked_ws.mkdir()
    with pytest.raises(ExportBlockedError):
        build_soldering_guide(reloaded_bad)
    with pytest.raises(ExportBlockedError):
        export_manufacturing_package(reloaded_bad, workspace_root=blocked_ws)
    with pytest.raises(ExportBlockedError):
        export_3d_viewer_file(reloaded_bad, workspace_root=blocked_ws)
    assert [p for p in blocked_ws.rglob("*") if p.is_file()] == []


