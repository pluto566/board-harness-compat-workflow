(function() {
  "use strict";
  const DATA = JSON.parse(document.getElementById("viewer-data").textContent);
  const state = {
    mode: DATA.default_mode || "diff",
    face: DATA.default_face || "mating_face",
    boardId: DATA.default_target_board,
    solIdx: 0,
    diffOnly: false,
    signalFilter: "ALL"
  };

  function styleKeyToGroup(sk) {
    if (sk === "PWR" || sk === "PWR_HV") return "PWR";
    if (sk === "GND") return "GND";
    if (sk === "UART_TX" || sk === "UART_RX") return "UART";
    if (sk === "I2C" || sk === "SPI") return sk;
    if (sk === "CAN_DIFF" || sk === "DIFF_ALT") return "CAN_DIFF";
    return "OTHER";
  }

  function hintToGroup(hint) {
    const h = String(hint || "").toUpperCase();
    if (!h) return "OTHER";
    if (h.includes("24V") || h.includes("12V") || h.includes("PWR") || h.includes("VCC") || h.includes("3V3") || h.includes("5V")) return "PWR";
    if (h.includes("GND")) return "GND";
    if (h.includes("CAN") || h.includes("DIFF") || h.includes("485")) return "CAN_DIFF";
    if (h.includes("SPI")) return "SPI";
    if (h.includes("I2C")) return "I2C";
    if (h.includes("TX") || h.includes("RX") || h.includes("UART")) return "UART";
    return "OTHER";
  }

  const FACE_LABELS = {
    mating_face: "插合面 (Mating Face)",
    wire_side: "导线进入面 / 线侧 (Wire Side, 镜像)",
    mounting_surface: "PCB 安装面 (Mounting Surface)",
    solder_side: "PCB 焊接面 (Solder Side, 镜像)"
  };
  const MODE_LABELS = {
    diff: "Diff 对比视图（虚线=改前 / 实线=改后）",
    before: "Before 改前原始线序",
    after: "After 改后目标线序"
  };

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function trunc(s, n) {
    const t = String(s || "");
    return t.length <= n ? t : t.slice(0, Math.max(1, n - 1)) + "…";
  }
  function slotMetrics(maxC) {
    if (maxC <= 6) return [52, 36, 26, 11.0];
    if (maxC <= 16) return [36, 34, 22, 10.5];
    if (maxC <= 40) return [28, 32, 20, 9.8];
    return [24, 28, 18, 9.0];
  }
  function resolveEndBoard(endId, singleTarget) {
    if (endId === DATA.order.host_end_id) {
      return [DATA.order.host_board_id, DATA.order.host_connector_ref];
    }
    if (singleTarget && state.boardId && DATA.boards[state.boardId]) {
      const tb = DATA.target_boards.find(x => x.board_id === state.boardId);
      if (tb) return [tb.board_id, tb.connector_ref];
      const cs = Object.keys(DATA.boards[state.boardId].connectors);
      return [state.boardId, cs[0] || "J1"];
    }
    const defBid = (DATA.order.target_end_defaults || {})[endId];
    if (defBid && DATA.boards[defBid]) {
      const tb = DATA.target_boards.find(x => x.board_id === defBid && x.end_id === endId);
      if (tb) return [defBid, tb.connector_ref];
      const cs = Object.keys(DATA.boards[defBid].connectors);
      return [defBid, cs[0] || "J1"];
    }
    if (state.boardId && DATA.boards[state.boardId]) {
      const cs = Object.keys(DATA.boards[state.boardId].connectors);
      return [state.boardId, cs[0] || "J1"];
    }
    return [null, "J1"];
  }

  function findingCodes(haz) {
    return Array.from(new Set((haz.findings || []).map(f => f.code).filter(Boolean)));
  }

  function unverifiedGeometryEnds(rightEnds, singleTarget) {
    const out = [];
    rightEnds.forEach(e => {
      const [bid, cref] = resolveEndBoard(e.end_id, singleTarget);
      const conn = bid && DATA.boards[bid] ? DATA.boards[bid].connectors[cref] : null;
      if (conn && conn.geometry_verified === false) out.push(bid + "." + cref);
    });
    return out;
  }

  function setMechBadge(labels, show) {
    const badge = document.getElementById("mech-badge");
    if (!badge) return;
    badge.hidden = !show || !labels.length;
    if (badge.hidden) { badge.textContent = ""; return; }
    badge.textContent = "仅电气通过 · 机械未验证（geometry_verified=false）: " + labels.join(", ");
  }

  function renderBanner(sol, rightEnds, singleTarget) {
    const el = document.getElementById("hazard-banner");
    const hState = state.mode === "before" ? "before" : "after";
    const msgs = [];
    let worst = "SAFE";
    const rank = { SAFE: 0, S3: 1, S2: 2, S1: 3, S0: 4 };
    rightEnds.forEach(e => {
      const [bid] = resolveEndBoard(e.end_id, singleTarget);
      if (!bid) return;
      const haz = DATA.hazards[sol.harness_id + "|" + bid + "|" + hState];
      if (haz) {
        if (rank[haz.max_severity] > rank[worst]) worst = haz.max_severity;
        if (haz.max_severity !== "SAFE") {
          const codes = findingCodes(haz);
          const kind = codes.length ? codes.join(" / ") : haz.hazard_class;
          const detail = (haz.findings || []).map(f => "[" + f.severity + ":" + f.code + "] " + f.message).join("；");
          msgs.push(bid + " (" + haz.max_severity + " " + kind + ")" + (detail ? ": " + detail : ""));
        }
      }
    });
    if (DATA.unsat && state.mode !== "before") {
      msgs.unshift("UNSAT 冲突: " + DATA.unsat.reason);
      let beforeWorst = null;
      rightEnds.forEach(e => {
        const [bid] = resolveEndBoard(e.end_id, singleTarget);
        if (!bid) return;
        const beforeHaz = DATA.hazards[sol.harness_id + "|" + bid + "|before"];
        if (beforeHaz && (beforeWorst === null || rank[beforeHaz.max_severity] > rank[beforeWorst])) {
          beforeWorst = beforeHaz.max_severity;
        }
      });
      worst = (beforeWorst === null || beforeWorst === "SAFE") ? "UNSAT" : beforeWorst;
    }
    const geometryUnverified = unverifiedGeometryEnds(rightEnds, singleTarget);
    const electricalClear = worst === "SAFE";
    setMechBadge(geometryUnverified, electricalClear);
    if (electricalClear && geometryUnverified.length) {
      msgs.push("仅电气通过 · 机械未验证（geometry_verified=false）: " + geometryUnverified.join(", "));
    }
    el.className = "hazard-strip show " + (
      worst === "S0" || worst === "UNSAT" ? "hazard-s0" : worst === "S1" ? "hazard-s1" : worst === "S2" ? "hazard-s2" : "hazard-safe"
    );
    if (msgs.length) {
      el.innerHTML = "<strong>[" + esc(worst) + " 危害/冲突提示]</strong> " + esc(msgs.join(" ｜ "));
    } else {
      el.innerHTML = "当前板卡视图（<code>" + esc(state.boardId) + "</code> · " + esc(hState) + "）未检出 S0/S1/S2 危害。";
    }
  }

  function buildSvg() {
    const sol = DATA.solutions[state.solIdx] || DATA.solutions[0];
    const beforeTopo = sol.before_topology;
    const afterTopo = sol.after_topology || beforeTopo;
    const baseTopo = afterTopo || beforeTopo;
    if (!baseTopo) return;

    const hostEndId = DATA.order.host_end_id;
    let leftEnds = baseTopo.ends.filter(e => e.end_id === hostEndId);
    let rightEnds = baseTopo.ends.filter(e => e.end_id !== hostEndId);
    if (!leftEnds.length && baseTopo.ends.length) {
      leftEnds = [baseTopo.ends[0]];
      rightEnds = baseTopo.ends.slice(1);
    }
    const singleTarget = rightEnds.length === 1;
    renderBanner(sol, rightEnds, singleTarget);

    let maxCirc = 4;
    baseTopo.ends.forEach(e => {
      maxCirc = Math.max(maxCirc, e.circuits || 4);
      const sp = DATA.housing_specs[e.housing_part];
      if (sp) maxCirc = Math.max(maxCirc, sp.circuits);
    });
    const [slotStep, boxW, boxH, fontSz] = slotMetrics(maxCirc);
    const canvasW = 1240, topMargin = 104, bottomMargin = 64, gap = 92;

    function housingH(e) {
      const sp = DATA.housing_specs[e.housing_part];
      const v = sp ? (sp.views[state.face] || sp.views.mating_face) : null;
      const cnt = v ? v.order.length : Math.max(1, e.circuits || 4);
      return Math.max(1, cnt) * slotStep + 56;
    }
    const leftTotalH = leftEnds.reduce((a, e) => a + housingH(e), 0) + gap * Math.max(0, leftEnds.length - 1);
    const rightTotalH = rightEnds.reduce((a, e) => a + housingH(e), 0) + gap * Math.max(0, rightEnds.length - 1);
    const contentH = Math.max(leftTotalH, rightTotalH, 200);
    const canvasH = topMargin + contentH + bottomMargin;

    const hState = state.mode === "before" ? "before" : "after";
    const s0Cav = new Set(), s0Cond = new Set(), s1Cond = new Set(), confCav = new Set();
    const s0NetGroups = [];
    const endPinMaps = {};
    [...leftEnds, ...rightEnds].forEach(e => {
      const [bid, cref] = resolveEndBoard(e.end_id, singleTarget);
      const bconn = bid && DATA.boards[bid] ? DATA.boards[bid].connectors[cref] : null;
      endPinMaps[e.end_id] = bconn ? bconn.pins : {};
    });
    rightEnds.forEach(e => {
      const [bid] = resolveEndBoard(e.end_id, singleTarget);
      if (!bid) return;
      const haz = DATA.hazards[sol.harness_id + "|" + bid + "|" + hState];
      if (haz && haz.findings) {
        haz.findings.forEach(f => {
          (f.conductor_ids || []).forEach(c => { if (f.severity === "S0") s0Cond.add(c); else if (f.severity === "S1") s1Cond.add(c); });
          (f.cavity_ids || []).forEach(c => { if (f.severity === "S0") s0Cav.add(e.end_id + ":" + c); else if (f.severity === "S1" || f.severity === "S2") confCav.add(e.end_id + ":" + c); });
          if (f.severity === "S0" && f.net_names && f.net_names.length) s0NetGroups.push(new Set(f.net_names.map(String)));
        });
      }
    });
    const activeTopoS0 = state.mode === "before" ? beforeTopo : (afterTopo || beforeTopo);
    if (activeTopoS0 && activeTopoS0.conductors) {
      activeTopoS0.conductors.forEach(c => {
        const cid = c.conductor_id;
        const activeTerms = (c.terminals || []).filter(t => !t.parked);
        let matched = s0Cond.has(cid);
        if (!matched) {
          for (const t of activeTerms) {
            if (s0Cav.has(t.end_id + ":" + t.cavity_id)) { matched = true; break; }
          }
        }
        if (!matched && s0NetGroups.length) {
          const wNets = new Set();
          activeTerms.forEach(t => {
            const p = (endPinMaps[t.end_id] || {})[t.cavity_id];
            if (p && p.net_name) wNets.add(String(p.net_name));
          });
          for (const ng of s0NetGroups) {
            if (ng.size >= 2 && Array.from(ng).every(n => wNets.has(n))) { matched = true; break; }
          }
        }
        if (matched) {
          s0Cond.add(cid);
          activeTerms.forEach(t => s0Cav.add(t.end_id + ":" + t.cavity_id));
        }
      });
    }
    if (DATA.unsat) {
      (DATA.unsat.findings || []).forEach(f => (f.cavity_ids || []).forEach(c => rightEnds.forEach(e => confCav.add(e.end_id + ":" + c))));
      (DATA.unsat.hall_witnesses || []).forEach(hw => (hw.right_neighbors || []).forEach(c => rightEnds.forEach(e => confCav.add(e.end_id + ":" + c))));
    }

    const physLocks = new Set(), emptyLocks = new Set();
    Object.entries(DATA.locks_by_end || {}).forEach(([eid, b]) => {
      (b.physical || []).forEach(x => physLocks.add(eid + ":" + x.cavity));
      (b.visual || []).forEach(x => { if (x.cavity) physLocks.add(eid + ":" + x.cavity); });
      (b.empty || []).forEach(x => emptyLocks.add(eid + ":" + x.cavity));
    });

    const out = [
      `<svg id="wiring-svg" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${canvasW} ${canvasH}" width="100%" style="max-width:${canvasW}px;height:auto;display:block;margin:0 auto;">`,
      `<defs><marker id="arrow-dir" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#475569"/></marker></defs>`,
      `<rect x="0" y="0" width="${canvasW}" height="${canvasH}" rx="8" fill="#ffffff"/>`,
      `<rect x="394" y="${topMargin - 12}" width="452" height="${contentH + 24}" rx="8" fill="#f8fafc" stroke="#d8e0ea" stroke-width="1"/>`,
      `<rect x="400" y="${topMargin - 6}" width="440" height="${contentH + 12}" rx="5" fill="none" stroke="#e6ecf2" stroke-width="1" stroke-dasharray="2 4"/>`,
      `<text x="20" y="28" font-size="13" font-weight="700" fill="#0f172a">视角：${esc(FACE_LABELS[state.face] || state.face)} ｜ 模式：${esc(MODE_LABELS[state.mode] || state.mode)}</text>`,
      `<text x="${canvasW - 20}" y="28" text-anchor="end" font-size="13" fill="#475569">线束 ${esc(sol.harness_id)} ｜ 判定 ${esc(sol.verdict)} ｜ 动针 ${sol.moved_terminals} ｜ 点击任意针脚/导线查看证据链</text>`
    ];

    const anchors = {};
    function drawSide(ends, side, totalH) {
      let yCur = topMargin + (contentH - totalH) / 2.0;
      ends.forEach(e => {
        const eid = e.end_id;
        const sp = DATA.housing_specs[e.housing_part];
        const v = sp ? (sp.views[state.face] || sp.views.mating_face) : null;
        const grid = v ? v.grid : [Array.from({length: Math.max(1, e.circuits || 4)}, (_, i) => String(i + 1))];
        const mirrored = v ? !!v.mirrored : false;
        const keyFeat = sp ? sp.key_feature : "unknown";
        const rows = Math.max(1, grid.length);
        const totalSlots = grid.reduce((s, r) => s + r.length, 0);
        const hBox = Math.max(1, totalSlots) * slotStep + 56;
        const hx = rows >= 2 ? (side === "left" ? 272 : 852) : (side === "left" ? 292 : 872);
        const hw = rows >= 2 ? 116 : 76;
        const hy = yCur;
        const [bid, cref] = resolveEndBoard(eid, singleTarget);
        const bconn = bid && DATA.boards[bid] ? DATA.boards[bid].connectors[cref] : null;
        const pinsMap = bconn ? bconn.pins : {};

        const titleX = hx + hw / 2.0;
        const bLbl = bid ? (bid + "." + cref) : (e.board_slot || eid);
        const boardPart = bconn && bconn.part_number ? bconn.part_number : "-";
        const harnessPart = e.housing_part || "-";
        out.push(`<text data-role="conn-title" data-end="${esc(eid)}" x="${titleX.toFixed(1)}" y="${(hy - 40).toFixed(1)}" text-anchor="middle" font-size="13" font-weight="700" fill="#0f172a">端 ${esc(eid)} · ${esc(bLbl)}</text>`);
        out.push(`<text data-role="conn-subtitle" data-end="${esc(eid)}" x="${titleX.toFixed(1)}" y="${(hy - 22).toFixed(1)}" text-anchor="middle" font-size="10.5" fill="#475569">板端: ${esc(trunc(boardPart, 20))} ｜ 线束端: ${esc(trunc(harnessPart, 20))} (${esc(sp ? sp.pitch_text : "-")})${mirrored ? " [镜像]" : ""}</text>`);
        out.push(`<rect data-role="housing-body" data-end="${esc(eid)}" x="${hx}" y="${hy.toFixed(1)}" width="${hw}" height="${hBox.toFixed(1)}" rx="10" fill="#ffffff" stroke="#1e293b" stroke-width="2"/>`);
        out.push(`<rect x="${hx + 4}" y="${(hy + 4).toFixed(1)}" width="${hw - 8}" height="${(hBox - 8).toFixed(1)}" rx="7" fill="#f8fafc" stroke="#e6ecf2" stroke-width="1"/>`);
        const bossY = mirrored ? (hy + hBox - 2) : (hy - 6);
        out.push(`<rect data-role="key-boss" data-end="${esc(eid)}" x="${(hx + hw / 2 - 14).toFixed(1)}" y="${bossY.toFixed(1)}" width="28" height="8" rx="3" fill="#dc2626" stroke="#ffffff" stroke-width="1"/>`);
        const keyLblY = mirrored ? (hy + hBox + 22) : (hy + 16);
        out.push(`<text data-role="key-label" data-end="${esc(eid)}" x="${titleX.toFixed(1)}" y="${keyLblY.toFixed(1)}" text-anchor="middle" font-size="10" font-weight="600" fill="#b91c1c">KEY: ${esc(trunc(keyFeat, 18))}</text>`);

        const arrX = side === "left" ? (hx - 8) : (hx + hw + 8);
        let ya1 = hy + 32, ya2 = hy + hBox - 18;
        if (mirrored) { const t = ya1; ya1 = ya2; ya2 = t; }
        out.push(`<line x1="${arrX}" y1="${ya1.toFixed(1)}" x2="${arrX}" y2="${ya2.toFixed(1)}" stroke="#94a3b8" stroke-width="1.5" marker-end="url(#arrow-dir)"/>`);

        const cols = Math.max(...grid.map(r => r.length), 1);
        for (let ci = 0; ci < cols; ci++) {
          for (let ri = 0; ri < rows; ri++) {
            if (ci >= grid[ri].length) continue;
            const cav = grid[ri][ci];
            const slotIdx = ci * rows + ri;
            const cy = hy + 34 + slotIdx * slotStep + slotStep / 2.0;
            const cx = rows >= 2 ? (hx + 30 + (mirrored ? (rows - 1 - ri) : ri) * 56) : (hx + hw / 2.0);
            const pin = pinsMap[cav] || null;
            const key = eid + ":" + cav;
            const isEL = emptyLocks.has(key), isPL = physLocks.has(key), isS0 = s0Cav.has(key), isConf = confCav.has(key);
            const isNC = pin && pin.style_key === "NC";
            const fill = pin ? pin.bg_color : "#ffffff";
            const stroke = isS0 ? "#dc2626" : (pin ? pin.color : "#64748b");
            const dash = (isNC || isEL || isConf) ? ' stroke-dasharray="3 2"' : "";
            const sw = (isS0 || isConf) ? "2.5" : "1.5";
            const wireX = side === "left" ? (hx + hw) : hx;
            const outerX = side === "left" ? (hx - 14) : (hx + hw + 14);

            out.push(`<line x1="${cx.toFixed(1)}" y1="${cy.toFixed(1)}" x2="${wireX.toFixed(1)}" y2="${cy.toFixed(1)}" stroke="#cbd5e1" stroke-width="1"/>`);
            out.push(`<line x1="${cx.toFixed(1)}" y1="${cy.toFixed(1)}" x2="${outerX.toFixed(1)}" y2="${cy.toFixed(1)}" stroke="#cbd5e1" stroke-width="1"/>`);
            const cavSigGroup = pin ? styleKeyToGroup(pin.style_key) : "OTHER";
            out.push(`<g class="cavity-hit${isS0 ? " s0-pulse" : ""}" data-kind="pin" data-sig-group="${esc(cavSigGroup)}" data-end="${esc(eid)}" data-board="${esc(bid || "")}" data-conn="${esc(cref)}" data-cavity="${esc(cav)}" style="cursor:pointer;">`);
            if (isS0 || isConf) {
              out.push(`<rect x="${(cx - boxW/2 - 3).toFixed(1)}" y="${(cy - boxH/2 - 3).toFixed(1)}" width="${boxW + 6}" height="${boxH + 6}" rx="6" fill="none" stroke="#dc2626" stroke-width="1.8" stroke-dasharray="4 2"/>`);
            }
            out.push(`<rect x="${(cx - boxW/2).toFixed(1)}" y="${(cy - boxH/2).toFixed(1)}" width="${boxW}" height="${boxH}" rx="4" fill="${fill}" stroke="${stroke}" stroke-width="${sw}"${dash}/>`);
            if (cav === "1" || cav === "A1") {
              const px0 = cx - boxW/2, py0 = cy - boxH/2;
              out.push(`<polygon points="${px0.toFixed(1)},${py0.toFixed(1)} ${(px0+7).toFixed(1)},${py0.toFixed(1)} ${px0.toFixed(1)},${(py0+7).toFixed(1)}" fill="#d97706"/>`);
            }
            out.push(`<text x="${cx.toFixed(1)}" y="${(cy + fontSz * 0.35).toFixed(1)}" text-anchor="middle" font-size="${fontSz}" font-weight="700" fill="#0f172a">${esc(cav)}</text>`);
            const iconX = side === "left" ? (cx + boxW/2 + 5) : (cx - boxW/2 - 11);
            if (isPL) {
              out.push(`<g transform="translate(${iconX.toFixed(1)},${(cy - 6).toFixed(1)})" class="lock-icon"><rect x="1" y="5" width="8" height="6" rx="1" fill="#b91c1c"/><path d="M2.5 5 V3 A2.5 2.5 0 0 1 7.5 3 V5" fill="none" stroke="#b91c1c" stroke-width="1.5"/></g>`);
            } else if (isEL) {
              out.push(`<g transform="translate(${iconX.toFixed(1)},${(cy - 6).toFixed(1)})" class="empty-lock-icon"><circle cx="5" cy="6" r="4.5" fill="#fff" stroke="#b91c1c" stroke-width="1.4"/><line x1="2" y1="9" x2="8" y2="3" stroke="#b91c1c" stroke-width="1.4"/></g>`);
            }
            const align = side === "left" ? "end" : "start";
            if (pin) {
              const devTag = pin.device_pins.length ? pin.device_pins[0] : ("P" + pin.pad_id);
              let vShort = "";
              if (pin.protocol === "PWR" && pin.voltage_nom_mv != null) {
                const mv = pin.voltage_nom_mv;
                vShort = mv % 1000 === 0 ? (" " + (mv / 1000) + "V") : (" " + (mv / 1000).toFixed(1) + "V");
              }
              const lbl = trunc(pin.net_name + vShort + " · " + devTag, 28);
              const dotX = side === "left" ? (outerX - 6) : (outerX + 6);
              const txtX = side === "left" ? (outerX - 14) : (outerX + 14);
              out.push(`<circle cx="${dotX.toFixed(1)}" cy="${cy.toFixed(1)}" r="3.5" fill="${pin.color}"/>`);
              out.push(`<text x="${txtX.toFixed(1)}" y="${(cy + fontSz * 0.34).toFixed(1)}" text-anchor="${align}" font-size="${fontSz}" font-weight="600" fill="${pin.text_color}">${esc(lbl)}</text>`);
            } else {
              const txtX = side === "left" ? (outerX - 8) : (outerX + 8);
              out.push(`<text x="${txtX.toFixed(1)}" y="${(cy + fontSz * 0.34).toFixed(1)}" text-anchor="${align}" font-size="${fontSz}" fill="#64748b">空/未连接</text>`);
            }
            out.push(`</g>`);
            anchors[key] = { cx, cy, wireX, side, pin };
          }
        }
        yCur += hBox + gap;
      });
    }

    drawSide(leftEnds, "left", leftTotalH);
    drawSide(rightEnds, "right", rightTotalH);

    const bConds = Object.fromEntries((beforeTopo ? beforeTopo.conductors : []).map(c => [c.conductor_id, c]));
    const aConds = Object.fromEntries((afterTopo ? afterTopo.conductors : []).map(c => [c.conductor_id, c]));
    const allCids = Array.from(new Set([...Object.keys(bConds), ...Object.keys(aConds)])).sort();

    function wireColor(c) {
      for (const t of c.terminals) {
        const a = anchors[t.end_id + ":" + t.cavity_id];
        if (a && a.pin) return a.pin.color;
      }
      return "#475569";
    }
    function wireSigGroup(c) {
      for (const t of c.terminals) {
        const a = anchors[t.end_id + ":" + t.cavity_id];
        if (a && a.pin && a.pin.style_key !== "NC") return styleKeyToGroup(a.pin.style_key);
      }
      return hintToGroup(c.signal_hint);
    }
    function termSig(c) {
      if (!c) return "";
      return c.terminals.map(t => t.end_id + ":" + t.cavity_id + ":" + (t.parked ? 1 : 0)).sort().join("|");
    }
    const layerGhost = [], layerNormal = [], layerChanged = [], layerS0 = [], pillSpecs = [];
    function bezierPt(x1, y1, c1x, c1y, c2x, c2y, x2, y2, t) {
      const u = 1.0 - t;
      return [
        u*u*u*x1 + 3*u*u*t*c1x + 3*u*t*t*c2x + t*t*t*x2,
        u*u*u*y1 + 3*u*u*t*c1y + 3*u*t*t*c2y + t*t*t*y2
      ];
    }
    function drawWire(c, idx, isGhost, isChanged, tag) {
      const pts = c.terminals.filter(t => !t.parked).map(t => anchors[t.end_id + ":" + t.cavity_id]).filter(Boolean);
      if (!pts.length) return;
      const cid = c.conductor_id;
      const isS0W = s0Cond.has(cid) && !isGhost;
      const isS1W = s1Cond.has(cid) && !isGhost;
      const stroke = isS0W ? "#dc2626" : wireColor(c);
      const sw = isGhost ? "2.0" : (isS0W ? "3.6" : (isChanged ? "3.4" : "2.1"));
      const dash = isGhost ? ' stroke-dasharray="6 4"' : (isS1W ? ' stroke-dasharray="8 3"' : (c.shield_of ? ' stroke-dasharray="4 3"' : ""));
      const op = isGhost ? "0.38" : "0.95";
      const cls = "wire-hit " + (isGhost ? "wire-before" : "wire-after") + (isS0W ? " s0-pulse" : "") + (isChanged ? " wire-changed" : "");
      const targetLayer = isGhost ? layerGhost : (isS0W ? layerS0 : (isChanged ? layerChanged : layerNormal));
      const wSigGroup = wireSigGroup(c);
      const spread = ((idx % 7) - 3) * 18;
      const seg = [`<g class="${cls}" data-kind="wire" data-sig-group="${esc(wSigGroup)}" data-cid="${esc(cid)}" style="cursor:pointer;">`];
      if (pts.length === 1) {
        const a0 = pts[0], dx = a0.side === "left" ? 60 : -60;
        seg.push(`<line x1="${a0.wireX.toFixed(1)}" y1="${a0.cy.toFixed(1)}" x2="${(a0.wireX + dx).toFixed(1)}" y2="${a0.cy.toFixed(1)}" stroke="${stroke}" stroke-width="${sw}" stroke-dasharray="4 3" opacity="${op}"/>`);
        seg.push(`<circle cx="${(a0.wireX + dx).toFixed(1)}" cy="${a0.cy.toFixed(1)}" r="4" fill="#fff" stroke="${stroke}" stroke-width="1.8"/>`);
      } else if (pts.length === 2) {
        const [a0, a1] = pts;
        const c1x = a0.wireX + (a1.wireX - a0.wireX) * 0.38 + spread;
        const c2x = a0.wireX + (a1.wireX - a0.wireX) * 0.62 + spread;
        const d = `M ${a0.wireX.toFixed(1)} ${a0.cy.toFixed(1)} C ${c1x.toFixed(1)} ${a0.cy.toFixed(1)}, ${c2x.toFixed(1)} ${a1.cy.toFixed(1)}, ${a1.wireX.toFixed(1)} ${a1.cy.toFixed(1)}`;
        seg.push(`<path d="${d}" fill="none" stroke="transparent" stroke-width="11"/>`);
        seg.push(`<path d="${d}" fill="none" stroke="${stroke}" stroke-width="${sw}" stroke-linecap="round"${dash} opacity="${op}"/>`);
        if ((isChanged || isS0W) && !isGhost) {
          const btxt = isS0W ? ("S0! " + cid) : (tag || cid);
          const bw = Math.max(54.0, btxt.length * 6.8 + 16.0);
          pillSpecs.push({
            cid, text: btxt, w: bw, h: 18.0,
            fill: isS0W ? "#dc2626" : "#1d4ed8",
            isS0: isS0W,
            sigGroup: wSigGroup,
            curve: [a0.wireX, a0.cy, c1x, a0.cy, c2x, a1.cy, a1.wireX, a1.cy]
          });
        }
      } else {
        const hubX = 610.0 + spread * 0.7;
        const hubY = pts.reduce((s, p) => s + p.cy, 0) / pts.length;
        pts.forEach(a => {
          const cm = (a.wireX + hubX) / 2.0;
          const d = `M ${a.wireX.toFixed(1)} ${a.cy.toFixed(1)} C ${cm.toFixed(1)} ${a.cy.toFixed(1)}, ${cm.toFixed(1)} ${hubY.toFixed(1)}, ${hubX.toFixed(1)} ${hubY.toFixed(1)}`;
          seg.push(`<path d="${d}" fill="none" stroke="transparent" stroke-width="11"/>`);
          seg.push(`<path d="${d}" fill="none" stroke="${stroke}" stroke-width="${sw}" stroke-linecap="round"${dash} opacity="${op}"/>`);
        });
        seg.push(`<circle cx="${hubX.toFixed(1)}" cy="${hubY.toFixed(1)}" r="5.5" fill="${stroke}" stroke="#fff" stroke-width="1.5"/>`);
        if (!isGhost) seg.push(`<text x="${hubX.toFixed(1)}" y="${(hubY - 9).toFixed(1)}" text-anchor="middle" font-size="9" font-weight="700" fill="${stroke}">Y:${esc(cid)}</text>`);
      }
      seg.push(`</g>`);
      targetLayer.push(seg.join(""));
    }

    allCids.forEach((cid, idx) => {
      const bc = bConds[cid], ac = aConds[cid];
      const changed = termSig(bc) !== termSig(ac);
      if (state.diffOnly && (state.mode === "diff" || state.mode === "after") && !changed) {
        return;
      }
      if (state.mode === "before") {
        if (bc) drawWire(bc, idx, false, false, cid);
      } else if (state.mode === "after") {
        if (ac) drawWire(ac, idx, false, changed, cid);
      } else {
        if (changed && bc) drawWire(bc, idx, true, true, cid);
        if (ac) {
          let tag = cid;
          if (changed && bc) {
            const bm = Object.fromEntries(bc.terminals.map(t => [t.end_id, t.cavity_id]));
            const am = Object.fromEntries(ac.terminals.map(t => [t.end_id, t.cavity_id]));
            const diffs = Array.from(new Set([...Object.keys(bm), ...Object.keys(am)])).sort()
              .filter(e => bm[e] !== am[e]).map(e => e + ":" + (bm[e] || "-") + "→" + (am[e] || "-"));
            if (diffs.length) tag = cid + " " + diffs[0];
          }
          drawWire(ac, idx, false, changed, tag);
        }
      }
    });

    out.push(...layerGhost, ...layerNormal, ...layerChanged, ...layerS0);

    pillSpecs.sort((a, b) => {
      if (a.isS0 !== b.isS0) return a.isS0 ? -1 : 1;
      const ma = Math.round(((a.curve[1] + a.curve[7]) / 2.0) * 10) / 10;
      const mb = Math.round(((b.curve[1] + b.curve[7]) / 2.0) * 10) / 10;
      if (ma !== mb) return ma - mb;
      if (a.curve[1] !== b.curve[1]) return a.curve[1] - b.curve[1];
      return a.cid.localeCompare(b.cid);
    });
    const placedPills = [];
    const minPy = topMargin + 8, maxPy = canvasH - bottomMargin - 8;
    const dyCands = [0, -14, 14, -28, 28, -42, 42, -56, 56];
    pillSpecs.forEach(p => {
      const [x1, y1, c1x, c1y, c2x, c2y, x2, y2] = p.curve;
      const bw = p.w, bh = p.h;
      const tCands = y1 < y2 - 1
        ? [0.34, 0.24, 0.42, 0.66, 0.76, 0.18, 0.82, 0.50]
        : (y1 > y2 + 1 ? [0.66, 0.76, 0.58, 0.34, 0.24, 0.82, 0.18, 0.50] : [0.50, 0.36, 0.64, 0.24, 0.76, 0.18, 0.82]);
      const minPx = 404.0 + bw / 2.0, maxPx = 836.0 - bw / 2.0;
      const collides = (cx, cy) => placedPills.some(([px, py, pw, ph]) =>
        Math.abs(cx - px) < (bw + pw) / 2.0 + 8.0 && Math.abs(cy - py) < (bh + ph) / 2.0 + 4.0
      );
      let chosen = null;
      for (const dy of dyCands) {
        for (const t of tCands) {
          const [ax, ay] = bezierPt(x1, y1, c1x, c1y, c2x, c2y, x2, y2, t);
          const cx = Math.max(minPx, Math.min(maxPx, ax));
          const cy = Math.max(minPy, Math.min(maxPy, ay + dy));
          if (!collides(cx, cy)) { chosen = [cx, cy, ax, ay]; break; }
        }
        if (chosen) break;
      }
      if (!chosen) {
        const [ax, ay] = bezierPt(x1, y1, c1x, c1y, c2x, c2y, x2, y2, tCands[0]);
        chosen = [Math.max(minPx, Math.min(maxPx, ax)), Math.max(minPy, Math.min(maxPy, ay)), ax, ay];
      }
      const [cx, cy, ax, ay] = chosen;
      placedPills.push([cx, cy, bw, bh]);
      const pCls = "wire-hit wire-pill" + (p.isS0 ? " s0-pulse" : "");
      out.push(`<g class="${pCls}" data-kind="wire" data-sig-group="${esc(p.sigGroup || "OTHER")}" data-role="wire-pill" data-cid="${esc(p.cid)}" data-cx="${cx.toFixed(1)}" data-cy="${cy.toFixed(1)}" data-w="${bw.toFixed(1)}" data-h="${bh.toFixed(1)}" style="cursor:pointer;">`);
      if (Math.abs(cx - ax) > 8.0 || Math.abs(cy - ay) > 8.0) {
        out.push(`<line x1="${ax.toFixed(1)}" y1="${ay.toFixed(1)}" x2="${cx.toFixed(1)}" y2="${cy.toFixed(1)}" stroke="${p.fill}" stroke-width="1" stroke-dasharray="2 2" opacity="0.65"/>`);
      }
      out.push(`<rect x="${(cx - bw/2).toFixed(1)}" y="${(cy - bh/2).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" rx="9" fill="${p.fill}" stroke="#ffffff" stroke-width="1.5"/>`);
      out.push(`<text x="${cx.toFixed(1)}" y="${(cy + 3.5).toFixed(1)}" text-anchor="middle" font-size="10" font-weight="700" fill="#ffffff">${esc(p.text)}</text>`);
      out.push(`</g>`);
    });

    out.push("</svg>");
    const host = document.getElementById("svg-host");
    host.innerHTML = out.join("");
    applySignalFilter();
    renderOverviewDrawer();
    bindInteractions();
  }

  function applySignalFilter() {
    const svgEl = document.getElementById("wiring-svg");
    if (!svgEl) return;
    const active = state.signalFilter && state.signalFilter !== "ALL";
    svgEl.classList.toggle("has-sig-filter", Boolean(active));
    document.querySelectorAll("#svg-host .cavity-hit, #svg-host .wire-hit").forEach(el => {
      el.classList.toggle("is-sig-match", active && el.dataset.sigGroup === state.signalFilter);
    });
  }

  function kvTable(rows) {
    return '<table class="kv">' + rows.map(([k, v]) => `<tr><td>${esc(k)}</td><td>${v}</td></tr>`).join("") + "</table>";
  }

  function showPinDrawer(el) {
    const endId = el.dataset.end, bid = el.dataset.board, cref = el.dataset.conn, cav = el.dataset.cavity;
    const bconn = bid && DATA.boards[bid] ? DATA.boards[bid].connectors[cref] : null;
    const pin = bconn ? bconn.pins[cav] : null;
    const spec = bconn ? bconn.spec : null;
    const drawer = document.getElementById("drawer-body");
    let htmlStr = `<h3>孔位证据链：端 <code>${esc(endId)}</code> · 物理孔 <code>${esc(cav)}</code></h3>`;
    if (pin) {
      htmlStr += kvTable([
        ["板卡 / 连接器", `<code>${esc(bid)}.${esc(cref)}</code>`],
        ["PCB 焊盘 / 网络", `Pad <code>${esc(pin.pad_id)}</code> / Net <code>${esc(pin.net_name)}</code>`],
        ["信号与协议", `${esc(pin.signal_name)} (${esc(pin.protocol)} / ${esc(pin.role)} / ${esc(pin.bus_group)})`],
        ["电气电压/电流", `${esc(pin.voltage_text)} ｜ max_tol: ${pin.max_tolerant_mv != null ? pin.max_tolerant_mv + " mV" : "-"} ｜ ${pin.current_ma != null ? pin.current_ma + " mA" : "-"}`],
        ["隔离域 / 差分对", `${esc(pin.isolation_domain)} / ${esc(pin.diff_pair_id || "-")}`],
        ["串联器件追踪", pin.series_components.length ? esc(pin.series_components.join(" -> ")) : "直连 (无串联被动件)"],
        ["终端 IC 引脚", pin.device_pins.length ? `<code>${esc(pin.device_pins.join(", "))}</code> (${esc(pin.pin_names.join(", "))})` : "-"],
        ["连接器载流/线规", `${pin.cavity_rated_ma != null ? pin.cavity_rated_ma + " mA" : "-"} ｜ ${esc(pin.cavity_awg_range || "-")}`]
      ]);
      const srcRows = Object.entries(pin.sources || {}).map(([k, v]) => [k, `<code>${esc(v)}</code>`]);
      if (srcRows.length) htmlStr += `<h3>一手证据溯源</h3>` + kvTable(srcRows);
    } else {
      htmlStr += `<p class="drawer-hint">该孔位当前在板卡 <code>${esc(bid || "-")}</code> 上为空脚 / 未定义连接。</p>`;
    }
    if (spec) {
      htmlStr += `<h3>连接器规格与手册出处</h3>` + kvTable([
        ["型号 / 厂商", `<code>${esc(spec.part_number)}</code> (${esc(spec.manufacturer)} / ${esc(spec.series)})`],
        ["间距 / 排芯 / 键位", `${esc(spec.pitch_text)} ｜ ${spec.rows} 排 ${spec.circuits} 芯 ｜ ${esc(spec.key_feature)}`],
        ["手册引用", spec.citations.length ? esc(spec.citations.join(" ; ")) : "未登记引用"]
      ]);
    }
    htmlStr += renderRecheckCard();
    drawer.innerHTML = htmlStr;
    setDrawerDetail(true);
  }

  function showWireDrawer(el) {
    const cid = el.dataset.cid;
    const sol = DATA.solutions[state.solIdx] || DATA.solutions[0];
    const bc = (sol.before_topology ? sol.before_topology.conductors : []).find(c => c.conductor_id === cid);
    const ac = (sol.after_topology ? sol.after_topology.conductors : []).find(c => c.conductor_id === cid);
    const c = ac || bc;
    const mv = (sol.moves || []).filter(m => m.conductor_id === cid);
    const fmtTerms = x => x ? x.terminals.map(t => t.end_id + ":" + t.cavity_id + (t.parked ? "(parked)" : "")).join(" -> ") : "-";
    const statusLabelMap = {
      failed: "failed (通断实测未通过 · 禁止放行)",
      partial: "partial (仅部分实测 · 未完全验证)",
      measured: "measured (已完成台架通断实测)",
      unmeasured: "unmeasured (未台架实测)"
    };
    let contTxt = statusLabelMap[DATA.workspace.continuity_status] || (DATA.workspace.continuity_status + " (未台架实测)");
    if (c && c.terminals.length >= 2) {
      const k = c.terminals[0].end_id + ":" + c.terminals[0].cavity_id + "->" + c.terminals[1].end_id + ":" + c.terminals[1].cavity_id;
      const rec = (DATA.workspace.continuity_pairs || {})[k];
      if (rec) {
        const resTxt = rec.resistance_mohm != null ? rec.resistance_mohm + " mΩ" : "-";
        contTxt = rec.all_passed
          ? `已实测 ${resTxt} (${rec.instrument} / ${rec.operator})`
          : `实测未通过 (FAILED) ${resTxt} (${rec.instrument} / ${rec.operator})`;
      }
    }
    let htmlStr = `<h3>导线证据链：<code>${esc(cid)}</code></h3>` + kvTable([
      ["线规 / 载流 / 线长", `${c.awg} AWG ｜ ${c.rated_current_ma} mA ｜ ${c.length_mm} mm`],
      ["线色 / 信号提示", `${esc(c.wire_color || "-")} / ${esc(c.signal_hint || "-")}`],
      ["双绞 / 屏蔽", `${esc(c.twisted_pair_group || "-")} / ${esc(c.shield_of || "-")}`],
      ["改前连接 (Before)", `<code>${esc(fmtTerms(bc))}</code>`],
      ["改后连接 (After)", `<code>${esc(fmtTerms(ac))}</code>`],
      ["改针动作", mv.length ? esc(mv.map(m => m.end_id + ": " + m.action + " " + (m.from_cavity||"-") + "->" + (m.to_cavity||"-") + " (cost=" + m.cost + ")").join("; ")) : "无变更 (保留原位)"],
      ["通断实测状态", esc(contTxt)]
    ]);
    htmlStr += renderRecheckCard();
    document.getElementById("drawer-body").innerHTML = htmlStr;
    setDrawerDetail(true);
  }

  function renderRecheckCard() {
    const rc = DATA.recheck;
    if (!rc) return `<h3>独立复核证明</h3><p class="drawer-hint">未执行独立复核。</p>`;
    return `<h3>独立复核与认知诚实摘要</h3>` + kvTable([
      ["复核状态", rc.passed ? "PASSED (改后候选线序独立并查集+证书核验通过)" : "FAILED (改后候选线序复核未通过)"],
      ["改后合并网络 / S0-S2", `nets=${rc.merged_net_count} ｜ 改后 S0=${rc.s0_findings_count}, S1=${rc.s1_findings_count}, S2=${rc.s2_findings_count}`],
      ["复核口径", "以上计数仅针对改后候选线序；改前 S0/S1 危害见 Before 视图与危害矩阵，不因改后 S0=0 而消失"],
      ["对偶 / Hall 证书", `dual=${rc.dual_verified} ｜ hall=${rc.hall_verified}`],
      ["证据等级 / 通断", `<code>${esc(DATA.workspace.evidence_tier)}</code> ｜ <code>${esc(DATA.workspace.continuity_status)}</code>`],
      ["摘要说明", esc(rc.detail || "-")]
    ]);
  }

  function setDrawerDetail(isDetail) {
    const b = document.getElementById("btn-overview");
    if (b) b.hidden = !isDetail;
  }

  function uniqCount(arr) {
    return new Set((arr || []).map(String)).size;
  }

  function codeList(arr) {
    return (arr && arr.length) ? arr.map(x => `<code>${esc(x)}</code>`).join(" ") : "-";
  }

  function renderUnsatBlock() {
    const u = DATA.unsat;
    if (!u) return "";
    let h = `<div class="unsat-block"><div class="unsat-title">UNSAT 数学不可行证明（HallWitness）</div>`;
    h += `<div class="unsat-meta">阶段 <code>${esc(u.stage)}</code></div>`;
    h += `<div class="unsat-meta">原因 ${esc(u.reason)}</div>`;
    h += `<div class="unsat-meta">最小冲突板卡 ${codeList(u.minimal_conflict_boards)}</div>`;
    if ((u.minimal_unsat_constraints || []).length) {
      h += `<div class="unsat-meta">最小不可满足约束 ${codeList(u.minimal_unsat_constraints)}</div>`;
    }
    (u.hall_witnesses || []).forEach((hw, i) => {
      const ns = uniqCount(hw.right_neighbors), s = uniqCount(hw.left_set);
      h += `<div class="hall-item"><div class="hall-eq">HallWitness #${i + 1}: |N(S)| = ${ns} &lt; |S| = ${s}</div>`;
      h += `<div>左侧导线集合 S: ${codeList(hw.left_set)}</div>`;
      h += `<div>右侧邻居集合 N(S): ${codeList(hw.right_neighbors)}</div>`;
      h += `<div>冲突板卡: ${codeList(hw.target_boards)}</div>`;
      h += `<div>原因: ${esc(hw.reason || "-")}</div></div>`;
    });
    h += "</div>";
    const rel = (u.relaxations || []).slice().sort((a, b) => a.rank - b.rank);
    if (rel.length) {
      h += `<h3>MCS 放宽建议（按排名）</h3>`;
      rel.forEach(r => {
        const extra = [
          r.resulting_verdict ? "放宽后判定 " + r.resulting_verdict : "",
          "预估成本 " + r.estimated_cost,
          r.suggested_harness_id ? "建议线束 " + r.suggested_harness_id : "",
          r.suggested_moves != null ? "动针 " + r.suggested_moves : ""
        ].filter(Boolean).join(" ｜ ");
        h += `<div class="mcs-item"><strong>#${esc(r.rank)} ${esc(r.kind)}</strong> ${esc(r.description)}`;
        if ((r.relaxed_constraints || []).length) h += `<div>放宽约束: ${codeList(r.relaxed_constraints)}</div>`;
        h += `<div>${esc(extra)}</div></div>`;
      });
    }
    return h;
  }

  function renderRepinTable(sol) {
    const mv = (sol && sol.moves) || [];
    if (!mv.length) return "";
    const rows = mv.map(m => `<tr class="repin-row" tabindex="0" role="button" data-cid="${esc(m.conductor_id)}">`
      + `<td>${esc(m.step_order)}</td><td><code>${esc(m.conductor_id)}</code></td><td>${esc(m.end_id)}</td>`
      + `<td>${esc(m.action)} ${esc(m.from_cavity || "-")}→${esc(m.to_cavity || "-")}</td><td>${esc(m.cost)}</td></tr>`).join("");
    return `<h3>改针动作摘要表</h3><div class="unsat-meta">共 ${mv.length} 次动针，总成本 ${esc(sol.total_cost)}。点击一行高亮该导线并查看证据。</div>`
      + `<table class="repin-table"><thead><tr><th>步</th><th>导线</th><th>端</th><th>动作</th><th>成本</th></tr></thead><tbody>${rows}</tbody></table>`;
  }

  function selectWireByCid(cid) {
    const q = c => Array.from(document.querySelectorAll("#svg-host .wire-hit")).find(w => w.dataset.cid === cid && c(w));
    const el = q(w => w.classList.contains("wire-after")) || q(w => !w.classList.contains("wire-pill")) || q(() => true);
    if (!el) return;
    selectHitElement(el);
    showWireDrawer(el);
  }

  function renderOverviewDrawer() {
    const sol = DATA.solutions[state.solIdx] || DATA.solutions[0];
    const body = document.getElementById("drawer-body");
    body.innerHTML = renderUnsatBlock() + renderRepinTable(sol) + renderRecheckCard()
      + `<p class="drawer-hint">点击图中的孔位或导线查看证据链，未关联的线路会淡化。按 Esc 返回本概览。</p>`;
    setDrawerDetail(false);
    body.querySelectorAll(".repin-row").forEach(row => {
      row.addEventListener("click", () => selectWireByCid(row.dataset.cid));
      row.addEventListener("keydown", e => {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); selectWireByCid(row.dataset.cid); }
      });
    });
  }

  function markRelated(el) {
    const sol = DATA.solutions[state.solIdx] || DATA.solutions[0];
    const conds = [];
    const topos = state.mode === "before"
      ? [sol.before_topology]
      : (state.mode === "after" ? [sol.after_topology || sol.before_topology] : [sol.before_topology, sol.after_topology]);
    topos.forEach(t => { if (t) t.conductors.forEach(c => conds.push(c)); });
    const cids = new Set(), cavs = new Set();
    if (el.dataset.kind === "wire") {
      cids.add(el.dataset.cid);
    } else {
      const key = el.dataset.end + ":" + el.dataset.cavity;
      conds.forEach(c => {
        if (c.terminals.some(t => !t.parked && (t.end_id + ":" + t.cavity_id) === key)) cids.add(c.conductor_id);
      });
    }
    conds.forEach(c => {
      if (cids.has(c.conductor_id)) c.terminals.forEach(t => { if (!t.parked) cavs.add(t.end_id + ":" + t.cavity_id); });
    });
    const svgEl = document.getElementById("wiring-svg");
    if (svgEl) svgEl.classList.add("has-selection");
    document.querySelectorAll("#svg-host .wire-hit").forEach(w => {
      if (w !== el && cids.has(w.dataset.cid)) w.classList.add("is-related");
    });
    document.querySelectorAll("#svg-host .cavity-hit").forEach(c => {
      if (c !== el && cavs.has(c.dataset.end + ":" + c.dataset.cavity)) c.classList.add("is-related");
    });
  }

  function clearSelection() {
    document.querySelectorAll("#svg-host .is-selected").forEach(node => node.classList.remove("is-selected"));
    document.querySelectorAll("#svg-host .is-related").forEach(node => node.classList.remove("is-related"));
    const svgEl = document.getElementById("wiring-svg");
    if (svgEl) svgEl.classList.remove("has-selection");
  }

  function selectHitElement(el) {
    clearSelection();
    if (el) {
      el.classList.add("is-selected");
      markRelated(el);
    }
  }

  function bindInteractions() {
    document.querySelectorAll("#svg-host .cavity-hit").forEach(el => {
      el.addEventListener("click", () => {
        selectHitElement(el);
        showPinDrawer(el);
      });
    });
    document.querySelectorAll("#svg-host .wire-hit").forEach(el => {
      el.addEventListener("click", () => {
        selectHitElement(el);
        showWireDrawer(el);
      });
    });
  }

  document.addEventListener("keydown", e => {
    if (e.key === "Escape") {
      clearSelection();
      renderOverviewDrawer();
    }
  });

  document.querySelectorAll("#mode-group button").forEach(btn => {
    btn.addEventListener("click", () => {
      state.mode = btn.dataset.mode;
      document.querySelectorAll("#mode-group button").forEach(b => b.classList.toggle("active", b === btn));
      buildSvg();
    });
  });
  document.querySelectorAll("#face-group button").forEach(btn => {
    btn.addEventListener("click", () => {
      state.face = btn.dataset.face;
      document.querySelectorAll("#face-group button").forEach(b => b.classList.toggle("active", b === btn));
      buildSvg();
    });
  });
  document.getElementById("sel-board").addEventListener("change", e => {
    state.boardId = e.target.value;
    buildSvg();
  });
  document.getElementById("sel-solution").addEventListener("change", e => {
    state.solIdx = parseInt(e.target.value, 10) || 0;
    buildSvg();
  });
  const chkDiffOnly = document.getElementById("chk-diff-only");
  if (chkDiffOnly) {
    chkDiffOnly.addEventListener("change", () => {
      state.diffOnly = Boolean(chkDiffOnly.checked);
      buildSvg();
    });
  }
  document.querySelectorAll("#signal-filter-group button").forEach(btn => {
    btn.addEventListener("click", () => {
      state.signalFilter = btn.dataset.sig || "ALL";
      document.querySelectorAll("#signal-filter-group button").forEach(b => b.classList.toggle("active", b === btn));
      buildSvg();
    });
  });
  document.getElementById("btn-print").addEventListener("click", () => window.print());

  bindInteractions();
  renderOverviewDrawer();
  document.getElementById("btn-overview").addEventListener("click", () => {
    clearSelection();
    renderOverviewDrawer();
  });
  const initSol = DATA.solutions[0];
  if (initSol && (initSol.after_topology || initSol.before_topology)) {
    const base = initSol.after_topology || initSol.before_topology;
    const rEnds = base.ends.filter(e => e.end_id !== DATA.order.host_end_id);
    renderBanner(initSol, rEnds, rEnds.length === 1);
  }
})();
