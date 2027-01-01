"""Stage 5 tests: Typer CLI end-to-end flows (import, benchmark, solve, drc, export, verify, migrate, rollback)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from typer.testing import CliRunner

from perfpilot.cli import app
from perfpilot.storage import load_project

runner = CliRunner()


def test_cli_help_subprocess_smoke() -> None:
    """Verify `python -m perfpilot --help` runs cleanly in a subprocess."""
    proc = subprocess.run(
        [sys.executable, "-m", "perfpilot", "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        check=False,
    )
    assert proc.returncode == 0
    for cmd in ("import", "benchmark", "solve", "drc", "export", "migrate", "rollback", "verify"):
        assert cmd in proc.stdout


def test_cli_benchmark_solve_drc_export_verify_flow(tmp_path: Path) -> None:
    """End-to-end CLI flow on T1: benchmark -> solve -> drc -> export -> verify -> rollback."""
    proj_file = tmp_path / "t1.perfproj.json"

    r_bench = runner.invoke(app, ["benchmark", "T1", "-o", str(proj_file)])
    assert r_bench.exit_code == 0, r_bench.output

    r_solve = runner.invoke(app, ["solve", str(proj_file)])
    assert r_solve.exit_code == 0, r_solve.output
    assert "solve_status=success" in r_solve.output

    r_drc = runner.invoke(app, ["drc", str(proj_file)])
    assert r_drc.exit_code == 0, r_drc.output
    assert "software_solderable=True" in r_drc.output

    r_export = runner.invoke(app, ["export", str(proj_file), "-w", str(tmp_path)])
    assert r_export.exit_code == 0, r_export.output

    export_dir = tmp_path / "exports" / "bench-t1"
    assert (export_dir / "front_top_1to1.svg").exists()
    assert (export_dir / "back_mirror_1to1.svg").exists()
    assert (export_dir / "soldering_guide.md").exists()
    assert (export_dir / "soldering_guide.json").exists()

    r_verify = runner.invoke(
        app,
        [
            "verify",
            str(proj_file),
            "--verified-by",
            "cli_tester",
            "--continuity-passed",
            "--power-on-passed",
            "--prototype-verified",
        ],
    )
    assert r_verify.exit_code == 0, r_verify.output
    loaded = load_project(proj_file)
    assert loaded.candidates[0].prototype_verification is not None
    assert loaded.candidates[0].prototype_verification.prototype_verified is True

    # Rollback to earlier snapshot
    snap_id = loaded.audit_log[-1].snapshot_id
    assert snap_id is not None
    r_rb = runner.invoke(app, ["rollback", str(proj_file), "--snapshot-id", snap_id])
    assert r_rb.exit_code == 0, r_rb.output
    rolled = load_project(proj_file)
    assert rolled.candidates[0].prototype_verification is None


def test_cli_import_verification_gate_and_t5_export_blocked(tmp_path: Path) -> None:
    """Unverified import blocks solve; --confirm-verified unblocks; T5 export is hard-blocked."""
    net_json = tmp_path / "mini.json"
    net_json.write_text(
        json.dumps(
            {
                "components": [
                    {
                        "refdes": "R1",
                        "part_def_id": "res_generic",
                        "footprint_id": "axial_0.25w",
                        "value": "1k",
                    },
                    {
                        "refdes": "D1",
                        "part_def_id": "led_generic",
                        "footprint_id": "led_5mm",
                        "value": "RED",
                    },
                ],
                "nets": [
                    {
                        "net_id": "VCC",
                        "name": "VCC",
                        "nodes": [{"refdes": "R1", "logical_pin": "1"}],
                    },
                    {
                        "net_id": "LED_A",
                        "name": "LED_A",
                        "nodes": [
                            {"refdes": "R1", "logical_pin": "2"},
                            {"refdes": "D1", "logical_pin": "1"},
                        ],
                    },
                    {
                        "net_id": "GND",
                        "name": "GND",
                        "nodes": [{"refdes": "D1", "logical_pin": "2"}],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    proj_unverified = tmp_path / "unverified.perfproj.json"
    r_imp = runner.invoke(app, ["import", str(net_json), "-o", str(proj_unverified)])
    assert r_imp.exit_code == 0, r_imp.output

    # Solve without --confirm-verified fails gate
    r_solve_blocked = runner.invoke(app, ["solve", str(proj_unverified)])
    assert r_solve_blocked.exit_code == 2

    # Solve with --confirm-verified succeeds
    r_solve_ok = runner.invoke(app, ["solve", str(proj_unverified), "--confirm-verified"])
    assert r_solve_ok.exit_code == 0, r_solve_ok.output

    # T5 export is blocked by hard-gated DRC
    t5_file = tmp_path / "t5.perfproj.json"
    assert runner.invoke(app, ["benchmark", "T5", "-o", str(t5_file)]).exit_code == 0
    assert runner.invoke(app, ["solve", str(t5_file)]).exit_code == 0
    r_t5_export = runner.invoke(app, ["export", str(t5_file), "-w", str(tmp_path)])
    assert r_t5_export.exit_code == 2


def test_cli_export_3d_flags_and_preview_3d_command(tmp_path: Path, monkeypatch) -> None:
    """CLI export respects --include-3d/--no-3d, and preview-3d respects gate, sandbox, and --open."""
    import perfpilot.cli as cli_mod

    opened_urls: list[str] = []
    monkeypatch.setattr(cli_mod.webbrowser, "open", lambda url: opened_urls.append(url) or True)

    proj_file = tmp_path / "t1.perfproj.json"
    assert runner.invoke(app, ["benchmark", "T1", "-o", str(proj_file)]).exit_code == 0
    assert runner.invoke(app, ["solve", str(proj_file)]).exit_code == 0

    ws_no3d = tmp_path / "ws_no3d"
    r_no3d = runner.invoke(app, ["export", str(proj_file), "-w", str(ws_no3d), "--no-3d"])
    assert r_no3d.exit_code == 0, r_no3d.output
    assert not (ws_no3d / "exports" / "bench-t1" / "board_3d.html").exists()

    ws_with3d = tmp_path / "ws_with3d"
    r_with3d = runner.invoke(app, ["export", str(proj_file), "-w", str(ws_with3d), "--include-3d"])
    assert r_with3d.exit_code == 0, r_with3d.output
    board_html = ws_with3d / "exports" / "bench-t1" / "board_3d.html"
    assert board_html.exists()
    assert "board_3d.html" in r_with3d.output

    # preview-3d without --open does NOT invoke webbrowser.open
    ws_prev = tmp_path / "ws_prev"
    r_prev = runner.invoke(app, ["preview-3d", str(proj_file), "-w", str(ws_prev)])
    assert r_prev.exit_code == 0, r_prev.output
    prev_html = ws_prev / "exports" / "bench-t1" / "board_3d.html"
    assert prev_html.exists()
    assert opened_urls == []

    # preview-3d with --open invokes webbrowser.open with file URI
    r_prev_open = runner.invoke(
        app,
        [
            "preview-3d",
            str(proj_file),
            "-w",
            str(ws_prev),
            "--overwrite-policy",
            "overwrite_within_export_dir",
            "--open",
        ],
    )
    assert r_prev_open.exit_code == 0, r_prev_open.output
    assert len(opened_urls) == 1
    assert opened_urls[0].startswith("file:")
    assert opened_urls[0].endswith("board_3d.html")

    # T5 preview-3d is hard-blocked
    t5_file = tmp_path / "t5_prev.perfproj.json"
    assert runner.invoke(app, ["benchmark", "T5", "-o", str(t5_file)]).exit_code == 0
    assert runner.invoke(app, ["solve", str(t5_file)]).exit_code == 0
    r_t5_prev = runner.invoke(app, ["preview-3d", str(t5_file), "-w", str(tmp_path)])
    assert r_t5_prev.exit_code == 2


def test_cli_verify_no_default_pass_and_partial_or_blocked_records(tmp_path: Path) -> None:
    """CLI verify never writes pass by default, supports partial/failed records, binds hash/DRC, and blocks invalid DRC."""
    proj_file = tmp_path / "t1_verify.perfproj.json"
    assert runner.invoke(app, ["benchmark", "T1", "-o", str(proj_file)]).exit_code == 0
    assert runner.invoke(app, ["solve", str(proj_file)]).exit_code == 0
    rev_before = load_project(proj_file).revision

    # 1. Bare `verify <proj>` fails without modifying the project
    r_bare = runner.invoke(app, ["verify", str(proj_file)])
    assert r_bare.exit_code == 2
    loaded = load_project(proj_file)
    assert loaded.revision == rev_before
    assert loaded.candidates[0].prototype_verification is None

    # 2. `--verified-by` alone with no measurements/notes fails without modifying the project
    r_no_meas = runner.invoke(app, ["verify", str(proj_file), "--verified-by", "alice"])
    assert r_no_meas.exit_code == 2
    assert load_project(proj_file).candidates[0].prototype_verification is None

    # 3. Partial measurement defaults prototype_verified=False and binds hash & DRC snapshot
    r_partial = runner.invoke(
        app,
        ["verify", str(proj_file), "--verified-by", "alice", "--continuity-passed"],
    )
    assert r_partial.exit_code == 0, r_partial.output
    p_after_partial = load_project(proj_file)
    pv = p_after_partial.candidates[0].prototype_verification
    assert pv is not None
    assert pv.prototype_verified is False
    assert pv.continuity_passed is True
    assert pv.power_on_passed is None
    assert pv.verified_by == "alice"
    assert pv.candidate_content_hash == p_after_partial.candidates[0].candidate_content_hash
    assert pv.drc_status_at_verification == "pass_clean"

    # 4. Failed measurement appends to history and stays prototype_verified=False
    r_fail = runner.invoke(
        app,
        [
            "verify",
            str(proj_file),
            "--verified-by",
            "alice",
            "--continuity-passed",
            "--power-on-failed",
            "--notes",
            "No LED output",
        ],
    )
    assert r_fail.exit_code == 0, r_fail.output
    p_after_fail = load_project(proj_file)
    assert len(p_after_fail.candidates[0].prototype_verification_history) == 2
    assert p_after_fail.candidates[0].prototype_verification is not None
    assert p_after_fail.candidates[0].prototype_verification.prototype_verified is False
    assert p_after_fail.candidates[0].prototype_verification.power_on_passed is False

    # 5. Blocked T5 cannot be marked --prototype-verified, but can record a non-verified failure note
    t5_file = tmp_path / "t5_verify.perfproj.json"
    assert runner.invoke(app, ["benchmark", "T5", "-o", str(t5_file)]).exit_code == 0
    assert runner.invoke(app, ["solve", str(t5_file)]).exit_code == 0
    r_t5_pass = runner.invoke(
        app,
        [
            "verify",
            str(t5_file),
            "--verified-by",
            "alice",
            "--continuity-passed",
            "--power-on-passed",
            "--prototype-verified",
        ],
    )
    assert r_t5_pass.exit_code == 2
    assert load_project(t5_file).candidates[0].prototype_verification is None

    r_t5_note = runner.invoke(
        app,
        [
            "verify",
            str(t5_file),
            "--verified-by",
            "alice",
            "--continuity-failed",
            "--notes",
            "Historical bench check failed",
        ],
    )
    assert r_t5_note.exit_code == 0, r_t5_note.output
    t5_pv = load_project(t5_file).candidates[0].prototype_verification
    assert t5_pv is not None
    assert t5_pv.prototype_verified is False
    assert t5_pv.drc_status_at_verification == "blocked_invalid"


def test_cli_import_splits_bare_headers_by_default_and_supports_mated_plug(tmp_path: Path) -> None:
    """CLI import auto-splits mixed bare headers by default; --no-split blocks in DRC; --mated-plug exempts."""
    netlist_file = tmp_path / "hdr.netlist.json"
    netlist_file.write_text(
        json.dumps(
            {
                "source_type": "manual",
                "components": [
                    {"refdes": "J_PWR", "part_def_id": "conn_header_2p", "footprint_id": "header_1x2", "value": "5V", "role_hint": "connector"},
                    {"refdes": "R1", "part_def_id": "res_generic", "footprint_id": "axial_0.25w", "value": "1k"},
                    {"refdes": "D1", "part_def_id": "led_generic", "footprint_id": "led_5mm", "value": "RED"},
                ],
                "nets": [
                    {"net_id": "VCC", "name": "VCC", "net_class": "power", "nodes": [{"refdes": "J_PWR", "logical_pin": "1"}, {"refdes": "R1", "logical_pin": "1"}]},
                    {"net_id": "LED_A", "name": "LED_A", "net_class": "signal", "nodes": [{"refdes": "R1", "logical_pin": "2"}, {"refdes": "D1", "logical_pin": "1"}]},
                    {"net_id": "GND", "name": "GND", "net_class": "ground", "nodes": [{"refdes": "J_PWR", "logical_pin": "2"}, {"refdes": "D1", "logical_pin": "2"}]},
                ],
            }
        ),
        encoding="utf-8",
    )

    # 1. Default CLI import splits J_PWR into J_PWR_P1 + J_PWR_P2 (header_1x1), solves cleanly with >= 3 grid spacing
    proj_auto = tmp_path / "auto.perfproj.json"
    r_imp = runner.invoke(app, ["import", str(netlist_file), "--out", str(proj_auto), "--confirm-verified"])
    assert r_imp.exit_code == 0, r_imp.output
    doc_auto = load_project(proj_auto)
    refs_auto = {c.refdes: c for c in doc_auto.netlist.components}
    assert {"J_PWR_P1", "J_PWR_P2"}.issubset(refs_auto)
    assert refs_auto["J_PWR_P1"].footprint_id == "header_1x1"
    assert refs_auto["J_PWR_P2"].footprint_id == "header_1x1"

    r_solve = runner.invoke(app, ["solve", str(proj_auto), "--timeout", "8"])
    assert r_solve.exit_code == 0, r_solve.output
    doc_solved = load_project(proj_auto)
    cand = doc_solved.candidates[0]
    assert cand.evaluation.software_solderable is True
    p1 = next(p for p in cand.placements if p.refdes == "J_PWR_P1").pin_grid_map["1"]
    p2 = next(p for p in cand.placements if p.refdes == "J_PWR_P2").pin_grid_map["1"]
    assert max(abs(p1.x - p2.x), abs(p1.y - p2.y)) >= 3

    # 2. --no-split-bare-headers leaves mixed bare_clip J_PWR, which DRC hard-blocks (exit 2)
    proj_unsplit = tmp_path / "unsplit.perfproj.json"
    r_imp_no = runner.invoke(
        app,
        ["import", str(netlist_file), "--out", str(proj_unsplit), "--no-split-bare-headers", "--confirm-verified"],
    )
    assert r_imp_no.exit_code == 0, r_imp_no.output
    r_solve_no = runner.invoke(app, ["solve", str(proj_unsplit), "--timeout", "8"])
    assert r_solve_no.exit_code == 0, r_solve_no.output
    r_drc_no = runner.invoke(app, ["drc", str(proj_unsplit)])
    assert r_drc_no.exit_code == 2, r_drc_no.output
    assert "bare_header_mixed_nets" in r_drc_no.output

    # 3. --mated-plug J_PWR keeps J_PWR as mated_plug and passes DRC
    proj_plug = tmp_path / "plug.perfproj.json"
    r_imp_plug = runner.invoke(
        app,
        ["import", str(netlist_file), "--out", str(proj_plug), "--mated-plug", "J_PWR", "--confirm-verified"],
    )
    assert r_imp_plug.exit_code == 0, r_imp_plug.output
    r_solve_plug = runner.invoke(app, ["solve", str(proj_plug), "--timeout", "8"])
    assert r_solve_plug.exit_code == 0, r_solve_plug.output
    r_drc_plug = runner.invoke(app, ["drc", str(proj_plug)])
    assert r_drc_plug.exit_code == 0, r_drc_plug.output


def test_cli_import_csv_requires_nets_csv_and_succeeds_with_nets_csv(tmp_path: Path) -> None:
    """CLI CSV import returns exit 2 with message when --nets-csv is omitted, and imports cleanly when provided."""
    comps_csv = tmp_path / "parts.csv"
    nets_csv = tmp_path / "nets.csv"
    out_proj = tmp_path / "csv_out.perfproj.json"

    comps_csv.write_text(
        "refdes,part_def_id,footprint_id,value\n"
        "R1,res_generic,axial_0.25w,1k\n"
        "D1,led_generic,led_5mm,RED\n",
        encoding="utf-8",
    )
    nets_csv.write_text(
        "net_id,name,net_class,nodes\n"
        "SIG,SIG,signal,R1.1;D1.1\n"
        "GND,GND,ground,R1.2;D1.2\n",
        encoding="utf-8",
    )

    r_missing = runner.invoke(app, ["import", str(comps_csv), "--out", str(out_proj)])
    assert r_missing.exit_code == 2
    assert "--nets-csv" in r_missing.output
    assert not out_proj.exists()

    r_ok = runner.invoke(
        app,
        ["import", str(comps_csv), "--nets-csv", str(nets_csv), "--out", str(out_proj), "--confirm-verified"],
    )
    assert r_ok.exit_code == 0, r_ok.output
    doc = load_project(out_proj)
    assert {c.refdes for c in doc.netlist.components} == {"R1", "D1"}
    assert {n.net_id for n in doc.netlist.nets} == {"SIG", "GND"}


