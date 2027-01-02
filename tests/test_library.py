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


def test_stage9_expanded_parts_and_do41_footprint() -> None:
    # 1. Axial DO-41 diode footprint
    do41 = get_footprint("axial_diode_do41")
    assert do41.name == "Axial DO-41 Diode"
    assert do41.category == "axial"
    assert do41.orientation_sensitive is True
    assert do41.polarity_marker is not None
    assert do41.polarity_marker.type == "cathode_band"
    assert do41.polarity_marker.physical_pin == "2"
    assert do41.polarity_marker.local_side == "east"
    assert do41.allow_bent_lead is True
    assert do41.max_bent_lead_grids == 6
    assert [v.variant_id for v in do41.mounting_variants] == ["axial_flat_4", "axial_flat_5"]
    for v, expected_span in zip(do41.mounting_variants, (4, 5), strict=True):
        span_mm = expected_span * 2.54
        assert v.mounting_style == "axial_flat"
        assert v.span_grids == expected_span
        assert v.height_mm == 3.2
        assert all(p.lead_diameter_mm == 0.8 for p in v.pins)
        assert len(v.body_rects_mm) == 1
        assert v.body_rects_mm[0].x_min == pytest.approx(1.2)
        assert v.body_rects_mm[0].x_max == pytest.approx(span_mm - 1.2)
        assert v.body_rects_mm[0].y_min == pytest.approx(-1.5)
        assert v.body_rects_mm[0].y_max == pytest.approx(1.5)
        assert v.courtyard_mm.x_min == pytest.approx(-1.0)
        assert v.courtyard_mm.x_max == pytest.approx(span_mm + 1.0)
        assert v.courtyard_mm.y_min == pytest.approx(-1.8)
        assert v.courtyard_mm.y_max == pytest.approx(1.8)
        assert len(v.solder_access_zones) == 2
        assert all(z.min_clear_radius_mm == 1.2 for z in v.solder_access_zones)

    dip8_var = get_footprint("dip_8_socket").mounting_variants[0]
    dip14_var = get_footprint("dip_14_socket").mounting_variants[0]
    to92_var = get_footprint("to92_transistor").mounting_variants[0]
    to220_var = get_footprint("to220_vertical").mounting_variants[0]

    # 2. ic_tl072
    tl072 = get_part("ic_tl072")
    assert tl072.part_family == "opamp"
    assert len(tl072.pins) == 8
    assert tl072.is_polarized is True
    assert tl072.compatible_footprint_ids == ["dip_8_socket", "dip_8_direct"]
    assert len(tl072.swappable_subunits) == 1
    assert tl072.swappable_subunits[0].shared_fixed_pins == ["4", "8"]
    assert [(u.unit_id, u.ordered_pins) for u in tl072.swappable_subunits[0].units] == [
        ("A", ["1", "2", "3"]),
        ("B", ["7", "6", "5"]),
    ]
    validate_pin_swap_map(tl072, dip8_var, {"1": "7", "2": "6", "3": "5", "7": "1", "6": "2", "5": "3"})

    # 3. ic_lm393
    lm393 = get_part("ic_lm393")
    assert lm393.part_family == "opamp"
    assert [(p.logical_pin, p.pin_name) for p in lm393.pins] == [
        ("1", "OUT1"),
        ("2", "IN1-"),
        ("3", "IN1+"),
        ("4", "GND"),
        ("5", "IN2+"),
        ("6", "IN2-"),
        ("7", "OUT2"),
        ("8", "VCC"),
    ]
    assert lm393.is_polarized is True
    assert lm393.compatible_footprint_ids == ["dip_8_socket", "dip_8_direct"]
    assert lm393.swappable_subunits[0].shared_fixed_pins == ["4", "8"]
    validate_pin_swap_map(lm393, dip8_var, {"1": "7", "2": "6", "3": "5", "7": "1", "6": "2", "5": "3"})

    # 4. ic_74hc00
    hc00 = get_part("ic_74hc00")
    assert hc00.part_family == "logic_ic"
    assert [(p.logical_pin, p.pin_name) for p in hc00.pins] == [
        ("1", "1A"),
        ("2", "1B"),
        ("3", "1Y"),
        ("4", "2A"),
        ("5", "2B"),
        ("6", "2Y"),
        ("7", "GND"),
        ("8", "3Y"),
        ("9", "3A"),
        ("10", "3B"),
        ("11", "4Y"),
        ("12", "4A"),
        ("13", "4B"),
        ("14", "VCC"),
    ]
    assert hc00.is_polarized is True
    assert hc00.compatible_footprint_ids == ["dip_14_socket", "dip_14_direct"]
    assert hc00.swappable_pin_groups == [["1", "2"], ["4", "5"], ["9", "10"], ["12", "13"]]
    assert hc00.swappable_subunits[0].shared_fixed_pins == ["7", "14"]
    assert [(u.unit_id, u.ordered_pins) for u in hc00.swappable_subunits[0].units] == [
        ("A", ["1", "2", "3"]),
        ("B", ["4", "5", "6"]),
        ("C", ["9", "10", "8"]),
        ("D", ["12", "13", "11"]),
    ]
    validate_pin_swap_map(hc00, dip14_var, {"1": "4", "2": "5", "3": "6", "4": "1", "5": "2", "6": "3"})

    # 5. reg_lm317
    lm317 = get_part("reg_lm317")
    assert lm317.part_family == "regulator"
    assert [(p.logical_pin, p.pin_name) for p in lm317.pins] == [
        ("1", "ADJ"),
        ("2", "VOUT"),
        ("3", "VIN"),
    ]
    assert lm317.is_polarized is True
    assert lm317.compatible_footprint_ids == ["to220_vertical"]
    with pytest.raises(ValueError, match="Illegal pin swap"):
        validate_pin_swap_map(lm317, to220_var, {"1": "3", "3": "1"})

    # 6. diode_1n4007 & diode_1n5819
    d4007 = get_part("diode_1n4007")
    assert d4007.part_family == "diode"
    assert [(p.logical_pin, p.pin_name) for p in d4007.pins] == [("1", "A"), ("2", "K")]
    assert d4007.is_polarized is True
    assert d4007.compatible_footprint_ids == ["axial_diode_do41", "axial_diode_do35"]
    assert d4007.default_electrical_ratings is not None
    assert d4007.default_electrical_ratings.max_voltage_v == 1000.0
    assert d4007.default_electrical_ratings.max_current_ma == 1000.0

    d5819 = get_part("diode_1n5819")
    assert d5819.part_family == "diode"
    assert [(p.logical_pin, p.pin_name) for p in d5819.pins] == [("1", "A"), ("2", "K")]
    assert d5819.is_polarized is True
    assert d5819.compatible_footprint_ids == ["axial_diode_do41", "axial_diode_do35"]
    assert d5819.default_electrical_ratings is not None
    assert d5819.default_electrical_ratings.max_voltage_v == 40.0
    assert d5819.default_electrical_ratings.max_current_ma == 1000.0

    # 7. nmos_2n7000 & nmos_irfz44n
    q2n7000 = get_part("nmos_2n7000")
    assert q2n7000.part_family == "transistor"
    assert [(p.logical_pin, p.pin_name) for p in q2n7000.pins] == [
        ("1", "S"),
        ("2", "G"),
        ("3", "D"),
    ]
    assert q2n7000.is_polarized is True
    assert q2n7000.compatible_footprint_ids == ["to92_transistor"]
    assert q2n7000.default_electrical_ratings is not None
    assert q2n7000.default_electrical_ratings.max_voltage_v == 60.0
    assert q2n7000.default_electrical_ratings.max_current_ma == 200.0
    with pytest.raises(ValueError, match="Illegal pin swap"):
        validate_pin_swap_map(q2n7000, to92_var, {"1": "3", "3": "1"})

    qirfz = get_part("nmos_irfz44n")
    assert qirfz.part_family == "transistor"
    assert [(p.logical_pin, p.pin_name) for p in qirfz.pins] == [
        ("1", "G"),
        ("2", "D"),
        ("3", "S"),
    ]
    assert qirfz.is_polarized is True
    assert qirfz.compatible_footprint_ids == ["to220_vertical"]
    with pytest.raises(ValueError, match="Illegal pin swap"):
        validate_pin_swap_map(qirfz, to220_var, {"1": "3", "3": "1"})
