"""End-to-end HTTP tests for PerfPilot Stage 10A local visual web workbench."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import pytest

from perfpilot.benchmarks import get_benchmark_project
from perfpilot.solver import solve_project
from perfpilot.storage import save_project
from perfpilot.web.server import create_workbench_server

# --- Inlined KiCad review cases (positive & negative) ---

CASE_09_CONTROL = """(export (version "E")
      (components
        (comp (ref U1A) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref U1B) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref U1C) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref R1) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207))
        (comp (ref R2) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name VCC_5V) (node (ref U1C) (pin 8)) (node (ref R1) (pin 1)))
        (net (code 2) (name GND) (node (ref U1C) (pin 4)) (node (ref R2) (pin 2)))
        (net (code 3) (name SIG_IN) (node (ref U1A) (pin 3)) (node (ref R1) (pin 2)))
        (net (code 4) (name STAGE1_OUT) (node (ref U1A) (pin 1)) (node (ref U1A) (pin 2)) (node (ref U1B) (pin 5)))
        (net (code 5) (name STAGE2_OUT) (node (ref U1B) (pin 7)) (node (ref U1B) (pin 6)) (node (ref R2) (pin 1)))))
"""

CASE_03_SWITCH = """(export (version "E")
 (components (comp (ref BTN1) (value SW_Push) (libsource (lib Switch) (part SW_Push))) (comp (ref R1) (value 1k)))
 (nets (net (code 1) (name SIG) (node (ref BTN1) (pin 1)) (node (ref R1) (pin 1)))
       (net (code 2) (name GND) (node (ref BTN1) (pin 2)) (node (ref R1) (pin 2)))))
"""

CASE_06_DIODES = """(export (version "E")
 (components (comp (ref D1) (value SS14) (footprint Diode_SMD:D_SMA) (libsource (lib Device) (part D_Schottky)))
 (comp (ref D2) (value 1N4001) (footprint Diode_THT:D_DO-41_SOD81_P10.16mm_Horizontal)))
 (nets (net (code 1) (name VCC) (node (ref D1) (pin 1) (pinfunction K)) (node (ref D2) (pin 1) (pinfunction K)))
       (net (code 2) (name GND) (node (ref D1) (pin 2) (pinfunction A)) (node (ref D2) (pin 2) (pinfunction A)))))
"""

CASE_01_POWER = """(export (version "E")
      (components
        (comp (ref U1) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref U2) (value 74HC00) (footprint Package_DIP:DIP-14_W7.62mm))
        (comp (ref R1) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name SIG_A) (node (ref U1) (pin 3)) (node (ref U2) (pin 1)) (node (ref R1) (pin 1)))
        (net (code 2) (name SIG_B) (node (ref U1) (pin 1)) (node (ref U1) (pin 2)) (node (ref U2) (pin 2)) (node (ref U2) (pin 3)) (node (ref R1) (pin 2)))))
"""

CASE_02_CONFLICT = """(export (version "E")
      (components
        (comp (ref U1A) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref U1B) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref R1) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name NET_A) (node (ref U1A) (pin 1)) (node (ref R1) (pin 1)))
        (net (code 2) (name NET_B) (node (ref U1B) (pin 1)) (node (ref R1) (pin 2)))))
"""

CASE_07_VALUE_SYMBOL = """(export (version "E")
 (components (comp (ref U1) (value NE555) (libsource (lib Amplifier_Operational) (part LM358))) (comp (ref R1) (value 1k)))
 (nets (net (code 1) (name VCC) (node (ref U1) (pin 8)) (node (ref R1) (pin 1)))
       (net (code 2) (name GND) (node (ref U1) (pin 4)) (node (ref R1) (pin 2)))))
"""

CASE_08_MIXED_UNITS = """(export (version "E")
      (components
        (comp (ref U1A) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref U1B) (value NE555) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref U1C) (value LM358) (footprint Package_DIP:DIP-8_W7.62mm))
        (comp (ref R1) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207))
        (comp (ref R2) (value 10k) (footprint Resistor_THT:R_Axial_DIN0207)))
      (nets
        (net (code 1) (name VCC_5V) (node (ref U1C) (pin 8)) (node (ref R1) (pin 1)))
        (net (code 2) (name GND) (node (ref U1C) (pin 4)) (node (ref R2) (pin 2)))
        (net (code 3) (name SIG_IN) (node (ref U1A) (pin 3)) (node (ref R1) (pin 2)))
        (net (code 4) (name STAGE1_OUT) (node (ref U1A) (pin 1)) (node (ref U1A) (pin 2)) (node (ref U1B) (pin 5)))
        (net (code 5) (name STAGE2_OUT) (node (ref U1B) (pin 7)) (node (ref U1B) (pin 6)) (node (ref R2) (pin 1)))))
"""

CASE_04_FLOATING_SUPPLY = """(export (version "E")
 (components (comp (ref U1) (value LM358)) (comp (ref R1) (value 1k)))
 (nets (net (code 1) (name SIG) (node (ref U1) (pin 1)) (node (ref U1) (pin 2)) (node (ref R1) (pin 1)))
       (net (code 2) (name IN) (node (ref U1) (pin 3)) (node (ref R1) (pin 2)))
       (net (code 3) (name VCC) (node (ref U1) (pin 8)))
       (net (code 4) (name GND) (node (ref U1) (pin 4)))))
"""


# --- HTTP test helpers ---


@contextmanager
def running_workbench(
    workspace_root: Path,
    initial_project_path: Path | None = None,
) -> Iterator[str]:
    server, _svc = create_workbench_server(
        host="127.0.0.1",
        port=0,
        workspace_root=workspace_root,
        initial_project_path=initial_project_path,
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


def http_request(
    base_url: str,
    path: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(base_url + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers.items()), err.read()


def http_json(
    base_url: str,
    path: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    status, _headers, body = http_request(base_url, path, method=method, payload=payload)
    return status, json.loads(body.decode("utf-8"))


def complete_manual_review_excluding_external_supply(
    base_url: str, state: dict[str, Any]
) -> dict[str, Any]:
    """Explicitly check off every confirmable uncertain, polarity, power/ground net, and 3 checklist items."""
    cur = state
    for item in cur["uncertain_items"]:
        if item["can_confirm"] and not item["resolved"]:
            st, cur = http_json(
                base_url,
                "/api/review",
                method="POST",
                payload={
                    "action": "set_uncertain_resolved",
                    "item_id": item["item_id"],
                    "resolved": True,
                },
            )
            assert st == 200, cur

    for comp in cur["components"]:
        if comp["is_polarized"] and not comp["polarity_verified"]:
            st, cur = http_json(
                base_url,
                "/api/review",
                method="POST",
                payload={
                    "action": "set_component_polarity_verified",
                    "refdes": comp["refdes"],
                    "verified": True,
                },
            )
            assert st == 200, cur

    for net in cur["nets"]:
        if net["net_class"] in ("power", "ground") and not net["verified_by_user"]:
            st, cur = http_json(
                base_url,
                "/api/review",
                method="POST",
                payload={
                    "action": "set_net_verified",
                    "net_id": net["net_id"],
                    "verified": True,
                },
            )
            assert st == 200, cur

    for field in ("power_nets_checked", "ic_pins_checked", "polarity_checked"):
        st, cur = http_json(
            base_url,
            "/api/review",
            method="POST",
            payload={"action": "set_checklist_flag", "field": field, "value": True},
        )
        assert st == 200, cur

    return cur


# --- 1. Static assets zero external links + JS syntax ---


def test_static_assets_zero_external_links_and_js_syntax(tmp_path: Path) -> None:
    """All served HTML/CSS/JS assets have 0 http:// or https:// links, /favicon.ico returns 204, and JS syntax is valid."""
    with running_workbench(tmp_path) as base_url:
        fav_status, _fav_headers, fav_body = http_request(base_url, "/favicon.ico")
        assert fav_status == 204
        assert fav_body == b""

        for route in ("/", "/assets/styles.css", "/assets/app.js"):
            status, _headers, body = http_request(base_url, route)
            assert status == 200
            text = body.decode("utf-8")
            assert "http://" not in text.lower(), f"External http:// link found in {route}"
            assert "https://" not in text.lower(), f"External https:// link found in {route}"
            if route == "/":
                assert 'rel="icon"' in text
                assert "data:image/svg+xml" in text

    app_js = Path(__file__).resolve().parent.parent / "perfpilot" / "web" / "assets" / "app.js"
    assert app_js.is_file()
    if shutil.which("node"):
        proc = subprocess.run(
            ["node", "--check", str(app_js)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr


# --- 2. Normal KiCad flows (09-control, 03-switch, 06-diodes) ---


@pytest.mark.parametrize(
    ("filename", "net_text", "expected_bom_tokens"),
    [
        ("09-control.net", CASE_09_CONTROL, ["LM358"]),
        ("03-switch.net", CASE_03_SWITCH, ["SW_Push"]),
        ("06-diodes.net", CASE_06_DIODES, ["SS14", "1N4001", "替代模型", "SMD->直插转接/替代"]),
    ],
)
def test_normal_kicad_end_to_end_flow(
    tmp_path: Path,
    filename: str,
    net_text: str,
    expected_bom_tokens: list[str],
) -> None:
    """Import -> blocked gate -> manual item-by-item review -> solve -> SVG/3D -> save/reopen -> 5-file export."""
    with running_workbench(tmp_path) as base_url:
        st, state = http_json(
            base_url,
            "/api/import",
            method="POST",
            payload={
                "filename": filename,
                "content": net_text,
                "fmt": "kicad",
                "board_preset": "perf_5x7cm",
            },
        )
        assert st == 200, state
        assert state["has_project"] is True
        assert state["structural_errors"] == []
        assert state["gate_passed"] is False
        assert state["project"]["prototype_verified"] is False

        # Manual override of all_uncertains_resolved must be rejected (422)
        st_bad_cl, _ = http_json(
            base_url,
            "/api/review",
            method="POST",
            payload={
                "action": "set_checklist_flag",
                "field": "all_uncertains_resolved",
                "value": True,
            },
        )
        assert st_bad_cl == 422

        # Solve before manual review must be blocked (422)
        st_blocked, blk_payload = http_json(
            base_url,
            "/api/solve",
            method="POST",
            payload={"strategy_profile": "easy_solder", "timeout_sec": 10.0, "seed": 42},
        )
        assert st_blocked == 422
        assert blk_payload["code"] == "verification_gate_blocked"

        # Complete explicit per-item review
        state = complete_manual_review_excluding_external_supply(base_url, state)
        assert state["gate_passed"] is True

        # Solve succeeds cleanly
        st_solve, solved = http_json(
            base_url,
            "/api/solve",
            method="POST",
            payload={"strategy_profile": "easy_solder", "timeout_sec": 12.0, "seed": 42},
        )
        assert st_solve == 200, solved
        assert solved["active_drc"] is not None
        assert solved["active_drc"]["solderability_status"] == "pass_clean"
        assert solved["active_drc"]["software_solderable"] is True
        assert solved["project"]["prototype_verified"] is False

        # Front & Back SVG previews
        for view in ("front", "back"):
            st_svg, svg_data = http_json(base_url, f"/api/preview/svg?view={view}")
            assert st_svg == 200
            assert svg_data["diagnostic_only"] is False
            assert "<svg" in svg_data["svg"]
            assert svg_data["coord_mapping"]["mirrored"] is (view == "back")
            assert svg_data["coord_mapping"]["board_origin_x_mm"] > 0

        # Offline 3D HTML preview
        st_3d, _hdrs, html_3d_bytes = http_request(base_url, "/api/preview/3d")
        assert st_3d == 200
        html_3d = html_3d_bytes.decode("utf-8")
        assert "<html" in html_3d.lower()
        assert "three" in html_3d.lower()

        # Save project inside workspace projects/ and reopen via workspace API
        save_rel = f"projects/{Path(filename).stem}.perfproj.json"
        st_save, save_res = http_json(
            base_url,
            "/api/project/save",
            method="POST",
            payload={"rel_path": save_rel},
        )
        assert st_save == 200, save_res
        assert (tmp_path / save_rel).is_file()

        st_list, list_res = http_json(base_url, "/api/workspace/projects")
        assert st_list == 200
        assert any(p["rel_path"] == save_rel for p in list_res["projects"])

        st_open, reopened = http_json(
            base_url,
            "/api/project/open",
            method="POST",
            payload={"rel_path": save_rel},
        )
        assert st_open == 200
        assert reopened["project"]["saved_path"] == save_rel
        assert reopened["active_drc"]["software_solderable"] is True

        # Export all 5 formal manufacturing files
        st_exp, exp_res = http_json(
            base_url,
            "/api/export",
            method="POST",
            payload={"overwrite_policy": "versioned_filename"},
        )
        assert st_exp == 200, exp_res
        assert len(exp_res["files"]) == 5
        for fentry in exp_res["files"]:
            assert (tmp_path / fentry["rel_path"]).is_file()
            st_dl, _dl_hdrs, dl_bytes = http_request(base_url, fentry["download_url"])
            assert st_dl == 200
            assert len(dl_bytes) > 0

        bom_text = json.dumps(exp_res["bom_summary"], ensure_ascii=False)
        for token in expected_bom_tokens:
            assert token in bom_text, f"Missing expected BOM token {token!r} in {bom_text}"


# --- 3. Structural error negative cases all blocked ---


@pytest.mark.parametrize(
    ("filename", "net_text"),
    [
        ("01-power.net", CASE_01_POWER),
        ("02-conflict.net", CASE_02_CONFLICT),
        ("07-value-symbol.net", CASE_07_VALUE_SYMBOL),
        ("08-mixed-units.net", CASE_08_MIXED_UNITS),
    ],
)
def test_structural_error_negative_cases_fully_blocked(
    tmp_path: Path,
    filename: str,
    net_text: str,
) -> None:
    """Structural hard errors cannot be checked off, block solve (422), and block export (422, 0 files)."""
    with running_workbench(tmp_path) as base_url:
        st, state = http_json(
            base_url,
            "/api/import",
            method="POST",
            payload={"filename": filename, "content": net_text, "fmt": "kicad"},
        )
        assert st == 200, state
        assert len(state["structural_errors"]) >= 1
        assert state["gate_passed"] is False

        # Every structural uncertain item must be marked non-confirmable and rejected on API attempt
        struct_items = [u for u in state["uncertain_items"] if u["is_structural"]]
        for u in struct_items:
            assert u["can_confirm"] is False
            st_try, _ = http_json(
                base_url,
                "/api/review",
                method="POST",
                payload={
                    "action": "set_uncertain_resolved",
                    "item_id": u["item_id"],
                    "resolved": True,
                },
            )
            assert st_try == 422

        # Solve is blocked (422)
        st_solve, _ = http_json(
            base_url,
            "/api/solve",
            method="POST",
            payload={"strategy_profile": "easy_solder", "timeout_sec": 10.0, "seed": 42},
        )
        assert st_solve == 422

        # Even if a candidate is forcibly attached to a structural-error project, /api/export returns 422 and writes 0 files
        save_rel = f"projects/{Path(filename).stem}_forced.perfproj.json"
        st_save, _ = http_json(
            base_url,
            "/api/project/save",
            method="POST",
            payload={"rel_path": save_rel},
        )
        assert st_save == 200

        raw_proj = json.loads((tmp_path / save_rel).read_text(encoding="utf-8"))
        raw_proj["candidates"] = [
            {
                "candidate_id": "forced_cand_1",
                "candidate_revision": 1,
                "candidate_content_hash": "0" * 64,
                "strategy_profile": "easy_solder",
                "solve_status": "failed",
                "failure_reasons": [],
                "placements": [],
                "routing": {},
                "evaluation": {
                    "drc_passed": False,
                    "software_solderable": False,
                    "solderability_status": "blocked_invalid",
                    "rank_tier": "invalid",
                    "violations": [],
                    "sub_scores": {
                        "solderability": 0.0,
                        "signal_layout_score": 0.0,
                        "neatness": 0.0,
                        "compactness": 0.0,
                    },
                    "overall_score": None,
                },
            }
        ]
        raw_proj["active_candidate_id"] = "forced_cand_1"

        st_up, up_state = http_json(
            base_url,
            "/api/project/open-upload",
            method="POST",
            payload={
                "filename": f"{Path(filename).stem}_forced.perfproj.json",
                "content": json.dumps(raw_proj),
            },
        )
        assert st_up == 200, up_state
        assert len(up_state["structural_errors"]) >= 1

        st_exp, exp_err = http_json(
            base_url,
            "/api/export",
            method="POST",
            payload={"overwrite_policy": "versioned_filename"},
        )
        assert st_exp == 422
        assert exp_err["code"] == "export_blocked"

        exports_root = tmp_path / "exports"
        written_files = list(exports_root.rglob("*")) if exports_root.exists() else []
        assert [p for p in written_files if p.is_file()] == []


# --- 4. Floating supply negative & positive case (04-floating-supply) ---


def test_floating_supply_requires_explicit_external_supply_confirmation(tmp_path: Path) -> None:
    """04-floating-supply stays blocked until VCC & GND external_supply_confirmed are explicitly enabled."""
    with running_workbench(tmp_path) as base_url:
        st, state = http_json(
            base_url,
            "/api/import",
            method="POST",
            payload={
                "filename": "04-floating-supply.net",
                "content": CASE_04_FLOATING_SUPPLY,
                "fmt": "kicad",
            },
        )
        assert st == 200, state
        assert state["structural_errors"] == []

        # Floating supply uncertains cannot be directly checked off in uncertain_items
        floating_unc = [u for u in state["uncertain_items"] if u["is_floating_supply"]]
        assert len(floating_unc) >= 2
        for u in floating_unc:
            assert u["can_confirm"] is False
            st_direct, _ = http_json(
                base_url,
                "/api/review",
                method="POST",
                payload={
                    "action": "set_uncertain_resolved",
                    "item_id": u["item_id"],
                    "resolved": True,
                },
            )
            assert st_direct == 422

        # Regular manual review alone is NOT enough -> gate still fails (422)
        state = complete_manual_review_excluding_external_supply(base_url, state)
        assert state["gate_passed"] is False
        st_blk, _ = http_json(
            base_url,
            "/api/solve",
            method="POST",
            payload={"strategy_profile": "easy_solder", "timeout_sec": 10.0, "seed": 42},
        )
        assert st_blk == 422

        # Explicitly confirm VCC and GND external_supply_confirmed
        for net_id in ("VCC", "GND"):
            st_ext, state = http_json(
                base_url,
                "/api/review",
                method="POST",
                payload={
                    "action": "set_net_external_supply",
                    "net_id": net_id,
                    "confirmed": True,
                },
            )
            assert st_ext == 200, state

        assert state["gate_passed"] is True
        assert state["verification_checklist"]["all_uncertains_resolved"] is True

        # Solve & export all 5 files
        st_solve, solved = http_json(
            base_url,
            "/api/solve",
            method="POST",
            payload={"strategy_profile": "easy_solder", "timeout_sec": 12.0, "seed": 42},
        )
        assert st_solve == 200, solved
        assert solved["active_drc"]["software_solderable"] is True

        st_exp, exp_res = http_json(
            base_url,
            "/api/export",
            method="POST",
            payload={"overwrite_policy": "versioned_filename"},
        )
        assert st_exp == 200, exp_res
        assert len(exp_res["files"]) == 5


# --- 5. Blocked DRC project risk location & export blocking (T5) ---


def test_blocked_drc_project_diagnostic_svg_location_and_export_block(tmp_path: Path) -> None:
    """T5 locked-conflict project exposes DRC violation coordinates, diagnostic SVG, and blocks 3D/export."""
    t5_doc = get_benchmark_project("T5")
    t5_cand = solve_project(t5_doc, timeout_sec=10.0, confirm_verified=False)
    t5_with_cand = t5_doc.model_copy(
        update={
            "candidates": [t5_cand],
            "active_candidate_id": t5_cand.candidate_id,
        }
    )
    t5_path = tmp_path / "projects" / "t5_blocked.perfproj.json"
    save_project(t5_with_cand, t5_path, operation_type="test_seed", summary="Seed T5")

    with running_workbench(tmp_path) as base_url:
        st_open, state = http_json(
            base_url,
            "/api/project/open",
            method="POST",
            payload={"rel_path": "projects/t5_blocked.perfproj.json"},
        )
        assert st_open == 200, state
        drc = state["active_drc"]
        assert drc is not None
        assert drc["software_solderable"] is False
        assert len(drc["violations"]) >= 1

        located = [
            v
            for v in drc["violations"]
            if v["grid_labels"] and v["front_svg_coords_mm"] and v["back_svg_coords_mm"]
        ]
        assert len(located) >= 1

        # Diagnostic front & back SVG previews succeed with diagnostic_only=True
        for view in ("front", "back"):
            st_svg, svg_data = http_json(base_url, f"/api/preview/svg?view={view}")
            assert st_svg == 200
            assert svg_data["diagnostic_only"] is True
            assert "<svg" in svg_data["svg"]

        # 3D preview is blocked (422)
        st_3d, err_3d = http_json(base_url, "/api/preview/3d")
        assert st_3d == 422
        assert err_3d["code"] == "export_blocked"

        # Export is blocked (422) and writes 0 files
        st_exp, err_exp = http_json(
            base_url,
            "/api/export",
            method="POST",
            payload={"overwrite_policy": "versioned_filename"},
        )
        assert st_exp == 422
        assert err_exp["code"] == "export_blocked"

        exports_root = tmp_path / "exports"
        written_files = list(exports_root.rglob("*")) if exports_root.exists() else []
        assert [p for p in written_files if p.is_file()] == []


# --- 6. Security sandbox boundaries & CLI `web --help` ---


def test_sandbox_path_traversal_blocked_and_cli_web_help(tmp_path: Path) -> None:
    """Path traversal attempts return 400 on open/save/export routes; `python -m perfpilot web --help` exits 0."""
    outside_file = tmp_path / "outside.perfproj.json"
    outside_file.write_text("{}", encoding="utf-8")

    with running_workbench(tmp_path) as base_url:
        # Import a valid tiny project so save route actually reaches path validation
        st_imp, _ = http_json(
            base_url,
            "/api/import",
            method="POST",
            payload={"filename": "03-switch.net", "content": CASE_03_SWITCH, "fmt": "kicad"},
        )
        assert st_imp == 200

        bad_paths = [
            "../outside.perfproj.json",
            "projects/../../outside.perfproj.json",
            str(outside_file),
            "projects/.snapshots/snap.perfproj.json",
        ]
        for bad in bad_paths:
            st_open, _ = http_json(
                base_url, "/api/project/open", method="POST", payload={"rel_path": bad}
            )
            assert st_open == 400, f"Expected 400 for open {bad!r}, got {st_open}"

            st_save, _ = http_json(
                base_url, "/api/project/save", method="POST", payload={"rel_path": bad}
            )
            assert st_save == 400, f"Expected 400 for save {bad!r}, got {st_save}"

        for bad_export in (
            "/api/exports/../outside.perfproj.json",
            "/api/exports/..%2Foutside.perfproj.json",
            "/api/exports/%2e%2e/outside.perfproj.json",
        ):
            st_dl, _hdrs, _body = http_request(base_url, bad_export)
            assert st_dl == 400, f"Expected 400 for export download {bad_export!r}, got {st_dl}"

    proc = subprocess.run(
        [sys.executable, "-m", "perfpilot", "web", "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        check=False,
    )
    assert proc.returncode == 0
    assert "--host" in proc.stdout
    assert "--port" in proc.stdout
    assert "--workspace-root" in proc.stdout
