"""Offline single-file Three.js + ArcballControls interactive 3D perfboard viewer.

Generates a 100% self-contained HTML file with zero external requests (no CDN,
no http:// or https:// literals) that opens cleanly via Windows ``file://``.
"""

from __future__ import annotations

import functools
import html
import json
from pathlib import Path
from typing import Any

from perfpilot.export.scene_3d import build_scene_3d_data
from perfpilot.models.guide import SolderingGuide
from perfpilot.models.layout import LayoutCandidate
from perfpilot.models.project import ProjectDocument

_VENDOR_BUNDLE_PATH = Path(__file__).resolve().parent / "vendor" / "three_viewer_bundle.min.js"


@functools.lru_cache(maxsize=1)
def _load_three_bundle_js() -> str:
    """Load and cache the offline minified Three.js + ArcballControls + RoomEnvironment bundle."""
    raw = _VENDOR_BUNDLE_PATH.read_text(encoding="utf-8")
    return raw.replace("</", "<\\/")


def _safe_embed_json(data: dict[str, Any]) -> str:
    """Serialize JSON safely for embedding inside a <script> tag without tag breakout."""
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return (
        raw.replace("</", "<\\/")
        .replace("<!--", "<\\!--")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>__TITLE__</title>
<style>
:root {
  --bg: #0c121b;
  --panel: rgba(15, 23, 36, 0.94);
  --border: rgba(148, 163, 184, 0.24);
  --text: #e2e8f0;
  --muted: #94a3b8;
  --accent: #38bdf8;
  --accent-dim: rgba(56, 189, 248, 0.18);
  --warn: #f59e0b;
  --danger: #ef4444;
  --ok: #22c55e;
  --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace;
  --sans: system-ui, -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif;
}
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body {
  width: 100%; height: 100%; overflow: hidden;
  background: radial-gradient(circle at 42% 38%, #182538 0%, #0b111a 72%);
  color: var(--text); font-family: var(--sans); font-size: 13px;
  user-select: none; -webkit-user-select: none;
}
#viewport { position: fixed; inset: 0; width: 100vw; height: 100vh; }
#gl-canvas, #label-canvas {
  position: absolute; inset: 0; width: 100%; height: 100%; display: block;
}
#label-canvas { pointer-events: none; }
#webgl-fallback {
  display: none; position: fixed; inset: 66px 24px 86px 24px;
  background: rgba(15, 22, 33, 0.96); border: 1px solid var(--warn);
  border-radius: 10px; padding: 28px; z-index: 40; overflow: auto;
}
#webgl-fallback h2 { color: var(--warn); margin-bottom: 10px; font-size: 18px; }
#webgl-fallback p { color: var(--text); line-height: 1.65; margin-bottom: 8px; }

/* Top Bar: always above drawer, clean responsive single/flex row */
.topbar {
  position: fixed; top: 8px; left: 8px; right: 8px; z-index: 30;
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  flex-wrap: wrap;
  padding: 7px 10px; border-radius: 10px;
  background: var(--panel); border: 1px solid var(--border);
  backdrop-filter: blur(10px);
  box-shadow: 0 6px 24px rgba(0, 0, 0, 0.35);
}
.brand { display: flex; align-items: center; gap: 8px; min-width: 0; }
.brand-badge {
  background: linear-gradient(135deg, #0284c7, #2563eb);
  color: #fff; font-weight: 700; font-size: 11.5px;
  padding: 3px 8px; border-radius: 6px; letter-spacing: 0.4px; white-space: nowrap;
}
.title-wrap { min-width: 0; }
.title-main {
  font-weight: 600; font-size: 13.5px; color: #f8fafc;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 240px;
}
.title-sub { font-size: 10.5px; color: var(--muted); font-family: var(--mono); white-space: nowrap; }
.pill {
  display: inline-flex; align-items: center; gap: 4px;
  padding: 2px 7px; border-radius: 999px; font-size: 11px; font-weight: 600;
  border: 1px solid transparent; white-space: nowrap;
}
.pill-ok { background: rgba(34, 197, 94, 0.14); color: #4ade80; border-color: rgba(34, 197, 94, 0.35); }
.pill-warn { background: rgba(245, 158, 11, 0.16); color: #fbbf24; border-color: rgba(245, 158, 11, 0.4); }
.pill-err { background: rgba(239, 68, 68, 0.16); color: #f87171; border-color: rgba(239, 68, 68, 0.4); }

.toolbar-group { display: flex; align-items: center; gap: 5px; flex-wrap: wrap; }
.btn {
  background: rgba(30, 41, 59, 0.88); color: var(--text);
  border: 1px solid var(--border); border-radius: 7px;
  padding: 5px 8px; font-size: 12px; cursor: pointer;
  transition: background 0.15s, border-color 0.15s, color 0.15s, box-shadow 0.15s;
  white-space: nowrap;
}
.btn:hover { background: rgba(51, 65, 85, 0.95); border-color: rgba(148, 163, 184, 0.48); }
.btn.active { background: var(--accent-dim); border-color: var(--accent); color: #7dd3fc; font-weight: 600; }
.btn-xray {
  border-color: rgba(56, 189, 248, 0.42);
  background: rgba(14, 116, 144, 0.22);
  color: #bae6fd; font-weight: 600;
}
.btn-xray.active {
  background: rgba(6, 182, 212, 0.32);
  border-color: #22d3ee; color: #ecfeff;
  box-shadow: 0 0 12px rgba(34, 211, 238, 0.38);
}
.btn-drawer-toggle {
  border-color: rgba(148, 163, 184, 0.45);
  background: rgba(30, 41, 59, 0.96);
  font-weight: 600;
}
.btn-sm { padding: 3px 7px; font-size: 11px; }
.sep { width: 1px; height: 18px; background: var(--border); margin: 0 2px; }

.xray-inline {
  display: inline-flex; align-items: center; gap: 5px;
  padding: 2px 7px; border-radius: 7px;
  background: rgba(15, 23, 42, 0.72); border: 1px solid var(--border);
}
.xray-inline input[type=range] { width: 72px; accent-color: #22d3ee; cursor: pointer; }
.xray-inline span { font-family: var(--mono); font-size: 11px; color: #7dd3fc; width: 34px; text-align: right; }

/* Right Workbench Drawer: strictly below topbar, collapsed by default */
.drawer {
  position: fixed; top: 64px; right: 8px; bottom: 82px; width: 320px; z-index: 25;
  background: var(--panel); border: 1px solid var(--border); border-radius: 10px;
  backdrop-filter: blur(10px); display: flex; flex-direction: column; overflow: hidden;
  box-shadow: 0 10px 30px rgba(0, 0, 0, 0.42);
  transition: transform 0.22s ease, opacity 0.2s ease;
}
.drawer.collapsed {
  transform: translateX(344px); opacity: 0; pointer-events: none;
}
.drawer-header {
  display: flex; align-items: center; justify-content: space-between;
  padding: 7px 10px; background: rgba(15, 23, 42, 0.9);
  border-bottom: 1px solid var(--border);
}
.drawer-header-title { font-size: 12px; font-weight: 700; color: #cbd5e1; letter-spacing: 0.4px; }
.btn-close-drawer {
  background: rgba(239, 68, 68, 0.16); color: #fca5a5;
  border: 1px solid rgba(239, 68, 68, 0.35); border-radius: 6px;
  padding: 2px 8px; font-size: 11.5px; font-weight: 600; cursor: pointer;
}
.btn-close-drawer:hover { background: rgba(239, 68, 68, 0.28); color: #fff; }
.drawer-tabs {
  display: flex; border-bottom: 1px solid var(--border); background: rgba(15, 23, 42, 0.72);
}
.drawer-tab {
  flex: 1; padding: 7px 4px; text-align: center; cursor: pointer;
  font-size: 11.5px; color: var(--muted); border-bottom: 2px solid transparent;
}
.drawer-tab.active { color: #7dd3fc; border-bottom-color: var(--accent); font-weight: 600; }
.drawer-body { flex: 1; overflow-y: auto; padding: 10px 11px; }
.drawer-body::-webkit-scrollbar { width: 6px; }
.drawer-body::-webkit-scrollbar-thumb { background: rgba(148, 163, 184, 0.3); border-radius: 3px; }

.section { margin-bottom: 12px; }
.section-title {
  font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px;
  color: var(--muted); margin-bottom: 6px; display: flex; justify-content: space-between; align-items: center;
}
.slider-row { display: flex; align-items: center; gap: 8px; }
.slider-row input[type=range] { flex: 1; accent-color: #22d3ee; cursor: pointer; }
.slider-val { font-family: var(--mono); font-size: 11px; color: #7dd3fc; width: 38px; text-align: right; }

.layer-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 5px; }
.layer-chk {
  display: flex; align-items: center; gap: 6px; padding: 5px 7px;
  border-radius: 6px; background: rgba(30, 41, 59, 0.55); border: 1px solid var(--border);
  cursor: pointer; font-size: 12px;
}
.layer-chk input { accent-color: var(--accent); cursor: pointer; }
.swatch { width: 9px; height: 9px; border-radius: 50%; display: inline-block; flex-shrink: 0; }

/* Inspector & Lists */
.card {
  background: rgba(30, 41, 59, 0.52); border: 1px solid var(--border);
  border-radius: 8px; padding: 9px 10px; margin-bottom: 8px;
}
.kv { display: flex; justify-content: space-between; gap: 8px; font-size: 12px; padding: 2px 0; }
.kv .k { color: var(--muted); }
.kv .v { color: #f8fafc; font-family: var(--mono); text-align: right; word-break: break-all; }
.pin-table { width: 100%; border-collapse: collapse; margin-top: 6px; font-size: 11px; font-family: var(--mono); }
.pin-table th, .pin-table td {
  padding: 4px 4px; border-bottom: 1px solid rgba(148, 163, 184, 0.14); text-align: left;
}
.pin-table th { color: var(--muted); font-weight: 600; }
.pin-table tr.swapped-row { background: rgba(239, 68, 68, 0.2); }
.swap-badge {
  background: #dc2626; color: #fff; font-size: 10px; font-weight: 700;
  padding: 1px 4px; border-radius: 4px; margin-left: 3px;
}
.list-item {
  display: flex; align-items: center; justify-content: space-between; gap: 6px;
  padding: 6px 8px; border-radius: 6px; cursor: pointer;
  border: 1px solid transparent; margin-bottom: 4px;
  background: rgba(30, 41, 59, 0.44);
}
.list-item:hover { background: rgba(51, 65, 85, 0.7); }
.list-item.selected { background: var(--accent-dim); border-color: var(--accent); }
.list-main { display: flex; align-items: center; gap: 7px; min-width: 0; }
.list-name { font-family: var(--mono); font-size: 12px; font-weight: 600; color: #f1f5f9; }
.list-sub { font-size: 11px; color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.search-input {
  width: 100%; padding: 6px 8px; margin-bottom: 8px; border-radius: 6px;
  border: 1px solid var(--border); background: rgba(15, 23, 42, 0.84);
  color: var(--text); font-size: 12px; outline: none;
}
.search-input:focus { border-color: var(--accent); }

.drc-item {
  padding: 7px 8px; border-radius: 6px; margin-bottom: 6px; cursor: pointer;
  border-left: 3px solid var(--warn); background: rgba(245, 158, 11, 0.11);
}
.drc-item.err { border-left-color: var(--danger); background: rgba(239, 68, 68, 0.14); }
.drc-item.info { border-left-color: #64748b; background: rgba(100, 116, 139, 0.12); }
.drc-item .code { font-family: var(--mono); font-size: 11px; font-weight: 700; color: #fbbf24; }
.drc-item.err .code { color: #f87171; }
.drc-item.info .code { color: #cbd5e1; }
.drc-item .msg { font-size: 11.5px; color: var(--text); margin-top: 2px; line-height: 1.4; }
details.drc-info-group { margin-top: 8px; }
details.drc-info-group summary {
  cursor: pointer; font-size: 11.5px; color: var(--muted); padding: 6px 8px;
  border-radius: 6px; background: rgba(30, 41, 59, 0.6); border: 1px solid var(--border);
  margin-bottom: 6px;
}

/* Bottom Step Player */
.stepbar {
  position: fixed; left: 8px; right: 8px; bottom: 8px; z-index: 26;
  background: var(--panel); border: 1px solid var(--border); border-radius: 10px;
  backdrop-filter: blur(10px); padding: 7px 11px;
  display: flex; align-items: center; gap: 10px;
  box-shadow: 0 -4px 20px rgba(0, 0, 0, 0.3);
}
.step-controls { display: flex; align-items: center; gap: 5px; flex-shrink: 0; }
.step-slider-wrap { display: flex; align-items: center; gap: 7px; width: 158px; flex-shrink: 0; }
.step-slider-wrap input[type=range] { flex: 1; accent-color: var(--accent); cursor: pointer; }
.step-info { flex: 1; min-width: 0; }
.step-header { display: flex; align-items: center; gap: 7px; margin-bottom: 2px; }
.step-title { font-weight: 600; font-size: 12.5px; color: #f8fafc; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.step-desc { font-size: 11.5px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.side-badge { font-size: 10.5px; font-weight: 700; padding: 1px 6px; border-radius: 4px; white-space: nowrap; }
.side-top { background: rgba(56, 189, 248, 0.2); color: #7dd3fc; border: 1px solid rgba(56, 189, 248, 0.4); }
.side-back { background: rgba(245, 158, 11, 0.2); color: #fcd34d; border: 1px solid rgba(245, 158, 11, 0.4); }

/* Hint HUD */
.hud-hint {
  position: fixed; left: 12px; bottom: 78px; z-index: 5;
  background: rgba(15, 22, 33, 0.72); border: 1px solid var(--border);
  border-radius: 7px; padding: 4px 9px; font-size: 11px; color: var(--muted);
  pointer-events: none;
}
@media (max-width: 960px) {
  .drawer { width: 280px; }
  .hud-hint { display: none; }
}
</style>
</head>
<body>
<div id="viewport">
  <canvas id="gl-canvas"></canvas>
  <canvas id="label-canvas"></canvas>
</div>

<div id="webgl-fallback">
  <h2>当前浏览器环境未启用 WebGL 渲染</h2>
  <p>PerfPilot 3D 交互视图基于离线 Three.js WebGL 渲染。请确认浏览器未禁用硬件加速或 WebGL，或在 Chrome / Edge / Firefox 中直接双击打开本离线 HTML 文件。</p>
  <p>您仍可点击右上角「☰ 工作台」查看完整的器件清单、物理引脚换脚对照、网络清单、DRC 风险与 DAG 焊接步骤。</p>
</div>

<div class="topbar" id="topbar">
  <div class="brand">
    <span class="brand-badge">PerfPilot 3D</span>
    <div class="title-wrap">
      <div class="title-main" id="ui-title">PerfPilot Board</div>
      <div class="title-sub" id="ui-subtitle">-</div>
    </div>
    <span class="pill pill-ok" id="ui-status">-</span>
  </div>

  <div class="toolbar-group">
    <button class="btn active" data-view="persp" title="3D 立体透视">立体透视</button>
    <button class="btn" data-view="top" title="正面 1:1 俯视 (TOP-L 在左上角)">正面俯视</button>
    <button class="btn" data-view="back" title="翻书式水平镜像背面 (TOP-L 在右上角)">翻书背面</button>
    <button class="btn" data-view="side" title="侧面观察器件与走线层高">侧面层高</button>
    <button class="btn" data-view="reset" title="重置视角">重置</button>
    <span class="sep"></span>
    <button class="btn btn-xray" id="btn-xray-toggle" title="一键切换 X 光玻璃态透视 (100% ↔ 22%)">X 光透视</button>
    <span class="xray-inline" title="调节板材透明度 (15% ~ 100%)">
      <input type="range" id="topbar-xray-slider" min="15" max="100" value="100">
      <span id="topbar-xray-val">100%</span>
    </span>
    <span class="sep"></span>
    <button class="btn active" id="btn-theme-phenolic" title="经典电木黄洞洞板">电木黄</button>
    <button class="btn" id="btn-theme-fr4" title="绿油 FR-4 喷锡洞洞板">绿油 FR-4</button>
    <span class="sep"></span>
    <button class="btn btn-drawer-toggle" id="btn-toggle-drawer" title="展开/收起工作台 (快捷键 Tab / Esc)">☰ 工作台</button>
  </div>
</div>

<div class="drawer collapsed" id="drawer" data-default-collapsed="true">
  <div class="drawer-header">
    <span class="drawer-header-title">检视与图层工作台</span>
    <button class="btn-close-drawer" id="btn-close-drawer" title="收起工作台 (Esc)">收起 ✕</button>
  </div>
  <div class="drawer-tabs">
    <div class="drawer-tab active" data-tab="controls">视图/检视</div>
    <div class="drawer-tab" data-tab="nets">网络 (<span id="cnt-nets">0</span>)</div>
    <div class="drawer-tab" data-tab="parts">器件 (<span id="cnt-parts">0</span>)</div>
    <div class="drawer-tab" data-tab="drc">DRC (<span id="cnt-drc">0</span>)</div>
  </div>
  <div class="drawer-body">
    <div id="tab-controls">
      <div class="section">
        <div class="section-title"><span>X 光透视 (板材透明度)</span></div>
        <div class="slider-row">
          <input type="range" id="xray-slider" min="15" max="100" value="100">
          <span class="slider-val" id="xray-val">100%</span>
        </div>
        <div class="section-title" style="margin-top:8px"><span>旋转灵敏度</span></div>
        <div style="display:flex;gap:5px">
          <button class="btn btn-sm" style="flex:1" data-rot-speed="1.4">标准 1.4×</button>
          <button class="btn btn-sm active" style="flex:1" data-rot-speed="2.4">快 2.4×</button>
          <button class="btn btn-sm" style="flex:1" data-rot-speed="3.4">极速 3.4×</button>
        </div>
      </div>

      <div class="section">
        <div class="section-title"><span>图层显隐控制</span></div>
        <div class="layer-grid">
          <label class="layer-chk"><input type="checkbox" data-layer="components" checked><span class="swatch" style="background:#60a5fa"></span>器件本体</label>
          <label class="layer-chk"><input type="checkbox" data-layer="top_insulated" checked><span class="swatch" style="background:#ef4444"></span>正面跨线</label>
          <label class="layer-chk"><input type="checkbox" data-layer="bottom_bare" checked><span class="swatch" style="background:#f1f5f9"></span>背面银包铜线</label>
          <label class="layer-chk"><input type="checkbox" data-layer="bottom_bent_lead" checked><span class="swatch" style="background:#7dd3fc"></span>背面弯脚</label>
          <label class="layer-chk"><input type="checkbox" data-layer="bottom_insulated" checked><span class="swatch" style="background:#ff2a85"></span>杜邦飞线</label>
          <label class="layer-chk"><input type="checkbox" data-layer="solder_joints" checked><span class="swatch" style="background:#e2e8f0"></span>焊点锡堆</label>
          <label class="layer-chk"><input type="checkbox" data-layer="labels" checked><span class="swatch" style="background:#38bdf8"></span>位号标签</label>
          <label class="layer-chk"><input type="checkbox" data-layer="drc_markers" checked><span class="swatch" style="background:#f59e0b"></span>DRC风险锥</label>
        </div>
        <div id="dupont-schematic-note" style="margin-top:6px;padding:5px 7px;border-radius:6px;background:rgba(15,23,42,0.55);border:1px solid var(--border);font-size:11px;line-height:1.45;color:var(--muted)">
          注：3D 杜邦胶壳为醒目示意外观；实物焊接、物料表与 DRC 均按 30AWG OK 细线（0.55 mm，无胶壳）执行。
        </div>
      </div>

      <div class="section">
        <div class="section-title">
          <span>点选检视 / 同网高亮</span>
          <button class="btn btn-sm" id="btn-clear-sel">清除高亮</button>
        </div>
        <div id="inspector-box">
          <div class="card" style="color:var(--muted);line-height:1.55">
            点击 3D 画布中的器件或导线，或在「网络/器件」标签中选择条目，可高亮同网全部导线与焊盘，并查看物理↔逻辑引脚对照与换脚提示。
          </div>
        </div>
      </div>
    </div>

    <div id="tab-nets" style="display:none">
      <input type="text" class="search-input" id="search-nets" placeholder="筛选网络名...">
      <div id="net-list"></div>
    </div>

    <div id="tab-parts" style="display:none">
      <input type="text" class="search-input" id="search-parts" placeholder="筛选位号 / 型号 / 阻值...">
      <div id="part-list"></div>
    </div>

    <div id="tab-drc" style="display:none">
      <div id="drc-list"></div>
    </div>
  </div>
</div>

<div class="hud-hint">左键拖拽: 360° 自由旋转 | 右键 / Shift+左键: 平移 | 滚轮: 缩放 | 双击器件: 聚焦 | Tab/Esc: 收起工作台</div>

<div class="stepbar" id="stepbar">
  <div class="step-controls">
    <button class="btn active" id="btn-mode-all">全显</button>
    <button class="btn" id="btn-mode-step">逐步预览</button>
    <span class="sep"></span>
    <button class="btn btn-sm" id="btn-step-prev" title="上一步">◀ 上一步</button>
    <button class="btn btn-sm" id="btn-step-next" title="下一步">下一步 ▶</button>
  </div>
  <div class="step-slider-wrap">
    <input type="range" id="step-slider" min="0" max="0" value="0">
    <span class="slider-val" id="step-counter">全部</span>
  </div>
  <div class="step-info">
    <div class="step-header">
      <span class="side-badge side-top" id="step-side-badge">全览</span>
      <span class="step-title" id="step-title">显示全部器件与四类物理走线</span>
      <button class="btn btn-sm" id="btn-snap-step-side" style="display:none">切至本步视图</button>
    </div>
    <div class="step-desc" id="step-desc">点击「逐步预览」按 DAG 焊接顺序逐层检查安装与走线步骤。</div>
  </div>
</div>

<script id="perfpilot-scene-data" type="application/json">__SCENE_JSON__</script>
<script>__THREE_BUNDLE_JS__</script>
<script>
(function () {
  "use strict";

  var SCENE = JSON.parse(document.getElementById("perfpilot-scene-data").textContent);
  var META = SCENE.meta || {};
  var BOARD = SCENE.board;
  var W = BOARD.width_mm;
  var H = BOARD.height_mm;
  var T = META.board_thickness_mm || 1.6;
  var HALF_T = T * 0.5;
  var PITCH = BOARD.pitch_mm || 2.54;

  // Strict Right-Handed Coordinate Mapping:
  // wx = x_mm - W / 2, wz = y_mm - H / 2, wy = z_mm (+wy up = component side)
  function toWX(x_mm) { return x_mm - W * 0.5; }
  function toWZ(y_mm) { return y_mm - H * 0.5; }

  // DRC Risk Filter: ONLY blocking errors & confirm_required risks generate 3D cones (exclude info & advisory!)
  function is3dRiskDrcMarker(m) {
    return Boolean(m && (m.severity === "error" || m.action_level === "blocking_error" || m.action_level === "confirm_required"));
  }

  // Deterministic Net Color Palette
  var NET_CLASS_MAP = {};
  (SCENE.nets || []).forEach(function (n) { NET_CLASS_MAP[n.net_id] = n.net_class; });

  var TOP_SIGNAL_PALETTE = [
    0x1e88e5, 0x00acc1, 0xfdd835, 0xd81b60, 0x7cb342,
    0xff7043, 0x8e24aa, 0x26a69a, 0x29b6f6, 0xec407a
  ];
  var OK_VIVID_PALETTE = [
    0x00e5ff, 0xff2a85, 0xff9100, 0x00e676, 0xffea00,
    0xb388ff, 0x18ffff, 0xff5252, 0x76ff03, 0xff6e40
  ];

  function hashString(str) {
    var h = 2166136261;
    for (var i = 0; i < str.length; i++) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return h >>> 0;
  }

  function getNetHexColor(netId, vividOk) {
    if (!netId) return 0x94a3b8;
    var up = netId.toUpperCase();
    var cls = NET_CLASS_MAP[netId] || "";
    if (cls === "ground" || up.indexOf("GND") >= 0) {
      if (up.indexOf("AGND") >= 0) return vividOk ? 0x10b981 : 0x166534;
      if (up.indexOf("DGND") >= 0) return vividOk ? 0x38bdf8 : 0x1e293b;
      return vividOk ? 0x334155 : 0x1b222c;
    }
    if (cls === "power" || up.indexOf("VCC") >= 0 || up.indexOf("VDD") >= 0 ||
        up.indexOf("5V") >= 0 || up.indexOf("3V3") >= 0 || up.indexOf("VIN") >= 0 || up.indexOf("VEE") >= 0) {
      if (up.indexOf("VEE") >= 0 || up.indexOf("NEG") >= 0 || up.indexOf("N5V") >= 0) return vividOk ? 0xd946ef : 0x9333ea;
      if (up.indexOf("3V3") >= 0 || up.indexOf("DVCC") >= 0) return vividOk ? 0xff9100 : 0xea580c;
      return vividOk ? 0xff3b30 : 0xdc2626;
    }
    var pal = vividOk ? OK_VIVID_PALETTE : TOP_SIGNAL_PALETTE;
    return pal[hashString(netId) % pal.length];
  }

  function hexToCss(hex) {
    return "#" + ("000000" + (hex >>> 0).toString(16)).slice(-6);
  }

  // IEC 60062 Resistor Color Bands
  var IEC_HEX = [
    0x141416, 0x6b3a1a, 0xd11d1d, 0xf07214, 0xf0d21a,
    0x249038, 0x245cd1, 0x852eb8, 0x7b808a, 0xf0f0f0
  ];
  var HEX_GOLD = 0xd1a838;
  var HEX_SILVER = 0xc2cad4;

  function parseResistorBands(valStr) {
    if (!valStr) return [IEC_HEX[1], IEC_HEX[0], IEC_HEX[2], HEX_GOLD];
    var s = String(valStr).trim().toUpperCase().replace(/Ω|OHM|OHMS|\s+/g, "");
    var ohms = NaN;
    var m = s.match(/^(\d+(?:\.\d+)?)([RKMG]?)$/);
    if (m) {
      var num = parseFloat(m[1]);
      var mult = m[2] === "K" ? 1e3 : (m[2] === "M" ? 1e6 : (m[2] === "G" ? 1e9 : 1));
      ohms = num * mult;
    } else {
      var m2 = s.match(/^(\d+)([RKM])(\d+)$/);
      if (m2) {
        var frac = parseFloat(m2[1] + "." + m2[3]);
        var mult2 = m2[2] === "K" ? 1e3 : (m2[2] === "M" ? 1e6 : 1);
        ohms = frac * mult2;
      }
    }
    if (!isFinite(ohms) || ohms < 0) return [IEC_HEX[1], IEC_HEX[0], IEC_HEX[2], HEX_GOLD];
    if (ohms < 0.05) return [IEC_HEX[0]];
    var exp = 0, v = ohms;
    while (v >= 100) { v /= 10; exp++; }
    while (v < 10 && exp > -2) { v *= 10; exp--; }
    var sig = Math.round(v);
    if (sig >= 100) { sig = Math.round(sig / 10); exp++; }
    var d1 = Math.floor(sig / 10) % 10;
    var d2 = sig % 10;
    var multCol = exp === -1 ? HEX_GOLD : (exp === -2 ? HEX_SILVER : IEC_HEX[Math.max(0, Math.min(9, exp))]);
    return [IEC_HEX[d1], IEC_HEX[d2], multCol, HEX_GOLD];
  }

  function parseLedHex(valStr) {
    var s = String(valStr || "").toUpperCase();
    if (s.indexOf("GRN") >= 0 || s.indexOf("GREEN") >= 0 || s.indexOf("USR") >= 0 || s.indexOf("STATUS") >= 0) return 0x22d656;
    if (s.indexOf("BLU") >= 0 || s.indexOf("BLUE") >= 0) return 0x2e7afa;
    if (s.indexOf("YEL") >= 0 || s.indexOf("YELLOW") >= 0 || s.indexOf("AMB") >= 0) return 0xf5c71e;
    if (s.indexOf("WHT") >= 0 || s.indexOf("WHITE") >= 0) return 0xeaf2fa;
    return 0xf02838;
  }

  function colLabel(idx, style) {
    if (style === "A-Z") return idx < 26 ? String.fromCharCode(65 + idx) : ("A" + (idx - 25));
    return String(idx + 1);
  }
  function rowLabel(idx, style) {
    if (style === "A-Z") return idx < 26 ? String.fromCharCode(65 + idx) : ("A" + (idx - 25));
    return String(idx + 1);
  }
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  // Application State
  var allDrcMarkers = SCENE.drc_markers || [];
  var riskDrcMarkers = allDrcMarkers.filter(is3dRiskDrcMarker);
  var infoDrcMarkers = allDrcMarkers.filter(function (m) { return !is3dRiskDrcMarker(m); });

  var state = {
    theme: "phenolic",
    xrayAlpha: 1.0,
    layers: {
      components: true,
      top_insulated: true,
      bottom_bare: true,
      bottom_bent_lead: true,
      bottom_insulated: true,
      solder_joints: true,
      labels: true,
      drc_markers: true
    },
    selectedRefdes: null,
    selectedWireId: null,
    highlightedNet: null,
    stepMode: false,
    currentStep: 0
  };

  function syncDrawerPosition() {
    var topbar = document.getElementById("topbar");
    var stepbar = document.getElementById("stepbar");
    var drawer = document.getElementById("drawer");
    if (!topbar || !drawer) return;
    drawer.style.top = (topbar.offsetTop + topbar.offsetHeight + 8) + "px";
    if (stepbar) {
      drawer.style.bottom = (stepbar.offsetHeight + 16) + "px";
    }
  }

  function setDrawerOpen(open) {
    var drawer = document.getElementById("drawer");
    var btn = document.getElementById("btn-toggle-drawer");
    drawer.classList.toggle("collapsed", !open);
    btn.classList.toggle("active", open);
    btn.textContent = open ? "✕ 收起工作台" : "☰ 工作台";
    syncDrawerPosition();
  }

  function switchDrawerTab(tabName) {
    document.querySelectorAll(".drawer-tab").forEach(function (t) {
      t.classList.toggle("active", t.getAttribute("data-tab") === tabName);
    });
    ["controls", "nets", "parts", "drc"].forEach(function (k) {
      document.getElementById("tab-" + k).style.display = k === tabName ? "block" : "none";
    });
  }

  function initStaticUI() {
    document.getElementById("ui-title").textContent = META.name || META.project_id || "PerfPilot 3D";
    var scoreStr = META.overall_score != null ? ("评分 " + META.overall_score) : "无评分";
    document.getElementById("ui-subtitle").textContent =
      (META.project_id || "") + " | " + (META.candidate_id || "") + " | " +
      BOARD.cols + "×" + BOARD.rows + " (" + W + "×" + H + "mm) | " + scoreStr;

    var pill = document.getElementById("ui-status");
    var st = META.solderability_status || "pass_clean";
    var riskCnt = riskDrcMarkers.length;
    var infoCnt = infoDrcMarkers.length;
    if (st === "blocked_invalid") {
      pill.className = "pill pill-err";
      pill.textContent = "DRC 阻断 (" + riskCnt + " 风险)";
    } else if (riskCnt > 0 || st === "pass_with_risk_confirmation") {
      pill.className = "pill pill-warn";
      pill.textContent = "风险 " + riskCnt + " / 提示 " + infoCnt;
    } else {
      pill.className = "pill pill-ok";
      pill.textContent = infoCnt > 0 ? ("0 风险 · " + infoCnt + " 提示") : "DRC 洁净通过";
    }

    document.getElementById("cnt-nets").textContent = String((SCENE.nets || []).length);
    document.getElementById("cnt-parts").textContent = String((SCENE.components || []).length);
    document.getElementById("cnt-drc").textContent = riskCnt + "/" + allDrcMarkers.length;

    var steps = SCENE.steps || [];
    var stepSlider = document.getElementById("step-slider");
    stepSlider.max = String(Math.max(0, steps.length - 1));
    stepSlider.value = "0";
    renderNetList("");
    renderPartList("");
    renderDrcList();
    updateStepUI();
    syncDrawerPosition();
  }

  function renderNetList(filter) {
    var box = document.getElementById("net-list");
    var q = (filter || "").trim().toLowerCase();
    var htmlStr = "";
    (SCENE.nets || []).forEach(function (n) {
      if (q && n.net_id.toLowerCase().indexOf(q) < 0 && n.name.toLowerCase().indexOf(q) < 0) return;
      var sel = state.highlightedNet === n.net_id ? " selected" : "";
      var col = hexToCss(getNetHexColor(n.net_id, true));
      htmlStr += '<div class="list-item' + sel + '" data-net="' + esc(n.net_id) + '">' +
        '<div class="list-main"><span class="swatch" style="background:' + col + '"></span>' +
        '<span class="list-name">' + esc(n.name) + '</span></div>' +
        '<span class="list-sub">' + esc(n.net_class) + '</span></div>';
    });
    box.innerHTML = htmlStr || '<div class="card" style="color:var(--muted)">无匹配网络</div>';
  }

  function renderPartList(filter) {
    var box = document.getElementById("part-list");
    var q = (filter || "").trim().toLowerCase();
    var htmlStr = "";
    (SCENE.components || []).forEach(function (c) {
      var hay = (c.refdes + " " + c.value + " " + c.footprint_id + " " + c.part_family).toLowerCase();
      if (q && hay.indexOf(q) < 0) return;
      var sel = state.selectedRefdes === c.refdes ? " selected" : "";
      var hasSwap = (c.pins || []).some(function (p) { return p.swapped; });
      htmlStr += '<div class="list-item' + sel + '" data-refdes="' + esc(c.refdes) + '">' +
        '<div class="list-main"><span class="list-name">' + esc(c.refdes) + '</span>' +
        '<span class="list-sub">' + esc(c.value) + '</span>' +
        (hasSwap ? '<span class="swap-badge">换脚</span>' : '') + '</div>' +
        '<span class="list-sub">' + esc(c.footprint_id) + '</span></div>';
    });
    box.innerHTML = htmlStr || '<div class="card" style="color:var(--muted)">无匹配器件</div>';
  }

  function renderDrcList() {
    var box = document.getElementById("drc-list");
    if (!allDrcMarkers.length) {
      box.innerHTML = '<div class="card" style="color:#4ade80">零 DRC 风险与提示，布局布线整洁。</div>';
      return;
    }
    var htmlStr = '<div class="card" style="font-size:11.5px;color:var(--muted);line-height:1.5">' +
      '3D 场景仅对 <strong style="color:#fbbf24">' + riskDrcMarkers.length + ' 项阻断/待确认风险</strong> 显示立体锥标记；' +
      '其余 <strong>' + infoDrcMarkers.length + ' 项参考提示</strong> 折叠收起以免干扰视线。</div>';

    if (riskDrcMarkers.length) {
      htmlStr += '<div class="section-title"><span>风险告警 (' + riskDrcMarkers.length + ')</span></div>';
      riskDrcMarkers.forEach(function (m) {
        var idx = allDrcMarkers.indexOf(m);
        var cls = m.severity === "error" ? "drc-item err" : "drc-item";
        htmlStr += '<div class="' + cls + '" data-drc-idx="' + idx + '">' +
          '<div class="code">' + esc(m.code) + ' <span style="font-weight:400;color:var(--muted)">[' + esc(m.severity) + '/' + esc(m.action_level) + ']</span></div>' +
          '<div class="msg">' + esc(m.message) + '</div></div>';
      });
    } else {
      htmlStr += '<div class="card" style="color:#4ade80">无阻断错误或待确认风险告警。</div>';
    }

    if (infoDrcMarkers.length) {
      htmlStr += '<details class="drc-info-group"><summary>参考提示 (' + infoDrcMarkers.length + ' 项，默认不在 3D 中插锥)</summary>';
      infoDrcMarkers.forEach(function (m) {
        var idx = allDrcMarkers.indexOf(m);
        htmlStr += '<div class="drc-item info" data-drc-idx="' + idx + '">' +
          '<div class="code">' + esc(m.code) + ' <span style="font-weight:400;color:var(--muted)">[' + esc(m.action_level) + ']</span></div>' +
          '<div class="msg">' + esc(m.message) + '</div></div>';
      });
      htmlStr += '</details>';
    }
    box.innerHTML = htmlStr;
  }

  function updateInspector() {
    var box = document.getElementById("inspector-box");
    if (state.selectedRefdes) {
      var c = (SCENE.components || []).find(function (x) { return x.refdes === state.selectedRefdes; });
      if (!c) return;
      var swappedPins = (c.pins || []).filter(function (p) { return p.swapped; });
      var relDrc = allDrcMarkers.filter(function (m) {
        return (m.involved_refdes || []).indexOf(c.refdes) >= 0;
      });
      var h = '<div class="card">' +
        '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">' +
        '<strong style="font-size:14px;color:#7dd3fc">' + esc(c.refdes) + ' · ' + esc(c.value) + '</strong>' +
        (swappedPins.length ? '<span class="swap-badge">已换脚 ' + swappedPins.length + ' 脚</span>' : '') +
        '</div>' +
        '<div class="kv"><span class="k">类型/封装</span><span class="v">' + esc(c.part_family) + ' / ' + esc(c.footprint_id) + '</span></div>' +
        '<div class="kv"><span class="k">安装变体</span><span class="v">' + esc(c.variant_id) + ' (' + esc(c.mounting_style) + ')</span></div>' +
        '<div class="kv"><span class="k">旋转/高度</span><span class="v">' + c.rotation + '° / ' + c.height_mm + 'mm</span></div>' +
        (c.socket_bom_spec ? '<div class="kv"><span class="k">排母规格</span><span class="v">' + esc(c.socket_bom_spec) + '</span></div>' : '') +
        '<div class="kv"><span class="k">焊接步序</span><span class="v">Step ' + c.step_index + '</span></div>' +
        '</div>';

      h += '<div class="card"><div class="section-title" style="margin-bottom:4px"><span>物理引脚 ↔ 逻辑引脚对照</span></div>' +
        '<table class="pin-table"><thead><tr><th>物理脚</th><th>逻辑脚</th><th>网络</th><th>坐标</th></tr></thead><tbody>';
      (c.pins || []).forEach(function (p) {
        var rowCls = p.swapped ? ' class="swapped-row"' : '';
        var netCell = p.net_id
          ? '<a href="#" class="pin-net-link" data-net="' + esc(p.net_id) + '" style="color:#7dd3fc;text-decoration:none">' + esc(p.net_id) + '</a>'
          : '<span style="color:var(--muted)">NC</span>';
        h += '<tr' + rowCls + '><td>P' + esc(p.physical_pin) + '</td><td>' + esc(p.logical_pin) +
          (p.swapped ? '<span class="swap-badge">换</span>' : '') + '</td><td>' + netCell +
          '</td><td>(' + p.grid[0] + ',' + p.grid[1] + ')</td></tr>';
      });
      h += '</tbody></table></div>';

      if (relDrc.length) {
        h += '<div class="section-title"><span>相关 DRC 条目 (' + relDrc.length + ')</span></div>';
        relDrc.forEach(function (m) {
          var cls = m.severity === "error" ? "drc-item err" : (is3dRiskDrcMarker(m) ? "drc-item" : "drc-item info");
          h += '<div class="' + cls + '"><div class="code">' + esc(m.code) + '</div><div class="msg">' + esc(m.message) + '</div></div>';
        });
      }
      box.innerHTML = h;
      return;
    }

    if (state.selectedWireId) {
      var w = (SCENE.wires || []).find(function (x) { return x.id === state.selectedWireId; });
      if (w) {
        var kindCn = {
          bottom_bare: "背面银包铜细导线 / 拖锡",
          bottom_bent_lead: "背面弯脚直连",
          top_insulated: "正面绝缘跨线（平面空道）",
          bottom_insulated: "必需杜邦飞线（背面绝缘跨接）"
        }[w.kind] || w.kind;
        if (w.kind === "top_insulated") {
          kindCn = classifyTopJumperStyle(w.points_mm || [], PITCH) === "top_dupont"
            ? "正面杜邦飞线（多弯跨接，建议直接飞杜邦线）"
            : "正面绝缘跨线（直线 / 大直角）";
        }
        box.innerHTML = '<div class="card">' +
          '<strong style="font-size:13.5px;color:#7dd3fc">' + esc(w.id) + '</strong>' +
          '<div class="kv"><span class="k">所属网络</span><span class="v">' + esc(w.net_id) + '</span></div>' +
          '<div class="kv"><span class="k">走线类别</span><span class="v">' + esc(kindCn) + '</span></div>' +
          '<div class="kv"><span class="k">线材规格</span><span class="v">' + esc(w.spec) + '</span></div>' +
          '<div class="kv"><span class="k">直径/叠层</span><span class="v">' + w.diameter_mm + 'mm / L' + w.stack_order + '</span></div>' +
          '<div class="kv"><span class="k">焊接步序</span><span class="v">Step ' + w.step_index + '</span></div>' +
          (w.kind === "bottom_insulated"
            ? '<div class="kv"><span class="k">外观说明</span><span class="v">3D 杜邦胶壳仅为示意外观，实物与 DRC 按 30AWG OK 线（0.55mm 无胶壳）执行</span></div>'
            : '') +
          '</div>';
        return;
      }
    }

    if (state.highlightedNet) {
      var nid = state.highlightedNet;
      var wiresOfNet = (SCENE.wires || []).filter(function (w) { return w.net_id === nid; });
      var pinsOfNet = [];
      (SCENE.components || []).forEach(function (c) {
        (c.pins || []).forEach(function (p) {
          if (p.net_id === nid) pinsOfNet.push(c.refdes + ".P" + p.physical_pin + (p.swapped ? "(←" + p.logical_pin + ")" : ""));
        });
      });
      var col = hexToCss(getNetHexColor(nid, true));
      box.innerHTML = '<div class="card">' +
        '<div style="display:flex;align-items:center;gap:7px;margin-bottom:6px"><span class="swatch" style="background:' + col + ';width:11px;height:11px"></span>' +
        '<strong style="font-size:14px;color:#7dd3fc">网络 ' + esc(nid) + '</strong></div>' +
        '<div class="kv"><span class="k">网络类别</span><span class="v">' + esc(NET_CLASS_MAP[nid] || "-") + '</span></div>' +
        '<div class="kv"><span class="k">走线段数</span><span class="v">' + wiresOfNet.length + ' 段</span></div>' +
        '<div style="margin-top:6px;font-size:11.5px;color:var(--muted);line-height:1.5">连接引脚: ' + esc(pinsOfNet.join(", ") || "-") + '</div>' +
        '</div>';
      return;
    }

    box.innerHTML = '<div class="card" style="color:var(--muted);line-height:1.55">' +
      '点击 3D 画布中的器件或导线，或在「网络/器件」标签中选择条目，可高亮同网全部导线与焊盘，并查看物理↔逻辑引脚对照与换脚提示。</div>';
  }

  function updateStepUI() {
    var steps = SCENE.steps || [];
    var btnAll = document.getElementById("btn-mode-all");
    var btnStep = document.getElementById("btn-mode-step");
    var slider = document.getElementById("step-slider");
    var counter = document.getElementById("step-counter");
    var badge = document.getElementById("step-side-badge");
    var titleEl = document.getElementById("step-title");
    var descEl = document.getElementById("step-desc");
    var snapBtn = document.getElementById("btn-snap-step-side");

    btnAll.classList.toggle("active", !state.stepMode);
    btnStep.classList.toggle("active", state.stepMode);

    if (!state.stepMode || !steps.length) {
      counter.textContent = "全部";
      badge.className = "side-badge side-top";
      badge.textContent = "全览";
      titleEl.textContent = "显示全部 " + (SCENE.components || []).length + " 个器件与 " + (SCENE.wires || []).length + " 段走线";
      descEl.textContent = "点击「逐步预览」按 DAG 焊接顺序逐层检查安装与布线步骤。";
      snapBtn.style.display = "none";
      return;
    }

    var idx = Math.max(0, Math.min(steps.length - 1, state.currentStep));
    state.currentStep = idx;
    slider.value = String(idx);
    var st = steps[idx];
    counter.textContent = (idx + 1) + " / " + steps.length;
    if (st.view_side === "bottom_mirror") {
      badge.className = "side-badge side-back";
      badge.textContent = "背面镜像";
    } else {
      badge.className = "side-badge side-top";
      badge.textContent = "正面 TOP";
    }
    titleEl.textContent = "Step " + st.step_index + " [" + st.phase + "] " + st.title;
    descEl.textContent = st.instruction;
    descEl.title = st.instruction;
    snapBtn.style.display = "inline-block";
  }

  function bindStaticEvents() {
    document.querySelectorAll(".drawer-tab").forEach(function (tab) {
      tab.addEventListener("click", function () { switchDrawerTab(tab.getAttribute("data-tab")); });
    });
    document.getElementById("btn-toggle-drawer").addEventListener("click", function () {
      var isCollapsed = document.getElementById("drawer").classList.contains("collapsed");
      setDrawerOpen(isCollapsed);
    });
    document.getElementById("btn-close-drawer").addEventListener("click", function () {
      setDrawerOpen(false);
    });
    window.addEventListener("keydown", function (e) {
      if (e.target && (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA")) {
        if (e.key === "Escape") { e.target.blur(); setDrawerOpen(false); }
        return;
      }
      if (e.key === "Escape") {
        setDrawerOpen(false);
      } else if (e.key === "Tab") {
        e.preventDefault();
        var isCollapsed = document.getElementById("drawer").classList.contains("collapsed");
        setDrawerOpen(isCollapsed);
      }
    });
    document.getElementById("search-nets").addEventListener("input", function (e) { renderNetList(e.target.value); });
    document.getElementById("search-parts").addEventListener("input", function (e) { renderPartList(e.target.value); });
  }

  initStaticUI();
  bindStaticEvents();

  // =========================================================================
  // Three.js + ArcballControls + RoomEnvironment PBR Engine
  // =========================================================================
  var BUNDLE = window.THREE_BUNDLE;
  var glCanvas = document.getElementById("gl-canvas");
  var labelCanvas = document.getElementById("label-canvas");
  var labelCtx = labelCanvas.getContext("2d");

  var renderer = null;
  if (BUNDLE && BUNDLE.THREE) {
    try {
      renderer = new BUNDLE.THREE.WebGLRenderer({
        canvas: glCanvas,
        antialias: true,
        alpha: false,
        powerPreference: "high-performance"
      });
    } catch (_err) {
      renderer = null;
    }
  }
  if (!renderer) {
    document.getElementById("webgl-fallback").style.display = "block";
    return;
  }

  var THREE = BUNDLE.THREE;
  var ArcballControls = BUNDLE.ArcballControls;
  var RoomEnvironment = BUNDLE.RoomEnvironment;

  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setSize(window.innerWidth, window.innerHeight, false);
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.12;

  var scene = new THREE.Scene();
  scene.background = new THREE.Color(0x0d1520);

  // Studio IBL Environment + 3-Point Top Lighting + Dedicated Bottom Fill Lighting
  var pmrem = new THREE.PMREMGenerator(renderer);
  var envRT = pmrem.fromScene(new RoomEnvironment(), 0.04);
  scene.environment = envRT.texture;
  scene.environmentIntensity = 0.85;
  pmrem.dispose();

  var hemiLight = new THREE.HemisphereLight(0xf4f8ff, 0x3b485c, 0.72);
  scene.add(hemiLight);

  var topKeyLight = new THREE.DirectionalLight(0xfffaf0, 1.35);
  topKeyLight.position.set(65, 130, 55);
  scene.add(topKeyLight);

  var topRimLight = new THREE.DirectionalLight(0xcbe5ff, 0.55);
  topRimLight.position.set(-80, 65, -75);
  scene.add(topRimLight);

  // Dedicated bottom fill lights so copper pads, solder fillets & bottom wires look vivid & crisp
  var bottomFillLight = new THREE.DirectionalLight(0xf8fbff, 1.48);
  bottomFillLight.position.set(-35, -135, 38);
  scene.add(bottomFillLight);

  var bottomRimLight = new THREE.DirectionalLight(0xdbeafe, 0.68);
  bottomRimLight.position.set(60, -105, -50);
  scene.add(bottomRimLight);

  // Camera + ArcballControls (initialize non-degenerate persp pose BEFORE constructing ArcballControls)
  var camera = new THREE.PerspectiveCamera(40, window.innerWidth / Math.max(1, window.innerHeight), 0.5, Math.max(W, H) * 20);

  function computeFitDistance(viewW, viewH, marginFactor) {
    var mf = marginFactor || 1.24;
    var vw = Math.max(320, window.innerWidth);
    var vh = Math.max(240, window.innerHeight);
    var topbar = document.getElementById("topbar");
    var stepbar = document.getElementById("stepbar");
    var topH = (topbar ? topbar.offsetHeight : 52) + 16;
    var botH = (stepbar ? stepbar.offsetHeight : 66) + 16;
    var usableFracY = Math.max(0.45, (vh - topH - botH) / vh);
    var aspect = vw / vh;
    var tanV = Math.tan(THREE.MathUtils.degToRad(camera.fov * 0.5));
    var tanH = tanV * aspect;
    var distV = (viewH * 0.5 * mf) / (tanV * usableFracY);
    var distH = (viewW * 0.5 * mf) / (tanH * 0.94);
    return Math.max(distV, distH, 32);
  }

  function getPresetCameraPose(name) {
    var d = computeFitDistance(W, H, 1.24);
    if (name === "top") {
      // Exact Front Top: eye=(0,+D,0), up=(0,0,-1) -> +wx right, +wz down, TOP-L top-left
      return { pos: new THREE.Vector3(0, d, 0), target: new THREE.Vector3(0, 0, 0), up: new THREE.Vector3(0, 0, -1) };
    }
    if (name === "back") {
      // Exact Book-Page Mirror Back: eye=(0,-D,0), up=(0,0,-1) -> -wx right, +wz down, TOP-L top-right
      return { pos: new THREE.Vector3(0, -d, 0), target: new THREE.Vector3(0, 0, 0), up: new THREE.Vector3(0, 0, -1) };
    }
    if (name === "side") {
      var ds = computeFitDistance(W, Math.max(24, H * 0.45), 1.32);
      return { pos: new THREE.Vector3(0, ds * 0.14, ds * 0.96), target: new THREE.Vector3(0, 3.0, 0), up: new THREE.Vector3(0, 1, 0) };
    }
    // 3D Perspective (default & reset)
    var dp = computeFitDistance(W * 1.05, H * 0.95, 1.25);
    return { pos: new THREE.Vector3(dp * 0.44, dp * 0.72, dp * 0.62), target: new THREE.Vector3(0, 0, 0), up: new THREE.Vector3(0, 1, 0) };
  }

  var initPose = getPresetCameraPose("persp");
  camera.position.copy(initPose.pos);
  camera.up.copy(initPose.up).normalize();
  camera.lookAt(initPose.target);
  camera.updateMatrix();
  camera.updateMatrixWorld(true);

  var controls = new ArcballControls(camera, renderer.domElement, scene);
  controls.target.copy(initPose.target);
  controls.setGizmosVisible(false);
  controls.setMouseAction("PAN", 0, "SHIFT");
  controls.cursorZoom = true;
  controls.enableAnimations = true;
  controls.rotateSpeed = 2.4;
  controls.dampingFactor = 18;
  controls.wMax = 20;
  controls.minDistance = 12;
  controls.maxDistance = Math.max(W, H) * 6;
  controls.update();
  if (typeof controls.updateMatrixState === "function") {
    controls.updateMatrixState();
  }

  // Smooth Spherical Orbit Camera Transition (orbits around target, natural book-flip arc on ~180 deg)
  var camAnim = null;

  function applyCameraExact(pos, target, up) {
    camera.position.copy(pos);
    camera.up.copy(up).normalize();
    camera.lookAt(target);
    camera.updateMatrix();
    camera.updateMatrixWorld(true);
    controls.target.copy(target);
    if (typeof controls.setCamera === "function") {
      controls.setCamera(camera);
    }
    controls.target.copy(target);
    controls.update();
    if (typeof controls.updateMatrixState === "function") {
      controls.updateMatrixState();
    }
    controls.setGizmosVisible(false);
  }

  function animateCameraTo(targetPos, targetLookAt, targetUp, durationMs) {
    if (typeof controls.cancelAnimations === "function") controls.cancelAnimations();
    var t0 = controls.target.clone();
    var t1 = targetLookAt.clone();
    var v0 = new THREE.Vector3().subVectors(camera.position, t0);
    var v1 = new THREE.Vector3().subVectors(targetPos, t1);
    var r0 = Math.max(1.0, v0.length());
    var r1 = Math.max(1.0, v1.length());
    var d0 = v0.lengthSq() > 1e-6 ? v0.clone().normalize() : new THREE.Vector3(0, 1, 0);
    var d1 = v1.lengthSq() > 1e-6 ? v1.clone().normalize() : new THREE.Vector3(0, 1, 0);
    var dot = THREE.MathUtils.clamp(d0.dot(d1), -1, 1);
    var angle = Math.acos(dot);
    var axis;
    if (dot < -0.995) {
      // Nearly 180 deg opposite (e.g. front top <-> book-page back): orbit around horizontal spine axis via side
      axis = Math.abs(d0.z) < 0.9 ? new THREE.Vector3(0, 0, 1) : new THREE.Vector3(1, 0, 0);
    } else if (dot > 0.99999) {
      axis = new THREE.Vector3(0, 1, 0);
      angle = 0;
    } else {
      axis = new THREE.Vector3().crossVectors(d0, d1).normalize();
    }
    camAnim = {
      start: performance.now(),
      dur: durationMs || 420,
      t0: t0,
      t1: t1,
      r0: r0,
      r1: r1,
      d0: d0,
      axis: axis,
      angle: angle,
      up0: camera.up.clone().normalize(),
      up1: targetUp.clone().normalize(),
      p1: targetPos.clone()
    };
  }

  function setPresetView(name, instant) {
    var key = name === "reset" ? "persp" : name;
    var pose = getPresetCameraPose(key);
    if (instant) {
      camAnim = null;
      applyCameraExact(pose.pos, pose.target, pose.up);
    } else {
      animateCameraTo(pose.pos, pose.target, pose.up, 420);
    }
    document.querySelectorAll("[data-view]").forEach(function (b) {
      b.classList.toggle("active", b.getAttribute("data-view") === key);
    });
  }

  // Cancel preset animation as soon as user interacts with ArcballControls
  controls.addEventListener("start", function () { camAnim = null; });

  // =========================================================================
  // High-Res Dual-Side Perfboard Canvas2D Textures & Glassy X-Ray PBR Materials
  // =========================================================================
  var maxAniso = Math.min(16, renderer.capabilities.getMaxAnisotropy ? renderer.capabilities.getMaxAnisotropy() : 4);

  function nextPow2(v) {
    var p = 256;
    while (p < v && p < 2048) p <<= 1;
    return p;
  }

  function createBoardFaceTexture(side, theme) {
    var cw = nextPow2(Math.min(2048, Math.max(512, W * 18)));
    var ch = nextPow2(Math.min(2048, Math.max(512, H * 18)));
    var cv = document.createElement("canvas");
    cv.width = cw;
    cv.height = ch;
    var ctx = cv.getContext("2d");
    var sx = cw / W;
    var sy = ch / H;

    var isFR4 = theme === "fr4";
    var isBack = side === "back";

    if (isFR4) {
      ctx.fillStyle = isBack ? "#134d2e" : "#1a663e";
    } else {
      ctx.fillStyle = isBack ? "#a67536" : "#cfa366";
    }
    ctx.fillRect(0, 0, cw, ch);

    // Subtle substrate weave / grain
    ctx.save();
    ctx.strokeStyle = isFR4 ? "rgba(255,255,255,0.035)" : "rgba(65,36,10,0.06)";
    ctx.lineWidth = 1;
    for (var gx = 0; gx < cw; gx += 12) { ctx.beginPath(); ctx.moveTo(gx, 0); ctx.lineTo(gx, ch); ctx.stroke(); }
    for (var gy = 0; gy < ch; gy += 12) { ctx.beginPath(); ctx.moveTo(0, gy); ctx.lineTo(cw, gy); ctx.stroke(); }
    ctx.restore();

    // Border silkscreen
    ctx.save();
    ctx.strokeStyle = isFR4 ? "rgba(241,245,249,0.58)" : "rgba(74,46,18,0.48)";
    ctx.lineWidth = Math.max(1.5, Math.min(sx, sy) * 0.18);
    ctx.strokeRect(0.6 * sx, 0.6 * sy, (W - 1.2) * sx, (H - 1.2) * sy);
    ctx.restore();

    // On back face, board geometry maps u = 1 - x_mm / W -> canvas x = (W - x_mm) * sx aligns identically in 3D
    function pxX(x_mm) { return (isBack ? (W - x_mm) : x_mm) * sx; }
    function pxY(y_mm) { return y_mm * sy; }
    function drawTextMM(text, x_mm, y_mm, sizeMm, align, baseline, bold, fillStyle) {
      var basePx = 24;
      ctx.save();
      ctx.translate(pxX(x_mm), pxY(y_mm));
      ctx.scale((sx * sizeMm) / basePx, (sy * sizeMm) / basePx);
      ctx.font = (bold ? "bold " : "") + basePx + "px monospace";
      ctx.fillStyle = fillStyle;
      ctx.textAlign = align || "center";
      ctx.textBaseline = baseline || "middle";
      ctx.fillText(text, 0, 0);
      ctx.restore();
    }

    var mLeft = BOARD.edge_margin_mm.left;
    var mTop = BOARD.edge_margin_mm.top;
    var padR = BOARD.pad_outer_diameter_mm * 0.5;
    var holeR = BOARD.hole_diameter_mm * 0.5;

    // TOP-L Fiducial
    ctx.save();
    var fidX = pxX(1.5), fidY = pxY(1.5), dir = isBack ? -1 : 1;
    ctx.strokeStyle = isFR4 ? "#fbbf24" : "#b91c1c";
    ctx.lineWidth = Math.max(2, Math.min(sx, sy) * 0.25);
    ctx.beginPath();
    ctx.moveTo(fidX + dir * 2.6 * sx, fidY);
    ctx.lineTo(fidX, fidY);
    ctx.lineTo(fidX, fidY + 2.6 * sy);
    ctx.stroke();
    ctx.restore();
    drawTextMM("TOP-L", 2.1, 1.9, 1.5, isBack ? "right" : "left", "top", true, isFR4 ? "#fde68a" : "#991b1b");

    // Row & Column Labels
    var lblCol = isFR4 ? "rgba(241,245,249,0.92)" : "rgba(62,36,12,0.90)";
    for (var col = 0; col < BOARD.cols; col++) {
      var hx = mLeft + col * PITCH;
      var cl = colLabel(col, BOARD.col_style);
      drawTextMM(cl, hx, Math.max(1.15, mTop * 0.42), 1.15, "center", "middle", true, lblCol);
      drawTextMM(cl, hx, H - Math.max(1.15, BOARD.edge_margin_mm.bottom * 0.42), 1.15, "center", "middle", true, lblCol);
    }
    for (var row = 0; row < BOARD.rows; row++) {
      var hy = mTop + row * PITCH;
      var rl = rowLabel(row, BOARD.row_style);
      drawTextMM(rl, Math.max(1.15, mLeft * 0.42), hy, 1.15, "center", "middle", true, lblCol);
      drawTextMM(rl, W - Math.max(1.15, BOARD.edge_margin_mm.right * 0.42), hy, 1.15, "center", "middle", true, lblCol);
    }

    // Pads & Drilled Holes
    var mountSet = {};
    (BOARD.mounting_holes_mm || []).forEach(function (mh) {
      mountSet[Math.round(mh.x_mm * 10) + "," + Math.round(mh.y_mm * 10)] = true;
    });

    for (var r = 0; r < BOARD.rows; r++) {
      var hy = mTop + r * PITCH, cy = pxY(hy);
      for (var c = 0; c < BOARD.cols; c++) {
        var hx = mLeft + c * PITCH, cx = pxX(hx);
        if (mountSet[Math.round(hx * 10) + "," + Math.round(hy * 10)]) {
          ctx.beginPath(); ctx.ellipse(cx, cy, 1.85 * sx, 1.85 * sy, 0, 0, Math.PI * 2);
          ctx.fillStyle = isFR4 ? "#d4dde6" : "#d8a84a"; ctx.fill();
          ctx.beginPath(); ctx.ellipse(cx, cy, 1.35 * sx, 1.35 * sy, 0, 0, Math.PI * 2);
          ctx.fillStyle = "#0b1017"; ctx.fill();
          continue;
        }
        if (isBack || isFR4) {
          ctx.beginPath(); ctx.ellipse(cx, cy, padR * sx, padR * sy, 0, 0, Math.PI * 2);
          if (isFR4) {
            ctx.fillStyle = isBack ? "#d4dfe9" : "#b8c7d4";
            ctx.strokeStyle = "#52637a";
          } else {
            ctx.fillStyle = "#e2ad46";
            ctx.strokeStyle = "#8a5612";
          }
          ctx.lineWidth = Math.max(0.8, Math.min(sx, sy) * 0.08);
          ctx.fill(); ctx.stroke();
        } else {
          ctx.beginPath(); ctx.ellipse(cx, cy, (holeR + 0.16) * sx, (holeR + 0.16) * sy, 0, 0, Math.PI * 2);
          ctx.fillStyle = "rgba(85,52,18,0.34)"; ctx.fill();
        }
        ctx.beginPath(); ctx.ellipse(cx, cy, holeR * sx, holeR * sy, 0, 0, Math.PI * 2);
        ctx.fillStyle = "#141820"; ctx.fill();
      }
    }

    // Subtle component silkscreen outlines on top face
    if (!isBack) {
      ctx.save();
      ctx.strokeStyle = isFR4 ? "rgba(248,250,252,0.48)" : "rgba(62,36,12,0.42)";
      ctx.lineWidth = Math.max(1.0, Math.min(sx, sy) * 0.12);
      (SCENE.components || []).forEach(function (comp) {
        (comp.body_rects_mm || []).forEach(function (rc) {
          ctx.strokeRect(pxX(rc.x_min), pxY(rc.y_min), (rc.x_max - rc.x_min) * sx, (rc.y_max - rc.y_min) * sy);
        });
      });
      ctx.restore();
    }

    var tex = new THREE.CanvasTexture(cv);
    tex.colorSpace = THREE.SRGBColorSpace;
    tex.anisotropy = maxAniso;
    tex.flipY = false;
    tex.needsUpdate = true;
    return tex;
  }

  var boardGroup = new THREE.Group();
  var texTop = createBoardFaceTexture("top", state.theme);
  var texBot = createBoardFaceTexture("back", state.theme);

  var boardTopMat = new THREE.MeshStandardMaterial({ map: texTop, roughness: 0.46, metalness: 0.12 });
  var boardBotMat = new THREE.MeshStandardMaterial({ map: texBot, roughness: 0.40, metalness: 0.20 });
  var boardEdgeMat = new THREE.MeshStandardMaterial({ color: 0x8f602e, roughness: 0.72, metalness: 0.05 });

  // Build explicit top quad, bottom quad (with u mirrored for exact book-page alignment), and side walls
  var hw = W * 0.5, hh = H * 0.5;
  function makeTexturedQuad(positions, normals, uvs, indices, mat) {
    var g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
    g.setAttribute("normal", new THREE.Float32BufferAttribute(normals, 3));
    g.setAttribute("uv", new THREE.Float32BufferAttribute(uvs, 2));
    g.setIndex(indices);
    return new THREE.Mesh(g, mat);
  }
  var boardTopMesh = makeTexturedQuad(
    [-hw, HALF_T, -hh,  hw, HALF_T, -hh,  hw, HALF_T, hh,  -hw, HALF_T, hh],
    [0,1,0, 0,1,0, 0,1,0, 0,1,0],
    [0,0, 1,0, 1,1, 0,1],
    [0,2,1, 0,3,2],
    boardTopMat
  );
  // Bottom face: u=1 at wx=-hw (TOP-L), u=0 at wx=+hw -> exact horizontal mirror match!
  var boardBotMesh = makeTexturedQuad(
    [-hw, -HALF_T, -hh,  hw, -HALF_T, -hh,  hw, -HALF_T, hh,  -hw, -HALF_T, hh],
    [0,-1,0, 0,-1,0, 0,-1,0, 0,-1,0],
    [1,0, 0,0, 0,1, 1,1],
    [0,1,2, 0,2,3],
    boardBotMat
  );
  var sideGeo = new THREE.BoxGeometry(W, T - 0.02, H);
  // Side-only material array (invisible top/bottom caps on BoxGeometry so no z-fighting with quads)
  var clearCapMat = new THREE.MeshBasicMaterial({ visible: false });
  var boardSideMesh = new THREE.Mesh(sideGeo, [boardEdgeMat, boardEdgeMat, clearCapMat, clearCapMat, boardEdgeMat, boardEdgeMat]);

  boardGroup.add(boardTopMesh, boardBotMesh, boardSideMesh);
  scene.add(boardGroup);

  function rebuildBoardTheme(theme) {
    state.theme = theme;
    var oldTop = texTop, oldBot = texBot;
    texTop = createBoardFaceTexture("top", theme);
    texBot = createBoardFaceTexture("back", theme);
    boardTopMat.map = texTop;
    boardBotMat.map = texBot;
    boardEdgeMat.color.setHex(theme === "fr4" ? 0x9ca67a : 0x8f602e);
    boardTopMat.needsUpdate = true;
    boardBotMat.needsUpdate = true;
    oldTop.dispose();
    oldBot.dispose();
  }

  // =========================================================================
  // Shared PBR Materials & Geometry Helpers
  // =========================================================================
  var matCache = {};
  function getMat(key, opts) {
    if (!matCache[key]) matCache[key] = new THREE.MeshStandardMaterial(opts);
    return matCache[key];
  }

  var MAT_SILVER = getMat("silver", { color: 0xd0d8e2, metalness: 0.88, roughness: 0.22 });
  var MAT_GOLD   = getMat("gold",   { color: 0xe6b842, metalness: 0.90, roughness: 0.20 });
  var MAT_TIN    = getMat("tin",    { color: 0xe4ebf2, metalness: 0.85, roughness: 0.20 });
  var MAT_CRIT   = getMat("crit",   { color: 0xf4dca8, metalness: 0.82, roughness: 0.24 });
  var MAT_DARK   = getMat("dark",   { color: 0x1c2028, metalness: 0.08, roughness: 0.55 });
  var MAT_EPOXY  = getMat("epoxy",  { color: 0x242933, metalness: 0.08, roughness: 0.44 });
  var MAT_SOCKET = getMat("socket", { color: 0x151920, metalness: 0.05, roughness: 0.62 });
  var MAT_WHITE  = getMat("white",  { color: 0xf1f5f9, metalness: 0.02, roughness: 0.48 });

  function addBoxMesh(group, x0, y0, z0, x1, y1, z1, mat) {
    var sx = Math.max(0.05, x1 - x0), sy = Math.max(0.05, y1 - y0), sz = Math.max(0.05, z1 - z0);
    var m = new THREE.Mesh(new THREE.BoxGeometry(sx, sy, sz), mat);
    m.position.set((x0 + x1) * 0.5, (y0 + y1) * 0.5, (z0 + z1) * 0.5);
    group.add(m);
    return m;
  }

  function addCylY(group, cx, cz, y0, y1, rBot, rTop, segs, mat) {
    var h = Math.max(0.05, y1 - y0);
    var m = new THREE.Mesh(new THREE.CylinderGeometry(rTop, rBot, h, segs || 14), mat);
    m.position.set(cx, (y0 + y1) * 0.5, cz);
    group.add(m);
    return m;
  }

  function addCylBetween(group, p0, p1, r0, r1, segs, mat) {
    var v0 = new THREE.Vector3(p0[0], p0[1], p0[2]);
    var v1 = new THREE.Vector3(p1[0], p1[1], p1[2]);
    var dir = new THREE.Vector3().subVectors(v1, v0);
    var len = dir.length();
    if (len < 1e-4) return null;
    var m = new THREE.Mesh(new THREE.CylinderGeometry(r1, r0, len, segs || 14), mat);
    m.position.copy(v0).add(v1).multiplyScalar(0.5);
    m.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), dir.normalize());
    group.add(m);
    return m;
  }

  // Build rounded-corner CurvePath -> TubeGeometry (clean crisp corners, zero overshooting loops)
  function buildRoundedTubeGeometry(pts3d, radius, radialSegs) {
    var clean = [];
    for (var i = 0; i < pts3d.length; i++) {
      var v = new THREE.Vector3(pts3d[i][0], pts3d[i][1], pts3d[i][2]);
      if (!clean.length || clean[clean.length - 1].distanceTo(v) > 1e-3) clean.push(v);
    }
    if (clean.length < 2) return null;

    var curvePath = new THREE.CurvePath();
    if (clean.length === 2) {
      curvePath.add(new THREE.LineCurve3(clean[0], clean[1]));
    } else {
      var cur = clean[0];
      for (var i = 1; i < clean.length - 1; i++) {
        var b = clean[i], next = clean[i + 1];
        var v1 = new THREE.Vector3().subVectors(cur, b);
        var v2 = new THREE.Vector3().subVectors(next, b);
        var l1 = v1.length(), l2 = v2.length();
        var cut = Math.min(0.68, l1 * 0.36, l2 * 0.36);
        if (cut < 0.03) {
          curvePath.add(new THREE.LineCurve3(cur, b));
          cur = b;
          continue;
        }
        var pA = new THREE.Vector3().copy(b).addScaledVector(v1.normalize(), cut);
        var pB = new THREE.Vector3().copy(b).addScaledVector(v2.normalize(), cut);
        if (cur.distanceTo(pA) > 1e-3) curvePath.add(new THREE.LineCurve3(cur, pA));
        curvePath.add(new THREE.QuadraticBezierCurve3(pA, b, pB));
        cur = pB;
      }
      if (cur.distanceTo(clean[clean.length - 1]) > 1e-3) {
        curvePath.add(new THREE.LineCurve3(cur, clean[clean.length - 1]));
      }
    }
    var segCount = Math.max(8, Math.min(160, Math.round(curvePath.getLength() * 3.2)));
    return new THREE.TubeGeometry(curvePath, segCount, radius, radialSegs || 10, false);
  }

  function addPinLeads(group, pins, topY) {
    for (var i = 0; i < pins.length; i++) {
      var p = pins[i];
      var r = Math.max(0.24, (p.lead_diameter_mm || 0.6) * 0.5);
      addCylY(group, toWX(p.x_mm), toWZ(p.y_mm), -HALF_T - 0.52, topY, r, r, 8, MAT_SILVER);
    }
  }

  function sideOffsetVec(side) {
    if (side === "north") return [0, -1];
    if (side === "south") return [0, 1];
    if (side === "east")  return [1, 0];
    if (side === "west")  return [-1, 0];
    return [0, -1];
  }

  function rectUnion(rects) {
    var x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
    rects.forEach(function (r) {
      if (r.x_min < x0) x0 = r.x_min;
      if (r.y_min < y0) y0 = r.y_min;
      if (r.x_max > x1) x1 = r.x_max;
      if (r.y_max > y1) y1 = r.y_max;
    });
    return { x_min: x0, y_min: y0, x_max: x1, y_max: y1 };
  }

  // =========================================================================
  // 14 Parametric 3D Component Models (Flush-Mounted, High Visual Realism)
  // =========================================================================
  var componentsRoot = new THREE.Group();
  scene.add(componentsRoot);
  var componentObjects = [];
  var pickableComponentMeshes = [];

  function buildComponentObject(c) {
    var grp = new THREE.Group();
    var fam = c.part_family || "generic";
    var fp = c.footprint_id || "";
    var cat = c.category || "";
    var pins = c.pins || [];
    var rects = c.body_rects_mm || [];
    var uRect = rects.length ? rectUnion(rects) : {
      x_min: c.origin_mm.x_mm - 1, y_min: c.origin_mm.y_mm - 1,
      x_max: c.origin_mm.x_mm + 1, y_max: c.origin_mm.y_mm + 1
    };
    var cx = toWX((uRect.x_min + uRect.x_max) * 0.5);
    var cz = toWZ((uRect.y_min + uRect.y_max) * 0.5);
    var bx0 = toWX(uRect.x_min), bx1 = toWX(uRect.x_max);
    var bz0 = toWZ(uRect.y_min), bz1 = toWZ(uRect.y_max);
    var bodyW = bx1 - bx0, bodyD = bz1 - bz0;

    if (fam === "resistor" && pins.length >= 2) {
      var p1 = [toWX(pins[0].x_mm), HALF_T, toWZ(pins[0].y_mm)];
      var p2 = [toWX(pins[1].x_mm), HALF_T, toWZ(pins[1].y_mm)];
      var bands = parseResistorBands(c.value);
      var isMetalFilm = String(c.value || "").indexOf("1%") >= 0;
      var bodyMat = getMat(isMetalFilm ? "res_blue" : "res_tan", {
        color: isMetalFilm ? 0x4b89c8 : 0xdcb982, roughness: 0.42, metalness: 0.04
      });
      if (c.mounting_style === "axial_upright") {
        // Vertical standing resistor seated cleanly over Pin 1 + smooth 180-deg hairpin lead to Pin 2
        var rx = p1[0], rz = p1[2];
        var yBot = HALF_T + 0.25, yTop = HALF_T + Math.min(6.4, Math.max(4.8, c.height_mm - 1.1));
        var rad = 1.12;
        addCylY(grp, rx, rz, -HALF_T - 0.52, yBot + 0.2, 0.27, 0.27, 8, MAT_SILVER);
        addCylY(grp, rx, rz, yBot, yBot + 0.78, rad * 1.07, rad * 1.07, 16, bodyMat);
        addCylY(grp, rx, rz, yBot + 0.7, yTop - 0.7, rad, rad, 16, bodyMat);
        addCylY(grp, rx, rz, yTop - 0.78, yTop, rad * 1.07, rad * 1.07, 16, bodyMat);
        var spanH = (yTop - yBot) - 1.5;
        for (var bi = 0; bi < bands.length; bi++) {
          var frac = bands.length === 1 ? 0.5 : (0.16 + bi * (0.68 / (bands.length - 1)));
          var by = yBot + 0.75 + spanH * frac;
          var bMat = getMat("band_" + bands[bi], { color: bands[bi], roughness: 0.36, metalness: bands[bi] === HEX_GOLD ? 0.8 : 0.05 });
          addCylY(grp, rx, rz, by - 0.23, by + 0.23, rad * 1.03, rad * 1.03, 16, bMat);
        }
        var archY = yTop + 1.05;
        var midX = (rx + p2[0]) * 0.5, midZ = (rz + p2[2]) * 0.5;
        var archGeo = buildRoundedTubeGeometry([
          [rx, yTop - 0.1, rz], [rx, archY, rz], [midX, archY + 0.25, midZ],
          [p2[0], archY, p2[2]], [p2[0], HALF_T, p2[2]], [p2[0], -HALF_T - 0.52, p2[2]]
        ], 0.27, 8);
        if (archGeo) grp.add(new THREE.Mesh(archGeo, MAT_SILVER));
      } else {
        // Horizontal flat resistor resting naturally on board surface (no floating gap!)
        var rad = 1.06;
        var cy = HALF_T + rad * 1.06;
        var dx = p2[0] - p1[0], dz = p2[2] - p1[2];
        var dist = Math.hypot(dx, dz) || 1;
        var ux = dx / dist, uz = dz / dist;
        var bodyLen = Math.min(dist - 1.6, Math.max(3.6, dist * 0.68));
        var mx = (p1[0] + p2[0]) * 0.5, mz = (p1[2] + p2[2]) * 0.5;
        var s0 = [mx - ux * bodyLen * 0.5, cy, mz - uz * bodyLen * 0.5];
        var s1 = [mx + ux * bodyLen * 0.5, cy, mz + uz * bodyLen * 0.5];
        var lead1 = buildRoundedTubeGeometry([[p1[0], -HALF_T - 0.52, p1[2]], [p1[0], cy, p1[2]], s0], 0.27, 8);
        var lead2 = buildRoundedTubeGeometry([[p2[0], -HALF_T - 0.52, p2[2]], [p2[0], cy, p2[2]], s1], 0.27, 8);
        if (lead1) grp.add(new THREE.Mesh(lead1, MAT_SILVER));
        if (lead2) grp.add(new THREE.Mesh(lead2, MAT_SILVER));
        addCylBetween(grp, s0, s1, rad, rad, 16, bodyMat);
        var capLen = Math.min(0.85, bodyLen * 0.18);
        addCylBetween(grp, s0, [s0[0] + ux * capLen, cy, s0[2] + uz * capLen], rad * 1.08, rad * 1.08, 16, bodyMat);
        addCylBetween(grp, [s1[0] - ux * capLen, cy, s1[2] - uz * capLen], s1, rad * 1.08, rad * 1.08, 16, bodyMat);
        var innerLen = bodyLen - capLen * 2.1;
        for (var bi = 0; bi < bands.length; bi++) {
          var frac = bands.length === 1 ? 0.5 : (0.14 + bi * (0.72 / (bands.length - 1)));
          var off = -innerLen * 0.5 + innerLen * frac;
          var bA = [mx + ux * (off - 0.22), cy, mz + uz * (off - 0.22)];
          var bB = [mx + ux * (off + 0.22), cy, mz + uz * (off + 0.22)];
          var bMat = getMat("band_" + bands[bi], { color: bands[bi], roughness: 0.36, metalness: bands[bi] === HEX_GOLD ? 0.8 : 0.05 });
          addCylBetween(grp, bA, bB, rad * 1.03, rad * 1.03, 16, bMat);
        }
      }
    } else if (fam === "capacitor" && (c.is_polarized || fp.indexOf("elec") >= 0)) {
      var rCap = Math.min(bodyW, bodyD) * 0.48;
      var hCap = Math.max(6.0, c.height_mm);
      addPinLeads(grp, pins, HALF_T + 0.8);
      var sleeveMat = getMat("elec_sleeve", { color: 0x132038, roughness: 0.30, metalness: 0.12 });
      addCylY(grp, cx, cz, HALF_T + 0.12, HALF_T + hCap - 0.35, rCap, rCap, 22, sleeveMat);
      addCylY(grp, cx, cz, HALF_T + hCap - 0.35, HALF_T + hCap, rCap * 0.94, rCap * 0.88, 22, MAT_SILVER);
      var polSide = c.polarity_marker ? c.polarity_marker.rotated_side : "east";
      var sv = sideOffsetVec(polSide);
      var sx = cx + sv[0] * (rCap * 0.88), sz = cz + sv[1] * (rCap * 0.88);
      var sw = Math.abs(sv[0]) > 0.5 ? 0.34 : rCap * 0.68;
      var sd = Math.abs(sv[1]) > 0.5 ? 0.34 : rCap * 0.68;
      addBoxMesh(grp, sx - sw * 0.5, HALF_T + 0.5, sz - sd * 0.5, sx + sw * 0.5, HALF_T + hCap - 0.5, sz + sd * 0.5, MAT_WHITE);
    } else if (fam === "capacitor") {
      addPinLeads(grp, pins, HALF_T + 2.0);
      var rLong = Math.max(bodyW, bodyD) * 0.45;
      var rShort = Math.min(bodyW, bodyD) * 0.38;
      var cerMat = getMat("ceramic_orange", { color: 0xde7a22, roughness: 0.28, metalness: 0.06 });
      var yBase = HALF_T + 0.85, yTop = HALF_T + Math.max(3.8, c.height_mm);
      var disc = new THREE.Mesh(new THREE.SphereGeometry(1.0, 18, 12), cerMat);
      disc.scale.set(bodyW >= bodyD ? rLong : rShort, (yTop - yBase) * 0.5, bodyW >= bodyD ? rShort : rLong);
      disc.position.set(cx, (yBase + yTop) * 0.5, cz);
      grp.add(disc);
    } else if (fam === "led") {
      var ledHex = parseLedHex(c.value);
      var ledMat = new THREE.MeshStandardMaterial({
        color: ledHex, emissive: ledHex, emissiveIntensity: 0.35,
        roughness: 0.16, metalness: 0.05, transparent: true, opacity: 0.90
      });
      var rLed = Math.min(bodyW, bodyD) * 0.46;
      var hBase = HALF_T + 0.85;
      var hCyl = HALF_T + Math.max(4.6, c.height_mm - rLed);
      addPinLeads(grp, pins, hBase + 0.4);
      addCylY(grp, cx, cz, hBase, hBase + 0.85, rLed * 1.12, rLed * 1.12, 20, ledMat);
      addCylY(grp, cx, cz, hBase + 0.8, hCyl, rLed, rLed, 20, ledMat);
      var dome = new THREE.Mesh(new THREE.SphereGeometry(rLed, 20, 12, 0, Math.PI * 2, 0, Math.PI * 0.5), ledMat);
      dome.position.set(cx, hCyl, cz);
      grp.add(dome);
      if (c.polarity_marker) {
        var sv = sideOffsetVec(c.polarity_marker.rotated_side);
        var fx = cx + sv[0] * rLed * 1.05, fz = cz + sv[1] * rLed * 1.05;
        var fw = Math.abs(sv[0]) > 0.5 ? 0.32 : rLed * 1.1;
        var fd = Math.abs(sv[1]) > 0.5 ? 0.32 : rLed * 1.1;
        addBoxMesh(grp, fx - fw * 0.5, hBase - 0.04, fz - fd * 0.5, fx + fw * 0.5, hBase + 0.95, fz + fd * 0.5, MAT_WHITE);
      }
    } else if (fam === "diode" && pins.length >= 2) {
      var p1 = [toWX(pins[0].x_mm), HALF_T, toWZ(pins[0].y_mm)];
      var p2 = [toWX(pins[1].x_mm), HALF_T, toWZ(pins[1].y_mm)];
      var isGlass = String(c.value || "").indexOf("4148") >= 0 || fp.indexOf("do35") >= 0;
      var dMat = getMat(isGlass ? "diode_glass" : "diode_blk", {
        color: isGlass ? 0xe05818 : 0x1e222a, roughness: 0.24, metalness: 0.08
      });
      var bandMat = isGlass ? MAT_DARK : MAT_SILVER;
      var cy = HALF_T + 0.98;
      var dx = p2[0] - p1[0], dz = p2[2] - p1[2];
      var dist = Math.hypot(dx, dz) || 1;
      var ux = dx / dist, uz = dz / dist;
      var bodyLen = Math.min(dist - 1.5, 4.2);
      var mx = (p1[0] + p2[0]) * 0.5, mz = (p1[2] + p2[2]) * 0.5;
      var s0 = [mx - ux * bodyLen * 0.5, cy, mz - uz * bodyLen * 0.5];
      var s1 = [mx + ux * bodyLen * 0.5, cy, mz + uz * bodyLen * 0.5];
      var l1 = buildRoundedTubeGeometry([[p1[0], -HALF_T - 0.52, p1[2]], [p1[0], cy, p1[2]], s0], 0.25, 8);
      var l2 = buildRoundedTubeGeometry([[p2[0], -HALF_T - 0.52, p2[2]], [p2[0], cy, p2[2]], s1], 0.25, 8);
      if (l1) grp.add(new THREE.Mesh(l1, MAT_SILVER));
      if (l2) grp.add(new THREE.Mesh(l2, MAT_SILVER));
      addCylBetween(grp, s0, s1, 0.94, 0.94, 16, dMat);
      addCylBetween(grp, [mx + ux * bodyLen * 0.22, cy, mz + uz * bodyLen * 0.22], [mx + ux * bodyLen * 0.42, cy, mz + uz * bodyLen * 0.42], 0.99, 0.99, 16, bandMat);
    } else if (cat === "dip" || fam === "opamp" || fam === "timer" || fam === "logic_ic") {
      var isSocket = fp.indexOf("socket") >= 0;
      var bodyY0 = HALF_T + (isSocket ? 3.1 : 0.45);
      var bodyY1 = HALF_T + Math.max(bodyY0 - HALF_T + 2.8, c.height_mm);
      addPinLeads(grp, pins, bodyY0 + 1.0);
      if (isSocket) {
        addBoxMesh(grp, bx0, HALF_T, bz0, bx1, bodyY0, bz1, MAT_SOCKET);
        for (var i = 0; i < pins.length; i++) {
          var px = toWX(pins[i].x_mm), pz = toWZ(pins[i].y_mm);
          addBoxMesh(grp, px - 0.44, bodyY0 - 0.18, pz - 0.44, px + 0.44, bodyY0 + 0.14, pz + 0.44, MAT_GOLD);
        }
      }
      var inset = 0.52;
      addBoxMesh(grp, bx0 + inset, bodyY0, bz0 + inset, bx1 - inset, bodyY1, bz1 - inset, MAT_EPOXY);
      if (c.polarity_marker) {
        var pm = c.polarity_marker;
        var sv = sideOffsetVec(pm.rotated_side);
        var nx = cx + sv[0] * ((bodyW * 0.5) - inset - 0.42);
        var nz = cz + sv[1] * ((bodyD * 0.5) - inset - 0.42);
        addCylY(grp, nx, nz, bodyY1 - 0.1, bodyY1 + 0.16, 0.92, 0.92, 14, MAT_SOCKET);
        if (pm.pin_mm) {
          var dx1 = toWX(pm.pin_mm.x_mm) - cx, dz1 = toWZ(pm.pin_mm.y_mm) - cz;
          addCylY(grp, cx + dx1 * 0.62, cz + dz1 * 0.62, bodyY1, bodyY1 + 0.14, 0.56, 0.56, 14, getMat("pin1_dot", { color: 0xfbbf24, roughness: 0.4 }));
        }
      }
    } else if (fp.indexOf("to92") >= 0) {
      addPinLeads(grp, pins, HALF_T + 2.0);
      var rad = 2.25;
      addCylY(grp, cx, cz, HALF_T + 1.6, HALF_T + Math.max(5.0, c.height_mm), rad, rad, 16, MAT_EPOXY);
      if (c.polarity_marker) {
        var sv = sideOffsetVec(c.polarity_marker.rotated_side);
        var fx = cx + sv[0] * (rad * 0.72), fz = cz + sv[1] * (rad * 0.72);
        var fw = Math.abs(sv[0]) > 0.5 ? 0.5 : rad * 1.4;
        var fd = Math.abs(sv[1]) > 0.5 ? 0.5 : rad * 1.4;
        addBoxMesh(grp, fx - fw * 0.5, HALF_T + 1.65, fz - fd * 0.5, fx + fw * 0.5, HALF_T + Math.max(4.95, c.height_mm - 0.05), fz + fd * 0.5, getMat("to92_flat", { color: 0x3b4252, roughness: 0.5 }));
      }
    } else if (fp.indexOf("to220") >= 0) {
      addPinLeads(grp, pins, HALF_T + 3.2);
      var sv = sideOffsetVec(c.polarity_marker ? c.polarity_marker.rotated_side : "north");
      var isHoriz = Math.abs(sv[1]) > 0.5;
      var hTotal = Math.max(14.5, c.height_mm);
      var hEpoxy = hTotal * 0.62;
      if (isHoriz) {
        var tabZ0 = sv[1] < 0 ? bz0 : bz1 - 1.3;
        addBoxMesh(grp, bx0, HALF_T + 2.2, tabZ0, bx1, HALF_T + hTotal, tabZ0 + 1.3, MAT_SILVER);
        addBoxMesh(grp, bx0 + 0.1, HALF_T + 2.0, Math.min(bz0 + 1.2, bz1 - 3.2), bx1 - 0.1, HALF_T + hEpoxy, Math.max(bz1 - 1.2, bz0 + 3.2), MAT_EPOXY);
      } else {
        var tabX0 = sv[0] < 0 ? bx0 : bx1 - 1.3;
        addBoxMesh(grp, tabX0, HALF_T + 2.2, bz0, tabX0 + 1.3, HALF_T + hTotal, bz1, MAT_SILVER);
        addBoxMesh(grp, Math.min(bx0 + 1.2, bx1 - 3.2), HALF_T + 2.0, bz0 + 0.1, Math.max(bx1 - 1.2, bx0 + 3.2), HALF_T + hEpoxy, bz1 - 0.1, MAT_EPOXY);
      }
    } else if (fp.indexOf("trimmer") >= 0 || fam === "trimmer") {
      addPinLeads(grp, pins, HALF_T + 1.0);
      var hTrim = Math.max(9.0, c.height_mm);
      addBoxMesh(grp, bx0, HALF_T, bz0, bx1, HALF_T + hTrim, bz1, getMat("trimmer_blue", { color: 0x1b5ec8, roughness: 0.38, metalness: 0.05 }));
      var screwX = pins.length ? toWX(pins[0].x_mm) : cx;
      var screwZ = pins.length ? toWZ(pins[0].y_mm) : cz;
      addCylY(grp, screwX, screwZ, HALF_T + hTrim, HALF_T + hTrim + 1.35, 1.05, 1.05, 16, MAT_GOLD);
      addBoxMesh(grp, screwX - 0.85, HALF_T + hTrim + 1.25, screwZ - 0.16, screwX + 0.85, HALF_T + hTrim + 1.42, screwZ + 0.16, MAT_DARK);
    } else if (fp.indexOf("tact_switch") >= 0) {
      addPinLeads(grp, pins, HALF_T + 1.0);
      addBoxMesh(grp, bx0, HALF_T, bz0, bx1, HALF_T + 2.55, bz1, MAT_DARK);
      addBoxMesh(grp, bx0 + 0.15, HALF_T + 2.55, bz0 + 0.15, bx1 - 0.15, HALF_T + 3.2, bz1 - 0.15, MAT_SILVER);
      addCylY(grp, cx, cz, HALF_T + 3.15, HALF_T + Math.max(4.8, c.height_mm), 1.65, 1.55, 18, MAT_EPOXY);
      var rvOff = Math.min(bodyW, bodyD) * 0.36;
      [[-1,-1],[1,-1],[1,1],[-1,1]].forEach(function (d) {
        addCylY(grp, cx + d[0] * rvOff, cz + d[1] * rvOff, HALF_T + 3.15, HALF_T + 3.5, 0.35, 0.35, 10, MAT_DARK);
      });
    } else if (fp.indexOf("terminal") >= 0) {
      addPinLeads(grp, pins, HALF_T + 1.2);
      var hTerm = Math.max(9.5, c.height_mm);
      var termMat = getMat("term_green", { color: 0x168043, roughness: 0.42, metalness: 0.04 });
      addBoxMesh(grp, bx0, HALF_T, bz0, bx1, HALF_T + hTerm, bz1, termMat);
      for (var i = 0; i < pins.length; i++) {
        var px = toWX(pins[i].x_mm), pz = toWZ(pins[i].y_mm);
        addCylY(grp, px, pz, HALF_T + hTerm - 0.3, HALF_T + hTerm + 0.12, 1.55, 1.55, 16, getMat("term_well", { color: 0x0d542b, roughness: 0.6 }));
        addCylY(grp, px, pz, HALF_T + hTerm - 0.05, HALF_T + hTerm + 0.34, 1.22, 1.22, 16, MAT_SILVER);
        addBoxMesh(grp, px - 0.88, HALF_T + hTerm + 0.24, pz - 0.16, px + 0.88, HALF_T + hTerm + 0.40, pz + 0.16, MAT_DARK);
      }
    } else if (fp.indexOf("sma") >= 0) {
      addPinLeads(grp, pins, HALF_T + 1.5);
      var baseR = rects[0] || uRect;
      var hSma = Math.max(7.2, c.height_mm);
      addBoxMesh(grp, toWX(baseR.x_min), HALF_T, toWZ(baseR.y_min), toWX(baseR.x_max), HALF_T + hSma, toWZ(baseR.y_max), MAT_GOLD);
      if (rects.length > 1) {
        var br = rects[1];
        var bbx0 = toWX(br.x_min), bbx1 = toWX(br.x_max), bbz0 = toWZ(br.y_min), bbz1 = toWZ(br.y_max);
        var bcx = (bbx0 + bbx1) * 0.5, bcz = (bbz0 + bbz1) * 0.5, bcy = HALF_T + hSma * 0.5;
        var horiz = (bbx1 - bbx0) >= (bbz1 - bbz0);
        var pA = horiz ? [bbx0, bcy, bcz] : [bcx, bcy, bbz0];
        var pB = horiz ? [bbx1, bcy, bcz] : [bcx, bcy, bbz1];
        addCylBetween(grp, pA, pB, 2.95, 2.95, 20, MAT_GOLD);
        var pA2 = horiz ? [bbx0 - 0.06, bcy, bcz] : [bcx, bcy, bbz0 - 0.06];
        var pB2 = horiz ? [bbx1 + 0.06, bcy, bcz] : [bcx, bcy, bbz1 + 0.06];
        addCylBetween(grp, pA2, pB2, 2.0, 2.0, 16, MAT_WHITE);
        addCylBetween(grp, pA2, pB2, 0.65, 0.65, 12, MAT_GOLD);
      }
    } else if (cat === "header") {
      addBoxMesh(grp, bx0, HALF_T, bz0, bx1, HALF_T + 2.54, bz1, MAT_DARK);
      var pinTop = HALF_T + Math.max(8.0, c.height_mm);
      for (var i = 0; i < pins.length; i++) {
        var px = toWX(pins[i].x_mm), pz = toWZ(pins[i].y_mm);
        addBoxMesh(grp, px - 0.31, -HALF_T - 0.52, pz - 0.31, px + 0.31, pinTop, pz + 0.31, MAT_GOLD);
      }
    } else if (cat === "module" || fam === "module" || fam === "mcu") {
      var clearH = c.under_body_clearance_mm || 0;
      var supports = c.support_rects_mm || [];
      var pcbY0 = HALF_T + (clearH > 0 ? clearH : 2.2);
      var pcbY1 = pcbY0 + 1.6;
      for (var i = 0; i < pins.length; i++) {
        var px = toWX(pins[i].x_mm), pz = toWZ(pins[i].y_mm);
        addBoxMesh(grp, px - 0.30, -HALF_T - 0.52, pz - 0.30, px + 0.30, pcbY0 + 0.15, pz + 0.30, MAT_GOLD);
      }
      if (clearH > 0 && supports.length > 0) {
        supports.forEach(function (sr) {
          addBoxMesh(grp, toWX(sr.x_min), HALF_T, toWZ(sr.y_min), toWX(sr.x_max), pcbY0, toWZ(sr.y_max), MAT_SOCKET);
        });
      }

      if (fp === "mod_stm32_bluepill") {
        var mainR = rects[0] || uRect;
        var mx0 = toWX(mainR.x_min), mx1 = toWX(mainR.x_max), mz0 = toWZ(mainR.y_min), mz1 = toWZ(mainR.y_max);
        var mcx = (mx0 + mx1) * 0.5, mcz = (mz0 + mz1) * 0.5;
        var longX = (mx1 - mx0) > (mz1 - mz0);
        addBoxMesh(grp, mx0, pcbY0, mz0, mx1, pcbY1, mz1, getMat("pcb_blue", { color: 0x12479e, roughness: 0.32, metalness: 0.08 }));
        var qfp = new THREE.Mesh(new THREE.BoxGeometry(7.2, 1.45, 7.2), MAT_EPOXY);
        qfp.position.set(mcx, pcbY1 + 0.725, mcz);
        qfp.rotation.y = Math.PI * 0.25;
        grp.add(qfp);
        if (longX) {
          addBoxMesh(grp, mcx - 9.5, pcbY1, mcz - 3.8, mcx - 5.2, pcbY1 + 1.8, mcz - 1.2, MAT_SILVER);
          addBoxMesh(grp, mcx + 6.5, pcbY1, mcz + 1.2, mcx + 9.8, pcbY1 + 1.5, mcz + 4.4, MAT_SILVER);
          addCylY(grp, mcx + 8.15, mcz + 2.8, pcbY1 + 1.4, pcbY1 + 2.3, 0.9, 0.9, 12, getMat("rst_red", { color: 0xdc2626, roughness: 0.4 }));
        } else {
          addBoxMesh(grp, mcx - 3.8, pcbY1, mcz - 9.5, mcx - 1.2, pcbY1 + 1.8, mcz - 5.2, MAT_SILVER);
          addBoxMesh(grp, mcx + 1.2, pcbY1, mcz + 6.5, mcx + 4.4, pcbY1 + 1.5, mcz + 9.8, MAT_SILVER);
          addCylY(grp, mcx + 2.8, mcz + 8.15, pcbY1 + 1.4, pcbY1 + 2.3, 0.9, 0.9, 12, getMat("rst_red", { color: 0xdc2626, roughness: 0.4 }));
        }
        if (rects.length > 1) {
          var usbR = rects[1];
          addBoxMesh(grp, toWX(usbR.x_min), pcbY1, toWZ(usbR.y_min), toWX(usbR.x_max), pcbY1 + 2.8, toWZ(usbR.y_max), MAT_SILVER);
        }
      } else if (fp === "mod_oled_096_4p") {
        var oledPcbMat = getMat("pcb_navy", { color: 0x16306b, roughness: 0.34, metalness: 0.08 });
        rects.forEach(function (rc) {
          addBoxMesh(grp, toWX(rc.x_min), pcbY0, toWZ(rc.y_min), toWX(rc.x_max), pcbY1, toWZ(rc.y_max), oledPcbMat);
        });
        var scrR = rects.length > 1 ? rects[1] : uRect;
        var gx0 = toWX(scrR.x_min) + 1.0, gx1 = toWX(scrR.x_max) - 1.0;
        var gz0 = toWZ(scrR.y_min) + 1.4, gz1 = toWZ(scrR.y_max) - 1.4;
        addBoxMesh(grp, gx0, pcbY1, gz0, gx1, pcbY1 + 1.5, gz1, getMat("oled_glass", { color: 0x090d14, roughness: 0.12, metalness: 0.25 }));
        addBoxMesh(grp, gx0 + 1.4, pcbY1 + 1.48, gz0 + 2.0, gx1 - 1.4, pcbY1 + 1.62, gz1 - 2.0, getMat("oled_screen", { color: 0x0e4a66, emissive: 0x0284c7, emissiveIntensity: 0.45, roughness: 0.2 }));
      } else if (fp === "mod_buck_ams1117") {
        addBoxMesh(grp, bx0, pcbY0, bz0, bx1, pcbY1, bz1, getMat("pcb_ams", { color: 0x1a48a6, roughness: 0.34, metalness: 0.08 }));
        addBoxMesh(grp, cx - 2.2, pcbY1, cz - 1.8, cx + 2.2, pcbY1 + 1.6, cz + 1.8, MAT_EPOXY);
        var longX = bodyW > bodyD;
        if (longX) {
          addBoxMesh(grp, cx - 3.0, pcbY1, cz - 1.5, cx - 2.2, pcbY1 + 1.2, cz + 1.5, MAT_SILVER);
          addBoxMesh(grp, cx + 2.6, pcbY1, cz - 2.0, cx + 4.2, pcbY1 + 1.4, cz - 0.4, getMat("tant_cap", { color: 0xd99e26, roughness: 0.4 }));
          addBoxMesh(grp, cx + 2.6, pcbY1, cz + 0.4, cx + 4.2, pcbY1 + 1.4, cz + 2.0, getMat("tant_cap", { color: 0xd99e26, roughness: 0.4 }));
        } else {
          addBoxMesh(grp, cx - 1.5, pcbY1, cz - 2.6, cx + 1.5, pcbY1 + 1.2, cz - 1.8, MAT_SILVER);
          addBoxMesh(grp, cx - 2.0, pcbY1, cz + 2.6, cx - 0.4, pcbY1 + 1.4, cz + 4.2, getMat("tant_cap", { color: 0xd99e26, roughness: 0.4 }));
          addBoxMesh(grp, cx + 0.4, pcbY1, cz + 2.6, cx + 2.0, pcbY1 + 1.4, cz + 4.2, getMat("tant_cap", { color: 0xd99e26, roughness: 0.4 }));
        }
      } else if (fp === "mod_adc_ads1115") {
        addBoxMesh(grp, bx0, pcbY0, bz0, bx1, pcbY1, bz1, getMat("pcb_purple", { color: 0x3b2f99, roughness: 0.32, metalness: 0.08 }));
        addBoxMesh(grp, cx - 2.0, pcbY1, cz - 2.0, cx + 2.0, pcbY1 + 1.25, cz + 2.0, MAT_EPOXY);
      } else {
        var modMat = getMat("pcb_teal", { color: 0x16537e, roughness: 0.35, metalness: 0.08 });
        rects.forEach(function (rc) {
          addBoxMesh(grp, toWX(rc.x_min), pcbY0, toWZ(rc.y_min), toWX(rc.x_max), pcbY1, toWZ(rc.y_max), modMat);
        });
        addBoxMesh(grp, cx - Math.min(3.5, bodyW * 0.25), pcbY1, cz - Math.min(3.5, bodyD * 0.25),
                   cx + Math.min(3.5, bodyW * 0.25), pcbY1 + 1.5, cz + Math.min(3.5, bodyD * 0.25), MAT_EPOXY);
      }
    } else {
      addPinLeads(grp, pins, HALF_T + 1.0);
      var genMat = getMat("gen_body", { color: 0x475569, roughness: 0.45, metalness: 0.08 });
      rects.forEach(function (rc) {
        addBoxMesh(grp, toWX(rc.x_min), HALF_T + 0.1, toWZ(rc.y_min), toWX(rc.x_max), HALF_T + Math.max(2.5, c.height_mm), toWZ(rc.y_max), genMat);
      });
    }

    // Tag meshes for Raycaster picking & per-component emissive highlight
    var ownedMats = [];
    grp.traverse(function (node) {
      if (node.isMesh) {
        node.material = node.material.clone();
        node.material.userData = {
          baseEmissive: node.material.emissive.clone(),
          baseEmissiveIntensity: node.material.emissiveIntensity || 0
        };
        node.userData = { pickKind: "comp", refdes: c.refdes };
        ownedMats.push(node.material);
        pickableComponentMeshes.push(node);
      }
    });

    componentsRoot.add(grp);
    var netSet = {};
    pins.forEach(function (p) { if (p.net_id) netSet[p.net_id] = true; });
    var bbox = new THREE.Box3().setFromObject(grp);
    var center = new THREE.Vector3();
    bbox.getCenter(center);

    return {
      refdes: c.refdes,
      data: c,
      stepIndex: c.step_index || 0,
      nets: netSet,
      group: grp,
      materials: ownedMats,
      center: center,
      bbox: bbox,
      labelPos: new THREE.Vector3(cx, HALF_T + Math.max(2.6, c.height_mm) + 1.2, cz)
    };
  }

  (SCENE.components || []).forEach(function (c) { componentObjects.push(buildComponentObject(c)); });

  // =========================================================================
  // High-Contrast 4-Class 3D Tubular Wires (Clear Bottom Contrast & Stacking)
  // =========================================================================
  var wiresRoot = new THREE.Group();
  scene.add(wiresRoot);
  var wireObjects = [];
  var pickableWireMeshes = [];

  var shadowStripMat = new THREE.MeshBasicMaterial({
    color: 0x090f1a, transparent: true, opacity: 0.44, depthWrite: false
  });

  function buildDupontJumper(grp, w, pts2d, stack, wireMats) {
    // Classic matte-black Dupont square plastic housings (~1.85x1.85x4.2mm) at both pads + inner silver pin + arched soft wire
    var first = pts2d[0], last = pts2d[pts2d.length - 1];
    var x0 = toWX(first.x_mm), z0 = toWZ(first.y_mm);
    var x1 = toWX(last.x_mm), z1 = toWZ(last.y_mm);

    var housingW = 1.85;
    var housingH = 4.2;
    var housingHalf = housingW * 0.5;
    var pinTopY = -HALF_T - 0.08;
    var housingTopY = -HALF_T - 0.55;
    var housingBotY = housingTopY - housingH;

    var dupontHousingMat = new THREE.MeshStandardMaterial({
      color: 0x161a21,
      metalness: 0.06,
      roughness: 0.68,
      emissive: new THREE.Color(0x000000),
      emissiveIntensity: 0.0
    });
    dupontHousingMat.userData = { baseEmissive: new THREE.Color(0x000000), baseEmissiveIntensity: 0.0 };
    wireMats.push(dupontHousingMat);

    var ends = [[x0, z0], [x1, z1]];
    for (var eIdx = 0; eIdx < ends.length; eIdx++) {
      var ex = ends[eIdx][0], ez = ends[eIdx][1];
      // Inner silver/metallic pin contacting pad
      var pinMesh = addCylY(grp, ex, ez, housingTopY - 0.15, pinTopY, 0.24, 0.24, 8, MAT_SILVER);
      pinMesh.userData = { pickKind: "wire", wireId: w.id };
      pickableWireMeshes.push(pinMesh);
      // Matte-black Dupont square plastic shell
      var shellMesh = addBoxMesh(
        grp,
        ex - housingHalf, housingBotY, ez - housingHalf,
        ex + housingHalf, housingTopY, ez + housingHalf,
        dupontHousingMat
      );
      shellMesh.userData = { pickKind: "wire", wireId: w.id };
      pickableWireMeshes.push(shellMesh);
    }

    // Softly arched colorful insulated Dupont wire layered along -wy by stack_order
    var okHex = getNetHexColor(w.net_id, true);
    var wireMat = new THREE.MeshStandardMaterial({
      color: okHex,
      roughness: 0.36,
      metalness: 0.05,
      emissive: new THREE.Color(okHex),
      emissiveIntensity: 0.14
    });
    wireMat.userData = { baseEmissive: new THREE.Color(okHex), baseEmissiveIntensity: 0.14 };
    wireMats.push(wireMat);

    var spanDist = Math.hypot(x1 - x0, z1 - z0);
    var baseDropY = housingBotY - 1.15 - stack * 1.45;
    var archExtra = Math.min(2.8, 0.75 + spanDist * 0.06);
    var exitDropY = housingBotY - 0.75 - Math.min(1.6, stack * 0.35);

    var ctrlPts = [
      new THREE.Vector3(x0, housingBotY + 0.12, z0),
      new THREE.Vector3(x0, exitDropY, z0)
    ];
    if (pts2d.length <= 2) {
      ctrlPts.push(new THREE.Vector3((x0 + x1) * 0.5, baseDropY - archExtra, (z0 + z1) * 0.5));
    } else {
      var segLens = [0];
      var totalLen = 0;
      for (var k = 1; k < pts2d.length; k++) {
        var dl = Math.hypot(pts2d[k].x_mm - pts2d[k - 1].x_mm, pts2d[k].y_mm - pts2d[k - 1].y_mm);
        totalLen += dl;
        segLens.push(totalLen);
      }
      totalLen = Math.max(totalLen, 1e-3);
      for (var k = 1; k < pts2d.length - 1; k++) {
        var frac = segLens[k] / totalLen;
        var wy = baseDropY - Math.sin(Math.PI * frac) * archExtra;
        ctrlPts.push(new THREE.Vector3(toWX(pts2d[k].x_mm), wy, toWZ(pts2d[k].y_mm)));
      }
    }
    ctrlPts.push(new THREE.Vector3(x1, exitDropY, z1));
    ctrlPts.push(new THREE.Vector3(x1, housingBotY + 0.12, z1));

    var curve = new THREE.CatmullRomCurve3(ctrlPts, false, "centripetal", 0.5);
    var wireR = Math.max(0.42, (w.diameter_mm || 0.7) * 0.52);
    var segCount = Math.max(16, Math.min(120, Math.round(curve.getLength() * 2.8)));
    var tubeGeo = new THREE.TubeGeometry(curve, segCount, wireR, 10, false);
    var wireMesh = new THREE.Mesh(tubeGeo, wireMat);
    wireMesh.userData = { pickKind: "wire", wireId: w.id };
    grp.add(wireMesh);
    pickableWireMeshes.push(wireMesh);
    return wireMat;
  }

  function classifyTopJumperStyle(pts2d, pitchMm) {
    if (!pts2d || pts2d.length < 2) return "rigid";
    var pitch = pitchMm > 1e-6 ? pitchMm : 2.54;
    var dedup = [pts2d[0]];
    for (var i = 1; i < pts2d.length; i++) {
      var prev = dedup[dedup.length - 1];
      if (Math.hypot(pts2d[i].x_mm - prev.x_mm, pts2d[i].y_mm - prev.y_mm) > 1e-4) {
        dedup.push(pts2d[i]);
      }
    }
    if (dedup.length < 2) return "rigid";
    var simp = [dedup[0]];
    for (var i = 1; i < dedup.length - 1; i++) {
      var a = simp[simp.length - 1];
      var b = dedup[i];
      var c = dedup[i + 1];
      var ux = b.x_mm - a.x_mm, uy = b.y_mm - a.y_mm;
      var vx = c.x_mm - b.x_mm, vy = c.y_mm - b.y_mm;
      var lu = Math.hypot(ux, uy), lv = Math.hypot(vx, vy);
      var cross = Math.abs(ux * vy - uy * vx);
      var dot = ux * vx + uy * vy;
      if (cross <= 1e-4 * lu * lv && dot >= 0) continue;
      simp.push(b);
    }
    simp.push(dedup[dedup.length - 1]);
    var bends = Math.max(0, simp.length - 2);
    if (bends === 0) return "rigid";
    var minSegMm = Infinity;
    for (var i = 1; i < simp.length; i++) {
      var segLen = Math.hypot(simp[i].x_mm - simp[i - 1].x_mm, simp[i].y_mm - simp[i - 1].y_mm);
      if (segLen < minSegMm) minSegMm = segLen;
    }
    var minArmGrids = minSegMm / pitch;
    if (bends === 1 && minArmGrids >= 1.8) return "rigid";
    return "top_dupont";
  }

  function buildTopDupontJumper(grp, w, pts2d, stack, wireMats) {
    // Vertical matte-black Dupont square plastic housings (~1.85x1.85x4.2mm) on top empty holes + upward-arched soft wire
    var first = pts2d[0], last = pts2d[pts2d.length - 1];
    var x0 = toWX(first.x_mm), z0 = toWZ(first.y_mm);
    var x1 = toWX(last.x_mm), z1 = toWZ(last.y_mm);

    var housingW = 1.85;
    var housingH = 4.2;
    var housingHalf = housingW * 0.5;
    var pinBotY = -HALF_T - 0.35;
    var housingBotY = HALF_T + 0.35;
    var housingTopY = housingBotY + housingH;

    var dupontHousingMat = new THREE.MeshStandardMaterial({
      color: 0x161a21,
      metalness: 0.06,
      roughness: 0.68,
      emissive: new THREE.Color(0x000000),
      emissiveIntensity: 0.0
    });
    dupontHousingMat.userData = { baseEmissive: new THREE.Color(0x000000), baseEmissiveIntensity: 0.0 };
    wireMats.push(dupontHousingMat);

    var ends = [[x0, z0], [x1, z1]];
    for (var eIdx = 0; eIdx < ends.length; eIdx++) {
      var ex = ends[eIdx][0], ez = ends[eIdx][1];
      var pinMesh = addCylY(grp, ex, ez, pinBotY, housingBotY + 0.15, 0.24, 0.24, 8, MAT_SILVER);
      pinMesh.userData = { pickKind: "wire", wireId: w.id };
      pickableWireMeshes.push(pinMesh);
      var shellMesh = addBoxMesh(
        grp,
        ex - housingHalf, housingBotY, ez - housingHalf,
        ex + housingHalf, housingTopY, ez + housingHalf,
        dupontHousingMat
      );
      shellMesh.userData = { pickKind: "wire", wireId: w.id };
      pickableWireMeshes.push(shellMesh);
    }

    var cordHex = getNetHexColor(w.net_id, false);
    var wireMat = new THREE.MeshStandardMaterial({
      color: cordHex,
      roughness: 0.36,
      metalness: 0.05,
      emissive: new THREE.Color(cordHex),
      emissiveIntensity: 0.12
    });
    wireMat.userData = { baseEmissive: new THREE.Color(cordHex), baseEmissiveIntensity: 0.12 };
    wireMats.push(wireMat);

    var spanDist = Math.hypot(x1 - x0, z1 - z0);
    var exitTopY = housingTopY + 1.05 + Math.min(1.8, stack * 0.4);
    var baseArchY = housingTopY + 2.35 + stack * 1.5;
    var archExtra = Math.min(5.2, 1.3 + spanDist * 0.11);

    var ctrlPts = [
      new THREE.Vector3(x0, housingTopY - 0.12, z0),
      new THREE.Vector3(x0, exitTopY, z0)
    ];
    if (pts2d.length <= 2) {
      ctrlPts.push(new THREE.Vector3((x0 + x1) * 0.5, baseArchY + archExtra, (z0 + z1) * 0.5));
    } else {
      var segLens = [0];
      var totalLen = 0;
      for (var k = 1; k < pts2d.length; k++) {
        var dl = Math.hypot(pts2d[k].x_mm - pts2d[k - 1].x_mm, pts2d[k].y_mm - pts2d[k - 1].y_mm);
        totalLen += dl;
        segLens.push(totalLen);
      }
      totalLen = Math.max(totalLen, 1e-3);
      for (var k = 1; k < pts2d.length - 1; k++) {
        var frac = segLens[k] / totalLen;
        var wy = baseArchY + Math.sin(Math.PI * frac) * archExtra;
        ctrlPts.push(new THREE.Vector3(toWX(pts2d[k].x_mm), wy, toWZ(pts2d[k].y_mm)));
      }
    }
    ctrlPts.push(new THREE.Vector3(x1, exitTopY, z1));
    ctrlPts.push(new THREE.Vector3(x1, housingTopY - 0.12, z1));

    var curve = new THREE.CatmullRomCurve3(ctrlPts, false, "centripetal", 0.5);
    var wireR = Math.max(0.42, (w.diameter_mm || 0.7) * 0.52);
    var segCount = Math.max(16, Math.min(120, Math.round(curve.getLength() * 2.8)));
    var tubeGeo = new THREE.TubeGeometry(curve, segCount, wireR, 10, false);
    var wireMesh = new THREE.Mesh(tubeGeo, wireMat);
    wireMesh.userData = { pickKind: "wire", wireId: w.id };
    grp.add(wireMesh);
    pickableWireMeshes.push(wireMesh);
    return wireMat;
  }

  function buildWireObject(w) {
    var pts2d = w.points_mm || [];
    if (pts2d.length < 2) return null;
    var grp = new THREE.Group();
    var r = Math.max(0.24, (w.diameter_mm || 0.6) * 0.5);
    var stack = w.stack_order || 0;
    var path3d = [];
    var mat;
    var wireMats = [];

    if (w.kind === "bottom_bare") {
      // High-brightness silver-white metallic bare trace + subtle dark contact shadow line under board
      var wy = -HALF_T - r - 0.14;
      for (var i = 0; i < pts2d.length; i++) path3d.push([toWX(pts2d[i].x_mm), wy, toWZ(pts2d[i].y_mm)]);
      var isBridge = w.spec === "solder_bridge";
      mat = new THREE.MeshStandardMaterial({
        color: isBridge ? 0xf8fafc : 0xf1f5f9,
        metalness: 0.72,
        roughness: 0.24,
        emissive: new THREE.Color(0x475569),
        emissiveIntensity: 0.28
      });
      mat.userData = { baseEmissive: mat.emissive.clone(), baseEmissiveIntensity: mat.emissiveIntensity };
      wireMats.push(mat);
      var tubeGeo = buildRoundedTubeGeometry(path3d, Math.max(0.32, r), 10);
      if (tubeGeo) {
        var mesh = new THREE.Mesh(tubeGeo, mat);
        mesh.userData = { pickKind: "wire", wireId: w.id };
        grp.add(mesh);
        pickableWireMeshes.push(mesh);
      }
      // Subtle dark contact shadow ribbon directly behind bare wire for crisp contrast on phenolic & FR-4
      var shadowPath = path3d.map(function (p) { return [p[0], -HALF_T - 0.04, p[2]]; });
      var shadowGeo = buildRoundedTubeGeometry(shadowPath, Math.max(0.46, r * 1.38), 6);
      if (shadowGeo) {
        var sMesh = new THREE.Mesh(shadowGeo, shadowStripMat);
        sMesh.scale.y = 0.08;
        sMesh.position.y = -HALF_T * (1 - 0.08) - 0.03;
        grp.add(sMesh);
      }
    } else if (w.kind === "bottom_bent_lead") {
      // High-contrast bright ice-blue silver metallic bent lead (instantly distinct from bare solder)
      var wy = -HALF_T - r - 0.22;
      path3d.push([toWX(pts2d[0].x_mm), -HALF_T + 0.2, toWZ(pts2d[0].y_mm)]);
      for (var i = 0; i < pts2d.length; i++) path3d.push([toWX(pts2d[i].x_mm), wy, toWZ(pts2d[i].y_mm)]);
      var last = pts2d[pts2d.length - 1];
      path3d.push([toWX(last.x_mm), -HALF_T + 0.1, toWZ(last.y_mm)]);
      mat = new THREE.MeshStandardMaterial({
        color: 0x7dd3fc,
        metalness: 0.74,
        roughness: 0.22,
        emissive: new THREE.Color(0x0284c7),
        emissiveIntensity: 0.24
      });
      mat.userData = { baseEmissive: mat.emissive.clone(), baseEmissiveIntensity: mat.emissiveIntensity };
      wireMats.push(mat);
      var tubeGeo = buildRoundedTubeGeometry(path3d, Math.max(0.30, r), 10);
      if (tubeGeo) {
        var mesh = new THREE.Mesh(tubeGeo, mat);
        mesh.userData = { pickKind: "wire", wireId: w.id };
        grp.add(mesh);
        pickableWireMeshes.push(mesh);
      }
    } else if (w.kind === "top_insulated") {
      if (classifyTopJumperStyle(pts2d, PITCH) === "top_dupont") {
        mat = buildTopDupontJumper(grp, w, pts2d, stack, wireMats);
      } else {
        var archY = HALF_T + 0.88 + r + stack * (w.diameter_mm + 0.55);
        var first = pts2d[0], last = pts2d[pts2d.length - 1];
        addCylY(grp, toWX(first.x_mm), toWZ(first.y_mm), -HALF_T - 0.5, archY, r * 0.52, r * 0.52, 8, MAT_SILVER);
        addCylY(grp, toWX(last.x_mm), toWZ(last.y_mm), -HALF_T - 0.5, archY, r * 0.52, r * 0.52, 8, MAT_SILVER);
        path3d.push([toWX(first.x_mm), HALF_T + 0.35, toWZ(first.y_mm)]);
        for (var i = 0; i < pts2d.length; i++) path3d.push([toWX(pts2d[i].x_mm), archY, toWZ(pts2d[i].y_mm)]);
        path3d.push([toWX(last.x_mm), HALF_T + 0.35, toWZ(last.y_mm)]);
        var colHex = getNetHexColor(w.net_id, false);
        mat = new THREE.MeshStandardMaterial({
          color: colHex, roughness: 0.36, metalness: 0.06,
          emissive: new THREE.Color(colHex), emissiveIntensity: 0.08
        });
        mat.userData = { baseEmissive: mat.emissive.clone(), baseEmissiveIntensity: mat.emissiveIntensity };
        wireMats.push(mat);
        var tubeGeo = buildRoundedTubeGeometry(path3d, Math.max(0.42, r), 10);
        if (tubeGeo) {
          var mesh = new THREE.Mesh(tubeGeo, mat);
          mesh.userData = { pickKind: "wire", wireId: w.id };
          grp.add(mesh);
          pickableWireMeshes.push(mesh);
        }
      }
    } else {
      // bottom_insulated: Dupont flying jumper wire with matte-black housings + softly arched insulated cord
      mat = buildDupontJumper(grp, w, pts2d, stack, wireMats);
    }

    wiresRoot.add(grp);
    return {
      id: w.id,
      kind: w.kind,
      netId: w.net_id,
      stepIndex: w.step_index || 0,
      data: w,
      group: grp,
      material: mat,
      materials: wireMats,
      baseEmissive: mat.emissive.clone(),
      baseEmissiveIntensity: mat.emissiveIntensity || 0
    };
  }

  (SCENE.wires || []).forEach(function (w) {
    var obj = buildWireObject(w);
    if (obj) wireObjects.push(obj);
  });

  // =========================================================================
  // 3D Solder Fillets & Net Pad Highlight Rings
  // =========================================================================
  var solderRoot = new THREE.Group();
  scene.add(solderRoot);
  var netPadRings = {};
  var highlightRingMat = new THREE.MeshStandardMaterial({
    color: 0x22d3ee, emissive: 0x06b6d4, emissiveIntensity: 0.9,
    roughness: 0.2, metalness: 0.1
  });

  (SCENE.solder_joints || []).forEach(function (sj) {
    var x = toWX(sj.x_mm), z = toWZ(sj.y_mm);
    var rBase = Math.min(BOARD.pad_outer_diameter_mm * 0.54, Math.max(0.68, sj.fillet_radius_mm || 0.78));
    var h = sj.is_critical ? 0.92 : 0.68;
    addCylY(solderRoot, x, z, -HALF_T - h, -HALF_T - 0.01, rBase * 0.40, rBase, 14, sj.is_critical ? MAT_CRIT : MAT_TIN);

    (sj.net_ids || []).forEach(function (nid) {
      if (!netPadRings[nid]) {
        netPadRings[nid] = new THREE.Group();
        netPadRings[nid].visible = false;
        scene.add(netPadRings[nid]);
      }
      addCylY(netPadRings[nid], x, z, -HALF_T - h - 0.14, -HALF_T + 0.02, rBase * 0.56, rBase * 1.2, 14, highlightRingMat);
      addCylY(netPadRings[nid], x, z, HALF_T + 0.02, HALF_T + 0.24, rBase * 1.15, rBase * 1.05, 14, highlightRingMat);
    });
  });

  // =========================================================================
  // 3D DRC Risk Markers (ONLY error / warning / confirm_required; NEVER info!)
  // =========================================================================
  var drcRoot = new THREE.Group();
  scene.add(drcRoot);
  var drcErrMat = new THREE.MeshStandardMaterial({ color: 0xef4444, emissive: 0xdc2626, emissiveIntensity: 0.65, roughness: 0.3 });
  var drcWarnMat = new THREE.MeshStandardMaterial({ color: 0xf59e0b, emissive: 0xd97706, emissiveIntensity: 0.55, roughness: 0.3 });

  riskDrcMarkers.forEach(function (m) {
    var mat = m.severity === "error" ? drcErrMat : drcWarnMat;
    (m.coords_mm || []).forEach(function (pt) {
      var x = toWX(pt.x_mm), z = toWZ(pt.y_mm);
      addCylY(drcRoot, x, z, HALF_T + 0.35, HALF_T + 3.4, 0.10, 0.85, 12, mat);
      addCylY(drcRoot, x, z, -HALF_T - 2.9, -HALF_T - 0.35, 0.80, 0.10, 12, mat);
    });
  });

  // =========================================================================
  // X-Ray Transparency Sync (Topbar One-Click Toggle + Dual Sliders + Glassy PBR)
  // =========================================================================
  function applyXrayAlpha(alpha) {
    state.xrayAlpha = Math.max(0.15, Math.min(1.0, alpha));
    var pct = Math.round(state.xrayAlpha * 100);
    var isXray = state.xrayAlpha < 0.99;

    document.getElementById("topbar-xray-slider").value = String(pct);
    document.getElementById("topbar-xray-val").textContent = pct + "%";
    document.getElementById("xray-slider").value = String(pct);
    document.getElementById("xray-val").textContent = pct + "%";
    document.getElementById("btn-xray-toggle").classList.toggle("active", isXray);

    [boardTopMat, boardBotMat, boardEdgeMat].forEach(function (m) {
      m.transparent = isXray;
      m.opacity = state.xrayAlpha;
      m.depthWrite = !isXray;
      m.roughness = isXray ? 0.18 : (m === boardEdgeMat ? 0.72 : 0.42);
      m.needsUpdate = true;
    });
    boardGroup.renderOrder = isXray ? 10 : 0;
    shadowStripMat.visible = !isXray;
  }

  // =========================================================================
  // Raycaster Picking (Single Click = Inspect/Highlight, Double Click = Focus)
  // =========================================================================
  var raycaster = new THREE.Raycaster();
  var pointerNdc = new THREE.Vector2();
  var pointerDown = { x: 0, y: 0, active: false };

  function pickAtClientPos(clientX, clientY) {
    var rect = glCanvas.getBoundingClientRect();
    pointerNdc.x = ((clientX - rect.left) / rect.width) * 2 - 1;
    pointerNdc.y = -((clientY - rect.top) / rect.height) * 2 + 1;
    raycaster.setFromCamera(pointerNdc, camera);

    var candidates = [];
    if (state.layers.components) {
      for (var i = 0; i < pickableComponentMeshes.length; i++) {
        var m = pickableComponentMeshes[i];
        if (m.parent && m.parent.visible) candidates.push(m);
      }
    }
    for (var i = 0; i < pickableWireMeshes.length; i++) {
      var wm = pickableWireMeshes[i];
      if (wm.parent && wm.parent.visible) candidates.push(wm);
    }
    var hits = raycaster.intersectObjects(candidates, false);
    return hits.length ? hits[0] : null;
  }

  glCanvas.addEventListener("pointerdown", function (e) {
    if (e.button === 0 && !e.shiftKey && !e.ctrlKey) {
      pointerDown = { x: e.clientX, y: e.clientY, active: true };
    } else {
      pointerDown.active = false;
    }
  });
  glCanvas.addEventListener("pointerup", function (e) {
    if (!pointerDown.active) return;
    pointerDown.active = false;
    if (Math.hypot(e.clientX - pointerDown.x, e.clientY - pointerDown.y) > 5) return;

    var hit = pickAtClientPos(e.clientX, e.clientY);
    if (!hit) {
      state.selectedRefdes = null;
      state.selectedWireId = null;
      state.highlightedNet = null;
    } else if (hit.object.userData.pickKind === "comp") {
      var ref = hit.object.userData.refdes;
      state.selectedRefdes = ref;
      state.selectedWireId = null;
      var obj = componentObjects.find(function (o) { return o.refdes === ref; });
      var firstNet = obj ? (obj.data.pins || []).find(function (p) { return p.net_id; }) : null;
      state.highlightedNet = firstNet ? firstNet.net_id : null;
      setDrawerOpen(true);
      switchDrawerTab("controls");
    } else if (hit.object.userData.pickKind === "wire") {
      var wid = hit.object.userData.wireId;
      var wObj = wireObjects.find(function (o) { return o.id === wid; });
      state.selectedRefdes = null;
      state.selectedWireId = wid;
      state.highlightedNet = wObj ? wObj.netId : null;
      setDrawerOpen(true);
      switchDrawerTab("controls");
    }
    updateInspector();
    renderNetList(document.getElementById("search-nets").value);
    renderPartList(document.getElementById("search-parts").value);
  });

  // Double-click any component to smoothly focus & center it (capture phase beats ArcballControls default dblclick)
  glCanvas.addEventListener("dblclick", function (e) {
    var hit = pickAtClientPos(e.clientX, e.clientY);
    if (!hit || hit.object.userData.pickKind !== "comp") return;
    e.stopImmediatePropagation();
    e.preventDefault();
    var ref = hit.object.userData.refdes;
    var obj = componentObjects.find(function (o) { return o.refdes === ref; });
    if (!obj) return;
    var size = new THREE.Vector3();
    obj.bbox.getSize(size);
    var radius = Math.max(size.length() * 0.5, 6.0);
    var curDir = new THREE.Vector3().subVectors(camera.position, controls.target);
    if (curDir.lengthSq() < 1e-4) curDir.set(0.4, 0.7, 0.6);
    curDir.normalize();
    var targetPos = obj.center.clone().addScaledVector(curDir, Math.max(22, radius * 3.4));
    animateCameraTo(targetPos, obj.center, camera.up.clone(), 340);
  }, true);

  // =========================================================================
  // Toolbar, Drawer & Step Player Event Wiring
  // =========================================================================
  document.querySelectorAll("[data-view]").forEach(function (btn) {
    btn.addEventListener("click", function () { setPresetView(btn.getAttribute("data-view"), false); });
  });

  document.getElementById("btn-xray-toggle").addEventListener("click", function () {
    applyXrayAlpha(state.xrayAlpha < 0.99 ? 1.0 : 0.22);
  });
  document.getElementById("topbar-xray-slider").addEventListener("input", function (e) {
    applyXrayAlpha((parseInt(e.target.value, 10) || 100) / 100);
  });
  document.getElementById("xray-slider").addEventListener("input", function (e) {
    applyXrayAlpha((parseInt(e.target.value, 10) || 100) / 100);
  });

  document.querySelectorAll("[data-rot-speed]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var spd = parseFloat(btn.getAttribute("data-rot-speed"));
      if (!isNaN(spd) && spd > 0) {
        controls.rotateSpeed = spd;
      }
      document.querySelectorAll("[data-rot-speed]").forEach(function (b) {
        b.classList.toggle("active", b === btn);
      });
    });
  });

  document.getElementById("btn-theme-phenolic").addEventListener("click", function () {
    rebuildBoardTheme("phenolic");
    document.getElementById("btn-theme-phenolic").classList.add("active");
    document.getElementById("btn-theme-fr4").classList.remove("active");
  });
  document.getElementById("btn-theme-fr4").addEventListener("click", function () {
    rebuildBoardTheme("fr4");
    document.getElementById("btn-theme-fr4").classList.add("active");
    document.getElementById("btn-theme-phenolic").classList.remove("active");
  });

  document.querySelectorAll("[data-layer]").forEach(function (chk) {
    chk.addEventListener("change", function () {
      state.layers[chk.getAttribute("data-layer")] = chk.checked;
    });
  });

  document.getElementById("btn-clear-sel").addEventListener("click", function () {
    state.selectedRefdes = null;
    state.selectedWireId = null;
    state.highlightedNet = null;
    updateInspector();
    renderNetList(document.getElementById("search-nets").value);
    renderPartList(document.getElementById("search-parts").value);
  });

  document.getElementById("net-list").addEventListener("click", function (e) {
    var item = e.target.closest("[data-net]");
    if (!item) return;
    state.highlightedNet = item.getAttribute("data-net");
    state.selectedRefdes = null;
    state.selectedWireId = null;
    updateInspector();
    renderNetList(document.getElementById("search-nets").value);
  });

  document.getElementById("part-list").addEventListener("click", function (e) {
    var item = e.target.closest("[data-refdes]");
    if (!item) return;
    var ref = item.getAttribute("data-refdes");
    state.selectedRefdes = ref;
    state.selectedWireId = null;
    var obj = componentObjects.find(function (o) { return o.refdes === ref; });
    if (obj) {
      var firstNet = (obj.data.pins || []).find(function (p) { return p.net_id; });
      state.highlightedNet = firstNet ? firstNet.net_id : null;
      var curDir = new THREE.Vector3().subVectors(camera.position, controls.target).normalize();
      var dist = Math.max(26, Math.min(camera.position.distanceTo(controls.target), 65));
      animateCameraTo(obj.center.clone().addScaledVector(curDir, dist), obj.center, camera.up.clone(), 320);
    }
    updateInspector();
    renderPartList(document.getElementById("search-parts").value);
    switchDrawerTab("controls");
  });

  document.getElementById("inspector-box").addEventListener("click", function (e) {
    var lnk = e.target.closest(".pin-net-link");
    if (!lnk) return;
    e.preventDefault();
    state.highlightedNet = lnk.getAttribute("data-net");
    renderNetList(document.getElementById("search-nets").value);
  });

  document.getElementById("drc-list").addEventListener("click", function (e) {
    var item = e.target.closest("[data-drc-idx]");
    if (!item) return;
    var m = allDrcMarkers[parseInt(item.getAttribute("data-drc-idx"), 10)];
    if (!m) return;
    if (m.coords_mm && m.coords_mm.length) {
      var pt = new THREE.Vector3(toWX(m.coords_mm[0].x_mm), 0, toWZ(m.coords_mm[0].y_mm));
      var curDir = new THREE.Vector3().subVectors(camera.position, controls.target).normalize();
      animateCameraTo(pt.clone().addScaledVector(curDir, 42), pt, camera.up.clone(), 320);
    }
    if (m.involved_nets && m.involved_nets.length) {
      state.highlightedNet = m.involved_nets[0];
    }
  });

  // Step Player Controls
  document.getElementById("btn-mode-all").addEventListener("click", function () { state.stepMode = false; updateStepUI(); });
  document.getElementById("btn-mode-step").addEventListener("click", function () { state.stepMode = true; updateStepUI(); });
  document.getElementById("btn-step-prev").addEventListener("click", function () {
    state.stepMode = true;
    state.currentStep = Math.max(0, state.currentStep - 1);
    updateStepUI();
  });
  document.getElementById("btn-step-next").addEventListener("click", function () {
    var steps = SCENE.steps || [];
    state.stepMode = true;
    state.currentStep = Math.min(Math.max(0, steps.length - 1), state.currentStep + 1);
    updateStepUI();
  });
  document.getElementById("step-slider").addEventListener("input", function (e) {
    state.stepMode = true;
    state.currentStep = parseInt(e.target.value, 10) || 0;
    updateStepUI();
  });
  document.getElementById("btn-snap-step-side").addEventListener("click", function () {
    var st = (SCENE.steps || [])[state.currentStep];
    if (!st) return;
    setPresetView(st.view_side === "bottom_mirror" ? "back" : "top", false);
  });

  // =========================================================================
  // Resize, 2D RefDes Labels Overlay & Render Loop
  // =========================================================================
  function resize() {
    var vw = window.innerWidth, vh = window.innerHeight;
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    renderer.setPixelRatio(dpr);
    renderer.setSize(vw, vh, false);
    camera.aspect = vw / Math.max(1, vh);
    camera.updateProjectionMatrix();
    var lw = Math.floor(vw * dpr), lh = Math.floor(vh * dpr);
    if (labelCanvas.width !== lw || labelCanvas.height !== lh) {
      labelCanvas.width = lw;
      labelCanvas.height = lh;
    }
    syncDrawerPosition();
  }
  window.addEventListener("resize", resize);
  resize();
  setPresetView("persp", true);

  var projVec = new THREE.Vector3();
  var cyanAccent = new THREE.Color(0x22d3ee);
  var amberAccent = new THREE.Color(0xfbbf24);
  var blackCol = new THREE.Color(0x000000);

  function renderLabels() {
    var w = labelCanvas.width, h = labelCanvas.height;
    labelCtx.clearRect(0, 0, w, h);
    if (!state.layers.labels || !state.layers.components) return;
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    labelCtx.font = "bold " + Math.round(11 * dpr) + "px monospace";
    labelCtx.textAlign = "center";
    labelCtx.textBaseline = "middle";

    for (var i = 0; i < componentObjects.length; i++) {
      var obj = componentObjects[i];
      if (!obj.group.visible) continue;
      projVec.copy(obj.labelPos).project(camera);
      if (projVec.z > 1 || projVec.z < -1 || projVec.x < -1.04 || projVec.x > 1.04 || projVec.y < -1.04 || projVec.y > 1.04) continue;
      var sx = (projVec.x * 0.5 + 0.5) * w;
      var sy = (0.5 - projVec.y * 0.5) * h;
      var isSel = state.selectedRefdes === obj.refdes || (state.stepMode && obj.stepIndex === state.currentStep);
      var txt = obj.refdes;
      var tw = labelCtx.measureText(txt).width + 8 * dpr;
      var th = 16 * dpr;
      labelCtx.fillStyle = isSel ? "rgba(2, 132, 199, 0.92)" : "rgba(11, 16, 23, 0.78)";
      labelCtx.strokeStyle = isSel ? "#7dd3fc" : "rgba(148, 163, 184, 0.45)";
      labelCtx.lineWidth = dpr;
      labelCtx.beginPath();
      labelCtx.rect(sx - tw * 0.5, sy - th * 0.5, tw, th);
      labelCtx.fill();
      labelCtx.stroke();
      labelCtx.fillStyle = "#f8fafc";
      labelCtx.fillText(txt, sx, sy + 0.5 * dpr);
    }
  }

  function animate(now) {
    requestAnimationFrame(animate);

    if (camAnim) {
      var u = Math.min(1, (now - camAnim.start) / camAnim.dur);
      var ease = 1 - Math.pow(1 - u, 3);
      var tgt = new THREE.Vector3().lerpVectors(camAnim.t0, camAnim.t1, ease);
      var dist = camAnim.r0 + (camAnim.r1 - camAnim.r0) * ease;
      var dir = camAnim.d0.clone().applyAxisAngle(camAnim.axis, camAnim.angle * ease).normalize();
      var pos = tgt.clone().addScaledVector(dir, dist);
      var up = new THREE.Vector3().lerpVectors(camAnim.up0, camAnim.up1, ease);
      if (up.lengthSq() < 1e-6 || Math.abs(up.clone().normalize().dot(dir)) > 0.999) {
        up.copy(camAnim.axis);
        if (Math.abs(up.dot(dir)) > 0.999) up.set(0, 1, 0);
      }
      up.normalize();
      camera.position.copy(pos);
      camera.up.copy(up);
      camera.lookAt(tgt);
      camera.updateMatrix();
      controls.target.copy(tgt);
      if (u >= 1) {
        var finalPos = camAnim.p1, finalTgt = camAnim.t1, finalUp = camAnim.up1;
        camAnim = null;
        applyCameraExact(finalPos, finalTgt, finalUp);
      }
    }

    var pulse = 0.55 + 0.45 * Math.sin(now * 0.0055);
    var xrayBoost = state.xrayAlpha < 0.99 ? 0.26 : 0.0;

    // Update Component Visibility & Selection/Step Highlight
    for (var i = 0; i < componentObjects.length; i++) {
      var obj = componentObjects[i];
      var vis = state.layers.components && (!state.stepMode || obj.stepIndex <= state.currentStep);
      obj.group.visible = vis;
      if (!vis) continue;
      var isSel = state.selectedRefdes === obj.refdes;
      var isNewStep = state.stepMode && obj.stepIndex === state.currentStep;
      var sharesNet = state.highlightedNet && obj.nets[state.highlightedNet];

      for (var k = 0; k < obj.materials.length; k++) {
        var m = obj.materials[k];
        var ud = m.userData;
        if (isSel) {
          m.emissive.copy(cyanAccent);
          m.emissiveIntensity = 0.42 + 0.25 * pulse;
        } else if (isNewStep) {
          m.emissive.copy(amberAccent);
          m.emissiveIntensity = 0.35 + 0.25 * pulse;
        } else if (sharesNet) {
          m.emissive.copy(cyanAccent);
          m.emissiveIntensity = 0.22;
        } else {
          m.emissive.copy(ud && ud.baseEmissive ? ud.baseEmissive : blackCol);
          m.emissiveIntensity = ud && ud.baseEmissiveIntensity != null ? ud.baseEmissiveIntensity : 0;
        }
      }
    }

    // Update Wire Visibility & Net/Step/X-Ray Glow
    for (var i = 0; i < wireObjects.length; i++) {
      var w = wireObjects[i];
      var vis = Boolean(state.layers[w.kind]) && (!state.stepMode || w.stepIndex <= state.currentStep);
      w.group.visible = vis;
      if (!vis) continue;
      var isNetHit = state.highlightedNet && w.netId === state.highlightedNet;
      var isSelW = state.selectedWireId === w.id;
      var isNewStep = state.stepMode && w.stepIndex === state.currentStep;
      var mats = w.materials || [w.material];

      for (var mk = 0; mk < mats.length; mk++) {
        var wm = mats[mk];
        var wud = wm.userData;
        var isShell = w.kind === "bottom_insulated" && mk === 0 && mats.length > 1;
        if (isNetHit || isSelW) {
          wm.emissive.copy(cyanAccent);
          wm.emissiveIntensity = isShell ? (0.28 + 0.16 * pulse) : (0.65 + 0.35 * pulse);
        } else if (isNewStep) {
          wm.emissive.copy(amberAccent);
          wm.emissiveIntensity = isShell ? (0.24 + 0.14 * pulse) : (0.55 + 0.30 * pulse);
        } else {
          wm.emissive.copy(wud && wud.baseEmissive ? wud.baseEmissive : w.baseEmissive);
          var baseInt = (wud && wud.baseEmissiveIntensity != null) ? wud.baseEmissiveIntensity : w.baseEmissiveIntensity;
          wm.emissiveIntensity = baseInt + (isShell ? xrayBoost * 0.35 : xrayBoost);
        }
      }
    }

    // Update Solder Joints, Net Pad Highlights & Risk-Only DRC Markers
    solderRoot.visible = state.layers.solder_joints;
    Object.keys(netPadRings).forEach(function (nid) {
      netPadRings[nid].visible = state.layers.solder_joints && state.highlightedNet === nid;
    });
    highlightRingMat.emissiveIntensity = 0.65 + 0.45 * pulse;
    drcRoot.visible = state.layers.drc_markers;

    renderer.render(scene, camera);
    renderLabels();
  }

  requestAnimationFrame(animate);
})();
</script>
</body>
</html>
"""


def render_scene_3d_html(scene_data: dict[str, Any]) -> str:
    """Render an offline single-file interactive Three.js 3D HTML viewer from scene data."""
    meta = scene_data.get("meta") or {}
    raw_title = f"PerfPilot 3D — {meta.get('name') or meta.get('project_id') or 'Board'}"
    safe_title = html.escape(str(raw_title), quote=True)
    safe_json = _safe_embed_json(scene_data)
    bundle_js = _load_three_bundle_js()
    return (
        _HTML_TEMPLATE.replace("__TITLE__", safe_title)
        .replace("__SCENE_JSON__", safe_json)
        .replace("__THREE_BUNDLE_JS__", bundle_js)
    )


def render_3d_viewer_html(
    project: ProjectDocument,
    candidate: LayoutCandidate,
    guide: SolderingGuide,
) -> str:
    """Build 3D scene data and render the offline single-file interactive 3D HTML viewer."""
    scene_data = build_scene_3d_data(project, candidate, guide)
    return render_scene_3d_html(scene_data)
