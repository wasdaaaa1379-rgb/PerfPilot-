"""Automated tests for perfpilot.drc (4-layer hard-gated DRC, Section 6.2 categories 3/4/5/6)."""

from __future__ import annotations

from perfpilot import geometry_kernel as gk
from perfpilot.benchmarks import get_benchmark_project
from perfpilot.drc import evaluate_candidate, rank_candidates
from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
from perfpilot.models import (
    SCHEMA_VERSION,
    BentLeadBridge,
    BottomBareTrace,
    BottomInsulatedWire,
    CanonicalNetlist,
    ComponentInstance,
    DesignConstraints,
    DrcAndScoreReport,
    FunctionalGroup,
    GridPoint,
    GroundingRule,
    IsolationRule,
    KeepLeadPin,
    LayoutCandidate,
    NetDef,
    NetNode,
    NetRule,
    NetTieDef,
    NetTieRealization,
    PlacementItem,
    ProjectDocument,
    RectMM,
    RoutingSolution,
    ScoreMetrics,
    SolderAccessZone,
    SolderJoint,
    SolderingGuide,
    SolderingStep,
    SubScores,
    TopInsulatedJumper,
    WireTerminal,
)


def _place(
    project: ProjectDocument,
    refdes: str,
    origin: GridPoint,
    rotation: int = 0,
    variant_id: str | None = None,
) -> PlacementItem:
    comp = next(c for c in project.netlist.components if c.refdes == refdes)
    part = project.parts[comp.part_def_id]
    fp = project.footprints[comp.footprint_id]
    vid = variant_id or comp.preferred_variant_id or fp.mounting_variants[0].variant_id
    variant = next(v for v in fp.mounting_variants if v.variant_id == vid)
    pin_map, body_rects, courtyard = gk.compute_placement_geometry(
        variant=variant,
        origin=origin,
        rotation=rotation,  # type: ignore[arg-type]
        board=project.board,
        logical_pins=[p.logical_pin for p in part.pins],
    )
    return PlacementItem(
        refdes=refdes,
        variant_id=vid,
        origin=origin,
        rotation=rotation,  # type: ignore[arg-type]
        pin_grid_map=pin_map,
        occupied_body_rects_mm=body_rects,
        occupied_courtyard_mm=courtyard,
        board_access_edge=gk.rotate_side(fp.access_keepout_side, rotation),  # type: ignore[arg-type]
    )


def _clean_t1_placements_and_routing() -> tuple[ProjectDocument, list[PlacementItem], RoutingSolution]:
    proj = get_benchmark_project("T1")
    j1 = _place(proj, "J1", GridPoint(x=0, y=2), rotation=90)  # pins (0,2), (0,3)
    r1 = _place(proj, "R1", GridPoint(x=3, y=2), rotation=0)   # pins (3,2), (6,2)
    r2 = _place(proj, "R2", GridPoint(x=6, y=5), rotation=0)   # pins (6,5), (9,5)
    r3 = _place(proj, "R3", GridPoint(x=3, y=8), rotation=0)   # pins (3,8), (6,8) (axial_flat_3)
    d1 = _place(proj, "D1", GridPoint(x=8, y=8), rotation=0)   # pins (8,8), (9,8)

    routing = RoutingSolution(
        bottom_bare_traces=[
            # VCC_5V: J1.1(0,2) -> (0,0) -> (3,0) -> R1.1(3,2) -> (4,2) -> (4,6) -> (3,6) -> R3.1(3,8)
            BottomBareTrace(
                trace_id="tr_vcc",
                net_id="VCC_5V",
                start_pad=j1.pin_grid_map["1"],
                end_pad=r3.pin_grid_map["1"],
                path_points=[
                    GridPoint(x=0, y=2),
                    GridPoint(x=0, y=0),
                    GridPoint(x=3, y=0),
                    GridPoint(x=3, y=2),
                    GridPoint(x=4, y=2),
                    GridPoint(x=4, y=6),
                    GridPoint(x=3, y=6),
                    GridPoint(x=3, y=8),
                ],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.6,
                wire_diameter_mm=0.6,
            ),
            # GND: J1.2(0,3) -> (2,3) -> (2,5) -> (1,5) -> (1,10) -> (9,10) -> D1.2(9,8) -> R2.2(9,5)
            BottomBareTrace(
                trace_id="tr_gnd",
                net_id="GND",
                start_pad=j1.pin_grid_map["2"],
                end_pad=r2.pin_grid_map["2"],
                path_points=[
                    GridPoint(x=0, y=3),
                    GridPoint(x=2, y=3),
                    GridPoint(x=2, y=5),
                    GridPoint(x=1, y=5),
                    GridPoint(x=1, y=10),
                    GridPoint(x=9, y=10),
                    GridPoint(x=9, y=8),
                    GridPoint(x=9, y=5),
                ],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.6,
                wire_diameter_mm=0.6,
            ),
            # V_DIV: R1.2(6,2) -> R2.1(6,5)
            BottomBareTrace(
                trace_id="tr_div",
                net_id="V_DIV",
                start_pad=r1.pin_grid_map["2"],
                end_pad=r2.pin_grid_map["1"],
                path_points=[GridPoint(x=6, y=2), GridPoint(x=6, y=5)],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.6,
                wire_diameter_mm=0.6,
            ),
            # LED_A: R3.2(6,8) -> D1.1(8,8)
            BottomBareTrace(
                trace_id="tr_led",
                net_id="LED_A",
                start_pad=r3.pin_grid_map["2"],
                end_pad=d1.pin_grid_map["1"],
                path_points=[r3.pin_grid_map["2"], d1.pin_grid_map["1"]],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.6,
                wire_diameter_mm=0.6,
            ),
        ]
    )
    return proj, [j1, r1, r2, r3, d1], routing


def test_clean_t1_passes_green() -> None:
    proj, pls, routing = _clean_t1_placements_and_routing()
    report = evaluate_candidate(proj, pls, routing)
    assert report.drc_passed is True
    assert report.software_solderable is True
    assert report.solderability_status == "pass_clean"
    assert report.rank_tier == "valid"
    assert report.overall_score is not None and 0.0 < report.overall_score <= 100.0


def test_cat3_physical_conflicts() -> None:
    # 1. Hole overload: TopInsulatedJumper sharing hole with R1.1
    proj, pls, routing = _clean_t1_placements_and_routing()
    r1_pin1 = pls[1].pin_grid_map["1"]
    routing_hole = routing.model_copy(
        update={
            "top_insulated_jumpers": [
                TopInsulatedJumper(
                    jumper_id="jp_bad_hole",
                    net_id="VCC_5V",
                    start_hole=r1_pin1,
                    end_hole=GridPoint(x=10, y=10),
                    waypoints=[r1_pin1, GridPoint(x=10, y=10)],
                    length_mm=25.0,
                )
            ]
        }
    )
    rep_hole = evaluate_candidate(proj, pls, routing_hole)
    assert rep_hole.software_solderable is False
    assert any(v.code == "hole_overload" for v in rep_hole.violations)

    # 2. SolderJoint overload (5 attachments > limit 3)
    bad_pt = GridPoint(x=3, y=2)
    routing_sj = routing.model_copy(
        update={
            "solder_joints": [
                SolderJoint(
                    coord=bad_pt,
                    attached_terminals=[
                        WireTerminal(
                            routing_id=f"w{k}",
                            net_id="VCC_5V",
                            termination_mode="bottom_pad_surface",
                            coord=bad_pt,
                            wire_diameter_mm=0.5,
                        )
                        for k in range(5)
                    ],
                    estimated_fillet_radius_mm=1.0,
                )
            ]
        }
    )
    rep_sj = evaluate_candidate(proj, pls, routing_sj)
    assert rep_sj.software_solderable is False
    assert any(v.code == "solder_joint_overload" for v in rep_sj.violations)

    # 3. Top jumper crossing flush-mounted DIP-8 socket (T2_NE555)
    t2_555 = get_benchmark_project("T2_NE555")
    u1 = _place(t2_555, "U1", GridPoint(x=5, y=5))  # x=5..8, y=5..8
    r1 = _place(t2_555, "R1", GridPoint(x=1, y=5))
    r2 = _place(t2_555, "R2", GridPoint(x=1, y=8))
    c1 = _place(t2_555, "C1", GridPoint(x=1, y=11))
    bad_jumper_routing = RoutingSolution(
        top_insulated_jumpers=[
            TopInsulatedJumper(
                jumper_id="jp_over_dip",
                net_id="VCC_5V",
                start_hole=GridPoint(x=4, y=6),
                end_hole=GridPoint(x=10, y=6),
                waypoints=[GridPoint(x=4, y=6), GridPoint(x=10, y=6)],
                length_mm=15.24,
            )
        ]
    )
    rep_flush = evaluate_candidate(t2_555, [u1, r1, r2, c1], bad_jumper_routing)
    assert rep_flush.software_solderable is False
    assert any(v.code == "jumper_flush_conflict" for v in rep_flush.violations)

    # 4. BentLeadBridge folded BEFORE target component is installed -> sequence_conflict
    r3_pin2 = pls[3].pin_grid_map["2"]
    d1_pin1 = pls[4].pin_grid_map["1"]
    routing_bent = routing.model_copy(
        update={
            "bottom_bare_traces": [t for t in routing.bottom_bare_traces if t.trace_id != "tr_led"],
            "bent_lead_bridges": [
                BentLeadBridge(
                    bridge_id="br_r3_d1",
                    net_id="LED_A",
                    source_refdes="R3",
                    source_physical_pin="2",
                    target_pad=d1_pin1,
                    target_refdes_pin="D1.1",
                    path_points=[r3_pin2, d1_pin1],
                    lead_diameter_mm=0.6,
                    bend_length_grids=2,
                )
            ],
        }
    )
    bad_guide = SolderingGuide(
        candidate_id="c1",
        generated_at="2026-12-13T18:00:00+08:00",
        candidate_content_hash="a" * 64,
        steps=[
            SolderingStep(
                step_index=1,
                depends_on_steps=[],
                phase="bent_lead_fold_and_solder",
                view_side="bottom_mirror",
                title="Fold R3 lead early",
                instruction="Fold R3.2 onto D1.1",
                highlight_ids=["br_r3_d1"],
                keep_lead_pins=[
                    KeepLeadPin(
                        refdes="R3",
                        physical_pin="2",
                        logical_pin="2",
                        action="keep_and_fold_now",
                        keep_length_mm=8.0,
                        bend_dir="east",
                        target_pad=d1_pin1,
                    )
                ],
            ),
            SolderingStep(
                step_index=2,
                depends_on_steps=[1],
                phase="low_component",
                view_side="top",
                title="Install D1",
                instruction="Install D1",
                highlight_ids=["D1"],
            ),
        ],
    )
    rep_seq = evaluate_candidate(proj, pls, routing_bent, soldering_guide=bad_guide)
    assert rep_seq.software_solderable is False
    assert any(v.code == "sequence_conflict" for v in rep_seq.violations)

    # 5. T5 locked body overlap
    t5 = get_benchmark_project("T5")
    t5_pls = [
        _place(t5, "U1", GridPoint(x=1, y=2)),
        _place(t5, "U2", GridPoint(x=2, y=3)),
        _place(t5, "R1", GridPoint(x=0, y=15)),
    ]
    rep_t5 = evaluate_candidate(t5, t5_pls, RoutingSolution())
    assert rep_t5.software_solderable is False
    assert any(v.code == "body_overlap" for v in rep_t5.violations)


def test_cat4_insulated_and_bare_crossings() -> None:
    proj, pls, routing = _clean_t1_placements_and_routing()

    # 1. Bare conductor crossing (V_DIV vs GND) -> error
    bad_bare = routing.model_copy(
        update={
            "bottom_bare_traces": [
                *routing.bottom_bare_traces,
                BottomBareTrace(
                    trace_id="tr_cross_bad",
                    net_id="V_DIV",
                    start_pad=GridPoint(x=0, y=9),
                    end_pad=GridPoint(x=2, y=9),
                    path_points=[GridPoint(x=0, y=9), GridPoint(x=2, y=9)],
                    routing_method="tinned_copper_wire",
                    trace_width_mm=0.6,
                    wire_diameter_mm=0.6,
                ),
            ]
        }
    )
    rep_bare = evaluate_candidate(proj, pls, bad_bare)
    assert rep_bare.software_solderable is False
    assert any(v.code == "bare_conductor_crossing" for v in rep_bare.violations)

    # 2. Two top insulated jumpers crossing at (13, 12) -> hard-blocked under single-layer planar top-jumper rule
    two_jumpers = routing.model_copy(
        update={
            "top_insulated_jumpers": [
                TopInsulatedJumper(
                    jumper_id="jp1",
                    net_id="VCC_5V",
                    start_hole=GridPoint(x=12, y=12),
                    end_hole=GridPoint(x=14, y=12),
                    waypoints=[GridPoint(x=12, y=12), GridPoint(x=14, y=12)],
                    height_mm=1.0,
                    length_mm=5.08,
                ),
                TopInsulatedJumper(
                    jumper_id="jp2",
                    net_id="GND",
                    start_hole=GridPoint(x=13, y=11),
                    end_hole=GridPoint(x=13, y=13),
                    waypoints=[GridPoint(x=13, y=11), GridPoint(x=13, y=13)],
                    height_mm=1.0,
                    length_mm=5.08,
                ),
            ]
        }
    )
    rep_2jp = evaluate_candidate(proj, pls, two_jumpers)
    assert rep_2jp.software_solderable is False
    assert any(
        v.code == "insulated_stack_overload" and v.action_level == "blocking_error"
        for v in rep_2jp.violations
    )

    # 3. Three top jumpers crossing at (13, 12) -> insulated_stack_overload
    three_jumpers = two_jumpers.model_copy(
        update={
            "top_insulated_jumpers": [
                *two_jumpers.top_insulated_jumpers,
                TopInsulatedJumper(
                    jumper_id="jp3",
                    net_id="LED_A",
                    start_hole=GridPoint(x=12, y=11),
                    end_hole=GridPoint(x=14, y=13),
                    waypoints=[GridPoint(x=12, y=11), GridPoint(x=14, y=13)],
                    height_mm=1.0,
                    length_mm=7.18,
                ),
            ]
        }
    )
    rep_3jp = evaluate_candidate(proj, pls, three_jumpers)
    assert rep_3jp.software_solderable is False
    assert any(v.code == "insulated_stack_overload" for v in rep_3jp.violations)

    # 4. Two bottom OK wires exceeding 1.5mm height limit -> insulated_stack_height_exceeded
    tall_ok_wires = routing.model_copy(
        update={
            "bottom_insulated_wires": [
                BottomInsulatedWire(
                    wire_id="ok1",
                    net_id="VCC_5V",
                    start_pad=GridPoint(x=12, y=15),
                    end_pad=GridPoint(x=14, y=15),
                    waypoints=[GridPoint(x=12, y=15), GridPoint(x=14, y=15)],
                    height_mm=0.9,
                    length_mm=5.08,
                ),
                BottomInsulatedWire(
                    wire_id="ok2",
                    net_id="GND",
                    start_pad=GridPoint(x=13, y=14),
                    end_pad=GridPoint(x=13, y=16),
                    waypoints=[GridPoint(x=13, y=14), GridPoint(x=13, y=16)],
                    height_mm=0.9,
                    length_mm=5.08,
                ),
            ]
        }
    )
    rep_tall_ok = evaluate_candidate(proj, pls, tall_ok_wires)
    assert rep_tall_ok.software_solderable is False
    assert any(v.code == "insulated_stack_height_exceeded" for v in rep_tall_ok.violations)


def _nettie_project(mode: str) -> ProjectDocument:
    board = get_board_preset("perf_5x7cm")
    comps = [
        ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
        ComponentInstance(refdes="R2", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"),
    ]
    if mode == "zero_ohm_resistor":
        comps.append(
            ComponentInstance(
                refdes="R0", part_def_id="res_zero_ohm_bridge", footprint_id="axial_0.25w", value="0R"
            )
        )
        agnd_nodes = [NetNode(refdes="R1", logical_pin="1"), NetNode(refdes="R0", logical_pin="1")]
        dgnd_nodes = [NetNode(refdes="R2", logical_pin="1"), NetNode(refdes="R0", logical_pin="2")]
        ties = [
            NetTieDef(
                tie_id="tie1",
                connected_nets=["AGND", "DGND"],
                implementation="zero_ohm_resistor",
                bound_resistor_refdes="R0",
                confirmed_by_user=True,
            )
        ]
    else:
        agnd_nodes = [NetNode(refdes="R1", logical_pin="1"), NetNode(refdes="R1", logical_pin="2")]
        dgnd_nodes = [NetNode(refdes="R2", logical_pin="1"), NetNode(refdes="R2", logical_pin="2")]
        ties = [
            NetTieDef(
                tie_id="tie1",
                connected_nets=["AGND", "DGND"],
                implementation="single_pad_bridge",
                anchor_pad=GridPoint(x=4, y=6),
                confirmed_by_user=True,
            )
        ]

    netlist = CanonicalNetlist(
        source_type="manual",
        components=comps,
        nets=[
            NetDef(net_id="AGND", name="AGND", net_class="ground", nodes=agnd_nodes, verified_by_user=True),
            NetDef(net_id="DGND", name="DGND", net_class="ground", nodes=dgnd_nodes, verified_by_user=True),
        ],
        net_ties=ties,
    )
    parts, fps = resolve_libraries_for_netlist(netlist)
    return ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id=f"nettie-{mode}",
        name="NetTie Test",
        created_at="2026-12-13T18:00:00+08:00",
        updated_at="2026-12-13T18:00:00+08:00",
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
    )


def test_cat5_dual_mode_nettie() -> None:
    # Mode 1: single_pad_bridge
    p_pad = _nettie_project("single_pad_bridge")
    r1 = _place(p_pad, "R1", GridPoint(x=1, y=2))  # (1,2), (4,2)
    r2 = _place(p_pad, "R2", GridPoint(x=1, y=9))  # (1,9), (4,9)
    anchor = GridPoint(x=4, y=6)
    rt_ok = RoutingSolution(
        bottom_bare_traces=[
            BottomBareTrace(
                trace_id="t_agnd_1",
                net_id="AGND",
                start_pad=GridPoint(x=1, y=2),
                end_pad=GridPoint(x=4, y=2),
                path_points=[GridPoint(x=1, y=2), GridPoint(x=4, y=2)],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.6,
                wire_diameter_mm=0.6,
            ),
            BottomBareTrace(
                trace_id="t_agnd_tie",
                net_id="AGND",
                start_pad=GridPoint(x=4, y=2),
                end_pad=anchor,
                path_points=[GridPoint(x=4, y=2), anchor],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.6,
                wire_diameter_mm=0.6,
            ),
            BottomBareTrace(
                trace_id="t_dgnd_1",
                net_id="DGND",
                start_pad=GridPoint(x=1, y=9),
                end_pad=GridPoint(x=4, y=9),
                path_points=[GridPoint(x=1, y=9), GridPoint(x=4, y=9)],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.6,
                wire_diameter_mm=0.6,
            ),
            BottomBareTrace(
                trace_id="t_dgnd_tie",
                net_id="DGND",
                start_pad=GridPoint(x=4, y=9),
                end_pad=anchor,
                path_points=[GridPoint(x=4, y=9), anchor],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.6,
                wire_diameter_mm=0.6,
            ),
        ],
        net_tie_realizations=[NetTieRealization(tie_id="tie1", implementation="single_pad_bridge", pad=anchor)],
    )
    assert evaluate_candidate(p_pad, [r1, r2], rt_ok).software_solderable is True

    # Adding a second contact outside anchor -> short_circuit
    rt_bad = rt_ok.model_copy(
        update={
            "bottom_bare_traces": [
                *rt_ok.bottom_bare_traces,
                BottomBareTrace(
                    trace_id="t_short",
                    net_id="DGND",
                    start_pad=GridPoint(x=1, y=9),
                    end_pad=GridPoint(x=1, y=2),
                    path_points=[GridPoint(x=1, y=9), GridPoint(x=1, y=2)],
                    routing_method="tinned_copper_wire",
                    trace_width_mm=0.6,
                    wire_diameter_mm=0.6,
                ),
            ]
        }
    )
    rep_pad_bad = evaluate_candidate(p_pad, [r1, r2], rt_bad)
    assert rep_pad_bad.software_solderable is False
    assert any(v.code == "short_circuit" for v in rep_pad_bad.violations)

    # Mode 2: zero_ohm_resistor (zero copper exemption)
    p_res = _nettie_project("zero_ohm_resistor")
    r1_z = _place(p_res, "R1", GridPoint(x=1, y=2))   # pin1=(1,2)
    r0_z = _place(p_res, "R0", GridPoint(x=6, y=2))   # pin1=(6,2), pin2=(9,2)
    r2_z = _place(p_res, "R2", GridPoint(x=12, y=2))  # pin1=(12,2)
    rt_res_ok = RoutingSolution(
        bottom_bare_traces=[
            BottomBareTrace(
                trace_id="t_agnd",
                net_id="AGND",
                start_pad=GridPoint(x=1, y=2),
                end_pad=GridPoint(x=6, y=2),
                path_points=[GridPoint(x=1, y=2), GridPoint(x=6, y=2)],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.6,
                wire_diameter_mm=0.6,
            ),
            BottomBareTrace(
                trace_id="t_dgnd",
                net_id="DGND",
                start_pad=GridPoint(x=9, y=2),
                end_pad=GridPoint(x=12, y=2),
                path_points=[GridPoint(x=9, y=2), GridPoint(x=12, y=2)],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.6,
                wire_diameter_mm=0.6,
            ),
        ],
        net_tie_realizations=[
            NetTieRealization(tie_id="tie1", implementation="zero_ohm_resistor", bound_resistor_refdes="R0")
        ],
    )
    assert evaluate_candidate(p_res, [r1_z, r0_z, r2_z], rt_res_ok).software_solderable is True

    # Copper bridge between AGND & DGND in zero_ohm_resistor mode -> short_circuit
    rt_res_bad = rt_res_ok.model_copy(
        update={
            "bottom_bare_traces": [
                *rt_res_ok.bottom_bare_traces,
                BottomBareTrace(
                    trace_id="t_illegal_bridge",
                    net_id="AGND",
                    start_pad=GridPoint(x=6, y=2),
                    end_pad=GridPoint(x=9, y=2),
                    path_points=[GridPoint(x=6, y=2), GridPoint(x=9, y=2)],
                    routing_method="solder_bridge",
                    trace_width_mm=0.8,
                    wire_diameter_mm=0.8,
                ),
            ]
        }
    )
    rep_res_bad = evaluate_candidate(p_res, [r1_z, r0_z, r2_z], rt_res_bad)
    assert rep_res_bad.software_solderable is False
    assert any(v.code == "short_circuit" for v in rep_res_bad.violations)


def test_cat6_solder_bridge_three_tiers_and_ranking() -> None:
    # 1. Parallel different-net bare traces 1 grid apart -> warning / confirm_required, pass_with_risk_confirmation
    proj, pls, routing = _clean_t1_placements_and_routing()
    clean_rep = evaluate_candidate(proj, pls, routing)

    risky_routing = routing.model_copy(
        update={
            "bottom_bare_traces": [
                *routing.bottom_bare_traces,
                BottomBareTrace(
                    trace_id="tr_parallel_vcc",
                    net_id="VCC_5V",
                    start_pad=GridPoint(x=11, y=2),
                    end_pad=GridPoint(x=11, y=4),
                    path_points=[GridPoint(x=11, y=2), GridPoint(x=11, y=4)],
                    routing_method="solder_bridge",
                    trace_width_mm=0.8,
                    wire_diameter_mm=0.8,
                ),
                BottomBareTrace(
                    trace_id="tr_parallel_gnd",
                    net_id="GND",
                    start_pad=GridPoint(x=12, y=2),
                    end_pad=GridPoint(x=12, y=4),
                    path_points=[GridPoint(x=12, y=2), GridPoint(x=12, y=4)],
                    routing_method="solder_bridge",
                    trace_width_mm=0.8,
                    wire_diameter_mm=0.8,
                ),
            ]
        }
    )
    risky_rep = evaluate_candidate(proj, pls, risky_routing)
    assert risky_rep.software_solderable is True
    assert risky_rep.solderability_status == "pass_with_risk_confirmation"
    assert risky_rep.requires_risk_ack is True
    assert any(
        v.code == "routing_solder_bridge_risk" and v.action_level == "confirm_required"
        for v in risky_rep.violations
    )
    assert risky_rep.sub_scores.solderability < clean_rep.sub_scores.solderability

    # 2. DIP-8 natural adjacent pins -> info / advisory only
    t2_555 = get_benchmark_project("T2_NE555")
    u1 = _place(t2_555, "U1", GridPoint(x=5, y=5))
    rep_dip = evaluate_candidate(t2_555, [u1], RoutingSolution())
    assert any(
        v.code == "package_inherent_adjacent_pins"
        and v.severity == "info"
        and v.action_level == "advisory"
        for v in rep_dip.violations
    )

    # 3. Candidate ranking: valid always beats invalid, higher score beats lower score
    c_invalid = LayoutCandidate(
        candidate_id="bad",
        candidate_content_hash="a" * 64,
        solve_status="partial",
        routing=RoutingSolution(),
        evaluation=DrcAndScoreReport(
            drc_passed=False,
            software_solderable=False,
            solderability_status="blocked_invalid",
            rank_tier="invalid",
            metrics=ScoreMetrics(),
            sub_scores=SubScores(solderability=99, signal_layout_score=99, neatness=99, compactness=99),
            overall_score=None,
        ),
    )
    c_low = LayoutCandidate(
        candidate_id="low",
        candidate_content_hash="b" * 64,
        solve_status="success",
        routing=routing,
        evaluation=risky_rep,
    )
    c_high = LayoutCandidate(
        candidate_id="high",
        candidate_content_hash="c" * 64,
        solve_status="success",
        routing=routing,
        evaluation=clean_rep,
    )
    ranked = rank_candidates([c_invalid, c_low, c_high])
    assert [c.candidate_id for c in ranked] == ["high", "low", "bad"]


def test_blind_spot_a_compressed_parallel_bare_traces_and_adjacent_pin_pad() -> None:
    """Blind Spot A: long compressed straight bare traces and bare traces passing 1-grid next to a foreign pin pad."""
    proj, pls, routing = _clean_t1_placements_and_routing()

    # 1. Compressed parallel straight bare traces: (0,20)->(12,20) vs (2,21)->(10,21)
    parallel_routing = routing.model_copy(
        update={
            "bottom_bare_traces": [
                *routing.bottom_bare_traces,
                BottomBareTrace(
                    trace_id="tr_long_vcc",
                    net_id="VCC_5V",
                    start_pad=GridPoint(x=0, y=20),
                    end_pad=GridPoint(x=12, y=20),
                    path_points=[GridPoint(x=0, y=20), GridPoint(x=12, y=20)],
                    routing_method="tinned_copper_wire",
                    trace_width_mm=0.6,
                    wire_diameter_mm=0.6,
                ),
                BottomBareTrace(
                    trace_id="tr_long_gnd",
                    net_id="GND",
                    start_pad=GridPoint(x=2, y=21),
                    end_pad=GridPoint(x=10, y=21),
                    path_points=[GridPoint(x=2, y=21), GridPoint(x=10, y=21)],
                    routing_method="tinned_copper_wire",
                    trace_width_mm=0.6,
                    wire_diameter_mm=0.6,
                ),
            ]
        }
    )
    rep_par = evaluate_candidate(proj, pls, parallel_routing)
    assert rep_par.solderability_status == "pass_with_risk_confirmation"
    assert any(
        v.code == "routing_solder_bridge_risk" and v.action_level == "confirm_required"
        for v in rep_par.violations
    )

    # 2. Bare trace passing 1 grid adjacent to a foreign-net component pin pad (D1.1 at (8,8), LED_A)
    adj_pin_routing = routing.model_copy(
        update={
            "bottom_bare_traces": [
                *routing.bottom_bare_traces,
                BottomBareTrace(
                    trace_id="tr_vcc_near_d1",
                    net_id="VCC_5V",
                    start_pad=GridPoint(x=7, y=7),
                    end_pad=GridPoint(x=8, y=7),
                    path_points=[GridPoint(x=7, y=7), GridPoint(x=8, y=7)],
                    routing_method="tinned_copper_wire",
                    trace_width_mm=0.6,
                    wire_diameter_mm=0.6,
                ),
            ]
        }
    )
    rep_adj = evaluate_candidate(proj, pls, adj_pin_routing)
    assert rep_adj.solderability_status == "pass_with_risk_confirmation"
    assert any(
        v.code == "routing_solder_bridge_risk" and set(v.involved_nets) == {"LED_A", "VCC_5V"}
        for v in rep_adj.violations
    )


def test_blind_spot_b_straight_bent_lead_crossing_occupied_hole() -> None:
    """Blind Spot B: straight 2-3 grid BentLeadBridge [start, end] crossing another component's pin hole."""
    proj, pls, routing = _clean_t1_placements_and_routing()
    # R3.2 is at (5,8), D1.1 is at (8,8) (3 grids). Place an extra LED or move R1 so a pin sits at (7,8) on LED_A?
    # Better: use R1.2 at (6,2) -> (6,5) R2.1, and place D1 at (6,3) or test with a 2-grid bent lead crossing R1.2.
    # Place D1 at (6,3) (pins (6,3) & (7,3)), and bend R1.2(6,2) -> (6,4) -> (6,5) R2.1(V_DIV) with compressed [start, end]!
    j1, r1, r2, r3, _ = pls
    d1_blocking = _place(proj, "D1", GridPoint(x=6, y=3), rotation=0)  # pin1=(6,3), pin2=(7,3)
    pls_blocking = [j1, r1, r2, r3, d1_blocking]

    routing_bad_bend = routing.model_copy(
        update={
            "bottom_bare_traces": [t for t in routing.bottom_bare_traces if t.trace_id != "tr_div"],
            "bent_lead_bridges": [
                BentLeadBridge(
                    bridge_id="br_cross_hole",
                    net_id="V_DIV",
                    source_refdes="R1",
                    source_physical_pin="2",
                    target_pad=r2.pin_grid_map["1"],  # (6,5)
                    target_refdes_pin="R2.1",
                    path_points=[r1.pin_grid_map["2"], r2.pin_grid_map["1"]],  # compressed [(6,2), (6,5)]
                    lead_diameter_mm=0.6,
                    bend_length_grids=3,
                )
            ],
        }
    )
    rep = evaluate_candidate(proj, pls_blocking, routing_bad_bend)
    assert rep.software_solderable is False
    assert rep.solderability_status == "blocked_invalid"
    assert any(
        v.code == "sequence_conflict" and GridPoint(x=6, y=3) in v.coords
        for v in rep.violations
    )


def test_blind_spot_c_three_collinear_staggered_ok_wires() -> None:
    """Blind Spot C: 3 collinear staggered bottom OK wires overlapping on x=2..8 must trigger insulated_stack_overload."""
    proj, pls, routing = _clean_t1_placements_and_routing()
    staggered_ok = routing.model_copy(
        update={
            "bottom_insulated_wires": [
                BottomInsulatedWire(
                    wire_id="ok_1",
                    net_id="VCC_5V",
                    start_pad=GridPoint(x=0, y=22),
                    end_pad=GridPoint(x=10, y=22),
                    waypoints=[GridPoint(x=0, y=22), GridPoint(x=10, y=22)],
                    height_mm=0.4,
                    length_mm=25.4,
                ),
                BottomInsulatedWire(
                    wire_id="ok_2",
                    net_id="GND",
                    start_pad=GridPoint(x=0, y=22),
                    end_pad=GridPoint(x=8, y=22),
                    waypoints=[GridPoint(x=0, y=22), GridPoint(x=8, y=22)],
                    height_mm=0.4,
                    length_mm=20.32,
                ),
                BottomInsulatedWire(
                    wire_id="ok_3",
                    net_id="V_DIV",
                    start_pad=GridPoint(x=2, y=22),
                    end_pad=GridPoint(x=10, y=22),
                    waypoints=[GridPoint(x=2, y=22), GridPoint(x=10, y=22)],
                    height_mm=0.4,
                    length_mm=20.32,
                ),
            ]
        }
    )
    rep = evaluate_candidate(proj, pls, staggered_ok)
    assert rep.software_solderable is False
    assert rep.solderability_status == "blocked_invalid"
    assert any(v.code == "insulated_stack_overload" for v in rep.violations)


def test_clearance_keepout_and_solder_access_zones_wired() -> None:
    """Verify clearance_keepout_mm (hard error + placer avoidance) and solder_access_zones (warning)."""
    from perfpilot.models import LockedPlacement
    from perfpilot.solver.placement import place_components

    # 1. clearance_keepout_mm on terminal_2p_5mm (south keepout: y_min=3.8..y_max=8.0)
    board = get_board_preset("perf_5x7cm")
    nl = CanonicalNetlist(
        source_type="manual",
        components=[
            ComponentInstance(refdes="J1", part_def_id="conn_terminal_2p", footprint_id="terminal_2p_5mm", value="5V"),
            ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", value="1k"),
        ],
        nets=[
            NetDef(
                net_id="N1",
                name="N1",
                net_class="power",
                nodes=[NetNode(refdes="J1", logical_pin="1"), NetNode(refdes="R1", logical_pin="1")],
                verified_by_user=True,
            ),
            NetDef(
                net_id="N2",
                name="N2",
                net_class="ground",
                nodes=[NetNode(refdes="J1", logical_pin="2"), NetNode(refdes="R1", logical_pin="2")],
                verified_by_user=True,
            ),
        ],
    )
    parts, fps = resolve_libraries_for_netlist(nl)
    proj = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="keepout-test",
        name="Keepout Test",
        created_at="2026-12-13T18:00:00+08:00",
        updated_at="2026-12-13T18:00:00+08:00",
        board=board,
        netlist=nl,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(
            locked_placements=[LockedPlacement(refdes="J1", variant_id="standard", origin=GridPoint(x=4, y=4), rotation=0)]
        ),
    )
    # R1 placed at y=6 (2 grids south of J1): body doesn't overlap J1 body (y_max=3.8), but enters keepout (3.8..8.0)
    j1_pl = _place(proj, "J1", GridPoint(x=4, y=4), rotation=0)
    r1_bad = _place(proj, "R1", GridPoint(x=4, y=6), rotation=0)
    rep_ko = evaluate_candidate(proj, [j1_pl, r1_bad], RoutingSolution())
    assert rep_ko.software_solderable is False
    assert any(v.code == "clearance_keepout_conflict" for v in rep_ko.violations)

    # Placer must respect J1's clearance_keepout_mm and place R1 outside it
    res = place_components(proj)
    assert not res.failure_reasons
    rep_placed = evaluate_candidate(proj, res.placements, RoutingSolution())
    assert not any(v.code == "clearance_keepout_conflict" for v in rep_placed.violations)

    # 2. solder_access_zones on axial_0.25w (min_clear_radius_mm=1.2) blocked by adjacent body or OK wire
    proj_t1, pls_t1, routing_t1 = _clean_t1_placements_and_routing()
    # Run an unrelated bottom OK wire right across R1.1 (3,2) without terminating there
    wire_blocking_pad = routing_t1.model_copy(
        update={
            "bottom_insulated_wires": [
                BottomInsulatedWire(
                    wire_id="ok_block",
                    net_id="GND",
                    start_pad=GridPoint(x=3, y=0),
                    end_pad=GridPoint(x=3, y=4),
                    waypoints=[GridPoint(x=3, y=0), GridPoint(x=3, y=4)],
                    height_mm=0.55,
                    length_mm=10.16,
                )
            ]
        }
    )
    rep_access = evaluate_candidate(proj_t1, pls_t1, wire_blocking_pad)
    assert any(
        v.code == "solder_access_blocked" and "R1" in v.involved_refdes
        for v in rep_access.violations
    )


def test_isolation_rule_violation_and_unconfirmed_skip() -> None:
    """Stage 6.1: confirmed isolation_rules check pin-grid gap; unconfirmed rules are skipped."""
    proj, pls, routing = _clean_t1_placements_and_routing()
    # In _clean_t1_placements_and_routing: R1 is at (3,2)-(3,5), R2 is at (6,2)-(6,5) -> min distance = 3 grids
    groups = [
        FunctionalGroup(group_id="g_a", name="Group A", domain="analog", member_refdes=["R1"]),
        FunctionalGroup(group_id="g_b", name="Group B", domain="digital", member_refdes=["R2"]),
    ]

    # 1. min_gap_grids=3 -> passes cleanly
    proj_ok = proj.model_copy(
        update={
            "constraints": DesignConstraints(
                functional_groups=groups,
                isolation_rules=[IsolationRule(group_a_id="g_a", group_b_id="g_b", min_gap_grids=3, confirmed_by_user=True)],
            )
        }
    )
    rep_ok = evaluate_candidate(proj_ok, pls, routing)
    assert not any(v.code == "isolation_gap_violation" for v in rep_ok.violations)

    # 2. min_gap_grids=5 -> triggers confirm_required warning
    proj_bad = proj.model_copy(
        update={
            "constraints": DesignConstraints(
                functional_groups=groups,
                isolation_rules=[IsolationRule(group_a_id="g_a", group_b_id="g_b", min_gap_grids=5, confirmed_by_user=True)],
            )
        }
    )
    rep_bad = evaluate_candidate(proj_bad, pls, routing)
    hits = [v for v in rep_bad.violations if v.code == "isolation_gap_violation"]
    assert len(hits) == 1
    assert hits[0].severity == "warning"
    assert hits[0].action_level == "confirm_required"
    assert rep_bad.solderability_status == "pass_with_risk_confirmation"

    # 3. Unconfirmed rule (confirmed_by_user=False) must be skipped
    proj_unconf = proj.model_copy(
        update={
            "constraints": DesignConstraints(
                functional_groups=groups,
                isolation_rules=[IsolationRule(group_a_id="g_a", group_b_id="g_b", min_gap_grids=10, confirmed_by_user=False)],
            )
        }
    )
    rep_unconf = evaluate_candidate(proj_unconf, pls, routing)
    assert not any(v.code == "isolation_gap_violation" for v in rep_unconf.violations)


def test_grounding_rule_forbidden_single_point_and_unconfirmed_skip() -> None:
    """Stage 6.1: grounding_rules check forbidden_connections (error) and single_point_connection (warning)."""
    # 1. Valid single_point_connection with 1 confirmed NetTie (0R) passes without grounding violations
    proj_0r = _nettie_project("zero_ohm_resistor")
    proj_0r_rule = proj_0r.model_copy(
        update={
            "constraints": DesignConstraints(
                grounding_rules=[
                    GroundingRule(
                        topology="single_point_connection",
                        ground_nets=["AGND", "DGND"],
                        confirmed_by_user=True,
                    )
                ]
            )
        }
    )
    pls_0r = [
        _place(proj_0r_rule, "R1", GridPoint(x=1, y=2)),
        _place(proj_0r_rule, "R0", GridPoint(x=6, y=2)),
        _place(proj_0r_rule, "R2", GridPoint(x=12, y=2)),
    ]
    rt_0r = RoutingSolution(
        bottom_bare_traces=[
            BottomBareTrace(
                trace_id="t1", net_id="AGND", start_pad=GridPoint(x=1, y=2), end_pad=GridPoint(x=6, y=2),
                path_points=[GridPoint(x=1, y=2), GridPoint(x=6, y=2)],
                routing_method="tinned_copper_wire", trace_width_mm=0.6, wire_diameter_mm=0.6,
            ),
            BottomBareTrace(
                trace_id="t2", net_id="DGND", start_pad=GridPoint(x=9, y=2), end_pad=GridPoint(x=12, y=2),
                path_points=[GridPoint(x=9, y=2), GridPoint(x=12, y=2)],
                routing_method="tinned_copper_wire", trace_width_mm=0.6, wire_diameter_mm=0.6,
            ),
        ],
        net_tie_realizations=[
            NetTieRealization(tie_id="tie1", implementation="zero_ohm_resistor", bound_resistor_refdes="R0")
        ],
    )
    rep_ok = evaluate_candidate(proj_0r_rule, pls_0r, rt_0r)
    assert rep_ok.drc_passed is True
    assert not any(v.code.startswith("grounding_") for v in rep_ok.violations)

    # 2. Missing NetTie bridge under single_point_connection -> grounding_topology_violation (warning/confirm_required), NOT open_circuit
    proj_no_tie = proj_0r_rule.model_copy(
        update={
            "netlist": proj_0r_rule.netlist.model_copy(update={"net_ties": []}),
        }
    )
    rt_no_tie = rt_0r.model_copy(update={"net_tie_realizations": []})
    rep_topo = evaluate_candidate(proj_no_tie, pls_0r, rt_no_tie)
    topo_hits = [v for v in rep_topo.violations if v.code == "grounding_topology_violation"]
    assert len(topo_hits) == 1
    assert topo_hits[0].severity == "warning"
    assert topo_hits[0].action_level == "confirm_required"
    assert not any(v.code == "open_circuit" for v in rep_topo.violations)

    # 3. forbidden_connections directly connected in conductive_graph -> grounding_forbidden_connection (error)
    proj_forbid = proj_no_tie.model_copy(
        update={
            "constraints": DesignConstraints(
                grounding_rules=[
                    GroundingRule(
                        topology="split_ground",
                        ground_nets=["AGND", "DGND"],
                        forbidden_connections=[("AGND", "DGND")],
                        confirmed_by_user=True,
                    )
                ]
            )
        }
    )
    rt_short = rt_no_tie.model_copy(
        update={
            "bottom_bare_traces": [
                *rt_no_tie.bottom_bare_traces,
                BottomBareTrace(
                    trace_id="t_short", net_id="AGND", start_pad=GridPoint(x=6, y=2), end_pad=GridPoint(x=9, y=2),
                    path_points=[GridPoint(x=6, y=2), GridPoint(x=9, y=2)],
                    routing_method="tinned_copper_wire", trace_width_mm=0.6, wire_diameter_mm=0.6,
                ),
            ]
        }
    )
    rep_forbid = evaluate_candidate(proj_forbid, pls_0r, rt_short)
    forbid_hits = [v for v in rep_forbid.violations if v.code == "grounding_forbidden_connection"]
    assert len(forbid_hits) == 1
    assert forbid_hits[0].severity == "error"
    assert forbid_hits[0].action_level == "blocking_error"
    assert rep_forbid.software_solderable is False

    # 4. Unconfirmed grounding rule (confirmed_by_user=False) must be skipped
    proj_unconf = proj_no_tie.model_copy(
        update={
            "constraints": DesignConstraints(
                grounding_rules=[
                    GroundingRule(
                        topology="single_point_connection",
                        ground_nets=["AGND", "DGND"],
                        forbidden_connections=[("AGND", "DGND")],
                        confirmed_by_user=False,
                    )
                ]
            )
        }
    )
    rep_unconf = evaluate_candidate(proj_unconf, pls_0r, rt_short)
    assert not any(v.code.startswith("grounding_") for v in rep_unconf.violations)


def test_net_routing_rules_max_length_and_forbid_wires() -> None:
    """Stage 6.1: NetRule.max_length_grids (warning), forbid_top_jumper (error), forbid_bottom_ok_wire (error)."""
    proj, pls, routing = _clean_t1_placements_and_routing()
    # In clean T1, VCC_5V bare trace total length is 15 grids.
    # 1. max_length_grids=15 -> passes
    proj_len_ok = proj.model_copy(
        update={
            "constraints": DesignConstraints(
                net_routing_rules=[NetRule(net_id="VCC_5V", max_length_grids=15)]
            )
        }
    )
    rep_len_ok = evaluate_candidate(proj_len_ok, pls, routing)
    assert not any(v.code == "net_max_length_exceeded" for v in rep_len_ok.violations)

    # 2. max_length_grids=10 -> triggers net_max_length_exceeded (warning / confirm_required)
    proj_len_bad = proj.model_copy(
        update={
            "constraints": DesignConstraints(
                net_routing_rules=[NetRule(net_id="VCC_5V", max_length_grids=10)]
            )
        }
    )
    rep_len_bad = evaluate_candidate(proj_len_bad, pls, routing)
    len_hits = [v for v in rep_len_bad.violations if v.code == "net_max_length_exceeded"]
    assert len(len_hits) == 1
    assert len_hits[0].severity == "warning"
    assert len_hits[0].action_level == "confirm_required"

    # 3. forbid_top_jumper & forbid_bottom_ok_wire -> error / blocking_error
    routing_with_wires = routing.model_copy(
        update={
            "top_insulated_jumpers": [
                TopInsulatedJumper(
                    jumper_id="jp_forbid",
                    net_id="VCC_5V",
                    start_hole=GridPoint(x=12, y=12),
                    end_hole=GridPoint(x=14, y=14),
                    waypoints=[GridPoint(x=12, y=12), GridPoint(x=14, y=14)],
                    height_mm=1.0,
                    length_mm=7.18,
                )
            ],
            "bottom_insulated_wires": [
                BottomInsulatedWire(
                    wire_id="ok_forbid",
                    net_id="GND",
                    start_pad=GridPoint(x=12, y=15),
                    end_pad=GridPoint(x=14, y=15),
                    waypoints=[GridPoint(x=12, y=15), GridPoint(x=14, y=15)],
                    height_mm=0.55,
                    length_mm=5.08,
                )
            ],
        }
    )
    proj_forbid = proj.model_copy(
        update={
            "constraints": DesignConstraints(
                net_routing_rules=[
                    NetRule(net_id="VCC_5V", forbid_top_jumper=True),
                    NetRule(net_id="GND", forbid_bottom_ok_wire=True),
                ]
            )
        }
    )
    rep_forbid = evaluate_candidate(proj_forbid, pls, routing_with_wires)
    assert rep_forbid.software_solderable is False
    assert any(v.code == "net_forbid_top_jumper" and v.severity == "error" for v in rep_forbid.violations)
    assert any(v.code == "net_forbid_bottom_ok_wire" and v.severity == "error" for v in rep_forbid.violations)


def test_blind_spot_c_stack_overload_and_height_reported_together() -> None:
    """3 thick staggered bottom OK wires breaking both stack count (>2) and height (>1.5mm) report both errors."""
    proj, pls, routing = _clean_t1_placements_and_routing()
    thick_staggered = routing.model_copy(
        update={
            "bottom_insulated_wires": [
                BottomInsulatedWire(
                    wire_id="ok_thick_1",
                    net_id="VCC_5V",
                    start_pad=GridPoint(x=0, y=22),
                    end_pad=GridPoint(x=10, y=22),
                    waypoints=[GridPoint(x=0, y=22), GridPoint(x=10, y=22)],
                    height_mm=0.6,
                    length_mm=25.4,
                ),
                BottomInsulatedWire(
                    wire_id="ok_thick_2",
                    net_id="GND",
                    start_pad=GridPoint(x=0, y=22),
                    end_pad=GridPoint(x=8, y=22),
                    waypoints=[GridPoint(x=0, y=22), GridPoint(x=8, y=22)],
                    height_mm=0.6,
                    length_mm=20.32,
                ),
                BottomInsulatedWire(
                    wire_id="ok_thick_3",
                    net_id="V_DIV",
                    start_pad=GridPoint(x=2, y=22),
                    end_pad=GridPoint(x=10, y=22),
                    waypoints=[GridPoint(x=2, y=22), GridPoint(x=10, y=22)],
                    height_mm=0.6,
                    length_mm=20.32,
                ),
            ]
        }
    )
    rep = evaluate_candidate(proj, pls, thick_staggered)
    assert rep.software_solderable is False
    assert rep.solderability_status == "blocked_invalid"
    codes = {v.code for v in rep.violations}
    assert "insulated_stack_overload" in codes
    assert "insulated_stack_height_exceeded" in codes


def test_solder_access_zone_directional_cone_body_block_and_rotation() -> None:
    """Directional solder_access_zones rotate with component orientation and warn when blocked by a nearby body."""
    proj, pls, routing = _clean_t1_placements_and_routing()
    # Attach a directional south approach cone (radius 4.0mm) on axial_0.25w pin 1; when rotated 90 deg CW it faces west.
    fp_axial = proj.footprints["axial_0.25w"]
    patched_variants = [
        v.model_copy(
            update={
                "solder_access_zones": [
                    SolderAccessZone(
                        pad_offset=GridPoint(x=0, y=0),
                        approach_cone_side="south",
                        min_clear_radius_mm=4.0,
                    )
                ]
            }
        )
        if v.variant_id == "axial_flat_3"
        else v
        for v in fp_axial.mounting_variants
    ]
    proj_cone = proj.model_copy(
        update={
            "footprints": {
                **proj.footprints,
                "axial_0.25w": fp_axial.model_copy(update={"mounting_variants": patched_variants}),
            }
        }
    )
    # R1 at (6, 4) rot=90 -> pin 1 at (6, 4), west approach cone extends to x_mm - 4.0mm (~x=4.4..6)
    r1_pl = _place(proj_cone, "R1", GridPoint(x=6, y=4), rotation=90, variant_id="axial_flat_3")
    # R2 body placed directly to the west at (5, 4) rot=90 blocks R1's rotated west cone (not vice versa)
    r2_west = _place(proj_cone, "R2", GridPoint(x=5, y=4), rotation=90, variant_id="axial_flat_3")
    rep_blocked = evaluate_candidate(proj_cone, [r1_pl, r2_west], RoutingSolution())
    assert any(
        v.code == "solder_access_blocked"
        and v.severity == "warning"
        and v.action_level == "confirm_required"
        and v.involved_refdes == ["R1", "R2"]
        and v.coords == [GridPoint(x=6, y=4)]
        for v in rep_blocked.violations
    )
    assert not any(
        v.code == "solder_access_blocked" and v.involved_refdes == ["R2", "R1"]
        for v in rep_blocked.violations
    )

    # Moving R2 to the east at (7, 4) rot=90 leaves R1's west cone unobstructed (and now R1 blocks R2's west cone)
    r2_east = _place(proj_cone, "R2", GridPoint(x=7, y=4), rotation=90, variant_id="axial_flat_3")
    rep_clear = evaluate_candidate(proj_cone, [r1_pl, r2_east], RoutingSolution())
    assert not any(
        v.code == "solder_access_blocked" and v.involved_refdes == ["R1", "R2"]
        for v in rep_clear.violations
    )
    assert any(
        v.code == "solder_access_blocked"
        and v.involved_refdes == ["R2", "R1"]
        and v.coords == [GridPoint(x=7, y=4)]
        for v in rep_clear.violations
    )


def test_top_jumper_blocked_by_non_flush_clearance_keepout() -> None:
    """TopInsulatedJumper crossing clearance_keepout_mm of a non-flush, non-adjustable component is hard-blocked."""
    proj, pls, routing = _clean_t1_placements_and_routing()
    # axial_0.25w is non-flush (is_flush_mounted=False) and non-adjustable (is_adjustable=False).
    # Give axial_flat_3 a south clearance_keepout_mm box spanning y=+2.0..+6.5mm (around y_grid +1..+2).
    fp_axial = proj.footprints["axial_0.25w"]
    assert fp_axial.is_flush_mounted is False and fp_axial.is_adjustable is False
    patched_variants = [
        v.model_copy(
            update={
                "clearance_keepout_mm": RectMM(x_min=-1.0, y_min=2.0, x_max=8.5, y_max=6.5),
            }
        )
        if v.variant_id == "axial_flat_3"
        else v
        for v in fp_axial.mounting_variants
    ]
    proj_ko = proj.model_copy(
        update={
            "footprints": {
                **proj.footprints,
                "axial_0.25w": fp_axial.model_copy(update={"mounting_variants": patched_variants}),
            }
        }
    )
    # R1 in clean T1 is at (3, 2) rot=0 -> south keepout sits over y=3..4 between x=3..6.
    # Place a top jumper horizontally along y=4 from (2, 4) to (8, 4) (empty holes, clear of R1 body at y=2).
    routing_jp = routing.model_copy(
        update={
            "top_insulated_jumpers": [
                TopInsulatedJumper(
                    jumper_id="jp_keepout_hit",
                    net_id="VCC_5V",
                    start_hole=GridPoint(x=2, y=4),
                    end_hole=GridPoint(x=8, y=4),
                    waypoints=[GridPoint(x=2, y=4), GridPoint(x=8, y=4)],
                    height_mm=1.0,
                    length_mm=15.24,
                )
            ]
        }
    )
    rep = evaluate_candidate(proj_ko, pls, routing_jp)
    assert rep.software_solderable is False
    assert rep.solderability_status == "blocked_invalid"
    assert any(
        v.code == "clearance_keepout_conflict"
        and v.drc_layer == "craft_sequence"
        and v.severity == "error"
        and "R1" in v.involved_refdes
        for v in rep.violations
    )


def test_high_wall_top_jumper_blocked_by_any_component_body_and_pins() -> None:
    """Every component (including non-flush flat resistors and ceramic caps) blocks top jumpers across body and pins."""
    board = get_board_preset("perf_5x7cm")
    netlist = CanonicalNetlist(
        source_type="manual",
        components=[
            ComponentInstance(
                refdes="R1",
                part_def_id="res_generic",
                footprint_id="axial_0.25w",
                value="10k",
                preferred_variant_id="axial_flat_3",
            ),
            ComponentInstance(
                refdes="C1",
                part_def_id="cap_ceramic",
                footprint_id="radial_cap_ceramic",
                value="100nF",
                preferred_variant_id="standard",
            ),
        ],
        nets=[
            NetDef(
                net_id="SIG_A",
                name="SIG_A",
                net_class="signal",
                nodes=[NetNode(refdes="R1", logical_pin="1"), NetNode(refdes="C1", logical_pin="1")],
                verified_by_user=True,
            ),
            NetDef(
                net_id="GND",
                name="GND",
                net_class="ground",
                nodes=[NetNode(refdes="R1", logical_pin="2"), NetNode(refdes="C1", logical_pin="2")],
                verified_by_user=True,
            ),
        ],
    )
    parts, fps = resolve_libraries_for_netlist(netlist)
    assert fps["axial_0.25w"].is_flush_mounted is False
    assert fps["radial_cap_ceramic"].is_flush_mounted is False
    proj = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="test-high-wall-body-pins",
        name="High-Wall Body and Pin Blocking",
        created_at="2026-12-25T00:00:00+08:00",
        updated_at="2026-12-25T00:00:00+08:00",
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(),
    )
    # R1 pins (4, 4) and (7, 4), body spans x=4..7 along y=4.
    # C1 pins (4, 10) and (6, 10), body spans x=4..6 along y=10.
    r1 = _place(proj, "R1", GridPoint(x=4, y=4), rotation=0, variant_id="axial_flat_3")
    c1 = _place(proj, "C1", GridPoint(x=4, y=10), rotation=0, variant_id="standard")
    base_bare = [
        BottomBareTrace(
            trace_id="tr_sig",
            net_id="SIG_A",
            start_pad=GridPoint(x=4, y=4),
            end_pad=GridPoint(x=4, y=10),
            path_points=[GridPoint(x=4, y=4), GridPoint(x=2, y=4), GridPoint(x=2, y=10), GridPoint(x=4, y=10)],
            routing_method="tinned_copper_wire",
            trace_width_mm=0.6,
            wire_diameter_mm=0.6,
        ),
        BottomBareTrace(
            trace_id="tr_gnd",
            net_id="GND",
            start_pad=GridPoint(x=7, y=4),
            end_pad=GridPoint(x=6, y=10),
            path_points=[GridPoint(x=7, y=4), GridPoint(x=9, y=4), GridPoint(x=9, y=10), GridPoint(x=6, y=10)],
            routing_method="tinned_copper_wire",
            trace_width_mm=0.6,
            wire_diameter_mm=0.6,
        ),
    ]

    # 1. Top jumper crossing R1's body vertically at x=5, y=2..6 -> hard-blocked
    rt_res_body = RoutingSolution(
        bottom_bare_traces=base_bare,
        top_insulated_jumpers=[
            TopInsulatedJumper(
                jumper_id="jp_over_r1_body",
                net_id="SIG_A",
                start_hole=GridPoint(x=5, y=2),
                end_hole=GridPoint(x=5, y=6),
                waypoints=[GridPoint(x=5, y=2), GridPoint(x=5, y=6)],
                height_mm=1.0,
                length_mm=10.16,
            )
        ],
    )
    rep_rb = evaluate_candidate(proj, [r1, c1], rt_res_body)
    assert rep_rb.software_solderable is False
    assert any(
        v.code == "jumper_flush_conflict" and v.action_level == "blocking_error" and "R1" in v.involved_refdes
        for v in rep_rb.violations
    )

    # 2. Top jumper passing directly over R1 pin 1 at (4, 4) vertically (clear of axial body x_min=0.9mm) -> hard-blocked
    rt_res_pin = RoutingSolution(
        bottom_bare_traces=base_bare,
        top_insulated_jumpers=[
            TopInsulatedJumper(
                jumper_id="jp_over_r1_pin",
                net_id="SIG_A",
                start_hole=GridPoint(x=4, y=2),
                end_hole=GridPoint(x=4, y=6),
                waypoints=[GridPoint(x=4, y=2), GridPoint(x=4, y=6)],
                height_mm=1.0,
                length_mm=10.16,
            )
        ],
    )
    rep_rp = evaluate_candidate(proj, [r1, c1], rt_res_pin)
    assert rep_rp.software_solderable is False
    assert any(
        v.code == "jumper_flush_conflict" and v.action_level == "blocking_error" and "R1" in v.involved_refdes
        for v in rep_rp.violations
    )

    # 3. Top jumper crossing C1's ceramic capacitor body at x=5, y=8..12 -> hard-blocked
    rt_cap_body = RoutingSolution(
        bottom_bare_traces=base_bare,
        top_insulated_jumpers=[
            TopInsulatedJumper(
                jumper_id="jp_over_c1_body",
                net_id="GND",
                start_hole=GridPoint(x=5, y=8),
                end_hole=GridPoint(x=5, y=12),
                waypoints=[GridPoint(x=5, y=8), GridPoint(x=5, y=12)],
                height_mm=1.0,
                length_mm=10.16,
            )
        ],
    )
    rep_cb = evaluate_candidate(proj, [r1, c1], rt_cap_body)
    assert rep_cb.software_solderable is False
    assert any(
        v.code == "jumper_flush_conflict" and v.action_level == "blocking_error" and "C1" in v.involved_refdes
        for v in rep_cb.violations
    )

    # 4. Disjoint top jumpers routed cleanly in open corridors (no component overlap, no crossing) -> pass
    rt_clean_jps = RoutingSolution(
        bottom_bare_traces=base_bare,
        top_insulated_jumpers=[
            TopInsulatedJumper(
                jumper_id="jp_open_1",
                net_id="SIG_A",
                start_hole=GridPoint(x=12, y=4),
                end_hole=GridPoint(x=15, y=4),
                waypoints=[GridPoint(x=12, y=4), GridPoint(x=15, y=4)],
                height_mm=1.0,
                length_mm=7.62,
            ),
            TopInsulatedJumper(
                jumper_id="jp_open_2",
                net_id="GND",
                start_hole=GridPoint(x=12, y=7),
                end_hole=GridPoint(x=15, y=7),
                waypoints=[GridPoint(x=12, y=7), GridPoint(x=15, y=7)],
                height_mm=1.0,
                length_mm=7.62,
            ),
        ],
    )
    rep_clean = evaluate_candidate(proj, [r1, c1], rt_clean_jps)
    assert not any(
        v.code in ("jumper_flush_conflict", "insulated_stack_overload", "insulated_stack_height_exceeded")
        for v in rep_clean.violations
    )


def test_no_25d_under_socket_nesting_or_top_jumper_under_module() -> None:
    """2.5D layout is abolished: low components or top jumpers under a socketed elevated module are hard-blocked."""
    from perfpilot.models.constraints import CraftPreferences

    board = get_board_preset("perf_7x9cm")
    netlist = CanonicalNetlist(
        source_type="manual",
        components=[
            ComponentInstance(
                refdes="MOD1",
                part_def_id="mod_stm32_bluepill",
                footprint_id="mod_stm32_bluepill",
                value="STM32F103C8T6",
                preferred_variant_id="socketed",
                nc_pins=[str(i) for i in range(1, 41) if i not in (18, 20)],
            ),
            ComponentInstance(
                refdes="R1",
                part_def_id="res_generic",
                footprint_id="axial_0.25w",
                value="10k",
                preferred_variant_id="axial_flat_3",
            ),
        ],
        nets=[
            NetDef(
                net_id="VCC_3V3",
                name="VCC_3V3",
                net_class="power",
                nodes=[NetNode(refdes="MOD1", logical_pin="20"), NetNode(refdes="R1", logical_pin="1")],
                verified_by_user=True,
            ),
            NetDef(
                net_id="GND",
                name="GND",
                net_class="ground",
                nodes=[NetNode(refdes="MOD1", logical_pin="18"), NetNode(refdes="R1", logical_pin="2")],
                verified_by_user=True,
            ),
        ],
    )
    parts, fps = resolve_libraries_for_netlist(netlist)
    # Even if legacy CraftPreferences.allow_low_components_under_socketed_modules=True is passed,
    # DRC must still hard-block under-module nesting and under-module top jumpers.
    proj = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="test-no-25d-socket",
        name="No 2.5D Under-Socket Nesting or Top Jumper",
        created_at="2026-12-25T00:00:00+08:00",
        updated_at="2026-12-25T00:00:00+08:00",
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(
            craft_preferences=CraftPreferences(allow_low_components_under_socketed_modules=True),
        ),
    )
    # MOD1 socketed at (4, 3) rot=0 -> pin rows at x=4 and x=10, y=3..22; middle x=5..9 is under module body.
    mod1 = _place(proj, "MOD1", GridPoint(x=4, y=3), rotation=0, variant_id="socketed")
    # 1. Placing flat resistor R1 underneath MOD1's body at (6, 8) -> hard-blocked with body_overlap
    r1_under = _place(proj, "R1", GridPoint(x=6, y=8), rotation=0, variant_id="axial_flat_3")
    rep_nest = evaluate_candidate(proj, [mod1, r1_under], RoutingSolution())
    assert rep_nest.software_solderable is False
    assert any(
        v.code == "body_overlap"
        and v.action_level == "blocking_error"
        and set(v.involved_refdes) == {"MOD1", "R1"}
        for v in rep_nest.violations
    )

    # 2. Placing R1 cleanly outside MOD1, but running a top jumper under MOD1's body at x=6..8, y=10 -> hard-blocked
    r1_outside = _place(proj, "R1", GridPoint(x=14, y=8), rotation=0, variant_id="axial_flat_3")
    rt_under_jp = RoutingSolution(
        top_insulated_jumpers=[
            TopInsulatedJumper(
                jumper_id="jp_under_mod1",
                net_id="VCC_3V3",
                start_hole=GridPoint(x=6, y=10),
                end_hole=GridPoint(x=8, y=10),
                waypoints=[GridPoint(x=6, y=10), GridPoint(x=8, y=10)],
                height_mm=1.0,
                length_mm=5.08,
            )
        ]
    )
    rep_jp = evaluate_candidate(proj, [mod1, r1_outside], rt_under_jp)
    assert rep_jp.software_solderable is False
    assert any(
        v.code in ("jumper_flush_conflict", "jumper_adjustable_conflict")
        and v.action_level == "blocking_error"
        and "MOD1" in v.involved_refdes
        for v in rep_jp.violations
    )


def test_tampered_wire_waypoints_with_stale_physical_segments_reports_out_of_bounds() -> None:
    """DRC must rebuild segments from authoritative 4-type routing and catch out_of_bounds despite stale cache."""
    from perfpilot.drc.grid_state import expand_routing_to_segments

    proj, pls, routing = _clean_t1_placements_and_routing()
    r3_pin2 = pls[3].pin_grid_map["2"]
    d1_pin1 = pls[4].pin_grid_map["1"]
    valid_wire = BottomInsulatedWire(
        wire_id="ok_drc_cache_test",
        net_id="LED_A",
        start_pad=r3_pin2,
        end_pad=d1_pin1,
        waypoints=[r3_pin2, d1_pin1],
        length_mm=5.08,
    )
    base_routing = routing.model_copy(
        update={
            "bottom_bare_traces": [t for t in routing.bottom_bare_traces if t.trace_id != "tr_led"],
            "bottom_insulated_wires": [valid_wire],
            "physical_segments": [],
        }
    )
    # Populate valid in-bounds cached physical_segments with explicit stack_order=2
    cached_segs = expand_routing_to_segments(pls, base_routing, proj.netlist, proj.parts, proj.footprints)
    cached_segs = [
        seg.model_copy(update={"stack_order": 2}) if seg.source_routing_id == "ok_drc_cache_test" else seg
        for seg in cached_segs
    ]
    valid_routing = base_routing.model_copy(update={"physical_segments": cached_segs})

    # Matching geometry preserves cached stack_order=2
    rebuilt_matching = expand_routing_to_segments(pls, valid_routing, proj.netlist, proj.parts, proj.footprints)
    matching_seg = next(s for s in rebuilt_matching if s.source_routing_id == "ok_drc_cache_test")
    assert matching_seg.stack_order == 2

    clean_rep = evaluate_candidate(proj, pls, valid_routing)
    assert clean_rep.software_solderable is True

    # Tamper wire waypoints out of bounds while preserving stale in-bounds physical_segments cache
    tampered_wire = valid_wire.model_copy(
        update={
            "waypoints": [r3_pin2, GridPoint(x=-5, y=r3_pin2.y), GridPoint(x=-5, y=d1_pin1.y), d1_pin1]
        }
    )
    tampered_routing = valid_routing.model_copy(update={"bottom_insulated_wires": [tampered_wire]})
    assert len(tampered_routing.physical_segments) > 0

    tampered_rep = evaluate_candidate(proj, pls, tampered_routing)
    assert tampered_rep.software_solderable is False
    assert tampered_rep.solderability_status == "blocked_invalid"
    assert any(v.code == "out_of_bounds" and v.severity == "error" for v in tampered_rep.violations)


def test_unsoldered_pass_through_safe_while_soldered_bridge_and_long_parallel_flag_risk() -> None:
    """Refined bridge-risk physics: unsoldered 1-2 grid pass-through is pass_clean; soldered/bridge/3-grid parallel warn."""
    proj = get_benchmark_project("T1")
    j1 = _place(proj, "J1", GridPoint(x=0, y=2), rotation=90)     # pins (0,2)=VCC_5V, (0,3)=GND
    r1 = _place(proj, "R1", GridPoint(x=3, y=2), rotation=0)      # pins (3,2)=VCC_5V, (6,2)=V_DIV
    r2 = _place(proj, "R2", GridPoint(x=6, y=5), rotation=90)     # pins (6,5)=V_DIV,  (6,8)=GND
    d1 = _place(proj, "D1", GridPoint(x=8, y=5), rotation=0)      # pins (8,5)=LED_A,  (9,5)=GND
    r3 = _place(proj, "R3", GridPoint(x=10, y=8), rotation=0)     # pins (10,8)=VCC_5V,(13,8)=LED_A
    pls = [j1, r1, r2, d1, r3]

    # (a) Straight unsoldered tinned_copper_wire (VCC_5V) passing directly through empty hole (7,5)
    #     between two foreign-net pins R2.1 (6,5)=V_DIV and D1.1 (8,5)=LED_A -> 0 risk & pass_clean.
    common_other_traces = [
        BottomBareTrace(
            trace_id="tr_vcc_a",
            net_id="VCC_5V",
            start_pad=GridPoint(x=0, y=2),
            end_pad=GridPoint(x=3, y=2),
            path_points=[GridPoint(x=0, y=2), GridPoint(x=0, y=0), GridPoint(x=3, y=0), GridPoint(x=3, y=2)],
            routing_method="tinned_copper_wire",
            trace_width_mm=0.6,
            wire_diameter_mm=0.6,
        ),
        BottomBareTrace(
            trace_id="tr_vdiv",
            net_id="V_DIV",
            start_pad=GridPoint(x=6, y=2),
            end_pad=GridPoint(x=6, y=5),
            path_points=[
                GridPoint(x=6, y=2),
                GridPoint(x=5, y=2),
                GridPoint(x=5, y=5),
                GridPoint(x=6, y=5),
            ],
            routing_method="tinned_copper_wire",
            trace_width_mm=0.6,
            wire_diameter_mm=0.6,
        ),
        BottomBareTrace(
            trace_id="tr_gnd_a",
            net_id="GND",
            start_pad=GridPoint(x=0, y=3),
            end_pad=GridPoint(x=6, y=8),
            path_points=[
                GridPoint(x=0, y=3),
                GridPoint(x=2, y=3),
                GridPoint(x=2, y=12),
                GridPoint(x=4, y=12),
                GridPoint(x=4, y=8),
                GridPoint(x=6, y=8),
            ],
            routing_method="tinned_copper_wire",
            trace_width_mm=0.6,
            wire_diameter_mm=0.6,
        ),
        BottomBareTrace(
            trace_id="tr_gnd_b",
            net_id="GND",
            start_pad=GridPoint(x=4, y=12),
            end_pad=GridPoint(x=9, y=5),
            path_points=[
                GridPoint(x=4, y=12),
                GridPoint(x=16, y=12),
                GridPoint(x=16, y=2),
                GridPoint(x=9, y=2),
                GridPoint(x=9, y=5),
            ],
            routing_method="tinned_copper_wire",
            trace_width_mm=0.6,
            wire_diameter_mm=0.6,
        ),
        BottomBareTrace(
            trace_id="tr_led",
            net_id="LED_A",
            start_pad=GridPoint(x=8, y=5),
            end_pad=GridPoint(x=13, y=8),
            path_points=[
                GridPoint(x=8, y=5),
                GridPoint(x=8, y=6),
                GridPoint(x=13, y=6),
                GridPoint(x=13, y=8),
            ],
            routing_method="tinned_copper_wire",
            trace_width_mm=0.6,
            wire_diameter_mm=0.6,
        ),
    ]
    clean_pass_routing = RoutingSolution(
        bottom_bare_traces=[
            *common_other_traces,
            BottomBareTrace(
                trace_id="tr_vcc_b",
                net_id="VCC_5V",
                start_pad=GridPoint(x=3, y=0),
                end_pad=GridPoint(x=10, y=8),
                path_points=[
                    GridPoint(x=3, y=0),
                    GridPoint(x=7, y=0),
                    GridPoint(x=7, y=10),
                    GridPoint(x=10, y=10),
                    GridPoint(x=10, y=8),
                ],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.6,
                wire_diameter_mm=0.6,
            ),
        ]
    )
    rep_clean = evaluate_candidate(proj, pls, clean_pass_routing)
    assert rep_clean.software_solderable is True, rep_clean.violations
    assert rep_clean.metrics.routing_solder_bridge_risk_pairs == 0, rep_clean.violations
    assert rep_clean.solderability_status == "pass_clean"

    # (b1) Soldered endpoint/junction at (7,5) adjacent to foreign pins R2.1 (6,5) & D1.1 (8,5) -> confirm_required
    rt_end_adj = RoutingSolution(
        bottom_bare_traces=[
            *common_other_traces,
            BottomBareTrace(
                trace_id="tr_vcc_b1",
                net_id="VCC_5V",
                start_pad=GridPoint(x=3, y=0),
                end_pad=GridPoint(x=7, y=5),
                path_points=[GridPoint(x=3, y=0), GridPoint(x=7, y=0), GridPoint(x=7, y=5)],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.6,
                wire_diameter_mm=0.6,
            ),
            BottomBareTrace(
                trace_id="tr_vcc_b2",
                net_id="VCC_5V",
                start_pad=GridPoint(x=7, y=5),
                end_pad=GridPoint(x=10, y=8),
                path_points=[GridPoint(x=7, y=5), GridPoint(x=7, y=10), GridPoint(x=10, y=10), GridPoint(x=10, y=8)],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.6,
                wire_diameter_mm=0.6,
            ),
        ]
    )
    rep_end = evaluate_candidate(proj, pls, rt_end_adj)
    assert any(
        v.code == "routing_solder_bridge_risk" and v.action_level == "confirm_required"
        for v in rep_end.violations
    )

    # (b2) solder_bridge at (7,5)~(7,6) adjacent to foreign pads -> confirm_required
    rt_sb_adj = RoutingSolution(
        bottom_bare_traces=[
            *common_other_traces,
            BottomBareTrace(
                trace_id="tr_vcc_b1",
                net_id="VCC_5V",
                start_pad=GridPoint(x=3, y=0),
                end_pad=GridPoint(x=7, y=5),
                path_points=[GridPoint(x=3, y=0), GridPoint(x=7, y=0), GridPoint(x=7, y=5)],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.6,
                wire_diameter_mm=0.6,
            ),
            BottomBareTrace(
                trace_id="tr_vcc_sb",
                net_id="VCC_5V",
                start_pad=GridPoint(x=7, y=5),
                end_pad=GridPoint(x=7, y=6),
                path_points=[GridPoint(x=7, y=5), GridPoint(x=7, y=6)],
                routing_method="solder_bridge",
                trace_width_mm=0.8,
                wire_diameter_mm=0.8,
            ),
            BottomBareTrace(
                trace_id="tr_vcc_b2",
                net_id="VCC_5V",
                start_pad=GridPoint(x=7, y=6),
                end_pad=GridPoint(x=10, y=8),
                path_points=[GridPoint(x=7, y=6), GridPoint(x=7, y=10), GridPoint(x=10, y=10), GridPoint(x=10, y=8)],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.6,
                wire_diameter_mm=0.6,
            ),
        ]
    )
    rep_sb = evaluate_candidate(proj, pls, rt_sb_adj)
    assert any(
        v.code == "routing_solder_bridge_risk" and v.action_level == "confirm_required"
        for v in rep_sb.violations
    )

    # (b3) >= 3-grid parallel bare copper wires (even on unsoldered interiors) -> confirm_required
    rt_par3 = clean_pass_routing.model_copy(
        update={
            "bottom_bare_traces": [
                *clean_pass_routing.bottom_bare_traces,
                BottomBareTrace(
                    trace_id="tr_par_a",
                    net_id="VCC_5V",
                    start_pad=GridPoint(x=2, y=15),
                    end_pad=GridPoint(x=8, y=15),
                    path_points=[GridPoint(x=2, y=15), GridPoint(x=8, y=15)],
                    routing_method="tinned_copper_wire",
                    trace_width_mm=0.6,
                    wire_diameter_mm=0.6,
                ),
                BottomBareTrace(
                    trace_id="tr_par_b",
                    net_id="GND",
                    start_pad=GridPoint(x=4, y=16),
                    end_pad=GridPoint(x=6, y=16),
                    path_points=[GridPoint(x=4, y=16), GridPoint(x=6, y=16)],
                    routing_method="tinned_copper_wire",
                    trace_width_mm=0.6,
                    wire_diameter_mm=0.6,
                ),
            ]
        }
    )
    rep_par3 = evaluate_candidate(proj, pls, rt_par3)
    assert any(
        v.code == "routing_solder_bridge_risk" and v.action_level == "confirm_required"
        for v in rep_par3.violations
    )


def test_drc_blocks_routing_endpoint_mismatch_bent_lead_diagonal_and_fake_length() -> None:
    """Defense-in-depth DRC blocks in-memory tampered endpoints, diagonal bent leads, fake length, and wrong source pin."""
    proj, pls, routing = _clean_t1_placements_and_routing()
    r3_pin2 = pls[3].pin_grid_map["2"]  # (6, 8) LED_A
    d1_pin1 = pls[4].pin_grid_map["1"]  # (8, 8) LED_A

    # 1. In-memory mutated BottomBareTrace start_pad mismatch
    bad_bare = routing.bottom_bare_traces[0].model_copy()
    bad_bare.start_pad = GridPoint(x=0, y=0)
    rep_bare = evaluate_candidate(
        proj, pls, routing.model_copy(update={"bottom_bare_traces": [bad_bare, *routing.bottom_bare_traces[1:]]})
    )
    assert rep_bare.software_solderable is False
    assert any(v.code == "routing_endpoint_mismatch" and v.severity == "error" for v in rep_bare.violations)

    # 2. In-memory mutated TopInsulatedJumper waypoints mismatch
    bad_jp = TopInsulatedJumper.model_construct(
        jumper_id="jp_tamper",
        net_id="VCC_5V",
        start_hole=GridPoint(x=12, y=2),
        end_hole=GridPoint(x=14, y=2),
        waypoints=[GridPoint(x=0, y=0), GridPoint(x=1, y=0)],
        is_insulated=True,
        wire_spec="insulated_solid_24awg",
        wire_outer_diameter_mm=1.0,
        height_mm=1.0,
        length_mm=5.08,
    )
    rep_jp = evaluate_candidate(proj, pls, routing.model_copy(update={"top_insulated_jumpers": [bad_jp]}))
    assert rep_jp.software_solderable is False
    assert any(v.code == "routing_endpoint_mismatch" and v.severity == "error" for v in rep_jp.violations)

    # 3. In-memory mutated BottomInsulatedWire waypoints mismatch
    bad_ok = BottomInsulatedWire.model_construct(
        wire_id="ok_tamper",
        net_id="VCC_5V",
        start_pad=GridPoint(x=12, y=4),
        end_pad=GridPoint(x=14, y=4),
        waypoints=[GridPoint(x=0, y=0), GridPoint(x=1, y=0)],
        is_insulated=True,
        wire_spec="ok_wire_30awg",
        wire_outer_diameter_mm=0.55,
        height_mm=0.55,
        crossed_trace_ids=[],
        length_mm=5.08,
    )
    rep_ok = evaluate_candidate(proj, pls, routing.model_copy(update={"bottom_insulated_wires": [bad_ok]}))
    assert rep_ok.software_solderable is False
    assert any(v.code == "routing_endpoint_mismatch" and v.severity == "error" for v in rep_ok.violations)

    # 4. Diagonal BentLeadBridge -> bare_non_orthogonal
    diag_br = BentLeadBridge(
        bridge_id="br_diag",
        net_id="LED_A",
        source_refdes="R3",
        source_physical_pin="2",
        target_pad=d1_pin1,
        path_points=[r3_pin2, GridPoint(x=r3_pin2.x + 1, y=r3_pin2.y + 1), d1_pin1],
        lead_diameter_mm=0.6,
        bend_length_grids=2,
    )
    rep_diag = evaluate_candidate(
        proj,
        pls,
        routing.model_copy(
            update={
                "bottom_bare_traces": [t for t in routing.bottom_bare_traces if t.trace_id != "tr_led"],
                "bent_lead_bridges": [diag_br],
            }
        ),
    )
    assert rep_diag.software_solderable is False
    assert any(v.code == "bare_non_orthogonal" and v.severity == "error" for v in rep_diag.violations)

    # 5. Fake bend_length_grids=1 on an actual 8-grid path (> axial max_bent_lead_grids=6) -> mismatch + too_long
    fake_len_br = BentLeadBridge.model_construct(
        bridge_id="br_fake_len",
        net_id="LED_A",
        source_refdes="R3",
        source_physical_pin="2",
        target_pad=d1_pin1,
        target_refdes_pin="D1.1",
        path_points=[r3_pin2, GridPoint(x=6, y=11), GridPoint(x=8, y=11), d1_pin1],  # actual length 3+2+3=8 > 6
        lead_diameter_mm=0.6,
        min_bend_radius_mm=1.0,
        bend_length_grids=1,
    )
    rep_len = evaluate_candidate(
        proj,
        pls,
        routing.model_copy(
            update={
                "bottom_bare_traces": [t for t in routing.bottom_bare_traces if t.trace_id != "tr_led"],
                "bent_lead_bridges": [fake_len_br],
            }
        ),
    )
    assert rep_len.software_solderable is False
    codes_len = {v.code for v in rep_len.violations if v.severity == "error"}
    assert "bent_lead_length_mismatch" in codes_len
    assert "bent_lead_too_long" in codes_len

    # 6. Wrong source_refdes/source_physical_pin -> bent_lead_source_mismatch
    wrong_src_br = BentLeadBridge(
        bridge_id="br_wrong_src",
        net_id="LED_A",
        source_refdes="R1",
        source_physical_pin="1",
        target_pad=d1_pin1,
        path_points=[r3_pin2, d1_pin1],
        lead_diameter_mm=0.6,
        bend_length_grids=2,
    )
    rep_src = evaluate_candidate(
        proj,
        pls,
        routing.model_copy(
            update={
                "bottom_bare_traces": [t for t in routing.bottom_bare_traces if t.trace_id != "tr_led"],
                "bent_lead_bridges": [wrong_src_br],
            }
        ),
    )
    assert rep_src.software_solderable is False
    assert any(v.code == "bent_lead_source_mismatch" and v.severity == "error" for v in rep_src.violations)


def test_intermediate_solder_attachments_count_pins_junctions_and_exclude_insulated_crossovers() -> None:
    """Shared projection counts passing-trace pin/T-junction/jumper/OK endpoints, ignores empty & mid-span insulated crossings."""
    from perfpilot.drc.grid_state import project_board_state

    proj, pls, routing = _clean_t1_placements_and_routing()
    # In _clean_t1_placements_and_routing:
    # - tr_vcc passes through R1.1 at (3,2) (pin), and empty holes (0,1), (0,0), (3,0), (4,2)...
    # - tr_gnd passes through D1.2 at (9,8) (pin)
    state_base = project_board_state(proj.board, proj.netlist, proj.parts, proj.footprints, pls, routing)
    assert GridPoint(x=3, y=2) in state_base.intermediate_solder_pads_by_route.get("tr_vcc", [])
    assert GridPoint(x=9, y=8) in state_base.intermediate_solder_pads_by_route.get("tr_gnd", [])
    # Pure empty pass-through hole (0,0) is NOT an intermediate solder node
    assert GridPoint(x=0, y=0) not in state_base.intermediate_solder_pads_by_route.get("tr_vcc", [])
    assert len(state_base.solder_attachments[GridPoint(x=3, y=2)]) == 2  # Lead(R1.1) + Wire(tr_vcc)
    assert len(state_base.solder_attachments[GridPoint(x=9, y=8)]) == 2  # Lead(D1.2) + Wire(tr_gnd)

    # Add:
    # - T-junction bare trace terminating at (4,4) on tr_vcc
    # - Top jumper endpoint at (4,5) on tr_vcc
    # - Bottom OK wire endpoint at (4,3) on tr_vcc, crossing empty hole (1,0) mid-span on tr_vcc
    rt_mid = routing.model_copy(
        update={
            "bottom_bare_traces": [
                *routing.bottom_bare_traces,
                BottomBareTrace(
                    trace_id="tr_vcc_branch",
                    net_id="VCC_5V",
                    start_pad=GridPoint(x=4, y=4),
                    end_pad=GridPoint(x=5, y=4),
                    path_points=[GridPoint(x=4, y=4), GridPoint(x=5, y=4)],
                    routing_method="tinned_copper_wire",
                    trace_width_mm=0.6,
                    wire_diameter_mm=0.6,
                ),
            ],
            "top_insulated_jumpers": [
                TopInsulatedJumper(
                    jumper_id="jp_vcc_tap",
                    net_id="VCC_5V",
                    start_hole=GridPoint(x=4, y=5),
                    end_hole=GridPoint(x=12, y=5),
                    waypoints=[GridPoint(x=4, y=5), GridPoint(x=12, y=5)],
                    length_mm=20.32,
                )
            ],
            "bottom_insulated_wires": [
                BottomInsulatedWire(
                    wire_id="ok_vcc_tap",
                    net_id="VCC_5V",
                    start_pad=GridPoint(x=4, y=3),
                    end_pad=GridPoint(x=12, y=3),
                    waypoints=[GridPoint(x=4, y=3), GridPoint(x=12, y=3)],
                    length_mm=20.32,
                ),
                BottomInsulatedWire(
                    wire_id="ok_cross_only",
                    net_id="GND",
                    start_pad=GridPoint(x=1, y=1),
                    end_pad=GridPoint(x=1, y=10),
                    waypoints=[GridPoint(x=1, y=1), GridPoint(x=1, y=10)],
                    length_mm=22.86,
                ),
            ],
        }
    )
    st_mid = project_board_state(proj.board, proj.netlist, proj.parts, proj.footprints, pls, rt_mid)
    vcc_mids = set(st_mid.intermediate_solder_pads_by_route.get("tr_vcc", []))
    assert GridPoint(x=4, y=4) in vcc_mids  # T-junction bare trace
    assert GridPoint(x=4, y=5) in vcc_mids  # Top jumper endpoint
    assert GridPoint(x=4, y=3) in vcc_mids  # Bottom OK wire endpoint
    # Mid-span crossover of ok_cross_only at (1, 5) on tr_gnd must NOT create a solder junction
    assert GridPoint(x=1, y=5) not in set(st_mid.intermediate_solder_pads_by_route.get("tr_gnd", []))
    assert len(st_mid.solder_attachments[GridPoint(x=4, y=4)]) == 2
    assert len(st_mid.solder_attachments[GridPoint(x=4, y=5)]) == 2
    assert len(st_mid.solder_attachments[GridPoint(x=4, y=3)]) == 2

    # Real 4-conductor overload at R1.1 (3,2): Lead(R1.1) + passing tr_vcc + branch tr_extra + ok_extra -> 4 > 3!
    rt_overload = routing.model_copy(
        update={
            "bottom_bare_traces": [
                *routing.bottom_bare_traces,
                BottomBareTrace(
                    trace_id="tr_vcc_tap_r1",
                    net_id="VCC_5V",
                    start_pad=GridPoint(x=3, y=2),
                    end_pad=GridPoint(x=2, y=2),
                    path_points=[GridPoint(x=3, y=2), GridPoint(x=2, y=2)],
                    routing_method="tinned_copper_wire",
                    trace_width_mm=0.6,
                    wire_diameter_mm=0.6,
                ),
            ],
            "bottom_insulated_wires": [
                BottomInsulatedWire(
                    wire_id="ok_vcc_tap_r1",
                    net_id="VCC_5V",
                    start_pad=GridPoint(x=3, y=2),
                    end_pad=GridPoint(x=12, y=2),
                    waypoints=[GridPoint(x=3, y=2), GridPoint(x=12, y=2)],
                    length_mm=22.86,
                )
            ],
        }
    )
    rep_ov = evaluate_candidate(proj, pls, rt_overload)
    assert rep_ov.software_solderable is False
    assert any(
        v.code == "solder_joint_overload" and GridPoint(x=3, y=2) in v.coords
        for v in rep_ov.violations
    )


def test_bare_header_alligator_clip_single_net_and_2_empty_hole_clearance() -> None:
    """Bare pin headers enforce single-net strips and Chebyshev >= 3 (>= 2 empty holes / 7.62mm) across different nets."""
    from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
    from perfpilot.models.common import SCHEMA_VERSION
    from perfpilot.models.constraints import DesignConstraints
    from perfpilot.models.netlist import CanonicalNetlist, ComponentInstance, NetDef, NetNode

    board = get_board_preset("perf_5x7cm")

    def _make_pl(ref: str, fp_id: str, ox: int, oy: int, fps_map: dict) -> PlacementItem:
        fp = fps_map[fp_id]
        var = fp.mounting_variants[0]
        orig = GridPoint(x=ox, y=oy)
        pmap = {p.physical_pin: gk.place_local_pin_to_grid(orig, p.dx, p.dy, 0) for p in var.pins}
        return PlacementItem(
            refdes=ref,
            variant_id=var.variant_id,
            origin=orig,
            rotation=0,
            pin_grid_map=pmap,
            occupied_body_rects_mm=[gk.transform_local_rect_to_board_mm(r, orig, 0, board) for r in var.body_rects_mm],
            occupied_courtyard_mm=gk.transform_local_rect_to_board_mm(var.courtyard_mm, orig, 0, board),
            board_access_edge=gk.rotate_side(fp.access_keepout_side, 0),
        )

    # 1. Mixed-net bare_clip header_1x2 (default mode) is hard-blocked by bare_header_mixed_nets
    nl_mixed = CanonicalNetlist(
        source_type="manual",
        components=[
            ComponentInstance(refdes="J1", part_def_id="conn_header_2p", footprint_id="header_1x2", value="PWR"),
            ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", preferred_variant_id="axial_flat_3", value="1k"),
        ],
        nets=[
            NetDef(net_id="VCC", name="VCC", net_class="power", nodes=[NetNode(refdes="J1", logical_pin="1"), NetNode(refdes="R1", logical_pin="1")], verified_by_user=True),
            NetDef(net_id="GND", name="GND", net_class="ground", nodes=[NetNode(refdes="J1", logical_pin="2"), NetNode(refdes="R1", logical_pin="2")], verified_by_user=True),
        ],
    )
    parts_m, fps_m = resolve_libraries_for_netlist(nl_mixed)
    proj_mixed = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="drc-bare-mixed",
        name="DRC Bare Mixed",
        created_at="2026-12-29T00:00:00+08:00",
        updated_at="2026-12-29T00:00:00+08:00",
        board=board,
        netlist=nl_mixed,
        parts=parts_m,
        footprints=fps_m,
        constraints=DesignConstraints(),
    )
    pls_m = [_make_pl("J1", "header_1x2", 2, 2, fps_m), _make_pl("R1", "axial_0.25w", 2, 6, fps_m)]
    rt_m = RoutingSolution(
        bottom_bare_traces=[
            BottomBareTrace(trace_id="t1", net_id="VCC", start_pad=GridPoint(x=2, y=2), end_pad=GridPoint(x=2, y=6), path_points=[GridPoint(x=2, y=2), GridPoint(x=2, y=6)], routing_method="tinned_copper_wire", trace_width_mm=0.6, wire_diameter_mm=0.6),
            BottomBareTrace(trace_id="t2", net_id="GND", start_pad=GridPoint(x=3, y=2), end_pad=GridPoint(x=5, y=6), path_points=[GridPoint(x=3, y=2), GridPoint(x=5, y=2), GridPoint(x=5, y=6)], routing_method="tinned_copper_wire", trace_width_mm=0.6, wire_diameter_mm=0.6),
        ]
    )
    rep_mixed = evaluate_candidate(proj_mixed, pls_m, rt_m)
    assert rep_mixed.software_solderable is False
    assert any(v.code == "bare_header_mixed_nets" and v.action_level == "blocking_error" for v in rep_mixed.violations)

    # Same header explicitly declared as mated_plug passes bare-header DRC
    nl_mated = nl_mixed.model_copy(deep=True)
    nl_mated.components[0].header_interface_mode = "mated_plug"
    proj_mated = proj_mixed.model_copy(update={"netlist": nl_mated})
    rep_mated = evaluate_candidate(proj_mated, pls_m, rt_m)
    assert not any(v.code.startswith("bare_header_") for v in rep_mated.violations)

    # 2. Same-net contiguous bare_clip header_1x2 (both pins GND) is ALLOWED
    nl_same_strip = CanonicalNetlist(
        source_type="manual",
        components=[
            ComponentInstance(refdes="J_GND", part_def_id="conn_header_2p", footprint_id="header_1x2", value="GND_2P"),
            ComponentInstance(refdes="J_VCC", part_def_id="conn_header_1p", footprint_id="header_1x1", value="VCC_1P"),
            ComponentInstance(refdes="R1", part_def_id="res_generic", footprint_id="axial_0.25w", preferred_variant_id="axial_flat_3", value="1k"),
        ],
        nets=[
            NetDef(net_id="VCC", name="VCC", net_class="power", nodes=[NetNode(refdes="J_VCC", logical_pin="1"), NetNode(refdes="R1", logical_pin="1")], verified_by_user=True),
            NetDef(net_id="GND", name="GND", net_class="ground", nodes=[NetNode(refdes="J_GND", logical_pin="1"), NetNode(refdes="J_GND", logical_pin="2"), NetNode(refdes="R1", logical_pin="2")], verified_by_user=True),
        ],
    )
    parts_s, fps_s = resolve_libraries_for_netlist(nl_same_strip)
    proj_same = ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="drc-bare-same-strip",
        name="DRC Bare Same Strip",
        created_at="2026-12-29T00:00:00+08:00",
        updated_at="2026-12-29T00:00:00+08:00",
        board=board,
        netlist=nl_same_strip,
        parts=parts_s,
        footprints=fps_s,
        constraints=DesignConstraints(),
    )
    pls_s_ok = [
        _make_pl("J_GND", "header_1x2", 2, 2, fps_s),   # (2,2), (3,2)
        _make_pl("J_VCC", "header_1x1", 2, 5, fps_s),   # Chebyshev = 3 (2 empty holes, 7.62mm)
        _make_pl("R1", "axial_0.25w", 6, 5, fps_s),     # (6,5) and (9,5)
    ]
    rt_s_ok = RoutingSolution(
        bottom_bare_traces=[
            BottomBareTrace(trace_id="t_v", net_id="VCC", start_pad=GridPoint(x=2, y=5), end_pad=GridPoint(x=6, y=5), path_points=[GridPoint(x=2, y=5), GridPoint(x=6, y=5)], routing_method="tinned_copper_wire", trace_width_mm=0.6, wire_diameter_mm=0.6),
            BottomBareTrace(trace_id="t_g", net_id="GND", start_pad=GridPoint(x=2, y=2), end_pad=GridPoint(x=9, y=5), path_points=[GridPoint(x=2, y=2), GridPoint(x=9, y=2), GridPoint(x=9, y=5)], routing_method="tinned_copper_wire", trace_width_mm=0.6, wire_diameter_mm=0.6),
        ]
    )
    rep_s_ok = evaluate_candidate(proj_same, pls_s_ok, rt_s_ok)
    assert not any(v.code.startswith("bare_header_") for v in rep_s_ok.violations), rep_s_ok.violations

    # 3. Different-net bare_clip headers spaced by 0 empty holes (1 grid), 1 empty hole (2 grids), or diagonal (2,2) are ALL blocked
    for bad_x, bad_y in ((2, 3), (2, 4), (5, 4)):  # cheb=1, cheb=2, cheb=2 from (3,2)
        pls_bad = [
            _make_pl("J_GND", "header_1x2", 2, 2, fps_s),
            _make_pl("J_VCC", "header_1x1", bad_x, bad_y, fps_s),
            _make_pl("R1", "axial_0.25w", 8, 8, fps_s),
        ]
        rep_bad = evaluate_candidate(proj_same, pls_bad, RoutingSolution())
        assert rep_bad.software_solderable is False
        assert any(
            v.code == "bare_header_insufficient_clearance" and v.action_level == "blocking_error"
            for v in rep_bad.violations
        ), f"Expected clearance block for J_VCC at ({bad_x},{bad_y})"


def test_test_point_pad_occupied_hole_and_body_conflict_and_router_allocation() -> None:
    """Dedicated TestPointPad blocks occupied/body/wrong-net holes; clean empty trace hole and probe_existing_pad pass."""
    from perfpilot.benchmarks import build_t1_divider_led
    from perfpilot.drc.grid_state import project_board_state
    from perfpilot.models.layout import TestPointPad
    from perfpilot.solver import solve_project

    proj, pls, routing = _clean_t1_placements_and_routing()
    # On clean T1: R1.2 is at (5,5) on V_DIV (occupied by R1 lead); trace tr_vcc passes empty hole (5,2) on VCC_5V.
    r1_pl = next(p for p in pls if p.refdes == "R1")
    r1_p2 = r1_pl.pin_grid_map["2"]

    # 1. Dedicated test pin on R1.2's already-occupied hole must be blocked by test_point_hole_conflict + hole_overload
    rt_occ = routing.model_copy(
        update={
            "test_point_pads": [
                TestPointPad(net_id="V_DIV", label="TP_OCC", pad=r1_p2, realization_mode="dedicated_pin")
            ]
        }
    )
    rep_occ = evaluate_candidate(proj, pls, rt_occ)
    assert rep_occ.software_solderable is False
    occ_codes = {v.code for v in rep_occ.violations if v.severity == "error"}
    assert "test_point_hole_conflict" in occ_codes
    assert "hole_overload" in occ_codes

    # 2. Same hole explicitly marked as probe_existing_pad (surface probe on existing pad, no new pin) passes cleanly
    rt_probe = routing.model_copy(
        update={
            "test_point_pads": [
                TestPointPad(net_id="V_DIV", label="TP_PROBE", pad=r1_p2, realization_mode="probe_existing_pad")
            ]
        }
    )
    rep_probe = evaluate_candidate(proj, pls, rt_probe)
    assert not any(v.code.startswith("test_point_") or v.code == "hole_overload" for v in rep_probe.violations)

    # 3. Dedicated test pin on an unoccupied pass-through trace hole passes and is tracked in hole_occupants & mid-solder
    tr_vcc = next(tr for tr in routing.bottom_bare_traces if tr.net_id == "VCC_5V")
    exp_vcc = gk.expand_ortho_grid_path(tr_vcc.path_points)
    base_state = project_board_state(proj.board, proj.netlist, proj.parts, proj.footprints, pls, routing)
    free_vcc_pt = next(
        pt
        for pt in exp_vcc[1:-1]
        if pt not in base_state.hole_occupants
        and not any(
            gk.rects_overlap(
                RectMM(
                    x_min=gk.grid_to_mm(pt, proj.board).x_mm - 0.65,
                    y_min=gk.grid_to_mm(pt, proj.board).y_mm - 0.65,
                    x_max=gk.grid_to_mm(pt, proj.board).x_mm + 0.65,
                    y_max=gk.grid_to_mm(pt, proj.board).y_mm + 0.65,
                ),
                body_r,
            )
            for pl in pls
            for body_r in pl.occupied_body_rects_mm
        )
    )
    rt_free = routing.model_copy(
        update={
            "test_point_pads": [
                TestPointPad(net_id="VCC_5V", label="TP_VCC", pad=free_vcc_pt, realization_mode="dedicated_pin")
            ]
        }
    )
    rep_free = evaluate_candidate(proj, pls, rt_free)
    assert not any(v.code.startswith("test_point_") or v.code == "hole_overload" for v in rep_free.violations)
    st_free = project_board_state(proj.board, proj.netlist, proj.parts, proj.footprints, pls, rt_free)
    assert len(st_free.hole_occupants.get(free_vcc_pt, [])) == 1
    assert free_vcc_pt in st_free.intermediate_solder_pads_by_route.get(tr_vcc.trace_id, [])

    # 4. Wrong-net TestPointPad is blocked by test_point_net_mismatch
    rt_wrong = routing.model_copy(
        update={
            "test_point_pads": [
                TestPointPad(net_id="GND", label="TP_BAD", pad=free_vcc_pt, realization_mode="dedicated_pin")
            ]
        }
    )
    rep_wrong = evaluate_candidate(proj, pls, rt_wrong)
    assert any(v.code == "test_point_net_mismatch" for v in rep_wrong.violations)

    # 5. End-to-end T1 solve realizes TP_DIV cleanly without occupied-hole conflict
    t1_solved = solve_project(build_t1_divider_led())
    assert t1_solved.evaluation.software_solderable is True
    assert len(t1_solved.routing.test_point_pads) == 1
    assert not any(v.code.startswith("test_point_") or v.code == "hole_overload" for v in t1_solved.evaluation.violations)


def test_score_metrics_backward_compat_and_craft_metric_sensitivity() -> None:
    """Legacy ScoreMetrics JSON without the 4 new fields loads with 0 defaults; craft metrics strictly affect overall_score."""
    from perfpilot.drc import (
        compute_bare_trace_bend_stats,
        compute_craft_tiebreak_score,
        compute_placement_bbox_grids,
        count_multi_bend_top_jumpers,
    )

    legacy_dict = {
        "top_jumper_count": 1,
        "bottom_ok_wire_count": 0,
        "total_wire_length_grids": 12.0,
        "total_bends": 3,
        "bent_lead_saved_count": 0,
        "max_decoupling_dist_grids": 1.0,
        "sensitive_net_length_grids": 0.0,
        "edge_connector_ratio": 1.0,
        "routing_solder_bridge_risk_pairs": 0,
        "package_adjacent_high_risk_pairs": 0,
        "max_solder_joint_attachments": 2,
        "board_area_utilization": 0.25,
        "active_connection_count": 5,
        "component_packing_efficiency": 0.5,
    }
    loaded = ScoreMetrics.model_validate(legacy_dict)
    assert loaded.multi_bend_top_jumper_count == 0
    assert loaded.bare_trace_bend_count == 0
    assert loaded.bare_trace_micro_bend_count == 0
    assert loaded.placement_bbox_area_grids == 0
    assert compute_craft_tiebreak_score(loaded, 88.5, small_board=False) == 88.5

    proj, pls, routing = _clean_t1_placements_and_routing()
    bw, bh = compute_placement_bbox_grids(pls)
    base_rep = evaluate_candidate(proj, pls, routing)
    assert base_rep.software_solderable is True
    assert base_rep.overall_score is not None
    assert base_rep.metrics.placement_bbox_area_grids == bw * bh > 0
    assert base_rep.metrics.multi_bend_top_jumper_count == 0

    # 1. Adding a 1-grid stair micro-bend to a bottom bare trace strictly increases bare_trace_micro_bend_count and lowers overall_score
    tr_gnd_straight = BottomBareTrace(
        trace_id="tr_gnd",
        net_id="GND",
        start_pad=GridPoint(x=0, y=3),
        end_pad=GridPoint(x=9, y=5),
        path_points=[
            GridPoint(x=0, y=3),
            GridPoint(x=2, y=3),
            GridPoint(x=2, y=5),
            GridPoint(x=1, y=5),
            GridPoint(x=1, y=12),
            GridPoint(x=9, y=12),
            GridPoint(x=9, y=8),
            GridPoint(x=9, y=5),
        ],
        routing_method="tinned_copper_wire",
        trace_width_mm=0.6,
        wire_diameter_mm=0.6,
    )
    tr_gnd_micro = BottomBareTrace(
        trace_id="tr_gnd",
        net_id="GND",
        start_pad=GridPoint(x=0, y=3),
        end_pad=GridPoint(x=9, y=5),
        path_points=[
            GridPoint(x=0, y=3),
            GridPoint(x=2, y=3),
            GridPoint(x=2, y=5),
            GridPoint(x=1, y=5),
            GridPoint(x=1, y=11),
            GridPoint(x=4, y=11),
            GridPoint(x=4, y=12),
            GridPoint(x=9, y=12),
            GridPoint(x=9, y=8),
            GridPoint(x=9, y=5),
        ],
        routing_method="tinned_copper_wire",
        trace_width_mm=0.6,
        wire_diameter_mm=0.6,
    )
    rt_straight = routing.model_copy(
        update={
            "bottom_bare_traces": [
                tr_gnd_straight if tr.trace_id == "tr_gnd" else tr
                for tr in routing.bottom_bare_traces
            ]
        }
    )
    rt_micro = routing.model_copy(
        update={
            "bottom_bare_traces": [
                tr_gnd_micro if tr.trace_id == "tr_gnd" else tr
                for tr in routing.bottom_bare_traces
            ]
        }
    )
    rep_straight = evaluate_candidate(proj, pls, rt_straight)
    rep_micro = evaluate_candidate(proj, pls, rt_micro)
    assert rep_straight.software_solderable is True and rep_micro.software_solderable is True
    assert rep_straight.overall_score is not None and rep_micro.overall_score is not None
    assert compute_bare_trace_bend_stats(rt_micro)[0] == rep_micro.metrics.bare_trace_micro_bend_count
    assert rep_micro.metrics.bare_trace_micro_bend_count > rep_straight.metrics.bare_trace_micro_bend_count
    assert rep_micro.overall_score < rep_straight.overall_score

    # 2. Replacing a straight top jumper with a 2-bend top jumper strictly increases multi_bend_top_jumper_count and lowers overall_score
    jp_straight = TopInsulatedJumper(
        jumper_id="jp_gnd_test",
        net_id="GND",
        start_hole=GridPoint(x=2, y=10),
        end_hole=GridPoint(x=7, y=10),
        waypoints=[GridPoint(x=2, y=10), GridPoint(x=7, y=10)],
        length_mm=5 * 2.54,
    )
    jp_multi = TopInsulatedJumper(
        jumper_id="jp_gnd_test",
        net_id="GND",
        start_hole=GridPoint(x=2, y=10),
        end_hole=GridPoint(x=7, y=10),
        waypoints=[
            GridPoint(x=2, y=10),
            GridPoint(x=2, y=12),
            GridPoint(x=7, y=12),
            GridPoint(x=7, y=10),
        ],
        length_mm=9 * 2.54,
    )
    rt_jp_straight = routing.model_copy(update={"top_insulated_jumpers": [jp_straight]})
    rt_jp_multi = routing.model_copy(update={"top_insulated_jumpers": [jp_multi]})
    rep_jp_straight = evaluate_candidate(proj, pls, rt_jp_straight)
    rep_jp_multi = evaluate_candidate(proj, pls, rt_jp_multi)
    assert rep_jp_straight.software_solderable is True and rep_jp_multi.software_solderable is True
    assert rep_jp_straight.overall_score is not None and rep_jp_multi.overall_score is not None
    assert count_multi_bend_top_jumpers(rt_jp_straight) == 0
    assert count_multi_bend_top_jumpers(rt_jp_multi) == 1
    assert rep_jp_straight.metrics.multi_bend_top_jumper_count == 0
    assert rep_jp_multi.metrics.multi_bend_top_jumper_count == 1
    assert rep_jp_multi.overall_score < rep_jp_straight.overall_score


def test_scoring_config_linkage_and_unclamped_monotonicity() -> None:
    """ScoringConfig changes drive DRC sub-scores; unclamped overall score remains strictly monotonic below the 0-floor."""
    from perfpilot.drc import (
        compute_sub_scores,
        compute_unclamped_overall_score,
    )
    from perfpilot.models.layout import ScoringConfig, StrategyWeights

    # 1. High-risk candidate hitting solderability == 0.0 floor
    cfg = ScoringConfig()
    m_base = ScoreMetrics(
        bottom_ok_wire_count=20,
        top_jumper_count=10,
        total_wire_length_grids=120.0,
        total_bends=30,
        routing_solder_bridge_risk_pairs=8,
        max_solder_joint_attachments=4,
        active_connection_count=20,
    )
    m_more_ok = m_base.model_copy(update={"bottom_ok_wire_count": 21})
    m_more_br = m_base.model_copy(update={"routing_solder_bridge_risk_pairs": 9})

    sub_base = compute_sub_scores(m_base, cfg)
    sub_more_ok = compute_sub_scores(m_more_ok, cfg)
    sub_more_br = compute_sub_scores(m_more_br, cfg)
    assert sub_base.solderability == 0.0
    assert sub_more_ok.solderability == 0.0
    assert sub_more_br.solderability == 0.0

    unclamped_base = compute_unclamped_overall_score(m_base, "easy_solder", cfg)
    unclamped_more_ok = compute_unclamped_overall_score(m_more_ok, "easy_solder", cfg)
    unclamped_more_br = compute_unclamped_overall_score(m_more_br, "easy_solder", cfg)
    assert unclamped_more_ok < unclamped_base
    assert unclamped_more_br < unclamped_base

    # 2. Modifying critical_solder_attachments and strategy_weights changes evaluate_candidate and unclamped score identically
    proj, pls, routing = _clean_t1_placements_and_routing()
    # Add a valid GND bare trace sharing pad (9, 8) (D1.2 already has Lead + tr_gnd = 2 attachments -> 3 attachments total)
    rt_3att = routing.model_copy(
        update={
            "bottom_bare_traces": [
                *routing.bottom_bare_traces,
                BottomBareTrace(
                    trace_id="tr_gnd_branch",
                    net_id="GND",
                    start_pad=GridPoint(x=9, y=8),
                    end_pad=GridPoint(x=11, y=8),
                    path_points=[GridPoint(x=9, y=8), GridPoint(x=11, y=8)],
                    routing_method="tinned_copper_wire",
                    trace_width_mm=0.6,
                    wire_diameter_mm=0.6,
                ),
            ]
        }
    )
    rep_default = evaluate_candidate(proj, pls, rt_3att, strategy_profile="easy_solder")
    assert rep_default.software_solderable is True
    assert rep_default.metrics.max_solder_joint_attachments >= 3
    assert rep_default.overall_score is not None

    strict_cfg = ScoringConfig(
        critical_solder_attachments=2,
        strategy_weights={
            **proj.scoring_config.strategy_weights,
            "easy_solder": StrategyWeights(
                solderability=0.70,
                signal_layout_score=0.10,
                neatness=0.10,
                compactness=0.10,
            ),
        },
    )
    proj_strict = proj.model_copy(update={"scoring_config": strict_cfg})
    rep_strict = evaluate_candidate(proj_strict, pls, rt_3att, strategy_profile="easy_solder")
    assert rep_strict.software_solderable is True
    assert rep_strict.overall_score is not None

    unclamped_def = compute_unclamped_overall_score(rep_default.metrics, "easy_solder", proj.scoring_config)
    unclamped_str = compute_unclamped_overall_score(rep_strict.metrics, "easy_solder", strict_cfg)
    delta_drc = rep_strict.overall_score - rep_default.overall_score
    delta_unclamped = unclamped_str - unclamped_def
    assert delta_drc != 0.0
    assert (delta_drc > 0) == (delta_unclamped > 0)
    assert abs(delta_drc - delta_unclamped) <= 0.05


def test_electrical_drc_structural_errors_and_floating_power_net() -> None:
    """Electrical DRC blocks structural netlist errors and flags unconfirmed single-pin power/ground nets."""
    from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
    from perfpilot.models.constraints import DesignConstraints, TestPointReq
    from perfpilot.models.netlist import (
        CanonicalNetlist,
        ComponentInstance,
        NetDef,
        NetNode,
        UncertainItem,
        VerificationChecklist,
    )
    from perfpilot.models.project import ProjectDocument
    from perfpilot.solver.router import route_board

    # 1. Structural error (missing power pins on active LM358 subunit) -> netlist_structural_error blocking_error
    nl_struct = CanonicalNetlist(
        source_type="manual",
        components=[
            ComponentInstance(
                refdes="U1",
                part_def_id="ic_lm358",
                footprint_id="dip_8_socket",
                value="LM358",
                nc_pins=["5", "6", "7"],
                polarity_verified=True,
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
                net_id="SIG_A",
                name="SIG_A",
                net_class="signal",
                nodes=[
                    NetNode(refdes="U1", logical_pin="3"),
                    NetNode(refdes="R1", logical_pin="1"),
                ],
            ),
            NetDef(
                net_id="SIG_B",
                name="SIG_B",
                net_class="signal",
                nodes=[
                    NetNode(refdes="U1", logical_pin="1"),
                    NetNode(refdes="U1", logical_pin="2"),
                    NetNode(refdes="R1", logical_pin="2"),
                ],
            ),
        ],
        uncertain_items=[
            UncertainItem(
                item_id="unc_missing_power_unit_U1",
                target_ref="U1",
                message="missing power pins 4/8",
                resolved=True,
                blocking_kind="structural_error",
            )
        ],
        verification_checklist=VerificationChecklist(
            power_nets_checked=True,
            ic_pins_checked=True,
            polarity_checked=True,
            all_uncertains_resolved=True,
        ),
    )
    parts_s, fps_s = resolve_libraries_for_netlist(nl_struct)
    board = get_board_preset("perf_5x7cm")
    proj_struct = ProjectDocument(
        project_id="test-drc-struct-err",
        name="DRC Structural Error",
        created_at="2027-01-02T00:00:00+00:00",
        updated_at="2027-01-02T00:00:00+00:00",
        board=board,
        netlist=nl_struct,
        parts=parts_s,
        footprints=fps_s,
    )
    pls_s = [
        _place(proj_struct, "U1", GridPoint(x=4, y=4)),
        _place(proj_struct, "R1", GridPoint(x=10, y=4)),
    ]
    rt_s = route_board(proj_struct, pls_s, strategy_profile="easy_solder")
    rep_s = evaluate_candidate(proj_struct, pls_s, rt_s)
    assert rep_s.software_solderable is False
    assert rep_s.solderability_status == "blocked_invalid"
    assert any(
        v.code == "netlist_structural_error"
        and v.severity == "error"
        and v.action_level == "blocking_error"
        for v in rep_s.violations
    )

    # Even if uncertain_items are stripped, live topology still triggers netlist_structural_error
    proj_stripped = proj_struct.model_copy(
        update={"netlist": nl_struct.model_copy(update={"uncertain_items": []})}
    )
    rep_stripped = evaluate_candidate(proj_stripped, pls_s, rt_s)
    assert rep_stripped.software_solderable is False
    assert any(v.code == "netlist_structural_error" for v in rep_stripped.violations)

    # 2. Single-pin floating power/ground nets -> single_pin_floating_power_net warning/confirm_required
    nl_float = nl_struct.model_copy(
        update={
            "uncertain_items": [],
            "nets": [
                *nl_struct.nets,
                NetDef(
                    net_id="VCC",
                    name="VCC",
                    net_class="power",
                    nodes=[NetNode(refdes="U1", logical_pin="8")],
                    net_status="single_pin_floating",
                    verified_by_user=True,
                    external_supply_confirmed=False,
                ),
                NetDef(
                    net_id="GND",
                    name="GND",
                    net_class="ground",
                    nodes=[NetNode(refdes="U1", logical_pin="4")],
                    net_status="single_pin_floating",
                    verified_by_user=True,
                    external_supply_confirmed=False,
                ),
            ],
        }
    )
    proj_float = proj_struct.model_copy(update={"netlist": nl_float})
    rt_f = route_board(proj_float, pls_s, strategy_profile="easy_solder")
    rep_f = evaluate_candidate(proj_float, pls_s, rt_f)
    assert rep_f.drc_passed is True
    assert rep_f.solderability_status == "pass_with_risk_confirmation"
    fp_viols = [v for v in rep_f.violations if v.code == "single_pin_floating_power_net"]
    assert len(fp_viols) == 2
    assert all(v.severity == "warning" and v.action_level == "confirm_required" for v in fp_viols)

    # Once external_supply_confirmed=True, downgrades back to info/advisory single_pin_floating_net
    nl_confirmed = nl_float.model_copy(
        update={
            "nets": [
                n.model_copy(update={"external_supply_confirmed": True})
                if n.net_status == "single_pin_floating"
                else n
                for n in nl_float.nets
            ]
        }
    )
    proj_confirmed = proj_float.model_copy(update={"netlist": nl_confirmed})
    rep_c = evaluate_candidate(proj_confirmed, pls_s, rt_f)
    assert not any(v.code == "single_pin_floating_power_net" for v in rep_c.violations)
    assert sum(1 for v in rep_c.violations if v.code == "single_pin_floating_net") == 2

    # TestPointReq on VCC exempts VCC from single_pin_floating_power_net
    proj_tp = proj_float.model_copy(
        update={
            "constraints": DesignConstraints(
                test_points=[TestPointReq(net_id="VCC", label="TP_VCC")]
            )
        }
    )
    rep_tp = evaluate_candidate(proj_tp, pls_s, rt_f)
    remaining_fp = [
        v.involved_nets for v in rep_tp.violations if v.code == "single_pin_floating_power_net"
    ]
    assert remaining_fp == [["GND"]]



