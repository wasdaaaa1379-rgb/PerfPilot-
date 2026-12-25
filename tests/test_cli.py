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
