"""M6: Manufacturing export package (SolderingGuide, 1:1 SVGs, offline 3D viewer, sandboxed exporter)."""

from perfpilot.export.exporter import (
    ExportBundleResult,
    ExportPathError,
    OverwritePolicy,
    export_3d_viewer_file,
    export_manufacturing_package,
    render_soldering_guide_markdown,
    resolve_sandboxed_export_dir,
)
from perfpilot.export.guide_builder import (
    ExportBlockedError,
    build_soldering_guide,
    resolve_candidate,
)
from perfpilot.export.scene_3d import build_scene_3d_data
from perfpilot.export.svg_renderer import render_back_mirror_svg, render_front_svg
from perfpilot.export.viewer_3d import render_3d_viewer_html, render_scene_3d_html

__all__ = [
    "ExportBlockedError",
    "ExportBundleResult",
    "ExportPathError",
    "OverwritePolicy",
    "build_scene_3d_data",
    "build_soldering_guide",
    "export_3d_viewer_file",
    "export_manufacturing_package",
    "render_3d_viewer_html",
    "render_back_mirror_svg",
    "render_front_svg",
    "render_scene_3d_html",
    "render_soldering_guide_markdown",
    "resolve_candidate",
    "resolve_sandboxed_export_dir",
]
