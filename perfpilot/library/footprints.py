"""Pure physical FootprintDef library (zero electrical/logical attributes)."""

from __future__ import annotations

from perfpilot.models.common import GridPoint, RectMM
from perfpilot.models.parts import (
    FootprintDef,
    MountingVariant,
    PhysicalPinSpec,
    PolarityMarker,
    SolderAccessZone,
)

_PITCH = 2.54


def _make_axial_variant(variant_id: str, span_grids: int, upright: bool = False) -> MountingVariant:
    span_mm = span_grids * _PITCH
    if upright:
        body = [RectMM(x_min=-1.3, y_min=-1.3, x_max=1.3, y_max=1.3)]
        courtyard = RectMM(x_min=-1.6, y_min=-1.6, x_max=span_mm + 1.1, y_max=1.6)
        height_mm = 7.5
        style = "axial_upright"
    else:
        body = [RectMM(x_min=0.9, y_min=-1.3, x_max=span_mm - 0.9, y_max=1.3)]
        courtyard = RectMM(x_min=-0.9, y_min=-1.6, x_max=span_mm + 0.9, y_max=1.6)
        height_mm = 2.6
        style = "axial_flat"

    return MountingVariant(
        variant_id=variant_id,
        mounting_style=style,
        span_grids=span_grids,
        pins=[
            PhysicalPinSpec(physical_pin="1", dx=0, dy=0, lead_diameter_mm=0.6),
            PhysicalPinSpec(physical_pin="2", dx=span_grids, dy=0, lead_diameter_mm=0.6),
        ],
        body_rects_mm=body,
        courtyard_mm=courtyard,
        height_mm=height_mm,
        solder_access_zones=[
            SolderAccessZone(pad_offset=GridPoint(x=0, y=0), min_clear_radius_mm=1.2),
            SolderAccessZone(pad_offset=GridPoint(x=span_grids, y=0), min_clear_radius_mm=1.2),
        ],
    )


def _make_axial_do41_variant(variant_id: str, span_grids: int) -> MountingVariant:
    span_mm = span_grids * _PITCH
    return MountingVariant(
        variant_id=variant_id,
        mounting_style="axial_flat",
        span_grids=span_grids,
        pins=[
            PhysicalPinSpec(physical_pin="1", dx=0, dy=0, lead_diameter_mm=0.8),
            PhysicalPinSpec(physical_pin="2", dx=span_grids, dy=0, lead_diameter_mm=0.8),
        ],
        body_rects_mm=[RectMM(x_min=1.2, y_min=-1.5, x_max=span_mm - 1.2, y_max=1.5)],
        courtyard_mm=RectMM(x_min=-1.0, y_min=-1.8, x_max=span_mm + 1.0, y_max=1.8),
        height_mm=3.2,
        solder_access_zones=[
            SolderAccessZone(pad_offset=GridPoint(x=0, y=0), min_clear_radius_mm=1.2),
            SolderAccessZone(pad_offset=GridPoint(x=span_grids, y=0), min_clear_radius_mm=1.2),
        ],
    )


def _make_dip_variants(n_pins: int, row_span_grids: int, height_mm: float) -> list[MountingVariant]:
    if n_pins < 4 or n_pins % 2 != 0:
        raise ValueError(f"DIP n_pins must be an even integer >= 4, got {n_pins}")
    half = n_pins // 2
    pins = [
        *[
            PhysicalPinSpec(physical_pin=str(i + 1), dx=0, dy=i, lead_diameter_mm=0.5)
            for i in range(half)
        ],
        *[
            PhysicalPinSpec(
                physical_pin=str(half + i + 1),
                dx=row_span_grids,
                dy=half - 1 - i,
                lead_diameter_mm=0.5,
            )
            for i in range(half)
        ],
    ]
    return [
        MountingVariant(
            variant_id="standard",
            mounting_style="standard",
            pins=pins,
            body_rects_mm=[
                RectMM(
                    x_min=-1.1,
                    y_min=-1.2,
                    x_max=row_span_grids * _PITCH + 1.1,
                    y_max=(half - 1) * _PITCH + 1.2,
                )
            ],
            courtyard_mm=RectMM(
                x_min=-1.5,
                y_min=-1.6,
                x_max=row_span_grids * _PITCH + 1.5,
                y_max=(half - 1) * _PITCH + 1.6,
            ),
            height_mm=height_mm,
        )
    ]


def _make_dip8_variants(height_mm: float) -> list[MountingVariant]:
    return _make_dip_variants(8, 3, height_mm)


def make_parametric_dip_footprint(
    n_pins: int,
    row_span_grids: int = 3,
    socketed: bool = True,
    footprint_id: str | None = None,
) -> FootprintDef:
    """Create a standard DIP-N IC socket or direct through-hole footprint."""
    fid = footprint_id or (f"dip_{n_pins}_socket" if socketed else f"dip_{n_pins}_direct")
    label = f"DIP-{n_pins} IC Socket" if socketed else f"DIP-{n_pins} Direct Through-Hole"
    return FootprintDef(
        footprint_id=fid,
        name=label,
        category="dip",
        orientation_sensitive=True,
        polarity_marker=PolarityMarker(type="pin1_notch", physical_pin="1", local_side="north"),
        is_flush_mounted=True,
        allow_bent_lead=False,
        max_bent_lead_grids=0,
        is_adjustable=False,
        mounting_variants=_make_dip_variants(n_pins, row_span_grids, height_mm=7.5 if socketed else 4.5),
        parametric_spec={"kind": "dip", "n_pins": n_pins, "row_span_grids": row_span_grids, "socketed": socketed},
    )


def make_parametric_module_footprint(
    footprint_id: str,
    name: str,
    rows: int,
    pins_per_row: int,
    row_pitch_grids: int = 6,
    socketed: bool = True,
    overhang_mm: float = 2.0,
) -> FootprintDef:
    """Build a 1-row or 2-row 2.54mm header breakout module footprint (default 2.5D female-header socketed)."""
    if rows not in (1, 2) or pins_per_row < 1:
        raise ValueError(f"Unsupported parametric module geometry rows={rows}, pins_per_row={pins_per_row}")
    pins: list[PhysicalPinSpec] = [
        PhysicalPinSpec(physical_pin=str(i + 1), dx=0, dy=i, lead_diameter_mm=0.65)
        for i in range(pins_per_row)
    ]
    support_strips: list[RectMM] = [
        RectMM(x_min=-1.27, y_min=-1.27, x_max=1.27, y_max=(pins_per_row - 1) * _PITCH + 1.27)
    ]
    if rows == 2:
        for i in range(pins_per_row):
            pins.append(
                PhysicalPinSpec(
                    physical_pin=str(pins_per_row + i + 1),
                    dx=row_pitch_grids,
                    dy=pins_per_row - 1 - i,
                    lead_diameter_mm=0.65,
                )
            )
        support_strips.append(
            RectMM(
                x_min=row_pitch_grids * _PITCH - 1.27,
                y_min=-1.27,
                x_max=row_pitch_grids * _PITCH + 1.27,
                y_max=(pins_per_row - 1) * _PITCH + 1.27,
            )
        )
        max_x = row_pitch_grids * _PITCH
        bom_spec = f"2.54mm 排母 1x{pins_per_row} × 2"
    else:
        max_x = 0.0
        bom_spec = f"2.54mm 排母 1x{pins_per_row} × 1"

    max_y = (pins_per_row - 1) * _PITCH
    body = [RectMM(x_min=-overhang_mm, y_min=-overhang_mm, x_max=max_x + overhang_mm, y_max=max_y + overhang_mm)]
    courtyard = RectMM(
        x_min=-(overhang_mm + 0.5),
        y_min=-(overhang_mm + 0.5),
        x_max=max_x + overhang_mm + 0.5,
        y_max=max_y + overhang_mm + 0.5,
    )
    variants: list[MountingVariant] = []
    if socketed:
        variants.append(
            MountingVariant(
                variant_id="socketed",
                pins=pins,
                body_rects_mm=body,
                support_rects_mm=support_strips,
                courtyard_mm=courtyard,
                height_mm=19.5,
                under_body_clearance_mm=8.0,
                socket_bom_spec=bom_spec,
            )
        )
    variants.append(
        MountingVariant(
            variant_id="standard",
            pins=pins,
            body_rects_mm=body,
            courtyard_mm=courtyard,
            height_mm=11.0,
            under_body_clearance_mm=0.0,
        )
    )
    return FootprintDef(
        footprint_id=footprint_id,
        name=name,
        category="module",
        orientation_sensitive=True,
        polarity_marker=PolarityMarker(type="pin1_notch", physical_pin="1", local_side="north"),
        is_flush_mounted=True,
        allow_bent_lead=False,
        max_bent_lead_grids=0,
        is_adjustable=False,
        mounting_variants=variants,
        parametric_spec={
            "kind": "module",
            "rows": rows,
            "pins_per_row": pins_per_row,
            "row_pitch_grids": row_pitch_grids,
            "socketed": socketed,
        },
    )


def _make_header_footprint(n_pins: int) -> FootprintDef:
    pins = [
        PhysicalPinSpec(physical_pin=str(i + 1), dx=i, dy=0, lead_diameter_mm=0.65)
        for i in range(n_pins)
    ]
    max_x = (n_pins - 1) * _PITCH
    return FootprintDef(
        footprint_id=f"header_1x{n_pins}",
        name=f"2.54mm Pin Header 1x{n_pins}",
        category="header",
        orientation_sensitive=(n_pins > 1),
        polarity_marker=None,
        is_flush_mounted=True,
        allow_bent_lead=False,
        max_bent_lead_grids=0,
        is_adjustable=True,
        access_keepout_side="top",
        mounting_variants=[
            MountingVariant(
                variant_id="standard",
                pins=pins,
                body_rects_mm=[RectMM(x_min=-1.27, y_min=-1.27, x_max=max_x + 1.27, y_max=1.27)],
                courtyard_mm=RectMM(x_min=-1.6, y_min=-1.6, x_max=max_x + 1.6, y_max=1.6),
                height_mm=8.5,
            )
        ],
    )


def _build_footprint_library() -> dict[str, FootprintDef]:
    fps: list[FootprintDef] = [
        FootprintDef(
            footprint_id="axial_0.25w",
            name="Axial 0.25W Resistor",
            category="axial",
            orientation_sensitive=False,
            is_flush_mounted=False,
            allow_bent_lead=True,
            max_bent_lead_grids=6,
            is_adjustable=False,
            mounting_variants=[
                _make_axial_variant("axial_flat_3", 3),
                _make_axial_variant("axial_flat_4", 4),
                _make_axial_variant("axial_flat_5", 5),
                _make_axial_variant("axial_upright_2", 2, upright=True),
            ],
        ),
        FootprintDef(
            footprint_id="axial_diode_do35",
            name="Axial DO-35 Diode",
            category="axial",
            orientation_sensitive=True,
            polarity_marker=PolarityMarker(type="cathode_band", physical_pin="2", local_side="east"),
            is_flush_mounted=False,
            allow_bent_lead=True,
            max_bent_lead_grids=6,
            is_adjustable=False,
            mounting_variants=[
                _make_axial_variant("axial_flat_3", 3),
                _make_axial_variant("axial_flat_4", 4),
                _make_axial_variant("axial_upright_2", 2, upright=True),
            ],
        ),
        FootprintDef(
            footprint_id="axial_diode_do41",
            name="Axial DO-41 Diode",
            category="axial",
            orientation_sensitive=True,
            polarity_marker=PolarityMarker(type="cathode_band", physical_pin="2", local_side="east"),
            is_flush_mounted=False,
            allow_bent_lead=True,
            max_bent_lead_grids=6,
            is_adjustable=False,
            mounting_variants=[
                _make_axial_do41_variant("axial_flat_4", 4),
                _make_axial_do41_variant("axial_flat_5", 5),
            ],
        ),
        FootprintDef(
            footprint_id="radial_cap_ceramic",
            name="Radial Ceramic Capacitor",
            category="radial",
            orientation_sensitive=False,
            is_flush_mounted=False,
            allow_bent_lead=True,
            max_bent_lead_grids=6,
            is_adjustable=False,
            mounting_variants=[
                MountingVariant(
                    variant_id="standard",
                    pins=[
                        PhysicalPinSpec(physical_pin="1", dx=0, dy=0, lead_diameter_mm=0.5),
                        PhysicalPinSpec(physical_pin="2", dx=2, dy=0, lead_diameter_mm=0.5),
                    ],
                    body_rects_mm=[RectMM(x_min=-0.8, y_min=-1.2, x_max=2 * _PITCH + 0.8, y_max=1.2)],
                    courtyard_mm=RectMM(x_min=-1.1, y_min=-1.5, x_max=2 * _PITCH + 1.1, y_max=1.5),
                    height_mm=4.5,
                ),
                MountingVariant(
                    variant_id="compact_1grid",
                    pins=[
                        PhysicalPinSpec(physical_pin="1", dx=0, dy=0, lead_diameter_mm=0.5),
                        PhysicalPinSpec(physical_pin="2", dx=1, dy=0, lead_diameter_mm=0.5),
                    ],
                    body_rects_mm=[RectMM(x_min=-1.0, y_min=-1.2, x_max=_PITCH + 1.0, y_max=1.2)],
                    courtyard_mm=RectMM(x_min=-1.3, y_min=-1.5, x_max=_PITCH + 1.3, y_max=1.5),
                    height_mm=4.5,
                ),
            ],
        ),
        FootprintDef(
            footprint_id="radial_cap_elec_5mm",
            name="Radial Electrolytic Cap 5mm",
            category="radial",
            orientation_sensitive=True,
            polarity_marker=PolarityMarker(type="cathode_band", physical_pin="2", local_side="east"),
            is_flush_mounted=False,
            allow_bent_lead=True,
            max_bent_lead_grids=4,
            is_adjustable=False,
            mounting_variants=[
                MountingVariant(
                    variant_id="standard",
                    pins=[
                        PhysicalPinSpec(physical_pin="1", dx=0, dy=0, lead_diameter_mm=0.6),
                        PhysicalPinSpec(physical_pin="2", dx=1, dy=0, lead_diameter_mm=0.6),
                    ],
                    body_rects_mm=[RectMM(x_min=-1.3, y_min=-2.5, x_max=_PITCH + 1.3, y_max=2.5)],
                    courtyard_mm=RectMM(x_min=-1.6, y_min=-2.8, x_max=_PITCH + 1.6, y_max=2.8),
                    height_mm=11.0,
                )
            ],
        ),
        FootprintDef(
            footprint_id="led_5mm",
            name="5mm Round LED",
            category="radial",
            orientation_sensitive=True,
            polarity_marker=PolarityMarker(type="flat_edge", physical_pin="2", local_side="east"),
            is_flush_mounted=False,
            allow_bent_lead=True,
            max_bent_lead_grids=6,
            is_adjustable=False,
            mounting_variants=[
                MountingVariant(
                    variant_id="standard",
                    pins=[
                        PhysicalPinSpec(physical_pin="1", dx=0, dy=0, lead_diameter_mm=0.55),
                        PhysicalPinSpec(physical_pin="2", dx=1, dy=0, lead_diameter_mm=0.55),
                    ],
                    body_rects_mm=[RectMM(x_min=-1.3, y_min=-2.5, x_max=_PITCH + 1.3, y_max=2.5)],
                    courtyard_mm=RectMM(x_min=-1.6, y_min=-2.8, x_max=_PITCH + 1.6, y_max=2.8),
                    height_mm=8.5,
                )
            ],
        ),
        FootprintDef(
            footprint_id="dip_8_socket",
            name="DIP-8 IC Socket",
            category="dip",
            orientation_sensitive=True,
            polarity_marker=PolarityMarker(type="pin1_notch", physical_pin="1", local_side="north"),
            is_flush_mounted=True,
            allow_bent_lead=False,
            max_bent_lead_grids=0,
            is_adjustable=False,
            mounting_variants=_make_dip8_variants(height_mm=7.5),
        ),
        FootprintDef(
            footprint_id="dip_8_direct",
            name="DIP-8 Direct Through-Hole",
            category="dip",
            orientation_sensitive=True,
            polarity_marker=PolarityMarker(type="pin1_notch", physical_pin="1", local_side="north"),
            is_flush_mounted=True,
            allow_bent_lead=False,
            max_bent_lead_grids=0,
            is_adjustable=False,
            mounting_variants=_make_dip8_variants(height_mm=4.5),
        ),
        FootprintDef(
            footprint_id="to92_transistor",
            name="TO-92 3-Pin Inline",
            category="radial",
            orientation_sensitive=True,
            polarity_marker=PolarityMarker(type="flat_edge", physical_pin="1", local_side="south"),
            is_flush_mounted=False,
            allow_bent_lead=True,
            max_bent_lead_grids=2,
            is_adjustable=False,
            mounting_variants=[
                MountingVariant(
                    variant_id="standard",
                    pins=[
                        PhysicalPinSpec(physical_pin="1", dx=0, dy=0, lead_diameter_mm=0.5),
                        PhysicalPinSpec(physical_pin="2", dx=1, dy=0, lead_diameter_mm=0.5),
                        PhysicalPinSpec(physical_pin="3", dx=2, dy=0, lead_diameter_mm=0.5),
                    ],
                    body_rects_mm=[RectMM(x_min=-0.8, y_min=-2.2, x_max=2 * _PITCH + 0.8, y_max=2.2)],
                    courtyard_mm=RectMM(x_min=-1.2, y_min=-2.5, x_max=2 * _PITCH + 1.2, y_max=2.5),
                    height_mm=5.0,
                )
            ],
        ),
        FootprintDef(
            footprint_id="to220_vertical",
            name="TO-220 Vertical 3-Pin",
            category="radial",
            orientation_sensitive=True,
            polarity_marker=PolarityMarker(type="flat_edge", physical_pin="1", local_side="north"),
            is_flush_mounted=True,
            allow_bent_lead=False,
            max_bent_lead_grids=0,
            is_adjustable=False,
            mounting_variants=[
                MountingVariant(
                    variant_id="standard",
                    pins=[
                        PhysicalPinSpec(physical_pin="1", dx=0, dy=0, lead_diameter_mm=0.8),
                        PhysicalPinSpec(physical_pin="2", dx=1, dy=0, lead_diameter_mm=0.8),
                        PhysicalPinSpec(physical_pin="3", dx=2, dy=0, lead_diameter_mm=0.8),
                    ],
                    body_rects_mm=[RectMM(x_min=-2.5, y_min=-2.3, x_max=2 * _PITCH + 2.5, y_max=2.3)],
                    courtyard_mm=RectMM(x_min=-3.0, y_min=-2.8, x_max=2 * _PITCH + 3.0, y_max=2.8),
                    height_mm=15.0,
                )
            ],
        ),
        make_parametric_dip_footprint(14, row_span_grids=3, socketed=True),
        make_parametric_dip_footprint(14, row_span_grids=3, socketed=False),
        make_parametric_dip_footprint(16, row_span_grids=3, socketed=True),
        _make_header_footprint(1),
        _make_header_footprint(2),
        _make_header_footprint(3),
        _make_header_footprint(4),
        _make_header_footprint(5),
        _make_header_footprint(6),
        _make_header_footprint(8),
        FootprintDef(
            footprint_id="terminal_2p_5mm",
            name="2-Pin Screw Terminal 5.08mm",
            category="connector",
            orientation_sensitive=True,
            polarity_marker=PolarityMarker(type="key_slot", physical_pin="1", local_side="south"),
            is_flush_mounted=True,
            allow_bent_lead=False,
            max_bent_lead_grids=0,
            is_adjustable=True,
            access_keepout_side="south",
            mounting_variants=[
                MountingVariant(
                    variant_id="standard",
                    pins=[
                        PhysicalPinSpec(physical_pin="1", dx=0, dy=0, lead_diameter_mm=0.9),
                        PhysicalPinSpec(physical_pin="2", dx=2, dy=0, lead_diameter_mm=0.9),
                    ],
                    body_rects_mm=[RectMM(x_min=-2.5, y_min=-3.8, x_max=2 * _PITCH + 2.5, y_max=3.8)],
                    courtyard_mm=RectMM(x_min=-3.0, y_min=-4.2, x_max=2 * _PITCH + 3.0, y_max=4.2),
                    height_mm=10.0,
                    clearance_keepout_mm=RectMM(x_min=-2.5, y_min=3.8, x_max=2 * _PITCH + 2.5, y_max=8.0),
                )
            ],
        ),
        FootprintDef(
            footprint_id="tact_switch_6x6",
            name="6x6mm 4-Pin Tactile Push Switch",
            category="trimmer",
            orientation_sensitive=True,
            is_flush_mounted=True,
            allow_bent_lead=False,
            max_bent_lead_grids=0,
            is_adjustable=True,
            access_keepout_side="top",
            mounting_variants=[
                MountingVariant(
                    variant_id="standard",
                    pins=[
                        PhysicalPinSpec(physical_pin="1", dx=0, dy=0, lead_diameter_mm=0.7),
                        PhysicalPinSpec(physical_pin="2", dx=2, dy=0, lead_diameter_mm=0.7),
                        PhysicalPinSpec(physical_pin="3", dx=0, dy=2, lead_diameter_mm=0.7),
                        PhysicalPinSpec(physical_pin="4", dx=2, dy=2, lead_diameter_mm=0.7),
                    ],
                    body_rects_mm=[RectMM(x_min=-0.6, y_min=-0.6, x_max=2 * _PITCH + 0.6, y_max=2 * _PITCH + 0.6)],
                    courtyard_mm=RectMM(x_min=-1.0, y_min=-1.0, x_max=2 * _PITCH + 1.0, y_max=2 * _PITCH + 1.0),
                    height_mm=5.0,
                )
            ],
        ),
        FootprintDef(
            footprint_id="trimmer_3296",
            name="3296W Multi-Turn Trimmer",
            category="trimmer",
            orientation_sensitive=True,
            polarity_marker=PolarityMarker(type="key_slot", physical_pin="1", local_side="top"),
            is_flush_mounted=True,
            allow_bent_lead=False,
            max_bent_lead_grids=0,
            is_adjustable=True,
            access_keepout_side="top",
            mounting_variants=[
                MountingVariant(
                    variant_id="standard",
                    pins=[
                        PhysicalPinSpec(physical_pin="1", dx=0, dy=0, lead_diameter_mm=0.6),
                        PhysicalPinSpec(physical_pin="2", dx=1, dy=0, lead_diameter_mm=0.6),
                        PhysicalPinSpec(physical_pin="3", dx=2, dy=0, lead_diameter_mm=0.6),
                    ],
                    body_rects_mm=[RectMM(x_min=-2.2, y_min=-2.4, x_max=2 * _PITCH + 2.2, y_max=2.4)],
                    courtyard_mm=RectMM(x_min=-2.6, y_min=-2.8, x_max=2 * _PITCH + 2.6, y_max=2.8),
                    height_mm=10.0,
                )
            ],
        ),
        FootprintDef(
            footprint_id="sma_edge_th",
            name="SMA Through-Hole Edge Connector",
            category="connector",
            orientation_sensitive=True,
            polarity_marker=PolarityMarker(type="key_slot", physical_pin="1", local_side="west"),
            is_flush_mounted=True,
            allow_bent_lead=False,
            max_bent_lead_grids=0,
            is_adjustable=True,
            access_keepout_side="west",
            mounting_variants=[
                MountingVariant(
                    variant_id="standard",
                    pins=[
                        PhysicalPinSpec(physical_pin="1", dx=1, dy=1, lead_diameter_mm=0.9),
                        PhysicalPinSpec(physical_pin="2", dx=0, dy=0, lead_diameter_mm=0.9),
                        PhysicalPinSpec(physical_pin="3", dx=2, dy=0, lead_diameter_mm=0.9),
                        PhysicalPinSpec(physical_pin="4", dx=0, dy=2, lead_diameter_mm=0.9),
                        PhysicalPinSpec(physical_pin="5", dx=2, dy=2, lead_diameter_mm=0.9),
                    ],
                    body_rects_mm=[
                        RectMM(x_min=-0.8, y_min=-0.8, x_max=2 * _PITCH + 0.8, y_max=2 * _PITCH + 0.8),
                        RectMM(x_min=-9.5, y_min=_PITCH - 3.2, x_max=-0.8, y_max=_PITCH + 3.2),
                    ],
                    courtyard_mm=RectMM(x_min=-10.0, y_min=-1.2, x_max=2 * _PITCH + 1.2, y_max=2 * _PITCH + 1.2),
                    height_mm=8.0,
                )
            ],
        ),
        FootprintDef(
            footprint_id="mod_stm32_bluepill",
            name="STM32F103C8T6 BluePill Module",
            category="module",
            orientation_sensitive=True,
            polarity_marker=PolarityMarker(type="pin1_notch", physical_pin="1", local_side="north"),
            is_flush_mounted=True,
            allow_bent_lead=False,
            max_bent_lead_grids=0,
            is_adjustable=True,
            access_keepout_side="north",
            mounting_variants=[
                MountingVariant(
                    variant_id="socketed",
                    pins=[
                        *[
                            PhysicalPinSpec(physical_pin=str(i + 1), dx=0, dy=i, lead_diameter_mm=0.65)
                            for i in range(20)
                        ],
                        *[
                            PhysicalPinSpec(physical_pin=str(21 + i), dx=6, dy=19 - i, lead_diameter_mm=0.65)
                            for i in range(20)
                        ],
                    ],
                    body_rects_mm=[
                        RectMM(x_min=-3.8, y_min=-2.5, x_max=6 * _PITCH + 3.8, y_max=19 * _PITCH + 2.5),
                        RectMM(x_min=3 * _PITCH - 4.0, y_min=-5.5, x_max=3 * _PITCH + 4.0, y_max=-2.5),
                    ],
                    support_rects_mm=[
                        RectMM(x_min=-1.27, y_min=-1.27, x_max=1.27, y_max=19 * _PITCH + 1.27),
                        RectMM(
                            x_min=6 * _PITCH - 1.27,
                            y_min=-1.27,
                            x_max=6 * _PITCH + 1.27,
                            y_max=19 * _PITCH + 1.27,
                        ),
                    ],
                    courtyard_mm=RectMM(x_min=-4.3, y_min=-6.0, x_max=6 * _PITCH + 4.3, y_max=19 * _PITCH + 3.0),
                    height_mm=20.5,
                    under_body_clearance_mm=8.0,
                    socket_bom_spec="2.54mm 排母 1x20 × 2",
                ),
                MountingVariant(
                    variant_id="standard",
                    pins=[
                        *[
                            PhysicalPinSpec(physical_pin=str(i + 1), dx=0, dy=i, lead_diameter_mm=0.65)
                            for i in range(20)
                        ],
                        *[
                            PhysicalPinSpec(physical_pin=str(21 + i), dx=6, dy=19 - i, lead_diameter_mm=0.65)
                            for i in range(20)
                        ],
                    ],
                    body_rects_mm=[
                        RectMM(x_min=-3.8, y_min=-2.5, x_max=6 * _PITCH + 3.8, y_max=19 * _PITCH + 2.5),
                        RectMM(x_min=3 * _PITCH - 4.0, y_min=-5.5, x_max=3 * _PITCH + 4.0, y_max=-2.5),
                    ],
                    courtyard_mm=RectMM(x_min=-4.3, y_min=-6.0, x_max=6 * _PITCH + 4.3, y_max=19 * _PITCH + 3.0),
                    height_mm=12.0,
                ),
            ],
        ),
        FootprintDef(
            footprint_id="mod_oled_096_4p",
            name="0.96-inch I2C OLED Module (4-Pin)",
            category="module",
            orientation_sensitive=True,
            polarity_marker=PolarityMarker(type="pin1_notch", physical_pin="1", local_side="north"),
            is_flush_mounted=True,
            allow_bent_lead=False,
            max_bent_lead_grids=0,
            is_adjustable=True,
            access_keepout_side="top",
            mounting_variants=[
                MountingVariant(
                    variant_id="socketed",
                    pins=[
                        PhysicalPinSpec(physical_pin=str(i + 1), dx=i, dy=0, lead_diameter_mm=0.65)
                        for i in range(4)
                    ],
                    body_rects_mm=[
                        RectMM(x_min=-1.5, y_min=-1.5, x_max=3 * _PITCH + 1.5, y_max=1.5),
                        RectMM(x_min=-9.7, y_min=1.5, x_max=3 * _PITCH + 9.7, y_max=27.0),
                    ],
                    support_rects_mm=[
                        RectMM(x_min=-1.27, y_min=-1.27, x_max=3 * _PITCH + 1.27, y_max=1.27),
                    ],
                    courtyard_mm=RectMM(x_min=-10.2, y_min=-2.0, x_max=3 * _PITCH + 10.2, y_max=27.5),
                    height_mm=19.5,
                    under_body_clearance_mm=8.0,
                    socket_bom_spec="2.54mm 排母 1x4 × 1",
                ),
                MountingVariant(
                    variant_id="standard",
                    pins=[
                        PhysicalPinSpec(physical_pin=str(i + 1), dx=i, dy=0, lead_diameter_mm=0.65)
                        for i in range(4)
                    ],
                    body_rects_mm=[
                        RectMM(x_min=-1.5, y_min=-1.5, x_max=3 * _PITCH + 1.5, y_max=1.5),
                        RectMM(x_min=-9.7, y_min=1.5, x_max=3 * _PITCH + 9.7, y_max=27.0),
                    ],
                    courtyard_mm=RectMM(x_min=-10.2, y_min=-2.0, x_max=3 * _PITCH + 10.2, y_max=27.5),
                    height_mm=11.0,
                ),
            ],
        ),
        FootprintDef(
            footprint_id="mod_buck_ams1117",
            name="AMS1117 3-Pin Regulator Module",
            category="module",
            orientation_sensitive=True,
            polarity_marker=PolarityMarker(type="pin1_notch", physical_pin="1", local_side="west"),
            is_flush_mounted=True,
            allow_bent_lead=False,
            max_bent_lead_grids=0,
            is_adjustable=False,
            mounting_variants=[
                MountingVariant(
                    variant_id="standard",
                    pins=[
                        PhysicalPinSpec(physical_pin="1", dx=0, dy=0, lead_diameter_mm=0.65),
                        PhysicalPinSpec(physical_pin="2", dx=1, dy=0, lead_diameter_mm=0.65),
                        PhysicalPinSpec(physical_pin="3", dx=2, dy=0, lead_diameter_mm=0.65),
                    ],
                    body_rects_mm=[RectMM(x_min=-2.0, y_min=-6.0, x_max=2 * _PITCH + 2.0, y_max=6.0)],
                    courtyard_mm=RectMM(x_min=-2.5, y_min=-6.5, x_max=2 * _PITCH + 2.5, y_max=6.5),
                    height_mm=9.0,
                )
            ],
        ),
        FootprintDef(
            footprint_id="mod_adc_ads1115",
            name="ADS1115 16-bit ADC Breakout (10-Pin)",
            category="module",
            orientation_sensitive=True,
            polarity_marker=PolarityMarker(type="pin1_notch", physical_pin="1", local_side="west"),
            is_flush_mounted=True,
            allow_bent_lead=False,
            max_bent_lead_grids=0,
            is_adjustable=False,
            mounting_variants=[
                MountingVariant(
                    variant_id="socketed",
                    pins=[
                        PhysicalPinSpec(physical_pin=str(i + 1), dx=i, dy=0, lead_diameter_mm=0.65)
                        for i in range(10)
                    ],
                    body_rects_mm=[RectMM(x_min=-1.5, y_min=-2.0, x_max=9 * _PITCH + 1.5, y_max=16.0)],
                    support_rects_mm=[RectMM(x_min=-1.27, y_min=-1.27, x_max=9 * _PITCH + 1.27, y_max=1.27)],
                    courtyard_mm=RectMM(x_min=-2.0, y_min=-2.5, x_max=9 * _PITCH + 2.0, y_max=16.5),
                    height_mm=18.5,
                    under_body_clearance_mm=8.0,
                    socket_bom_spec="2.54mm 排母 1x10 × 1",
                ),
                MountingVariant(
                    variant_id="standard",
                    pins=[
                        PhysicalPinSpec(physical_pin=str(i + 1), dx=i, dy=0, lead_diameter_mm=0.65)
                        for i in range(10)
                    ],
                    body_rects_mm=[RectMM(x_min=-1.5, y_min=-2.0, x_max=9 * _PITCH + 1.5, y_max=16.0)],
                    courtyard_mm=RectMM(x_min=-2.0, y_min=-2.5, x_max=9 * _PITCH + 2.0, y_max=16.5),
                    height_mm=10.0,
                ),
            ],
        ),
    ]
    return {fp.footprint_id: fp for fp in fps}


FOOTPRINT_LIBRARY: dict[str, FootprintDef] = _build_footprint_library()


def get_footprint(footprint_id: str) -> FootprintDef:
    """Return a deep copy of a FootprintDef from FOOTPRINT_LIBRARY."""
    if footprint_id not in FOOTPRINT_LIBRARY:
        raise KeyError(f"Unknown footprint_id {footprint_id!r}")
    return FOOTPRINT_LIBRARY[footprint_id].model_copy(deep=True)
