"""Section 4.4: Strict separation of logical PartDefinition and physical FootprintDef."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, model_validator

from perfpilot.models.common import GridPoint, LocalSide, PerfModel, RectMM

PartFamily = Literal[
    "resistor",
    "capacitor",
    "diode",
    "led",
    "transistor",
    "opamp",
    "timer",
    "logic_ic",
    "mcu",
    "regulator",
    "module",
    "connector",
    "trimmer",
    "generic",
]

ElectricalPinType = Literal["input", "output", "power", "ground", "passive", "nc"]

FootprintCategory = Literal[
    "axial",
    "radial",
    "dip",
    "header",
    "module",
    "connector",
    "trimmer",
]

PolarityMarkerType = Literal[
    "pin1_notch",
    "cathode_band",
    "plus_sign",
    "flat_edge",
    "key_slot",
]

MountingStyle = Literal["standard", "axial_flat", "axial_upright"]
ApproachConeSide = Literal["any", "north", "south", "east", "west"]


class LogicalPinDef(PerfModel):
    """Logical pin definition in a PartDefinition."""

    logical_pin: str = Field(min_length=1)
    pin_name: str = Field(min_length=1)
    electrical_type: ElectricalPinType


class SubunitDef(PerfModel):
    """One swappable logical subunit (e.g., op-amp A or B inside NE5532)."""

    unit_id: str = Field(min_length=1)
    ordered_pins: list[str] = Field(min_length=1)


class SubunitSwapGroup(PerfModel):
    """Group of identical swappable logical subunits sharing fixed power/control pins."""

    group_id: str = Field(min_length=1)
    shared_fixed_pins: list[str] = Field(default_factory=list)
    units: list[SubunitDef] = Field(min_length=2)
    precondition: Literal["identical_role_and_shared_power"] = "identical_role_and_shared_power"

    @model_validator(mode="after")
    def _validate_units(self) -> SubunitSwapGroup:
        unit_ids = [u.unit_id for u in self.units]
        if len(set(unit_ids)) != len(unit_ids):
            raise ValueError(f"Duplicate unit_id in SubunitSwapGroup {self.group_id!r}")
        pin_len = len(self.units[0].ordered_pins)
        for u in self.units[1:]:
            if len(u.ordered_pins) != pin_len:
                raise ValueError(
                    f"All units in SubunitSwapGroup {self.group_id!r} must have identical ordered_pins length"
                )
        return self


class ElectricalRatings(PerfModel):
    """Reference electrical limits of a logical part."""

    max_voltage_v: float | None = Field(default=None, gt=0)
    max_current_ma: float | None = Field(default=None, gt=0)
    max_power_mw: float | None = Field(default=None, gt=0)


class PartDefinition(PerfModel):
    """Pure logical/electrical component definition (zero physical dimensions)."""

    part_def_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    part_family: PartFamily
    pins: list[LogicalPinDef] = Field(min_length=1)
    is_polarized: bool
    swappable_pin_groups: list[list[str]] = Field(default_factory=list)
    allow_shared_physical_pin_groups: list[list[str]] = Field(default_factory=list)
    internal_shorted_pin_groups: list[list[str]] = Field(default_factory=list)
    swappable_subunits: list[SubunitSwapGroup] = Field(default_factory=list)
    default_electrical_ratings: ElectricalRatings | None = None
    compatible_footprint_ids: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_pins_and_groups(self) -> PartDefinition:
        pin_ids = [p.logical_pin for p in self.pins]
        if len(set(pin_ids)) != len(pin_ids):
            raise ValueError(f"Duplicate logical_pin in PartDefinition {self.part_def_id!r}")
        valid_pins = set(pin_ids)

        for grp in self.swappable_pin_groups:
            if len(grp) < 2:
                raise ValueError("Each swappable_pin_groups entry must have at least 2 pins")
            for p in grp:
                if p not in valid_pins:
                    raise ValueError(f"swappable_pin_groups references unknown logical_pin {p!r}")

        for grp in self.allow_shared_physical_pin_groups:
            if len(grp) < 2:
                raise ValueError("Each allow_shared_physical_pin_groups entry must have at least 2 pins")
            for p in grp:
                if p not in valid_pins:
                    raise ValueError(f"allow_shared_physical_pin_groups references unknown logical_pin {p!r}")

        for grp in self.internal_shorted_pin_groups:
            if len(grp) < 2:
                raise ValueError("Each internal_shorted_pin_groups entry must have at least 2 pins")
            for p in grp:
                if p not in valid_pins:
                    raise ValueError(f"internal_shorted_pin_groups references unknown logical_pin {p!r}")

        for sg in self.swappable_subunits:
            for p in sg.shared_fixed_pins:
                if p not in valid_pins:
                    raise ValueError(f"SubunitSwapGroup {sg.group_id!r} references unknown shared pin {p!r}")
            for unit in sg.units:
                for p in unit.ordered_pins:
                    if p not in valid_pins:
                        raise ValueError(
                            f"SubunitSwapGroup {sg.group_id!r} unit {unit.unit_id!r} references unknown pin {p!r}"
                        )
        return self


class PolarityMarker(PerfModel):
    """Pure mechanical/visual orientation marker on a physical footprint."""

    type: PolarityMarkerType
    physical_pin: str = Field(min_length=1)
    local_side: LocalSide


class PhysicalPinSpec(PerfModel):
    """Physical pin offset in grid units relative to footprint local origin."""

    physical_pin: str = Field(min_length=1)
    dx: int
    dy: int
    lead_diameter_mm: float = Field(gt=0)


class SolderAccessZone(PerfModel):
    """Bottom-side soldering iron approach clearance zone."""

    pad_offset: GridPoint
    approach_cone_side: ApproachConeSide = "any"
    min_clear_radius_mm: float = Field(gt=0)


class MountingVariant(PerfModel):
    """One physical mounting posture of a FootprintDef."""

    variant_id: str = Field(min_length=1)
    mounting_style: MountingStyle = "standard"
    span_grids: int | None = Field(default=None, gt=0)
    pins: list[PhysicalPinSpec] = Field(min_length=1)
    body_rects_mm: list[RectMM] = Field(min_length=1)
    support_rects_mm: list[RectMM] = Field(default_factory=list)
    courtyard_mm: RectMM
    height_mm: float = Field(gt=0)
    under_body_clearance_mm: float = Field(default=0.0, ge=0.0)
    socket_bom_spec: str | None = None
    clearance_keepout_mm: RectMM | None = None
    solder_access_zones: list[SolderAccessZone] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_pins(self) -> MountingVariant:
        phys_ids = [p.physical_pin for p in self.pins]
        if len(set(phys_ids)) != len(phys_ids):
            raise ValueError(f"Duplicate physical_pin in MountingVariant {self.variant_id!r}")
        coords = [(p.dx, p.dy) for p in self.pins]
        if len(set(coords)) != len(coords):
            raise ValueError(f"Duplicate pin (dx, dy) offset in MountingVariant {self.variant_id!r}")
        return self


class FootprintDef(PerfModel):
    """Pure physical footprint definition (zero electrical attributes)."""

    footprint_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    category: FootprintCategory
    origin_definition: str = "pin_1_grid_center"
    orientation_sensitive: bool
    polarity_marker: PolarityMarker | None = None
    is_flush_mounted: bool
    allow_bent_lead: bool
    max_bent_lead_grids: int | None = Field(default=2, ge=0, le=8)
    min_lead_bend_radius_mm: float | None = Field(default=1.0, gt=0)
    is_adjustable: bool
    access_keepout_side: LocalSide | None = None
    mounting_variants: list[MountingVariant] = Field(min_length=1)
    parametric_spec: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _validate_variants(self) -> FootprintDef:
        variant_ids = [v.variant_id for v in self.mounting_variants]
        if len(set(variant_ids)) != len(variant_ids):
            raise ValueError(f"Duplicate variant_id in FootprintDef {self.footprint_id!r}")
        if self.polarity_marker is not None:
            for v in self.mounting_variants:
                phys_set = {p.physical_pin for p in v.pins}
                if self.polarity_marker.physical_pin not in phys_set:
                    raise ValueError(
                        f"polarity_marker physical_pin {self.polarity_marker.physical_pin!r} "
                        f"not found in variant {v.variant_id!r}"
                    )
        return self


def is_symmetric_nonpolar_2pin(
    part_def: PartDefinition,
    footprint_def: FootprintDef | None = None,
) -> bool:
    """Return True for non-polarized symmetric 2-pin passives (resistors, non-polar ceramic caps)."""
    if part_def.is_polarized or len(part_def.pins) != 2:
        return False
    if footprint_def is not None and footprint_def.orientation_sensitive:
        return False
    return True
