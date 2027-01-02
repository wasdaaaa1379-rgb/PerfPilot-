"""Section 4.5: Canonical netlist, component instances, nets, and dual-graph NetTies."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from perfpilot.models.common import GridPoint, PerfModel

RoleHint = Literal[
    "decoupling_cap",
    "opamp",
    "mcu",
    "power_reg",
    "connector",
    "module",
    "generic",
]

NetClass = Literal[
    "power",
    "ground",
    "analog_sensitive",
    "high_freq",
    "digital",
    "signal",
]

NetStatus = Literal["normal", "single_pin_floating"]
SensitivityLevel = Literal["low", "medium", "high"]
AttributeSource = Literal["schematic", "user_defined", "ai_inferred"]
NetTieImplementation = Literal["single_pad_bridge", "zero_ohm_resistor"]
NetlistSourceType = Literal[
    "kicad_net",
    "easyeda_std_net",
    "csv_json",
    "schematic_image_exp",
    "manual",
]
HeaderInterfaceMode = Literal["bare_clip", "mated_plug"]


class InstanceOverrides(PerfModel):
    """Instance-level override flags for pin/subunit swapping."""

    disable_pin_swap: bool = False
    disable_subunit_swap: bool = False


class ComponentInstance(PerfModel):
    """Logical component instance in a netlist (AGENTS.md fix #2: required value + optional part_number)."""

    refdes: str = Field(min_length=1)
    part_def_id: str = Field(min_length=1)
    footprint_id: str = Field(min_length=1)
    value: str = Field(min_length=1)
    part_number: str | None = None
    source_footprint: str | None = None
    preferred_variant_id: str | None = None
    role_hint: RoleHint = "generic"
    nc_pins: list[str] = Field(default_factory=list)
    subunit_assignments: dict[str, str] = Field(default_factory=dict)
    instance_overrides: InstanceOverrides | None = None
    pin_aliases: dict[str, str] = Field(default_factory=dict)
    polarity_verified: bool = False
    header_interface_mode: HeaderInterfaceMode = "bare_clip"
    header_group_id: str | None = None
    independent_refdes: bool = False


class NetNode(PerfModel):
    """Endpoint connecting a component's logical pin to a net."""

    refdes: str = Field(min_length=1)
    logical_pin: str = Field(min_length=1)


class ElectricalSpec(PerfModel):
    """Optional fine-grained electrical attributes for a net."""

    voltage_min_v: float | None = None
    voltage_max_v: float | None = None
    current_max_ma: float | None = Field(default=None, ge=0)
    freq_max_hz: float | None = Field(default=None, ge=0)
    edge_rate_ns: float | None = Field(default=None, gt=0)
    sensitivity: SensitivityLevel | None = None
    wire_preference: str | None = None
    recommended_wire_spec: str | None = None
    min_clearance_mm: float | None = Field(default=None, ge=0)
    attribute_source: AttributeSource | None = None


class NetDef(PerfModel):
    """Logical net definition (original net_id is never erased even with NetTies)."""

    net_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    net_class: NetClass
    nodes: list[NetNode] = Field(min_length=1)
    net_status: NetStatus = "normal"
    electrical_spec: ElectricalSpec | None = None
    verified_by_user: bool = False
    external_supply_confirmed: bool = False

    @model_validator(mode="after")
    def _validate_net_nodes(self) -> NetDef:
        if len(self.nodes) == 1 and self.net_status != "single_pin_floating":
            raise ValueError(
                f"Net {self.net_id!r} has only 1 node and must have net_status='single_pin_floating'"
            )
        if len(self.nodes) >= 2 and self.net_status != "normal":
            raise ValueError(
                f"Net {self.net_id!r} has {len(self.nodes)} nodes and must have net_status='normal'"
            )
        return self


class NetTieDef(PerfModel):
    """Dual-graph NetTie declaration (single_pad_bridge vs zero_ohm_resistor)."""

    tie_id: str = Field(min_length=1)
    connected_nets: list[str] = Field(min_length=2)
    implementation: NetTieImplementation
    bound_resistor_refdes: str | None = None
    anchor_pad: GridPoint | None = None
    confirmed_by_user: bool = False

    @model_validator(mode="after")
    def _validate_net_tie(self) -> NetTieDef:
        if len(set(self.connected_nets)) < 2:
            raise ValueError(f"NetTieDef {self.tie_id!r} must connect at least 2 distinct nets")
        if self.implementation == "zero_ohm_resistor":
            if not self.bound_resistor_refdes or not self.bound_resistor_refdes.strip():
                raise ValueError(
                    f"NetTieDef {self.tie_id!r} with implementation='zero_ohm_resistor' "
                    "requires non-empty bound_resistor_refdes"
                )
        return self


class UncertainItem(PerfModel):
    """Netlist import or recognition item requiring user confirmation."""

    item_id: str = Field(min_length=1)
    target_ref: str = Field(min_length=1)
    message: str = Field(min_length=1)
    resolved: bool = False
    blocking_kind: Literal["confirmable", "structural_error"] = "confirmable"


class VerificationChecklist(PerfModel):
    """Mandatory manual netlist verification status."""

    power_nets_checked: bool = False
    ic_pins_checked: bool = False
    polarity_checked: bool = False
    all_uncertains_resolved: bool = False


class CanonicalNetlist(PerfModel):
    """Normalized netlist container."""

    source_type: NetlistSourceType
    components: list[ComponentInstance] = Field(default_factory=list)
    nets: list[NetDef] = Field(default_factory=list)
    net_ties: list[NetTieDef] = Field(default_factory=list)
    uncertain_items: list[UncertainItem] = Field(default_factory=list)
    verification_checklist: VerificationChecklist = Field(default_factory=VerificationChecklist)

    @model_validator(mode="after")
    def _validate_integrity(self) -> CanonicalNetlist:
        comp_map: dict[str, ComponentInstance] = {}
        for comp in self.components:
            if comp.refdes in comp_map:
                raise ValueError(f"Duplicate component refdes {comp.refdes!r}")
            comp_map[comp.refdes] = comp

        net_ids: set[str] = set()
        for net in self.nets:
            if net.net_id in net_ids:
                raise ValueError(f"Duplicate net_id {net.net_id!r}")
            net_ids.add(net.net_id)

            for node in net.nodes:
                comp = comp_map.get(node.refdes)
                if comp is None:
                    raise ValueError(f"Net {net.net_id!r} references unknown component {node.refdes!r}")
                if node.logical_pin in comp.nc_pins:
                    raise ValueError(
                        f"NC pin {node.refdes}.{node.logical_pin} cannot appear in Net {net.net_id!r}"
                    )

        tie_ids: set[str] = set()
        for tie in self.net_ties:
            if tie.tie_id in tie_ids:
                raise ValueError(f"Duplicate tie_id {tie.tie_id!r}")
            tie_ids.add(tie.tie_id)
            for nid in tie.connected_nets:
                if nid not in net_ids:
                    raise ValueError(f"NetTie {tie.tie_id!r} references unknown net {nid!r}")
            if tie.bound_resistor_refdes is not None and tie.bound_resistor_refdes not in comp_map:
                raise ValueError(
                    f"NetTie {tie.tie_id!r} bound_resistor_refdes {tie.bound_resistor_refdes!r} "
                    "does not exist in components"
                )

        return self
