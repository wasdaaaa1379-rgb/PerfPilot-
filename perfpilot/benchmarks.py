"""Section 6.1: NUEDC benchmark circuits as ProjectDocument fixtures.

Solvable benchmarks: T1, T2, T2_NE555, T3, T4.
Adversarial negative benchmarks: T5 (locked_conflict), T6 (board_overflow / no-2.5D under-socket guard).
"""

from __future__ import annotations

from typing import Literal

from perfpilot.ingestion import apply_confirm_verified
from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
from perfpilot.models.common import SCHEMA_VERSION, GridPoint
from perfpilot.models.constraints import (
    CraftPreferences,
    DesignConstraints,
    EdgePreference,
    FunctionalGroup,
    GroundingRule,
    IsolationRule,
    LockedPlacement,
    ProximityRule,
    TestPointReq,
)
from perfpilot.models.netlist import (
    CanonicalNetlist,
    ComponentInstance,
    ElectricalSpec,
    NetDef,
    NetNode,
    NetTieDef,
)
from perfpilot.models.project import ProjectDocument

_NOW = "2026-12-13T17:45:00+08:00"


def _make_net(
    net_id: str,
    net_class: str,
    pairs: list[tuple[str, str]],
    electrical_spec: ElectricalSpec | None = None,
) -> NetDef:
    nodes = [NetNode(refdes=r, logical_pin=p) for r, p in pairs]
    status = "single_pin_floating" if len(nodes) == 1 else "normal"
    return NetDef(
        net_id=net_id,
        name=net_id,
        net_class=net_class,  # type: ignore[arg-type]
        nodes=nodes,
        net_status=status,  # type: ignore[arg-type]
        electrical_spec=electrical_spec,
        verified_by_user=True,
    )


def build_t1_divider_led() -> ProjectDocument:
    """T1: Resistor divider + LED indicator (5 components, 5 nets)."""
    board = get_board_preset("perf_5x7cm")
    netlist = apply_confirm_verified(
        CanonicalNetlist(
            source_type="manual",
            components=[
                ComponentInstance(
                    refdes="J1",
                    part_def_id="conn_header_3p",
                    footprint_id="header_1x3",
                    value="PWR_TP",
                    role_hint="connector",
                    header_interface_mode="mated_plug",
                ),
                ComponentInstance(
                    refdes="R1",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="10kΩ",
                    preferred_variant_id="axial_flat_3",
                ),
                ComponentInstance(
                    refdes="R2",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="10kΩ",
                    preferred_variant_id="axial_flat_3",
                ),
                ComponentInstance(
                    refdes="R3",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="1kΩ",
                    preferred_variant_id="axial_flat_3",
                ),
                ComponentInstance(
                    refdes="D1",
                    part_def_id="led_generic",
                    footprint_id="led_5mm",
                    value="RED_LED",
                ),
            ],
            nets=[
                _make_net("VCC_5V", "power", [("J1", "1"), ("R1", "1"), ("R3", "1")]),
                _make_net("GND", "ground", [("J1", "2"), ("R2", "2"), ("D1", "2")]),
                _make_net("V_DIV", "analog_sensitive", [("R1", "2"), ("R2", "1")]),
                _make_net("LED_A", "signal", [("R3", "2"), ("D1", "1")]),
                _make_net("TP_VOUT", "signal", [("J1", "3")]),
            ],
        )
    )
    parts, fps = resolve_libraries_for_netlist(netlist)
    constraints = DesignConstraints(
        edge_preferences=[EdgePreference(refdes="J1", preferred_edge="left", face_outward=True)],
        test_points=[TestPointReq(net_id="V_DIV", label="TP_DIV", require_adjacent_gnd=True)],
    )
    return ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="bench-t1",
        name="T1 Resistor Divider + LED",
        created_at=_NOW,
        updated_at=_NOW,
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
        constraints=constraints,
    )


def build_t2_ne5532_filter() -> ProjectDocument:
    """T2: NE5532 2-stage active filter (16 components, 14 nets)."""
    board = get_board_preset("perf_5x7cm")
    comps = [
        ComponentInstance(
            refdes="U1",
            part_def_id="ic_ne5532",
            footprint_id="dip_8_socket",
            value="NE5532",
            part_number="NE5532P",
            role_hint="opamp",
        ),
        ComponentInstance(
            refdes="J1",
            part_def_id="conn_header_3p",
            footprint_id="header_1x3",
            value="PWR_±5V",
            role_hint="connector",
            header_interface_mode="mated_plug",
        ),
        ComponentInstance(
            refdes="J2",
            part_def_id="conn_header_3p",
            footprint_id="header_1x3",
            value="SIG_IN",
            role_hint="connector",
            header_interface_mode="mated_plug",
        ),
        ComponentInstance(
            refdes="J3",
            part_def_id="conn_header_3p",
            footprint_id="header_1x3",
            value="SIG_OUT",
            role_hint="connector",
            header_interface_mode="mated_plug",
        ),
        *[
            ComponentInstance(
                refdes=f"R{i}",
                part_def_id="res_generic",
                footprint_id="axial_0.25w",
                value="10kΩ",
            )
            for i in range(1, 7)
        ],
        *[
            ComponentInstance(
                refdes=f"C{i}",
                part_def_id="cap_ceramic",
                footprint_id="radial_cap_ceramic",
                value="10nF",
            )
            for i in range(1, 5)
        ],
        ComponentInstance(
            refdes="C5",
            part_def_id="cap_ceramic",
            footprint_id="radial_cap_ceramic",
            value="100nF",
            role_hint="decoupling_cap",
        ),
        ComponentInstance(
            refdes="C6",
            part_def_id="cap_ceramic",
            footprint_id="radial_cap_ceramic",
            value="100nF",
            role_hint="decoupling_cap",
        ),
    ]
    nets = [
        _make_net("VCC_POS", "power", [("J1", "1"), ("U1", "8"), ("C5", "1")]),
        _make_net("GND", "ground", [("J1", "2"), ("J2", "2"), ("J3", "2"), ("C2", "2"), ("C4", "2"), ("C5", "2"), ("C6", "2")]),
        _make_net("VEE_NEG", "power", [("J1", "3"), ("U1", "4"), ("C6", "1")]),
        _make_net("SIG_IN", "analog_sensitive", [("J2", "1"), ("R1", "1")]),
        _make_net("STAGE1_MID", "analog_sensitive", [("R1", "2"), ("R2", "1"), ("C1", "1")]),
        _make_net("STAGE1_P", "analog_sensitive", [("R2", "2"), ("C2", "1"), ("U1", "3")]),
        _make_net("STAGE1_N", "analog_sensitive", [("U1", "2"), ("R3", "1")]),
        _make_net("STAGE1_OUT", "analog_sensitive", [("U1", "1"), ("R3", "2"), ("C1", "2"), ("R4", "1")]),
        _make_net("STAGE2_MID", "analog_sensitive", [("R4", "2"), ("R5", "1"), ("C3", "1")]),
        _make_net("STAGE2_P", "analog_sensitive", [("R5", "2"), ("C4", "1"), ("U1", "5")]),
        _make_net("STAGE2_N", "analog_sensitive", [("U1", "6"), ("R6", "1")]),
        _make_net("SIG_OUT", "analog_sensitive", [("U1", "7"), ("R6", "2"), ("C3", "2"), ("J3", "1")]),
        _make_net("TP_ST1", "signal", [("J2", "3")]),
        _make_net("TP_OUT", "signal", [("J3", "3")]),
    ]
    netlist = apply_confirm_verified(
        CanonicalNetlist(source_type="manual", components=comps, nets=nets)
    )
    parts, fps = resolve_libraries_for_netlist(netlist)
    constraints = DesignConstraints(
        proximity_rules=[
            ProximityRule(source_refdes="C5", target_refdes="U1", target_pins=["8"], max_manhattan_dist=3),
            ProximityRule(source_refdes="C6", target_refdes="U1", target_pins=["4"], max_manhattan_dist=3),
        ],
        edge_preferences=[
            EdgePreference(refdes="J1", preferred_edge="top"),
            EdgePreference(refdes="J2", preferred_edge="left"),
            EdgePreference(refdes="J3", preferred_edge="right"),
        ],
    )
    return ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="bench-t2",
        name="T2 NE5532 2-Stage Active Filter",
        created_at=_NOW,
        updated_at=_NOW,
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
        constraints=constraints,
    )


def build_t2_ne555_counterpart() -> ProjectDocument:
    """T2 counterpart using NE555 on the exact same dip_8_socket footprint (verifies no illegal swap)."""
    board = get_board_preset("perf_5x7cm")
    netlist = apply_confirm_verified(
        CanonicalNetlist(
            source_type="manual",
            components=[
                ComponentInstance(
                    refdes="U1",
                    part_def_id="ic_ne555",
                    footprint_id="dip_8_socket",
                    value="NE555",
                    part_number="NE555P",
                    role_hint="generic",
                ),
                ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="10kΩ"),
                ComponentInstance(refdes="R2", part_def_id="res_generic", footprint_id="axial_0.25w", value="10kΩ"),
                ComponentInstance(refdes="C1", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF"),
            ],
            nets=[
                _make_net("VCC_5V", "power", [("U1", "8"), ("U1", "4"), ("R1", "1")]),
                _make_net("GND", "ground", [("U1", "1"), ("C1", "2")]),
                _make_net("DISCH", "signal", [("U1", "7"), ("R1", "2"), ("R2", "1")]),
                _make_net("TIMING", "analog_sensitive", [("U1", "6"), ("U1", "2"), ("R2", "2"), ("C1", "1")]),
                _make_net("PWM_OUT", "high_freq", [("U1", "3")]),
                _make_net("CTRL_PIN", "signal", [("U1", "5")]),
            ],
        )
    )
    parts, fps = resolve_libraries_for_netlist(netlist)
    return ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="bench-t2-ne555",
        name="T2 Counterpart NE555",
        created_at=_NOW,
        updated_at=_NOW,
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
    )


def build_t3_stm32_oled_system() -> ProjectDocument:
    """T3: STM32 BluePill (socketed) + OLED + 4-pin tact keys + power (20 components, 15 real nets, 0 padding)."""
    board = get_board_preset("perf_7x9cm")
    unused_stm32_pins = [
        "1", "3", "4", "5", "6", "7", "8", "9", "12", "13",
        "14", "15", "16", "21", "22", "23", "24", "29", "32", "33", "36", "37",
    ]
    comps = [
        ComponentInstance(
            refdes="MOD1",
            part_def_id="mod_stm32_bluepill",
            footprint_id="mod_stm32_bluepill",
            value="STM32F103C8T6",
            role_hint="mcu",
            nc_pins=unused_stm32_pins,
        ),
        ComponentInstance(
            refdes="MOD2",
            part_def_id="mod_oled_i2c",
            footprint_id="mod_oled_096_4p",
            value="OLED_096_I2C",
            role_hint="module",
        ),
        ComponentInstance(
            refdes="U1",
            part_def_id="reg_ams1117",
            footprint_id="mod_buck_ams1117",
            value="AMS1117-3.3",
            role_hint="power_reg",
        ),
        ComponentInstance(refdes="J1", part_def_id="conn_terminal_2p", footprint_id="terminal_2p_5mm", value="DC_5V", role_hint="connector"),
        ComponentInstance(refdes="J2", part_def_id="conn_header_4p", footprint_id="header_1x4", value="SWD", role_hint="connector", header_interface_mode="mated_plug"),
        ComponentInstance(refdes="J3", part_def_id="conn_header_4p", footprint_id="header_1x4", value="UART1", role_hint="connector", header_interface_mode="mated_plug"),
        ComponentInstance(refdes="SW1", part_def_id="switch_tact", footprint_id="tact_switch_6x6", value="KEY1", nc_pins=["2", "3"]),
        ComponentInstance(refdes="SW2", part_def_id="switch_tact", footprint_id="tact_switch_6x6", value="KEY2", nc_pins=["2", "3"]),
        ComponentInstance(refdes="D1", part_def_id="led_generic", footprint_id="led_5mm", value="PWR_LED"),
        ComponentInstance(refdes="D2", part_def_id="led_generic", footprint_id="led_5mm", value="USR_LED"),
        *[ComponentInstance(refdes=f"R{i}", part_def_id="res_generic", footprint_id="axial_0.25w", value="4.7kΩ") for i in range(1, 7)],
        *[ComponentInstance(refdes=f"C{i}", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap") for i in range(1, 5)],
    ]

    nets = [
        _make_net("VIN_5V", "power", [("J1", "1"), ("U1", "1"), ("MOD1", "38"), ("C1", "1")]),
        _make_net("VCC_3V3", "power", [("U1", "3"), ("MOD1", "20"), ("MOD1", "40"), ("MOD2", "2"), ("J2", "1"), ("J3", "1"), ("R1", "1"), ("R2", "1"), ("R3", "1"), ("R4", "1"), ("R5", "1"), ("C2", "1"), ("C3", "1")]),
        _make_net("GND", "ground", [("J1", "2"), ("U1", "2"), ("MOD1", "18"), ("MOD1", "19"), ("MOD1", "39"), ("MOD2", "1"), ("J2", "4"), ("J3", "4"), ("SW1", "4"), ("SW2", "4"), ("D1", "2"), ("D2", "2"), ("C1", "2"), ("C2", "2"), ("C3", "2"), ("C4", "2")]),
        _make_net("NRST_RC", "signal", [("MOD1", "17"), ("C4", "1")]),
        _make_net("I2C_SCL", "high_freq", [("MOD1", "25"), ("MOD2", "3"), ("R1", "2")]),
        _make_net("I2C_SDA", "high_freq", [("MOD1", "26"), ("MOD2", "4"), ("R2", "2")]),
        _make_net("SWDIO", "high_freq", [("MOD1", "27"), ("J2", "2")]),
        _make_net("SWCLK", "high_freq", [("MOD1", "28"), ("J2", "3")]),
        _make_net("UART_TX", "digital", [("MOD1", "30"), ("J3", "2")]),
        _make_net("UART_RX", "digital", [("MOD1", "31"), ("J3", "3")]),
        _make_net("KEY1_SIG", "digital", [("MOD1", "10"), ("SW1", "1"), ("R3", "2")]),
        _make_net("KEY2_SIG", "digital", [("MOD1", "11"), ("SW2", "1"), ("R4", "2")]),
        _make_net("PWR_LED_A", "signal", [("R5", "2"), ("D1", "1")]),
        _make_net("USR_LED_DRV", "digital", [("MOD1", "2"), ("R6", "1")]),
        _make_net("USR_LED_A", "signal", [("R6", "2"), ("D2", "1")]),
    ]

    netlist = apply_confirm_verified(
        CanonicalNetlist(source_type="manual", components=comps, nets=nets)
    )
    parts, fps = resolve_libraries_for_netlist(netlist)
    constraints = DesignConstraints(
        edge_preferences=[
            EdgePreference(refdes="J1", preferred_edge="bottom"),
            EdgePreference(refdes="MOD1", preferred_edge="top"),
        ]
    )
    return ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="bench-t3",
        name="T3 STM32 + OLED System",
        created_at=_NOW,
        updated_at=_NOW,
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
        constraints=constraints,
    )


def build_t4_mixed_signal_board(
    net_tie_mode: Literal["zero_ohm_resistor", "single_pad_bridge"] = "zero_ohm_resistor",
) -> ProjectDocument:
    """T4: Mixed-signal conditioning board (35 components, 24 multi-pin nets, dual-mode NetTie)."""
    board = get_board_preset("perf_9x15cm")
    comps = [
        ComponentInstance(refdes="U1", part_def_id="ic_ne5532", footprint_id="dip_8_socket", value="NE5532", role_hint="opamp"),
        ComponentInstance(refdes="U2", part_def_id="ic_ne5532", footprint_id="dip_8_socket", value="NE5532", role_hint="opamp"),
        ComponentInstance(refdes="MOD1", part_def_id="mod_ads1115", footprint_id="mod_adc_ads1115", value="ADS1115", role_hint="module"),
        ComponentInstance(refdes="J_SMA", part_def_id="conn_sma", footprint_id="sma_edge_th", value="SMA_IN", role_hint="connector"),
        ComponentInstance(refdes="J_PWR", part_def_id="conn_header_4p", footprint_id="header_1x4", value="PWR_ANA_DIG", role_hint="connector", header_interface_mode="mated_plug"),
        ComponentInstance(refdes="J_I2C", part_def_id="conn_header_6p", footprint_id="header_1x6", value="I2C_HOST", role_hint="connector", nc_pins=["6"], header_interface_mode="mated_plug"),
        ComponentInstance(refdes="RV1", part_def_id="trimmer_pot", footprint_id="trimmer_3296", value="10k_TRIM"),
        ComponentInstance(refdes="D1", part_def_id="diode_1n4148", footprint_id="axial_diode_do35", value="1N4148"),
        ComponentInstance(
            refdes="R0",
            part_def_id="res_zero_ohm_bridge" if net_tie_mode == "zero_ohm_resistor" else "res_generic",
            footprint_id="axial_0.25w",
            value="0Ω" if net_tie_mode == "zero_ohm_resistor" else "100Ω",
        ),
        *[ComponentInstance(refdes=f"R{i}", part_def_id="res_generic", footprint_id="axial_0.25w", value="10kΩ") for i in range(1, 15)],
        *[ComponentInstance(refdes=f"C{i}", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap") for i in range(1, 9)],
        *[
            ComponentInstance(
                refdes=f"J_TP{i}",
                part_def_id="conn_header_2p",
                footprint_id="header_1x2",
                value=f"TP_HDR_{i}",
                role_hint="connector",
                header_interface_mode="mated_plug",
            )
            for i in range(1, 5)
        ],
    ]  # 9 + 14 + 8 + 4 = 35 components

    ana_spec = ElectricalSpec(sensitivity="high", min_clearance_mm=0.5, attribute_source="user_defined")
    agnd_pairs = [
        ("J_PWR", "2"), ("J_SMA", "2"), ("J_SMA", "3"), ("J_SMA", "4"), ("J_SMA", "5"),
        ("RV1", "3"), ("C1", "2"), ("C2", "2"), ("C3", "2"), ("C4", "2"), ("C5", "2"), ("C6", "2"),
        ("D1", "1"), ("R3", "2"), ("J_TP1", "2"), ("J_TP2", "2"),
    ]
    dgnd_pairs = [
        ("J_PWR", "4"), ("J_I2C", "4"), ("MOD1", "2"), ("MOD1", "5"), ("C7", "2"), ("C8", "2"),
        ("J_TP3", "2"), ("J_TP4", "2"),
    ]

    if net_tie_mode == "zero_ohm_resistor":
        agnd_pairs.append(("R0", "1"))
        dgnd_pairs.append(("R0", "2"))
        net_ties = [
            NetTieDef(
                tie_id="tie_agnd_dgnd",
                connected_nets=["AGND", "DGND"],
                implementation="zero_ohm_resistor",
                bound_resistor_refdes="R0",
                confirmed_by_user=True,
            )
        ]
    else:
        net_ties = [
            NetTieDef(
                tie_id="tie_agnd_dgnd",
                connected_nets=["AGND", "DGND"],
                implementation="single_pad_bridge",
                anchor_pad=GridPoint(x=15, y=20),
                confirmed_by_user=True,
            )
        ]

    nets: list[NetDef] = [
        _make_net("AVCC_5V", "power", [("J_PWR", "1"), ("U1", "8"), ("U2", "8"), ("C1", "1"), ("C2", "1"), ("R14", "2")]),
        _make_net("AGND", "ground", agnd_pairs),
        _make_net("DVCC_3V3", "power", [("J_PWR", "3"), ("J_I2C", "1"), ("MOD1", "1"), ("C7", "1"), ("C8", "1"), ("R11", "2"), ("R12", "2"), ("R13", "2")]),
        _make_net("DGND", "ground", dgnd_pairs),
        _make_net("AVEE_N5V", "power", [("U1", "4"), ("U2", "4"), ("C3", "1"), ("C4", "1")]),
        _make_net("AIN_RAW", "analog_sensitive", [("J_SMA", "1"), ("R1", "1"), ("D1", "2")], ana_spec),
        _make_net("AIN_PROT", "analog_sensitive", [("R1", "2"), ("R2", "1"), ("C5", "1")], ana_spec),
        _make_net("U1A_P", "analog_sensitive", [("R2", "2"), ("U1", "3"), ("C6", "1")], ana_spec),
        _make_net("U1A_N", "analog_sensitive", [("U1", "2"), ("R3", "1"), ("R4", "1")], ana_spec),
        _make_net("U1A_OUT", "analog_sensitive", [("U1", "1"), ("R4", "2"), ("R5", "1"), ("J_TP1", "1")], ana_spec),
        _make_net("U1B_P", "analog_sensitive", [("R5", "2"), ("U1", "5"), ("RV1", "2")], ana_spec),
        _make_net("U1B_N", "analog_sensitive", [("U1", "6"), ("R6", "1")], ana_spec),
        _make_net("U1B_OUT", "analog_sensitive", [("U1", "7"), ("R6", "2"), ("R7", "1"), ("J_TP2", "1")], ana_spec),
        _make_net("U2A_P", "analog_sensitive", [("R7", "2"), ("U2", "3")], ana_spec),
        _make_net("U2A_N", "analog_sensitive", [("U2", "2"), ("R8", "1")], ana_spec),
        _make_net("U2A_OUT", "analog_sensitive", [("U2", "1"), ("R8", "2"), ("R9", "1"), ("MOD1", "9")], ana_spec),
        _make_net("U2B_P", "analog_sensitive", [("R9", "2"), ("U2", "5")], ana_spec),
        _make_net("U2B_N", "analog_sensitive", [("U2", "6"), ("R10", "1")], ana_spec),
        _make_net(
            "ADC_CH0",
            "analog_sensitive",
            [("U2", "7"), ("R10", "2"), ("MOD1", "7"), ("J_TP3", "1")] + ([("R0", "1")] if net_tie_mode == "single_pad_bridge" else []),
            ana_spec,
        ),
        _make_net("I2C_SCL", "high_freq", [("J_I2C", "2"), ("MOD1", "3"), ("R11", "1")]),
        _make_net("I2C_SDA", "high_freq", [("J_I2C", "3"), ("MOD1", "4"), ("R12", "1")]),
        _make_net("ADC_ALRT", "digital", [("MOD1", "6"), ("R13", "1"), ("J_I2C", "5")]),
        _make_net("BIAS_DIV", "analog_sensitive", [("RV1", "1"), ("R14", "1"), ("MOD1", "10")]),
        _make_net(
            "ADC_A1",
            "analog_sensitive",
            [("MOD1", "8"), ("J_TP4", "1")] + ([("R0", "2")] if net_tie_mode == "single_pad_bridge" else []),
        ),
    ]

    netlist = apply_confirm_verified(
        CanonicalNetlist(source_type="manual", components=comps, nets=nets, net_ties=net_ties)
    )
    parts, fps = resolve_libraries_for_netlist(netlist)
    constraints = DesignConstraints(
        functional_groups=[
            FunctionalGroup(group_id="grp_analog", name="Analog Front-End", domain="analog", member_refdes=["U1", "U2", "J_SMA"]),
            FunctionalGroup(group_id="grp_digital", name="ADC & I2C", domain="digital", member_refdes=["MOD1", "J_I2C"]),
        ],
        isolation_rules=[IsolationRule(group_a_id="grp_analog", group_b_id="grp_digital", min_gap_grids=3)],
        grounding_rules=[GroundingRule(topology="single_point_connection", ground_nets=["AGND", "DGND"])],
        test_points=[TestPointReq(net_id="ADC_CH0", label="TP_ADC0", require_adjacent_gnd=True)],
    )
    return ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id=f"bench-t4-{net_tie_mode}",
        name=f"T4 Mixed-Signal Board ({net_tie_mode})",
        created_at=_NOW,
        updated_at=_NOW,
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
        constraints=constraints,
    )


def build_t5_conflict_adversarial() -> ProjectDocument:
    """T5: Adversarial negative benchmark (locked_conflict) on tiny 2x8cm board."""
    board = get_board_preset("perf_2x8cm")
    netlist = apply_confirm_verified(
        CanonicalNetlist(
            source_type="manual",
            components=[
                ComponentInstance(refdes="U1", part_def_id="ic_ne5532", footprint_id="dip_8_socket", value="NE5532"),
                ComponentInstance(refdes="U2", part_def_id="ic_ne555", footprint_id="dip_8_socket", value="NE555"),
                ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="10kΩ"),
            ],
            nets=[
                _make_net("VCC", "power", [("U1", "8"), ("U2", "8"), ("R1", "1")]),
                _make_net("GND", "ground", [("U1", "4"), ("U2", "1")]),
                _make_net("SIG", "signal", [("U1", "1"), ("U2", "2"), ("R1", "2")]),
            ],
        )
    )
    parts, fps = resolve_libraries_for_netlist(netlist)
    # Deliberately lock U1 and U2 at overlapping coordinates on 6x28 board
    constraints = DesignConstraints(
        locked_placements=[
            LockedPlacement(refdes="U1", origin=GridPoint(x=1, y=2), rotation=0, variant_id="standard"),
            LockedPlacement(refdes="U2", origin=GridPoint(x=2, y=3), rotation=0, variant_id="standard"),
        ]
    )
    return ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="bench-t5",
        name="T5 Adversarial Locked Conflict",
        created_at=_NOW,
        updated_at=_NOW,
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
        constraints=constraints,
    )


def build_t6_socketed_underpack_board() -> ProjectDocument:
    """T6: Adversarial negative benchmark (board_overflow / no-2.5D under-socket guard) on 5x7cm board.

    Retains the legacy CraftPreferences(allow_low_components_under_socketed_modules=True) flag to verify
    that the solver refuses illegal 2.5D under-socket packing and fails cleanly with board_overflow.
    """
    board = get_board_preset("perf_5x7cm")
    used_stm32 = {"2", "10", "17", "18", "19", "20", "25", "26", "34", "35", "38", "39", "40"}
    nc_stm32 = [str(i) for i in range(1, 41) if str(i) not in used_stm32]
    comps = [
        ComponentInstance(
            refdes="MOD1",
            part_def_id="mod_stm32_bluepill",
            footprint_id="mod_stm32_bluepill",
            value="STM32F103C8T6",
            preferred_variant_id="socketed",
            role_hint="mcu",
            nc_pins=nc_stm32,
        ),
        ComponentInstance(
            refdes="MOD2",
            part_def_id="mod_oled_i2c",
            footprint_id="mod_oled_096_4p",
            value="OLED_096",
            preferred_variant_id="socketed",
            role_hint="module",
        ),
        ComponentInstance(refdes="J1", part_def_id="conn_header_3p", footprint_id="header_1x3", value="PWR_UART", role_hint="connector", header_interface_mode="mated_plug"),
        ComponentInstance(refdes="SW1", part_def_id="switch_tact", footprint_id="tact_switch_6x6", value="KEY_START", nc_pins=["2", "3"]),
        ComponentInstance(refdes="D1", part_def_id="led_generic", footprint_id="led_5mm", value="STATUS_LED"),
        ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="4.7kΩ"),
        ComponentInstance(refdes="R2", part_def_id="res_generic", footprint_id="axial_0.25w", value="4.7kΩ"),
        ComponentInstance(refdes="R3", part_def_id="res_generic", footprint_id="axial_0.25w", value="10kΩ"),
        ComponentInstance(refdes="R4", part_def_id="res_generic", footprint_id="axial_0.25w", value="1kΩ"),
        ComponentInstance(refdes="C1", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap"),
        ComponentInstance(refdes="C2", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap"),
    ]
    nets = [
        _make_net("VIN_5V", "power", [("J1", "1"), ("MOD1", "38")]),
        _make_net("VCC_3V3", "power", [("MOD1", "20"), ("MOD1", "40"), ("MOD2", "2"), ("R1", "1"), ("R2", "1"), ("R3", "1"), ("C1", "1"), ("C2", "1")]),
        _make_net("GND", "ground", [("J1", "2"), ("MOD1", "18"), ("MOD1", "19"), ("MOD1", "39"), ("MOD2", "1"), ("SW1", "4"), ("D1", "2"), ("C1", "2"), ("C2", "2")]),
        _make_net("I2C1_SCL", "high_freq", [("MOD1", "34"), ("MOD2", "3"), ("R1", "2")]),
        _make_net("I2C1_SDA", "high_freq", [("MOD1", "35"), ("MOD2", "4"), ("R2", "2")]),
        _make_net("KEY_IN", "digital", [("MOD1", "10"), ("SW1", "1"), ("R3", "2")]),
        _make_net("UART_TX", "digital", [("MOD1", "26"), ("J1", "3")]),
        _make_net("LED_DRV", "digital", [("MOD1", "2"), ("R4", "1")]),
        _make_net("LED_A", "signal", [("R4", "2"), ("D1", "1")]),
    ]
    netlist = apply_confirm_verified(CanonicalNetlist(source_type="manual", components=comps, nets=nets))
    parts, fps = resolve_libraries_for_netlist(netlist)
    constraints = DesignConstraints(
        craft_preferences=CraftPreferences(allow_low_components_under_socketed_modules=True),
        proximity_rules=[
            ProximityRule(source_refdes="C1", target_refdes="MOD1", target_pins=["20"], max_manhattan_dist=3),
            ProximityRule(source_refdes="C2", target_refdes="MOD1", target_pins=["40"], max_manhattan_dist=3),
        ],
    )
    return ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="bench-t6",
        name="T6 Adversarial Board Overflow (No-2.5D Under-Socket Guard)",
        created_at=_NOW,
        updated_at=_NOW,
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
        constraints=constraints,
    )


BENCHMARK_BUILDERS = {
    "T1": build_t1_divider_led,
    "T2": build_t2_ne5532_filter,
    "T2_NE555": build_t2_ne555_counterpart,
    "T3": build_t3_stm32_oled_system,
    "T4": build_t4_mixed_signal_board,
    "T5": build_t5_conflict_adversarial,
    "T6": build_t6_socketed_underpack_board,
}

BENCHMARK_ROLES: dict[str, Literal["solvable", "adversarial_negative"]] = {
    "T1": "solvable",
    "T2": "solvable",
    "T2_NE555": "solvable",
    "T3": "solvable",
    "T4": "solvable",
    "T5": "adversarial_negative",
    "T6": "adversarial_negative",
}


def get_benchmark_project(name: str) -> ProjectDocument:
    """Build and return one of the standard T1..T6 benchmark ProjectDocuments."""
    key = name.upper()
    if key not in BENCHMARK_BUILDERS:
        raise KeyError(f"Unknown benchmark {name!r}; available: {sorted(BENCHMARK_BUILDERS)}")
    return BENCHMARK_BUILDERS[key]()
