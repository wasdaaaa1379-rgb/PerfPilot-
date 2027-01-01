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
    for val in ("OPA2140", "TL082", "LM358", "OPA2134"):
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
    # 1. LM358 + SOIC-8: preserves source_footprint/part_number, emits unresolved uncertains & warnings, blocks gate
    smd_source = """(export
      (components
        (comp (ref U1) (value LM358) (footprint Package_SO:SOIC-8_3.9x4.9mm_P1.27mm))
        (comp (ref R1) (value 1k) (footprint Resistor_THT:R_Axial)))
      (nets
        (net (code 1) (name SIG) (node (ref U1) (pin 1)) (node (ref R1) (pin 1)))
        (net (code 2) (name GND) (node (ref U1) (pin 4)) (node (ref R1) (pin 2)))))"""
    res_smd = import_kicad_netlist(smd_source)
    u1 = next(c for c in res_smd.netlist.components if c.refdes == "U1")
    assert u1.value == "LM358"
    assert u1.part_number == "LM358"
    assert u1.source_footprint == "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"
    assert u1.part_def_id == "ic_opa2140"
    assert u1.footprint_id == "dip_8_socket"

    u1_uncertains = [u for u in res_smd.netlist.uncertain_items if u.target_ref == "U1"]
    assert len(u1_uncertains) >= 2
    assert all(u.resolved is False for u in u1_uncertains)
    assert any("SOIC-8" in u.message and "dip_8_socket" in u.message for u in u1_uncertains)
    assert any("LM358" in u.message and "ic_opa2140" in u.message for u in u1_uncertains)
    assert len(res_smd.warnings) >= 2
    assert any("SOIC-8" in w and "dip_8_socket" in w for w in res_smd.warnings)
    assert any("LM358" in w and "ic_opa2140" in w for w in res_smd.warnings)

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
    assert "J_GND2" in refs and refs["J_GND2"].footprint_id == "header_1x2"
    assert "J_BUS" in refs and refs["J_BUS"].header_interface_mode == "mated_plug"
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


