(function() {
  "use strict";

  var tplEl = document.getElementById("continuity-receipt-template");
  if (!tplEl) {
    return;
  }

  var TEMPLATE;
  try {
    TEMPLATE = JSON.parse(tplEl.textContent || "{}");
  } catch (err) {
    return;
  }

  var extraShortPairs = [];
  var DRAFT_KEY = "harness_sop_draft_v2:" + TEMPLATE.binding_sha256;
  var readingsForId = "";
  var unmatchedRow = false;

  function readDraft() {
    try {
      if (!window.localStorage) return null;
      var raw = window.localStorage.getItem(DRAFT_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch (err) {
      return null;
    }
  }

  function saveDraft() {
    try {
      if (!window.localStorage) return;
      var stepChecks = {};
      document.querySelectorAll(".step-check").forEach(function(chk) {
        stepChecks[chk.getAttribute("data-step") || ""] = Boolean(chk.checked);
      });
      var postChecks = {};
      document.querySelectorAll(".post-check").forEach(function(chk) {
        postChecks[chk.getAttribute("data-post-idx") || ""] = Boolean(chk.checked);
      });
      var pairRes = {};
      document.querySelectorAll(".pair-res").forEach(function(inp) {
        pairRes[inp.getAttribute("data-pair-idx") || ""] = String(inp.value || "");
      });
      var pairJudge = {};
      document.querySelectorAll(".pair-judge:checked").forEach(function(r) {
        pairJudge[r.getAttribute("data-pair-idx") || ""] = String(r.value || "");
      });
      var payload = {
        stepChecks: stepChecks,
        postChecks: postChecks,
        readingsForId: readingsForId,
        unmatchedRow: unmatchedRow,
        measurement_id: byId("rc-measurement-id") ? byId("rc-measurement-id").value : "",
        measured_at: byId("rc-measured-at") ? byId("rc-measured-at").value : "",
        operator: byId("rc-operator") ? byId("rc-operator").value : "",
        instrument: byId("rc-instrument") ? byId("rc-instrument").value : "",
        max_res: byId("rc-max-res") ? byId("rc-max-res").value : "",
        extraOpen: byId("rc-extra-open-faults") ? byId("rc-extra-open-faults").value : "",
        shortFaults: byId("rc-short-faults") ? byId("rc-short-faults").value : "",
        pairRes: pairRes,
        pairJudge: pairJudge,
        extraShortPairs: extraShortPairs
      };
      window.localStorage.setItem(DRAFT_KEY, JSON.stringify(payload));
    } catch (err) {
      // Ignore storage errors under restricted file:// or sandboxed origins.
    }
  }

  function applyDraft(draft) {
    if (!draft || typeof draft !== "object") return;
    if (draft.stepChecks && typeof draft.stepChecks === "object") {
      document.querySelectorAll(".step-check").forEach(function(chk) {
        var k = chk.getAttribute("data-step") || "";
        if (Object.prototype.hasOwnProperty.call(draft.stepChecks, k)) {
          chk.checked = Boolean(draft.stepChecks[k]);
        }
      });
    }
    if (draft.postChecks && typeof draft.postChecks === "object") {
      document.querySelectorAll(".post-check").forEach(function(chk) {
        var k = chk.getAttribute("data-post-idx") || "";
        if (Object.prototype.hasOwnProperty.call(draft.postChecks, k)) {
          chk.checked = Boolean(draft.postChecks[k]);
        }
      });
    }
    var fieldMap = [
      ["rc-measurement-id", "measurement_id"],
      ["rc-measured-at", "measured_at"],
      ["rc-operator", "operator"],
      ["rc-instrument", "instrument"],
      ["rc-max-res", "max_res"],
      ["rc-extra-open-faults", "extraOpen"],
      ["rc-short-faults", "shortFaults"]
    ];
    fieldMap.forEach(function(pair) {
      var el = byId(pair[0]);
      if (el && typeof draft[pair[1]] === "string") {
        el.value = draft[pair[1]];
      }
    });
    if (draft.pairRes && typeof draft.pairRes === "object") {
      document.querySelectorAll(".pair-res").forEach(function(inp) {
        var k = inp.getAttribute("data-pair-idx") || "";
        if (Object.prototype.hasOwnProperty.call(draft.pairRes, k)) {
          inp.value = String(draft.pairRes[k] || "");
        }
      });
    }
    if (draft.pairJudge && typeof draft.pairJudge === "object") {
      Object.keys(draft.pairJudge).forEach(function(k) {
        var val = draft.pairJudge[k];
        if (val === "pass" || val === "fail") {
          var r = document.querySelector('.pair-judge[data-pair-idx="' + k + '"][value="' + val + '"]');
          if (r) r.checked = true;
        }
      });
    }
    if (Array.isArray(draft.extraShortPairs)) {
      extraShortPairs = draft.extraShortPairs.filter(function(sp) {
        return sp && sp.end_a && sp.cavity_a && sp.end_b && sp.cavity_b;
      });
    }
  }

  function byId(id) {
    return document.getElementById(id);
  }

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function utcNowIso() {
    return new Date().toISOString().replace(/\.\d{3}Z$/, "Z");
  }

  function parseStrictNonNegInt(raw) {
    var s = String(raw == null ? "" : raw).trim();
    if (!s) {
      return { empty: true, ok: true, value: null };
    }
    if (!/^\d+$/.test(s)) {
      return { empty: false, ok: false, value: null };
    }
    var n = Number(s);
    if (!Number.isSafeInteger(n) || n < 0) {
      return { empty: false, ok: false, value: null };
    }
    return { empty: false, ok: true, value: n };
  }

  function splitLines(raw) {
    return String(raw || "")
      .split(/\r?\n/)
      .map(function(line) { return line.trim(); })
      .filter(function(line) { return line.length > 0; });
  }

  function pairLookupKey(cid, ea, ca, eb, cb) {
    return [cid || "", ea || "", ca || "", eb || "", cb || ""].join("|");
  }

  function formatShortLabel(sp) {
    var suffix = sp.resistance_mohm !== null ? " (" + sp.resistance_mohm + " m\u03A9)" : "";
    return sp.end_a + "." + sp.cavity_a + "\u2194" + sp.end_b + "." + sp.cavity_b + "\uff08\u672a\u58f0\u660e\u77ed\u8def\u5bfc\u901a" + suffix + "\uff09";
  }

  function getMaxResInfo() {
    var el = byId("rc-max-res");
    var parsed = parseStrictNonNegInt(el ? el.value : "");
    if (parsed.empty || !parsed.ok) {
      return { ok: false, value: Number(TEMPLATE.max_resistance_mohm) || 500 };
    }
    return { ok: true, value: parsed.value };
  }

  function readDeclaredPairState(idx, maxRes) {
    var base = (TEMPLATE.pairs || [])[idx] || {};
    var resInput = document.querySelector('.pair-res[data-pair-idx="' + idx + '"]');
    var passRadio = document.querySelector('.pair-judge[data-pair-idx="' + idx + '"][value="pass"]');
    var failRadio = document.querySelector('.pair-judge[data-pair-idx="' + idx + '"][value="fail"]');
    var resInfo = parseStrictNonNegInt(resInput ? resInput.value : "");
    var passed = Boolean(passRadio && passRadio.checked);
    var explicitFail = Boolean(failRadio && failRadio.checked);
    var overLimit = resInfo.ok && resInfo.value !== null && resInfo.value > maxRes;
    return {
      idx: idx,
      base: base,
      resInput: resInput,
      resInfo: resInfo,
      passed: passed,
      explicitFail: explicitFail,
      overLimit: overLimit
    };
  }

  // Never promote an earlier PASS after an invalid replacement. Preserve failures
  // until an operator explicitly corrects them or resets the draft.
  function invalidateReading(idx, maxRes) {
    var st = readDeclaredPairState(idx, maxRes);
    if (st.explicitFail || st.overLimit) return;
    st.resInput.value = "";
    document.querySelector('.pair-judge[data-pair-idx="' + idx + '"][value="pass"]').checked = false;
  }

  function invalidatePriorReadings() {
    var maxRes = getMaxResInfo().value;
    TEMPLATE.pairs.forEach(function(_, idx) { invalidateReading(idx, maxRes); });
    byId("rc-paste-csv").value = "";
    showFeedback("info", "此前的合格读数已清除，已有故障保留。请按本次实测编号重新填写。");
  }

  function updateStepProgress() {
    var checks = document.querySelectorAll(".step-check");
    var prog = byId("step-progress");
    if (!checks.length) {
      if (prog) {
        prog.textContent = "";
        prog.style.setProperty("--step-pct", "0%");
        prog.classList.remove("is-complete");
      }
      return;
    }
    var done = 0;
    checks.forEach(function(chk) {
      var stepNo = chk.getAttribute("data-step");
      var row = document.querySelector('tr[data-step-row="' + stepNo + '"]');
      if (chk.checked) {
        done += 1;
        if (row) row.classList.add("row-done");
      } else if (row) {
        row.classList.remove("row-done");
      }
    });
    if (prog) {
      var pct = Math.round((done / checks.length) * 100);
      prog.textContent = "\u5df2\u5b8c\u6210 " + done + " / " + checks.length + " \u6b65";
      prog.style.setProperty("--step-pct", pct + "%");
      prog.classList.toggle("is-complete", done === checks.length);
    }
  }

  function updatePostChecks() {
    document.querySelectorAll(".post-check").forEach(function(chk) {
      var wrap = chk.closest(".post-chk-item");
      if (wrap) {
        wrap.classList.toggle("item-done", Boolean(chk.checked));
      }
    });
  }

  function renderShortPairsList() {
    var listEl = byId("short-pairs-list");
    if (!listEl) return;
    if (!extraShortPairs.length) {
      listEl.innerHTML = "";
      return;
    }
    listEl.innerHTML = extraShortPairs.map(function(sp, i) {
      var resTxt = sp.resistance_mohm !== null ? " (" + sp.resistance_mohm + " m\u03A9)" : "";
      return '<li><code>' + esc(sp.end_a) + ":" + esc(sp.cavity_a) + ' \u2194 ' +
        esc(sp.end_b) + ":" + esc(sp.cavity_b) + '</code>' + esc(resTxt) +
        ' <button type="button" class="btn-mini" data-remove-short="' + i + '">\u79fb\u9664</button></li>';
    }).join("");
  }

  function refreshLiveSummary() {
    byId("rc-json-preview").value = "";
    var maxResInfo = getMaxResInfo();
    var maxRes = maxResInfo.value;
    var maxResErrEl = byId("rc-max-res-err");
    var maxResEl = byId("rc-max-res");
    if (maxResErrEl) {
      maxResErrEl.textContent = maxResInfo.ok ? "" : "\u9608\u503c\u5fc5\u987b\u4e3a\u975e\u8d1f\u6574\u6570 m\u03A9";
    }
    if (maxResEl) {
      maxResEl.classList.toggle("input-invalid", !maxResInfo.ok);
    }

    var total = (TEMPLATE.pairs || []).length;
    var passCount = 0;
    var autoOpenFaults = [];

    for (var i = 0; i < total; i += 1) {
      var st = readDeclaredPairState(i, maxRes);
      var row = document.querySelector('tr[data-pair-idx="' + i + '"]');
      var errEl = document.querySelector('[data-pair-err="' + i + '"]');
      var label = st.base.end_a + "." + st.base.cavity_a + "\u2194" + st.base.end_b + "." + st.base.cavity_b;

      if (st.resInput) {
        st.resInput.classList.toggle("input-invalid", !st.resInfo.ok);
      }
      if (errEl) {
        if (!st.resInfo.ok) {
          errEl.textContent = "\u987b\u4e3a\u975e\u8d1f\u6574\u6570 m\u03A9";
        } else if (st.overLimit) {
          errEl.textContent = "\u8d85\u9608\u503c > " + maxRes + " m\u03A9";
        } else {
          errEl.textContent = "";
        }
      }

      if (row) {
        row.classList.remove("row-pass", "row-fail");
        if (st.passed && !st.overLimit && st.resInfo.ok && !st.resInfo.empty) {
          row.classList.add("row-pass");
        } else if (st.explicitFail || st.overLimit || !st.resInfo.ok) {
          row.classList.add("row-fail");
        }
      }

      if (st.explicitFail) {
        autoOpenFaults.push(label + "\uff08\u5b9e\u6d4b\u65ad\u8def/\u672a\u901a\u8fc7\uff09");
      } else if (st.overLimit) {
        autoOpenFaults.push(label + "\uff08\u63a5\u89e6\u7535\u963b " + st.resInfo.value + " m\u03A9 > \u9608\u503c " + maxRes + " m\u03A9\uff09");
      } else if (st.passed && st.resInfo.ok && !st.resInfo.empty) {
        passCount += 1;
      }
    }

    var extraOpen = splitLines(byId("rc-extra-open-faults") ? byId("rc-extra-open-faults").value : "");
    var manualShorts = splitLines(byId("rc-short-faults") ? byId("rc-short-faults").value : "");
    var shortPairLabels = extraShortPairs.map(formatShortLabel);
    var allShorts = shortPairLabels.concat(manualShorts);
    var allOpen = autoOpenFaults.concat(extraOpen);
    var allPassed = !unmatchedRow && maxResInfo.ok && total > 0 && passCount === total && allOpen.length === 0 && allShorts.length === 0;

    var autoOpenEl = byId("rc-auto-open-list");
    if (autoOpenEl) {
      autoOpenEl.textContent = autoOpenFaults.length ? autoOpenFaults.join("\uff1b") : "\u65e0";
    }

    var badge = byId("rc-summary-badge");
    if (badge) {
      badge.textContent = "PASS: " + passCount + " / " + total + " \uff5c all_passed: " + String(allPassed);
      badge.className = "badge " + (allPassed ? "badge-pass" : "badge-warn");
    }
  }

  function showFeedback(kind, message) {
    var box = byId("rc-feedback");
    if (!box) return;
    box.className = "rc-feedback show " + kind;
    box.textContent = message;
  }

  function buildReceipt() {
    var errors = [];
    var firstInvalid = null;
    if (unmatchedRow) errors.push("粘贴内容有无法定位的测点，请核对后重新粘贴或重置草稿");

    function markField(id, label) {
      var el = byId(id);
      var val = el ? String(el.value || "").trim() : "";
      if (!val) {
        errors.push(label + "\u4e0d\u80fd\u4e3a\u7a7a");
        if (el) {
          el.classList.add("input-invalid");
          if (!firstInvalid) firstInvalid = el;
        }
      } else if (el) {
        el.classList.remove("input-invalid");
      }
      return val;
    }

    var measurementId = markField("rc-measurement-id", "\u5b9e\u6d4b\u7f16\u53f7 (measurement_id)");
    var measuredAt = markField("rc-measured-at", "\u6d4b\u91cf\u65f6\u95f4 (measured_at)");
    var operator = markField("rc-operator", "\u64cd\u4f5c\u5458 (operator)");
    var instrument = markField("rc-instrument", "\u4eea\u8868/\u5939\u5177 (instrument)");

    var maxResInfo = getMaxResInfo();
    if (!maxResInfo.ok) {
      var maxEl = byId("rc-max-res");
      errors.push("\u5bfc\u901a\u9608\u503c (max_resistance_mohm) \u5fc5\u987b\u4e3a\u975e\u8d1f\u6574\u6570 m\u03A9");
      if (maxEl && !firstInvalid) firstInvalid = maxEl;
    }
    var maxRes = maxResInfo.value;

    var declaredPairs = [];
    var pairByKey = Object.create(null);
    var autoOpenFaults = [];
    var total = (TEMPLATE.pairs || []).length;

    for (var i = 0; i < total; i += 1) {
      var st = readDeclaredPairState(i, maxRes);
      if ((!st.passed && !st.explicitFail) || (st.passed && st.resInfo.empty)) {
        errors.push("第 " + (i + 1) + " 行未测，须填写阻值并判定，或明确标记断路");
        if (!firstInvalid) firstInvalid = st.resInput;
      }
      if (!st.resInfo.ok) {
        errors.push("\u7b2c " + (i + 1) + " \u884c (" + st.base.conductor_id + ") \u5b9e\u6d4b\u963b\u503c\u5fc5\u987b\u4e3a\u975e\u8d1f\u6574\u6570 m\u03A9\u6216\u7559\u7a7a");
        if (st.resInput && !firstInvalid) firstInvalid = st.resInput;
      }
      var resVal = st.resInfo.ok ? st.resInfo.value : null;
      var pairObj = {
        end_a: String(st.base.end_a || ""),
        cavity_a: String(st.base.cavity_a || ""),
        end_b: String(st.base.end_b || ""),
        cavity_b: String(st.base.cavity_b || ""),
        passed: Boolean(st.passed),
        resistance_mohm: resVal,
        conductor_id: String(st.base.conductor_id || ""),
        wire_color: String(st.base.wire_color || ""),
        signal_hint: String(st.base.signal_hint || "")
      };
      declaredPairs.push(pairObj);
      pairByKey[pairLookupKey(pairObj.conductor_id, pairObj.end_a, pairObj.cavity_a, pairObj.end_b, pairObj.cavity_b)] = pairObj;
      pairByKey[pairLookupKey(pairObj.conductor_id, pairObj.end_b, pairObj.cavity_b, pairObj.end_a, pairObj.cavity_a)] = pairObj;

      var label = pairObj.end_a + "." + pairObj.cavity_a + "\u2194" + pairObj.end_b + "." + pairObj.cavity_b;
      if (!pairObj.passed) {
        autoOpenFaults.push(label + "\uff08\u5b9e\u6d4b\u65ad\u8def\uff09");
      } else if (resVal !== null && resVal > maxRes) {
        autoOpenFaults.push(label + "\uff08\u63a5\u89e6\u7535\u963b " + resVal + " m\u03A9 > \u9608\u503c " + maxRes + " m\u03A9\uff09");
      }
    }

    var allPairs = declaredPairs.concat(extraShortPairs.map(function(sp) {
      return {
        end_a: sp.end_a,
        cavity_a: sp.cavity_a,
        end_b: sp.end_b,
        cavity_b: sp.cavity_b,
        passed: true,
        resistance_mohm: sp.resistance_mohm,
        conductor_id: "SHORT_FAULT",
        wire_color: "",
        signal_hint: "\u672a\u58f0\u660e\u77ed\u8def\u5b9e\u6d4b"
      };
    }));

    if (!allPairs.length) {
      errors.push("pairs \u5217\u8868\u4e0d\u80fd\u4e3a\u7a7a");
    }

    refreshLiveSummary();

    if (errors.length) {
      showFeedback("err", "\u65e0\u6cd5\u751f\u6210\u56de\u6267\uff1a" + errors.join("\uff1b"));
      if (firstInvalid && typeof firstInvalid.focus === "function") {
        firstInvalid.focus();
      }
      return { ok: false, errors: errors, receipt: null, jsonText: "" };
    }

    var extraOpen = splitLines(byId("rc-extra-open-faults") ? byId("rc-extra-open-faults").value : "");
    var manualShorts = splitLines(byId("rc-short-faults") ? byId("rc-short-faults").value : "");
    var openFaults = autoOpenFaults.concat(extraOpen);
    var shortFaults = extraShortPairs.map(formatShortLabel).concat(manualShorts);
    var allPassed = openFaults.length === 0 && shortFaults.length === 0;

    var syncedChecks = (TEMPLATE.expected_checks || []).map(function(chk) {
      var copy = Object.assign({}, chk);
      copy.max_resistance_mohm = maxRes;
      var matched = pairByKey[pairLookupKey(chk.conductor_id, chk.end_a, chk.cavity_a, chk.end_b, chk.cavity_b)];
      if (matched) {
        copy.measured_resistance_mohm = matched.resistance_mohm;
        var over = matched.resistance_mohm !== null && matched.resistance_mohm > maxRes;
        copy.pass = Boolean(matched.passed && !over);
      } else {
        copy.measured_resistance_mohm = null;
        copy.pass = null;
      }
      return copy;
    });

    var receipt = {
      schema: "continuity-receipt/1",
      measurement_id: measurementId,
      harness_id: String(TEMPLATE.harness_id || ""),
      snapshot_id: String(TEMPLATE.snapshot_id || ""),
      topology_sha256: TEMPLATE.topology_sha256,
      binding_sha256: TEMPLATE.binding_sha256,
      order_id: String(TEMPLATE.order_id || ""),
      verdict: String(TEMPLATE.verdict || ""),
      measured_at: measuredAt,
      operator: operator,
      instrument: instrument,
      max_resistance_mohm: maxRes,
      all_passed: allPassed,
      open_faults: openFaults,
      short_faults: shortFaults,
      source: "sop_html_offline_receipt",
      pairs: allPairs,
      expected_checks: syncedChecks,
      instructions: String(TEMPLATE.instructions || "")
    };

    var jsonText = JSON.stringify(receipt, null, 2);
    var previewEl = byId("rc-json-preview");
    if (previewEl) {
      previewEl.value = jsonText;
    }
    return { ok: true, errors: [], receipt: receipt, jsonText: jsonText };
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
    var copied = false;
    try {
      copied = document.execCommand("copy");
    } catch (err) {
      copied = false;
    }
    document.body.removeChild(ta);
    return copied;
  }

  function handleExport() {
    var built = buildReceipt();
    if (!built.ok) return;
    var safeOrder = String(built.receipt.order_id || "order").replace(/[^A-Za-z0-9._-]+/g, "_");
    var safeHarness = String(built.receipt.harness_id || "harness").replace(/[^A-Za-z0-9._-]+/g, "_");
    var filename = "continuity_receipt_" + safeHarness + "_" + safeOrder + ".json";
    var blob = new Blob([built.jsonText], { type: "application/json;charset=utf-8" });
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function() { URL.revokeObjectURL(url); }, 1000);
    showFeedback(
      "ok",
      "\u5df2\u5bfc\u51fa " + filename + "\uff08pairs=" + built.receipt.pairs.length + ", all_passed=" + built.receipt.all_passed + "\uff09"
    );
  }

  function handleCopy() {
    var built = buildReceipt();
    if (!built.ok) return;

    function finishManualFallback() {
      var details = byId("rc-preview-details");
      var preview = byId("rc-json-preview");
      if (details) details.open = true;
      if (preview) {
        preview.focus();
        preview.select();
      }
      showFeedback("info", "\u5df2\u751f\u6210 JSON \u5e76\u5168\u9009\u9884\u89c8\u6846\uff0c\u8bf7\u6309 Ctrl+C \u590d\u5236\u3002");
    }

    if (window.isSecureContext && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      navigator.clipboard.writeText(built.jsonText).then(function() {
        showFeedback("ok", "\u5df2\u590d\u5236 continuity-receipt/1 JSON \u5230\u526a\u8d34\u677f\uff08all_passed=" + built.receipt.all_passed + "\uff09\u3002");
      }, function() {
        if (fallbackCopyText(built.jsonText)) {
          showFeedback("ok", "\u5df2\u901a\u8fc7\u79bb\u7ebf\u56de\u9000\u65b9\u5f0f\u590d\u5236 JSON \u5230\u526a\u8d34\u677f\uff08all_passed=" + built.receipt.all_passed + "\uff09\u3002");
        } else {
          finishManualFallback();
        }
      });
      return;
    }

    if (fallbackCopyText(built.jsonText)) {
      showFeedback("ok", "\u5df2\u901a\u8fc7\u79bb\u7ebf\u56de\u9000\u65b9\u5f0f\u590d\u5236 JSON \u5230\u526a\u8d34\u677f\uff08all_passed=" + built.receipt.all_passed + "\uff09\u3002");
    } else {
      finishManualFallback();
    }
  }

  function handleMarkAllPass() {
    var threshold = getMaxResInfo();
    if (!threshold.ok) return showFeedback("err", "请先核对阈值");
    TEMPLATE.pairs.forEach(function(_, i) {
      var st = readDeclaredPairState(i, threshold.value);
      if (st.explicitFail || !st.resInfo.ok || st.resInfo.empty || st.overLimit) return;
      document.querySelector('.pair-judge[data-pair-idx="' + i + '"][value="pass"]').checked = true;
    });
    refreshLiveSummary();
    saveDraft();
    showFeedback("info", "只标记已有合格读数的测点，保留手动失败记录。");
  }

  function handleResetDraft() {
    try {
      if (window.localStorage) {
        window.localStorage.removeItem(DRAFT_KEY);
      }
    } catch (err) {
      // Ignore storage errors.
    }
    document.querySelectorAll(".step-check, .post-check").forEach(function(chk) {
      chk.checked = false;
    });
    document.querySelectorAll(".pair-res").forEach(function(inp) {
      inp.value = "";
      inp.classList.remove("input-invalid");
    });
    document.querySelectorAll(".pair-judge").forEach(function(r) {
      r.checked = false;
    });
    if (byId("rc-measurement-id")) byId("rc-measurement-id").value = String(TEMPLATE.measurement_id || "");
    readingsForId = byId("rc-measurement-id").value.trim();
    unmatchedRow = false;
    byId("rc-paste-csv").value = "";
    if (byId("rc-measured-at")) byId("rc-measured-at").value = utcNowIso();
    if (byId("rc-operator")) byId("rc-operator").value = String(TEMPLATE.operator || "");
    if (byId("rc-instrument")) byId("rc-instrument").value = String(TEMPLATE.instrument || "");
    if (byId("rc-max-res")) byId("rc-max-res").value = String(TEMPLATE.max_resistance_mohm || 500);
    if (byId("rc-extra-open-faults")) byId("rc-extra-open-faults").value = "";
    if (byId("rc-short-faults")) byId("rc-short-faults").value = "";
    extraShortPairs = [];
    renderShortPairsList();
    updateStepProgress();
    updatePostChecks();
    refreshLiveSummary();
    showFeedback("info", "\u5df2\u6e05\u9664\u672c\u5730\u6682\u5b58\u5e76\u91cd\u7f6e\u70b9\u68c0\u8868\u5355\u3002");
  }

  function handleCopyLcscBom() {
    var box = byId("lcsc-bom-text");
    var fb = byId("lcsc-copy-feedback");
    if (!box) return;
    var text = String(box.value || "");
    function setMsg(msg) {
      if (fb) fb.textContent = msg;
    }
    if (window.isSecureContext && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      navigator.clipboard.writeText(text).then(function() {
        setMsg("\u5df2\u590d\u5236\u5230\u526a\u8d34\u677f");
      }, function() {
        setMsg(fallbackCopyText(text) ? "\u5df2\u590d\u5236\u5230\u526a\u8d34\u677f" : "\u8bf7\u624b\u52a8 Ctrl+C \u590d\u5236");
      });
      return;
    }
    if (fallbackCopyText(text)) {
      setMsg("\u5df2\u590d\u5236\u5230\u526a\u8d34\u677f");
    } else {
      box.focus();
      box.select();
      setMsg("\u8bf7\u6309 Ctrl+C \u590d\u5236");
    }
  }

  function normEndCavToken(tok) {
    var m = /^([A-Za-z0-9_-]+)[:.]([A-Za-z0-9_-]+)$/.exec(String(tok || "").trim());
    return m ? (m[1].toUpperCase() + ":" + m[2]) : null;
  }

  function parseResistanceCell(raw) {
    // Keep the prefix case-sensitive: MΩ is not mΩ. Convert decimal Ω without rounding.
    var s = String(raw).trim();
    var ohms = /^(\d+)(?:\.(\d{1,3}))?\s*(?:Ω|Ω|ohm|Ohm|OHM)$/.exec(s);
    if (ohms) return parseStrictNonNegInt(ohms[1] + ((ohms[2] || "") + "000").slice(0, 3));
    return parseStrictNonNegInt(s.replace(/\s*m(?:Ω|Ω|ohm|Ohm|OHM)$/, ""));
  }

  function matchingRows(cols, pairs) {
    var indices = [];
    if (cols.length === 3) {
      var ec1 = normEndCavToken(cols[0]);
      var ec2 = normEndCavToken(cols[1]);
      if (!ec1 || !ec2) return [];
      pairs.forEach(function(p, idx) {
        var a = p.end_a.toUpperCase() + ":" + p.cavity_a;
        var b = p.end_b.toUpperCase() + ":" + p.cavity_b;
        if ((a === ec1 && b === ec2) || (a === ec2 && b === ec1)) indices.push(idx);
      });
    } else if (cols.length === 2) {
      pairs.forEach(function(p, idx) {
        if (p.conductor_id.toUpperCase() === cols[0].toUpperCase()) indices.push(idx);
      });
      var row = Number(cols[0]) - 1;
      if (/^\d+$/.test(cols[0]) && row >= 0 && row < pairs.length && indices.indexOf(row) < 0) {
        indices.push(row);
      }
    }
    return indices;
  }

  function handleApplyCsvRes() {
    var lines = splitLines(byId("rc-paste-csv").value);
    var limit = getMaxResInfo();
    if (!limit.ok || !lines.length) return showFeedback("err", "请核对阈值和粘贴内容。");
    var pending = new Map();
    var errors = [];
    unmatchedRow = false;
    lines.forEach(function(line, n) {
      var cols = line.split(/[\t,;]/).map(function(c) { return c.trim(); });
      var info = parseResistanceCell(cols[cols.length - 1]);
      var indices = matchingRows(cols, TEMPLATE.pairs);
      if (indices.length !== 1 || !info.ok || info.empty || pending.has(indices[0])) {
        errors.push("第 " + (n + 1) + " 行");
        if (!indices.length) unmatchedRow = true;
        indices.forEach(function(idx) { pending.set(idx, null); });
        return;
      }
      pending.set(indices[0], info.value);
    });
    var filled = 0;
    pending.forEach(function(value, idx) {
      if (value === null) return invalidateReading(idx, limit.value);
      var st = readDeclaredPairState(idx, limit.value);
      if ((st.explicitFail || st.overLimit) && value <= limit.value) {
        errors.push("第 " + (idx + 1) + " 个测点已有失败记录");
        return;
      }
      st.resInput.value = String(value);
      var verdict = value <= limit.value ? "pass" : "fail";
      document.querySelector('.pair-judge[data-pair-idx="' + idx + '"][value="' + verdict + '"]').checked = true;
      filled += 1;
    });
    refreshLiveSummary();
    saveDraft();
    var msg = "已填写 " + filled + " 对测点（mΩ）。";
    if (errors.length) msg += errors.join("、") + " 未写入。请核对单位、重复行和两端孔位，分支线必须指定两个测点。";
    showFeedback(errors.length ? "err" : "ok", msg);
  }

  function handleAddShortPair() {
    var eaEl = byId("short-pair-end-a");
    var caEl = byId("short-pair-cav-a");
    var ebEl = byId("short-pair-end-b");
    var cbEl = byId("short-pair-cav-b");
    var resEl = byId("short-pair-res");
    var ea = eaEl ? eaEl.value.trim() : "";
    var ca = caEl ? caEl.value.trim() : "";
    var eb = ebEl ? ebEl.value.trim() : "";
    var cb = cbEl ? cbEl.value.trim() : "";
    var resInfo = parseStrictNonNegInt(resEl ? resEl.value : "");
    if (!ea || !ca || !eb || !cb) {
      showFeedback("err", "\u6dfb\u52a0\u77ed\u8def\u7aef\u5b50\u5bf9\u9700\u586b\u5199\u7aefA\u3001\u5b54A\u3001\u7aefB\u3001\u5b54B\u3002");
      return;
    }
    if (!resInfo.ok) {
      showFeedback("err", "\u77ed\u8def\u7aef\u5b50\u5bf9\u963b\u503c\u5fc5\u987b\u4e3a\u975e\u8d1f\u6574\u6570 m\u03A9\u6216\u7559\u7a7a\u3002");
      return;
    }
    extraShortPairs.push({
      end_a: ea,
      cavity_a: ca,
      end_b: eb,
      cavity_b: cb,
      resistance_mohm: resInfo.value
    });
    if (caEl) caEl.value = "";
    if (cbEl) cbEl.value = "";
    if (resEl) resEl.value = "";
    renderShortPairsList();
    refreshLiveSummary();
    saveDraft();
    showFeedback("info", "\u5df2\u6dfb\u52a0\u77ed\u8def\u7aef\u5b50\u5bf9 " + ea + ":" + ca + " \u2194 " + eb + ":" + cb + "\u3002");
  }

  function init() {
    var draft = readDraft();
    if (draft) {
      applyDraft(draft);
    }
    var measurementId = byId("rc-measurement-id");
    readingsForId = measurementId.value.trim();
    if (draft && draft.readingsForId !== readingsForId) invalidatePriorReadings();
    unmatchedRow = Boolean(draft && draft.unmatchedRow);
    if (unmatchedRow) showFeedback("err", "草稿中有无法定位的测点，请核对后重新粘贴或重置草稿。");
    measurementId.addEventListener("input", function() {
      if (readingsForId === measurementId.value.trim()) return;
      readingsForId = measurementId.value.trim();
      invalidatePriorReadings();
      refreshLiveSummary();
    });

    var measuredAtEl = byId("rc-measured-at");
    if (measuredAtEl) {
      var cur = String(measuredAtEl.value || "").trim();
      if (!cur || cur === "YYYY-MM-DDTHH:MM:SSZ") {
        measuredAtEl.value = utcNowIso();
      }
    }

    document.querySelectorAll(".step-check").forEach(function(chk) {
      chk.addEventListener("change", function() {
        updateStepProgress();
        saveDraft();
      });
    });
    document.querySelectorAll(".post-check").forEach(function(chk) {
      chk.addEventListener("change", function() {
        updatePostChecks();
        saveDraft();
      });
    });
    document.querySelectorAll(".pair-res").forEach(function(inp) {
      inp.addEventListener("input", function() {
        refreshLiveSummary();
        saveDraft();
      });
    });
    document.querySelectorAll(".pair-judge").forEach(function(r) {
      r.addEventListener("change", function() {
        refreshLiveSummary();
        saveDraft();
      });
    });

    ["rc-max-res", "rc-extra-open-faults", "rc-short-faults"].forEach(function(id) {
      var el = byId(id);
      if (el) {
        el.addEventListener("input", function() {
          refreshLiveSummary();
          saveDraft();
        });
      }
    });
    ["rc-measurement-id", "rc-measured-at", "rc-operator", "rc-instrument"].forEach(function(id) {
      var el = byId(id);
      if (el) {
        el.addEventListener("input", function() {
          if (String(el.value || "").trim()) {
            el.classList.remove("input-invalid");
          }
          saveDraft();
        });
      }
    });

    var btnNow = byId("btn-utc-now");
    if (btnNow && measuredAtEl) {
      btnNow.addEventListener("click", function() {
        measuredAtEl.value = utcNowIso();
        measuredAtEl.classList.remove("input-invalid");
        saveDraft();
      });
    }
    var btnAllPass = byId("btn-mark-all-pass");
    if (btnAllPass) btnAllPass.addEventListener("click", handleMarkAllPass);
    var btnExport = byId("btn-export-receipt");
    if (btnExport) btnExport.addEventListener("click", handleExport);
    var btnCopy = byId("btn-copy-receipt");
    if (btnCopy) btnCopy.addEventListener("click", handleCopy);
    var btnResetDraft = byId("btn-reset-draft");
    if (btnResetDraft) btnResetDraft.addEventListener("click", handleResetDraft);
    var btnCopyLcsc = byId("btn-copy-lcsc-bom");
    if (btnCopyLcsc) btnCopyLcsc.addEventListener("click", handleCopyLcscBom);
    var btnApplyCsv = byId("btn-apply-csv-res");
    if (btnApplyCsv) btnApplyCsv.addEventListener("click", handleApplyCsvRes);
    var btnAddShort = byId("btn-add-short-pair");
    if (btnAddShort) btnAddShort.addEventListener("click", handleAddShortPair);

    var shortList = byId("short-pairs-list");
    if (shortList) {
      shortList.addEventListener("click", function(ev) {
        var btn = ev.target && ev.target.closest ? ev.target.closest("[data-remove-short]") : null;
        if (!btn) return;
        var idx = Number(btn.getAttribute("data-remove-short"));
        if (Number.isInteger(idx) && idx >= 0 && idx < extraShortPairs.length) {
          extraShortPairs.splice(idx, 1);
          renderShortPairsList();
          refreshLiveSummary();
          saveDraft();
        }
      });
    }

    renderShortPairsList();
    updateStepProgress();
    updatePostChecks();
    refreshLiveSummary();
  }

  init();
})();
