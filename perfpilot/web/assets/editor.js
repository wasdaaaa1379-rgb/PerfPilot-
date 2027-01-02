/* PerfPilot 原生 2D SVG 交互编辑画布模块（零外链，导出 window.PerfPilotEditor） */
(function (global) {
  "use strict";

  const EPS = 1e-6;
  const BARE_HEADER_MIN_CHEBYSHEV_GRIDS = 3;

  function createSvgEl(svgEl, tag, attrs) {
    const el = document.createElementNS(svgEl.namespaceURI, tag);
    if (attrs) {
      const keys = Object.keys(attrs);
      for (let i = 0; i < keys.length; i += 1) {
        el.setAttribute(keys[i], String(attrs[keys[i]]));
      }
    }
    return el;
  }

  function removeOverlay(svgEl, role) {
    const prev = svgEl.querySelector('[data-role="' + role + '"]');
    if (prev) prev.remove();
  }

  function clientToSvgMM(svgEl, clientX, clientY) {
    const ctm = svgEl.getScreenCTM();
    if (!ctm) return null;
    const inv = ctm.inverse();
    const pt = svgEl.createSVGPoint();
    pt.x = clientX;
    pt.y = clientY;
    const mapped = pt.matrixTransform(inv);
    return { x: mapped.x, y: mapped.y };
  }

  function svgMMToBoardGrid(svgPt, mapping) {
    if (!svgPt || !mapping) return null;
    const localX = svgPt.x - mapping.board_origin_x_mm;
    const localY = svgPt.y - mapping.board_origin_y_mm;
    const xBoardMm = mapping.mirrored
      ? (mapping.board_width_mm - localX)
      : localX;
    const yBoardMm = localY;
    const pitch = mapping.pitch_mm || 2.54;
    const gx = Math.round((xBoardMm - mapping.edge_margin_left_mm) / pitch);
    const gy = Math.round((yBoardMm - mapping.edge_margin_top_mm) / pitch);
    if (gx < 0 || gx >= mapping.cols || gy < 0 || gy >= mapping.rows) {
      return null;
    }
    return { x: gx, y: gy };
  }

  function boardGridToSvgMM(gridPt, mapping) {
    const pitch = mapping.pitch_mm || 2.54;
    const frontX = mapping.edge_margin_left_mm + gridPt.x * pitch;
    const frontY = mapping.edge_margin_top_mm + gridPt.y * pitch;
    const viewX = mapping.mirrored ? (mapping.board_width_mm - frontX) : frontX;
    return {
      x: mapping.board_origin_x_mm + viewX,
      y: mapping.board_origin_y_mm + frontY
    };
  }

  function rectToViewBoardMM(rect, mapping) {
    if (!mapping.mirrored) {
      return {
        x_min: rect.x_min,
        y_min: rect.y_min,
        x_max: rect.x_max,
        y_max: rect.y_max
      };
    }
    const w = mapping.board_width_mm;
    return {
      x_min: w - rect.x_max,
      y_min: rect.y_min,
      x_max: w - rect.x_min,
      y_max: rect.y_max
    };
  }

  function shiftRect(rect, dxMm, dyMm) {
    return {
      x_min: rect.x_min + dxMm,
      y_min: rect.y_min + dyMm,
      x_max: rect.x_max + dxMm,
      y_max: rect.y_max + dyMm
    };
  }

  function rectsOverlap(a, b) {
    return (
      a.x_min < b.x_max - EPS &&
      a.x_max > b.x_min + EPS &&
      a.y_min < b.y_max - EPS &&
      a.y_max > b.y_min + EPS
    );
  }

  function pinToGrid(pin, mapping) {
    const gx = Math.round((pin.front_mm.x_mm - mapping.edge_margin_left_mm) / mapping.pitch_mm);
    const gy = Math.round((pin.front_mm.y_mm - mapping.edge_margin_top_mm) / mapping.pitch_mm);
    return { x: gx, y: gy };
  }

  function buildPinNetLookup(state) {
    const byPin = {};
    const byNet = {};
    const nets = (state && state.nets) || [];
    for (let i = 0; i < nets.length; i += 1) {
      const net = nets[i];
      const nodes = net.nodes || [];
      byNet[net.net_id] = nodes;
      for (let j = 0; j < nodes.length; j += 1) {
        const nd = nodes[j];
        byPin[nd.refdes + "::" + nd.logical_pin] = net.net_id;
      }
    }
    return { byPin: byPin, byNet: byNet };
  }

  function buildHeaderRefdesSet(state) {
    const fpCatById = {};
    const fpOpts = (state && state.footprint_options) || [];
    for (let i = 0; i < fpOpts.length; i += 1) {
      fpCatById[fpOpts[i].footprint_id] = fpOpts[i].category;
    }
    const headerSet = {};
    const comps = (state && state.components) || [];
    for (let i = 0; i < comps.length; i += 1) {
      const c = comps[i];
      if (fpCatById[c.footprint_id] === "header" || c.header_interface_mode) {
        headerSet[c.refdes] = true;
      }
    }
    return headerSet;
  }

  function computeComponentViewBBox(pl, mapping) {
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;

    const rects = pl.body_rects_mm || [];
    for (let i = 0; i < rects.length; i += 1) {
      const vr = rectToViewBoardMM(rects[i], mapping);
      if (vr.x_min < minX) minX = vr.x_min;
      if (vr.y_min < minY) minY = vr.y_min;
      if (vr.x_max > maxX) maxX = vr.x_max;
      if (vr.y_max > maxY) maxY = vr.y_max;
    }

    const padMargin = Math.max(1.15, (mapping.pitch_mm || 2.54) * 0.45);
    const pins = pl.pins || [];
    for (let i = 0; i < pins.length; i += 1) {
      const pt = mapping.mirrored ? pins[i].back_mm : pins[i].front_mm;
      if (!pt) continue;
      if (pt.x_mm - padMargin < minX) minX = pt.x_mm - padMargin;
      if (pt.y_mm - padMargin < minY) minY = pt.y_mm - padMargin;
      if (pt.x_mm + padMargin > maxX) maxX = pt.x_mm + padMargin;
      if (pt.y_mm + padMargin > maxY) maxY = pt.y_mm + padMargin;
    }

    if (!isFinite(minX) || !isFinite(minY)) {
      return null;
    }
    return {
      x_min: minX,
      y_min: minY,
      x_max: maxX,
      y_max: maxY
    };
  }

  function evaluateLightweightDragCheck(pl, dxGrid, dyGrid, state, mapping) {
    const reasons = [];
    const pitch = mapping.pitch_mm || 2.54;
    const dxMm = dxGrid * pitch;
    const dyMm = dyGrid * pitch;
    const cols = mapping.cols;
    const rows = mapping.rows;

    const newOriginX = pl.origin.x + dxGrid;
    const newOriginY = pl.origin.y + dyGrid;
    if (newOriginX < 0 || newOriginX >= cols || newOriginY < 0 || newOriginY >= rows) {
      reasons.push("器件原点越出板孔范围 (" + newOriginX + ", " + newOriginY + ")");
    }

    const movedPins = (pl.pins || []).map(function (p) {
      const g = pinToGrid(p, mapping);
      return {
        logical_pin: p.logical_pin,
        gx: g.x + dxGrid,
        gy: g.y + dyGrid,
        x_mm: p.front_mm.x_mm + dxMm,
        y_mm: p.front_mm.y_mm + dyMm
      };
    });

    for (let i = 0; i < movedPins.length; i += 1) {
      const mp = movedPins[i];
      if (mp.gx < 0 || mp.gx >= cols || mp.gy < 0 || mp.gy >= rows) {
        reasons.push("引脚 P" + mp.logical_pin + " 越出洞洞板边界");
        break;
      }
    }

    const movedBodies = (pl.body_rects_mm || []).map(function (r) {
      return shiftRect(r, dxMm, dyMm);
    });
    const movedKeepout = pl.keepout_rect_mm ? shiftRect(pl.keepout_rect_mm, dxMm, dyMm) : null;

    for (let i = 0; i < movedBodies.length; i += 1) {
      const mb = movedBodies[i];
      if (
        mb.x_min < -EPS ||
        mb.y_min < -EPS ||
        mb.x_max > mapping.board_width_mm + EPS ||
        mb.y_max > mapping.board_height_mm + EPS
      ) {
        reasons.push("元件本体越出板框范围");
        break;
      }
    }

    const others = (state && state.placements_overlay) || [];
    const pinLookup = buildPinNetLookup(state);
    const headerSet = buildHeaderRefdesSet(state);
    const draggedIsHeader = !!headerSet[pl.refdes];
    const draggedIsBareClip = pl.header_interface_mode === "bare_clip";

    const otherHoleMap = {};
    let bodyOverlapRef = null;
    let keepoutOverlapRef = null;
    let bareClipConflict = null;

    for (let i = 0; i < others.length; i += 1) {
      const other = others[i];
      if (other.refdes === pl.refdes) continue;

      const otherPins = other.pins || [];
      for (let j = 0; j < otherPins.length; j += 1) {
        const og = pinToGrid(otherPins[j], mapping);
        otherHoleMap[og.x + "," + og.y] = other.refdes;
      }

      if (!bodyOverlapRef) {
        const otherBodies = other.body_rects_mm || [];
        for (let a = 0; a < movedBodies.length && !bodyOverlapRef; a += 1) {
          for (let b = 0; b < otherBodies.length; b += 1) {
            if (rectsOverlap(movedBodies[a], otherBodies[b])) {
              bodyOverlapRef = other.refdes;
              break;
            }
          }
        }
      }

      if (!keepoutOverlapRef) {
        if (other.keepout_rect_mm) {
          for (let a = 0; a < movedBodies.length; a += 1) {
            if (rectsOverlap(movedBodies[a], other.keepout_rect_mm)) {
              keepoutOverlapRef = other.refdes;
              break;
            }
          }
        }
        if (!keepoutOverlapRef && movedKeepout) {
          const otherBodies = other.body_rects_mm || [];
          for (let b = 0; b < otherBodies.length; b += 1) {
            if (rectsOverlap(movedKeepout, otherBodies[b])) {
              keepoutOverlapRef = other.refdes;
              break;
            }
          }
        }
      }

      if (
        !bareClipConflict &&
        draggedIsHeader &&
        headerSet[other.refdes] &&
        (draggedIsBareClip || other.header_interface_mode === "bare_clip")
      ) {
        for (let a = 0; a < movedPins.length && !bareClipConflict; a += 1) {
          const mp = movedPins[a];
          const netA = pinLookup.byPin[pl.refdes + "::" + mp.logical_pin];
          if (!netA) continue;
          for (let b = 0; b < otherPins.length; b += 1) {
            const op = otherPins[b];
            const netB = pinLookup.byPin[other.refdes + "::" + op.logical_pin];
            if (!netB || netA === netB) continue;
            const og = pinToGrid(op, mapping);
            const cheb = Math.max(Math.abs(mp.gx - og.x), Math.abs(mp.gy - og.y));
            if (cheb < BARE_HEADER_MIN_CHEBYSHEV_GRIDS) {
              bareClipConflict = other.refdes + " (切比雪夫距=" + cheb + "格 < 3格)";
              break;
            }
          }
        }
      }
    }

    for (let i = 0; i < movedPins.length; i += 1) {
      const mp = movedPins[i];
      const hitRef = otherHoleMap[mp.gx + "," + mp.gy];
      if (hitRef) {
        reasons.push("引脚 P" + mp.logical_pin + " 与 " + hitRef + " 引脚撞孔");
        break;
      }
    }
    if (bodyOverlapRef) {
      reasons.push("元件本体与 " + bodyOverlapRef + " 重叠");
    }
    if (keepoutOverlapRef) {
      reasons.push("与 " + keepoutOverlapRef + " 禁空区重叠");
    }
    if (bareClipConflict) {
      reasons.push("异网裸排针间距不足: " + bareClipConflict);
    }

    return {
      ok: reasons.length === 0,
      reasons: reasons,
      movedPins: movedPins,
      movedBodies: movedBodies
    };
  }

  function renderRatsnestOverlay(svgEl, state, mapping, showRatsnest) {
    removeOverlay(svgEl, "ratsnest-overlay");
    if (!showRatsnest) return;
    const edges = (state && state.ratsnest) || [];
    if (!edges.length) return;

    const bx = mapping.board_origin_x_mm;
    const by = mapping.board_origin_y_mm;
    const isBack = !!mapping.mirrored;

    const g = createSvgEl(svgEl, "g", {
      "data-role": "ratsnest-overlay",
      "pointer-events": "none"
    });

    for (let i = 0; i < edges.length; i += 1) {
      const edge = edges[i];
      const fromPt = isBack ? edge.from_back_mm : edge.from_front_mm;
      const toPt = isBack ? edge.to_back_mm : edge.to_front_mm;
      if (!fromPt || !toPt) continue;

      const x1 = bx + fromPt.x_mm;
      const y1 = by + fromPt.y_mm;
      const x2 = bx + toPt.x_mm;
      const y2 = by + toPt.y_mm;

      g.appendChild(createSvgEl(svgEl, "line", {
        x1: x1.toFixed(3),
        y1: y1.toFixed(3),
        x2: x2.toFixed(3),
        y2: y2.toFixed(3),
        stroke: "#ffffff",
        "stroke-width": "1.1",
        "stroke-opacity": "0.78",
        "stroke-dasharray": "1.7 1.0",
        "stroke-linecap": "round"
      }));

      g.appendChild(createSvgEl(svgEl, "line", {
        x1: x1.toFixed(3),
        y1: y1.toFixed(3),
        x2: x2.toFixed(3),
        y2: y2.toFixed(3),
        stroke: "#e11d48",
        "stroke-width": "0.62",
        "stroke-dasharray": "1.7 1.0",
        "stroke-linecap": "round",
        "data-net-id": edge.net_id || ""
      }));

      g.appendChild(createSvgEl(svgEl, "circle", {
        cx: x1.toFixed(3),
        cy: y1.toFixed(3),
        r: "0.85",
        fill: "#e11d48",
        stroke: "#ffffff",
        "stroke-width": "0.24"
      }));

      g.appendChild(createSvgEl(svgEl, "circle", {
        cx: x2.toFixed(3),
        cy: y2.toFixed(3),
        r: "0.85",
        fill: "#e11d48",
        stroke: "#ffffff",
        "stroke-width": "0.24"
      }));

      const dist = Math.hypot(x2 - x1, y2 - y1);
      if (edge.net_id && dist >= 5.5) {
        const mx = (x1 + x2) / 2;
        const my = (y1 + y2) / 2;
        const lbl = String(edge.net_id);
        const w = Math.max(4.4, lbl.length * 1.15 + 1.4);
        g.appendChild(createSvgEl(svgEl, "rect", {
          x: (mx - w / 2).toFixed(3),
          y: (my - 1.35).toFixed(3),
          width: w.toFixed(3),
          height: "2.4",
          rx: "0.5",
          fill: "#9f1239",
          "fill-opacity": "0.88"
        }));
        const txt = createSvgEl(svgEl, "text", {
          x: mx.toFixed(3),
          y: (my + 0.45).toFixed(3),
          "text-anchor": "middle",
          "font-size": "1.55",
          "font-weight": "bold",
          fill: "#ffffff"
        });
        txt.textContent = lbl;
        g.appendChild(txt);
      }
    }

    svgEl.appendChild(g);
  }

  function appendLockBadge(svgEl, groupEl, x, y) {
    const badgeG = createSvgEl(svgEl, "g", {
      "data-role": "lock-badge",
      "pointer-events": "none"
    });
    badgeG.appendChild(createSvgEl(svgEl, "rect", {
      x: x.toFixed(3),
      y: y.toFixed(3),
      width: "3.2",
      height: "3.2",
      rx: "0.65",
      fill: "#d97706",
      stroke: "#ffffff",
      "stroke-width": "0.28"
    }));
    // Inline SVG padlock shackle + body (zero external icon fonts)
    badgeG.appendChild(createSvgEl(svgEl, "path", {
      d: "M " + (x + 1.05).toFixed(3) + " " + (y + 1.45).toFixed(3) +
        " V " + (y + 1.05).toFixed(3) +
        " A 0.55 0.55 0 0 1 " + (x + 2.15).toFixed(3) + " " + (y + 1.05).toFixed(3) +
        " V " + (y + 1.45).toFixed(3),
      fill: "none",
      stroke: "#ffffff",
      "stroke-width": "0.32",
      "stroke-linecap": "round"
    }));
    badgeG.appendChild(createSvgEl(svgEl, "rect", {
      x: (x + 0.8).toFixed(3),
      y: (y + 1.45).toFixed(3),
      width: "1.6",
      height: "1.2",
      rx: "0.25",
      fill: "#ffffff"
    }));
    groupEl.appendChild(badgeG);
  }

  function renderDragPreviewOverlay(svgEl, pl, check, state, mapping) {
    removeOverlay(svgEl, "drag-preview-overlay");
    const bx = mapping.board_origin_x_mm;
    const by = mapping.board_origin_y_mm;
    const strokeColor = check.ok ? "#16a34a" : "#dc2626";
    const fillColor = check.ok ? "rgba(22, 163, 74, 0.18)" : "rgba(220, 38, 38, 0.22)";

    const g = createSvgEl(svgEl, "g", {
      "data-role": "drag-preview-overlay",
      "pointer-events": "none"
    });

    // Rubberband ratsnest lines for affected nets
    const pinLookup = buildPinNetLookup(state);
    const plByRef = {};
    const overlays = (state && state.placements_overlay) || [];
    for (let i = 0; i < overlays.length; i += 1) {
      plByRef[overlays[i].refdes] = overlays[i];
    }

    for (let i = 0; i < check.movedPins.length; i += 1) {
      const mp = check.movedPins[i];
      const netId = pinLookup.byPin[pl.refdes + "::" + mp.logical_pin];
      if (!netId) continue;
      const netNodes = pinLookup.byNet[netId] || [];
      let bestTarget = null;
      let bestDist = Infinity;
      for (let j = 0; j < netNodes.length; j += 1) {
        const nd = netNodes[j];
        if (nd.refdes === pl.refdes) continue;
        const otherPl = plByRef[nd.refdes];
        if (!otherPl) continue;
        const otherPin = (otherPl.pins || []).find(function (p) {
          return p.logical_pin === nd.logical_pin;
        });
        if (!otherPin || !otherPin.front_mm) continue;
        const d = Math.hypot(
          otherPin.front_mm.x_mm - mp.x_mm,
          otherPin.front_mm.y_mm - mp.y_mm
        );
        if (d < bestDist) {
          bestDist = d;
          bestTarget = otherPin.front_mm;
        }
      }
      if (bestTarget) {
        g.appendChild(createSvgEl(svgEl, "line", {
          x1: (bx + mp.x_mm).toFixed(3),
          y1: (by + mp.y_mm).toFixed(3),
          x2: (bx + bestTarget.x_mm).toFixed(3),
          y2: (by + bestTarget.y_mm).toFixed(3),
          stroke: "#f59e0b",
          "stroke-width": "0.55",
          "stroke-dasharray": "1.2 0.8",
          "stroke-linecap": "round"
        }));
      }
    }

    // Translated body preview boxes
    for (let i = 0; i < check.movedBodies.length; i += 1) {
      const r = check.movedBodies[i];
      g.appendChild(createSvgEl(svgEl, "rect", {
        x: (bx + r.x_min).toFixed(3),
        y: (by + r.y_min).toFixed(3),
        width: Math.max(0.5, r.x_max - r.x_min).toFixed(3),
        height: Math.max(0.5, r.y_max - r.y_min).toFixed(3),
        rx: "0.5",
        fill: fillColor,
        stroke: strokeColor,
        "stroke-width": "0.65",
        "stroke-dasharray": "1.4 0.8"
      }));
    }

    // Translated pin preview circles
    for (let i = 0; i < check.movedPins.length; i += 1) {
      const mp = check.movedPins[i];
      g.appendChild(createSvgEl(svgEl, "circle", {
        cx: (bx + mp.x_mm).toFixed(3),
        cy: (by + mp.y_mm).toFixed(3),
        r: "1.05",
        fill: strokeColor,
        "fill-opacity": "0.35",
        stroke: strokeColor,
        "stroke-width": "0.45"
      }));
    }

    svgEl.appendChild(g);
  }

  function renderInteractiveComponentsOverlay(svgEl, options) {
    removeOverlay(svgEl, "interactive-components-overlay");
    removeOverlay(svgEl, "drag-preview-overlay");

    const state = options.state;
    const mapping = options.mapping;
    const editMode = !!options.editMode;
    const activeTool = options.activeTool || "component";
    const previewMode = options.previewMode || "front";
    const selectedRefdes = options.selectedRefdes || null;
    const callbacks = options.callbacks || {};
    const passThroughClicks = editMode && activeTool !== "component";

    const placements = (state && state.placements_overlay) || [];
    if (!placements.length) return;

    const bx = mapping.board_origin_x_mm;
    const by = mapping.board_origin_y_mm;

    const container = createSvgEl(svgEl, "g", {
      "data-role": "interactive-components-overlay",
      "pointer-events": passThroughClicks ? "none" : "auto"
    });

    for (let i = 0; i < placements.length; i += 1) {
      const pl = placements[i];
      const bbox = computeComponentViewBBox(pl, mapping);
      if (!bbox) continue;

      const isLocked = !!pl.is_locked;
      const isSelected = selectedRefdes === pl.refdes;
      const isDraggable = editMode && activeTool === "component" && previewMode === "front" && !isLocked;

      const g = createSvgEl(svgEl, "g", {
        "data-refdes": pl.refdes,
        "data-locked": isLocked ? "true" : "false",
        "class": "pp-comp-hit" + (isDraggable ? " pp-draggable" : "") + (isSelected ? " pp-selected" : "")
      });

      const titleEl = createSvgEl(svgEl, "title");
      titleEl.textContent = pl.refdes + (pl.value ? (" (" + pl.value + ")") : "") +
        " | 孔位 " + (pl.origin_label || "") +
        " | 旋转 " + pl.rotation + "°" +
        (isLocked ? " | 已锁定" : "");
      g.appendChild(titleEl);

      // Transparent interactive hitbox covering body_rects_mm + pins
      const hitX = bx + bbox.x_min;
      const hitY = by + bbox.y_min;
      const hitW = Math.max(2.0, bbox.x_max - bbox.x_min);
      const hitH = Math.max(2.0, bbox.y_max - bbox.y_min);

      g.appendChild(createSvgEl(svgEl, "rect", {
        x: hitX.toFixed(3),
        y: hitY.toFixed(3),
        width: hitW.toFixed(3),
        height: hitH.toFixed(3),
        rx: "0.6",
        fill: isSelected ? "rgba(2, 132, 199, 0.11)" : "transparent",
        stroke: isSelected ? "#0284c7" : (isLocked ? "#d97706" : "transparent"),
        "stroke-width": isSelected ? "0.58" : (isLocked ? "0.35" : "0.01"),
        "stroke-dasharray": isSelected ? "none" : (isLocked ? "0.9 0.6" : "none"),
        "pointer-events": passThroughClicks ? "none" : "all"
      }));

      // When selected, also outline exact body_rects_mm
      if (isSelected) {
        const rects = pl.body_rects_mm || [];
        for (let rIdx = 0; rIdx < rects.length; rIdx += 1) {
          const vr = rectToViewBoardMM(rects[rIdx], mapping);
          g.appendChild(createSvgEl(svgEl, "rect", {
            x: (bx + vr.x_min).toFixed(3),
            y: (by + vr.y_min).toFixed(3),
            width: Math.max(0.4, vr.x_max - vr.x_min).toFixed(3),
            height: Math.max(0.4, vr.y_max - vr.y_min).toFixed(3),
            rx: "0.35",
            fill: "none",
            stroke: "#0369a1",
            "stroke-width": "0.35",
            "pointer-events": "none"
          }));
        }
      }

      if (isLocked) {
        appendLockBadge(svgEl, g, hitX + hitW - 2.6, hitY - 1.2);
      }

      bindComponentPointerHandlers(g, svgEl, pl, {
        state: state,
        mapping: mapping,
        editMode: editMode,
        previewMode: previewMode,
        callbacks: callbacks
      });

      container.appendChild(g);
    }

    svgEl.appendChild(container);
  }

  function bindComponentPointerHandlers(gEl, svgEl, pl, ctx) {
    let activePointerId = null;
    let startClientX = 0;
    let startClientY = 0;
    let startScaleX = 1;
    let startScaleY = 1;
    let dragStarted = false;
    let lastDxGrid = 0;
    let lastDyGrid = 0;
    let backWarned = false;
    let lockWarned = false;

    function resetDragVisuals() {
      activePointerId = null;
      startScaleX = 1;
      startScaleY = 1;
      dragStarted = false;
      lastDxGrid = 0;
      lastDyGrid = 0;
      backWarned = false;
      lockWarned = false;
      gEl.classList.remove("pp-dragging");
      removeOverlay(svgEl, "drag-preview-overlay");
    }

    gEl.addEventListener("pointerdown", function (ev) {
      if (ev.button !== 0) return;
      if (ctx.editMode) {
        ev.preventDefault();
      }

      if (ctx.editMode) {
        activePointerId = ev.pointerId;
        startClientX = ev.clientX;
        startClientY = ev.clientY;
        const ctm = typeof svgEl.getScreenCTM === "function" ? svgEl.getScreenCTM() : null;
        const sx = ctm ? Math.hypot(ctm.a, ctm.b) : 0;
        const sy = ctm ? Math.hypot(ctm.c, ctm.d) : 0;
        startScaleX = (isFinite(sx) && sx > 0) ? sx : 1;
        startScaleY = (isFinite(sy) && sy > 0) ? sy : 1;
        dragStarted = false;
        lastDxGrid = 0;
        lastDyGrid = 0;
        backWarned = false;
        lockWarned = false;

        if (typeof gEl.setPointerCapture === "function") {
          try {
            gEl.setPointerCapture(ev.pointerId);
          } catch (_err) {
            // Synthetic events may not support capture
          }
        }
      }

      if (ctx.callbacks.onSelectComponent) {
        ctx.callbacks.onSelectComponent(pl.refdes, { fromCanvasPointerDown: !!ctx.editMode });
      }
    });

    gEl.addEventListener("pointermove", function (ev) {
      if (activePointerId === null || ev.pointerId !== activePointerId) return;
      const movePx = Math.hypot(ev.clientX - startClientX, ev.clientY - startClientY);
      if (movePx < 4) return;

      if (ctx.previewMode === "back") {
        if (!backWarned) {
          backWarned = true;
          if (ctx.callbacks.onBackDragAttempt) {
            ctx.callbacks.onBackDragAttempt(pl.refdes);
          }
        }
        return;
      }

      if (pl.is_locked) {
        if (!lockWarned) {
          lockWarned = true;
          if (ctx.callbacks.onLockedDragAttempt) {
            ctx.callbacks.onLockedDragAttempt(pl.refdes);
          }
        }
        return;
      }

      const pitch = ctx.mapping.pitch_mm || 2.54;
      const dxGrid = Math.round((ev.clientX - startClientX) / (startScaleX * pitch));
      const dyGrid = Math.round((ev.clientY - startClientY) / (startScaleY * pitch));

      if (!dragStarted) {
        dragStarted = true;
        gEl.classList.add("pp-dragging");
      }

      if (dxGrid === lastDxGrid && dyGrid === lastDyGrid && svgEl.querySelector('[data-role="drag-preview-overlay"]')) {
        return;
      }
      lastDxGrid = dxGrid;
      lastDyGrid = dyGrid;

      const check = evaluateLightweightDragCheck(pl, dxGrid, dyGrid, ctx.state, ctx.mapping);
      renderDragPreviewOverlay(svgEl, pl, check, ctx.state, ctx.mapping);

      if (ctx.callbacks.onDragStatus) {
        ctx.callbacks.onDragStatus({
          active: true,
          refdes: pl.refdes,
          fromOrigin: { x: pl.origin.x, y: pl.origin.y },
          toOrigin: { x: pl.origin.x + dxGrid, y: pl.origin.y + dyGrid },
          dxGrid: dxGrid,
          dyGrid: dyGrid,
          ok: check.ok,
          reasons: check.reasons
        });
      }
    });

    function finishPointer(ev, isCancel) {
      if (activePointerId === null || ev.pointerId !== activePointerId) return;
      if (typeof gEl.releasePointerCapture === "function") {
        try {
          gEl.releasePointerCapture(ev.pointerId);
        } catch (_err) {
          // Ignore if not captured
        }
      }
      const committed = !isCancel && dragStarted && ctx.previewMode === "front" && !pl.is_locked;
      const dxGrid = lastDxGrid;
      const dyGrid = lastDyGrid;
      resetDragVisuals();

      if (ctx.callbacks.onDragStatus) {
        ctx.callbacks.onDragStatus({ active: false });
      }

      if (committed && (dxGrid !== 0 || dyGrid !== 0) && ctx.callbacks.onCommitMove) {
        ctx.callbacks.onCommitMove(pl.refdes, {
          x: pl.origin.x + dxGrid,
          y: pl.origin.y + dyGrid
        });
      } else if (ctx.callbacks.onSelectionVisualSync) {
        ctx.callbacks.onSelectionVisualSync();
      }
    }

    gEl.addEventListener("pointerup", function (ev) {
      finishPointer(ev, false);
    });

    gEl.addEventListener("pointercancel", function (ev) {
      finishPointer(ev, true);
    });
  }

  function renderInteractiveRoutesOverlay(svgEl, options) {
    removeOverlay(svgEl, "interactive-routes-overlay");
    if (!options || !options.editMode || options.activeTool !== "delete_route") return;

    const state = options.state;
    const mapping = options.mapping;
    const previewMode = options.previewMode || "front";
    const callbacks = options.callbacks || {};
    const routes = (state && state.routes_overlay) || [];
    if (!routes.length) return;

    const isBack = previewMode === "back" || !!mapping.mirrored;
    const bx = mapping.board_origin_x_mm;
    const by = mapping.board_origin_y_mm;

    const container = createSvgEl(svgEl, "g", {
      "data-role": "interactive-routes-overlay"
    });

    for (let i = 0; i < routes.length; i += 1) {
      const rt = routes[i];
      const matchesSide = isBack
        ? (rt.route_type === "bottom_bare" || rt.route_type === "bent_lead" || rt.route_type === "bottom_insulated")
        : (rt.route_type === "top_insulated");
      if (!matchesSide) continue;

      const pts = isBack ? rt.back_mm : rt.front_mm;
      if (!pts || pts.length < 2) continue;

      const ptsStr = pts.map(function (p) {
        return (bx + p.x_mm).toFixed(3) + "," + (by + p.y_mm).toFixed(3);
      }).join(" ");

      const routeG = createSvgEl(svgEl, "g", {
        "class": "pp-route-hit",
        "data-route-type": rt.route_type,
        "data-route-id": rt.route_id,
        "data-net-id": rt.net_id || ""
      });

      const titleEl = createSvgEl(svgEl, "title");
      titleEl.textContent = "点击删除走线 " + rt.route_id +
        " | 类型: " + rt.route_type +
        (rt.routing_method ? (" (" + rt.routing_method + ")") : "") +
        " | 网络: " + (rt.net_id || "");
      routeG.appendChild(titleEl);

      // Visual hover indicator line
      routeG.appendChild(createSvgEl(svgEl, "polyline", {
        "class": "pp-route-hit-visual",
        points: ptsStr,
        fill: "none",
        stroke: "#ef4444",
        "stroke-width": "0.95",
        "stroke-dasharray": "1.2 0.7",
        "stroke-linecap": "round",
        "stroke-linejoin": "round",
        "pointer-events": "none"
      }));

      // Wide transparent click target path
      routeG.appendChild(createSvgEl(svgEl, "polyline", {
        points: ptsStr,
        fill: "none",
        stroke: "transparent",
        "stroke-width": "2.8",
        "stroke-linecap": "round",
        "stroke-linejoin": "round",
        "pointer-events": "stroke",
        "data-route-type": rt.route_type,
        "data-route-id": rt.route_id,
        "data-net-id": rt.net_id || ""
      }));

      routeG.addEventListener("click", function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        if (callbacks.onDeleteRoute) {
          callbacks.onDeleteRoute(rt);
        }
      });

      container.appendChild(routeG);
    }

    svgEl.appendChild(container);
  }

  function renderRouteDraftOverlay(svgEl, options) {
    removeOverlay(svgEl, "route-draft-overlay");
    if (!options || !options.editMode || options.activeTool !== "draw_route") return;

    const mapping = options.mapping;
    const callbacks = options.callbacks || {};
    const draftPoints = options.draftPoints || [];
    const draftTypeVal = options.draftRouteType || "bottom_bare:tinned_copper_wire";
    const bx = mapping.board_origin_x_mm;
    const by = mapping.board_origin_y_mm;

    const container = createSvgEl(svgEl, "g", {
      "data-role": "route-draft-overlay"
    });

    // Full-board transparent capture plane so every hole click snaps accurately
    const captureRect = createSvgEl(svgEl, "rect", {
      "data-role": "route-draw-capture",
      "class": "pp-route-draw-capture",
      x: bx.toFixed(3),
      y: by.toFixed(3),
      width: mapping.board_width_mm.toFixed(3),
      height: mapping.board_height_mm.toFixed(3),
      fill: "transparent",
      "pointer-events": "all"
    });
    captureRect.addEventListener("click", function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      const svgPt = clientToSvgMM(svgEl, ev.clientX, ev.clientY);
      const gridPt = svgMMToBoardGrid(svgPt, mapping);
      if (gridPt && callbacks.onAddDraftPoint) {
        callbacks.onAddDraftPoint(gridPt);
      }
    });
    container.appendChild(captureRect);

    if (draftPoints.length > 0) {
      const svgCoords = draftPoints.map(function (pt) {
        return boardGridToSvgMM(pt, mapping);
      });

      const isBare = draftTypeVal.indexOf("bottom_bare") === 0;
      let hasDiagonal = false;
      for (let i = 0; i < draftPoints.length - 1; i += 1) {
        if (draftPoints[i].x !== draftPoints[i + 1].x && draftPoints[i].y !== draftPoints[i + 1].y) {
          hasDiagonal = true;
          break;
        }
      }

      let lineColor = "#0f766e";
      if (draftTypeVal === "top_insulated") lineColor = "#0284c7";
      else if (draftTypeVal === "bottom_insulated") lineColor = "#9333ea";
      else if (isBare && hasDiagonal) lineColor = "#dc2626";

      if (svgCoords.length >= 2) {
        const ptsStr = svgCoords.map(function (p) {
          return p.x.toFixed(3) + "," + p.y.toFixed(3);
        }).join(" ");
        container.appendChild(createSvgEl(svgEl, "polyline", {
          points: ptsStr,
          fill: "none",
          stroke: "#ffffff",
          "stroke-width": "1.35",
          "stroke-opacity": "0.85",
          "stroke-linecap": "round",
          "stroke-linejoin": "round",
          "pointer-events": "none"
        }));
        container.appendChild(createSvgEl(svgEl, "polyline", {
          points: ptsStr,
          fill: "none",
          stroke: lineColor,
          "stroke-width": "0.82",
          "stroke-dasharray": "1.4 0.7",
          "stroke-linecap": "round",
          "stroke-linejoin": "round",
          "pointer-events": "none"
        }));
      }

      for (let i = 0; i < svgCoords.length; i += 1) {
        const sc = svgCoords[i];
        container.appendChild(createSvgEl(svgEl, "circle", {
          cx: sc.x.toFixed(3),
          cy: sc.y.toFixed(3),
          r: "1.1",
          fill: lineColor,
          stroke: "#ffffff",
          "stroke-width": "0.35",
          "pointer-events": "none"
        }));
        const lbl = createSvgEl(svgEl, "text", {
          x: sc.x.toFixed(3),
          y: (sc.y + 0.45).toFixed(3),
          "text-anchor": "middle",
          "font-size": "1.35",
          "font-weight": "bold",
          fill: "#ffffff",
          "pointer-events": "none"
        });
        lbl.textContent = String(i + 1);
        container.appendChild(lbl);
      }
    }

    svgEl.appendChild(container);
  }

  function renderAllOverlays(svgEl, options) {
    if (!svgEl || !options || !options.mapping || !options.state) return;
    renderRatsnestOverlay(svgEl, options.state, options.mapping, options.showRatsnest !== false);
    renderInteractiveComponentsOverlay(svgEl, options);
    renderInteractiveRoutesOverlay(svgEl, options);
    renderRouteDraftOverlay(svgEl, options);
  }

  global.PerfPilotEditor = {
    renderAllOverlays: renderAllOverlays,
    renderRatsnestOverlay: renderRatsnestOverlay,
    renderInteractiveComponentsOverlay: renderInteractiveComponentsOverlay,
    renderInteractiveRoutesOverlay: renderInteractiveRoutesOverlay,
    renderRouteDraftOverlay: renderRouteDraftOverlay,
    evaluateLightweightDragCheck: evaluateLightweightDragCheck,
    clientToSvgMM: clientToSvgMM,
    svgMMToBoardGrid: svgMMToBoardGrid,
    boardGridToSvgMM: boardGridToSvgMM
  };
})(window);
