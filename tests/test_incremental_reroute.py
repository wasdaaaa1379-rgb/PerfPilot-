"""Unit & HTTP integration tests for Stage 10B-2 incremental rerouting and edit_epoch conflict guards."""

from __future__ import annotations

import json
import shutil
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import pytest

from perfpilot import geometry_kernel as gk
from perfpilot.drc import evaluate_candidate
from perfpilot.library.boards import get_board_preset
from perfpilot.library.parts import resolve_libraries_for_netlist
from perfpilot.models.common import GridPoint
from perfpilot.models.constraints import (
    CraftPreferences,
    DesignConstraints,
    NetRule,
    TestPointReq as TPReq,
    normalize_pin_swap_map,
)
from perfpilot.models.layout import (
    BentLeadBridge,
    BottomBareTrace,
    BottomInsulatedWire,
    LayoutCandidate,
    PlacementItem,
    RoutingSolution,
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
from perfpilot.solver.interactive_edit import apply_incremental_reroute
from perfpilot.solver.router import route_board
from perfpilot.storage import save_project
from perfpilot.web import service as web_service_mod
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
        with urllib.request.urlopen(req, timeout=30.0) as resp:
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


def _copy_ne555_workspace(tmp_path: Path) -> Path:
    proj_dir = tmp_path / "projects"
    proj_dir.mkdir(parents=True, exist_ok=True)
    dst = proj_dir / "ne555_copy.perfproj.json"
    shutil.copy2(_FROZEN_NE555, dst)
    return tmp_path


def _snapshot_routes_for_nets(
    routing: RoutingSolution,
    exclude_nets: set[str],
) -> dict[str, Any]:
    """Snapshot all 4 authoritative route classes for nets NOT in exclude_nets."""
    return {
        "bare": [
            (tr.trace_id, tr.net_id, tr.routing_method, [(p.x, p.y) for p in tr.path_points])
            for tr in routing.bottom_bare_traces
            if tr.net_id not in exclude_nets
        ],
        "bent": [
            (
                br.bridge_id,
                br.net_id,
                br.source_refdes,
                br.source_physical_pin,
                [(p.x, p.y) for p in br.path_points],
            )
            for br in routing.bent_lead_bridges
            if br.net_id not in exclude_nets
        ],
        "top": [
            (
                jp.jumper_id,
                jp.net_id,
                (jp.start_hole.x, jp.start_hole.y),
                (jp.end_hole.x, jp.end_hole.y),
                [(p.x, p.y) for p in jp.waypoints],
            )
            for jp in routing.top_insulated_jumpers
            if jp.net_id not in exclude_nets
        ],
        "ok": [
            (
                w.wire_id,
                w.net_id,
                (w.start_pad.x, w.start_pad.y),
                (w.end_pad.x, w.end_pad.y),
                [(p.x, p.y) for p in w.waypoints],
            )
            for w in routing.bottom_insulated_wires
            if w.net_id not in exclude_nets
        ],
    }


def _assert_unique_route_ids(routing: RoutingSolution) -> None:
    bare_ids = [tr.trace_id for tr in routing.bottom_bare_traces]
    bent_ids = [br.bridge_id for br in routing.bent_lead_bridges]
    top_ids = [jp.jumper_id for jp in routing.top_insulated_jumpers]
    ok_ids = [w.wire_id for w in routing.bottom_insulated_wires]
    assert len(bare_ids) == len(set(bare_ids))
    assert len(bent_ids) == len(set(bent_ids))
    assert len(top_ids) == len(set(top_ids))
    assert len(ok_ids) == len(set(ok_ids))


def _find_valid_move_invalidating_nets(
    doc: ProjectDocument,
    min_broken_nets: int = 2,
) -> tuple[str, GridPoint]:
    """Find a non-locked component and a legal in-bounds shifted origin that disconnects >= min_broken_nets."""
    cand = next(c for c in doc.candidates if c.candidate_id == doc.active_candidate_id)
    comp_by_ref = {c.refdes: c for c in doc.netlist.components}
    other_pins_by_ref = {
        pl.refdes: set(pl.pin_grid_map.values()) for pl in cand.placements
    }
    net_by_pin: dict[tuple[str, str], str] = {}
    for net in doc.netlist.nets:
        if net.net_status == "single_pin_floating" or len(net.nodes) < 2:
            continue
        for node in net.nodes:
            net_by_pin[(node.refdes, node.logical_pin)] = net.net_id

    for pl in sorted(cand.placements, key=lambda p: len(p.pin_grid_map)):
        if pl.is_locked:
            continue
        comp = comp_by_ref[pl.refdes]
        connected_nets = {
            net_by_pin[(pl.refdes, lp)]
            for lp in pl.pin_grid_map
            if (pl.refdes, lp) in net_by_pin
        }
        if len(connected_nets) < min_broken_nets:
            continue
        part_def = doc.parts[comp.part_def_id]
        fp_def = doc.footprints[comp.footprint_id]
        var = next(v for v in fp_def.mounting_variants if v.variant_id == pl.variant_id)
        other_holes = {
            pt for ref, pts in other_pins_by_ref.items() if ref != pl.refdes for pt in pts
        }
        other_bodies = [
            rect for other in cand.placements if other.refdes != pl.refdes for rect in other.occupied_body_rects_mm
        ]
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1), (2, 0), (-2, 0), (0, 2), (0, -2)):
            cand_origin = GridPoint(x=pl.origin.x + dx, y=pl.origin.y + dy)
            if not gk.is_in_bounds(cand_origin, doc.board):
                continue
            pins, bodies, _ = gk.compute_placement_geometry(
                var,
                cand_origin,
                pl.rotation,
                doc.board,
                logical_pins=[p.logical_pin for p in part_def.pins],
                pin_swap_map=pl.pin_swap_map,
            )
            if not all(gk.is_in_bounds(pt, doc.board) for pt in pins.values()):
                continue
            if any(pt in other_holes for pt in pins.values()):
                continue
            if any(
                gk.rects_overlap(b1, b2)
                for b1 in bodies
                for b2 in other_bodies
            ):
                continue
            if any(
                b.x_min < 0.0
                or b.y_min < 0.0
                or b.x_max > doc.board.board_size_mm.width_mm
                or b.y_max > doc.board.board_size_mm.height_mm
                for b in bodies
            ):
                continue
            return pl.refdes, cand_origin
    raise AssertionError("No valid component shift found on test board")


def _make_pl(
    doc: ProjectDocument,
    refdes: str,
    origin: GridPoint,
    rotation: int = 0,
    variant_id: str | None = None,
    pin_swap_map: dict[str, str] | None = None,
) -> PlacementItem:
    comp = next(c for c in doc.netlist.components if c.refdes == refdes)
    part_def = doc.parts[comp.part_def_id]
    fp_def = doc.footprints[comp.footprint_id]
    var = (
        next(v for v in fp_def.mounting_variants if v.variant_id == variant_id)
        if variant_id is not None
        else fp_def.mounting_variants[0]
    )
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
        variant_id=var.variant_id,
        origin=origin,
        rotation=rotation,  # type: ignore[arg-type]
        pin_swap_map=normalize_pin_swap_map(pin_swap_map or {}),
        pin_grid_map=pins,
        occupied_body_rects_mm=bodies,
        occupied_courtyard_mm=court,
        is_locked=False,
    )


# ---------------------------------------------------------------------------
# 1. End-to-end: move component -> unrouted_only reroute -> 3D preview & 5-file export
# ---------------------------------------------------------------------------


def test_move_component_then_unrouted_only_reroute_preserves_unrelated_and_exports(
    tmp_path: Path,
) -> None:
    ws = _copy_ne555_workspace(tmp_path)
    with _running_server(ws) as (base_url, service):
        code, st0 = _request_json(
            base_url, "POST", "/api/project/open", {"rel_path": "projects/ne555_copy.perfproj.json"}
        )
        assert code == 200
        orig_cand_id = st0["active_candidate_id"]
        assert service._doc is not None
        orig_cand_before = next(
            c for c in service._doc.candidates if c.candidate_id == orig_cand_id
        ).model_copy(deep=True)

        refdes, new_origin = _find_valid_move_invalidating_nets(service._doc, min_broken_nets=2)

        # Move component -> triggers route invalidation and ratsnest
        code, st_moved = _request_json(
            base_url,
            "POST",
            "/api/edit/component",
            {"refdes": refdes, "origin": {"x": new_origin.x, "y": new_origin.y}},
        )
        assert code == 200
        assert st_moved["active_candidate_id"] != orig_cand_id
        assert len(st_moved["ratsnest"]) >= 1
        assert st_moved["active_drc"]["software_solderable"] is False

        # Pre-reroute 3D & export must be blocked (422) and export writes 0 files
        code_3d_before, _ = _request_raw(base_url, "/api/preview/3d")
        assert code_3d_before == 422
        code_exp_before, _ = _request_json(base_url, "POST", "/api/export", {})
        assert code_exp_before == 422
        exports_dir = ws / "exports"
        assert not exports_dir.exists() or list(exports_dir.rglob("*")) == []

        # Snapshot all unrelated nets' 4 route classes right before reroute
        moved_cand = next(
            c for c in service._doc.candidates if c.candidate_id == st_moved["active_candidate_id"]
        )
        unrouted_net_ids = {u.net_id for u in moved_cand.routing.unrouted_nets}
        assert len(unrouted_net_ids) >= 2
        unrelated_snap_before = _snapshot_routes_for_nets(moved_cand.routing, unrouted_net_ids)
        # Ensure we actually have non-empty preserved routes to guard
        assert (
            len(unrelated_snap_before["bare"])
            + len(unrelated_snap_before["bent"])
            + len(unrelated_snap_before["top"])
            + len(unrelated_snap_before["ok"])
            > 0
        )

        # Execute POST /api/edit/reroute (mode="unrouted_only")
        epoch_before = st_moved["edit_session"]["edit_epoch"]
        code, st_rerouted = _request_json(
            base_url,
            "POST",
            "/api/edit/reroute",
            {
                "mode": "unrouted_only",
                "timeout_sec": 10.0,
                "expected_edit_epoch": epoch_before,
            },
        )
        assert code == 200
        assert st_rerouted["edit_session"]["edit_epoch"] == epoch_before + 1
        assert st_rerouted["ratsnest"] == []
        assert st_rerouted["active_drc"]["software_solderable"] is True
        assert st_rerouted["active_drc"]["drc_passed"] is True
        assert st_rerouted["project"]["prototype_verified"] is False

        rerouted_cand = next(
            c for c in service._doc.candidates if c.candidate_id == st_rerouted["active_candidate_id"]
        )
        _assert_unique_route_ids(rerouted_cand.routing)
        unrelated_snap_after = _snapshot_routes_for_nets(rerouted_cand.routing, unrouted_net_ids)
        assert unrelated_snap_after == unrelated_snap_before

        # Original historical auto candidate must remain untouched
        orig_cand_after = next(
            c for c in service._doc.candidates if c.candidate_id == orig_cand_id
        )
        assert orig_cand_after.candidate_content_hash == orig_cand_before.candidate_content_hash
        assert orig_cand_after.routing == orig_cand_before.routing

        # Calling unrouted_only when already fully connected rips up 0 routes
        all_routes_before_noop = _snapshot_routes_for_nets(rerouted_cand.routing, set())
        code, st_noop = _request_json(
            base_url,
            "POST",
            "/api/edit/reroute",
            {
                "mode": "unrouted_only",
                "expected_edit_epoch": st_rerouted["edit_session"]["edit_epoch"],
            },
        )
        assert code == 200
        noop_cand = next(
            c for c in service._doc.candidates if c.candidate_id == st_noop["active_candidate_id"]
        )
        assert _snapshot_routes_for_nets(noop_cand.routing, set()) == all_routes_before_noop
        assert st_noop["ratsnest"] == []
        assert st_noop["active_drc"]["software_solderable"] is True

        # 3D preview returns 200 and export writes 5 formal files
        code_3d_after, html_3d = _request_raw(base_url, "/api/preview/3d")
        assert code_3d_after == 200
        assert b"<html" in html_3d.lower()

        code_exp_after, exp_res = _request_json(base_url, "POST", "/api/export", {})
        assert code_exp_after == 200
        written_files = [
            f for f in exp_res.get("files", []) if (ws / f["rel_path"]).is_file()
        ]
        assert len(written_files) == 5


# ---------------------------------------------------------------------------
# 2. affected_nets, invalid net -> 422, full_keep_placements, and zero-drift check
# ---------------------------------------------------------------------------


def test_affected_nets_single_reroute_invalid_422_and_full_keep_placements(
    tmp_path: Path,
) -> None:
    ws = _copy_ne555_workspace(tmp_path)
    with _running_server(ws) as (base_url, service):
        code, st0 = _request_json(
            base_url, "POST", "/api/project/open", {"rel_path": "projects/ne555_copy.perfproj.json"}
        )
        assert code == 200
        assert service._doc is not None

        # Invalid net name -> 422; empty target_nets -> 422
        code_bad, err_bad = _request_json(
            base_url,
            "POST",
            "/api/edit/reroute",
            {"mode": "affected_nets", "target_nets": ["NON_EXISTENT_NET_XYZ"]},
        )
        assert code_bad == 422
        assert err_bad["code"] == "unprocessable_entity"

        code_empty, _ = _request_json(
            base_url,
            "POST",
            "/api/edit/reroute",
            {"mode": "affected_nets", "target_nets": []},
        )
        assert code_empty == 422

        # Pick a single multi-pin net to reroute via affected_nets
        multi_nets = [
            n.net_id
            for n in service._doc.netlist.nets
            if n.net_status != "single_pin_floating" and len(n.nodes) >= 2
        ]
        target_net = multi_nets[0]
        active_before = next(
            c for c in service._doc.candidates if c.candidate_id == st0["active_candidate_id"]
        )
        others_snap_before = _snapshot_routes_for_nets(active_before.routing, {target_net})

        code, st_aff = _request_json(
            base_url,
            "POST",
            "/api/edit/reroute",
            {
                "mode": "affected_nets",
                "target_nets": [target_net],
                "timeout_sec": 10.0,
                "expected_edit_epoch": st0["edit_session"]["edit_epoch"],
            },
        )
        assert code == 200
        assert st_aff["ratsnest"] == []
        assert st_aff["active_drc"]["software_solderable"] is True
        aff_cand = next(
            c for c in service._doc.candidates if c.candidate_id == st_aff["active_candidate_id"]
        )
        _assert_unique_route_ids(aff_cand.routing)
        assert _snapshot_routes_for_nets(aff_cand.routing, {target_net}) == others_snap_before

        # Lock a resistor with a non-empty pin_swap_map, then run full_keep_placements
        res_comp = next(
            c for c in service._doc.netlist.components if c.part_def_id == "res_generic"
        )
        res_pl = next(pl for pl in aff_cand.placements if pl.refdes == res_comp.refdes)
        swapped = {"1": "2", "2": "1"} if not res_pl.pin_swap_map else {}
        code, st_swapped = _request_json(
            base_url,
            "POST",
            "/api/edit/component",
            {"refdes": res_comp.refdes, "pin_swap_map": swapped},
        )
        assert code == 200
        code, st_locked = _request_json(
            base_url,
            "POST",
            "/api/edit/lock",
            {"refdes": res_comp.refdes, "locked": True},
        )
        assert code == 200

        locked_cand = next(
            c for c in service._doc.candidates if c.candidate_id == st_locked["active_candidate_id"]
        )
        placements_before = [pl.model_copy(deep=True) for pl in locked_cand.placements]

        code, st_full = _request_json(
            base_url,
            "POST",
            "/api/edit/reroute",
            {
                "mode": "full_keep_placements",
                "timeout_sec": 12.0,
                "expected_edit_epoch": st_locked["edit_session"]["edit_epoch"],
            },
        )
        assert code == 200
        assert st_full["ratsnest"] == []
        assert st_full["active_drc"]["software_solderable"] is True
        full_cand = next(
            c for c in service._doc.candidates if c.candidate_id == st_full["active_candidate_id"]
        )
        assert full_cand.placements == placements_before


def test_route_board_zero_drift_when_incremental_args_omitted(tmp_path: Path) -> None:
    ws = _copy_ne555_workspace(tmp_path)
    svc = WorkbenchService(ws, initial_project_path=ws / "projects" / "ne555_copy.perfproj.json")
    assert svc._doc is not None
    doc = svc._doc
    cand = next(c for c in doc.candidates if c.candidate_id == doc.active_candidate_id)

    r_default = route_board(doc, cand.placements, strategy_profile=cand.strategy_profile)
    r_explicit_none = route_board(
        doc,
        cand.placements,
        strategy_profile=cand.strategy_profile,
        target_nets=None,
        fixed_routing=None,
    )
    assert r_default.bottom_bare_traces == r_explicit_none.bottom_bare_traces
    assert r_default.bent_lead_bridges == r_explicit_none.bent_lead_bridges
    assert r_default.top_insulated_jumpers == r_explicit_none.top_insulated_jumpers
    assert r_default.bottom_insulated_wires == r_explicit_none.bottom_insulated_wires
    assert r_default.test_point_pads == r_explicit_none.test_point_pads


# ---------------------------------------------------------------------------
# 3. Physical constraint guards (solder attachments, top jumper high-wall/hole,
#    dedicated_pin TP, bottom OK stack limit, bare header clearance)
# ---------------------------------------------------------------------------


def test_incremental_reroute_respects_solder_attachments_top_wall_ok_stack_tp_and_headers() -> None:
    """High-density synthetic fixture exercising all preserved physical occupancy guards."""
    comps = [
        ComponentInstance(
            refdes="R1", value="10k", part_def_id="res_generic", footprint_id="axial_0.25w", polarity_verified=True
        ),
        ComponentInstance(
            refdes="R2", value="10k", part_def_id="res_generic", footprint_id="axial_0.25w", polarity_verified=True
        ),
        ComponentInstance(
            refdes="R3", value="10k", part_def_id="res_generic", footprint_id="axial_0.25w", polarity_verified=True
        ),
        ComponentInstance(
            refdes="R4", value="10k", part_def_id="res_generic", footprint_id="axial_0.25w", polarity_verified=True
        ),
        ComponentInstance(
            refdes="R5", value="10k", part_def_id="res_generic", footprint_id="axial_0.25w", polarity_verified=True
        ),
        ComponentInstance(
            refdes="R6", value="10k", part_def_id="res_generic", footprint_id="axial_0.25w", polarity_verified=True
        ),
        ComponentInstance(
            refdes="J1",
            value="HDR1",
            part_def_id="conn_header_1p",
            footprint_id="header_1x1",
            header_interface_mode="bare_clip",
            polarity_verified=True,
        ),
        ComponentInstance(
            refdes="J2",
            value="HDR2",
            part_def_id="conn_header_1p",
            footprint_id="header_1x1",
            header_interface_mode="bare_clip",
            polarity_verified=True,
        ),
    ]
    nets = [
        # Preserved net P_BARE: R1.1 (2,4) -- R2.1 (5,4) via bare trace, plus dedicated_pin TP at (3,4)
        NetDef(
            net_id="P_BARE",
            name="P_BARE",
            net_class="signal",
            verified_by_user=True,
            nodes=[NetNode(refdes="R1", logical_pin="1"), NetNode(refdes="R2", logical_pin="1")],
        ),
        # Preserved net P_TOP: R1.2 (2,7) -- R2.2 (5,7) with top jumper crossing (3,6)-(6,6)
        NetDef(
            net_id="P_TOP",
            name="P_TOP",
            net_class="signal",
            verified_by_user=True,
            nodes=[NetNode(refdes="R1", logical_pin="2"), NetNode(refdes="R2", logical_pin="2")],
        ),
        # Preserved net P_OK1 & P_OK2: two OK wires stacked at (6,9)..(10,9) filling max_stacked_insulated_wires=2
        NetDef(
            net_id="P_OK1",
            name="P_OK1",
            net_class="signal",
            verified_by_user=True,
            nodes=[NetNode(refdes="R3", logical_pin="1"), NetNode(refdes="R4", logical_pin="1")],
        ),
        NetDef(
            net_id="P_OK2",
            name="P_OK2",
            net_class="signal",
            verified_by_user=True,
            nodes=[NetNode(refdes="R3", logical_pin="2"), NetNode(refdes="R4", logical_pin="2")],
        ),
        # Target net TARGET_A: connects R5.1 (1,6) -> R6.1 (8,6) -> J1.1 (1,12), must avoid P_BARE, P_TOP jumper holes/path, dedicated TP hole, and R1/R2 high walls
        NetDef(
            net_id="TARGET_A",
            name="TARGET_A",
            net_class="signal",
            verified_by_user=True,
            nodes=[
                NetNode(refdes="R5", logical_pin="1"),
                NetNode(refdes="R6", logical_pin="1"),
                NetNode(refdes="J1", logical_pin="1"),
            ],
        ),
        # Target net TARGET_OK: forced to OK wire across crowded corridor near (6,9)..(10,9), must respect OK stack limit=2
        NetDef(
            net_id="TARGET_OK",
            name="TARGET_OK",
            net_class="signal",
            verified_by_user=True,
            nodes=[
                NetNode(refdes="R5", logical_pin="2"),
                NetNode(refdes="R6", logical_pin="2"),
                NetNode(refdes="J2", logical_pin="1"),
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
    board = get_board_preset("perf_5x7cm").model_copy(update={"solder_joint_max_attachments": 3})
    constraints = DesignConstraints(
        craft_preferences=CraftPreferences(
            max_stacked_insulated_wires=2,
            max_bottom_wire_stack_height_mm=1.2,
            allow_bottom_insulated_wire=True,
        ),
        net_routing_rules=[
            NetRule(net_id="TARGET_OK", forbid_top_jumper=True),
        ],
        test_points=[
            TPReq(net_id="P_BARE", label="TP_PRESERVED"),
            TPReq(net_id="TARGET_A", label="TP_NEW"),
        ],
    )
    doc = ProjectDocument(
        project_id="phys_guard_test",
        name="Physical Guard Test",
        created_at="2027-01-02T00:00:00+00:00",
        updated_at="2027-01-02T00:00:00+00:00",
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=footprints,
        constraints=constraints,
    )

    # Vertical resistors (rotation=90, axial_flat_3 spans dy=0..3)
    # R1: (3,4) & (3,7); R2: (6,4) & (6,7)
    # R3: (7,10) & (7,13); R4: (11,10) & (11,13)
    # R5: (1,5) & (1,8); R6: (13,5) & (13,8)
    # Bare headers J1 at (1,12), J2 at (13,12) -> distance 12 grids = 30.48mm >= 7.62mm
    placements = [
        _make_pl(doc, "R1", GridPoint(x=3, y=4), rotation=90, variant_id="axial_flat_3"),
        _make_pl(doc, "R2", GridPoint(x=6, y=4), rotation=90, variant_id="axial_flat_3"),
        _make_pl(doc, "R3", GridPoint(x=7, y=10), rotation=90, variant_id="axial_flat_3"),
        _make_pl(doc, "R4", GridPoint(x=11, y=10), rotation=90, variant_id="axial_flat_3"),
        _make_pl(doc, "R5", GridPoint(x=1, y=5), rotation=90, variant_id="axial_flat_3"),
        _make_pl(doc, "R6", GridPoint(x=13, y=5), rotation=90, variant_id="axial_flat_3"),
        _make_pl(doc, "J1", GridPoint(x=1, y=12), rotation=0),
        _make_pl(doc, "J2", GridPoint(x=13, y=12), rotation=0),
    ]

    preserved_tp = TPPad(
        net_id="P_BARE",
        label="TP_PRESERVED",
        pad=GridPoint(x=4, y=4),
        realization_mode="dedicated_pin",
    )
    fixed_routing = RoutingSolution(
        bottom_bare_traces=[
            BottomBareTrace(
                trace_id="tr_0001",
                net_id="P_BARE",
                start_pad=GridPoint(x=3, y=4),
                end_pad=GridPoint(x=6, y=4),
                path_points=[GridPoint(x=3, y=4), GridPoint(x=6, y=4)],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.75,
                wire_diameter_mm=0.5,
            ),
            BottomBareTrace(
                trace_id="tr_0002",
                net_id="P_TOP",
                start_pad=GridPoint(x=3, y=7),
                end_pad=GridPoint(x=4, y=7),
                path_points=[GridPoint(x=3, y=7), GridPoint(x=4, y=7)],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.75,
                wire_diameter_mm=0.5,
            ),
            BottomBareTrace(
                trace_id="tr_0003",
                net_id="P_TOP",
                start_pad=GridPoint(x=5, y=7),
                end_pad=GridPoint(x=6, y=7),
                path_points=[GridPoint(x=5, y=7), GridPoint(x=6, y=7)],
                routing_method="tinned_copper_wire",
                trace_width_mm=0.75,
                wire_diameter_mm=0.5,
            ),
        ],
        bent_lead_bridges=[],
        top_insulated_jumpers=[
            TopInsulatedJumper(
                jumper_id="jp_0001",
                net_id="P_TOP",
                start_hole=GridPoint(x=4, y=7),
                end_hole=GridPoint(x=5, y=7),
                waypoints=[GridPoint(x=4, y=7), GridPoint(x=5, y=7)],
                height_mm=1.0,
                length_mm=2.54,
            )
        ],
        bottom_insulated_wires=[
            BottomInsulatedWire(
                wire_id="ok_0001",
                net_id="P_OK1",
                start_pad=GridPoint(x=7, y=10),
                end_pad=GridPoint(x=11, y=10),
                waypoints=[GridPoint(x=7, y=10), GridPoint(x=7, y=9), GridPoint(x=11, y=9), GridPoint(x=11, y=10)],
                height_mm=0.55,
                length_mm=15.24,
            ),
            BottomInsulatedWire(
                wire_id="ok_0002",
                net_id="P_OK2",
                start_pad=GridPoint(x=7, y=13),
                end_pad=GridPoint(x=11, y=13),
                waypoints=[GridPoint(x=7, y=13), GridPoint(x=7, y=9), GridPoint(x=11, y=9), GridPoint(x=11, y=13)],
                height_mm=0.55,
                length_mm=30.48,
            ),
        ],
        test_point_pads=[preserved_tp],
    )

    # Incremental reroute ONLY TARGET_A & TARGET_OK
    merged = route_board(
        doc,
        placements,
        strategy_profile="easy_solder",
        target_nets={"TARGET_A", "TARGET_OK"},
        fixed_routing=fixed_routing,
    )
    _assert_unique_route_ids(merged)

    # All preserved routes & preserved dedicated_pin TP must be 100% intact
    assert _snapshot_routes_for_nets(merged, {"TARGET_A", "TARGET_OK"}) == _snapshot_routes_for_nets(
        fixed_routing, {"TARGET_A", "TARGET_OK"}
    )
    tp_by_label = {tp.label: tp for tp in merged.test_point_pads}
    assert tp_by_label["TP_PRESERVED"] == preserved_tp
    assert "TP_NEW" in tp_by_label

    # Full 4-layer DRC must pass with zero shorts, zero hole_overload, zero solder_joint_overload,
    # zero jumper_flush_conflict, zero bottom_wire_stack_exceeded, zero bare_header_clearance_violation
    report = evaluate_candidate(doc, placements, merged, strategy_profile="easy_solder")
    hard_codes = {v.code for v in report.violations if v.severity == "error"}
    assert hard_codes == set(), f"Unexpected hard DRC errors: {[v.message for v in report.violations if v.severity == 'error']}"
    assert report.drc_passed is True
    assert report.software_solderable is True
    assert merged.unrouted_nets == []


def test_incremental_reroute_honors_preloaded_solder_attachment_cap() -> None:
    """When a pad already carries preserved attachments up to solder_joint_max_attachments, reroute must not overload it."""
    comps = [
        ComponentInstance(
            refdes="R1", value="10k", part_def_id="res_generic", footprint_id="axial_0.25w", polarity_verified=True
        ),
        ComponentInstance(
            refdes="R2", value="10k", part_def_id="res_generic", footprint_id="axial_0.25w", polarity_verified=True
        ),
        ComponentInstance(
            refdes="SW1", value="TACT", part_def_id="switch_tact", footprint_id="tact_switch_6x6", polarity_verified=True
        ),
    ]
    # SW1 has internal_shorted_pin_groups [["1", "2"], ["3", "4"]].
    # Connect TARGET to SW1.1 and R1.1; preload SW1.1 with 2 preserved wires so SW1.1 is at max_att=3 (1 lead + 2 wires),
    # forcing incremental reroute to connect via SW1's internally shorted twin pin SW1.2 without overloading SW1.1!
    nets = [
        NetDef(
            net_id="TARGET",
            name="TARGET",
            net_class="signal",
            verified_by_user=True,
            nodes=[
                NetNode(refdes="SW1", logical_pin="1"),
                NetNode(refdes="R1", logical_pin="1"),
            ],
        ),
        NetDef(
            net_id="PRE_A",
            name="PRE_A",
            net_class="signal",
            verified_by_user=True,
            nodes=[
                NetNode(refdes="R1", logical_pin="2"),
                NetNode(refdes="R2", logical_pin="2"),
            ],
        ),
        NetDef(
            net_id="PRE_B",
            name="PRE_B",
            net_class="signal",
            verified_by_user=True,
            nodes=[
                NetNode(refdes="SW1", logical_pin="3"),
                NetNode(refdes="R2", logical_pin="1"),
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
    board = get_board_preset("perf_5x7cm").model_copy(update={"solder_joint_max_attachments": 3})
    doc = ProjectDocument(
        project_id="att_cap_test",
        name="Attachment Cap Test",
        created_at="2027-01-02T00:00:00+00:00",
        updated_at="2027-01-02T00:00:00+00:00",
        board=board,
        netlist=netlist,
        parts=parts,
        footprints=footprints,
    )
    placements = [
        _make_pl(doc, "SW1", GridPoint(x=4, y=4), rotation=0),
        _make_pl(doc, "R1", GridPoint(x=10, y=4), rotation=0, variant_id="axial_flat_3"),
        _make_pl(doc, "R2", GridPoint(x=10, y=8), rotation=0, variant_id="axial_flat_3"),
    ]
    sw1_pl = placements[0]
    sw1_pin1 = sw1_pl.pin_grid_map["1"]
    sw1_pin2 = sw1_pl.pin_grid_map["2"]
    r1_pl = placements[1]
    r2_pl = placements[2]

    # Put 2 preserved OK wires on SW1.1 (pretend via a preserved net sharing SW1.1's pad? No, use a dummy preserved
    # wire on TARGET? Wait: preserved items must have net_id not in target_nets. Instead, put 2 preserved wires
    # ending at SW1.1 on a confirmed single_pad_bridge NetTie between TARGET and PRE_A, so SW1.1 legally has
    # 1 LeadTerminal + 2 preserved WireTerminals = 3 == max_att!)
    from perfpilot.models.netlist import NetTieDef

    doc.netlist.net_ties.append(
        NetTieDef(
            tie_id="tie_cap",
            connected_nets=["TARGET", "PRE_A"],
            implementation="single_pad_bridge",
            anchor_pad=sw1_pin1,
            confirmed_by_user=True,
        )
    )
    fixed_routing = RoutingSolution(
        bottom_insulated_wires=[
            BottomInsulatedWire(
                wire_id="ok_cap_1",
                net_id="PRE_A",
                start_pad=sw1_pin1,
                end_pad=r1_pl.pin_grid_map["2"],
                waypoints=[sw1_pin1, r1_pl.pin_grid_map["2"]],
                height_mm=0.55,
                length_mm=10.0,
            ),
            BottomInsulatedWire(
                wire_id="ok_cap_2",
                net_id="PRE_A",
                start_pad=sw1_pin1,
                end_pad=r2_pl.pin_grid_map["2"],
                waypoints=[sw1_pin1, r2_pl.pin_grid_map["2"]],
                height_mm=0.55,
                length_mm=10.0,
            ),
            BottomInsulatedWire(
                wire_id="ok_pre_b",
                net_id="PRE_B",
                start_pad=sw1_pl.pin_grid_map["3"],
                end_pad=r2_pl.pin_grid_map["1"],
                waypoints=[sw1_pl.pin_grid_map["3"], r2_pl.pin_grid_map["1"]],
                height_mm=0.55,
                length_mm=10.0,
            ),
        ],
    )

    merged = route_board(
        doc,
        placements,
        strategy_profile="easy_solder",
        target_nets={"TARGET"},
        fixed_routing=fixed_routing,
    )
    # SW1.1 was at 3/3 attachments -> incremental reroute must use SW1.2 (internally shorted) instead of overloading SW1.1
    sj_by_coord = {sj.coord: sj for sj in merged.solder_joints}
    assert len(sj_by_coord[sw1_pin1].attached_terminals) <= 3
    assert sw1_pin2 in sj_by_coord and len(sj_by_coord[sw1_pin2].attached_terminals) >= 2
    report = evaluate_candidate(doc, placements, merged, strategy_profile="easy_solder")
    overload_codes = [v.code for v in report.violations if v.code == "solder_joint_overload"]
    assert overload_codes == []
    assert report.drc_passed is True
    assert merged.unrouted_nets == []


# ---------------------------------------------------------------------------
# 4. edit_epoch 409 Conflict guards (stale epoch & concurrent edit during compute)
# ---------------------------------------------------------------------------


def test_stale_edit_epoch_returns_409_for_reroute_and_solve(tmp_path: Path) -> None:
    ws = _copy_ne555_workspace(tmp_path)
    with _running_server(ws) as (base_url, service):
        code, st0 = _request_json(
            base_url, "POST", "/api/project/open", {"rel_path": "projects/ne555_copy.perfproj.json"}
        )
        assert code == 200
        epoch0 = st0["edit_session"]["edit_epoch"]
        cands_before = [c["candidate_id"] for c in st0["candidates"]]

        # Stale expected_edit_epoch on POST /api/edit/reroute -> 409 Conflict
        code_r, err_r = _request_json(
            base_url,
            "POST",
            "/api/edit/reroute",
            {"mode": "unrouted_only", "expected_edit_epoch": epoch0 - 1},
        )
        assert code_r == 409
        assert err_r["code"] == "conflict"

        # Stale expected_edit_epoch on POST /api/solve -> 409 Conflict
        code_s, err_s = _request_json(
            base_url,
            "POST",
            "/api/solve",
            {"strategy_profile": "easy_solder", "timeout_sec": 3.0, "expected_edit_epoch": epoch0 + 99},
        )
        assert code_s == 409
        assert err_s["code"] == "conflict"

        code_st, st_after = _request_json(base_url, "GET", "/api/state")
        assert code_st == 200
        assert st_after["edit_session"]["edit_epoch"] == epoch0
        assert [c["candidate_id"] for c in st_after["candidates"]] == cands_before


def test_concurrent_edit_during_reroute_and_solve_triggers_409_without_overwrite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = _copy_ne555_workspace(tmp_path)
    with _running_server(ws) as (base_url, service):
        code, st0 = _request_json(
            base_url, "POST", "/api/project/open", {"rel_path": "projects/ne555_copy.perfproj.json"}
        )
        assert code == 200
        assert service._doc is not None
        epoch0 = st0["edit_session"]["edit_epoch"]
        first_refdes = st0["placements_overlay"][0]["refdes"]

        # --- Part A: concurrent lock edit during POST /api/edit/reroute ---
        orig_reroute = web_service_mod.apply_incremental_reroute
        entered = threading.Event()
        proceed = threading.Event()

        def _slow_reroute(*args: Any, **kwargs: Any) -> Any:
            entered.set()
            assert proceed.wait(timeout=5.0)
            return orig_reroute(*args, **kwargs)

        monkeypatch.setattr(web_service_mod, "apply_incremental_reroute", _slow_reroute)

        reroute_result: dict[str, Any] = {}

        def _run_reroute() -> None:
            c, body = _request_json(
                base_url,
                "POST",
                "/api/edit/reroute",
                {"mode": "unrouted_only", "expected_edit_epoch": epoch0},
            )
            reroute_result["code"] = c
            reroute_result["body"] = body

        t = threading.Thread(target=_run_reroute)
        t.start()
        assert entered.wait(timeout=5.0)

        # While reroute is computing outside lock, perform a concurrent lock edit!
        code_lock, st_lock = _request_json(
            base_url,
            "POST",
            "/api/edit/lock",
            {"refdes": first_refdes, "locked": True},
        )
        assert code_lock == 200
        assert st_lock["edit_session"]["edit_epoch"] == epoch0 + 1
        lock_cand_hash = st_lock["active_drc"]["candidate_content_hash"]

        proceed.set()
        t.join(timeout=10.0)
        assert reroute_result["code"] == 409
        assert reroute_result["body"]["code"] == "conflict"

        # State must still reflect the concurrent lock edit (not overwritten by reroute)
        code_chk, st_chk = _request_json(base_url, "GET", "/api/state")
        assert code_chk == 200
        assert st_chk["edit_session"]["edit_epoch"] == epoch0 + 1
        assert st_chk["active_drc"]["candidate_content_hash"] == lock_cand_hash
        assert any(lp["refdes"] == first_refdes for lp in st_chk["locked_placements"])

        # --- Part B: concurrent unlock edit during POST /api/solve (on gate-verified project) ---
        monkeypatch.setattr(web_service_mod, "apply_incremental_reroute", orig_reroute)
        # Ensure verification gate passes on the copied project so real solve_project executes cleanly
        with service._lock:
            assert service._doc is not None
            nl_v = service._doc.netlist.model_copy(deep=True)
            for c_v in nl_v.components:
                c_v.polarity_verified = True
            for n_v in nl_v.nets:
                n_v.verified_by_user = True
            nl_v.verification_checklist = VerificationChecklist(
                power_nets_checked=True,
                ic_pins_checked=True,
                polarity_checked=True,
                all_uncertains_resolved=True,
            )
            service._doc = service._doc.model_copy(update={"netlist": nl_v})

        orig_solve = web_service_mod.solve_project
        entered_s = threading.Event()
        proceed_s = threading.Event()
        epoch1 = st_chk["edit_session"]["edit_epoch"]
        cands_before_solve = [c["candidate_id"] for c in st_chk["candidates"]]

        def _slow_solve(*args: Any, **kwargs: Any) -> Any:
            entered_s.set()
            assert proceed_s.wait(timeout=5.0)
            return orig_solve(*args, **kwargs)

        monkeypatch.setattr(web_service_mod, "solve_project", _slow_solve)

        solve_result: dict[str, Any] = {}

        def _run_solve() -> None:
            c, body = _request_json(
                base_url,
                "POST",
                "/api/solve",
                {
                    "strategy_profile": "easy_solder",
                    "timeout_sec": 3.0,
                    "seed": 42,
                    "expected_edit_epoch": epoch1,
                },
            )
            solve_result["code"] = c
            solve_result["body"] = body

        ts = threading.Thread(target=_run_solve)
        ts.start()
        assert entered_s.wait(timeout=5.0)

        code_unlock, st_unlock = _request_json(
            base_url,
            "POST",
            "/api/edit/lock",
            {"refdes": first_refdes, "locked": False},
        )
        assert code_unlock == 200
        assert st_unlock["edit_session"]["edit_epoch"] == epoch1 + 1

        proceed_s.set()
        ts.join(timeout=15.0)
        assert solve_result["code"] == 409
        assert solve_result["body"]["code"] == "conflict"

        # Verify solve did NOT overwrite unlock or append a stale candidate
        code_chk2, st_chk2 = _request_json(base_url, "GET", "/api/state")
        assert code_chk2 == 200
        assert st_chk2["edit_session"]["edit_epoch"] == epoch1 + 1
        assert st_chk2["locked_placements"] == []
        assert [c["candidate_id"] for c in st_chk2["candidates"]] == cands_before_solve


# ---------------------------------------------------------------------------
# 5. Undo/Redo linkage with incremental reroute + _override_component_part session reset
# ---------------------------------------------------------------------------


def test_undo_redo_across_incremental_reroute_and_part_override_resets_session(
    tmp_path: Path,
) -> None:
    ws = _copy_ne555_workspace(tmp_path)
    with _running_server(ws) as (base_url, service):
        code, st0 = _request_json(
            base_url, "POST", "/api/project/open", {"rel_path": "projects/ne555_copy.perfproj.json"}
        )
        assert code == 200
        assert service._doc is not None

        refdes, new_origin = _find_valid_move_invalidating_nets(service._doc, min_broken_nets=2)

        # Step 1: move -> broken with ratsnest
        code, st_broken = _request_json(
            base_url,
            "POST",
            "/api/edit/component",
            {"refdes": refdes, "origin": {"x": new_origin.x, "y": new_origin.y}},
        )
        assert code == 200
        assert len(st_broken["ratsnest"]) >= 1
        assert st_broken["active_drc"]["software_solderable"] is False
        broken_hash = st_broken["active_drc"]["candidate_content_hash"]
        broken_ratsnest = st_broken["ratsnest"]

        # Step 2: incremental reroute -> connected & exportable
        code, st_fixed = _request_json(
            base_url,
            "POST",
            "/api/edit/reroute",
            {"mode": "unrouted_only", "timeout_sec": 10.0},
        )
        assert code == 200
        assert st_fixed["ratsnest"] == []
        assert st_fixed["active_drc"]["software_solderable"] is True
        fixed_hash = st_fixed["active_drc"]["candidate_content_hash"]
        assert fixed_hash != broken_hash

        # Step 3: Undo -> back to broken state with identical ratsnest & hash; 3D blocked
        code, st_undone = _request_json(base_url, "POST", "/api/edit/undo", {})
        assert code == 200
        assert st_undone["active_drc"]["candidate_content_hash"] == broken_hash
        assert st_undone["ratsnest"] == broken_ratsnest
        assert st_undone["active_drc"]["software_solderable"] is False
        code_3d, _ = _request_raw(base_url, "/api/preview/3d")
        assert code_3d == 422

        # Step 4: Redo -> back to rerouted exportable state with identical hash; 3D 200
        code, st_redone = _request_json(base_url, "POST", "/api/edit/redo", {})
        assert code == 200
        assert st_redone["active_drc"]["candidate_content_hash"] == fixed_hash
        assert st_redone["ratsnest"] == []
        assert st_redone["active_drc"]["software_solderable"] is True
        assert st_redone["edit_session"]["can_undo"] is True
        code_3d_ok, _ = _request_raw(base_url, "/api/preview/3d")
        assert code_3d_ok == 200

        # Step 5: _override_component_part clears candidates AND resets edit session
        res_comp = next(
            c for c in service._doc.netlist.components if c.part_def_id == "res_generic"
        )
        code_ov, st_ov = _request_json(
            base_url,
            "POST",
            "/api/review",
            {
                "action": "override_component_part",
                "refdes": res_comp.refdes,
                "part_def_id": "res_generic",
                "footprint_id": "axial_0.25w",
            },
        )
        assert code_ov == 200
        assert st_ov["candidates"] == []
        assert st_ov["edit_session"]["can_undo"] is False
        assert st_ov["edit_session"]["can_redo"] is False
        assert st_ov["edit_session"]["undo_depth"] == 0
        assert st_ov["edit_session"]["dirty"] is False


# ---------------------------------------------------------------------------
# 6. Lock component with non-empty pin_swap_map -> POST /api/solve(expected_edit_epoch)
# ---------------------------------------------------------------------------


def test_lock_swapped_component_then_solve_preserves_lock_and_appends_candidate(
    tmp_path: Path,
) -> None:
    """Lock a component with non-empty pin_swap_map, re-solve with expected_edit_epoch, and verify non-destructive append."""
    components = [
        ComponentInstance(
            refdes="U1", value="LM358", part_def_id="ic_lm358", footprint_id="dip_8_socket", polarity_verified=True
        ),
        ComponentInstance(
            refdes="R1", value="10k", part_def_id="res_generic", footprint_id="axial_0.25w", polarity_verified=True
        ),
        ComponentInstance(
            refdes="R2", value="10k", part_def_id="res_generic", footprint_id="axial_0.25w", polarity_verified=True
        ),
    ]
    nets = [
        NetDef(
            net_id="VCC",
            name="VCC",
            net_class="power",
            verified_by_user=True,
            nodes=[NetNode(refdes="U1", logical_pin="8"), NetNode(refdes="R1", logical_pin="1")],
        ),
        NetDef(
            net_id="GND",
            name="GND",
            net_class="ground",
            verified_by_user=True,
            nodes=[NetNode(refdes="U1", logical_pin="4"), NetNode(refdes="R2", logical_pin="2")],
        ),
        NetDef(
            net_id="IN_A",
            name="IN_A",
            net_class="signal",
            verified_by_user=True,
            nodes=[NetNode(refdes="U1", logical_pin="3"), NetNode(refdes="R1", logical_pin="2")],
        ),
        NetDef(
            net_id="OUT_A",
            name="OUT_A",
            net_class="signal",
            verified_by_user=True,
            nodes=[NetNode(refdes="U1", logical_pin="1"), NetNode(refdes="R2", logical_pin="1")],
        ),
    ]
    netlist = CanonicalNetlist(
        source_type="manual",
        components=components,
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
        project_id="lock_swap_solve_test",
        name="Lock Swap Solve Test",
        created_at="2027-01-02T00:00:00+00:00",
        updated_at="2027-01-02T00:00:00+00:00",
        board=get_board_preset("perf_5x7cm"),
        netlist=netlist,
        parts=parts,
        footprints=footprints,
    )
    proj_dir = tmp_path / "projects"
    proj_dir.mkdir(parents=True, exist_ok=True)
    proj_path = proj_dir / "lock_swap.perfproj.json"
    save_project(doc, proj_path, actor_id="test", operation_type="create", summary="seed")

    with _running_server(tmp_path) as (base_url, service):
        code, _ = _request_json(
            base_url, "POST", "/api/project/open", {"rel_path": "projects/lock_swap.perfproj.json"}
        )
        assert code == 200

        # Initial solve -> auto candidate 1
        code, st_solve1 = _request_json(
            base_url,
            "POST",
            "/api/solve",
            {"strategy_profile": "easy_solder", "timeout_sec": 6.0, "seed": 42},
        )
        assert code == 200
        auto_cand_id = st_solve1["active_candidate_id"]
        assert service._doc is not None
        auto_cand_snap = next(
            c for c in service._doc.candidates if c.candidate_id == auto_cand_id
        ).model_copy(deep=True)

        # Edit U1 to apply a non-empty op-amp channel pin_swap_map (1<->7, 2<->6, 3<->5) and lock it
        opamp_swap = {"1": "7", "2": "6", "3": "5", "5": "3", "6": "2", "7": "1"}
        code, st_swap = _request_json(
            base_url,
            "POST",
            "/api/edit/component",
            {"refdes": "U1", "pin_swap_map": opamp_swap},
        )
        assert code == 200
        edit_cand_id = st_swap["active_candidate_id"]
        assert edit_cand_id != auto_cand_id

        code, st_lock = _request_json(
            base_url,
            "POST",
            "/api/edit/lock",
            {"refdes": "U1", "locked": True},
        )
        assert code == 200
        u1_locked_overlay = next(
            pl for pl in st_lock["placements_overlay"] if pl["refdes"] == "U1"
        )
        assert u1_locked_overlay["is_locked"] is True
        assert u1_locked_overlay["pin_swap_map"] == normalize_pin_swap_map(opamp_swap)

        edit_cand_snap = next(
            c for c in service._doc.candidates if c.candidate_id == edit_cand_id
        ).model_copy(deep=True)
        epoch_before_resolve = st_lock["edit_session"]["edit_epoch"]

        # Re-solve with expected_edit_epoch -> must append new candidate, preserve auto & edit candidates, and keep U1 locked pose+pin_swap_map
        code, st_solve2 = _request_json(
            base_url,
            "POST",
            "/api/solve",
            {
                "strategy_profile": "easy_solder",
                "timeout_sec": 8.0,
                "seed": 77,
                "expected_edit_epoch": epoch_before_resolve,
            },
        )
        assert code == 200
        assert st_solve2["edit_session"]["edit_epoch"] == epoch_before_resolve + 1
        assert st_solve2["edit_session"]["dirty"] is True
        assert st_solve2["project"]["prototype_verified"] is False
        assert st_solve2["active_drc"]["software_solderable"] is True

        new_cand_id = st_solve2["active_candidate_id"]
        assert new_cand_id not in (auto_cand_id, edit_cand_id)
        cand_ids = [c["candidate_id"] for c in st_solve2["candidates"]]
        assert auto_cand_id in cand_ids
        assert edit_cand_id in cand_ids
        assert new_cand_id in cand_ids

        # Original auto & edit candidates must remain completely intact
        assert (
            next(c for c in service._doc.candidates if c.candidate_id == auto_cand_id).candidate_content_hash
            == auto_cand_snap.candidate_content_hash
        )
        assert (
            next(c for c in service._doc.candidates if c.candidate_id == edit_cand_id).candidate_content_hash
            == edit_cand_snap.candidate_content_hash
        )

        # New solved candidate must honor locked U1 origin, rotation, variant_id, and pin_swap_map
        u1_after = next(
            pl for pl in st_solve2["placements_overlay"] if pl["refdes"] == "U1"
        )
        assert u1_after["origin"] == u1_locked_overlay["origin"]
        assert u1_after["rotation"] == u1_locked_overlay["rotation"]
        assert u1_after["variant_id"] == u1_locked_overlay["variant_id"]
        assert u1_after["pin_swap_map"] == u1_locked_overlay["pin_swap_map"]
        assert u1_after["is_locked"] is True
