"""Automated tests for perfpilot.ingestion (JSON, CSV, KiCad .net, and verification gate)."""

from __future__ import annotations

import pytest

from perfpilot.ingestion import (
    _infer_part_and_footprint,
    apply_confirm_verified,
    build_project_document,
    check_verification_gate,
    import_csv_netlist,
    import_json_netlist,
    import_kicad_netlist,
    infer_net_class,
)
from perfpilot.library import get_board_preset
from perfpilot.models.constraints import DesignConstraints


def test_import_json_netlist_with_nc_and_floating() -> None:
    payload = {
        "components": [
            {
                "refdes": "J1",
                "part_def_id": "conn_header_2p",
                "footprint_id": "header_1x2",
                "value": "PWR",
            },
            {
                "refdes": "R1",
                "part_def_id": "res_generic",
                "footprint_id": "axial_0.25w",
                "value": "10k",
            },
            {
                "refdes": "D1",
                "part_def_id": "led_generic",
                "footprint_id": "led_5mm",
                "value": "RED",
            },
        ],
        "nets": [
            {
                "net_id": "VCC_5V",
                "name": "VCC_5V",
                "nodes": [
                    {"refdes": "J1", "logical_pin": "1"},
                    {"refdes": "R1", "logical_pin": "1"},
                ],
            },
            {
                "net_id": "LED_A",
                "name": "LED_A",
                "nodes": [
                    {"refdes": "R1", "logical_pin": "2"},
                    {"refdes": "D1", "logical_pin": "1"},
                ],
            },
            {
                "net_id": "TP_K",
                "name": "TP_K",
                "nodes": [{"refdes": "D1", "logical_pin": "2"}],
            },
            {
                "net_id": "unconnected-(J1-Pad2)",
                "name": "unconnected-(J1-Pad2)",
                "nodes": [{"refdes": "J1", "logical_pin": "2"}],
            },
        ],
    }

    res = import_json_netlist(payload)
    assert len(res.netlist.components) == 3
    assert len(res.netlist.nets) == 3
    assert "2" in res.netlist.components[0].nc_pins

    tp_net = next(n for n in res.netlist.nets if n.net_id == "TP_K")
    assert tp_net.net_status == "single_pin_floating"
    assert any("single_pin_floating" in w for w in res.warnings)

    # Gate blocks before verification
    gate_before = check_verification_gate(res.netlist, res.parts)
    assert gate_before.passed is False
    assert len(gate_before.blocking_reasons) >= 2

    # confirm_verified=True bypasses gate for CLI regression
    assert check_verification_gate(res.netlist, res.parts, confirm_verified=True).passed is True

    # apply_confirm_verified satisfies gate
    res.netlist = apply_confirm_verified(res.netlist)
    assert check_verification_gate(res.netlist, res.parts).passed is True

    proj = build_project_document(res, get_board_preset("perf_5x7cm"), "JSON Test")
    assert proj.name == "JSON Test"


def test_import_csv_netlist_compact_and_long() -> None:
    comps_csv = (
        "refdes,value,part_def_id,footprint_id,part_number\n"
        "R1,10k,res_generic,axial_0.25w,RC0805\n"
        "R2,10k,res_generic,axial_0.25w,\n"
    )
    compact_nets_csv = (
        "net_id,name,net_class,nodes\n"
        "VCC,VCC_5V,power,R1.1;R2.1\n"
        "GND,GND,ground,R1.2;R2.2\n"
    )
    res_compact = import_csv_netlist(comps_csv, compact_nets_csv)
    assert len(res_compact.netlist.nets) == 2
    assert len(res_compact.netlist.nets[0].nodes) == 2

    long_nets_csv = (
        "net_id,name,net_class,refdes,logical_pin\n"
        "VCC,VCC_5V,power,R1,1\n"
        "VCC,VCC_5V,power,R2,1\n"
        "GND,GND,ground,R1,2\n"
        "GND,GND,ground,R2,2\n"
    )
    res_long = import_csv_netlist(comps_csv, long_nets_csv)
    assert len(res_long.netlist.nets) == 2
    assert len(res_long.netlist.nets[1].nodes) == 2


def test_import_kicad_netlist_with_nc_and_uncertain() -> None:
    kicad_sexpr = """
    (export (version D)
      (components
        (comp (ref U1) (value NE5532) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref R1) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207))
        (comp (ref X1) (value MYSTERY_CHIP) (footprint Custom:Unknown_FP))
      )
      (nets
        (net (code 1) (name /VCC_5V)
          (node (ref U1) (pin 8))
          (node (ref R1) (pin 1)))
        (net (code 2) (name /GND)
          (node (ref U1) (pin 4))
          (node (ref X1) (pin 1)))
        (net (code 3) (name "unconnected-(U1-Pad7)")
          (node (ref U1) (pin 7)))
      )
    )
    """
    res = import_kicad_netlist(kicad_sexpr)
    u1 = next(c for c in res.netlist.components if c.refdes == "U1")
    assert u1.part_def_id == "ic_ne5532"
    assert u1.footprint_id == "dip_8_socket"
    assert "7" in u1.nc_pins

    # Unknown X1 should produce an unresolved UncertainItem that blocks the gate
    assert len(res.netlist.uncertain_items) == 1
    assert res.netlist.uncertain_items[0].target_ref == "X1"
    gate = check_verification_gate(res.netlist, res.parts)
    assert gate.passed is False
    assert any("Uncertain" in r or "uncertain" in r for r in gate.blocking_reasons)

    with pytest.raises(ValueError, match="Invalid KiCad"):
        import_kicad_netlist("(not_export (foo bar))")


def test_analog_ic_inference_and_net_class_rules() -> None:
    assert _infer_part_and_footprint("U0", "LM311", "Package_DIP:DIP-8") == (
        "ic_lm311",
        "dip_8_socket",
        None,
    )
    assert _infer_part_and_footprint("U2", "LM358", "Package_DIP:DIP-8") == (
        "ic_lm358",
        "dip_8_socket",
        None,
    )
    assert _infer_part_and_footprint("U3", "LM324", "Package_DIP:DIP-14") == (
        "ic_lm324",
        "dip_14_socket",
        None,
    )
    for val in ("OPA2140", "TL082", "OPA2134"):
        assert _infer_part_and_footprint("U1", val, "Package_DIP:DIP-8") == (
            "ic_opa2140",
            "dip_8_socket",
            None,
        )

    for pwr_net in ("VPOS_10V", "VNEG_10V", "+10V", "-10V", "AVCC", "AVDD", "VIN", "VOUT", "VCC_5V"):
        assert infer_net_class(pwr_net) == "power", f"Expected power for {pwr_net}"

    for analog_net in ("VIN_OUT", "V_HOLD", "V_PEAK", "FB", "HOLD_NODE", "PEAK_SIG"):
        assert infer_net_class(analog_net) == "analog_sensitive", f"Expected analog_sensitive for {analog_net}"

    assert infer_net_class("GND") == "ground"


def test_import_json_netlist_preserves_constraints() -> None:
    payload = {
        "components": [
            {
                "refdes": "J1",
                "part_def_id": "conn_header_2p",
                "footprint_id": "header_1x2",
                "value": "IN",
            },
            {
                "refdes": "R1",
                "part_def_id": "res_generic",
                "footprint_id": "axial_0.25w",
                "value": "1k",
            },
        ],
        "nets": [
            {
                "net_id": "VIN_OUT",
                "name": "VIN_OUT",
                "nodes": [
                    {"refdes": "J1", "logical_pin": "1"},
                    {"refdes": "R1", "logical_pin": "1"},
                ],
            },
            {
                "net_id": "GND",
                "name": "GND",
                "nodes": [
                    {"refdes": "J1", "logical_pin": "2"},
                    {"refdes": "R1", "logical_pin": "2"},
                ],
            },
        ],
        "constraints": {
            "edge_preferences": [
                {"refdes": "J1", "preferred_edge": "left", "face_outward": True}
            ],
            "net_routing_rules": [
                {"net_id": "VIN_OUT", "forbid_top_jumper": True, "weight": 3.5}
            ],
            "test_points": [
                {"net_id": "VIN_OUT", "label": "TP1", "require_adjacent_gnd": True}
            ],
        },
    }

    res = import_json_netlist(payload)
    assert res.constraints is not None
    assert len(res.constraints.edge_preferences) == 1
    assert res.constraints.edge_preferences[0].preferred_edge == "left"
    assert res.constraints.net_routing_rules[0].forbid_top_jumper is True
    assert res.constraints.test_points[0].label == "TP1"

    proj = build_project_document(res, get_board_preset("perf_5x7cm"), "Constraint Passthrough")
    assert proj.constraints == res.constraints

    override = DesignConstraints()
    proj_override = build_project_document(
        res, get_board_preset("perf_5x7cm"), "Override Test", constraints=override
    )
    assert proj_override.constraints == override


def test_kicad_smd_and_reused_ic_model_require_confirmation_and_rv_potentiometer() -> None:
    """SMD-to-THT mapping and reused IC pinout models must emit unresolved uncertains/warnings; exact DIP-8 & RV1 stay clean."""
    # 1. TL082 + SOIC-8: preserves source_footprint/part_number, emits unresolved uncertains & warnings, blocks gate
    smd_source = """(export
      (components
        (comp (ref U1) (value TL082) (footprint Package_SO:SOIC-8_3.9x4.9mm_P1.27mm))
        (comp (ref R1) (value 1k) (footprint Resistor_THT:R_Axial)))
      (nets
        (net (code 1) (name SIG) (node (ref U1) (pin 1)) (node (ref R1) (pin 1)))
        (net (code 2) (name GND) (node (ref U1) (pin 4)) (node (ref R1) (pin 2)))))"""
    res_smd = import_kicad_netlist(smd_source)
    u1 = next(c for c in res_smd.netlist.components if c.refdes == "U1")
    assert u1.value == "TL082"
    assert u1.part_number == "TL082"
    assert u1.source_footprint == "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"
    assert u1.part_def_id == "ic_opa2140"
    assert u1.footprint_id == "dip_8_socket"

    u1_uncertains = [u for u in res_smd.netlist.uncertain_items if u.target_ref == "U1"]
    assert len(u1_uncertains) >= 2
    assert all(u.resolved is False for u in u1_uncertains)
    assert any(u.item_id == "unc_smd_fp_U1" and "SOIC-8" in u.message and "dip_8_socket" in u.message for u in u1_uncertains)
    assert any(u.item_id == "unc_part_alias_U1" and "TL082" in u.message and "ic_opa2140" in u.message for u in u1_uncertains)
    assert len(res_smd.warnings) >= 2
    assert any("SOIC-8" in w and "dip_8_socket" in w for w in res_smd.warnings)
    assert any("TL082" in w and "ic_opa2140" in w for w in res_smd.warnings)

    # Even if other checklist items are checked, unresolved uncertains must block check_verification_gate
    nl_partial = res_smd.netlist.model_copy(deep=True)
    for comp in nl_partial.components:
        comp.polarity_verified = True
    for net in nl_partial.nets:
        net.verified_by_user = True
    nl_partial.verification_checklist.power_nets_checked = True
    nl_partial.verification_checklist.ic_pins_checked = True
    nl_partial.verification_checklist.polarity_checked = True
    gate = check_verification_gate(nl_partial, res_smd.parts)
    assert gate.passed is False
    assert any("Unresolved uncertain items" in reason for reason in gate.blocking_reasons)

    # Explicit overrides suppress the corresponding confirmation prompts
    res_ovr = import_kicad_netlist(
        smd_source,
        part_overrides={"U1": "ic_opa2140"},
        footprint_overrides={"U1": "dip_8_socket"},
    )
    assert res_ovr.netlist.uncertain_items == []
    assert res_ovr.warnings == []

    # 1b. Exact LM358 + DIP-8 maps to ic_lm358 cleanly; LM358 + SOIC-8 still triggers unc_smd_fp_U1
    lm358_dip_source = """(export
      (components
        (comp (ref U1) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref R1) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name SIG) (node (ref U1) (pin 1)) (node (ref R1) (pin 1)))
        (net (code 2) (name GND) (node (ref U1) (pin 4)) (node (ref R1) (pin 2)))))"""
    res_lm358_dip = import_kicad_netlist(lm358_dip_source)
    u1_lm358 = next(c for c in res_lm358_dip.netlist.components if c.refdes == "U1")
    assert u1_lm358.part_def_id == "ic_lm358"
    assert u1_lm358.footprint_id == "dip_8_socket"
    assert res_lm358_dip.netlist.uncertain_items == []
    assert res_lm358_dip.warnings == []

    lm358_smd_source = """(export
      (components
        (comp (ref U1) (value LM358) (footprint Package_SO:SOIC-8_3.9x4.9mm_P1.27mm))
        (comp (ref R1) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name SIG) (node (ref U1) (pin 1)) (node (ref R1) (pin 1)))
        (net (code 2) (name GND) (node (ref U1) (pin 4)) (node (ref R1) (pin 2)))))"""
    res_lm358_smd = import_kicad_netlist(lm358_smd_source)
    assert [u.item_id for u in res_lm358_smd.netlist.uncertain_items] == ["unc_smd_fp_U1"]

    # 2. Exact match OPA2140 + DIP-8 produces zero false-positive uncertains/warnings
    exact_source = """(export
      (components
        (comp (ref U1) (value OPA2140) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref R1) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name SIG) (node (ref U1) (pin 1)) (node (ref R1) (pin 1)))
        (net (code 2) (name GND) (node (ref U1) (pin 4)) (node (ref R1) (pin 2)))))"""
    res_exact = import_kicad_netlist(exact_source)
    u1_exact = next(c for c in res_exact.netlist.components if c.refdes == "U1")
    assert u1_exact.source_footprint == "Package_DIP:DIP-8_W7.62mm"
    assert u1_exact.part_def_id == "ic_opa2140"
    assert u1_exact.footprint_id == "dip_8_socket"
    assert res_exact.netlist.uncertain_items == []
    assert res_exact.warnings == []

    # 3. RV1 potentiometer is mapped to trimmer_pot / trimmer_3296 without hitting resistor branch
    assert _infer_part_and_footprint(
        "RV1", "10k", "Potentiometer_THT:Potentiometer_Bourns_3296W_Vertical"
    ) == ("trimmer_pot", "trimmer_3296", None)

    rv_source = """(export
      (components
        (comp (ref RV1) (value 10k) (footprint Potentiometer_THT:Potentiometer_Bourns_3296W_Vertical))
        (comp (ref R1) (value 1k) (footprint Resistor_THT:R_Axial_DIN0207))
        (comp (ref R2) (value 1k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name VCC_5V) (node (ref RV1) (pin 1)) (node (ref R1) (pin 1)))
        (net (code 2) (name WIPER) (node (ref RV1) (pin 2)) (node (ref R1) (pin 2)) (node (ref R2) (pin 1)))
        (net (code 3) (name GND) (node (ref RV1) (pin 3)) (node (ref R2) (pin 2)))))"""
    res_rv = import_kicad_netlist(rv_source)
    rv1 = next(c for c in res_rv.netlist.components if c.refdes == "RV1")
    assert rv1.part_def_id == "trimmer_pot"
    assert rv1.footprint_id == "trimmer_3296"
    assert rv1.source_footprint == "Potentiometer_THT:Potentiometer_Bourns_3296W_Vertical"
    assert res_rv.netlist.uncertain_items == []
    assert res_rv.warnings == []


def test_split_mixed_bare_headers_and_unsplit_warning_and_mated_plug() -> None:
    """Mixed bare headers warn/block when unsplit, auto-split into single-net headers, and honor mated_plug."""
    payload = {
        "components": [
            {"refdes": "J_PWR", "part_def_id": "conn_header_2p", "footprint_id": "header_1x2", "value": "5V_PWR", "role_hint": "connector"},
            {"refdes": "J_GND2", "part_def_id": "conn_header_2p", "footprint_id": "header_1x2", "value": "GND_BUS", "role_hint": "connector"},
            {"refdes": "J_BUS", "part_def_id": "conn_header_2p", "footprint_id": "header_1x2", "value": "I2C", "role_hint": "connector"},
            {"refdes": "R1", "part_def_id": "res_generic", "footprint_id": "axial_0.25w", "value": "1k"},
        ],
        "nets": [
            {"net_id": "VCC", "name": "VCC", "nodes": [{"refdes": "J_PWR", "logical_pin": "1"}, {"refdes": "J_BUS", "logical_pin": "1"}, {"refdes": "R1", "logical_pin": "1"}]},
            {"net_id": "GND", "name": "GND", "nodes": [{"refdes": "J_PWR", "logical_pin": "2"}, {"refdes": "J_GND2", "logical_pin": "1"}, {"refdes": "J_GND2", "logical_pin": "2"}, {"refdes": "J_BUS", "logical_pin": "2"}, {"refdes": "R1", "logical_pin": "2"}]},
        ],
        "constraints": {
            "edge_preferences": [{"refdes": "J_PWR", "preferred_edge": "left", "face_outward": True}]
        },
    }

    # 1. Default Python API (split_bare_headers=False) flags mixed bare headers as warnings + unresolved uncertains
    res_unsplit = import_json_netlist(payload, mated_plug_refdes={"J_BUS"})
    j_bus = next(c for c in res_unsplit.netlist.components if c.refdes == "J_BUS")
    assert j_bus.header_interface_mode == "mated_plug"
    assert any(u.target_ref == "J_PWR" and "bare_header_mixed" in u.item_id for u in res_unsplit.netlist.uncertain_items)
    assert not any(u.target_ref == "J_GND2" for u in res_unsplit.netlist.uncertain_items)
    assert not any(u.target_ref == "J_BUS" for u in res_unsplit.netlist.uncertain_items)

    # 2. split_bare_headers=True splits J_PWR into two header_1x1 pins, preserves same-net J_GND2 and mated_plug J_BUS
    res_split = import_json_netlist(payload, split_bare_headers=True, mated_plug_refdes={"J_BUS"})
    refs = {c.refdes: c for c in res_split.netlist.components}
    assert "J_PWR" not in refs
    assert "J_PWR_P1" in refs and refs["J_PWR_P1"].footprint_id == "header_1x1"
    assert "J_PWR_P2" in refs and refs["J_PWR_P2"].footprint_id == "header_1x1"
    assert refs["J_PWR_P1"].header_group_id == "J_PWR"
    assert refs["J_PWR_P2"].header_group_id == "J_PWR"
    assert "J_GND2" in refs and refs["J_GND2"].footprint_id == "header_1x2"
    assert refs["J_GND2"].header_group_id is None
    assert "J_BUS" in refs and refs["J_BUS"].header_interface_mode == "mated_plug"
    assert refs["J_BUS"].header_group_id is None
    assert "conn_header_1p" in res_split.parts and "header_1x1" in res_split.footprints
    assert res_split.constraints is not None
    assert {ep.refdes for ep in res_split.constraints.edge_preferences} == {"J_PWR_P1", "J_PWR_P2"}

    # 3. KiCad 1X01 footprint maps to conn_header_1p / header_1x1
    assert _infer_part_and_footprint("J1", "TP1", "Connector_PinHeader_2.54mm:PinHeader_1x01_P2.54mm_Vertical") == (
        "conn_header_1p",
        "header_1x1",
        None,
    )


def test_kicad_diode_led_and_electrolytic_polarity_pinfunction_mapping() -> None:
    """KiCad standard Device:D (1=K, 2=A), LED, and electrolytic cap pinfunctions map to PerfPilot polarity accurately."""
    # 1. KiCad standard diode: Pin 1=K on SIG, Pin 2=A on GND -> must map SIG to logical pin 2 (K), GND to 1 (A)
    kicad_diode = """(export (version "E")
      (components
        (comp (ref D1) (value 1N4148) (footprint Diode_THT:D_DO-35_SOD27_P10.16mm_Horizontal))
        (comp (ref D2) (value LED) (footprint LED_THT:LED_D5.0mm))
        (comp (ref C1) (value 10uF) (footprint Capacitor_THT:CP_Radial_D5.0mm_P2.50mm))
        (comp (ref R1) (value 1k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name SIG)
          (node (ref D1) (pin 1) (pinfunction "K"))
          (node (ref D2) (pin 1) (pinfunction "K"))
          (node (ref C1) (pin 1) (pinfunction "-"))
          (node (ref R1) (pin 1)))
        (net (code 2) (name GND)
          (node (ref D1) (pin 2) (pinfunction "A"))
          (node (ref D2) (pin 2) (pinfunction "A"))
          (node (ref C1) (pin 2) (pinfunction "+"))
          (node (ref R1) (pin 2)))))"""
    res = import_kicad_netlist(kicad_diode)
    assert res.netlist.uncertain_items == []

    def _pin_name_by_net(ref: str) -> dict[str, str]:
        comp = next(c for c in res.netlist.components if c.refdes == ref)
        pin_names = {p.logical_pin: p.pin_name for p in res.parts[comp.part_def_id].pins}
        return {
            net.net_id: pin_names[n.logical_pin]
            for net in res.netlist.nets
            for n in net.nodes
            if n.refdes == ref
        }

    assert _pin_name_by_net("D1") == {"SIG": "K", "GND": "A"}
    assert _pin_name_by_net("D2") == {"SIG": "K", "GND": "A"}
    assert _pin_name_by_net("C1") == {"SIG": "NEG", "GND": "POS"}
    d1 = next(c for c in res.netlist.components if c.refdes == "D1")
    assert d1.pin_aliases.get("2") == "kicad_pin_1(K)"
    assert d1.pin_aliases.get("1") == "kicad_pin_2(A)"
    assert any("Remapped polarized component D1" in w for w in res.warnings)

    # 2. KiCad diode omitting pinfunction emits unresolved polarity confirmation item blocking gate
    kicad_no_pf = """(export (version "D")
      (components
        (comp (ref D1) (value 1N4148) (footprint Diode_THT:D_DO-35_SOD27_P10.16mm_Horizontal))
        (comp (ref R1) (value 1k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name SIG) (node (ref D1) (pin 1)) (node (ref R1) (pin 1)))
        (net (code 2) (name GND) (node (ref D1) (pin 2)) (node (ref R1) (pin 2)))))"""
    res_no_pf = import_kicad_netlist(kicad_no_pf)
    assert any(u.item_id == "unc_polarity_pinout_D1" and not u.resolved for u in res_no_pf.netlist.uncertain_items)
    gate = check_verification_gate(res_no_pf.netlist, res_no_pf.parts)
    assert gate.passed is False


def test_kicad_3pin_regulators_transistors_and_lm324_pinfunction_safeguards() -> None:
    """3-pin regulators/BJTs map KiCad pinfunctions accurately, block on missing/conflicting metadata, and LM324 maps cleanly."""

    def _pin_name_by_net(res, ref: str) -> dict[str, str]:
        comp = next(c for c in res.netlist.components if c.refdes == ref)
        pin_names = {p.logical_pin: p.pin_name for p in res.parts[comp.part_def_id].pins}
        return {
            net.net_id: pin_names[n.logical_pin]
            for net in res.netlist.nets
            for n in net.nodes
            if n.refdes == ref
        }

    # a) KiCad standard AMS1117 (1=GND, 2=VO, 3=VI) -> PerfPilot (1=VIN, 2=GND, 3=VOUT) + SOT-223 triggers SMD gate
    kicad_ams_sot = """(export (version "E")
      (components
        (comp (ref U1) (value AMS1117-3.3) (footprint Package_TO_SOT_SMD:SOT-223-3_TabPin2))
        (comp (ref R1) (value 1k) (footprint Resistor_THT:R_Axial_DIN0207))
        (comp (ref R2) (value 1k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name VIN_5V) (node (ref U1) (pin 3) (pinfunction "VI")) (node (ref R1) (pin 1)))
        (net (code 2) (name GND) (node (ref U1) (pin 1) (pinfunction "GND")) (node (ref R1) (pin 2)) (node (ref R2) (pin 2)))
        (net (code 3) (name VOUT_3V3) (node (ref U1) (pin 2) (pinfunction "VO")) (node (ref R2) (pin 1)))))"""
    res_ams = import_kicad_netlist(kicad_ams_sot)
    u1_ams = next(c for c in res_ams.netlist.components if c.refdes == "U1")
    assert u1_ams.part_def_id == "reg_ams1117"
    assert u1_ams.footprint_id == "mod_buck_ams1117"
    assert _pin_name_by_net(res_ams, "U1") == {"VIN_5V": "VIN", "GND": "GND", "VOUT_3V3": "VOUT"}
    assert u1_ams.pin_aliases == {
        "1": "kicad_pin_3(VI)",
        "2": "kicad_pin_1(GND)",
        "3": "kicad_pin_2(VO)",
    }
    assert any("Remapped polarized component U1" in w for w in res_ams.warnings)
    assert [u.item_id for u in res_ams.netlist.uncertain_items] == ["unc_smd_fp_U1"]

    # a2) 4-pin SOT-223 with duplicate VO pins conflicts and emits unc_polarity_pinout_U1
    kicad_ams_4pin_conflict = """(export (version "E")
      (components
        (comp (ref U1) (value AMS1117-3.3) (footprint Package_TO_SOT_SMD:SOT-223))
        (comp (ref R1) (value 1k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name VIN_5V) (node (ref U1) (pin 3) (pinfunction "VI")) (node (ref R1) (pin 1)))
        (net (code 2) (name GND) (node (ref U1) (pin 1) (pinfunction "GND")) (node (ref R1) (pin 2)))
        (net (code 3) (name VOUT_3V3) (node (ref U1) (pin 2) (pinfunction "VO")) (node (ref U1) (pin 4) (pinfunction "VO")))))"""
    res_ams_conflict = import_kicad_netlist(kicad_ams_4pin_conflict)
    assert any(u.item_id == "unc_polarity_pinout_U1" and not u.resolved for u in res_ams_conflict.netlist.uncertain_items)
    assert check_verification_gate(res_ams_conflict.netlist, res_ams_conflict.parts).passed is False

    # b) AMS1117 omitting pinfunction generates unresolved unc_polarity_pinout_U1 and blocks gate
    kicad_ams_no_pf = """(export (version "D")
      (components
        (comp (ref U1) (value AMS1117-3.3) (footprint Module:AMS1117_THT))
        (comp (ref R1) (value 1k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name VIN_5V) (node (ref U1) (pin 1)) (node (ref R1) (pin 1)))
        (net (code 2) (name GND) (node (ref U1) (pin 2)) (node (ref R1) (pin 2)))
        (net (code 3) (name VOUT_3V3) (node (ref U1) (pin 3)))))"""
    res_ams_no_pf = import_kicad_netlist(kicad_ams_no_pf)
    assert any(u.item_id == "unc_polarity_pinout_U1" and not u.resolved for u in res_ams_no_pf.netlist.uncertain_items)
    assert check_verification_gate(res_ams_no_pf.netlist, res_ams_no_pf.parts).passed is False

    # c) LM7805 omitting pinfunction blocks gate; full IN/GND/OUT imports cleanly with 0 uncertains/warnings
    kicad_7805_no_pf = """(export (version "D")
      (components
        (comp (ref U1) (value LM7805) (footprint Package_TO_SOT_THT:TO-220-3_Vertical))
        (comp (ref R1) (value 1k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name VIN_12V) (node (ref U1) (pin 1)) (node (ref R1) (pin 1)))
        (net (code 2) (name GND) (node (ref U1) (pin 2)) (node (ref R1) (pin 2)))
        (net (code 3) (name VCC_5V) (node (ref U1) (pin 3)))))"""
    res_7805_no_pf = import_kicad_netlist(kicad_7805_no_pf)
    assert any(u.item_id == "unc_polarity_pinout_U1" and not u.resolved for u in res_7805_no_pf.netlist.uncertain_items)
    assert check_verification_gate(res_7805_no_pf.netlist, res_7805_no_pf.parts).passed is False

    kicad_7805_clean = """(export (version "E")
      (components
        (comp (ref U1) (value LM7805) (footprint Package_TO_SOT_THT:TO-220-3_Vertical))
        (comp (ref R1) (value 1k) (footprint Resistor_THT:R_Axial_DIN0207))
        (comp (ref R2) (value 1k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name VIN_12V) (node (ref U1) (pin 1) (pinfunction "IN")) (node (ref R1) (pin 1)))
        (net (code 2) (name GND) (node (ref U1) (pin 2) (pinfunction "GND")) (node (ref R1) (pin 2)) (node (ref R2) (pin 2)))
        (net (code 3) (name VCC_5V) (node (ref U1) (pin 3) (pinfunction "OUT")) (node (ref R2) (pin 1)))))"""
    res_7805_clean = import_kicad_netlist(kicad_7805_clean)
    assert _pin_name_by_net(res_7805_clean, "U1") == {"VIN_12V": "IN", "GND": "GND", "VCC_5V": "OUT"}
    assert res_7805_clean.netlist.uncertain_items == []
    assert res_7805_clean.warnings == []

    # d) Q_NPN_CBE (2N2222) and Q_PNP_EBC (S8550 / 2N2905): pinout remap, alias checks, exact S8550 clean, missing pf blocks
    kicad_bjt_mix = """(export (version "E")
      (components
        (comp (ref Q1) (value 2N2222) (footprint Package_TO_SOT_THT:TO-92_Inline))
        (comp (ref Q2) (value S8550) (footprint Package_TO_SOT_THT:TO-92_Inline))
        (comp (ref Q3) (value 2N2905) (footprint Package_TO_SOT_THT:TO-92_Inline))
        (comp (ref R1) (value 1k) (footprint Resistor_THT:R_Axial_DIN0207))
        (comp (ref R2) (value 1k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name COL_NET)
          (node (ref Q1) (pin 1) (pinfunction "C"))
          (node (ref Q2) (pin 3) (pinfunction "C"))
          (node (ref Q3) (pin 3) (pinfunction "C"))
          (node (ref R1) (pin 1)))
        (net (code 2) (name BASE_NET)
          (node (ref Q1) (pin 2) (pinfunction "B"))
          (node (ref Q2) (pin 2) (pinfunction "B"))
          (node (ref Q3) (pin 2) (pinfunction "B"))
          (node (ref R2) (pin 1)))
        (net (code 3) (name EMIT_NET)
          (node (ref Q1) (pin 3) (pinfunction "E"))
          (node (ref Q2) (pin 1) (pinfunction "E"))
          (node (ref Q3) (pin 1) (pinfunction "E"))
          (node (ref R1) (pin 2))
          (node (ref R2) (pin 2)))))"""
    res_bjt = import_kicad_netlist(kicad_bjt_mix)
    q1 = next(c for c in res_bjt.netlist.components if c.refdes == "Q1")
    q2 = next(c for c in res_bjt.netlist.components if c.refdes == "Q2")
    q3 = next(c for c in res_bjt.netlist.components if c.refdes == "Q3")
    assert (q1.part_def_id, q1.footprint_id, q1.part_number) == ("npn_s8050", "to92_transistor", "2N2222")
    assert (q2.part_def_id, q2.footprint_id, q2.part_number) == ("pnp_s8550", "to92_transistor", "S8550")
    assert (q3.part_def_id, q3.footprint_id, q3.part_number) == ("pnp_s8550", "to92_transistor", "2N2905")
    for ref in ("Q1", "Q2", "Q3"):
        assert _pin_name_by_net(res_bjt, ref) == {"COL_NET": "C", "BASE_NET": "B", "EMIT_NET": "E"}
    assert q1.pin_aliases == {"1": "kicad_pin_3(E)", "3": "kicad_pin_1(C)"}
    assert q2.pin_aliases == {}
    unc_ids = {u.item_id for u in res_bjt.netlist.uncertain_items}
    assert unc_ids == {"unc_part_alias_Q1", "unc_part_alias_Q3"}

    kicad_s8550_clean = """(export (version "E")
      (components
        (comp (ref Q1) (value S8550) (footprint Package_TO_SOT_THT:TO-92_Inline))
        (comp (ref R1) (value 1k) (footprint Resistor_THT:R_Axial_DIN0207))
        (comp (ref R2) (value 1k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name E_NET) (node (ref Q1) (pin 1) (pinfunction "E")) (node (ref R1) (pin 1)))
        (net (code 2) (name B_NET) (node (ref Q1) (pin 2) (pinfunction "B")) (node (ref R1) (pin 2)) (node (ref R2) (pin 1)))
        (net (code 3) (name C_NET) (node (ref Q1) (pin 3) (pinfunction "C")) (node (ref R2) (pin 2)))))"""
    res_s8550_clean = import_kicad_netlist(kicad_s8550_clean)
    assert res_s8550_clean.netlist.uncertain_items == []
    assert res_s8550_clean.warnings == []

    kicad_bjt_no_pf = """(export (version "D")
      (components
        (comp (ref Q1) (value S8550) (footprint Package_TO_SOT_THT:TO-92_Inline))
        (comp (ref R1) (value 1k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name E_NET) (node (ref Q1) (pin 1)) (node (ref R1) (pin 1)))
        (net (code 2) (name B_NET) (node (ref Q1) (pin 2)) (node (ref R1) (pin 2)))
        (net (code 3) (name C_NET) (node (ref Q1) (pin 3)))))"""
    res_bjt_no_pf = import_kicad_netlist(kicad_bjt_no_pf)
    assert any(u.item_id == "unc_polarity_pinout_Q1" and not u.resolved for u in res_bjt_no_pf.netlist.uncertain_items)
    assert check_verification_gate(res_bjt_no_pf.netlist, res_bjt_no_pf.parts).passed is False

    # e) LM324 + DIP-14 maps cleanly to ic_lm324 / dip_14_socket with 0 uncertains/warnings
    kicad_lm324 = """(export (version "E")
      (components
        (comp (ref U1) (value LM324) (footprint Package_DIP:DIP-14_W7.62mm))
        (comp (ref R1) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name VCC_5V) (node (ref U1) (pin 4)) (node (ref R1) (pin 1)))
        (net (code 2) (name GND) (node (ref U1) (pin 11)) (node (ref R1) (pin 2)))))"""
    res_lm324 = import_kicad_netlist(kicad_lm324)
    u1_324 = next(c for c in res_lm324.netlist.components if c.refdes == "U1")
    assert u1_324.part_def_id == "ic_lm324"
    assert u1_324.footprint_id == "dip_14_socket"
    assert res_lm324.netlist.uncertain_items == []
    assert res_lm324.warnings == []


def test_kicad_libsource_generic_values_and_new_parts_inference() -> None:
    """(libsource ...) disambiguates generic values, 1x5/1x8 headers, 8 new parts, and reused aliases."""
    # Direct 3-arg backwards-compatible calls for all 8 new parts + 1x5/1x8 headers
    assert _infer_part_and_footprint("U1", "TL072", "Package_DIP:DIP-8_W7.62mm") == (
        "ic_tl072",
        "dip_8_socket",
        None,
    )
    assert _infer_part_and_footprint("U2", "LM393", "Package_DIP:DIP-8_W7.62mm") == (
        "ic_lm393",
        "dip_8_socket",
        None,
    )
    assert _infer_part_and_footprint("U3", "SN74HC00N", "Package_DIP:DIP-14_W7.62mm") == (
        "ic_74hc00",
        "dip_14_socket",
        None,
    )
    assert _infer_part_and_footprint("U4", "LM317", "Package_TO_SOT_THT:TO-220-3_Vertical") == (
        "reg_lm317",
        "to220_vertical",
        None,
    )
    assert _infer_part_and_footprint("D1", "1N4007", "Diode_THT:D_DO-41_SOD81_P10.16mm_Horizontal") == (
        "diode_1n4007",
        "axial_diode_do41",
        None,
    )
    assert _infer_part_and_footprint("D2", "1N5819", "Diode_THT:D_DO-41_SOD81_P10.16mm_Horizontal") == (
        "diode_1n5819",
        "axial_diode_do41",
        None,
    )
    assert _infer_part_and_footprint("Q1", "2N7000", "Package_TO_SOT_THT:TO-92_Inline") == (
        "nmos_2n7000",
        "to92_transistor",
        None,
    )
    assert _infer_part_and_footprint("Q2", "IRFZ44N", "Package_TO_SOT_THT:TO-220-3_Vertical") == (
        "nmos_irfz44n",
        "to220_vertical",
        None,
    )
    assert _infer_part_and_footprint("J5", "SPI", "Connector_PinHeader_2.54mm:PinHeader_1x05_P2.54mm_Vertical") == (
        "conn_header_5p",
        "header_1x5",
        None,
    )
    assert _infer_part_and_footprint("J8", "BUS", "", kicad_lib="Connector", kicad_part="Conn_01x08_Pin") == (
        "conn_header_8p",
        "header_1x8",
        None,
    )

    # Full KiCad 6/7/8 netlist with (libsource ...) + (property ...) + (tstamps ...)
    kicad_libsrc = """(export (version "E")
      (components
        (comp (ref R_GAIN) (value "Gain_Adj")
          (footprint "")
          (libsource (lib "Device") (part "R_Potentiometer_Trim"))
          (property (name "Sheetname") (value ""))
          (tstamps "00000001"))
        (comp (ref LD1) (value "PWR_IND")
          (footprint "")
          (libsource (lib "Device") (part "LED_Small"))
          (tstamps "00000002"))
        (comp (ref C_BULK) (value "BulkFilter")
          (footprint "")
          (libsource (lib "Device") (part "C_Polarized"))
          (tstamps "00000003"))
        (comp (ref BTN1) (value "ResetKey")
          (footprint "")
          (libsource (lib "Switch") (part "SW_Push"))
          (tstamps "00000004"))
        (comp (ref U1) (value "OpAmp_Stage1")
          (footprint "Package_DIP:DIP-8_W7.62mm")
          (libsource (lib "Amplifier_Operational") (part "LM358"))
          (tstamps "00000005"))
        (comp (ref U2) (value "74LS00")
          (footprint "Package_DIP:DIP-14_W7.62mm")
          (libsource (lib "74xx") (part "74LS00"))
          (tstamps "00000006"))
        (comp (ref J5) (value "IO_5P")
          (footprint "")
          (libsource (lib "Connector_Generic") (part "Conn_01x05_Pin")))
        (comp (ref J8) (value "IO_8P")
          (footprint "")
          (libsource (lib "Connector_Generic") (part "Conn_01x08_Pin"))))
      (nets
        (net (code 1) (name VCC_5V)
          (node (ref U1) (pin 8))
          (node (ref U2) (pin 14))
          (node (ref R_GAIN) (pin 1))
          (node (ref LD1) (pin 2) (pinfunction "A"))
          (node (ref C_BULK) (pin 1) (pinfunction "+"))
          (node (ref BTN1) (pin 1))
          (node (ref J5) (pin 1))
          (node (ref J8) (pin 1)))
        (net (code 2) (name GND)
          (node (ref U1) (pin 4))
          (node (ref U2) (pin 7))
          (node (ref R_GAIN) (pin 3))
          (node (ref LD1) (pin 1) (pinfunction "K"))
          (node (ref C_BULK) (pin 2) (pinfunction "-"))
          (node (ref BTN1) (pin 3))
          (node (ref J5) (pin 2))
          (node (ref J8) (pin 2)))))"""
    res = import_kicad_netlist(kicad_libsrc, mated_plug_refdes={"J5", "J8"})
    by_ref = {c.refdes: c for c in res.netlist.components}
    assert (by_ref["R_GAIN"].part_def_id, by_ref["R_GAIN"].footprint_id) == ("trimmer_pot", "trimmer_3296")
    assert (by_ref["LD1"].part_def_id, by_ref["LD1"].footprint_id) == ("led_generic", "led_5mm")
    assert (by_ref["C_BULK"].part_def_id, by_ref["C_BULK"].footprint_id) == ("cap_electrolytic", "radial_cap_elec_5mm")
    assert (by_ref["BTN1"].part_def_id, by_ref["BTN1"].footprint_id) == ("switch_tact", "tact_switch_6x6")
    assert (by_ref["U1"].part_def_id, by_ref["U1"].footprint_id) == ("ic_lm358", "dip_8_socket")
    assert (by_ref["U2"].part_def_id, by_ref["U2"].footprint_id) == ("ic_74hc00", "dip_14_socket")
    assert (by_ref["J5"].part_def_id, by_ref["J5"].footprint_id) == ("conn_header_5p", "header_1x5")
    assert (by_ref["J8"].part_def_id, by_ref["J8"].footprint_id) == ("conn_header_8p", "header_1x8")

    # U1 has business alias value "OpAmp_Stage1" but exact kicad_part="LM358" -> NO alias uncertain
    # U2 has 74LS00 reusing ic_74hc00 -> MUST emit unc_part_alias_U2
    unc_ids = {u.item_id for u in res.netlist.uncertain_items}
    assert "unc_part_alias_U1" not in unc_ids
    assert "unc_part_alias_U2" in unc_ids


def test_kicad_multi_unit_merge_unused_nc_and_power_unit_guard() -> None:
    """Multi-unit U1A/U1B/U1C merge cleanly; unused subunits mark nc_pins; missing power or pin conflict blocks gate."""
    # 1. Clean merge of U1A + U1B + U1C (LM358) into single U1
    kicad_merge = """(export (version "E")
      (components
        (comp (ref U1A) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref U1B) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref U1C) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref R1) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207))
        (comp (ref R2) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name VCC_5V) (node (ref U1C) (pin 8)) (node (ref R1) (pin 1)))
        (net (code 2) (name GND) (node (ref U1C) (pin 4)) (node (ref R2) (pin 2)))
        (net (code 3) (name SIG_IN) (node (ref U1A) (pin 3)) (node (ref R1) (pin 2)))
        (net (code 4) (name STAGE1_OUT) (node (ref U1A) (pin 1)) (node (ref U1A) (pin 2)) (node (ref U1B) (pin 5)))
        (net (code 5) (name STAGE2_OUT) (node (ref U1B) (pin 7)) (node (ref U1B) (pin 6)) (node (ref R2) (pin 1)))))"""
    res_merge = import_kicad_netlist(kicad_merge)
    refs = [c.refdes for c in res_merge.netlist.components]
    assert refs.count("U1") == 1
    assert "U1A" not in refs and "U1B" not in refs and "U1C" not in refs
    assert res_merge.netlist.uncertain_items == []
    assert any("Merged multi-unit KiCad symbols" in w for w in res_merge.warnings)
    u1_pins = {n.logical_pin for net in res_merge.netlist.nets for n in net.nodes if n.refdes == "U1"}
    assert u1_pins == {"1", "2", "3", "4", "5", "6", "7", "8"}

    # 2. Only Unit A used on LM358 and 74HC00 -> unused subunits auto-marked as nc_pins
    kicad_unused = """(export (version "E")
      (components
        (comp (ref U1) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref U2) (value 74HC00) (footprint Package_DIP:DIP-14_W7.62mm))
        (comp (ref R1) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name VCC_5V) (node (ref U1) (pin 8)) (node (ref U2) (pin 14)) (node (ref R1) (pin 1)))
        (net (code 2) (name GND) (node (ref U1) (pin 4)) (node (ref U2) (pin 7)) (node (ref R1) (pin 2)))
        (net (code 3) (name OP_IN) (node (ref U1) (pin 3)) (node (ref U2) (pin 1)) (node (ref U2) (pin 2)))
        (net (code 4) (name OP_OUT) (node (ref U1) (pin 1)) (node (ref U1) (pin 2)) (node (ref U2) (pin 3)))))"""
    res_unused = import_kicad_netlist(kicad_unused)
    u1_unused = next(c for c in res_unused.netlist.components if c.refdes == "U1")
    u2_unused = next(c for c in res_unused.netlist.components if c.refdes == "U2")
    assert set(u1_unused.nc_pins) == {"5", "6", "7"}
    assert set(u2_unused.nc_pins) == {"4", "5", "6", "8", "9", "10", "11", "12", "13"}
    assert res_unused.netlist.uncertain_items == []
    assert any("Auto-marked unused subunit" in w for w in res_unused.warnings)

    # 3. Missing power unit (4/8 on LM358, 7/14 on 74HC00) -> emits unc_missing_power_unit_* and blocks gate
    kicad_no_pwr = """(export (version "E")
      (components
        (comp (ref U1) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref U2) (value 74HC00) (footprint Package_DIP:DIP-14_W7.62mm))
        (comp (ref R1) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name SIG_A) (node (ref U1) (pin 3)) (node (ref U2) (pin 1)) (node (ref R1) (pin 1)))
        (net (code 2) (name SIG_B) (node (ref U1) (pin 1)) (node (ref U1) (pin 2)) (node (ref U2) (pin 2)) (node (ref U2) (pin 3)) (node (ref R1) (pin 2)))))"""
    res_no_pwr = import_kicad_netlist(kicad_no_pwr)
    unc_ids_no_pwr = {u.item_id for u in res_no_pwr.netlist.uncertain_items if not u.resolved}
    assert "unc_missing_power_unit_U1" in unc_ids_no_pwr
    assert "unc_missing_power_unit_U2" in unc_ids_no_pwr
    assert check_verification_gate(res_no_pwr.netlist, res_no_pwr.parts).passed is False

    # 4. Same pin connected to different nets across U1A/U1B -> refuse merge and block gate
    kicad_conflict = """(export (version "E")
      (components
        (comp (ref U1A) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref U1B) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref R1) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name NET_A) (node (ref U1A) (pin 1)) (node (ref R1) (pin 1)))
        (net (code 2) (name NET_B) (node (ref U1B) (pin 1)) (node (ref R1) (pin 2)))))"""
    res_conflict = import_kicad_netlist(kicad_conflict)
    conflict_refs = {c.refdes for c in res_conflict.netlist.components}
    assert {"U1A", "U1B"}.issubset(conflict_refs)
    assert "U1" not in conflict_refs
    assert any(
        u.item_id == "unc_multi_unit_conflict_U1" and not u.resolved
        for u in res_conflict.netlist.uncertain_items
    )
    assert check_verification_gate(res_conflict.netlist, res_conflict.parts).passed is False


def test_kicad_lm317_and_mosfet_pinfunction_safeguards() -> None:
    """LM317 (ADJ/VO/VI), 2N7000 (S/G/D), and IRFZ44N (G/D/S) remap pinfunctions accurately and block when missing."""

    def _pin_name_by_net(res, ref: str) -> dict[str, str]:
        comp = next(c for c in res.netlist.components if c.refdes == ref)
        pin_names = {p.logical_pin: p.pin_name for p in res.parts[comp.part_def_id].pins}
        return {
            net.net_id: pin_names[n.logical_pin]
            for net in res.netlist.nets
            for n in net.nodes
            if n.refdes == ref
        }

    # Remap scrambled KiCad pin numbers via (pinfunction ...)
    kicad_pol = """(export (version "E")
      (components
        (comp (ref U1) (value LM317) (footprint Package_TO_SOT_THT:TO-220-3_Vertical))
        (comp (ref Q1) (value 2N7000) (footprint Package_TO_SOT_THT:TO-92_Inline))
        (comp (ref Q2) (value IRFZ44N) (footprint Package_TO_SOT_THT:TO-220-3_Vertical))
        (comp (ref R1) (value 240) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name VIN_12V)
          (node (ref U1) (pin 1) (pinfunction "VI"))
          (node (ref Q1) (pin 1) (pinfunction "D"))
          (node (ref Q2) (pin 3) (pinfunction "D")))
        (net (code 2) (name VOUT_5V)
          (node (ref U1) (pin 3) (pinfunction "VO"))
          (node (ref Q1) (pin 3) (pinfunction "G"))
          (node (ref Q2) (pin 2) (pinfunction "G"))
          (node (ref R1) (pin 1)))
        (net (code 3) (name ADJ_GND)
          (node (ref U1) (pin 2) (pinfunction "ADJ"))
          (node (ref Q1) (pin 2) (pinfunction "S"))
          (node (ref Q2) (pin 1) (pinfunction "S"))
          (node (ref R1) (pin 2)))))"""
    res_pol = import_kicad_netlist(kicad_pol)
    assert res_pol.netlist.uncertain_items == []
    assert _pin_name_by_net(res_pol, "U1") == {"VIN_12V": "VIN", "VOUT_5V": "VOUT", "ADJ_GND": "ADJ"}
    assert _pin_name_by_net(res_pol, "Q1") == {"VIN_12V": "D", "VOUT_5V": "G", "ADJ_GND": "S"}
    assert _pin_name_by_net(res_pol, "Q2") == {"VIN_12V": "D", "VOUT_5V": "G", "ADJ_GND": "S"}

    # Missing pinfunction on LM317, 2N7000, IRFZ44N blocks gate
    kicad_missing = """(export (version "D")
      (components
        (comp (ref U1) (value LM317) (footprint Package_TO_SOT_THT:TO-220-3_Vertical))
        (comp (ref Q1) (value 2N7000) (footprint Package_TO_SOT_THT:TO-92_Inline))
        (comp (ref Q2) (value IRFZ44N) (footprint Package_TO_SOT_THT:TO-220-3_Vertical)))
      (nets
        (net (code 1) (name VIN_12V) (node (ref U1) (pin 3)) (node (ref Q1) (pin 3)) (node (ref Q2) (pin 2)))
        (net (code 2) (name VOUT_5V) (node (ref U1) (pin 2)) (node (ref Q1) (pin 2)) (node (ref Q2) (pin 1)))
        (net (code 3) (name GND) (node (ref U1) (pin 1)) (node (ref Q1) (pin 1)) (node (ref Q2) (pin 3)))))"""
    res_missing = import_kicad_netlist(kicad_missing)
    missing_ids = {u.item_id for u in res_missing.netlist.uncertain_items if not u.resolved}
    assert {"unc_polarity_pinout_U1", "unc_polarity_pinout_Q1", "unc_polarity_pinout_Q2"}.issubset(missing_ids)
    assert check_verification_gate(res_missing.netlist, res_missing.parts).passed is False


def test_kicad_multi_unit_and_expanded_parts_e2e_solve_smoke() -> None:
    """End-to-end KiCad multi-unit LM358 + LM317 + 2N7000 + 1N5819 + split bare header solves with 0 hard errors."""
    from perfpilot.drc.evaluator import evaluate_candidate
    from perfpilot.solver.engine import solve_project

    kicad_e2e = """(export (version "E")
      (components
        (comp (ref J1) (value "PWR_IN") (footprint "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical"))
        (comp (ref D1) (value "1N5819") (footprint "Diode_THT:D_DO-41_SOD81_P10.16mm_Horizontal"))
        (comp (ref U2) (value "LM317") (footprint "Package_TO_SOT_THT:TO-220-3_Vertical"))
        (comp (ref R1) (value "240") (footprint "Resistor_THT:R_Axial_DIN0207"))
        (comp (ref R2) (value "720") (footprint "Resistor_THT:R_Axial_DIN0207"))
        (comp (ref U1A) (value "LM358") (footprint "Package_DIP:DIP-8_W7.62mm"))
        (comp (ref U1B) (value "LM358") (footprint "Package_DIP:DIP-8_W7.62mm"))
        (comp (ref U1C) (value "LM358") (footprint "Package_DIP:DIP-8_W7.62mm"))
        (comp (ref Q1) (value "2N7000") (footprint "Package_TO_SOT_THT:TO-92_Inline"))
        (comp (ref R3) (value "1k") (footprint "Resistor_THT:R_Axial_DIN0207")))
      (nets
        (net (code 1) (name VIN_RAW)
          (node (ref J1) (pin 1))
          (node (ref D1) (pin 2) (pinfunction "A")))
        (net (code 2) (name VIN_PROT)
          (node (ref D1) (pin 1) (pinfunction "K"))
          (node (ref U2) (pin 3) (pinfunction "VI")))
        (net (code 3) (name VREG_5V)
          (node (ref U2) (pin 2) (pinfunction "VO"))
          (node (ref R1) (pin 1))
          (node (ref U1C) (pin 8))
          (node (ref R3) (pin 1)))
        (net (code 4) (name VADJ)
          (node (ref U2) (pin 1) (pinfunction "ADJ"))
          (node (ref R1) (pin 2))
          (node (ref R2) (pin 1))
          (node (ref U1A) (pin 3)))
        (net (code 5) (name BUF_A)
          (node (ref U1A) (pin 1))
          (node (ref U1A) (pin 2))
          (node (ref U1B) (pin 5)))
        (net (code 6) (name GATE_DRV)
          (node (ref U1B) (pin 7))
          (node (ref U1B) (pin 6))
          (node (ref Q1) (pin 2) (pinfunction "G")))
        (net (code 7) (name LOAD_D)
          (node (ref R3) (pin 2))
          (node (ref Q1) (pin 3) (pinfunction "D")))
        (net (code 8) (name GND)
          (node (ref J1) (pin 2))
          (node (ref R2) (pin 2))
          (node (ref U1C) (pin 4))
          (node (ref Q1) (pin 1) (pinfunction "S")))))"""

    res = import_kicad_netlist(kicad_e2e, split_bare_headers=True)
    refs = {c.refdes for c in res.netlist.components}
    assert "U1" in refs and "U1A" not in refs and "U1B" not in refs and "U1C" not in refs
    assert "J1_P1" in refs and "J1_P2" in refs
    assert res.netlist.uncertain_items == []

    res.netlist = apply_confirm_verified(res.netlist)
    proj = build_project_document(res, get_board_preset("perf_5x7cm"), "Stage9 KiCad Multi-Unit Smoke")
    cand = solve_project(proj, strategy_profile="easy_solder", timeout_sec=15.0)
    rep = evaluate_candidate(proj, cand.placements, cand.routing)
    assert rep.software_solderable is True
    assert [v for v in rep.violations if v.severity == "error"] == []
    assert rep.drc_passed is True


def test_structural_errors_block_confirm_verified_and_cli_flows(tmp_path: Path) -> None:
    """Missing power unit and multi-unit pin conflict cannot be bypassed by --confirm-verified or direct export; control passes."""
    from typer.testing import CliRunner

    from perfpilot.cli import app
    from perfpilot.export import (
        ExportBlockedError,
        build_soldering_guide,
        export_3d_viewer_file,
        export_manufacturing_package,
    )
    from perfpilot.models.common import GridPoint
    from perfpilot.models.layout import LayoutCandidate, PlacementItem, RoutingSolution
    from perfpilot.drc.evaluator import evaluate_candidate
    from perfpilot.solver.router import route_board
    from perfpilot.storage import load_project, save_project
    from perfpilot import geometry_kernel as gk

    runner = CliRunner()

    no_pwr_net = """(export (version "E")
      (components
        (comp (ref U1) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref U2) (value 74HC00) (footprint Package_DIP:DIP-14_W7.62mm))
        (comp (ref R1) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name SIG_A) (node (ref U1) (pin 3)) (node (ref U2) (pin 1)) (node (ref R1) (pin 1)))
        (net (code 2) (name SIG_B) (node (ref U1) (pin 1)) (node (ref U1) (pin 2)) (node (ref U2) (pin 2)) (node (ref U2) (pin 3)) (node (ref R1) (pin 2)))))"""

    pin_conflict_net = """(export (version "E")
      (components
        (comp (ref U1A) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref U1B) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref R1) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name NET_A) (node (ref U1A) (pin 1)) (node (ref R1) (pin 1)))
        (net (code 2) (name NET_B) (node (ref U1B) (pin 1)) (node (ref R1) (pin 2)))))"""

    control_net = """(export (version "E")
      (components
        (comp (ref U1A) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref U1B) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref U1C) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref R1) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207))
        (comp (ref R2) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name VCC_5V) (node (ref U1C) (pin 8)) (node (ref R1) (pin 1)))
        (net (code 2) (name GND) (node (ref U1C) (pin 4)) (node (ref R2) (pin 2)))
        (net (code 3) (name SIG_IN) (node (ref U1A) (pin 3)) (node (ref R1) (pin 2)))
        (net (code 4) (name STAGE1_OUT) (node (ref U1A) (pin 1)) (node (ref U1A) (pin 2)) (node (ref U1B) (pin 5)))
        (net (code 5) (name STAGE2_OUT) (node (ref U1B) (pin 7)) (node (ref U1B) (pin 6)) (node (ref R2) (pin 1)))))"""

    for label, net_text in (("missing_pwr", no_pwr_net), ("pin_conflict", pin_conflict_net)):
        case_dir = tmp_path / label
        case_dir.mkdir()
        net_path = case_dir / f"{label}.net"
        net_path.write_text(net_text, encoding="utf-8")

        # Path A: import --confirm-verified -> solve
        proj_a = case_dir / "a.perfproj.json"
        r_imp_a = runner.invoke(
            app, ["import", str(net_path), "--out", str(proj_a), "--format", "kicad", "--confirm-verified"]
        )
        assert r_imp_a.exit_code == 0
        assert "结构性硬错误" in r_imp_a.output
        reloaded_a = load_project(proj_a)
        assert reloaded_a.netlist.verification_checklist.all_uncertains_resolved is False
        assert any(u.blocking_kind == "structural_error" and not u.resolved for u in reloaded_a.netlist.uncertain_items)
        r_solve_a = runner.invoke(app, ["solve", str(proj_a), "--timeout", "4"])
        assert r_solve_a.exit_code == 2

        # Path B: import -> solve --confirm-verified
        proj_b = case_dir / "b.perfproj.json"
        assert runner.invoke(app, ["import", str(net_path), "--out", str(proj_b), "--format", "kicad"]).exit_code == 0
        r_solve_b = runner.invoke(app, ["solve", str(proj_b), "--timeout", "4", "--confirm-verified"])
        assert r_solve_b.exit_code == 2

        # Path C: attach candidate, save/reload, and try direct export -> 0 files written
        reloaded_b = load_project(proj_b)
        pls = []
        x_cursor = 2
        for comp in reloaded_b.netlist.components:
            fp = reloaded_b.footprints[comp.footprint_id]
            var = fp.mounting_variants[0]
            part = reloaded_b.parts[comp.part_def_id]
            lpins = [p.logical_pin for p in part.pins if p.logical_pin not in comp.nc_pins]
            pgm, body, court = gk.compute_placement_geometry(
                var, GridPoint(x=x_cursor, y=3), 0, reloaded_b.board, logical_pins=lpins
            )
            pls.append(
                PlacementItem(
                    refdes=comp.refdes,
                    variant_id=var.variant_id,
                    origin=GridPoint(x=x_cursor, y=3),
                    rotation=0,
                    pin_grid_map=pgm,
                    occupied_body_rects_mm=body,
                    occupied_courtyard_mm=court,
                )
            )
            x_cursor += 6
        rt = route_board(reloaded_b, pls, strategy_profile="easy_solder")
        ev = evaluate_candidate(reloaded_b, pls, rt)
        assert ev.software_solderable is False
        assert any(v.code == "netlist_structural_error" for v in ev.violations)
        cand = LayoutCandidate(
            candidate_id="cand_bad",
            strategy_profile="easy_solder",
            solve_status="failed",
            placements=pls,
            routing=rt,
            evaluation=ev,
            candidate_content_hash="0" * 64,
        )
        proj_c_path = case_dir / "c.perfproj.json"
        save_project(
            reloaded_b.model_copy(update={"candidates": [cand], "active_candidate_id": cand.candidate_id}),
            proj_c_path,
        )
        reloaded_c = load_project(proj_c_path)
        exp_ws = case_dir / "exp_ws"
        exp_ws.mkdir()
        with pytest.raises(ExportBlockedError):
            build_soldering_guide(reloaded_c)
        with pytest.raises(ExportBlockedError):
            export_manufacturing_package(reloaded_c, workspace_root=exp_ws)
        with pytest.raises(ExportBlockedError):
            export_3d_viewer_file(reloaded_c, workspace_root=exp_ws)
        r_exp = runner.invoke(app, ["export", str(proj_c_path), "--workspace-root", str(exp_ws)])
        assert r_exp.exit_code == 2
        assert [p for p in exp_ws.rglob("*") if p.is_file()] == []

    # Positive control: complete power + non-conflicting multi-unit LM358 exports 5 files cleanly
    ctrl_dir = tmp_path / "control"
    ctrl_dir.mkdir()
    ctrl_net_path = ctrl_dir / "control.net"
    ctrl_net_path.write_text(control_net, encoding="utf-8")
    ctrl_proj = ctrl_dir / "control.perfproj.json"
    assert (
        runner.invoke(
            app, ["import", str(ctrl_net_path), "--out", str(ctrl_proj), "--format", "kicad", "--confirm-verified"]
        ).exit_code
        == 0
    )
    assert runner.invoke(app, ["solve", str(ctrl_proj), "--timeout", "6"]).exit_code == 0
    assert runner.invoke(app, ["export", str(ctrl_proj), "--workspace-root", str(ctrl_dir)]).exit_code == 0
    exported_files = sorted(p.name for p in (ctrl_dir / "exports").rglob("*") if p.is_file())
    assert exported_files == [
        "back_mirror_1to1.svg",
        "board_3d.html",
        "front_top_1to1.svg",
        "soldering_guide.json",
        "soldering_guide.md",
    ]


def test_switch_2pin_4pin_and_ambiguous_pinout_mapping(tmp_path: Path) -> None:
    """2-pin SW_Push maps to opposite poles and solves; 4-pin short triggers DRC short_circuit; ambiguous emits uncertain."""
    from perfpilot.drc.evaluator import evaluate_candidate
    from perfpilot.export import ExportBlockedError, export_manufacturing_package
    from perfpilot.solver.engine import solve_project

    # 1. Explicit 2-terminal SW_Push with pins 1 & 2 on different nets -> remaps 2->3, nc_pins=['2','4'], solves cleanly
    sw_2pin = """(export (version "E")
     (components
       (comp (ref BTN1) (value SW_Push) (libsource (lib Switch) (part SW_Push)))
       (comp (ref R1) (value 1k)))
     (nets
       (net (code 1) (name SIG) (node (ref BTN1) (pin 1)) (node (ref R1) (pin 1)))
       (net (code 2) (name GND) (node (ref BTN1) (pin 2)) (node (ref R1) (pin 2)))))"""
    res_2 = import_kicad_netlist(sw_2pin)
    btn1 = next(c for c in res_2.netlist.components if c.refdes == "BTN1")
    assert btn1.part_def_id == "switch_tact"
    assert btn1.pin_aliases.get("3") == "kicad_pin_2"
    assert set(btn1.nc_pins) == {"2", "4"}
    assert res_2.netlist.uncertain_items == []
    res_2.netlist = apply_confirm_verified(res_2.netlist)
    proj_2 = build_project_document(res_2, get_board_preset("perf_5x7cm"), "2-Pin Switch")
    cand_2 = solve_project(proj_2, strategy_profile="easy_solder", timeout_sec=6.0)
    assert cand_2.evaluation.software_solderable is True
    assert not any(v.severity == "error" for v in cand_2.evaluation.violations)

    # 2. Explicit 4-pin tactile switch with pins 1 & 2 on different nets -> NOT remapped, DRC short_circuit blocks export
    sw_4pin = """(export (version "E")
     (components
       (comp (ref SW1) (value SW_Push_Dual) (footprint Button_Switch_THT:SW_PUSH_6mm) (libsource (lib Switch) (part SW_Push_Dual)))
       (comp (ref R1) (value 1k)))
     (nets
       (net (code 1) (name SIG) (node (ref SW1) (pin 1)) (node (ref R1) (pin 1)))
       (net (code 2) (name GND) (node (ref SW1) (pin 2)) (node (ref R1) (pin 2)))))"""
    res_4 = import_kicad_netlist(sw_4pin)
    sw1 = next(c for c in res_4.netlist.components if c.refdes == "SW1")
    assert sw1.pin_aliases == {}
    res_4.netlist = apply_confirm_verified(res_4.netlist)
    proj_4 = build_project_document(res_4, get_board_preset("perf_5x7cm"), "4-Pin Short Switch")
    cand_4 = solve_project(proj_4, strategy_profile="easy_solder", timeout_sec=6.0)
    rep_4 = evaluate_candidate(proj_4, cand_4.placements, cand_4.routing)
    assert rep_4.software_solderable is False
    assert any(v.code == "short_circuit" for v in rep_4.violations)
    proj_4_attached = proj_4.model_copy(
        update={"candidates": [cand_4], "active_candidate_id": cand_4.candidate_id}
    )
    with pytest.raises(ExportBlockedError):
        export_manufacturing_package(proj_4_attached, workspace_root=tmp_path / "sw4_exp")
    assert not (tmp_path / "sw4_exp").exists() or [
        p for p in (tmp_path / "sw4_exp").rglob("*") if p.is_file()
    ] == []

    # 3. Ambiguous switch (no explicit 2-pin/4-pin libsource/footprint) -> emits confirmable unc_switch_pinout_SW1
    sw_ambig = """(export (version "E")
     (components
       (comp (ref SW1) (value KEY))
       (comp (ref R1) (value 1k)))
     (nets
       (net (code 1) (name SIG) (node (ref SW1) (pin 1)) (node (ref R1) (pin 1)))
       (net (code 2) (name GND) (node (ref SW1) (pin 2)) (node (ref R1) (pin 2)))))"""
    res_ambig = import_kicad_netlist(sw_ambig)
    ambig_items = [u for u in res_ambig.netlist.uncertain_items if u.item_id == "unc_switch_pinout_SW1"]
    assert len(ambig_items) == 1
    assert ambig_items[0].blocking_kind == "confirmable"
    assert ambig_items[0].resolved is False


def test_single_pin_floating_power_net_requires_explicit_external_supply(tmp_path: Path) -> None:
    """Single-pin floating VCC/GND blocks default --confirm-verified; explicit --external-supply-net passes and exports."""
    from typer.testing import CliRunner

    from perfpilot.cli import app

    runner = CliRunner()
    floating_net = """(export (version "E")
     (components (comp (ref U1) (value LM358)) (comp (ref R1) (value 1k)))
     (nets (net (code 1) (name SIG) (node (ref U1) (pin 1)) (node (ref U1) (pin 2)) (node (ref R1) (pin 1)))
           (net (code 2) (name IN) (node (ref U1) (pin 3)) (node (ref R1) (pin 2)))
           (net (code 3) (name VCC) (node (ref U1) (pin 8)))
           (net (code 4) (name GND) (node (ref U1) (pin 4)))))"""

    # Direct API: generic apply_confirm_verified leaves floating supply unconfirmed and gate blocks
    res = import_kicad_netlist(floating_net)
    assert {"unc_floating_supply_U1_VCC", "unc_floating_supply_U1_GND"} <= {
        u.item_id for u in res.netlist.uncertain_items
    }
    confirmed_generic = apply_confirm_verified(res.netlist)
    assert confirmed_generic.verification_checklist.all_uncertains_resolved is False
    assert check_verification_gate(confirmed_generic, res.parts, confirm_verified=True).passed is False

    # Explicit external_supply_nets confirms and passes gate
    confirmed_explicit = apply_confirm_verified(
        res.netlist, external_supply_nets={"VCC", "GND"}
    )
    assert confirmed_explicit.verification_checklist.all_uncertains_resolved is True
    assert check_verification_gate(confirmed_explicit, res.parts, confirm_verified=False).passed is True

    # CLI path: default --confirm-verified blocked; with --external-supply-net solves & exports 5 files
    net_path = tmp_path / "floating.net"
    net_path.write_text(floating_net, encoding="utf-8")
    p_blocked = tmp_path / "blocked.perfproj.json"
    r_imp = runner.invoke(
        app, ["import", str(net_path), "--out", str(p_blocked), "--format", "kicad", "--confirm-verified"]
    )
    assert r_imp.exit_code == 0
    assert "单脚悬空电源/地网" in r_imp.output
    assert runner.invoke(app, ["solve", str(p_blocked), "--timeout", "4", "--confirm-verified"]).exit_code == 2

    p_ok = tmp_path / "ok.perfproj.json"
    r_imp_ok = runner.invoke(
        app,
        [
            "import",
            str(net_path),
            "--out",
            str(p_ok),
            "--format",
            "kicad",
            "--external-supply-net",
            "VCC",
            "--external-supply-net",
            "GND",
            "--confirm-verified",
        ],
    )
    assert r_imp_ok.exit_code == 0
    assert runner.invoke(app, ["solve", str(p_ok), "--timeout", "6"]).exit_code == 0
    assert runner.invoke(app, ["export", str(p_ok), "--workspace-root", str(tmp_path)]).exit_code == 0
    exported = sorted(p.name for p in (tmp_path / "exports").rglob("*") if p.is_file())
    assert len(exported) == 5


def test_independent_category_model_footprint_crosscheck() -> None:
    """Resistor 7400, SMD D_SMA diode, and value-vs-symbol conflicts are independently resolved and cross-checked."""
    # 1. Resistor with value 7400 stays res_generic/axial_0.25w; 74xx:7400 resolves to ic_74hc00/dip_14_socket
    assert _infer_part_and_footprint(
        "R1", "7400", "Resistor_THT:R_Axial_DIN0207", kicad_lib="Device", kicad_part="R"
    ) == ("res_generic", "axial_0.25w", None)
    assert _infer_part_and_footprint(
        "U1", "7400", "Package_DIP:DIP-14_W7.62mm", kicad_lib="74xx", kicad_part="7400"
    ) == ("ic_74hc00", "dip_14_socket", None)

    # 2. SS14 + Diode_SMD:D_SMA stays diode_1n5819 (never conn_sma); Connector:Conn_Coaxial/SMA resolves to conn_sma
    diodes_net = """(export (version "E")
     (components
       (comp (ref D1) (value SS14) (footprint Diode_SMD:D_SMA) (libsource (lib Device) (part D_Schottky)))
       (comp (ref D2) (value 1N4001) (footprint Diode_THT:D_DO-41_SOD81_P10.16mm_Horizontal))
       (comp (ref D3) (value 1N4148) (footprint Diode_THT:D_DO-35_SOD27_P7.62mm_Horizontal)))
     (nets
       (net (code 1) (name VCC) (node (ref D1) (pin 1) (pinfunction K)) (node (ref D2) (pin 1) (pinfunction K)) (node (ref D3) (pin 1) (pinfunction K)))
       (net (code 2) (name GND) (node (ref D1) (pin 2) (pinfunction A)) (node (ref D2) (pin 2) (pinfunction A)) (node (ref D3) (pin 2) (pinfunction A)))))"""
    res_d = import_kicad_netlist(diodes_net)
    by_ref = {c.refdes: c for c in res_d.netlist.components}
    assert (by_ref["D1"].part_def_id, by_ref["D1"].footprint_id, by_ref["D1"].part_number) == (
        "diode_1n5819",
        "axial_diode_do41",
        "SS14",
    )
    assert (by_ref["D2"].part_def_id, by_ref["D2"].footprint_id, by_ref["D2"].part_number) == (
        "diode_1n4007",
        "axial_diode_do41",
        "1N4001",
    )
    assert (by_ref["D3"].part_def_id, by_ref["D3"].footprint_id) == ("diode_1n4148", "axial_diode_do35")
    d_unc_ids = {u.item_id for u in res_d.netlist.uncertain_items}
    assert {"unc_smd_fp_D1", "unc_part_alias_D1", "unc_part_alias_D2"} <= d_unc_ids
    assert "unc_smd_fp_D2" not in d_unc_ids
    assert "unc_part_alias_D3" not in d_unc_ids

    assert _infer_part_and_footprint(
        "J1", "SMA", "Connector_Coaxial:SMA_Amphenol_132134_Vertical", kicad_lib="Connector", kicad_part="Conn_Coaxial"
    ) == ("conn_sma", "sma_edge_th", None)

    # 3. value=NE555 + libsource=LM358 triggers structural unc_model_conflict_U1; OpAmp_Stage1 + LM358 stays clean
    conflict_net = """(export (version "E")
     (components
       (comp (ref U1) (value NE555) (libsource (lib Amplifier_Operational) (part LM358)))
       (comp (ref R1) (value 1k)))
     (nets
       (net (code 1) (name VCC) (node (ref U1) (pin 8)) (node (ref R1) (pin 1)))
       (net (code 2) (name GND) (node (ref U1) (pin 4)) (node (ref R1) (pin 2)))))"""
    res_c = import_kicad_netlist(conflict_net)
    conflict_items = [u for u in res_c.netlist.uncertain_items if u.item_id == "unc_model_conflict_U1"]
    assert len(conflict_items) == 1
    assert conflict_items[0].blocking_kind == "structural_error"
    assert check_verification_gate(res_c.netlist, res_c.parts, confirm_verified=True).passed is False

    alias_ok_net = """(export (version "E")
     (components
       (comp (ref U1) (value OpAmp_Stage1) (libsource (lib Amplifier_Operational) (part LM358)))
       (comp (ref R1) (value 1k)))
     (nets
       (net (code 1) (name VCC) (node (ref U1) (pin 8)) (node (ref R1) (pin 1)))
       (net (code 2) (name GND) (node (ref U1) (pin 4)) (node (ref R1) (pin 2)))))"""
    res_alias = import_kicad_netlist(alias_ok_net)
    assert res_alias.netlist.uncertain_items == []


def test_mixed_model_multi_unit_conflict_and_independent_refdes_control() -> None:
    """Mixed U1A(LM358)/U1B(NE555)/U1C(LM358) refuses partial merge; explicit independent_refdes allows valid separate ICs."""
    mixed_net = """(export (version "E")
      (components
        (comp (ref U1A) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref U1B) (value NE555) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref U1C) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref R1) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207))
        (comp (ref R2) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name VCC_5V) (node (ref U1C) (pin 8)) (node (ref R1) (pin 1)))
        (net (code 2) (name GND) (node (ref U1C) (pin 4)) (node (ref R2) (pin 2)))
        (net (code 3) (name SIG_IN) (node (ref U1A) (pin 3)) (node (ref R1) (pin 2)))
        (net (code 4) (name STAGE1_OUT) (node (ref U1A) (pin 1)) (node (ref U1A) (pin 2)) (node (ref U1B) (pin 5)))
        (net (code 5) (name STAGE2_OUT) (node (ref U1B) (pin 7)) (node (ref U1B) (pin 6)) (node (ref R2) (pin 1)))))"""
    res_mix = import_kicad_netlist(mixed_net)
    mix_refs = {c.refdes for c in res_mix.netlist.components}
    assert {"U1A", "U1B", "U1C"} <= mix_refs
    assert "U1" not in mix_refs
    assert any(
        u.item_id == "unc_multi_unit_conflict_U1" and u.blocking_kind == "structural_error"
        for u in res_mix.netlist.uncertain_items
    )
    assert check_verification_gate(res_mix.netlist, res_mix.parts, confirm_verified=True).passed is False

    # Control: two explicitly independent ICs U1A (LM358) and U1B (NE555) each with full power pass cleanly
    indep_net = """(export (version "E")
      (components
        (comp (ref U1A) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref U1B) (value NE555) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref R1) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name VCC_5V) (node (ref U1A) (pin 8)) (node (ref U1B) (pin 8)) (node (ref R1) (pin 1)))
        (net (code 2) (name GND) (node (ref U1A) (pin 4)) (node (ref U1B) (pin 1)) (node (ref R1) (pin 2)))
        (net (code 3) (name SIG) (node (ref U1A) (pin 1)) (node (ref U1A) (pin 2)) (node (ref U1B) (pin 2)))
        (net (code 4) (name OUT) (node (ref U1A) (pin 3)) (node (ref U1B) (pin 3)))))"""
    res_ind = import_kicad_netlist(indep_net, independent_refdes={"U1A", "U1B"})
    ind_by_ref = {c.refdes: c for c in res_ind.netlist.components}
    assert ind_by_ref["U1A"].independent_refdes is True
    assert ind_by_ref["U1B"].independent_refdes is True
    assert res_ind.netlist.uncertain_items == []
    confirmed_ind = apply_confirm_verified(res_ind.netlist)
    assert check_verification_gate(confirmed_ind, res_ind.parts).passed is True


