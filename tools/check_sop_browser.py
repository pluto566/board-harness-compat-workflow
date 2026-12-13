"""Optional offline browser smoke test. Requires Python Playwright and an installed Edge browser."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from harness.mcp_tools import dispatch_tool


def cli(*args):
    process = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "-m", "harness", *args, "--json"],
        cwd=ROOT, capture_output=True, encoding="utf8",
    )
    if not process.stdout:
        raise RuntimeError(process.stderr)
    return process.returncode, json.loads(process.stdout)


def paste(page, rows):
    page.locator("#rc-paste-csv").fill(rows)
    page.locator("#btn-apply-csv-res").click()


def check_import(page, folder, name, expected, scenario=None):
    receipt = folder / (name + ".json")
    candidate = folder / "candidate.json"
    with page.expect_download(timeout=5000) as download:
        page.locator("#btn-export-receipt").click()
    download.value.save_as(receipt)
    raw = json.loads(receipt.read_bytes())
    assert raw["all_passed"] is (expected == "measured")
    extra = ["--scenario", scenario] if scenario else []
    rc, data = cli("workspace", "import-continuity", receipt, "--candidate", candidate, *extra)
    assert rc == (0 if expected == "measured" else 3), data.get("issues")
    opts = {"receipt_path": str(receipt), "candidate_path": str(candidate)}
    if scenario:
        opts["scenario"] = scenario
    mcp, error = dispatch_tool("import_continuity", opts)
    assert not error, mcp.get("error_code")
    for result in (data, mcp):
        assert result["continuity_status"] == expected
        assert result["all_passed"] is raw["all_passed"]
        for field in ("open_faults", "short_faults"):
            assert set(raw[field]) <= set(result[field])
    print(name, f"pairs={len(raw['pairs'])} CLI={rc} MCP={mcp['continuity_status']}")
    return raw


def open_report(browser, folder, *args):
    rc, result = cli("report", *args, "--out-dir", folder)
    assert rc == 0, result.get("error")
    page = browser.new_page(viewport={"width": 1350, "height": 920})
    page.goto((folder / "rework_sop.html").as_uri())
    page.locator("#rc-operator").fill("TEST-ONLY")
    page.locator("#rc-instrument").fill("SIMULATED")
    page.locator("#rc-measurement-id").fill("SIMULATED-" + folder.name)
    return page


def check_branch(browser, folder):
    scenario = "y_branch_dual_daughter"
    page = open_report(browser, folder, "--scenario", scenario)
    inputs = page.locator(".pair-res")
    paste(page, "W_PWR,2Ω\nW_GND,92\nW_U1_RX,83\nW_U1_TX,84\nW_U2_RX,85\nW_U2_TX,86")
    assert [el.input_value() for el in inputs.all()] == [""] * 6 + ["83", "84", "85", "86"]
    assert "4 / 10" in page.locator("#rc-summary-badge").inner_text()
    page.locator("#btn-mark-all-pass").click()
    assert "all_passed: false" in page.locator("#rc-summary-badge").inner_text()
    paste(page, "A:1,B1:1,2MΩ\nA:2,B2:2,92\nA:2,B2:2,80")
    assert all(not el.input_value() for el in inputs.all()[:6])
    paste(page, "A:1,B1:1,2 Ω\nA:2,B1:2,0.092Ω\nA:2,B2:2,90mΩ\nB1:2,B2:2,97")
    assert [el.input_value() for el in inputs.all()[:6]] == ["92", "90", "97", "2000", "", ""]
    paste(page, "B2:1,A:1,85\nB1:1,B2:1,97")
    assert "9 / 10" in page.locator("#rc-summary-badge").inner_text()
    page.locator("#continuity-section").screenshot(path=folder / "threshold.png")
    raw = check_import(page, folder, "y-threshold", "failed", scenario)
    assert raw["pairs"][3]["resistance_mohm"] == 2000
    page.close()


def check_repin(browser, folder):
    page = open_report(browser, folder, "--case", "cases/case02_repin.json")
    paste(page, "1,85\n2,95\n3,98\n4,100")
    check_import(page, folder, "control", "measured")
    page.locator("#rc-short-faults").fill("SIMULATED A1-A4")
    page.locator("#rc-extra-open-faults").fill("SIMULATED intermittent")
    page.locator("#continuity-section").screenshot(path=folder / "manual.png")
    raw = check_import(page, folder, "manual", "failed")
    assert raw["short_faults"] and raw["open_faults"]
    page.close()


def check_draft_reuse(browser, folder):
    """A rejected replacement must not silently reuse a previous passing value."""
    page = open_report(browser, folder, "--case", "cases/case02_repin.json")
    downloads = []
    page.on("download", lambda d: downloads.append(d.suggested_filename))
    readings = page.locator(".pair-res")
    badge = page.locator("#rc-summary-badge")
    preview = page.locator("#rc-json-preview")
    failures = []
    for label, first, change_id in [
        ("duplicate", "1,2Ω\n1,3Ω", False),
        ("bad-unit", "1,2MΩ", False),
        ("new-id", "", True),
        ("new-id-duplicate", "1,2Ω\n1,3Ω", True),
    ]:
        downloads.clear()
        page.locator("#btn-reset-draft").click()
        page.locator("#rc-measurement-id").fill("SIMULATED-old")
        page.locator("#rc-operator").fill("TEST-ONLY")
        page.locator("#rc-instrument").fill("SIMULATED")
        paste(page, "1,85\n2,95\n3,98\n4,100")
        page.reload()
        assert readings.first.input_value() == "85" and "4 / 4" in badge.inner_text()
        if change_id:
            page.locator("#rc-measurement-id").fill("SIMULATED-new")
        paste(page, first + "\n2,91\n3,93\n4,97")
        page.locator("#btn-mark-all-pass").click()
        page.locator("#btn-export-receipt").click()
        page.locator("#continuity-section").screenshot(path=folder / (label + ".png"))
        values = [el.input_value() for el in readings.all()]
        print(label, values, badge.inner_text(), page.locator("#rc-feedback").inner_text())
        if (values != ["", "91", "93", "97"] or "all_passed: false" not in badge.inner_text()
                or "未测" not in page.locator("#rc-feedback").inner_text() or downloads or preview.input_value()):
            failures.append(label)
        page.reload()
        if readings.first.input_value():
            failures.append(label + "-persisted")
    assert not failures, failures
    paste(page, "1,85")
    check_import(page, folder, "recovered", "measured")
    assert preview.input_value()
    paste(page, "A:99,B:99,2Ω")
    assert not preview.input_value() and "all_passed: false" in badge.inner_text()
    page.reload()
    assert "all_passed: false" in badge.inner_text()
    page.locator("#btn-copy-receipt").click()
    assert not preview.input_value()
    paste(page, "1,2 Ω")
    check_import(page, folder, "over-limit", "failed")
    paste(page, "1,85\n1,98")
    check_import(page, folder, "failed-preserved", "failed")
    page.close()


def check_legacy_draft(browser, folder):
    page = browser.new_page(offline=True)
    page.goto((folder / "rework_sop.html").as_uri())
    page.evaluate("""() => {
        const tpl = JSON.parse(document.getElementById('continuity-receipt-template').textContent);
        localStorage.setItem("harness_sop_draft_v2:" + tpl.binding_sha256, JSON.stringify({
            measurement_id: "SIMULATED-prior", pairRes: {0:"85", 1:"2000"},
            pairJudge: {0:"pass", 1:"fail"}, shortFaults: "SIMULATED short"
        }));
    }""")
    page.reload()
    assert page.locator(".pair-res").first.input_value() == ""
    assert page.locator(".pair-res").nth(1).input_value() == "2000"
    assert page.locator("#rc-short-faults").input_value() == "SIMULATED short"
    page.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--channel", default="msedge")
    args = parser.parse_args()
    root = args.out_dir.resolve()
    root.mkdir(exist_ok=False, parents=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel, headless=True)
        print("browser", browser.version)
        check_branch(browser, root / "y")
        check_repin(browser, root / "b1")
        check_draft_reuse(browser, root / "drafts")
        check_legacy_draft(browser, root / "drafts")
        browser.close()


if __name__ == "__main__":
    main()
