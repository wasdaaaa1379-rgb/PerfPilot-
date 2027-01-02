/* PerfPilot 本地可视化工作台前端脚本（原生零外链 JS） */
(function () {
  "use strict";

  const appState = {
    state: null,
    workspaceProjects: [],
    activeTab: "import",
    previewMode: "front", // "front" | "back" | "3d"
    editMode: false,
    activeTool: "component", // "component" | "delete_route" | "draw_route"
    routeDraftPoints: [],
    routeDraftNetId: "",
    routeDraftType: "bottom_bare:tinned_copper_wire",
    showRatsnest: true,
    selectedRefdes: null,
    editBusy: false,
    svgCache: null,       // { view, candidate_id, svg, coord_mapping, diagnostic_only, diagnostic_reason }
    previewLoadedKey: null,
    previewInFlightKey: null,
    previewRequestSeq: 0,
    zoom: 1.0,
    drcFilter: "all",
    activeHighlight: null // { label, color, frontCoords, backCoords, gridLabels, sourceKey }
  };

  function $(id) {
    return document.getElementById(id);
  }

  function escapeHtml(text) {
    return String(text == null ? "" : text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showBanner(message, kind) {
    const el = $("global-banner");
    const txt = $("global-banner-text");
    el.className = "global-banner " + (kind === "error" ? "is-error" : kind === "ok" ? "is-ok" : "is-info");
    txt.textContent = message;
  }

  function hideBanner() {
    $("global-banner").classList.add("hidden");
  }

  function getEditEpoch() {
    if (
      appState.state &&
      appState.state.edit_session &&
      typeof appState.state.edit_session.edit_epoch === "number"
    ) {
      return appState.state.edit_session.edit_epoch;
    }
    return null;
  }

  function isEditableTarget(el) {
    if (!el) return false;
    const tag = (el.tagName || "").toUpperCase();
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
    return !!el.isContentEditable;
  }

  function canonicalSwapKey(swapMap) {
    if (!swapMap || typeof swapMap !== "object") return "{}";
    const keys = Object.keys(swapMap).filter(function (k) {
      return swapMap[k] !== k;
    }).sort();
    const norm = {};
    keys.forEach(function (k) { norm[k] = swapMap[k]; });
    return JSON.stringify(norm);
  }

  function formatPinSwapLabel(swapMap) {
    if (!swapMap || typeof swapMap !== "object") return "默认脚序";
    const keys = Object.keys(swapMap).filter(function (k) {
      return swapMap[k] !== k;
    });
    if (!keys.length) return "默认脚序";
    keys.sort(function (a, b) {
      const na = Number(a);
      const nb = Number(b);
      if (!isNaN(na) && !isNaN(nb)) return na - nb;
      return a < b ? -1 : a > b ? 1 : 0;
    });
    return keys.map(function (k) { return k + "→" + swapMap[k]; }).join(", ");
  }

  async function handleApiError(prefix, err) {
    const msg = (err && err.message) ? err.message : "未知错误";
    if (err && err.status === 409) {
      showBanner(prefix + "（编辑代际冲突 409，正在同步最新状态）: " + msg, "error");
      try {
        await refreshState();
      } catch (_syncErr) {
        // Ignore secondary sync failure
      }
      return;
    }
    showBanner(prefix + ": " + msg, "error");
  }

  async function apiJson(url, options) {
    const resp = await fetch(url, options);
    const text = await resp.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch (_err) {
      data = { error: text || ("HTTP " + resp.status) };
    }
    if (!resp.ok) {
      const err = new Error(data.error || ("请求失败 (HTTP " + resp.status + ")"));
      err.status = resp.status;
      err.payload = data;
      throw err;
    }
    return data;
  }

  function setActiveTab(tabName) {
    appState.activeTab = tabName;
    document.querySelectorAll(".nav-item").forEach(function (btn) {
      btn.classList.toggle("active", btn.dataset.tab === tabName);
    });
    document.querySelectorAll(".tab-panel").forEach(function (panel) {
      panel.classList.toggle("active", panel.id === "tab-" + tabName);
    });
    if (tabName === "preview" && appState.state && appState.state.active_candidate_id) {
      refreshPreview();
    }
  }

  async function loadWorkspaceProjects() {
    try {
      const res = await apiJson("/api/workspace/projects");
      appState.workspaceProjects = res.projects || [];
      renderWorkspaceProjects();
    } catch (err) {
      $("ws-project-info").textContent = "读取工作区工程列表失败: " + err.message;
    }
  }

  function renderWorkspaceProjects() {
    const sel = $("ws-project-select");
    const info = $("ws-project-info");
    sel.innerHTML = "";
    if (!appState.workspaceProjects.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "（projects/ 目录下暂无 .perfproj.json 文件）";
      sel.appendChild(opt);
      info.textContent = "可先在左侧导入网表，再保存到 projects/ 目录。";
      return;
    }
    appState.workspaceProjects.forEach(function (p) {
      const opt = document.createElement("option");
      opt.value = p.rel_path;
      opt.textContent = p.filename + " — " + (p.name || p.project_id) + " (rev " + (p.revision || "?") + ")";
      sel.appendChild(opt);
    });
    updateSelectedWorkspaceInfo();
  }

  function updateSelectedWorkspaceInfo() {
    const sel = $("ws-project-select");
    const info = $("ws-project-info");
    const item = appState.workspaceProjects.find(function (p) { return p.rel_path === sel.value; });
    if (!item) {
      info.textContent = "请选择要打开的工作区工程。";
      return;
    }
    if (!item.valid) {
      info.textContent = "文件解析异常: " + (item.error || "未知错误");
      return;
    }
    info.textContent =
      "路径: " + item.rel_path +
      " | 板型: " + (item.board_preset || "自定义") +
      " | 器件: " + item.components_count +
      " | 网络: " + item.nets_count +
      " | 候选方案: " + item.candidates_count;
  }

  async function refreshState() {
    const state = await apiJson("/api/state");
    applyState(state);
  }

  function invalidatePreviewCacheKeepMode() {
    appState.svgCache = null;
    appState.previewLoadedKey = null;
    appState.previewInFlightKey = null;
    appState.previewRequestSeq += 1;
    $("viewer-3d-frame").srcdoc = "";
    $("viewer-3d-frame").classList.add("hidden");
    $("viewer-3d-error").classList.add("hidden");
    $("viewer-3d-error").textContent = "";
    const fb = $("edit-drag-feedback");
    if (fb) {
      fb.classList.add("hidden");
      fb.textContent = "";
    }
  }

  function resetPreviewState() {
    invalidatePreviewCacheKeepMode();
    appState.activeHighlight = null;
    appState.selectedRefdes = null;
    appState.routeDraftPoints = [];
    appState.previewMode = "front";
    $("btn-view-front").classList.add("active");
    $("btn-view-back").classList.remove("active");
    $("btn-view-3d").classList.remove("active");
    $("svg-canvas-holder").innerHTML = "";
    $("viewer-3d-wrap").classList.add("hidden");
    $("svg-viewport").classList.remove("hidden");
    $("diagnostic-banner").classList.add("hidden");
    $("diagnostic-banner").textContent = "";
    $("highlight-info-bar").classList.add("hidden");
    $("highlight-info-bar").textContent = "";
  }

  function buildComponentHighlight(pl) {
    return {
      sourceKey: "comp:" + pl.refdes,
      label: "器件定位: " + pl.refdes + (pl.value ? (" (" + pl.value + ")") : "") + " | 旋转 " + pl.rotation + "°",
      color: "#0284c7",
      frontCoords: (pl.pins || []).map(function (p) {
        return { x_mm: p.front_mm.x_mm, y_mm: p.front_mm.y_mm, grid_label: p.grid_label };
      }),
      backCoords: (pl.pins || []).map(function (p) {
        return { x_mm: p.back_mm.x_mm, y_mm: p.back_mm.y_mm, grid_label: p.grid_label };
      }),
      gridLabels: (pl.pins || []).map(function (p) { return p.grid_label; })
    };
  }

  function applyState(state, opts) {
    const prevState = appState.state;
    const prevProjId = prevState && prevState.project ? prevState.project.project_id : null;
    const prevCandId = prevState ? prevState.active_candidate_id : null;
    const prevHash = prevState && prevState.active_drc ? prevState.active_drc.candidate_content_hash : null;
    const prevEpoch = prevState && prevState.edit_session ? prevState.edit_session.edit_epoch : null;

    const nextProjId = state && state.project ? state.project.project_id : null;
    const nextCandId = state ? state.active_candidate_id : null;
    const nextHash = state && state.active_drc ? state.active_drc.candidate_content_hash : null;
    const nextEpoch = state && state.edit_session ? state.edit_session.edit_epoch : null;

    if (prevProjId !== nextProjId || !nextCandId || (opts && opts.resetMode)) {
      resetPreviewState();
    } else if (prevCandId !== nextCandId || prevHash !== nextHash || prevEpoch !== nextEpoch) {
      invalidatePreviewCacheKeepMode();
    }

    appState.state = state;

    const overlays = (state && state.placements_overlay) || [];
    if (appState.selectedRefdes) {
      const stillExists = overlays.find(function (p) { return p.refdes === appState.selectedRefdes; });
      if (!stillExists) {
        appState.selectedRefdes = null;
      } else if (appState.activeHighlight && appState.activeHighlight.sourceKey === "comp:" + stillExists.refdes) {
        appState.activeHighlight = buildComponentHighlight(stillExists);
      }
    }

    renderTopbar(state);
    renderOptions(state);
    renderReviewTab(state);
    renderSolveTab(state);
    renderPreviewSide(state);
    renderExportTab(state);

    if (appState.activeTab === "preview" && state && state.active_candidate_id) {
      refreshPreview();
    }
  }

  function renderTopbar(state) {
    const nameEl = $("hdr-project-name");
    const subEl = $("hdr-project-sub");
    const gateBadge = $("badge-gate");
    const drcBadge = $("badge-drc");
    const protoBadge = $("badge-proto");
    const dirtyBadge = $("badge-dirty");
    const quickSave = $("btn-quick-save");
    const quickExport = $("btn-quick-export");
    const navRev = $("nav-badge-review");
    const navDrc = $("nav-badge-drc");

    if (!state.has_project || !state.project) {
      nameEl.textContent = "未加载工程";
      subEl.textContent = "请先导入网表或打开 projects/ 中的工程";
      gateBadge.className = "badge badge-neutral";
      gateBadge.textContent = "门禁状态: 未加载";
      drcBadge.className = "badge badge-neutral";
      drcBadge.textContent = "实时 DRC: 无方案";
      protoBadge.className = "badge badge-neutral";
      protoBadge.textContent = "样机实焊: 未验证 (false)";
      dirtyBadge.classList.add("hidden");
      quickSave.disabled = true;
      quickExport.disabled = true;
      navRev.classList.add("hidden");
      navDrc.classList.add("hidden");
      return;
    }

    const proj = state.project;
    nameEl.textContent = proj.name + " (rev " + proj.revision + ")";
    subEl.textContent =
      "ID: " + proj.project_id +
      " | 板型: " + (proj.board_preset || "custom") + " (" + proj.board_cols + "×" + proj.board_rows + " 孔)" +
      (proj.saved_path ? (" | 已保存: " + proj.saved_path) : " | 未保存至磁盘");

    if (state.structural_errors && state.structural_errors.length > 0) {
      gateBadge.className = "badge badge-danger";
      gateBadge.textContent = "结构硬错误: " + state.structural_errors.length + " 项（不可跳过）";
      navRev.textContent = String(state.structural_errors.length);
      navRev.className = "nav-pill";
    } else if (!state.gate_passed) {
      gateBadge.className = "badge badge-warning";
      gateBadge.textContent = "待人工核对 (" + state.gate_blocking_reasons.length + " 项)";
      navRev.textContent = String(state.gate_blocking_reasons.length);
      navRev.className = "nav-pill is-warn";
    } else {
      gateBadge.className = "badge badge-ok";
      gateBadge.textContent = "核对门禁: 已就绪";
      navRev.classList.add("hidden");
    }

    if (state.active_drc) {
      const d = state.active_drc;
      const errCnt = (d.violations || []).filter(function (v) { return v.severity === "error" || v.action_level === "blocking_error"; }).length;
      if (d.software_solderable) {
        drcBadge.className = d.solderability_status === "pass_clean" ? "badge badge-ok" : "badge badge-warning";
        drcBadge.textContent = "实时 DRC: " + d.solderability_status + (d.overall_score != null ? (" (" + d.overall_score + ")") : "");
      } else {
        drcBadge.className = "badge badge-danger";
        drcBadge.textContent = "实时 DRC: 阻断 (" + errCnt + " 项错误)";
      }
      if ((d.violations || []).length > 0) {
        navDrc.textContent = String(d.violations.length);
        navDrc.className = errCnt > 0 ? "nav-pill" : "nav-pill is-warn";
      } else {
        navDrc.classList.add("hidden");
      }
    } else {
      drcBadge.className = "badge badge-neutral";
      drcBadge.textContent = "实时 DRC: 未求解";
      navDrc.classList.add("hidden");
    }

    if (proj.prototype_verified) {
      protoBadge.className = "badge badge-ok";
      protoBadge.textContent = "样机实焊: 已验证 (true)";
    } else {
      protoBadge.className = "badge badge-neutral";
      protoBadge.textContent = "样机实焊: 未验证 (false)";
    }

    const isDirty = !!(state.edit_session && state.edit_session.dirty);
    dirtyBadge.classList.toggle("hidden", !isDirty);

    quickSave.disabled = false;
    quickExport.disabled = false;

    const saveInput = $("save-rel-path");
    if (!saveInput.value || proj.saved_path) {
      saveInput.value = proj.saved_path || ("projects/" + proj.project_id + ".perfproj.json");
    }
  }

  function renderOptions(state) {
    const impBoard = $("imp-board-preset");
    if (impBoard.options.length === 0 && state.board_presets) {
      state.board_presets.forEach(function (bp) {
        const opt = document.createElement("option");
        opt.value = bp.preset_id;
        opt.textContent = bp.label;
        if (bp.preset_id === "perf_5x7cm") opt.selected = true;
        impBoard.appendChild(opt);
      });
    }

    const stratSel = $("solve-strategy");
    if (stratSel.options.length === 0 && state.strategies) {
      state.strategies.forEach(function (st) {
        const opt = document.createElement("option");
        opt.value = st.id;
        opt.textContent = st.label + " — " + st.description;
        stratSel.appendChild(opt);
      });
    }
  }

  function renderReviewTab(state) {
    const emptyEl = $("review-empty");
    const bodyEl = $("review-body");
    if (!state.has_project) {
      emptyEl.classList.remove("hidden");
      bodyEl.classList.add("hidden");
      return;
    }
    emptyEl.classList.add("hidden");
    bodyEl.classList.remove("hidden");

    // Structural errors
    const sCard = $("structural-errors-card");
    const sList = $("structural-errors-list");
    if (state.structural_errors && state.structural_errors.length > 0) {
      sCard.classList.remove("hidden");
      sList.innerHTML = state.structural_errors.map(function (e) {
        return "<li>" + escapeHtml(e) + "</li>";
      }).join("");
    } else {
      sCard.classList.add("hidden");
      sList.innerHTML = "";
    }

    // Import warnings
    const wCard = $("import-warnings-card");
    const wList = $("import-warnings-list");
    if (state.import_warnings && state.import_warnings.length > 0) {
      wCard.classList.remove("hidden");
      wList.innerHTML = state.import_warnings.map(function (w) {
        return "<li>" + escapeHtml(w) + "</li>";
      }).join("");
    } else {
      wCard.classList.add("hidden");
      wList.innerHTML = "";
    }

    // Gate status
    const gCard = $("gate-status-card");
    const gTitle = $("gate-status-title");
    const gList = $("gate-blocking-list");
    if (state.gate_passed) {
      gCard.className = "alert-card alert-ok";
      gTitle.textContent = "人工核对门禁已通过：可以运行自动布局布线。";
      gList.innerHTML = "";
    } else {
      gCard.className = state.structural_errors.length > 0 ? "alert-card alert-danger" : "alert-card alert-warning";
      gTitle.textContent = "当前仍有 " + state.gate_blocking_reasons.length + " 项未满足求解门禁：";
      gList.innerHTML = state.gate_blocking_reasons.map(function (r) {
        return "<li>" + escapeHtml(r) + "</li>";
      }).join("");
    }

    // Uncertains
    const uContainer = $("uncertains-container");
    if (!state.uncertain_items || state.uncertain_items.length === 0) {
      uContainer.innerHTML = '<div class="muted-box">当前工程无待核对不确定项。</div>';
    } else {
      uContainer.innerHTML = "";
      state.uncertain_items.forEach(function (item) {
        const row = document.createElement("div");
        row.className = "uncertain-item" + (item.is_structural ? " is-structural" : item.resolved ? " is-resolved" : "");

        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.checked = !!item.resolved;
        cb.disabled = !item.can_confirm;
        if (item.can_confirm) {
          cb.addEventListener("change", function () {
            submitReview({
              action: "set_uncertain_resolved",
              item_id: item.item_id,
              resolved: cb.checked
            });
          });
        }

        const content = document.createElement("div");
        let kindTag = "";
        if (item.is_structural) {
          kindTag = '<span class="tag tag-danger">结构性硬错误（不可跳过）</span>';
        } else if (item.is_floating_supply) {
          kindTag = '<span class="tag tag-warning">单脚电源/地网（请到网络表确认外部供电点）</span>';
        } else {
          kindTag = '<span class="tag tag-info">可人工确认</span>';
        }
        content.innerHTML =
          "<div>" + kindTag + '<span class="tag tag-mono">' + escapeHtml(item.target_ref) + "</span>" +
          '<span class="muted-text">' + escapeHtml(item.item_id) + "</span></div>" +
          "<div>" + escapeHtml(item.message) + "</div>";

        row.appendChild(cb);
        row.appendChild(content);
        uContainer.appendChild(row);
      });
    }

    // Checklist (explicit 3 flags only, all_uncertains_resolved is read-only)
    const cl = state.verification_checklist || {};
    $("chk-power-nets").checked = !!cl.power_nets_checked;
    $("chk-ic-pins").checked = !!cl.ic_pins_checked;
    $("chk-polarity").checked = !!cl.polarity_checked;

    const uDot = $("chk-uncertains-indicator");
    const uSum = $("chk-uncertains-summary");
    const totalU = (state.uncertain_items || []).length;
    const resolvedU = (state.uncertain_items || []).filter(function (u) { return u.resolved; }).length;
    if (totalU === 0 || cl.all_uncertains_resolved) {
      uDot.className = "status-dot is-ok";
      uSum.textContent = "已处理 " + resolvedU + " / " + totalU + " 项（all_uncertains_resolved=" + Boolean(cl.all_uncertains_resolved) + "）。";
    } else {
      uDot.className = "status-dot is-warn";
      uSum.textContent = "尚有 " + (totalU - resolvedU) + " / " + totalU + " 项未解决（不可手动覆写）。";
    }

    // Components table
    const cTbody = $("components-tbody");
    cTbody.innerHTML = "";
    const partMap = {};
    (state.part_options || []).forEach(function (po) { partMap[po.part_def_id] = po; });
    const fpMap = {};
    (state.footprint_options || []).forEach(function (fo) { fpMap[fo.footprint_id] = fo; });

    (state.components || []).forEach(function (comp) {
      const tr = document.createElement("tr");

      // Col 1: Refdes & Value
      const tdRef = document.createElement("td");
      tdRef.innerHTML =
        "<div><strong>" + escapeHtml(comp.refdes) + "</strong></div>" +
        "<div>" + escapeHtml(comp.value) + (comp.part_number ? (" <span class=\"muted-text\">[" + escapeHtml(comp.part_number) + "]</span>") : "") + "</div>" +
        (comp.header_group_id ? ('<div class="muted-text">排针分组: ' + escapeHtml(comp.header_group_id) + " (" + escapeHtml(comp.header_interface_mode) + ")</div>") : "") +
        (comp.independent_refdes ? '<span class="tag tag-info">独立芯片</span>' : "");
      tr.appendChild(tdRef);

      // Col 2: Source footprint
      const tdSrc = document.createElement("td");
      tdSrc.innerHTML =
        "<div>" + escapeHtml(comp.source_footprint || "（未提供源封装）") + "</div>" +
        (comp.is_smd_source ? '<span class="tag tag-warning">SMD 源封装（需直插转接/替代）</span>' : '<span class="tag">直插/通用</span>');
      tr.appendChild(tdSrc);

      // Col 3: Model & Footprint override
      const tdModel = document.createElement("td");
      const wrap = document.createElement("div");
      wrap.className = "override-controls";
      const curLabel = document.createElement("div");
      curLabel.innerHTML =
        '<span class="tag tag-mono">' + escapeHtml(comp.part_def_id) + "</span> " +
        '<span class="muted-text">' + escapeHtml(comp.part_name) + "</span>";
      wrap.appendChild(curLabel);

      const selPart = document.createElement("select");
      (state.part_options || []).forEach(function (po) {
        const opt = document.createElement("option");
        opt.value = po.part_def_id;
        opt.textContent = po.part_def_id + " (" + po.name + ", " + po.pin_count + "脚)";
        if (po.part_def_id === comp.part_def_id) opt.selected = true;
        selPart.appendChild(opt);
      });

      const selFp = document.createElement("select");
      function fillCompatFootprints(pid, preferFp) {
        selFp.innerHTML = "";
        const pInfo = partMap[pid];
        const compat = (pInfo && pInfo.compatible_footprint_ids) ? pInfo.compatible_footprint_ids : [comp.footprint_id];
        compat.forEach(function (fid) {
          const opt = document.createElement("option");
          opt.value = fid;
          const fInfo = fpMap[fid];
          opt.textContent = fid + (fInfo ? (" (" + fInfo.name + ")") : "");
          if (fid === preferFp) opt.selected = true;
          selFp.appendChild(opt);
        });
      }
      fillCompatFootprints(comp.part_def_id, comp.footprint_id);
      selPart.addEventListener("change", function () {
        fillCompatFootprints(selPart.value, "");
      });

      const btnApply = document.createElement("button");
      btnApply.type = "button";
      btnApply.className = "btn btn-small btn-secondary";
      btnApply.textContent = "应用模型/封装替换";
      btnApply.addEventListener("click", function () {
        submitReview({
          action: "override_component_part",
          refdes: comp.refdes,
          part_def_id: selPart.value,
          footprint_id: selFp.value
        });
      });

      wrap.appendChild(selPart);
      wrap.appendChild(selFp);
      wrap.appendChild(btnApply);
      tdModel.appendChild(wrap);
      tr.appendChild(tdModel);

      // Col 4: Polarity
      const tdPol = document.createElement("td");
      if (comp.is_polarized) {
        const lbl = document.createElement("label");
        lbl.className = "check-row";
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.checked = !!comp.polarity_verified;
        cb.addEventListener("change", function () {
          submitReview({
            action: "set_component_polarity_verified",
            refdes: comp.refdes,
            verified: cb.checked
          });
        });
        const sp = document.createElement("span");
        sp.textContent = comp.polarity_verified ? "已核对极性" : "待核对极性";
        lbl.appendChild(cb);
        lbl.appendChild(sp);
        tdPol.appendChild(lbl);
      } else {
        tdPol.innerHTML = '<span class="muted-text">无极性器件</span>';
      }
      tr.appendChild(tdPol);

      // Col 5: Pin aliases & pin connections
      const tdPins = document.createElement("td");
      const aliasKeys = Object.keys(comp.pin_aliases || {});
      if (aliasKeys.length > 0) {
        const aliasHtml = aliasKeys.map(function (k) {
          return '<span class="tag tag-info tag-mono">' + escapeHtml(k) + "→" + escapeHtml(comp.pin_aliases[k]) + "</span>";
        }).join("");
        const aliasDiv = document.createElement("div");
        aliasDiv.style.marginBottom = "6px";
        aliasDiv.innerHTML = '<span class="muted-text">引脚别名: </span>' + aliasHtml;
        tdPins.appendChild(aliasDiv);
      }
      const pinList = document.createElement("div");
      pinList.className = "pin-chip-list";
      (comp.pins || []).forEach(function (pin) {
        const chip = document.createElement("span");
        let cls = "pin-chip";
        if (pin.electrical_type === "power") cls += " is-pwr";
        else if (pin.electrical_type === "ground") cls += " is-gnd";
        else if (pin.is_nc || !pin.connected_net_id) cls += " is-nc";
        chip.className = cls;
        const netLabel = pin.is_nc ? "NC" : (pin.connected_net_id || "悬空");
        chip.textContent = "P" + pin.logical_pin + "(" + pin.pin_name + "): " + netLabel;
        pinList.appendChild(chip);
      });
      tdPins.appendChild(pinList);
      tr.appendChild(tdPins);

      cTbody.appendChild(tr);
    });

    // Nets table
    const nTbody = $("nets-tbody");
    nTbody.innerHTML = "";
    (state.nets || []).forEach(function (net) {
      const tr = document.createElement("tr");

      const tdId = document.createElement("td");
      tdId.innerHTML = "<strong>" + escapeHtml(net.net_id) + "</strong>" +
        (net.name !== net.net_id ? ('<div class="muted-text">' + escapeHtml(net.name) + "</div>") : "");
      tr.appendChild(tdId);

      const tdClass = document.createElement("td");
      const clsTag = (net.net_class === "power" || net.net_class === "ground") ? "tag-danger" : "tag-info";
      const stTag = net.net_status === "single_pin_floating" ? '<span class="tag tag-warning">单脚悬空</span>' : '<span class="tag">normal</span>';
      tdClass.innerHTML = '<span class="tag ' + clsTag + '">' + escapeHtml(net.net_class) + "</span>" + stTag;
      tr.appendChild(tdClass);

      const tdNodes = document.createElement("td");
      tdNodes.innerHTML = (net.nodes || []).map(function (nd) {
        return '<span class="pin-chip">' + escapeHtml(nd.refdes + "." + nd.logical_pin) + "</span>";
      }).join(" ");
      tr.appendChild(tdNodes);

      const tdVer = document.createElement("td");
      const lblVer = document.createElement("label");
      const cbVer = document.createElement("input");
      cbVer.type = "checkbox";
      cbVer.checked = !!net.verified_by_user;
      cbVer.addEventListener("change", function () {
        submitReview({
          action: "set_net_verified",
          net_id: net.net_id,
          verified: cbVer.checked
        });
      });
      lblVer.appendChild(cbVer);
      lblVer.appendChild(document.createTextNode(net.verified_by_user ? " 已核对" : " 待核对"));
      tdVer.appendChild(lblVer);
      tr.appendChild(tdVer);

      const tdExt = document.createElement("td");
      if (net.needs_external_supply_confirm) {
        const lblExt = document.createElement("label");
        const cbExt = document.createElement("input");
        cbExt.type = "checkbox";
        cbExt.checked = !!net.external_supply_confirmed;
        cbExt.addEventListener("change", function () {
          submitReview({
            action: "set_net_external_supply",
            net_id: net.net_id,
            confirmed: cbExt.checked
          });
        });
        lblExt.appendChild(cbExt);
        lblExt.appendChild(document.createTextNode(" 确认外部供电点"));
        tdExt.appendChild(lblExt);
      } else {
        tdExt.innerHTML = '<span class="muted-text">-</span>';
      }
      tr.appendChild(tdExt);

      nTbody.appendChild(tr);
    });
  }

  function renderSolveTab(state) {
    const emptyEl = $("solve-empty");
    const bodyEl = $("solve-body");
    if (!state.has_project) {
      emptyEl.classList.remove("hidden");
      bodyEl.classList.add("hidden");
      return;
    }
    emptyEl.classList.add("hidden");
    bodyEl.classList.remove("hidden");

    // Board presets
    const grid = $("board-preset-grid");
    grid.innerHTML = "";
    const curPreset = state.project.board_preset;
    (state.board_presets || []).forEach(function (bp) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "preset-card" + (bp.preset_id === curPreset ? " active" : "");
      btn.innerHTML =
        '<div class="preset-title">' + escapeHtml(bp.preset_id) + "</div>" +
        '<div class="preset-meta">' + bp.cols + " × " + bp.rows + " 孔 (" + bp.width_mm + "×" + bp.height_mm + " mm)</div>";
      btn.addEventListener("click", async function () {
        try {
          const next = await apiJson("/api/board", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ preset_id: bp.preset_id })
          });
          resetPreviewState();
          applyState(next);
          showBanner("已切换洞洞板预设为 " + bp.preset_id, "ok");
        } catch (err) {
          showBanner(err.message, "error");
        }
      });
      grid.appendChild(btn);
    });

    // Gate hint
    const hint = $("solve-gate-hint");
    if (state.gate_passed) {
      hint.textContent = "人工核对门禁已通过，点击下方按钮即可运行自动布局布线。";
    } else {
      hint.textContent = "当前门禁未通过（" + state.gate_blocking_reasons.length + " 项阻塞）。后端将以 confirm_verified=False 校验并拦截未核对工程。";
    }

    // Active candidate metrics
    const mBox = $("active-metrics-box");
    if (!state.active_drc) {
      mBox.innerHTML = "尚未生成候选方案。";
    } else {
      const d = state.active_drc;
      const m = d.metrics || {};
      const ss = d.sub_scores || {};
      let html =
        '<div class="metrics-grid">' +
        '<div class="metric-tile"><div class="metric-label">激活候选 / 状态</div><div class="metric-val">' + escapeHtml(d.candidate_id) + " / " + escapeHtml(d.solderability_status) + "</div></div>" +
        '<div class="metric-tile"><div class="metric-label">综合评分</div><div class="metric-val">' + (d.overall_score != null ? d.overall_score : "阻断 (None)") + "</div></div>" +
        '<div class="metric-tile"><div class="metric-label">易焊 / 信号 / 整洁 / 紧凑</div><div class="metric-val">' + ss.solderability + " / " + ss.signal_layout_score + " / " + ss.neatness + " / " + ss.compactness + "</div></div>" +
        '<div class="metric-tile"><div class="metric-label">正面跳线 / 背面 OK 线 / 弯脚复用</div><div class="metric-val">' + m.top_jumper_count + " / " + m.bottom_ok_wire_count + " / " + m.bent_lead_saved_count + "</div></div>" +
        '<div class="metric-tile"><div class="metric-label">总走线长(格) / 拐点数</div><div class="metric-val">' + m.total_wire_length_grids + " / " + m.total_bends + "</div></div>" +
        '<div class="metric-tile"><div class="metric-label">DRC 告警 / 未布通网</div><div class="metric-val">' + (d.violations || []).length + " / " + (d.unrouted_nets || []).length + "</div></div>" +
        "</div>";
      if (d.failure_reasons && d.failure_reasons.length > 0) {
        html += '<div class="alert-card alert-danger" style="margin-top:8px;"><strong>失败归因:</strong><ul>' +
          d.failure_reasons.map(function (fr) {
            return "<li><code>" + escapeHtml(fr.code) + "</code>: " + escapeHtml(fr.detail) + "</li>";
          }).join("") + "</ul></div>";
      }
      mBox.innerHTML = html;
    }

    // Candidates history table
    const tbody = $("candidates-tbody");
    tbody.innerHTML = "";
    if (!state.candidates || state.candidates.length === 0) {
      tbody.innerHTML = '<tr><td colspan="8" class="muted-text">暂无历史候选方案</td></tr>';
    } else {
      state.candidates.forEach(function (c) {
        const isActive = c.candidate_id === state.active_candidate_id;
        const tr = document.createElement("tr");
        const statusCls = c.software_solderable ? (c.solderability_status === "pass_clean" ? "tag-ok" : "tag-warning") : "tag-danger";
        tr.innerHTML =
          "<td><strong>" + escapeHtml(c.candidate_id) + "</strong>" + (isActive ? ' <span class="tag tag-info">当前</span>' : "") + "</td>" +
          "<td>" + escapeHtml(c.strategy_profile) + "</td>" +
          "<td>" + escapeHtml(c.solve_status) + "</td>" +
          '<td><span class="tag ' + statusCls + '">' + escapeHtml(c.solderability_status) + "</span></td>" +
          "<td>" + (c.overall_score != null ? c.overall_score : "-") + "</td>" +
          "<td>" + c.violation_count + " / " + c.unrouted_count + "</td>" +
          "<td>" + (c.prototype_verified ? "已验证 (true)" : "未验证 (false)") + "</td>" +
          "<td></td>";
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn btn-small " + (isActive ? "btn-primary" : "btn-secondary");
        btn.textContent = isActive ? "查看预览" : "切换查看";
        btn.addEventListener("click", async function () {
          if (!isActive) {
            try {
              const next = await apiJson("/api/candidate/select", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ candidate_id: c.candidate_id })
              });
              resetPreviewState();
              applyState(next);
            } catch (err) {
              showBanner(err.message, "error");
              return;
            }
          }
          setActiveTab("preview");
        });
        tr.lastChild.appendChild(btn);
        tbody.appendChild(tr);
      });
    }
  }

  function renderEditToolbar(state) {
    const toggleBtn = $("btn-toggle-edit-mode");
    const banner = $("edit-mode-banner");
    const bannerText = $("edit-mode-banner-text");
    const switchFrontBtn = $("btn-switch-front-from-back");
    const viewport = $("svg-viewport");
    const ratsChk = $("chk-show-ratsnest");
    const ratsBadge = $("ratsnest-count-badge");
    const btnRerouteUnrouted = $("btn-reroute-unrouted");
    const btnRerouteFull = $("btn-reroute-full-keep");
    const btnUndo = $("btn-edit-undo");
    const btnRedo = $("btn-edit-redo");
    const btnRestore = $("btn-restore-source-cand");
    const btnToolComp = $("btn-tool-component");
    const btnToolDel = $("btn-tool-delete-route");
    const btnToolDraw = $("btn-tool-draw-route");

    toggleBtn.textContent = appState.editMode
      ? "编辑模式（拖拽/走线/锁定）"
      : "只读查图模式（点击开启编辑）";
    toggleBtn.className = "btn btn-small " + (appState.editMode ? "btn-edit-active" : "btn-secondary");
    toggleBtn.setAttribute("aria-pressed", appState.editMode ? "true" : "false");

    viewport.classList.toggle("is-edit-mode", appState.editMode);

    const hasCand = !!(state && state.active_candidate_id);
    const busy = !!appState.editBusy;
    const toolsDisabled = busy || !hasCand || !appState.editMode;

    if (btnToolComp && btnToolDel && btnToolDraw) {
      btnToolComp.disabled = toolsDisabled;
      btnToolDel.disabled = toolsDisabled;
      btnToolDraw.disabled = toolsDisabled;
      btnToolComp.classList.toggle("active", appState.activeTool === "component");
      btnToolDel.classList.toggle("active", appState.activeTool === "delete_route");
      btnToolDraw.classList.toggle("active", appState.activeTool === "draw_route");
    }

    if (appState.editMode) {
      banner.classList.remove("hidden");
      if (appState.activeTool === "delete_route") {
        bannerText.textContent = appState.previewMode === "back"
          ? "点选删线（背面视图）：点击任意背面裸线/弯脚桥/OK 线立即删除并刷新飞线与实时 DRC。"
          : "点选删线（正面视图）：点击任意正面 24AWG 跳线立即删除；删背面走线请切到背面镜像视图。";
        switchFrontBtn.classList.add("hidden");
      } else if (appState.activeTool === "draw_route") {
        bannerText.textContent =
          "手工画线模式：在下方选择网络与走线类型，依次点击洞洞板孔位绘制折线并提交（后端实时四层 DRC 校验）。";
        switchFrontBtn.classList.add("hidden");
      } else if (appState.previewMode === "back") {
        bannerText.textContent =
          "交互编辑画布（背面镜像视图不支持拖拽移位，请切回正面拖动，或切换上方「点选删线」「手工画线」微调走线）。";
        switchFrontBtn.classList.remove("hidden");
      } else {
        bannerText.textContent =
          "交互编辑画布（拖动预览，松手后由后端运行完整四层 DRC；严禁将编辑画布直接替代 1:1 正式打印，正式资料请通过导出门禁生成）";
        switchFrontBtn.classList.add("hidden");
      }
    } else {
      banner.classList.add("hidden");
      switchFrontBtn.classList.add("hidden");
    }

    ratsChk.checked = appState.showRatsnest;
    const ratsCount = (state && state.ratsnest) ? state.ratsnest.length : 0;
    ratsBadge.textContent = "飞线: " + ratsCount;
    ratsBadge.className = "tag " + (ratsCount > 0 ? "tag-danger" : "tag-ok");

    const es = (state && state.edit_session) || {};

    btnRerouteUnrouted.disabled = busy || !hasCand;
    btnRerouteFull.disabled = busy || !hasCand;
    btnUndo.textContent = "撤销 (" + (es.undo_depth || 0) + ")";
    btnUndo.disabled = busy || !es.can_undo;
    btnRedo.textContent = "重做 (" + (es.redo_depth || 0) + ")";
    btnRedo.disabled = busy || !es.can_redo;
    btnRestore.disabled = busy || !es.source_candidate_id;
    btnRestore.title = es.source_candidate_id
      ? ("切回原自动候选: " + es.source_candidate_id)
      : "当前未处于编辑派生候选";

    renderRouteDrawControls(state);
  }

  function renderRouteDrawControls(state) {
    const panel = $("route-draw-controls");
    if (!panel) return;
    const showPanel = !!(appState.editMode && appState.activeTool === "draw_route" && appState.previewMode !== "3d");
    panel.classList.toggle("hidden", !showPanel);
    if (!showPanel) return;

    const selNet = $("sel-route-net");
    const selType = $("sel-route-type");
    const btnCommit = $("btn-route-commit");
    const btnPop = $("btn-route-pop-point");
    const btnCancel = $("btn-route-cancel");
    const summaryEl = $("route-draw-points-summary");

    const unroutedSet = {};
    const unroutedList = (state && state.active_drc && state.active_drc.unrouted_nets) || [];
    for (let i = 0; i < unroutedList.length; i += 1) {
      unroutedSet[unroutedList[i].net_id] = true;
    }

    const nets = (state && state.nets) || [];
    const sortedNets = nets.slice().sort(function (a, b) {
      const ua = unroutedSet[a.net_id] ? 0 : 1;
      const ub = unroutedSet[b.net_id] ? 0 : 1;
      if (ua !== ub) return ua - ub;
      return a.net_id < b.net_id ? -1 : (a.net_id > b.net_id ? 1 : 0);
    });

    const netIds = sortedNets.map(function (n) { return n.net_id; });
    if (!appState.routeDraftNetId || netIds.indexOf(appState.routeDraftNetId) === -1) {
      appState.routeDraftNetId = netIds.length > 0 ? netIds[0] : "";
    }

    selNet.innerHTML = "";
    sortedNets.forEach(function (n) {
      const opt = document.createElement("option");
      opt.value = n.net_id;
      opt.textContent = n.net_id + (unroutedSet[n.net_id] ? " [未连通]" : "");
      if (n.net_id === appState.routeDraftNetId) opt.selected = true;
      selNet.appendChild(opt);
    });

    if (selType.value !== appState.routeDraftType) {
      selType.value = appState.routeDraftType;
    }

    const pts = appState.routeDraftPoints || [];
    const busy = !!appState.editBusy;
    selNet.disabled = busy || netIds.length === 0;
    selType.disabled = busy;
    btnCommit.disabled = busy || !appState.routeDraftNetId || pts.length < 2;
    btnPop.disabled = busy || pts.length === 0;
    btnCancel.disabled = busy;

    const isBare = appState.routeDraftType.indexOf("bottom_bare") === 0;
    let hasDiagonal = false;
    for (let i = 0; i < pts.length - 1; i += 1) {
      if (pts[i].x !== pts[i + 1].x && pts[i].y !== pts[i + 1].y) {
        hasDiagonal = true;
        break;
      }
    }

    if (!pts.length) {
      summaryEl.className = "route-draw-summary";
      summaryEl.textContent = "在画布上依次点击洞洞板孔位绘制走线（当前 0 个孔位，至少需 2 个孔位）。";
    } else {
      const coordStr = pts.map(function (p) { return "(" + p.x + "," + p.y + ")"; }).join(" → ");
      if (isBare && hasDiagonal) {
        summaryEl.className = "route-draw-summary is-warn";
        summaryEl.textContent = "已选孔位 (" + pts.length + "): " + coordStr + " | 预警: 裸线含斜向段，提交后将报 bare_non_orthogonal 硬错误。";
      } else {
        summaryEl.className = "route-draw-summary";
        summaryEl.textContent = "已选孔位 (" + pts.length + "): " + coordStr;
      }
    }
  }

  function setActiveTool(tool) {
    if (tool !== "component" && tool !== "delete_route" && tool !== "draw_route") return;
    if (appState.activeTool !== tool) {
      appState.activeTool = tool;
      if (tool !== "draw_route") {
        appState.routeDraftPoints = [];
      }
    }
    if (appState.state) {
      renderEditToolbar(appState.state);
      renderSvgInteractiveOverlays();
    }
  }

  function parseRouteTypeSelection(rawVal) {
    if (rawVal === "bottom_bare:solder_bridge") {
      return { route_type: "bottom_bare", routing_method: "solder_bridge" };
    }
    if (rawVal === "bottom_bare:tinned_copper_wire") {
      return { route_type: "bottom_bare", routing_method: "tinned_copper_wire" };
    }
    if (rawVal === "top_insulated") {
      return { route_type: "top_insulated", routing_method: null };
    }
    if (rawVal === "bottom_insulated") {
      return { route_type: "bottom_insulated", routing_method: null };
    }
    return { route_type: "bottom_bare", routing_method: "tinned_copper_wire" };
  }

  function appendRouteDraftPoint(pt) {
    if (!pt || typeof pt.x !== "number" || typeof pt.y !== "number") return;
    const pts = appState.routeDraftPoints;
    if (pts.length > 0) {
      const prev = pts[pts.length - 1];
      if (prev.x === pt.x && prev.y === pt.y) {
        showBanner("不能连续点击同一孔位 (" + pt.x + ", " + pt.y + ")。", "info");
        return;
      }
    }
    pts.push({ x: pt.x, y: pt.y });
    if (appState.state) {
      renderRouteDrawControls(appState.state);
      renderSvgInteractiveOverlays();
    }
  }

  async function submitDeleteManualRoute(route) {
    if (appState.editBusy || !route) return;
    appState.editBusy = true;
    if (appState.state) renderPreviewSide(appState.state);
    try {
      const next = await apiJson("/api/edit/route/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          route_type: route.route_type,
          route_id: route.route_id
        })
      });
      appState.editBusy = false;
      applyState(next);
      const remain = (next.ratsnest || []).length;
      showBanner(
        "已删除走线 " + route.route_id + "（" + route.route_type + " / " + (route.net_id || "") + "），当前飞线: " + remain + "。",
        remain > 0 ? "info" : "ok"
      );
    } catch (err) {
      appState.editBusy = false;
      await handleApiError("删除走线失败", err);
      if (appState.state) {
        renderPreviewSide(appState.state);
        renderSvgInteractiveOverlays();
      }
    }
  }

  async function submitAddManualRoute() {
    if (appState.editBusy) return;
    const netId = appState.routeDraftNetId;
    const pts = appState.routeDraftPoints || [];
    if (!netId) {
      showBanner("请先选择要布线的网络。", "error");
      return;
    }
    if (pts.length < 2) {
      showBanner("手工画线至少需要点击 2 个洞洞板孔位。", "error");
      return;
    }
    const spec = parseRouteTypeSelection(appState.routeDraftType);
    const payload = {
      route_type: spec.route_type,
      net_id: netId,
      points: pts.map(function (p) { return { x: p.x, y: p.y }; })
    };
    if (spec.routing_method) {
      payload.routing_method = spec.routing_method;
    }

    appState.editBusy = true;
    if (appState.state) renderPreviewSide(appState.state);
    try {
      const next = await apiJson("/api/edit/route/add", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      appState.editBusy = false;
      appState.routeDraftPoints = [];
      applyState(next);
      const drc = next.active_drc || {};
      const blocking = (drc.violations || []).filter(function (v) {
        return v.severity === "error" || v.action_level === "blocking_error";
      });
      const remain = (next.ratsnest || []).length;
      if (blocking.length > 0) {
        const codes = blocking.slice(0, 3).map(function (v) { return v.code; }).join(", ");
        showBanner(
          "已添加手工走线（网络 " + netId + "），但触发实时 DRC 阻断错误 [" + codes + "]，3D 与正式导出已阻断。",
          "error"
        );
      } else {
        showBanner(
          "已添加手工走线（网络 " + netId + "），当前剩余飞线: " + remain + "。",
          remain === 0 ? "ok" : "info"
        );
      }
    } catch (err) {
      appState.editBusy = false;
      await handleApiError("添加手工走线被拒绝", err);
      if (appState.state) {
        renderPreviewSide(appState.state);
        renderSvgInteractiveOverlays();
      }
    }
  }

  function renderComponentInspector(state) {
    const emptyEl = $("inspector-empty");
    const contentEl = $("inspector-content");
    const lockBadge = $("insp-lock-badge");

    const overlays = (state && state.placements_overlay) || [];
    const pl = appState.selectedRefdes
      ? overlays.find(function (p) { return p.refdes === appState.selectedRefdes; })
      : null;

    if (!pl) {
      emptyEl.classList.remove("hidden");
      contentEl.classList.add("hidden");
      lockBadge.classList.add("hidden");
      return;
    }

    emptyEl.classList.add("hidden");
    contentEl.classList.remove("hidden");
    lockBadge.classList.remove("hidden");
    lockBadge.textContent = pl.is_locked ? "已锁定" : "未锁定";
    lockBadge.className = "tag " + (pl.is_locked ? "tag-warning" : "");

    $("insp-refdes").textContent = pl.refdes;
    $("insp-value").textContent = pl.value ? ("(" + pl.value + ")") : "";
    $("insp-origin").textContent = "(" + pl.origin.x + ", " + pl.origin.y + ") / " + (pl.origin_label || "-");
    $("insp-rotation").textContent = pl.rotation + "°";

    // Connected nets
    const netsWrap = $("insp-nets");
    netsWrap.innerHTML = "";
    const comp = ((state && state.components) || []).find(function (c) { return c.refdes === pl.refdes; });
    const pinNets = [];
    if (comp && comp.pins) {
      comp.pins.forEach(function (pin) {
        pinNets.push({
          pin: pin.logical_pin,
          name: pin.pin_name,
          net: pin.is_nc ? "NC" : (pin.connected_net_id || "悬空"),
          type: pin.electrical_type,
          isNc: pin.is_nc || !pin.connected_net_id
        });
      });
    }
    if (!pinNets.length) {
      netsWrap.innerHTML = '<span class="muted-text">无连接网络信息</span>';
    } else {
      pinNets.forEach(function (item) {
        const chip = document.createElement("span");
        let cls = "pin-chip";
        if (item.type === "power") cls += " is-pwr";
        else if (item.type === "ground") cls += " is-gnd";
        else if (item.isNc) cls += " is-nc";
        chip.className = cls;
        chip.textContent = "P" + item.pin + ": " + item.net;
        netsWrap.appendChild(chip);
      });
    }

    const isLocked = !!pl.is_locked;
    const controlsDisabled = isLocked || appState.editBusy;
    $("insp-locked-hint").classList.toggle("hidden", !isLocked);

    $("btn-comp-rotate").disabled = controlsDisabled;
    $("btn-comp-move-up").disabled = controlsDisabled;
    $("btn-comp-move-down").disabled = controlsDisabled;
    $("btn-comp-move-left").disabled = controlsDisabled;
    $("btn-comp-move-right").disabled = controlsDisabled;

    const btnLock = $("btn-comp-toggle-lock");
    btnLock.textContent = isLocked ? "解锁器件" : "锁定器件";
    btnLock.className = "btn btn-small " + (isLocked ? "btn-edit-active" : "btn-secondary");
    btnLock.disabled = !!appState.editBusy;

    // Variant selector
    const selVar = $("sel-comp-variant");
    selVar.innerHTML = "";
    const variants = (pl.available_variants && pl.available_variants.length)
      ? pl.available_variants
      : [pl.variant_id];
    variants.forEach(function (vid) {
      const opt = document.createElement("option");
      opt.value = vid;
      opt.textContent = vid;
      if (vid === pl.variant_id) opt.selected = true;
      selVar.appendChild(opt);
    });
    selVar.disabled = controlsDisabled || variants.length <= 1;

    // Pin swap selector
    const selSwap = $("sel-comp-pin-swap");
    selSwap.innerHTML = "";
    const swaps = (pl.available_pin_swaps && pl.available_pin_swaps.length)
      ? pl.available_pin_swaps
      : [pl.pin_swap_map || {}];
    const curSwapKey = canonicalSwapKey(pl.pin_swap_map || {});
    swaps.forEach(function (sw) {
      const opt = document.createElement("option");
      const key = canonicalSwapKey(sw);
      opt.value = key;
      opt.textContent = formatPinSwapLabel(sw);
      if (key === curSwapKey) opt.selected = true;
      selSwap.appendChild(opt);
    });
    selSwap.disabled = controlsDisabled || swaps.length <= 1;

    // Related DRC notes for selected component
    const drcBox = $("insp-drc-notes");
    const related = ((state && state.active_drc && state.active_drc.violations) || []).filter(function (v) {
      return (v.involved_refdes || []).indexOf(pl.refdes) !== -1;
    });
    if (related.length > 0) {
      drcBox.classList.remove("hidden");
      drcBox.innerHTML = "<strong>当前器件相关 DRC 提示 (" + related.length + "):</strong><ul>" +
        related.map(function (v) {
          return "<li><code>" + escapeHtml(v.code) + "</code>: " + escapeHtml(v.message) + "</li>";
        }).join("") + "</ul>";
    } else {
      drcBox.classList.add("hidden");
      drcBox.innerHTML = "";
    }
  }

  function selectComponent(refdes, opts) {
    if (!appState.state) return;
    const pl = (appState.state.placements_overlay || []).find(function (p) { return p.refdes === refdes; });
    if (!pl) return;
    appState.selectedRefdes = pl.refdes;
    appState.activeHighlight = buildComponentHighlight(pl);
    if (appState.previewMode === "3d" && !(opts && opts.keepMode)) {
      setPreviewMode("front");
    }
    renderPreviewSide(appState.state);
    applySvgHighlightOverlay();
    if (!(opts && opts.fromCanvasPointerDown)) {
      renderSvgInteractiveOverlays();
    }
  }

  function updateDragFeedback(info) {
    const fb = $("edit-drag-feedback");
    if (!fb) return;
    if (!info || !info.active) {
      fb.classList.add("hidden");
      fb.textContent = "";
      return;
    }
    fb.classList.remove("hidden");
    const deltaStr = "(" + (info.dxGrid >= 0 ? "+" : "") + info.dxGrid + ", " + (info.dyGrid >= 0 ? "+" : "") + info.dyGrid + ")";
    const posStr = info.refdes + " → (" + info.toOrigin.x + ", " + info.toOrigin.y + ") Δ" + deltaStr;
    if (info.ok) {
      fb.className = "edit-drag-feedback is-ok";
      fb.textContent = "拖动预览 [轻量预检通过]: " + posStr + "（松手后由后端运行完整四层 DRC）";
    } else {
      fb.className = "edit-drag-feedback is-warn";
      fb.textContent = "拖动预览 [碰撞/越界预警]: " + posStr + " — " + (info.reasons || []).join("；");
    }
  }

  function renderSvgInteractiveOverlays() {
    const holder = $("svg-canvas-holder");
    const svgEl = holder.querySelector("svg");
    if (!svgEl || !appState.svgCache || !appState.state || !window.PerfPilotEditor) return;
    window.PerfPilotEditor.renderAllOverlays(svgEl, {
      state: appState.state,
      mapping: appState.svgCache.coord_mapping,
      editMode: appState.editMode,
      activeTool: appState.activeTool,
      draftPoints: appState.routeDraftPoints,
      draftRouteType: appState.routeDraftType,
      previewMode: appState.previewMode,
      showRatsnest: appState.showRatsnest,
      selectedRefdes: appState.selectedRefdes,
      callbacks: {
        onSelectComponent: function (refdes, opts) {
          selectComponent(refdes, opts);
        },
        onSelectionVisualSync: function () {
          renderSvgInteractiveOverlays();
        },
        onDragStatus: function (info) {
          updateDragFeedback(info);
        },
        onBackDragAttempt: function (refdes) {
          showBanner("背面镜像视图不支持拖拽移位（" + refdes + "），请点击「一键切回正面视图」再拖动以防镜像误拖。", "info");
        },
        onLockedDragAttempt: function (refdes) {
          showBanner("器件 " + refdes + " 已锁定，请先在右侧「选中器件检查器」中解锁后再拖动。", "info");
        },
        onCommitMove: function (refdes, newOrigin) {
          submitComponentEdit(
            { refdes: refdes, origin: newOrigin },
            "已移动器件 " + refdes + " 至 (" + newOrigin.x + ", " + newOrigin.y + ")"
          );
        },
        onDeleteRoute: function (route) {
          submitDeleteManualRoute(route);
        },
        onAddDraftPoint: function (pt) {
          appendRouteDraftPoint(pt);
        }
      }
    });
  }

  async function submitComponentEdit(payload, successMsg) {
    if (appState.editBusy) return;
    appState.editBusy = true;
    if (appState.state) renderPreviewSide(appState.state);
    try {
      const next = await apiJson("/api/edit/component", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      appState.editBusy = false;
      applyState(next);
      showBanner(successMsg || ("已更新器件 " + payload.refdes), "ok");
    } catch (err) {
      appState.editBusy = false;
      await handleApiError("编辑器件被拒绝", err);
      if (appState.state) {
        renderPreviewSide(appState.state);
        renderSvgInteractiveOverlays();
      }
    }
  }

  async function submitLockToggle(refdes, locked) {
    if (appState.editBusy) return;
    appState.editBusy = true;
    if (appState.state) renderPreviewSide(appState.state);
    try {
      const next = await apiJson("/api/edit/lock", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refdes: refdes, locked: locked })
      });
      appState.editBusy = false;
      applyState(next);
      showBanner(locked ? ("已锁定器件 " + refdes + "（固定位置、旋转、变体与当前 pin_swap_map）") : ("已解锁器件 " + refdes), "ok");
    } catch (err) {
      appState.editBusy = false;
      await handleApiError("锁定/解锁失败", err);
      if (appState.state) renderPreviewSide(appState.state);
    }
  }

  async function triggerReroute(mode, timeoutSec, btnId, idleLabel) {
    if (appState.editBusy) return;
    appState.editBusy = true;
    const btn = $(btnId);
    if (btn) btn.textContent = "重布中...";
    if (appState.state) renderPreviewSide(appState.state);
    try {
      const next = await apiJson("/api/edit/reroute", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          mode: mode,
          timeout_sec: timeoutSec,
          expected_edit_epoch: getEditEpoch()
        })
      });
      appState.editBusy = false;
      if (btn) btn.textContent = idleLabel;
      applyState(next);
      const remain = (next.ratsnest || []).length;
      showBanner(
        (mode === "unrouted_only" ? "局部重布未连通网完成" : "全板重布(保位)完成") +
        "，当前剩余飞线: " + remain + "。",
        remain === 0 ? "ok" : "info"
      );
    } catch (err) {
      appState.editBusy = false;
      if (btn) btn.textContent = idleLabel;
      await handleApiError("重布失败", err);
      if (appState.state) renderPreviewSide(appState.state);
    }
  }

  async function triggerUndo() {
    if (appState.editBusy) return;
    if (!appState.state || !appState.state.edit_session || !appState.state.edit_session.can_undo) return;
    appState.editBusy = true;
    renderPreviewSide(appState.state);
    try {
      const next = await apiJson("/api/edit/undo", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({})
      });
      appState.editBusy = false;
      appState.routeDraftPoints = [];
      applyState(next);
      showBanner("已撤销上一步编辑。", "info");
    } catch (err) {
      appState.editBusy = false;
      await handleApiError("撤销失败", err);
      if (appState.state) renderPreviewSide(appState.state);
    }
  }

  async function triggerRedo() {
    if (appState.editBusy) return;
    if (!appState.state || !appState.state.edit_session || !appState.state.edit_session.can_redo) return;
    appState.editBusy = true;
    renderPreviewSide(appState.state);
    try {
      const next = await apiJson("/api/edit/redo", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({})
      });
      appState.editBusy = false;
      appState.routeDraftPoints = [];
      applyState(next);
      showBanner("已重做编辑操作。", "info");
    } catch (err) {
      appState.editBusy = false;
      await handleApiError("重做失败", err);
      if (appState.state) renderPreviewSide(appState.state);
    }
  }

  async function triggerRestoreSourceCandidate() {
    if (appState.editBusy) return;
    const sourceId = appState.state && appState.state.edit_session && appState.state.edit_session.source_candidate_id;
    if (!sourceId) return;
    appState.editBusy = true;
    renderPreviewSide(appState.state);
    try {
      const next = await apiJson("/api/candidate/select", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ candidate_id: sourceId })
      });
      appState.editBusy = false;
      applyState(next);
      showBanner("已恢复原自动求解候选: " + sourceId, "ok");
    } catch (err) {
      appState.editBusy = false;
      await handleApiError("恢复原自动候选失败", err);
      if (appState.state) renderPreviewSide(appState.state);
    }
  }

  function getSelectedPlacement() {
    if (!appState.state || !appState.selectedRefdes) return null;
    return (appState.state.placements_overlay || []).find(function (p) {
      return p.refdes === appState.selectedRefdes;
    }) || null;
  }

  function triggerRotateSelected() {
    const pl = getSelectedPlacement();
    if (!pl || pl.is_locked) return;
    const nextRot = (pl.rotation + 90) % 360;
    submitComponentEdit(
      { refdes: pl.refdes, rotation: nextRot },
      "已旋转器件 " + pl.refdes + " 至 " + nextRot + "°"
    );
  }

  function triggerNudgeSelected(dx, dy) {
    const pl = getSelectedPlacement();
    if (!pl || pl.is_locked) return;
    const nextOrigin = { x: pl.origin.x + dx, y: pl.origin.y + dy };
    submitComponentEdit(
      { refdes: pl.refdes, origin: nextOrigin },
      "已微调器件 " + pl.refdes + " 至 (" + nextOrigin.x + ", " + nextOrigin.y + ")"
    );
  }

  function renderPreviewSide(state) {
    const emptyEl = $("preview-empty");
    const bodyEl = $("preview-body");
    if (!state.has_project || !state.active_drc) {
      emptyEl.classList.remove("hidden");
      bodyEl.classList.add("hidden");
      return;
    }
    emptyEl.classList.add("hidden");
    bodyEl.classList.remove("hidden");

    renderEditToolbar(state);
    renderComponentInspector(state);

    const d = state.active_drc;
    const violations = d.violations || [];
    const errList = violations.filter(function (v) { return v.severity === "error" || v.action_level === "blocking_error"; });
    const confList = violations.filter(function (v) { return v.action_level === "confirm_required" && v.severity !== "error"; });
    const advList = violations.filter(function (v) { return v.action_level === "advisory" && v.severity !== "error"; });

    $("drc-summary-strip").innerHTML =
      '<span class="tag ' + (errList.length ? "tag-danger" : "tag-ok") + '">阻断错误: ' + errList.length + "</span>" +
      '<span class="tag ' + (confList.length ? "tag-warning" : "") + '">需确认: ' + confList.length + "</span>" +
      '<span class="tag tag-info">建议: ' + advList.length + "</span>";

    const filtered = violations.filter(function (v) {
      if (appState.drcFilter === "all") return true;
      if (appState.drcFilter === "error") return v.severity === "error" || v.action_level === "blocking_error";
      return v.action_level === appState.drcFilter;
    });

    const listEl = $("drc-list");
    listEl.innerHTML = "";
    if (!filtered.length) {
      listEl.innerHTML = '<div class="muted-box">当前筛选条件下无 DRC 告警项。</div>';
    } else {
      filtered.forEach(function (v) {
        const isErr = v.severity === "error" || v.action_level === "blocking_error";
        const isConf = v.action_level === "confirm_required";
        const btn = document.createElement("button");
        btn.type = "button";
        const activeKey = "drc:" + v.violation_id;
        btn.className = "drc-item " +
          (isErr ? "lvl-error" : isConf ? "lvl-confirm" : "lvl-advisory") +
          (appState.activeHighlight && appState.activeHighlight.sourceKey === activeKey ? " active" : "");

        const coordsText = (v.grid_labels && v.grid_labels.length)
          ? ("纸模孔位: " + v.grid_labels.join(", "))
          : "无具体孔位坐标";

        btn.innerHTML =
          '<div class="drc-item-head">' +
            '<span class="tag ' + (isErr ? "tag-danger" : isConf ? "tag-warning" : "tag-info") + '">' + escapeHtml(v.code) + "</span>" +
            '<span class="muted-text">' + escapeHtml(v.drc_layer) + " / " + escapeHtml(v.action_level) + "</span>" +
          "</div>" +
          '<div class="drc-item-msg">' + escapeHtml(v.message) + "</div>" +
          '<div class="drc-item-coords">' + escapeHtml(coordsText) + "</div>";

        btn.addEventListener("click", function () {
          if (appState.previewMode === "3d") {
            setPreviewMode("front");
          }
          appState.activeHighlight = {
            sourceKey: activeKey,
            label: "[" + v.code + "] " + v.message,
            color: isErr ? "#dc2626" : isConf ? "#ea580c" : "#2563eb",
            frontCoords: v.front_svg_coords_mm || [],
            backCoords: v.back_svg_coords_mm || [],
            gridLabels: v.grid_labels || []
          };
          renderPreviewSide(appState.state);
          applySvgHighlightOverlay();
        });
        listEl.appendChild(btn);
      });
    }

    // Component locator chips
    const chips = $("component-locator-chips");
    chips.innerHTML = "";
    (state.placements_overlay || []).forEach(function (pl) {
      const chip = document.createElement("button");
      chip.type = "button";
      const isSelected = appState.selectedRefdes === pl.refdes;
      const activeKey = "comp:" + pl.refdes;
      chip.className = "loc-chip" +
        ((isSelected || (appState.activeHighlight && appState.activeHighlight.sourceKey === activeKey)) ? " active" : "") +
        (pl.is_locked ? " is-locked" : "");
      chip.textContent = pl.refdes + " (" + pl.origin_label + ")" + (pl.is_locked ? " [锁]" : "");
      chip.addEventListener("click", function () {
        selectComponent(pl.refdes);
      });
      chips.appendChild(chip);
    });
  }

  function setPreviewMode(mode) {
    appState.previewMode = mode;
    $("btn-view-front").classList.toggle("active", mode === "front");
    $("btn-view-back").classList.toggle("active", mode === "back");
    $("btn-view-3d").classList.toggle("active", mode === "3d");
    if (appState.state) {
      renderEditToolbar(appState.state);
    }
    if (appState.activeTab === "preview" && appState.state && appState.state.active_candidate_id) {
      refreshPreview();
    }
  }

  async function refreshPreview() {
    if (appState.activeTab !== "preview") return;
    if (!appState.state || !appState.state.active_candidate_id) return;
    const candId = appState.state.active_candidate_id;
    const contentHash = (appState.state.active_drc && appState.state.active_drc.candidate_content_hash) || "";
    const editEpoch = getEditEpoch();
    const mode = appState.previewMode;
    const reqKey = mode + "::" + candId + "::" + contentHash + "::" + String(editEpoch != null ? editEpoch : 0);
    if (appState.previewLoadedKey === reqKey || appState.previewInFlightKey === reqKey) {
      return;
    }

    appState.previewInFlightKey = reqKey;
    const reqSeq = ++appState.previewRequestSeq;
    const svgViewport = $("svg-viewport");
    const wrap3d = $("viewer-3d-wrap");
    const diagBanner = $("diagnostic-banner");

    try {
      if (mode === "3d") {
        svgViewport.classList.add("hidden");
        diagBanner.classList.add("hidden");
        wrap3d.classList.remove("hidden");
        const frame = $("viewer-3d-frame");
        const errBox = $("viewer-3d-error");
        try {
          const resp = await fetch("/api/preview/3d?candidate_id=" + encodeURIComponent(candId));
          if (reqSeq !== appState.previewRequestSeq) return;
          if (!resp.ok) {
            let errMsg = "3D 预览被硬门禁拦截 (HTTP " + resp.status + ")";
            try {
              const payload = await resp.json();
              if (payload && payload.error) errMsg = payload.error;
            } catch (_e) { /* ignore */ }
            errBox.textContent = errMsg;
            errBox.classList.remove("hidden");
            frame.classList.add("hidden");
            frame.srcdoc = "";
            appState.previewLoadedKey = reqKey;
            return;
          }
          const html = await resp.text();
          if (reqSeq !== appState.previewRequestSeq) return;
          errBox.classList.add("hidden");
          frame.classList.remove("hidden");
          frame.srcdoc = html;
          appState.previewLoadedKey = reqKey;
        } catch (err) {
          if (reqSeq !== appState.previewRequestSeq) return;
          errBox.textContent = "加载 3D 视图失败: " + err.message;
          errBox.classList.remove("hidden");
          frame.classList.add("hidden");
        }
        return;
      }

      wrap3d.classList.add("hidden");
      svgViewport.classList.remove("hidden");
      try {
        const data = await apiJson(
          "/api/preview/svg?view=" + encodeURIComponent(mode) +
          "&candidate_id=" + encodeURIComponent(candId)
        );
        if (reqSeq !== appState.previewRequestSeq) return;
        appState.svgCache = data;
        appState.previewLoadedKey = reqKey;
        if (data.diagnostic_only) {
          diagBanner.textContent = "只读诊断视图（严禁用于正式打印/焊接，正式导出仍被硬门禁阻断）：" + (data.diagnostic_reason || "");
          diagBanner.classList.remove("hidden");
        } else {
          diagBanner.classList.add("hidden");
        }
        const holder = $("svg-canvas-holder");
        holder.innerHTML = data.svg;
        applyZoom();
        applySvgHighlightOverlay();
        renderSvgInteractiveOverlays();
      } catch (err) {
        if (reqSeq !== appState.previewRequestSeq) return;
        $("svg-canvas-holder").innerHTML = '<div class="alert-card alert-danger">' + escapeHtml(err.message) + "</div>";
      }
    } finally {
      if (appState.previewInFlightKey === reqKey) {
        appState.previewInFlightKey = null;
      }
    }
  }

  function applyZoom() {
    $("svg-canvas-holder").style.transform = "scale(" + appState.zoom.toFixed(2) + ")";
    $("zoom-label").textContent = Math.round(appState.zoom * 100) + "%";
  }

  function applySvgHighlightOverlay() {
    const bar = $("highlight-info-bar");
    const holder = $("svg-canvas-holder");
    const svgEl = holder.querySelector("svg");
    if (svgEl) {
      const prev = svgEl.querySelector('[data-role="drc-highlight-overlay"]');
      if (prev) prev.remove();
    }

    const hl = appState.activeHighlight;
    if (!hl) {
      bar.classList.add("hidden");
      bar.textContent = "";
      return;
    }

    const coords = appState.previewMode === "back" ? (hl.backCoords || []) : (hl.frontCoords || []);
    const labelsText = (hl.gridLabels && hl.gridLabels.length) ? hl.gridLabels.join(", ") : "无具体孔位";
    bar.textContent = hl.label + " | 纸模孔位: " + labelsText;
    bar.classList.remove("hidden");

    if (!svgEl || !appState.svgCache || !coords.length) return;
    const mapping = appState.svgCache.coord_mapping;
    const svgNS = svgEl.namespaceURI;
    const g = document.createElementNS(svgNS, "g");
    g.setAttribute("data-role", "drc-highlight-overlay");
    g.setAttribute("pointer-events", "none");

    coords.forEach(function (pt) {
      const cx = mapping.board_origin_x_mm + pt.x_mm;
      const cy = mapping.board_origin_y_mm + pt.y_mm;

      const outer = document.createElementNS(svgNS, "circle");
      outer.setAttribute("cx", cx.toFixed(3));
      outer.setAttribute("cy", cy.toFixed(3));
      outer.setAttribute("r", "2.15");
      outer.setAttribute("fill", hl.color);
      outer.setAttribute("fill-opacity", "0.18");
      outer.setAttribute("stroke", hl.color);
      outer.setAttribute("stroke-width", "0.55");
      g.appendChild(outer);

      const hLine = document.createElementNS(svgNS, "line");
      hLine.setAttribute("x1", (cx - 2.9).toFixed(3));
      hLine.setAttribute("y1", cy.toFixed(3));
      hLine.setAttribute("x2", (cx + 2.9).toFixed(3));
      hLine.setAttribute("y2", cy.toFixed(3));
      hLine.setAttribute("stroke", hl.color);
      hLine.setAttribute("stroke-width", "0.35");
      g.appendChild(hLine);

      const vLine = document.createElementNS(svgNS, "line");
      vLine.setAttribute("x1", cx.toFixed(3));
      vLine.setAttribute("y1", (cy - 2.9).toFixed(3));
      vLine.setAttribute("x2", cx.toFixed(3));
      vLine.setAttribute("y2", (cy + 2.9).toFixed(3));
      vLine.setAttribute("stroke", hl.color);
      vLine.setAttribute("stroke-width", "0.35");
      g.appendChild(vLine);

      if (pt.grid_label) {
        const tagBg = document.createElementNS(svgNS, "rect");
        tagBg.setAttribute("x", (cx + 1.8).toFixed(3));
        tagBg.setAttribute("y", (cy - 3.6).toFixed(3));
        tagBg.setAttribute("width", "7.4");
        tagBg.setAttribute("height", "3.0");
        tagBg.setAttribute("rx", "0.6");
        tagBg.setAttribute("fill", hl.color);
        g.appendChild(tagBg);

        const tagTxt = document.createElementNS(svgNS, "text");
        tagTxt.setAttribute("x", (cx + 5.5).toFixed(3));
        tagTxt.setAttribute("y", (cy - 1.4).toFixed(3));
        tagTxt.setAttribute("text-anchor", "middle");
        tagTxt.setAttribute("font-size", "1.9");
        tagTxt.setAttribute("font-weight", "bold");
        tagTxt.setAttribute("fill", "#ffffff");
        tagTxt.textContent = pt.grid_label;
        g.appendChild(tagTxt);
      }
    });

    svgEl.appendChild(g);
  }

  function renderExportTab(state) {
    const emptyEl = $("export-empty");
    const bodyEl = $("export-body");
    if (!state.has_project) {
      emptyEl.classList.remove("hidden");
      bodyEl.classList.add("hidden");
      return;
    }
    emptyEl.classList.add("hidden");
    bodyEl.classList.remove("hidden");

    const bomTbody = $("bom-tbody");
    const bomItems = (state.last_export && state.last_export.bom_summary) || state.bom_preview || [];
    if (!bomItems.length) {
      bomTbody.innerHTML = '<tr><td colspan="5" class="muted-text">暂无 BOM 数据</td></tr>';
    } else {
      bomTbody.innerHTML = bomItems.map(function (item) {
        const detail = (item.refdes_list && item.refdes_list.length)
          ? item.refdes_list.join(", ")
          : (item.estimated_length_mm != null ? ("约 " + item.estimated_length_mm + " mm") : "-");
        return "<tr>" +
          "<td>" + escapeHtml(item.item_type) + "</td>" +
          "<td><strong>" + escapeHtml(item.name) + "</strong></td>" +
          "<td>" + escapeHtml(item.value_or_spec) + "</td>" +
          "<td>" + escapeHtml(item.quantity) + "</td>" +
          "<td>" + escapeHtml(detail) + "</td>" +
          "</tr>";
      }).join("");
    }

    const resBox = $("export-result-box");
    if (state.last_export) {
      const ex = state.last_export;
      resBox.classList.remove("hidden");
      resBox.innerHTML =
        "<div><strong>导出成功</strong> | 目录: <code>" + escapeHtml(ex.export_dir) + "</code> | 候选: <code>" + escapeHtml(ex.candidate_id) + "</code>" +
        (ex.unacknowledged_risks_count > 0 ? (' | <span class="tag tag-warning">含 ' + ex.unacknowledged_risks_count + " 项未确认风险提示</span>") : "") +
        "</div>" +
        '<ul class="export-file-list">' +
        (ex.files || []).map(function (f) {
          return '<li class="export-file-row">' +
            "<div><strong>" + escapeHtml(f.label) + '</strong> <span class="muted-text">(' + escapeHtml(f.rel_path) + ")</span></div>" +
            '<div class="export-links">' +
              '<a href="' + escapeHtml(f.download_url) + '" target="_blank" rel="noopener">新标签预览</a>' +
              '<a href="' + escapeHtml(f.download_url + "?download=1") + '">下载文件</a>' +
            "</div>" +
          "</li>";
        }).join("") +
        "</ul>";
    } else {
      resBox.classList.add("hidden");
      resBox.innerHTML = "";
    }
  }

  async function submitReview(payload) {
    try {
      const next = await apiJson("/api/review", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      if (payload.action === "override_component_part") {
        resetPreviewState();
        showBanner("已更新器件 " + payload.refdes + " 的模型/封装并重新校验门禁。", "ok");
      } else {
        hideBanner();
      }
      applyState(next);
    } catch (err) {
      showBanner(err.message, "error");
      await refreshState();
    }
  }

  async function triggerSaveProject() {
    const relPath = $("save-rel-path").value.trim();
    try {
      const res = await apiJson("/api/project/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ rel_path: relPath || null })
      });
      applyState(res.state);
      $("save-status-note").textContent = "已保存至 " + res.saved_path + " (revision=" + res.revision + ")";
      showBanner("工程已保存至 " + res.saved_path + " (revision=" + res.revision + ")", "ok");
      await loadWorkspaceProjects();
    } catch (err) {
      showBanner("保存失败: " + err.message, "error");
    }
  }

  async function triggerExportBundle() {
    const policy = $("export-policy").value;
    const errBox = $("export-error-box");
    errBox.classList.add("hidden");
    try {
      const res = await apiJson("/api/export", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          overwrite_policy: policy,
          candidate_id: appState.state ? appState.state.active_candidate_id : null
        })
      });
      if (appState.state) {
        appState.state.last_export = res;
        renderExportTab(appState.state);
      }
      showBanner("已成功导出 5 份正式资料至 " + res.export_dir, "ok");
      setActiveTab("export");
    } catch (err) {
      errBox.textContent = "正式导出被后端硬门禁拦截（未写出任何文件）：" + err.message;
      errBox.classList.remove("hidden");
      showBanner("导出被拦截: " + err.message, "error");
      setActiveTab("export");
    }
  }

  function bindEvents() {
    $("global-banner-close").addEventListener("click", hideBanner);

    document.querySelectorAll(".nav-item").forEach(function (btn) {
      btn.addEventListener("click", function () {
        setActiveTab(btn.dataset.tab);
      });
    });

    $("btn-quick-save").addEventListener("click", triggerSaveProject);
    $("btn-save-project").addEventListener("click", triggerSaveProject);
    $("btn-quick-export").addEventListener("click", triggerExportBundle);
    $("btn-run-export").addEventListener("click", triggerExportBundle);

    $("imp-format").addEventListener("change", function () {
      const fmt = $("imp-format").value;
      $("imp-csv-nets-wrap").classList.toggle("hidden", fmt !== "csv");
    });

    $("imp-file").addEventListener("change", async function (ev) {
      const file = ev.target.files && ev.target.files[0];
      if (!file) return;
      $("imp-filename").value = file.name;
      $("imp-content").value = await file.text();
      if (file.name.toLowerCase().endsWith(".csv")) {
        $("imp-format").value = "csv";
        $("imp-csv-nets-wrap").classList.remove("hidden");
      }
    });

    $("imp-nets-file").addEventListener("change", async function (ev) {
      const file = ev.target.files && ev.target.files[0];
      if (!file) return;
      $("imp-nets-content").value = await file.text();
    });

    $("form-import").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      const payload = {
        filename: $("imp-filename").value.trim() || "input.net",
        content: $("imp-content").value,
        fmt: $("imp-format").value,
        nets_csv_content: $("imp-format").value === "csv" ? $("imp-nets-content").value : null,
        board_preset: $("imp-board-preset").value || "perf_5x7cm",
        project_name: $("imp-project-name").value.trim() || null,
        split_bare_headers: $("imp-split-headers").checked,
        mated_plug_refdes: $("imp-mated-plug").value.trim(),
        external_supply_nets: $("imp-ext-supply").value.trim(),
        independent_refdes: $("imp-indep-refdes").value.trim()
      };
      try {
        const next = await apiJson("/api/import", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload)
        });
        resetPreviewState();
        applyState(next);
        showBanner("网表导入成功，请逐项完成人工核对后再运行求解。", "ok");
        setActiveTab("review");
      } catch (err) {
        showBanner("导入失败: " + err.message, "error");
      }
    });

    $("btn-refresh-projects").addEventListener("click", loadWorkspaceProjects);
    $("ws-project-select").addEventListener("change", updateSelectedWorkspaceInfo);

    $("btn-open-ws-project").addEventListener("click", async function () {
      const rel = $("ws-project-select").value;
      if (!rel) return;
      try {
        const next = await apiJson("/api/project/open", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ rel_path: rel })
        });
        resetPreviewState();
        applyState(next);
        showBanner("已打开工程 " + rel, "ok");
        setActiveTab(next.active_candidate_id ? "preview" : "review");
      } catch (err) {
        showBanner("打开工程失败: " + err.message, "error");
      }
    });

    $("btn-open-upload-proj").addEventListener("click", async function () {
      const input = $("upload-proj-file");
      const file = input.files && input.files[0];
      if (!file) {
        showBanner("请先选择一个本地 .perfproj.json 文件。", "error");
        return;
      }
      try {
        const text = await file.text();
        const next = await apiJson("/api/project/open-upload", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ filename: file.name, content: text })
        });
        resetPreviewState();
        applyState(next);
        showBanner("已载入本地工程 " + file.name, "ok");
        setActiveTab(next.active_candidate_id ? "preview" : "review");
      } catch (err) {
        showBanner("载入工程失败: " + err.message, "error");
      }
    });

    // Checklist explicit 3 checkboxes
    $("chk-power-nets").addEventListener("change", function () {
      submitReview({ action: "set_checklist_flag", field: "power_nets_checked", value: $("chk-power-nets").checked });
    });
    $("chk-ic-pins").addEventListener("change", function () {
      submitReview({ action: "set_checklist_flag", field: "ic_pins_checked", value: $("chk-ic-pins").checked });
    });
    $("chk-polarity").addEventListener("change", function () {
      submitReview({ action: "set_checklist_flag", field: "polarity_checked", value: $("chk-polarity").checked });
    });

    // Solve form
    $("form-solve").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      const btn = $("btn-run-solve");
      btn.disabled = true;
      btn.textContent = "求解中...";
      try {
        const next = await apiJson("/api/solve", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            strategy_profile: $("solve-strategy").value || "easy_solder",
            timeout_sec: parseFloat($("solve-timeout").value || "15"),
            seed: parseInt($("solve-seed").value || "42", 10),
            expected_edit_epoch: getEditEpoch()
          })
        });
        resetPreviewState();
        applyState(next, { resetMode: true });
        showBanner("求解完成，当前激活候选: " + next.active_candidate_id, "ok");
        setActiveTab("preview");
      } catch (err) {
        await handleApiError("求解被拦截或失败", err);
      } finally {
        btn.disabled = false;
        btn.textContent = "运行自动布局布线";
      }
    });

    // Preview controls
    $("btn-view-front").addEventListener("click", function () { setPreviewMode("front"); });
    $("btn-view-back").addEventListener("click", function () { setPreviewMode("back"); });
    $("btn-view-3d").addEventListener("click", function () { setPreviewMode("3d"); });

    $("btn-zoom-in").addEventListener("click", function () {
      appState.zoom = Math.min(2.5, appState.zoom + 0.2);
      applyZoom();
    });
    $("btn-zoom-out").addEventListener("click", function () {
      appState.zoom = Math.max(0.5, appState.zoom - 0.2);
      applyZoom();
    });
    $("btn-zoom-reset").addEventListener("click", function () {
      appState.zoom = 1.0;
      applyZoom();
    });
    $("btn-clear-highlight").addEventListener("click", function () {
      appState.activeHighlight = null;
      if (appState.state) renderPreviewSide(appState.state);
      applySvgHighlightOverlay();
    });

    // Interactive edit toolbar controls
    $("btn-toggle-edit-mode").addEventListener("click", function () {
      appState.editMode = !appState.editMode;
      if (!appState.editMode) {
        appState.activeTool = "component";
        appState.routeDraftPoints = [];
      }
      if (appState.state) {
        renderEditToolbar(appState.state);
        renderSvgInteractiveOverlays();
      }
      if (appState.editMode && appState.previewMode === "3d") {
        setPreviewMode("front");
      }
    });

    $("btn-tool-component").addEventListener("click", function () {
      setActiveTool("component");
    });

    $("btn-tool-delete-route").addEventListener("click", function () {
      setActiveTool("delete_route");
    });

    $("btn-tool-draw-route").addEventListener("click", function () {
      setActiveTool("draw_route");
    });

    $("sel-route-net").addEventListener("change", function () {
      appState.routeDraftNetId = $("sel-route-net").value;
      if (appState.state) renderRouteDrawControls(appState.state);
    });

    $("sel-route-type").addEventListener("change", function () {
      appState.routeDraftType = $("sel-route-type").value;
      if (appState.state) {
        renderRouteDrawControls(appState.state);
        renderSvgInteractiveOverlays();
      }
    });

    $("btn-route-commit").addEventListener("click", submitAddManualRoute);

    $("btn-route-pop-point").addEventListener("click", function () {
      if (appState.routeDraftPoints.length > 0) {
        appState.routeDraftPoints.pop();
        if (appState.state) {
          renderRouteDrawControls(appState.state);
          renderSvgInteractiveOverlays();
        }
      }
    });

    $("btn-route-cancel").addEventListener("click", function () {
      appState.routeDraftPoints = [];
      if (appState.state) {
        renderRouteDrawControls(appState.state);
        renderSvgInteractiveOverlays();
      }
      showBanner("已清空当前草稿走线。", "info");
    });

    $("btn-switch-front-from-back").addEventListener("click", function () {
      setPreviewMode("front");
    });

    $("chk-show-ratsnest").addEventListener("change", function () {
      appState.showRatsnest = $("chk-show-ratsnest").checked;
      renderSvgInteractiveOverlays();
    });

    $("btn-reroute-unrouted").addEventListener("click", function () {
      triggerReroute("unrouted_only", 5.0, "btn-reroute-unrouted", "局部重布未连通网");
    });

    $("btn-reroute-full-keep").addEventListener("click", function () {
      triggerReroute("full_keep_placements", 8.0, "btn-reroute-full-keep", "全板重布(保位)");
    });

    $("btn-edit-undo").addEventListener("click", triggerUndo);
    $("btn-edit-redo").addEventListener("click", triggerRedo);
    $("btn-restore-source-cand").addEventListener("click", triggerRestoreSourceCandidate);

    // Selected component inspector controls
    $("btn-comp-rotate").addEventListener("click", triggerRotateSelected);
    $("btn-comp-move-up").addEventListener("click", function () { triggerNudgeSelected(0, -1); });
    $("btn-comp-move-down").addEventListener("click", function () { triggerNudgeSelected(0, 1); });
    $("btn-comp-move-left").addEventListener("click", function () { triggerNudgeSelected(-1, 0); });
    $("btn-comp-move-right").addEventListener("click", function () { triggerNudgeSelected(1, 0); });

    $("sel-comp-variant").addEventListener("change", function () {
      const pl = getSelectedPlacement();
      if (!pl || pl.is_locked) return;
      const vid = $("sel-comp-variant").value;
      if (!vid || vid === pl.variant_id) return;
      submitComponentEdit(
        { refdes: pl.refdes, variant_id: vid },
        "已切换器件 " + pl.refdes + " 安装变体为 " + vid
      );
    });

    $("sel-comp-pin-swap").addEventListener("change", function () {
      const pl = getSelectedPlacement();
      if (!pl || pl.is_locked) return;
      const raw = $("sel-comp-pin-swap").value;
      if (raw === canonicalSwapKey(pl.pin_swap_map || {})) return;
      let parsed = {};
      try {
        parsed = raw ? JSON.parse(raw) : {};
      } catch (_e) {
        return;
      }
      submitComponentEdit(
        { refdes: pl.refdes, pin_swap_map: parsed },
        "已切换器件 " + pl.refdes + " 脚序映射为 " + formatPinSwapLabel(parsed)
      );
    });

    $("btn-comp-toggle-lock").addEventListener("click", function () {
      const pl = getSelectedPlacement();
      if (!pl) return;
      submitLockToggle(pl.refdes, !pl.is_locked);
    });

    // Global keyboard shortcuts for interactive editing (Ctrl+Z, Ctrl+Y, Ctrl+Shift+Z, R)
    document.addEventListener("keydown", function (ev) {
      if (appState.activeTab !== "preview") return;
      if (!appState.state || !appState.state.active_candidate_id) return;
      if (isEditableTarget(ev.target)) return;
      if (appState.editBusy) return;

      const keyLower = (ev.key || "").toLowerCase();
      if ((ev.ctrlKey || ev.metaKey) && !ev.altKey) {
        if (keyLower === "z" && !ev.shiftKey) {
          if (appState.state.edit_session && appState.state.edit_session.can_undo) {
            ev.preventDefault();
            triggerUndo();
          }
          return;
        }
        if (keyLower === "y" || (keyLower === "z" && ev.shiftKey)) {
          if (appState.state.edit_session && appState.state.edit_session.can_redo) {
            ev.preventDefault();
            triggerRedo();
          }
          return;
        }
      }

      if (!ev.ctrlKey && !ev.metaKey && !ev.altKey && keyLower === "r") {
        if (appState.editMode && appState.activeTool === "component" && appState.selectedRefdes) {
          const pl = getSelectedPlacement();
          if (pl && !pl.is_locked) {
            ev.preventDefault();
            triggerRotateSelected();
          }
        }
      }

      if (appState.editMode && appState.activeTool === "draw_route" && appState.routeDraftPoints.length > 0) {
        if (ev.key === "Escape") {
          ev.preventDefault();
          appState.routeDraftPoints = [];
          renderRouteDrawControls(appState.state);
          renderSvgInteractiveOverlays();
        } else if (ev.key === "Backspace") {
          ev.preventDefault();
          appState.routeDraftPoints.pop();
          renderRouteDrawControls(appState.state);
          renderSvgInteractiveOverlays();
        }
      }
    });

    document.querySelectorAll(".filter-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        appState.drcFilter = btn.dataset.drcFilter;
        document.querySelectorAll(".filter-btn").forEach(function (b) {
          b.classList.toggle("active", b === btn);
        });
        if (appState.state) renderPreviewSide(appState.state);
      });
    });
  }

  async function init() {
    bindEvents();
    await loadWorkspaceProjects();
    try {
      await refreshState();
      if (appState.state && appState.state.has_project) {
        setActiveTab(appState.state.active_candidate_id ? "preview" : "review");
      }
    } catch (err) {
      showBanner("初始化工作台状态失败: " + err.message, "error");
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
