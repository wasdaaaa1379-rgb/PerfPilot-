"""Local 127.0.0.1 stdlib HTTP server and JSON API router for PerfPilot workbench."""

from __future__ import annotations

import json
import mimetypes
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from pydantic import ValidationError

from perfpilot.export.exporter import ExportPathError
from perfpilot.export.guide_builder import ExportBlockedError
from perfpilot.solver import VerificationGateError
from perfpilot.storage import MigrationError, RevisionConflictError
from perfpilot.web.service import EditConflictError, SandboxPathError, WorkbenchService

_ASSETS_DIR = (Path(__file__).resolve().parent / "assets").resolve()
_ALLOWED_STATIC_ASSETS: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/assets/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/assets/editor.js": ("editor.js", "application/javascript; charset=utf-8"),
    "/assets/app.js": ("app.js", "application/javascript; charset=utf-8"),
}
_MAX_BODY_BYTES = 20 * 1024 * 1024  # 20 MB


class WorkbenchHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer bound to a WorkbenchService instance."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler],
        service: WorkbenchService,
    ) -> None:
        self.service = service
        super().__init__(server_address, handler_cls)


def _guess_export_mime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".svg":
        return "image/svg+xml; charset=utf-8"
    if ext == ".html":
        return "text/html; charset=utf-8"
    if ext == ".md":
        return "text/markdown; charset=utf-8"
    if ext == ".json":
        return "application/json; charset=utf-8"
    guessed, _ = mimetypes.guess_type(str(path))
    return guessed or "application/octet-stream"


class WorkbenchRequestHandler(BaseHTTPRequestHandler):
    """HTTP request handler serving static workbench assets and JSON APIs."""

    server: WorkbenchHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Suppress noisy per-request stderr spam during tests and interactive CLI runs.
        return

    def _send_bytes(
        self,
        status: int,
        data: bytes,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _read_json_body(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length", "0").strip()
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ValueError(f"无效的 Content-Length: {raw_len!r}") from exc
        if length < 0 or length > _MAX_BODY_BYTES:
            raise ValueError("请求体长度超出允许范围。")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("JSON 请求体必须为对象。")
        return parsed

    def _handle_exception(self, exc: Exception) -> None:
        if isinstance(exc, (SandboxPathError, ExportPathError)):
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": str(exc), "code": "sandbox_path_error"},
            )
        elif isinstance(exc, json.JSONDecodeError):
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": f"JSON 解析失败: {exc}", "code": "invalid_json"},
            )
        elif isinstance(exc, VerificationGateError):
            self._send_json(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                {
                    "error": str(exc),
                    "code": "verification_gate_blocked",
                    "blocking_reasons": list(exc.blocking_reasons),
                },
            )
        elif isinstance(exc, ExportBlockedError):
            self._send_json(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                {"error": str(exc), "code": "export_blocked"},
            )
        elif isinstance(exc, FileNotFoundError):
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": str(exc), "code": "not_found"},
            )
        elif isinstance(exc, (FileExistsError, RevisionConflictError, EditConflictError)):
            self._send_json(
                HTTPStatus.CONFLICT,
                {"error": str(exc), "code": "conflict"},
            )
        elif isinstance(exc, (ValueError, KeyError, MigrationError, ValidationError)):
            self._send_json(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                {"error": str(exc), "code": "unprocessable_entity"},
            )
        else:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": f"内部错误: {exc}", "code": "internal_error"},
            )

    def do_GET(self) -> None:  # noqa: N802
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)

            if path == "/favicon.ico":
                self._send_bytes(HTTPStatus.NO_CONTENT, b"", "image/x-icon")
                return

            if path in _ALLOWED_STATIC_ASSETS:
                filename, ctype = _ALLOWED_STATIC_ASSETS[path]
                asset_path = (_ASSETS_DIR / filename).resolve()
                if not asset_path.is_relative_to(_ASSETS_DIR) or not asset_path.is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "静态资源不存在"})
                    return
                self._send_bytes(HTTPStatus.OK, asset_path.read_bytes(), ctype)
                return

            if path == "/api/state":
                self._send_json(HTTPStatus.OK, self.server.service.get_state())
                return

            if path == "/api/workspace/projects":
                self._send_json(
                    HTTPStatus.OK,
                    {"projects": self.server.service.list_workspace_projects()},
                )
                return

            if path == "/api/preview/svg":
                view = (query.get("view") or ["front"])[0]
                cand_id = (query.get("candidate_id") or [None])[0]
                payload = self.server.service.get_svg_preview(
                    view=view, candidate_id=cand_id or None
                )
                self._send_json(HTTPStatus.OK, payload)
                return

            if path == "/api/preview/3d":
                cand_id = (query.get("candidate_id") or [None])[0]
                html_text = self.server.service.get_3d_preview_html(
                    candidate_id=cand_id or None
                )
                self._send_bytes(
                    HTTPStatus.OK,
                    html_text.encode("utf-8"),
                    "text/html; charset=utf-8",
                )
                return

            if path.startswith("/api/exports/"):
                raw_sub = path[len("/api/exports/") :]
                rel_path = unquote(raw_sub)
                target = self.server.service.resolve_export_file(rel_path)
                ctype = _guess_export_mime(target)
                disp_type = "attachment" if (query.get("download") or ["0"])[0] == "1" else "inline"
                self._send_bytes(
                    HTTPStatus.OK,
                    target.read_bytes(),
                    ctype,
                    extra_headers={
                        "Content-Disposition": f'{disp_type}; filename="{target.name}"'
                    },
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"未知路由: {path}"})
        except Exception as exc:  # noqa: BLE001
            self._handle_exception(exc)

    def do_POST(self) -> None:  # noqa: N802
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            body = self._read_json_body()
            svc = self.server.service

            if path == "/api/project/open":
                rel_path = body.get("rel_path")
                if not isinstance(rel_path, str):
                    raise SandboxPathError("必须提供字符串参数 rel_path。")
                self._send_json(HTTPStatus.OK, svc.open_workspace_project(rel_path))
                return

            if path == "/api/project/open-upload":
                filename = str(body.get("filename") or "uploaded.perfproj.json")
                content = body.get("content")
                if not isinstance(content, str):
                    raise ValueError("必须提供字符串参数 content。")
                self._send_json(HTTPStatus.OK, svc.open_project_content(filename, content))
                return

            if path == "/api/project/save":
                rel_path = body.get("rel_path")
                if rel_path is not None and not isinstance(rel_path, str):
                    raise SandboxPathError("rel_path 必须为字符串。")
                self._send_json(HTTPStatus.OK, svc.save_current_project(rel_path))
                return

            if path == "/api/import":
                filename = str(body.get("filename") or "input.net")
                content = body.get("content")
                if not isinstance(content, str):
                    raise ValueError("必须提供网表文本 content。")
                state = svc.import_netlist_text(
                    filename=filename,
                    content=content,
                    fmt=str(body.get("fmt") or "auto"),
                    nets_csv_content=body.get("nets_csv_content"),
                    board_preset=str(body.get("board_preset") or "perf_5x7cm"),
                    project_name=body.get("project_name"),
                    split_bare_headers=bool(body.get("split_bare_headers", True)),
                    mated_plug_refdes=body.get("mated_plug_refdes"),
                    external_supply_nets=body.get("external_supply_nets"),
                    independent_refdes=body.get("independent_refdes"),
                )
                self._send_json(HTTPStatus.OK, state)
                return

            if path == "/api/review":
                self._send_json(HTTPStatus.OK, svc.update_review(body))
                return

            if path == "/api/board":
                preset_id = str(body.get("preset_id") or "").strip()
                if not preset_id:
                    raise ValueError("必须提供 preset_id。")
                self._send_json(HTTPStatus.OK, svc.set_board_preset(preset_id))
                return

            if path == "/api/solve":
                raw_epoch = body.get("expected_edit_epoch")
                if raw_epoch is not None and (
                    isinstance(raw_epoch, bool) or not isinstance(raw_epoch, int)
                ):
                    raise ValueError("expected_edit_epoch 必须为整数。")
                state = svc.run_solve(
                    strategy_profile=str(body.get("strategy_profile") or "easy_solder"),
                    timeout_sec=float(body.get("timeout_sec", 15.0)),
                    seed=int(body.get("seed", 42)),
                    expected_edit_epoch=raw_epoch,
                )
                self._send_json(HTTPStatus.OK, state)
                return

            if path == "/api/candidate/select":
                cand_id = str(body.get("candidate_id") or "").strip()
                if not cand_id:
                    raise ValueError("必须提供 candidate_id。")
                self._send_json(HTTPStatus.OK, svc.select_candidate(cand_id))
                return

            if path == "/api/edit/component":
                refdes = body.get("refdes")
                if not isinstance(refdes, str) or not refdes.strip():
                    raise ValueError("必须提供非空字符串参数 refdes。")
                state = svc.edit_component(
                    refdes=refdes,
                    origin=body.get("origin"),
                    rotation=body.get("rotation"),
                    variant_id=body.get("variant_id"),
                    pin_swap_map=body.get("pin_swap_map"),
                )
                self._send_json(HTTPStatus.OK, state)
                return

            if path == "/api/edit/lock":
                refdes = body.get("refdes")
                locked = body.get("locked")
                if not isinstance(refdes, str) or not refdes.strip():
                    raise ValueError("必须提供非空字符串参数 refdes。")
                if not isinstance(locked, bool):
                    raise ValueError("必须提供布尔参数 locked。")
                state = svc.lock_component(refdes=refdes, locked=locked)
                self._send_json(HTTPStatus.OK, state)
                return

            if path == "/api/edit/route/add":
                route_type = body.get("route_type")
                net_id = body.get("net_id")
                points = body.get("points")
                routing_method = body.get("routing_method")
                if not isinstance(route_type, str) or not route_type.strip():
                    raise ValueError("必须提供非空字符串参数 route_type。")
                if not isinstance(net_id, str) or not net_id.strip():
                    raise ValueError("必须提供非空字符串参数 net_id。")
                if not isinstance(points, list) or len(points) < 2:
                    raise ValueError("必须提供至少包含 2 个坐标点的 points 数组。")
                if routing_method is not None and (
                    not isinstance(routing_method, str) or not routing_method.strip()
                ):
                    raise ValueError("routing_method 必须为非空字符串或 null。")
                state = svc.add_manual_route(
                    route_type=route_type.strip(),
                    net_id=net_id.strip(),
                    points=points,
                    routing_method=routing_method.strip() if isinstance(routing_method, str) else None,
                )
                self._send_json(HTTPStatus.OK, state)
                return

            if path == "/api/edit/route/delete":
                route_type = body.get("route_type")
                route_id = body.get("route_id")
                if not isinstance(route_type, str) or not route_type.strip():
                    raise ValueError("必须提供非空字符串参数 route_type。")
                if not isinstance(route_id, str) or not route_id.strip():
                    raise ValueError("必须提供非空字符串参数 route_id。")
                state = svc.delete_manual_route(
                    route_type=route_type.strip(),
                    route_id=route_id.strip(),
                )
                self._send_json(HTTPStatus.OK, state)
                return

            if path == "/api/edit/undo":
                self._send_json(HTTPStatus.OK, svc.undo_edit())
                return

            if path == "/api/edit/redo":
                self._send_json(HTTPStatus.OK, svc.redo_edit())
                return

            if path == "/api/edit/reroute":
                mode = body.get("mode", "unrouted_only")
                if not isinstance(mode, str) or not mode.strip():
                    raise ValueError("mode 必须为非空字符串。")
                raw_targets = body.get("target_nets")
                if raw_targets is not None:
                    if not isinstance(raw_targets, list) or not all(
                        isinstance(item, str) for item in raw_targets
                    ):
                        raise ValueError("target_nets 必须为字符串数组。")
                raw_timeout = body.get("timeout_sec", 5.0)
                if isinstance(raw_timeout, bool) or not isinstance(raw_timeout, (int, float)):
                    raise ValueError("timeout_sec 必须为数值。")
                raw_epoch = body.get("expected_edit_epoch")
                if raw_epoch is not None and (
                    isinstance(raw_epoch, bool) or not isinstance(raw_epoch, int)
                ):
                    raise ValueError("expected_edit_epoch 必须为整数。")
                state = svc.reroute_active_candidate(
                    mode=mode.strip(),
                    target_nets=raw_targets,
                    timeout_sec=float(raw_timeout),
                    expected_edit_epoch=raw_epoch,
                )
                self._send_json(HTTPStatus.OK, state)
                return

            if path == "/api/export":
                policy = str(body.get("overwrite_policy") or "versioned_filename")
                cand_id = body.get("candidate_id")
                result = svc.export_bundle(
                    overwrite_policy=policy,  # type: ignore[arg-type]
                    candidate_id=str(cand_id) if cand_id else None,
                )
                self._send_json(HTTPStatus.OK, result)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"未知路由: {path}"})
        except Exception as exc:  # noqa: BLE001
            self._handle_exception(exc)


def create_workbench_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    workspace_root: Path | str = ".",
    initial_project_path: Path | str | None = None,
) -> tuple[WorkbenchHTTPServer, WorkbenchService]:
    """Create a local ThreadingHTTPServer and WorkbenchService (supports port=0 for tests)."""
    service = WorkbenchService(
        workspace_root=Path(workspace_root),
        initial_project_path=initial_project_path,
    )
    server = WorkbenchHTTPServer((host, int(port)), WorkbenchRequestHandler, service)
    return server, service


def run_workbench_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    workspace_root: Path | str = ".",
    initial_project_path: Path | str | None = None,
) -> None:
    """Run workbench HTTP server until interrupted."""
    server, _ = create_workbench_server(
        host=host,
        port=port,
        workspace_root=workspace_root,
        initial_project_path=initial_project_path,
    )
    try:
        server.serve_forever()
    finally:
        server.server_close()
