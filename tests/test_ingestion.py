"""Automated tests for perfpilot.ingestion (JSON, CSV, KiCad .net, and verification gate)."""

from __future__ import annotations

import pytest

from perfpilot.ingestion import (
    apply_confirm_verified,
    build_project_document,
    check_verification_gate,
    import_csv_netlist,
    import_json_netlist,
    import_kicad_netlist,
)
from perfpilot.library import get_board_preset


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
