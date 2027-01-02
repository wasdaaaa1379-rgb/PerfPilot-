"""Automated tests for perfpilot.models and Chapter 4 invariants."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from perfpilot import geometry_kernel as gk
from perfpilot.models import (
    SCHEMA_VERSION,
    BoardSizeMM,
    BoardSpec,
    BottomBareTrace,
    CanonicalNetlist,
    ComponentInstance,
    CraftPreferences,
    DesignConstraints,
    DrcAndScoreReport,
    DrcViolation,
    EdgeMarginMM,
    FootprintDef,
    GridPoint,
    Hole,
    InstanceOverrides,
    LayoutCandidate,
    LeadTerminal,
    LogicalPinDef,
    MountingVariant,
    NetDef,
    NetNode,
    NetTieDef,
    PartDefinition,
    PhysicalPinSpec,
    PlacementItem,
    ProjectDocument,
    PrototypeVerification,
    RectMM,
    RoutingSolution,
    ScoreMetrics,
    SolderingGuide,
    SolderingStep,
    SubScores,
    SubunitDef,
    SubunitSwapGroup,
    WireTerminal,
    compute_candidate_content_hash,
    format_pin_label,
)


def _sample_board() -> BoardSpec:
    return BoardSpec(
        preset_id="perf_5x7cm",
        cols=18,
        rows=24,
        pitch_mm=2.54,
        board_size_mm=BoardSizeMM(
            width_mm=2.0 + 17 * 2.54 + 2.0,
            height_mm=2.0 + 23 * 2.54 + 2.0,
        ),
        edge_margin_mm=EdgeMarginMM(top=2.0, bottom=2.0, left=2.0, right=2.0),
    )


def _resistor_part() -> PartDefinition:
    return PartDefinition(
        part_def_id="res_generic",
        name="Generic Resistor",
        part_family="resistor",
        pins=[
            LogicalPinDef(logical_pin="1", pin_name="P1", electrical_type="passive"),
            LogicalPinDef(logical_pin="2", pin_name="P2", electrical_type="passive"),
        ],
        is_polarized=False,
        swappable_pin_groups=[["1", "2"]],
        compatible_footprint_ids=["axial_0.25w"],
    )


def _diode_part() -> PartDefinition:
    return PartDefinition(
        part_def_id="diode_1n4148",
        name="1N4148 Diode",
        part_family="diode",
        pins=[
            LogicalPinDef(logical_pin="1", pin_name="A", electrical_type="passive"),
            LogicalPinDef(logical_pin="2", pin_name="K", electrical_type="passive"),
        ],
        is_polarized=True,
        swappable_pin_groups=[],
        compatible_footprint_ids=["axial_0.25w"],
    )


def _ne5532_part() -> PartDefinition:
    return PartDefinition(
        part_def_id="ic_ne5532",
        name="NE5532 Dual OpAmp",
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
        compatible_footprint_ids=["dip_8_socket"],
    )


def _axial_fp() -> FootprintDef:
    return FootprintDef(
        footprint_id="axial_0.25w",
        name="Axial 0.25W",
        category="axial",
        orientation_sensitive=False,
        is_flush_mounted=False,
        allow_bent_lead=True,
        is_adjustable=False,
        mounting_variants=[
            MountingVariant(
                variant_id="axial_flat_3",
                mounting_style="axial_flat",
                span_grids=3,
                pins=[
                    PhysicalPinSpec(physical_pin="1", dx=0, dy=0, lead_diameter_mm=0.6),
                    PhysicalPinSpec(physical_pin="2", dx=3, dy=0, lead_diameter_mm=0.6),
                ],
                body_rects_mm=[RectMM(x_min=1.0, y_min=-1.2, x_max=6.62, y_max=1.2)],
                courtyard_mm=RectMM(x_min=-0.8, y_min=-1.6, x_max=8.42, y_max=1.6),
                height_mm=2.5,
            )
        ],
    )


def _dip8_fp() -> FootprintDef:
    pins = [
        PhysicalPinSpec(physical_pin="1", dx=0, dy=0, lead_diameter_mm=0.5),
        PhysicalPinSpec(physical_pin="2", dx=0, dy=1, lead_diameter_mm=0.5),
        PhysicalPinSpec(physical_pin="3", dx=0, dy=2, lead_diameter_mm=0.5),
        PhysicalPinSpec(physical_pin="4", dx=0, dy=3, lead_diameter_mm=0.5),
        PhysicalPinSpec(physical_pin="5", dx=3, dy=3, lead_diameter_mm=0.5),
        PhysicalPinSpec(physical_pin="6", dx=3, dy=2, lead_diameter_mm=0.5),
        PhysicalPinSpec(physical_pin="7", dx=3, dy=1, lead_diameter_mm=0.5),
        PhysicalPinSpec(physical_pin="8", dx=3, dy=0, lead_diameter_mm=0.5),
    ]
    return FootprintDef(
        footprint_id="dip_8_socket",
        name="DIP-8 Socket",
        category="dip",
        orientation_sensitive=True,
        is_flush_mounted=True,
        allow_bent_lead=False,
        is_adjustable=False,
        mounting_variants=[
            MountingVariant(
                variant_id="standard",
                pins=pins,
                body_rects_mm=[RectMM(x_min=-1.0, y_min=-1.0, x_max=8.62, y_max=8.62)],
                courtyard_mm=RectMM(x_min=-1.5, y_min=-1.5, x_max=9.12, y_max=9.12),
                height_mm=5.0,
            )
        ],
    )


def _build_valid_project() -> ProjectDocument:
    board = _sample_board()
    parts = {"res_generic": _resistor_part(), "ic_ne5532": _ne5532_part()}
    fps = {"axial_0.25w": _axial_fp(), "dip_8_socket": _dip8_fp()}

    netlist = CanonicalNetlist(
        source_type="manual",
        components=[
            ComponentInstance(
                refdes="R1",
                part_def_id="res_generic",
                footprint_id="axial_0.25w",
                value="10kΩ",
                part_number="RC0805-10K",
            ),
            ComponentInstance(
                refdes="U1",
                part_def_id="ic_ne5532",
                footprint_id="dip_8_socket",
                value="NE5532",
                part_number="NE5532P",
                polarity_verified=True,
            ),
        ],
        nets=[
            NetDef(
                net_id="NET_SIG",
                name="SIG_IN",
                net_class="analog_sensitive",
                nodes=[
                    NetNode(refdes="R1", logical_pin="2"),
                    NetNode(refdes="U1", logical_pin="3"),
                ],
                net_status="normal",
            ),
            NetDef(
                net_id="NET_TEST",
                name="TP_OUT",
                net_class="signal",
                nodes=[NetNode(refdes="U1", logical_pin="1")],
                net_status="single_pin_floating",
            ),
        ],
    )

    r1_pins, r1_body, r1_court = gk.compute_placement_geometry(
        fps["axial_0.25w"].mounting_variants[0],
        GridPoint(x=1, y=1),
        0,
        board,
        logical_pins=["1", "2"],
        pin_swap_map={"1": "2", "2": "1"},
    )
    u1_swap = {"1": "7", "2": "6", "3": "5", "5": "3", "6": "2", "7": "1"}
    u1_pins, u1_body, u1_court = gk.compute_placement_geometry(
        fps["dip_8_socket"].mounting_variants[0],
        GridPoint(x=6, y=2),
        0,
        board,
        logical_pins=["1", "2", "3", "4", "5", "6", "7", "8"],
        pin_swap_map=u1_swap,
    )

    routing = RoutingSolution(
        bottom_bare_traces=[
            BottomBareTrace(
                trace_id="t1",
                net_id="NET_SIG",
                start_pad=r1_pins["2"],
                end_pad=u1_pins["3"],
                path_points=[r1_pins["2"], u1_pins["3"]],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.6,
                wire_diameter_mm=0.6,
            )
        ]
    )
    report = DrcAndScoreReport(
        drc_passed=True,
        software_solderable=True,
        solderability_status="pass_clean",
        rank_tier="valid",
        sub_scores=SubScores(solderability=92.0, signal_layout_score=88.0, neatness=90.0, compactness=85.0),
        overall_score=89.5,
    )
    constraints = DesignConstraints()
    placeholder_hash = "0" * 64
    cand = LayoutCandidate(
        candidate_id="cand_1",
        candidate_content_hash=placeholder_hash,
        solve_status="success",
        placements=[
            PlacementItem(
                refdes="R1",
                variant_id="axial_flat_3",
                origin=GridPoint(x=1, y=1),
                rotation=0,
                pin_swap_map={"1": "2", "2": "1"},
                pin_grid_map=r1_pins,
                occupied_body_rects_mm=r1_body,
                occupied_courtyard_mm=r1_court,
            ),
            PlacementItem(
                refdes="U1",
                variant_id="standard",
                origin=GridPoint(x=6, y=2),
                rotation=0,
                pin_swap_map=u1_swap,
                pin_grid_map=u1_pins,
                occupied_body_rects_mm=u1_body,
                occupied_courtyard_mm=u1_court,
            ),
        ],
        routing=routing,
        evaluation=report,
    )
    real_hash = compute_candidate_content_hash(board, netlist, parts, fps, cand, constraints)
    cand = cand.model_copy(update={"candidate_content_hash": real_hash})

    guide = SolderingGuide(
        candidate_id="cand_1",
        generated_at="2026-12-13T17:40:00+08:00",
        candidate_content_hash=real_hash,
        steps=[
            SolderingStep(
                step_index=1,
                depends_on_steps=[],
                phase="low_component",
                view_side="top",
                title="Solder R1",
                instruction=f"Solder {format_pin_label('R1', '2', '1')}",
            ),
            SolderingStep(
                step_index=2,
                depends_on_steps=[1],
                phase="ic_socket_header",
                view_side="top",
                title="Solder U1 socket",
                instruction=f"Connect {format_pin_label('U1', '7', '1')}",
            ),
        ],
    )

    return ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="proj-001",
        name="Test Amplifier",
        created_at="2026-12-13T17:40:00+08:00",
        updated_at="2026-12-13T17:40:00+08:00",
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
        constraints=constraints,
        candidates=[cand],
        active_candidate_id="cand_1",
        soldering_guide=guide,
    )


def test_project_round_trip_and_agents_three_fixes() -> None:
    proj = _build_valid_project()
    raw_json = proj.model_dump_json()
    restored = ProjectDocument.model_validate_json(raw_json)
    assert restored.schema_version == SCHEMA_VERSION
    assert restored.is_soldering_guide_outdated() is False

    # AGENTS.md fix #1: occupied_body_rects_mm + occupied_courtyard_mm
    pl = restored.candidates[0].placements[0]
    assert len(pl.occupied_body_rects_mm) == 1
    assert isinstance(pl.occupied_courtyard_mm, RectMM)

    # AGENTS.md fix #2: value required, part_number optional
    with pytest.raises(ValidationError):
        ComponentInstance(refdes="R2", part_def_id="res_generic", footprint_id="axial_0.25w")  # type: ignore[call-arg]
    c_no_pn = ComponentInstance(
        refdes="R2", part_def_id="res_generic", footprint_id="axial_0.25w", value="1kΩ"
    )
    assert c_no_pn.part_number is None

    # AGENTS.md fix #3: physical pin label when swapped vs unswapped
    assert format_pin_label("U1", "7", "1") == "U1 物理 7 脚（原网表 Pin 1）"
    assert format_pin_label("U1", "4", "4") == "U1 物理 4 脚"


def test_board_spec_and_hole_invariants() -> None:
    # Bad hole/pad/pitch order
    with pytest.raises(ValidationError, match="hole_diameter_mm"):
        BoardSpec(
            cols=10,
            rows=10,
            pitch_mm=2.54,
            hole_diameter_mm=1.8,
            pad_outer_diameter_mm=1.8,
            board_size_mm=BoardSizeMM(width_mm=26.86, height_mm=26.86),
            edge_margin_mm=EdgeMarginMM(top=2.0, bottom=2.0, left=2.0, right=2.0),
        )

    # Board size mismatch beyond 2 * tolerance
    with pytest.raises(ValidationError, match="width_mm"):
        BoardSpec(
            cols=10,
            rows=10,
            pitch_mm=2.54,
            board_size_mm=BoardSizeMM(width_mm=30.0, height_mm=26.86),
            edge_margin_mm=EdgeMarginMM(top=2.0, bottom=2.0, left=2.0, right=2.0),
        )

    # Hole rejects bottom_pad_surface WireTerminal
    with pytest.raises(ValidationError, match="through_hole"):
        Hole(
            coord=GridPoint(x=0, y=0),
            diameter_mm=1.0,
            occupant=WireTerminal(
                routing_id="w1",
                net_id="GND",
                termination_mode="bottom_pad_surface",
                coord=GridPoint(x=0, y=0),
                wire_diameter_mm=0.5,
            ),
        )

    # Hole accepts LeadTerminal
    h = Hole(
        coord=GridPoint(x=0, y=0),
        diameter_mm=1.0,
        occupant=LeadTerminal(
            refdes="R1",
            physical_pin="1",
            logical_pin="1",
            hole_coord=GridPoint(x=0, y=0),
            lead_diameter_mm=0.6,
        ),
    )
    assert h.capacity == 1


def test_netlist_and_nettie_invariants() -> None:
    # 0-node net rejected
    with pytest.raises(ValidationError):
        NetDef(net_id="N0", name="EMPTY", net_class="signal", nodes=[])

    # 1-node net requires single_pin_floating
    with pytest.raises(ValidationError, match="single_pin_floating"):
        NetDef(
            net_id="N1",
            name="TP",
            net_class="signal",
            nodes=[NetNode(refdes="R1", logical_pin="1")],
            net_status="normal",
        )

    # zero_ohm_resistor NetTie requires bound_resistor_refdes
    with pytest.raises(ValidationError, match="bound_resistor_refdes"):
        NetTieDef(tie_id="tie1", connected_nets=["AGND", "DGND"], implementation="zero_ohm_resistor")

    # NC pin in net rejected
    with pytest.raises(ValidationError, match="NC pin"):
        CanonicalNetlist(
            source_type="manual",
            components=[
                ComponentInstance(
                    refdes="U1",
                    part_def_id="ic_ne5532",
                    footprint_id="dip_8_socket",
                    value="NE5532",
                    nc_pins=["5"],
                ),
                ComponentInstance(
                    refdes="R1",
                    part_def_id="res_generic",
                    footprint_id="axial_0.25w",
                    value="10k",
                ),
            ],
            nets=[
                NetDef(
                    net_id="N1",
                    name="SIG",
                    net_class="signal",
                    nodes=[
                        NetNode(refdes="U1", logical_pin="5"),
                        NetNode(refdes="R1", logical_pin="1"),
                    ],
                )
            ],
        )


def test_pin_swap_and_project_cross_invariants() -> None:
    proj = _build_valid_project()

    # Forbidden diode pin swap
    diode = _diode_part()
    fp_axial = _axial_fp()
    from perfpilot.models import validate_pin_swap_map

    with pytest.raises(ValueError, match="Illegal pin swap"):
        validate_pin_swap_map(diode, fp_axial.mounting_variants[0], {"1": "2", "2": "1"})

    # Resistor swap disabled by instance_overrides
    with pytest.raises(ValueError, match="disabled"):
        validate_pin_swap_map(
            _resistor_part(),
            fp_axial.mounting_variants[0],
            {"1": "2", "2": "1"},
            InstanceOverrides(disable_pin_swap=True),
        )

    # Partial subunit swap on NE5532 rejected
    with pytest.raises(ValueError, match="Partial or invalid subunit swap"):
        validate_pin_swap_map(
            _ne5532_part(),
            _dip8_fp().mounting_variants[0],
            {"1": "7", "7": "1"},
        )

    # Non-existent active_candidate_id rejected
    bad_dict = proj.model_dump()
    bad_dict["active_candidate_id"] = "non_existent"
    with pytest.raises(ValidationError, match="active_candidate_id"):
        ProjectDocument.model_validate(bad_dict)

    # pin_grid_map mismatch against geometry_kernel rejected
    bad_dict2 = proj.model_dump()
    bad_dict2["candidates"][0]["placements"][0]["pin_grid_map"]["1"] = {"x": 0, "y": 0}
    with pytest.raises(ValidationError, match="geometry_kernel"):
        ProjectDocument.model_validate(bad_dict2)

    # Hole collision across components rejected
    bad_dict3 = proj.model_dump()
    # Move R1 origin so R1 pin 2 (at origin+0 due to swap) lands on U1's pin at (6, 2)
    r1_pins_collide, r1_body_c, r1_court_c = gk.compute_placement_geometry(
        _axial_fp().mounting_variants[0],
        GridPoint(x=3, y=2),
        0,
        proj.board,
        logical_pins=["1", "2"],
        pin_swap_map={"1": "2", "2": "1"},
    )
    bad_dict3["candidates"][0]["placements"][0]["origin"] = {"x": 3, "y": 2}
    bad_dict3["candidates"][0]["placements"][0]["pin_grid_map"] = {
        k: v.model_dump() for k, v in r1_pins_collide.items()
    }
    bad_dict3["candidates"][0]["placements"][0]["occupied_body_rects_mm"] = [
        r.model_dump() for r in r1_body_c
    ]
    bad_dict3["candidates"][0]["placements"][0]["occupied_courtyard_mm"] = r1_court_c.model_dump()
    with pytest.raises(ValidationError, match="collision"):
        ProjectDocument.model_validate(bad_dict3)


def test_prototype_verification_drc_and_dag_invariants() -> None:
    # PrototypeVerification: cannot set prototype_verified=True without both checks True
    with pytest.raises(ValidationError, match="prototype_verified"):
        PrototypeVerification(prototype_verified=True, continuity_passed=True, power_on_passed=None)

    # DrcAndScoreReport: invalid cannot have overall_score, cannot be pass_clean with unacked confirm_required
    with pytest.raises(ValidationError, match="overall_score"):
        DrcAndScoreReport(
            drc_passed=False,
            software_solderable=False,
            solderability_status="blocked_invalid",
            rank_tier="invalid",
            sub_scores=SubScores(solderability=50, signal_layout_score=50, neatness=50, compactness=50),
            overall_score=50.0,
        )

    with pytest.raises(ValidationError, match="pass_clean"):
        DrcAndScoreReport(
            drc_passed=True,
            software_solderable=True,
            solderability_status="pass_clean",
            rank_tier="valid",
            violations=[
                DrcViolation(
                    violation_id="v1",
                    code="SOLDER_BRIDGE_RISK",
                    severity="warning",
                    action_level="confirm_required",
                    drc_layer="soldering",
                    risk_origin="routing_introduced",
                    category="bridge",
                    message="Parallel bare traces 0.2mm apart",
                )
            ],
            sub_scores=SubScores(solderability=80, signal_layout_score=80, neatness=80, compactness=80),
            overall_score=80.0,
        )

    # SolderingGuide cycle rejected
    with pytest.raises(ValidationError, match="cycle"):
        SolderingGuide(
            candidate_id="c1",
            generated_at="2026-12-13T17:40:00+08:00",
            candidate_content_hash="a" * 64,
            steps=[
                SolderingStep(
                    step_index=1,
                    depends_on_steps=[2],
                    phase="low_component",
                    view_side="top",
                    title="S1",
                    instruction="Do 1",
                ),
                SolderingStep(
                    step_index=2,
                    depends_on_steps=[1],
                    phase="low_component",
                    view_side="top",
                    title="S2",
                    instruction="Do 2",
                ),
            ],
        )


def test_content_hash_sensitivity_and_invariance() -> None:
    proj = _build_valid_project()
    cand = proj.candidates[0]
    base_hash = compute_candidate_content_hash(
        proj.board, proj.netlist, proj.parts, proj.footprints, cand, proj.constraints
    )

    # Display/progress fields do NOT change hash
    proj_renamed = proj.model_copy(update={"name": "Different Display Name", "updated_at": "2099-01-01"})
    h_renamed = compute_candidate_content_hash(
        proj_renamed.board,
        proj_renamed.netlist,
        proj_renamed.parts,
        proj_renamed.footprints,
        cand,
        proj_renamed.constraints,
    )
    assert h_renamed == base_hash
    assert proj_renamed.is_soldering_guide_outdated() is False

    # Changing craft_preferences DOES change hash and marks guide outdated
    new_constraints = proj.constraints.model_copy(
        update={"craft_preferences": CraftPreferences(allow_upright_axial=True)}
    )
    proj_craft = proj.model_copy(update={"constraints": new_constraints})
    h_craft = compute_candidate_content_hash(
        proj_craft.board,
        proj_craft.netlist,
        proj_craft.parts,
        proj_craft.footprints,
        cand,
        proj_craft.constraints,
    )
    assert h_craft != base_hash
    assert proj_craft.is_soldering_guide_outdated() is True


def test_routing_endpoint_and_bent_lead_source_model_invariants() -> None:
    """All 4 routing types reject mismatched endpoints; BentLeadBridge binds source pin & net; verify requires actor."""
    from perfpilot.models import BentLeadBridge, BottomInsulatedWire, TopInsulatedJumper

    # 1. BottomBareTrace start/end mismatch
    with pytest.raises(ValidationError, match="BottomBareTrace"):
        BottomBareTrace(
            trace_id="tr_bad",
            net_id="N1",
            start_pad=GridPoint(x=0, y=0),
            end_pad=GridPoint(x=3, y=0),
            path_points=[GridPoint(x=1, y=0), GridPoint(x=3, y=0)],
            routing_method="tinned_copper_wire",
            trace_width_mm=0.6,
            wire_diameter_mm=0.6,
        )

    # 2. TopInsulatedJumper endpoint mismatch
    with pytest.raises(ValidationError, match="TopInsulatedJumper"):
        TopInsulatedJumper(
            jumper_id="jp_bad",
            net_id="N1",
            start_hole=GridPoint(x=5, y=5),
            end_hole=GridPoint(x=8, y=5),
            waypoints=[GridPoint(x=0, y=0), GridPoint(x=1, y=0)],
            length_mm=7.62,
        )

    # 3. BottomInsulatedWire endpoint mismatch
    with pytest.raises(ValidationError, match="BottomInsulatedWire"):
        BottomInsulatedWire(
            wire_id="ok_bad",
            net_id="N1",
            start_pad=GridPoint(x=5, y=5),
            end_pad=GridPoint(x=8, y=5),
            waypoints=[GridPoint(x=0, y=0), GridPoint(x=1, y=0)],
            length_mm=7.62,
        )

    # 4. BentLeadBridge target_pad & bend_length_grids mismatch
    with pytest.raises(ValidationError, match="target_pad"):
        BentLeadBridge(
            bridge_id="bl_bad_tgt",
            net_id="N1",
            source_refdes="R1",
            source_physical_pin="1",
            target_pad=GridPoint(x=4, y=1),
            path_points=[GridPoint(x=1, y=1), GridPoint(x=3, y=1)],
            lead_diameter_mm=0.6,
            bend_length_grids=2,
        )
    with pytest.raises(ValidationError, match="bend_length_grids"):
        BentLeadBridge(
            bridge_id="bl_bad_len",
            net_id="N1",
            source_refdes="R1",
            source_physical_pin="1",
            target_pad=GridPoint(x=4, y=1),
            path_points=[GridPoint(x=1, y=1), GridPoint(x=4, y=1)],
            lead_diameter_mm=0.6,
            bend_length_grids=1,
        )

    # 5. ProjectDocument rejects BentLeadBridge whose source_refdes/pin contradicts path_points[0] or net_id
    proj = _build_valid_project()
    r1_pl = next(p for p in proj.candidates[0].placements if p.refdes == "R1")
    u1_pl = next(p for p in proj.candidates[0].placements if p.refdes == "U1")
    # R1 has pin_swap_map={"1": "2", "2": "1"}; logical pin "2" (NET_SIG) sits at physical pin "1" (1,1).
    # Pointing source_physical_pin to "2" (at (4,1), not (1,1)) must fail ProjectDocument validation.
    bad_br_coord = BentLeadBridge(
        bridge_id="bl_wrong_coord",
        net_id="NET_SIG",
        source_refdes="R1",
        source_physical_pin="2",
        target_pad=GridPoint(x=2, y=1),
        path_points=[r1_pl.pin_grid_map["2"], GridPoint(x=2, y=1)],
        lead_diameter_mm=0.6,
        bend_length_grids=1,
    )
    bad_dict = proj.model_dump()
    bad_dict["candidates"][0]["routing"]["bent_lead_bridges"] = [bad_br_coord.model_dump()]
    with pytest.raises(ValidationError, match="not path_points\\[0\\]"):
        ProjectDocument.model_validate(bad_dict)

    # Wrong net_id on valid physical pin coordinate must also fail ProjectDocument validation
    bad_br_net = BentLeadBridge(
        bridge_id="bl_wrong_net",
        net_id="NET_TEST",
        source_refdes="R1",
        source_physical_pin="1",
        target_pad=GridPoint(x=2, y=1),
        path_points=[r1_pl.pin_grid_map["2"], GridPoint(x=2, y=1)],
        lead_diameter_mm=0.6,
        bend_length_grids=1,
    )
    bad_dict_net = proj.model_dump()
    bad_dict_net["candidates"][0]["routing"]["bent_lead_bridges"] = [bad_br_net.model_dump()]
    with pytest.raises(ValidationError, match="belongs to nets"):
        ProjectDocument.model_validate(bad_dict_net)

    # 6. PrototypeVerification with prototype_verified=True requires non-empty verified_by
    with pytest.raises(ValidationError, match="verified_by"):
        PrototypeVerification(
            prototype_verified=True,
            verified_by="   ",
            continuity_passed=True,
            power_on_passed=True,
        )


def test_74hc00_combined_pin_and_subunit_swaps_and_structural_error_finder() -> None:
    """74HC00 supports intra-gate and combined gate+input swaps; structural error finder catches tampered/stripped items."""
    from perfpilot.library import get_footprint, get_part
    from perfpilot.models import (
        UncertainItem,
        find_structural_netlist_errors,
        validate_pin_swap_map,
    )

    hc00 = get_part("ic_74hc00")
    dip14_var = get_footprint("dip_14_socket").mounting_variants[0]

    # Positive: pure Gate A input swap (1<->2)
    validate_pin_swap_map(hc00, dip14_var, {"1": "2", "2": "1"})

    # Positive: Gate A <-> Gate B subunit swap combined with Gate A input swap
    validate_pin_swap_map(
        hc00,
        dip14_var,
        {"1": "5", "2": "4", "3": "6", "4": "1", "5": "2", "6": "3"},
    )

    # Override boundaries: disable_pin_swap blocks 1<->2 but allows pure gate swap; disable_subunit_swap does the reverse
    with pytest.raises(ValueError, match="disabled"):
        validate_pin_swap_map(
            hc00, dip14_var, {"1": "2", "2": "1"}, InstanceOverrides(disable_pin_swap=True)
        )
    validate_pin_swap_map(
        hc00,
        dip14_var,
        {"1": "4", "2": "5", "3": "6", "4": "1", "5": "2", "6": "3"},
        InstanceOverrides(disable_pin_swap=True),
    )
    validate_pin_swap_map(
        hc00, dip14_var, {"1": "2", "2": "1"}, InstanceOverrides(disable_subunit_swap=True)
    )
    with pytest.raises(ValueError, match="disabled"):
        validate_pin_swap_map(
            hc00,
            dip14_var,
            {"1": "5", "2": "4", "3": "6", "4": "1", "5": "2", "6": "3"},
            InstanceOverrides(disable_subunit_swap=True),
        )

    # Negative: illegal input<->output swap and partial cross-gate swap must still fail
    with pytest.raises(ValueError, match="Illegal intra-unit pin swap"):
        validate_pin_swap_map(hc00, dip14_var, {"1": "3", "3": "1"})
    with pytest.raises(ValueError, match="Partial or invalid subunit swap"):
        validate_pin_swap_map(hc00, dip14_var, {"1": "4", "4": "1"})
    with pytest.raises(ValueError, match="Illegal intra-unit pin swap"):
        validate_pin_swap_map(
            _ne5532_part(), _dip8_fp().mounting_variants[0], {"2": "3", "3": "2"}
        )

    # Backward-compatible field defaults
    u_item = UncertainItem(item_id="unc_x", target_ref="U1", message="check")
    assert u_item.blocking_kind == "confirmable"
    comp = ComponentInstance(
        refdes="U1", part_def_id="ic_74hc00", footprint_id="dip_14_socket", value="74HC00"
    )
    assert comp.independent_refdes is False
    net_pwr = NetDef(
        net_id="VCC",
        name="VCC",
        net_class="power",
        nodes=[NetNode(refdes="U1", logical_pin="14")],
        net_status="single_pin_floating",
    )
    assert net_pwr.external_supply_confirmed is False

    # find_structural_netlist_errors catches manually resolved structural_error items AND stripped uncertain_items
    parts_map = {"ic_74hc00": hc00, "res_generic": _resistor_part()}
    nl_tampered = CanonicalNetlist(
        source_type="manual",
        components=[
            comp,
            ComponentInstance(
                refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"
            ),
        ],
        nets=[
            NetDef(
                net_id="SIG_A",
                name="SIG_A",
                net_class="signal",
                nodes=[
                    NetNode(refdes="U1", logical_pin="1"),
                    NetNode(refdes="R1", logical_pin="1"),
                ],
            ),
            NetDef(
                net_id="SIG_B",
                name="SIG_B",
                net_class="signal",
                nodes=[
                    NetNode(refdes="U1", logical_pin="2"),
                    NetNode(refdes="R1", logical_pin="2"),
                ],
            ),
        ],
        uncertain_items=[
            UncertainItem(
                item_id="unc_model_conflict_U1",
                target_ref="U1",
                message="conflict",
                resolved=True,
                blocking_kind="structural_error",
            )
        ],
    )
    errs = find_structural_netlist_errors(nl_tampered, parts_map)
    assert any("unc_model_conflict_U1" in e for e in errs)
    assert any("missing shared power/ground pin" in e for e in errs)

    # Even after deleting uncertain_items, live topology still detects missing shared power pins on active subunit
    nl_stripped = nl_tampered.model_copy(update={"uncertain_items": []})
    errs_stripped = find_structural_netlist_errors(nl_stripped, parts_map)
    assert any("U1" in e and "missing shared power/ground pin" in e for e in errs_stripped)

    # Minimal 1-signal-pin unit test netlist is not falsely blocked
    nl_minimal = CanonicalNetlist(
        source_type="manual",
        components=nl_tampered.components,
        nets=[
            NetDef(
                net_id="SIG_A",
                name="SIG_A",
                net_class="signal",
                nodes=[
                    NetNode(refdes="U1", logical_pin="1"),
                    NetNode(refdes="R1", logical_pin="1"),
                ],
            )
        ],
    )
    assert find_structural_netlist_errors(nl_minimal, parts_map) == []
