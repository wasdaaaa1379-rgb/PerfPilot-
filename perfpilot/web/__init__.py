"""PerfPilot local visual web workbench (stdlib HTTP server + WorkbenchService)."""

from __future__ import annotations

from perfpilot.web.server import create_workbench_server, run_workbench_server
from perfpilot.web.service import SandboxPathError, WorkbenchService

__all__ = [
    "SandboxPathError",
    "WorkbenchService",
    "create_workbench_server",
    "run_workbench_server",
]
