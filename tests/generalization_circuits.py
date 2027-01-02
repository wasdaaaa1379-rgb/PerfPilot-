"""15 independent unseen circuits for PerfPilot generalization benchmarking (CMD-043).

Covers 5 engineering domains (3 circuits each):
  - analog: G01..G03
  - digital: G04..G06
  - power: G07..G09
  - mcu: G10..G12
  - mixed_signal: G13..G15

Covers all 4 standard perfboard presets (perf_2x8cm, perf_5x7cm, perf_7x9cm, perf_9x15cm)
and all 3 ingestion pipelines (JSON, KiCad S-expression, dual CSV) plus direct ProjectDocument.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from perfpilot.ingestion import (
    build_project_document,
    import_csv_netlist,
    import_json_netlist,
    import_kicad_netlist,
)
from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
from perfpilot.models.common import SCHEMA_VERSION
from perfpilot.models.constraints import (
    DesignConstraints,
    EdgePreference,
    FunctionalGroup,
    GroundingRule,
    IsolationRule,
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
    VerificationChecklist,
)
from perfpilot.models.project import ProjectDocument

DomainName = Literal["analog", "digital", "power", "mcu", "mixed_signal"]
IngestionMode = Literal["direct", "json", "kicad", "csv"]

_CREATED_AT = "2027-01-02T00:00:00+08:00"


@dataclass(frozen=True)
class GeneralizationCase:
    """Metadata and builder entry for one unseen generalization circuit."""

    case_id: str
    domain: DomainName
    board_preset: str
    ingestion_mode: IngestionMode
    title: str
    builder: Callable[[], ProjectDocument]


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


def _confirm_verified_preserving_uncertains(netlist: CanonicalNetlist) -> CanonicalNetlist:
    """Mark power/polarity/IC checks verified without masking unexpected unresolved uncertains."""
    updated = netlist.model_copy(deep=True)
    for comp in updated.components:
        comp.polarity_verified = True
    for net in updated.nets:
        if net.net_class in ("power", "ground"):
            net.verified_by_user = True
    all_resolved = all(u.resolved for u in updated.uncertain_items)
    updated.verification_checklist = VerificationChecklist(
        power_nets_checked=True,
        ic_pins_checked=True,
        polarity_checked=True,
        all_uncertains_resolved=all_resolved,
    )
    return updated


def _build_direct_project(
    *,
    project_id: str,
    name: str,
    board_preset: str,
    components: list[ComponentInstance],
    nets: list[NetDef],
    net_ties: list[NetTieDef] | None = None,
    constraints: DesignConstraints | None = None,
) -> ProjectDocument:
    board = get_board_preset(board_preset)
    netlist = _confirm_verified_preserving_uncertains(
        CanonicalNetlist(
            source_type="manual",
            components=components,
            nets=nets,
            net_ties=net_ties or [],
        )
    )
    parts, fps = resolve_libraries_for_netlist(netlist)
    return ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id=project_id,
        revision=1,
        name=name,
        created_at=_CREATED_AT,
        updated_at=_CREATED_AT,
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
        constraints=constraints or DesignConstraints(),
    )


# ---------------------------------------------------------------------------
# Domain 1: Analog (G01..G03)
# ---------------------------------------------------------------------------


def build_g01_ce_amplifier() -> ProjectDocument:
    """G01: Single-BJT common-emitter AC amplifier via JSON import with bare-header splitting."""
    payload = {
        "source_type": "csv_json",
        "components": [
            {"refdes": "Q1", "part_def_id": "npn_s8050", "footprint_id": "to92_transistor", "value": "S8050"},
            {"refdes": "R1", "part_def_id": "res_generic", "footprint_id": "axial_0.25w", "value": "33k"},
            {"refdes": "R2", "part_def_id": "res_generic", "footprint_id": "axial_0.25w", "value": "10k"},
            {"refdes": "R3", "part_def_id": "res_generic", "footprint_id": "axial_0.25w", "value": "2.2k"},
            {"refdes": "R4", "part_def_id": "res_generic", "footprint_id": "axial_0.25w", "value": "470"},
            {"refdes": "C1", "part_def_id": "cap_electrolytic", "footprint_id": "radial_cap_elec_5mm", "value": "10uF"},
            {"refdes": "C2", "part_def_id": "cap_electrolytic", "footprint_id": "radial_cap_elec_5mm", "value": "10uF"},
            {"refdes": "C3", "part_def_id": "cap_electrolytic", "footprint_id": "radial_cap_elec_5mm", "value": "47uF"},
            {
                "refdes": "C4",
                "part_def_id": "cap_ceramic",
                "footprint_id": "radial_cap_ceramic",
                "value": "100nF",
                "role_hint": "decoupling_cap",
            },
            {
                "refdes": "J_PWR",
                "part_def_id": "conn_header_2p",
                "footprint_id": "header_1x2",
                "value": "PWR_9V",
                "role_hint": "connector",
                "header_interface_mode": "bare_clip",
            },
            {
                "refdes": "J_IO",
                "part_def_id": "conn_header_2p",
                "footprint_id": "header_1x2",
                "value": "AC_IO",
                "role_hint": "connector",
                "header_interface_mode": "bare_clip",
            },
        ],
        "nets": [
            {
                "net_id": "VCC_9V",
                "name": "VCC_9V",
                "net_class": "power",
                "nodes": [
                    {"refdes": "J_PWR", "logical_pin": "1"},
                    {"refdes": "R1", "logical_pin": "1"},
                    {"refdes": "R3", "logical_pin": "1"},
                    {"refdes": "C4", "logical_pin": "1"},
                ],
            },
            {
                "net_id": "GND",
                "name": "GND",
                "net_class": "ground",
                "nodes": [
                    {"refdes": "J_PWR", "logical_pin": "2"},
                    {"refdes": "R2", "logical_pin": "2"},
                    {"refdes": "R4", "logical_pin": "2"},
                    {"refdes": "C3", "logical_pin": "2"},
                    {"refdes": "C4", "logical_pin": "2"},
                ],
            },
            {
                "net_id": "VIN_AC",
                "name": "VIN_AC",
                "net_class": "analog_sensitive",
                "nodes": [
                    {"refdes": "J_IO", "logical_pin": "1"},
                    {"refdes": "C1", "logical_pin": "1"},
                ],
            },
            {
                "net_id": "Q1_BASE",
                "name": "Q1_BASE",
                "net_class": "analog_sensitive",
                "nodes": [
                    {"refdes": "C1", "logical_pin": "2"},
                    {"refdes": "R1", "logical_pin": "2"},
                    {"refdes": "R2", "logical_pin": "1"},
                    {"refdes": "Q1", "logical_pin": "2"},
                ],
            },
            {
                "net_id": "Q1_COLL",
                "name": "Q1_COLL",
                "net_class": "analog_sensitive",
                "nodes": [
                    {"refdes": "R3", "logical_pin": "2"},
                    {"refdes": "Q1", "logical_pin": "3"},
                    {"refdes": "C2", "logical_pin": "1"},
                ],
            },
            {
                "net_id": "Q1_EMIT",
                "name": "Q1_EMIT",
                "net_class": "signal",
                "nodes": [
                    {"refdes": "Q1", "logical_pin": "1"},
                    {"refdes": "R4", "logical_pin": "1"},
                    {"refdes": "C3", "logical_pin": "1"},
                ],
            },
            {
                "net_id": "VOUT_AC",
                "name": "VOUT_AC",
                "net_class": "analog_sensitive",
                "nodes": [
                    {"refdes": "C2", "logical_pin": "2"},
                    {"refdes": "J_IO", "logical_pin": "2"},
                ],
            },
        ],
        "constraints": {
            "edge_preferences": [
                {"refdes": "J_PWR", "preferred_edge": "left", "face_outward": True},
                {"refdes": "J_IO", "preferred_edge": "right", "face_outward": True},
            ],
        },
    }
    ing = import_json_netlist(payload, split_bare_headers=True)
    ing.netlist = _confirm_verified_preserving_uncertains(ing.netlist)
    return build_project_document(
        ing,
        board=get_board_preset("perf_5x7cm"),
        name="G01 Common-Emitter AC Amplifier",
        project_id="gen_g01_ce_amp",
    )


def build_g02_lm324_window_comparator() -> ProjectDocument:
    """G02: LM324 (DIP-14) window comparator with dual LEDs, hysteresis, and 1 TestPointReq."""
    comps = [
        ComponentInstance(refdes="U1", part_def_id="ic_lm324", footprint_id="dip_14_socket", value="LM324", role_hint="opamp"),
        ComponentInstance(refdes="J_PWR", part_def_id="conn_terminal_2p", footprint_id="terminal_2p_5mm", value="5V_IN", role_hint="connector"),
        ComponentInstance(refdes="J_IN", part_def_id="conn_header_1p", footprint_id="header_1x1", value="VIN_SIG", role_hint="connector", header_interface_mode="bare_clip"),
        ComponentInstance(refdes="RV1", part_def_id="trimmer_pot", footprint_id="trimmer_3296", value="10k_THRESH"),
        ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R2", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R3", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R4", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R5", part_def_id="res_generic", footprint_id="axial_0.25w", value="100k"),
        ComponentInstance(refdes="R6", part_def_id="res_generic", footprint_id="axial_0.25w", value="100k"),
        ComponentInstance(refdes="R7", part_def_id="res_generic", footprint_id="axial_0.25w", value="1k"),
        ComponentInstance(refdes="R8", part_def_id="res_generic", footprint_id="axial_0.25w", value="1k"),
        ComponentInstance(refdes="D1", part_def_id="led_generic", footprint_id="led_5mm", value="LED_HIGH"),
        ComponentInstance(refdes="D2", part_def_id="led_generic", footprint_id="led_5mm", value="LED_LOW"),
        ComponentInstance(refdes="C1", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap"),
        ComponentInstance(refdes="C2", part_def_id="cap_electrolytic", footprint_id="radial_cap_elec_5mm", value="10uF", role_hint="decoupling_cap"),
    ]
    nets = [
        _make_net("VCC_5V", "power", [("J_PWR", "1"), ("U1", "4"), ("R1", "1"), ("RV1", "1"), ("C1", "1"), ("C2", "1")]),
        _make_net("GND", "ground", [("J_PWR", "2"), ("U1", "11"), ("R3", "2"), ("RV1", "3"), ("D1", "2"), ("D2", "2"), ("C1", "2"), ("C2", "2")]),
        _make_net("VIN_RAW", "analog_sensitive", [("J_IN", "1"), ("R4", "1")]),
        _make_net("U1C_INP", "analog_sensitive", [("R4", "2"), ("U1", "10")]),
        _make_net("VIN_BUF", "analog_sensitive", [("U1", "8"), ("U1", "9"), ("U1", "3"), ("R5", "2"), ("U1", "6")]),
        _make_net("VREF_HI", "analog_sensitive", [("R1", "2"), ("R2", "1"), ("U1", "2")]),
        _make_net("VREF_LO", "analog_sensitive", [("R2", "2"), ("R3", "1"), ("U1", "12")]),
        _make_net("VREF_MID", "analog_sensitive", [("RV1", "2"), ("U1", "13")]),
        _make_net("VREF_LO_BUF", "analog_sensitive", [("U1", "14"), ("U1", "5"), ("R6", "2")]),
        _make_net("COMP_HI_OUT", "signal", [("U1", "1"), ("R5", "1"), ("R7", "1")]),
        _make_net("COMP_LO_OUT", "signal", [("U1", "7"), ("R6", "1"), ("R8", "1")]),
        _make_net("LED_HI_A", "signal", [("R7", "2"), ("D1", "1")]),
        _make_net("LED_LO_A", "signal", [("R8", "2"), ("D2", "1")]),
    ]
    constraints = DesignConstraints(
        proximity_rules=[
            ProximityRule(source_refdes="C1", target_refdes="U1", target_pins=["4", "11"], max_manhattan_dist=4),
        ],
        edge_preferences=[
            EdgePreference(refdes="J_PWR", preferred_edge="left"),
            EdgePreference(refdes="J_IN", preferred_edge="left"),
        ],
        test_points=[TestPointReq(net_id="VIN_BUF", label="TP_VIN_BUF", require_adjacent_gnd=True)],
    )
    return _build_direct_project(
        project_id="gen_g02_lm324_wincomp",
        name="G02 LM324 Window Comparator",
        board_preset="perf_7x9cm",
        components=comps,
        nets=nets,
        constraints=constraints,
    )


def build_g03_ne5532_audio_preamp() -> ProjectDocument:
    """G03: NE5532 2nd-order Sallen-Key active filter audio preamp with SMA input and TestPointReq."""
    ana_spec = ElectricalSpec(sensitivity="high", min_clearance_mm=0.5, attribute_source="user_defined")
    comps = [
        ComponentInstance(refdes="U1", part_def_id="ic_ne5532", footprint_id="dip_8_socket", value="NE5532", role_hint="opamp"),
        ComponentInstance(refdes="J_SMA", part_def_id="conn_sma", footprint_id="sma_edge_th", value="AUDIO_IN", role_hint="connector"),
        ComponentInstance(refdes="J_PWR", part_def_id="conn_terminal_2p", footprint_id="terminal_2p_5mm", value="VCC_12V", role_hint="connector"),
        ComponentInstance(refdes="J_OUT", part_def_id="conn_header_1p", footprint_id="header_1x1", value="AUDIO_OUT", role_hint="connector", header_interface_mode="bare_clip"),
        ComponentInstance(refdes="RV1", part_def_id="trimmer_pot", footprint_id="trimmer_3296", value="10k_VOL"),
        ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R2", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R3", part_def_id="res_generic", footprint_id="axial_0.25w", value="47k"),
        ComponentInstance(refdes="R4", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R5", part_def_id="res_generic", footprint_id="axial_0.25w", value="22k"),
        ComponentInstance(refdes="R6", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R7", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R8", part_def_id="res_generic", footprint_id="axial_0.25w", value="100k"),
        ComponentInstance(refdes="C1", part_def_id="cap_electrolytic", footprint_id="radial_cap_elec_5mm", value="10uF"),
        ComponentInstance(refdes="C2", part_def_id="cap_electrolytic", footprint_id="radial_cap_elec_5mm", value="4.7uF"),
        ComponentInstance(refdes="C3", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="10nF"),
        ComponentInstance(refdes="C4", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="10nF"),
        ComponentInstance(refdes="C5", part_def_id="cap_electrolytic", footprint_id="radial_cap_elec_5mm", value="10uF"),
        ComponentInstance(refdes="C6", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap"),
        ComponentInstance(refdes="C7", part_def_id="cap_electrolytic", footprint_id="radial_cap_elec_5mm", value="47uF", role_hint="decoupling_cap"),
    ]
    nets = [
        _make_net("VCC_12V", "power", [("J_PWR", "1"), ("U1", "8"), ("R1", "1"), ("C6", "1"), ("C7", "1")]),
        _make_net(
            "GND",
            "ground",
            [
                ("J_PWR", "2"),
                ("J_SMA", "2"),
                ("J_SMA", "3"),
                ("J_SMA", "4"),
                ("J_SMA", "5"),
                ("U1", "4"),
                ("R2", "2"),
                ("R8", "2"),
                ("C1", "2"),
                ("C6", "2"),
                ("C7", "2"),
            ],
        ),
        _make_net("VBIAS", "analog_sensitive", [("R1", "2"), ("R2", "1"), ("C1", "1"), ("R3", "2"), ("R4", "2"), ("RV1", "3"), ("C4", "2")]),
        _make_net("AUDIO_IN_RAW", "analog_sensitive", [("J_SMA", "1"), ("C2", "1")], ana_spec),
        _make_net("U1A_INP", "analog_sensitive", [("C2", "2"), ("R3", "1"), ("U1", "3")], ana_spec),
        _make_net("U1A_INN", "analog_sensitive", [("R4", "1"), ("R5", "1"), ("U1", "2")], ana_spec),
        _make_net("U1A_OUT", "analog_sensitive", [("U1", "1"), ("R5", "2"), ("RV1", "1")], ana_spec),
        _make_net("VOL_WIPER", "analog_sensitive", [("RV1", "2"), ("R6", "1")], ana_spec),
        _make_net("SK_MID", "analog_sensitive", [("R6", "2"), ("R7", "1"), ("C3", "1")], ana_spec),
        _make_net("U1B_INP", "analog_sensitive", [("R7", "2"), ("C4", "1"), ("U1", "5")], ana_spec),
        _make_net("U1B_OUT", "analog_sensitive", [("U1", "6"), ("U1", "7"), ("C3", "2"), ("C5", "1")], ana_spec),
        _make_net("AUDIO_OUT", "analog_sensitive", [("C5", "2"), ("R8", "1"), ("J_OUT", "1")], ana_spec),
    ]
    constraints = DesignConstraints(
        proximity_rules=[
            ProximityRule(source_refdes="C6", target_refdes="U1", target_pins=["4", "8"], max_manhattan_dist=4),
        ],
        edge_preferences=[
            EdgePreference(refdes="J_SMA", preferred_edge="left"),
            EdgePreference(refdes="J_PWR", preferred_edge="bottom"),
            EdgePreference(refdes="J_OUT", preferred_edge="right"),
        ],
        test_points=[TestPointReq(net_id="U1A_OUT", label="TP_STAGE1", require_adjacent_gnd=True)],
    )
    return _build_direct_project(
        project_id="gen_g03_ne5532_preamp",
        name="G03 NE5532 Active Filter Audio Preamp",
        board_preset="perf_7x9cm",
        components=comps,
        nets=nets,
        constraints=constraints,
    )


# ---------------------------------------------------------------------------
# Domain 2: Digital / Timing (G04..G06)
# ---------------------------------------------------------------------------


def build_g04_bjt_astable_multivibrator() -> ProjectDocument:
    """G04: Dual S8050 discrete astable multivibrator with dual LEDs."""
    comps = [
        ComponentInstance(refdes="J_PWR", part_def_id="conn_terminal_2p", footprint_id="terminal_2p_5mm", value="5V_IN", role_hint="connector"),
        ComponentInstance(refdes="Q1", part_def_id="npn_s8050", footprint_id="to92_transistor", value="S8050"),
        ComponentInstance(refdes="Q2", part_def_id="npn_s8050", footprint_id="to92_transistor", value="S8050"),
        ComponentInstance(refdes="C1", part_def_id="cap_electrolytic", footprint_id="radial_cap_elec_5mm", value="10uF"),
        ComponentInstance(refdes="C2", part_def_id="cap_electrolytic", footprint_id="radial_cap_elec_5mm", value="10uF"),
        ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="470"),
        ComponentInstance(refdes="R2", part_def_id="res_generic", footprint_id="axial_0.25w", value="47k"),
        ComponentInstance(refdes="R3", part_def_id="res_generic", footprint_id="axial_0.25w", value="47k"),
        ComponentInstance(refdes="R4", part_def_id="res_generic", footprint_id="axial_0.25w", value="470"),
        ComponentInstance(refdes="D1", part_def_id="led_generic", footprint_id="led_5mm", value="LED_RED"),
        ComponentInstance(refdes="D2", part_def_id="led_generic", footprint_id="led_5mm", value="LED_GRN"),
    ]
    nets = [
        _make_net("VCC_5V", "power", [("J_PWR", "1"), ("R1", "1"), ("R2", "1"), ("R3", "1"), ("R4", "1")]),
        _make_net("GND", "ground", [("J_PWR", "2"), ("Q1", "1"), ("Q2", "1")]),
        _make_net("LED1_A", "signal", [("R1", "2"), ("D1", "1")]),
        _make_net("Q1_C", "digital", [("D1", "2"), ("Q1", "3"), ("C1", "1")]),
        _make_net("Q2_B", "digital", [("C1", "2"), ("R3", "2"), ("Q2", "2")]),
        _make_net("LED2_A", "signal", [("R4", "2"), ("D2", "1")]),
        _make_net("Q2_C", "digital", [("D2", "2"), ("Q2", "3"), ("C2", "1")]),
        _make_net("Q1_B", "digital", [("C2", "2"), ("R2", "2"), ("Q1", "2")]),
    ]
    constraints = DesignConstraints(
        edge_preferences=[EdgePreference(refdes="J_PWR", preferred_edge="left")],
    )
    return _build_direct_project(
        project_id="gen_g04_bjt_astable",
        name="G04 Dual-BJT Astable Multivibrator",
        board_preset="perf_5x7cm",
        components=comps,
        nets=nets,
        constraints=constraints,
    )


def build_g05_ne555_monostable_delay() -> ProjectDocument:
    """G05: NE555 monostable tactile-button delay driver with BJT + LED + mated_plug header."""
    comps = [
        ComponentInstance(refdes="U1", part_def_id="ic_ne555", footprint_id="dip_8_socket", value="NE555"),
        ComponentInstance(refdes="SW1", part_def_id="switch_tact", footprint_id="tact_switch_6x6", value="BTN_TRIG", nc_pins=["2", "3"]),
        ComponentInstance(refdes="RV1", part_def_id="trimmer_pot", footprint_id="trimmer_3296", value="100k_DELAY"),
        ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R2", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R3", part_def_id="res_generic", footprint_id="axial_0.25w", value="4.7k"),
        ComponentInstance(refdes="R4", part_def_id="res_generic", footprint_id="axial_0.25w", value="470"),
        ComponentInstance(refdes="C1", part_def_id="cap_electrolytic", footprint_id="radial_cap_elec_5mm", value="47uF"),
        ComponentInstance(refdes="C2", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="10nF"),
        ComponentInstance(refdes="C3", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap"),
        ComponentInstance(refdes="D1", part_def_id="diode_1n4148", footprint_id="axial_diode_do35", value="1N4148"),
        ComponentInstance(refdes="Q1", part_def_id="npn_s8050", footprint_id="to92_transistor", value="S8050"),
        ComponentInstance(refdes="D2", part_def_id="led_generic", footprint_id="led_5mm", value="LED_OUT"),
        ComponentInstance(
            refdes="J_PWR",
            part_def_id="conn_header_2p",
            footprint_id="header_1x2",
            value="5V_PLUG",
            role_hint="connector",
            header_interface_mode="mated_plug",
        ),
    ]
    nets = [
        _make_net("VCC_5V", "power", [("J_PWR", "1"), ("U1", "8"), ("U1", "4"), ("R1", "1"), ("R2", "1"), ("R4", "1"), ("C3", "1"), ("D1", "2")]),
        _make_net("GND", "ground", [("J_PWR", "2"), ("U1", "1"), ("SW1", "4"), ("C1", "2"), ("C2", "2"), ("C3", "2"), ("Q1", "1")]),
        _make_net("TRIG_N", "digital", [("U1", "2"), ("R1", "2"), ("SW1", "1")]),
        _make_net("CTRL_555", "analog_sensitive", [("U1", "5"), ("C2", "1")]),
        _make_net("TIMING_TOP", "signal", [("R2", "2"), ("RV1", "1")]),
        _make_net("THRES_DISCH", "signal", [("RV1", "2"), ("RV1", "3"), ("D1", "1"), ("U1", "6"), ("U1", "7"), ("C1", "1")]),
        _make_net("OUT_555", "digital", [("U1", "3"), ("R3", "1")]),
        _make_net("Q1_BASE", "digital", [("R3", "2"), ("Q1", "2")]),
        _make_net("LED_A", "signal", [("R4", "2"), ("D2", "1")]),
        _make_net("LED_K", "signal", [("D2", "2"), ("Q1", "3")]),
    ]
    constraints = DesignConstraints(
        proximity_rules=[
            ProximityRule(source_refdes="C3", target_refdes="U1", target_pins=["1", "8"], max_manhattan_dist=4),
        ],
        edge_preferences=[EdgePreference(refdes="J_PWR", preferred_edge="left")],
    )
    return _build_direct_project(
        project_id="gen_g05_ne555_monostable",
        name="G05 NE555 Monostable Button Delay",
        board_preset="perf_5x7cm",
        components=comps,
        nets=nets,
        constraints=constraints,
    )


def build_g06_lm311_pushpull_kicad() -> ProjectDocument:
    """G06: LM311 shaper + S8050/S8550 push-pull stage via KiCad S-expression netlist."""
    kicad_sexpr = """(export (version "E")
  (components
    (comp (ref "U1") (value "LM311") (footprint "Package_DIP:DIP-8_W7.62mm_Socket"))
    (comp (ref "Q1") (value "S8050") (footprint "Package_TO_SOT_THT:TO-92_Inline"))
    (comp (ref "Q2") (value "S8550") (footprint "Package_TO_SOT_THT:TO-92_Inline"))
    (comp (ref "D1") (value "1N4148") (footprint "Diode_THT:D_DO-35_SOD27_P7.62mm_Horizontal"))
    (comp (ref "D2") (value "1N4148") (footprint "Diode_THT:D_DO-35_SOD27_P7.62mm_Horizontal"))
    (comp (ref "R1") (value "10k") (footprint "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal"))
    (comp (ref "R2") (value "10k") (footprint "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal"))
    (comp (ref "R3") (value "2.2k") (footprint "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal"))
    (comp (ref "R4") (value "2.2k") (footprint "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal"))
    (comp (ref "R5") (value "100") (footprint "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal"))
    (comp (ref "C1") (value "100nF") (footprint "Capacitor_THT:C_Disc_D5.0mm_W2.5mm_P5.00mm"))
    (comp (ref "C2") (value "100nF") (footprint "Capacitor_THT:C_Disc_D5.0mm_W2.5mm_P5.00mm"))
    (comp (ref "J_PWR") (value "PWR_5V") (footprint "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical"))
    (comp (ref "J_IO") (value "SIG_IO") (footprint "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical"))
  )
  (nets
    (net (code "1") (name "/VCC_5V")
      (node (ref "J_PWR") (pin "1") (pinfunction "Pin_1"))
      (node (ref "U1") (pin "8") (pinfunction "VCC+"))
      (node (ref "Q1") (pin "3") (pinfunction "C"))
      (node (ref "R1") (pin "1"))
      (node (ref "R3") (pin "1"))
      (node (ref "C1") (pin "1")))
    (net (code "2") (name "/GND")
      (node (ref "J_PWR") (pin "2") (pinfunction "Pin_2"))
      (node (ref "U1") (pin "1") (pinfunction "EMIT"))
      (node (ref "U1") (pin "4") (pinfunction "VCC-"))
      (node (ref "Q2") (pin "3") (pinfunction "C"))
      (node (ref "R2") (pin "2"))
      (node (ref "R4") (pin "2"))
      (node (ref "C1") (pin "2"))
      (node (ref "C2") (pin "2")))
    (net (code "3") (name "/SIG_IN")
      (node (ref "J_IO") (pin "1") (pinfunction "Pin_1"))
      (node (ref "U1") (pin "2") (pinfunction "IN+")))
    (net (code "4") (name "/VREF")
      (node (ref "R1") (pin "2"))
      (node (ref "R2") (pin "1"))
      (node (ref "C2") (pin "1"))
      (node (ref "U1") (pin "3") (pinfunction "IN-")))
    (net (code "5") (name "/BIAS_HI")
      (node (ref "U1") (pin "7") (pinfunction "COL_OUT"))
      (node (ref "R3") (pin "2"))
      (node (ref "D1") (pin "2") (pinfunction "A"))
      (node (ref "Q1") (pin "2") (pinfunction "B")))
    (net (code "6") (name "/BIAS_MID")
      (node (ref "D1") (pin "1") (pinfunction "K"))
      (node (ref "D2") (pin "2") (pinfunction "A")))
    (net (code "7") (name "/BIAS_LO")
      (node (ref "D2") (pin "1") (pinfunction "K"))
      (node (ref "R4") (pin "1"))
      (node (ref "Q2") (pin "2") (pinfunction "B")))
    (net (code "8") (name "/PP_EMIT")
      (node (ref "Q1") (pin "1") (pinfunction "E"))
      (node (ref "Q2") (pin "1") (pinfunction "E"))
      (node (ref "R5") (pin "1")))
    (net (code "9") (name "/SIG_OUT")
      (node (ref "R5") (pin "2"))
      (node (ref "J_IO") (pin "2") (pinfunction "Pin_2")))
  )
)"""
    ing = import_kicad_netlist(kicad_sexpr, split_bare_headers=True)
    ing.netlist = _confirm_verified_preserving_uncertains(ing.netlist)
    return build_project_document(
        ing,
        board=get_board_preset("perf_5x7cm"),
        name="G06 LM311 Push-Pull Shaper (KiCad)",
        project_id="gen_g06_lm311_pushpull",
    )


# ---------------------------------------------------------------------------
# Domain 3: Power (G07..G09)
# ---------------------------------------------------------------------------


def build_g07_dual_stage_ldo_json() -> ProjectDocument:
    """G07: LM7805 -> AMS1117 dual-stage linear regulator board via JSON with split bare headers."""
    payload = {
        "source_type": "csv_json",
        "components": [
            {"refdes": "J_IN", "part_def_id": "conn_terminal_2p", "footprint_id": "terminal_2p_5mm", "value": "12V_IN", "role_hint": "connector"},
            {"refdes": "D1", "part_def_id": "diode_1n4148", "footprint_id": "axial_diode_do35", "value": "1N4148"},
            {"refdes": "U1", "part_def_id": "reg_7805", "footprint_id": "to220_vertical", "value": "LM7805", "role_hint": "power_reg"},
            {"refdes": "U2", "part_def_id": "reg_ams1117", "footprint_id": "mod_buck_ams1117", "value": "AMS1117-3.3", "role_hint": "power_reg"},
            {"refdes": "C1", "part_def_id": "cap_electrolytic", "footprint_id": "radial_cap_elec_5mm", "value": "100uF"},
            {"refdes": "C2", "part_def_id": "cap_electrolytic", "footprint_id": "radial_cap_elec_5mm", "value": "47uF"},
            {"refdes": "C3", "part_def_id": "cap_electrolytic", "footprint_id": "radial_cap_elec_5mm", "value": "47uF"},
            {"refdes": "C4", "part_def_id": "cap_ceramic", "footprint_id": "radial_cap_ceramic", "value": "100nF", "role_hint": "decoupling_cap"},
            {"refdes": "C5", "part_def_id": "cap_ceramic", "footprint_id": "radial_cap_ceramic", "value": "100nF", "role_hint": "decoupling_cap"},
            {"refdes": "C6", "part_def_id": "cap_ceramic", "footprint_id": "radial_cap_ceramic", "value": "100nF", "role_hint": "decoupling_cap"},
            {"refdes": "R1", "part_def_id": "res_generic", "footprint_id": "axial_0.25w", "value": "1k"},
            {"refdes": "R2", "part_def_id": "res_generic", "footprint_id": "axial_0.25w", "value": "470"},
            {"refdes": "D2", "part_def_id": "led_generic", "footprint_id": "led_5mm", "value": "LED_5V"},
            {"refdes": "D3", "part_def_id": "led_generic", "footprint_id": "led_5mm", "value": "LED_3V3"},
            {"refdes": "J_5V", "part_def_id": "conn_header_2p", "footprint_id": "header_1x2", "value": "OUT_5V", "role_hint": "connector", "header_interface_mode": "bare_clip"},
            {"refdes": "J_3V3", "part_def_id": "conn_header_2p", "footprint_id": "header_1x2", "value": "OUT_3V3", "role_hint": "connector", "header_interface_mode": "bare_clip"},
        ],
        "nets": [
            {
                "net_id": "VIN_12V",
                "name": "VIN_12V",
                "net_class": "power",
                "nodes": [{"refdes": "J_IN", "logical_pin": "1"}, {"refdes": "D1", "logical_pin": "1"}],
            },
            {
                "net_id": "VIN_PROT",
                "name": "VIN_PROT",
                "net_class": "power",
                "nodes": [
                    {"refdes": "D1", "logical_pin": "2"},
                    {"refdes": "U1", "logical_pin": "1"},
                    {"refdes": "C1", "logical_pin": "1"},
                    {"refdes": "C4", "logical_pin": "1"},
                ],
            },
            {
                "net_id": "V5_OUT",
                "name": "V5_OUT",
                "net_class": "power",
                "nodes": [
                    {"refdes": "U1", "logical_pin": "3"},
                    {"refdes": "U2", "logical_pin": "1"},
                    {"refdes": "C2", "logical_pin": "1"},
                    {"refdes": "C5", "logical_pin": "1"},
                    {"refdes": "R1", "logical_pin": "1"},
                    {"refdes": "J_5V", "logical_pin": "1"},
                ],
            },
            {
                "net_id": "V3V3_OUT",
                "name": "V3V3_OUT",
                "net_class": "power",
                "nodes": [
                    {"refdes": "U2", "logical_pin": "3"},
                    {"refdes": "C3", "logical_pin": "1"},
                    {"refdes": "C6", "logical_pin": "1"},
                    {"refdes": "R2", "logical_pin": "1"},
                    {"refdes": "J_3V3", "logical_pin": "1"},
                ],
            },
            {
                "net_id": "GND",
                "name": "GND",
                "net_class": "ground",
                "nodes": [
                    {"refdes": "J_IN", "logical_pin": "2"},
                    {"refdes": "U1", "logical_pin": "2"},
                    {"refdes": "U2", "logical_pin": "2"},
                    {"refdes": "C1", "logical_pin": "2"},
                    {"refdes": "C2", "logical_pin": "2"},
                    {"refdes": "C3", "logical_pin": "2"},
                    {"refdes": "C4", "logical_pin": "2"},
                    {"refdes": "C5", "logical_pin": "2"},
                    {"refdes": "C6", "logical_pin": "2"},
                    {"refdes": "D2", "logical_pin": "2"},
                    {"refdes": "D3", "logical_pin": "2"},
                    {"refdes": "J_5V", "logical_pin": "2"},
                    {"refdes": "J_3V3", "logical_pin": "2"},
                ],
            },
            {
                "net_id": "LED_5V_A",
                "name": "LED_5V_A",
                "net_class": "signal",
                "nodes": [{"refdes": "R1", "logical_pin": "2"}, {"refdes": "D2", "logical_pin": "1"}],
            },
            {
                "net_id": "LED_3V3_A",
                "name": "LED_3V3_A",
                "net_class": "signal",
                "nodes": [{"refdes": "R2", "logical_pin": "2"}, {"refdes": "D3", "logical_pin": "1"}],
            },
        ],
        "constraints": {
            "edge_preferences": [
                {"refdes": "J_IN", "preferred_edge": "left", "face_outward": True},
                {"refdes": "J_5V", "preferred_edge": "right", "face_outward": True},
                {"refdes": "J_3V3", "preferred_edge": "right", "face_outward": True},
            ],
        },
    }
    ing = import_json_netlist(payload, split_bare_headers=True)
    ing.netlist = _confirm_verified_preserving_uncertains(ing.netlist)
    return build_project_document(
        ing,
        board=get_board_preset("perf_5x7cm"),
        name="G07 Dual-Stage 7805+AMS1117 PSU (JSON)",
        project_id="gen_g07_dual_ldo",
    )


def build_g08_narrow_5v_strip() -> ProjectDocument:
    """G08: Narrow 2x8cm portable 5V regulated power strip."""
    comps = [
        ComponentInstance(refdes="J_IN", part_def_id="conn_terminal_2p", footprint_id="terminal_2p_5mm", value="9V_IN", role_hint="connector"),
        ComponentInstance(refdes="U1", part_def_id="reg_7805", footprint_id="to220_vertical", value="LM7805", role_hint="power_reg"),
        ComponentInstance(refdes="C1", part_def_id="cap_electrolytic", footprint_id="radial_cap_elec_5mm", value="100uF"),
        ComponentInstance(refdes="C2", part_def_id="cap_electrolytic", footprint_id="radial_cap_elec_5mm", value="47uF"),
        ComponentInstance(refdes="C3", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap"),
        ComponentInstance(refdes="C4", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap"),
        ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="1k"),
        ComponentInstance(refdes="D1", part_def_id="led_generic", footprint_id="led_5mm", value="LED_5V"),
        ComponentInstance(
            refdes="J_OUT",
            part_def_id="conn_header_2p",
            footprint_id="header_1x2",
            value="5V_PLUG",
            role_hint="connector",
            header_interface_mode="mated_plug",
        ),
    ]
    nets = [
        _make_net("VIN_9V", "power", [("J_IN", "1"), ("U1", "1"), ("C1", "1"), ("C3", "1")]),
        _make_net("V5_OUT", "power", [("U1", "3"), ("C2", "1"), ("C4", "1"), ("R1", "1"), ("J_OUT", "1")]),
        _make_net("GND", "ground", [("J_IN", "2"), ("U1", "2"), ("C1", "2"), ("C2", "2"), ("C3", "2"), ("C4", "2"), ("D1", "2"), ("J_OUT", "2")]),
        _make_net("LED_A", "signal", [("R1", "2"), ("D1", "1")]),
    ]
    constraints = DesignConstraints(
        edge_preferences=[
            EdgePreference(refdes="J_IN", preferred_edge="top"),
            EdgePreference(refdes="J_OUT", preferred_edge="bottom"),
        ],
    )
    return _build_direct_project(
        project_id="gen_g08_narrow_5v_strip",
        name="G08 Narrow 2x8cm 5V Power Strip",
        board_preset="perf_2x8cm",
        components=comps,
        nets=nets,
        constraints=constraints,
    )


def build_g09_lm358_current_source() -> ProjectDocument:
    """G09: LM358 + S8550 adjustable high-side current source with TestPointReq."""
    comps = [
        ComponentInstance(refdes="J_IN", part_def_id="conn_terminal_2p", footprint_id="terminal_2p_5mm", value="12V_IN", role_hint="connector"),
        ComponentInstance(refdes="J_LOAD", part_def_id="conn_terminal_2p", footprint_id="terminal_2p_5mm", value="LOAD_OUT", role_hint="connector"),
        ComponentInstance(refdes="U1", part_def_id="ic_lm358", footprint_id="dip_8_socket", value="LM358", role_hint="opamp"),
        ComponentInstance(refdes="Q1", part_def_id="pnp_s8550", footprint_id="to92_transistor", value="S8550"),
        ComponentInstance(refdes="RV1", part_def_id="trimmer_pot", footprint_id="trimmer_3296", value="10k_ISET"),
        ComponentInstance(refdes="D1", part_def_id="diode_1n4148", footprint_id="axial_diode_do35", value="1N4148"),
        ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="4.7k"),
        ComponentInstance(refdes="R2", part_def_id="res_generic", footprint_id="axial_0.25w", value="10"),
        ComponentInstance(refdes="R3", part_def_id="res_generic", footprint_id="axial_0.25w", value="1k"),
        ComponentInstance(refdes="R4", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="C1", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap"),
        ComponentInstance(refdes="C2", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="10nF"),
    ]
    nets = [
        _make_net("VCC_12V", "power", [("J_IN", "1"), ("U1", "8"), ("R1", "1"), ("R2", "1"), ("C1", "1")]),
        _make_net("GND", "ground", [("J_IN", "2"), ("J_LOAD", "2"), ("U1", "4"), ("C1", "2"), ("C2", "2"), ("D1", "2"), ("RV1", "3")]),
        _make_net("VREF_TOP", "analog_sensitive", [("R1", "2"), ("D1", "1"), ("RV1", "1")]),
        _make_net("VREF_SET", "analog_sensitive", [("RV1", "2"), ("C2", "1"), ("U1", "5")]),
        _make_net("VREF_BUF", "analog_sensitive", [("U1", "6"), ("U1", "7"), ("U1", "2")]),
        _make_net("VSENSE", "analog_sensitive", [("R2", "2"), ("Q1", "1"), ("R4", "1")]),
        _make_net("VSENSE_IN", "analog_sensitive", [("R4", "2"), ("U1", "3")]),
        _make_net("Q1_DRV", "signal", [("U1", "1"), ("R3", "1")]),
        _make_net("Q1_BASE", "signal", [("R3", "2"), ("Q1", "2")]),
        _make_net("LOAD_POS", "power", [("Q1", "3"), ("J_LOAD", "1")]),
    ]
    constraints = DesignConstraints(
        proximity_rules=[
            ProximityRule(source_refdes="C1", target_refdes="U1", target_pins=["4", "8"], max_manhattan_dist=4),
        ],
        edge_preferences=[
            EdgePreference(refdes="J_IN", preferred_edge="left"),
            EdgePreference(refdes="J_LOAD", preferred_edge="right"),
        ],
        test_points=[TestPointReq(net_id="VSENSE", label="TP_ISENSE", require_adjacent_gnd=True)],
    )
    return _build_direct_project(
        project_id="gen_g09_lm358_cc_source",
        name="G09 LM358+S8550 Adjustable Current Source",
        board_preset="perf_5x7cm",
        components=comps,
        nets=nets,
        constraints=constraints,
    )


# ---------------------------------------------------------------------------
# Domain 4: MCU / Module (G10..G12)
# ---------------------------------------------------------------------------


def build_g10_stm32_minimal_system() -> ProjectDocument:
    """G10: STM32 BluePill minimal system + 2 buttons + 2 LEDs + UART mated_plug header."""
    comps = [
        ComponentInstance(refdes="U1", part_def_id="mod_stm32_bluepill", footprint_id="mod_stm32_bluepill", value="STM32F103C8T6", role_hint="mcu"),
        ComponentInstance(refdes="SW1", part_def_id="switch_tact", footprint_id="tact_switch_6x6", value="KEY_1", nc_pins=["2", "3"]),
        ComponentInstance(refdes="SW2", part_def_id="switch_tact", footprint_id="tact_switch_6x6", value="KEY_2", nc_pins=["2", "3"]),
        ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R2", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R3", part_def_id="res_generic", footprint_id="axial_0.25w", value="470"),
        ComponentInstance(refdes="R4", part_def_id="res_generic", footprint_id="axial_0.25w", value="470"),
        ComponentInstance(refdes="D1", part_def_id="led_generic", footprint_id="led_5mm", value="LED_RUN"),
        ComponentInstance(refdes="D2", part_def_id="led_generic", footprint_id="led_5mm", value="LED_ERR"),
        ComponentInstance(refdes="C1", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap"),
        ComponentInstance(refdes="C2", part_def_id="cap_electrolytic", footprint_id="radial_cap_elec_5mm", value="10uF", role_hint="decoupling_cap"),
        ComponentInstance(
            refdes="J_UART",
            part_def_id="conn_header_4p",
            footprint_id="header_1x4",
            value="UART_DL",
            role_hint="connector",
            header_interface_mode="mated_plug",
        ),
    ]
    nets = [
        _make_net("V3V3", "power", [("U1", "20"), ("J_UART", "1"), ("R1", "1"), ("R2", "1"), ("C1", "1"), ("C2", "1")]),
        _make_net("GND", "ground", [("U1", "18"), ("U1", "19"), ("U1", "39"), ("J_UART", "2"), ("SW1", "4"), ("SW2", "4"), ("D1", "2"), ("D2", "2"), ("C1", "2"), ("C2", "2")]),
        _make_net("KEY1_SIG", "digital", [("U1", "5"), ("R1", "2"), ("SW1", "1")]),
        _make_net("KEY2_SIG", "digital", [("U1", "6"), ("R2", "2"), ("SW2", "1")]),
        _make_net("LED1_DRV", "digital", [("U1", "7"), ("R3", "1")]),
        _make_net("LED1_A", "signal", [("R3", "2"), ("D1", "1")]),
        _make_net("LED2_DRV", "digital", [("U1", "8"), ("R4", "1")]),
        _make_net("LED2_A", "signal", [("R4", "2"), ("D2", "1")]),
        _make_net("UART_TX", "digital", [("U1", "26"), ("J_UART", "3")]),
        _make_net("UART_RX", "digital", [("U1", "27"), ("J_UART", "4")]),
    ]
    constraints = DesignConstraints(
        edge_preferences=[EdgePreference(refdes="J_UART", preferred_edge="right")],
    )
    return _build_direct_project(
        project_id="gen_g10_stm32_minsys",
        name="G10 STM32 BluePill Minimal System",
        board_preset="perf_7x9cm",
        components=comps,
        nets=nets,
        constraints=constraints,
    )


def build_g11_ads1115_adc_frontend() -> ProjectDocument:
    """G11: AMS1117 + ADS1115 16-bit ADC front-end with RC filters, I2C mated_plug, bare analog headers."""
    comps = [
        ComponentInstance(refdes="U1", part_def_id="reg_ams1117", footprint_id="mod_buck_ams1117", value="AMS1117-3.3", role_hint="power_reg"),
        ComponentInstance(refdes="MOD1", part_def_id="mod_ads1115", footprint_id="mod_adc_ads1115", value="ADS1115", role_hint="module"),
        ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="4.7k"),
        ComponentInstance(refdes="R2", part_def_id="res_generic", footprint_id="axial_0.25w", value="4.7k"),
        ComponentInstance(refdes="R3", part_def_id="res_generic", footprint_id="axial_0.25w", value="1k"),
        ComponentInstance(refdes="R4", part_def_id="res_generic", footprint_id="axial_0.25w", value="1k"),
        ComponentInstance(refdes="C1", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF"),
        ComponentInstance(refdes="C2", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF"),
        ComponentInstance(refdes="C3", part_def_id="cap_electrolytic", footprint_id="radial_cap_elec_5mm", value="47uF"),
        ComponentInstance(refdes="C4", part_def_id="cap_electrolytic", footprint_id="radial_cap_elec_5mm", value="47uF"),
        ComponentInstance(refdes="C5", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap"),
        ComponentInstance(
            refdes="J_I2C",
            part_def_id="conn_header_4p",
            footprint_id="header_1x4",
            value="I2C_HOST",
            role_hint="connector",
            header_interface_mode="mated_plug",
        ),
        ComponentInstance(
            refdes="J_AIN0",
            part_def_id="conn_header_1p",
            footprint_id="header_1x1",
            value="AIN0_IN",
            role_hint="connector",
            header_interface_mode="bare_clip",
            header_group_id="grp_ain",
        ),
        ComponentInstance(
            refdes="J_AIN1",
            part_def_id="conn_header_1p",
            footprint_id="header_1x1",
            value="AIN1_IN",
            role_hint="connector",
            header_interface_mode="bare_clip",
            header_group_id="grp_ain",
        ),
    ]
    nets = [
        _make_net("V5_IN", "power", [("J_I2C", "1"), ("U1", "1"), ("C3", "1")]),
        _make_net("V3V3", "power", [("U1", "3"), ("MOD1", "1"), ("R1", "1"), ("R2", "1"), ("C4", "1"), ("C5", "1")]),
        _make_net("GND", "ground", [("J_I2C", "2"), ("U1", "2"), ("MOD1", "2"), ("MOD1", "5"), ("C1", "2"), ("C2", "2"), ("C3", "2"), ("C4", "2"), ("C5", "2")]),
        _make_net("I2C_SCL", "digital", [("J_I2C", "3"), ("MOD1", "3"), ("R1", "2")]),
        _make_net("I2C_SDA", "digital", [("J_I2C", "4"), ("MOD1", "4"), ("R2", "2")]),
        _make_net("AIN0_RAW", "analog_sensitive", [("J_AIN0", "1"), ("R3", "1")]),
        _make_net("AIN0_FILT", "analog_sensitive", [("R3", "2"), ("C1", "1"), ("MOD1", "7")]),
        _make_net("AIN1_RAW", "analog_sensitive", [("J_AIN1", "1"), ("R4", "1")]),
        _make_net("AIN1_FILT", "analog_sensitive", [("R4", "2"), ("C2", "1"), ("MOD1", "8")]),
    ]
    constraints = DesignConstraints(
        edge_preferences=[
            EdgePreference(refdes="J_I2C", preferred_edge="right"),
            EdgePreference(refdes="J_AIN0", preferred_edge="left"),
            EdgePreference(refdes="J_AIN1", preferred_edge="left"),
        ],
    )
    return _build_direct_project(
        project_id="gen_g11_ads1115_frontend",
        name="G11 AMS1117+ADS1115 16-bit ADC Front-End",
        board_preset="perf_7x9cm",
        components=comps,
        nets=nets,
        constraints=constraints,
    )


def build_g12_stm32_oled_csv() -> ProjectDocument:
    """G12: STM32 + OLED + AMS1117 + 2 switches + BJT load driver via dual CSV ingestion."""
    components_csv = "\n".join(
        [
            "refdes,part_def_id,footprint_id,value,role_hint,nc_pins,header_interface_mode",
            "U1,mod_stm32_bluepill,mod_stm32_bluepill,STM32F103C8T6,mcu,,bare_clip",
            "MOD1,mod_oled_i2c,mod_oled_096_4p,OLED_0.96,module,,bare_clip",
            "REG1,reg_ams1117,mod_buck_ams1117,AMS1117-3.3,power_reg,,bare_clip",
            "SW1,switch_tact,tact_switch_6x6,KEY_UP,generic,2;3,bare_clip",
            "SW2,switch_tact,tact_switch_6x6,KEY_DN,generic,2;3,bare_clip",
            "Q1,npn_s8050,to92_transistor,S8050,generic,,bare_clip",
            "D1,led_generic,led_5mm,LED_PWR,generic,,bare_clip",
            "D2,led_generic,led_5mm,LED_LOAD,generic,,bare_clip",
            "R1,res_generic,axial_0.25w,4.7k,generic,,bare_clip",
            "R2,res_generic,axial_0.25w,4.7k,generic,,bare_clip",
            "R3,res_generic,axial_0.25w,10k,generic,,bare_clip",
            "R4,res_generic,axial_0.25w,10k,generic,,bare_clip",
            "R5,res_generic,axial_0.25w,2.2k,generic,,bare_clip",
            "R6,res_generic,axial_0.25w,470,generic,,bare_clip",
            "R7,res_generic,axial_0.25w,330,generic,,bare_clip",
            "C1,cap_electrolytic,radial_cap_elec_5mm,47uF,decoupling_cap,,bare_clip",
            "C2,cap_electrolytic,radial_cap_elec_5mm,47uF,decoupling_cap,,bare_clip",
            "C3,cap_ceramic,radial_cap_ceramic,100nF,decoupling_cap,,bare_clip",
            "J_PWR,conn_terminal_2p,terminal_2p_5mm,5V_IN,connector,,bare_clip",
            "J_UART,conn_header_4p,header_1x4,UART_DBG,connector,,mated_plug",
        ]
    )
    nets_csv = "\n".join(
        [
            "net_id,name,net_class,nodes",
            "V5_IN,V5_IN,power,J_PWR.1;REG1.1;U1.38;C1.1;R7.1",
            "V3V3,V3V3,power,REG1.3;U1.20;MOD1.2;J_UART.1;R1.1;R2.1;R3.1;R4.1;R6.1;C2.1;C3.1",
            "GND,GND,ground,J_PWR.2;REG1.2;U1.18;U1.19;U1.39;MOD1.1;J_UART.2;SW1.4;SW2.4;Q1.1;D1.2;C1.2;C2.2;C3.2",
            "I2C_SCL,I2C_SCL,digital,U1.34;MOD1.3;R1.2",
            "I2C_SDA,I2C_SDA,digital,U1.35;MOD1.4;R2.2",
            "KEY_UP_N,KEY_UP_N,digital,U1.5;R3.2;SW1.1",
            "KEY_DN_N,KEY_DN_N,digital,U1.6;R4.2;SW2.1",
            "LOAD_DRV,LOAD_DRV,digital,U1.7;R5.1",
            "Q1_BASE,Q1_BASE,signal,R5.2;Q1.2",
            "LED_PWR_A,LED_PWR_A,signal,R6.2;D1.1",
            "LED_LOAD_A,LED_LOAD_A,signal,R7.2;D2.1",
            "LED_LOAD_K,LED_LOAD_K,signal,D2.2;Q1.3",
            "UART_TX,UART_TX,digital,U1.26;J_UART.3",
            "UART_RX,UART_RX,digital,U1.27;J_UART.4",
        ]
    )
    ing = import_csv_netlist(components_csv, nets_csv, mated_plug_refdes={"J_UART"})
    ing.netlist = _confirm_verified_preserving_uncertains(ing.netlist)
    constraints = DesignConstraints(
        edge_preferences=[
            EdgePreference(refdes="J_PWR", preferred_edge="left"),
            EdgePreference(refdes="J_UART", preferred_edge="right"),
        ],
    )
    return build_project_document(
        ing,
        board=get_board_preset("perf_9x15cm"),
        name="G12 STM32+OLED+Load Driver (CSV)",
        project_id="gen_g12_stm32_oled_csv",
        constraints=constraints,
    )


# ---------------------------------------------------------------------------
# Domain 5: Mixed-Signal (G13..G15)
# ---------------------------------------------------------------------------


def build_g13_mixed_signal_nettie() -> ProjectDocument:
    """G13: LM358 conditioning + ADS1115 + 0-ohm AGND/DGND NetTie + AMS1117 + TestPointReq."""
    ana_spec = ElectricalSpec(sensitivity="high", min_clearance_mm=0.5, attribute_source="user_defined")
    comps = [
        ComponentInstance(refdes="U1", part_def_id="ic_lm358", footprint_id="dip_8_socket", value="LM358", role_hint="opamp"),
        ComponentInstance(refdes="MOD1", part_def_id="mod_ads1115", footprint_id="mod_adc_ads1115", value="ADS1115", role_hint="module"),
        ComponentInstance(refdes="REG1", part_def_id="reg_ams1117", footprint_id="mod_buck_ams1117", value="AMS1117-3.3", role_hint="power_reg"),
        ComponentInstance(refdes="R0", part_def_id="res_zero_ohm_bridge", footprint_id="axial_0.25w", value="0R"),
        ComponentInstance(refdes="J_PWR", part_def_id="conn_terminal_2p", footprint_id="terminal_2p_5mm", value="5V_IN", role_hint="connector"),
        ComponentInstance(
            refdes="J_I2C",
            part_def_id="conn_header_4p",
            footprint_id="header_1x4",
            value="I2C_OUT",
            role_hint="connector",
            header_interface_mode="mated_plug",
        ),
        ComponentInstance(
            refdes="J_SENS",
            part_def_id="conn_header_1p",
            footprint_id="header_1x1",
            value="SENS_IN",
            role_hint="connector",
            header_interface_mode="bare_clip",
        ),
        ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R2", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R3", part_def_id="res_generic", footprint_id="axial_0.25w", value="20k"),
        ComponentInstance(refdes="R4", part_def_id="res_generic", footprint_id="axial_0.25w", value="1k"),
        ComponentInstance(refdes="R5", part_def_id="res_generic", footprint_id="axial_0.25w", value="4.7k"),
        ComponentInstance(refdes="R6", part_def_id="res_generic", footprint_id="axial_0.25w", value="4.7k"),
        ComponentInstance(refdes="C1", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap"),
        ComponentInstance(refdes="C2", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap"),
        ComponentInstance(refdes="C3", part_def_id="cap_electrolytic", footprint_id="radial_cap_elec_5mm", value="10uF", role_hint="decoupling_cap"),
        ComponentInstance(refdes="C4", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="10nF"),
    ]
    nets = [
        _make_net("V5_IN", "power", [("J_PWR", "1"), ("U1", "8"), ("REG1", "1"), ("C1", "1")]),
        _make_net("V3V3_DIG", "power", [("REG1", "3"), ("MOD1", "1"), ("J_I2C", "1"), ("R5", "1"), ("R6", "1"), ("C2", "1"), ("C3", "1")]),
        _make_net("AGND", "ground", [("J_PWR", "2"), ("U1", "4"), ("R2", "2"), ("C1", "2"), ("C4", "2"), ("R0", "1")]),
        _make_net("DGND", "ground", [("REG1", "2"), ("MOD1", "2"), ("MOD1", "5"), ("J_I2C", "2"), ("C2", "2"), ("C3", "2"), ("R0", "2")]),
        _make_net("SENS_RAW", "analog_sensitive", [("J_SENS", "1"), ("R1", "1")], ana_spec),
        _make_net("U1A_INP", "analog_sensitive", [("R1", "2"), ("U1", "3")], ana_spec),
        _make_net("U1A_INN", "analog_sensitive", [("U1", "2"), ("R2", "1"), ("R3", "1")], ana_spec),
        _make_net("U1A_OUT", "analog_sensitive", [("U1", "1"), ("R3", "2"), ("R4", "1")], ana_spec),
        _make_net("U1B_INP", "analog_sensitive", [("R4", "2"), ("C4", "1"), ("U1", "5")], ana_spec),
        _make_net("ADC_A0", "analog_sensitive", [("U1", "6"), ("U1", "7"), ("MOD1", "7")], ana_spec),
        _make_net("I2C_SCL", "digital", [("MOD1", "3"), ("J_I2C", "3"), ("R5", "2")]),
        _make_net("I2C_SDA", "digital", [("MOD1", "4"), ("J_I2C", "4"), ("R6", "2")]),
    ]
    net_ties = [
        NetTieDef(
            tie_id="tie_agnd_dgnd",
            connected_nets=["AGND", "DGND"],
            implementation="zero_ohm_resistor",
            bound_resistor_refdes="R0",
            confirmed_by_user=True,
        )
    ]
    constraints = DesignConstraints(
        functional_groups=[
            FunctionalGroup(group_id="grp_ana", name="Analog Frontend", domain="analog", member_refdes=["U1", "R1", "R2", "R3", "R4", "C1", "C4"]),
            FunctionalGroup(group_id="grp_dig", name="Digital ADC", domain="digital", member_refdes=["MOD1", "REG1", "R5", "R6", "C2", "C3"]),
        ],
        isolation_rules=[IsolationRule(group_a_id="grp_ana", group_b_id="grp_dig", min_gap_grids=2)],
        grounding_rules=[GroundingRule(topology="single_point_connection", ground_nets=["AGND", "DGND"])],
        edge_preferences=[
            EdgePreference(refdes="J_SENS", preferred_edge="left"),
            EdgePreference(refdes="J_I2C", preferred_edge="right"),
        ],
        test_points=[TestPointReq(net_id="ADC_A0", label="TP_ADC_A0", require_adjacent_gnd=False)],
    )
    return _build_direct_project(
        project_id="gen_g13_mixed_nettie",
        name="G13 LM358+ADS1115 Single-Point NetTie",
        board_preset="perf_7x9cm",
        components=comps,
        nets=nets,
        net_ties=net_ties,
        constraints=constraints,
    )


def build_g14_sma_pulse_counter() -> ProjectDocument:
    """G14: SMA -> LM311 comparator -> NE555 pulse shaper -> STM32 counter input."""
    comps = [
        ComponentInstance(refdes="J_SMA", part_def_id="conn_sma", footprint_id="sma_edge_th", value="RF_PULSE_IN", role_hint="connector"),
        ComponentInstance(refdes="U1", part_def_id="ic_lm311", footprint_id="dip_8_socket", value="LM311", role_hint="opamp", nc_pins=["5", "6"]),
        ComponentInstance(refdes="U2", part_def_id="ic_ne555", footprint_id="dip_8_socket", value="NE555"),
        ComponentInstance(refdes="U3", part_def_id="mod_stm32_bluepill", footprint_id="mod_stm32_bluepill", value="STM32F103C8T6", role_hint="mcu"),
        ComponentInstance(refdes="J_PWR", part_def_id="conn_terminal_2p", footprint_id="terminal_2p_5mm", value="5V_IN", role_hint="connector"),
        ComponentInstance(refdes="RV1", part_def_id="trimmer_pot", footprint_id="trimmer_3296", value="10k_THRESH"),
        ComponentInstance(refdes="D1", part_def_id="diode_1n4148", footprint_id="axial_diode_do35", value="1N4148"),
        ComponentInstance(refdes="D2", part_def_id="diode_1n4148", footprint_id="axial_diode_do35", value="1N4148"),
        ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="1k"),
        ComponentInstance(refdes="R2", part_def_id="res_generic", footprint_id="axial_0.25w", value="4.7k"),
        ComponentInstance(refdes="R3", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R4", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R5", part_def_id="res_generic", footprint_id="axial_0.25w", value="18k"),
        ComponentInstance(refdes="C1", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap"),
        ComponentInstance(refdes="C2", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap"),
        ComponentInstance(refdes="C3", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="10nF"),
        ComponentInstance(refdes="C4", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="10nF"),
        ComponentInstance(refdes="C5", part_def_id="cap_electrolytic", footprint_id="radial_cap_elec_5mm", value="47uF", role_hint="decoupling_cap"),
    ]
    nets = [
        _make_net("VCC_5V", "power", [("J_PWR", "1"), ("U1", "8"), ("U2", "8"), ("U2", "4"), ("U3", "38"), ("RV1", "1"), ("D1", "2"), ("R2", "1"), ("R3", "1"), ("C1", "1"), ("C2", "1"), ("C5", "1")]),
        _make_net(
            "GND",
            "ground",
            [
                ("J_PWR", "2"),
                ("J_SMA", "2"),
                ("J_SMA", "3"),
                ("J_SMA", "4"),
                ("J_SMA", "5"),
                ("U1", "1"),
                ("U1", "4"),
                ("U2", "1"),
                ("U3", "18"),
                ("U3", "19"),
                ("U3", "39"),
                ("RV1", "3"),
                ("D2", "1"),
                ("R5", "2"),
                ("C1", "2"),
                ("C2", "2"),
                ("C3", "2"),
                ("C4", "2"),
                ("C5", "2"),
            ],
        ),
        _make_net("SMA_IN", "high_freq", [("J_SMA", "1"), ("R1", "1")]),
        _make_net("IN_CLAMP", "high_freq", [("R1", "2"), ("D1", "1"), ("D2", "2"), ("U1", "2")]),
        _make_net("COMP_THRESH", "analog_sensitive", [("RV1", "2"), ("U1", "3")]),
        _make_net("TRIG_PULSE", "digital", [("U1", "7"), ("R2", "2"), ("U2", "2")]),
        _make_net("CTRL_555", "analog_sensitive", [("U2", "5"), ("C3", "1")]),
        _make_net("TIMING_555", "signal", [("R3", "2"), ("U2", "6"), ("U2", "7"), ("C4", "1")]),
        _make_net("PULSE_555", "digital", [("U2", "3"), ("R4", "1")]),
        _make_net("MCU_CNT_IN", "digital", [("R4", "2"), ("R5", "1"), ("U3", "5")]),
    ]
    constraints = DesignConstraints(
        proximity_rules=[
            ProximityRule(source_refdes="C1", target_refdes="U1", target_pins=["4", "8"], max_manhattan_dist=4),
            ProximityRule(source_refdes="C2", target_refdes="U2", target_pins=["1", "8"], max_manhattan_dist=4),
        ],
        edge_preferences=[
            EdgePreference(refdes="J_SMA", preferred_edge="left"),
            EdgePreference(refdes="J_PWR", preferred_edge="bottom"),
        ],
        test_points=[TestPointReq(net_id="PULSE_555", label="TP_PULSE", require_adjacent_gnd=True)],
    )
    return _build_direct_project(
        project_id="gen_g14_sma_pulse_cnt",
        name="G14 SMA+LM311+NE555+STM32 Pulse Counter",
        board_preset="perf_9x15cm",
        components=comps,
        nets=nets,
        constraints=constraints,
    )


def build_g15_lm324_oled_dual_psu() -> ProjectDocument:
    """G15: LM324 dual-channel conditioning + OLED + 7805/AMS1117 dual-stage power."""
    comps = [
        ComponentInstance(refdes="J_PWR", part_def_id="conn_terminal_2p", footprint_id="terminal_2p_5mm", value="12V_IN", role_hint="connector"),
        ComponentInstance(refdes="REG1", part_def_id="reg_7805", footprint_id="to220_vertical", value="LM7805", role_hint="power_reg"),
        ComponentInstance(refdes="REG2", part_def_id="reg_ams1117", footprint_id="mod_buck_ams1117", value="AMS1117-3.3", role_hint="power_reg"),
        ComponentInstance(
            refdes="U1",
            part_def_id="ic_lm324",
            footprint_id="dip_14_socket",
            value="LM324",
            role_hint="opamp",
            nc_pins=["8", "9", "10", "12", "13", "14"],
        ),
        ComponentInstance(refdes="MOD1", part_def_id="mod_oled_i2c", footprint_id="mod_oled_096_4p", value="OLED_0.96", role_hint="module"),
        ComponentInstance(
            refdes="J_I2C",
            part_def_id="conn_header_4p",
            footprint_id="header_1x4",
            value="I2C_BUS",
            role_hint="connector",
            header_interface_mode="mated_plug",
        ),
        ComponentInstance(
            refdes="J_CH1",
            part_def_id="conn_header_1p",
            footprint_id="header_1x1",
            value="CH1_IN",
            role_hint="connector",
            header_interface_mode="bare_clip",
            header_group_id="grp_ch_in",
        ),
        ComponentInstance(
            refdes="J_CH2",
            part_def_id="conn_header_1p",
            footprint_id="header_1x1",
            value="CH2_IN",
            role_hint="connector",
            header_interface_mode="bare_clip",
            header_group_id="grp_ch_in",
        ),
        ComponentInstance(
            refdes="J_OUT1",
            part_def_id="conn_header_1p",
            footprint_id="header_1x1",
            value="CH1_OUT",
            role_hint="connector",
            header_interface_mode="bare_clip",
            header_group_id="grp_ch_out",
        ),
        ComponentInstance(
            refdes="J_OUT2",
            part_def_id="conn_header_1p",
            footprint_id="header_1x1",
            value="CH2_OUT",
            role_hint="connector",
            header_interface_mode="bare_clip",
            header_group_id="grp_ch_out",
        ),
        ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R2", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R3", part_def_id="res_generic", footprint_id="axial_0.25w", value="20k"),
        ComponentInstance(refdes="R4", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R5", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R6", part_def_id="res_generic", footprint_id="axial_0.25w", value="20k"),
        ComponentInstance(refdes="C1", part_def_id="cap_electrolytic", footprint_id="radial_cap_elec_5mm", value="47uF"),
        ComponentInstance(refdes="C2", part_def_id="cap_electrolytic", footprint_id="radial_cap_elec_5mm", value="47uF"),
        ComponentInstance(refdes="C3", part_def_id="cap_electrolytic", footprint_id="radial_cap_elec_5mm", value="47uF"),
        ComponentInstance(refdes="C4", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap"),
        ComponentInstance(refdes="C5", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF", role_hint="decoupling_cap"),
    ]
    nets = [
        _make_net("V12_IN", "power", [("J_PWR", "1"), ("REG1", "1"), ("C1", "1")]),
        _make_net("V5_RAIL", "power", [("REG1", "3"), ("REG2", "1"), ("U1", "4"), ("C2", "1"), ("C4", "1")]),
        _make_net("V3V3_RAIL", "power", [("REG2", "3"), ("MOD1", "2"), ("J_I2C", "1"), ("C3", "1"), ("C5", "1")]),
        _make_net(
            "GND",
            "ground",
            [
                ("J_PWR", "2"),
                ("REG1", "2"),
                ("REG2", "2"),
                ("U1", "11"),
                ("MOD1", "1"),
                ("J_I2C", "2"),
                ("R2", "2"),
                ("R5", "2"),
                ("C1", "2"),
                ("C2", "2"),
                ("C3", "2"),
                ("C4", "2"),
                ("C5", "2"),
            ],
        ),
        _make_net("CH1_IN", "analog_sensitive", [("J_CH1", "1"), ("R1", "1")]),
        _make_net("U1A_INP", "analog_sensitive", [("R1", "2"), ("U1", "3")]),
        _make_net("U1A_INN", "analog_sensitive", [("U1", "2"), ("R2", "1"), ("R3", "1")]),
        _make_net("CH1_OUT", "analog_sensitive", [("U1", "1"), ("R3", "2"), ("J_OUT1", "1")]),
        _make_net("CH2_IN", "analog_sensitive", [("J_CH2", "1"), ("R4", "1")]),
        _make_net("U1B_INP", "analog_sensitive", [("R4", "2"), ("U1", "5")]),
        _make_net("U1B_INN", "analog_sensitive", [("U1", "6"), ("R5", "1"), ("R6", "1")]),
        _make_net("CH2_OUT", "analog_sensitive", [("U1", "7"), ("R6", "2"), ("J_OUT2", "1")]),
        _make_net("I2C_SCL", "digital", [("MOD1", "3"), ("J_I2C", "3")]),
        _make_net("I2C_SDA", "digital", [("MOD1", "4"), ("J_I2C", "4")]),
    ]
    constraints = DesignConstraints(
        proximity_rules=[
            ProximityRule(source_refdes="C4", target_refdes="U1", target_pins=["4", "11"], max_manhattan_dist=4),
        ],
        edge_preferences=[
            EdgePreference(refdes="J_PWR", preferred_edge="bottom"),
            EdgePreference(refdes="J_CH1", preferred_edge="left"),
            EdgePreference(refdes="J_CH2", preferred_edge="left"),
            EdgePreference(refdes="J_OUT1", preferred_edge="right"),
            EdgePreference(refdes="J_OUT2", preferred_edge="right"),
            EdgePreference(refdes="J_I2C", preferred_edge="top"),
        ],
    )
    return _build_direct_project(
        project_id="gen_g15_lm324_oled_psu",
        name="G15 LM324+OLED Dual-Stage PSU",
        board_preset="perf_7x9cm",
        components=comps,
        nets=nets,
        constraints=constraints,
    )


GENERALIZATION_CASES: list[GeneralizationCase] = [
    GeneralizationCase("G01", "analog", "perf_5x7cm", "json", "Single-BJT Common-Emitter AC Amplifier", build_g01_ce_amplifier),
    GeneralizationCase("G02", "analog", "perf_7x9cm", "direct", "LM324 Window Comparator + Dual LEDs", build_g02_lm324_window_comparator),
    GeneralizationCase("G03", "analog", "perf_7x9cm", "direct", "NE5532 2nd-Order Active Filter Audio Preamp", build_g03_ne5532_audio_preamp),
    GeneralizationCase("G04", "digital", "perf_5x7cm", "direct", "Dual-S8050 Discrete Astable Multivibrator", build_g04_bjt_astable_multivibrator),
    GeneralizationCase("G05", "digital", "perf_5x7cm", "direct", "NE555 Monostable Tactile Button Delay", build_g05_ne555_monostable_delay),
    GeneralizationCase("G06", "digital", "perf_5x7cm", "kicad", "LM311 Shaper + S8050/S8550 Push-Pull", build_g06_lm311_pushpull_kicad),
    GeneralizationCase("G07", "power", "perf_5x7cm", "json", "LM7805 + AMS1117 Dual-Stage Linear PSU", build_g07_dual_stage_ldo_json),
    GeneralizationCase("G08", "power", "perf_2x8cm", "direct", "Portable 2x8cm 5V Regulated Power Strip", build_g08_narrow_5v_strip),
    GeneralizationCase("G09", "power", "perf_5x7cm", "direct", "LM358 + S8550 Adjustable Current Source", build_g09_lm358_current_source),
    GeneralizationCase("G10", "mcu", "perf_7x9cm", "direct", "STM32 BluePill Minimal System", build_g10_stm32_minimal_system),
    GeneralizationCase("G11", "mcu", "perf_7x9cm", "direct", "AMS1117 + ADS1115 16-bit ADC Front-End", build_g11_ads1115_adc_frontend),
    GeneralizationCase("G12", "mcu", "perf_9x15cm", "csv", "STM32 + OLED + AMS1117 + Load Driver", build_g12_stm32_oled_csv),
    GeneralizationCase("G13", "mixed_signal", "perf_7x9cm", "direct", "LM358 + ADS1115 + 0-Ohm AGND/DGND NetTie", build_g13_mixed_signal_nettie),
    GeneralizationCase("G14", "mixed_signal", "perf_9x15cm", "direct", "SMA + LM311 + NE555 + STM32 Pulse Counter", build_g14_sma_pulse_counter),
    GeneralizationCase("G15", "mixed_signal", "perf_7x9cm", "direct", "LM324 Dual-Ch + OLED + Dual-Stage PSU", build_g15_lm324_oled_dual_psu),
]
