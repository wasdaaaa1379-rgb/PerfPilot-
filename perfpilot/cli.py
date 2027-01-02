"""Typer CLI for PerfPilot 0.1 prototype (import, benchmark, solve, drc, export, migrate, rollback, verify)."""

from __future__ import annotations

import datetime as dt
import webbrowser
from pathlib import Path
from typing import Optional

import typer

from perfpilot.benchmarks import build_t4_mixed_signal_board, get_benchmark_project
from perfpilot.drc import evaluate_candidate
from perfpilot.export import (
    ExportBlockedError,
    ExportPathError,
    export_3d_viewer_file,
    export_manufacturing_package,
    resolve_candidate,
)
from perfpilot.ingestion import (
    apply_confirm_verified,
    build_project_document,
    find_structural_netlist_errors,
    import_csv_netlist,
    import_json_netlist,
    import_kicad_netlist,
)
from perfpilot.library import get_board_preset
from perfpilot.models.layout import PrototypeVerification
from perfpilot.models.project import compute_candidate_content_hash
from perfpilot.solver import VerificationGateError, solve_project
from perfpilot.storage import (
    MigrationError,
    RevisionConflictError,
    load_project,
    migrate_project_file,
    record_prototype_verification,
    rollback_snapshot,
    save_project,
)

app = typer.Typer(
    name="perfpilot",
    help="PerfPilot 0.1 原型 — 洞洞板规划命令行工具",
    no_args_is_help=True,
)


def _detect_format(source: Path, fmt: str) -> str:
    if fmt != "auto":
        return fmt
    ext = source.suffix.lower()
    if ext == ".csv":
        return "csv"
    if ext == ".net":
        return "kicad"
    return "json"


@app.command("import")
def import_netlist_cmd(
    source: Path = typer.Argument(..., exists=True, help="网表文件路径 (.json / .csv / .net)"),
    out: Path = typer.Option(..., "--out", "-o", help="输出 .perfproj.json 路径"),
    fmt: str = typer.Option("auto", "--format", help="网表格式: auto|json|csv|kicad"),
    nets_csv: Optional[Path] = typer.Option(
        None, "--nets-csv", exists=True, help="CSV 格式下的网络表文件 (.csv)，主参数为器件表 CSV"
    ),
    board: str = typer.Option("perf_5x7cm", "--board", help="洞洞板预设 ID"),
    name: Optional[str] = typer.Option(None, "--name", help="工程名称"),
    project_id: Optional[str] = typer.Option(None, "--project-id", help="工程 ID"),
    split_bare_headers: bool = typer.Option(
        True,
        "--split-bare-headers/--no-split-bare-headers",
        help="自动将混接多信号的裸排针按网络拆分为独立单网排针（异网至少隔 2 孔 / 7.62mm）",
    ),
    mated_plug: list[str] = typer.Option(
        [],
        "--mated-plug",
        help="声明采用带绝缘胶壳固定插头的排针位号（可重复传入，豁免拆分并在指南中给出安全提示）",
    ),
    external_supply_net: list[str] = typer.Option(
        [],
        "--external-supply-net",
        help="显式将指定单脚电源/地网标记为外部供电点（可重复传入）",
    ),
    independent_refdes: list[str] = typer.Option(
        [],
        "--independent-refdes",
        help="显式声明带后缀位号本就是独立芯片，不参与多单元合并（可重复传入）",
    ),
    confirm_verified: bool = typer.Option(
        False, "--confirm-verified", help="确认已核对电源/地/芯片引脚与极性"
    ),
) -> None:
    """导入网表并生成 .perfproj.json 工程文件。"""
    resolved_fmt = _detect_format(source, fmt)
    mated_set = {m.strip() for m in mated_plug if m.strip()}
    ext_supply_set = {n.strip() for n in external_supply_net if n.strip()}
    indep_set = {r.strip() for r in independent_refdes if r.strip()}
    if resolved_fmt == "csv":
        if nets_csv is None:
            typer.echo(
                "CSV 导入失败: 必须同时通过 --nets-csv 指定网络表 CSV 文件（主参数为器件表 CSV）。",
                err=True,
            )
            raise typer.Exit(code=2)
        ing = import_csv_netlist(
            source,
            nets_csv,
            split_bare_headers=split_bare_headers,
            mated_plug_refdes=mated_set,
        )
    elif resolved_fmt == "kicad":
        ing = import_kicad_netlist(
            source,
            split_bare_headers=split_bare_headers,
            mated_plug_refdes=mated_set,
            external_supply_nets=ext_supply_set,
            independent_refdes=indep_set,
        )
    elif resolved_fmt == "json":
        ing = import_json_netlist(
            source,
            split_bare_headers=split_bare_headers,
            mated_plug_refdes=mated_set,
        )
    else:
        typer.echo(f"不支持的网表格式: {resolved_fmt}", err=True)
        raise typer.Exit(code=1)

    if resolved_fmt != "kicad":
        if ext_supply_set:
            for net in ing.netlist.nets:
                if (
                    net.net_status == "single_pin_floating"
                    and net.net_class in ("power", "ground")
                    and (net.net_id in ext_supply_set or net.name in ext_supply_set)
                ):
                    net.external_supply_confirmed = True
        if indep_set:
            for comp in ing.netlist.components:
                if comp.refdes in indep_set:
                    comp.independent_refdes = True

    if confirm_verified:
        ing.netlist = apply_confirm_verified(
            ing.netlist, external_supply_nets=ext_supply_set or None
        )

    board_spec = get_board_preset(board)
    doc = build_project_document(
        ing,
        board_spec,
        name=name or source.stem,
        project_id=project_id or source.stem,
    )
    saved = save_project(doc, out, operation_type="import_netlist", summary=f"Import {source.name}")
    typer.echo(
        f"已导入工程 {saved.project_id} (revision={saved.revision}, "
        f"components={len(saved.netlist.components)}, nets={len(saved.netlist.nets)}) -> {out}"
    )
    for w in ing.warnings:
        typer.echo(f"  [导入提示] {w}")
    if confirm_verified:
        remaining_structural = find_structural_netlist_errors(saved.netlist, saved.parts)
        if remaining_structural:
            typer.echo(
                f"  [告警] 存在 {len(remaining_structural)} 项结构性硬错误，无法通过 --confirm-verified 批量跳过，请修正源网表后再求解/导出："
            )
            for err in remaining_structural:
                typer.echo(f"    - {err}")
        unconfirmed_floating_pg = [
            n.net_id
            for n in saved.netlist.nets
            if n.net_status == "single_pin_floating"
            and n.net_class in ("power", "ground")
            and not n.external_supply_confirmed
        ]
        if unconfirmed_floating_pg:
            typer.echo(
                f"  [告警] 单脚悬空电源/地网 {unconfirmed_floating_pg} 无法通过 --confirm-verified 批量跳过，"
                "请补充供电连接或使用 --external-supply-net 显式标记外部供电点。"
            )


@app.command("benchmark")
def benchmark_cmd(
    bench_name: str = typer.Argument(
        ...,
        help="基准电路名称: T1|T2|T2_NE555|T3|T4（可解基准）| T5（锁件冲突负例）| T6（超板/禁 2.5D 叠放负例）",
    ),
    out: Path = typer.Option(..., "--out", "-o", help="输出 .perfproj.json 路径"),
    net_tie_mode: str = typer.Option(
        "single_pad_bridge",
        "--net-tie-mode",
        help="T4 NetTie 模式: single_pad_bridge|zero_ohm_resistor",
    ),
) -> None:
    """生成电赛基准工程文件（T1~T4 可解基准；T5 锁件冲突负例；T6 超板/禁 2.5D 叠放负例）。"""
    key = bench_name.upper()
    if key == "T4":
        doc = build_t4_mixed_signal_board(net_tie_mode=net_tie_mode)  # type: ignore[arg-type]
    else:
        try:
            doc = get_benchmark_project(key)
        except KeyError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1) from exc

    saved = save_project(doc, out, operation_type="init_benchmark", summary=f"Create benchmark {key}")
    typer.echo(f"已生成基准工程 {key} ({saved.project_id}) -> {out}")


@app.command("solve")
def solve_cmd(
    project_file: Path = typer.Argument(..., exists=True, help=".perfproj.json 工程文件"),
    strategy: str = typer.Option("easy_solder", "--strategy", help="策略: easy_solder|signal_layout_first|compact"),
    max_iterations: int = typer.Option(5, "--max-iterations", help="最大迭代次数"),
    timeout: float = typer.Option(15.0, "--timeout", help="超时时间（秒）"),
    seed: int = typer.Option(42, "--seed", help="随机种子"),
    confirm_verified: bool = typer.Option(False, "--confirm-verified", help="绕过交互核对确认标志"),
    set_active: bool = typer.Option(True, "--set-active/--no-set-active", help="是否设为当前激活方案"),
) -> None:
    """运行自动布局布线并保存候选方案。"""
    project = load_project(project_file)
    try:
        cand = solve_project(
            project,
            strategy_profile=strategy,  # type: ignore[arg-type]
            max_iterations=max_iterations,
            timeout_sec=timeout,
            seed=seed,
            confirm_verified=confirm_verified,
        )
    except VerificationGateError as exc:
        typer.echo(f"网表核对门禁拦截: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    # Ensure unique candidate_id across repeated solves
    existing_ids = {c.candidate_id for c in project.candidates}
    if cand.candidate_id in existing_ids:
        cand = cand.model_copy(
            update={"candidate_id": f"{cand.candidate_id}_r{len(project.candidates) + 1}"}
        )

    new_active = project.active_candidate_id
    if set_active and (cand.evaluation.software_solderable or new_active is None):
        new_active = cand.candidate_id

    updated_guide = project.soldering_guide
    if updated_guide is not None and updated_guide.candidate_content_hash != cand.candidate_content_hash:
        updated_guide = updated_guide.model_copy(update={"is_outdated": True})

    updated = project.model_copy(
        update={
            "candidates": [*project.candidates, cand],
            "active_candidate_id": new_active,
            "soldering_guide": updated_guide,
        }
    )
    saved = save_project(
        updated,
        project_file,
        expected_project_revision=project.revision,
        operation_type="solve_layout",
        summary=f"Solved {cand.candidate_id} ({cand.solve_status}/{cand.evaluation.solderability_status})",
    )

    typer.echo(
        f"求解完成: candidate={cand.candidate_id} | solve_status={cand.solve_status} | "
        f"solderability_status={cand.evaluation.solderability_status} | "
        f"software_solderable={cand.evaluation.software_solderable} | "
        f"overall_score={cand.evaluation.overall_score} | revision={saved.revision}"
    )
    if cand.failure_reasons:
        for fr in cand.failure_reasons:
            typer.echo(f"  [失败归因] {fr.code}: {fr.detail}")
    unacked = [
        v for v in cand.evaluation.violations
        if v.action_level == "confirm_required" and v.violation_id not in set(cand.evaluation.acknowledged_warning_ids)
    ]
    if unacked:
        typer.echo(f"  [警告] 存在 {len(unacked)} 项未确认工艺风险，导出焊接指南时将置顶提示。")


@app.command("drc")
def drc_cmd(
    project_file: Path = typer.Argument(..., exists=True, help=".perfproj.json 工程文件"),
    candidate_id: Optional[str] = typer.Option(None, "--candidate-id", help="指定候选方案 ID"),
) -> None:
    """运行四层硬门控 DRC 复核。"""
    project = load_project(project_file)
    try:
        cand = resolve_candidate(project, candidate_id=candidate_id)
    except (KeyError, ValueError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc

    guide = (
        project.soldering_guide
        if project.soldering_guide and project.soldering_guide.candidate_id == cand.candidate_id
        else None
    )
    report = evaluate_candidate(
        project,
        cand.placements,
        cand.routing,
        strategy_profile=cand.strategy_profile,
        acknowledged_warning_ids=cand.evaluation.acknowledged_warning_ids,
        soldering_guide=guide,
    )
    typer.echo(
        f"DRC 结果: candidate={cand.candidate_id} | status={report.solderability_status} | "
        f"software_solderable={report.software_solderable} | score={report.overall_score} | "
        f"violations={len(report.violations)}"
    )
    for v in report.violations:
        typer.echo(f"  [{v.severity}/{v.action_level}] {v.code}: {v.message}")

    if cand.prototype_verification is not None:
        pv = cand.prototype_verification
        live_hash = compute_candidate_content_hash(
            project.board,
            project.netlist,
            project.parts,
            project.footprints,
            cand,
            project.constraints,
        )
        hash_changed = pv.candidate_content_hash is not None and pv.candidate_content_hash != live_hash
        status_changed = (
            pv.drc_status_at_verification is not None
            and pv.drc_status_at_verification != report.solderability_status
        )
        if hash_changed or status_changed:
            typer.echo(
                "  [实焊记录提示] 历史实焊记录与当前候选内容或实时 DRC 状态存在差异"
                f" (recorded_status={pv.drc_status_at_verification}, live_status={report.solderability_status})，"
                "历史实测事实已保留，建议复核。"
            )

    if not report.software_solderable:
        raise typer.Exit(code=2)


@app.command("export")
def export_cmd(
    project_file: Path = typer.Argument(..., exists=True, help=".perfproj.json 工程文件"),
    workspace_root: Optional[Path] = typer.Option(
        None, "--workspace-root", "-w", help="工作区根目录（默认工程文件所在目录）"
    ),
    candidate_id: Optional[str] = typer.Option(None, "--candidate-id", help="指定候选方案 ID"),
    overwrite_policy: str = typer.Option(
        "versioned_filename",
        "--overwrite-policy",
        help="覆盖策略: versioned_filename|fail_if_exists|overwrite_within_export_dir",
    ),
    include_3d: bool = typer.Option(
        True,
        "--include-3d/--no-3d",
        help="是否生成离线交互式 3D 洞洞板视图 (board_3d.html)",
    ),
) -> None:
    """导出 1:1 正面/镜像背面 SVG 纸模、DAG 焊接指南与离线 3D 视图。"""
    project = load_project(project_file)
    ws_root = workspace_root or project_file.resolve().parent
    try:
        res = export_manufacturing_package(
            project,
            workspace_root=ws_root,
            candidate_id=candidate_id,
            overwrite_policy=overwrite_policy,  # type: ignore[arg-type]
            include_3d_viewer=include_3d,
        )
    except (ExportBlockedError, ExportPathError, KeyError, ValueError, FileExistsError) as exc:
        typer.echo(f"导出被拦截: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    updated = project.model_copy(update={"soldering_guide": res.guide})
    save_project(
        updated,
        project_file,
        expected_project_revision=project.revision,
        operation_type="build_soldering_guide",
        summary=f"Export manufacturing bundle for {res.guide.candidate_id}",
    )

    if res.guide.unacknowledged_risks:
        typer.echo(
            f"[重要风险提示] 存在 {len(res.guide.unacknowledged_risks)} 项未确认高危警告，"
            "已置顶写入纸模与焊接指南首页！"
        )
    typer.echo(f"导出目录: {res.export_dir}")
    typer.echo(f"  正面 1:1 SVG: {res.front_svg_path}")
    typer.echo(f"  镜像背面 1:1 SVG: {res.back_mirror_svg_path}")
    typer.echo(f"  焊接指南 MD: {res.guide_md_path}")
    typer.echo(f"  焊接指南 JSON: {res.guide_json_path}")
    if res.viewer_3d_html_path is not None:
        typer.echo(f"  离线 3D 视图 HTML: {res.viewer_3d_html_path}")


@app.command("preview-3d")
def preview_3d_cmd(
    project_file: Path = typer.Argument(..., exists=True, help=".perfproj.json 工程文件"),
    workspace_root: Optional[Path] = typer.Option(
        None, "--workspace-root", "-w", help="工作区根目录（默认工程文件所在目录）"
    ),
    candidate_id: Optional[str] = typer.Option(None, "--candidate-id", help="指定候选方案 ID"),
    overwrite_policy: str = typer.Option(
        "versioned_filename",
        "--overwrite-policy",
        help="覆盖策略: versioned_filename|fail_if_exists|overwrite_within_export_dir",
    ),
    open_browser: bool = typer.Option(
        False, "--open", help="生成后在默认浏览器中打开离线 3D 视图"
    ),
) -> None:
    """生成离线单文件交互式 3D 洞洞板视图 (board_3d.html)。"""
    project = load_project(project_file)
    ws_root = workspace_root or project_file.resolve().parent
    try:
        guide, html_path = export_3d_viewer_file(
            project,
            workspace_root=ws_root,
            candidate_id=candidate_id,
            overwrite_policy=overwrite_policy,  # type: ignore[arg-type]
        )
    except (ExportBlockedError, ExportPathError, KeyError, ValueError, FileExistsError) as exc:
        typer.echo(f"3D 预览生成被拦截: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    if guide.unacknowledged_risks:
        typer.echo(
            f"[重要风险提示] 存在 {len(guide.unacknowledged_risks)} 项未确认高危警告，已在 3D 视图中标注。"
        )
    typer.echo(f"离线 3D 视图 HTML: {html_path}")
    if open_browser:
        webbrowser.open(html_path.as_uri())


@app.command("migrate")
def migrate_cmd(
    project_file: Path = typer.Argument(..., exists=True, help=".perfproj.json 工程文件"),
) -> None:
    """将旧版 schema_version 工程文件链式迁移到最新版本。"""
    try:
        doc, report = migrate_project_file(project_file)
    except MigrationError as exc:
        typer.echo(f"迁移失败: {exc} (backup={exc.backup_path})", err=True)
        raise typer.Exit(code=2) from exc

    if not report.migrated:
        typer.echo(f"无需迁移，当前已是最新版本 {doc.schema_version}")
        return

    typer.echo(
        f"迁移成功: {report.from_version} -> {report.to_version} | "
        f"备份: {report.backup_path} | 未映射旧字段: {list(report.unmapped_legacy_fields.keys())}"
    )


@app.command("rollback")
def rollback_cmd(
    project_file: Path = typer.Argument(..., exists=True, help=".perfproj.json 工程文件"),
    snapshot_id: str = typer.Option(..., "--snapshot-id", help=".snapshots/ 中的快照 ID"),
) -> None:
    """从 .snapshots/ 原子回滚工程文件。"""
    try:
        restored = rollback_snapshot(project_file, snapshot_id=snapshot_id)
    except (FileNotFoundError, ValueError, RevisionConflictError) as exc:
        typer.echo(f"回滚失败: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    typer.echo(f"已回滚至快照 {snapshot_id} (revision={restored.revision})")


@app.command("verify")
def verify_cmd(
    project_file: Path = typer.Argument(..., exists=True, help=".perfproj.json 工程文件"),
    candidate_id: Optional[str] = typer.Option(None, "--candidate-id", help="候选方案 ID（默认激活方案）"),
    verified_by: Optional[str] = typer.Option(None, "--verified-by", help="实焊验证人（必填）"),
    continuity_passed: Optional[bool] = typer.Option(
        None, "--continuity-passed/--continuity-failed", help="万用表通断检查结果（缺省为未测）"
    ),
    power_on_passed: Optional[bool] = typer.Option(
        None, "--power-on-passed/--power-on-failed", help="上电功能测试结果（缺省为未测）"
    ),
    prototype_verified: bool = typer.Option(
        False,
        "--prototype-verified/--not-verified",
        help="是否标记样机已实焊验证（默认 False，须同时通过通断与上电测试及实时 DRC）",
    ),
    iron_tip_mm: Optional[float] = typer.Option(None, "--iron-tip-mm", help="烙铁头尺寸(mm)"),
    solder_wire_mm: Optional[float] = typer.Option(None, "--solder-wire-mm", help="焊锡丝线径(mm)"),
    notes: str = typer.Option("", "--notes", help="实焊备注"),
) -> None:
    """录入真实洞洞板实焊与上电验证记录（缺省为未测，不填测量结果不会写入通过）。"""
    if not verified_by or not verified_by.strip():
        typer.echo("录入实焊记录失败: 必须通过 --verified-by 明确填写实焊验证人。", err=True)
        raise typer.Exit(code=2)

    has_measurement = (
        continuity_passed is not None
        or power_on_passed is not None
        or bool(notes.strip())
        or iron_tip_mm is not None
        or solder_wire_mm is not None
    )
    if not has_measurement:
        typer.echo(
            "录入实焊记录失败: 未提供任何实测结果或备注（请至少填写 --continuity-passed/--continuity-failed、"
            "--power-on-passed/--power-on-failed 或 --notes）。",
            err=True,
        )
        raise typer.Exit(code=2)

    project = load_project(project_file)
    try:
        cand = resolve_candidate(project, candidate_id=candidate_id)
        ver = PrototypeVerification(
            prototype_verified=prototype_verified,
            verified_by=verified_by.strip(),
            verified_at=dt.datetime.now(dt.timezone.utc).isoformat(),
            iron_tip_mm=iron_tip_mm,
            solder_wire_mm=solder_wire_mm,
            continuity_passed=continuity_passed,
            power_on_passed=power_on_passed,
            bench_notes=notes,
        )
        saved = record_prototype_verification(
            project_file,
            candidate_id=cand.candidate_id,
            verification=ver,
            expected_project_revision=project.revision,
        )
    except (ValueError, KeyError, RevisionConflictError) as exc:
        typer.echo(f"录入实焊记录失败: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    saved_cand = resolve_candidate(saved, candidate_id=cand.candidate_id)
    saved_pv = saved_cand.prototype_verification
    hash_short = saved_pv.candidate_content_hash[:12] if (saved_pv and saved_pv.candidate_content_hash) else "none"
    drc_snap = saved_pv.drc_status_at_verification if saved_pv else None
    typer.echo(
        f"已记录实焊验证: candidate={cand.candidate_id} | "
        f"prototype_verified={ver.prototype_verified} | "
        f"continuity={ver.continuity_passed} | power_on={ver.power_on_passed} | "
        f"hash={hash_short} | drc_snapshot={drc_snap} | revision={saved.revision}"
    )


@app.command("web")
def web_cmd(
    host: str = typer.Option("127.0.0.1", "--host", help="监听主机地址（默认仅本机回环 127.0.0.1）"),
    port: int = typer.Option(8765, "--port", help="监听端口（默认 8765）"),
    workspace_root: Path = typer.Option(
        Path("."), "--workspace-root", "-w", help="工作区根目录（工程与导出沙箱根路径）"
    ),
    project: Optional[Path] = typer.Option(
        None, "--project", "-p", exists=True, help="启动时预加载的 .perfproj.json 工程文件"
    ),
    open_browser: bool = typer.Option(
        False, "--open/--no-open", help="启动后是否在默认浏览器中打开工作台页面"
    ),
) -> None:
    """启动 PerfPilot 本地可视化 Web 工作台（零新增第三方依赖，默认仅监听 127.0.0.1）。"""
    from perfpilot.web.server import create_workbench_server

    ws_root = workspace_root.resolve()
    try:
        server, _ = create_workbench_server(
            host=host,
            port=port,
            workspace_root=ws_root,
            initial_project_path=project.resolve() if project is not None else None,
        )
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"启动本地工作台失败: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    actual_host, actual_port = server.server_address[:2]
    url = f"http://{actual_host}:{actual_port}/"
    typer.echo(f"PerfPilot 本地可视化工作台已启动: {url}")
    typer.echo(f"工作区根目录: {ws_root}")
    typer.echo("按 Ctrl+C 停止服务。")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        typer.echo("正在关闭 PerfPilot 本地工作台...")
    finally:
        server.server_close()
