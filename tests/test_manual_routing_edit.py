"""End-to-end backend, HTTP API, DRC gate, Undo/Redo, persistence, and static asset tests for Stage 10B-4."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import pytest

from perfpilot import geometry_kernel as gk
from perfpilot.drc.grid_state import project_board_state
from perfpilot.models.common import GridPoint, RectMM
from perfpilot.models.layout import TestPointPad as TpPadModel
from perfpilot.solver.interactive_edit import (
    apply_add_manual_route,
    apply_delete_manual_route,
)
from perfpilot.storage import load_project
from perfpilot.web.server import create_workbench_server

_REPO_ROOT = Path(__file__).resolve().parent.parent
_ASSETS_DIR = _REPO_ROOT / "perfpilot" / "web" / "assets"
_FROZEN_NE555 = _REPO_ROOT / "projects" / "ne555_pwm_auto.perfproj.json"


@contextmanager
def _running_workbench(workspace_root: Path) -> Iterator[str]:
    server, _svc = create_workbench_server(
        host="127.0.0.1",
        port=0,
        workspace_root=workspace_root,
    )
    host, port = server.server_address[:2]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


def _http_request(
    base_url: str,
    path: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json; charset=utf-8"} if data is not None else {}
    req = urllib.request.Request(base_url + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30.0) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items()), exc.read()


def _http_json(
    base_url: str,
    path: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    status, _headers, raw = _http_request(base_url, path, method=method, payload=payload)
    return status, json.loads(raw.decode("utf-8"))


def _copy_ne555_workspace(tmp_path: Path) -> tuple[Path, str]:
    proj_dir = tmp_path / "projects"
    proj_dir.mkdir(parents=True, exist_ok=True)
    rel_path = "projects/ne555_manual_route_copy.perfproj.json"
    shutil.copy2(_FROZEN_NE555, tmp_path / rel_path)
    return tmp_path, rel_path


def _pick_disconnecting_bare_trace(project_path: Path) -> dict[str, Any]:
    """Find an existing BottomBareTrace whose deletion creates a ratsnest on its net."""
    doc = load_project(project_path)
    cand = next(c for c in doc.candidates if c.candidate_id == doc.active_candidate_id)
    for tr in cand.routing.bottom_bare_traces:
        res = apply_delete_manual_route(
            doc,
            route_type="bottom_bare",
            route_id=tr.trace_id,
        )
        if any(e["net_id"] == tr.net_id for e in res.ratsnest):
            return {
                "trace_id": tr.trace_id,
                "net_id": tr.net_id,
                "routing_method": tr.routing_method,
                "points": [{"x": p.x, "y": p.y} for p in tr.path_points],
            }
    raise AssertionError("Expected at least one bottom_bare trace whose removal creates a ratsnest")


def _find_wall_crossing_jumper_pair(project_path: Path) -> tuple[str, list[dict[str, int]]]:
    """Find two empty in-bounds holes whose straight segment intersects a non-adjustable component body."""
    doc = load_project(project_path)
    cand = next(c for c in doc.candidates if c.candidate_id == doc.active_candidate_id)
    state = project_board_state(
        doc.board,
        doc.netlist,
        doc.parts,
        doc.footprints,
        cand.placements,
        cand.routing,
    )
    comp_by_ref = {c.refdes: c for c in doc.netlist.components}
    non_adj_rects: list[RectMM] = []
    for pl in cand.placements:
        comp = comp_by_ref.get(pl.refdes)
        fp = doc.footprints.get(comp.footprint_id) if comp else None
        if fp is not None and fp.is_adjustable:
            continue
        non_adj_rects.extend(pl.occupied_body_rects_mm)

    forbidden = set(doc.board.mounting_holes) | set(state.hole_occupants.keys())
    empty_holes = [
        GridPoint(x=x, y=y)
        for y in range(doc.board.rows)
        for x in range(doc.board.cols)
        if GridPoint(x=x, y=y) not in forbidden
    ]
    net_id = next(
        n.net_id
        for n in doc.netlist.nets
        if n.net_status != "single_pin_floating" and len(n.nodes) >= 2
    )

    for a in empty_holes:
        am = gk.grid_to_mm(a, doc.board)
        for b in empty_holes:
            if a == b:
                continue
            bm = gk.grid_to_mm(b, doc.board)
            if any(gk.segment_intersects_rect_mm(am, bm, rect) for rect in non_adj_rects):
                return net_id, [{"x": a.x, "y": a.y}, {"x": b.x, "y": b.y}]
    raise AssertionError("Could not find a wall-crossing jumper pair on copied project")


def _find_clean_top_jumper_pair(project_path: Path) -> tuple[str, list[dict[str, int]]]:
    """Find a legal TopInsulatedJumper between two empty holes that keeps software_solderable=True."""
    doc = load_project(project_path)
    cand = next(c for c in doc.candidates if c.candidate_id == doc.active_candidate_id)
    state = project_board_state(
        doc.board,
        doc.netlist,
        doc.parts,
        doc.footprints,
        cand.placements,
        cand.routing,
    )
    forbidden = set(doc.board.mounting_holes) | set(state.hole_occupants.keys())
    # Prefer empty holes that do not touch foreign nets and stay clear of all component walls
    empty_holes = [
        GridPoint(x=x, y=y)
        for y in range(doc.board.rows)
        for x in range(doc.board.cols)
        if GridPoint(x=x, y=y) not in forbidden
    ]
    net_id = next(
        n.net_id
        for n in doc.netlist.nets
        if n.net_status != "single_pin_floating" and len(n.nodes) >= 2
    )

    # First try holes already on net_id bare traces (if any), then completely unused holes
    same_net_empty = [
        pt for pt in empty_holes if state.pad_nets.get(pt, set()) <= {net_id}
    ]
    for i, a in enumerate(same_net_empty):
        for b in same_net_empty[i + 1 :]:
            if abs(a.x - b.x) + abs(a.y - b.y) > 4:
                continue
            pts = [{"x": a.x, "y": a.y}, {"x": b.x, "y": b.y}]
            res = apply_add_manual_route(
                doc,
                route_type="top_insulated",
                net_id=net_id,
                points=pts,
            )
            cand_after = next(
                c for c in res.doc.candidates if c.candidate_id == res.candidate_id
            )
            if cand_after.evaluation.software_solderable:
                return net_id, pts
    raise AssertionError("Could not find a DRC-clean manual top_insulated jumper pair")


def test_delete_restore_bare_ok_and_top_jumper_routes_end_to_end(tmp_path: Path) -> None:
    """Delete bare trace -> ratsnest & 422 gate -> restore via bare, OK wire, and test legal top jumper -> export 5 files."""
    ws_root, rel_path = _copy_ne555_workspace(tmp_path)
    target = _pick_disconnecting_bare_trace(ws_root / rel_path)
    clean_jp_net, clean_jp_pts = _find_clean_top_jumper_pair(ws_root / rel_path)
    exports_dir = ws_root / "exports"

    with _running_workbench(ws_root) as base_url:
        st, st0 = _http_json(base_url, "/api/project/open", method="POST", payload={"rel_path": rel_path})
        assert st == 200, st0
        assert st0["project"]["prototype_verified"] is False
        assert st0["ratsnest"] == []
        assert len(st0["routes_overlay"]) >= 1

        # Verify routes_overlay mirror symmetry and required schema
        board_w = st0["project"]["board_width_mm"]
        for entry in st0["routes_overlay"]:
            assert set(entry.keys()) >= {
                "route_type",
                "route_id",
                "net_id",
                "routing_method",
                "points_grid",
                "front_mm",
                "back_mm",
            }
            assert len(entry["points_grid"]) == len(entry["front_mm"]) == len(entry["back_mm"])
            for fm, bm in zip(entry["front_mm"], entry["back_mm"], strict=True):
                assert abs((fm["x_mm"] + bm["x_mm"]) - board_w) < 0.01
                assert abs(fm["y_mm"] - bm["y_mm"]) < 0.01

        # 1. Delete an existing bottom_bare trace
        st, st_del = _http_json(
            base_url,
            "/api/edit/route/delete",
            method="POST",
            payload={"route_type": "bottom_bare", "route_id": target["trace_id"]},
        )
        assert st == 200, st_del
        assert any(e["net_id"] == target["net_id"] for e in st_del["ratsnest"])
        assert st_del["active_drc"]["software_solderable"] is False
        assert st_del["project"]["prototype_verified"] is False
        assert not any(
            r["route_type"] == "bottom_bare" and r["route_id"] == target["trace_id"]
            for r in st_del["routes_overlay"]
        )

        # 3D & export must be blocked with 422 and 0 files written
        st_3d_blk, _h3d, _b3d = _http_request(
            base_url, f"/api/preview/3d?candidate_id={st_del['active_candidate_id']}"
        )
        assert st_3d_blk == 422

        st_exp_blk, exp_blk = _http_json(
            base_url,
            "/api/export",
            method="POST",
            payload={"overwrite_policy": "versioned_filename", "candidate_id": st_del["active_candidate_id"]},
        )
        assert st_exp_blk == 422, exp_blk
        written_before = list(exports_dir.rglob("*")) if exports_dir.exists() else []
        assert [p for p in written_before if p.is_file()] == []

        # 2a. Restore connectivity with a bottom_insulated OK wire first, verify ratsnest=0 & DRC pass
        ok_pts = [target["points"][0], target["points"][-1]]
        st, st_ok = _http_json(
            base_url,
            "/api/edit/route/add",
            method="POST",
            payload={
                "route_type": "bottom_insulated",
                "net_id": target["net_id"],
                "points": ok_pts,
            },
        )
        assert st == 200, st_ok
        assert st_ok["ratsnest"] == []
        assert st_ok["active_drc"]["software_solderable"] is True
        added_ok = [r for r in st_ok["routes_overlay"] if r["route_type"] == "bottom_insulated"]
        assert len(added_ok) >= 1

        # Undo the OK wire to return to disconnected state
        st, st_undo_ok = _http_json(base_url, "/api/edit/undo", method="POST", payload={})
        assert st == 200, st_undo_ok
        assert any(e["net_id"] == target["net_id"] for e in st_undo_ok["ratsnest"])

        # 2b. Restore connectivity with a legal orthogonal bottom_bare trace
        st, st_bare = _http_json(
            base_url,
            "/api/edit/route/add",
            method="POST",
            payload={
                "route_type": "bottom_bare",
                "net_id": target["net_id"],
                "points": target["points"],
                "routing_method": target["routing_method"],
            },
        )
        assert st == 200, st_bare
        assert st_bare["ratsnest"] == []
        assert st_bare["active_drc"]["software_solderable"] is True

        # 2c. Also add a legal top_insulated jumper and verify DRC still passes
        st, st_jp = _http_json(
            base_url,
            "/api/edit/route/add",
            method="POST",
            payload={
                "route_type": "top_insulated",
                "net_id": clean_jp_net,
                "points": clean_jp_pts,
            },
        )
        assert st == 200, st_jp
        assert st_jp["ratsnest"] == []
        assert st_jp["active_drc"]["software_solderable"] is True
        assert any(r["route_type"] == "top_insulated" for r in st_jp["routes_overlay"])

        # 3D preview and formal 5-file export now succeed
        st_3d_ok, _h3d_ok, b3d_ok = _http_request(
            base_url, f"/api/preview/3d?candidate_id={st_jp['active_candidate_id']}"
        )
        assert st_3d_ok == 200
        assert b"<html" in b3d_ok.lower() or b"<!doctype html" in b3d_ok.lower()

        st_exp_ok, exp_ok = _http_json(
            base_url,
            "/api/export",
            method="POST",
            payload={"overwrite_policy": "versioned_filename", "candidate_id": st_jp["active_candidate_id"]},
        )
        assert st_exp_ok == 200, exp_ok
        assert len(exp_ok["files"]) == 5
        for finfo in exp_ok["files"]:
            assert (ws_root / finfo["rel_path"]).is_file()


def test_illegal_manual_routes_trigger_live_drc_blocking_errors(tmp_path: Path) -> None:
    """Wall-crossing top jumper -> jumper_flush_conflict; diagonal bare trace -> bare_non_orthogonal; both block 3D/export with 422."""
    ws_root, rel_path = _copy_ne555_workspace(tmp_path)
    wall_net, wall_pts = _find_wall_crossing_jumper_pair(ws_root / rel_path)
    exports_dir = ws_root / "exports"

    with _running_workbench(ws_root) as base_url:
        st, st0 = _http_json(base_url, "/api/project/open", method="POST", payload={"rel_path": rel_path})
        assert st == 200, st0

        # 1. Add top_insulated jumper crossing component body high wall
        st, st_wall = _http_json(
            base_url,
            "/api/edit/route/add",
            method="POST",
            payload={
                "route_type": "top_insulated",
                "net_id": wall_net,
                "points": wall_pts,
            },
        )
        assert st == 200, st_wall
        wall_codes = {v["code"] for v in st_wall["active_drc"]["violations"]}
        assert "jumper_flush_conflict" in wall_codes
        assert st_wall["active_drc"]["drc_passed"] is False
        assert st_wall["active_drc"]["software_solderable"] is False

        st_3d_1, _, _ = _http_request(
            base_url, f"/api/preview/3d?candidate_id={st_wall['active_candidate_id']}"
        )
        assert st_3d_1 == 422
        st_exp_1, _ = _http_json(
            base_url,
            "/api/export",
            method="POST",
            payload={"overwrite_policy": "versioned_filename", "candidate_id": st_wall["active_candidate_id"]},
        )
        assert st_exp_1 == 422

        # Undo wall-crossing jumper before testing diagonal bare trace
        st, _ = _http_json(base_url, "/api/edit/undo", method="POST", payload={})
        assert st == 200

        # 2. Add diagonal bottom_bare trace -> must NOT 500, must report bare_non_orthogonal and block 3D/export
        diag_pts = [{"x": 1, "y": 1}, {"x": 2, "y": 2}]
        st, st_diag = _http_json(
            base_url,
            "/api/edit/route/add",
            method="POST",
            payload={
                "route_type": "bottom_bare",
                "net_id": wall_net,
                "points": diag_pts,
                "routing_method": "tinned_copper_wire",
            },
        )
        assert st == 200, st_diag
        diag_codes = {v["code"] for v in st_diag["active_drc"]["violations"]}
        assert "bare_non_orthogonal" in diag_codes
        assert st_diag["active_drc"]["drc_passed"] is False
        assert st_diag["active_drc"]["software_solderable"] is False

        st_3d_2, _, _ = _http_request(
            base_url, f"/api/preview/3d?candidate_id={st_diag['active_candidate_id']}"
        )
        assert st_3d_2 == 422
        st_exp_2, _ = _http_json(
            base_url,
            "/api/export",
            method="POST",
            payload={"overwrite_policy": "versioned_filename", "candidate_id": st_diag["active_candidate_id"]},
        )
        assert st_exp_2 == 422
        written = list(exports_dir.rglob("*")) if exports_dir.exists() else []
        assert [p for p in written if p.is_file()] == []

        # 3. Unknown route_id deletion and invalid add params return 422
        st_missing, _ = _http_json(
            base_url,
            "/api/edit/route/delete",
            method="POST",
            payload={"route_type": "bottom_bare", "route_id": "tr_nonexistent_9999"},
        )
        assert st_missing == 422

        st_oob, _ = _http_json(
            base_url,
            "/api/edit/route/add",
            method="POST",
            payload={
                "route_type": "bottom_bare",
                "net_id": wall_net,
                "points": [{"x": -1, "y": 0}, {"x": 0, "y": 0}],
            },
        )
        assert st_oob == 422


def test_manual_route_undo_redo_restore_and_persistence_with_snapshots(tmp_path: Path) -> None:
    """Undo/Redo roundtrip, lossless source candidate restore, and save/reopen with .snapshots/ backup."""
    ws_root, rel_path = _copy_ne555_workspace(tmp_path)
    target = _pick_disconnecting_bare_trace(ws_root / rel_path)

    with _running_workbench(ws_root) as base_url:
        st, st0 = _http_json(base_url, "/api/project/open", method="POST", payload={"rel_path": rel_path})
        assert st == 200, st0
        orig_cand_id = st0["active_candidate_id"]
        orig_hash = st0["active_drc"]["candidate_content_hash"]
        orig_route_count = len(st0["routes_overlay"])

        # Delete bare trace
        st, st1 = _http_json(
            base_url,
            "/api/edit/route/delete",
            method="POST",
            payload={"route_type": "bottom_bare", "route_id": target["trace_id"]},
        )
        assert st == 200, st1
        assert len(st1["routes_overlay"]) == orig_route_count - 1
        assert st1["edit_session"]["can_undo"] is True
        assert st1["edit_session"]["dirty"] is True

        # Add manual OK wire to reconnect
        ok_pts = [target["points"][0], target["points"][-1]]
        st, st2 = _http_json(
            base_url,
            "/api/edit/route/add",
            method="POST",
            payload={
                "route_type": "bottom_insulated",
                "net_id": target["net_id"],
                "points": ok_pts,
            },
        )
        assert st == 200, st2
        edit_cand_id = st2["active_candidate_id"]
        edit_hash = st2["active_drc"]["candidate_content_hash"]
        assert edit_cand_id != orig_cand_id
        assert st2["ratsnest"] == []
        assert st2["active_drc"]["software_solderable"] is True
        assert st2["edit_session"]["undo_depth"] == 2
        added_ok_ids = {
            r["route_id"] for r in st2["routes_overlay"] if r["route_type"] == "bottom_insulated"
        }
        assert len(added_ok_ids) >= 1

        # Undo 1 (removes added OK wire) -> disconnected again
        st, st_u1 = _http_json(base_url, "/api/edit/undo", method="POST", payload={})
        assert st == 200, st_u1
        assert any(e["net_id"] == target["net_id"] for e in st_u1["ratsnest"])
        assert st_u1["edit_session"]["can_redo"] is True

        # Undo 2 (restores deleted bare trace and original auto candidate)
        st, st_u2 = _http_json(base_url, "/api/edit/undo", method="POST", payload={})
        assert st == 200, st_u2
        assert st_u2["active_candidate_id"] == orig_cand_id
        assert st_u2["active_drc"]["candidate_content_hash"] == orig_hash
        assert st_u2["ratsnest"] == []

        # Redo x2 back to manual OK wire state
        st, st_r1 = _http_json(base_url, "/api/edit/redo", method="POST", payload={})
        assert st == 200, st_r1
        assert any(e["net_id"] == target["net_id"] for e in st_r1["ratsnest"])

        st, st_r2 = _http_json(base_url, "/api/edit/redo", method="POST", payload={})
        assert st == 200, st_r2
        assert st_r2["active_candidate_id"] == edit_cand_id
        assert st_r2["active_drc"]["candidate_content_hash"] == edit_hash
        assert st_r2["ratsnest"] == []

        # Explicit save -> .snapshots/ backup created, dirty cleared
        st, save_res = _http_json(
            base_url,
            "/api/project/save",
            method="POST",
            payload={"rel_path": rel_path},
        )
        assert st == 200, save_res
        assert save_res["state"]["edit_session"]["dirty"] is False
        snap_dir = ws_root / "projects" / ".snapshots"
        assert snap_dir.is_dir()
        snap_files = [p for p in snap_dir.iterdir() if p.is_file()]
        assert len(snap_files) >= 1

        # Reopen saved project -> edit candidate, manual OK wire, and lossless original candidate all preserved
        st, st_reopen = _http_json(
            base_url,
            "/api/project/open",
            method="POST",
            payload={"rel_path": rel_path},
        )
        assert st == 200, st_reopen
        assert st_reopen["project"]["prototype_verified"] is False
        assert st_reopen["active_candidate_id"] == edit_cand_id
        assert st_reopen["active_drc"]["candidate_content_hash"] == edit_hash
        reopen_ok_ids = {
            r["route_id"]
            for r in st_reopen["routes_overlay"]
            if r["route_type"] == "bottom_insulated"
        }
        assert added_ok_ids <= reopen_ok_ids

        # Switch back to original auto candidate and verify lossless hash
        st, st_orig = _http_json(
            base_url,
            "/api/candidate/select",
            method="POST",
            payload={"candidate_id": orig_cand_id},
        )
        assert st == 200, st_orig
        assert st_orig["active_candidate_id"] == orig_cand_id
        assert st_orig["active_drc"]["candidate_content_hash"] == orig_hash
        assert st_orig["project"]["prototype_verified"] is False


def test_deleting_bare_trace_drops_invalid_test_point_and_preserves_valid_ones() -> None:
    """Deleting a bare trace removes TestPointPads that lose pad net ownership while preserving valid ones."""
    doc = load_project(_FROZEN_NE555)
    cand = next(c for c in doc.candidates if c.candidate_id == doc.active_candidate_id)

    # Pick a bare trace that covers an intermediate non-pin pad exclusively for its net
    pin_holes = {pt for pl in cand.placements for pt in pl.pin_grid_map.values()}
    chosen_tr = None
    chosen_pad = None
    for tr in cand.routing.bottom_bare_traces:
        exp = gk.expand_ortho_grid_path(tr.path_points)
        other_pads = {
            pt
            for other in cand.routing.bottom_bare_traces
            if other.trace_id != tr.trace_id
            for pt in gk.expand_ortho_grid_path(other.path_points)
        }
        for pt in exp:
            if pt not in pin_holes and pt not in other_pads:
                chosen_tr = tr
                chosen_pad = pt
                break
        if chosen_tr is not None:
            break

    assert chosen_tr is not None and chosen_pad is not None
    # Also pick a valid pin pad for another TestPointPad that must survive deletion
    valid_pin_pad = None
    valid_pin_net = None
    for net in doc.netlist.nets:
        if net.net_id != chosen_tr.net_id and net.nodes:
            nd = net.nodes[0]
            pl = next(p for p in cand.placements if p.refdes == nd.refdes)
            valid_pin_pad = pl.pin_grid_map[nd.logical_pin]
            valid_pin_net = net.net_id
            break
    assert valid_pin_pad is not None and valid_pin_net is not None

    tp_drop = TpPadModel(
        net_id=chosen_tr.net_id,
        label="TP_DROP",
        pad=chosen_pad,
        realization_mode="probe_existing_pad",
    )
    tp_keep = TpPadModel(
        net_id=valid_pin_net,
        label="TP_KEEP",
        pad=valid_pin_pad,
        realization_mode="probe_existing_pad",
    )
    patched_routing = cand.routing.model_copy(
        update={"test_point_pads": [*cand.routing.test_point_pads, tp_drop, tp_keep]}
    )
    patched_cand = cand.model_copy(update={"routing": patched_routing})
    patched_doc = doc.model_copy(
        update={
            "candidates": [
                patched_cand if c.candidate_id == cand.candidate_id else c
                for c in doc.candidates
            ]
        }
    )

    res = apply_delete_manual_route(
        patched_doc,
        route_type="bottom_bare",
        route_id=chosen_tr.trace_id,
    )
    assert "TP_DROP" in res.invalid_test_points
    new_cand = next(c for c in res.doc.candidates if c.candidate_id == res.candidate_id)
    remaining_labels = {tp.label for tp in new_cand.routing.test_point_pads}
    assert "TP_DROP" not in remaining_labels
    assert "TP_KEEP" in remaining_labels


def test_manual_routing_static_assets_dom_ids_zero_external_links_and_node_check(
    tmp_path: Path,
) -> None:
    """Static assets remain 0 http(s)://, expose all new 10B-4 DOM IDs, and pass node --check."""
    with _running_workbench(tmp_path) as base_url:
        routes = ("/", "/assets/styles.css", "/assets/app.js", "/assets/editor.js")
        texts: dict[str, str] = {}
        for route in routes:
            status, _headers, body = _http_request(base_url, route)
            assert status == 200, f"{route} returned {status}"
            text = body.decode("utf-8")
            assert "http://" not in text.lower(), f"External http:// found in {route}"
            assert "https://" not in text.lower(), f"External https:// found in {route}"
            texts[route] = text

        index_html = texts["/"]
        required_new_ids = (
            "btn-tool-component",
            "btn-tool-delete-route",
            "btn-tool-draw-route",
            "route-draw-controls",
            "sel-route-net",
            "sel-route-type",
            "btn-route-commit",
            "btn-route-pop-point",
            "btn-route-cancel",
        )
        for dom_id in required_new_ids:
            assert f'id="{dom_id}"' in index_html, f"Missing DOM id={dom_id!r} in index.html"

        assert "interactive-routes-overlay" in texts["/assets/editor.js"]
        assert "route-draft-overlay" in texts["/assets/editor.js"]
        assert "/api/edit/route/add" in texts["/assets/app.js"]
        assert "/api/edit/route/delete" in texts["/assets/app.js"]

    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node executable not available in PATH")
    for filename in ("app.js", "editor.js"):
        js_path = _ASSETS_DIR / filename
        proc = subprocess.run(
            [node_bin, "--check", str(js_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"node --check failed for {filename}: {proc.stderr}"
