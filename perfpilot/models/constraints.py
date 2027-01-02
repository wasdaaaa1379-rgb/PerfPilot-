"""Section 4.6: Physical and signal layout constraints."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import Field

from perfpilot.models.common import BoardEdge, GridPoint, PerfModel, RotationDeg

ConstraintSource = Literal["user", "ai_suggested", "schematic", "preset"]
GroundingTopology = Literal[
    "continuous_ground",
    "star_ground",
    "split_ground",
    "single_point_connection",
    "custom",
]


class FunctionalGroup(PerfModel):
    """Logical functional module grouping for co-located placement."""

    group_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    domain: str = Field(min_length=1)
    member_refdes: list[str] = Field(default_factory=list)
    cohesion_weight: float = Field(default=1.0, ge=0)
    source: ConstraintSource = "user"
    confirmed_by_user: bool = True


class ProximityRule(PerfModel):
    """Maximum Manhattan distance constraint between components/pins (e.g., decoupling caps)."""

    source_refdes: str = Field(min_length=1)
    target_refdes: str = Field(min_length=1)
    target_pins: list[str] = Field(default_factory=list)
    max_manhattan_dist: int = Field(ge=1)
    priority: float = Field(default=1.0, ge=0)
    source: ConstraintSource = "user"
    confirmed_by_user: bool = True


class EdgePreference(PerfModel):
    """Board edge preference for connectors, controls, or modules."""

    refdes: str = Field(min_length=1)
    preferred_edge: BoardEdge = "any"
    face_outward: bool = True


class IsolationRule(PerfModel):
    """Minimum grid gap between two functional groups."""

    group_a_id: str = Field(min_length=1)
    group_b_id: str = Field(min_length=1)
    min_gap_grids: int = Field(ge=1)
    source: ConstraintSource = "user"
    confirmed_by_user: bool = True


class GroundingRule(PerfModel):
    """Grounding topology and return-path constraints."""

    topology: GroundingTopology = "continuous_ground"
    ground_nets: list[str] = Field(default_factory=list)
    preferred_connection_points: list[GridPoint] = Field(default_factory=list)
    forbidden_connections: list[tuple[str, str]] = Field(default_factory=list)
    return_path_constraints: dict[str, Any] | None = None
    priority: float = Field(default=1.0, ge=0)
    source: ConstraintSource = "user"
    confirmed_by_user: bool = True


class NetRule(PerfModel):
    """Per-net routing preferences and restrictions."""

    net_id: str = Field(min_length=1)
    max_length_grids: int | None = Field(default=None, ge=1)
    prefer_bus_trunk: bool = False
    forbid_top_jumper: bool = False
    forbid_bottom_ok_wire: bool = False
    weight: float = Field(default=1.0, ge=0)


class TestPointReq(PerfModel):
    """Required test point pad on a net."""

    net_id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    require_adjacent_gnd: bool = False


def normalize_pin_swap_map(pin_swap_map: Mapping[str, str] | None) -> dict[str, str]:
    """Return a canonical pin_swap_map with identity (k == v) entries removed."""
    if not pin_swap_map:
        return {}
    return {str(k): str(v) for k, v in pin_swap_map.items() if str(k) != str(v)}


class LockedPlacement(PerfModel):
    """User-locked component placement."""

    refdes: str = Field(min_length=1)
    origin: GridPoint
    rotation: RotationDeg
    variant_id: str = Field(min_length=1)
    pin_swap_map: dict[str, str] | None = None


class CraftPreferences(PerfModel):
    """Soldering and fabrication craft preferences."""

    allow_bent_lead_reuse: bool = True
    allow_upright_axial: bool = False
    allow_bottom_insulated_wire: bool = True
    bottom_ok_wire_penalty: float = Field(default=10.0, ge=0)
    prefer_orthogonal_jumpers: bool = True
    max_stacked_insulated_wires: int = Field(default=2, ge=1)
    max_top_wire_stack_height_mm: float = Field(default=2.5, gt=0)
    max_bottom_wire_stack_height_mm: float = Field(default=1.5, gt=0)
    allow_low_components_under_socketed_modules: bool = False
    max_under_socket_component_height_mm: float = Field(default=5.0, gt=0)
    max_bent_lead_grids_override: int | None = Field(default=None, ge=0, le=8)


class DesignConstraints(PerfModel):
    """Complete set of physical, grounding, locking, and craft constraints."""

    functional_groups: list[FunctionalGroup] = Field(default_factory=list)
    proximity_rules: list[ProximityRule] = Field(default_factory=list)
    edge_preferences: list[EdgePreference] = Field(default_factory=list)
    isolation_rules: list[IsolationRule] = Field(default_factory=list)
    grounding_rules: list[GroundingRule] = Field(default_factory=list)
    net_routing_rules: list[NetRule] = Field(default_factory=list)
    test_points: list[TestPointReq] = Field(default_factory=list)
    locked_placements: list[LockedPlacement] = Field(default_factory=list)
    craft_preferences: CraftPreferences = Field(default_factory=CraftPreferences)
