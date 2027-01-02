"""End-to-end HTTP and static-asset tests for Stage 10B-3 interactive 2D SVG workbench."""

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
from perfpilot.models.common import GridPoint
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
    rel_path = "projects/ne555_interactive_copy.perfproj.json"
    shutil.copy2(_FROZEN_NE555, tmp_path / rel_path)
    return tmp_path, rel_path


def _find_valid_shift_for_connected_part(project_path: Path) -> tuple[str, dict[str, int]]:
    """Locate a non-locked component and an in-bounds collision-free origin shift."""
    doc = load_project(project_path)
    cand = next(c for c in doc.candidates if c.candidate_id == doc.active_candidate_id)
    comp_by_ref = {c.refdes: c for c in doc.netlist.components}
    other_pins_by_ref = {pl.refdes: set(pl.pin_grid_map.values()) for pl in cand.placements}

    net_by_pin: dict[tuple[str, str], str] = {}
    for net in doc.netlist.nets:
        if net.net_status == "single_pin_floating" or len(net.nodes) < 2:
            continue
        for nd in net.nodes:
            net_by_pin[(nd.refdes, nd.logical_pin)] = net.net_id

    for pl in sorted(cand.placements, key=lambda p: len(p.pin_grid_map)):
        if pl.is_locked:
            continue
        connected_nets = {
            net_by_pin[(pl.refdes, lp)]
            for lp in pl.pin_grid_map
            if (pl.refdes, lp) in net_by_pin
        }
        if len(connected_nets) < 2:
            continue
        comp = comp_by_ref[pl.refdes]
        part_def = doc.parts[comp.part_def_id]
        fp_def = doc.footprints[comp.footprint_id]
        var = next(v for v in fp_def.mounting_variants if v.variant_id == pl.variant_id)
        other_holes = {
            pt for ref, pts in other_pins_by_ref.items() if ref != pl.refdes for pt in pts
        }
        other_bodies = [
            rect
            for other in cand.placements
            if other.refdes != pl.refdes
            for rect in other.occupied_body_rects_mm
        ]
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1), (2, 0), (-2, 0), (0, 2), (0, -2)):
            new_origin = GridPoint(x=pl.origin.x + dx, y=pl.origin.y + dy)
            if not gk.is_in_bounds(new_origin, doc.board):
                continue
            pins, bodies, _ = gk.compute_placement_geometry(
                var,
                new_origin,
                pl.rotation,
                doc.board,
                logical_pins=[p.logical_pin for p in part_def.pins],
                pin_swap_map=pl.pin_swap_map,
            )
            if not all(gk.is_in_bounds(pt, doc.board) for pt in pins.values()):
                continue
            if any(pt in other_holes for pt in pins.values()):
                continue
            if any(gk.rects_overlap(b1, b2) for b1 in bodies for b2 in other_bodies):
                continue
            if any(
                b.x_min < 0.0
                or b.y_min < 0.0
                or b.x_max > doc.board.board_size_mm.width_mm
                or b.y_max > doc.board.board_size_mm.height_mm
                for b in bodies
            ):
                continue
            return pl.refdes, {"x": new_origin.x, "y": new_origin.y}
    raise AssertionError("No legal component shift found on copied project")


def test_static_assets_include_editor_js_zero_external_links_and_dom_ids(tmp_path: Path) -> None:
    """All 4 static routes return 200 with zero http(s):// links, and index.html exposes core interactive IDs."""
    with _running_workbench(tmp_path) as base_url:
        routes = ("/", "/assets/styles.css", "/assets/app.js", "/assets/editor.js")
        texts: dict[str, str] = {}
        for route in routes:
            status, headers, body = _http_request(base_url, route)
            assert status == 200, f"{route} returned {status}"
            if route == "/assets/editor.js":
                assert "javascript" in headers.get("Content-Type", "").lower()
            text = body.decode("utf-8")
            assert "http://" not in text.lower(), f"External http:// found in {route}"
            assert "https://" not in text.lower(), f"External https:// found in {route}"
            texts[route] = text

        index_html = texts["/"]
        editor_script_pos = index_html.find('<script src="/assets/editor.js"></script>')
        app_script_pos = index_html.find('<script src="/assets/app.js"></script>')
        assert editor_script_pos != -1, "index.html missing /assets/editor.js script tag"
        assert app_script_pos != -1, "index.html missing /assets/app.js script tag"
        assert editor_script_pos < app_script_pos, "editor.js must load before app.js"

        required_dom_ids = (
            "btn-toggle-edit-mode",
            "edit-mode-banner",
            "chk-show-ratsnest",
            "ratsnest-count-badge",
            "btn-reroute-unrouted",
            "btn-reroute-full-keep",
            "btn-edit-undo",
            "btn-edit-redo",
            "btn-restore-source-cand",
            "selected-component-inspector",
            "btn-comp-rotate",
            "btn-comp-move-up",
            "btn-comp-move-down",
            "btn-comp-move-left",
            "btn-comp-move-right",
            "sel-comp-variant",
            "sel-comp-pin-swap",
            "btn-comp-toggle-lock",
            "badge-dirty",
        )
        for dom_id in required_dom_ids:
            assert f'id="{dom_id}"' in index_html, f"Missing required DOM id={dom_id!r} in index.html"

        assert "window.PerfPilotEditor" in texts["/assets/editor.js"] or "global.PerfPilotEditor" in texts["/assets/editor.js"]


def test_frontend_js_syntax_with_node_check() -> None:
    """Validate app.js and editor.js syntax via node --check."""
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node executable not available in PATH")

    for filename in ("app.js", "editor.js"):
        js_path = _ASSETS_DIR / filename
        assert js_path.is_file(), f"Missing {js_path}"
        proc = subprocess.run(
            [node_bin, "--check", str(js_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"node --check failed for {filename}: {proc.stderr}"


def test_semi_auto_workbench_full_http_flow(tmp_path: Path) -> None:
    """End-to-end HTTP flow: open -> move -> ratsnest/diag/422 -> reroute -> 3D/export -> lock+swap+solve -> undo/redo -> restore."""
    ws_root, rel_path = _copy_ne555_workspace(tmp_path)
    move_refdes, new_origin = _find_valid_shift_for_connected_part(ws_root / rel_path)
    exports_dir = ws_root / "exports"

    with _running_workbench(ws_root) as base_url:
        # 1. Open copied project
        st, st0 = _http_json(base_url, "/api/project/open", method="POST", payload={"rel_path": rel_path})
        assert st == 200, st0
        assert st0["has_project"] is True
        assert st0["project"]["prototype_verified"] is False
        assert st0["ratsnest"] == []
        assert st0["edit_session"]["dirty"] is False
        assert st0["edit_session"]["source_candidate_id"] is None
        orig_cand_id = st0["active_candidate_id"]
        orig_hash = st0["active_drc"]["candidate_content_hash"]
        assert orig_cand_id is not None

        # 2. Move component -> triggers ratsnest, diagnostic SVG, 422 on 3D & export with 0 files written
        st, st1 = _http_json(
            base_url,
            "/api/edit/component",
            method="POST",
            payload={"refdes": move_refdes, "origin": new_origin},
        )
        assert st == 200, st1
        assert st1["project"]["prototype_verified"] is False
        assert st1["edit_session"]["dirty"] is True
        assert st1["edit_session"]["can_undo"] is True
        assert st1["edit_session"]["source_candidate_id"] == orig_cand_id
        assert st1["active_candidate_id"] != orig_cand_id
        assert len(st1["ratsnest"]) >= 1

        svg_st, svg_payload = _http_json(
            base_url,
            f"/api/preview/svg?view=front&candidate_id={st1['active_candidate_id']}",
        )
        assert svg_st == 200, svg_payload
        assert svg_payload["diagnostic_only"] is True
        assert "board_origin_x_mm" in svg_payload["coord_mapping"]
        assert "board_origin_y_mm" in svg_payload["coord_mapping"]
        assert "pitch_mm" in svg_payload["coord_mapping"]

        st_3d_blocked, _h3d, _b3d = _http_request(
            base_url, f"/api/preview/3d?candidate_id={st1['active_candidate_id']}"
        )
        assert st_3d_blocked == 422

        st_exp_blocked, exp_err = _http_json(
            base_url,
            "/api/export",
            method="POST",
            payload={"overwrite_policy": "versioned_filename", "candidate_id": st1["active_candidate_id"]},
        )
        assert st_exp_blocked == 422, exp_err
        written_before = list(exports_dir.rglob("*")) if exports_dir.exists() else []
        assert [p for p in written_before if p.is_file()] == []

        # 3. Incremental reroute (unrouted_only) with expected_edit_epoch -> ratsnest=0, 3D 200, export 5 files
        epoch_before_reroute = st1["edit_session"]["edit_epoch"]
        st_conflict, conflict_body = _http_json(
            base_url,
            "/api/edit/reroute",
            method="POST",
            payload={
                "mode": "unrouted_only",
                "timeout_sec": 5.0,
                "expected_edit_epoch": epoch_before_reroute + 999,
            },
        )
        assert st_conflict == 409, conflict_body

        st, st2 = _http_json(
            base_url,
            "/api/edit/reroute",
            method="POST",
            payload={
                "mode": "unrouted_only",
                "timeout_sec": 5.0,
                "expected_edit_epoch": epoch_before_reroute,
            },
        )
        assert st == 200, st2
        assert st2["ratsnest"] == []
        assert st2["active_drc"]["software_solderable"] is True
        assert st2["project"]["prototype_verified"] is False

        st_3d_ok, _h3d_ok, b3d_ok = _http_request(
            base_url, f"/api/preview/3d?candidate_id={st2['active_candidate_id']}"
        )
        assert st_3d_ok == 200
        assert b"<html" in b3d_ok.lower() or b"<!doctype html" in b3d_ok.lower()

        st_exp_ok, exp_ok = _http_json(
            base_url,
            "/api/export",
            method="POST",
            payload={"overwrite_policy": "versioned_filename", "candidate_id": st2["active_candidate_id"]},
        )
        assert st_exp_ok == 200, exp_ok
        assert len(exp_ok["files"]) == 5
        for finfo in exp_ok["files"]:
            assert (ws_root / finfo["rel_path"]).is_file()

        # 4. Complete manual review gate explicitly (never bypassing confirm_verified=False),
        #    then select a component with a non-empty legal pin_swap_map, apply swap, lock it, and solve
        cur_state = st2
        for item in cur_state["uncertain_items"]:
            if item["can_confirm"] and not item["resolved"]:
                st, cur_state = _http_json(
                    base_url,
                    "/api/review",
                    method="POST",
                    payload={
                        "action": "set_uncertain_resolved",
                        "item_id": item["item_id"],
                        "resolved": True,
                    },
                )
                assert st == 200, cur_state
        for comp in cur_state["components"]:
            if comp["is_polarized"] and not comp["polarity_verified"]:
                st, cur_state = _http_json(
                    base_url,
                    "/api/review",
                    method="POST",
                    payload={
                        "action": "set_component_polarity_verified",
                        "refdes": comp["refdes"],
                        "verified": True,
                    },
                )
                assert st == 200, cur_state
        for net in cur_state["nets"]:
            if net["net_class"] in ("power", "ground") and not net["verified_by_user"]:
                st, cur_state = _http_json(
                    base_url,
                    "/api/review",
                    method="POST",
                    payload={
                        "action": "set_net_verified",
                        "net_id": net["net_id"],
                        "verified": True,
                    },
                )
                assert st == 200, cur_state
        for field in ("power_nets_checked", "ic_pins_checked", "polarity_checked"):
            st, cur_state = _http_json(
                base_url,
                "/api/review",
                method="POST",
                payload={"action": "set_checklist_flag", "field": field, "value": True},
            )
            assert st == 200, cur_state
        assert cur_state["gate_passed"] is True

        swap_pl = next(
            (
                pl
                for pl in cur_state["placements_overlay"]
                if not pl["is_locked"] and any(bool(sw) for sw in pl["available_pin_swaps"])
            ),
            None,
        )
        assert swap_pl is not None, "Expected at least one component with a non-empty legal pin_swap_map"
        non_empty_swap = next(sw for sw in swap_pl["available_pin_swaps"] if bool(sw))
        swap_refdes = swap_pl["refdes"]

        st, st3 = _http_json(
            base_url,
            "/api/edit/component",
            method="POST",
            payload={"refdes": swap_refdes, "pin_swap_map": non_empty_swap},
        )
        assert st == 200, st3

        st, st4 = _http_json(
            base_url,
            "/api/edit/lock",
            method="POST",
            payload={"refdes": swap_refdes, "locked": True},
        )
        assert st == 200, st4
        locked_pl_before = next(pl for pl in st4["placements_overlay"] if pl["refdes"] == swap_refdes)
        assert locked_pl_before["is_locked"] is True
        assert locked_pl_before["pin_swap_map"] == non_empty_swap

        # Solve with stale epoch -> 409; then with current epoch -> 200 and preserves locked pose + pin_swap_map
        cur_epoch = st4["edit_session"]["edit_epoch"]
        st_solve_409, solve_409_body = _http_json(
            base_url,
            "/api/solve",
            method="POST",
            payload={
                "strategy_profile": "easy_solder",
                "timeout_sec": 10.0,
                "seed": 42,
                "expected_edit_epoch": cur_epoch + 123,
            },
        )
        assert st_solve_409 == 409, solve_409_body

        st, st5 = _http_json(
            base_url,
            "/api/solve",
            method="POST",
            payload={
                "strategy_profile": "easy_solder",
                "timeout_sec": 12.0,
                "seed": 42,
                "expected_edit_epoch": cur_epoch,
            },
        )
        assert st == 200, st5
        assert st5["project"]["prototype_verified"] is False
        locked_pl_after = next(pl for pl in st5["placements_overlay"] if pl["refdes"] == swap_refdes)
        assert locked_pl_after["is_locked"] is True
        assert locked_pl_after["origin"] == locked_pl_before["origin"]
        assert locked_pl_after["rotation"] == locked_pl_before["rotation"]
        assert locked_pl_after["variant_id"] == locked_pl_before["variant_id"]
        assert locked_pl_after["pin_swap_map"] == non_empty_swap

        # 5. Undo / Redo check
        st, st_undo = _http_json(base_url, "/api/edit/undo", method="POST", payload={})
        assert st == 200, st_undo
        assert st_undo["edit_session"]["can_redo"] is True
        unlocked_check = next(pl for pl in st_undo["placements_overlay"] if pl["refdes"] == swap_refdes)
        assert unlocked_check["is_locked"] is False

        st, st_redo = _http_json(base_url, "/api/edit/redo", method="POST", payload={})
        assert st == 200, st_redo
        relocked_check = next(pl for pl in st_redo["placements_overlay"] if pl["refdes"] == swap_refdes)
        assert relocked_check["is_locked"] is True
        assert relocked_check["pin_swap_map"] == non_empty_swap

        # Save clears dirty flag (writing only inside tmp_path copy)
        st, save_res = _http_json(
            base_url,
            "/api/project/save",
            method="POST",
            payload={"rel_path": rel_path},
        )
        assert st == 200, save_res
        assert save_res["state"]["edit_session"]["dirty"] is False

        # 6. Restore original auto candidate via /api/candidate/select and verify lossless hash
        st, st_restored = _http_json(
            base_url,
            "/api/candidate/select",
            method="POST",
            payload={"candidate_id": orig_cand_id},
        )
        assert st == 200, st_restored
        assert st_restored["active_candidate_id"] == orig_cand_id
        assert st_restored["active_drc"]["candidate_content_hash"] == orig_hash
        assert st_restored["project"]["prototype_verified"] is False
