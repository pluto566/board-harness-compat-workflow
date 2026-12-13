(function() {
  "use strict";

  var dataEl = document.getElementById("roles-editor-data");
  if (!dataEl) return;

  var PAYLOAD;
  try {
    PAYLOAD = JSON.parse(dataEl.textContent || "{}");
  } catch (err) {
    return;
  }

  var PROTO_ROLES = PAYLOAD.protocol_valid_roles || {};
  var EXTRA_FIELDS = PAYLOAD.extra_role_fields || {};
  var VALID_PROTOCOLS = PAYLOAD.valid_protocols || Object.keys(PROTO_ROLES);
  var boards = Array.isArray(PAYLOAD.boards) ? PAYLOAD.boards : [];
  if (!boards.length) return;

  var activeBoardId = boards[0].board_id;
  var activeFilter = "all";
  var searchQuery = "";

  var PRESETS = {
    logic_3v3: { label: "3.3V \u903b\u8f91 (3300/3600mV)", v_nom: "3300", v_tol: "3600" },
    logic_5v: { label: "5V \u903b\u8f91 (5000/5500mV)", v_nom: "5000", v_tol: "5500" },
    pwr_3v3: { label: "3.3V \u7535\u6e90", protocol: "PWR", v_nom: "3300", v_tol: "" },
    pwr_5v: { label: "5V \u7535\u6e90", protocol: "PWR", v_nom: "5000", v_tol: "" },
    pwr_12v: { label: "12V \u7535\u6e90", protocol: "PWR", v_nom: "12000", v_tol: "" },
    pwr_24v: { label: "24V \u7535\u6e90", protocol: "PWR", v_nom: "24000", v_tol: "" },
    gnd: { label: "GND", protocol: "GND", role: "gnd", v_nom: "0", v_tol: "0" },
    nc: { label: "NC", protocol: "NC", role: "nc", v_nom: "", v_tol: "" }
  };

  // Initialize mutable UI state per row; NEVER auto-check TODO or SUGGESTED_CONFIRM!
  boards.forEach(function(b) {
    (b.rows || []).forEach(function(r) {
      var st = String(r.confirm_status || "TODO").toUpperCase();
      r._batchSelected = false;
      r._confirmedChecked = false;
      r._isAutoSafe = (st === "AUTO_SAFE");
      r._isInheritedConfirmed = (st === "CONFIRMED" && String(r.notes || "").indexOf("inherited_from=") !== -1);
      r._edit = {
        protocol: r.protocol || "TODO",
        role: r.role || "TODO",
        voltage_nom_mv: r.voltage_nom_mv === "TODO" ? "" : String(r.voltage_nom_mv || ""),
        max_tolerant_mv: r.max_tolerant_mv === "TODO" ? "" : String(r.max_tolerant_mv || ""),
        current_ma: r.current_ma === "TODO" ? "" : String(r.current_ma || ""),
        signal: String(r.signal || ""),
        notes: String(r.notes || "")
      };
      Object.keys(EXTRA_FIELDS).forEach(function(key) {
        r._edit[key] = r[key] == null ? "" : String(r[key]);
      });
    });
  });

  function byId(id) { return document.getElementById(id); }

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function isPendingRow(r) {
    var st = String(r.confirm_status || "").toUpperCase();
    return st === "TODO" || st === "SUGGESTED_CONFIRM";
  }

  function boardPendingCount(b) {
    return (b.rows || []).filter(function(r) { return isPendingRow(r) && !r._confirmedChecked; }).length;
  }

  function renderBadgesAndTabs() {
    var todoCnt = 0;
    var sugCnt = 0;
    var inhCnt = 0;
    var chkCnt = 0;
    boards.forEach(function(b) {
      (b.rows || []).forEach(function(r) {
        var st = String(r.confirm_status || "").toUpperCase();
        if (st === "TODO") todoCnt += 1;
        if (st === "SUGGESTED_CONFIRM") sugCnt += 1;
        if (st === "CONFIRMED" && String(r.notes || "").indexOf("inherited_from=") !== -1) inhCnt += 1;
        if (r._confirmedChecked) chkCnt += 1;
      });
    });
    if (byId("badge-todo")) byId("badge-todo").textContent = "TODO: " + todoCnt;
    if (byId("badge-suggested")) byId("badge-suggested").textContent = "\u5f85\u6838\u5bf9\u63a8\u65ad: " + sugCnt;
    if (byId("badge-inherited")) byId("badge-inherited").textContent = "已继承确认: " + inhCnt;
    if (byId("badge-checked")) byId("badge-checked").textContent = "\u5df2\u663e\u5f0f\u52fe\u9009: " + chkCnt;

    var tabsEl = byId("board-tabs");
    if (tabsEl) {
      tabsEl.innerHTML = boards.map(function(b) {
        var rem = boardPendingCount(b);
        var cls = b.board_id === activeBoardId ? "tab-btn active" : "tab-btn";
        var bCls = rem === 0 ? "badge b-pass" : "badge b-warn";
        return '<button type="button" class="' + cls + '" data-board-tab="' + esc(b.board_id) + '">' +
          '<span>' + esc(b.board_id) + ' (' + esc(b.role || "board") + ')</span>' +
          '<span class="' + bCls + '">' + rem + ' \u5f85\u786e\u8ba4</span></button>';
      }).join("");
    }
  }

  function roleOptionsHtml(protocol, currentRole) {
    var p = String(protocol || "").toUpperCase();
    var valid = PROTO_ROLES[p] ? PROTO_ROLES[p].slice() : [];
    var seen = {};
    var opts = ['<option value="TODO"' + (currentRole === "TODO" || !currentRole ? " selected" : "") + '>TODO</option>'];
    valid.forEach(function(rv) {
      seen[rv] = true;
      opts.push('<option value="' + esc(rv) + '"' + (currentRole === rv ? " selected" : "") + '>' + esc(rv) + '</option>');
    });
    if (currentRole && currentRole !== "TODO" && !seen[currentRole]) {
      opts.push('<option value="' + esc(currentRole) + '" selected>' + esc(currentRole) + '</option>');
    }
    return opts.join("");
  }

  function protoOptionsHtml(currentProto) {
    var opts = ['<option value="TODO"' + (!currentProto || currentProto === "TODO" ? " selected" : "") + '>TODO</option>'];
    VALID_PROTOCOLS.forEach(function(pv) {
      opts.push('<option value="' + esc(pv) + '"' + (currentProto === pv ? " selected" : "") + '>' + esc(pv) + '</option>');
    });
    return opts.join("");
  }

  function rowMatchesFilter(r) {
    var st = String(r.confirm_status || "").toUpperCase();
    if (activeFilter === "pending" && !isPendingRow(r)) return false;
    if (activeFilter === "todo" && st !== "TODO") return false;
    if (searchQuery) {
      var q = searchQuery.toLowerCase();
      var hay = [
        r.connector_ref, r.cavity, r.net_name, r.device_pins,
        r.series_components, (r.inferred && r.inferred.peer_ic_hint) || ""
      ].join(" ").toLowerCase();
      if (hay.indexOf(q) === -1) return false;
    }
    return true;
  }

  function renderTable() {
    var board = boards.find(function(b) { return b.board_id === activeBoardId; }) || boards[0];
    if (!board) return;
    var tbody = byId("roles-tbody");
    if (!tbody) return;

    var rows = board.rows || [];
    var visible = rows.filter(rowMatchesFilter);
    var sumEl = byId("board-summary");
    if (sumEl) {
      sumEl.textContent = "\u5f53\u524d\u677f\u5361\u663e\u793a " + visible.length + " / " + rows.length + " \u884c";
    }

    tbody.innerHTML = visible.map(function(r) {
      var origIdx = rows.indexOf(r);
      var st = String(r.confirm_status || "TODO").toUpperCase();
      var trCls = r._isAutoSafe ? "row-autosafe" : (st === "TODO" ? "row-todo" : (st === "CONFIRMED" ? "row-confirmed" : "row-suggested"));
      if (r._confirmedChecked) trCls += " row-checked";
      var stBadgeCls = st === "AUTO_SAFE" ? "badge b-pass" :
        (st === "TODO" ? "badge b-todo" :
          (st === "CONFIRMED" ? (r._isInheritedConfirmed ? "badge b-inherited" : "badge b-pass") : "badge b-sug"));
      var stBadgeText = r._isInheritedConfirmed ? "已继承确认" : st;

      var inf = r.inferred || null;
      var provParts = [];
      if (r.device_pins) provParts.push('<div class="ic-line">\u8ffd\u8e2a\u5668\u4ef6: <code>' + esc(r.device_pins) + '</code></div>');
      if (r.series_components) provParts.push('<div>\u4e32\u8054\u4ef6: <code>' + esc(r.series_components) + '</code></div>');
      if (inf) {
        var sugV = (inf.suggested_voltage_nom_mv != null ? inf.suggested_voltage_nom_mv + "mV" : "?");
        var sugT = (inf.suggested_max_tolerant_mv != null ? "/" + inf.suggested_max_tolerant_mv + "mV" : "");
        provParts.push('<div>\u63a8\u65ad [' + esc(inf.confidence || "medium") + ']: ' + esc(inf.reason || "") +
          (inf.suggested_voltage_nom_mv != null ? ' (\u5efa\u8bae ' + esc(sugV + sugT) + ')' : '') + '</div>');
      }
      var presetSelect = '<select class="cell-select row-preset-sel" data-row-idx="' + origIdx + '" aria-label="\u5355\u884c\u9884\u8bbe">' +
        '<option value="">\u9884\u8bbe\u586b\u5145...</option>' +
        Object.keys(PRESETS).map(function(pk) {
          return '<option value="' + pk + '">' + esc(PRESETS[pk].label) + '</option>';
        }).join("") + '</select>';
      var adoptBtn = inf ? '<button type="button" class="btn-mini btn-adopt" data-row-idx="' + origIdx + '">采纳推断建议</button>' : '';

      var chkDisabled = r._isAutoSafe ? " disabled" : "";
      var extras = Object.keys(EXTRA_FIELDS);
      var declared = extras.filter(function(k) { return r._edit[k] !== ""; }).length;
      var extended = '<details><summary>电气参数（已填 ' + declared + ' 项）</summary>' +
        extras.map(function(key) {
          return '<div><label>' + esc(EXTRA_FIELDS[key]) +
            '<input type="text" class="cell-input inp-extra" data-extra="' + esc(key) +
            '" data-row-idx="' + origIdx + '" value="' + esc(r._edit[key]) + '"' + chkDisabled + '></label></div>';
        }).join("") + '</details>';
      var batchChecked = r._batchSelected ? " checked" : "";
      var confChecked = r._confirmedChecked ? " checked" : "";

      return '<tr class="' + trCls + '" data-row-idx="' + origIdx + '">' +
        '<td><input type="checkbox" class="batch-sel-chk" data-row-idx="' + origIdx + '"' + batchChecked + chkDisabled + '></td>' +
        '<td><input type="checkbox" class="row-confirm-chk" data-row-idx="' + origIdx + '"' + confChecked + chkDisabled + '></td>' +
        '<td><strong><code>' + esc(r.connector_ref) + '.' + esc(r.cavity) + '</code></strong><div><span class="' + stBadgeCls + '">' + esc(stBadgeText) + '</span></div></td>' +
        '<td><code>' + esc(r.net_name) + '</code></td>' +
        '<td class="prov-block">' + (provParts.join("") || '<span class="sub">\u65e0\u5916\u90e8\u5668\u4ef6\u8fde\u63a5</span>') +
          (r._isAutoSafe ? '' : '<div class="prov-actions">' + adoptBtn + presetSelect + '</div>') + extended + '</td>' +
        '<td><select class="cell-select inp-protocol" data-row-idx="' + origIdx + '"' + chkDisabled + '>' + protoOptionsHtml(r._edit.protocol) + '</select></td>' +
        '<td><select class="cell-select inp-role" data-row-idx="' + origIdx + '"' + chkDisabled + '>' + roleOptionsHtml(r._edit.protocol, r._edit.role) + '</select></td>' +
        '<td><input type="text" class="cell-input num inp-vnom" data-row-idx="' + origIdx + '" value="' + esc(r._edit.voltage_nom_mv) + '"' + chkDisabled + ' placeholder="mV"></td>' +
        '<td><input type="text" class="cell-input num inp-vtol" data-row-idx="' + origIdx + '" value="' + esc(r._edit.max_tolerant_mv) + '"' + chkDisabled + ' placeholder="mV"></td>' +
        '<td><input type="text" class="cell-input num inp-curr" data-row-idx="' + origIdx + '" value="' + esc(r._edit.current_ma) + '"' + chkDisabled + ' placeholder="mA"></td>' +
        '<td><input type="text" class="cell-input inp-signal" data-row-idx="' + origIdx + '" value="' + esc(r._edit.signal) + '"' + chkDisabled + '></td>' +
        '<td><input type="text" class="cell-input wide inp-notes" data-row-idx="' + origIdx + '" value="' + esc(r._edit.notes) + '"' + chkDisabled + '></td>' +
        '</tr>';
    }).join("");
  }

  function applyPresetToRow(r, presetKey) {
    var p = PRESETS[presetKey];
    if (!p || r._isAutoSafe) return;
    if (p.protocol) r._edit.protocol = p.protocol;
    if (p.role) {
      r._edit.role = p.role;
    } else if (p.protocol && r._edit.protocol === p.protocol) {
      var valid = PROTO_ROLES[p.protocol] || [];
      if (valid.indexOf(r._edit.role) === -1) r._edit.role = "TODO";
    }
    if (Object.prototype.hasOwnProperty.call(p, "v_nom")) r._edit.voltage_nom_mv = p.v_nom;
    if (Object.prototype.hasOwnProperty.call(p, "v_tol")) r._edit.max_tolerant_mv = p.v_tol;
  }

  function adoptInferredForRow(r) {
    if (!r.inferred || r._isAutoSafe) return;
    var inf = r.inferred;
    if (inf.protocol && inf.protocol !== "TODO") r._edit.protocol = inf.protocol;
    if (inf.role && inf.role !== "TODO") r._edit.role = inf.role;
    if (inf.suggested_voltage_nom_mv != null) r._edit.voltage_nom_mv = String(inf.suggested_voltage_nom_mv);
    if (inf.suggested_max_tolerant_mv != null) r._edit.max_tolerant_mv = String(inf.suggested_max_tolerant_mv);
    if (inf.signal) r._edit.signal = inf.signal;
    if (inf.reason && r._edit.notes.indexOf(inf.reason) === -1) {
      r._edit.notes = r._edit.notes ? (r._edit.notes + "\uff1b" + inf.reason) : inf.reason;
    }
  }

  function parseOptInt(raw, allowNeg) {
    var s = String(raw == null ? "" : raw).trim();
    if (!s) return { ok: true, value: null };
    if (!/^-?\d+$/.test(s)) return { ok: false, value: null };
    var n = Number(s);
    if (!Number.isSafeInteger(n)) return { ok: false, value: null };
    if (!allowNeg && n < 0) return { ok: false, value: null };
    return { ok: true, value: n };
  }

  function showFeedback(kind, msg) {
    var el = byId("editor-feedback");
    if (!el) return;
    el.className = "feedback " + kind;
    el.textContent = msg;
  }

  function buildConfirmationsDoc() {
    var items = [];
    var errors = [];
    boards.forEach(function(b) {
      (b.rows || []).forEach(function(r) {
        if (!r._confirmedChecked) return;
        var ed = r._edit;
        var loc = b.board_id + "." + r.connector_ref + "." + r.cavity;
        var proto = String(ed.protocol || "").trim().toUpperCase();
        var role = String(ed.role || "").trim().toLowerCase();
        if (!proto || proto === "TODO" || !PROTO_ROLES[proto]) {
          errors.push(loc + ": \u534f\u8bae\u4e0d\u80fd\u4e3a TODO \u6216\u975e\u6cd5\u503c");
          return;
        }
        if (!role || role === "todo" || PROTO_ROLES[proto].indexOf(role) === -1) {
          errors.push(loc + ": \u89d2\u8272 " + ed.role + " \u4e0e\u534f\u8bae " + proto + " \u4e0d\u517c\u5bb9");
          return;
        }
        var vn = parseOptInt(ed.voltage_nom_mv, true);
        var vt = parseOptInt(ed.max_tolerant_mv, true);
        var cm = parseOptInt(ed.current_ma, false);
        if (!vn.ok) { errors.push(loc + ": \u6807\u79f0\u7535\u538b\u5fc5\u987b\u4e3a\u6574\u6570 mV"); return; }
        if (!vt.ok) { errors.push(loc + ": \u6700\u5927\u8010\u538b\u5fc5\u987b\u4e3a\u6574\u6570 mV"); return; }
        if (!cm.ok) { errors.push(loc + ": \u989d\u5b9a\u7535\u6d41\u5fc5\u987b\u4e3a\u975e\u8d1f\u6574\u6570 mA"); return; }
        if (proto === "PWR" && vn.value === null) {
          errors.push(loc + ": PWR \u5f15\u811a\u5fc5\u987b\u663e\u5f0f\u586b\u5199 voltage_nom_mv");
          return;
        }
        if (vn.value !== null && vt.value !== null && !(vn.value < 0 && vt.value === 0)) {
          if ((vn.value < 0) !== (vt.value < 0)) {
            errors.push(loc + ": \u8010\u538b\u4e0e\u6807\u79f0\u7535\u538b\u7b26\u53f7\u76f8\u53cd");
            return;
          }
          if ((vn.value >= 0 && vt.value < vn.value) || (vn.value < 0 && vt.value > vn.value)) {
            errors.push(loc + ": \u8010\u538b\u7edd\u5bf9\u503c\u4e0d\u80fd\u5c0f\u4e8e\u6807\u79f0\u7535\u538b");
            return;
          }
        }
        var entry = {
          board_id: b.board_id,
          connector_ref: r.connector_ref,
          pin: r.cavity,
          protocol: proto,
          role: role,
          confirmed: true
        };
        if (vn.value !== null) entry.voltage_nom_mv = vn.value;
        if (vt.value !== null) entry.max_tolerant_mv = vt.value;
        if (cm.value !== null) entry.current_ma = cm.value;
        Object.keys(EXTRA_FIELDS).forEach(function(key) {
          var value = ed[key].trim();
          if (!value) {
            if (r[key] != null && String(r[key]).trim()) errors.push(loc + " 请核对原有参数 " + EXTRA_FIELDS[key] + "，不可留空");
            return;
          }
          if (key === "active_low") {
            if (!/^(true|false)$/i.test(value)) errors.push(loc + " 低有效请填 true 或 false");
            entry[key] = value.toLowerCase() === "true";
          } else if (key === "voltage_min_mv" || key === "voltage_max_mv") {
            var mv = parseOptInt(value, true);
            if (!mv.ok) errors.push(loc + " 电压范围请填整数 mV");
            entry[key] = mv.value;
          } else {
            entry[key] = value;
          }
        });
        if ((entry.voltage_min_mv != null && entry.voltage_min_mv > (vn.value == null ? entry.voltage_max_mv : vn.value)) ||
            (entry.voltage_max_mv != null && vn.value != null && entry.voltage_max_mv < vn.value)) {
          errors.push(loc + " 电压上下限与标称值不一致");
        }
        if (String(ed.signal || "").trim()) entry.signal = String(ed.signal).trim();
        if (String(ed.notes || "").trim()) entry.notes = String(ed.notes).trim();
        items.push(entry);
      });
    });

    if (errors.length) {
      showFeedback("err", "\u6821\u9a8c\u5931\u8d25\uff1a" + errors[0]);
      return { ok: false };
    }
    if (!items.length) {
      showFeedback("err", "\u8bf7\u5148\u52fe\u9009\u81f3\u5c11\u4e00\u884c\u5df2\u4eba\u5de5\u6838\u5bf9\u7684\u5f15\u811a\uff08\u201c\u4eba\u5de5\u786e\u8ba4\u201d\u5217\uff09\u518d\u5bfc\u51fa\u3002");
      return { ok: false };
    }

    var doc = {
      schema: "role-confirmations/1",
      workspace_id: PAYLOAD.workspace_id || "workspace",
      exported_at: new Date().toISOString().replace(/\.\d{3}Z$/, "Z"),
      generated_by: "roles_editor_html",
      confirmations: items
    };
    var jsonText = JSON.stringify(doc, null, 2);
    var previewEl = byId("export-json-preview");
    if (previewEl) previewEl.value = jsonText;
    return { ok: true, doc: doc, jsonText: jsonText };
  }

  function fallbackCopyText(text) {
    var ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.top = "-9999px";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    var ok = false;
    try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    document.body.removeChild(ta);
    return ok;
  }

  function handleExport() {
    var res = buildConfirmationsDoc();
    if (!res.ok) return;
    var blob = new Blob([res.jsonText], { type: "application/json;charset=utf-8" });
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = "role_confirmations.json";
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function() { URL.revokeObjectURL(url); }, 1000);
    showFeedback("ok", "\u5df2\u5bfc\u51fa role_confirmations.json\uff08\u5171 " + res.doc.confirmations.length + " \u6761\u663e\u5f0f\u786e\u8ba4\u9879\uff09");
  }

  function handleCopy() {
    var res = buildConfirmationsDoc();
    if (!res.ok) return;
    function manualPreview() {
      var details = byId("export-preview-details");
      var preview = byId("export-json-preview");
      if (details) details.open = true;
      if (preview) { preview.focus(); preview.select(); }
      showFeedback("info", "\u5df2\u5c55\u5f00 JSON \u9884\u89c8\u6846\u5e76\u5168\u9009\uff0c\u8bf7\u6309 Ctrl+C \u590d\u5236\u3002");
    }
    if (window.isSecureContext && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      navigator.clipboard.writeText(res.jsonText).then(function() {
        showFeedback("ok", "\u5df2\u590d\u5236 role-confirmations/1 JSON \u5230\u526a\u8d34\u677f\uff08" + res.doc.confirmations.length + " \u6761\uff09");
      }, function() {
        if (fallbackCopyText(res.jsonText)) {
          showFeedback("ok", "\u5df2\u901a\u8fc7\u79bb\u7ebf\u56de\u9000\u65b9\u5f0f\u590d\u5236 JSON\uff08" + res.doc.confirmations.length + " \u6761\uff09");
        } else {
          manualPreview();
        }
      });
      return;
    }
    if (fallbackCopyText(res.jsonText)) {
      showFeedback("ok", "\u5df2\u901a\u8fc7\u79bb\u7ebf\u56de\u9000\u65b9\u5f0f\u590d\u5236 JSON\uff08" + res.doc.confirmations.length + " \u6761\uff09");
    } else {
      manualPreview();
    }
  }

  function activeBoard() {
    return boards.find(function(b) { return b.board_id === activeBoardId; }) || boards[0];
  }

  function bindEvents() {
    var tabsEl = byId("board-tabs");
    if (tabsEl) {
      tabsEl.addEventListener("click", function(ev) {
        var btn = ev.target && ev.target.closest ? ev.target.closest("[data-board-tab]") : null;
        if (!btn) return;
        activeBoardId = btn.getAttribute("data-board-tab");
        renderBadgesAndTabs();
        renderTable();
      });
    }

    var fg = byId("filter-group");
    if (fg) {
      fg.addEventListener("click", function(ev) {
        var btn = ev.target && ev.target.closest ? ev.target.closest("[data-filter]") : null;
        if (!btn) return;
        activeFilter = btn.getAttribute("data-filter") || "all";
        fg.querySelectorAll("button").forEach(function(b) {
          b.classList.toggle("active", b === btn);
        });
        renderTable();
      });
    }

    var searchEl = byId("search-input");
    if (searchEl) {
      searchEl.addEventListener("input", function() {
        searchQuery = String(searchEl.value || "").trim();
        renderTable();
      });
    }

    var batchBar = byId("batch-presets");
    if (batchBar) {
      batchBar.addEventListener("click", function(ev) {
        var b = activeBoard();
        if (!b) return;
        if (ev.target && ev.target.id === "btn-batch-select-pending") {
          (b.rows || []).filter(rowMatchesFilter).forEach(function(r) {
            if (!r._isAutoSafe && isPendingRow(r)) r._batchSelected = true;
          });
          renderTable();
          return;
        }
        if (ev.target && ev.target.id === "btn-batch-clear") {
          (b.rows || []).forEach(function(r) { r._batchSelected = false; });
          renderTable();
          return;
        }
        var btn = ev.target && ev.target.closest ? ev.target.closest("[data-batch-preset]") : null;
        if (!btn) return;
        var pk = btn.getAttribute("data-batch-preset");
        var count = 0;
        (b.rows || []).forEach(function(r) {
          if (r._batchSelected && !r._isAutoSafe) {
            applyPresetToRow(r, pk);
            count += 1;
          }
        });
        renderTable();
        showFeedback(count ? "info" : "err", count ? "\u5df2\u5c06\u9884\u8bbe\u5e94\u7528\u5230 " + count + " \u884c\uff08\u8bf7\u6838\u5bf9\u540e\u52fe\u9009\u201c\u4eba\u5de5\u786e\u8ba4\u201d\uff09\u3002" : "\u8bf7\u5148\u52fe\u9009\u5de6\u4fa7\u201c\u6279\u9009\u201d\u590d\u9009\u6846\u3002");
      });
    }

    var tbody = byId("roles-tbody");
    if (tbody) {
      tbody.addEventListener("click", function(ev) {
        var btn = ev.target && ev.target.closest ? ev.target.closest(".btn-adopt") : null;
        if (!btn) return;
        var idx = Number(btn.getAttribute("data-row-idx"));
        var b = activeBoard();
        if (b && b.rows[idx]) {
          adoptInferredForRow(b.rows[idx]);
          renderTable();
        }
      });

      tbody.addEventListener("change", function(ev) {
        var target = ev.target;
        if (!target || !target.getAttribute) return;
        var idx = Number(target.getAttribute("data-row-idx"));
        var b = activeBoard();
        var r = b && b.rows[idx];
        if (!r) return;

        if (target.classList.contains("batch-sel-chk")) {
          r._batchSelected = Boolean(target.checked);
        } else if (target.classList.contains("row-confirm-chk")) {
          r._confirmedChecked = Boolean(target.checked);
          renderBadgesAndTabs();
          renderTable();
        } else if (target.classList.contains("row-preset-sel") && target.value) {
          applyPresetToRow(r, target.value);
          renderTable();
        } else if (target.classList.contains("inp-protocol")) {
          r._edit.protocol = target.value;
          var valid = PROTO_ROLES[String(target.value).toUpperCase()] || [];
          if (valid.indexOf(r._edit.role) === -1) {
            r._edit.role = valid.length === 1 ? valid[0] : "TODO";
          }
          renderTable();
        } else if (target.classList.contains("inp-role")) {
          r._edit.role = target.value;
        }
      });

      tbody.addEventListener("input", function(ev) {
        var target = ev.target;
        if (!target || !target.getAttribute) return;
        var idx = Number(target.getAttribute("data-row-idx"));
        var b = activeBoard();
        var r = b && b.rows[idx];
        if (!r) return;
        if (target.classList.contains("inp-vnom")) r._edit.voltage_nom_mv = target.value;
        else if (target.classList.contains("inp-vtol")) r._edit.max_tolerant_mv = target.value;
        else if (target.classList.contains("inp-curr")) r._edit.current_ma = target.value;
        else if (target.classList.contains("inp-signal")) r._edit.signal = target.value;
        else if (target.classList.contains("inp-notes")) r._edit.notes = target.value;
        else if (target.classList.contains("inp-extra")) r._edit[target.getAttribute("data-extra")] = target.value;
      });
    }

    var btnExport = byId("btn-export-confirmations");
    if (btnExport) btnExport.addEventListener("click", handleExport);
    var btnCopy = byId("btn-copy-confirmations");
    if (btnCopy) btnCopy.addEventListener("click", handleCopy);
  }

  renderBadgesAndTabs();
  renderTable();
  bindEvents();
})();
