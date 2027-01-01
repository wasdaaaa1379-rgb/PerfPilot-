"""Automated tests for perfpilot.library (boards, footprints, and parts)."""

from __future__ import annotations

import pytest

from perfpilot.library import (
    BOARD_PRESETS,
    FOOTPRINT_LIBRARY,
    PART_LIBRARY,
    get_board_preset,
    get_footprint,
    get_part,
)
from perfpilot.models import validate_pin_swap_map


def test_board_presets_valid_and_independent() -> None:
    assert {"perf_2x8cm", "perf_5x7cm", "perf_7x9cm", "perf_9x15cm"}.issubset(BOARD_PRESETS)
    b1 = get_board_preset("perf_5x7cm")
    b2 = get_board_preset("perf_5x7cm")
    assert b1 == b2
    b1.cols = 99
    assert b2.cols == 18

    with pytest.raises(KeyError):
        get_board_preset("unknown_board")


def test_footprints_pure_geometry_and_multi_rect() -> None:
    assert len(FOOTPRINT_LIBRARY) >= 15
    for fp_id, fp in FOOTPRINT_LIBRARY.items():
        assert fp.footprint_id == fp_id
        dumped = fp.model_dump()
        assert "is_polarized" not in dumped
        assert "swappable_pin_groups" not in dumped
        assert len(fp.mounting_variants) >= 1

    # Multi-rect footprints
    for multi_id in ("mod_stm32_bluepill", "mod_oled_096_4p", "sma_edge_th"):
        fp = get_footprint(multi_id)
        assert len(fp.mounting_variants[0].body_rects_mm) >= 2


def test_parts_compatible_footprints_and_ne5532_vs_ne555() -> None:
    for part_id, part in PART_LIBRARY.items():
        assert part.part_def_id == part_id
        for compat_fp in part.compatible_footprint_ids:
            assert compat_fp in FOOTPRINT_LIBRARY

    ne5532 = get_part("ic_ne5532")
    ne555 = get_part("ic_ne555")
    dip8_variant = get_footprint("dip_8_socket").mounting_variants[0]

    # Both share the same physical footprint
    assert "dip_8_socket" in ne5532.compatible_footprint_ids
    assert "dip_8_socket" in ne555.compatible_footprint_ids

    # NE5532 allows A <-> B subunit swap
    swap_ab = {"1": "7", "2": "6", "3": "5", "7": "1", "6": "2", "5": "3"}
    validate_pin_swap_map(ne5532, dip8_variant, swap_ab)

    # NE555 strictly forbids swapping pins on the exact same DIP-8 footprint
    with pytest.raises(ValueError, match="Illegal pin swap"):
        validate_pin_swap_map(ne555, dip8_variant, swap_ab)


def test_lm311_and_opa2140_definitions() -> None:
    lm311 = get_part("ic_lm311")
    opa2140 = get_part("ic_opa2140")
    dip8_variant = get_footprint("dip_8_socket").mounting_variants[0]

    assert len(lm311.pins) == 8
    assert [(p.logical_pin, p.pin_name, p.electrical_type) for p in lm311.pins] == [
        ("1", "EMIT", "ground"),
        ("2", "IN+", "input"),
        ("3", "IN-", "input"),
        ("4", "VCC-", "power"),
        ("5", "BAL", "passive"),
        ("6", "STRB", "passive"),
        ("7", "COL_OUT", "output"),
        ("8", "VCC+", "power"),
    ]
    assert lm311.is_polarized is True
    assert lm311.swappable_subunits == []
    assert lm311.swappable_pin_groups == []
    assert lm311.compatible_footprint_ids == ["dip_8_socket", "dip_8_direct"]
    assert lm311.default_electrical_ratings is not None
    assert lm311.default_electrical_ratings.max_voltage_v == 36.0

    swap_ab = {"1": "7", "2": "6", "3": "5", "7": "1", "6": "2", "5": "3"}
    with pytest.raises(ValueError, match="Illegal pin swap"):
        validate_pin_swap_map(lm311, dip8_variant, swap_ab)

    assert len(opa2140.pins) == 8
    assert [(p.logical_pin, p.pin_name, p.electrical_type) for p in opa2140.pins] == [
        ("1", "1OUT", "output"),
        ("2", "1IN-", "input"),
        ("3", "1IN+", "input"),
        ("4", "VCC-", "power"),
        ("5", "2IN+", "input"),
        ("6", "2IN-", "input"),
        ("7", "2OUT", "output"),
        ("8", "VCC+", "power"),
    ]
    assert opa2140.is_polarized is True
    assert len(opa2140.swappable_subunits) == 1
    assert opa2140.swappable_subunits[0].group_id == "opamp_ab"
    assert opa2140.swappable_subunits[0].shared_fixed_pins == ["4", "8"]
    assert opa2140.compatible_footprint_ids == ["dip_8_socket", "dip_8_direct"]
    assert opa2140.default_electrical_ratings is not None
    assert opa2140.default_electrical_ratings.max_voltage_v == 36.0
    validate_pin_swap_map(opa2140, dip8_variant, swap_ab)


def test_lm358_and_pnp_s8550_definitions() -> None:
    lm358 = get_part("ic_lm358")
    s8550 = get_part("pnp_s8550")
    dip8_variant = get_footprint("dip_8_socket").mounting_variants[0]
    to92_variant = get_footprint("to92_transistor").mounting_variants[0]

    assert lm358.part_family == "opamp"
    assert len(lm358.pins) == 8
    assert [(p.logical_pin, p.pin_name, p.electrical_type) for p in lm358.pins] == [
        ("1", "OUT1", "output"),
        ("2", "IN1-", "input"),
        ("3", "IN1+", "input"),
        ("4", "VCC-", "power"),
        ("5", "IN2+", "input"),
        ("6", "IN2-", "input"),
        ("7", "OUT2", "output"),
        ("8", "VCC+", "power"),
    ]
    assert lm358.is_polarized is True
    assert len(lm358.swappable_subunits) == 1
    assert lm358.swappable_subunits[0].group_id == "opamp_ab"
    assert lm358.swappable_subunits[0].shared_fixed_pins == ["4", "8"]
    assert [(u.unit_id, u.ordered_pins) for u in lm358.swappable_subunits[0].units] == [
        ("A", ["1", "2", "3"]),
        ("B", ["7", "6", "5"]),
    ]
    assert lm358.compatible_footprint_ids == ["dip_8_socket", "dip_8_direct"]
    assert lm358.default_electrical_ratings is not None
    assert lm358.default_electrical_ratings.max_voltage_v == 32.0
    swap_ab = {"1": "7", "2": "6", "3": "5", "7": "1", "6": "2", "5": "3"}
    validate_pin_swap_map(lm358, dip8_variant, swap_ab)

    assert s8550.part_family == "transistor"
    assert len(s8550.pins) == 3
    assert [(p.logical_pin, p.pin_name, p.electrical_type) for p in s8550.pins] == [
        ("1", "E", "passive"),
        ("2", "B", "input"),
        ("3", "C", "passive"),
    ]
    assert s8550.is_polarized is True
    assert s8550.swappable_subunits == []
    assert s8550.swappable_pin_groups == []
    assert s8550.compatible_footprint_ids == ["to92_transistor"]
    assert s8550.default_electrical_ratings is not None
    assert s8550.default_electrical_ratings.max_voltage_v == 25.0
    assert s8550.default_electrical_ratings.max_current_ma == 500.0
    with pytest.raises(ValueError, match="Illegal pin swap"):
        validate_pin_swap_map(s8550, to92_variant, {"1": "3", "3": "1"})
