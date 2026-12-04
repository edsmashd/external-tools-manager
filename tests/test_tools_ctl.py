"""Comprehensive offline unit tests for external-tools-manager.

All tests run in an isolated TemporaryDirectory via EXTERNAL_TOOLS_HOME and never
modify ~/.external-tools-manager or ~/.gemini/config/sidecars.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import adapters  # noqa: E402
import local_scanner  # noqa: E402
import schedule_helper  # noqa: E402
import tools_ctl  # noqa: E402
import vault  # noqa: E402


class _FakeHTTPResponse:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class ExternalToolsManagerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name) / "ext_tools_home"
        self.env = os.environ.copy()
        self.env["EXTERNAL_TOOLS_HOME"] = str(self.home)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_cli(self, *args: str, stdin_text: str | None = None, extra_env: dict[str, str] | None = None) -> tuple[int, str, str]:
        cmd = [sys.executable, str(SCRIPTS_DIR / "tools_ctl.py"), "--home", str(self.home), *args]
        run_env = dict(self.env)
        if extra_env:
            run_env.update(extra_env)
        proc = subprocess.run(
            cmd,
            env=run_env,
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr

    # 1. Init idempotency & file creation
    def test_init_idempotent(self) -> None:
        rc, out, _ = self._run_cli("init")
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out)["ok"])
        for fname in (
            ".gitignore",
            "vault/.gitignore",
            "registry.json",
            "snapshots.jsonl",
            "spend_events.jsonl",
            "alerts.jsonl",
            "DASHBOARD.md",
            "TOOL_INDEX.json",
            "RAG_CHUNKS.jsonl",
            "CAPABILITIES.md",
        ):
            self.assertTrue((self.home / fname).exists(), f"Missing {fname}")

        rc, _, _ = self._run_cli(
            "add-wallet", "--id", "or-pool", "--name", "OpenRouter",
            "--provider", "openrouter", "--kind", "prepaid_credits", "--good-for", "LLM routing"
        )
        self.assertEqual(rc, 0)
        rc, _, _ = self._run_cli("init")
        self.assertEqual(rc, 0)
        reg = tools_ctl.load_registry(self.home)
        self.assertEqual(len(reg["wallets"]), 1)

    # 2. Add entities, bidirectional link, capability enrichment, validate
    def test_crud_link_and_validate(self) -> None:
        self._run_cli("init")
        self.assertEqual(
            self._run_cli(
                "add-wallet", "--id", "media-pool", "--name", "Example Media Credits",
                "--provider", "example-media", "--kind", "prepaid_credits", "--currency", "USD",
                "--adapter", "manual", "--billing-url", "https://billing.example/media",
                "--good-for", "Prepaid pool for media generation and audio isolation"
            )[0],
            0,
        )
        self.assertEqual(
            self._run_cli(
                "add-api", "--id", "media-gateway", "--name", "Example Media Gateway",
                "--provider", "example-media", "--wallet-id", "media-pool",
                "--category", "media_video", "--secret-ref", "env:EXAMPLE_MEDIA_API_KEY",
                "--good-for", "Example media API aggregator for video and audio",
                "--tags", "video,sfx,aggregator", "--interfaces", "rest_api"
            )[0],
            0,
        )
        self.assertEqual(
            self._run_cli(
                "add-consumer", "--id", "example-agent", "--name", "Example Agent",
                "--kind", "agent", "--venture", "example-venture",
                "--attribution-method", "dedicated_key",
                "--good-for", "Produces example video and audio jobs"
            )[0],
            0,
        )
        self.assertEqual(
            self._run_cli("link", "--consumer", "example-agent", "--api", "media-gateway")[0],
            0,
        )
        self.assertEqual(
            self._run_cli(
                "add-capability", "--target-type", "api", "--id", "media-gateway",
                "--name", "Example Video Model", "--modality", "video_gen",
                "--good-for", "Audio-referenced lip-sync video clips",
                "--cost-note", "paid per clip", "--tags", "lip-sync,video"
            )[0],
            0,
        )
        rc, out, _ = self._run_cli("validate")
        self.assertEqual(rc, 0, out)
        val = json.loads(out)
        self.assertTrue(val["ok"])
        self.assertEqual(val["errors"], [])

        reg = tools_ctl.load_registry(self.home)
        self.assertIn("example-agent", reg["apis"][0]["consumers"])
        self.assertIn("media-gateway", reg["consumers"][0]["api_ids"])
        self.assertEqual(reg["apis"][0]["sub_catalog"][0]["name"], "Example Video Model")

    # 3. Secret-leak guard negative tests (MUST fail & leave disk untouched)
    def test_secret_leak_guard_blocks_raw_secrets(self) -> None:
        self._run_cli("init")
        bad_payloads = [
            ("add-wallet", "--id", "w1", "--name", "Bad", "--provider", "openai", "--kind", "prepaid_credits", "--secret-ref", "sk-proj-1234567890abcdef123456"),
            ("add-wallet", "--id", "w2", "--name", "Bad2", "--provider", "google", "--kind", "prepaid_credits", "--notes", "key AIzaSyA123456789012345678901234567890"),
            ("add-wallet", "--id", "w3", "--name", "Bad3", "--provider", "xai", "--kind", "prepaid_credits", "--good-for", "xai-abcdef1234567890abcdef12"),
            ("add-wallet", "--id", "w4", "--name", "Bad4", "--provider", "custom", "--kind", "prepaid_credits", "--notes", "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"),
            ("add-wallet", "--id", "w5", "--name", "Bad5", "--provider", "custom", "--kind", "prepaid_credits", "--secret-ref", "raw:not-allowed"),
        ]
        for args in bad_payloads:
            rc, _, err = self._run_cli(*args)
            self.assertNotEqual(rc, 0, f"Expected failure for {args}")
            self.assertIn("error", err.lower())

        self._run_cli("add-wallet", "--id", "clean-w", "--name", "Clean", "--provider", "openai", "--kind", "prepaid_credits")
        rc, _, _ = self._run_cli("record", "--wallet", "clean-w", "--balance", "10", "--note", "sk-live-abcdef123456789012345")
        self.assertNotEqual(rc, 0)
        self.assertEqual(tools_ctl.load_jsonl(self.home / "snapshots.jsonl"), [])

        reg = tools_ctl.load_registry(self.home)
        self.assertEqual([w["id"] for w in reg["wallets"]], ["clean-w"])

    # 4. Live adapters (offline mocked HTTP) & secret redaction on error
    def test_adapters_and_error_redaction(self) -> None:
        fake_secret = "sk-or-v1-test-secret-do-not-leak-9999"
        with patch.dict(os.environ, {"TEST_OR_KEY": fake_secret, "TEST_DS_KEY": "ds-secret", "TEST_EL_KEY": "el-secret", "TEST_OAI_KEY": "oai-secret"}):
            def or_opener(req, timeout=15):
                return _FakeHTTPResponse({"data": {"total_credits": 50.0, "total_usage": 12.5}})
            r = adapters.run_adapter("openrouter", {"secret_ref": "env:TEST_OR_KEY"}, http_opener=or_opener)
            self.assertTrue(r["ok"])
            self.assertEqual(r["balance"], 37.5)
            self.assertEqual(r["spend_total"], 12.5)

            def or_key_opener(req, timeout=15):
                return _FakeHTTPResponse({"data": {"usage": 10.0, "usage_daily": 1.2, "usage_weekly": 4.5, "usage_monthly": 9.0, "limit": 25.0, "limit_remaining": 15.0}})
            rk = adapters.run_adapter("openrouter_key", {"secret_ref": "env:TEST_OR_KEY"}, http_opener=or_key_opener)
            self.assertTrue(rk["ok"])
            self.assertEqual(rk["spend_7d"], 4.5)
            self.assertEqual(rk["balance"], 15.0)

            def ds_opener(req, timeout=15):
                return _FakeHTTPResponse({"is_available": True, "balance_infos": [{"currency": "USD", "total_balance": "18.42"}]})
            rd = adapters.run_adapter("deepseek", {"secret_ref": "env:TEST_DS_KEY", "currency": "USD"}, http_opener=ds_opener)
            self.assertTrue(rd["ok"])
            self.assertEqual(rd["balance"], 18.42)

            def el_opener(req, timeout=15):
                return _FakeHTTPResponse({"character_limit": 100000, "character_count": 25000, "tier": "creator"})
            re_res = adapters.run_adapter("elevenlabs", {"secret_ref": "env:TEST_EL_KEY"}, http_opener=el_opener)
            self.assertTrue(re_res["ok"])
            self.assertEqual(re_res["balance"], 75000.0)
            self.assertEqual(re_res["currency"], "CHARS")

            now_ts = int(dt.datetime.now(dt.timezone.utc).timestamp())
            def oai_opener(req, timeout=15):
                return _FakeHTTPResponse({"data": [{"start_time": now_ts - 1800, "results": [{"amount": {"value": 3.25}, "project_id": "proj_abc"}]}]})
            roai = adapters.run_adapter("openai_org", {"secret_ref": "env:TEST_OAI_KEY"}, http_opener=oai_opener)
            self.assertTrue(roai["ok"])
            self.assertEqual(roai["spend_24h"], 3.25)
            self.assertEqual(roai["raw_meta"]["by_project"]["proj_abc"], 3.25)

            def hj_opener(req, timeout=15):
                return _FakeHTTPResponse({"account": {"credits_left": 42.0, "spent_mtd": 8.0}})
            rhj = adapters.run_adapter(
                "http_json",
                {"secret_ref": "env:TEST_OR_KEY"},
                {"url": "https://api.example/credits", "balance_path": "account.credits_left", "spend_mtd_path": "account.spent_mtd", "currency": "USD"},
                http_opener=hj_opener,
            )
            self.assertTrue(rhj["ok"])
            self.assertEqual(rhj["balance"], 42.0)
            self.assertEqual(rhj["spend_mtd"], 8.0)

            def failing_opener(req, timeout=15):
                raise RuntimeError(f"Failed with Bearer {fake_secret}")
            rf = adapters.run_adapter("openrouter", {"secret_ref": "env:TEST_OR_KEY"}, http_opener=failing_opener)
            self.assertFalse(rf["ok"])
            self.assertNotIn(fake_secret, rf["error"])
            self.assertIn("[REDACTED]", rf["error"])

        def erc20_opener(req, timeout=15):
            return _FakeHTTPResponse({"jsonrpc": "2.0", "id": 1, "result": "0x0000000000000000000000000000000000000000000000000000000001851960"})
        revm = adapters.run_adapter(
            "evm_erc20",
            {"secret_ref": "public:0x1111111111111111111111111111111111111111", "currency": "USDC"},
            {"rpc_url": "https://mainnet.base.org", "token_contract": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", "decimals": 6},
            http_opener=erc20_opener,
        )
        self.assertTrue(revm["ok"])
        self.assertEqual(revm["balance"], 25.5)

        def sol_opener(req, timeout=15):
            return _FakeHTTPResponse({"jsonrpc": "2.0", "id": 1, "result": {"value": 2500000000}})
        rsol = adapters.run_adapter(
            "solana_native",
            {"secret_ref": "public:11111111111111111111111111111111"},
            {},
            http_opener=sol_opener,
        )
        self.assertTrue(rsol["ok"])
        self.assertEqual(rsol["balance"], 2.5)

        ledger_file = Path(self._tmp.name) / "local_spend.jsonl"
        now_iso = tools_ctl.now_iso()
        ledger_file.write_text(
            json.dumps({"ts": now_iso, "cost": 1.25, "consumer_id": "doc-pipeline"}) + "\n"
            + json.dumps({"ts": now_iso, "cost": 0.75, "consumer_id": "example-consumer"}) + "\n",
            encoding="utf-8",
        )
        rll = adapters.run_adapter("local_ledger", {}, {"path": str(ledger_file), "budget_cap": 10.0})
        self.assertTrue(rll["ok"])
        self.assertEqual(rll["spend_total"], 2.0)
        self.assertEqual(rll["balance"], 8.0)

    # 5. Burn rate (ignoring top-ups), runway, auto-reload, runaway spike, stale manual
    def test_burn_rate_runway_spikes_and_alerts(self) -> None:
        self._run_cli("init")
        self._run_cli(
            "add-wallet", "--id", "or-main", "--name", "OpenRouter Main",
            "--provider", "openrouter", "--kind", "prepaid_credits",
            "--adapter", "openrouter", "--secret-ref", "env:TEST_OR_SPIKE",
            "--low-warn", "15", "--low-crit", "5", "--daily-warn", "10", "--daily-crit", "20"
        )
        self._run_cli(
            "add-wallet", "--id", "fal-manual", "--name", "Fal Manual",
            "--provider", "fal", "--kind", "prepaid_credits",
            "--adapter", "manual", "--stale-days", "3", "--billing-url", "https://fal.ai/dashboard/billing"
        )
        now = dt.datetime.now(dt.timezone.utc)
        snaps = [
            {"ts": (now - dt.timedelta(days=4)).isoformat(), "wallet_id": "or-main", "balance": 10.0, "currency": "USD", "source": "adapter:openrouter"},
            {"ts": (now - dt.timedelta(days=3)).isoformat(), "wallet_id": "or-main", "balance": 8.0, "currency": "USD", "source": "adapter:openrouter"},
            {"ts": (now - dt.timedelta(days=2)).isoformat(), "wallet_id": "or-main", "balance": 48.0, "currency": "USD", "source": "manual", "note": "Manual top-up"},
            {"ts": (now - dt.timedelta(days=1)).isoformat(), "wallet_id": "or-main", "balance": 46.0, "currency": "USD", "source": "adapter:openrouter"},
        ]
        for s in snaps:
            tools_ctl.append_jsonl(self.home / "snapshots.jsonl", s)

        with patch.dict(os.environ, {"TEST_OR_SPIKE": "sk-or-test-key"}):
            def spike_opener(req, timeout=15):
                return _FakeHTTPResponse({"data": {"total_credits": 50.0, "total_usage": 47.0}})
            payload, exit_code = tools_ctl.run_check(self.home, http_opener=spike_opener)

        self.assertEqual(exit_code, 2)
        alert_kinds = {a["kind"] for a in payload["alerts"]}
        self.assertIn("low_balance", alert_kinds)
        self.assertIn("manual_stale", alert_kinds)
        or_res = next(r for r in payload["results"] if r["id"] == "or-main")
        self.assertIsNotNone(or_res["metrics"]["avg_daily_burn"])
        self.assertGreater(or_res["metrics"]["avg_daily_burn"], 5.0)
        self.assertLess(or_res["metrics"]["runway_days"], 1.0)

        reg = tools_ctl.load_registry(self.home)
        w = reg["wallets"][0]
        metrics = {
            "balance": 50.0,
            "currency": "USD",
            "spend_24h": 15.0,
            "spend_mtd": 20.0,
            "avg_daily_burn": 2.0,
            "runway_days": 25.0,
            "snapshot_count": 5,
            "age_days": 0.0,
            "auto_reload_detected": True,
        }
        eval_alerts = tools_ctl.evaluate_wallet_alerts(w, metrics)
        kinds = {a["kind"] for a in eval_alerts}
        self.assertIn("runaway_spike", kinds)
        self.assertIn("auto_reload", kinds)

    # 6. Attribution ("who's spending what") & blind spots
    def test_attribution_and_blind_spots(self) -> None:
        self._run_cli("init")
        self._run_cli("add-wallet", "--id", "or-pool", "--name", "OR Pool", "--provider", "openrouter", "--kind", "prepaid_credits")
        self._run_cli("add-api", "--id", "or-key-agent", "--name", "OR Agent Key", "--provider", "openrouter", "--wallet-id", "or-pool", "--secret-ref", "env:OR_AGENT_KEY")
        self._run_cli("add-api", "--id", "or-key-shared", "--name", "OR Shared Key", "--provider", "openrouter", "--wallet-id", "or-pool", "--secret-ref", "env:OR_SHARED")
        self._run_cli("add-consumer", "--id", "example-agent", "--name", "Example Agent", "--kind", "agent", "--venture", "venture-a", "--apis", "or-key-agent", "--attribution-method", "dedicated_key")
        self._run_cli("add-consumer", "--id", "n8n-flow", "--name", "n8n Content", "--kind", "workflow_n8n", "--venture", "venture-b", "--apis", "or-key-shared", "--attribution-method", "shared_unattributed")
        self._run_cli("add-consumer", "--id", "mcp-rube", "--name", "Rube MCP", "--kind", "mcp_server", "--venture", "Personal", "--apis", "or-key-shared", "--attribution-method", "shared_unattributed")

        tools_ctl.append_jsonl(
            self.home / "snapshots.jsonl",
            {"ts": tools_ctl.now_iso(), "wallet_id": "or-pool", "api_id": "or-key-agent", "spend_7d": 14.5, "currency": "USD"},
        )
        self._run_cli("record", "--wallet", "or-pool", "--api", "or-key-shared", "--consumer", "n8n-flow", "--cost", "3.25", "--note", "batch run")

        rc, out, _ = self._run_cli("attribution", "--days", "7", "--format", "json")
        self.assertEqual(rc, 0)
        attr = json.loads(out)
        by_cid = {r["consumer_id"]: r for r in attr["by_consumer"]}
        self.assertEqual(by_cid["example-agent"]["spend_window"], 14.5)
        self.assertEqual(by_cid["n8n-flow"]["spend_window"], 3.25)
        self.assertEqual(attr["by_venture"]["venture-a"], 14.5)
        blind_types = {b["type"] for b in attr["blind_spots"]}
        self.assertIn("consumer_unattributed", blind_types)
        self.assertIn("shared_api_key", blind_types)

    # 7. Discovery: catches unregistered MCPs & env var NAMES without leaking values
    def test_discover_never_leaks_secret_values(self) -> None:
        self._run_cli("init")
        mock_mcp = Path(self._tmp.name) / "mcp_config.json"
        secret_val = "sk-super-secret-value-never-print-me-7777"
        mock_mcp.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "meshy": {"command": "npx", "args": ["-y", "meshy-mcp"], "env": {"MESHY_API_KEY": secret_val}},
                        "stripe": {"command": "npx", "args": ["-y", "stripe-mcp"], "env": {"STRIPE_API_KEY": "sk_test_never_show"}},
                    }
                }
            ),
            encoding="utf-8",
        )
        mock_env = Path(self._tmp.name) / ".env"
        env_secret = "AIzaSySecretValueNeverAppearInOutput999"
        mock_env.write_text(f"EXAMPLE_MEDIA_API_KEY={secret_val}\nGEMINI_API_KEY={env_secret}\n", encoding="utf-8")

        rc, out, _ = self._run_cli(
            "discover", "--mcp-config", str(mock_mcp), "--env-file", str(mock_env), "--skip-env", "--format", "json"
        )
        self.assertEqual(rc, 0)
        self.assertNotIn(secret_val, out)
        self.assertNotIn(env_secret, out)
        self.assertNotIn("sk_test_never_show", out)
        data = json.loads(out)
        mcp_ids = {m["id"] for m in data["unregistered_mcps"]}
        self.assertEqual(mcp_ids, {"meshy", "stripe"})
        env_names = {e["var_name"] for e in data["unregistered_env_vars"]}
        self.assertTrue({"MESHY_API_KEY", "STRIPE_API_KEY", "EXAMPLE_MEDIA_API_KEY", "GEMINI_API_KEY"}.issubset(env_names))

    # 8. Cross-platform local scanner (mocked paths + Ollama models)
    def test_local_scanner_and_scan_local_save(self) -> None:
        self._run_cli("init")
        fake_skill_root = Path(self._tmp.name) / "skills"
        (fake_skill_root / "blender").mkdir(parents=True)
        (fake_skill_root / "blender" / "SKILL.md").write_text("---\nname: blender\n---\n", encoding="utf-8")

        fake_mcp = Path(self._tmp.name) / "mcp.json"
        fake_mcp.write_text(json.dumps({"mcpServers": {"blender-mcp": {"command": "uvx"}}}), encoding="utf-8")

        def fake_which(name: str):
            return {
                "blender": r"C:\Program Files\Blender Foundation\Blender 5.0\blender.exe",
                "ffmpeg": r"C:\ffmpeg\bin\ffmpeg.exe",
                "ollama": r"C:\Users\demo\AppData\Local\Programs\Ollama\ollama.exe",
            }.get(name)

        def fake_http(req, timeout=1.5):
            if "11434/api/tags" in req.full_url:
                return _FakeHTTPResponse({"models": [{"name": "example-chat:7b"}, {"name": "example-embed"}]})
            raise OSError("not running")

        scan = local_scanner.scan_local_machine(
            probe_services=True,
            mcp_config_path=fake_mcp,
            skill_roots=[fake_skill_root],
            which_fn=fake_which,
            path_exists_fn=lambda p: False,
            glob_fn=lambda p: [],
            http_opener=fake_http,
            host_profile={"os": "windows", "arch": "AMD64", "cpu_count": 4, "gpu": "Example GPU"},
        )
        tool_ids = {t["id"] for t in scan["tools"]}
        self.assertEqual(tool_ids, {"blender", "ffmpeg", "ollama"})
        blender = next(t for t in scan["tools"] if t["id"] == "blender")
        self.assertEqual(blender["cost_tier"], "free_local")
        self.assertEqual(blender["linked_skill"], "blender")
        self.assertEqual(blender["mcp_server_id"], "blender-mcp")
        self.assertIn("mcp", blender["access_interfaces"])

        ollama = next(t for t in scan["tools"] if t["id"] == "ollama")
        model_names = [m["name"] for m in ollama["sub_catalog"]]
        self.assertEqual(model_names, ["example-chat:7b", "example-embed"])

        for probe in local_scanner.TOOL_CATALOG:
            for win_path in probe.get("win_paths") or []:
                self.assertNotIn(win_path[:2], {"D:", "E:", "F:"}, win_path)

        if os.name == "nt":
            extra_glob = "D:" + "\\Tools\\inkscape\\inkscape.exe"
            host_os = "windows"
        else:
            extra_glob = "/opt/tools/inkscape/inkscape"
            host_os = "linux"
        with patch.dict(os.environ, {"EXTERNAL_TOOLS_EXTRA_GLOBS": extra_glob}):
            extra_scan = local_scanner.scan_local_machine(
                which_fn=lambda name: None,
                path_exists_fn=lambda p: p == extra_glob,
                glob_fn=lambda p: [],
                host_profile={"os": host_os, "arch": "x86_64", "cpu_count": 4, "gpu": None},
            )
        self.assertIn("inkscape", {t["id"] for t in extra_scan["tools"]})

    # 9. RAG & Machine-Readable Indexing + Search
    def test_rag_indexing_and_search(self) -> None:
        self._run_cli("init")
        self._run_cli(
            "add-local-tool", "--id", "blender", "--name", "Blender 5",
            "--category", "3d_creative", "--executable-path", r"C:\Tools\blender.exe",
            "--cost-tier", "free_local", "--interfaces", "cli,python_sdk",
            "--linked-skill", "blender",
            "--good-for", "Free local 3D modeling, Cycles GPU rendering, and procedural video",
            "--tags", "3d,render,video"
        )
        self._run_cli(
            "add-wallet", "--id", "media-pool", "--name", "Example Media Pool",
            "--provider", "example-media", "--kind", "prepaid_credits", "--good-for", "Media generation pool"
        )
        self._run_cli("record", "--wallet", "media-pool", "--balance", "10", "--note", "initial")
        self._run_cli(
            "add-api", "--id", "media-api", "--name", "Example Media Gateway",
            "--provider", "example-media", "--wallet-id", "media-pool",
            "--category", "media_video", "--secret-ref", "env:EXAMPLE_MEDIA_API_KEY",
            "--good-for", "AI video and audio generation aggregator",
            "--tags", "video,audio,aggregator", "--interfaces", "rest_api"
        )
        self._run_cli(
            "add-capability", "--target-type", "api", "--id", "media-api",
            "--name", "Example Clip", "--modality", "video_gen",
            "--good-for", "Lip-sync music video generation", "--tags", "lip-sync,video"
        )
        self._run_cli(
            "add-consumer", "--id", "rube", "--name", "Rube MCP Gateway",
            "--kind", "mcp_server", "--cost-tier", "freemium",
            "--good-for", "Connects 850+ SaaS apps (Notion, GitHub, Slack) via single MCP",
            "--tags", "notion,github,saas"
        )

        tool_index = json.loads((self.home / "TOOL_INDEX.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(tool_index["summary_facets"]["counts"]["free_local"], 1)
        self.assertIn("local:blender", tool_index["summary_facets"]["free_local_uids"])
        self.assertIn("mcp:rube", tool_index["summary_facets"]["has_mcp_uids"])

        chunks = [
            json.loads(line)
            for line in (self.home / "RAG_CHUNKS.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        chunk_ids = {c["id"] for c in chunks}
        self.assertIn("chunk:local:blender", chunk_ids)
        self.assertIn("chunk:api:media-api:sub:example-clip", chunk_ids)

        cap_md = (self.home / "CAPABILITIES.md").read_text(encoding="utf-8")
        self.assertIn("External Tools & Capabilities Index", cap_md)
        self.assertIn("Free & Local Tools on This Machine", cap_md)
        self.assertIn("Example Clip", cap_md)

        rc, out, _ = self._run_cli("search", "video", "--free-only", "--format", "json")
        self.assertEqual(rc, 0)
        res_free = json.loads(out)
        free_uids = [m["uid"] for m in res_free["matches"]]
        self.assertIn("local:blender", free_uids)
        self.assertNotIn("api:media-api", free_uids)

        rc, out, _ = self._run_cli("search", "lip-sync", "--format", "json")
        self.assertEqual(rc, 0)
        res_lip = json.loads(out)
        self.assertEqual(res_lip["matches"][0]["uid"], "api:media-api")
        self.assertIn("Example Clip", res_lip["matches"][0]["matched_sub_capabilities"])
        self.assertEqual(res_lip["matches"][0]["wallet_balance"], 10.0)

        rc, out, _ = self._run_cli("search", "notion", "--has-mcp", "--format", "json")
        self.assertEqual(rc, 0)
        res_mcp = json.loads(out)
        self.assertEqual(res_mcp["matches"][0]["uid"], "mcp:rube")

    # 10. Schedule helper: compliant sidecars & hidden VBS watchdog
    def test_schedule_helper_outputs(self) -> None:
        sidecar_out = Path(self._tmp.name) / "sidecars_out"
        watchdog_out = Path(self._tmp.name) / "watchdog_out"

        rc1 = schedule_helper.main(
            ["render-sidecars", "--tz", "America/New_York", "--home", str(self.home), "--out-dir", str(sidecar_out)]
        )
        self.assertEqual(rc1, 0)
        for sid in ("external-tools-daily-pulse", "external-tools-weekly-audit"):
            data = json.loads((sidecar_out / sid / "sidecar.json").read_text(encoding="utf-8"))
            self.assertEqual(data["builtin"], "schedule")
            self.assertEqual(data["restart_policy"], "always")
            self.assertTrue(data["args"][0].startswith("CRON_TZ=America/New_York "))
            self.assertEqual(data["args"][3], "--")
            grants = data["agent_permissions"]["access_grants"]
            self.assertTrue(len(grants) > 0)
            for g in grants:
                self.assertNotIn("*", g, f"Wildcard grant forbidden: {g}")

        rc2 = schedule_helper.main(["render-watchdog", "--interval-hours", "4", "--out-dir", str(watchdog_out)])
        self.assertEqual(rc2, 0)
        vbs = (watchdog_out / "external_tools_watchdog.vbs").read_text(encoding="utf-8")
        self.assertIn("WshShell.Run", vbs)
        self.assertIn(", 0, False", vbs)
        ps1 = (watchdog_out / "register_watchdog.ps1").read_text(encoding="utf-8")
        self.assertIn("schtasks /Create", ps1)

    # 11. Never-In-A-Repo guard blocks init and vault-set inside any Git repo
    def test_git_repo_exclusion_blocks_init_and_vault(self) -> None:
        repo_root = Path(self._tmp.name) / "my_repo"
        (repo_root / ".git").mkdir(parents=True)
        nested_home = repo_root / "nested" / ".external-tools-manager"

        rc_init, _, err_init = self._run_cli_with_home(nested_home, "init")
        self.assertNotEqual(rc_init, 0)
        self.assertIn("Git repository", err_init)
        self.assertFalse((nested_home / "registry.json").exists())

        with self.assertRaises(ValueError):
            vault.vault_set(nested_home, "OPENROUTER_API_KEY", "sk-or-test-1234567890123456")

    def _run_cli_with_home(self, custom_home: Path, *args: str) -> tuple[int, str, str]:
        cmd = [sys.executable, str(SCRIPTS_DIR / "tools_ctl.py"), "--home", str(custom_home), *args]
        proc = subprocess.run(
            cmd,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr

    # 12. Zone B Vault lifecycle: store, never print, resolve via adapter, vault-exec, validate
    def test_vault_lifecycle_adapter_and_exec(self) -> None:
        self._run_cli("init")
        raw_secret = "sk-or-v1-vault-secret-9876543210abcd"

        rc_set, out_set, err_set = self._run_cli("vault-set", "--name", "OR_VAULT_KEY", "--from-stdin", stdin_text=raw_secret + "\n")
        self.assertEqual(rc_set, 0, err_set)
        self.assertNotIn(raw_secret, out_set)
        set_data = json.loads(out_set)
        self.assertEqual(set_data["secret_ref"], "vault:OR_VAULT_KEY")
        self.assertEqual(set_data["key_last4"], "abcd")

        # Register wallet & api referencing vault:OR_VAULT_KEY
        self.assertEqual(
            self._run_cli(
                "add-wallet", "--id", "or-vault", "--name", "OpenRouter Vault",
                "--provider", "openrouter", "--kind", "prepaid_credits",
                "--adapter", "openrouter", "--secret-ref", "vault:OR_VAULT_KEY",
                "--good-for", "Routed LLM pool backed by local vault key"
            )[0],
            0,
        )

        # vault-list must never reveal raw secret
        rc_list, out_list, _ = self._run_cli("vault-list", "--format", "json")
        self.assertEqual(rc_list, 0)
        self.assertNotIn(raw_secret, out_list)
        vlist = json.loads(out_list)
        self.assertEqual(vlist["keys"][0]["referenced_by"], ["wallet:or-vault"])

        # Zone A files must never contain raw secret
        for zf in ("registry.json", "TOOL_INDEX.json", "RAG_CHUNKS.jsonl", "CAPABILITIES.md", "DASHBOARD.md"):
            self.assertNotIn(raw_secret, (self.home / zf).read_text(encoding="utf-8"))

        # Adapter resolves vault:OR_VAULT_KEY seamlessly
        seen_auth = {}
        def or_vault_opener(req, timeout=15):
            seen_auth["header"] = req.headers.get("Authorization")
            return _FakeHTTPResponse({"data": {"total_credits": 100.0, "total_usage": 22.5}})
        res = adapters.run_adapter("openrouter", {"secret_ref": "vault:OR_VAULT_KEY"}, http_opener=or_vault_opener, home_dir=self.home)
        self.assertTrue(res["ok"])
        self.assertEqual(res["balance"], 77.5)
        self.assertEqual(seen_auth["header"], f"Bearer {raw_secret}")

        # vault-exec injects ONLY requested vault key into child process
        rc_exec, out_exec, err_exec = self._run_cli(
            "vault-exec", "--keys", "OR_VAULT_KEY", "--",
            sys.executable, "-c", "import os; v=os.environ.get('OR_VAULT_KEY',''); print(len(v), v[-4:])"
        )
        self.assertEqual(rc_exec, 0, err_exec)
        self.assertEqual(out_exec.strip(), f"{len(raw_secret)} abcd")

        # vault-path safety check
        rc_vp, out_vp, _ = self._run_cli("vault-path")
        self.assertEqual(rc_vp, 0)
        vp = json.loads(out_vp)
        self.assertTrue(vp["outside_git_repo"])
        self.assertTrue(vp["gitignore_shield_present"])

        # validate passes with vault key present, then fails if vault key deleted
        self.assertEqual(self._run_cli("validate")[0], 0)
        rc_del, _, _ = self._run_cli("vault-delete", "--name", "OR_VAULT_KEY")
        self.assertEqual(rc_del, 0)
        rc_val2, out_val2, _ = self._run_cli("validate")
        self.assertEqual(rc_val2, 2)
        self.assertTrue(any("OR_VAULT_KEY" in e for e in json.loads(out_val2)["errors"]))

    # 13. Directories and Accounts CRUD, secret guard, RAG/CAPABILITIES & filtered search
    def test_directories_and_accounts_crud_and_search(self) -> None:
        self._run_cli("init")
        self.assertEqual(
            self._run_cli("vault-set", "--name", "GITHUB_TOKEN", "--from-stdin", stdin_text="ghp_TestTokenForAccountTest12345678")[0],
            0,
        )
        rc_dir, _, err_dir = self._run_cli(
            "add-directory", "--id", "comfy-models", "--name", "ComfyUI Checkpoints",
            "--path", r"C:\Tools\ComfyUI\models",
            "--purpose", "Local image-model checkpoints",
            "--access-mode", "hands_off_private",
            "--linked-tools", "comfyui",
            "--tags", "comfyui,models,local"
        )
        self.assertEqual(rc_dir, 0, err_dir)

        # Secret guard must reject raw secret inside add-account
        rc_bad_acc, _, _ = self._run_cli(
            "add-account", "--id", "bad-acc", "--name", "Bad Acc",
            "--service", "GitHub", "--notes", "ghp_RawSecretInsideNotes1234567890"
        )
        self.assertNotEqual(rc_bad_acc, 0)

        rc_acc, _, err_acc = self._run_cli(
            "add-account", "--id", "github-demo", "--name", "GitHub Main Account",
            "--service", "GitHub", "--login-url", "https://github.com/login",
            "--auth-method", "cli_login", "--account-identifier", "demo@example.com",
            "--cli-check-cmd", "gh auth status",
            "--secret-ref", "vault:GITHUB_TOKEN",
            "--good-for", "Code repos, PRs, releases, and GitHub CLI API calls",
            "--tags", "github,git,code"
        )
        self.assertEqual(rc_acc, 0, err_acc)

        rc_val, out_val, _ = self._run_cli("validate")
        self.assertEqual(rc_val, 0, out_val)

        cap_md = (self.home / "CAPABILITIES.md").read_text(encoding="utf-8")
        self.assertIn("Data, Project & Tool Directories", cap_md)
        self.assertIn("Sign-Ins, Accounts & Auth Pointers", cap_md)
        self.assertIn("comfy-models", cap_md)
        self.assertIn("github-demo", cap_md)

        rc_sd, out_sd, _ = self._run_cli("search", "checkpoints", "--type", "directory", "--format", "json")
        self.assertEqual(rc_sd, 0)
        md = json.loads(out_sd)["matches"]
        self.assertEqual(md[0]["uid"], "dir:comfy-models")
        self.assertEqual(md[0]["access_mode"], "hands_off_private")

        rc_sa, out_sa, _ = self._run_cli("search", "github", "--type", "account", "--format", "json")
        self.assertEqual(rc_sa, 0)
        ma = json.loads(out_sa)["matches"]
        self.assertEqual(ma[0]["uid"], "account:github-demo")
        self.assertEqual(ma[0]["cli_check_cmd"], "gh auth status")
        self.assertEqual(ma[0]["secret_ref"], "vault:GITHUB_TOKEN")


if __name__ == "__main__":
    unittest.main()
