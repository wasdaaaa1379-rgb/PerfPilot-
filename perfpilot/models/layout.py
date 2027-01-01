"""Sections 4.7 & 4.8: Placements, PhysicalSegment, RoutingSolution, DRC, Scoring, and LayoutCandidate."""

from __future__ import annotations

from typing import Literal, Union

from pydantic import Field, model_validator

from perfpilot.models.board import LeadTerminal, SolderJoint, WireTerminal
from perfpilot.models.common import GridPoint, LocalSide, PerfModel, RectMM, RotationDeg
from perfpilot.models.netlist import NetTieImplementation

SegmentLayer = Literal["bottom_bare", "bottom_bent_lead", "top_insulated", "bottom_insulated"]
BareRoutingMethod = Literal["solder_bridge", "tinned_copper_wire"]
TopJumperWireSpec = Literal["insulated_solid_24awg", "silicone_24awg", "enameled_wire"]
BottomOkWireSpec = Literal["ok_wire_30awg", "enameled_0.3mm"]

StrategyProfile = Literal["easy_solder", "signal_layout_first", "compact", "custom"]
SolveStatus = Literal["success", "partial", "failed"]
FailureCode = Literal[
    "insufficient_channels",
    "locked_conflict",
    "board_overflow",
    "unavoidable_crossing",
    "timeout",
    "cancelled",
]
SolderabilityStatus = Literal["pass_clean", "pass_with_risk_confirmation", "blocked_invalid"]
RankTier = Literal["valid", "invalid"]
ViolationSeverity = Literal["error", "warning", "info"]
ActionLevel = Literal["blocking_error", "confirm_required", "advisory"]
DrcLayer = Literal["geometry", "electrical", "soldering", "craft_sequence"]
RiskOrigin = Literal["actual_contact", "routing_introduced", "package_inherent", "process_congestion"]


class PlacementItem(PerfModel):
    """Placed component instance (AGENTS.md fix #1: occupied_body_rects_mm + occupied_courtyard_mm)."""

    refdes: str = Field(min_length=1)
    variant_id: str = Field(min_length=1)
    origin: GridPoint
    rotation: RotationDeg
    pin_swap_map: dict[str, str] = Field(default_factory=dict)
    pin_grid_map: dict[str, GridPoint]
    occupied_body_rects_mm: list[RectMM] = Field(min_length=1)
    occupied_support_rects_mm: list[RectMM] = Field(default_factory=list)
    occupied_courtyard_mm: RectMM
    under_body_clearance_mm: float = Field(default=0.0, ge=0.0)
    board_access_edge: LocalSide | None = None
    is_locked: bool = False


class BendInfo(PerfModel):
    """Bend count and radius constraints for a PhysicalSegment."""

    bend_count: int = Field(default=0, ge=0)
    min_bend_radius_mm: float = Field(default=1.0, ge=0)
    max_allowed_bends: int | None = Field(default=None, ge=0)


SegmentTerminal = Union[LeadTerminal, WireTerminal]


class PhysicalSegment(PerfModel):
    """Unified physical segment primitive shared by DRC and collision checking."""

    segment_id: str = Field(min_length=1)
    source_routing_id: str = Field(min_length=1)
    net_id: str = Field(min_length=1)
    layer: SegmentLayer
    start_terminal: SegmentTerminal
    end_terminal: SegmentTerminal
    waypoints: list[GridPoint] = Field(min_length=2)
    width_or_diameter_mm: float = Field(gt=0)
    height_mm: float = Field(gt=0)
    stack_order: int = Field(default=0, ge=0)
    is_insulated: bool
    bend_info: BendInfo = Field(default_factory=BendInfo)
    required_clearance_mm: float = Field(default=0.3, ge=0)


class BottomBareTrace(PerfModel):
    """Bottom-side bare trace (solder bridge or tinned copper wire)."""

    trace_id: str = Field(min_length=1)
    net_id: str = Field(min_length=1)
    start_pad: GridPoint
    end_pad: GridPoint
    path_points: list[GridPoint] = Field(min_length=2)
    routing_method: BareRoutingMethod
    trace_width_mm: float = Field(gt=0)
    wire_diameter_mm: float = Field(gt=0)
    solder_joint_pads: list[GridPoint] = Field(default_factory=list)
    is_power_trunk: bool = False
    min_clearance_mm: float = Field(default=0.3, ge=0)
    crossing_risk: float = Field(default=0.0, ge=0)

    @model_validator(mode="after")
    def _validate_endpoints(self) -> BottomBareTrace:
        if self.path_points[0] != self.start_pad or self.path_points[-1] != self.end_pad:
            raise ValueError(
                f"BottomBareTrace {self.trace_id!r} endpoints ({self.start_pad} -> {self.end_pad}) "
                f"do not match path_points ({self.path_points[0]} -> {self.path_points[-1]})"
            )
        return self


class BentLeadBridge(PerfModel):
    """Component lead bent on the bottom side to bridge directly to a target pad."""

    bridge_id: str = Field(min_length=1)
    net_id: str = Field(min_length=1)
    source_refdes: str = Field(min_length=1)
    source_physical_pin: str = Field(min_length=1)
    target_pad: GridPoint
    target_refdes_pin: str | None = None
    path_points: list[GridPoint] = Field(min_length=2)
    lead_diameter_mm: float = Field(gt=0)
    min_bend_radius_mm: float = Field(default=1.0, gt=0)
    bend_length_grids: int = Field(ge=1, le=8)

    @model_validator(mode="after")
    def _validate_endpoints(self) -> BentLeadBridge:
        if self.path_points[-1] != self.target_pad:
            raise ValueError(
                f"BentLeadBridge {self.bridge_id!r} target_pad ({self.target_pad}) "
                f"does not match path_points[-1] ({self.path_points[-1]})"
            )
        is_ortho = all(
            self.path_points[i].x == self.path_points[i + 1].x
            or self.path_points[i].y == self.path_points[i + 1].y
            for i in range(len(self.path_points) - 1)
        )
        if is_ortho:
            actual_len = sum(
                abs(self.path_points[i + 1].x - self.path_points[i].x)
                + abs(self.path_points[i + 1].y - self.path_points[i].y)
                for i in range(len(self.path_points) - 1)
            )
            if actual_len != self.bend_length_grids:
                raise ValueError(
                    f"BentLeadBridge {self.bridge_id!r} bend_length_grids ({self.bend_length_grids}) "
                    f"does not match actual orthogonal path length ({actual_len})"
                )
        return self


class TopInsulatedJumper(PerfModel):
    """Top-side insulated jumper inserted into empty through-holes at both ends."""

    jumper_id: str = Field(min_length=1)
    net_id: str = Field(min_length=1)
    start_hole: GridPoint
    end_hole: GridPoint
    waypoints: list[GridPoint] = Field(min_length=2)
    is_insulated: Literal[True] = True
    wire_spec: TopJumperWireSpec = "insulated_solid_24awg"
    wire_outer_diameter_mm: float = Field(default=1.0, gt=0)
    height_mm: float = Field(default=1.0, gt=0)
    length_mm: float = Field(gt=0)

    @model_validator(mode="after")
    def _validate_endpoints(self) -> TopInsulatedJumper:
        if self.waypoints[0] != self.start_hole or self.waypoints[-1] != self.end_hole:
            raise ValueError(
                f"TopInsulatedJumper {self.jumper_id!r} endpoints ({self.start_hole} -> {self.end_hole}) "
                f"do not match waypoints ({self.waypoints[0]} -> {self.waypoints[-1]})"
            )
        return self


class BottomInsulatedWire(PerfModel):
    """Bottom-side insulated OK/enameled wire surface-soldered to pads."""

    wire_id: str = Field(min_length=1)
    net_id: str = Field(min_length=1)
    start_pad: GridPoint
    end_pad: GridPoint
    waypoints: list[GridPoint] = Field(min_length=2)
    is_insulated: Literal[True] = True
    wire_spec: BottomOkWireSpec = "ok_wire_30awg"
    wire_outer_diameter_mm: float = Field(default=0.55, gt=0)
    height_mm: float = Field(default=0.55, gt=0)
    crossed_trace_ids: list[str] = Field(default_factory=list)
    length_mm: float = Field(gt=0)

    @model_validator(mode="after")
    def _validate_endpoints(self) -> BottomInsulatedWire:
        if self.waypoints[0] != self.start_pad or self.waypoints[-1] != self.end_pad:
            raise ValueError(
                f"BottomInsulatedWire {self.wire_id!r} endpoints ({self.start_pad} -> {self.end_pad}) "
                f"do not match waypoints ({self.waypoints[0]} -> {self.waypoints[-1]})"
            )
        return self


class NetTieRealization(PerfModel):
    """Realized physical NetTie location or bound 0-ohm resistor."""

    tie_id: str = Field(min_length=1)
    implementation: NetTieImplementation
    pad: GridPoint | None = None
    bound_resistor_refdes: str | None = None


TestPointMode = Literal["dedicated_pin", "probe_existing_pad"]


class TestPointPad(PerfModel):
    """Realized test point pad and optional adjacent GND pad."""

    net_id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    pad: GridPoint
    paired_gnd_pad: GridPoint | None = None
    realization_mode: TestPointMode = "dedicated_pin"
    paired_gnd_mode: TestPointMode = "probe_existing_pad"


class UnroutedNet(PerfModel):
    """Disconnected components of a net that failed to route."""

    net_id: str = Field(min_length=1)
    disconnected_components: list[list[GridPoint]] = Field(default_factory=list)
    reason: str = Field(min_length=1)


class RoutingSolution(PerfModel):
    """Complete physical routing solution."""

    bottom_bare_traces: list[BottomBareTrace] = Field(default_factory=list)
    bent_lead_bridges: list[BentLeadBridge] = Field(default_factory=list)
    top_insulated_jumpers: list[TopInsulatedJumper] = Field(default_factory=list)
    bottom_insulated_wires: list[BottomInsulatedWire] = Field(default_factory=list)
    solder_joints: list[SolderJoint] = Field(default_factory=list)
    physical_segments: list[PhysicalSegment] = Field(default_factory=list)
    net_tie_realizations: list[NetTieRealization] = Field(default_factory=list)
    test_point_pads: list[TestPointPad] = Field(default_factory=list)
    unrouted_nets: list[UnroutedNet] = Field(default_factory=list)


class FailureReason(PerfModel):
    """Structured failure diagnostic for partial or failed solves."""

    code: FailureCode
    detail: str = Field(min_length=1)
    involved_refdes: list[str] = Field(default_factory=list)
    involved_nets: list[str] = Field(default_factory=list)


class PrototypeVerification(PerfModel):
    """Real-world benchtop verification record (strictly separate from software DRC)."""

    prototype_verified: bool = False
    verified_by: str | None = None
    verified_at: str | None = None
    iron_tip_mm: float | None = Field(default=None, gt=0)
    solder_wire_mm: float | None = Field(default=None, gt=0)
    continuity_passed: bool | None = None
    power_on_passed: bool | None = None
    bench_notes: str = ""
    candidate_content_hash: str | None = Field(default=None, min_length=64, max_length=64)
    drc_status_at_verification: SolderabilityStatus | None = None
    drc_score_at_verification: float | None = Field(default=None, ge=0.0, le=100.0)
    drc_software_solderable_at_verification: bool | None = None

    @model_validator(mode="after")
    def _validate_consistency(self) -> PrototypeVerification:
        if self.prototype_verified and (self.continuity_passed is not True or self.power_on_passed is not True):
            raise ValueError(
                "prototype_verified=True requires both continuity_passed=True and power_on_passed=True"
            )
        if self.prototype_verified and (not self.verified_by or not self.verified_by.strip()):
            raise ValueError("prototype_verified=True requires non-empty verified_by")
        return self


class DrcViolation(PerfModel):
    """Single DRC violation or risk item."""

    violation_id: str = Field(min_length=1)
    code: str = Field(min_length=1)
    severity: ViolationSeverity
    action_level: ActionLevel
    drc_layer: DrcLayer
    risk_origin: RiskOrigin
    category: str = Field(min_length=1)
    message: str = Field(min_length=1)
    coords: list[GridPoint] = Field(default_factory=list)
    involved_refdes: list[str] = Field(default_factory=list)
    involved_nets: list[str] = Field(default_factory=list)
    fix_hint: str | None = None


class ScoreMetrics(PerfModel):
    """Objective physical metrics collected for scoring."""

    top_jumper_count: int = Field(default=0, ge=0)
    bottom_ok_wire_count: int = Field(default=0, ge=0)
    total_wire_length_grids: float = Field(default=0.0, ge=0)
    total_bends: int = Field(default=0, ge=0)
    bent_lead_saved_count: int = Field(default=0, ge=0)
    max_decoupling_dist_grids: float = Field(default=0.0, ge=0)
    sensitive_net_length_grids: float = Field(default=0.0, ge=0)
    edge_connector_ratio: float = Field(default=1.0, ge=0.0, le=1.0)
    routing_solder_bridge_risk_pairs: int = Field(default=0, ge=0)
    package_adjacent_high_risk_pairs: int = Field(default=0, ge=0)
    max_solder_joint_attachments: int = Field(default=0, ge=0)
    board_area_utilization: float = Field(default=0.0, ge=0.0, le=1.0)
    active_connection_count: int = Field(default=1, ge=1)
    component_packing_efficiency: float = Field(default=0.5, ge=0.0, le=1.0)
    multi_bend_top_jumper_count: int = Field(default=0, ge=0)
    bare_trace_bend_count: int = Field(default=0, ge=0)
    bare_trace_micro_bend_count: int = Field(default=0, ge=0)
    placement_bbox_area_grids: int = Field(default=0, ge=0)


class SubScores(PerfModel):
    """Four normalized heuristic sub-scores in [0, 100]."""

    solderability: float = Field(ge=0.0, le=100.0)
    signal_layout_score: float = Field(ge=0.0, le=100.0)
    neatness: float = Field(ge=0.0, le=100.0)
    compactness: float = Field(ge=0.0, le=100.0)


class StrategyWeights(PerfModel):
    """Normalized strategy weights summing to 1.0."""

    solderability: float = Field(ge=0.0, le=1.0)
    signal_layout_score: float = Field(ge=0.0, le=1.0)
    neatness: float = Field(ge=0.0, le=1.0)
    compactness: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _validate_sum(self) -> StrategyWeights:
        total = self.solderability + self.signal_layout_score + self.neatness + self.compactness
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"StrategyWeights must sum to 1.0, got {total}")
        return self


def _default_strategy_weights() -> dict[str, StrategyWeights]:
    return {
        "easy_solder": StrategyWeights(
            solderability=0.45, signal_layout_score=0.20, neatness=0.25, compactness=0.10
        ),
        "signal_layout_first": StrategyWeights(
            solderability=0.20, signal_layout_score=0.50, neatness=0.20, compactness=0.10
        ),
        "compact": StrategyWeights(
            solderability=0.25, signal_layout_score=0.20, neatness=0.20, compactness=0.35
        ),
    }


class ScoringConfig(PerfModel):
    """Versioned configurable scoring weights and thresholds."""

    version: str = "1.0.0"
    strategy_weights: dict[str, StrategyWeights] = Field(default_factory=_default_strategy_weights)
    max_recommended_ok_wires: int = Field(default=3, ge=0)
    critical_solder_attachments: int = Field(default=3, ge=1)


class DrcAndScoreReport(PerfModel):
    """Hard-gated DRC report and configurable heuristic score."""

    drc_passed: bool
    software_solderable: bool
    solderability_status: SolderabilityStatus
    requires_risk_ack: bool = False
    acknowledged_warning_ids: list[str] = Field(default_factory=list)
    rank_tier: RankTier
    violations: list[DrcViolation] = Field(default_factory=list)
    scoring_config_version: str = "1.0.0"
    metrics: ScoreMetrics = Field(default_factory=ScoreMetrics)
    sub_scores: SubScores
    overall_score: float | None = Field(default=None, ge=0.0, le=100.0)

    @model_validator(mode="after")
    def _validate_gate_consistency(self) -> DrcAndScoreReport:
        if self.software_solderable and not self.drc_passed:
            raise ValueError("software_solderable cannot be True when drc_passed is False")

        expected_tier: RankTier = "valid" if self.software_solderable else "invalid"
        if self.rank_tier != expected_tier:
            raise ValueError(f"rank_tier must be {expected_tier!r} when software_solderable={self.software_solderable}")

        if self.rank_tier == "invalid" and self.overall_score is not None:
            raise ValueError("overall_score must be None when rank_tier is 'invalid'")

        if not self.software_solderable and self.solderability_status != "blocked_invalid":
            raise ValueError("solderability_status must be 'blocked_invalid' when software_solderable is False")

        ack_set = set(self.acknowledged_warning_ids)
        has_unacked_confirm = any(
            v.action_level == "confirm_required" and v.violation_id not in ack_set for v in self.violations
        )
        if (has_unacked_confirm or self.requires_risk_ack) and self.solderability_status == "pass_clean":
            raise ValueError(
                "solderability_status cannot be 'pass_clean' when unacknowledged confirm_required risks exist"
            )

        return self


class LayoutCandidate(PerfModel):
    """A candidate placement + routing solution with DRC/score evaluation."""

    candidate_id: str = Field(min_length=1)
    candidate_revision: int = Field(default=1, ge=1)
    candidate_content_hash: str = Field(min_length=64, max_length=64)
    strategy_profile: StrategyProfile = "easy_solder"
    solve_status: SolveStatus
    failure_reasons: list[FailureReason] = Field(default_factory=list)
    placements: list[PlacementItem] = Field(default_factory=list)
    routing: RoutingSolution
    evaluation: DrcAndScoreReport
    prototype_verification: PrototypeVerification | None = None
    prototype_verification_history: list[PrototypeVerification] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_candidate_consistency(self) -> LayoutCandidate:
        if self.solve_status == "success" and self.routing.unrouted_nets:
            raise ValueError("solve_status='success' cannot have non-empty routing.unrouted_nets")

        expected_solderable = self.evaluation.drc_passed and (len(self.routing.unrouted_nets) == 0)
        if self.evaluation.software_solderable != expected_solderable:
            raise ValueError(
                f"evaluation.software_solderable ({self.evaluation.software_solderable}) must equal "
                f"drc_passed and len(unrouted_nets)==0 ({expected_solderable})"
            )
        return self
