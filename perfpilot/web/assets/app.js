/* PerfPilot 本地可视化工作台前端脚本（原生零外链 JS） */
(function () {
  "use strict";

  const appState = {
    state: null,
    workspaceProjects: [],
    activeTab: "import",
    previewMode: "front", // "front" | "back" | "3d"
    svgCache: null,       // { view, candidate_id, svg, coord_mapping, diagnostic_only, diagnostic_reason }
    previewLoadedKey: null,
    previewInFlightKey: null,
    previewRequestSeq: 0,
    zoom: 1.0,
    drcFilter: "all",
    activeHighlight: null // { label, color, coords: [{x_mm, y_mm, grid_label}], sourceKey }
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

  function resetPreviewState() {
    appState.svgCache = null;
    appState.activeHighlight = null;
    appState.previewLoadedKey = null;
    appState.previewInFlightKey = null;
    appState.previewRequestSeq += 1;
    appState.previewMode = "front";
    $("btn-view-front").classList.add("active");
    $("btn-view-back").classList.remove("active");
    $("btn-view-3d").classList.remove("active");
    $("svg-canvas-holder").innerHTML = "";
    $("viewer-3d-frame").srcdoc = "";
    $("viewer-3d-frame").classList.add("hidden");
    $("viewer-3d-error").classList.add("hidden");
    $("viewer-3d-error").textContent = "";
    $("viewer-3d-wrap").classList.add("hidden");
    $("svg-viewport").classList.remove("hidden");
    $("diagnostic-banner").classList.add("hidden");
    $("diagnostic-banner").textContent = "";
    $("highlight-info-bar").classList.add("hidden");
    $("highlight-info-bar").textContent = "";
  }

  function applyState(state) {
    const prevProjId = appState.state && appState.state.project ? appState.state.project.project_id : null;
    const prevCandId = appState.state ? appState.state.active_candidate_id : null;
    const nextProjId = state && state.project ? state.project.project_id : null;
    const nextCandId = state ? state.active_candidate_id : null;
    if (prevProjId !== nextProjId || prevCandId !== nextCandId || !nextCandId) {
      resetPreviewState();
    }
    appState.state = state;
    renderTopbar(state);
    renderOptions(state);
    renderReviewTab(state);
    renderSolveTab(state);
    renderPreviewSide(state);
    renderExportTab(state);
  }

  function renderTopbar(state) {
    const nameEl = $("hdr-project-name");
    const subEl = $("hdr-project-sub");
    const gateBadge = $("badge-gate");
    const drcBadge = $("badge-drc");
    const protoBadge = $("badge-proto");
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
      const activeKey = "comp:" + pl.refdes;
      chip.className = "loc-chip" + (appState.activeHighlight && appState.activeHighlight.sourceKey === activeKey ? " active" : "");
      chip.textContent = pl.refdes + " (" + pl.origin_label + ")";
      chip.addEventListener("click", function () {
        if (appState.previewMode === "3d") {
          setPreviewMode("front");
        }
        appState.activeHighlight = {
          sourceKey: activeKey,
          label: "器件定位: " + pl.refdes + " (" + pl.value + ") | 旋转 " + pl.rotation + "°",
          color: "#0284c7",
          frontCoords: (pl.pins || []).map(function (p) {
            return { x_mm: p.front_mm.x_mm, y_mm: p.front_mm.y_mm, grid_label: p.grid_label };
          }),
          backCoords: (pl.pins || []).map(function (p) {
            return { x_mm: p.back_mm.x_mm, y_mm: p.back_mm.y_mm, grid_label: p.grid_label };
          }),
          gridLabels: (pl.pins || []).map(function (p) { return p.grid_label; })
        };
        renderPreviewSide(appState.state);
        applySvgHighlightOverlay();
      });
      chips.appendChild(chip);
    });
  }

  function setPreviewMode(mode) {
    appState.previewMode = mode;
    $("btn-view-front").classList.toggle("active", mode === "front");
    $("btn-view-back").classList.toggle("active", mode === "back");
    $("btn-view-3d").classList.toggle("active", mode === "3d");
    if (appState.activeTab === "preview" && appState.state && appState.state.active_candidate_id) {
      refreshPreview();
    }
  }

  async function refreshPreview() {
    if (appState.activeTab !== "preview") return;
    if (!appState.state || !appState.state.active_candidate_id) return;
    const candId = appState.state.active_candidate_id;
    const mode = appState.previewMode;
    const reqKey = mode + "::" + candId;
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
            seed: parseInt($("solve-seed").value || "42", 10)
          })
        });
        resetPreviewState();
        applyState(next);
        showBanner("求解完成，当前激活候选: " + next.active_candidate_id, "ok");
        setActiveTab("preview");
      } catch (err) {
        showBanner("求解被拦截或失败: " + err.message, "error");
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
