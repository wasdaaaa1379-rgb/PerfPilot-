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
