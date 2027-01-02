"""Generalization benchmark tests for 15 independent unseen circuits (CMD-043).

- Fast structural/ingestion test runs in default pytest suite (< 2s).
- End-to-end blind benchmark test is marked `@pytest.mark.generalization` and excluded by default.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import statistics
import time
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from perfpilot.benchmarks import BENCHMARK_BUILDERS, get_benchmark_project
from perfpilot.drc.evaluator import evaluate_candidate
from perfpilot.export import ExportBlockedError, export_manufacturing_package
from perfpilot.ingestion import check_verification_gate
from perfpilot.models import ProjectDocument
from perfpilot.models.common import GridPoint
from perfpilot.models.layout import PlacementItem
from perfpilot.solver.engine import solve_project
from tests.generalization_circuits import GENERALIZATION_CASES, GeneralizationCase

_EXPORTS_ROOT = Path(__file__).resolve().parent.parent / "exports"
_BASELINE_REPORT_DIR = _EXPORTS_ROOT / "generalization-baseline"
_RUNS_REPORT_ROOT = _EXPORTS_ROOT / "generalization-runs"
_EXPECTED_EXPORT_FILES = {
    "front_top_1to1.svg",
    "back_mirror_1to1.svg",
    "soldering_guide.md",
    "soldering_guide.json",
    "board_3d.html",
}


def _resolve_report_dirs(run_id: str | None = None) -> list[Path]:
    """Resolve generalization report output dir(s); only update baseline when PERFPILOT_UPDATE_GEN_BASELINE=1."""
    custom_dir = os.environ.get("PERFPILOT_GEN_REPORT_DIR", "").strip()
    if custom_dir:
        primary = Path(custom_dir)
    else:
        rid = run_id or f"{dt.datetime.now(dt.timezone.utc).strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        primary = _RUNS_REPORT_ROOT / rid

    dirs = [primary]
    if os.environ.get("PERFPILOT_UPDATE_GEN_BASELINE", "").strip() == "1":
        if _BASELINE_REPORT_DIR.resolve() != primary.resolve():
            dirs.append(_BASELINE_REPORT_DIR)
    return dirs


def test_generalization_report_dir_policy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Default generalization reports write under generalization-runs/ without clobbering generalization-baseline/."""
    monkeypatch.delenv("PERFPILOT_GEN_REPORT_DIR", raising=False)
    monkeypatch.delenv("PERFPILOT_UPDATE_GEN_BASELINE", raising=False)
    default_dirs = _resolve_report_dirs(run_id="test-run-01")
    assert default_dirs == [_RUNS_REPORT_ROOT / "test-run-01"]
    assert _BASELINE_REPORT_DIR not in default_dirs

    custom = tmp_path / "custom-gen-out"
    monkeypatch.setenv("PERFPILOT_GEN_REPORT_DIR", str(custom))
    assert _resolve_report_dirs() == [custom]

    monkeypatch.setenv("PERFPILOT_UPDATE_GEN_BASELINE", "1")
    with_baseline = _resolve_report_dirs()
    assert with_baseline == [custom, _BASELINE_REPORT_DIR]


def test_generalization_suite_structure_and_ingestion() -> None:
    """Fast structural, domain/board/ingestion coverage, and netlist validity check."""
    assert len(GENERALIZATION_CASES) == 15

    domain_counts = Counter(c.domain for c in GENERALIZATION_CASES)
    assert domain_counts == {
        "analog": 3,
        "digital": 3,
        "power": 3,
        "mcu": 3,
        "mixed_signal": 3,
    }

    board_presets = {c.board_preset for c in GENERALIZATION_CASES}
    assert board_presets == {"perf_2x8cm", "perf_5x7cm", "perf_7x9cm", "perf_9x15cm"}

    ingestion_modes = {c.ingestion_mode for c in GENERALIZATION_CASES}
    assert {"json", "kicad", "csv"}.issubset(ingestion_modes)

    benchmark_project_ids = {get_benchmark_project(k).project_id for k in BENCHMARK_BUILDERS}
    seen_case_ids: set[str] = set()
    seen_project_ids: set[str] = set()

    for case in GENERALIZATION_CASES:
        assert case.case_id not in seen_case_ids, f"Duplicate case_id {case.case_id}"
        seen_case_ids.add(case.case_id)

        proj = case.builder()
        assert proj.board.preset_id == case.board_preset
        assert proj.project_id not in seen_project_ids, f"Duplicate project_id {proj.project_id}"
        assert proj.project_id not in benchmark_project_ids, f"project_id {proj.project_id} collides with benchmark"
        seen_project_ids.add(proj.project_id)

        # Pydantic round-trip validation
        rt = ProjectDocument.model_validate_json(proj.model_dump_json())
        assert rt.project_id == proj.project_id

        # No unresolved uncertain items from ingestion
        unresolved = [u for u in proj.netlist.uncertain_items if not u.resolved]
        assert not unresolved, f"{case.case_id} has unresolved uncertain_items: {unresolved}"

        gate = check_verification_gate(proj.netlist, proj.parts)
        assert gate.passed, f"{case.case_id} failed verification gate: {gate.blocking_reasons}"

        comp_by_ref = {c.refdes: c for c in proj.netlist.components}
        seen_pins: dict[tuple[str, str], str] = {}
        for net in proj.netlist.nets:
            assert len(net.nodes) >= 2, f"{case.case_id} net {net.net_id} has < 2 nodes"
            for node in net.nodes:
                comp = comp_by_ref[node.refdes]
                valid_pins = {p.logical_pin for p in proj.parts[comp.part_def_id].pins}
                assert node.logical_pin in valid_pins, (
                    f"{case.case_id}: {node.refdes}.{node.logical_pin} not in {sorted(valid_pins)}"
                )
                key = (node.refdes, node.logical_pin)
                assert key not in seen_pins, (
                    f"{case.case_id}: pin {key} duplicated in nets {seen_pins[key]} and {net.net_id}"
                )
                seen_pins[key] = net.net_id


def _compute_bare_header_metrics(
    project: ProjectDocument,
    placements: list[PlacementItem],
) -> tuple[int | None, int | None]:
    """Compute (bare_min_cheb, hdr_mst_max) matching PerfPilot DRC & solver definitions."""
    comp_by_ref = {c.refdes: c for c in project.netlist.components}
    pl_by_ref = {p.refdes: p for p in placements}
    pin_net_by_ref_lp: dict[tuple[str, str], str] = {}
    for net in project.netlist.nets:
        for node in net.nodes:
            pin_net_by_ref_lp[(node.refdes, node.logical_pin)] = net.net_id

    header_entries: list[tuple[PlacementItem, Any, list[tuple[str, GridPoint, str]]]] = []
    for pl in placements:
        comp = comp_by_ref.get(pl.refdes)
        if comp is None:
            continue
        fp = project.footprints.get(comp.footprint_id)
        if fp is None or fp.category != "header":
            continue
        nc_set = set(comp.nc_pins)
        connected_pins: list[tuple[str, GridPoint, str]] = []
        for lpin, pt in pl.pin_grid_map.items():
            if lpin in nc_set:
                continue
            nid = pin_net_by_ref_lp.get((pl.refdes, lpin))
            if nid is not None:
                connected_pins.append((lpin, pt, nid))
        header_entries.append((pl, comp, connected_pins))

    bare_min_cheb: int | None = None
    for i in range(len(header_entries)):
        _, comp_a, pins_a = header_entries[i]
        for j in range(i + 1, len(header_entries)):
            _, comp_b, pins_b = header_entries[j]
            if comp_a.header_interface_mode != "bare_clip" and comp_b.header_interface_mode != "bare_clip":
                continue
            for _, pta, na in pins_a:
                for _, ptb, nb in pins_b:
                    if na == nb:
                        continue
                    cheb = max(abs(pta.x - ptb.x), abs(pta.y - ptb.y))
                    if bare_min_cheb is None or cheb < bare_min_cheb:
                        bare_min_cheb = cheb

    # Prim MST max edge across bare_clip sibling groups (header_group_id with >= 2 members)
    grouped: dict[str, list[str]] = {}
    for comp in project.netlist.components:
        if not comp.header_group_id or comp.header_interface_mode != "bare_clip":
            continue
        fp = project.footprints.get(comp.footprint_id)
        if fp is None or fp.category != "header":
            continue
        grouped.setdefault(comp.header_group_id, []).append(comp.refdes)

    hdr_mst_max: int | None = None
    for refs in grouped.values():
        present = [r for r in refs if r in pl_by_ref and pl_by_ref[r].pin_grid_map]
        k = len(present)
        if k < 2:
            continue
        pts_g = [tuple(pl_by_ref[r].pin_grid_map.values()) for r in present]
        in_mst = [False] * k
        in_mst[0] = True
        group_max_edge = 0
        for _ in range(k - 1):
            best_len = 10**9
            best_v = -1
            for ui in range(k):
                if not in_mst[ui]:
                    continue
                for vi in range(k):
                    if in_mst[vi]:
                        continue
                    for pa in pts_g[ui]:
                        for pb in pts_g[vi]:
                            d = abs(pa.x - pb.x) + abs(pa.y - pb.y)
                            if d < best_len:
                                best_len = d
                                best_v = vi
            if best_v < 0:
                break
            in_mst[best_v] = True
            if best_len > group_max_edge:
                group_max_edge = best_len
        if hdr_mst_max is None or group_max_edge > hdr_mst_max:
            hdr_mst_max = group_max_edge

    return bare_min_cheb, hdr_mst_max


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(pct / 100.0 * len(ordered)) - 1))
    return ordered[idx]


def _format_markdown_report(
    rows: list[dict[str, Any]],
    summary: dict[str, Any],
    domain_summary: dict[str, dict[str, Any]],
) -> str:
    lines: list[str] = [
        "# PerfPilot 15-Circuit Unseen Generalization Baseline Report (CMD-043)",
        "",
        "## Overall Summary",
        "",
        f"- Total circuits: {summary['total_cases']}",
        f"- Crash count: {summary['crash_count']}",
        f"- DRC live-eval consistency: {summary['drc_consistent_count']}/{summary['total_cases']} ({summary['drc_consistency_pct']:.1f}%)",
        f"- Export gate consistency: {summary['export_gate_consistent_count']}/{summary['total_cases']} ({summary['export_gate_consistency_pct']:.1f}%)",
        f"- Software solderable pass rate: {summary['solderable_count']}/{summary['total_cases']} ({summary['solderable_rate_pct']:.1f}%)",
        f"- `pass_clean`: {summary['pass_clean_count']}/{summary['total_cases']} ({summary['pass_clean_rate_pct']:.1f}%)",
        f"- `pass_with_risk_confirmation`: {summary['pass_with_risk_count']}/{summary['total_cases']} ({summary['pass_with_risk_rate_pct']:.1f}%)",
        f"- `partial/failed` (`blocked_invalid`): {summary['blocked_count']}/{summary['total_cases']} ({summary['blocked_rate_pct']:.1f}%)",
        f"- Runtime (s): mean={summary['dt_mean_s']:.2f}, median={summary['dt_median_s']:.2f}, p95={summary['dt_p95_s']:.2f}",
        "",
        "## Domain Breakdown",
        "",
        "| Domain | Total | Solderable | pass_clean | pass_with_risk | blocked | mean_dt_s |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for dom, ds in domain_summary.items():
        lines.append(
            f"| {dom} | {ds['total']} | {ds['solderable']} | {ds['pass_clean']} | "
            f"{ds['pass_with_risk']} | {ds['blocked']} | {ds['dt_mean_s']:.2f} |"
        )

    lines.extend(
        [
            "",
            "## Per-Circuit Raw Metrics",
            "",
            "| case_id | domain | board | comps/nets | solve | live_status | score | unrouted | err/confirm | top_jp(multi) | ok_wire | bare_bends(micro) | br_risk | max_attach | bare_min_cheb | hdr_mst_max | bbox | dt_s | reasons |",
            "| :--- | :--- | :--- | :---: | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
        ]
    )
    for r in rows:
        score_s = f"{r['score']:.2f}" if r["score"] is not None else "-"
        bare_s = str(r["bare_min_cheb"]) if r["bare_min_cheb"] is not None else "-"
        mst_s = str(r["hdr_mst_max"]) if r["hdr_mst_max"] is not None else "-"
        lines.append(
            f"| {r['case_id']} | {r['domain']} | {r['board_preset']} | {r['comp_count']}/{r['net_count']} | "
            f"{r['solve_status']} | {r['live_status']} | {score_s} | {r['unrouted']} | "
            f"{r['err_count']}/{r['confirm_count']} | {r['top_jp']}({r['top_jp_multi']}) | {r['ok_wire']} | "
            f"{r['bare_bends']}({r['bare_micro_bends']}) | {r['br_risk']} | {r['max_attach']} | "
            f"{bare_s} | {mst_s} | {r['bbox']} | {r['dt_s']:.2f} | {r['reason_summary']} |"
        )
    lines.append("")
    return "\n".join(lines)


@pytest.mark.generalization
def test_generalization_suite_e2e_baseline(tmp_path: Path) -> None:
    """Blind end-to-end evaluation of 15 unseen circuits on current baseline solver."""
    rows: list[dict[str, Any]] = []
    crash_count = 0
    drc_consistent_count = 0
    export_gate_consistent_count = 0

    for case in GENERALIZATION_CASES:
        proj = case.builder()
        t0 = time.perf_counter()
        try:
            cand = solve_project(proj, strategy_profile="easy_solder", timeout_sec=15.0)
            dt_s = time.perf_counter() - t0
        except Exception as exc:
            dt_s = time.perf_counter() - t0
            crash_count += 1
            rows.append(
                {
                    "case_id": case.case_id,
                    "domain": case.domain,
                    "board_preset": case.board_preset,
                    "ingestion_mode": case.ingestion_mode,
                    "title": case.title,
                    "comp_count": len(proj.netlist.components),
                    "net_count": len(proj.netlist.nets),
                    "solve_status": "crash",
                    "live_status": "crash",
                    "score": None,
                    "unrouted": -1,
                    "err_count": -1,
                    "confirm_count": -1,
                    "top_jp": -1,
                    "top_jp_multi": -1,
                    "ok_wire": -1,
                    "bare_bends": -1,
                    "bare_micro_bends": -1,
                    "br_risk": -1,
                    "max_attach": -1,
                    "bare_min_cheb": None,
                    "hdr_mst_max": None,
                    "bbox": -1,
                    "dt_s": round(dt_s, 4),
                    "drc_consistent": False,
                    "export_gate_consistent": False,
                    "reason_summary": f"CRASH: {type(exc).__name__}: {exc}",
                    "failure_reasons": [],
                    "violation_codes": [],
                    "solder_access_blocked": 0,
                }
            )
            continue

        live_eval = evaluate_candidate(
            proj,
            cand.placements,
            cand.routing,
            strategy_profile="easy_solder",
        )
        score_match = (
            (live_eval.overall_score is None and cand.evaluation.overall_score is None)
            or (
                live_eval.overall_score is not None
                and cand.evaluation.overall_score is not None
                and math.isclose(live_eval.overall_score, cand.evaluation.overall_score, abs_tol=1e-6)
            )
        )
        drc_ok = (
            live_eval.drc_passed == cand.evaluation.drc_passed
            and live_eval.software_solderable == cand.evaluation.software_solderable
            and live_eval.solderability_status == cand.evaluation.solderability_status
            and score_match
        )
        if drc_ok:
            drc_consistent_count += 1

        # Verify formal export gate
        proj_with_cand = proj.model_copy(deep=True)
        proj_with_cand.candidates = [cand]
        proj_with_cand.active_candidate_id = cand.candidate_id
        case_out_root = tmp_path / case.case_id
        case_out_root.mkdir(parents=True, exist_ok=True)
        export_ok = False
        if live_eval.software_solderable:
            bundle = export_manufacturing_package(
                proj_with_cand,
                workspace_root=case_out_root,
                candidate_id=cand.candidate_id,
                include_3d_viewer=True,
            )
            produced = {p.name for p in bundle.export_dir.iterdir() if p.is_file()}
            export_ok = _EXPECTED_EXPORT_FILES.issubset(produced) and len(produced) == 5
        else:
            try:
                export_manufacturing_package(
                    proj_with_cand,
                    workspace_root=case_out_root,
                    candidate_id=cand.candidate_id,
                    include_3d_viewer=True,
                )
            except ExportBlockedError:
                written_files = [p for p in case_out_root.rglob("*") if p.is_file()]
                export_ok = len(written_files) == 0
        if export_ok:
            export_gate_consistent_count += 1

        m = live_eval.metrics
        err_violations = [v for v in live_eval.violations if v.severity == "error"]
        confirm_violations = [v for v in live_eval.violations if v.action_level == "confirm_required"]
        bare_min_cheb, hdr_mst_max = _compute_bare_header_metrics(proj, cand.placements)

        reason_parts: list[str] = []
        for fr in cand.failure_reasons:
            reason_parts.append(f"fail:{fr.code}({fr.detail[:60]})")
        if cand.routing.unrouted_nets:
            un_ids = ",".join(u.net_id for u in cand.routing.unrouted_nets)
            reason_parts.append(f"unrouted:[{un_ids}]")
        err_codes = Counter(v.code for v in err_violations)
        for code, cnt in sorted(err_codes.items()):
            reason_parts.append(f"err:{code}x{cnt}")
        conf_codes = Counter(v.code for v in confirm_violations)
        for code, cnt in sorted(conf_codes.items()):
            reason_parts.append(f"conf:{code}x{cnt}")

        solder_access_blocked_cnt = sum(
            1 for v in live_eval.violations if v.code == "solder_access_blocked"
        )
        rows.append(
            {
                "case_id": case.case_id,
                "domain": case.domain,
                "board_preset": case.board_preset,
                "ingestion_mode": case.ingestion_mode,
                "title": case.title,
                "comp_count": len(proj.netlist.components),
                "net_count": len(proj.netlist.nets),
                "solve_status": cand.solve_status,
                "live_status": live_eval.solderability_status,
                "software_solderable": live_eval.software_solderable,
                "score": round(live_eval.overall_score, 4) if live_eval.overall_score is not None else None,
                "unrouted": len(cand.routing.unrouted_nets),
                "err_count": len(err_violations),
                "confirm_count": len(confirm_violations),
                "top_jp": m.top_jumper_count,
                "top_jp_multi": m.multi_bend_top_jumper_count,
                "ok_wire": m.bottom_ok_wire_count,
                "bare_bends": m.bare_trace_bend_count,
                "bare_micro_bends": m.bare_trace_micro_bend_count,
                "br_risk": m.routing_solder_bridge_risk_pairs,
                "max_attach": m.max_solder_joint_attachments,
                "bare_min_cheb": bare_min_cheb,
                "hdr_mst_max": hdr_mst_max,
                "bbox": m.placement_bbox_area_grids,
                "dt_s": round(dt_s, 4),
                "drc_consistent": drc_ok,
                "export_gate_consistent": export_ok,
                "reason_summary": "; ".join(reason_parts) if reason_parts else "clean",
                "failure_reasons": [fr.model_dump() for fr in cand.failure_reasons],
                "violation_codes": {
                    "error": dict(err_codes),
                    "confirm_required": dict(conf_codes),
                },
                "solder_access_blocked": solder_access_blocked_cnt,
            }
        )

    total = len(rows)
    dts = [r["dt_s"] for r in rows]
    solderable_count = sum(1 for r in rows if r.get("software_solderable"))
    pass_clean_count = sum(1 for r in rows if r["live_status"] == "pass_clean")
    pass_with_risk_count = sum(1 for r in rows if r["live_status"] == "pass_with_risk_confirmation")
    blocked_count = sum(1 for r in rows if r["live_status"] == "blocked_invalid")

    summary: dict[str, Any] = {
        "total_cases": total,
        "crash_count": crash_count,
        "drc_consistent_count": drc_consistent_count,
        "drc_consistency_pct": (100.0 * drc_consistent_count / total) if total else 0.0,
        "export_gate_consistent_count": export_gate_consistent_count,
        "export_gate_consistency_pct": (100.0 * export_gate_consistent_count / total) if total else 0.0,
        "solderable_count": solderable_count,
        "solderable_rate_pct": (100.0 * solderable_count / total) if total else 0.0,
        "pass_clean_count": pass_clean_count,
        "pass_clean_rate_pct": (100.0 * pass_clean_count / total) if total else 0.0,
        "pass_with_risk_count": pass_with_risk_count,
        "pass_with_risk_rate_pct": (100.0 * pass_with_risk_count / total) if total else 0.0,
        "blocked_count": blocked_count,
        "blocked_rate_pct": (100.0 * blocked_count / total) if total else 0.0,
        "dt_mean_s": round(statistics.mean(dts), 4) if dts else 0.0,
        "dt_median_s": round(statistics.median(dts), 4) if dts else 0.0,
        "dt_p95_s": round(_percentile(dts, 95.0), 4) if dts else 0.0,
    }

    domain_summary: dict[str, dict[str, Any]] = {}
    for dom in ("analog", "digital", "power", "mcu", "mixed_signal"):
        dom_rows = [r for r in rows if r["domain"] == dom]
        dom_dts = [r["dt_s"] for r in dom_rows]
        domain_summary[dom] = {
            "total": len(dom_rows),
            "solderable": sum(1 for r in dom_rows if r.get("software_solderable")),
            "pass_clean": sum(1 for r in dom_rows if r["live_status"] == "pass_clean"),
            "pass_with_risk": sum(1 for r in dom_rows if r["live_status"] == "pass_with_risk_confirmation"),
            "blocked": sum(1 for r in dom_rows if r["live_status"] == "blocked_invalid"),
            "dt_mean_s": round(statistics.mean(dom_dts), 4) if dom_dts else 0.0,
        }

    solder_access_blocked_total = sum(int(r.get("solder_access_blocked", 0)) for r in rows)
    summary["solder_access_blocked_total"] = solder_access_blocked_total

    report_dirs = _resolve_report_dirs()
    report_payload = {
        "summary": summary,
        "domain_summary": domain_summary,
        "cases": rows,
    }
    report_json_text = json.dumps(report_payload, indent=2, ensure_ascii=False) + "\n"
    report_md = _format_markdown_report(rows, summary, domain_summary)
    for report_dir in report_dirs:
        report_dir.mkdir(parents=True, exist_ok=True)
        (report_dir / "report.json").write_text(report_json_text, encoding="utf-8")
        (report_dir / "report.md").write_text(report_md, encoding="utf-8")

    print("\n" + report_md)

    assert crash_count == 0, f"Solver crashed on {crash_count} circuit(s)"
    assert drc_consistent_count == total, f"DRC consistency {drc_consistent_count}/{total}"
    assert export_gate_consistent_count == total, f"Export gate consistency {export_gate_consistent_count}/{total}"
    assert solderable_count >= 14, f"Generalization solderable regression: {solderable_count}/{total} < 14"
    assert pass_clean_count >= 10, f"Generalization pass_clean regression: {pass_clean_count}/{total} < 10"
    for dom, ds in domain_summary.items():
        assert ds["solderable"] >= 2, f"Domain {dom!r} solderable regression: {ds['solderable']} < 2"
    assert solder_access_blocked_total == 0, (
        f"Generalization solder_access_blocked regression: total={solder_access_blocked_total} != 0"
    )
