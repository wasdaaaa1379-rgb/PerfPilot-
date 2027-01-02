"""Workbench state management and business logic for PerfPilot local web UI."""

from __future__ import annotations

import datetime as dt
import json
import math
import re
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from perfpilot import geometry_kernel as gk
from perfpilot.drc import evaluate_candidate
from perfpilot.export.exporter import (
    ExportBundleResult,
    OverwritePolicy,
    export_manufacturing_package,
)
from perfpilot.export.guide_builder import (
    ExportBlockedError,
    _build_bom_summary,
    _build_soldering_guide_with_live_eval,
    resolve_candidate,
)
from perfpilot.export.svg_renderer import render_back_mirror_svg, render_front_svg
from perfpilot.export.viewer_3d import render_3d_viewer_html
from perfpilot.ingestion import (
    _is_smd_footprint,
    build_project_document,
    check_verification_gate,
    import_csv_netlist,
    import_json_netlist,
    import_kicad_netlist,
)
from perfpilot.library.boards import BOARD_PRESETS, get_board_preset
from perfpilot.library.footprints import FOOTPRINT_LIBRARY, get_footprint
from perfpilot.library.parts import PART_LIBRARY, resolve_libraries_for_netlist
from perfpilot.models.common import GridPoint
from perfpilot.models.constraints import LockedPlacement, normalize_pin_swap_map
from perfpilot.models.guide import SolderingGuide
from perfpilot.models.layout import DrcAndScoreReport, LayoutCandidate, RoutingSolution, SubScores
from perfpilot.models.project import (
    _STRUCTURAL_UNCERTAIN_PREFIXES,
    ProjectDocument,
    compute_candidate_content_hash,
    find_structural_netlist_errors,
)
from perfpilot.solver import VerificationGateError, solve_project
from perfpilot.solver.interactive_edit import (
    apply_add_manual_route,
    apply_component_edit,
    apply_delete_manual_route,
    apply_incremental_reroute,
    apply_lock_component,
    infer_source_candidate_id,
    is_edit_candidate_id,
)
from perfpilot.solver.placement import _candidate_pin_swaps
from perfpilot.solver.route_invalidation import compute_ratsnest_edges
from perfpilot.storage import load_project, save_project

_STRATEGY_OPTIONS: list[dict[str, str]] = [
    {
        "id": "easy_solder",
        "label": "易焊优先 (easy_solder)",
        "description": "优先降低焊接桥连、弯脚与背面飞线复杂度",
    },
    {
        "id": "signal_layout_first",
        "label": "信号布局优先 (signal_layout_first)",
        "description": "优先缩短模拟/关键信号与去耦电容距离",
    },
    {
        "id": "compact",
        "label": "紧凑优先 (compact)",
        "description": "优先压缩元器件占板面积与走线长度",
    },
]

_ALLOWED_CHECKLIST_FIELDS = frozenset(
    {"power_nets_checked", "ic_pins_checked", "polarity_checked"}
)

_BOARD_ORIGIN_RE = re.compile(r'data-board-origin-mm="([0-9.+-]+),([0-9.+-]+)"')
_VIEWBOX_RE = re.compile(r'viewBox="0 0 ([0-9.+-]+) ([0-9.+-]+)"')


class SandboxPathError(ValueError):
    """Raised when a requested path attempts to escape the allowed workspace sandbox."""


class EditConflictError(Exception):
    """Raised when an edit or solve commit conflicts with a newer edit_epoch or project change."""


def _sanitize_project_id(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", raw.strip()).replace("..", "-")
    cleaned = cleaned.strip(".-")
    return cleaned or "project"


def _normalize_str_set(values: list[str] | set[str] | str | None) -> set[str]:
    if values is None:
        return set()
    if isinstance(values, str):
        parts = re.split(r"[,;\s]+", values.strip())
        return {p.strip() for p in parts if p.strip()}
    return {str(v).strip() for v in values if str(v).strip()}


def _detect_format(filename: str, fmt: str) -> str:
    fmt_clean = (fmt or "auto").strip().lower()
    if fmt_clean != "auto":
        return fmt_clean
    ext = Path(filename or "").suffix.lower()
    if ext == ".csv":
        return "csv"
    if ext == ".net":
        return "kicad"
    return "json"


def _parse_svg_layout_metrics(svg_text: str) -> tuple[float, float, float, float]:
    origin_m = _BOARD_ORIGIN_RE.search(svg_text)
    if origin_m is None:
        bx, by = 14.0, 40.0
    else:
        bx, by = float(origin_m.group(1)), float(origin_m.group(2))
    vb_m = _VIEWBOX_RE.search(svg_text)
    if vb_m is None:
        cw, ch = 165.0, 120.0
    else:
        cw, ch = float(vb_m.group(1)), float(vb_m.group(2))
    return bx, by, cw, ch


def _is_structural_uncertain_item(item_id: str, blocking_kind: str) -> bool:
    return blocking_kind == "structural_error" or item_id.startswith(
        _STRUCTURAL_UNCERTAIN_PREFIXES
    )


@dataclass(frozen=True)
class _EditSnapshot:
    """Immutable deep-copied mutable slice for bounded session undo/redo."""

    candidates: list[LayoutCandidate]
    active_candidate_id: str | None
    locked_placements: list[LockedPlacement]
    soldering_guide: SolderingGuide | None
    source_candidate_by_edit_id: dict[str, str]


class WorkbenchService:
    """Thread-safe local workbench session wrapping PerfPilot core modules."""

    def __init__(
        self,
        workspace_root: Path | str,
        initial_project_path: Path | str | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.workspace_root = Path(workspace_root).resolve()
        self.projects_dir = (self.workspace_root / "projects").resolve()
        self.exports_dir = (self.workspace_root / "exports").resolve()

        self._doc: ProjectDocument | None = None
        self._saved_path: str | None = None
        self._import_warnings: list[str] = []
        self._last_export: dict[str, Any] | None = None
        self._undo_stack: list[_EditSnapshot] = []
        self._redo_stack: list[_EditSnapshot] = []
        self._max_history: int = 100
        self._edit_epoch: int = 0
        self._dirty: bool = False
        self._source_candidate_by_edit_id: dict[str, str] = {}

        if initial_project_path is not None:
            init_p = Path(initial_project_path).resolve()
            doc = load_project(init_p)
            self._doc = doc
            if init_p.is_relative_to(self.projects_dir):
                self._saved_path = init_p.relative_to(self.workspace_root).as_posix()
            else:
                self._saved_path = None

    def _reset_edit_session(self) -> None:
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._source_candidate_by_edit_id.clear()
        self._dirty = False
        self._edit_epoch += 1

    def _capture_edit_snapshot(self, doc: ProjectDocument) -> _EditSnapshot:
        return _EditSnapshot(
            candidates=[c.model_copy(deep=True) for c in doc.candidates],
            active_candidate_id=doc.active_candidate_id,
            locked_placements=[lp.model_copy(deep=True) for lp in doc.constraints.locked_placements],
            soldering_guide=(
                doc.soldering_guide.model_copy(deep=True)
                if doc.soldering_guide is not None
                else None
            ),
            source_candidate_by_edit_id=dict(self._source_candidate_by_edit_id),
        )

    def _restore_edit_snapshot(
        self, doc: ProjectDocument, snap: _EditSnapshot
    ) -> ProjectDocument:
        new_constraints = doc.constraints.model_copy(
            update={
                "locked_placements": [
                    lp.model_copy(deep=True) for lp in snap.locked_placements
                ]
            }
        )
        restored = doc.model_copy(
            update={
                "candidates": [c.model_copy(deep=True) for c in snap.candidates],
                "active_candidate_id": snap.active_candidate_id,
                "constraints": new_constraints,
                "soldering_guide": (
                    snap.soldering_guide.model_copy(deep=True)
                    if snap.soldering_guide is not None
                    else None
                ),
            }
        )
        restored._validate_project_invariants()
        self._source_candidate_by_edit_id = dict(snap.source_candidate_by_edit_id)
        return restored

    def _push_undo_snapshot(self, snap: _EditSnapshot) -> None:
        self._undo_stack.append(snap)
        if len(self._undo_stack) > self._max_history:
            self._undo_stack.pop(0)
        self._redo_stack.clear()
        self._edit_epoch += 1
        self._dirty = True

    # --- Strict sandbox helpers ---

    def _validate_rel_parts(self, rel_path: str, strip_prefix: str) -> list[str]:
        if not isinstance(rel_path, str) or not rel_path.strip():
            raise SandboxPathError("路径不能为空。")
        raw = rel_path.strip()
        if "\x00" in raw:
            raise SandboxPathError("路径包含非法空字符。")
        if raw.startswith(("/", "\\")) or ":" in raw:
            raise SandboxPathError(f"禁止使用绝对路径或盘符路径: {rel_path!r}")
        if Path(raw).is_absolute():
            raise SandboxPathError(f"禁止使用绝对路径: {rel_path!r}")

        posix_str = raw.replace("\\", "/")
        parts = [p for p in PurePosixPath(posix_str).parts if p not in ("", ".")]
        if not parts:
            raise SandboxPathError(f"无效的相对路径: {rel_path!r}")
        if any(p == ".." for p in parts):
            raise SandboxPathError(f"检测到路径穿越，已拒绝: {rel_path!r}")

        if parts[0] == strip_prefix:
            parts = parts[1:]
        if not parts:
            raise SandboxPathError(f"路径必须指向具体文件: {rel_path!r}")
        return parts

    def _check_no_symlinks_under(self, base_dir: Path, parts: list[str]) -> Path:
        if base_dir.exists() and base_dir.is_symlink():
            raise SandboxPathError(f"沙箱根目录不可为符号链接: {base_dir}")
        cur = base_dir
        for part in parts:
            cur = cur / part
            if cur.exists() and cur.is_symlink():
                raise SandboxPathError(f"拒绝访问符号链接: {cur.name}")
        resolved = cur.resolve()
        if not resolved.is_relative_to(base_dir):
            raise SandboxPathError(f"目标路径越界，已拒绝: {resolved}")
        return resolved

    def _resolve_project_path(self, rel_path: str) -> Path:
        parts = self._validate_rel_parts(rel_path, strip_prefix="projects")
        if any(p == ".snapshots" for p in parts):
            raise SandboxPathError("禁止直接读写 .snapshots 备份目录。")
        if not parts[-1].endswith(".perfproj.json"):
            raise SandboxPathError("工程文件名必须以 .perfproj.json 结尾。")
        return self._check_no_symlinks_under(self.projects_dir, parts)

    def resolve_export_file(self, rel_path: str) -> Path:
        """Resolve a downloadable file strictly inside workspace_root/exports/."""
        parts = self._validate_rel_parts(rel_path, strip_prefix="exports")
        resolved = self._check_no_symlinks_under(self.exports_dir, parts)
        if not resolved.exists() or not resolved.is_file():
            raise FileNotFoundError(f"导出文件不存在: {rel_path}")
        return resolved

    # --- 1. Workspace projects listing, open & save ---

    def list_workspace_projects(self) -> list[dict[str, Any]]:
        """List non-symlink *.perfproj.json files under workspace_root/projects/."""
        with self._lock:
            if not self.projects_dir.exists() or self.projects_dir.is_symlink():
                return []
            items: list[dict[str, Any]] = []
            for p in sorted(self.projects_dir.glob("*.perfproj.json")):
                if p.is_symlink():
                    continue
                resolved = p.resolve()
                if not resolved.is_relative_to(self.projects_dir) or not resolved.is_file():
                    continue
                rel = resolved.relative_to(self.workspace_root).as_posix()
                entry: dict[str, Any] = {
                    "rel_path": rel,
                    "filename": resolved.name,
                    "project_id": resolved.stem,
                    "name": resolved.stem,
                    "revision": None,
                    "schema_version": None,
                    "updated_at": None,
                    "board_preset": None,
                    "components_count": 0,
                    "nets_count": 0,
                    "candidates_count": 0,
                    "valid": True,
                    "error": None,
                }
                try:
                    raw = json.loads(resolved.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        entry["project_id"] = raw.get("project_id", entry["project_id"])
                        entry["name"] = raw.get("name", entry["name"])
                        entry["revision"] = raw.get("revision")
                        entry["schema_version"] = raw.get("schema_version")
                        entry["updated_at"] = raw.get("updated_at")
                        board_d = raw.get("board") or {}
                        entry["board_preset"] = board_d.get("preset_id")
                        nl_d = raw.get("netlist") or {}
                        entry["components_count"] = len(nl_d.get("components") or [])
                        entry["nets_count"] = len(nl_d.get("nets") or [])
                        entry["candidates_count"] = len(raw.get("candidates") or [])
                except (OSError, ValueError, TypeError) as exc:
                    entry["valid"] = False
                    entry["error"] = str(exc)
                items.append(entry)
            return items

    def open_workspace_project(self, rel_path: str) -> dict[str, Any]:
        """Load an existing project strictly inside workspace_root/projects/."""
        with self._lock:
            target = self._resolve_project_path(rel_path)
            if not target.exists():
                raise FileNotFoundError(f"工程文件不存在: {rel_path}")
            doc = load_project(target)
            self._doc = doc
            self._saved_path = target.relative_to(self.workspace_root).as_posix()
            self._import_warnings = []
            self._last_export = None
            self._reset_edit_session()
            return self.get_state()

    def open_project_content(self, filename: str, json_text: str) -> dict[str, Any]:
        """Load a .perfproj.json uploaded as text and evaluate live gate/DRC."""
        with self._lock:
            if not isinstance(json_text, str) or not json_text.strip():
                raise ValueError("上传的工程文件内容为空。")
            doc = ProjectDocument.model_validate_json(json_text)
            self._doc = doc
            self._saved_path = None
            self._import_warnings = []
            self._last_export = None
            self._reset_edit_session()
            return self.get_state()

    def save_current_project(self, rel_path: str | None = None) -> dict[str, Any]:
        """Atomically save current project inside workspace_root/projects/*.perfproj.json."""
        with self._lock:
            doc = self._require_doc()
            chosen = rel_path.strip() if isinstance(rel_path, str) and rel_path.strip() else None
            if chosen is None:
                if self._saved_path:
                    chosen = self._saved_path
                else:
                    chosen = f"projects/{_sanitize_project_id(doc.project_id)}.perfproj.json"
            target = self._resolve_project_path(chosen)
            saved = save_project(
                doc,
                target,
                actor_id="web",
                operation_type="web_save",
                summary=f"Web workbench save {target.name}",
            )
            self._doc = saved
            self._saved_path = target.relative_to(self.workspace_root).as_posix()
            self._dirty = False
            return {
                "saved_path": self._saved_path,
                "revision": saved.revision,
                "state": self.get_state(),
            }

    # --- 2. Netlist import (never auto-confirms) ---

    def import_netlist_text(
        self,
        filename: str,
        content: str,
        fmt: str = "auto",
        nets_csv_content: str | None = None,
        board_preset: str = "perf_5x7cm",
        project_name: str | None = None,
        split_bare_headers: bool = True,
        mated_plug_refdes: list[str] | set[str] | str | None = None,
        external_supply_nets: list[str] | set[str] | str | None = None,
        independent_refdes: list[str] | set[str] | str | None = None,
    ) -> dict[str, Any]:
        """Import KiCad/JSON/CSV netlist text without auto-confirming verification flags."""
        with self._lock:
            if not isinstance(content, str) or not content.strip():
                raise ValueError("网表内容不能为空。")
            resolved_fmt = _detect_format(filename, fmt)
            if resolved_fmt not in ("kicad", "json", "csv"):
                raise ValueError(f"不支持的网表格式: {resolved_fmt}")

            mated_set = _normalize_str_set(mated_plug_refdes)
            ext_supply_set = _normalize_str_set(external_supply_nets)
            indep_set = _normalize_str_set(independent_refdes)
            board_spec = get_board_preset(board_preset)

            with tempfile.TemporaryDirectory(prefix="perfpilot_web_import_") as tmp_dir:
                tmp_root = Path(tmp_dir)
                if resolved_fmt == "kicad":
                    src_file = tmp_root / "input.net"
                    src_file.write_text(content, encoding="utf-8")
                    ing = import_kicad_netlist(
                        src_file,
                        split_bare_headers=bool(split_bare_headers),
                        mated_plug_refdes=mated_set,
                        external_supply_nets=ext_supply_set,
                        independent_refdes=indep_set,
                    )
                elif resolved_fmt == "json":
                    src_file = tmp_root / "input.json"
                    src_file.write_text(content, encoding="utf-8")
                    ing = import_json_netlist(
                        src_file,
                        split_bare_headers=bool(split_bare_headers),
                        mated_plug_refdes=mated_set,
                    )
                else:
                    if not isinstance(nets_csv_content, str) or not nets_csv_content.strip():
                        raise ValueError("CSV 格式导入必须同时提供网络表 CSV (nets_csv_content)。")
                    comp_file = tmp_root / "components.csv"
                    nets_file = tmp_root / "nets.csv"
                    comp_file.write_text(content, encoding="utf-8")
                    nets_file.write_text(nets_csv_content, encoding="utf-8")
                    ing = import_csv_netlist(
                        comp_file,
                        nets_file,
                        split_bare_headers=bool(split_bare_headers),
                        mated_plug_refdes=mated_set,
                    )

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

            raw_stem = Path(filename or "imported").stem
            proj_name = (project_name or "").strip() or raw_stem or "未命名工程"
            proj_id = _sanitize_project_id(raw_stem or proj_name)
            doc = build_project_document(
                ing,
                board_spec,
                name=proj_name,
                project_id=proj_id,
            )
            self._doc = doc
            self._saved_path = None
            self._import_warnings = list(ing.warnings)
            self._last_export = None
            self._reset_edit_session()
            return self.get_state()

    # --- 3. Explicit per-item manual review (no auto-confirm / batch skip) ---

    def update_review(self, action_payload: dict[str, Any]) -> dict[str, Any]:
        """Apply a single explicit user review action without bypassing structural errors."""
        with self._lock:
            doc = self._require_doc()
            if not isinstance(action_payload, dict):
                raise ValueError("核对请求必须是 JSON 对象。")
            action = str(action_payload.get("action") or "").strip()

            if action == "set_uncertain_resolved":
                item_id = str(action_payload.get("item_id") or "").strip()
                resolved = bool(action_payload.get("resolved", False))
                self._set_uncertain_resolved(doc, item_id, resolved)
            elif action == "set_component_polarity_verified":
                refdes = str(action_payload.get("refdes") or "").strip()
                verified = bool(action_payload.get("verified", False))
                self._set_component_polarity_verified(doc, refdes, verified)
            elif action == "set_net_verified":
                net_id = str(action_payload.get("net_id") or "").strip()
                verified = bool(action_payload.get("verified", False))
                self._set_net_verified(doc, net_id, verified)
            elif action == "set_net_external_supply":
                net_id = str(action_payload.get("net_id") or "").strip()
                confirmed = bool(action_payload.get("confirmed", False))
                self._set_net_external_supply(doc, net_id, confirmed)
            elif action == "set_checklist_flag":
                field = str(action_payload.get("field") or "").strip()
                value = bool(action_payload.get("value", False))
                self._set_checklist_flag(doc, field, value)
            elif action == "override_component_part":
                refdes = str(action_payload.get("refdes") or "").strip()
                part_def_id = str(action_payload.get("part_def_id") or "").strip()
                footprint_id = str(action_payload.get("footprint_id") or "").strip()
                self._override_component_part(doc, refdes, part_def_id, footprint_id)
            else:
                raise ValueError(f"不支持的核对操作: {action!r}")

            return self.get_state()

    def _recompute_all_uncertains_resolved(self, doc: ProjectDocument) -> None:
        doc.netlist.verification_checklist.all_uncertains_resolved = all(
            u.resolved for u in doc.netlist.uncertain_items
        )

    def _set_uncertain_resolved(
        self, doc: ProjectDocument, item_id: str, resolved: bool
    ) -> None:
        target = next((u for u in doc.netlist.uncertain_items if u.item_id == item_id), None)
        if target is None:
            raise ValueError(f"未找到待核对项: {item_id!r}")
        if _is_structural_uncertain_item(target.item_id, target.blocking_kind):
            raise ValueError(
                f"结构性硬错误 {item_id!r} 不可勾选跳过，必须修正源网表后重新导入。"
            )
        if target.item_id.startswith("unc_floating_supply_"):
            raise ValueError(
                f"待核对项 {item_id!r} 对应单脚悬空电源/地网，不可在此直接勾选；"
                "请在网络核对表中对对应网络显式勾选「外部供电点确认 (external_supply_confirmed)」。"
            )
        target.resolved = resolved
        self._recompute_all_uncertains_resolved(doc)

    def _set_component_polarity_verified(
        self, doc: ProjectDocument, refdes: str, verified: bool
    ) -> None:
        comp = next((c for c in doc.netlist.components if c.refdes == refdes), None)
        if comp is None:
            raise ValueError(f"未找到器件位号: {refdes!r}")
        comp.polarity_verified = verified

    def _set_net_verified(
        self, doc: ProjectDocument, net_id: str, verified: bool
    ) -> None:
        net = next((n for n in doc.netlist.nets if n.net_id == net_id), None)
        if net is None:
            raise ValueError(f"未找到网络: {net_id!r}")
        net.verified_by_user = verified

    def _set_net_external_supply(
        self, doc: ProjectDocument, net_id: str, confirmed: bool
    ) -> None:
        net = next((n for n in doc.netlist.nets if n.net_id == net_id), None)
        if net is None:
            raise ValueError(f"未找到网络: {net_id!r}")
        if net.net_status != "single_pin_floating" or net.net_class not in ("power", "ground"):
            raise ValueError(
                f"网络 {net_id!r} 不是单脚悬空电源/地网（当前 net_status={net.net_status}, "
                f"net_class={net.net_class}），无法设置外部供电点确认。"
            )
        net.external_supply_confirmed = confirmed

        for item in doc.netlist.uncertain_items:
            if not item.item_id.startswith("unc_floating_supply_"):
                continue
            prefix = f"unc_floating_supply_{item.target_ref}_"
            if item.item_id.startswith(prefix):
                target_net = item.item_id[len(prefix) :]
                if target_net in (net.net_id, net.name):
                    item.resolved = confirmed
        self._recompute_all_uncertains_resolved(doc)

    def _set_checklist_flag(
        self, doc: ProjectDocument, field: str, value: bool
    ) -> None:
        if field not in _ALLOWED_CHECKLIST_FIELDS:
            raise ValueError(
                f"字段 {field!r} 不允许直接修改；仅允许修改 {sorted(_ALLOWED_CHECKLIST_FIELDS)}。"
            )
        setattr(doc.netlist.verification_checklist, field, value)

    def _override_component_part(
        self,
        doc: ProjectDocument,
        refdes: str,
        part_def_id: str,
        footprint_id: str,
    ) -> None:
        comp_idx = next(
            (i for i, c in enumerate(doc.netlist.components) if c.refdes == refdes),
            None,
        )
        if comp_idx is None:
            raise ValueError(f"未找到器件位号: {refdes!r}")

        merged_parts = {**PART_LIBRARY, **doc.parts}
        merged_fps = {**FOOTPRINT_LIBRARY, **doc.footprints}

        if part_def_id not in merged_parts:
            raise ValueError(f"未知器件库模型: {part_def_id!r}")
        part_def = merged_parts[part_def_id]

        if footprint_id not in merged_fps:
            raise ValueError(f"未知封装模型: {footprint_id!r}")
        if footprint_id not in part_def.compatible_footprint_ids:
            raise ValueError(
                f"封装 {footprint_id!r} 与器件模型 {part_def_id!r} 不兼容；"
                f"可选兼容封装: {part_def.compatible_footprint_ids}"
            )

        valid_pins = {p.logical_pin for p in part_def.pins}
        connected_pins = {
            node.logical_pin
            for net in doc.netlist.nets
            for node in net.nodes
            if node.refdes == refdes
        }
        missing_pins = sorted(connected_pins - valid_pins)
        if missing_pins:
            raise ValueError(
                f"器件 {refdes} 当前已连接引脚 {missing_pins} 不存在于目标模型 {part_def_id!r} 中，无法替换。"
            )

        updated_netlist = doc.netlist.model_copy(deep=True)
        target_comp = updated_netlist.components[comp_idx]
        target_comp.part_def_id = part_def_id
        target_comp.footprint_id = footprint_id
        target_comp.preferred_variant_id = None
        target_comp.nc_pins = [p for p in target_comp.nc_pins if p in valid_pins]
        target_comp.polarity_verified = False

        new_parts, new_fps = resolve_libraries_for_netlist(
            updated_netlist, parts_lib=merged_parts, footprints_lib=merged_fps
        )
        updated_doc = ProjectDocument.model_validate(
            doc.model_copy(
                update={
                    "netlist": updated_netlist,
                    "parts": new_parts,
                    "footprints": new_fps,
                    "candidates": [],
                    "active_candidate_id": None,
                    "soldering_guide": None,
                }
            ).model_dump(mode="python")
        )
        self._doc = updated_doc
        self._last_export = None
        self._reset_edit_session()

    # --- 4. Board preset, strategy & solve ---

    def set_board_preset(self, preset_id: str) -> dict[str, Any]:
        """Switch board preset; clears stale candidates if board dimensions changed."""
        with self._lock:
            doc = self._require_doc()
            new_board = get_board_preset(preset_id)
            changed = (
                doc.board.preset_id != new_board.preset_id
                or doc.board.cols != new_board.cols
                or doc.board.rows != new_board.rows
            )
            if changed:
                self._doc = doc.model_copy(
                    update={
                        "board": new_board,
                        "candidates": [],
                        "active_candidate_id": None,
                        "soldering_guide": None,
                    }
                )
                self._last_export = None
                self._reset_edit_session()
            return self.get_state()

    def run_solve(
        self,
        strategy_profile: str = "easy_solder",
        timeout_sec: float = 15.0,
        seed: int = 42,
        *,
        expected_edit_epoch: int | None = None,
    ) -> dict[str, Any]:
        """Run solver strictly with confirm_verified=False, double-checking edit_epoch outside lock."""
        if strategy_profile not in ("easy_solder", "signal_layout_first", "compact"):
            raise ValueError(f"不支持的策略配置: {strategy_profile!r}")
        if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, (int, float)):
            raise ValueError("求解超时必须为数值。")
        timeout_val = float(timeout_sec)
        if not math.isfinite(timeout_val) or timeout_val <= 0.5 or timeout_val > 120.0:
            raise ValueError("求解超时必须在 0.5 ~ 120 秒之间。")
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise ValueError("seed 必须为整数。")
        seed_val = int(seed)
        if expected_edit_epoch is not None and (
            isinstance(expected_edit_epoch, bool) or not isinstance(expected_edit_epoch, int)
        ):
            raise ValueError("expected_edit_epoch 必须为整数。")

        with self._lock:
            doc = self._require_doc()
            if expected_edit_epoch is not None and expected_edit_epoch != self._edit_epoch:
                raise EditConflictError(
                    f"编辑代际已过期（期望 edit_epoch={expected_edit_epoch}，当前为 {self._edit_epoch}），请刷新后重试。"
                )
            source_epoch = self._edit_epoch
            source_project_id = doc.project_id
            source_doc_ref = doc
            work_doc = doc.model_copy(deep=True)

        cand = solve_project(
            work_doc,
            strategy_profile=strategy_profile,  # type: ignore[arg-type]
            timeout_sec=timeout_val,
            seed=seed_val,
            confirm_verified=False,
        )

        with self._lock:
            cur_doc = self._doc
            if (
                cur_doc is None
                or cur_doc is not source_doc_ref
                or cur_doc.project_id != source_project_id
                or self._edit_epoch != source_epoch
            ):
                raise EditConflictError(
                    f"求解期间工程状态已变化（源 edit_epoch={source_epoch}，当前为 {self._edit_epoch}），已放弃写回以防覆盖。"
                )

            existing_ids = {c.candidate_id for c in cur_doc.candidates}
            if cand.candidate_id in existing_ids:
                suffix = len(cur_doc.candidates) + 1
                new_id = f"{cand.candidate_id}_r{suffix}"
                while new_id in existing_ids:
                    suffix += 1
                    new_id = f"{cand.candidate_id}_r{suffix}"
                cand = cand.model_copy(update={"candidate_id": new_id})

            updated_guide = cur_doc.soldering_guide
            if (
                updated_guide is not None
                and updated_guide.candidate_content_hash != cand.candidate_content_hash
            ):
                updated_guide = updated_guide.model_copy(update={"is_outdated": True})

            self._doc = cur_doc.model_copy(
                update={
                    "candidates": [*cur_doc.candidates, cand],
                    "active_candidate_id": cand.candidate_id,
                    "soldering_guide": updated_guide,
                }
            )
            self._edit_epoch += 1
            self._dirty = True
            return self.get_state()

    def reroute_active_candidate(
        self,
        *,
        mode: str = "unrouted_only",
        target_nets: list[str] | None = None,
        timeout_sec: float = 5.0,
        expected_edit_epoch: int | None = None,
    ) -> dict[str, Any]:
        """Run incremental or full-keep-placements reroute outside lock with double edit_epoch guard."""
        if not isinstance(mode, str) or mode not in (
            "unrouted_only",
            "affected_nets",
            "full_keep_placements",
        ):
            raise ValueError(
                f"不支持的重布模式: {mode!r}；仅支持 ['affected_nets', 'full_keep_placements', 'unrouted_only']。"
            )
        if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, (int, float)):
            raise ValueError("timeout_sec 必须为数值。")
        timeout_val = float(timeout_sec)
        if not math.isfinite(timeout_val) or timeout_val < 0.5 or timeout_val > 60.0:
            raise ValueError("重布超时 timeout_sec 必须在 0.5 ~ 60.0 秒之间。")
        if expected_edit_epoch is not None and (
            isinstance(expected_edit_epoch, bool) or not isinstance(expected_edit_epoch, int)
        ):
            raise ValueError("expected_edit_epoch 必须为整数。")
        if target_nets is not None:
            if not isinstance(target_nets, list) or not all(
                isinstance(item, str) for item in target_nets
            ):
                raise ValueError("target_nets 必须为字符串列表。")

        with self._lock:
            doc = self._require_doc()
            if expected_edit_epoch is not None and expected_edit_epoch != self._edit_epoch:
                raise EditConflictError(
                    f"编辑代际已过期（期望 edit_epoch={expected_edit_epoch}，当前为 {self._edit_epoch}），请刷新后重试。"
                )
            source_epoch = self._edit_epoch
            source_project_id = doc.project_id
            source_doc_ref = doc
            before_snap = self._capture_edit_snapshot(doc)
            work_doc = doc.model_copy(deep=True)

        res = apply_incremental_reroute(
            work_doc,
            mode=mode,
            target_nets=target_nets,
            timeout_sec=timeout_val,
        )

        with self._lock:
            cur_doc = self._doc
            if (
                cur_doc is None
                or cur_doc is not source_doc_ref
                or cur_doc.project_id != source_project_id
                or self._edit_epoch != source_epoch
            ):
                raise EditConflictError(
                    f"局部重布期间工程状态已变化（源 edit_epoch={source_epoch}，当前为 {self._edit_epoch}），已放弃写回以防覆盖。"
                )
            self._push_undo_snapshot(before_snap)
            self._doc = res.doc
            if res.source_candidate_id is not None:
                self._source_candidate_by_edit_id[res.candidate_id] = res.source_candidate_id
            return self.get_state()

    def select_candidate(self, candidate_id: str) -> dict[str, Any]:
        """Switch active candidate among existing candidates."""
        with self._lock:
            doc = self._require_doc()
            if not any(c.candidate_id == candidate_id for c in doc.candidates):
                raise ValueError(f"未找到候选方案: {candidate_id!r}")
            self._doc = doc.model_copy(update={"active_candidate_id": candidate_id})
            return self.get_state()

    # --- 4b. Interactive component edit, lock, and dual-stack undo/redo ---

    def edit_component(
        self,
        *,
        refdes: str,
        origin: dict[str, Any] | None = None,
        rotation: int | None = None,
        variant_id: str | None = None,
        pin_swap_map: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Apply a single component geometry edit with Copy-on-Edit and bounded undo stack."""
        with self._lock:
            doc = self._require_doc()
            before_snap = self._capture_edit_snapshot(doc)
            res = apply_component_edit(
                doc,
                refdes=refdes,
                origin=origin,
                rotation=rotation,
                variant_id=variant_id,
                pin_swap_map=pin_swap_map,
            )
            self._push_undo_snapshot(before_snap)
            self._doc = res.doc
            if res.source_candidate_id is not None:
                self._source_candidate_by_edit_id[res.candidate_id] = res.source_candidate_id
            return self.get_state()

    def lock_component(self, *, refdes: str, locked: bool) -> dict[str, Any]:
        """Lock or unlock a component on an edit candidate and record in undo stack."""
        with self._lock:
            doc = self._require_doc()
            before_snap = self._capture_edit_snapshot(doc)
            res = apply_lock_component(doc, refdes=refdes, locked=locked)
            self._push_undo_snapshot(before_snap)
            self._doc = res.doc
            if res.source_candidate_id is not None:
                self._source_candidate_by_edit_id[res.candidate_id] = res.source_candidate_id
            return self.get_state()

    def add_manual_route(
        self,
        *,
        route_type: str,
        net_id: str,
        points: list[dict[str, Any]],
        routing_method: str | None = None,
    ) -> dict[str, Any]:
        """Add a manual route on an edit candidate and push onto the shared undo/redo stack."""
        with self._lock:
            doc = self._require_doc()
            before_snap = self._capture_edit_snapshot(doc)
            res = apply_add_manual_route(
                doc,
                route_type=route_type,
                net_id=net_id,
                points=points,
                routing_method=routing_method,
            )
            self._push_undo_snapshot(before_snap)
            self._doc = res.doc
            if res.source_candidate_id is not None:
                self._source_candidate_by_edit_id[res.candidate_id] = res.source_candidate_id
            return self.get_state()

    def delete_manual_route(self, *, route_type: str, route_id: str) -> dict[str, Any]:
        """Delete an authoritative route on an edit candidate and push onto the shared undo/redo stack."""
        with self._lock:
            doc = self._require_doc()
            before_snap = self._capture_edit_snapshot(doc)
            res = apply_delete_manual_route(
                doc,
                route_type=route_type,
                route_id=route_id,
            )
            self._push_undo_snapshot(before_snap)
            self._doc = res.doc
            if res.source_candidate_id is not None:
                self._source_candidate_by_edit_id[res.candidate_id] = res.source_candidate_id
            return self.get_state()

    def undo_edit(self) -> dict[str, Any]:
        """Undo the most recent interactive edit or lock operation."""
        with self._lock:
            doc = self._require_doc()
            if not self._undo_stack:
                raise ValueError("没有可撤销的编辑操作。")
            cur_snap = self._capture_edit_snapshot(doc)
            prev_snap = self._undo_stack.pop()
            self._redo_stack.append(cur_snap)
            if len(self._redo_stack) > self._max_history:
                self._redo_stack.pop(0)
            self._doc = self._restore_edit_snapshot(doc, prev_snap)
            self._edit_epoch += 1
            self._dirty = True
            return self.get_state()

    def redo_edit(self) -> dict[str, Any]:
        """Redo the most recently undone interactive edit or lock operation."""
        with self._lock:
            doc = self._require_doc()
            if not self._redo_stack:
                raise ValueError("没有可重做的编辑操作。")
            cur_snap = self._capture_edit_snapshot(doc)
            next_snap = self._redo_stack.pop()
            self._undo_stack.append(cur_snap)
            if len(self._undo_stack) > self._max_history:
                self._undo_stack.pop(0)
            self._doc = self._restore_edit_snapshot(doc, next_snap)
            self._edit_epoch += 1
            self._dirty = True
            return self.get_state()

    # --- 5. SVG / 3D preview & DRC risk location ---

    def _build_diagnostic_guide(
        self,
        doc: ProjectDocument,
        cand: LayoutCandidate,
        live_eval: Any,
    ) -> SolderingGuide:
        content_hash = compute_candidate_content_hash(
            doc.board,
            doc.netlist,
            doc.parts,
            doc.footprints,
            cand,
            doc.constraints,
        )
        return SolderingGuide(
            candidate_id=cand.candidate_id,
            candidate_revision=cand.candidate_revision,
            guide_revision=1,
            generated_at=dt.datetime.now(dt.timezone.utc).isoformat(),
            candidate_content_hash=content_hash,
            is_outdated=True,
            unacknowledged_risks=list(live_eval.violations[:6]),
            bom_summary=[],
            steps=[],
            multimeter_checks=[],
        )

    def get_svg_preview(
        self,
        view: str = "front",
        candidate_id: str | None = None,
    ) -> dict[str, Any]:
        """Render front or mirrored back 1:1 SVG with exact coordinate mapping metadata."""
        with self._lock:
            doc = self._require_doc()
            if view not in ("front", "back"):
                raise ValueError(f"view 必须为 'front' 或 'back'，收到: {view!r}")

            diagnostic_only = False
            diagnostic_reason: str | None = None
            try:
                guide, live_cand = _build_soldering_guide_with_live_eval(
                    doc, candidate_id=candidate_id
                )
            except ExportBlockedError as exc:
                cand = resolve_candidate(doc, candidate_id=candidate_id)
                live_eval = evaluate_candidate(
                    doc,
                    cand.placements,
                    cand.routing,
                    strategy_profile=cand.strategy_profile,
                    acknowledged_warning_ids=cand.evaluation.acknowledged_warning_ids,
                )
                live_cand = cand.model_copy(update={"evaluation": live_eval})
                guide = self._build_diagnostic_guide(doc, live_cand, live_eval)
                diagnostic_only = True
                diagnostic_reason = str(exc)

            svg_text = (
                render_front_svg(doc, live_cand, guide)
                if view == "front"
                else render_back_mirror_svg(doc, live_cand, guide)
            )
            bx, by, canvas_w, canvas_h = _parse_svg_layout_metrics(svg_text)
            board = doc.board
            return {
                "view": view,
                "candidate_id": live_cand.candidate_id,
                "diagnostic_only": diagnostic_only,
                "diagnostic_reason": diagnostic_reason,
                "svg": svg_text,
                "coord_mapping": {
                    "board_origin_x_mm": bx,
                    "board_origin_y_mm": by,
                    "canvas_width_mm": canvas_w,
                    "canvas_height_mm": canvas_h,
                    "board_width_mm": board.board_size_mm.width_mm,
                    "board_height_mm": board.board_size_mm.height_mm,
                    "edge_margin_left_mm": board.edge_margin_mm.left,
                    "edge_margin_top_mm": board.edge_margin_mm.top,
                    "pitch_mm": board.pitch_mm,
                    "cols": board.cols,
                    "rows": board.rows,
                    "mirrored": view == "back",
                },
            }

    def get_3d_preview_html(self, candidate_id: str | None = None) -> str:
        """Render offline Three.js 3D viewer HTML; blocked when structural errors or DRC fail."""
        with self._lock:
            doc = self._require_doc()
            guide, live_cand = _build_soldering_guide_with_live_eval(
                doc, candidate_id=candidate_id
            )
            return render_3d_viewer_html(doc, live_cand, guide)

    # --- 6. Official manufacturing bundle export (hard-gated) ---

    def export_bundle(
        self,
        overwrite_policy: OverwritePolicy = "versioned_filename",
        candidate_id: str | None = None,
    ) -> dict[str, Any]:
        """Export all 5 formal artifacts strictly through hard-gated export_manufacturing_package."""
        with self._lock:
            doc = self._require_doc()
            if overwrite_policy not in (
                "versioned_filename",
                "fail_if_exists",
                "overwrite_within_export_dir",
            ):
                raise ValueError(f"不支持的覆盖策略: {overwrite_policy!r}")

            res: ExportBundleResult = export_manufacturing_package(
                doc,
                workspace_root=self.workspace_root,
                candidate_id=candidate_id,
                overwrite_policy=overwrite_policy,
                include_3d_viewer=True,
            )
            self._doc = doc.model_copy(update={"soldering_guide": res.guide})

            file_specs = [
                ("front_svg", "正面 1:1 装配纸模 SVG", res.front_svg_path),
                ("back_mirror_svg", "背面镜像 1:1 焊接纸模 SVG", res.back_mirror_svg_path),
                ("guide_md", "依赖 DAG 焊接指南 Markdown", res.guide_md_path),
                ("guide_json", "焊接指南结构化 JSON", res.guide_json_path),
                ("viewer_3d_html", "离线交互 3D 洞洞板 HTML", res.viewer_3d_html_path),
            ]
            files_out: list[dict[str, str]] = []
            for key, label, fpath in file_specs:
                if fpath is None:
                    continue
                rel_under_exports = fpath.resolve().relative_to(self.exports_dir).as_posix()
                rel_under_ws = fpath.resolve().relative_to(self.workspace_root).as_posix()
                files_out.append(
                    {
                        "key": key,
                        "label": label,
                        "filename": fpath.name,
                        "rel_path": rel_under_ws,
                        "download_url": f"/api/exports/{rel_under_exports}",
                    }
                )

            export_info = {
                "candidate_id": res.guide.candidate_id,
                "export_dir": res.export_dir.resolve().relative_to(self.workspace_root).as_posix(),
                "files": files_out,
                "bom_summary": [item.model_dump(mode="json") for item in res.guide.bom_summary],
                "unacknowledged_risks_count": len(res.guide.unacknowledged_risks),
            }
            self._last_export = export_info
            return export_info

    # --- Full state snapshot ---

    def _require_doc(self) -> ProjectDocument:
        if self._doc is None:
            raise ValueError("当前未加载任何工程，请先导入网表或打开已有工程。")
        return self._doc

    def _build_options_snapshot(self, doc: ProjectDocument | None) -> dict[str, Any]:
        board_presets = [
            {
                "preset_id": pid,
                "cols": spec.cols,
                "rows": spec.rows,
                "width_mm": spec.board_size_mm.width_mm,
                "height_mm": spec.board_size_mm.height_mm,
                "pitch_mm": spec.pitch_mm,
                "label": (
                    f"{pid} ({spec.cols}×{spec.rows} 孔, "
                    f"{spec.board_size_mm.width_mm:.0f}×{spec.board_size_mm.height_mm:.0f}mm)"
                ),
            }
            for pid, spec in BOARD_PRESETS.items()
        ]
        merged_parts = {**PART_LIBRARY, **(doc.parts if doc is not None else {})}
        merged_fps = {**FOOTPRINT_LIBRARY, **(doc.footprints if doc is not None else {})}

        part_options = [
            {
                "part_def_id": pid,
                "name": pdef.name,
                "part_family": pdef.part_family,
                "pin_count": len(pdef.pins),
                "is_polarized": pdef.is_polarized,
                "compatible_footprint_ids": list(pdef.compatible_footprint_ids),
            }
            for pid, pdef in sorted(merged_parts.items())
        ]
        footprint_options = [
            {
                "footprint_id": fid,
                "name": fdef.name,
                "category": fdef.category,
            }
            for fid, fdef in sorted(merged_fps.items())
        ]
        return {
            "board_presets": board_presets,
            "part_options": part_options,
            "footprint_options": footprint_options,
            "strategies": list(_STRATEGY_OPTIONS),
        }

    def _derive_violation_coords(
        self,
        doc: ProjectDocument,
        cand: LayoutCandidate,
        raw_coords: list[GridPoint],
        involved_refdes: list[str],
        involved_nets: list[str],
    ) -> list[GridPoint]:
        if raw_coords:
            return list(raw_coords)
        seen: set[GridPoint] = set()
        derived: list[GridPoint] = []
        pl_by_ref = {pl.refdes: pl for pl in cand.placements}
        for ref in involved_refdes:
            pl = pl_by_ref.get(ref)
            if pl is None:
                continue
            for pt in pl.pin_grid_map.values():
                if pt not in seen:
                    seen.add(pt)
                    derived.append(pt)
        if not derived and involved_nets:
            net_set = set(involved_nets)
            for net in doc.netlist.nets:
                if net.net_id not in net_set:
                    continue
                for node in net.nodes:
                    pl = pl_by_ref.get(node.refdes)
                    if pl is not None and node.logical_pin in pl.pin_grid_map:
                        pt = pl.pin_grid_map[node.logical_pin]
                        if pt not in seen:
                            seen.add(pt)
                            derived.append(pt)
        return derived

    def get_state(self) -> dict[str, Any]:
        """Return full Chinese-friendly JSON snapshot of workbench state, gate, and live DRC."""
        with self._lock:
            options = self._build_options_snapshot(self._doc)
            if self._doc is None:
                return {
                    "has_project": False,
                    "project": None,
                    "import_warnings": [],
                    "structural_errors": [],
                    "gate_passed": False,
                    "gate_blocking_reasons": [],
                    "components": [],
                    "nets": [],
                    "uncertain_items": [],
                    "verification_checklist": {
                        "power_nets_checked": False,
                        "ic_pins_checked": False,
                        "polarity_checked": False,
                        "all_uncertains_resolved": False,
                    },
                    "candidates": [],
                    "active_candidate_id": None,
                    "active_drc": None,
                    "placements_overlay": [],
                    "routes_overlay": [],
                    "ratsnest": [],
                    "locked_placements": [],
                    "edit_session": {
                        "can_undo": False,
                        "can_redo": False,
                        "undo_depth": 0,
                        "redo_depth": 0,
                        "dirty": False,
                        "edit_epoch": self._edit_epoch,
                        "source_candidate_id": None,
                    },
                    "bom_preview": [],
                    "last_export": None,
                    **options,
                }

            doc = self._doc
            structural_errors = find_structural_netlist_errors(doc.netlist, doc.parts)
            gate = check_verification_gate(doc.netlist, doc.parts, confirm_verified=False)

            pin_to_net: dict[tuple[str, str], str] = {}
            for net in doc.netlist.nets:
                for node in net.nodes:
                    pin_to_net[(node.refdes, node.logical_pin)] = net.net_id

            components_out: list[dict[str, Any]] = []
            for comp in doc.netlist.components:
                part_def = doc.parts.get(comp.part_def_id)
                fp_def = doc.footprints.get(comp.footprint_id)
                nc_set = set(comp.nc_pins)
                pin_rows: list[dict[str, Any]] = []
                if part_def is not None:
                    for p in part_def.pins:
                        pin_rows.append(
                            {
                                "logical_pin": p.logical_pin,
                                "pin_name": p.pin_name,
                                "electrical_type": p.electrical_type,
                                "connected_net_id": pin_to_net.get((comp.refdes, p.logical_pin)),
                                "is_nc": p.logical_pin in nc_set,
                            }
                        )
                components_out.append(
                    {
                        "refdes": comp.refdes,
                        "value": comp.value,
                        "part_number": comp.part_number,
                        "part_def_id": comp.part_def_id,
                        "part_name": part_def.name if part_def else comp.part_def_id,
                        "part_family": part_def.part_family if part_def else "generic",
                        "footprint_id": comp.footprint_id,
                        "footprint_name": fp_def.name if fp_def else comp.footprint_id,
                        "compatible_footprint_ids": (
                            list(part_def.compatible_footprint_ids) if part_def else [comp.footprint_id]
                        ),
                        "source_footprint": comp.source_footprint,
                        "is_smd_source": _is_smd_footprint(comp.source_footprint or ""),
                        "is_polarized": bool(part_def.is_polarized) if part_def else False,
                        "polarity_verified": comp.polarity_verified,
                        "header_interface_mode": comp.header_interface_mode,
                        "header_group_id": comp.header_group_id,
                        "independent_refdes": comp.independent_refdes,
                        "nc_pins": list(comp.nc_pins),
                        "pin_aliases": dict(comp.pin_aliases),
                        "pins": pin_rows,
                    }
                )

            nets_out: list[dict[str, Any]] = []
            for net in doc.netlist.nets:
                nets_out.append(
                    {
                        "net_id": net.net_id,
                        "name": net.name,
                        "net_class": net.net_class,
                        "net_status": net.net_status,
                        "pin_count": len(net.nodes),
                        "nodes": [
                            {"refdes": n.refdes, "logical_pin": n.logical_pin}
                            for n in net.nodes
                        ],
                        "verified_by_user": net.verified_by_user,
                        "external_supply_confirmed": net.external_supply_confirmed,
                        "needs_external_supply_confirm": (
                            net.net_status == "single_pin_floating"
                            and net.net_class in ("power", "ground")
                        ),
                    }
                )

            uncertains_out: list[dict[str, Any]] = []
            for u in doc.netlist.uncertain_items:
                is_struct = _is_structural_uncertain_item(u.item_id, u.blocking_kind)
                is_float_sup = u.item_id.startswith("unc_floating_supply_")
                can_confirm = (
                    u.blocking_kind == "confirmable" and not is_struct and not is_float_sup
                )
                uncertains_out.append(
                    {
                        "item_id": u.item_id,
                        "target_ref": u.target_ref,
                        "message": u.message,
                        "resolved": u.resolved,
                        "blocking_kind": u.blocking_kind,
                        "is_structural": is_struct,
                        "is_floating_supply": is_float_sup,
                        "can_confirm": can_confirm,
                    }
                )

            active_cand: LayoutCandidate | None = None
            if doc.candidates:
                try:
                    active_cand = resolve_candidate(doc, candidate_id=doc.active_candidate_id)
                except (KeyError, ValueError):
                    active_cand = doc.candidates[-1]

            candidates_out: list[dict[str, Any]] = []
            for c in doc.candidates:
                pv = c.prototype_verification
                candidates_out.append(
                    {
                        "candidate_id": c.candidate_id,
                        "candidate_revision": c.candidate_revision,
                        "candidate_content_hash": c.candidate_content_hash,
                        "strategy_profile": c.strategy_profile,
                        "solve_status": c.solve_status,
                        "solderability_status": c.evaluation.solderability_status,
                        "software_solderable": c.evaluation.software_solderable,
                        "overall_score": c.evaluation.overall_score,
                        "violation_count": len(c.evaluation.violations),
                        "unrouted_count": len(c.routing.unrouted_nets),
                        "prototype_verified": bool(pv.prototype_verified) if pv else False,
                    }
                )

            active_drc_out: dict[str, Any] | None = None
            placements_overlay: list[dict[str, Any]] = []
            routes_overlay: list[dict[str, Any]] = []
            prototype_verified = False
            prototype_verification_detail: dict[str, Any] | None = None

            if active_cand is not None:
                pv = active_cand.prototype_verification
                if pv is not None:
                    prototype_verified = bool(pv.prototype_verified)
                    prototype_verification_detail = pv.model_dump(mode="json")

                matching_guide = (
                    doc.soldering_guide
                    if doc.soldering_guide is not None
                    and doc.soldering_guide.candidate_id == active_cand.candidate_id
                    else None
                )
                live_eval = evaluate_candidate(
                    doc,
                    active_cand.placements,
                    active_cand.routing,
                    strategy_profile=active_cand.strategy_profile,
                    acknowledged_warning_ids=active_cand.evaluation.acknowledged_warning_ids,
                    soldering_guide=matching_guide,
                )

                violations_out: list[dict[str, Any]] = []
                for v in live_eval.violations:
                    pts = self._derive_violation_coords(
                        doc,
                        active_cand,
                        v.coords,
                        v.involved_refdes,
                        v.involved_nets,
                    )
                    grid_labels: list[str] = []
                    front_coords: list[dict[str, Any]] = []
                    back_coords: list[dict[str, Any]] = []
                    for pt in pts:
                        glbl = gk.format_grid_label(pt, doc.board)
                        f_mm = gk.grid_to_mm(pt, doc.board)
                        b_mm = gk.front_to_back_mm(f_mm, doc.board)
                        grid_labels.append(glbl)
                        front_coords.append(
                            {
                                "x_mm": round(f_mm.x_mm, 3),
                                "y_mm": round(f_mm.y_mm, 3),
                                "grid_x": pt.x,
                                "grid_y": pt.y,
                                "grid_label": glbl,
                            }
                        )
                        back_coords.append(
                            {
                                "x_mm": round(b_mm.x_mm, 3),
                                "y_mm": round(b_mm.y_mm, 3),
                                "grid_x": pt.x,
                                "grid_y": pt.y,
                                "grid_label": glbl,
                            }
                        )
                    violations_out.append(
                        {
                            "violation_id": v.violation_id,
                            "code": v.code,
                            "severity": v.severity,
                            "action_level": v.action_level,
                            "drc_layer": v.drc_layer,
                            "risk_origin": v.risk_origin,
                            "category": v.category,
                            "message": v.message,
                            "fix_hint": v.fix_hint,
                            "involved_refdes": list(v.involved_refdes),
                            "involved_nets": list(v.involved_nets),
                            "grid_labels": grid_labels,
                            "front_svg_coords_mm": front_coords,
                            "back_svg_coords_mm": back_coords,
                        }
                    )

                active_drc_out = {
                    "candidate_id": active_cand.candidate_id,
                    "candidate_revision": active_cand.candidate_revision,
                    "candidate_content_hash": active_cand.candidate_content_hash,
                    "strategy_profile": active_cand.strategy_profile,
                    "solve_status": active_cand.solve_status,
                    "drc_passed": live_eval.drc_passed,
                    "software_solderable": live_eval.software_solderable,
                    "solderability_status": live_eval.solderability_status,
                    "rank_tier": live_eval.rank_tier,
                    "requires_risk_ack": live_eval.requires_risk_ack,
                    "overall_score": live_eval.overall_score,
                    "sub_scores": live_eval.sub_scores.model_dump(mode="json"),
                    "metrics": live_eval.metrics.model_dump(mode="json"),
                    "unrouted_nets": [
                        u.model_dump(mode="json") for u in active_cand.routing.unrouted_nets
                    ],
                    "failure_reasons": [
                        fr.model_dump(mode="json") for fr in active_cand.failure_reasons
                    ],
                    "violations": violations_out,
                }

                comp_by_ref = {c.refdes: c for c in doc.netlist.components}
                locked_refdes_set = {lp.refdes for lp in doc.constraints.locked_placements}
                for pl in sorted(active_cand.placements, key=lambda p: p.refdes):
                    comp = comp_by_ref.get(pl.refdes)
                    part_def = doc.parts.get(comp.part_def_id) if comp is not None else None
                    fp_def = doc.footprints.get(comp.footprint_id) if comp is not None else None
                    variant = (
                        next((v for v in fp_def.mounting_variants if v.variant_id == pl.variant_id), None)
                        if fp_def is not None
                        else None
                    )
                    norm_swap = normalize_pin_swap_map(pl.pin_swap_map)
                    available_variants = (
                        [v.variant_id for v in fp_def.mounting_variants]
                        if fp_def is not None
                        else [pl.variant_id]
                    )
                    if comp is not None and part_def is not None and variant is not None:
                        available_pin_swaps = _candidate_pin_swaps(comp, part_def, variant)
                        if norm_swap not in available_pin_swaps:
                            available_pin_swaps = [norm_swap, *available_pin_swaps]
                    else:
                        available_pin_swaps = [norm_swap]
                    keepout_rect_mm = (
                        gk.transform_local_rect_to_board_mm(
                            variant.clearance_keepout_mm, pl.origin, pl.rotation, doc.board
                        ).model_dump(mode="json")
                        if variant is not None and variant.clearance_keepout_mm is not None
                        else None
                    )

                    pins_loc: list[dict[str, Any]] = []
                    for lpin, pt in sorted(pl.pin_grid_map.items()):
                        f_mm = gk.grid_to_mm(pt, doc.board)
                        b_mm = gk.front_to_back_mm(f_mm, doc.board)
                        pins_loc.append(
                            {
                                "logical_pin": lpin,
                                "physical_pin": pl.pin_swap_map.get(lpin, lpin),
                                "grid_label": gk.format_grid_label(pt, doc.board),
                                "front_mm": {"x_mm": round(f_mm.x_mm, 3), "y_mm": round(f_mm.y_mm, 3)},
                                "back_mm": {"x_mm": round(b_mm.x_mm, 3), "y_mm": round(b_mm.y_mm, 3)},
                            }
                        )
                    placements_overlay.append(
                        {
                            "refdes": pl.refdes,
                            "value": comp.value if comp is not None else "",
                            "variant_id": pl.variant_id,
                            "rotation": pl.rotation,
                            "origin": {"x": pl.origin.x, "y": pl.origin.y},
                            "origin_label": gk.format_grid_label(pl.origin, doc.board),
                            "is_locked": bool(pl.is_locked or pl.refdes in locked_refdes_set),
                            "pin_swap_map": norm_swap,
                            "available_variants": available_variants,
                            "available_pin_swaps": available_pin_swaps,
                            "body_rects_mm": [r.model_dump(mode="json") for r in pl.occupied_body_rects_mm],
                            "keepout_rect_mm": keepout_rect_mm,
                            "header_interface_mode": (
                                comp.header_interface_mode if comp is not None else None
                            ),
                            "pins": pins_loc,
                        }
                    )

                bom_preview = [
                    item.model_dump(mode="json")
                    for item in _build_bom_summary(doc, active_cand)
                ]
                ratsnest_out = compute_ratsnest_edges(doc, active_cand)

                def _serialize_route_entry(
                    r_type: str,
                    r_id: str,
                    n_id: str,
                    r_method: str,
                    pts: list[GridPoint],
                ) -> dict[str, Any]:
                    pts_grid: list[dict[str, int]] = []
                    front_mm: list[dict[str, float]] = []
                    back_mm: list[dict[str, float]] = []
                    for pt in pts:
                        fm = gk.grid_to_mm(pt, doc.board)
                        bm = gk.front_to_back_mm(fm, doc.board)
                        pts_grid.append({"x": pt.x, "y": pt.y})
                        front_mm.append({"x_mm": round(fm.x_mm, 3), "y_mm": round(fm.y_mm, 3)})
                        back_mm.append({"x_mm": round(bm.x_mm, 3), "y_mm": round(bm.y_mm, 3)})
                    return {
                        "route_type": r_type,
                        "route_id": r_id,
                        "net_id": n_id,
                        "routing_method": r_method,
                        "points_grid": pts_grid,
                        "front_mm": front_mm,
                        "back_mm": back_mm,
                    }

                for tr in active_cand.routing.bottom_bare_traces:
                    routes_overlay.append(
                        _serialize_route_entry(
                            "bottom_bare",
                            tr.trace_id,
                            tr.net_id,
                            tr.routing_method,
                            list(tr.path_points),
                        )
                    )
                for br in active_cand.routing.bent_lead_bridges:
                    routes_overlay.append(
                        _serialize_route_entry(
                            "bent_lead",
                            br.bridge_id,
                            br.net_id,
                            "bent_lead",
                            list(br.path_points),
                        )
                    )
                for jp in active_cand.routing.top_insulated_jumpers:
                    routes_overlay.append(
                        _serialize_route_entry(
                            "top_insulated",
                            jp.jumper_id,
                            jp.net_id,
                            jp.wire_spec,
                            list(jp.waypoints),
                        )
                    )
                for wire in active_cand.routing.bottom_insulated_wires:
                    routes_overlay.append(
                        _serialize_route_entry(
                            "bottom_insulated",
                            wire.wire_id,
                            wire.net_id,
                            wire.wire_spec,
                            list(wire.waypoints),
                        )
                    )
            else:
                ratsnest_out = []
                dummy_cand = LayoutCandidate(
                    candidate_id="preview_only",
                    candidate_content_hash="0" * 64,
                    solve_status="failed",
                    placements=[],
                    routing=RoutingSolution(),
                    evaluation=DrcAndScoreReport(
                        drc_passed=False,
                        software_solderable=False,
                        solderability_status="blocked_invalid",
                        rank_tier="invalid",
                        sub_scores=SubScores(
                            solderability=0.0,
                            signal_layout_score=0.0,
                            neatness=0.0,
                            compactness=0.0,
                        ),
                        overall_score=None,
                    ),
                )
                bom_preview = [
                    item.model_dump(mode="json")
                    for item in _build_bom_summary(doc, dummy_cand)
                ]

            source_candidate_id: str | None = None
            if active_cand is not None:
                source_candidate_id = self._source_candidate_by_edit_id.get(active_cand.candidate_id)
                if source_candidate_id is None and is_edit_candidate_id(active_cand.candidate_id):
                    source_candidate_id = infer_source_candidate_id(
                        active_cand.candidate_id, doc.candidates
                    )

            return {
                "has_project": True,
                "project": {
                    "project_id": doc.project_id,
                    "name": doc.name,
                    "revision": doc.revision,
                    "schema_version": doc.schema_version,
                    "created_at": doc.created_at,
                    "updated_at": doc.updated_at,
                    "board_preset": doc.board.preset_id,
                    "board_cols": doc.board.cols,
                    "board_rows": doc.board.rows,
                    "board_width_mm": doc.board.board_size_mm.width_mm,
                    "board_height_mm": doc.board.board_size_mm.height_mm,
                    "pitch_mm": doc.board.pitch_mm,
                    "saved_path": self._saved_path,
                    "prototype_verified": prototype_verified,
                    "prototype_verification": prototype_verification_detail,
                },
                "import_warnings": list(self._import_warnings),
                "structural_errors": structural_errors,
                "gate_passed": gate.passed,
                "gate_blocking_reasons": list(gate.blocking_reasons),
                "components": components_out,
                "nets": nets_out,
                "uncertain_items": uncertains_out,
                "verification_checklist": doc.netlist.verification_checklist.model_dump(
                    mode="json"
                ),
                "candidates": candidates_out,
                "active_candidate_id": active_cand.candidate_id if active_cand else None,
                "active_drc": active_drc_out,
                "placements_overlay": placements_overlay,
                "routes_overlay": routes_overlay,
                "ratsnest": ratsnest_out,
                "locked_placements": [
                    lp.model_dump(mode="json") for lp in doc.constraints.locked_placements
                ],
                "edit_session": {
                    "can_undo": len(self._undo_stack) > 0,
                    "can_redo": len(self._redo_stack) > 0,
                    "undo_depth": len(self._undo_stack),
                    "redo_depth": len(self._redo_stack),
                    "dirty": self._dirty,
                    "edit_epoch": self._edit_epoch,
                    "source_candidate_id": source_candidate_id,
                },
                "bom_preview": bom_preview,
                "last_export": self._last_export,
                **options,
            }
