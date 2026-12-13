"""Section 4.3: Board specification, 5 physical micro-entities, and 7-layer occupancy model."""

from __future__ import annotations

from typing import Literal, Union

from pydantic import Field, model_validator

from perfpilot.models.common import GridPoint, GridRect, PerfModel, RectMM

BoardType = Literal["isolated_pad", "stripboard", "breadboard_perf"]
ColLabelStyle = Literal["A-Z", "1-N"]
RowLabelStyle = Literal["1-N", "A-Z"]
WireTerminationMode = Literal["through_hole", "bottom_pad_surface"]


class BoardSizeMM(PerfModel):
    """Physical outer board dimensions in millimeters."""

    width_mm: float = Field(gt=0)
    height_mm: float = Field(gt=0)


class EdgeMarginMM(PerfModel):
    """Distance from outermost hole centers to board edges in millimeters."""

    top: float = Field(ge=0)
    bottom: float = Field(ge=0)
    left: float = Field(ge=0)
    right: float = Field(ge=0)


class CoordinateLabels(PerfModel):
    """Coordinate labeling convention for silkscreen and paper templates."""

    col_style: ColLabelStyle = "1-N"
    row_style: RowLabelStyle = "A-Z"
    fiducial_corner: Literal["top_left"] = "top_left"


class BoardSpec(PerfModel):
    """Perfboard physical specification and geometric consistency parameters."""

    preset_id: str | None = None
    board_type: BoardType = "isolated_pad"
    cols: int = Field(gt=0)
    rows: int = Field(gt=0)
    pitch_mm: float = Field(default=2.54, gt=0)
    board_size_mm: BoardSizeMM
    edge_margin_mm: EdgeMarginMM
    hole_diameter_mm: float = Field(default=1.0, gt=0)
    pad_outer_diameter_mm: float = Field(default=1.8, gt=0)
    manufacturing_tolerance_mm: float = Field(default=0.2, ge=0)
    hole_capacity_default: Literal[1] = 1
    solder_joint_max_attachments: int = Field(default=3, ge=1)
    coordinate_labels: CoordinateLabels = Field(default_factory=CoordinateLabels)
    mounting_holes: list[GridPoint] = Field(default_factory=list)
    keepout_zones: list[GridRect] = Field(default_factory=list)
    preconnected_groups: list[list[GridPoint]] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_geometry_consistency(self) -> BoardSpec:
        if not (self.hole_diameter_mm < self.pad_outer_diameter_mm < self.pitch_mm):
            raise ValueError(
                "Must satisfy hole_diameter_mm < pad_outer_diameter_mm < pitch_mm; "
                f"got {self.hole_diameter_mm}, {self.pad_outer_diameter_mm}, {self.pitch_mm}"
            )

        expected_w = self.edge_margin_mm.left + (self.cols - 1) * self.pitch_mm + self.edge_margin_mm.right
        expected_h = self.edge_margin_mm.top + (self.rows - 1) * self.pitch_mm + self.edge_margin_mm.bottom
        max_err = 2.0 * self.manufacturing_tolerance_mm + 1e-9

        if abs(expected_w - self.board_size_mm.width_mm) > max_err:
            raise ValueError(
                f"Board width_mm ({self.board_size_mm.width_mm}) inconsistent with margins/cols/pitch "
                f"(expected {expected_w:.3f} +/- {max_err:.3f})"
            )
        if abs(expected_h - self.board_size_mm.height_mm) > max_err:
            raise ValueError(
                f"Board height_mm ({self.board_size_mm.height_mm}) inconsistent with margins/rows/pitch "
                f"(expected {expected_h:.3f} +/- {max_err:.3f})"
            )

        for pt in self.mounting_holes:
            self._check_point_in_bounds(pt, "mounting_holes")

        for rect in self.keepout_zones:
            if not (0 <= rect.x_min <= rect.x_max < self.cols and 0 <= rect.y_min <= rect.y_max < self.rows):
                raise ValueError(f"keepout_zone {rect} out of board bounds ({self.cols}x{self.rows})")

        for group in self.preconnected_groups:
            for pt in group:
                self._check_point_in_bounds(pt, "preconnected_groups")

        return self

    def _check_point_in_bounds(self, pt: GridPoint, field_name: str) -> None:
        if not (0 <= pt.x < self.cols and 0 <= pt.y < self.rows):
            raise ValueError(f"{field_name} point {pt} out of board bounds ({self.cols}x{self.rows})")


class LeadTerminal(PerfModel):
    """Physical metal lead of a component pin."""

    kind: Literal["lead_terminal"] = "lead_terminal"
    refdes: str = Field(min_length=1)
    physical_pin: str = Field(min_length=1)
    logical_pin: str = Field(min_length=1)
    hole_coord: GridPoint
    lead_diameter_mm: float = Field(gt=0)
    can_bend_tail: bool = False


class WireTerminal(PerfModel):
    """Start or end terminal of a routed wire."""

    kind: Literal["wire_terminal"] = "wire_terminal"
    routing_id: str = Field(min_length=1)
    net_id: str = Field(min_length=1)
    termination_mode: WireTerminationMode
    coord: GridPoint
    wire_diameter_mm: float = Field(gt=0)


class TestPinOccupant(PerfModel):
    """Test pin inserted into a perfboard hole."""

    kind: Literal["test_pin"] = "test_pin"
    label: str = Field(min_length=1)
    net_id: str = Field(min_length=1)


class MountingHoleOccupant(PerfModel):
    """Mechanical mounting screw hole (non-solderable)."""

    kind: Literal["mounting_hole"] = "mounting_hole"
    note: str | None = None


HoleOccupant = Union[LeadTerminal, WireTerminal, TestPinOccupant, MountingHoleOccupant]


class Hole(PerfModel):
    """Mechanical drilled hole at (x, y) on the board."""

    coord: GridPoint
    diameter_mm: float = Field(gt=0)
    capacity: Literal[1] = 1
    occupant: HoleOccupant | None = None

    @model_validator(mode="after")
    def _validate_occupant(self) -> Hole:
        if isinstance(self.occupant, WireTerminal) and self.occupant.termination_mode != "through_hole":
            raise ValueError(
                "Only through_hole WireTerminal may occupy a Hole; "
                f"got termination_mode={self.occupant.termination_mode!r}"
            )
        return self


class Pad(PerfModel):
    """Bottom copper annular ring surrounding a Hole."""

    coord: GridPoint
    outer_diameter_mm: float = Field(gt=0)
    net_ids: set[str] = Field(default_factory=set)
    is_preconnected_group_id: str | None = None


AttachedTerminal = Union[LeadTerminal, WireTerminal]


class SolderJoint(PerfModel):
    """Physical solder fillet formed on a bottom Pad."""

    coord: GridPoint
    attached_terminals: list[AttachedTerminal] = Field(default_factory=list)
    estimated_fillet_radius_mm: float = Field(gt=0)
    requires_soldering: bool = True


class BoardGridState(PerfModel):
    """7-layer physical space occupancy model."""

    hole_occupancy: dict[str, Hole] = Field(default_factory=dict)
    bottom_pad_net: dict[str, Pad] = Field(default_factory=dict)
    top_body_occupancy: dict[str, list[RectMM]] = Field(default_factory=dict)
    top_wire_occupancy: list[str] = Field(default_factory=list)
    bottom_bare_occupancy: list[str] = Field(default_factory=list)
    bottom_insulated_occupancy: list[str] = Field(default_factory=list)
    solder_joint_occupancy: dict[str, SolderJoint] = Field(default_factory=dict)
