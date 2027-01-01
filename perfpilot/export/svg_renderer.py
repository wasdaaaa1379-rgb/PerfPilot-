"""1:1 scale front-top and book-page mirror back-view SVG renderer (M6)."""

from __future__ import annotations

import unicodedata
from xml.sax.saxutils import escape

from perfpilot import geometry_kernel as gk
from perfpilot.drc.grid_state import project_board_state
from perfpilot.models.board import BoardSpec
from perfpilot.models.common import GridPoint, LocalSide, PointMM, RectMM, ViewSide
from perfpilot.models.guide import SolderingGuide, format_pin_label
from perfpilot.models.layout import LayoutCandidate, PlacementItem
from perfpilot.models.parts import PolarityMarker
from perfpilot.models.project import ProjectDocument


def _col_label(idx: int, style: str) -> str:
    return gk.format_col_label(idx, style)


def _row_label(idx: int, style: str) -> str:
    return gk.format_row_label(idx, style)


def _char_width_mm(ch: str, font_size: float, bold: bool = False) -> float:
    """Conservatively estimate rendered character width in mm for SVG text wrapping."""
    eaw = unicodedata.east_asian_width(ch)
    if eaw in ("W", "F"):
        return font_size * (1.04 if bold else 1.00)
    if ch in " iIl1|.,:;'`!":
        return font_size * (0.36 if bold else 0.32)
    if ch in "MW@#%&":
        return font_size * (0.86 if bold else 0.80)
    return font_size * (0.64 if bold else 0.58)


def _estimate_text_width_mm(text: str, font_size: float, bold: bool = False) -> float:
    return sum(_char_width_mm(ch, font_size, bold=bold) for ch in text)


def _wrap_text_lines(
    text: str,
    max_width_mm: float,
    font_size: float,
    bold: bool = False,
) -> list[str]:
    """Wrap text into lines that fit safely within max_width_mm."""
    if not text:
        return [""]
    if _estimate_text_width_mm(text, font_size, bold=bold) <= max_width_mm:
        return [text]

    lines: list[str] = []
    cur = ""
    cur_w = 0.0
    break_chars = set(" ,;:|/、，；：")
    for ch in text:
        cw = _char_width_mm(ch, font_size, bold=bold)
        if cur and cur_w + cw > max_width_mm:
            # Prefer breaking at the last natural separator if reasonably close to the end
            split_idx = -1
            for idx in range(len(cur) - 1, max(0, len(cur) - 18), -1):
                if cur[idx] in break_chars:
                    split_idx = idx + 1
                    break
            if split_idx > 0:
                lines.append(cur[:split_idx].rstrip())
                rem = cur[split_idx:].lstrip()
                cur = rem + ch
                cur_w = _estimate_text_width_mm(cur, font_size, bold=bold)
            else:
                lines.append(cur.rstrip())
                cur = ch.lstrip()
                cur_w = _estimate_text_width_mm(cur, font_size, bold=bold)
        else:
            cur += ch
            cur_w += cw
    if cur:
        lines.append(cur.rstrip())
    return lines or [text]


def _marker_symbol_svg(
    marker: PolarityMarker,
    side: LocalSide | None,
    pin_pt: PointMM,
    bx: float,
    by: float,
) -> str:
    cx = bx + pin_pt.x_mm
    cy = by + pin_pt.y_mm
    side_attr = escape(str(side or "top"))
    mtype = escape(marker.type)
    if marker.type == "pin1_notch":
        return (
            f'<g data-polarity-marker="{mtype}" data-polarity-side="{side_attr}">'
            f'<circle cx="{cx:.3f}" cy="{cy:.3f}" r="1.15" fill="none" stroke="#d97706" stroke-width="0.35"/>'
            f'<text x="{cx:.3f}" y="{cy - 1.35:.3f}" font-size="1.6" text-anchor="middle" fill="#b45309">1</text>'
            f"</g>"
        )
    if marker.type in ("cathode_band", "flat_edge"):
        dx, dy = 0.0, 0.0
        if side == "east":
            dx = 1.4
        elif side == "west":
            dx = -1.4
        elif side == "north":
            dy = -1.4
        elif side == "south":
            dy = 1.4
        if side in ("east", "west"):
            x1, y1 = cx + dx, cy + dy - 1.0
            x2, y2 = cx + dx, cy + dy + 1.0
        else:
            x1, y1 = cx + dx - 1.0, cy + dy
            x2, y2 = cx + dx + 1.0, cy + dy
        return (
            f'<g data-polarity-marker="{mtype}" data-polarity-side="{side_attr}">'
            f'<line x1="{x1:.3f}" y1="{y1:.3f}" '
            f'x2="{x2:.3f}" y2="{y2:.3f}" '
            f'stroke="#dc2626" stroke-width="0.55"/>'
            f'<circle cx="{cx:.3f}" cy="{cy:.3f}" r="1.05" fill="none" stroke="#dc2626" stroke-width="0.3"/>'
            f"</g>"
        )
    return (
        f'<g data-polarity-marker="{mtype}" data-polarity-side="{side_attr}">'
        f'<circle cx="{cx:.3f}" cy="{cy:.3f}" r="1.1" fill="none" stroke="#dc2626" stroke-width="0.35"/>'
        f"</g>"
    )


def _build_header_elements(
    project: ProjectDocument,
    cand: LayoutCandidate,
    guide: SolderingGuide,
    view_side: ViewSide,
    canvas_w: float,
) -> tuple[list[str], float]:
    """Render header title, scale warning, metadata, legend, and wrapped risks banner; return (elems, header_h)."""
    parts: list[str] = []
    safe_w = canvas_w - 16.0
    view_title = (
        "正面装配图 (TOP VIEW - 元器件面朝上)"
        if view_side == "top"
        else "背面镜像焊接图 (BOTTOM MIRROR VIEW - 绕竖直轴像翻书左右翻转)"
    )

    cur_y = 6.0
    # 1. Main title (wrapped within safe_w)
    title_fs = 3.2
    title_lines = _wrap_text_lines(f"{project.name} | {view_title}", safe_w, title_fs, bold=True)
    parts.append('<g data-role="header-title">')
    for line in title_lines:
        parts.append(
            f'<text x="8.00" y="{cur_y:.2f}" font-size="{title_fs:.1f}" font-weight="bold" fill="#111827">'
            f"{escape(line)}</text>"
        )
        cur_y += title_fs + 1.2
    parts.append("</g>")

    # 2. Verbatim print scale warning (kept single-line when it fits safe_w so verbatim check passes)
    warn_text = guide.print_calibration.no_fit_to_page_warning
    warn_fs = 2.2
    if _estimate_text_width_mm(warn_text, warn_fs, bold=True) > safe_w:
        warn_fs = max(1.6, round(warn_fs * safe_w / _estimate_text_width_mm(warn_text, warn_fs, bold=True), 2))
    parts.append(
        f'<text x="8.00" y="{cur_y:.2f}" font-size="{warn_fs:.2f}" font-weight="bold" fill="#b91c1c" '
        f'data-role="print-scale-warning">{escape(warn_text)}</text>'
    )
    cur_y += warn_fs + 1.6

    # 3. Candidate / Hash / Rev / Mirror metadata (split & wrapped safely)
    meta_fs = 2.0
    meta_raw_lines = [
        f"Candidate: {cand.candidate_id} | Hash: {guide.candidate_content_hash[:16]}... | Rev: {guide.guide_revision}",
        f"Mirror: {guide.mirror_spec.formula}",
    ]
    for raw in meta_raw_lines:
        for line in _wrap_text_lines(raw, safe_w, meta_fs, bold=False):
            parts.append(
                f'<text x="8.00" y="{cur_y:.2f}" font-size="{meta_fs:.1f}" fill="#374151">'
                f"{escape(line)}</text>"
            )
            cur_y += meta_fs + 1.1

    # 4. Pin-1 legend & book-page flip diagram (+ back-view routing material legend)
    legend_y = cur_y - 0.8
    parts.append(
        f'<g data-legend="pin1-and-flip" transform="translate(8.0, {legend_y:.2f})">'
        '<rect x="0" y="0" width="95.0" height="7.0" rx="1.0" fill="#f8fafc" stroke="#94a3b8" stroke-width="0.25"/>'
        '<circle cx="4.0" cy="3.5" r="1.2" fill="none" stroke="#d97706" stroke-width="0.35"/>'
        '<text x="7.0" y="4.3" font-size="2.1" fill="#1e293b">Pin 1 / 极性标记</text>'
        '<path d="M 38 3.5 L 48 3.5 M 45 2.0 L 48 3.5 L 45 5.0" fill="none" stroke="#0284c7" stroke-width="0.45"/>'
        '<text x="50.5" y="4.3" font-size="2.1" fill="#0369a1">翻书式左右镜像 (TOP-L 对齐)</text>'
        "</g>"
    )
    cur_y = legend_y + 8.5
    if view_side == "bottom_mirror":
        mat_y = cur_y - 0.8
        parts.append(
            f'<g data-legend="back-routing-materials" transform="translate(8.0, {mat_y:.2f})">'
            '<rect x="0" y="0" width="136.0" height="6.2" rx="1.0" fill="#f8fafc" stroke="#94a3b8" stroke-width="0.25"/>'
            '<line x1="2.5" y1="3.1" x2="8.5" y2="3.1" stroke="#d97706" stroke-width="0.7" stroke-linecap="round"/>'
            '<text x="10.0" y="3.8" font-size="1.95" fill="#1e293b">镀锡铜线</text>'
            '<line x1="29.0" y1="3.1" x2="35.0" y2="3.1" stroke="#334155" stroke-width="1.35" stroke-linecap="round"/>'
            '<text x="36.8" y="3.8" font-size="1.95" fill="#1e293b">1格拖锡</text>'
            '<line x1="55.5" y1="3.1" x2="61.5" y2="3.1" stroke="#16a34a" stroke-width="0.65" stroke-dasharray="1.2,0.5"/>'
            '<text x="63.0" y="3.8" font-size="1.95" fill="#1e293b">背面弯脚</text>'
            '<line x1="82.5" y1="3.1" x2="88.5" y2="3.1" stroke="#9333ea" stroke-width="0.55" stroke-linecap="round"/>'
            '<text x="90.0" y="3.8" font-size="1.95" fill="#1e293b">OK飞线</text>'
            '<circle cx="110.5" cy="3.1" r="1.15" fill="none" stroke="#b91c1c" stroke-width="0.35"/>'
            '<text x="113.0" y="3.8" font-size="1.95" fill="#991b1b">沿途必焊点</text>'
            "</g>"
        )
        cur_y = mat_y + 7.6

    # 5. Unacknowledged risks banner (auto-wrapped, dynamic height)
    if guide.unacknowledged_risks:
        banner_w = safe_w
        banner_text_w = banner_w - 5.0
        banner_fs = 1.95
        banner_rows: list[tuple[str, bool]] = []
        hdr = f"未确认工艺风险 ({len(guide.unacknowledged_risks)} 项，完整清单请查阅 soldering_guide.md):"
        for ln in _wrap_text_lines(hdr, banner_text_w, banner_fs, bold=True):
            banner_rows.append((ln, True))
        for r in guide.unacknowledged_risks[:3]:
            item_txt = f"• {r.code}: {r.message}"
            for ln in _wrap_text_lines(item_txt, banner_text_w, banner_fs, bold=False):
                banner_rows.append((ln, False))
        if len(guide.unacknowledged_risks) > 3:
            more_txt = f"… 另有 {len(guide.unacknowledged_risks) - 3} 项未确认风险，请查阅 soldering_guide.md 逐项确认"
            for ln in _wrap_text_lines(more_txt, banner_text_w, banner_fs, bold=True):
                banner_rows.append((ln, True))

        line_step = 2.95
        banner_h = 2.2 + len(banner_rows) * line_step + 1.0
        parts.append(
            f'<g data-role="unacknowledged-risks-banner" transform="translate(8.0, {cur_y:.2f})" '
            f'data-banner-height-mm="{banner_h:.2f}">'
            f'<rect x="0" y="0" width="{banner_w:.2f}" height="{banner_h:.2f}" rx="1.0" '
            f'fill="#fef3c7" stroke="#d97706" stroke-width="0.4"/>'
        )
        ty = 3.9
        for text_line, is_bold in banner_rows:
            weight = ' font-weight="bold"' if is_bold else ""
            parts.append(
                f'<text x="2.5" y="{ty:.2f}" font-size="{banner_fs:.2f}"{weight} fill="#92400e">'
                f"{escape(text_line)}</text>"
            )
            ty += line_step
        parts.append("</g>")
        cur_y += banner_h + 2.0

    return parts, cur_y


def _render_calibration_rulers(
    guide: SolderingGuide,
    bx: float,
    by: float,
    board: BoardSpec,
) -> tuple[list[str], float]:
    """Render X/Y 50mm rulers and 10-interval pitch-check ruler; return (elems, bottom_y_mm)."""
    parts: list[str] = []

    # X 50mm standard calibration ruler below board
    rx = bx
    ry = by + board.board_size_mm.height_mm + 9.0
    ruler_x = guide.print_calibration.ruler_x_mm
    parts.append(f'<g data-role="ruler-x-50mm" data-length-mm="{ruler_x:.2f}">')
    parts.append(
        f'<line x1="{rx:.3f}" y1="{ry:.3f}" x2="{rx + ruler_x:.3f}" y2="{ry:.3f}" '
        f'stroke="#111827" stroke-width="0.4"/>'
    )
    for mm in range(0, int(ruler_x) + 1, 10):
        tx = rx + mm
        parts.append(
            f'<line x1="{tx:.3f}" y1="{ry - 1.5:.3f}" x2="{tx:.3f}" y2="{ry + 1.5:.3f}" '
            f'stroke="#111827" stroke-width="0.3"/>'
        )
        parts.append(
            f'<text x="{tx:.3f}" y="{ry + 4.0:.3f}" font-size="2.0" text-anchor="middle" fill="#111827">{mm}</text>'
        )
    parts.append(
        f'<text x="{rx + ruler_x + 2.0:.3f}" y="{ry + 0.8:.3f}" font-size="2.1" fill="#111827">mm (X 50mm 标尺)</text>'
    )
    parts.append("</g>")

    # 10-interval (11 hole centers = 25.40mm) pitch-check ruler
    px = bx
    py = ry + 8.5
    hole_cnt = guide.print_calibration.pitch_check_hole_count
    interval_cnt = guide.print_calibration.pitch_check_interval_count
    span_mm = guide.print_calibration.pitch_check_mm
    parts.append(
        f'<g data-role="pitch-check-ruler" data-interval-count="{interval_cnt}" '
        f'data-hole-count="{hole_cnt}" data-span-mm="{span_mm:.2f}">'
    )
    parts.append(
        f'<line x1="{px:.3f}" y1="{py:.3f}" x2="{px + span_mm:.3f}" y2="{py:.3f}" '
        f'stroke="#2563eb" stroke-width="0.3"/>'
    )
    for i in range(hole_cnt):
        hx = px + i * board.pitch_mm
        parts.append(
            f'<circle cx="{hx:.3f}" cy="{py:.3f}" r="{board.hole_diameter_mm / 2.0:.3f}" '
            f'fill="#ffffff" stroke="#1d4ed8" stroke-width="0.3"/>'
        )
    parts.append(
        f'<text x="{px + span_mm + 2.5:.3f}" y="{py + 0.8:.3f}" font-size="2.1" fill="#1d4ed8">'
        f"10 孔间隔 (11 孔中心距 = {span_mm:.2f}mm)</text>"
    )
    parts.append("</g>")

    # Y 50mm standard calibration ruler to the right of board
    vx = bx + board.board_size_mm.width_mm + 9.0
    vy = by
    ruler_y = guide.print_calibration.ruler_y_mm
    parts.append(f'<g data-role="ruler-y-50mm" data-length-mm="{ruler_y:.2f}">')
    parts.append(
        f'<line x1="{vx:.3f}" y1="{vy:.3f}" x2="{vx:.3f}" y2="{vy + ruler_y:.3f}" '
        f'stroke="#111827" stroke-width="0.4"/>'
    )
    for mm in range(0, int(ruler_y) + 1, 10):
        ty = vy + mm
        parts.append(
            f'<line x1="{vx - 1.5:.3f}" y1="{ty:.3f}" x2="{vx + 1.5:.3f}" y2="{ty:.3f}" '
            f'stroke="#111827" stroke-width="0.3"/>'
        )
        parts.append(
            f'<text x="{vx + 2.5:.3f}" y="{ty + 0.7:.3f}" font-size="2.0" fill="#111827">{mm}</text>'
        )
    parts.append(
        f'<text x="{vx + 2.5:.3f}" y="{vy + ruler_y + 3.5:.3f}" font-size="2.1" fill="#111827">Y 50mm 标尺</text>'
    )
    parts.append("</g>")

    bottom_y = max(py + 5.0, vy + ruler_y + 6.0)
    return parts, bottom_y


def _render_pin_swap_legend(
    cand: LayoutCandidate,
    board: BoardSpec,
    canvas_w: float,
    start_y: float,
) -> tuple[list[str], float]:
    """Render full physical pin-swap mapping table below rulers; return (elems, legend_bottom_y)."""
    entries: list[str] = []
    for pl in sorted(cand.placements, key=lambda p: p.refdes):
        for lpin, ppin in sorted(pl.pin_swap_map.items()):
            if ppin != lpin:
                f_pt = pl.pin_grid_map[lpin]
                full_lbl = format_pin_label(pl.refdes, ppin, lpin)
                entries.append(
                    f"{full_lbl} [孔位 {gk.format_grid_label(f_pt, board)}]"
                )
    if not entries:
        return [], start_y

    box_w = canvas_w - 16.0
    text_w = box_w - 5.0
    fs = 1.9
    title_fs = 2.05

    # Pack 2 entries per row when both fit safely, otherwise 1 per row
    rows: list[str] = []
    idx = 0
    while idx < len(entries):
        if idx + 1 < len(entries):
            combined = f"{entries[idx]}   |   {entries[idx + 1]}"
            if _estimate_text_width_mm(combined, fs, bold=False) <= text_w:
                rows.append(combined)
                idx += 2
                continue
        rows.append(entries[idx])
        idx += 1

    line_step = 2.9
    box_h = 5.4 + len(rows) * line_step + 1.0
    parts: list[str] = [
        f'<g data-role="pin-swap-legend" transform="translate(8.0, {start_y:.2f})" '
        f'data-legend-height-mm="{box_h:.2f}">',
        f'<rect x="0" y="0" width="{box_w:.2f}" height="{box_h:.2f}" rx="1.0" '
        f'fill="#fef2f2" stroke="#dc2626" stroke-width="0.35"/>',
        f'<text x="2.5" y="3.8" font-size="{title_fs:.2f}" font-weight="bold" fill="#991b1b">'
        "换脚物理引脚对照表（板面简标 P物理←原脚，实焊请按物理引脚号对齐）:</text>",
    ]
    ty = 7.0
    for row_txt in rows:
        parts.append(
            f'<text x="2.5" y="{ty:.2f}" font-size="{fs:.2f}" fill="#7f1d1d">{escape(row_txt)}</text>'
        )
        ty += line_step
    parts.append("</g>")
    return parts, start_y + box_h


def _render_svg_common(
    project: ProjectDocument,
    cand: LayoutCandidate,
    guide: SolderingGuide,
    view_side: ViewSide,
) -> str:
    board = project.board
    bx = 14.0
    canvas_w = max(165.0, bx + board.board_size_mm.width_mm + 34.0)

    header_elems, header_h = _build_header_elements(project, cand, guide, view_side, canvas_w)
    by = header_h + 6.0

    ruler_elems, rulers_bottom_y = _render_calibration_rulers(guide, bx, by, board)
    swap_legend_elems, legend_bottom_y = _render_pin_swap_legend(
        cand, board, canvas_w, start_y=rulers_bottom_y + 1.5
    )

    base_canvas_h = max(
        by + board.board_size_mm.height_mm + 24.0,
        by + guide.print_calibration.ruler_y_mm + 12.0,
        rulers_bottom_y + 4.0,
    )
    canvas_h = max(base_canvas_h, legend_bottom_y + 4.0)

    elems: list[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{canvas_w:.2f}mm" height="{canvas_h:.2f}mm" '
        f'viewBox="0 0 {canvas_w:.2f} {canvas_h:.2f}" data-view="{view_side}" '
        f'data-scale-ratio="{guide.print_calibration.scale_ratio:.1f}" '
        f'data-board-origin-mm="{bx:.2f},{by:.2f}">',
        f'<rect x="0" y="0" width="{canvas_w:.2f}" height="{canvas_h:.2f}" fill="#ffffff"/>',
    ]

    elems.extend(header_elems)
    elems.extend(ruler_elems)
    elems.extend(swap_legend_elems)

    # Board outline
    elems.append(
        f'<g data-role="board" data-cols="{board.cols}" data-rows="{board.rows}">'
        f'<rect x="{bx:.3f}" y="{by:.3f}" width="{board.board_size_mm.width_mm:.3f}" '
        f'height="{board.board_size_mm.height_mm:.3f}" fill="#f5f0e1" stroke="#334155" stroke-width="0.45"/>'
    )

    # Asymmetric TOP-L fiducial marker (mirrored on back view)
    fid_front = PointMM(x_mm=1.6, y_mm=1.6)
    if view_side == "top":
        fx, fy = bx + fid_front.x_mm, by + fid_front.y_mm
        elems.append(
            f'<g data-fiducial="TOP-L">'
            f'<path d="M {fx:.2f} {fy:.2f} L {fx + 3.0:.2f} {fy:.2f} M {fx:.2f} {fy:.2f} L {fx:.2f} {fy + 3.0:.2f}" '
            f'stroke="#dc2626" stroke-width="0.45" fill="none"/>'
            f'<text x="{fx + 0.6:.2f}" y="{fy + 2.4:.2f}" font-size="1.8" font-weight="bold" fill="#dc2626">TOP-L</text>'
            f"</g>"
        )
    else:
        fid_back = gk.front_to_back_mm(fid_front, board)
        fx, fy = bx + fid_back.x_mm, by + fid_back.y_mm
        elems.append(
            f'<g data-fiducial="TOP-L-MIRRORED">'
            f'<path d="M {fx:.2f} {fy:.2f} L {fx - 3.0:.2f} {fy:.2f} M {fx:.2f} {fy:.2f} L {fx:.2f} {fy + 3.0:.2f}" '
            f'stroke="#dc2626" stroke-width="0.45" fill="none"/>'
            f'<text x="{fx - 0.6:.2f}" y="{fy + 2.4:.2f}" font-size="1.8" font-weight="bold" text-anchor="end" fill="#dc2626">TOP-L</text>'
            f"</g>"
        )

    # Coordinate labels along margins
    for x in range(board.cols):
        f_pt = GridPoint(x=x, y=0)
        f_mm = gk.grid_to_mm(f_pt, board)
        pt_mm = f_mm if view_side == "top" else gk.front_to_back_mm(f_mm, board)
        lbl = _col_label(x, board.coordinate_labels.col_style)
        elems.append(
            f'<text x="{bx + pt_mm.x_mm:.3f}" y="{by - 1.2:.3f}" font-size="1.45" '
            f'text-anchor="middle" fill="#475569">{escape(lbl)}</text>'
        )
    for y in range(board.rows):
        f_pt = GridPoint(x=0, y=y)
        f_mm = gk.grid_to_mm(f_pt, board)
        pt_mm = f_mm if view_side == "top" else gk.front_to_back_mm(f_mm, board)
        lbl = _row_label(y, board.coordinate_labels.row_style)
        elems.append(
            f'<text x="{bx - 1.4:.3f}" y="{by + pt_mm.y_mm + 0.5:.3f}" font-size="1.45" '
            f'text-anchor="end" fill="#475569">{escape(lbl)}</text>'
        )

    # Pads & drill holes
    pad_r = board.pad_outer_diameter_mm / 2.0
    hole_r = board.hole_diameter_mm / 2.0
    pad_fill = "#fde68a" if view_side == "bottom_mirror" else "#e2e8f0"
    pad_stroke = "#b45309" if view_side == "bottom_mirror" else "#94a3b8"
    for y in range(board.rows):
        for x in range(board.cols):
            front_pt = GridPoint(x=x, y=y)
            front_mm = gk.grid_to_mm(front_pt, board)
            if view_side == "top":
                pt_mm = front_mm
                grid_attr = f'data-front-grid="{x},{y}"'
            else:
                back_pt = gk.front_to_back_grid(front_pt, board.cols)
                pt_mm = gk.front_to_back_mm(front_mm, board)
                grid_attr = f'data-front-grid="{x},{y}" data-back-grid="{back_pt.x},{back_pt.y}"'
            cx = bx + pt_mm.x_mm
            cy = by + pt_mm.y_mm
            elems.append(
                f'<g {grid_attr}>'
                f'<circle cx="{cx:.3f}" cy="{cy:.3f}" r="{pad_r:.3f}" fill="{pad_fill}" stroke="{pad_stroke}" stroke-width="0.18"/>'
                f'<circle cx="{cx:.3f}" cy="{cy:.3f}" r="{hole_r:.3f}" fill="#ffffff" stroke="#475569" stroke-width="0.15"/>'
                f"</g>"
            )

    comp_by_refdes = {c.refdes: c for c in project.netlist.components}

    # Components
    for pl in cand.placements:
        comp = comp_by_refdes[pl.refdes]
        fp = project.footprints[comp.footprint_id]
        variant = next(v for v in fp.mounting_variants if v.variant_id == pl.variant_id)
        rects = (
            pl.occupied_body_rects_mm
            if view_side == "top"
            else [gk.front_to_back_rect_mm(r, board) for r in pl.occupied_body_rects_mm]
        )
        elems.append(f'<g data-component="{escape(pl.refdes)}">')
        for r in rects:
            if view_side == "top":
                elems.append(
                    f'<rect x="{bx + r.x_min:.3f}" y="{by + r.y_min:.3f}" '
                    f'width="{r.x_max - r.x_min:.3f}" height="{r.y_max - r.y_min:.3f}" '
                    f'fill="#dbeafe" fill-opacity="0.55" stroke="#1d4ed8" stroke-width="0.35"/>'
                )
            else:
                elems.append(
                    f'<rect x="{bx + r.x_min:.3f}" y="{by + r.y_min:.3f}" '
                    f'width="{r.x_max - r.x_min:.3f}" height="{r.y_max - r.y_min:.3f}" '
                    f'fill="none" stroke="#64748b" stroke-width="0.28" stroke-dasharray="1.0,0.8"/>'
                )

        # Component label at union center
        cx_body = bx + sum((r.x_min + r.x_max) / 2.0 for r in rects) / len(rects)
        cy_body = by + sum((r.y_min + r.y_max) / 2.0 for r in rects) / len(rects)
        elems.append(
            f'<text x="{cx_body:.3f}" y="{cy_body + 0.6:.3f}" font-size="1.9" font-weight="bold" '
            f'text-anchor="middle" fill="#1e3a8a">{escape(pl.refdes)} ({escape(comp.value)})</text>'
        )

        # Polarity marker
        if fp.polarity_marker is not None:
            spec = next(p for p in variant.pins if p.physical_pin == fp.polarity_marker.physical_pin)
            pin_grid = gk.place_local_pin_to_grid(pl.origin, spec.dx, spec.dy, pl.rotation)
            pin_mm = gk.grid_to_mm(pin_grid, board)
            rot_side = gk.rotate_side(fp.polarity_marker.local_side, pl.rotation)
            if view_side == "bottom_mirror":
                pin_mm = gk.front_to_back_mm(pin_mm, board)
                rot_side = gk.mirror_side_horizontal(rot_side)
            elems.append(_marker_symbol_svg(fp.polarity_marker, rot_side, pin_mm, bx, by))

        # Swapped pins compact board-side annotation (full mapping is in pin-swap-legend below rulers)
        for lpin, ppin in sorted(pl.pin_swap_map.items()):
            if ppin != lpin:
                pt = pl.pin_grid_map[lpin]
                pmm = gk.grid_to_mm(pt, board)
                col_idx = pt.x
                if view_side == "bottom_mirror":
                    pmm = gk.front_to_back_mm(pmm, board)
                    col_idx = gk.front_to_back_grid(pt, board.cols).x
                short_lbl = f"P{ppin}←{lpin}"
                y_off = -0.95 if (col_idx % 2 == 0) else -1.85
                elems.append(
                    f'<text x="{bx + pmm.x_mm:.3f}" y="{by + pmm.y_mm + y_off:.3f}" '
                    f'font-size="0.80" text-anchor="middle" fill="#b91c1c" data-pin-swap="true" '
                    f'data-refdes="{escape(pl.refdes)}" data-physical-pin="{escape(ppin)}" '
                    f'data-logical-pin="{escape(lpin)}">{escape(short_lbl)}</text>'
                )

        elems.append("</g>")

    # Routing layers
    if view_side == "top":
        for jp in cand.routing.top_insulated_jumpers:
            pts = [gk.grid_to_mm(wp, board) for wp in jp.waypoints]
            pt_str = " ".join(f"{bx + p.x_mm:.3f},{by + p.y_mm:.3f}" for p in pts)
            elems.append(
                f'<polyline data-layer="top_insulated" data-net="{escape(jp.net_id)}" '
                f'points="{pt_str}" fill="none" stroke="#0284c7" stroke-width="0.7" stroke-linecap="round"/>'
            )
    else:
        proj_state = project_board_state(
            board,
            project.netlist,
            project.parts,
            project.footprints,
            cand.placements,
            cand.routing,
        )
        for tr in cand.routing.bottom_bare_traces:
            pts = [gk.front_to_back_mm(gk.grid_to_mm(wp, board), board) for wp in tr.path_points]
            pt_str = " ".join(f"{bx + p.x_mm:.3f},{by + p.y_mm:.3f}" for p in pts)
            if tr.routing_method == "solder_bridge":
                stroke_col = "#334155"
                sw = 1.35
            else:
                stroke_col = "#d97706"
                sw = 0.85 if tr.is_power_trunk else 0.55
            elems.append(
                f'<polyline data-layer="bottom_bare" data-method="{escape(tr.routing_method)}" '
                f'data-net="{escape(tr.net_id)}" points="{pt_str}" fill="none" '
                f'stroke="{stroke_col}" stroke-width="{sw:.2f}" stroke-linecap="round"/>'
            )
        for br in cand.routing.bent_lead_bridges:
            pts = [gk.front_to_back_mm(gk.grid_to_mm(wp, board), board) for wp in br.path_points]
            pt_str = " ".join(f"{bx + p.x_mm:.3f},{by + p.y_mm:.3f}" for p in pts)
            elems.append(
                f'<polyline data-layer="bottom_bent_lead" data-net="{escape(br.net_id)}" '
                f'points="{pt_str}" fill="none" stroke="#16a34a" stroke-width="0.65" stroke-dasharray="1.2,0.5"/>'
            )
        for wire in cand.routing.bottom_insulated_wires:
            pts = [gk.front_to_back_mm(gk.grid_to_mm(wp, board), board) for wp in wire.waypoints]
            pt_str = " ".join(f"{bx + p.x_mm:.3f},{by + p.y_mm:.3f}" for p in pts)
            elems.append(
                f'<polyline data-layer="bottom_insulated" data-net="{escape(wire.net_id)}" '
                f'points="{pt_str}" fill="none" stroke="#9333ea" stroke-width="0.5" stroke-linecap="round"/>'
            )
        # Highlight shared intermediate solder junctions on mirrored back view
        mid_nodes_seen: set[GridPoint] = set()
        for mid_pts in proj_state.intermediate_solder_pads_by_route.values():
            for mpt in mid_pts:
                if mpt in mid_nodes_seen:
                    continue
                mid_nodes_seen.add(mpt)
                pmm = gk.front_to_back_mm(gk.grid_to_mm(mpt, board), board)
                glbl = gk.format_grid_label(mpt, board)
                elems.append(
                    f'<circle data-role="intermediate-solder-node" data-grid-label="{escape(glbl)}" '
                    f'cx="{bx + pmm.x_mm:.3f}" cy="{by + pmm.y_mm:.3f}" r="1.15" '
                    f'fill="none" stroke="#b91c1c" stroke-width="0.34"/>'
                )

    # NetTie callouts
    for real in cand.routing.net_tie_realizations:
        if real.implementation == "single_pad_bridge" and real.pad is not None:
            pmm = gk.grid_to_mm(real.pad, board)
            if view_side == "bottom_mirror":
                pmm = gk.front_to_back_mm(pmm, board)
            elems.append(
                f'<g data-net-tie="{escape(real.tie_id)}">'
                f'<circle cx="{bx + pmm.x_mm:.3f}" cy="{by + pmm.y_mm:.3f}" r="1.45" '
                f'fill="none" stroke="#be123c" stroke-width="0.4"/>'
                f'<text x="{bx + pmm.x_mm + 1.8:.3f}" y="{by + pmm.y_mm:.3f}" font-size="1.5" fill="#be123c">'
                f"NetTie:{escape(real.tie_id)}</text></g>"
            )

    # Test point pads
    for tp in cand.routing.test_point_pads:
        pmm = gk.grid_to_mm(tp.pad, board)
        if view_side == "bottom_mirror":
            pmm = gk.front_to_back_mm(pmm, board)
        elems.append(
            f'<g data-test-point="{escape(tp.label)}">'
            f'<circle cx="{bx + pmm.x_mm:.3f}" cy="{by + pmm.y_mm:.3f}" r="1.25" '
            f'fill="none" stroke="#0f766e" stroke-width="0.35"/>'
            f'<text x="{bx + pmm.x_mm + 1.4:.3f}" y="{by + pmm.y_mm + 0.5:.3f}" font-size="1.5" fill="#0f766e">'
            f"{escape(tp.label)}</text></g>"
        )

    elems.append("</g>")
    elems.append("</svg>")
    return "\n".join(elems)


def render_front_svg(
    project: ProjectDocument,
    cand: LayoutCandidate,
    guide: SolderingGuide,
) -> str:
    """Render 1:1 millimeter front-up component assembly SVG."""
    return _render_svg_common(project, cand, guide, view_side="top")


def render_back_mirror_svg(
    project: ProjectDocument,
    cand: LayoutCandidate,
    guide: SolderingGuide,
) -> str:
    """Render 1:1 millimeter book-page mirrored bottom soldering SVG."""
    return _render_svg_common(project, cand, guide, view_side="bottom_mirror")
