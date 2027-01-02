"""Automated end-to-end tests for perfpilot.solver across T1 ~ T5 benchmarks."""

from __future__ import annotations

import pytest

from perfpilot.benchmarks import build_t4_mixed_signal_board, get_benchmark_project
from perfpilot.models import ProjectDocument
from perfpilot.solver import VerificationGateError, solve_multi_strategy, solve_project


def _attach_and_validate(proj: ProjectDocument, cand) -> ProjectDocument:
    """Verify solved LayoutCandidate passes full ProjectDocument cross-model validation."""
    updated = proj.model_copy(
        update={
            "candidates": [cand],
            "active_candidate_id": cand.candidate_id,
        }
    )
    return ProjectDocument.model_validate(updated.model_dump())


def test_solve_t1_divider_led_success() -> None:
    proj = get_benchmark_project("T1")
    cand = solve_project(proj)
    assert cand.solve_status == "success", cand.evaluation.violations
    assert cand.evaluation.drc_passed is True
    assert cand.evaluation.software_solderable is True
    assert cand.evaluation.solderability_status == "pass_clean"
    assert cand.routing.unrouted_nets == []
    assert cand.evaluation.overall_score is not None and cand.evaluation.overall_score >= 95.0
    assert cand.evaluation.metrics.bottom_ok_wire_count == 0
    assert cand.evaluation.metrics.top_jumper_count == 0
    _attach_and_validate(proj, cand)


def test_solve_t2_ne5532_and_ne555_counterpart() -> None:
    t2 = get_benchmark_project("T2")
    cand_t2 = solve_project(t2)
    assert cand_t2.solve_status == "success", cand_t2.evaluation.violations
    assert cand_t2.evaluation.software_solderable is True
    # Typically 70.83 (ok=2, bd=10); under pytest CPU overhead polish may stop earlier with bd=14~16 (68.33~69.08, ok=2).
    assert cand_t2.evaluation.overall_score is not None and cand_t2.evaluation.overall_score >= 68.0
    assert cand_t2.evaluation.metrics.bottom_ok_wire_count <= 2
    assert cand_t2.evaluation.metrics.max_decoupling_dist_grids <= 1.0
    assert cand_t2.evaluation.metrics.routing_solder_bridge_risk_pairs == 0
    _attach_and_validate(t2, cand_t2)

    t2_555 = get_benchmark_project("T2_NE555")
    cand_555 = solve_project(t2_555)
    assert cand_555.solve_status == "success", cand_555.evaluation.violations
    assert cand_555.evaluation.software_solderable is True
    assert cand_555.evaluation.solderability_status == "pass_clean"
    assert cand_555.evaluation.overall_score is not None and cand_555.evaluation.overall_score >= 80.0
    assert cand_555.evaluation.metrics.bottom_ok_wire_count <= 2
    u1_pl = next(p for p in cand_555.placements if p.refdes == "U1")
    assert u1_pl.pin_swap_map == {}
    _attach_and_validate(t2_555, cand_555)


def test_solve_t3_stm32_oled_system() -> None:
    t3 = get_benchmark_project("T3")
    cand = solve_project(t3)
    assert cand.solve_status == "success", [
        (v.code, v.message) for v in cand.evaluation.violations if v.severity == "error"
    ]
    assert cand.evaluation.software_solderable is True
    assert cand.evaluation.overall_score is not None and cand.evaluation.overall_score >= 60.0
    assert cand.evaluation.metrics.bottom_ok_wire_count <= 4
    assert cand.evaluation.metrics.routing_solder_bridge_risk_pairs == 0
    assert len(cand.placements) == 20
    _attach_and_validate(t3, cand)


def test_solve_t4_mixed_signal_dual_nettie_modes() -> None:
    t4_res = build_t4_mixed_signal_board(net_tie_mode="zero_ohm_resistor")
    cand_res = solve_project(t4_res)
    assert cand_res.solve_status == "success", [
        (v.code, v.message) for v in cand_res.evaluation.violations if v.severity == "error"
    ]
    assert cand_res.evaluation.software_solderable is True
    # Typically 50.42; guard at >= 49.5 to tolerate rare CPU-load deadline cut before R1(+1,0).
    assert cand_res.evaluation.overall_score is not None and cand_res.evaluation.overall_score >= 49.5
    assert cand_res.evaluation.metrics.bottom_ok_wire_count <= 10
    assert cand_res.evaluation.metrics.routing_solder_bridge_risk_pairs == 0
    assert cand_res.routing.net_tie_realizations[0].implementation == "zero_ohm_resistor"
    _attach_and_validate(t4_res, cand_res)

    t4_pad = build_t4_mixed_signal_board(net_tie_mode="single_pad_bridge")
    cand_pad = solve_project(t4_pad)
    assert cand_pad.solve_status == "success", [
        (v.code, v.message) for v in cand_pad.evaluation.violations if v.severity == "error"
    ]
    assert cand_pad.evaluation.software_solderable is True
    assert cand_pad.evaluation.overall_score is not None and cand_pad.evaluation.overall_score >= 50.0
    assert cand_pad.evaluation.metrics.bottom_ok_wire_count <= 10
    assert cand_pad.evaluation.metrics.routing_solder_bridge_risk_pairs == 0
    assert cand_pad.routing.net_tie_realizations[0].implementation == "single_pad_bridge"
    assert cand_pad.routing.net_tie_realizations[0].pad is not None
    _attach_and_validate(t4_pad, cand_pad)


def test_solve_t5_adversarial_locked_conflict_never_passes() -> None:
    t5 = get_benchmark_project("T5")
    cand = solve_project(t5)
    assert cand.solve_status == "failed"
    assert cand.evaluation.software_solderable is False
    assert cand.evaluation.overall_score is None
    assert any(r.code == "locked_conflict" for r in cand.failure_reasons)


def test_solve_t6_adversarial_board_overflow_never_packs_under_socket(tmp_path) -> None:
    from perfpilot.export import ExportBlockedError, export_manufacturing_package

    t6 = get_benchmark_project("T6")
    cand = solve_project(t6, timeout_sec=12.0)
    assert cand.solve_status == "failed"
    assert cand.evaluation.software_solderable is False
    assert cand.evaluation.solderability_status == "blocked_invalid"
    assert cand.evaluation.overall_score is None
    assert any(r.code == "board_overflow" for r in cand.failure_reasons)
    assert any(
        v.code == "open_circuit" and v.severity == "error"
        for v in cand.evaluation.violations
    )

    t6_with_cand = t6.model_copy(
        update={"candidates": [cand], "active_candidate_id": cand.candidate_id}
    )
    out_dir = tmp_path / "t6_out"
    with pytest.raises(ExportBlockedError):
        export_manufacturing_package(t6_with_cand, workspace_root=out_dir)
    written_files = [p for p in out_dir.rglob("*") if p.is_file()] if out_dir.exists() else []
    assert len(written_files) == 0


def test_verification_gate_and_multi_strategy() -> None:
    t1 = get_benchmark_project("T1")
    unverified_nl = t1.netlist.model_copy(deep=True)
    unverified_nl.verification_checklist.power_nets_checked = False
    unverified_proj = t1.model_copy(update={"netlist": unverified_nl})

    with pytest.raises(VerificationGateError):
        solve_project(unverified_proj)

    cand_bypass = solve_project(unverified_proj, confirm_verified=True)
    assert cand_bypass.solve_status == "success"

    multi = solve_multi_strategy(t1)
    assert len(multi) == 3
    assert all(c.solve_status == "success" for c in multi)
    assert [c.strategy_profile for c in multi]  # all 3 ranked cleanly


def test_router_avoids_critical_solder_attachments_when_alternative_exists() -> None:
    """General behavioral test: router prefers branching at an empty pad over creating a 3-attachment critical joint."""
    from perfpilot import geometry_kernel as gk
    from perfpilot.drc.evaluator import evaluate_candidate
    from perfpilot.ingestion import apply_confirm_verified
    from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
    from perfpilot.models.common import SCHEMA_VERSION, GridPoint
    from perfpilot.models.constraints import DesignConstraints
    from perfpilot.models.layout import PlacementItem
    from perfpilot.models.netlist import CanonicalNetlist, ComponentInstance, NetDef, NetNode
    from perfpilot.solver.router import route_board

    board = get_board_preset("perf_5x7cm")
    netlist = apply_confirm_verified(
        CanonicalNetlist(
            source_type="manual",
            components=[
                ComponentInstance(
                    refdes="XA",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="1k",
                    preferred_variant_id="axial_flat_3",
                ),
                ComponentInstance(
                    refdes="XB",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="1k",
                    preferred_variant_id="axial_flat_3",
                ),
                ComponentInstance(
                    refdes="XC",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="1k",
                    preferred_variant_id="axial_flat_3",
                ),
            ],
            nets=[
                NetDef(
                    net_id="BUS_3PIN",
                    name="BUS_3PIN",
                    net_class="signal",
                    nodes=[
                        NetNode(refdes="XA", logical_pin="1"),
                        NetNode(refdes="XB", logical_pin="1"),
                        NetNode(refdes="XC", logical_pin="1"),
                    ],
                    net_status="normal",
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="RET_A",
                    name="RET_A",
                    net_class="signal",
                    nodes=[NetNode(refdes="XA", logical_pin="2")],
                    net_status="single_pin_floating",
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="RET_B",
                    name="RET_B",
                    net_class="signal",
                    nodes=[NetNode(refdes="XB", logical_pin="2")],
                    net_status="single_pin_floating",
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="RET_C",
                    name="RET_C",
                    net_class="signal",
                    nodes=[NetNode(refdes="XC", logical_pin="2")],
                    net_status="single_pin_floating",
                    verified_by_user=True,
                ),
            ],
        )
    )
    parts, fps = resolve_libraries_for_netlist(netlist)
    proj = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="test-crit-att-avoid",
        name="Synthetic 3-pin Bus Critical Attachment Avoidance",
        created_at="2026-12-24T00:00:00+08:00",
        updated_at="2026-12-24T00:00:00+08:00",
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(),
    )

    def _place(refdes: str, origin: GridPoint, rotation: int) -> PlacementItem:
        fp = fps["axial_0.25w"]
        var = next(v for v in fp.mounting_variants if v.variant_id == "axial_flat_3")
        pin_map = {
            p.physical_pin: gk.place_local_pin_to_grid(origin, p.dx, p.dy, rotation)
            for p in var.pins
        }
        body = [gk.transform_local_rect_to_board_mm(r, origin, rotation, board) for r in var.body_rects_mm]
        court = gk.transform_local_rect_to_board_mm(var.courtyard_mm, origin, rotation, board)
        return PlacementItem(
            refdes=refdes,
            variant_id=var.variant_id,
            origin=origin,
            rotation=rotation,
            pin_grid_map=pin_map,
            occupied_body_rects_mm=body,
            occupied_courtyard_mm=court,
        )

    # Pin 1 positions on BUS_3PIN: XA=(2,4), XB=(6,4), XC=(6,8) — open pads exist around (4,4)/(6,6)
    placements = [
        _place("XA", GridPoint(x=2, y=4), 90),
        _place("XB", GridPoint(x=6, y=4), 270),
        _place("XC", GridPoint(x=6, y=8), 90),
    ]
    routing = route_board(proj, placements, strategy_profile="easy_solder")
    report = evaluate_candidate(proj, placements, routing, strategy_profile="easy_solder")

    assert routing.unrouted_nets == []
    assert report.drc_passed is True
    assert report.software_solderable is True
    assert report.metrics.max_solder_joint_attachments < proj.scoring_config.critical_solder_attachments
    assert not any(v.code == "solder_joint_at_limit" for v in report.violations)
    assert report.solderability_status == "pass_clean"


def test_router_exempts_same_comp_adjacent_pins_and_eliminates_bare_bridge_risk() -> None:
    """General behavioral test: same-component adjacent pins fan out cleanly on Layer 0 with zero routing bridge risk."""
    from perfpilot import geometry_kernel as gk
    from perfpilot.drc.evaluator import evaluate_candidate
    from perfpilot.ingestion import apply_confirm_verified
    from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
    from perfpilot.models.common import SCHEMA_VERSION, GridPoint
    from perfpilot.models.constraints import DesignConstraints
    from perfpilot.models.layout import PlacementItem
    from perfpilot.models.netlist import CanonicalNetlist, ComponentInstance, NetDef, NetNode
    from perfpilot.solver.router import route_board

    board = get_board_preset("perf_5x7cm")
    netlist = apply_confirm_verified(
        CanonicalNetlist(
            source_type="manual",
            components=[
                ComponentInstance(
                    refdes="XH1",
                    part_def_id="conn_header_3p",
                    footprint_id="header_1x3",
                    value="1x3",
                    preferred_variant_id="standard",
                    header_interface_mode="mated_plug",
                ),
                ComponentInstance(
                    refdes="XR1",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="1k",
                    preferred_variant_id="axial_flat_3",
                ),
                ComponentInstance(
                    refdes="XR2",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="1k",
                    preferred_variant_id="axial_flat_3",
                ),
                ComponentInstance(
                    refdes="XR3",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="1k",
                    preferred_variant_id="axial_flat_3",
                ),
            ],
            nets=[
                NetDef(
                    net_id="SIG_A",
                    name="SIG_A",
                    net_class="signal",
                    nodes=[NetNode(refdes="XH1", logical_pin="1"), NetNode(refdes="XR1", logical_pin="1")],
                    net_status="normal",
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="SIG_B",
                    name="SIG_B",
                    net_class="signal",
                    nodes=[NetNode(refdes="XH1", logical_pin="2"), NetNode(refdes="XR2", logical_pin="1")],
                    net_status="normal",
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="SIG_C",
                    name="SIG_C",
                    net_class="signal",
                    nodes=[NetNode(refdes="XH1", logical_pin="3"), NetNode(refdes="XR3", logical_pin="1")],
                    net_status="normal",
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="FLOAT_1",
                    name="FLOAT_1",
                    net_class="signal",
                    nodes=[NetNode(refdes="XR1", logical_pin="2")],
                    net_status="single_pin_floating",
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="FLOAT_2",
                    name="FLOAT_2",
                    net_class="signal",
                    nodes=[NetNode(refdes="XR2", logical_pin="2")],
                    net_status="single_pin_floating",
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="FLOAT_3",
                    name="FLOAT_3",
                    net_class="signal",
                    nodes=[NetNode(refdes="XR3", logical_pin="2")],
                    net_status="single_pin_floating",
                    verified_by_user=True,
                ),
            ],
        )
    )
    parts, fps = resolve_libraries_for_netlist(netlist)
    proj = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="test-same-comp-adj-fanout",
        name="Synthetic Same-Component Adjacent Pin Fanout",
        created_at="2026-12-25T00:00:00+08:00",
        updated_at="2026-12-25T00:00:00+08:00",
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(),
    )

    def _place(refdes: str, fp_id: str, var_id: str, origin: GridPoint, rotation: int) -> PlacementItem:
        fp = fps[fp_id]
        var = next(v for v in fp.mounting_variants if v.variant_id == var_id)
        pin_map = {
            p.physical_pin: gk.place_local_pin_to_grid(origin, p.dx, p.dy, rotation)
            for p in var.pins
        }
        body = [gk.transform_local_rect_to_board_mm(r, origin, rotation, board) for r in var.body_rects_mm]
        court = gk.transform_local_rect_to_board_mm(var.courtyard_mm, origin, rotation, board)
        return PlacementItem(
            refdes=refdes,
            variant_id=var.variant_id,
            origin=origin,
            rotation=rotation,
            pin_grid_map=pin_map,
            occupied_body_rects_mm=body,
            occupied_courtyard_mm=court,
        )

    # XH1 pins at (6,4), (7,4), (8,4) — all adjacent on the same component; targets spaced cleanly below
    placements = [
        _place("XH1", "header_1x3", "standard", GridPoint(x=6, y=4), 0),
        _place("XR1", "axial_0.25w", "axial_flat_3", GridPoint(x=3, y=9), 90),
        _place("XR2", "axial_0.25w", "axial_flat_3", GridPoint(x=7, y=9), 90),
        _place("XR3", "axial_0.25w", "axial_flat_3", GridPoint(x=11, y=9), 90),
    ]
    routing = route_board(proj, placements, strategy_profile="easy_solder")
    report = evaluate_candidate(proj, placements, routing, strategy_profile="easy_solder")

    assert routing.unrouted_nets == []
    assert report.drc_passed is True
    assert report.software_solderable is True
    assert report.metrics.routing_solder_bridge_risk_pairs == 0
    assert report.metrics.bottom_ok_wire_count == 0
    assert report.solderability_status == "pass_clean"


def test_router_controlled_ok_wire_fallback_and_forbid_rule() -> None:
    """General behavioral test: cross-component adjacent pins fall back cleanly to OK wires unless forbidden by NetRule."""
    from perfpilot import geometry_kernel as gk
    from perfpilot.drc.evaluator import evaluate_candidate
    from perfpilot.ingestion import apply_confirm_verified
    from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
    from perfpilot.models.common import SCHEMA_VERSION, GridPoint
    from perfpilot.models.constraints import DesignConstraints, NetRule
    from perfpilot.models.layout import PlacementItem
    from perfpilot.models.netlist import CanonicalNetlist, ComponentInstance, NetDef, NetNode
    from perfpilot.solver.router import route_board

    board = get_board_preset("perf_5x7cm")
    netlist = apply_confirm_verified(
        CanonicalNetlist(
            source_type="manual",
            components=[
                ComponentInstance(
                    refdes="XA1",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="1k",
                    preferred_variant_id="axial_flat_3",
                ),
                ComponentInstance(
                    refdes="XA2",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="1k",
                    preferred_variant_id="axial_flat_3",
                ),
                ComponentInstance(
                    refdes="XB1",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="1k",
                    preferred_variant_id="axial_flat_3",
                ),
                ComponentInstance(
                    refdes="XB2",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="1k",
                    preferred_variant_id="axial_flat_3",
                ),
            ],
            nets=[
                NetDef(
                    net_id="NET_L",
                    name="NET_L",
                    net_class="signal",
                    nodes=[NetNode(refdes="XA1", logical_pin="1"), NetNode(refdes="XA2", logical_pin="1")],
                    net_status="normal",
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="NET_R",
                    name="NET_R",
                    net_class="signal",
                    nodes=[NetNode(refdes="XB1", logical_pin="1"), NetNode(refdes="XB2", logical_pin="1")],
                    net_status="normal",
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="FL_A1",
                    name="FL_A1",
                    net_class="signal",
                    nodes=[NetNode(refdes="XA1", logical_pin="2")],
                    net_status="single_pin_floating",
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="FL_A2",
                    name="FL_A2",
                    net_class="signal",
                    nodes=[NetNode(refdes="XA2", logical_pin="2")],
                    net_status="single_pin_floating",
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="FL_B1",
                    name="FL_B1",
                    net_class="signal",
                    nodes=[NetNode(refdes="XB1", logical_pin="2")],
                    net_status="single_pin_floating",
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="FL_B2",
                    name="FL_B2",
                    net_class="signal",
                    nodes=[NetNode(refdes="XB2", logical_pin="2")],
                    net_status="single_pin_floating",
                    verified_by_user=True,
                ),
            ],
        )
    )
    parts, fps = resolve_libraries_for_netlist(netlist)

    def _place(refdes: str, origin: GridPoint, rotation: int) -> PlacementItem:
        fp = fps["axial_0.25w"]
        var = next(v for v in fp.mounting_variants if v.variant_id == "axial_flat_3")
        pin_map = {
            p.physical_pin: gk.place_local_pin_to_grid(origin, p.dx, p.dy, rotation)
            for p in var.pins
        }
        body = [gk.transform_local_rect_to_board_mm(r, origin, rotation, board) for r in var.body_rects_mm]
        court = gk.transform_local_rect_to_board_mm(var.courtyard_mm, origin, rotation, board)
        return PlacementItem(
            refdes=refdes,
            variant_id=var.variant_id,
            origin=origin,
            rotation=rotation,
            pin_grid_map=pin_map,
            occupied_body_rects_mm=body,
            occupied_courtyard_mm=court,
        )

    # XA1.1=(5,5) and XB1.1=(6,5) are pins of DIFFERENT components at Manhattan distance 1 on different nets
    placements = [
        _place("XA1", GridPoint(x=5, y=5), 180),
        _place("XB1", GridPoint(x=6, y=5), 0),
        _place("XA2", GridPoint(x=3, y=10), 90),
        _place("XB2", GridPoint(x=9, y=10), 90),
    ]

    # Case 1: allow_bottom_insulated_wire=True -> controlled OK-wire fallback eliminates cross-component bridge risk
    proj_allow = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="test-ok-fallback-allow",
        name="Synthetic Controlled OK-Wire Fallback",
        created_at="2026-12-25T00:00:00+08:00",
        updated_at="2026-12-25T00:00:00+08:00",
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(),
    )
    rt_allow = route_board(proj_allow, placements, strategy_profile="easy_solder")
    rep_allow = evaluate_candidate(proj_allow, placements, rt_allow, strategy_profile="easy_solder")
    assert rt_allow.unrouted_nets == []
    assert rep_allow.drc_passed is True
    assert rep_allow.software_solderable is True
    assert rep_allow.metrics.routing_solder_bridge_risk_pairs == 0
    assert 1 <= rep_allow.metrics.bottom_ok_wire_count <= 2

    # Case 2: forbid_bottom_ok_wire=True on NET_L -> router strictly honors NetRule (zero OK wires on NET_L)
    proj_forbid = proj_allow.model_copy(
        update={
            "constraints": DesignConstraints(
                net_routing_rules=[NetRule(net_id="NET_L", forbid_bottom_ok_wire=True)]
            )
        }
    )
    rt_forbid = route_board(proj_forbid, placements, strategy_profile="easy_solder")
    rep_forbid = evaluate_candidate(proj_forbid, placements, rt_forbid, strategy_profile="easy_solder")
    assert rt_forbid.unrouted_nets == []
    assert rep_forbid.drc_passed is True
    assert not any(w.net_id == "NET_L" for w in rt_forbid.bottom_insulated_wires)
    assert not any(v.code == "net_forbid_bottom_ok_wire" for v in rep_forbid.violations)


def test_fast_estimate_routing_score_no_dead_zone_and_monotonic() -> None:
    """General behavioral test: high-density fast estimator has no 0-score dead zone and strictly prefers fewer OK/jumpers."""
    from perfpilot.ingestion import apply_confirm_verified
    from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
    from perfpilot.models.common import SCHEMA_VERSION, GridPoint
    from perfpilot.models.constraints import DesignConstraints
    from perfpilot.models.layout import (
        BottomInsulatedWire,
        RoutingSolution,
        TopInsulatedJumper,
        UnroutedNet,
    )
    from perfpilot.models.netlist import CanonicalNetlist, ComponentInstance, NetDef, NetNode
    from perfpilot.solver.engine import _fast_estimate_routing_score

    board = get_board_preset("perf_9x15cm")
    comps = [
        ComponentInstance(
            refdes=f"XR{i}",
            part_def_id="res_generic",
            footprint_id="axial_0.25w",
            value="1k",
            preferred_variant_id="axial_flat_3",
        )
        for i in range(1, 27)
    ]
    nets = [
        NetDef(
            net_id=f"N{i}",
            name=f"N{i}",
            net_class="signal",
            nodes=[
                NetNode(refdes=f"XR{i}", logical_pin="1"),
                NetNode(refdes=f"XR{i + 1}", logical_pin="2"),
            ],
            net_status="normal",
            verified_by_user=True,
        )
        for i in range(1, 26)
    ]
    netlist = apply_confirm_verified(CanonicalNetlist(source_type="manual", components=comps, nets=nets))
    parts, fps = resolve_libraries_for_netlist(netlist)
    proj = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="test-fast-est-monotonic",
        name="Synthetic High-Density Fast Score Monotonicity",
        created_at="2026-12-25T00:00:00+08:00",
        updated_at="2026-12-25T00:00:00+08:00",
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(),
    )

    def _make_rt(n_ok: int, n_jp: int, n_unrouted: int = 0) -> RoutingSolution:
        ok_wires = [
            BottomInsulatedWire(
                wire_id=f"ok_{i}",
                net_id=f"N{(i % 25) + 1}",
                start_pad=GridPoint(x=1, y=1),
                end_pad=GridPoint(x=4, y=1),
                waypoints=[GridPoint(x=1, y=1), GridPoint(x=4, y=1)],
                length_mm=7.62,
            )
            for i in range(n_ok)
        ]
        jumpers = [
            TopInsulatedJumper(
                jumper_id=f"jp_{i}",
                net_id=f"N{(i % 25) + 1}",
                start_hole=GridPoint(x=2, y=2),
                end_hole=GridPoint(x=5, y=2),
                waypoints=[GridPoint(x=2, y=2), GridPoint(x=5, y=2)],
                length_mm=7.62,
            )
            for i in range(n_jp)
        ]
        unrouted = [
            UnroutedNet(net_id=f"N{i + 1}", disconnected_components=[], reason="blocked")
            for i in range(n_unrouted)
        ]
        return RoutingSolution(
            bottom_insulated_wires=ok_wires,
            top_insulated_jumpers=jumpers,
            unrouted_nets=unrouted,
        )

    # Even in the extreme high-OK/high-JP regime (where legacy linear formula clamped to 0.0 dead zone),
    # scores must remain strictly separated and strictly monotonic.
    sc_ok30_jp30 = _fast_estimate_routing_score(proj, [], _make_rt(30, 30), "easy_solder", bridge_risk_pairs=0)
    sc_ok21_jp30 = _fast_estimate_routing_score(proj, [], _make_rt(21, 30), "easy_solder", bridge_risk_pairs=0)
    sc_ok11_jp30 = _fast_estimate_routing_score(proj, [], _make_rt(11, 30), "easy_solder", bridge_risk_pairs=0)
    sc_ok11_jp15 = _fast_estimate_routing_score(proj, [], _make_rt(11, 15), "easy_solder", bridge_risk_pairs=0)
    sc_ok11_br2 = _fast_estimate_routing_score(proj, [], _make_rt(11, 15), "easy_solder", bridge_risk_pairs=2)
    sc_unrouted = _fast_estimate_routing_score(proj, [], _make_rt(11, 15, n_unrouted=1), "easy_solder", bridge_risk_pairs=0)

    assert sc_ok11_jp30 > sc_ok21_jp30 > sc_ok30_jp30
    assert (sc_ok11_jp30 - sc_ok21_jp30) > 5.0
    assert (sc_ok21_jp30 - sc_ok30_jp30) > 5.0
    assert sc_ok11_jp15 > sc_ok11_jp30
    assert sc_ok11_jp15 > sc_ok11_br2
    assert sc_ok11_br2 > sc_unrouted


def test_default_and_compact_strategy_forbid_upright_axial_and_uturn_bent_leads() -> None:
    """General test: default allow_upright_axial=False forbids upright axial variants even in compact mode,
    and bent leads never form U-turn / multi-bend detours."""
    from perfpilot.drc.grid_state import count_path_bends
    from perfpilot.ingestion import apply_confirm_verified
    from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
    from perfpilot.models.common import SCHEMA_VERSION
    from perfpilot.models.constraints import DesignConstraints
    from perfpilot.models.netlist import CanonicalNetlist, ComponentInstance, NetDef, NetNode

    board = get_board_preset("perf_5x7cm")
    netlist = apply_confirm_verified(
        CanonicalNetlist(
            source_type="manual",
            components=[
                ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
                ComponentInstance(refdes="R2", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
                ComponentInstance(
                    refdes="R3",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="1k",
                    preferred_variant_id="axial_upright_2",  # must be overridden to flat when allow_upright_axial=False
                ),
                ComponentInstance(refdes="D1", part_def_id="diode_1n4148", footprint_id="axial_diode_do35", value="1N4148"),
            ],
            nets=[
                NetDef(
                    net_id="VIN",
                    name="VIN",
                    net_class="power",
                    nodes=[NetNode(refdes="R1", logical_pin="1"), NetNode(refdes="R3", logical_pin="1")],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="MID",
                    name="MID",
                    net_class="signal",
                    nodes=[NetNode(refdes="R1", logical_pin="2"), NetNode(refdes="R2", logical_pin="1")],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="OUT",
                    name="OUT",
                    net_class="signal",
                    nodes=[NetNode(refdes="R3", logical_pin="2"), NetNode(refdes="D1", logical_pin="1")],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="GND",
                    name="GND",
                    net_class="ground",
                    nodes=[NetNode(refdes="R2", logical_pin="2"), NetNode(refdes="D1", logical_pin="2")],
                    verified_by_user=True,
                ),
            ],
        )
    )
    parts, fps = resolve_libraries_for_netlist(netlist)
    proj = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="test-no-upright-flat",
        name="Synthetic Flat Axial Enforcement",
        created_at="2026-12-25T00:00:00+08:00",
        updated_at="2026-12-25T00:00:00+08:00",
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(),
    )
    assert proj.constraints.craft_preferences.allow_upright_axial is False

    for strat in ("easy_solder", "compact"):
        cand = solve_project(proj, strategy_profile=strat)  # type: ignore[arg-type]
        assert cand.solve_status == "success", cand.evaluation.violations
        assert cand.evaluation.software_solderable is True
        for pl in cand.placements:
            assert "upright" not in pl.variant_id, f"{pl.refdes} used forbidden upright variant {pl.variant_id}"
            assert pl.variant_id.startswith("axial_flat_")
        for br in cand.routing.bent_lead_bridges:
            md = abs(br.path_points[-1].x - br.path_points[0].x) + abs(br.path_points[-1].y - br.path_points[0].y)
            assert br.bend_length_grids == md, f"Bent lead {br.bridge_id} has non-monotonic detour ({br.bend_length_grids} > {md})"
            assert count_path_bends(br.path_points) <= 1, f"Bent lead {br.bridge_id} has >1 bend"


def test_spacious_large_board_spatial_spread_and_high_wall_compliance() -> None:
    """General test: a spacious large board with >=22 components spreads out across the board (not corner-squeezed)
    while staying 100% compliant with high-wall top rules and zero bridge risk."""
    from perfpilot.ingestion import apply_confirm_verified
    from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
    from perfpilot.models.common import SCHEMA_VERSION
    from perfpilot.models.constraints import DesignConstraints, FunctionalGroup, IsolationRule
    from perfpilot.models.netlist import CanonicalNetlist, ComponentInstance, NetDef, NetNode

    board = get_board_preset("perf_9x15cm")
    comps = [
        ComponentInstance(refdes="XA1", part_def_id="ic_ne5532", footprint_id="dip_8_socket", value="OP1"),
        ComponentInstance(refdes="XA2", part_def_id="ic_ne5532", footprint_id="dip_8_socket", value="OP2"),
        ComponentInstance(refdes="XH1", part_def_id="conn_header_4p", footprint_id="header_1x4", value="IN_HDR", header_interface_mode="mated_plug"),
        ComponentInstance(refdes="XH2", part_def_id="conn_header_4p", footprint_id="header_1x4", value="OUT_HDR", header_interface_mode="mated_plug"),
        *[
            ComponentInstance(refdes=f"XR{i}", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k")
            for i in range(1, 15)
        ],
        *[
            ComponentInstance(refdes=f"XC{i}", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF")
            for i in range(1, 9)
        ],
    ]  # 26 components on 32x54 board
    nets = [
        NetDef(
            net_id="VCC",
            name="VCC",
            net_class="power",
            nodes=[
                NetNode(refdes="XH1", logical_pin="1"),
                NetNode(refdes="XA1", logical_pin="8"),
                NetNode(refdes="XA2", logical_pin="8"),
                NetNode(refdes="XC1", logical_pin="1"),
                NetNode(refdes="XC2", logical_pin="1"),
                NetNode(refdes="XH2", logical_pin="1"),
            ],
            verified_by_user=True,
        ),
        NetDef(
            net_id="GND",
            name="GND",
            net_class="ground",
            nodes=[
                NetNode(refdes="XH1", logical_pin="2"),
                NetNode(refdes="XA1", logical_pin="4"),
                NetNode(refdes="XA2", logical_pin="4"),
                NetNode(refdes="XH2", logical_pin="2"),
                *[NetNode(refdes=f"XC{i}", logical_pin="2") for i in range(1, 9)],
            ],
            verified_by_user=True,
        ),
        NetDef(
            net_id="S1",
            name="S1",
            net_class="analog_sensitive",
            nodes=[NetNode(refdes="XH1", logical_pin="3"), NetNode(refdes="XR1", logical_pin="1")],
            verified_by_user=True,
        ),
        NetDef(
            net_id="S2",
            name="S2",
            net_class="analog_sensitive",
            nodes=[NetNode(refdes="XR1", logical_pin="2"), NetNode(refdes="XR2", logical_pin="1"), NetNode(refdes="XA1", logical_pin="3")],
            verified_by_user=True,
        ),
        NetDef(
            net_id="S3",
            name="S3",
            net_class="analog_sensitive",
            nodes=[NetNode(refdes="XA1", logical_pin="2"), NetNode(refdes="XR2", logical_pin="2"), NetNode(refdes="XR3", logical_pin="1")],
            verified_by_user=True,
        ),
        NetDef(
            net_id="S4",
            name="S4",
            net_class="analog_sensitive",
            nodes=[NetNode(refdes="XA1", logical_pin="1"), NetNode(refdes="XR3", logical_pin="2"), NetNode(refdes="XR4", logical_pin="1"), NetNode(refdes="XC3", logical_pin="1")],
            verified_by_user=True,
        ),
        NetDef(
            net_id="S5",
            name="S5",
            net_class="analog_sensitive",
            nodes=[NetNode(refdes="XR4", logical_pin="2"), NetNode(refdes="XA1", logical_pin="5"), NetNode(refdes="XR5", logical_pin="1")],
            verified_by_user=True,
        ),
        NetDef(
            net_id="S6",
            name="S6",
            net_class="analog_sensitive",
            nodes=[NetNode(refdes="XA1", logical_pin="6"), NetNode(refdes="XR5", logical_pin="2"), NetNode(refdes="XR6", logical_pin="1")],
            verified_by_user=True,
        ),
        NetDef(
            net_id="S7",
            name="S7",
            net_class="analog_sensitive",
            nodes=[NetNode(refdes="XA1", logical_pin="7"), NetNode(refdes="XR6", logical_pin="2"), NetNode(refdes="XR7", logical_pin="1"), NetNode(refdes="XC4", logical_pin="1")],
            verified_by_user=True,
        ),
        NetDef(
            net_id="S8",
            name="S8",
            net_class="signal",
            nodes=[NetNode(refdes="XR7", logical_pin="2"), NetNode(refdes="XA2", logical_pin="3"), NetNode(refdes="XR8", logical_pin="1")],
            verified_by_user=True,
        ),
        NetDef(
            net_id="S9",
            name="S9",
            net_class="signal",
            nodes=[NetNode(refdes="XA2", logical_pin="2"), NetNode(refdes="XR8", logical_pin="2"), NetNode(refdes="XR9", logical_pin="1")],
            verified_by_user=True,
        ),
        NetDef(
            net_id="S10",
            name="S10",
            net_class="signal",
            nodes=[NetNode(refdes="XA2", logical_pin="1"), NetNode(refdes="XR9", logical_pin="2"), NetNode(refdes="XR10", logical_pin="1"), NetNode(refdes="XC5", logical_pin="1")],
            verified_by_user=True,
        ),
        NetDef(
            net_id="S11",
            name="S11",
            net_class="signal",
            nodes=[NetNode(refdes="XR10", logical_pin="2"), NetNode(refdes="XA2", logical_pin="5"), NetNode(refdes="XR11", logical_pin="1")],
            verified_by_user=True,
        ),
        NetDef(
            net_id="S12",
            name="S12",
            net_class="signal",
            nodes=[NetNode(refdes="XA2", logical_pin="6"), NetNode(refdes="XR11", logical_pin="2"), NetNode(refdes="XR12", logical_pin="1")],
            verified_by_user=True,
        ),
        NetDef(
            net_id="S13",
            name="S13",
            net_class="signal",
            nodes=[NetNode(refdes="XA2", logical_pin="7"), NetNode(refdes="XR12", logical_pin="2"), NetNode(refdes="XR13", logical_pin="1"), NetNode(refdes="XC6", logical_pin="1")],
            verified_by_user=True,
        ),
        NetDef(
            net_id="S14",
            name="S14",
            net_class="signal",
            nodes=[NetNode(refdes="XR13", logical_pin="2"), NetNode(refdes="XR14", logical_pin="1"), NetNode(refdes="XH2", logical_pin="3"), NetNode(refdes="XC7", logical_pin="1")],
            verified_by_user=True,
        ),
        NetDef(
            net_id="S15",
            name="S15",
            net_class="signal",
            nodes=[NetNode(refdes="XR14", logical_pin="2"), NetNode(refdes="XH1", logical_pin="4"), NetNode(refdes="XH2", logical_pin="4"), NetNode(refdes="XC8", logical_pin="1")],
            verified_by_user=True,
        ),
    ]
    netlist = apply_confirm_verified(CanonicalNetlist(source_type="manual", components=comps, nets=nets))
    parts, fps = resolve_libraries_for_netlist(netlist)
    proj = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="test-spacious-large-spread",
        name="Synthetic Spacious Large-Board Spread",
        created_at="2026-12-25T00:00:00+08:00",
        updated_at="2026-12-25T00:00:00+08:00",
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(
            functional_groups=[
                FunctionalGroup(group_id="g_stage1", name="Stage 1", domain="analog", member_refdes=["XA1", "XH1"]),
                FunctionalGroup(group_id="g_stage2", name="Stage 2", domain="signal", member_refdes=["XA2", "XH2"]),
            ],
            isolation_rules=[IsolationRule(group_a_id="g_stage1", group_b_id="g_stage2", min_gap_grids=3)],
        ),
    )

    cand = solve_project(proj)
    assert cand.solve_status == "success", [
        (v.code, v.message) for v in cand.evaluation.violations if v.severity == "error"
    ]
    assert cand.evaluation.software_solderable is True
    assert cand.routing.unrouted_nets == []
    assert cand.evaluation.metrics.routing_solder_bridge_risk_pairs == 0
    assert all("upright" not in pl.variant_id for pl in cand.placements)
    assert cand.evaluation.metrics.board_area_utilization >= 0.35
    assert not any(
        v.severity == "error"
        and v.code
        in (
            "jumper_flush_conflict",
            "jumper_adjustable_conflict",
            "clearance_keepout_conflict",
            "insulated_stack_overload",
            "insulated_stack_height_exceeded",
        )
        for v in cand.evaluation.violations
    )


def test_top_jumper_prefers_straight_or_clean_l_bend_over_multi_bend() -> None:
    """General behavioral test: when crossing a bottom barrier on Layer 1, router prefers straight/clean L-bend over multi-bend jogs."""
    from perfpilot import geometry_kernel as gk
    from perfpilot.drc.evaluator import evaluate_candidate
    from perfpilot.ingestion import apply_confirm_verified
    from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
    from perfpilot.models.common import SCHEMA_VERSION, GridPoint
    from perfpilot.models.constraints import DesignConstraints, NetRule
    from perfpilot.models.layout import PlacementItem
    from perfpilot.models.netlist import CanonicalNetlist, ComponentInstance, NetDef, NetNode
    from perfpilot.solver.router import route_board

    board = get_board_preset("perf_5x7cm")
    netlist = apply_confirm_verified(
        CanonicalNetlist(
            source_type="manual",
            components=[
                ComponentInstance(
                    refdes="XW1",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="1k",
                    preferred_variant_id="axial_flat_3",
                ),
                ComponentInstance(
                    refdes="XW2",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="1k",
                    preferred_variant_id="axial_flat_3",
                ),
                ComponentInstance(
                    refdes="XT1",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="1k",
                    preferred_variant_id="axial_flat_3",
                ),
                ComponentInstance(
                    refdes="XT2",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="1k",
                    preferred_variant_id="axial_flat_3",
                ),
            ],
            nets=[
                NetDef(
                    net_id="NET_WALL",
                    name="NET_WALL",
                    net_class="signal",
                    nodes=[NetNode(refdes="XW1", logical_pin="1"), NetNode(refdes="XW2", logical_pin="1")],
                    net_status="normal",
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="NET_TOP",
                    name="NET_TOP",
                    net_class="signal",
                    nodes=[NetNode(refdes="XT1", logical_pin="1"), NetNode(refdes="XT2", logical_pin="1")],
                    net_status="normal",
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="FL_W1",
                    name="FL_W1",
                    net_class="signal",
                    nodes=[NetNode(refdes="XW1", logical_pin="2")],
                    net_status="single_pin_floating",
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="FL_W2",
                    name="FL_W2",
                    net_class="signal",
                    nodes=[NetNode(refdes="XW2", logical_pin="2")],
                    net_status="single_pin_floating",
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="FL_T1",
                    name="FL_T1",
                    net_class="signal",
                    nodes=[NetNode(refdes="XT1", logical_pin="2")],
                    net_status="single_pin_floating",
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="FL_T2",
                    name="FL_T2",
                    net_class="signal",
                    nodes=[NetNode(refdes="XT2", logical_pin="2")],
                    net_status="single_pin_floating",
                    verified_by_user=True,
                ),
            ],
        )
    )
    parts, fps = resolve_libraries_for_netlist(netlist)

    def _place(refdes: str, origin: GridPoint, rotation: int) -> PlacementItem:
        fp = fps["axial_0.25w"]
        var = next(v for v in fp.mounting_variants if v.variant_id == "axial_flat_3")
        pin_map = {
            p.physical_pin: gk.place_local_pin_to_grid(origin, p.dx, p.dy, rotation)
            for p in var.pins
        }
        body = [gk.transform_local_rect_to_board_mm(r, origin, rotation, board) for r in var.body_rects_mm]
        court = gk.transform_local_rect_to_board_mm(var.courtyard_mm, origin, rotation, board)
        return PlacementItem(
            refdes=refdes,
            variant_id=var.variant_id,
            origin=origin,
            rotation=rotation,
            pin_grid_map=pin_map,
            occupied_body_rects_mm=body,
            occupied_courtyard_mm=court,
        )

    # XW1.1=(1,7) and XW2.1=(16,7) form a long horizontal Layer-0 barrier across y=7.
    # XT1.1=(7,4) and XT2.1=(10,10) must cross y=7 via a Layer-1 top jumper.
    placements = [
        _place("XW1", GridPoint(x=1, y=7), 90),
        _place("XW2", GridPoint(x=16, y=7), 90),
        _place("XT1", GridPoint(x=7, y=4), 180),
        _place("XT2", GridPoint(x=10, y=10), 0),
    ]
    proj = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="test-top-jumper-clean-geometry",
        name="Synthetic Top Jumper Straight vs Multi-Bend Preference",
        created_at="2026-12-25T00:00:00+08:00",
        updated_at="2026-12-25T00:00:00+08:00",
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(
            net_routing_rules=[
                NetRule(net_id="NET_WALL", forbid_top_jumper=True, forbid_bottom_ok_wire=True),
                NetRule(net_id="NET_TOP", forbid_bottom_ok_wire=True),
            ]
        ),
    )

    rt = route_board(proj, placements, strategy_profile="easy_solder")
    rep = evaluate_candidate(proj, placements, rt, strategy_profile="easy_solder")
    assert rt.unrouted_nets == []
    assert rep.drc_passed is True
    assert rep.metrics.routing_solder_bridge_risk_pairs == 0
    top_jps = [jp for jp in rt.top_insulated_jumpers if jp.net_id == "NET_TOP"]
    assert len(top_jps) >= 1
    for jp in top_jps:
        # Compress collinear waypoints and verify straight (0 bends) or clean L-bend (1 bend, arms >= 2 grids)
        pts = list(jp.waypoints)
        simp = [pts[0]]
        for idx in range(1, len(pts) - 1):
            a, b, c = simp[-1], pts[idx], pts[idx + 1]
            if (b.x - a.x) * (c.y - b.y) == (b.y - a.y) * (c.x - b.x):
                continue
            simp.append(b)
        simp.append(pts[-1])
        bends = max(0, len(simp) - 2)
        assert bends <= 1, f"Expected straight or single L-bend top jumper, got {bends} bends: {simp}"
        if bends == 1:
            min_arm = min(
                abs(simp[i].x - simp[i - 1].x) + abs(simp[i].y - simp[i - 1].y)
                for i in range(1, len(simp))
            )
            assert min_arm >= 2, f"Expected clean L-bend with arms >= 2 grids, got min_arm={min_arm}: {simp}"


def test_generic_dual_dip_dual_supply_cascade_orientation_and_flow() -> None:
    """Generic 2-DIP dual-supply cascade: uniform DIP orientation, left->right flow, <=2-grid decoupling, 0 bridge."""
    from perfpilot.ingestion import apply_confirm_verified
    from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
    from perfpilot.models.common import SCHEMA_VERSION
    from perfpilot.models.constraints import DesignConstraints, EdgePreference, ProximityRule
    from perfpilot.models.netlist import CanonicalNetlist, ComponentInstance, NetDef, NetNode

    board = get_board_preset("perf_7x9cm")
    netlist = apply_confirm_verified(
        CanonicalNetlist(
            source_type="manual",
            components=[
                ComponentInstance(refdes="IC1", part_def_id="ic_ne5532", footprint_id="dip_8_socket", value="DUAL_OP1"),
                ComponentInstance(refdes="IC2", part_def_id="ic_ne5532", footprint_id="dip_8_socket", value="DUAL_OP2"),
                ComponentInstance(refdes="RS_IN", part_def_id="res_generic", footprint_id="axial_0.25w", preferred_variant_id="axial_flat_3", value="1k"),
                ComponentInstance(refdes="RS_MID", part_def_id="res_generic", footprint_id="axial_0.25w", preferred_variant_id="axial_flat_3", value="4.7k"),
                ComponentInstance(refdes="RP_BIAS", part_def_id="res_generic", footprint_id="axial_0.25w", preferred_variant_id="axial_flat_3", value="100k"),
                ComponentInstance(refdes="RS_OUT", part_def_id="res_generic", footprint_id="axial_0.25w", preferred_variant_id="axial_flat_3", value="100"),
                ComponentInstance(refdes="CD1A", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap"),
                ComponentInstance(refdes="CD1B", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap"),
                ComponentInstance(refdes="CD2A", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap"),
                ComponentInstance(refdes="CD2B", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap"),
                ComponentInstance(refdes="CB_POS", part_def_id="cap_electrolytic", footprint_id="radial_cap_elec_5mm", value="10uF"),
                ComponentInstance(refdes="CB_NEG", part_def_id="cap_electrolytic", footprint_id="radial_cap_elec_5mm", value="10uF"),
                ComponentInstance(refdes="J_SUP", part_def_id="conn_header_3p", footprint_id="header_1x3", value="PWR", role_hint="connector", header_interface_mode="mated_plug"),
                ComponentInstance(refdes="J_SIG_IN", part_def_id="conn_header_2p", footprint_id="header_1x2", value="IN", role_hint="connector", header_interface_mode="mated_plug"),
                ComponentInstance(refdes="J_SIG_OUT", part_def_id="conn_header_2p", footprint_id="header_1x2", value="OUT", role_hint="connector", header_interface_mode="mated_plug"),
            ],
            nets=[
                NetDef(
                    net_id="VDD_POS",
                    name="VDD_POS",
                    net_class="power",
                    nodes=[
                        NetNode(refdes="J_SUP", logical_pin="1"),
                        NetNode(refdes="IC1", logical_pin="8"),
                        NetNode(refdes="IC2", logical_pin="8"),
                        NetNode(refdes="CD1A", logical_pin="1"),
                        NetNode(refdes="CD2A", logical_pin="1"),
                        NetNode(refdes="CB_POS", logical_pin="1"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="VSS_NEG",
                    name="VSS_NEG",
                    net_class="power",
                    nodes=[
                        NetNode(refdes="J_SUP", logical_pin="3"),
                        NetNode(refdes="IC1", logical_pin="4"),
                        NetNode(refdes="IC2", logical_pin="4"),
                        NetNode(refdes="CD1B", logical_pin="1"),
                        NetNode(refdes="CD2B", logical_pin="1"),
                        NetNode(refdes="CB_NEG", logical_pin="2"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="GND_REF",
                    name="GND_REF",
                    net_class="ground",
                    nodes=[
                        NetNode(refdes="J_SUP", logical_pin="2"),
                        NetNode(refdes="J_SIG_IN", logical_pin="2"),
                        NetNode(refdes="J_SIG_OUT", logical_pin="2"),
                        NetNode(refdes="RP_BIAS", logical_pin="2"),
                        NetNode(refdes="CD1A", logical_pin="2"),
                        NetNode(refdes="CD1B", logical_pin="2"),
                        NetNode(refdes="CD2A", logical_pin="2"),
                        NetNode(refdes="CD2B", logical_pin="2"),
                        NetNode(refdes="CB_POS", logical_pin="2"),
                        NetNode(refdes="CB_NEG", logical_pin="1"),
                        NetNode(refdes="IC1", logical_pin="5"),
                        NetNode(refdes="IC2", logical_pin="3"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="S_IN",
                    name="S_IN",
                    net_class="analog_sensitive",
                    nodes=[NetNode(refdes="J_SIG_IN", logical_pin="1"), NetNode(refdes="RS_IN", logical_pin="1")],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="S_STG1_IN",
                    name="S_STG1_IN",
                    net_class="analog_sensitive",
                    nodes=[NetNode(refdes="RS_IN", logical_pin="2"), NetNode(refdes="IC1", logical_pin="3")],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="S_STG1_OUT",
                    name="S_STG1_OUT",
                    net_class="analog_sensitive",
                    nodes=[
                        NetNode(refdes="IC1", logical_pin="1"),
                        NetNode(refdes="IC1", logical_pin="2"),
                        NetNode(refdes="RS_MID", logical_pin="1"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="S_STG1_B",
                    name="S_STG1_B",
                    net_class="signal",
                    nodes=[NetNode(refdes="IC1", logical_pin="6"), NetNode(refdes="IC1", logical_pin="7")],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="S_STG2_IN",
                    name="S_STG2_IN",
                    net_class="analog_sensitive",
                    nodes=[
                        NetNode(refdes="RS_MID", logical_pin="2"),
                        NetNode(refdes="RP_BIAS", logical_pin="1"),
                        NetNode(refdes="IC2", logical_pin="5"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="S_STG2_A",
                    name="S_STG2_A",
                    net_class="signal",
                    nodes=[NetNode(refdes="IC2", logical_pin="1"), NetNode(refdes="IC2", logical_pin="2")],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="S_STG2_OUT",
                    name="S_STG2_OUT",
                    net_class="analog_sensitive",
                    nodes=[
                        NetNode(refdes="IC2", logical_pin="6"),
                        NetNode(refdes="IC2", logical_pin="7"),
                        NetNode(refdes="RS_OUT", logical_pin="1"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="S_OUT",
                    name="S_OUT",
                    net_class="analog_sensitive",
                    nodes=[NetNode(refdes="RS_OUT", logical_pin="2"), NetNode(refdes="J_SIG_OUT", logical_pin="1")],
                    verified_by_user=True,
                ),
            ],
        )
    )
    parts, fps = resolve_libraries_for_netlist(netlist)
    proj = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="test-generic-dual-dip-cascade",
        name="Synthetic 2-DIP Dual-Supply Cascade",
        created_at="2026-12-26T00:00:00+08:00",
        updated_at="2026-12-26T00:00:00+08:00",
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(
            edge_preferences=[
                EdgePreference(refdes="J_SIG_IN", preferred_edge="left", face_outward=True),
                EdgePreference(refdes="J_SIG_OUT", preferred_edge="right", face_outward=True),
                EdgePreference(refdes="J_SUP", preferred_edge="top", face_outward=True),
            ],
            proximity_rules=[
                ProximityRule(source_refdes="CD1A", target_refdes="IC1", target_pins=["8"], max_manhattan_dist=2, source="user", confirmed_by_user=True),
                ProximityRule(source_refdes="CD1B", target_refdes="IC1", target_pins=["4"], max_manhattan_dist=2, source="user", confirmed_by_user=True),
                ProximityRule(source_refdes="CD2A", target_refdes="IC2", target_pins=["8"], max_manhattan_dist=2, source="user", confirmed_by_user=True),
                ProximityRule(source_refdes="CD2B", target_refdes="IC2", target_pins=["4"], max_manhattan_dist=2, source="user", confirmed_by_user=True),
            ],
        ),
    )

    cand = solve_project(proj, strategy_profile="easy_solder", timeout_sec=15.0)
    assert cand.solve_status == "success", cand.evaluation.violations
    assert cand.evaluation.software_solderable is True
    assert cand.routing.unrouted_nets == []
    assert cand.evaluation.metrics.routing_solder_bridge_risk_pairs == 0

    pl_by_ref = {p.refdes: p for p in cand.placements}
    pl1, pl2 = pl_by_ref["IC1"], pl_by_ref["IC2"]
    assert pl1.rotation == pl2.rotation, f"Expected uniform DIP orientation, got IC1={pl1.rotation}, IC2={pl2.rotation}"
    assert pl1.rotation in (90, 270), f"Expected horizontal pin rows along horizontal flow, got rot={pl1.rotation}"

    cx1 = sum(pt.x for pt in pl1.pin_grid_map.values()) / len(pl1.pin_grid_map)
    cx2 = sum(pt.x for pt in pl2.pin_grid_map.values()) / len(pl2.pin_grid_map)
    cy1 = sum(pt.y for pt in pl1.pin_grid_map.values()) / len(pl1.pin_grid_map)
    cy2 = sum(pt.y for pt in pl2.pin_grid_map.values()) / len(pl2.pin_grid_map)
    assert cx1 < cx2, f"Expected monotonic left->right IC flow, got cx1={cx1}, cx2={cx2}"
    assert abs(cy1 - cy2) <= 2.0, f"Expected aligned IC spine, got cy1={cy1}, cy2={cy2}"

    for cap_ref, ic_ref, pin_id in (("CD1A", "IC1", "8"), ("CD1B", "IC1", "4"), ("CD2A", "IC2", "8"), ("CD2B", "IC2", "4")):
        c_pts = list(pl_by_ref[cap_ref].pin_grid_map.values())
        t_pt = pl_by_ref[ic_ref].pin_grid_map[pin_id]
        dist = min(abs(p.x - t_pt.x) + abs(p.y - t_pt.y) for p in c_pts)
        assert dist <= 2, f"Expected decoupling cap {cap_ref} within <=2 grids of {ic_ref}.{pin_id}, got {dist}"

    total_fly = cand.evaluation.metrics.top_jumper_count + cand.evaluation.metrics.bottom_ok_wire_count
    assert cand.evaluation.metrics.bottom_ok_wire_count <= 3, f"Too many bottom OK wires: {cand.evaluation.metrics.bottom_ok_wire_count}"
    assert total_fly <= 10, f"Too many total flying wires: {total_fly}"
    _attach_and_validate(proj, cand)


def test_generic_vertical_flow_axis_cascaded_stage() -> None:
    """Generic vertical-axis board (top->bottom): monotonic vertical stage ordering with zero bridges."""
    from perfpilot.ingestion import apply_confirm_verified
    from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
    from perfpilot.models.common import SCHEMA_VERSION
    from perfpilot.models.constraints import DesignConstraints, EdgePreference
    from perfpilot.models.netlist import CanonicalNetlist, ComponentInstance, NetDef, NetNode

    board = get_board_preset("perf_5x7cm")
    netlist = apply_confirm_verified(
        CanonicalNetlist(
            source_type="manual",
            components=[
                ComponentInstance(refdes="J_TOP", part_def_id="conn_header_2p", footprint_id="header_1x2", value="IN", role_hint="connector", header_interface_mode="mated_plug"),
                ComponentInstance(refdes="R_S1", part_def_id="res_generic", footprint_id="axial_0.25w", preferred_variant_id="axial_flat_3", value="1k"),
                ComponentInstance(refdes="R_S2", part_def_id="res_generic", footprint_id="axial_0.25w", preferred_variant_id="axial_flat_3", value="2.2k"),
                ComponentInstance(refdes="R_SH", part_def_id="res_generic", footprint_id="axial_0.25w", preferred_variant_id="axial_flat_3", value="10k"),
                ComponentInstance(refdes="J_BOT", part_def_id="conn_header_2p", footprint_id="header_1x2", value="OUT", role_hint="connector", header_interface_mode="mated_plug"),
            ],
            nets=[
                NetDef(net_id="V_IN", name="V_IN", net_class="signal", nodes=[NetNode(refdes="J_TOP", logical_pin="1"), NetNode(refdes="R_S1", logical_pin="1")], verified_by_user=True),
                NetDef(net_id="V_MID", name="V_MID", net_class="signal", nodes=[NetNode(refdes="R_S1", logical_pin="2"), NetNode(refdes="R_S2", logical_pin="1"), NetNode(refdes="R_SH", logical_pin="1")], verified_by_user=True),
                NetDef(net_id="V_OUT", name="V_OUT", net_class="signal", nodes=[NetNode(refdes="R_S2", logical_pin="2"), NetNode(refdes="J_BOT", logical_pin="1")], verified_by_user=True),
                NetDef(net_id="GND", name="GND", net_class="ground", nodes=[NetNode(refdes="J_TOP", logical_pin="2"), NetNode(refdes="R_SH", logical_pin="2"), NetNode(refdes="J_BOT", logical_pin="2")], verified_by_user=True),
            ],
        )
    )
    parts, fps = resolve_libraries_for_netlist(netlist)
    proj = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="test-generic-vertical-flow",
        name="Synthetic Vertical Flow Cascade",
        created_at="2026-12-26T00:00:00+08:00",
        updated_at="2026-12-26T00:00:00+08:00",
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(
            edge_preferences=[
                EdgePreference(refdes="J_TOP", preferred_edge="top", face_outward=True),
                EdgePreference(refdes="J_BOT", preferred_edge="bottom", face_outward=True),
            ]
        ),
    )

    cand = solve_project(proj, strategy_profile="easy_solder", timeout_sec=10.0)
    assert cand.solve_status == "success", cand.evaluation.violations
    assert cand.evaluation.software_solderable is True
    assert cand.routing.unrouted_nets == []
    assert cand.evaluation.metrics.routing_solder_bridge_risk_pairs == 0
    pl_by_ref = {p.refdes: p for p in cand.placements}
    cy_top = sum(pt.y for pt in pl_by_ref["J_TOP"].pin_grid_map.values()) / len(pl_by_ref["J_TOP"].pin_grid_map)
    cy_s1 = sum(pt.y for pt in pl_by_ref["R_S1"].pin_grid_map.values()) / len(pl_by_ref["R_S1"].pin_grid_map)
    cy_s2 = sum(pt.y for pt in pl_by_ref["R_S2"].pin_grid_map.values()) / len(pl_by_ref["R_S2"].pin_grid_map)
    cy_bot = sum(pt.y for pt in pl_by_ref["J_BOT"].pin_grid_map.values()) / len(pl_by_ref["J_BOT"].pin_grid_map)
    assert cy_top <= cy_s1 <= cy_s2 <= cy_bot, f"Expected vertical monotonic cascade, got {(cy_top, cy_s1, cy_s2, cy_bot)}"
    _attach_and_validate(proj, cand)


def test_router_straight_bus_trunk_and_zero_micro_stair_bends() -> None:
    """Synthetic multi-node power/ground bus + offset signal nets route as clean low-bend trunks with zero micro-stairs."""
    from perfpilot.drc import evaluate_candidate
    from perfpilot.ingestion import apply_confirm_verified
    from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
    from perfpilot.models.common import GridPoint, SCHEMA_VERSION
    from perfpilot.models.constraints import DesignConstraints
    from perfpilot.models.layout import PlacementItem
    from perfpilot.models.netlist import CanonicalNetlist, ComponentInstance, NetDef, NetNode
    from perfpilot.solver.router import route_board
    from perfpilot import geometry_kernel as gk

    board = get_board_preset("perf_5x7cm")
    netlist = apply_confirm_verified(
        CanonicalNetlist(
            source_type="manual",
            components=[
                ComponentInstance(refdes="J1", part_def_id="conn_header_2p", footprint_id="header_1x2", value="PWR_IN", header_interface_mode="mated_plug"),
                ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", preferred_variant_id="axial_flat_3", value="1k"),
                ComponentInstance(refdes="R2", part_def_id="res_generic", footprint_id="axial_0.25w", preferred_variant_id="axial_flat_3", value="2k"),
                ComponentInstance(refdes="R3", part_def_id="res_generic", footprint_id="axial_0.25w", preferred_variant_id="axial_flat_3", value="4.7k"),
                ComponentInstance(refdes="R4", part_def_id="res_generic", footprint_id="axial_0.25w", preferred_variant_id="axial_flat_3", value="10k"),
                ComponentInstance(refdes="R5", part_def_id="res_generic", footprint_id="axial_0.25w", preferred_variant_id="axial_flat_3", value="10k"),
                ComponentInstance(refdes="J2", part_def_id="conn_header_2p", footprint_id="header_1x2", value="OUT", header_interface_mode="mated_plug"),
            ],
            nets=[
                NetDef(
                    net_id="GND",
                    name="GND",
                    net_class="ground",
                    nodes=[
                        NetNode(refdes="J1", logical_pin="1"),
                        NetNode(refdes="R1", logical_pin="1"),
                        NetNode(refdes="R2", logical_pin="1"),
                        NetNode(refdes="R3", logical_pin="1"),
                        NetNode(refdes="J2", logical_pin="1"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="VCC_5V",
                    name="VCC_5V",
                    net_class="power",
                    nodes=[
                        NetNode(refdes="J1", logical_pin="2"),
                        NetNode(refdes="R4", logical_pin="2"),
                        NetNode(refdes="R5", logical_pin="2"),
                        NetNode(refdes="J2", logical_pin="2"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="SIG_A",
                    name="SIG_A",
                    net_class="signal",
                    nodes=[NetNode(refdes="R1", logical_pin="2"), NetNode(refdes="R4", logical_pin="1")],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="SIG_B",
                    name="SIG_B",
                    net_class="signal",
                    nodes=[NetNode(refdes="R2", logical_pin="2"), NetNode(refdes="R5", logical_pin="1")],
                    verified_by_user=True,
                ),
            ],
        )
    )
    parts, fps = resolve_libraries_for_netlist(netlist)
    proj = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="test-straight-bus-trunk",
        name="Synthetic Straight Bus Trunk",
        created_at="2026-12-26T00:00:00+08:00",
        updated_at="2026-12-26T00:00:00+08:00",
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(),
    )

    def _place(ref: str, ox: int, oy: int, rot: int, vid: str) -> PlacementItem:
        comp = next(c for c in netlist.components if c.refdes == ref)
        fp = fps[comp.footprint_id]
        var = next(v for v in fp.mounting_variants if v.variant_id == vid)
        orig = GridPoint(x=ox, y=oy)
        pmap = {p.physical_pin: gk.place_local_pin_to_grid(orig, p.dx, p.dy, rot) for p in var.pins}
        return PlacementItem(
            refdes=ref,
            variant_id=vid,
            origin=orig,
            rotation=rot,  # type: ignore[arg-type]
            pin_grid_map=pmap,
            occupied_body_rects_mm=[gk.transform_local_rect_to_board_mm(r, orig, rot, board) for r in var.body_rects_mm],
            occupied_courtyard_mm=gk.transform_local_rect_to_board_mm(var.courtyard_mm, orig, rot, board),
            board_access_edge=gk.rotate_side(fp.access_keepout_side, rot),
        )

    placements = [
        _place("J1", 2, 10, 90, "standard"),       # pin1(GND)=(2,10), pin2(VCC)=(2,11)
        _place("R1", 4, 5, 90, "axial_flat_3"),    # pin1(GND)=(4,5), pin2(SIG_A)=(4,8)
        _place("R2", 8, 6, 90, "axial_flat_3"),    # pin1(GND)=(8,6), pin2(SIG_B)=(8,9)
        _place("R3", 12, 5, 90, "axial_flat_3"),   # pin1(GND)=(12,5)
        _place("R4", 6, 13, 90, "axial_flat_3"),   # pin1(SIG_A)=(6,13), pin2(VCC)=(6,16)
        _place("R5", 10, 12, 90, "axial_flat_3"),  # pin1(SIG_B)=(10,12), pin2(VCC)=(10,15)
        _place("J2", 15, 10, 90, "standard"),      # pin1(GND)=(15,10), pin2(VCC)=(15,11)
    ]

    rt = route_board(proj, placements, strategy_profile="easy_solder", max_rr_rounds=6)
    ev = evaluate_candidate(proj, placements, rt, strategy_profile="easy_solder")
    assert rt.unrouted_nets == []
    assert ev.software_solderable is True
    assert ev.metrics.routing_solder_bridge_risk_pairs == 0
    assert ev.metrics.top_jumper_count == 0
    assert ev.metrics.bottom_ok_wire_count == 0

    total_bends = 0
    micro_stairs = 0
    max_seg_bends = 0
    for tr in rt.bottom_bare_traces:
        pts = tr.path_points
        arms = [abs(pts[i].x - pts[i - 1].x) + abs(pts[i].y - pts[i - 1].y) for i in range(1, len(pts))]
        bends = max(0, len(arms) - 1)
        total_bends += bends
        max_seg_bends = max(max_seg_bends, bends)
        micro_stairs += sum(1 for k in range(1, len(arms) - 1) if arms[k] <= 1)

    assert micro_stairs == 0, f"Unexpected 1-grid micro-stair bends on synthetic trunk board: {rt.bottom_bare_traces}"
    assert total_bends <= 10, f"Expected low-bend straight trunk routing (<=10 bends), got {total_bends}"
    assert max_seg_bends <= 2, f"Expected no trace with >=3 bends on clean trunk board, got max={max_seg_bends}"


def test_dip8_four_distinct_side_nets_solves_zero_jumpers_zero_ok_zero_bridge_risk() -> None:
    """Synthetic small board with a DIP-8 having 4 distinct nets on one side solves cleanly with 0 jp, 0 ok, 0 br."""
    from perfpilot.ingestion import apply_confirm_verified
    from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
    from perfpilot.models.common import SCHEMA_VERSION
    from perfpilot.models.constraints import DesignConstraints
    from perfpilot.models.netlist import CanonicalNetlist, ComponentInstance, NetDef, NetNode

    board = get_board_preset("perf_5x7cm")
    netlist = apply_confirm_verified(
        CanonicalNetlist(
            source_type="manual",
            components=[
                ComponentInstance(refdes="U1", part_def_id="ic_ne555", footprint_id="dip_8_socket", value="DIP8_TEST"),
                ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="1k"),
                ComponentInstance(refdes="R2", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
                ComponentInstance(refdes="R3", part_def_id="res_generic", footprint_id="axial_0.25w", value="4.7k"),
                ComponentInstance(refdes="R4", part_def_id="res_generic", footprint_id="axial_0.25w", value="2.2k"),
                ComponentInstance(refdes="C1", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF"),
                ComponentInstance(refdes="J1", part_def_id="conn_header_2p", footprint_id="header_1x2", value="PWR", role_hint="connector", header_interface_mode="mated_plug"),
            ],
            nets=[
                # Pins 1, 2, 3, 4 on the same side of DIP-8 belong to 4 distinct nets: GND, TRIG_N, OUT_N, VCC_5V
                NetDef(
                    net_id="GND",
                    name="GND",
                    net_class="ground",
                    nodes=[
                        NetNode(refdes="J1", logical_pin="2"),
                        NetNode(refdes="U1", logical_pin="1"),
                        NetNode(refdes="C1", logical_pin="2"),
                        NetNode(refdes="R4", logical_pin="2"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="VCC_5V",
                    name="VCC_5V",
                    net_class="power",
                    nodes=[
                        NetNode(refdes="J1", logical_pin="1"),
                        NetNode(refdes="U1", logical_pin="4"),
                        NetNode(refdes="U1", logical_pin="8"),
                        NetNode(refdes="R1", logical_pin="1"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="TRIG_N",
                    name="TRIG_N",
                    net_class="signal",
                    nodes=[
                        NetNode(refdes="U1", logical_pin="2"),
                        NetNode(refdes="U1", logical_pin="6"),
                        NetNode(refdes="R2", logical_pin="2"),
                        NetNode(refdes="C1", logical_pin="1"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="OUT_N",
                    name="OUT_N",
                    net_class="signal",
                    nodes=[
                        NetNode(refdes="U1", logical_pin="3"),
                        NetNode(refdes="R3", logical_pin="1"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="LOAD_N",
                    name="LOAD_N",
                    net_class="signal",
                    nodes=[
                        NetNode(refdes="R3", logical_pin="2"),
                        NetNode(refdes="R4", logical_pin="1"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="DIS_N",
                    name="DIS_N",
                    net_class="signal",
                    nodes=[
                        NetNode(refdes="U1", logical_pin="7"),
                        NetNode(refdes="R1", logical_pin="2"),
                        NetNode(refdes="R2", logical_pin="1"),
                    ],
                    verified_by_user=True,
                ),
            ],
        )
    )
    parts, fps = resolve_libraries_for_netlist(netlist)
    proj = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="test-dip8-4side-nets",
        name="Synthetic DIP-8 4-Distinct-Side-Nets",
        created_at="2026-12-29T00:00:00+08:00",
        updated_at="2026-12-29T00:00:00+08:00",
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(),
    )

    cand = solve_project(proj, strategy_profile="easy_solder", timeout_sec=15.0)
    assert cand.solve_status == "success", cand.evaluation.violations
    assert cand.routing.unrouted_nets == []
    assert cand.evaluation.software_solderable is True
    assert cand.evaluation.metrics.routing_solder_bridge_risk_pairs == 0
    assert cand.evaluation.metrics.top_jumper_count == 0
    assert cand.evaluation.metrics.bottom_ok_wire_count == 0
    _attach_and_validate(proj, cand)


def test_solver_enforces_bare_header_7_62mm_clearance_on_same_edge() -> None:
    """Solver places different-net bare_clip headers on the same edge with >= 2 empty holes (Chebyshev >= 3)."""
    from perfpilot.ingestion import apply_confirm_verified
    from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
    from perfpilot.models.common import SCHEMA_VERSION
    from perfpilot.models.constraints import DesignConstraints, EdgePreference
    from perfpilot.models.netlist import CanonicalNetlist, ComponentInstance, NetDef, NetNode

    board = get_board_preset("perf_5x7cm")
    nl = apply_confirm_verified(
        CanonicalNetlist(
            source_type="manual",
            components=[
                ComponentInstance(refdes="J_PWR_VCC", part_def_id="conn_header_1p", footprint_id="header_1x1", value="5V", role_hint="connector"),
                ComponentInstance(refdes="J_PWR_GND", part_def_id="conn_header_1p", footprint_id="header_1x1", value="GND", role_hint="connector"),
                ComponentInstance(refdes="J_SIG_OUT", part_def_id="conn_header_1p", footprint_id="header_1x1", value="OUT", role_hint="connector"),
                ComponentInstance(refdes="J_OUT_GND", part_def_id="conn_header_1p", footprint_id="header_1x1", value="GND", role_hint="connector"),
                ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="1k"),
                ComponentInstance(refdes="R2", part_def_id="res_generic", footprint_id="axial_0.25w", value="2k"),
                ComponentInstance(refdes="D1", part_def_id="led_generic", footprint_id="led_5mm", value="RED"),
            ],
            nets=[
                NetDef(net_id="VCC_5V", name="VCC_5V", net_class="power", nodes=[NetNode(refdes="J_PWR_VCC", logical_pin="1"), NetNode(refdes="R1", logical_pin="1")], verified_by_user=True),
                NetDef(net_id="OUT", name="OUT", net_class="signal", nodes=[NetNode(refdes="R1", logical_pin="2"), NetNode(refdes="R2", logical_pin="1"), NetNode(refdes="J_SIG_OUT", logical_pin="1")], verified_by_user=True),
                NetDef(net_id="LED_A", name="LED_A", net_class="signal", nodes=[NetNode(refdes="R2", logical_pin="2"), NetNode(refdes="D1", logical_pin="1")], verified_by_user=True),
                NetDef(net_id="GND", name="GND", net_class="ground", nodes=[NetNode(refdes="J_PWR_GND", logical_pin="1"), NetNode(refdes="J_OUT_GND", logical_pin="1"), NetNode(refdes="D1", logical_pin="2")], verified_by_user=True),
            ],
        )
    )
    parts, fps = resolve_libraries_for_netlist(nl)
    proj = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="test-bare-hdr-clearance-solve",
        name="Bare Header 7.62mm Clearance Solve",
        created_at="2026-12-29T00:00:00+08:00",
        updated_at="2026-12-29T00:00:00+08:00",
        board=board,
        netlist=nl,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(
            edge_preferences=[
                EdgePreference(refdes="J_PWR_VCC", preferred_edge="left", face_outward=True),
                EdgePreference(refdes="J_PWR_GND", preferred_edge="left", face_outward=True),
                EdgePreference(refdes="J_SIG_OUT", preferred_edge="right", face_outward=True),
                EdgePreference(refdes="J_OUT_GND", preferred_edge="right", face_outward=True),
            ]
        ),
    )

    cand = solve_project(proj, strategy_profile="easy_solder", timeout_sec=10.0)
    assert cand.solve_status == "success", cand.evaluation.violations
    assert cand.evaluation.software_solderable is True
    assert not any(v.code.startswith("bare_header_") for v in cand.evaluation.violations)

    pl_by_ref = {p.refdes: p for p in cand.placements}
    hdr_nets = {
        "J_PWR_VCC": "VCC_5V",
        "J_PWR_GND": "GND",
        "J_SIG_OUT": "OUT",
        "J_OUT_GND": "GND",
    }
    hdr_refs = list(hdr_nets.keys())
    for i in range(len(hdr_refs)):
        for j in range(i + 1, len(hdr_refs)):
            ra, rb = hdr_refs[i], hdr_refs[j]
            if hdr_nets[ra] == hdr_nets[rb]:
                continue
            pa = pl_by_ref[ra].pin_grid_map["1"]
            pb = pl_by_ref[rb].pin_grid_map["1"]
            cheb = max(abs(pa.x - pb.x), abs(pa.y - pb.y))
            assert cheb >= 3, f"{ra}({pa}) vs {rb}({pb}) Chebyshev={cheb} < 3"
    _attach_and_validate(proj, cand)


def test_split_bare_header_siblings_stay_paired_within_soft_band_and_safe_clearance() -> None:
    """Split bare_clip header siblings keep >= 3-grid diff-net clearance and <= 5-grid MST soft pairing."""
    from perfpilot.ingestion import apply_confirm_verified, build_project_document, import_json_netlist
    from perfpilot.library import get_board_preset

    payload = {
        "source_type": "manual",
        "components": [
            {"refdes": "U1", "part_def_id": "ic_lm358", "footprint_id": "dip_8_socket", "value": "LM358", "role_hint": "opamp"},
            {"refdes": "R1", "part_def_id": "res_generic", "footprint_id": "axial_0.25w", "value": "10k"},
            {"refdes": "R2", "part_def_id": "res_generic", "footprint_id": "axial_0.25w", "value": "10k"},
            {"refdes": "R3", "part_def_id": "res_generic", "footprint_id": "axial_0.25w", "value": "1k"},
            {"refdes": "R4", "part_def_id": "res_generic", "footprint_id": "axial_0.25w", "value": "10k"},
            {"refdes": "C1", "part_def_id": "cap_ceramic", "footprint_id": "radial_cap_ceramic", "value": "100nF"},
            {"refdes": "C2", "part_def_id": "cap_ceramic", "footprint_id": "radial_cap_ceramic", "value": "100nF"},
            {"refdes": "J_PWR", "part_def_id": "conn_header_3p", "footprint_id": "header_1x3", "value": "DUAL_PWR", "role_hint": "connector"},
            {"refdes": "J_IN", "part_def_id": "conn_header_2p", "footprint_id": "header_1x2", "value": "SIG_IN", "role_hint": "connector"},
            {"refdes": "J_OUT", "part_def_id": "conn_header_2p", "footprint_id": "header_1x2", "value": "SIG_OUT", "role_hint": "connector"},
        ],
        "nets": [
            {"net_id": "VCC_12V", "name": "VCC_12V", "net_class": "power", "nodes": [{"refdes": "J_PWR", "logical_pin": "1"}, {"refdes": "U1", "logical_pin": "8"}, {"refdes": "C1", "logical_pin": "1"}]},
            {"net_id": "VEE_N12V", "name": "VEE_N12V", "net_class": "power", "nodes": [{"refdes": "J_PWR", "logical_pin": "3"}, {"refdes": "U1", "logical_pin": "4"}, {"refdes": "C2", "logical_pin": "1"}]},
            {"net_id": "GND", "name": "GND", "net_class": "ground", "nodes": [{"refdes": "J_PWR", "logical_pin": "2"}, {"refdes": "J_IN", "logical_pin": "2"}, {"refdes": "J_OUT", "logical_pin": "2"}, {"refdes": "C1", "logical_pin": "2"}, {"refdes": "C2", "logical_pin": "2"}, {"refdes": "R1", "logical_pin": "2"}, {"refdes": "R4", "logical_pin": "2"}]},
            {"net_id": "VIN", "name": "VIN", "net_class": "analog_sensitive", "nodes": [{"refdes": "J_IN", "logical_pin": "1"}, {"refdes": "U1", "logical_pin": "3"}]},
            {"net_id": "FB", "name": "FB", "net_class": "analog_sensitive", "nodes": [{"refdes": "U1", "logical_pin": "2"}, {"refdes": "R1", "logical_pin": "1"}, {"refdes": "R2", "logical_pin": "1"}]},
            {"net_id": "MID", "name": "MID", "net_class": "analog_sensitive", "nodes": [{"refdes": "U1", "logical_pin": "1"}, {"refdes": "R2", "logical_pin": "2"}, {"refdes": "U1", "logical_pin": "5"}]},
            {"net_id": "BUF_OUT", "name": "BUF_OUT", "net_class": "signal", "nodes": [{"refdes": "U1", "logical_pin": "6"}, {"refdes": "U1", "logical_pin": "7"}, {"refdes": "R3", "logical_pin": "1"}]},
            {"net_id": "VOUT", "name": "VOUT", "net_class": "signal", "nodes": [{"refdes": "R3", "logical_pin": "2"}, {"refdes": "R4", "logical_pin": "1"}, {"refdes": "J_OUT", "logical_pin": "1"}]},
        ],
        "constraints": {
            "edge_preferences": [
                {"refdes": "J_PWR", "preferred_edge": "top", "face_outward": True},
                {"refdes": "J_IN", "preferred_edge": "left", "face_outward": True},
                {"refdes": "J_OUT", "preferred_edge": "right", "face_outward": True},
            ]
        },
    }

    ing = import_json_netlist(payload, split_bare_headers=True)
    ing.netlist = apply_confirm_verified(ing.netlist)
    proj = build_project_document(
        ing,
        get_board_preset("perf_7x9cm"),
        name="Split Bare Header Sibling Pairing",
        project_id="test-split-bare-header-pairing",
    )

    cand = solve_project(proj, strategy_profile="easy_solder", timeout_sec=12.0)
    assert cand.solve_status == "success", cand.evaluation.violations
    assert cand.evaluation.software_solderable is True
    assert not any(v.code.startswith("bare_header_") for v in cand.evaluation.violations)

    pl_by_ref = {p.refdes: p for p in cand.placements}
    pin_net = {
        (n.refdes, n.logical_pin): net.net_id
        for net in proj.netlist.nets
        for n in net.nodes
    }

    bare_headers = [
        c for c in proj.netlist.components
        if proj.footprints[c.footprint_id].category == "header" and c.header_interface_mode == "bare_clip"
    ]
    for i in range(len(bare_headers)):
        ca = bare_headers[i]
        for j in range(i + 1, len(bare_headers)):
            cb = bare_headers[j]
            for lpa, pa in pl_by_ref[ca.refdes].pin_grid_map.items():
                na = pin_net.get((ca.refdes, lpa))
                if na is None:
                    continue
                for lpb, pb in pl_by_ref[cb.refdes].pin_grid_map.items():
                    nb = pin_net.get((cb.refdes, lpb))
                    if nb is None or nb == na:
                        continue
                    cheb = max(abs(pa.x - pb.x), abs(pa.y - pb.y))
                    assert cheb >= 3, f"{ca.refdes}.{lpa}({pa}) vs {cb.refdes}.{lpb}({pb}) cheb={cheb} < 3"

    groups: dict[str, list[str]] = {}
    for c in bare_headers:
        if c.header_group_id:
            groups.setdefault(c.header_group_id, []).append(c.refdes)
    assert set(groups.keys()) == {"J_IN", "J_OUT", "J_PWR"}

    for gid, refs in groups.items():
        assert len(refs) >= 2
        in_mst = {refs[0]}
        mst_edges: list[tuple[str, str, int]] = []
        while len(in_mst) < len(refs):
            best: tuple[int, str, str] | None = None
            for u in in_mst:
                for v in refs:
                    if v in in_mst:
                        continue
                    d = min(
                        abs(pa.x - pb.x) + abs(pa.y - pb.y)
                        for pa in pl_by_ref[u].pin_grid_map.values()
                        for pb in pl_by_ref[v].pin_grid_map.values()
                    )
                    if best is None or d < best[0]:
                        best = (d, u, v)
            assert best is not None
            mst_edges.append((best[1], best[2], best[0]))
            in_mst.add(best[2])
        max_edge = max(e[2] for e in mst_edges)
        assert max_edge <= 5, f"Sibling header group {gid} MST max edge {max_edge} > 5: {mst_edges}"

    _attach_and_validate(proj, cand)


def _build_manual_placement_item(
    proj: ProjectDocument,
    refdes: str,
    ox: int,
    oy: int,
    rotation: int = 0,
    is_locked: bool = False,
):
    from perfpilot import geometry_kernel as gk
    from perfpilot.models.common import GridPoint
    from perfpilot.models.layout import PlacementItem

    comp = next(c for c in proj.netlist.components if c.refdes == refdes)
    part = proj.parts[comp.part_def_id]
    fp = proj.footprints[comp.footprint_id]
    var = fp.mounting_variants[0]
    orig = GridPoint(x=ox, y=oy)
    phys_pts = {
        p.physical_pin: gk.place_local_pin_to_grid(orig, p.dx, p.dy, rotation)
        for p in var.pins
    }
    p_map = {p.logical_pin: phys_pts[p.logical_pin] for p in part.pins}
    body_rects = [
        gk.transform_local_rect_to_board_mm(r, orig, rotation, proj.board)
        for r in var.body_rects_mm
    ]
    court = gk.transform_local_rect_to_board_mm(var.courtyard_mm, orig, rotation, proj.board)
    return PlacementItem(
        refdes=refdes,
        variant_id=var.variant_id,
        origin=orig,
        rotation=rotation,
        pin_swap_map={},
        pin_grid_map=p_map,
        occupied_body_rects_mm=body_rects,
        occupied_courtyard_mm=court,
        board_access_edge=gk.rotate_side(fp.access_keepout_side, rotation),
        is_locked=is_locked,
    )


def _make_polish_split_header_project(project_id: str) -> ProjectDocument:
    from perfpilot.ingestion import apply_confirm_verified
    from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
    from perfpilot.models.common import SCHEMA_VERSION
    from perfpilot.models.constraints import DesignConstraints, EdgePreference, LockedPlacement
    from perfpilot.models.netlist import CanonicalNetlist, ComponentInstance, NetDef, NetNode

    board = get_board_preset("perf_5x7cm")
    nl = apply_confirm_verified(
        CanonicalNetlist(
            source_type="manual",
            components=[
                ComponentInstance(
                    refdes="J_BUS_1",
                    part_def_id="conn_header_1p",
                    footprint_id="header_1x1",
                    value="SIG_A",
                    role_hint="connector",
                    header_interface_mode="bare_clip",
                    header_group_id="J_BUS",
                ),
                ComponentInstance(
                    refdes="J_BUS_2",
                    part_def_id="conn_header_1p",
                    footprint_id="header_1x1",
                    value="GND",
                    role_hint="connector",
                    header_interface_mode="bare_clip",
                    header_group_id="J_BUS",
                ),
                ComponentInstance(
                    refdes="R1",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="1k",
                ),
                ComponentInstance(
                    refdes="R2",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="1k",
                ),
            ],
            nets=[
                NetDef(
                    net_id="SIG_A",
                    name="SIG_A",
                    net_class="signal",
                    nodes=[
                        NetNode(refdes="J_BUS_1", logical_pin="1"),
                        NetNode(refdes="R1", logical_pin="1"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="MID",
                    name="MID",
                    net_class="signal",
                    nodes=[
                        NetNode(refdes="R1", logical_pin="2"),
                        NetNode(refdes="R2", logical_pin="1"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="GND",
                    name="GND",
                    net_class="ground",
                    nodes=[
                        NetNode(refdes="J_BUS_2", logical_pin="1"),
                        NetNode(refdes="R2", logical_pin="2"),
                    ],
                    verified_by_user=True,
                ),
            ],
        )
    )
    parts, fps = resolve_libraries_for_netlist(nl)
    res_var_id = fps["axial_0.25w"].mounting_variants[0].variant_id
    return ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id=project_id,
        name=project_id,
        created_at="2027-01-01T00:00:00+08:00",
        updated_at="2027-01-01T00:00:00+08:00",
        board=board,
        netlist=nl,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(
            edge_preferences=[
                EdgePreference(refdes="J_BUS_1", preferred_edge="left", face_outward=True),
                EdgePreference(refdes="J_BUS_2", preferred_edge="left", face_outward=True),
            ],
            locked_placements=[
                LockedPlacement(refdes="R1", variant_id=res_var_id, origin={"x": 5, "y": 4}, rotation=0),
                LockedPlacement(refdes="R2", variant_id=res_var_id, origin={"x": 5, "y": 15}, rotation=0),
            ],
        ),
    )


def test_polish_preserves_split_bare_header_sibling_soft_band() -> None:
    """_polish_placement_by_routing must not pull paired split bare_clip headers beyond 5 grids."""
    import time

    from perfpilot.solver.engine import (
        _bare_header_sibling_groups,
        _group_mst_stats,
        _make_candidate,
        _polish_placement_by_routing,
    )
    from perfpilot.solver.router import route_board

    proj = _make_polish_split_header_project("test-polish-keep-bare-hdr-band")
    # Initial siblings at (1, 4) and (1, 8): MST edge = 4 <= 5, while R2 at y=15 pulls J_BUS_2 downward.
    base_pls = [
        _build_manual_placement_item(proj, "J_BUS_1", 1, 4),
        _build_manual_placement_item(proj, "J_BUS_2", 1, 8),
        _build_manual_placement_item(proj, "R1", 5, 4, is_locked=True),
        _build_manual_placement_item(proj, "R2", 5, 15, is_locked=True),
    ]
    base_rt = route_board(proj, base_pls, strategy_profile="easy_solder", seed=42, max_rr_rounds=3)
    assert not base_rt.unrouted_nets
    base_cand = _make_candidate(
        project=proj,
        candidate_id="cand_base",
        strategy_profile="easy_solder",
        solve_status="success",
        placements=base_pls,
        routing=base_rt,
        failure_reasons=[],
    )
    assert base_cand.evaluation.software_solderable is True

    polished = _polish_placement_by_routing(
        project=proj,
        base_cand=base_cand,
        strategy_profile="easy_solder",
        seed=42,
        hard_deadline=time.monotonic() + 8.0,
    )
    final_cand = polished if polished is not None else base_cand
    assert final_cand.evaluation.software_solderable is True
    assert not any(v.code.startswith("bare_header_") for v in final_cand.evaluation.violations)

    pl_by_ref = {p.refdes: p for p in final_cand.placements}
    edge_pref_map = {ep.refdes: ep for ep in proj.constraints.edge_preferences}
    groups = _bare_header_sibling_groups(proj)
    assert groups == {"J_BUS": ["J_BUS_1", "J_BUS_2"]}
    max_edge, ex5, _, _, _ = _group_mst_stats(groups["J_BUS"], pl_by_ref, edge_pref_map)
    assert max_edge <= 5, f"Polish pulled split bare headers apart: max_edge={max_edge}"
    assert ex5 == 0

    p1 = pl_by_ref["J_BUS_1"].pin_grid_map["1"]
    p2 = pl_by_ref["J_BUS_2"].pin_grid_map["1"]
    cheb = max(abs(p1.x - p2.x), abs(p1.y - p2.y))
    assert cheb >= 3, f"Different-net bare headers Chebyshev={cheb} < 3"


def test_polish_pulls_back_stretched_split_bare_header_siblings() -> None:
    """_polish_placement_by_routing actively pulls stretched (>= 8 grids) split bare_clip headers back into <= 5 grids."""
    import time

    from perfpilot.solver.engine import (
        _bare_header_sibling_groups,
        _group_mst_stats,
        _make_candidate,
        _polish_placement_by_routing,
    )
    from perfpilot.solver.router import route_board

    proj = _make_polish_split_header_project("test-polish-pullback-bare-hdr")
    # Initial siblings stretched along left edge: (1, 4) vs (1, 14) -> Manhattan = 10 >= 8.
    base_pls = [
        _build_manual_placement_item(proj, "J_BUS_1", 1, 4),
        _build_manual_placement_item(proj, "J_BUS_2", 1, 14),
        _build_manual_placement_item(proj, "R1", 5, 4, is_locked=True),
        _build_manual_placement_item(proj, "R2", 5, 15, is_locked=True),
    ]
    base_rt = route_board(proj, base_pls, strategy_profile="easy_solder", seed=42, max_rr_rounds=3)
    assert not base_rt.unrouted_nets
    base_cand = _make_candidate(
        project=proj,
        candidate_id="cand_base",
        strategy_profile="easy_solder",
        solve_status="success",
        placements=base_pls,
        routing=base_rt,
        failure_reasons=[],
    )
    assert base_cand.evaluation.software_solderable is True

    edge_pref_map = {ep.refdes: ep for ep in proj.constraints.edge_preferences}
    groups = _bare_header_sibling_groups(proj)
    init_max_edge, init_ex5, _, _, _ = _group_mst_stats(
        groups["J_BUS"], {p.refdes: p for p in base_cand.placements}, edge_pref_map
    )
    assert init_max_edge >= 8 and init_ex5 >= 3

    polished = _polish_placement_by_routing(
        project=proj,
        base_cand=base_cand,
        strategy_profile="easy_solder",
        seed=42,
        hard_deadline=time.monotonic() + 8.0,
    )
    assert polished is not None, "Expected polish to return an improved pulled-back candidate"
    assert polished.evaluation.software_solderable is True
    assert not any(v.code.startswith("bare_header_") for v in polished.evaluation.violations)

    pl_by_ref = {p.refdes: p for p in polished.placements}
    max_edge, ex5, _, _, _ = _group_mst_stats(groups["J_BUS"], pl_by_ref, edge_pref_map)
    assert max_edge <= 5, f"Expected pulled-back MST max_edge <= 5, got {max_edge}"
    assert ex5 == 0

    p1 = pl_by_ref["J_BUS_1"].pin_grid_map["1"]
    p2 = pl_by_ref["J_BUS_2"].pin_grid_map["1"]
    cheb = max(abs(p1.x - p2.x), abs(p1.y - p2.y))
    assert cheb >= 3, f"Different-net bare headers Chebyshev={cheb} < 3"


def test_fast_metrics_and_estimate_match_drc_and_ignore_stale_physical_segments() -> None:
    """Fast metrics and fast estimator match full DRC, obey ScoringConfig changes, and ignore stale physical_segments."""
    from perfpilot.drc import (
        compute_fast_metrics,
        compute_sub_scores,
        evaluate_candidate,
    )
    from perfpilot.models.board import WireTerminal
    from perfpilot.models.common import GridPoint
    from perfpilot.models.layout import (
        BendInfo,
        BottomInsulatedWire,
        PhysicalSegment,
        ScoringConfig,
        StrategyWeights,
    )
    from perfpilot.solver.engine import _fast_estimate_routing_score

    proj = get_benchmark_project("T2_NE555")
    cand = solve_project(proj)
    assert cand.solve_status == "success"
    assert cand.evaluation.software_solderable is True
    assert cand.evaluation.overall_score is not None

    drc_rep = evaluate_candidate(proj, cand.placements, cand.routing, strategy_profile="easy_solder")
    fast_m = compute_fast_metrics(
        proj.board,
        proj.netlist,
        proj.constraints,
        cand.placements,
        cand.routing,
        routing_bridge_risk_pairs=drc_rep.metrics.routing_solder_bridge_risk_pairs,
        package_adjacent_high_risk_pairs=drc_rep.metrics.package_adjacent_high_risk_pairs,
    )
    assert fast_m == drc_rep.metrics

    # All sub-scores > 0 -> fast estimator matches evaluate_candidate overall_score within <= 0.05 across all strategies
    assert drc_rep.sub_scores.solderability > 0.0
    assert drc_rep.sub_scores.signal_layout_score > 0.0
    assert drc_rep.sub_scores.neatness > 0.0
    assert drc_rep.sub_scores.compactness > 0.0
    for prof in ("easy_solder", "signal_layout_first", "compact"):
        rep_p = evaluate_candidate(proj, cand.placements, cand.routing, strategy_profile=prof)
        assert rep_p.overall_score is not None
        fast_p = _fast_estimate_routing_score(
            proj,
            cand.placements,
            cand.routing,
            strategy_profile=prof,
            bridge_risk_pairs=rep_p.metrics.routing_solder_bridge_risk_pairs,
        )
        assert abs(fast_p - rep_p.overall_score) <= 0.05, (
            f"Profile {prof}: fast={fast_p}, drc={rep_p.overall_score}"
        )

    # Stale physical_segments immunity: inject fake ultra-long multi-bend segment into routing.physical_segments
    stale_seg = PhysicalSegment(
        segment_id="seg_stale_poison",
        source_routing_id="poison_999",
        net_id=proj.netlist.nets[0].net_id,
        layer="bottom_bare",
        start_terminal=WireTerminal(
            routing_id="poison_999",
            net_id=proj.netlist.nets[0].net_id,
            termination_mode="bottom_pad_surface",
            coord=GridPoint(x=0, y=0),
            wire_diameter_mm=0.6,
        ),
        end_terminal=WireTerminal(
            routing_id="poison_999",
            net_id=proj.netlist.nets[0].net_id,
            termination_mode="bottom_pad_surface",
            coord=GridPoint(x=15, y=15),
            wire_diameter_mm=0.6,
        ),
        waypoints=[
            GridPoint(x=0, y=0),
            GridPoint(x=15, y=0),
            GridPoint(x=15, y=5),
            GridPoint(x=0, y=5),
            GridPoint(x=0, y=10),
            GridPoint(x=15, y=10),
            GridPoint(x=15, y=15),
        ],
        width_or_diameter_mm=0.6,
        height_mm=0.6,
        is_insulated=False,
        bend_info=BendInfo(bend_count=5),
    )
    poisoned_rt = cand.routing.model_copy(
        update={"physical_segments": [*cand.routing.physical_segments, stale_seg]}
    )
    fast_m_poison = compute_fast_metrics(
        proj.board,
        proj.netlist,
        proj.constraints,
        cand.placements,
        poisoned_rt,
        routing_bridge_risk_pairs=drc_rep.metrics.routing_solder_bridge_risk_pairs,
        package_adjacent_high_risk_pairs=drc_rep.metrics.package_adjacent_high_risk_pairs,
    )
    assert fast_m_poison == fast_m
    fast_sc_clean = _fast_estimate_routing_score(proj, cand.placements, cand.routing, "easy_solder")
    fast_sc_poison = _fast_estimate_routing_score(proj, cand.placements, poisoned_rt, "easy_solder")
    assert fast_sc_poison == fast_sc_clean

    # ScoringConfig linkage: changing critical_solder_attachments and strategy_weights moves DRC and fast score identically
    alt_cfg = ScoringConfig(
        critical_solder_attachments=1,
        strategy_weights={
            **proj.scoring_config.strategy_weights,
            "easy_solder": StrategyWeights(
                solderability=0.65,
                signal_layout_score=0.15,
                neatness=0.10,
                compactness=0.10,
            ),
        },
    )
    proj_alt = proj.model_copy(update={"scoring_config": alt_cfg})
    rep_alt = evaluate_candidate(proj_alt, cand.placements, cand.routing, strategy_profile="easy_solder")
    assert rep_alt.overall_score is not None
    fast_alt = _fast_estimate_routing_score(
        proj_alt,
        cand.placements,
        cand.routing,
        strategy_profile="easy_solder",
        bridge_risk_pairs=rep_alt.metrics.routing_solder_bridge_risk_pairs,
    )
    delta_drc = rep_alt.overall_score - drc_rep.overall_score
    delta_fast = fast_alt - fast_sc_clean
    assert abs(delta_drc) > 0.1
    assert (delta_drc > 0) == (delta_fast > 0)
    assert abs(delta_drc - delta_fast) <= 0.05

    # Unclamped monotonicity when solderability hits 0.0 floor
    high_ok_wires = [
        BottomInsulatedWire(
            wire_id=f"ok_hi_{i}",
            net_id=proj.netlist.nets[0].net_id,
            start_pad=GridPoint(x=1, y=1),
            end_pad=GridPoint(x=3, y=1),
            waypoints=[GridPoint(x=1, y=1), GridPoint(x=3, y=1)],
            length_mm=5.08,
        )
        for i in range(18)
    ]
    rt_floor = cand.routing.model_copy(update={"bottom_insulated_wires": high_ok_wires})
    rt_floor_plus = cand.routing.model_copy(
        update={
            "bottom_insulated_wires": [
                *high_ok_wires,
                BottomInsulatedWire(
                    wire_id="ok_hi_extra",
                    net_id=proj.netlist.nets[0].net_id,
                    start_pad=GridPoint(x=1, y=1),
                    end_pad=GridPoint(x=3, y=1),
                    waypoints=[GridPoint(x=1, y=1), GridPoint(x=3, y=1)],
                    length_mm=5.08,
                ),
            ]
        }
    )
    m_fl = compute_fast_metrics(proj.board, proj.netlist, proj.constraints, cand.placements, rt_floor, 6)
    assert compute_sub_scores(m_fl, proj.scoring_config).solderability == 0.0
    est_fl = _fast_estimate_routing_score(proj, cand.placements, rt_floor, "easy_solder", bridge_risk_pairs=6)
    est_fl_ok = _fast_estimate_routing_score(proj, cand.placements, rt_floor_plus, "easy_solder", bridge_risk_pairs=6)
    est_fl_br = _fast_estimate_routing_score(proj, cand.placements, rt_floor, "easy_solder", bridge_risk_pairs=7)
    assert est_fl_ok < est_fl
    assert est_fl_br < est_fl


def test_placement_avoids_solder_access_body_obstruction() -> None:
    """Automatic solver avoids placing wide-body parts over axial solder_access_zones."""
    from perfpilot.ingestion import apply_confirm_verified
    from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
    from perfpilot.models.common import SCHEMA_VERSION
    from perfpilot.models.constraints import DesignConstraints
    from perfpilot.models.netlist import CanonicalNetlist, ComponentInstance, NetDef, NetNode
    from perfpilot.solver.engine import _count_solder_access_body_blocks

    board = get_board_preset("perf_5x7cm")
    nl = apply_confirm_verified(
        CanonicalNetlist(
            source_type="manual",
            components=[
                ComponentInstance(
                    refdes="J1",
                    part_def_id="conn_header_2p",
                    footprint_id="header_1x2",
                    value="PWR",
                    role_hint="connector",
                    header_interface_mode="mated_plug",
                ),
                ComponentInstance(
                    refdes="RV1",
                    part_def_id="trimmer_pot",
                    footprint_id="trimmer_3296",
                    value="10k",
                ),
                ComponentInstance(
                    refdes="R1",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="4.7k",
                ),
                ComponentInstance(
                    refdes="R2",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="4.7k",
                ),
                ComponentInstance(
                    refdes="D1",
                    part_def_id="diode_1n4148",
                    footprint_id="axial_diode_do35",
                    value="1N4148",
                ),
            ],
            nets=[
                NetDef(
                    net_id="VIN",
                    name="VIN",
                    net_class="power",
                    nodes=[
                        NetNode(refdes="J1", logical_pin="1"),
                        NetNode(refdes="RV1", logical_pin="1"),
                        NetNode(refdes="R1", logical_pin="1"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="VREF",
                    name="VREF",
                    net_class="analog_sensitive",
                    nodes=[
                        NetNode(refdes="RV1", logical_pin="2"),
                        NetNode(refdes="R1", logical_pin="2"),
                        NetNode(refdes="D1", logical_pin="1"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="VCLAMP",
                    name="VCLAMP",
                    net_class="signal",
                    nodes=[
                        NetNode(refdes="D1", logical_pin="2"),
                        NetNode(refdes="R2", logical_pin="1"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="GND",
                    name="GND",
                    net_class="ground",
                    nodes=[
                        NetNode(refdes="J1", logical_pin="2"),
                        NetNode(refdes="RV1", logical_pin="3"),
                        NetNode(refdes="R2", logical_pin="2"),
                    ],
                    verified_by_user=True,
                ),
            ],
        )
    )
    parts, fps = resolve_libraries_for_netlist(nl)
    proj = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="test-solder-access-avoidance",
        name="test-solder-access-avoidance",
        created_at="2027-01-01T00:00:00+08:00",
        updated_at="2027-01-01T00:00:00+08:00",
        board=board,
        netlist=nl,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(),
    )

    cand = solve_project(proj, strategy_profile="easy_solder", timeout_sec=10.0, seed=42)
    assert cand.solve_status == "success"
    assert not cand.routing.unrouted_nets
    assert cand.evaluation.software_solderable is True
    assert not any(v.severity == "error" for v in cand.evaluation.violations)
    body_blocks, _ = _count_solder_access_body_blocks(proj, cand.placements)
    assert body_blocks == 0
    assert not any(v.code == "solder_access_blocked" for v in cand.evaluation.violations)
    _attach_and_validate(proj, cand)


def test_polish_eliminates_solder_access_body_obstruction() -> None:
    """_polish_placement_by_routing shifts/rotates parts to eliminate solder_access_blocked while staying routed."""
    import time

    from perfpilot.ingestion import apply_confirm_verified
    from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
    from perfpilot.models.common import SCHEMA_VERSION
    from perfpilot.models.constraints import DesignConstraints, LockedPlacement
    from perfpilot.models.netlist import CanonicalNetlist, ComponentInstance, NetDef, NetNode
    from perfpilot.solver.engine import (
        _count_solder_access_body_blocks,
        _make_candidate,
        _polish_placement_by_routing,
    )
    from perfpilot.solver.router import route_board

    board = get_board_preset("perf_5x7cm")
    nl = apply_confirm_verified(
        CanonicalNetlist(
            source_type="manual",
            components=[
                ComponentInstance(
                    refdes="J1",
                    part_def_id="conn_header_2p",
                    footprint_id="header_1x2",
                    value="PWR",
                    role_hint="connector",
                    header_interface_mode="mated_plug",
                ),
                ComponentInstance(
                    refdes="RV1",
                    part_def_id="trimmer_pot",
                    footprint_id="trimmer_3296",
                    value="10k",
                ),
                ComponentInstance(
                    refdes="R1",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="10k",
                ),
                ComponentInstance(
                    refdes="R2",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="10k",
                ),
            ],
            nets=[
                NetDef(
                    net_id="VIN",
                    name="VIN",
                    net_class="power",
                    nodes=[
                        NetNode(refdes="J1", logical_pin="1"),
                        NetNode(refdes="RV1", logical_pin="1"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="VREF",
                    name="VREF",
                    net_class="signal",
                    nodes=[
                        NetNode(refdes="RV1", logical_pin="2"),
                        NetNode(refdes="R1", logical_pin="1"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="VOUT",
                    name="VOUT",
                    net_class="signal",
                    nodes=[
                        NetNode(refdes="R1", logical_pin="2"),
                        NetNode(refdes="R2", logical_pin="1"),
                    ],
                    verified_by_user=True,
                ),
                NetDef(
                    net_id="GND",
                    name="GND",
                    net_class="ground",
                    nodes=[
                        NetNode(refdes="J1", logical_pin="2"),
                        NetNode(refdes="RV1", logical_pin="3"),
                        NetNode(refdes="R2", logical_pin="2"),
                    ],
                    verified_by_user=True,
                ),
            ],
        )
    )
    parts, fps = resolve_libraries_for_netlist(nl)
    proj = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="test-polish-solder-access-fix",
        name="test-polish-solder-access-fix",
        created_at="2027-01-01T00:00:00+08:00",
        updated_at="2027-01-01T00:00:00+08:00",
        board=board,
        netlist=nl,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(
            locked_placements=[
                LockedPlacement(refdes="J1", variant_id="standard", origin={"x": 1, "y": 7}, rotation=0),
                LockedPlacement(refdes="RV1", variant_id="standard", origin={"x": 5, "y": 7}, rotation=0),
            ],
        ),
    )

    # Place R1 at (8, 7) right beside RV1 (pins at x=5..7, body extends +2.2mm past x=7):
    # no body-to-body collision (R1 body begins +0.9mm right of x=8), but R1 pad (8, 7) is 0.34mm < 1.2mm from RV1.
    base_pls = [
        _build_manual_placement_item(proj, "J1", 1, 7, rotation=0, is_locked=True),
        _build_manual_placement_item(proj, "RV1", 5, 7, rotation=0, is_locked=True),
        _build_manual_placement_item(proj, "R1", 8, 7, rotation=0, is_locked=False),
        _build_manual_placement_item(proj, "R2", 9, 11, rotation=0, is_locked=False),
    ]
    base_rt = route_board(proj, base_pls, strategy_profile="easy_solder", seed=42, max_rr_rounds=3)
    assert not base_rt.unrouted_nets
    base_cand = _make_candidate(
        project=proj,
        candidate_id="cand_solder_blocked_base",
        strategy_profile="easy_solder",
        solve_status="success",
        placements=base_pls,
        routing=base_rt,
        failure_reasons=[],
    )
    assert base_cand.evaluation.software_solderable is True
    init_blocks, init_refs = _count_solder_access_body_blocks(proj, base_cand.placements)
    assert init_blocks >= 1 and {"R1", "RV1"} <= init_refs
    assert any(v.code == "solder_access_blocked" for v in base_cand.evaluation.violations)

    polished = _polish_placement_by_routing(
        project=proj,
        base_cand=base_cand,
        strategy_profile="easy_solder",
        seed=42,
        hard_deadline=time.monotonic() + 8.0,
    )
    assert polished is not None, "Expected polish to return a candidate that eliminates solder_access_blocked"
    assert not polished.routing.unrouted_nets
    assert polished.evaluation.software_solderable is True
    assert not any(v.severity == "error" for v in polished.evaluation.violations)
    final_blocks, _ = _count_solder_access_body_blocks(proj, polished.placements)
    assert final_blocks == 0
    assert not any(v.code == "solder_access_blocked" for v in polished.evaluation.violations)


def test_74hc00_candidate_pin_swaps_includes_input_and_combined_swaps() -> None:
    """_candidate_pin_swaps for ic_74hc00 includes 1<->2 input swap and combined gate+input swaps, all valid."""
    from perfpilot.library import get_footprint, get_part
    from perfpilot.models.netlist import ComponentInstance, InstanceOverrides
    from perfpilot.models.project import validate_pin_swap_map
    from perfpilot.solver.placement import _candidate_pin_swaps

    part = get_part("ic_74hc00")
    variant = get_footprint("dip_14_socket").mounting_variants[0]
    comp = ComponentInstance(
        refdes="U1",
        part_def_id=part.part_def_id,
        footprint_id="dip_14_socket",
        value="74HC00",
    )

    swaps = _candidate_pin_swaps(comp, part, variant, max_candidates=64)
    assert len(swaps) > 24
    assert any(m.get("1") == "2" and m.get("2") == "1" and len(m) == 2 for m in swaps)
    # Must also contain a combined gate permutation + intra-gate input swap (e.g. 1->5, 2->4, 3->6)
    assert any(
        m.get("1") in ("5", "10", "13") and m.get("3") in ("6", "8", "11")
        for m in swaps
    )
    for m in swaps:
        validate_pin_swap_map(part, variant, m)

    # Respects disable_subunit_swap while keeping intra-gate input swaps
    comp_no_sub = comp.model_copy(
        update={"instance_overrides": InstanceOverrides(disable_subunit_swap=True)}
    )
    swaps_no_sub = _candidate_pin_swaps(comp_no_sub, part, variant, max_candidates=64)
    assert any(m.get("1") == "2" and m.get("2") == "1" for m in swaps_no_sub)
    for m in swaps_no_sub:
        validate_pin_swap_map(part, variant, m, comp_no_sub.instance_overrides)

    # Respects disable_pin_swap while keeping pure gate permutations
    comp_no_pin = comp.model_copy(
        update={"instance_overrides": InstanceOverrides(disable_pin_swap=True)}
    )
    swaps_no_pin = _candidate_pin_swaps(comp_no_pin, part, variant, max_candidates=64)
    assert not any(m.get("1") == "2" and m.get("2") == "1" for m in swaps_no_pin)
    assert len(swaps_no_pin) == 24
    for m in swaps_no_pin:
        validate_pin_swap_map(part, variant, m, comp_no_pin.instance_overrides)


def test_candidate_pin_swaps_internal_shorted_group_dedup_and_backward_compat() -> None:
    """Parts with internal_shorted_pin_groups deduplicate redundant intra-shorted swaps when pin_net_map is given."""
    from perfpilot.library import get_footprint, get_part
    from perfpilot.models.netlist import ComponentInstance
    from perfpilot.models.project import validate_pin_swap_map
    from perfpilot.solver.placement import (
        _build_effective_pin_nets,
        _candidate_pin_swaps,
        _pin_swap_net_signature,
    )

    part = get_part("switch_tact")
    variant = get_footprint("tact_switch_6x6").mounting_variants[0]

    # Partial connection (2 NC pins) with netlist: collapses 7 raw swaps -> 2 physically distinct pole mappings
    comp_partial = ComponentInstance(
        refdes="SW1",
        part_def_id=part.part_def_id,
        footprint_id="tact_switch_6x6",
        value="KEY",
        nc_pins=["2", "3"],
    )
    net_map_partial = {"1": "KEY_N", "4": "GND"}
    swaps_partial = _candidate_pin_swaps(
        comp_partial, part, variant, max_candidates=64, pin_net_map=net_map_partial
    )
    assert len(swaps_partial) == 2
    eff_partial = _build_effective_pin_nets(part, net_map_partial)
    sigs_partial = [_pin_swap_net_signature(eff_partial, m) for m in swaps_partial]
    assert len(set(sigs_partial)) == 2
    for m in swaps_partial:
        validate_pin_swap_map(part, variant, m)

    # Full 4-pin connection with shorted poles: also collapses to 2 distinct pole mappings
    comp_full = ComponentInstance(
        refdes="SW2",
        part_def_id=part.part_def_id,
        footprint_id="tact_switch_6x6",
        value="KEY",
    )
    net_map_full = {"1": "NET_A", "2": "NET_A", "3": "NET_B", "4": "NET_B"}
    swaps_full = _candidate_pin_swaps(
        comp_full, part, variant, max_candidates=64, pin_net_map=net_map_full
    )
    assert len(swaps_full) == 2
    eff_full = _build_effective_pin_nets(part, net_map_full)
    assert len({_pin_swap_net_signature(eff_full, m) for m in swaps_full}) == 2
    for m in swaps_full:
        validate_pin_swap_map(part, variant, m)

    # Backward compatibility: pin_net_map=None keeps full legal enumeration (used by web inspector / standalone callers)
    swaps_no_net = _candidate_pin_swaps(comp_partial, part, variant, max_candidates=64)
    assert len(swaps_no_net) == 7
    for m in swaps_no_net:
        validate_pin_swap_map(part, variant, m)


def test_candidate_pin_swaps_multi_subunit_inline_net_dedup() -> None:
    """Inline net-signature deduplication collapses unused subunit/same-net permutations without wasting max_candidates."""
    from perfpilot.library import get_footprint, get_part
    from perfpilot.models.netlist import ComponentInstance
    from perfpilot.models.project import validate_pin_swap_map
    from perfpilot.solver.placement import (
        _build_effective_pin_nets,
        _candidate_pin_swaps,
        _pin_swap_net_signature,
    )

    # 1. 74HC00 with 1 active gate, distinct inputs -> 4 gate slots x 2 input orders = 8 distinct valid swaps
    part_74 = get_part("ic_74hc00")
    var_14 = get_footprint("dip_14_socket").mounting_variants[0]
    comp_1g = ComponentInstance(
        refdes="U1",
        part_def_id=part_74.part_def_id,
        footprint_id="dip_14_socket",
        value="74HC00",
        nc_pins=["4", "5", "6", "8", "9", "10", "11", "12", "13"],
    )
    p2n_1g_diff = {"1": "IN_A", "2": "IN_B", "3": "OUT_Y", "7": "GND", "14": "VCC"}
    swaps_1g_diff = _candidate_pin_swaps(
        comp_1g, part_74, var_14, max_candidates=64, pin_net_map=p2n_1g_diff
    )
    assert len(swaps_1g_diff) == 8
    eff_1g_diff = _build_effective_pin_nets(part_74, p2n_1g_diff)
    sigs_1g_diff = [_pin_swap_net_signature(eff_1g_diff, m) for m in swaps_1g_diff]
    assert len(set(sigs_1g_diff)) == 8
    # Verify all 4 gate output physical pins (3, 6, 8, 11) appear with both input orders
    out_pin_counts: dict[str, int] = {}
    for m in swaps_1g_diff:
        validate_pin_swap_map(part_74, var_14, m)
        out_pp = m.get("3", "3")
        out_pin_counts[out_pp] = out_pin_counts.get(out_pp, 0) + 1
    assert out_pin_counts == {"3": 2, "6": 2, "8": 2, "11": 2}

    # 2. 74HC00 with 1 active gate, tied same-net inputs (inverter) -> 4 distinct swaps
    p2n_1g_same = {"1": "IN_A", "2": "IN_A", "3": "OUT_Y", "7": "GND", "14": "VCC"}
    swaps_1g_same = _candidate_pin_swaps(
        comp_1g, part_74, var_14, max_candidates=64, pin_net_map=p2n_1g_same
    )
    assert len(swaps_1g_same) == 4
    eff_1g_same = _build_effective_pin_nets(part_74, p2n_1g_same)
    assert len({_pin_swap_net_signature(eff_1g_same, m) for m in swaps_1g_same}) == 4
    for m in swaps_1g_same:
        validate_pin_swap_map(part_74, var_14, m)

    # 3. 74HC00 with all 4 gates active & distinct nets -> retains full 64 candidates
    comp_4g = ComponentInstance(
        refdes="U2",
        part_def_id=part_74.part_def_id,
        footprint_id="dip_14_socket",
        value="74HC00",
    )
    p2n_4g = {
        "1": "A1", "2": "A2", "3": "Y1",
        "4": "B1", "5": "B2", "6": "Y2",
        "9": "C1", "10": "C2", "8": "Y3",
        "12": "D1", "13": "D2", "11": "Y4",
        "7": "GND", "14": "VCC",
    }
    swaps_4g = _candidate_pin_swaps(
        comp_4g, part_74, var_14, max_candidates=64, pin_net_map=p2n_4g
    )
    assert len(swaps_4g) == 64
    eff_4g = _build_effective_pin_nets(part_74, p2n_4g)
    assert len({_pin_swap_net_signature(eff_4g, m) for m in swaps_4g}) == 64
    for m in swaps_4g:
        validate_pin_swap_map(part_74, var_14, m)

    # 4. LM324 with 2 of 4 op-amp units active -> 24 permutations deduplicated to 12
    part_324 = get_part("ic_lm324")
    comp_324 = ComponentInstance(
        refdes="U3",
        part_def_id=part_324.part_def_id,
        footprint_id="dip_14_socket",
        value="LM324",
        nc_pins=["8", "9", "10", "12", "13", "14"],
    )
    p2n_324 = {
        "1": "O1", "2": "M1", "3": "P1",
        "5": "P2", "6": "M2", "7": "O2",
        "4": "VCC", "11": "GND",
    }
    swaps_324 = _candidate_pin_swaps(
        comp_324, part_324, var_14, max_candidates=64, pin_net_map=p2n_324
    )
    assert len(swaps_324) == 12
    eff_324 = _build_effective_pin_nets(part_324, p2n_324)
    assert len({_pin_swap_net_signature(eff_324, m) for m in swaps_324}) == 12
    for m in swaps_324:
        validate_pin_swap_map(part_324, var_14, m)


def test_candidate_pin_swaps_passive_regression_and_warm_start_signature_match() -> None:
    """Preserves 2-pin resistor/trimmer swaps and matches physically equivalent warm-start pin_swap_map."""
    import time

    from perfpilot import geometry_kernel as gk
    from perfpilot.library import get_board_preset, get_footprint, get_part, resolve_libraries_for_netlist
    from perfpilot.models.common import GridPoint
    from perfpilot.models.layout import PlacementItem
    from perfpilot.models.netlist import CanonicalNetlist, ComponentInstance, NetDef, NetNode, VerificationChecklist
    from perfpilot.models.project import ProjectDocument
    from perfpilot.solver.placement import (
        _build_effective_pin_nets,
        _candidate_pin_swaps,
        _pin_swap_net_signature,
        place_components,
    )

    # 1. 2-pin resistor: distinct nets -> 2 swaps; same net -> 1 swap
    part_r = get_part("res_generic")
    var_r = get_footprint("axial_0.25w").mounting_variants[0]
    comp_r = ComponentInstance(
        refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"
    )
    assert len(_candidate_pin_swaps(comp_r, part_r, var_r, pin_net_map={"1": "N1", "2": "N2"})) == 2
    assert len(_candidate_pin_swaps(comp_r, part_r, var_r, pin_net_map={"1": "N1", "2": "N1"})) == 1

    # 2. Trimmer potentiometer: 3 pins connected & 1 pin NC rheostat both keep 2 swaps
    part_rv = get_part("trimmer_pot")
    var_rv = get_footprint("trimmer_3296").mounting_variants[0]
    comp_rv = ComponentInstance(
        refdes="RV1", part_def_id="trimmer_pot", footprint_id="trimmer_3296", value="10k"
    )
    assert len(_candidate_pin_swaps(comp_rv, part_rv, var_rv, pin_net_map={"1": "VCC", "2": "W", "3": "GND"})) == 2
    comp_rv_nc = comp_rv.model_copy(update={"nc_pins": ["3"]})
    assert len(_candidate_pin_swaps(comp_rv_nc, part_rv, var_rv, pin_net_map={"1": "VCC", "2": "W"})) == 2

    # 3. Warm-start signature matching: external physically-equivalent pole-swapped map does not fall back to {}
    board = get_board_preset("perf_5x7cm")
    sw_comp = ComponentInstance(
        refdes="SW1",
        part_def_id="switch_tact",
        footprint_id="tact_switch_6x6",
        value="BTN",
        nc_pins=["2", "3"],
    )
    r_comp = ComponentInstance(
        refdes="R1",
        part_def_id="res_generic",
        footprint_id="axial_0.25w",
        value="10k",
    )
    netlist = CanonicalNetlist(
        source_type="csv_json",
        components=[sw_comp, r_comp],
        nets=[
            NetDef(
                net_id="NET_A",
                name="NET_A",
                net_class="digital",
                nodes=[NetNode(refdes="SW1", logical_pin="1"), NetNode(refdes="R1", logical_pin="1")],
                verified_by_user=True,
            ),
            NetDef(
                net_id="NET_B",
                name="NET_B",
                net_class="ground",
                nodes=[NetNode(refdes="SW1", logical_pin="4"), NetNode(refdes="R1", logical_pin="2")],
                verified_by_user=True,
            ),
        ],
        verification_checklist=VerificationChecklist(
            power_nets_checked=True,
            ic_pins_checked=True,
            polarity_checked=True,
            all_uncertains_resolved=True,
        ),
    )
    parts, fps = resolve_libraries_for_netlist(netlist)
    proj = ProjectDocument(
        project_id="test_warm_start_sig",
        name="Warm Start Swap Signature Test",
        created_at="2027-01-02T00:00:00Z",
        updated_at="2027-01-02T00:00:00Z",
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
    )

    def _build_item(comp: ComponentInstance, ox: int, oy: int, swap_map: dict[str, str]) -> PlacementItem:
        fp = fps[comp.footprint_id]
        part = parts[comp.part_def_id]
        var = fp.mounting_variants[0]
        orig = GridPoint(x=ox, y=oy)
        phys_pts = {p.physical_pin: gk.place_local_pin_to_grid(orig, p.dx, p.dy, 0) for p in var.pins}
        return PlacementItem(
            refdes=comp.refdes,
            variant_id=var.variant_id,
            origin=orig,
            rotation=0,
            pin_swap_map=dict(swap_map),
            pin_grid_map={p.logical_pin: phys_pts[swap_map.get(p.logical_pin, p.logical_pin)] for p in part.pins},
            occupied_body_rects_mm=[gk.transform_local_rect_to_board_mm(r, orig, 0, board) for r in var.body_rects_mm],
            occupied_courtyard_mm=gk.transform_local_rect_to_board_mm(var.courtyard_mm, orig, 0, board),
        )

    # External swap_map is pole-swapped + intra-shorted-swapped; canonical deduped set holds {1:3,2:4,3:1,4:2}, not this exact dict
    ext_equiv_swap = {"1": "4", "2": "3", "3": "1", "4": "2"}
    init_pls = [
        _build_item(sw_comp, 5, 5, ext_equiv_swap),
        _build_item(r_comp, 10, 5, {}),
    ]
    res = place_components(
        proj,
        initial_placements=init_pls,
        sa_max_steps=0,
        deadline=time.monotonic() - 1.0,
        seed=42,
    )
    assert not res.failure_reasons
    sw_pl = next(pl for pl in res.placements if pl.refdes == "SW1")
    eff_sw = _build_effective_pin_nets(parts["switch_tact"], {"1": "NET_A", "4": "NET_B"})
    assert _pin_swap_net_signature(eff_sw, sw_pl.pin_swap_map) == _pin_swap_net_signature(eff_sw, ext_equiv_swap)
    assert sw_pl.pin_swap_map != {}







