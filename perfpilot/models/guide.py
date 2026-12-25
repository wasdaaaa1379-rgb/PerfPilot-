"""Section 4.9: Dependency-aware SolderingGuide, print calibration, and pin-swap labels."""

from __future__ import annotations

from typing import Literal

import networkx as nx
from pydantic import Field, model_validator

from perfpilot.models.common import GridPoint, PerfModel, ViewSide
from perfpilot.models.layout import DrcViolation, RiskOrigin

SolderingPhase = Literal[
    "top_jumper",
    "low_component",
    "ic_socket_header",
    "tall_module",
    "bent_lead_fold_and_solder",
    "net_tie_bridge",
    "power_bus",
    "bare_signal_trace",
    "bottom_ok_wire",
    "test_point",
    "final_module_plug_in",
]

KeepLeadAction = Literal["keep_untrimmed_defer_fold", "keep_and_fold_now"]
ContinuityCheckType = Literal["must_be_connected", "must_not_short"]


def format_pin_label(
    refdes: str,
    physical_pin: str,
    logical_pin: str,
    *,
    suppress_swap: bool = False,
) -> str:
    """Format soldering pin label; omits meaningless swap notices for symmetric 2-pin passives."""
    if suppress_swap:
        return f"{refdes} 引脚"
    if physical_pin != logical_pin:
        return f"{refdes} 物理 {physical_pin} 脚（原网表 Pin {logical_pin}）"
    return f"{refdes} 物理 {physical_pin} 脚"


class MirrorSpec(PerfModel):
    """Canonical book-page mirror specification for bottom-view exports."""

    flip_operation: Literal["front_up_flip_around_vertical_axis_like_book_page"] = (
        "front_up_flip_around_vertical_axis_like_book_page"
    )
    formula: Literal["x_back = cols - 1 - x_front, y_back = y_front"] = (
        "x_back = cols - 1 - x_front, y_back = y_front"
    )
    fiducial_marker: str = "TOP-L arrow mirrored on back"
    mirror_component_markings: bool = True


class PrintCalibrationSpec(PerfModel):
    """1:1 scale printing calibration specification."""

    scale_ratio: Literal[1.0] = 1.0
    pitch_mm: float = Field(default=2.54, gt=0)
    ruler_x_mm: float = Field(default=50.0, gt=0)
    ruler_y_mm: float = Field(default=50.0, gt=0)
    pitch_check_interval_count: int = Field(default=10, ge=1)
    pitch_check_hole_count: int = Field(default=11, ge=2)
    pitch_check_mm: float = Field(default=25.4, gt=0)
    measurement_target: Literal["first_to_last_hole_center"] = "first_to_last_hole_center"
    no_fit_to_page_warning: str = (
        "必须 100% 实际大小打印 / 严禁勾选『适应页面』，打印后请先用直尺或洞洞板实物对齐首末两孔中心 25.40mm 校验标尺"
    )
    pin1_legend_included: Literal[True] = True

    @model_validator(mode="after")
    def _validate_calibration(self) -> PrintCalibrationSpec:
        if self.pitch_check_hole_count != self.pitch_check_interval_count + 1:
            raise ValueError(
                "pitch_check_hole_count must equal pitch_check_interval_count + 1"
            )
        expected_mm = self.pitch_check_interval_count * self.pitch_mm
        if abs(self.pitch_check_mm - expected_mm) > 1e-6:
            raise ValueError(
                f"pitch_check_mm ({self.pitch_check_mm}) must equal "
                f"pitch_check_interval_count * pitch_mm ({expected_mm})"
            )
        return self


class BomItem(PerfModel):
    """Bill of materials summary item (components or estimated wire lengths)."""

    item_type: Literal["component", "wire_material"] = "component"
    name: str = Field(min_length=1)
    value_or_spec: str = Field(min_length=1)
    quantity: int = Field(default=1, ge=1)
    refdes_list: list[str] = Field(default_factory=list)
    estimated_length_mm: float | None = Field(default=None, ge=0)


class KeepLeadPin(PerfModel):
    """Instruction for keeping a component lead untrimmed or folding it."""

    refdes: str = Field(min_length=1)
    physical_pin: str = Field(min_length=1)
    logical_pin: str = Field(min_length=1)
    action: KeepLeadAction
    keep_length_mm: float = Field(gt=0)
    bend_dir: str = Field(min_length=1)
    target_pad: GridPoint
    note: str = ""


class SolderingStep(PerfModel):
    """Single step in the dependency-DAG soldering sequence."""

    step_index: int = Field(ge=0)
    depends_on_steps: list[int] = Field(default_factory=list)
    phase: SolderingPhase
    view_side: ViewSide
    title: str = Field(min_length=1)
    instruction: str = Field(min_length=1)
    highlight_ids: list[str] = Field(default_factory=list)
    keep_lead_pins: list[KeepLeadPin] = Field(default_factory=list)
    completed: bool = False


class ContinuityCheck(PerfModel):
    """Multimeter continuity/short-circuit check item."""

    check_type: ContinuityCheckType
    risk_origin: RiskOrigin
    label: str = Field(min_length=1)
    pad_a: GridPoint
    pad_b: GridPoint
    reason: str = Field(min_length=1)
    checked: bool = False


class SolderingGuide(PerfModel):
    """Complete dependency-aware soldering & print calibration guide."""

    candidate_id: str = Field(min_length=1)
    candidate_revision: int = Field(default=1, ge=1)
    guide_revision: int = Field(default=1, ge=1)
    generated_at: str = Field(min_length=1)
    candidate_content_hash: str = Field(min_length=64, max_length=64)
    is_outdated: bool = False
    unacknowledged_risks: list[DrcViolation] = Field(default_factory=list)
    mirror_spec: MirrorSpec = Field(default_factory=MirrorSpec)
    print_calibration: PrintCalibrationSpec = Field(default_factory=PrintCalibrationSpec)
    pin_label_policy: str = (
        "若 pin_swap_map 生效，必须渲染为 '<refdes> 物理 <phys> 脚（原网表 Pin <logic>）'"
    )
    bom_summary: list[BomItem] = Field(default_factory=list)
    steps: list[SolderingStep] = Field(default_factory=list)
    multimeter_checks: list[ContinuityCheck] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_steps_dag(self) -> SolderingGuide:
        graph = nx.DiGraph()
        step_indices: set[int] = set()
        for step in self.steps:
            if step.step_index in step_indices:
                raise ValueError(f"Duplicate step_index {step.step_index} in SolderingGuide")
            step_indices.add(step.step_index)
            graph.add_node(step.step_index)

        for step in self.steps:
            for dep in step.depends_on_steps:
                if dep not in step_indices:
                    raise ValueError(
                        f"SolderingStep {step.step_index} depends on non-existent step {dep}"
                    )
                if dep == step.step_index:
                    raise ValueError(f"SolderingStep {step.step_index} cannot depend on itself")
                graph.add_edge(dep, step.step_index)

        if not nx.is_directed_acyclic_graph(graph):
            raise ValueError("SolderingGuide.steps dependency graph contains a cycle")

        return self
