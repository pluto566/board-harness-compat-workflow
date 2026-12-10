"""Offline tests for the batch `--assist-llm` role suggester and scaffold prefill."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from harness.evidence.llm_role_suggester import (
    LLMRoleSuggester,
    build_default_llm_suggester,
    collect_unmatched_pin_contexts,
    resolve_llm_suggester,
)
from harness.evidence.role_inference import LLM_DRAFT_TAG, InferredSignalRole
from harness.providers import BudgetPolicy, PricingRate, ProviderConfig, ProviderErrorV2, ProviderResponse

ROOT = Path(__file__).resolve().parents[1]

_UNKNOWN_PINS_KICAD_NET = """(export (version "E")
  (components
    (comp (ref "J1") (value "Conn_01x04") (footprint "Connector_JST:JST_XH_B4B-XH-A_1x04_P2.50mm_Vertical"))
  )
  (nets
    (net (code "1") (name "GND") (node (ref "J1") (pin "1")))
    (net (code "2") (name "SIG_ALPHA") (node (ref "J1") (pin "2")))
    (net (code "3") (name "SIG_BETA") (node (ref "J1") (pin "3")))
    (net (code "4") (name "SIG_GAMMA") (node (ref "J1") (pin "4")))
  )
)"""


def _suggestion_payload() -> dict[str, object]:
    return {
        "suggestions": [
            {
                "connector_ref": "J1", "cavity": "2", "protocol": "uart", "role": "tx",
                "signal": "TX_ALPHA", "suggested_voltage_nom_mv": 3300, "suggested_max_tolerant_mv": 3600,
                "peer_ic_hint": "U1.TX", "reason": "mock alpha", "confirm_status": "CONFIRMED",
            },
            {
                "connector_ref": "J1", "cavity": "3", "protocol": "I2C", "role": "sda",
                "signal": "SDA_BETA", "suggested_voltage_nom_mv": 1800, "suggested_max_tolerant_mv": 2000,
                "peer_ic_hint": "", "reason": "mock beta",
            },
            {
                "connector_ref": "J1", "cavity": "4", "protocol": "GPIO", "role": "in",
                "signal": "GAMMA", "suggested_voltage_nom_mv": 3300, "suggested_max_tolerant_mv": None,
                "peer_ic_hint": "", "reason": "mock gamma",
            },
        ],
    }


class _StubProvider:
    """Minimal ExtractionProvider stand-in; never touches the network."""

    def __init__(self, payload: dict[str, object] | None = None, error: Exception | None = None) -> None:
        self.config = ProviderConfig(
            provider="stub", model="stub-1", pricing=PricingRate.zero(), budget=BudgetPolicy(),
        )
        self.payload = payload
        self.error = error
        self.call_count = 0
        self.requests: list[object] = []

    def extract(self, request: object, **_kwargs: object) -> ProviderResponse:
        self.call_count += 1
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return ProviderResponse(
            provider="stub", model_requested="stub-1", model_returned="stub-1",
            structured_mode_used="json_object", parsed_json=self.payload or {},
            raw_content="{}", usage=None, usage_status="missing", estimated_usd=None,
            reserved_usd=Decimal("0"), from_cache=False, cache_key=None, attempts=1, receipt={},
        )


def _write_unknown_board(tmp_dir: Path) -> Path:
    net_path = tmp_dir / "unknown_pins.kicad_net"
    net_path.write_text(_UNKNOWN_PINS_KICAD_NET, encoding="utf-8")
    return net_path


class LLMRoleSuggesterFactoryTests(unittest.TestCase):
    def test_factory_returns_none_without_configured_env(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(build_default_llm_suggester())
            with patch(
                "harness.evidence.llm_role_suggester.create_provider",
            ) as create_mock:
                self.assertIsNone(build_default_llm_suggester())
                create_mock.assert_not_called()

    def test_disable_flag_beats_configured_api_key(self) -> None:
        env = {
            "HARNESS_DISABLE_LLM": "1",
            "HARNESS_LLM_PROVIDER": "deepseek",
            "DEEPSEEK_API_KEY": "sk-test-disabled-key",
        }
        with patch("harness.evidence.llm_role_suggester.create_provider") as create_mock:
            self.assertIsNone(build_default_llm_suggester(env=env))
            create_mock.assert_not_called()

    def test_explicit_provider_injection_is_offline_and_usable(self) -> None:
        stub = _StubProvider(_suggestion_payload())
        suggester = build_default_llm_suggester(provider=stub, env={})
        self.assertIsNotNone(suggester)
        assert suggester is not None
        self.assertIsInstance(suggester, LLMRoleSuggester)
        with patch.dict(os.environ, {"HARNESS_DISABLE_LLM": "1"}, clear=True):
            self.assertIsNone(build_default_llm_suggester(provider=stub, env={"HARNESS_DISABLE_LLM": "1"}))

    def test_env_provider_selection_uses_create_provider(self) -> None:
        stub = _StubProvider(_suggestion_payload())
        env = {"DEEPSEEK_API_KEY": "sk-test-deepseek", "HARNESS_LLM_MODEL": "deepseek-chat"}
        with patch("harness.evidence.llm_role_suggester.create_provider", return_value=stub) as create_mock:
            suggester = build_default_llm_suggester(env=env)
        self.assertIsNotNone(suggester)
        create_mock.assert_called_once()
        self.assertEqual(create_mock.call_args.args[0], "deepseek")
        self.assertEqual(create_mock.call_args.kwargs["model"], "deepseek-chat")
        self.assertEqual(create_mock.call_args.kwargs["api_key"], "sk-test-deepseek")

    def test_local_base_url_selection_needs_no_api_key(self) -> None:
        stub = _StubProvider(_suggestion_payload())
        env = {"HARNESS_LLM_BASE_URL": "http://127.0.0.1:11434/v1/chat/completions"}
        with patch("harness.evidence.llm_role_suggester.create_provider", return_value=stub) as create_mock:
            suggester = build_default_llm_suggester(env=env)
        self.assertIsNotNone(suggester)
        self.assertEqual(create_mock.call_args.args[0], "local")

    def test_openai_api_key_alone_uses_default_endpoint(self) -> None:
        stub = _StubProvider(_suggestion_payload())
        with patch("harness.evidence.llm_role_suggester.create_provider", return_value=stub) as create_mock:
            suggester = build_default_llm_suggester(env={"OPENAI_API_KEY": "sk-test-openai"})
        self.assertIsNotNone(suggester)
        self.assertEqual(create_mock.call_args.args[0], "openai-compat")
        self.assertEqual(create_mock.call_args.kwargs["base_url"], "https://api.openai.com/v1/chat/completions")

    def test_loopback_base_url_wins_over_api_key(self) -> None:
        stub = _StubProvider(_suggestion_payload())
        env = {
            "OPENAI_API_KEY": "sk-test-openai",
            "HARNESS_LLM_BASE_URL": "http://127.0.0.1:11434/v1/chat/completions",
        }
        with patch("harness.evidence.llm_role_suggester.create_provider", return_value=stub) as create_mock:
            suggester = build_default_llm_suggester(env=env)
        self.assertIsNotNone(suggester)
        self.assertEqual(create_mock.call_args.args[0], "local")

    def test_openai_compat_selection_passes_env_pricing(self) -> None:
        stub = _StubProvider(_suggestion_payload())
        env = {
            "OPENAI_API_KEY": "sk-test-openai",
            "HARNESS_LLM_INPUT_USD_PER_MILLION": "0.5",
            "HARNESS_LLM_OUTPUT_USD_PER_MILLION": "1.5",
        }
        with patch("harness.evidence.llm_role_suggester.create_provider", return_value=stub) as create_mock:
            suggester = build_default_llm_suggester(env=env)
        self.assertIsNotNone(suggester)
        self.assertEqual(create_mock.call_args.args[0], "openai-compat")
        self.assertEqual(create_mock.call_args.kwargs["pricing"].input_usd_per_million, Decimal("0.5"))

    def test_factory_never_raises_when_provider_construction_fails(self) -> None:
        with patch(
            "harness.evidence.llm_role_suggester.create_provider", side_effect=RuntimeError("bad provider config"),
        ):
            self.assertIsNone(build_default_llm_suggester(env={"DEEPSEEK_API_KEY": "sk-test-deepseek"}))


class LLMRoleSuggesterBatchTests(unittest.TestCase):
    def _contexts(self) -> list[dict[str, object]]:
        return [
            {"connector_ref": "J1", "cavity": "2", "net_name": "SIG_ALPHA", "pin_name": "Pin_2", "device_pins": "", "peer_ic_pins": []},
            {"connector_ref": "J1", "cavity": "3", "net_name": "SIG_BETA", "pin_name": "Pin_3", "device_pins": "", "peer_ic_pins": []},
            {"connector_ref": "J1", "cavity": "4", "net_name": "SIG_GAMMA", "pin_name": "Pin_4", "device_pins": "", "peer_ic_pins": []},
        ]

    def test_single_batch_call_sanitizes_all_suggestions(self) -> None:
        stub = _StubProvider(_suggestion_payload())
        suggester = build_default_llm_suggester(provider=stub, env={})
        assert suggester is not None
        result = suggester.suggest_board_pins_batch(self._contexts())
        self.assertEqual(stub.call_count, 1)
        self.assertEqual(len(stub.requests), 1)
        self.assertEqual(set(result), {("J1", "2"), ("J1", "3"), ("J1", "4")})
        alpha = result[("J1", "2")]
        self.assertEqual((alpha.protocol, alpha.role, alpha.signal), ("UART", "tx", "TX_ALPHA"))
        self.assertEqual((alpha.suggested_voltage_nom_mv, alpha.suggested_max_tolerant_mv), (3300, 3600))
        self.assertEqual(alpha.source, "llm_draft")
        self.assertEqual(alpha.confirm_status, "SUGGESTED_CONFIRM")
        self.assertIn(LLM_DRAFT_TAG, alpha.reason)
        self.assertEqual(result[("J1", "3")].suggested_voltage_nom_mv, 1800)
        self.assertIsNone(result[("J1", "4")].suggested_max_tolerant_mv)

        request = stub.requests[0]
        payload = request.user_payload  # type: ignore[attr-defined]
        self.assertEqual([p["cavity"] for p in payload["pins"]], ["2", "3", "4"])
        self.assertEqual(
            set(payload["pins"][0]),
            {"connector_ref", "cavity", "net_name", "pin_name", "device_pins", "peer_ic_pins"},
        )

    def test_provider_exception_returns_empty_dict(self) -> None:
        for error in (TimeoutError("timed out"), ProviderErrorV2("INVALID_DRAFT", "model draft JSON is invalid")):
            stub = _StubProvider(error=error)
            suggester = build_default_llm_suggester(provider=stub, env={})
            assert suggester is not None
            self.assertEqual(suggester.suggest_board_pins_batch(self._contexts()), {})
            self.assertEqual(stub.call_count, 1)

    def test_malformed_payload_returns_empty_dict(self) -> None:
        for payload in ({"suggestions": "not-a-list"}, {"unexpected": []}, {}):
            stub = _StubProvider(payload)
            suggester = build_default_llm_suggester(provider=stub, env={})
            assert suggester is not None
            self.assertEqual(suggester.suggest_board_pins_batch(self._contexts()), {}, payload)

    def test_empty_contexts_never_call_provider(self) -> None:
        stub = _StubProvider(_suggestion_payload())
        suggester = build_default_llm_suggester(provider=stub, env={})
        assert suggester is not None
        self.assertEqual(suggester.suggest_board_pins_batch([]), {})
        self.assertEqual(stub.call_count, 0)

    def test_legacy_single_pin_callable_interface(self) -> None:
        stub = _StubProvider(_suggestion_payload())
        suggester = build_default_llm_suggester(provider=stub, env={})
        assert suggester is not None
        single = suggester(self._contexts()[0])
        self.assertIsNotNone(single)
        assert single is not None
        self.assertEqual((single.protocol, single.role), ("UART", "tx"))
        self.assertEqual(stub.call_count, 1)

    def test_resolve_suggester_reports_fallback_note(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            effective, note = resolve_llm_suggester(True, None)
        self.assertIsNone(effective)
        self.assertIn("降级", note)
        self.assertEqual(resolve_llm_suggester(False, None), (None, ""))


class LLMCollectContextsTests(unittest.TestCase):
    def test_collects_only_rule_misses(self) -> None:
        from harness.adapters import discover_connectors, get_adapter
        from harness.catalog.registry import ConnectorCatalog

        with tempfile.TemporaryDirectory() as tmp:
            net_path = _write_unknown_board(Path(tmp))
            graph = get_adapter("kicad").parse_graph(net_path, board_id="unknown")
            discovered = discover_connectors(graph, ConnectorCatalog.builtin())
            pin_specs = [(item, pad, cav) for item in discovered for pad, cav in _cavities(graph, item)]
            contexts = collect_unmatched_pin_contexts(graph, pin_specs)
        self.assertEqual([(c["connector_ref"], c["cavity"]) for c in contexts], [("J1", "2"), ("J1", "3"), ("J1", "4")])


def _cavities(graph: object, item: object) -> list[tuple[str, str]]:
    from harness.evidence.scaffold import _electrical_cavities

    return _electrical_cavities(graph, item)  # type: ignore[arg-type]


class LLMScaffoldPrefillTests(unittest.TestCase):
    def test_scaffold_batch_once_and_prefills_csv_and_editor(self) -> None:
        from harness.evidence.scaffold import init_workspace_scaffold

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            net_path = _write_unknown_board(tmp_dir)
            stub = _StubProvider(_suggestion_payload())
            suggester = build_default_llm_suggester(provider=stub, env={})
            assert suggester is not None
            out_dir = tmp_dir / "ws_batch"
            with patch.dict(os.environ, {}, clear=True):
                summary = init_workspace_scaffold(
                    out_dir, host_specs=[f"unknown={net_path}"], harness_id="H_LLM",
                    assist_llm=True, llm_suggester=suggester,
                )
            self.assertFalse(summary["assist_llm_note"])
            self.assertEqual(stub.call_count, 1)

            with (out_dir / "roles_unknown.csv").open("r", encoding="utf-8", newline="") as fh:
                rows = {r["cavity"]: r for r in csv.DictReader(fh)}
            self.assertEqual((rows["2"]["protocol"], rows["2"]["role"]), ("UART", "tx"))
            self.assertEqual((rows["2"]["voltage_nom_mv"], rows["2"]["max_tolerant_mv"]), ("3300", "3600"))
            self.assertEqual(rows["2"]["confirm_status"], "SUGGESTED_CONFIRM")
            self.assertEqual(rows["2"]["current_ma"], "TODO")
            self.assertIn(LLM_DRAFT_TAG, rows["2"]["notes"])
            self.assertEqual((rows["3"]["voltage_nom_mv"], rows["3"]["max_tolerant_mv"]), ("1800", "2000"))
            self.assertEqual((rows["4"]["voltage_nom_mv"], rows["4"]["max_tolerant_mv"]), ("3300", "3300"))
            self.assertEqual(rows["4"]["confirm_status"], "SUGGESTED_CONFIRM")

            html = (out_dir / "roles_editor.html").read_text(encoding="utf-8")
            match = re.search(r'<script type="application/json" id="roles-editor-data">(.*?)</script>', html, re.S)
            self.assertIsNotNone(match)
            assert match is not None
            embedded = json.loads(match.group(1))
            board_rows = {r["cavity"]: r for r in embedded["boards"][0]["rows"]}
            self.assertEqual(board_rows["2"]["voltage_nom_mv"], "3300")
            self.assertEqual(board_rows["2"]["confirm_status"], "SUGGESTED_CONFIRM")
            self.assertEqual(board_rows["2"]["inferred"]["suggested_voltage_nom_mv"], 3300)
            self.assertEqual(board_rows["2"]["inferred"]["peer_ic_hint"], "U1.TX")
            self.assertEqual(board_rows["4"]["max_tolerant_mv"], "3300")

    def test_scaffold_no_env_degrades_without_network_or_crash(self) -> None:
        from harness.evidence.scaffold import init_workspace_scaffold

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            net_path = _write_unknown_board(tmp_dir)
            out_dir = tmp_dir / "ws_no_env"
            with patch.dict(os.environ, {}, clear=True), patch(
                "harness.evidence.llm_role_suggester.create_provider",
            ) as create_mock:
                summary = init_workspace_scaffold(
                    out_dir, host_specs=[f"unknown={net_path}"], assist_llm=True,
                )
            create_mock.assert_not_called()
            self.assertTrue(summary["assist_llm_note"])
            with (out_dir / "roles_unknown.csv").open("r", encoding="utf-8", newline="") as fh:
                rows = {r["cavity"]: r for r in csv.DictReader(fh)}
            self.assertEqual(rows["2"]["confirm_status"], "TODO")
            self.assertEqual(rows["2"]["voltage_nom_mv"], "TODO")

    def test_scaffold_auto_mounts_env_factory_and_batches_once(self) -> None:
        from harness.evidence.scaffold import init_workspace_scaffold

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            net_path = _write_unknown_board(tmp_dir)
            stub = _StubProvider(_suggestion_payload())
            env = {"HARNESS_LLM_PROVIDER": "deepseek", "DEEPSEEK_API_KEY": "sk-test-env"}
            with patch.dict(os.environ, env, clear=True), patch(
                "harness.evidence.llm_role_suggester.create_provider", return_value=stub,
            ):
                summary = init_workspace_scaffold(
                    tmp_dir / "ws_auto", host_specs=[f"unknown={net_path}"], assist_llm=True,
                )
            self.assertIsNone(summary["assist_llm_note"])
            self.assertEqual(stub.call_count, 1)
            with (tmp_dir / "ws_auto" / "roles_unknown.csv").open("r", encoding="utf-8", newline="") as fh:
                rows = {r["cavity"]: r for r in csv.DictReader(fh)}
            self.assertEqual((rows["2"]["protocol"], rows["2"]["voltage_nom_mv"]), ("UART", "3300"))
            self.assertEqual(rows["2"]["confirm_status"], "SUGGESTED_CONFIRM")

    def test_scaffold_disable_flag_beats_api_key(self) -> None:
        from harness.evidence.scaffold import init_workspace_scaffold

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            net_path = _write_unknown_board(tmp_dir)
            env = {"HARNESS_DISABLE_LLM": "1", "HARNESS_LLM_PROVIDER": "deepseek", "DEEPSEEK_API_KEY": "sk-test-env"}
            with patch.dict(os.environ, env, clear=True), patch(
                "harness.evidence.llm_role_suggester.create_provider",
            ) as create_mock:
                summary = init_workspace_scaffold(
                    tmp_dir / "ws_disabled", host_specs=[f"unknown={net_path}"], assist_llm=True,
                )
            create_mock.assert_not_called()
            self.assertTrue(summary["assist_llm_note"])
            with (tmp_dir / "ws_disabled" / "roles_unknown.csv").open("r", encoding="utf-8", newline="") as fh:
                rows = {r["cavity"]: r for r in csv.DictReader(fh)}
            self.assertEqual(rows["2"]["confirm_status"], "TODO")

    def test_scaffold_graceful_when_provider_raises(self) -> None:
        from harness.evidence.scaffold import init_workspace_scaffold

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            net_path = _write_unknown_board(tmp_dir)
            stub = _StubProvider(error=RuntimeError("boom"))
            suggester = build_default_llm_suggester(provider=stub, env={})
            assert suggester is not None
            out_dir = tmp_dir / "ws_boom"
            with patch.dict(os.environ, {}, clear=True):
                summary = init_workspace_scaffold(
                    out_dir, host_specs=[f"unknown={net_path}"], assist_llm=True, llm_suggester=suggester,
                )
            self.assertTrue(summary["ok"])
            with (out_dir / "roles_unknown.csv").open("r", encoding="utf-8", newline="") as fh:
                rows = {r["cavity"]: r for r in csv.DictReader(fh)}
            self.assertEqual(rows["2"]["confirm_status"], "TODO")
            self.assertEqual(rows["2"]["protocol"], "TODO")


class LLMQuickstartCliTests(unittest.TestCase):
    def test_diff_epro2_parser_and_passthrough(self) -> None:
        import argparse

        from harness.cli import EXIT_NEEDS_CONFIRMATION, build_parser
        from harness.cli import cmd_quickstart

        parser = build_parser()
        ns = parser.parse_args([
            "diff-epro2", "--host", "m.epro2", "--old", "o.epro2", "--new", "n.epro2",
            "--out-dir", "out/cli_llm", "--assist-llm",
        ])
        self.assertTrue(ns.assist_llm)
        ns_default = parser.parse_args([
            "diff-epro2", "--host", "m.epro2", "--old", "o.epro2", "--new", "n.epro2",
            "--out-dir", "out/cli_llm",
        ])
        self.assertFalse(ns_default.assist_llm)

        out_dir = Path(tempfile.mkdtemp())
        args = argparse.Namespace(
            host="m.epro2", old="o.epro2", new="n.epro2", out_dir=str(out_dir),
            confirmations=None, inherit_old_roles=None, old_target_conn=None, new_target_conn=None,
            host_conn=None, harness_id="H01", catalog=None, lceda_exe=None, l3_node_budget=None,
            overwrite=False, json=True, assist_llm=True,
        )
        with patch.object(cmd_quickstart, "validate_safe_output_dir", return_value=out_dir), \
                patch.object(cmd_quickstart, "_resolve_board_input", side_effect=[
                    ("main", Path("m.epro2"), None), ("old", Path("o.epro2"), None), ("new", Path("n.epro2"), None),
                ]), \
                patch.object(cmd_quickstart, "prepare_board_source", side_effect=[
                    (Path("m.epro2"), "main-digest"), (Path("o.epro2"), "old-digest"), (Path("n.epro2"), "new-digest"),
                ]), \
                patch.object(cmd_quickstart, "init_workspace_scaffold", return_value={}) as init_mock, \
                patch.object(cmd_quickstart, "_audit_workspace_roles", return_value=([{"board_id": "main"}], 1)), \
                patch("sys.stdout", io.StringIO()):
            rc = cmd_quickstart._cmd_diff_epro2(args)
        self.assertEqual(rc, EXIT_NEEDS_CONFIRMATION)
        self.assertIs(init_mock.call_args.kwargs.get("assist_llm"), True)


if __name__ == "__main__":
    unittest.main()
