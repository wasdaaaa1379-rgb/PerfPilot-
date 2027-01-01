"""Automated tests for the current NUEDC benchmark catalog."""

from __future__ import annotations

import pytest

from perfpilot.benchmarks import (
    BENCHMARK_BUILDERS,
    BENCHMARK_ROLES,
    build_t4_mixed_signal_board,
    get_benchmark_project,
)
from perfpilot.ingestion import check_verification_gate
from perfpilot.models import ProjectDocument


@pytest.mark.parametrize(
    ("name", "expected_comps", "expected_nets"),
    [
        ("T1", 5, 5),
        ("T2", 16, 14),
        ("T3", 20, 15),
        ("T4", 35, 24),
        ("T6", 11, 9),
    ],
)
def test_benchmarks_scale_and_validity(
    name: str, expected_comps: int, expected_nets: int
) -> None:
    proj = get_benchmark_project(name)
    assert len(proj.netlist.components) == expected_comps
    assert len(proj.netlist.nets) == expected_nets

    gate = check_verification_gate(proj.netlist, proj.parts)
    assert gate.passed is True, gate.blocking_reasons

    round_trip = ProjectDocument.model_validate_json(proj.model_dump_json())
    assert round_trip.project_id == proj.project_id

    # Verify no (refdes, logical_pin) appears in multiple nets
    seen_pins: dict[tuple[str, str], str] = {}
    for net in proj.netlist.nets:
        for node in net.nodes:
            key = (node.refdes, node.logical_pin)
            assert key not in seen_pins, f"{key} duplicated in {seen_pins[key]} and {net.net_id}"
            seen_pins[key] = net.net_id


def test_t2_ne555_counterpart_and_t4_dual_nettie_modes() -> None:
    t2_555 = get_benchmark_project("T2_NE555")
    assert t2_555.netlist.components[0].part_def_id == "ic_ne555"
    assert t2_555.netlist.components[0].footprint_id == "dip_8_socket"

    t4_res = build_t4_mixed_signal_board(net_tie_mode="zero_ohm_resistor")
    assert len(t4_res.netlist.components) == 35
    assert len(t4_res.netlist.nets) == 24
    assert t4_res.netlist.net_ties[0].implementation == "zero_ohm_resistor"
    assert t4_res.netlist.net_ties[0].bound_resistor_refdes == "R0"

    t4_pad = build_t4_mixed_signal_board(net_tie_mode="single_pad_bridge")
    assert len(t4_pad.netlist.components) == 35
    assert len(t4_pad.netlist.nets) == 24
    assert t4_pad.netlist.net_ties[0].implementation == "single_pad_bridge"
    assert t4_pad.netlist.net_ties[0].anchor_pad is not None


def test_t5_adversarial_conflict_fixture() -> None:
    t5 = get_benchmark_project("T5")
    assert t5.board.preset_id == "perf_2x8cm"
    assert len(t5.constraints.locked_placements) == 2
    assert set(BENCHMARK_BUILDERS) == {"T1", "T2", "T2_NE555", "T3", "T4", "T5", "T6"}


def test_t6_adversarial_board_overflow_fixture() -> None:
    t6 = get_benchmark_project("T6")
    assert t6.board.preset_id == "perf_5x7cm"
    assert t6.constraints.craft_preferences.allow_low_components_under_socketed_modules is True
    assert set(BENCHMARK_ROLES) == set(BENCHMARK_BUILDERS)
    assert {k for k, v in BENCHMARK_ROLES.items() if v == "solvable"} == {
        "T1",
        "T2",
        "T2_NE555",
        "T3",
        "T4",
    }
    assert {k for k, v in BENCHMARK_ROLES.items() if v == "adversarial_negative"} == {
        "T5",
        "T6",
    }
