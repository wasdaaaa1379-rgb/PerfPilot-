"""Pure logical PartDefinition library (strictly decoupled from physical FootprintDef)."""

from __future__ import annotations

from perfpilot.library.footprints import FOOTPRINT_LIBRARY, get_footprint
from perfpilot.models.netlist import CanonicalNetlist
from perfpilot.models.parts import (
    ElectricalRatings,
    FootprintDef,
    LogicalPinDef,
    PartDefinition,
    SubunitDef,
    SubunitSwapGroup,
)


def _make_header_part(n_pins: int) -> PartDefinition:
    return PartDefinition(
        part_def_id=f"conn_header_{n_pins}p",
        name=f"Pin Header 1x{n_pins}",
        part_family="connector",
        pins=[
            LogicalPinDef(logical_pin=str(i + 1), pin_name=f"P{i + 1}", electrical_type="passive")
            for i in range(n_pins)
        ],
        is_polarized=False,
        compatible_footprint_ids=[f"header_1x{n_pins}"],
    )


def _build_part_library() -> dict[str, PartDefinition]:
    stm32_pins = [
        LogicalPinDef(logical_pin="18", pin_name="GND1", electrical_type="ground"),
        LogicalPinDef(logical_pin="19", pin_name="GND2", electrical_type="ground"),
        LogicalPinDef(logical_pin="20", pin_name="3V3", electrical_type="power"),
        LogicalPinDef(logical_pin="38", pin_name="5V", electrical_type="power"),
        LogicalPinDef(logical_pin="39", pin_name="GND3", electrical_type="ground"),
        LogicalPinDef(logical_pin="40", pin_name="3V3_2", electrical_type="power"),
    ]
    stm32_pin_names = {
        "1": "VBAT",
        "2": "PC13",
        "3": "PC14",
        "4": "PC15",
        "5": "PA0",
        "6": "PA1",
        "7": "PA2",
        "8": "PA3",
        "9": "PA4",
        "10": "PA5",
        "11": "PA6",
        "12": "PA7",
        "13": "PB0",
        "14": "PB1",
        "15": "PB10",
        "16": "PB11",
        "17": "NRST",
        "21": "PB12",
        "22": "PB13",
        "23": "PB14",
        "24": "PB15",
        "25": "PA8",
        "26": "PA9",
        "27": "PA10",
        "28": "PA11",
        "29": "PA12",
        "30": "PA15",
        "31": "PB3",
        "32": "PB4",
        "33": "PB5",
        "34": "PB6",
        "35": "PB7",
        "36": "PB8",
        "37": "PB9",
    }
    special_pins = {p.logical_pin for p in stm32_pins}
    for i in range(1, 41):
        pid = str(i)
        if pid not in special_pins:
            stm32_pins.append(
                LogicalPinDef(
                    logical_pin=pid,
                    pin_name=stm32_pin_names.get(pid, f"IO_{pid}"),
                    electrical_type="passive",
                )
            )
    stm32_pins.sort(key=lambda p: int(p.logical_pin))

    ads1115_names = ["VDD", "GND", "SCL", "SDA", "ADDR", "ALRT", "A0", "A1", "A2", "A3"]
    ads1115_types = [
        "power",
        "ground",
        "input",
        "passive",
        "input",
        "output",
        "input",
        "input",
        "input",
        "input",
    ]

    parts: list[PartDefinition] = [
        PartDefinition(
            part_def_id="res_generic",
            name="Generic Resistor",
            part_family="resistor",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="P1", electrical_type="passive"),
                LogicalPinDef(logical_pin="2", pin_name="P2", electrical_type="passive"),
            ],
            is_polarized=False,
            swappable_pin_groups=[["1", "2"]],
            default_electrical_ratings=ElectricalRatings(max_voltage_v=250.0, max_power_mw=250.0),
            compatible_footprint_ids=["axial_0.25w"],
        ),
        PartDefinition(
            part_def_id="res_zero_ohm_bridge",
            name="0-Ohm NetTie Bridge Resistor",
            part_family="resistor",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="P1", electrical_type="passive"),
                LogicalPinDef(logical_pin="2", pin_name="P2", electrical_type="passive"),
            ],
            is_polarized=False,
            swappable_pin_groups=[["1", "2"]],
            default_electrical_ratings=ElectricalRatings(max_current_ma=2000.0),
            compatible_footprint_ids=["axial_0.25w"],
        ),
        PartDefinition(
            part_def_id="cap_ceramic",
            name="Ceramic Capacitor",
            part_family="capacitor",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="P1", electrical_type="passive"),
                LogicalPinDef(logical_pin="2", pin_name="P2", electrical_type="passive"),
            ],
            is_polarized=False,
            swappable_pin_groups=[["1", "2"]],
            default_electrical_ratings=ElectricalRatings(max_voltage_v=50.0),
            compatible_footprint_ids=["radial_cap_ceramic"],
        ),
        PartDefinition(
            part_def_id="cap_electrolytic",
            name="Electrolytic Capacitor",
            part_family="capacitor",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="POS", electrical_type="passive"),
                LogicalPinDef(logical_pin="2", pin_name="NEG", electrical_type="passive"),
            ],
            is_polarized=True,
            default_electrical_ratings=ElectricalRatings(max_voltage_v=25.0),
            compatible_footprint_ids=["radial_cap_elec_5mm"],
        ),
        PartDefinition(
            part_def_id="diode_1n4148",
            name="1N4148 Switching Diode",
            part_family="diode",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="A", electrical_type="passive"),
                LogicalPinDef(logical_pin="2", pin_name="K", electrical_type="passive"),
            ],
            is_polarized=True,
            default_electrical_ratings=ElectricalRatings(max_voltage_v=100.0, max_current_ma=200.0),
            compatible_footprint_ids=["axial_diode_do35"],
        ),
        PartDefinition(
            part_def_id="diode_1n4007",
            name="1N4007 Rectifier Diode",
            part_family="diode",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="A", electrical_type="passive"),
                LogicalPinDef(logical_pin="2", pin_name="K", electrical_type="passive"),
            ],
            is_polarized=True,
            default_electrical_ratings=ElectricalRatings(max_voltage_v=1000.0, max_current_ma=1000.0),
            compatible_footprint_ids=["axial_diode_do41", "axial_diode_do35"],
        ),
        PartDefinition(
            part_def_id="diode_1n5819",
            name="1N5819 Schottky Barrier Diode",
            part_family="diode",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="A", electrical_type="passive"),
                LogicalPinDef(logical_pin="2", pin_name="K", electrical_type="passive"),
            ],
            is_polarized=True,
            default_electrical_ratings=ElectricalRatings(max_voltage_v=40.0, max_current_ma=1000.0),
            compatible_footprint_ids=["axial_diode_do41", "axial_diode_do35"],
        ),
        PartDefinition(
            part_def_id="led_generic",
            name="Generic Indicator LED",
            part_family="led",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="A", electrical_type="passive"),
                LogicalPinDef(logical_pin="2", pin_name="K", electrical_type="passive"),
            ],
            is_polarized=True,
            default_electrical_ratings=ElectricalRatings(max_current_ma=20.0),
            compatible_footprint_ids=["led_5mm"],
        ),
        PartDefinition(
            part_def_id="ic_ne5532",
            name="NE5532 Dual Low-Noise Op-Amp",
            part_family="opamp",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="OUTA", electrical_type="output"),
                LogicalPinDef(logical_pin="2", pin_name="INA-", electrical_type="input"),
                LogicalPinDef(logical_pin="3", pin_name="INA+", electrical_type="input"),
                LogicalPinDef(logical_pin="4", pin_name="VEE", electrical_type="power"),
                LogicalPinDef(logical_pin="5", pin_name="INB+", electrical_type="input"),
                LogicalPinDef(logical_pin="6", pin_name="INB-", electrical_type="input"),
                LogicalPinDef(logical_pin="7", pin_name="OUTB", electrical_type="output"),
                LogicalPinDef(logical_pin="8", pin_name="VCC", electrical_type="power"),
            ],
            is_polarized=True,
            swappable_subunits=[
                SubunitSwapGroup(
                    group_id="opamp_ab",
                    shared_fixed_pins=["4", "8"],
                    units=[
                        SubunitDef(unit_id="A", ordered_pins=["1", "2", "3"]),
                        SubunitDef(unit_id="B", ordered_pins=["7", "6", "5"]),
                    ],
                )
            ],
            default_electrical_ratings=ElectricalRatings(max_voltage_v=30.0),
            compatible_footprint_ids=["dip_8_socket", "dip_8_direct"],
        ),
        PartDefinition(
            part_def_id="ic_lm311",
            name="LM311 Voltage Comparator",
            part_family="opamp",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="EMIT", electrical_type="ground"),
                LogicalPinDef(logical_pin="2", pin_name="IN+", electrical_type="input"),
                LogicalPinDef(logical_pin="3", pin_name="IN-", electrical_type="input"),
                LogicalPinDef(logical_pin="4", pin_name="VCC-", electrical_type="power"),
                LogicalPinDef(logical_pin="5", pin_name="BAL", electrical_type="passive"),
                LogicalPinDef(logical_pin="6", pin_name="STRB", electrical_type="passive"),
                LogicalPinDef(logical_pin="7", pin_name="COL_OUT", electrical_type="output"),
                LogicalPinDef(logical_pin="8", pin_name="VCC+", electrical_type="power"),
            ],
            is_polarized=True,
            default_electrical_ratings=ElectricalRatings(max_voltage_v=36.0),
            compatible_footprint_ids=["dip_8_socket", "dip_8_direct"],
        ),
        PartDefinition(
            part_def_id="ic_lm358",
            name="LM358 Dual Operational Amplifier",
            part_family="opamp",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="OUT1", electrical_type="output"),
                LogicalPinDef(logical_pin="2", pin_name="IN1-", electrical_type="input"),
                LogicalPinDef(logical_pin="3", pin_name="IN1+", electrical_type="input"),
                LogicalPinDef(logical_pin="4", pin_name="VCC-", electrical_type="power"),
                LogicalPinDef(logical_pin="5", pin_name="IN2+", electrical_type="input"),
                LogicalPinDef(logical_pin="6", pin_name="IN2-", electrical_type="input"),
                LogicalPinDef(logical_pin="7", pin_name="OUT2", electrical_type="output"),
                LogicalPinDef(logical_pin="8", pin_name="VCC+", electrical_type="power"),
            ],
            is_polarized=True,
            swappable_subunits=[
                SubunitSwapGroup(
                    group_id="opamp_ab",
                    shared_fixed_pins=["4", "8"],
                    units=[
                        SubunitDef(unit_id="A", ordered_pins=["1", "2", "3"]),
                        SubunitDef(unit_id="B", ordered_pins=["7", "6", "5"]),
                    ],
                )
            ],
            default_electrical_ratings=ElectricalRatings(max_voltage_v=32.0),
            compatible_footprint_ids=["dip_8_socket", "dip_8_direct"],
        ),
        PartDefinition(
            part_def_id="ic_opa2140",
            name="OPA2140 / TL082 Precision JFET Dual Op-Amp",
            part_family="opamp",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="1OUT", electrical_type="output"),
                LogicalPinDef(logical_pin="2", pin_name="1IN-", electrical_type="input"),
                LogicalPinDef(logical_pin="3", pin_name="1IN+", electrical_type="input"),
                LogicalPinDef(logical_pin="4", pin_name="VCC-", electrical_type="power"),
                LogicalPinDef(logical_pin="5", pin_name="2IN+", electrical_type="input"),
                LogicalPinDef(logical_pin="6", pin_name="2IN-", electrical_type="input"),
                LogicalPinDef(logical_pin="7", pin_name="2OUT", electrical_type="output"),
                LogicalPinDef(logical_pin="8", pin_name="VCC+", electrical_type="power"),
            ],
            is_polarized=True,
            swappable_subunits=[
                SubunitSwapGroup(
                    group_id="opamp_ab",
                    shared_fixed_pins=["4", "8"],
                    units=[
                        SubunitDef(unit_id="A", ordered_pins=["1", "2", "3"]),
                        SubunitDef(unit_id="B", ordered_pins=["7", "6", "5"]),
                    ],
                )
            ],
            default_electrical_ratings=ElectricalRatings(max_voltage_v=36.0),
            compatible_footprint_ids=["dip_8_socket", "dip_8_direct"],
        ),
        PartDefinition(
            part_def_id="ic_lm324",
            name="LM324 Quad Operational Amplifier",
            part_family="opamp",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="OUT1", electrical_type="output"),
                LogicalPinDef(logical_pin="2", pin_name="IN1-", electrical_type="input"),
                LogicalPinDef(logical_pin="3", pin_name="IN1+", electrical_type="input"),
                LogicalPinDef(logical_pin="4", pin_name="VCC", electrical_type="power"),
                LogicalPinDef(logical_pin="5", pin_name="IN2+", electrical_type="input"),
                LogicalPinDef(logical_pin="6", pin_name="IN2-", electrical_type="input"),
                LogicalPinDef(logical_pin="7", pin_name="OUT2", electrical_type="output"),
                LogicalPinDef(logical_pin="8", pin_name="OUT3", electrical_type="output"),
                LogicalPinDef(logical_pin="9", pin_name="IN3-", electrical_type="input"),
                LogicalPinDef(logical_pin="10", pin_name="IN3+", electrical_type="input"),
                LogicalPinDef(logical_pin="11", pin_name="GND", electrical_type="ground"),
                LogicalPinDef(logical_pin="12", pin_name="IN4+", electrical_type="input"),
                LogicalPinDef(logical_pin="13", pin_name="IN4-", electrical_type="input"),
                LogicalPinDef(logical_pin="14", pin_name="OUT4", electrical_type="output"),
            ],
            is_polarized=True,
            swappable_subunits=[
                SubunitSwapGroup(
                    group_id="opamp_quad",
                    shared_fixed_pins=["4", "11"],
                    units=[
                        SubunitDef(unit_id="A", ordered_pins=["1", "2", "3"]),
                        SubunitDef(unit_id="B", ordered_pins=["7", "6", "5"]),
                        SubunitDef(unit_id="C", ordered_pins=["8", "9", "10"]),
                        SubunitDef(unit_id="D", ordered_pins=["14", "13", "12"]),
                    ],
                )
            ],
            default_electrical_ratings=ElectricalRatings(max_voltage_v=32.0),
            compatible_footprint_ids=["dip_14_socket", "dip_14_direct"],
        ),
        PartDefinition(
            part_def_id="ic_tl072",
            name="TL072 Dual Low-Noise JFET Op-Amp",
            part_family="opamp",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="OUT1", electrical_type="output"),
                LogicalPinDef(logical_pin="2", pin_name="IN1-", electrical_type="input"),
                LogicalPinDef(logical_pin="3", pin_name="IN1+", electrical_type="input"),
                LogicalPinDef(logical_pin="4", pin_name="VCC-", electrical_type="power"),
                LogicalPinDef(logical_pin="5", pin_name="IN2+", electrical_type="input"),
                LogicalPinDef(logical_pin="6", pin_name="IN2-", electrical_type="input"),
                LogicalPinDef(logical_pin="7", pin_name="OUT2", electrical_type="output"),
                LogicalPinDef(logical_pin="8", pin_name="VCC+", electrical_type="power"),
            ],
            is_polarized=True,
            swappable_subunits=[
                SubunitSwapGroup(
                    group_id="opamp_ab",
                    shared_fixed_pins=["4", "8"],
                    units=[
                        SubunitDef(unit_id="A", ordered_pins=["1", "2", "3"]),
                        SubunitDef(unit_id="B", ordered_pins=["7", "6", "5"]),
                    ],
                )
            ],
            default_electrical_ratings=ElectricalRatings(max_voltage_v=36.0),
            compatible_footprint_ids=["dip_8_socket", "dip_8_direct"],
        ),
        PartDefinition(
            part_def_id="ic_lm393",
            name="LM393 Dual Differential Comparator",
            part_family="opamp",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="OUT1", electrical_type="output"),
                LogicalPinDef(logical_pin="2", pin_name="IN1-", electrical_type="input"),
                LogicalPinDef(logical_pin="3", pin_name="IN1+", electrical_type="input"),
                LogicalPinDef(logical_pin="4", pin_name="GND", electrical_type="ground"),
                LogicalPinDef(logical_pin="5", pin_name="IN2+", electrical_type="input"),
                LogicalPinDef(logical_pin="6", pin_name="IN2-", electrical_type="input"),
                LogicalPinDef(logical_pin="7", pin_name="OUT2", electrical_type="output"),
                LogicalPinDef(logical_pin="8", pin_name="VCC", electrical_type="power"),
            ],
            is_polarized=True,
            swappable_subunits=[
                SubunitSwapGroup(
                    group_id="comparator_ab",
                    shared_fixed_pins=["4", "8"],
                    units=[
                        SubunitDef(unit_id="A", ordered_pins=["1", "2", "3"]),
                        SubunitDef(unit_id="B", ordered_pins=["7", "6", "5"]),
                    ],
                )
            ],
            default_electrical_ratings=ElectricalRatings(max_voltage_v=36.0),
            compatible_footprint_ids=["dip_8_socket", "dip_8_direct"],
        ),
        PartDefinition(
            part_def_id="ic_74hc00",
            name="74HC00 Quad 2-Input NAND Gate",
            part_family="logic_ic",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="1A", electrical_type="input"),
                LogicalPinDef(logical_pin="2", pin_name="1B", electrical_type="input"),
                LogicalPinDef(logical_pin="3", pin_name="1Y", electrical_type="output"),
                LogicalPinDef(logical_pin="4", pin_name="2A", electrical_type="input"),
                LogicalPinDef(logical_pin="5", pin_name="2B", electrical_type="input"),
                LogicalPinDef(logical_pin="6", pin_name="2Y", electrical_type="output"),
                LogicalPinDef(logical_pin="7", pin_name="GND", electrical_type="ground"),
                LogicalPinDef(logical_pin="8", pin_name="3Y", electrical_type="output"),
                LogicalPinDef(logical_pin="9", pin_name="3A", electrical_type="input"),
                LogicalPinDef(logical_pin="10", pin_name="3B", electrical_type="input"),
                LogicalPinDef(logical_pin="11", pin_name="4Y", electrical_type="output"),
                LogicalPinDef(logical_pin="12", pin_name="4A", electrical_type="input"),
                LogicalPinDef(logical_pin="13", pin_name="4B", electrical_type="input"),
                LogicalPinDef(logical_pin="14", pin_name="VCC", electrical_type="power"),
            ],
            is_polarized=True,
            swappable_pin_groups=[["1", "2"], ["4", "5"], ["9", "10"], ["12", "13"]],
            swappable_subunits=[
                SubunitSwapGroup(
                    group_id="nand_quad",
                    shared_fixed_pins=["7", "14"],
                    units=[
                        SubunitDef(unit_id="A", ordered_pins=["1", "2", "3"]),
                        SubunitDef(unit_id="B", ordered_pins=["4", "5", "6"]),
                        SubunitDef(unit_id="C", ordered_pins=["9", "10", "8"]),
                        SubunitDef(unit_id="D", ordered_pins=["12", "13", "11"]),
                    ],
                )
            ],
            default_electrical_ratings=ElectricalRatings(max_voltage_v=6.0),
            compatible_footprint_ids=["dip_14_socket", "dip_14_direct"],
        ),
        PartDefinition(
            part_def_id="ic_ne555",
            name="NE555 Precision Timer",
            part_family="timer",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="GND", electrical_type="ground"),
                LogicalPinDef(logical_pin="2", pin_name="TRIG", electrical_type="input"),
                LogicalPinDef(logical_pin="3", pin_name="OUT", electrical_type="output"),
                LogicalPinDef(logical_pin="4", pin_name="RESET", electrical_type="input"),
                LogicalPinDef(logical_pin="5", pin_name="CTRL", electrical_type="input"),
                LogicalPinDef(logical_pin="6", pin_name="THRES", electrical_type="input"),
                LogicalPinDef(logical_pin="7", pin_name="DISCH", electrical_type="passive"),
                LogicalPinDef(logical_pin="8", pin_name="VCC", electrical_type="power"),
            ],
            is_polarized=True,
            default_electrical_ratings=ElectricalRatings(max_voltage_v=16.0, max_current_ma=200.0),
            compatible_footprint_ids=["dip_8_socket", "dip_8_direct"],
        ),
        PartDefinition(
            part_def_id="reg_ams1117",
            name="AMS1117-3.3 LDO Module",
            part_family="regulator",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="VIN", electrical_type="power"),
                LogicalPinDef(logical_pin="2", pin_name="GND", electrical_type="ground"),
                LogicalPinDef(logical_pin="3", pin_name="VOUT", electrical_type="power"),
            ],
            is_polarized=True,
            default_electrical_ratings=ElectricalRatings(max_voltage_v=12.0, max_current_ma=800.0),
            compatible_footprint_ids=["mod_buck_ams1117", "to220_vertical"],
        ),
        PartDefinition(
            part_def_id="reg_7805",
            name="LM7805 5V Linear Regulator",
            part_family="regulator",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="IN", electrical_type="power"),
                LogicalPinDef(logical_pin="2", pin_name="GND", electrical_type="ground"),
                LogicalPinDef(logical_pin="3", pin_name="OUT", electrical_type="power"),
            ],
            is_polarized=True,
            default_electrical_ratings=ElectricalRatings(max_voltage_v=35.0, max_current_ma=1000.0),
            compatible_footprint_ids=["to220_vertical"],
        ),
        PartDefinition(
            part_def_id="reg_lm317",
            name="LM317 Adjustable Linear Regulator",
            part_family="regulator",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="ADJ", electrical_type="input"),
                LogicalPinDef(logical_pin="2", pin_name="VOUT", electrical_type="power"),
                LogicalPinDef(logical_pin="3", pin_name="VIN", electrical_type="power"),
            ],
            is_polarized=True,
            default_electrical_ratings=ElectricalRatings(max_voltage_v=40.0, max_current_ma=1500.0),
            compatible_footprint_ids=["to220_vertical"],
        ),
        PartDefinition(
            part_def_id="npn_s8050",
            name="S8050 NPN Transistor",
            part_family="transistor",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="E", electrical_type="passive"),
                LogicalPinDef(logical_pin="2", pin_name="B", electrical_type="input"),
                LogicalPinDef(logical_pin="3", pin_name="C", electrical_type="passive"),
            ],
            is_polarized=True,
            default_electrical_ratings=ElectricalRatings(max_voltage_v=25.0, max_current_ma=500.0),
            compatible_footprint_ids=["to92_transistor"],
        ),
        PartDefinition(
            part_def_id="pnp_s8550",
            name="S8550 PNP Transistor",
            part_family="transistor",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="E", electrical_type="passive"),
                LogicalPinDef(logical_pin="2", pin_name="B", electrical_type="input"),
                LogicalPinDef(logical_pin="3", pin_name="C", electrical_type="passive"),
            ],
            is_polarized=True,
            default_electrical_ratings=ElectricalRatings(max_voltage_v=25.0, max_current_ma=500.0),
            compatible_footprint_ids=["to92_transistor"],
        ),
        PartDefinition(
            part_def_id="nmos_2n7000",
            name="2N7000 N-Channel MOSFET",
            part_family="transistor",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="S", electrical_type="passive"),
                LogicalPinDef(logical_pin="2", pin_name="G", electrical_type="input"),
                LogicalPinDef(logical_pin="3", pin_name="D", electrical_type="passive"),
            ],
            is_polarized=True,
            default_electrical_ratings=ElectricalRatings(max_voltage_v=60.0, max_current_ma=200.0),
            compatible_footprint_ids=["to92_transistor"],
        ),
        PartDefinition(
            part_def_id="nmos_irfz44n",
            name="IRFZ44N Power N-Channel MOSFET",
            part_family="transistor",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="G", electrical_type="input"),
                LogicalPinDef(logical_pin="2", pin_name="D", electrical_type="passive"),
                LogicalPinDef(logical_pin="3", pin_name="S", electrical_type="passive"),
            ],
            is_polarized=True,
            default_electrical_ratings=ElectricalRatings(max_voltage_v=55.0, max_current_ma=49000.0),
            compatible_footprint_ids=["to220_vertical"],
        ),
        PartDefinition(
            part_def_id="trimmer_pot",
            name="3296W Trimmer Potentiometer",
            part_family="trimmer",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="CCW", electrical_type="passive"),
                LogicalPinDef(logical_pin="2", pin_name="WIPER", electrical_type="passive"),
                LogicalPinDef(logical_pin="3", pin_name="CW", electrical_type="passive"),
            ],
            is_polarized=False,
            swappable_pin_groups=[["1", "3"]],
            compatible_footprint_ids=["trimmer_3296"],
        ),
        PartDefinition(
            part_def_id="switch_tact",
            name="6x6mm 4-Pin Tactile Push Switch",
            part_family="generic",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="A1", electrical_type="passive"),
                LogicalPinDef(logical_pin="2", pin_name="A2", electrical_type="passive"),
                LogicalPinDef(logical_pin="3", pin_name="B1", electrical_type="passive"),
                LogicalPinDef(logical_pin="4", pin_name="B2", electrical_type="passive"),
            ],
            is_polarized=False,
            internal_shorted_pin_groups=[["1", "2"], ["3", "4"]],
            swappable_pin_groups=[["1", "2"], ["3", "4"]],
            swappable_subunits=[
                SubunitSwapGroup(
                    group_id="tact_poles",
                    shared_fixed_pins=[],
                    units=[
                        SubunitDef(unit_id="A", ordered_pins=["1", "2"]),
                        SubunitDef(unit_id="B", ordered_pins=["3", "4"]),
                    ],
                )
            ],
            compatible_footprint_ids=["tact_switch_6x6"],
        ),
        _make_header_part(1),
        _make_header_part(2),
        _make_header_part(3),
        _make_header_part(4),
        _make_header_part(5),
        _make_header_part(6),
        _make_header_part(8),
        PartDefinition(
            part_def_id="conn_terminal_2p",
            name="2-Pin Power Screw Terminal",
            part_family="connector",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="P1", electrical_type="passive"),
                LogicalPinDef(logical_pin="2", pin_name="P2", electrical_type="passive"),
            ],
            is_polarized=False,
            compatible_footprint_ids=["terminal_2p_5mm"],
        ),
        PartDefinition(
            part_def_id="conn_sma",
            name="SMA RF/Analog Edge Connector",
            part_family="connector",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="SIG", electrical_type="passive"),
                LogicalPinDef(logical_pin="2", pin_name="GND1", electrical_type="ground"),
                LogicalPinDef(logical_pin="3", pin_name="GND2", electrical_type="ground"),
                LogicalPinDef(logical_pin="4", pin_name="GND3", electrical_type="ground"),
                LogicalPinDef(logical_pin="5", pin_name="GND4", electrical_type="ground"),
            ],
            is_polarized=True,
            compatible_footprint_ids=["sma_edge_th"],
        ),
        PartDefinition(
            part_def_id="mod_stm32_bluepill",
            name="STM32F103C8T6 BluePill",
            part_family="mcu",
            pins=stm32_pins,
            is_polarized=True,
            default_electrical_ratings=ElectricalRatings(max_voltage_v=5.0),
            compatible_footprint_ids=["mod_stm32_bluepill"],
        ),
        PartDefinition(
            part_def_id="mod_oled_i2c",
            name="0.96-inch I2C OLED Display",
            part_family="module",
            pins=[
                LogicalPinDef(logical_pin="1", pin_name="GND", electrical_type="ground"),
                LogicalPinDef(logical_pin="2", pin_name="VCC", electrical_type="power"),
                LogicalPinDef(logical_pin="3", pin_name="SCL", electrical_type="input"),
                LogicalPinDef(logical_pin="4", pin_name="SDA", electrical_type="passive"),
            ],
            is_polarized=True,
            default_electrical_ratings=ElectricalRatings(max_voltage_v=5.0),
            compatible_footprint_ids=["mod_oled_096_4p"],
        ),
        PartDefinition(
            part_def_id="mod_ads1115",
            name="ADS1115 16-bit I2C ADC Module",
            part_family="module",
            pins=[
                LogicalPinDef(logical_pin=str(i + 1), pin_name=name, electrical_type=etype)  # type: ignore[arg-type]
                for i, (name, etype) in enumerate(zip(ads1115_names, ads1115_types, strict=True))
            ],
            is_polarized=True,
            default_electrical_ratings=ElectricalRatings(max_voltage_v=5.5),
            compatible_footprint_ids=["mod_adc_ads1115"],
        ),
    ]
    return {p.part_def_id: p for p in parts}


PART_LIBRARY: dict[str, PartDefinition] = _build_part_library()


def get_part(part_def_id: str) -> PartDefinition:
    """Return a deep copy of a PartDefinition from PART_LIBRARY."""
    if part_def_id not in PART_LIBRARY:
        raise KeyError(f"Unknown part_def_id {part_def_id!r}")
    return PART_LIBRARY[part_def_id].model_copy(deep=True)


def resolve_libraries_for_netlist(
    netlist: CanonicalNetlist,
    parts_lib: dict[str, PartDefinition] | None = None,
    footprints_lib: dict[str, FootprintDef] | None = None,
) -> tuple[dict[str, PartDefinition], dict[str, FootprintDef]]:
    """Resolve and snapshot all PartDefinition and FootprintDef referenced by a CanonicalNetlist."""
    plib = parts_lib if parts_lib is not None else PART_LIBRARY
    flib = footprints_lib if footprints_lib is not None else FOOTPRINT_LIBRARY

    parts_out: dict[str, PartDefinition] = {}
    fps_out: dict[str, FootprintDef] = {}
    for comp in netlist.components:
        if comp.part_def_id not in plib:
            raise KeyError(
                f"Component {comp.refdes!r} references unknown part_def_id {comp.part_def_id!r}"
            )
        if comp.footprint_id not in flib:
            raise KeyError(
                f"Component {comp.refdes!r} references unknown footprint_id {comp.footprint_id!r}"
            )
        parts_out[comp.part_def_id] = plib[comp.part_def_id].model_copy(deep=True)
        fps_out[comp.footprint_id] = (
            footprints_lib[comp.footprint_id].model_copy(deep=True)
            if footprints_lib is not None
            else get_footprint(comp.footprint_id)
        )
    return parts_out, fps_out
