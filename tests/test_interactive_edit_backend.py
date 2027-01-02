"""Unit & HTTP integration tests for Stage 10B-1 interactive edit backend, invalidation, ratsnest, and Undo/Redo."""

from __future__ import annotations

import json
import shutil
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from perfpilot import geometry_kernel as gk
from perfpilot.library.boards import get_board_preset
from perfpilot.library.parts import resolve_libraries_for_netlist
from perfpilot.models.board import SolderJoint, WireTerminal
from perfpilot.models.common import GridPoint
from perfpilot.models.constraints import DesignConstraints, TestPointReq as TPReq
from perfpilot.models.layout import (
    BentLeadBridge,
    BottomBareTrace,
    BottomInsulatedWire,
    DrcAndScoreReport,
    LayoutCandidate,
    PhysicalSegment,
    PlacementItem,
    RoutingSolution,
    SubScores,
    TestPointPad as TPPad,
    TopInsulatedJumper,
)
from perfpilot.models.netlist import (
    CanonicalNetlist,
    ComponentInstance,
    NetDef,
    NetNode,
    VerificationChecklist,
)
from perfpilot.models.project import ProjectDocument, compute_candidate_content_hash
from perfpilot.solver.interactive_edit import apply_component_edit
from perfpilot.solver.route_invalidation import (
    compute_ratsnest_edges,
    invalidate_routing_after_placement_edit,
)
from perfpilot.web.server import create_workbench_server
from perfpilot.web.service import WorkbenchService

_REPO_ROOT = Path(__file__).resolve().parent.parent
_FROZEN_NE555 = _REPO_ROOT / "projects" / "ne555_pwm_auto.perfproj.json"


@contextmanager
def _running_server(workspace_root: Path) -> Iterator[tuple[str, WorkbenchService]]:
    server, service = create_workbench_server(
        host="127.0.0.1",
        port=0,
        workspace_root=workspace_root,
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", service
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3.0)


def _request_json(
    base_url: str,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    url = f"{base_url}{path}"
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15.0) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        return exc.code, json.loads(raw)


def _request_raw(base_url: str, path: str) -> tuple[int, bytes]:
    req = urllib.request.Request(f"{base_url}{path}", method="GET")
    try:
        with urllib.request.urlopen(req, timeout=15.0) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _make_pl(
    doc: ProjectDocument,
    refdes: str,
    origin: GridPoint,
    rotation: int = 0,
    variant_id: str = "axial_flat_3",
    pin_swap_map: dict[str, str] | None = None,
) -> PlacementItem:
    comp = next(c for c in doc.netlist.components if c.refdes == refdes)
    part_def = doc.parts[comp.part_def_id]
    fp_def = doc.footprints[comp.footprint_id]
    var = next(v for v in fp_def.mounting_variants if v.variant_id == variant_id)
    pins, bodies, court = gk.compute_placement_geometry(
        var,
        origin,
        rotation,  # type: ignore[arg-type]
        doc.board,
        logical_pins=[p.logical_pin for p in part_def.pins],
        pin_swap_map=pin_swap_map or {},
    )
    return PlacementItem(
        refdes=refdes,
        variant_id=variant_id,
        origin=origin,
        rotation=rotation,  # type: ignore[arg-type]
        pin_swap_map=dict(pin_swap_map or {}),
        pin_grid_map=pins,
        occupied_body_rects_mm=bodies,
        occupied_courtyard_mm=court,
        is_locked=False,
    )


def _build_synthetic_invalidation_project() -> tuple[ProjectDocument, list[PlacementItem], RoutingSolution]:
    """Create a 5-resistor synthetic project exercising all 4 route types + TestPointPad + stale caches."""
    comps = [
        ComponentInstance(
            refdes=f"R{i}",
            value="10k",
            part_def_id="res_generic",
            footprint_id="axial_0.25w",
            polarity_verified=True,
        )
        for i in range(1, 6)
    ]
    nets = [
        NetDef(
            net_id="N1",
            name="N1",
            net_class="signal",
            verified_by_user=True,
            nodes=[
                NetNode(refdes="R1", logical_pin="1"),
                NetNode(refdes="R2", logical_pin="1"),
            ],
        ),
        NetDef(
            net_id="N1B",
            name="N1B",
            net_class="signal",
            verified_by_user=True,
            nodes=[
                NetNode(refdes="R1", logical_pin="2"),
                NetNode(refdes="R2", logical_pin="2"),
            ],
        ),
        NetDef(
            net_id="N2",
            name="N2",
            net_class="signal",
            verified_by_user=True,
            nodes=[
                NetNode(refdes="R3", logical_pin="1"),
                NetNode(refdes="R4", logical_pin="1"),
            ],
        ),
        NetDef(
            net_id="N3",
            name="N3",
            net_class="signal",
            verified_by_user=True,
            nodes=[
                NetNode(refdes="R3", logical_pin="2"),
                NetNode(refdes="R4", logical_pin="2"),
            ],
        ),
        NetDef(
            net_id="GND",
            name="GND",
            net_class="ground",
            verified_by_user=True,
            nodes=[
                NetNode(refdes="R5", logical_pin="1"),
                NetNode(refdes="R5", logical_pin="2"),
            ],
        ),
    ]
    netlist = CanonicalNetlist(
        source_type="manual",
        components=comps,
        nets=nets,
        verification_checklist=VerificationChecklist(
            power_nets_checked=True,
            ic_pins_checked=True,
            polarity_checked=True,
            all_uncertains_resolved=True,
        ),
    )
    parts, footprints = resolve_libraries_for_netlist(netlist)
    doc = ProjectDocument(
        project_id="invalidation_test",
        name="Invalidation Test",
        created_at="2027-01-02T00:00:00+00:00",
        updated_at="2027-01-02T00:00:00+00:00",
        board=get_board_preset("perf_5x7cm"),
        netlist=netlist,
        parts=parts,
        footprints=footprints,
        constraints=DesignConstraints(
            test_points=[
                TPReq(net_id="N2", label="TP_N2"),
                TPReq(net_id="GND", label="TP_GND"),
            ]
        ),
    )
    # R1 at (2, 2) -> pins (2,2), (5,2)
    # R2 at (2, 4) -> pins (2,4), (5,4)
    # R3 at (2, 10) -> pins (2,10), (5,10)
    # R4 at (2, 13) -> pins (2,13), (5,13)
    # R5 at (10, 12) -> pins (10,12), (13,12)
    placements = [
        _make_pl(doc, "R1", GridPoint(x=2, y=2)),
        _make_pl(doc, "R2", GridPoint(x=2, y=4)),
        _make_pl(doc, "R3", GridPoint(x=2, y=10)),
        _make_pl(doc, "R4", GridPoint(x=2, y=13)),
        _make_pl(doc, "R5", GridPoint(x=10, y=12)),
    ]

    # When R1 moves from (2,2) to (2,7) -> new pins at (2,7) & (5,7), body spans x=2..5, y=7:
    # - BentLeadBridge br_r1 on N1: R1.1 (2,2) -> (2,4) MUST be invalidated (moved source)
    # - BottomInsulatedWire ok_n1b on N1B: (5,2) -> (5,4) MUST be invalidated (pin_moved_nets)
    # - BottomBareTrace tr_n2_collide on N2: (2,10) -> (2,7) -> (2,13) crosses (2,7) (R1's NEW pin!) -> MUST be invalidated via cross-net collision!
    # - TopInsulatedJumper jp_n3_collide on N3: (4,6) -> (4,8) crosses R1's NEW body at y=7 -> MUST be invalidated via high-wall collision!
    # - BottomBareTrace tr_gnd_safe on GND: (10,12) -> (13,12) unrelated & clear -> MUST be preserved!
    # - BottomInsulatedWire ok_n3_safe on N3: (5,10) -> (5,13) clear endpoints -> MUST be preserved!
    # - TestPointPad TP_N2 at (3,7) dedicated_pin: collided by R1's new body at y=7 -> MUST be evicted!
    # - TestPointPad TP_GND at (11,12) dedicated_pin on tr_gnd_safe: clear -> MUST be preserved!
    # - Stale fake PhysicalSegment & SolderJoint entries -> MUST be purged completely!
    stale_seg = PhysicalSegment(
        segment_id="seg_stale_ghost",
        source_routing_id="ghost_trace_999",
        net_id="N1",
        layer="bottom_bare",
        start_terminal=WireTerminal(
            routing_id="ghost_trace_999",
            net_id="N1",
            termination_mode="bottom_pad_surface",
            coord=GridPoint(x=0, y=0),
            wire_diameter_mm=0.6,
        ),
        end_terminal=WireTerminal(
            routing_id="ghost_trace_999",
            net_id="N1",
            termination_mode="bottom_pad_surface",
            coord=GridPoint(x=1, y=0),
            wire_diameter_mm=0.6,
        ),
        waypoints=[GridPoint(x=0, y=0), GridPoint(x=1, y=0)],
        width_or_diameter_mm=0.6,
        height_mm=0.6,
        is_insulated=False,
    )
    stale_sj = SolderJoint(
        coord=GridPoint(x=0, y=0),
        attached_terminals=[
            WireTerminal(
                routing_id="ghost_trace_999",
                net_id="N1",
                termination_mode="bottom_pad_surface",
                coord=GridPoint(x=0, y=0),
                wire_diameter_mm=0.6,
            )
        ],
        estimated_fillet_radius_mm=1.0,
    )

    routing = RoutingSolution(
        bottom_bare_traces=[
            BottomBareTrace(
                trace_id="tr_n2_collide",
                net_id="N2",
                start_pad=GridPoint(x=2, y=10),
                end_pad=GridPoint(x=2, y=13),
                path_points=[
                    GridPoint(x=2, y=10),
                    GridPoint(x=2, y=7),
                    GridPoint(x=3, y=7),
                    GridPoint(x=3, y=13),
                    GridPoint(x=2, y=13),
                ],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.6,
                wire_diameter_mm=0.6,
            ),
            BottomBareTrace(
                trace_id="tr_gnd_safe",
                net_id="GND",
                start_pad=GridPoint(x=10, y=12),
                end_pad=GridPoint(x=13, y=12),
                path_points=[
                    GridPoint(x=10, y=12),
                    GridPoint(x=10, y=14),
                    GridPoint(x=13, y=14),
                    GridPoint(x=13, y=12),
                ],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.6,
                wire_diameter_mm=0.6,
            ),
        ],
        bent_lead_bridges=[
            BentLeadBridge(
                bridge_id="br_r1_n1",
                net_id="N1",
                source_refdes="R1",
                source_physical_pin="1",
                target_pad=GridPoint(x=2, y=4),
                path_points=[GridPoint(x=2, y=2), GridPoint(x=2, y=4)],
                lead_diameter_mm=0.6,
                bend_length_grids=2,
            )
        ],
        top_insulated_jumpers=[
            TopInsulatedJumper(
                jumper_id="jp_n3_collide",
                net_id="N3",
                start_hole=GridPoint(x=4, y=6),
                end_hole=GridPoint(x=4, y=8),
                waypoints=[GridPoint(x=4, y=6), GridPoint(x=4, y=8)],
                length_mm=5.08,
            )
        ],
        bottom_insulated_wires=[
            BottomInsulatedWire(
                wire_id="ok_n1b",
                net_id="N1B",
                start_pad=GridPoint(x=5, y=2),
                end_pad=GridPoint(x=5, y=4),
                waypoints=[GridPoint(x=5, y=2), GridPoint(x=5, y=4)],
                length_mm=5.08,
            ),
            BottomInsulatedWire(
                wire_id="ok_n3_safe",
                net_id="N3",
                start_pad=GridPoint(x=5, y=10),
                end_pad=GridPoint(x=5, y=13),
                waypoints=[GridPoint(x=5, y=10), GridPoint(x=5, y=13)],
                length_mm=7.62,
            ),
        ],
        test_point_pads=[
            TPPad(
                net_id="N2",
                label="TP_N2",
                pad=GridPoint(x=3, y=7),
                realization_mode="dedicated_pin",
            ),
            TPPad(
                net_id="GND",
                label="TP_GND",
                pad=GridPoint(x=11, y=14),
                realization_mode="dedicated_pin",
            ),
        ],
        physical_segments=[stale_seg],
        solder_joints=[stale_sj],
    )
    return doc, placements, routing


def test_invalidation_all_route_types_cross_net_collision_and_no_stale_segments() -> None:
    """Moving a component invalidates broken/colliding routes & TPs across all 4 classes, preserves unaffected nets, and purges stale caches."""
    doc, old_placements, routing = _build_synthetic_invalidation_project()

    # 1. Pure pose no-op must not rip up any routes
    noop_res = invalidate_routing_after_placement_edit(doc, old_placements, old_placements, routing)
    assert noop_res.had_geometry_change is False
    assert noop_res.removed_route_ids == []
    assert len(noop_res.preserved_routing.bottom_bare_traces) == 2
    assert len(noop_res.preserved_routing.bent_lead_bridges) == 1
    assert len(noop_res.preserved_routing.top_insulated_jumpers) == 1
    assert len(noop_res.preserved_routing.bottom_insulated_wires) == 2
    assert not any(
        s.source_routing_id == "ghost_trace_999"
        for s in noop_res.preserved_routing.physical_segments
    )

    # 2. Move R1 from (2,2) to (2,7)
    new_r1 = _make_pl(doc, "R1", GridPoint(x=2, y=7))
    new_placements = [new_r1 if pl.refdes == "R1" else pl for pl in old_placements]

    res = invalidate_routing_after_placement_edit(doc, old_placements, new_placements, routing)
    assert res.had_geometry_change is True
    assert set(res.removed_route_ids) == {
        "br_r1_n1",
        "ok_n1b",
        "tr_n2_collide",
        "jp_n3_collide",
    }
    assert res.affected_nets == {"N1", "N1B", "N2", "N3"}

    # Preserved unaffected routes & valid test point
    pr = res.preserved_routing
    assert [t.trace_id for t in pr.bottom_bare_traces] == ["tr_gnd_safe"]
    assert pr.bent_lead_bridges == []
    assert pr.top_insulated_jumpers == []
    assert [w.wire_id for w in pr.bottom_insulated_wires] == ["ok_n3_safe"]
    assert [tp.label for tp in pr.test_point_pads] == ["TP_GND"]
    assert res.invalid_test_points == ["TP_N2"]

    # Zero stale physical_segments or solder_joints remain
    assert not any(s.source_routing_id == "ghost_trace_999" for s in pr.physical_segments)
    assert all(
        s.source_routing_id in {"tr_gnd_safe", "ok_n3_safe"} for s in pr.physical_segments
    )
    assert not any(
        isinstance(t, WireTerminal) and t.routing_id == "ghost_trace_999"
        for sj in pr.solder_joints
        for t in sj.attached_terminals
    )

    # Unrouted nets & Prim MST ratsnest generated for N1, N1B, N2 (N3 is still connected by ok_n3_safe; GND by tr_gnd_safe)
    unrouted_ids = {u.net_id for u in pr.unrouted_nets}
    assert unrouted_ids == {"N1", "N1B", "N2"}
    assert all(u.reason == "interactive_edit_invalidated" for u in pr.unrouted_nets)

    ratsnest_nets = {e["net_id"] for e in res.ratsnest_edges}
    assert ratsnest_nets == {"N1", "N1B", "N2"}
    for edge in res.ratsnest_edges:
        assert {"net_id", "from_grid", "to_grid", "from_front_mm", "to_front_mm", "from_back_mm", "to_back_mm"} <= set(
            edge.keys()
        )
        # Verify front/back mm match geometry_kernel (same as svg_renderer.py)
        pt_from = GridPoint(x=edge["from_grid"]["x"], y=edge["from_grid"]["y"])
        f_mm = gk.grid_to_mm(pt_from, doc.board)
        b_mm = gk.front_to_back_mm(f_mm, doc.board)
        assert edge["from_front_mm"]["x_mm"] == round(f_mm.x_mm, 3)
        assert edge["from_back_mm"]["x_mm"] == round(b_mm.x_mm, 3)

    # Also verify pure helper compute_ratsnest_edges matches
    dummy_cand = LayoutCandidate(
        candidate_id="cand_test",
        candidate_content_hash="0" * 64,
        solve_status="partial",
        placements=new_placements,
        routing=pr,
        evaluation=DrcAndScoreReport(
            drc_passed=False,
            software_solderable=False,
            solderability_status="blocked_invalid",
            rank_tier="invalid",
            sub_scores=SubScores(
                solderability=0.0, signal_layout_score=0.0, neatness=0.0, compactness=0.0
            ),
        ),
    )
    assert compute_ratsnest_edges(doc, dummy_cand) == res.ratsnest_edges

    # Also verify BentLeadBridge intermediate-hole blocking invalidates an unrelated bridge
    br_unrelated = BentLeadBridge(
        bridge_id="br_r3_n2",
        net_id="N2",
        source_refdes="R3",
        source_physical_pin="1",
        target_pad=GridPoint(x=2, y=8),
        path_points=[GridPoint(x=2, y=10), GridPoint(x=2, y=8)],
        lead_diameter_mm=0.6,
        bend_length_grids=2,
    )
    routing_with_mid_block = routing.model_copy(
        update={"bent_lead_bridges": [*routing.bent_lead_bridges, br_unrelated]}
    )
    # Move R1 so pin (2,9) blocks intermediate hole (2,9) of br_r3_n2 (2,10)->(2,9)->(2,8)
    r1_mid = _make_pl(doc, "R1", GridPoint(x=2, y=9))
    mid_res = invalidate_routing_after_placement_edit(
        doc,
        old_placements,
        [r1_mid if pl.refdes == "R1" else pl for pl in old_placements],
        routing_with_mid_block,
    )
    assert "br_r3_n2" in mid_res.removed_route_ids
    assert "N2" in mid_res.affected_nets


def _prepare_temp_ne555_workspace(tmp_path: Path) -> Path:
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    target = projects_dir / "ne555_copy.perfproj.json"
    shutil.copy2(_FROZEN_NE555, target)
    return target


def _find_free_origin_for_resistor(
    state: dict[str, Any],
    refdes: str,
    dx_range: range = range(-4, 5),
    dy_range: range = range(-4, 5),
) -> dict[str, int]:
    """Find a valid in-bounds, non-pin-colliding origin near current position."""
    cols = state["project"]["board_cols"]
    rows = state["project"]["board_rows"]
    occupied: set[tuple[int, int]] = set()
    target_ov = None
    for ov in state["placements_overlay"]:
        if ov["refdes"] == refdes:
            target_ov = ov
            continue
        for p in ov["pins"]:
            # Derive grid coords from front_mm
            gx = round((p["front_mm"]["x_mm"] - 3.62) / state["project"]["pitch_mm"])
            gy = round((p["front_mm"]["y_mm"] - 3.62) / state["project"]["pitch_mm"])
            occupied.add((gx, gy))
    assert target_ov is not None
    ox = target_ov["origin"]["x"]
    oy = target_ov["origin"]["y"]
    rot = target_ov["rotation"]
    span = 3 if target_ov["variant_id"] == "axial_flat_3" else 4
    for dy in dy_range:
        for dx in dx_range:
            if dx == 0 and dy == 0:
                continue
            nx, ny = ox + dx, oy + dy
            if rot == 0:
                p2 = (nx + span, ny)
            elif rot == 90:
                p2 = (nx, ny + span)
            elif rot == 180:
                p2 = (nx - span, ny)
            else:
                p2 = (nx, ny - span)
            if 0 <= nx < cols and 0 <= ny < rows and 0 <= p2[0] < cols and 0 <= p2[1] < rows:
                if (nx, ny) not in occupied and p2 not in occupied:
                    return {"x": nx, "y": ny}
    raise AssertionError(f"Could not find free origin for {refdes}")


def test_precommit_guards_422_and_session_unchanged(tmp_path: Path) -> None:
    """Out-of-bounds, pin-hole collision, invalid variant/swap, and moving locked component return 422 without mutating state."""
    _prepare_temp_ne555_workspace(tmp_path)
    with _running_server(tmp_path) as (base_url, service):
        code, st0 = _request_json(
            base_url, "POST", "/api/project/open", {"rel_path": "projects/ne555_copy.perfproj.json"}
        )
        assert code == 200
        assert st0["edit_session"]["dirty"] is False
        assert st0["edit_session"]["undo_depth"] == 0

        # Pick an existing component and another component's occupied pin hole
        doc = service._require_doc()
        cand = next(c for c in doc.candidates if c.candidate_id == doc.active_candidate_id)
        r1 = next(pl for pl in cand.placements if pl.refdes == "R1")
        other_pl = next(pl for pl in cand.placements if pl.refdes != "R1")
        occupied_hole = next(iter(other_pl.pin_grid_map.values()))

        # 1. Out of bounds -> 422
        code, err = _request_json(
            base_url, "POST", "/api/edit/component", {"refdes": "R1", "origin": {"x": 99, "y": 99}}
        )
        assert code == 422
        assert err["code"] == "unprocessable_entity"

        # 2. Pin-hole collision -> 422
        code, _ = _request_json(
            base_url,
            "POST",
            "/api/edit/component",
            {"refdes": "R1", "origin": {"x": occupied_hole.x, "y": occupied_hole.y}},
        )
        assert code == 422

        # 3. Invalid variant_id -> 422
        code, _ = _request_json(
            base_url, "POST", "/api/edit/component", {"refdes": "R1", "variant_id": "bad_variant"}
        )
        assert code == 422

        # 4. Invalid pin_swap_map -> 422
        code, _ = _request_json(
            base_url, "POST", "/api/edit/component", {"refdes": "R1", "pin_swap_map": {"9": "1"}}
        )
        assert code == 422

        # Verify session completely untouched after all 4 rejected requests
        _, st_after_rejects = _request_json(base_url, "GET", "/api/state")
        assert st_after_rejects["active_candidate_id"] == st0["active_candidate_id"]
        assert st_after_rejects["edit_session"]["edit_epoch"] == st0["edit_session"]["edit_epoch"]
        assert st_after_rejects["edit_session"]["undo_depth"] == 0
        assert st_after_rejects["edit_session"]["dirty"] is False

        # 5. Lock R1 then try to move R1 without unlocking -> 422
        code, st_locked = _request_json(
            base_url, "POST", "/api/edit/lock", {"refdes": "R1", "locked": True}
        )
        assert code == 200
        assert any(lp["refdes"] == "R1" for lp in st_locked["locked_placements"])
        epoch_before = st_locked["edit_session"]["edit_epoch"]

        free_origin = _find_free_origin_for_resistor(st_locked, "R1")
        code, err_lock = _request_json(
            base_url, "POST", "/api/edit/component", {"refdes": "R1", "origin": free_origin}
        )
        assert code == 422
        assert "锁定" in err_lock["error"]

        _, st_after_lock_reject = _request_json(base_url, "GET", "/api/state")
        assert st_after_lock_reject["edit_session"]["edit_epoch"] == epoch_before
        r1_ov = next(o for o in st_after_lock_reject["placements_overlay"] if o["refdes"] == "R1")
        assert r1_ov["origin"] == {"x": r1.origin.x, "y": r1.origin.y}


def test_invalid_edit_state_blocks_3d_and_export_with_zero_files(tmp_path: Path) -> None:
    """Edits producing ratsnest or body/header DRC errors block /api/preview/3d and /api/export (422, 0 files written)."""
    _prepare_temp_ne555_workspace(tmp_path)
    with _running_server(tmp_path) as (base_url, _service):
        code, st0 = _request_json(
            base_url, "POST", "/api/project/open", {"rel_path": "projects/ne555_copy.perfproj.json"}
        )
        assert code == 200
        assert st0["ratsnest"] == []

        free_origin = _find_free_origin_for_resistor(st0, "R1")
        code, st_edited = _request_json(
            base_url, "POST", "/api/edit/component", {"refdes": "R1", "origin": free_origin}
        )
        assert code == 200
        assert len(st_edited["ratsnest"]) >= 1
        assert st_edited["active_drc"]["software_solderable"] is False

        # 3D preview MUST be blocked with 422
        status_3d, body_3d = _request_raw(base_url, "/api/preview/3d")
        assert status_3d == 422
        assert json.loads(body_3d.decode("utf-8"))["code"] == "export_blocked"

        # Formal export MUST be blocked with 422 and write 0 files
        exports_dir = tmp_path / "exports"
        code_exp, err_exp = _request_json(
            base_url, "POST", "/api/export", {"overwrite_policy": "versioned_filename"}
        )
        assert code_exp == 422
        assert err_exp["code"] == "export_blocked"
        written_files = list(exports_dir.rglob("*")) if exports_dir.exists() else []
        assert [p for p in written_files if p.is_file()] == []

        # Read-only diagnostic SVG still works with diagnostic_only=True
        code_svg, svg_payload = _request_json(base_url, "GET", "/api/preview/svg?view=front")
        assert code_svg == 200
        assert svg_payload["diagnostic_only"] is True
        assert "<svg" in svg_payload["svg"]

        # Part B: Body-overlap & bare-header (< 3 grids) hard DRC errors (even without ratsnest on headers) block 3D & export
        doc_hdr = _build_bare_header_and_body_collision_project()
        code_up, st_hdr = _request_json(
            base_url,
            "POST",
            "/api/project/open-upload",
            {"filename": "hdr.perfproj.json", "content": doc_hdr.model_dump_json()},
        )
        assert code_up == 200
        assert st_hdr["active_drc"]["software_solderable"] is True

        # Move J2 (bare_clip) to (5, 2) -> Chebyshev distance 2 from J1 at (3, 2) (< 3 grids)
        code_mv1, st_hdr_bad = _request_json(
            base_url, "POST", "/api/edit/component", {"refdes": "J2", "origin": {"x": 5, "y": 2}}
        )
        assert code_mv1 == 200
        codes1 = {v["code"] for v in st_hdr_bad["active_drc"]["violations"]}
        assert "bare_header_insufficient_clearance" in codes1
        assert st_hdr_bad["active_drc"]["software_solderable"] is False
        s3d, _ = _request_raw(base_url, "/api/preview/3d")
        assert s3d == 422
        cexp, _ = _request_json(base_url, "POST", "/api/export", {"overwrite_policy": "versioned_filename"})
        assert cexp == 422

        # Also move R2 to cross R1's body without colliding pins: R1 is horizontal (3,6)-(6,6), move R2 vertical at (4,5)-(4,8)
        code_mv2, st_body_bad = _request_json(
            base_url,
            "POST",
            "/api/edit/component",
            {"refdes": "R2", "origin": {"x": 4, "y": 5}, "rotation": 90},
        )
        assert code_mv2 == 200
        codes2 = {v["code"] for v in st_body_bad["active_drc"]["violations"]}
        assert "body_overlap" in codes2
        s3d2, _ = _request_raw(base_url, "/api/preview/3d")
        assert s3d2 == 422
        cexp2, _ = _request_json(base_url, "POST", "/api/export", {"overwrite_policy": "versioned_filename"})
        assert cexp2 == 422
        written_files2 = list(exports_dir.rglob("*")) if exports_dir.exists() else []
        assert [p for p in written_files2 if p.is_file()] == []


def _build_bare_header_and_body_collision_project() -> ProjectDocument:
    """Build a small valid project with two bare_clip 1-pin headers and two resistors."""
    from perfpilot.drc import evaluate_candidate

    comps = [
        ComponentInstance(
            refdes="J1",
            value="VCC_IN",
            part_def_id="conn_header_1p",
            footprint_id="header_1x1",
            header_interface_mode="bare_clip",
            polarity_verified=True,
        ),
        ComponentInstance(
            refdes="J2",
            value="GND_IN",
            part_def_id="conn_header_1p",
            footprint_id="header_1x1",
            header_interface_mode="bare_clip",
            polarity_verified=True,
        ),
        ComponentInstance(
            refdes="R1",
            value="10k",
            part_def_id="res_generic",
            footprint_id="axial_0.25w",
            polarity_verified=True,
        ),
        ComponentInstance(
            refdes="R2",
            value="10k",
            part_def_id="res_generic",
            footprint_id="axial_0.25w",
            polarity_verified=True,
        ),
    ]
    nets = [
        NetDef(
            net_id="VCC",
            name="VCC",
            net_class="power",
            net_status="single_pin_floating",
            verified_by_user=True,
            external_supply_confirmed=True,
            nodes=[NetNode(refdes="J1", logical_pin="1")],
        ),
        NetDef(
            net_id="GND",
            name="GND",
            net_class="ground",
            net_status="single_pin_floating",
            verified_by_user=True,
            external_supply_confirmed=True,
            nodes=[NetNode(refdes="J2", logical_pin="1")],
        ),
        NetDef(
            net_id="SIG1",
            name="SIG1",
            net_class="signal",
            verified_by_user=True,
            nodes=[
                NetNode(refdes="R1", logical_pin="1"),
                NetNode(refdes="R2", logical_pin="1"),
            ],
        ),
        NetDef(
            net_id="SIG2",
            name="SIG2",
            net_class="signal",
            verified_by_user=True,
            nodes=[
                NetNode(refdes="R1", logical_pin="2"),
                NetNode(refdes="R2", logical_pin="2"),
            ],
        ),
    ]
    netlist = CanonicalNetlist(
        source_type="manual",
        components=comps,
        nets=nets,
        verification_checklist=VerificationChecklist(
            power_nets_checked=True,
            ic_pins_checked=True,
            polarity_checked=True,
            all_uncertains_resolved=True,
        ),
    )
    parts, footprints = resolve_libraries_for_netlist(netlist)
    doc = ProjectDocument(
        project_id="hdr_body_test",
        name="Header Body Collision Test",
        created_at="2027-01-02T00:00:00+00:00",
        updated_at="2027-01-02T00:00:00+00:00",
        board=get_board_preset("perf_5x7cm"),
        netlist=netlist,
        parts=parts,
        footprints=footprints,
    )
    placements = [
        _make_pl(doc, "J1", GridPoint(x=3, y=2), rotation=0, variant_id="standard"),
        _make_pl(doc, "J2", GridPoint(x=7, y=2), rotation=0, variant_id="standard"),
        _make_pl(doc, "R1", GridPoint(x=3, y=6), rotation=0, variant_id="axial_flat_3"),
        _make_pl(doc, "R2", GridPoint(x=3, y=9), rotation=0, variant_id="axial_flat_3"),
    ]
    routing = RoutingSolution(
        bottom_bare_traces=[
            BottomBareTrace(
                trace_id="tr_sig1",
                net_id="SIG1",
                start_pad=GridPoint(x=3, y=6),
                end_pad=GridPoint(x=3, y=9),
                path_points=[GridPoint(x=3, y=6), GridPoint(x=3, y=9)],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.6,
                wire_diameter_mm=0.6,
            ),
            BottomBareTrace(
                trace_id="tr_sig2",
                net_id="SIG2",
                start_pad=GridPoint(x=6, y=6),
                end_pad=GridPoint(x=6, y=9),
                path_points=[GridPoint(x=6, y=6), GridPoint(x=6, y=9)],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.6,
                wire_diameter_mm=0.6,
            ),
        ]
    )
    ev = evaluate_candidate(doc, placements, routing)
    cand = LayoutCandidate(
        candidate_id="cand_base",
        candidate_content_hash="0" * 64,
        solve_status="success",
        placements=placements,
        routing=routing,
        evaluation=ev,
    )
    chash = compute_candidate_content_hash(
        doc.board, doc.netlist, doc.parts, doc.footprints, cand, doc.constraints
    )
    cand = cand.model_copy(update={"candidate_content_hash": chash})
    return doc.model_copy(update={"candidates": [cand], "active_candidate_id": cand.candidate_id})


def test_copy_on_edit_preserves_auto_candidate_and_hash_prototype_guide_linkage(tmp_path: Path) -> None:
    """Copy-on-Edit keeps auto candidate intact, updates hash, clears prototype_verified, and marks old guide outdated."""
    _prepare_temp_ne555_workspace(tmp_path)
    with _running_server(tmp_path) as (base_url, service):
        code, st0 = _request_json(
            base_url, "POST", "/api/project/open", {"rel_path": "projects/ne555_copy.perfproj.json"}
        )
        assert code == 200
        orig_cand_id = st0["active_candidate_id"]
        orig_hash = st0["active_drc"]["candidate_content_hash"]

        # Export first so doc.soldering_guide is populated and up-to-date
        code_exp, _ = _request_json(
            base_url, "POST", "/api/export", {"overwrite_policy": "versioned_filename"}
        )
        assert code_exp == 200
        doc_before = service._require_doc()
        assert doc_before.soldering_guide is not None
        assert doc_before.soldering_guide.is_outdated is False
        orig_cand_dump = next(
            c.model_dump(mode="json") for c in doc_before.candidates if c.candidate_id == orig_cand_id
        )

        # Perform interactive edit
        free_origin = _find_free_origin_for_resistor(st0, "R1")
        code, st_edit = _request_json(
            base_url, "POST", "/api/edit/component", {"refdes": "R1", "origin": free_origin}
        )
        assert code == 200
        edit_cand_id = st_edit["active_candidate_id"]
        assert edit_cand_id != orig_cand_id
        assert edit_cand_id.startswith(f"{orig_cand_id}_edit")
        assert st_edit["edit_session"]["source_candidate_id"] == orig_cand_id
        assert st_edit["active_drc"]["candidate_content_hash"] != orig_hash
        assert st_edit["project"]["prototype_verified"] is False

        doc_after = service._require_doc()
        assert doc_after.soldering_guide is not None
        assert doc_after.soldering_guide.is_outdated is True
        edit_cand_obj = next(c for c in doc_after.candidates if c.candidate_id == edit_cand_id)
        assert edit_cand_obj.prototype_verification is None

        # Historical auto candidate must be byte-for-byte untouched
        orig_cand_after = next(
            c.model_dump(mode="json") for c in doc_after.candidates if c.candidate_id == orig_cand_id
        )
        assert orig_cand_after == orig_cand_dump

        # One-click restore via /api/candidate/select
        code, st_restored = _request_json(
            base_url, "POST", "/api/candidate/select", {"candidate_id": orig_cand_id}
        )
        assert code == 200
        assert st_restored["active_candidate_id"] == orig_cand_id
        assert st_restored["active_drc"]["candidate_content_hash"] == orig_hash
        assert st_restored["ratsnest"] == []
        status_3d, _ = _request_raw(base_url, "/api/preview/3d")
        assert status_3d == 200


def test_10_step_mixed_edits_full_undo_redo_and_future_clear(tmp_path: Path) -> None:
    """10 mixed edits (move/rotate/variant/pin-swap/lock/unlock) + full Undo + full Redo match field-by-field; new edit clears redo."""
    _prepare_temp_ne555_workspace(tmp_path)
    with _running_server(tmp_path) as (base_url, service):
        code, st = _request_json(
            base_url, "POST", "/api/project/open", {"rel_path": "projects/ne555_copy.perfproj.json"}
        )
        assert code == 200

        def _snap(state: dict[str, Any]) -> dict[str, Any]:
            return {
                "active_candidate_id": state["active_candidate_id"],
                "hash": state["active_drc"]["candidate_content_hash"],
                "ratsnest": state["ratsnest"],
                "locked_placements": state["locked_placements"],
                "placements_overlay": state["placements_overlay"],
            }

        history: list[dict[str, Any]] = [_snap(st)]

        # Find a safe open area on the board (top/bottom or open slots) for R1's 10 steps
        doc = service._require_doc()
        cand = next(c for c in doc.candidates if c.candidate_id == doc.active_candidate_id)
        other_pins = {
            (pt.x, pt.y)
            for pl in cand.placements
            if pl.refdes != "R1"
            for pt in pl.pin_grid_map.values()
        }
        cols, rows = doc.board.cols, doc.board.rows

        # Find an origin (x, y) where rotation 0/90 and axial_flat_3/4 all fit without pin collision
        safe_pts: list[tuple[int, int]] = []
        for y in range(1, rows - 5):
            for x in range(1, cols - 5):
                needed = {
                    (x, y),
                    (x + 3, y),
                    (x + 4, y),
                    (x, y + 3),
                    (x, y + 4),
                    (x + 1, y),
                    (x + 4, y),
                }
                if needed.isdisjoint(other_pins):
                    safe_pts.append((x, y))
            if len(safe_pts) >= 3:
                break
        assert len(safe_pts) >= 2
        p_a, p_b = safe_pts[0], safe_pts[1]

        ops: list[tuple[str, dict[str, Any]]] = [
            ("/api/edit/component", {"refdes": "R1", "origin": {"x": p_a[0], "y": p_a[1]}, "rotation": 0, "variant_id": "axial_flat_3"}),
            ("/api/edit/component", {"refdes": "R1", "rotation": 90}),
            ("/api/edit/component", {"refdes": "R1", "variant_id": "axial_flat_4"}),
            ("/api/edit/component", {"refdes": "R1", "pin_swap_map": {"1": "2", "2": "1"}}),
            ("/api/edit/lock", {"refdes": "R1", "locked": True}),
            ("/api/edit/lock", {"refdes": "R1", "locked": False}),
            ("/api/edit/component", {"refdes": "R1", "origin": {"x": p_b[0], "y": p_b[1]}, "rotation": 0}),
            ("/api/edit/component", {"refdes": "R1", "variant_id": "axial_flat_3"}),
            ("/api/edit/component", {"refdes": "R1", "pin_swap_map": {}}),
            ("/api/edit/lock", {"refdes": "R1", "locked": True}),
        ]
        assert len(ops) == 10

        for idx, (route, body) in enumerate(ops, start=1):
            code, st = _request_json(base_url, "POST", route, body)
            assert code == 200, f"Step {idx} ({route}) failed: {st}"
            assert st["edit_session"]["undo_depth"] == idx
            assert st["edit_session"]["redo_depth"] == 0
            assert st["edit_session"]["can_undo"] is True
            assert st["edit_session"]["can_redo"] is False
            history.append(_snap(st))

        # Full 10-step Undo
        for step_back in range(9, -1, -1):
            code, st = _request_json(base_url, "POST", "/api/edit/undo", {})
            assert code == 200
            assert st["edit_session"]["undo_depth"] == step_back
            assert st["edit_session"]["redo_depth"] == 10 - step_back
            assert _snap(st) == history[step_back]

        # 11th undo must return 422
        code, _ = _request_json(base_url, "POST", "/api/edit/undo", {})
        assert code == 422

        # Full 10-step Redo
        for step_fwd in range(1, 11):
            code, st = _request_json(base_url, "POST", "/api/edit/redo", {})
            assert code == 200
            assert st["edit_session"]["undo_depth"] == step_fwd
            assert st["edit_session"]["redo_depth"] == 10 - step_fwd
            assert _snap(st) == history[step_fwd]

        # 11th redo must return 422
        code, _ = _request_json(base_url, "POST", "/api/edit/redo", {})
        assert code == 422

        # Undo 3 steps, then apply a new edit -> future stack MUST be cleared
        for _ in range(3):
            code, st = _request_json(base_url, "POST", "/api/edit/undo", {})
            assert code == 200
        assert st["edit_session"]["redo_depth"] == 3

        code, st_branch = _request_json(
            base_url, "POST", "/api/edit/component", {"refdes": "R1", "pin_swap_map": {"1": "2", "2": "1"}}
        )
        assert code == 200
        assert st_branch["edit_session"]["can_redo"] is False
        assert st_branch["edit_session"]["redo_depth"] == 0


def test_explicit_save_snapshots_and_reload_persistence(tmp_path: Path) -> None:
    """Explicit save writes .snapshots backup, clears dirty, and preserves both auto & edit candidates on reload."""
    _prepare_temp_ne555_workspace(tmp_path)
    with _running_server(tmp_path) as (base_url, _service):
        code, st0 = _request_json(
            base_url, "POST", "/api/project/open", {"rel_path": "projects/ne555_copy.perfproj.json"}
        )
        assert code == 200
        orig_cand_id = st0["active_candidate_id"]
        assert st0["edit_session"]["dirty"] is False

        free_origin = _find_free_origin_for_resistor(st0, "R1")
        code, st1 = _request_json(
            base_url,
            "POST",
            "/api/edit/component",
            {"refdes": "R1", "origin": free_origin, "pin_swap_map": {"1": "2", "2": "1"}},
        )
        assert code == 200
        assert st1["edit_session"]["dirty"] is True

        code, st2 = _request_json(
            base_url, "POST", "/api/edit/lock", {"refdes": "R1", "locked": True}
        )
        assert code == 200
        edit_cand_id = st2["active_candidate_id"]
        expected_hash = st2["active_drc"]["candidate_content_hash"]

        code, save_res = _request_json(base_url, "POST", "/api/project/save", {})
        assert code == 200
        assert save_res["state"]["edit_session"]["dirty"] is False
        snapshots = list((tmp_path / "projects" / ".snapshots").glob("pre_save_*.perfproj.json"))
        assert len(snapshots) >= 1

    # Reload on a brand-new WorkbenchService
    fresh_svc = WorkbenchService(workspace_root=tmp_path)
    reloaded = fresh_svc.open_workspace_project("projects/ne555_copy.perfproj.json")
    assert reloaded["active_candidate_id"] == edit_cand_id
    assert reloaded["active_drc"]["candidate_content_hash"] == expected_hash
    assert reloaded["edit_session"]["dirty"] is False
    assert reloaded["edit_session"]["undo_depth"] == 0
    assert reloaded["edit_session"]["source_candidate_id"] == orig_cand_id
    assert reloaded["project"]["prototype_verified"] is False
    cand_ids = {c["candidate_id"] for c in reloaded["candidates"]}
    assert {orig_cand_id, edit_cand_id} <= cand_ids
    r1_lock = next(lp for lp in reloaded["locked_placements"] if lp["refdes"] == "R1")
    assert r1_lock["pin_swap_map"] == {"1": "2", "2": "1"}
