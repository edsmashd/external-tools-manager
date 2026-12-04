"""Read-only balance, spend, and quota adapters for external-tools-manager.

All adapters use Python stdlib only, resolve credentials strictly from
`secret_ref` (`vault:KEY`, `env:VAR`, or `file:PATH#VAR`), sanitize any error
strings so secrets never leak, and support an injectable `http_opener` for tests.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from vault import vault_get


def _now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def sanitize_error(msg: str, secret: str | None) -> str:
    """Remove any occurrence of `secret` from an error message."""
    if not msg:
        return ""
    cleaned = str(msg)
    if secret and len(secret) >= 4:
        cleaned = cleaned.replace(secret, "[REDACTED]")
    cleaned = re.sub(r"(Bearer\s+)[A-Za-z0-9._\-]{8,}", r"\1[REDACTED]", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"(sk-[A-Za-z0-9_-]{8})[A-Za-z0-9_-]+", r"\1...[REDACTED]", cleaned)
    return cleaned


def _parse_env_file_value(env_path: Path, var_name: str) -> str | None:
    """Safely parse `KEY=VALUE` from a .env file without executing shell code."""
    if not env_path.exists() or not env_path.is_file():
        return None
    try:
        text = env_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        if key.strip() != var_name:
            continue
        val = val.strip()
        if len(val) >= 2 and ((val[0] == val[-1] == '"') or (val[0] == val[-1] == "'")):
            val = val[1:-1]
        elif " #" in val:
            val = val.split(" #", 1)[0].strip()
        return val or None
    return None


def _default_home_dir() -> Path:
    env_home = os.environ.get("EXTERNAL_TOOLS_HOME") or os.environ.get("API_WALLET_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".external-tools-manager").resolve()


def resolve_secret(secret_ref: str | None, home_dir: Path | None = None) -> str | None:
    """Resolve a secret value from `vault:KEY`, `env:VAR`, or `file:PATH#VAR` references."""
    if not secret_ref or not isinstance(secret_ref, str):
        return None
    ref = secret_ref.strip()
    if ref.startswith("vault:"):
        key_name = ref[6:].strip()
        return vault_get(home_dir or _default_home_dir(), key_name)
    if ref.startswith("env:"):
        var_name = ref[4:].strip()
        return os.environ.get(var_name) or None
    if ref.startswith("file:"):
        body = ref[5:].strip()
        if "#" not in body:
            return None
        path_str, var_name = body.rsplit("#", 1)
        env_path = Path(os.path.expanduser(path_str.strip()))
        return _parse_env_file_value(env_path, var_name.strip())
    # manual:, public:, keychain:, 1password: are non-automated or external
    return None


def _base_result(adapter: str, currency: str | None = None) -> dict[str, Any]:
    return {
        "ok": False,
        "adapter": adapter,
        "balance": None,
        "currency": currency,
        "spend_total": None,
        "spend_24h": None,
        "spend_7d": None,
        "spend_mtd": None,
        "limit": None,
        "auto_reload_detected": False,
        "raw_meta": {},
        "error": None,
    }


def _http_request_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
    timeout: int = 15,
    http_opener: Callable[..., Any] | None = None,
    secret_to_redact: str | None = None,
) -> dict[str, Any]:
    """Perform an HTTP request and parse JSON response safely."""
    req_headers = {"Accept": "application/json", "User-Agent": "external-tools-manager/1.0"}
    if headers:
        req_headers.update(headers)
    data_bytes = None
    if payload is not None:
        data_bytes = json.dumps(payload).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data_bytes, headers=req_headers, method=method.upper())
    opener = http_opener if http_opener is not None else urllib.request.urlopen
    try:
        resp = opener(req, timeout=timeout)
        with resp as handle:
            raw = handle.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        raise RuntimeError(sanitize_error(f"HTTP {exc.code}: {body or exc.reason}", secret_to_redact)) from exc
    except Exception as exc:
        raise RuntimeError(sanitize_error(str(exc), secret_to_redact)) from exc


def _extract_path(obj: Any, dotted_path: str | None) -> Any:
    if not dotted_path:
        return None
    cur = obj
    for part in dotted_path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list):
            try:
                idx = int(part)
                cur = cur[idx]
            except (ValueError, IndexError):
                return None
        else:
            return None
    return cur


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def adapter_openrouter(
    entity: dict[str, Any],
    check_config: dict[str, Any],
    timeout: int = 15,
    http_opener: Callable[..., Any] | None = None,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    """Check OpenRouter credit pool via GET /api/v1/credits."""
    res = _base_result("openrouter", currency="USD")
    secret = resolve_secret(entity.get("secret_ref"), home_dir=home_dir)
    if not secret:
        res["error"] = f"Missing secret for {entity.get('secret_ref')}"
        return res
    url = check_config.get("url") or "https://openrouter.ai/api/v1/credits"
    try:
        body = _http_request_json(
            url,
            headers={"Authorization": f"Bearer {secret}"},
            timeout=timeout,
            http_opener=http_opener,
            secret_to_redact=secret,
        )
        data = body.get("data", body)
        total_credits = _to_float(data.get("total_credits"))
        total_usage = _to_float(data.get("total_usage"))
        res["spend_total"] = total_usage
        if total_credits is not None and total_usage is not None:
            res["balance"] = round(total_credits - total_usage, 6)
        res["raw_meta"] = {
            "total_credits": total_credits,
            "total_usage": total_usage,
        }
        res["ok"] = True
    except Exception as exc:
        res["error"] = sanitize_error(str(exc), secret)
    return res


def adapter_openrouter_key(
    entity: dict[str, Any],
    check_config: dict[str, Any],
    timeout: int = 15,
    http_opener: Callable[..., Any] | None = None,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    """Check an individual OpenRouter API key's usage & limit via /api/v1/auth/key."""
    res = _base_result("openrouter_key", currency="USD")
    secret = resolve_secret(entity.get("secret_ref"), home_dir=home_dir)
    if not secret:
        res["error"] = f"Missing secret for {entity.get('secret_ref')}"
        return res
    url = check_config.get("url") or "https://openrouter.ai/api/v1/auth/key"
    try:
        body = _http_request_json(
            url,
            headers={"Authorization": f"Bearer {secret}"},
            timeout=timeout,
            http_opener=http_opener,
            secret_to_redact=secret,
        )
        data = body.get("data", body)
        res["spend_total"] = _to_float(data.get("usage"))
        res["spend_24h"] = _to_float(data.get("usage_daily"))
        res["spend_7d"] = _to_float(data.get("usage_weekly"))
        res["spend_mtd"] = _to_float(data.get("usage_monthly"))
        res["limit"] = _to_float(data.get("limit"))
        res["balance"] = _to_float(data.get("limit_remaining"))
        res["raw_meta"] = {
            "label": data.get("label"),
            "is_free_tier": data.get("is_free_tier"),
            "limit_reset": data.get("limit_reset"),
        }
        res["ok"] = True
    except Exception as exc:
        res["error"] = sanitize_error(str(exc), secret)
    return res


def adapter_deepseek(
    entity: dict[str, Any],
    check_config: dict[str, Any],
    timeout: int = 15,
    http_opener: Callable[..., Any] | None = None,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    """Check DeepSeek account balance via GET /user/balance."""
    res = _base_result("deepseek", currency=entity.get("currency") or "USD")
    secret = resolve_secret(entity.get("secret_ref"), home_dir=home_dir)
    if not secret:
        res["error"] = f"Missing secret for {entity.get('secret_ref')}"
        return res
    url = check_config.get("url") or "https://api.deepseek.com/user/balance"
    try:
        body = _http_request_json(
            url,
            headers={"Authorization": f"Bearer {secret}"},
            timeout=timeout,
            http_opener=http_opener,
            secret_to_redact=secret,
        )
        infos = body.get("balance_infos") or []
        chosen = infos[0] if infos else {}
        preferred_currency = (entity.get("currency") or "").upper()
        if preferred_currency and len(infos) > 1:
            for item in infos:
                if str(item.get("currency", "")).upper() == preferred_currency:
                    chosen = item
                    break
        res["balance"] = _to_float(chosen.get("total_balance"))
        res["currency"] = chosen.get("currency") or res["currency"]
        res["raw_meta"] = {
            "is_available": body.get("is_available"),
            "granted_balance": _to_float(chosen.get("granted_balance")),
            "topped_up_balance": _to_float(chosen.get("topped_up_balance")),
        }
        res["ok"] = True
    except Exception as exc:
        res["error"] = sanitize_error(str(exc), secret)
    return res


def adapter_elevenlabs(
    entity: dict[str, Any],
    check_config: dict[str, Any],
    timeout: int = 15,
    http_opener: Callable[..., Any] | None = None,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    """Check ElevenLabs character quota via GET /v1/user/subscription."""
    res = _base_result("elevenlabs", currency="CHARS")
    secret = resolve_secret(entity.get("secret_ref"), home_dir=home_dir)
    if not secret:
        res["error"] = f"Missing secret for {entity.get('secret_ref')}"
        return res
    url = check_config.get("url") or "https://api.elevenlabs.io/v1/user/subscription"
    try:
        body = _http_request_json(
            url,
            headers={"xi-api-key": secret},
            timeout=timeout,
            http_opener=http_opener,
            secret_to_redact=secret,
        )
        char_limit = _to_float(body.get("character_limit"))
        char_count = _to_float(body.get("character_count"))
        res["limit"] = char_limit
        res["spend_mtd"] = char_count
        if char_limit is not None and char_count is not None:
            res["balance"] = max(0.0, char_limit - char_count)
        res["raw_meta"] = {
            "tier": body.get("tier"),
            "status": body.get("status"),
            "next_character_count_reset_unix": body.get("next_character_count_reset_unix"),
        }
        res["ok"] = True
    except Exception as exc:
        res["error"] = sanitize_error(str(exc), secret)
    return res


def adapter_openai_org(
    entity: dict[str, Any],
    check_config: dict[str, Any],
    timeout: int = 15,
    http_opener: Callable[..., Any] | None = None,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    """Check OpenAI Organization Costs API (requires Admin API key)."""
    res = _base_result("openai_org", currency="USD")
    secret = resolve_secret(entity.get("secret_ref"), home_dir=home_dir)
    if not secret:
        res["error"] = f"Missing secret for {entity.get('secret_ref')}"
        return res
    now = _now_utc()
    start_30d = int((now - dt.timedelta(days=30)).timestamp())
    start_7d = int((now - dt.timedelta(days=7)).timestamp())
    start_24h = int((now - dt.timedelta(days=1)).timestamp())
    month_start = int(now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp())
    base_url = check_config.get("url") or "https://api.openai.com/v1/organization/costs"
    sep = "&" if "?" in base_url else "?"
    url = f"{base_url}{sep}start_time={start_30d}&bucket_width=1d&group_by=project_id"
    try:
        body = _http_request_json(
            url,
            headers={"Authorization": f"Bearer {secret}"},
            timeout=timeout,
            http_opener=http_opener,
            secret_to_redact=secret,
        )
        s24 = 0.0
        s7 = 0.0
        smtd = 0.0
        s30 = 0.0
        by_project: dict[str, float] = {}
        for bucket in body.get("data") or []:
            b_start = int(bucket.get("start_time") or 0)
            for item in bucket.get("results") or []:
                amt = _to_float((item.get("amount") or {}).get("value")) or 0.0
                proj = item.get("project_id") or "default"
                s30 += amt
                if b_start >= month_start:
                    smtd += amt
                if b_start >= start_7d:
                    s7 += amt
                if b_start >= start_24h:
                    s24 += amt
                by_project[proj] = round(by_project.get(proj, 0.0) + amt, 6)
        res["spend_24h"] = round(s24, 6)
        res["spend_7d"] = round(s7, 6)
        res["spend_mtd"] = round(smtd, 6)
        res["spend_total"] = round(s30, 6)
        res["raw_meta"] = {"by_project": by_project, "window": "30d"}
        res["ok"] = True
    except Exception as exc:
        res["error"] = sanitize_error(str(exc), secret)
    return res


def adapter_anthropic_admin(
    entity: dict[str, Any],
    check_config: dict[str, Any],
    timeout: int = 15,
    http_opener: Callable[..., Any] | None = None,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    """Check Anthropic Organizations Cost Report API (requires Admin API key)."""
    res = _base_result("anthropic_admin", currency="USD")
    secret = resolve_secret(entity.get("secret_ref"), home_dir=home_dir)
    if not secret:
        res["error"] = f"Missing secret for {entity.get('secret_ref')}"
        return res
    now = _now_utc()
    start_iso = (now - dt.timedelta(days=30)).strftime("%Y-%m-%dT00:00:00Z")
    end_iso = now.strftime("%Y-%m-%dT23:59:59Z")
    base_url = check_config.get("url") or "https://api.anthropic.com/v1/organizations/cost_report"
    params = urllib.parse.urlencode({"starting_at": start_iso, "ending_at": end_iso, "bucket_width": "1d"})
    sep = "&" if "?" in base_url else "?"
    url = f"{base_url}{sep}{params}"
    try:
        body = _http_request_json(
            url,
            headers={"x-api-key": secret, "anthropic-version": "2023-06-01"},
            timeout=timeout,
            http_opener=http_opener,
            secret_to_redact=secret,
        )
        cutoff_24h = (now - dt.timedelta(days=1)).isoformat()
        cutoff_7d = (now - dt.timedelta(days=7)).isoformat()
        cutoff_mtd = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()
        s24 = 0.0
        s7 = 0.0
        smtd = 0.0
        s30 = 0.0
        by_workspace: dict[str, float] = {}
        for bucket in body.get("data") or []:
            b_start = str(bucket.get("starting_at") or "")
            for item in bucket.get("results") or []:
                # Anthropic cost_report returns cents as string/number in `amount` (or USD float if custom)
                raw_amt = _to_float(item.get("amount")) or 0.0
                scale = float(check_config.get("amount_divisor", 100.0))
                amt = raw_amt / scale if scale else raw_amt
                ws = item.get("workspace_id") or "default"
                s30 += amt
                if b_start >= cutoff_mtd:
                    smtd += amt
                if b_start >= cutoff_7d:
                    s7 += amt
                if b_start >= cutoff_24h:
                    s24 += amt
                by_workspace[ws] = round(by_workspace.get(ws, 0.0) + amt, 6)
        res["spend_24h"] = round(s24, 6)
        res["spend_7d"] = round(s7, 6)
        res["spend_mtd"] = round(smtd, 6)
        res["spend_total"] = round(s30, 6)
        res["raw_meta"] = {"by_workspace": by_workspace}
        res["ok"] = True
    except Exception as exc:
        res["error"] = sanitize_error(str(exc), secret)
    return res


def adapter_moonshot(
    entity: dict[str, Any],
    check_config: dict[str, Any],
    timeout: int = 15,
    http_opener: Callable[..., Any] | None = None,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    """Check Moonshot AI balance via GET /v1/users/me/balance."""
    res = _base_result("moonshot", currency=entity.get("currency") or "USD")
    secret = resolve_secret(entity.get("secret_ref"), home_dir=home_dir)
    if not secret:
        res["error"] = f"Missing secret for {entity.get('secret_ref')}"
        return res
    url = check_config.get("url") or "https://api.moonshot.ai/v1/users/me/balance"
    try:
        body = _http_request_json(
            url,
            headers={"Authorization": f"Bearer {secret}"},
            timeout=timeout,
            http_opener=http_opener,
            secret_to_redact=secret,
        )
        data = body.get("data", body)
        res["balance"] = _to_float(data.get("available_balance"))
        res["raw_meta"] = {
            "voucher_balance": _to_float(data.get("voucher_balance")),
            "cash_balance": _to_float(data.get("cash_balance")),
        }
        res["ok"] = True
    except Exception as exc:
        res["error"] = sanitize_error(str(exc), secret)
    return res


def adapter_http_json(
    entity: dict[str, Any],
    check_config: dict[str, Any],
    timeout: int = 15,
    http_opener: Callable[..., Any] | None = None,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    """Declarative generic REST adapter for Example, LiteLLM, Portkey, or custom APIs."""
    currency = check_config.get("currency") or entity.get("currency") or "USD"
    res = _base_result("http_json", currency=currency)
    url = check_config.get("url")
    if not url:
        res["error"] = "http_json requires check_config.url"
        return res
    secret = resolve_secret(entity.get("secret_ref"), home_dir=home_dir)
    headers: dict[str, str] = {}
    if secret:
        auth_header = check_config.get("auth_header", "Authorization")
        auth_prefix = check_config.get("auth_prefix", "Bearer ")
        headers[auth_header] = f"{auth_prefix}{secret}"
    elif check_config.get("require_auth", True) and entity.get("secret_ref", "").startswith(("vault:", "env:", "file:")):
        res["error"] = f"Missing secret for {entity.get('secret_ref')}"
        return res
    try:
        body = _http_request_json(
            url,
            method=check_config.get("method", "GET"),
            headers=headers,
            timeout=timeout,
            http_opener=http_opener,
            secret_to_redact=secret,
        )
        res["balance"] = _to_float(_extract_path(body, check_config.get("balance_path")))
        res["spend_total"] = _to_float(_extract_path(body, check_config.get("spend_path")))
        res["spend_24h"] = _to_float(_extract_path(body, check_config.get("spend_24h_path")))
        res["spend_7d"] = _to_float(_extract_path(body, check_config.get("spend_7d_path")))
        res["spend_mtd"] = _to_float(_extract_path(body, check_config.get("spend_mtd_path")))
        res["limit"] = _to_float(_extract_path(body, check_config.get("limit_path")))
        res["ok"] = True
    except Exception as exc:
        res["error"] = sanitize_error(str(exc), secret)
    return res


def _resolve_public_address(entity: dict[str, Any], check_config: dict[str, Any]) -> str | None:
    addr = check_config.get("address")
    if addr:
        return str(addr).strip()
    ref = str(entity.get("secret_ref") or "")
    if ref.startswith("public:"):
        return ref[7:].strip()
    return None


def adapter_evm_native(
    entity: dict[str, Any],
    check_config: dict[str, Any],
    timeout: int = 15,
    http_opener: Callable[..., Any] | None = None,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    """Check native EVM gas token balance (ETH, POL, etc.) using public address only."""
    currency = check_config.get("currency") or entity.get("currency") or "ETH"
    res = _base_result("evm_native", currency=currency)
    rpc_url = check_config.get("rpc_url")
    address = _resolve_public_address(entity, check_config)
    if not rpc_url or not address:
        res["error"] = "evm_native requires check_config.rpc_url and public address"
        return res
    decimals = int(check_config.get("decimals", 18))
    try:
        body = _http_request_json(
            rpc_url,
            method="POST",
            payload={"jsonrpc": "2.0", "id": 1, "method": "eth_getBalance", "params": [address, "latest"]},
            timeout=timeout,
            http_opener=http_opener,
        )
        if "error" in body:
            res["error"] = str(body["error"])
            return res
        raw_hex = body.get("result", "0x0")
        wei = int(raw_hex, 16)
        res["balance"] = round(wei / (10 ** decimals), 8)
        res["raw_meta"] = {"chain": check_config.get("chain", "evm"), "address": address}
        res["ok"] = True
    except Exception as exc:
        res["error"] = str(exc)
    return res


def adapter_evm_erc20(
    entity: dict[str, Any],
    check_config: dict[str, Any],
    timeout: int = 15,
    http_opener: Callable[..., Any] | None = None,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    """Check EVM ERC-20 token balance (e.g., USDC on Base) via balanceOf(address)."""
    currency = check_config.get("currency") or entity.get("currency") or "USDC"
    res = _base_result("evm_erc20", currency=currency)
    rpc_url = check_config.get("rpc_url")
    token_contract = check_config.get("token_contract")
    address = _resolve_public_address(entity, check_config)
    if not rpc_url or not token_contract or not address:
        res["error"] = "evm_erc20 requires rpc_url, token_contract, and public address"
        return res
    decimals = int(check_config.get("decimals", 6))
    clean_addr = address.lower().removeprefix("0x").rjust(64, "0")
    call_data = f"0x70a08231{clean_addr}"
    try:
        body = _http_request_json(
            rpc_url,
            method="POST",
            payload={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "eth_call",
                "params": [{"to": token_contract, "data": call_data}, "latest"],
            },
            timeout=timeout,
            http_opener=http_opener,
        )
        if "error" in body:
            res["error"] = str(body["error"])
            return res
        raw_hex = body.get("result", "0x0")
        units = int(raw_hex, 16) if raw_hex and raw_hex != "0x" else 0
        res["balance"] = round(units / (10 ** decimals), 6)
        res["raw_meta"] = {
            "chain": check_config.get("chain", "evm"),
            "token_contract": token_contract,
            "address": address,
        }
        res["ok"] = True
    except Exception as exc:
        res["error"] = str(exc)
    return res


def adapter_solana_native(
    entity: dict[str, Any],
    check_config: dict[str, Any],
    timeout: int = 15,
    http_opener: Callable[..., Any] | None = None,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    """Check Solana native SOL balance via JSON-RPC getBalance using public address."""
    currency = check_config.get("currency") or entity.get("currency") or "SOL"
    res = _base_result("solana_native", currency=currency)
    rpc_url = check_config.get("rpc_url") or "https://api.mainnet-beta.solana.com"
    address = _resolve_public_address(entity, check_config)
    if not address:
        res["error"] = "solana_native requires public address"
        return res
    try:
        body = _http_request_json(
            rpc_url,
            method="POST",
            payload={"jsonrpc": "2.0", "id": 1, "method": "getBalance", "params": [address]},
            timeout=timeout,
            http_opener=http_opener,
        )
        if "error" in body:
            res["error"] = str(body["error"])
            return res
        lamports = int(((body.get("result") or {}).get("value")) or 0)
        res["balance"] = round(lamports / 1_000_000_000, 9)
        res["raw_meta"] = {"address": address}
        res["ok"] = True
    except Exception as exc:
        res["error"] = str(exc)
    return res


def adapter_local_ledger(
    entity: dict[str, Any],
    check_config: dict[str, Any],
    timeout: int = 15,
    http_opener: Callable[..., Any] | None = None,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    """Aggregate local JSONL spend records (e.g., local-spend-ledger or custom meter)."""
    res = _base_result("local_ledger", currency=entity.get("currency") or "USD")
    ledger_path_str = check_config.get("path")
    if not ledger_path_str:
        res["error"] = "local_ledger requires check_config.path"
        return res
    ledger_path = Path(os.path.expanduser(str(ledger_path_str)))
    if not ledger_path.exists():
        res["error"] = f"Ledger file not found: {ledger_path}"
        return res
    now = _now_utc()
    cut_24h = now - dt.timedelta(days=1)
    cut_7d = now - dt.timedelta(days=7)
    cut_mtd = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    s24 = 0.0
    s7 = 0.0
    smtd = 0.0
    stotal = 0.0
    by_consumer: dict[str, float] = {}
    try:
        for raw in ledger_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line:
                continue
            row = json.loads(line)
            cost = _to_float(row.get("cost"))
            if cost is None:
                cost = _to_float(row.get("amount")) or 0.0
            stotal += cost
            ts_str = row.get("ts") or row.get("timestamp")
            parsed_ts = None
            if ts_str:
                try:
                    parsed_ts = dt.datetime.fromisoformat(str(ts_str).replace("Z", "+00:00"))
                    if parsed_ts.tzinfo is None:
                        parsed_ts = parsed_ts.replace(tzinfo=dt.timezone.utc)
                except ValueError:
                    parsed_ts = None
            if parsed_ts:
                if parsed_ts >= cut_24h:
                    s24 += cost
                if parsed_ts >= cut_7d:
                    s7 += cost
                if parsed_ts >= cut_mtd:
                    smtd += cost
            consumer = row.get("consumer_id") or row.get("consumer") or row.get("agent")
            if consumer:
                by_consumer[str(consumer)] = round(by_consumer.get(str(consumer), 0.0) + cost, 6)
        cap = _to_float(check_config.get("budget_cap"))
        res["spend_total"] = round(stotal, 6)
        res["spend_24h"] = round(s24, 6)
        res["spend_7d"] = round(s7, 6)
        res["spend_mtd"] = round(smtd, 6)
        if cap is not None:
            res["limit"] = cap
            res["balance"] = round(max(0.0, cap - stotal), 6)
        res["raw_meta"] = {"by_consumer": by_consumer, "ledger_path": str(ledger_path)}
        res["ok"] = True
    except Exception as exc:
        res["error"] = str(exc)
    return res


def adapter_manual(
    entity: dict[str, Any],
    check_config: dict[str, Any],
    timeout: int = 15,
    http_opener: Callable[..., Any] | None = None,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    """No-op adapter for dashboard-only providers; caller evaluates manual snapshot staleness."""
    res = _base_result("manual", currency=entity.get("currency") or "USD")
    res["ok"] = True
    res["raw_meta"] = {"manual": True}
    return res


ADAPTER_REGISTRY: dict[str, Callable[..., dict[str, Any]]] = {
    "openrouter": adapter_openrouter,
    "openrouter_key": adapter_openrouter_key,
    "deepseek": adapter_deepseek,
    "elevenlabs": adapter_elevenlabs,
    "openai_org": adapter_openai_org,
    "anthropic_admin": adapter_anthropic_admin,
    "moonshot": adapter_moonshot,
    "http_json": adapter_http_json,
    "evm_native": adapter_evm_native,
    "evm_erc20": adapter_evm_erc20,
    "solana_native": adapter_solana_native,
    "local_ledger": adapter_local_ledger,
    "manual": adapter_manual,
}


def run_adapter(
    adapter_name: str,
    entity: dict[str, Any],
    check_config: dict[str, Any] | None = None,
    timeout: int = 15,
    http_opener: Callable[..., Any] | None = None,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    """Dispatch a check by adapter name."""
    fn = ADAPTER_REGISTRY.get(adapter_name)
    if fn is None:
        res = _base_result(adapter_name, currency=entity.get("currency"))
        res["error"] = f"Unknown adapter: {adapter_name}"
        return res
    return fn(entity, check_config or {}, timeout=timeout, http_opener=http_opener, home_dir=home_dir)
