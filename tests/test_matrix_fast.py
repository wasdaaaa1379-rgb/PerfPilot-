"""Stage 6.2 fast deterministic test matrix (DESIGN.md Section 6.2 categories 1, 3, 4, 6, 8)."""

from __future__ import annotations

from pathlib import Path

import pytest

from perfpilot import geometry_kernel as gk
from perfpilot.benchmarks import get_benchmark_project
from perfpilot.drc import evaluate_candidate
from perfpilot.export import build_soldering_guide
from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
from perfpilot.models import (
    SCHEMA_VERSION,
    BottomBareTrace,
    BottomInsulatedWire,
    CanonicalNetlist,
    ComponentInstance,
    DesignConstraints,
    GridPoint,
    NetDef,
    NetNode,
    PlacementItem,
    ProjectDocument,
    RoutingSolution,
    TopInsulatedJumper,
)
from perfpilot.solver import solve_project
from perfpilot.storage import load_project, save_project


def _place(proj: ProjectDocument, refdes: str, origin: GridPoint, rotation: int = 0) -> PlacementItem:
    comp = next(c for c in proj.netlist.components if c.refdes == refdes)
    part = proj.parts[comp.part_def_id]
    fp = proj.footprints[comp.footprint_id]
    vid = comp.preferred_variant_id or fp.mounting_variants[0].variant_id
    variant = next(v for v in fp.mounting_variants if v.variant_id == vid)
    pin_map, body_rects, courtyard = gk.compute_placement_geometry(
        variant=variant,
        origin=origin,
        rotation=rotation,  # type: ignore[arg-type]
        board=proj.board,
        logical_pins=[p.logical_pin for p in part.pins],
    )
    return PlacementItem(
        refdes=refdes,
        variant_id=vid,
        origin=origin,
        rotation=rotation,  # type: ignore[arg-type]
        pin_grid_map=pin_map,
        occupied_body_rects_mm=body_rects,
        occupied_courtyard_mm=courtyard,
        board_access_edge=gk.rotate_side(fp.access_keepout_side, rotation),  # type: ignore[arg-type]
    )


def test_cat1_boundary_2x8cm_edge_and_overhang() -> None:
    """Category 1: 2x8cm tiny board edge placement, access-edge rotation, and 1-grid overhang blocking."""
    board = get_board_preset("perf_2x8cm")
    nl = CanonicalNetlist(
        source_type="manual",
        components=[
            ComponentInstance(
                refdes="J1",
                part_def_id="conn_header_3p",
                footprint_id="header_1x3",
                value="HDR3",
                header_interface_mode="mated_plug",
            ),
            ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="1k"),
            ComponentInstance(refdes="D1", part_def_id="led_generic", footprint_id="led_5mm", value="RED"),
        ],
        nets=[
            NetDef(
                net_id="VCC",
                name="VCC",
                net_class="power",
                nodes=[NetNode(refdes="J1", logical_pin="1"), NetNode(refdes="R1", logical_pin="1")],
                verified_by_user=True,
            ),
            NetDef(
                net_id="LED_A",
                name="LED_A",
                net_class="signal",
                nodes=[NetNode(refdes="R1", logical_pin="2"), NetNode(refdes="D1", logical_pin="1")],
                verified_by_user=True,
            ),
            NetDef(
                net_id="GND",
                name="GND",
                net_class="ground",
                nodes=[NetNode(refdes="J1", logical_pin="3"), NetNode(refdes="D1", logical_pin="2")],
                verified_by_user=True,
            ),
        ],
    )
    parts, fps = resolve_libraries_for_netlist(nl)
    proj = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="cat1-2x8cm",
        name="Cat1 2x8cm Boundary",
        created_at="2026-12-14T12:00:00+08:00",
        updated_at="2026-12-14T12:00:00+08:00",
        board=board,
        netlist=nl,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(),
    )

    # 1. Legal solve on 2x8cm board
    cand = solve_project(proj, strategy_profile="easy_solder", confirm_verified=True)
    assert cand.solve_status == "success"
    assert cand.evaluation.drc_passed is True
    assert cand.evaluation.software_solderable is True

    # 2. Rotation -> board_access_edge consistency
    j1_rot90 = _place(proj, "J1", GridPoint(x=0, y=0), rotation=90)
    expected_edge = gk.rotate_side(fps["header_1x3"].access_keepout_side, 90)
    assert j1_rot90.board_access_edge == expected_edge

    # 3. Out-of-bounds by 1 grid must be 100% blocked
    j1_oob = _place(proj, "J1", GridPoint(x=board.cols - 1, y=0), rotation=0)
    rep_oob = evaluate_candidate(proj, [j1_oob], RoutingSolution())
    assert rep_oob.software_solderable is False
    assert any(v.code == "out_of_bounds" and v.severity == "error" for v in rep_oob.violations)


def test_cat3_cat4_24awg_height_and_valid_ok_crossover() -> None:
    """Categories 3 & 4: 24AWG top jumpers exceeding 2.5mm stack height fail; valid <=2-layer OK crossover passes."""
    proj = get_benchmark_project("T1")
    cand = solve_project(proj, strategy_profile="easy_solder", confirm_verified=True)
    assert cand.solve_status == "success"
    base_score = cand.evaluation.overall_score
    assert base_score is not None

    # 1. Two 1.5mm (24AWG) top jumpers crossing -> 3.0mm > 2.5mm -> insulated_stack_height_exceeded
    heavy_jumpers = cand.routing.model_copy(
        update={
            "physical_segments": [],
            "top_insulated_jumpers": [
                TopInsulatedJumper(
                    jumper_id="jp_24awg_1",
                    net_id="VCC_5V",
                    start_hole=GridPoint(x=10, y=2),
                    end_hole=GridPoint(x=14, y=2),
                    waypoints=[GridPoint(x=10, y=2), GridPoint(x=14, y=2)],
                    wire_outer_diameter_mm=1.5,
                    height_mm=1.5,
                    length_mm=10.16,
                ),
                TopInsulatedJumper(
                    jumper_id="jp_24awg_2",
                    net_id="GND",
                    start_hole=GridPoint(x=12, y=0),
                    end_hole=GridPoint(x=12, y=4),
                    waypoints=[GridPoint(x=12, y=0), GridPoint(x=12, y=4)],
                    wire_outer_diameter_mm=1.5,
                    height_mm=1.5,
                    length_mm=10.16,
                ),
            ],
        }
    )
    rep_tall = evaluate_candidate(proj, cand.placements, heavy_jumpers)
    assert rep_tall.software_solderable is False
    assert any(v.code == "insulated_stack_height_exceeded" for v in rep_tall.violations)

    # 2. Controlled single bottom OK wire (0.55mm <= 1.5mm) crossing an unrelated bare trace passes & lowers score
    ok_cross = cand.routing.model_copy(
        update={
            "physical_segments": [],
            "bottom_bare_traces": [
                *cand.routing.bottom_bare_traces,
                BottomBareTrace(
                    trace_id="tr_extra_vcc",
                    net_id="VCC_5V",
                    start_pad=GridPoint(x=12, y=15),
                    end_pad=GridPoint(x=14, y=15),
                    path_points=[GridPoint(x=12, y=15), GridPoint(x=14, y=15)],
                    routing_method="tinned_copper_wire",
                    trace_width_mm=0.6,
                    wire_diameter_mm=0.6,
                ),
            ],
            "bottom_insulated_wires": [
                BottomInsulatedWire(
                    wire_id="ok_cross_1",
                    net_id="GND",
                    start_pad=GridPoint(x=13, y=14),
                    end_pad=GridPoint(x=13, y=16),
                    waypoints=[GridPoint(x=13, y=14), GridPoint(x=13, y=16)],
                    height_mm=0.55,
                    length_mm=5.08,
                )
            ],
        }
    )
    rep_ok = evaluate_candidate(proj, cand.placements, ok_cross)
    assert rep_ok.drc_passed is True
    assert rep_ok.software_solderable is True
    assert rep_ok.metrics.bottom_ok_wire_count == 1
    assert rep_ok.overall_score is not None and rep_ok.overall_score < base_score


def test_cat6_inherent_adjacent_pins_in_multimeter_checklist() -> None:
    """Category 6: package_inherent_adjacent_pins (info) flows into SolderingGuide.multimeter_checks (must_not_short)."""
    proj = get_benchmark_project("T2_NE555")
    cand = solve_project(proj, strategy_profile="easy_solder", confirm_verified=True)
    assert cand.solve_status == "success"
    adj_info = [
        v
        for v in cand.evaluation.violations
        if v.code == "package_inherent_adjacent_pins" and v.severity == "info" and v.action_level == "advisory"
    ]
    assert len(adj_info) > 0

    proj_with_cand = proj.model_copy(update={"candidates": [cand], "active_candidate_id": cand.candidate_id})
    guide = build_soldering_guide(proj_with_cand, cand.candidate_id)
    must_not_short = [chk for chk in guide.multimeter_checks if chk.check_type == "must_not_short"]
    assert len(must_not_short) >= len(adj_info)


def test_cat8_v1_solver_timeout_and_corrupt_json_fault_injection(tmp_path: Path) -> None:
    """Category 8 (V1.0 scope): tiny timeout_sec never crashes; corrupt JSON fails cleanly without touching valid file."""
    # 1. Very tight solver timeout budget
    proj_t4 = get_benchmark_project("T4")
    cand_to = solve_project(proj_t4, strategy_profile="easy_solder", timeout_sec=0.05, confirm_verified=True)
    assert cand_to.solve_status in ("success", "partial", "failed")
    if cand_to.solve_status != "success":
        assert cand_to.evaluation.software_solderable is False

    # 2. Save valid project, then attempt loading a corrupted JSON file
    proj_t1 = get_benchmark_project("T1")
    valid_path = tmp_path / "valid.perfproj.json"
    save_project(proj_t1, valid_path)
    orig_bytes = valid_path.read_bytes()

    corrupt_path = tmp_path / "corrupt.perfproj.json"
    corrupt_path.write_text("{broken_json: [1, 2", encoding="utf-8")
    with pytest.raises(Exception):
        load_project(corrupt_path)

    assert valid_path.read_bytes() == orig_bytes
