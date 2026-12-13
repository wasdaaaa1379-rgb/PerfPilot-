"""1:1 scale front-top and book-page mirror back-view SVG renderer (M6)."""

from __future__ import annotations

from xml.sax.saxutils import escape

from perfpilot import geometry_kernel as gk
from perfpilot.models.board import BoardSpec
from perfpilot.models.common import GridPoint, LocalSide, PointMM, RectMM, ViewSide
from perfpilot.models.guide import SolderingGuide, format_pin_label
from perfpilot.models.layout import LayoutCandidate, PlacementItem
from perfpilot.models.parts import PolarityMarker
from perfpilot.models.project import ProjectDocument


def _col_label(idx: int, style: str) -> str:
    if style == "A-Z":
        return chr(ord("A") + idx) if idx < 26 else f"A{idx - 25}"
    return str(idx + 1)


def _row_label(idx: int, style: str) -> str:
    if style == "A-Z":
        return chr(ord("A") + idx) if idx < 26 else f"A{idx - 25}"
    return str(idx + 1)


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
        return (
            f'<g data-polarity-marker="{mtype}" data-polarity-side="{side_attr}">'
            f'<line x1="{cx + dx - 0.8:.3f}" y1="{cy + dy - 0.8:.3f}" '
            f'x2="{cx + dx + 0.8:.3f}" y2="{cy + dy + 0.8:.3f}" '
            f'stroke="#dc2626" stroke-width="0.55"/>'
            f'<circle cx="{cx:.3f}" cy="{cy:.3f}" r="1.05" fill="none" stroke="#dc2626" stroke-width="0.3"/>'
            f"</g>"
        )
    return (
        f'<g data-polarity-marker="{mtype}" data-polarity-side="{side_attr}">'
        f'<circle cx="{cx:.3f}" cy="{cy:.3f}" r="1.1" fill="none" stroke="#dc2626" stroke-width="0.35"/>'
        f"</g>"
    )


def _render_calibration_header(
    project: ProjectDocument,
    cand: LayoutCandidate,
    guide: SolderingGuide,
    view_side: ViewSide,
    canvas_w: float,
    bx: float,
    by: float,
    board: BoardSpec,
) -> list[str]:
    parts: list[str] = []
    view_title = (
        "正面装配图 (TOP VIEW - 元器件面朝上)"
        if view_side == "top"
        else "背面镜像焊接图 (BOTTOM MIRROR VIEW - 绕竖直轴像翻书左右翻转)"
    )
    parts.append(
        f'<text x="8.00" y="6.50" font-size="4.0" font-weight="bold" fill="#111827">'
        f"{escape(project.name)} | {escape(cand.candidate_id)} | {escape(view_title)}</text>"
    )
    parts.append(
        f'<text x="8.00" y="11.20" font-size="2.6" font-weight="bold" fill="#b91c1c" '
        f'data-role="print-scale-warning">{escape(guide.print_calibration.no_fit_to_page_warning)}</text>'
    )
    parts.append(
        f'<text x="8.00" y="15.20" font-size="2.2" fill="#374151">'
        f"Hash: {escape(guide.candidate_content_hash[:16])}... | Rev: {guide.guide_revision} | "
        f"Mirror: {escape(guide.mirror_spec.formula)}</text>"
    )

    # Pin-1 legend & book-page flip diagram
    parts.append(
        '<g data-legend="pin1-and-flip" transform="translate(8.0, 17.0)">'
        '<rect x="0" y="0" width="95.0" height="7.0" rx="1.0" fill="#f8fafc" stroke="#94a3b8" stroke-width="0.25"/>'
        '<circle cx="4.0" cy="3.5" r="1.2" fill="none" stroke="#d97706" stroke-width="0.35"/>'
        '<text x="7.0" y="4.3" font-size="2.1" fill="#1e293b">Pin 1 / 极性标记</text>'
        '<path d="M 38 3.5 L 48 3.5 M 45 2.0 L 48 3.5 L 45 5.0" fill="none" stroke="#0284c7" stroke-width="0.45"/>'
        '<text x="50.5" y="4.3" font-size="2.1" fill="#0369a1">翻书式左右镜像 (TOP-L 对齐)</text>'
        "</g>"
    )

    # Unacknowledged risks banner
    if guide.unacknowledged_risks:
        risk_summary = "; ".join(f"{r.code}: {r.message}" for r in guide.unacknowledged_risks[:3])
        if len(guide.unacknowledged_risks) > 3:
            risk_summary += f" (+{len(guide.unacknowledged_risks) - 3} more)"
        parts.append(
            f'<g data-role="unacknowledged-risks-banner" transform="translate(8.0, 25.0)">'
            f'<rect x="0" y="0" width="{canvas_w - 16.0:.2f}" height="7.5" rx="1.0" '
            f'fill="#fef3c7" stroke="#d97706" stroke-width="0.4"/>'
            f'<text x="2.5" y="4.8" font-size="2.1" font-weight="bold" fill="#92400e">'
            f"未确认工艺风险 ({len(guide.unacknowledged_risks)}): {escape(risk_summary)}</text></g>"
        )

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

    return parts


def _render_svg_common(
    project: ProjectDocument,
    cand: LayoutCandidate,
    guide: SolderingGuide,
    view_side: ViewSide,
) -> str:
    board = project.board
    header_h = 35.0 if guide.unacknowledged_risks else 26.5
    bx = 14.0
    by = header_h + 6.0
    canvas_w = max(165.0, bx + board.board_size_mm.width_mm + 34.0)
    canvas_h = max(by + board.board_size_mm.height_mm + 24.0, by + guide.print_calibration.ruler_y_mm + 12.0)

    elems: list[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{canvas_w:.2f}mm" height="{canvas_h:.2f}mm" '
        f'viewBox="0 0 {canvas_w:.2f} {canvas_h:.2f}" data-view="{view_side}" '
        f'data-scale-ratio="{guide.print_calibration.scale_ratio:.1f}" '
        f'data-board-origin-mm="{bx:.2f},{by:.2f}">',
        f'<rect x="0" y="0" width="{canvas_w:.2f}" height="{canvas_h:.2f}" fill="#ffffff"/>',
    ]

    elems.extend(_render_calibration_header(project, cand, guide, view_side, canvas_w, bx, by, board))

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

        # Swapped pins explicit physical pin annotation
        for lpin, ppin in sorted(pl.pin_swap_map.items()):
            if ppin != lpin:
                pt = pl.pin_grid_map[lpin]
                pmm = gk.grid_to_mm(pt, board)
                if view_side == "bottom_mirror":
                    pmm = gk.front_to_back_mm(pmm, board)
                lbl = format_pin_label(pl.refdes, ppin, lpin)
                elems.append(
                    f'<text x="{bx + pmm.x_mm:.3f}" y="{by + pmm.y_mm - 1.3:.3f}" '
                    f'font-size="1.4" text-anchor="middle" fill="#b91c1c" data-pin-swap="true">{escape(lbl)}</text>'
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
        for tr in cand.routing.bottom_bare_traces:
            pts = [gk.front_to_back_mm(gk.grid_to_mm(wp, board), board) for wp in tr.path_points]
            pt_str = " ".join(f"{bx + p.x_mm:.3f},{by + p.y_mm:.3f}" for p in pts)
            sw = 0.85 if tr.is_power_trunk else 0.55
            elems.append(
                f'<polyline data-layer="bottom_bare" data-net="{escape(tr.net_id)}" '
                f'points="{pt_str}" fill="none" stroke="#d97706" stroke-width="{sw:.2f}" stroke-linecap="round"/>'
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
