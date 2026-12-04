#!/usr/bin/env python3
"""CLI for external-tools-manager: unified external tools, directories, sign-ins,
API keys, wallets, spend attribution, local PC/Mac capabilities, and local vault.

Zero third-party dependencies. State lives outside all Git repos and outside
the skill folder at $EXTERNAL_TOOLS_HOME (default: ~/.external-tools-manager).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from adapters import ADAPTER_REGISTRY, run_adapter
from hook_installer import install_antigravity_hook, install_claude_hook, uninstall_hook
from indexing import FREE_COST_TIERS, search_index, write_indexes
from local_scanner import scan_local_machine, scan_mcp_servers
from skill_scanner import DOMAIN_LABELS, detect_skill_overlaps, scan_skills
from vault import (
    assert_outside_git_repo,
    ensure_gitignore_shield,
    find_enclosing_git_repo,
    vault_delete,
    vault_file,
    vault_get,
    vault_list,
    vault_read_all,
    vault_set,
)


ALLOWED_SECRET_PREFIXES = ("vault:", "env:", "file:", "keychain:", "1password:", "manual:", "public:")

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("OpenAI/Anthropic/OpenRouter/DeepSeek/Stripe sk- key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")),
    ("Google API key (AIza...)", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}")),
    ("xAI key (xai-...)", re.compile(r"\bxai-[A-Za-z0-9_-]{16,}")),
    ("GitHub classic PAT (ghp_...)", re.compile(r"\bghp_[A-Za-z0-9]{20,}")),
    ("GitHub fine-grained PAT", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}")),
    ("AWS Access Key (AKIA...)", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Slack token (xox...)", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}")),
    ("Raw Bearer token", re.compile(r"Bearer\s+[A-Za-z0-9._\-]{20,}", re.IGNORECASE)),
    ("Private key PEM block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
]

SENSITIVE_FIELD_NAMES = ("secret", "private_key", "mnemonic", "seed_phrase", "api_key", "token")
HEX_64_RE = re.compile(r"^(?:0x)?[0-9a-fA-F]{64}$")

ENV_KEY_NAME_HINT_RE = re.compile(
    r"(?:API_KEY|SECRET_KEY|ACCESS_TOKEN|AUTH_TOKEN|ADMIN_KEY|CLIENT_SECRET|PRIVATE_KEY|SIGNING_KEY|_TOKEN|_KEY)$",
    re.IGNORECASE,
)


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def now_iso() -> str:
    return now_utc().isoformat().replace("+00:00", "Z")


def parse_iso(ts: str | None) -> dt.datetime | None:
    if not ts:
        return None
    try:
        parsed = dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed
    except ValueError:
        return None


def get_home(override: str | Path | None = None) -> Path:
    if override is not None:
        return Path(override).expanduser().resolve()
    env_home = os.environ.get("EXTERNAL_TOOLS_HOME") or os.environ.get("API_WALLET_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".external-tools-manager").resolve()


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def scan_for_secrets(obj: Any, path_prefix: str = "root") -> list[str]:
    """Recursively scan an object/string for accidental raw secret material."""
    violations: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            k_str = str(k)
            child_path = f"{path_prefix}.{k_str}"
            if k_str.lower() == "secret_ref" and isinstance(v, str) and v.strip():
                if not v.strip().startswith(ALLOWED_SECRET_PREFIXES):
                    violations.append(
                        f"{child_path}: secret_ref must start with one of {ALLOWED_SECRET_PREFIXES}"
                    )
            if isinstance(v, str) and any(s in k_str.lower() for s in SENSITIVE_FIELD_NAMES):
                if HEX_64_RE.match(v.strip()) and not v.strip().startswith("public:"):
                    violations.append(f"{child_path}: looks like a raw 64-hex private key")
            violations.extend(scan_for_secrets(v, child_path))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            violations.extend(scan_for_secrets(item, f"{path_prefix}[{idx}]"))
    elif isinstance(obj, str):
        for label, pat in SECRET_PATTERNS:
            if pat.search(obj):
                violations.append(f"{path_prefix}: matched raw secret pattern ({label})")
    return violations


def assert_no_secrets(obj: Any, context: str = "payload") -> None:
    violations = scan_for_secrets(obj, context)
    if violations:
        raise ValueError("SECRET GUARD BLOCKED WRITE:\n  - " + "\n  - ".join(violations))


def validate_secret_ref(ref: str | None) -> str | None:
    if ref is None:
        return None
    clean = ref.strip()
    if not clean:
        return None
    if not clean.startswith(ALLOWED_SECRET_PREFIXES):
        raise ValueError(
            f"Invalid secret_ref '{clean}'. Must start with one of {ALLOWED_SECRET_PREFIXES} "
            "(never pass raw API keys or private keys)."
        )
    assert_no_secrets({"secret_ref": clean}, "secret_ref")
    return clean


def default_routing_rules() -> dict[str, Any]:
    return {
        "pinned_principles": [],
        "disambiguations": [],
        "combos": [],
        "ignored_skills": [],
    }


def empty_registry() -> dict[str, Any]:
    return {
        "schema_version": 4,
        "updated_at": now_iso(),
        "host_profile": {},
        "wallets": [],
        "apis": [],
        "consumers": [],
        "local_tools": [],
        "directories": [],
        "accounts": [],
        "skills": [],
        "routing_rules": default_routing_rules(),
    }


def load_registry(home: Path) -> dict[str, Any]:
    reg_path = home / "registry.json"
    if not reg_path.exists():
        raise FileNotFoundError(f"Registry not found at {reg_path}. Run `tools_ctl.py init` first.")
    data = json.loads(reg_path.read_text(encoding="utf-8"))
    for key in ("wallets", "apis", "consumers", "local_tools", "directories", "accounts", "skills"):
        data.setdefault(key, [])
    rr = data.setdefault("routing_rules", default_routing_rules())
    if not isinstance(rr, dict):
        rr = default_routing_rules()
        data["routing_rules"] = rr
    for rk in ("pinned_principles", "disambiguations", "combos", "ignored_skills"):
        rr.setdefault(rk, [])
    data.setdefault("schema_version", 4)
    data.setdefault("host_profile", {})
    return data


def save_registry(home: Path, reg: dict[str, Any]) -> None:
    assert_outside_git_repo(home)
    ensure_gitignore_shield(home)
    reg["updated_at"] = now_iso()
    reg["schema_version"] = 4
    assert_no_secrets(reg, "registry.json")
    _atomic_write_text(home / "registry.json", json.dumps(reg, indent=2, ensure_ascii=False) + "\n")


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line:
            continue
        rows.append(json.loads(line))
    return rows


def append_jsonl(path: Path, row: dict[str, Any]) -> None:
    assert_no_secrets(row, path.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _parse_csv(val: str | None) -> list[str]:
    if not val:
        return []
    return [x.strip() for x in val.split(",") if x.strip()]


def _parse_json_arg(val: str | None, default: Any) -> Any:
    if not val:
        return default
    return json.loads(val)


def _upsert_by_id(items: list[dict[str, Any]], new_item: dict[str, Any]) -> list[dict[str, Any]]:
    tid = new_item["id"]
    now = now_iso()
    for idx, existing in enumerate(items):
        if existing.get("id") == tid:
            merged = dict(existing)
            merged.update({k: v for k, v in new_item.items() if v is not None})
            merged.setdefault("added_at", existing.get("added_at") or now)
            merged["updated_at"] = now
            items[idx] = merged
            return items
    new_item.setdefault("added_at", now)
    new_item["updated_at"] = now
    items.append(new_item)
    return items


def _latest_snapshots_map(snapshots: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    for s in snapshots:
        if s.get("api_id"):
            latest[f"api:{s['api_id']}"] = s
        elif s.get("wallet_id"):
            latest[f"wallet:{s['wallet_id']}"] = s
    return latest


def _refresh_derived_files(home: Path, reg: dict[str, Any]) -> dict[str, Any]:
    snapshots = load_jsonl(home / "snapshots.jsonl")
    latest = _latest_snapshots_map(snapshots)
    tool_index = write_indexes(home, reg, latest)
    alerts = load_jsonl(home / "alerts.jsonl")
    dash = render_dashboard_md(reg, snapshots, alerts)
    _atomic_write_text(home / "DASHBOARD.md", dash)
    return tool_index


# ---------------------------------------------------------------------------
# Burn rate, runway, and threshold evaluation
# ---------------------------------------------------------------------------

def compute_wallet_metrics(
    wallet: dict[str, Any],
    wallet_snaps: list[dict[str, Any]],
    latest_snap: dict[str, Any] | None,
) -> dict[str, Any]:
    """Compute 7d burn rate (ignoring top-up jumps), runway days, and auto-reload flag."""
    ordered = sorted(
        wallet_snaps,
        key=lambda s: s.get("ts") or "",
    )
    now = now_utc()
    cutoff_7d = now - dt.timedelta(days=7)

    # Compute burn from balance drops over the last 7d, ignoring balance increases (top-ups)
    burn_total = 0.0
    covered_days = 0.0
    unexpected_reload = False

    prev_bal: float | None = None
    prev_ts: dt.datetime | None = None
    for snap in ordered:
        ts = parse_iso(snap.get("ts"))
        bal = snap.get("balance")
        if ts is None or bal is None:
            continue
        bal_f = float(bal)
        if ts >= cutoff_7d and prev_bal is not None and prev_ts is not None:
            delta_bal = bal_f - prev_bal
            dt_days = max(0.0, (ts - prev_ts).total_seconds() / 86400.0)
            if delta_bal <= 0:
                burn_total += abs(delta_bal)
                covered_days += dt_days
            else:
                note = str(snap.get("note") or "").lower()
                if "top" not in note and "deposit" not in note and "reload" not in note and snap.get("source") != "manual":
                    unexpected_reload = True
        prev_bal = bal_f
        prev_ts = ts

    avg_daily_burn: float | None = None
    if covered_days >= 0.25 and burn_total > 0:
        avg_daily_burn = round(burn_total / covered_days, 4)
    else:
        # Fall back to explicit spend_7d / spend_24h if balance-delta history isn't populated
        if latest_snap:
            if latest_snap.get("spend_7d") is not None:
                avg_daily_burn = round(float(latest_snap["spend_7d"]) / 7.0, 4)
            elif latest_snap.get("spend_24h") is not None:
                avg_daily_burn = round(float(latest_snap["spend_24h"]), 4)

    cur_bal = float(latest_snap["balance"]) if (latest_snap and latest_snap.get("balance") is not None) else None
    runway_days: float | None = None
    if cur_bal is not None and avg_daily_burn is not None and avg_daily_burn > 0:
        runway_days = round(cur_bal / avg_daily_burn, 2)

    age_days: float | None = None
    if latest_snap and latest_snap.get("ts"):
        lts = parse_iso(latest_snap["ts"])
        if lts:
            age_days = round((now - lts).total_seconds() / 86400.0, 2)

    return {
        "balance": cur_bal,
        "currency": (latest_snap or {}).get("currency") or wallet.get("currency"),
        "spend_24h": (latest_snap or {}).get("spend_24h"),
        "spend_7d": (latest_snap or {}).get("spend_7d"),
        "spend_mtd": (latest_snap or {}).get("spend_mtd"),
        "avg_daily_burn": avg_daily_burn,
        "runway_days": runway_days,
        "snapshot_count": len(ordered),
        "last_checked_at": (latest_snap or {}).get("ts"),
        "age_days": age_days,
        "auto_reload_detected": unexpected_reload or bool((latest_snap or {}).get("auto_reload_detected")),
    }


def evaluate_wallet_alerts(
    wallet: dict[str, Any],
    metrics: dict[str, Any],
    adapter_result: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Evaluate threshold alerts for one wallet."""
    wid = wallet["id"]
    alerts: list[dict[str, Any]] = []
    ts = now_iso()

    def _add(severity: str, kind: str, message: str) -> None:
        alerts.append(
            {
                "ts": ts,
                "severity": severity,
                "kind": kind,
                "wallet_id": wid,
                "message": message,
                "resolved": False,
            }
        )

    if adapter_result and not adapter_result.get("ok"):
        _add("warn", "adapter_error", f"Check failed for {wid}: {adapter_result.get('error')}")

    bal = metrics.get("balance")
    cur = metrics.get("currency") or wallet.get("currency") or ""
    low_crit = wallet.get("low_balance_crit")
    low_warn = wallet.get("low_balance_warn")

    if bal is not None:
        if low_crit is not None and bal <= float(low_crit):
            _add("crit", "low_balance", f"{wid} balance {bal} {cur} <= critical threshold {low_crit} {cur}")
        elif low_warn is not None and bal <= float(low_warn):
            _add("warn", "low_balance", f"{wid} balance {bal} {cur} <= warning threshold {low_warn} {cur}")

    runway = metrics.get("runway_days")
    if runway is not None:
        if runway <= 3.0:
            _add("crit", "low_runway", f"{wid} estimated runway is {runway} days (<= 3d critical)")
        elif runway <= 7.0:
            _add("warn", "low_runway", f"{wid} estimated runway is {runway} days (<= 7d warning)")

    s24 = metrics.get("spend_24h")
    daily_crit = wallet.get("daily_spend_crit")
    daily_warn = wallet.get("daily_spend_warn")
    if s24 is not None:
        s24_f = float(s24)
        if daily_crit is not None and s24_f >= float(daily_crit):
            _add("crit", "daily_spend", f"{wid} 24h spend {s24_f} {cur} >= critical cap {daily_crit}")
        elif daily_warn is not None and s24_f >= float(daily_warn):
            _add("warn", "daily_spend", f"{wid} 24h spend {s24_f} {cur} >= warning {daily_warn}")

        avg_burn = metrics.get("avg_daily_burn")
        if (
            avg_burn is not None
            and avg_burn >= 1.0
            and metrics.get("snapshot_count", 0) >= 3
            and s24_f > 2.5 * avg_burn
        ):
            _add(
                "crit",
                "runaway_spike",
                f"{wid} 24h spend {s24_f} {cur} is {s24_f / avg_burn:.1f}x its 7d avg ({avg_burn:.2f}/day)",
            )

    smtd = metrics.get("spend_mtd")
    mbudget = wallet.get("monthly_budget")
    if smtd is not None and mbudget is not None and float(mbudget) > 0:
        pct = float(smtd) / float(mbudget)
        if pct >= 1.0:
            _add("crit", "monthly_budget", f"{wid} MTD spend {smtd} >= 100% of monthly budget {mbudget}")
        elif pct >= 0.8:
            _add("warn", "monthly_budget", f"{wid} MTD spend {smtd} >= 80% of monthly budget {mbudget}")

    if metrics.get("auto_reload_detected"):
        _add("warn", "auto_reload", f"{wid} balance increased unexpectedly (possible auto-reload)")

    if wallet.get("adapter") in (None, "manual") and wallet.get("status", "active") == "active":
        stale_days = float(wallet.get("stale_days", 7))
        age = metrics.get("age_days")
        if age is None or age > stale_days:
            burl = wallet.get("billing_url") or "provider billing dashboard"
            age_desc = "never checked" if age is None else f"{age:.1f}d old"
            _add("warn", "manual_stale", f"{wid} manual wallet check is {age_desc} (limit {stale_days}d). Check: {burl}")

    return alerts


# ---------------------------------------------------------------------------
# Attribution & Reporting
# ---------------------------------------------------------------------------

def compute_attribution(
    reg: dict[str, Any],
    snapshots: list[dict[str, Any]],
    spend_events: list[dict[str, Any]],
    days: int = 7,
) -> dict[str, Any]:
    """Aggregate who is spending what across consumers, ventures, MCPs, and APIs."""
    cutoff = now_utc() - dt.timedelta(days=days)
    apis_by_id = {a["id"]: a for a in reg.get("apis") or []}
    consumers_by_id = {c["id"]: c for c in reg.get("consumers") or []}

    by_consumer: dict[str, dict[str, Any]] = {}
    by_venture: dict[str, float] = {}
    by_provider: dict[str, float] = {}

    def _ensure_consumer(cid: str) -> dict[str, Any]:
        if cid not in by_consumer:
            cobj = consumers_by_id.get(cid, {})
            by_consumer[cid] = {
                "consumer_id": cid,
                "name": cobj.get("name") or cid,
                "kind": cobj.get("kind") or "unknown",
                "venture": cobj.get("venture") or "Personal",
                "attribution_method": cobj.get("attribution_method") or "unknown",
                "spend_window": 0.0,
                "events": 0,
                "apis": set(),
            }
        return by_consumer[cid]

    # 1. Explicit spend_events.jsonl
    for ev in spend_events:
        ts = parse_iso(ev.get("ts"))
        if ts and ts < cutoff:
            continue
        cost = float(ev.get("cost") or 0.0)
        cid = ev.get("consumer_id") or "unattributed"
        aid = ev.get("api_id")
        api_obj = apis_by_id.get(aid, {})
        prov = api_obj.get("provider") or ev.get("provider") or "unknown"

        rec = _ensure_consumer(cid)
        rec["spend_window"] = round(rec["spend_window"] + cost, 6)
        rec["events"] += 1
        if aid:
            rec["apis"].add(aid)
        venture = rec["venture"]
        by_venture[venture] = round(by_venture.get(venture, 0.0) + cost, 6)
        by_provider[prov] = round(by_provider.get(prov, 0.0) + cost, 6)

    # 2. Dedicated per-key API snapshots (e.g., openrouter_key) when single consumer owns the key
    latest_api_snaps: dict[str, dict[str, Any]] = {}
    for s in snapshots:
        if s.get("api_id"):
            latest_api_snaps[s["api_id"]] = s

    for aid, snap in latest_api_snaps.items():
        api_obj = apis_by_id.get(aid)
        if not api_obj:
            continue
        s_val = snap.get("spend_7d") if days <= 7 else snap.get("spend_mtd")
        if s_val is None:
            s_val = snap.get("spend_24h")
        if s_val is None:
            continue
        cost = float(s_val)
        linked_consumers = list(api_obj.get("consumers") or [])
        cid = linked_consumers[0] if len(linked_consumers) == 1 else f"shared:{aid}"
        rec = _ensure_consumer(cid)
        # Prefer per-key snapshot value when no granular spend_events were recorded for this api
        if aid not in rec["apis"]:
            rec["spend_window"] = round(rec["spend_window"] + cost, 6)
            rec["apis"].add(aid)
            venture = rec["venture"]
            by_venture[venture] = round(by_venture.get(venture, 0.0) + cost, 6)
            prov = api_obj.get("provider") or "unknown"
            by_provider[prov] = round(by_provider.get(prov, 0.0) + cost, 6)

    # 3. Blind spots: shared_unattributed consumers or APIs shared by >1 consumer
    blind_spots: list[dict[str, Any]] = []
    for c in reg.get("consumers") or []:
        if c.get("attribution_method") == "shared_unattributed":
            blind_spots.append(
                {
                    "type": "consumer_unattributed",
                    "id": c["id"],
                    "detail": f"Consumer `{c['id']}` ({c.get('kind')}) uses shared_unattributed keys; split into a dedicated sub-key.",
                }
            )
    for api in reg.get("apis") or []:
        cons = api.get("consumers") or []
        if len(cons) > 1:
            blind_spots.append(
                {
                    "type": "shared_api_key",
                    "id": api["id"],
                    "detail": f"API `{api['id']}` is shared by {len(cons)} consumers ({', '.join(cons)}). Split into dedicated sub-keys.",
                }
            )

    rows = []
    for rec in by_consumer.values():
        rows.append(
            {
                "consumer_id": rec["consumer_id"],
                "name": rec["name"],
                "kind": rec["kind"],
                "venture": rec["venture"],
                "attribution_method": rec["attribution_method"],
                "spend_window": rec["spend_window"],
                "events": rec["events"],
                "apis": sorted(rec["apis"]),
            }
        )
    rows.sort(key=lambda r: -r["spend_window"])

    return {
        "window_days": days,
        "by_consumer": rows,
        "by_venture": dict(sorted(by_venture.items(), key=lambda kv: -kv[1])),
        "by_provider": dict(sorted(by_provider.items(), key=lambda kv: -kv[1])),
        "blind_spots": blind_spots,
    }


def render_dashboard_md(
    reg: dict[str, Any],
    snapshots: list[dict[str, Any]],
    alerts: list[dict[str, Any]],
) -> str:
    """Render DASHBOARD.md overview."""
    snaps_by_wallet: dict[str, list[dict[str, Any]]] = {}
    for s in snapshots:
        if s.get("wallet_id"):
            snaps_by_wallet.setdefault(s["wallet_id"], []).append(s)

    lines = [
        "# External Tools Manager Dashboard",
        "",
        f"Updated: `{now_iso()}` | Wallets: **{len(reg.get('wallets') or [])}** | "
        f"APIs: **{len(reg.get('apis') or [])}** | Consumers/MCPs: **{len(reg.get('consumers') or [])}** | "
        f"Local Tools: **{len(reg.get('local_tools') or [])}** | "
        f"Directories: **{len(reg.get('directories') or [])}** | "
        f"Accounts: **{len(reg.get('accounts') or [])}**",
        "",
    ]

    recent_alerts = [a for a in alerts[-20:] if not a.get("resolved")]
    lines.append("## Active Alerts")
    if recent_alerts:
        for a in recent_alerts:
            lines.append(f"- **[{a.get('severity', 'info').upper()}]** `{a.get('wallet_id')}` ({a.get('kind')}): {a.get('message')}")
    else:
        lines.append("_No active alerts._")
    lines.append("")

    lines.append("## Wallets & Runway")
    wallets = reg.get("wallets") or []
    if wallets:
        lines.append("| Wallet | Provider | Balance | Burn/day | Runway | Adapter | Good For |")
        lines.append("|---|---|---|---|---|---|---|")
        for w in wallets:
            wsnaps = snaps_by_wallet.get(w["id"], [])
            latest = wsnaps[-1] if wsnaps else None
            m = compute_wallet_metrics(w, wsnaps, latest)
            bal = f"{m['balance']} {m['currency'] or ''}" if m["balance"] is not None else "-"
            burn = f"{m['avg_daily_burn']:.2f}/d" if m["avg_daily_burn"] is not None else "-"
            runway = f"{m['runway_days']:.1f}d" if m["runway_days"] is not None else "-"
            lines.append(
                f"| `{w['id']}` ({w.get('name')}) | {w.get('provider')} | {bal} | {burn} | {runway} | {w.get('adapter', 'manual')} | {w.get('good_for') or '-'} |"
            )
    else:
        lines.append("_No wallets registered._")
    lines.append("")

    lines.append("## Retrieval Indexes")
    lines.append("- [CAPABILITIES.md](CAPABILITIES.md) — Human/agent scannable tool cheat sheet (free local vs paid, MCP vs API)")
    lines.append("- `TOOL_INDEX.json` — Machine-readable capability index with cost/MCP/API/local facets")
    lines.append("- `RAG_CHUNKS.jsonl` — Self-contained RAG chunks per tool and aggregator sub-capability")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Discovery (read-only env var NAMES & mcp_config.json server NAMES only)
# ---------------------------------------------------------------------------

def discover_unregistered(
    reg: dict[str, Any],
    *,
    mcp_config_path: Path | None = None,
    env_file: Path | None = None,
    skip_env: bool = False,
    env_names_override: list[str] | None = None,
) -> dict[str, Any]:
    """Discover unregistered MCP servers and API-key env var NAMES without reading secret values."""
    registered_consumer_ids = {c["id"] for c in reg.get("consumers") or []}
    registered_env_refs: set[str] = set()
    for coll in (reg.get("wallets") or [], reg.get("apis") or [], reg.get("accounts") or []):
        for item in coll:
            ref = str(item.get("secret_ref") or "")
            if ref.startswith("env:"):
                registered_env_refs.add(ref[4:].strip())
            elif ref.startswith("vault:"):
                registered_env_refs.add(ref[6:].strip())
            elif ref.startswith("file:") and "#" in ref:
                registered_env_refs.add(ref.rsplit("#", 1)[1].strip())

    mcps = scan_mcp_servers(mcp_config_path)
    unregistered_mcps = []
    for m in mcps:
        if m["id"] not in registered_consumer_ids:
            unregistered_mcps.append(m)
        for evar in m.get("env_var_names") or []:
            if ENV_KEY_NAME_HINT_RE.search(evar) and evar not in registered_env_refs:
                pass  # captured below if in env list or mcp env list

    discovered_key_vars: dict[str, str] = {}
    for m in mcps:
        for evar in m.get("env_var_names") or []:
            if ENV_KEY_NAME_HINT_RE.search(evar) and evar not in registered_env_refs:
                discovered_key_vars[evar] = f"mcp:{m['id']}"

    if not skip_env:
        names = env_names_override if env_names_override is not None else list(os.environ.keys())
        for name in names:
            if ENV_KEY_NAME_HINT_RE.search(name) and name not in registered_env_refs:
                discovered_key_vars.setdefault(name, "process_env")

    if env_file and env_file.exists() and env_file.is_file():
        # Read ONLY the variable name before '='; never retain or print the value!
        for raw_line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            var_name = line.split("=", 1)[0].strip()
            if ENV_KEY_NAME_HINT_RE.search(var_name) and var_name not in registered_env_refs:
                discovered_key_vars.setdefault(var_name, f"env_file:{env_file.name}")

    unregistered_env_vars = [
        {"var_name": k, "source": v, "suggested_secret_ref": f"env:{k}"}
        for k, v in sorted(discovered_key_vars.items())
    ]

    return {
        "discovered_at": now_iso(),
        "unregistered_mcps": unregistered_mcps,
        "unregistered_env_vars": unregistered_env_vars,
        "registered_mcp_count": len([c for c in reg.get("consumers") or [] if c.get("kind") == "mcp_server"]),
        "registered_env_ref_count": len(registered_env_refs),
    }


# ---------------------------------------------------------------------------
# Command Handlers
# ---------------------------------------------------------------------------

def cmd_init(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    assert_outside_git_repo(home)
    home.mkdir(parents=True, exist_ok=True)
    ensure_gitignore_shield(home)
    reg_path = home / "registry.json"
    if reg_path.exists() and not args.force:
        reg = load_registry(home)
    else:
        reg = empty_registry()
        save_registry(home, reg)
    for fname in ("snapshots.jsonl", "spend_events.jsonl", "alerts.jsonl"):
        fpath = home / fname
        if not fpath.exists() or args.force:
            _atomic_write_text(fpath, "")
    _refresh_derived_files(home, reg)
    print(
        json.dumps(
            {
                "ok": True,
                "home": str(home),
                "registry": str(reg_path),
                "vault_file": str(vault_file(home)),
            }
        )
    )
    return 0


def cmd_add_wallet(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    reg = load_registry(home)
    secret_ref = validate_secret_ref(args.secret_ref) or "manual:dashboard"
    check_config = _parse_json_arg(args.check_config_json, {})
    sub_catalog = _parse_json_arg(args.sub_catalog_json, [])
    wallet = {
        "id": args.id,
        "name": args.name,
        "provider": args.provider,
        "kind": args.kind,
        "currency": args.currency,
        "adapter": args.adapter,
        "secret_ref": secret_ref,
        "billing_url": args.billing_url,
        "low_balance_warn": args.low_warn,
        "low_balance_crit": args.low_crit,
        "daily_spend_warn": args.daily_warn,
        "daily_spend_crit": args.daily_crit,
        "monthly_budget": args.monthly_budget,
        "stale_days": args.stale_days,
        "auto_reload_trigger": args.auto_reload_trigger,
        "auto_reload_amount": args.auto_reload_amount,
        "venture": args.venture,
        "check_config": check_config,
        "good_for": args.good_for or "",
        "not_for": args.not_for or "",
        "best_for_tags": _parse_csv(args.tags),
        "cost_tier": args.cost_tier,
        "access_interfaces": _parse_csv(args.interfaces) or ["billing_account"],
        "sub_catalog": sub_catalog,
        "notes": args.notes or "",
        "status": "active",
    }
    assert_no_secrets(wallet, f"wallet:{args.id}")
    _upsert_by_id(reg["wallets"], wallet)
    save_registry(home, reg)
    _refresh_derived_files(home, reg)
    print(json.dumps({"ok": True, "wallet_id": args.id}))
    return 0


def cmd_add_api(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    reg = load_registry(home)
    wallet_ids = {w["id"] for w in reg["wallets"]}
    if args.wallet_id and args.wallet_id not in wallet_ids and not args.allow_orphan:
        raise ValueError(
            f"wallet_id '{args.wallet_id}' does not exist. Create it with add-wallet first or pass --allow-orphan."
        )
    secret_ref = validate_secret_ref(args.secret_ref) or "manual:unset"
    consumers = _parse_csv(args.consumers)
    sub_catalog = _parse_json_arg(args.sub_catalog_json, [])
    check_config = _parse_json_arg(args.check_config_json, {})
    api_obj = {
        "id": args.id,
        "name": args.name,
        "provider": args.provider,
        "wallet_id": args.wallet_id,
        "category": args.category,
        "secret_ref": secret_ref,
        "key_last4": args.key_last4,
        "base_url": args.base_url,
        "adapter": args.adapter,
        "check_config": check_config,
        "key_limit": args.key_limit,
        "billing_model": args.billing_model,
        "consumers": consumers,
        "rotation_due": args.rotation_due,
        "good_for": args.good_for or "",
        "not_for": args.not_for or "",
        "best_for_tags": _parse_csv(args.tags),
        "cost_tier": args.cost_tier,
        "access_interfaces": _parse_csv(args.interfaces) or ["rest_api"],
        "sub_catalog": sub_catalog,
        "linked_skill": args.linked_skill,
        "notes": args.notes or "",
        "status": "active",
    }
    assert_no_secrets(api_obj, f"api:{args.id}")
    _upsert_by_id(reg["apis"], api_obj)
    for c in reg["consumers"]:
        if c["id"] in consumers:
            c.setdefault("api_ids", [])
            if args.id not in c["api_ids"]:
                c["api_ids"].append(args.id)
    save_registry(home, reg)
    _refresh_derived_files(home, reg)
    print(json.dumps({"ok": True, "api_id": args.id}))
    return 0


def cmd_add_consumer(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    reg = load_registry(home)
    api_ids = _parse_csv(args.apis)
    sub_catalog = _parse_json_arg(args.sub_catalog_json, [])
    consumer = {
        "id": args.id,
        "name": args.name,
        "kind": args.kind,
        "venture": args.venture,
        "location": args.location or "",
        "api_ids": api_ids,
        "attribution_method": args.attribution_method,
        "good_for": args.good_for or "",
        "not_for": args.not_for or "",
        "best_for_tags": _parse_csv(args.tags),
        "cost_tier": args.cost_tier,
        "access_interfaces": _parse_csv(args.interfaces) or (["mcp"] if args.kind == "mcp_server" else [args.kind]),
        "sub_catalog": sub_catalog,
        "linked_skill": args.linked_skill,
        "notes": args.notes or "",
        "status": "active",
    }
    assert_no_secrets(consumer, f"consumer:{args.id}")
    _upsert_by_id(reg["consumers"], consumer)
    for a in reg["apis"]:
        if a["id"] in api_ids:
            a.setdefault("consumers", [])
            if args.id not in a["consumers"]:
                a["consumers"].append(args.id)
    save_registry(home, reg)
    _refresh_derived_files(home, reg)
    print(json.dumps({"ok": True, "consumer_id": args.id}))
    return 0


def cmd_add_local_tool(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    reg = load_registry(home)
    sub_catalog = _parse_json_arg(args.sub_catalog_json, [])
    tool = {
        "id": args.id,
        "name": args.name,
        "category": args.category,
        "executable_path": args.executable_path,
        "version": args.version,
        "cost_tier": args.cost_tier,
        "access_interfaces": _parse_csv(args.interfaces) or ["cli"],
        "local_api_url": args.local_api_url,
        "mcp_server_id": args.mcp_server_id,
        "linked_skill": args.linked_skill,
        "good_for": args.good_for or "",
        "not_for": args.not_for or "",
        "best_for_tags": _parse_csv(args.tags),
        "sub_catalog": sub_catalog,
        "notes": args.notes or "",
        "status": "installed",
    }
    assert_no_secrets(tool, f"local_tool:{args.id}")
    _upsert_by_id(reg["local_tools"], tool)
    save_registry(home, reg)
    _refresh_derived_files(home, reg)
    print(json.dumps({"ok": True, "local_tool_id": args.id}))
    return 0


def cmd_add_capability(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    reg = load_registry(home)
    coll_map = {
        "api": "apis",
        "wallet": "wallets",
        "consumer": "consumers",
        "local": "local_tools",
    }
    coll = reg[coll_map[args.target_type]]
    target = next((x for x in coll if x.get("id") == args.id), None)
    if target is None:
        raise ValueError(f"{args.target_type} '{args.id}' not found.")
    cap = {
        "name": args.name,
        "modality": args.modality,
        "good_for": args.good_for,
        "cost_note": args.cost_note or "",
        "tags": _parse_csv(args.tags),
    }
    assert_no_secrets(cap, f"capability:{args.id}:{args.name}")
    subs = list(target.get("sub_catalog") or [])
    replaced = False
    for idx, ex in enumerate(subs):
        if ex.get("name", "").lower() == args.name.lower():
            subs[idx] = cap
            replaced = True
            break
    if not replaced:
        subs.append(cap)
    target["sub_catalog"] = subs
    target["updated_at"] = now_iso()
    save_registry(home, reg)
    _refresh_derived_files(home, reg)
    print(json.dumps({"ok": True, "target_type": args.target_type, "id": args.id, "capability": args.name}))
    return 0


def cmd_add_directory(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    reg = load_registry(home)
    entry = {
        "id": args.id,
        "name": args.name,
        "path": str(Path(os.path.expanduser(args.path))),
        "purpose": args.purpose,
        "access_mode": args.access_mode,
        "linked_tools": _parse_csv(args.linked_tools),
        "good_for": args.good_for or args.purpose,
        "not_for": args.not_for or "",
        "best_for_tags": _parse_csv(args.tags),
        "notes": args.notes or "",
        "status": "active",
    }
    assert_no_secrets(entry, f"directory:{args.id}")
    _upsert_by_id(reg["directories"], entry)
    save_registry(home, reg)
    _refresh_derived_files(home, reg)
    print(json.dumps({"ok": True, "directory_id": args.id}))
    return 0


def cmd_add_account(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    reg = load_registry(home)
    secret_ref = validate_secret_ref(args.secret_ref)
    entry = {
        "id": args.id,
        "name": args.name,
        "service": args.service,
        "login_url": args.login_url or "",
        "auth_method": args.auth_method,
        "account_identifier": args.account_identifier or "",
        "browser_profile": args.browser_profile or "",
        "cli_check_cmd": args.cli_check_cmd or "",
        "secret_ref": secret_ref,
        "wallet_id": args.wallet_id,
        "api_ids": _parse_csv(args.apis),
        "cost_tier": args.cost_tier,
        "access_interfaces": _parse_csv(args.interfaces) or [args.auth_method],
        "good_for": args.good_for or "",
        "not_for": args.not_for or "",
        "best_for_tags": _parse_csv(args.tags),
        "notes": args.notes or "",
        "status": "active",
    }
    assert_no_secrets(entry, f"account:{args.id}")
    _upsert_by_id(reg["accounts"], entry)
    save_registry(home, reg)
    _refresh_derived_files(home, reg)
    print(json.dumps({"ok": True, "account_id": args.id}))
    return 0


def cmd_vault_set(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    assert_outside_git_repo(home)
    if args.from_stdin:
        raw_val = sys.stdin.read().rstrip("\r\n")
    elif args.from_env:
        raw_val = os.environ.get(args.from_env, "")
        if not raw_val:
            raise ValueError(f"Environment variable '{args.from_env}' is unset or empty.")
    elif args.value_file:
        vpath = Path(args.value_file).expanduser()
        raw_val = vpath.read_text(encoding="utf-8").strip()
    else:
        raise ValueError("Provide one of --from-stdin, --from-env <VAR>, or --value-file <PATH>.")
    res = vault_set(home, args.name, raw_val)
    print(json.dumps(res, indent=2))
    return 0


def cmd_vault_list(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    entries = vault_list(home)
    used_by: dict[str, list[str]] = {}
    if (home / "registry.json").exists():
        reg = load_registry(home)
        for prefix, coll in (("wallet", reg["wallets"]), ("api", reg["apis"]), ("account", reg["accounts"])):
            for item in coll:
                ref = str(item.get("secret_ref") or "")
                if ref.startswith("vault:"):
                    used_by.setdefault(ref[6:].strip(), []).append(f"{prefix}:{item['id']}")
    enriched = [
        {**e, "referenced_by": used_by.get(e["name"], [])}
        for e in entries
    ]
    if args.format == "json":
        print(json.dumps({"vault_file": str(vault_file(home)), "keys": enriched}, indent=2))
        return 0
    if not enriched:
        print("Vault is empty.")
        return 0
    for e in enriched:
        refs = ", ".join(e["referenced_by"]) or "unreferenced"
        print(f"{e['name']:28s} last4={e['key_last4']:6s} ref={e['secret_ref']:32s} used_by={refs}")
    return 0


def cmd_vault_delete(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    deleted = vault_delete(home, args.name)
    print(json.dumps({"ok": True, "name": args.name, "deleted": deleted}))
    return 0


def cmd_vault_exec(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    assert_outside_git_repo(home)
    cmd = list(args.cmd or [])
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        raise ValueError("No command supplied after `--`.")
    key_names = _parse_csv(args.keys)
    all_secrets = vault_read_all(home)
    if not key_names:
        raise ValueError("--keys is required (comma-separated vault key names).")
    child_env = os.environ.copy()
    for k in key_names:
        if k not in all_secrets:
            raise ValueError(f"Vault key '{k}' not found in {vault_file(home)}.")
        child_env[k] = all_secrets[k]
    proc = subprocess.run(cmd, env=child_env, check=False)
    return int(proc.returncode)


def cmd_vault_path(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    repo = find_enclosing_git_repo(home)
    out = {
        "home": str(home),
        "vault_file": str(vault_file(home)),
        "outside_git_repo": repo is None,
        "enclosing_git_repo": str(repo) if repo else None,
        "gitignore_shield_present": (home / ".gitignore").exists() and (home / "vault" / ".gitignore").exists(),
    }
    print(json.dumps(out, indent=2))
    return 0


def cmd_link(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    reg = load_registry(home)
    consumer = next((c for c in reg["consumers"] if c.get("id") == args.consumer), None)
    api = next((a for a in reg["apis"] if a.get("id") == args.api), None)
    if not consumer:
        raise ValueError(f"Consumer '{args.consumer}' not found.")
    if not api:
        raise ValueError(f"API '{args.api}' not found.")
    consumer.setdefault("api_ids", [])
    if args.api not in consumer["api_ids"]:
        consumer["api_ids"].append(args.api)
    api.setdefault("consumers", [])
    if args.consumer not in api["consumers"]:
        api["consumers"].append(args.consumer)
    save_registry(home, reg)
    _refresh_derived_files(home, reg)
    print(json.dumps({"ok": True, "consumer": args.consumer, "api": args.api}))
    return 0


def cmd_record(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    reg = load_registry(home)
    wallet = next((w for w in reg["wallets"] if w.get("id") == args.wallet), None)
    if not wallet:
        raise ValueError(f"Wallet '{args.wallet}' not found.")
    ts = now_iso()
    snap = {
        "ts": ts,
        "wallet_id": args.wallet,
        "api_id": args.api,
        "balance": args.balance,
        "currency": args.currency or wallet.get("currency"),
        "spend_24h": args.spend_24h,
        "spend_7d": args.spend_7d,
        "spend_mtd": args.spend_mtd,
        "source": "manual",
        "note": args.note or "",
    }
    assert_no_secrets(snap, "record.snapshot")
    append_jsonl(home / "snapshots.jsonl", snap)
    if args.consumer and (args.spend_24h is not None or args.cost is not None):
        ev = {
            "ts": ts,
            "consumer_id": args.consumer,
            "api_id": args.api,
            "wallet_id": args.wallet,
            "model": args.model,
            "cost": args.cost if args.cost is not None else args.spend_24h,
            "currency": snap["currency"],
            "source": "manual",
            "note": args.note or "",
        }
        append_jsonl(home / "spend_events.jsonl", ev)
    _refresh_derived_files(home, reg)
    print(json.dumps({"ok": True, "snapshot": snap}))
    return 0


def run_check(
    home: Path,
    *,
    wallet_id: str | None = None,
    api_id: str | None = None,
    dry_run: bool = False,
    http_opener: Callable[..., Any] | None = None,
) -> tuple[dict[str, Any], int]:
    """Execute balance/spend checks, evaluate alerts, update state & indexes."""
    reg = load_registry(home)
    snapshots = load_jsonl(home / "snapshots.jsonl")
    snaps_by_wallet: dict[str, list[dict[str, Any]]] = {}
    for s in snapshots:
        if s.get("wallet_id"):
            snaps_by_wallet.setdefault(s["wallet_id"], []).append(s)

    target_wallets = reg["wallets"]
    if wallet_id:
        target_wallets = [w for w in reg["wallets"] if w["id"] == wallet_id]
        if not target_wallets:
            raise ValueError(f"Wallet '{wallet_id}' not found.")
    elif api_id:
        target_wallets = []

    target_apis = [a for a in reg["apis"] if a.get("adapter")]
    if api_id:
        target_apis = [a for a in reg["apis"] if a["id"] == api_id]
        if not target_apis:
            raise ValueError(f"API '{api_id}' not found.")

    results: list[dict[str, Any]] = []
    new_alerts: list[dict[str, Any]] = []
    ts = now_iso()

    for w in target_wallets:
        wid = w["id"]
        adapter_name = w.get("adapter") or "manual"
        res = run_adapter(adapter_name, w, w.get("check_config") or {}, http_opener=http_opener, home_dir=home)

        wsnaps = list(snaps_by_wallet.get(wid, []))
        latest_existing = wsnaps[-1] if wsnaps else None

        if adapter_name == "manual":
            latest_for_metrics = latest_existing
        elif res.get("ok"):
            snap = {
                "ts": ts,
                "wallet_id": wid,
                "api_id": None,
                "balance": res.get("balance"),
                "currency": res.get("currency") or w.get("currency"),
                "spend_total": res.get("spend_total"),
                "spend_24h": res.get("spend_24h"),
                "spend_7d": res.get("spend_7d"),
                "spend_mtd": res.get("spend_mtd"),
                "limit": res.get("limit"),
                "source": f"adapter:{adapter_name}",
                "raw_meta": res.get("raw_meta") or {},
            }
            wsnaps.append(snap)
            latest_for_metrics = snap
            if not dry_run:
                append_jsonl(home / "snapshots.jsonl", snap)
                snapshots.append(snap)
        else:
            latest_for_metrics = latest_existing

        metrics = compute_wallet_metrics(w, wsnaps, latest_for_metrics)
        walerts = evaluate_wallet_alerts(w, metrics, adapter_result=res)
        new_alerts.extend(walerts)
        if not dry_run:
            for al in walerts:
                append_jsonl(home / "alerts.jsonl", al)

        results.append(
            {
                "entity_type": "wallet",
                "id": wid,
                "name": w.get("name"),
                "provider": w.get("provider"),
                "adapter": adapter_name,
                "ok": res.get("ok"),
                "error": res.get("error"),
                "metrics": metrics,
                "alerts": walerts,
            }
        )

    for a in target_apis:
        aid = a["id"]
        adapter_name = a.get("adapter") or "manual"
        res = run_adapter(adapter_name, a, a.get("check_config") or {}, http_opener=http_opener, home_dir=home)
        if res.get("ok") and adapter_name != "manual":
            snap = {
                "ts": ts,
                "wallet_id": a.get("wallet_id"),
                "api_id": aid,
                "balance": res.get("balance"),
                "currency": res.get("currency"),
                "spend_total": res.get("spend_total"),
                "spend_24h": res.get("spend_24h"),
                "spend_7d": res.get("spend_7d"),
                "spend_mtd": res.get("spend_mtd"),
                "limit": res.get("limit"),
                "source": f"adapter:{adapter_name}",
                "raw_meta": res.get("raw_meta") or {},
            }
            if not dry_run:
                append_jsonl(home / "snapshots.jsonl", snap)
                snapshots.append(snap)
        results.append(
            {
                "entity_type": "api",
                "id": aid,
                "name": a.get("name"),
                "adapter": adapter_name,
                "ok": res.get("ok"),
                "error": res.get("error"),
                "balance": res.get("balance"),
                "spend_24h": res.get("spend_24h"),
                "spend_7d": res.get("spend_7d"),
                "spend_mtd": res.get("spend_mtd"),
            }
        )

    if not dry_run:
        _refresh_derived_files(home, reg)

    has_crit = any(a.get("severity") == "crit" for a in new_alerts)
    has_warn = any(a.get("severity") == "warn" for a in new_alerts)
    exit_code = 2 if has_crit else (1 if has_warn else 0)
    payload = {
        "checked_at": ts,
        "dry_run": dry_run,
        "exit_code": exit_code,
        "results": results,
        "alerts": new_alerts,
    }
    return payload, exit_code


def cmd_check(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    payload, exit_code = run_check(
        home,
        wallet_id=args.wallet,
        api_id=args.api,
        dry_run=args.dry_run,
    )
    if args.quiet and exit_code == 0:
        return 0
    if args.format == "json":
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        for r in payload["results"]:
            if r["entity_type"] == "wallet":
                m = r["metrics"]
                bal = f"{m['balance']} {m['currency'] or ''}" if m["balance"] is not None else "-"
                rw = f"{m['runway_days']}d" if m["runway_days"] is not None else "-"
                print(f"[wallet] {r['id']:22s} bal={bal:14s} runway={rw:8s} ok={r['ok']}")
            else:
                print(f"[api]    {r['id']:22s} bal={r.get('balance')} spend_7d={r.get('spend_7d')} ok={r['ok']}")
        for a in payload["alerts"]:
            print(f"  ALERT [{a['severity'].upper()}] {a['wallet_id']} ({a['kind']}): {a['message']}")
    return exit_code


def cmd_attribution(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    reg = load_registry(home)
    snapshots = load_jsonl(home / "snapshots.jsonl")
    events = load_jsonl(home / "spend_events.jsonl")
    attr = compute_attribution(reg, snapshots, events, days=args.days)
    if args.format == "json":
        print(json.dumps(attr, indent=2, ensure_ascii=False))
        return 0
    lines = [f"# Spend Attribution (Last {args.days} Days)", ""]
    lines.append("## By Consumer / Agent / MCP")
    if attr["by_consumer"]:
        lines.append("| Consumer | Kind | Venture | Method | Spend | APIs |")
        lines.append("|---|---|---|---|---:|---|")
        for r in attr["by_consumer"]:
            lines.append(
                f"| `{r['consumer_id']}` ({r['name']}) | {r['kind']} | {r['venture']} | {r['attribution_method']} | {r['spend_window']:.4f} | {', '.join(r['apis']) or '-'} |"
            )
    else:
        lines.append("_No attributed spend recorded in this window._")
    lines.append("")
    lines.append("## Attribution Blind Spots")
    if attr["blind_spots"]:
        for b in attr["blind_spots"]:
            lines.append(f"- **{b['type']}** (`{b['id']}`): {b['detail']}")
    else:
        lines.append("_No attribution blind spots detected._")
    print("\n".join(lines))
    return 0


def cmd_discover(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    reg = load_registry(home)
    mcp_path = Path(args.mcp_config).expanduser() if args.mcp_config else None
    env_path = Path(args.env_file).expanduser() if args.env_file else None
    res = discover_unregistered(reg, mcp_config_path=mcp_path, env_file=env_path, skip_env=args.skip_env)
    if args.format == "json":
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0
    lines = ["# Unregistered Discovery Sweep", ""]
    lines.append(f"## Unregistered MCP Servers ({len(res['unregistered_mcps'])})")
    for m in res["unregistered_mcps"]:
        lines.append(f"- `{m['id']}` ({m['transport']}, env_vars={', '.join(m['env_var_names']) or 'none'})")
    if not res["unregistered_mcps"]:
        lines.append("_All discovered MCP servers are registered._")
    lines.append("")
    lines.append(f"## Unregistered API Key Env Var Names ({len(res['unregistered_env_vars'])})")
    for e in res["unregistered_env_vars"]:
        lines.append(f"- `{e['var_name']}` (source: `{e['source']}` -> `{e['suggested_secret_ref']}`)")
    if not res["unregistered_env_vars"]:
        lines.append("_No unregistered key-like env vars found._")
    print("\n".join(lines))
    return 0


def cmd_scan_local(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    mcp_path = Path(args.mcp_config).expanduser() if args.mcp_config else None
    scan_res = scan_local_machine(
        probe_services=args.probe_local_services,
        mcp_config_path=mcp_path,
        version_check=args.version_check,
    )
    diff_info: dict[str, Any] = {}
    if args.save or args.diff:
        reg = load_registry(home)
        existing_map = {t["id"]: t for t in reg.get("local_tools") or []}
        scanned_ids = {t["id"] for t in scan_res["tools"]}
        existing_ids = set(existing_map.keys())
        diff_info = {
            "newly_found": sorted(scanned_ids - existing_ids),
            "missing_since_last_scan": sorted(existing_ids - scanned_ids),
        }
        if args.save:
            reg["host_profile"] = scan_res["host"]
            for tool in scan_res["tools"]:
                prev = existing_map.get(tool["id"])
                if prev:
                    # Preserve user-written good_for / not_for / notes
                    if prev.get("good_for"):
                        tool["good_for"] = prev["good_for"]
                    if prev.get("not_for"):
                        tool["not_for"] = prev["not_for"]
                    if prev.get("notes"):
                        tool["notes"] = prev["notes"]
                    merged_tags = sorted(set(prev.get("best_for_tags") or []) | set(tool.get("best_for_tags") or []))
                    tool["best_for_tags"] = merged_tags
                _upsert_by_id(reg["local_tools"], tool)
            save_registry(home, reg)
            _refresh_derived_files(home, reg)

    out = dict(scan_res)
    if diff_info:
        out["diff"] = diff_info
    if args.format == "json":
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0
    lines = [
        f"# Local Machine Scan ({scan_res['host'].get('os')} / {scan_res['host'].get('arch')})",
        f"GPU: `{scan_res['host'].get('gpu') or 'none detected'}` | "
        f"Tools found: **{len(scan_res['tools'])}** | Skills: **{len(scan_res['installed_skills'])}** | "
        f"MCPs: **{len(scan_res['mcp_servers'])}**",
        "",
    ]
    for t in scan_res["tools"]:
        subs = [s["name"] for s in t.get("sub_catalog") or []]
        sub_txt = f" | models={','.join(subs)}" if subs else ""
        lines.append(
            f"- `{t['id']}` ({t['cost_tier']}, {','.join(t['access_interfaces'])}) -> {t['executable_path']}{sub_txt}"
        )
    if diff_info:
        lines.append("")
        lines.append(f"Newly found: {diff_info['newly_found']} | Missing: {diff_info['missing_since_last_scan']}")
    print("\n".join(lines))
    return 0


def cmd_scan_skills(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    reg: dict[str, Any] | None = None
    if (home / "registry.json").exists():
        reg = load_registry(home)
    local_tools = (reg.get("local_tools") or []) if reg else []
    ignored = set(((reg or {}).get("routing_rules") or {}).get("ignored_skills") or [])
    skills = scan_skills(
        workspace_paths=args.workspace or None,
        include_plugins=not args.no_plugins,
        local_tools=local_tools,
        ignored_skills=ignored,
    )
    overlaps = detect_skill_overlaps(skills) if args.audit_overlaps else []
    if args.save:
        if reg is None:
            raise FileNotFoundError(f"Registry not found at {home / 'registry.json'}. Run `tools_ctl.py init` first.")
        reg["skills"] = skills
        save_registry(home, reg)
        _refresh_derived_files(home, reg)

    out: dict[str, Any] = {"ok": True, "count": len(skills), "skills": skills}
    if args.audit_overlaps:
        out["overlaps"] = overlaps
        if overlaps:
            out["recommended_handoff"] = {
                "skill": "consolidate-skillz",
                "repo": "https://github.com/edsmashd/consolidate-skillz",
                "reason": (
                    f"Detected {len(overlaps)} overlapping skill pair(s). Use consolidate-skillz to decompile, "
                    "prune, and clean up superseded skills; SESSION_MAP.md will auto-refresh on the next SessionStart."
                ),
            }
    if args.format == "json":
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    by_dom: dict[str, list[dict[str, Any]]] = {}
    for sk in skills:
        by_dom.setdefault(sk.get("domain") or "other", []).append(sk)
    lines = [f"# Installed Skills Scan ({len(skills)} skills)", ""]
    for dom in sorted(by_dom):
        lines.append(f"## {DOMAIN_LABELS.get(dom, dom)} ({len(by_dom[dom])})")
        for sk in by_dom[dom]:
            lt = f" [tools: {', '.join(sk['linked_tools'])}]" if sk.get("linked_tools") else ""
            src = sk.get("plugin_name") or sk.get("source_kind")
            lines.append(f"- `{sk['id']}` ({src}){lt}: {sk.get('description') or '-'}")
        lines.append("")
    if overlaps:
        lines.append(f"## Potential Trigger Overlaps ({len(overlaps)})")
        for ov in overlaps:
            lines.append(
                f"- `{ov['skill_a']}` <-> `{ov['skill_b']}` (sim={ov['similarity']}, shared={', '.join(ov['shared_terms'])})"
            )
        lines.append("")
        lines.append(
            "> Tip: To merge or prune overlapping skills with blinded ablation and folder cleanup, invoke companion "
            "skill `consolidate-skillz` (https://github.com/edsmashd/consolidate-skillz). Your `SessionStart` hook "
            "will auto-refresh `SESSION_MAP.md` afterward."
        )
    print("\n".join(lines))
    return 0


def cmd_add_routing_rule(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    reg = load_registry(home)
    rr = reg.setdefault("routing_rules", default_routing_rules())
    if args.kind == "principle":
        text = (args.text or args.note or "").strip()
        if not text:
            raise ValueError("--text is required for kind=principle")
        assert_no_secrets(text, "routing_rules.principle")
        if text not in rr["pinned_principles"]:
            rr["pinned_principles"].append(text)
    elif args.kind == "ignore":
        names = _parse_csv(args.text or args.id)
        if not names:
            raise ValueError("--text or --id is required for kind=ignore")
        for n in names:
            if n not in rr["ignored_skills"]:
                rr["ignored_skills"].append(n)
    elif args.kind == "disambiguation":
        if not args.id or not args.when:
            raise ValueError("--id and --when are required for kind=disambiguation")
        entry = {
            "id": args.id,
            "when": args.when,
            "prefer": _parse_csv(args.prefer),
            "avoid": _parse_csv(args.avoid),
            "note": args.note or "",
        }
        assert_no_secrets(entry, f"routing_rules.disambiguation:{args.id}")
        _upsert_by_id(rr["disambiguations"], entry)
    elif args.kind == "combo":
        if not args.id or not args.when:
            raise ValueError("--id and --when are required for kind=combo")
        entry = {
            "id": args.id,
            "when": args.when,
            "sequence": _parse_csv(args.sequence),
            "note": args.note or "",
        }
        assert_no_secrets(entry, f"routing_rules.combo:{args.id}")
        _upsert_by_id(rr["combos"], entry)

    save_registry(home, reg)
    _refresh_derived_files(home, reg)
    print(json.dumps({"ok": True, "kind": args.kind, "routing_rules": rr}, indent=2, ensure_ascii=False))
    return 0


def cmd_install_hook(args: argparse.Namespace) -> int:
    hook_script = SCRIPT_DIR / "session_start_hook.py"
    plugin_dir = Path(args.plugin_dir).expanduser() if args.plugin_dir else None
    settings_path = Path(args.claude_settings).expanduser() if args.claude_settings else None
    if args.uninstall:
        res = uninstall_hook(target=args.target, plugin_dir=plugin_dir, settings_path=settings_path)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    results: list[dict[str, Any]] = []
    if args.target in ("antigravity", "both"):
        results.append(
            install_antigravity_hook(
                hook_script,
                plugin_dir=plugin_dir,
                dry_run=args.dry_run,
            )
        )
    if args.target in ("claude", "both"):
        results.append(
            install_claude_hook(
                hook_script,
                settings_path=settings_path,
                dry_run=args.dry_run,
            )
        )
    print(json.dumps({"ok": True, "results": results}, indent=2, ensure_ascii=False))
    return 0


def _merge_scanned_tools(reg: dict[str, Any], tools: list[dict[str, Any]]) -> None:
    existing_map = {t["id"]: t for t in reg.get("local_tools") or []}
    for tool in tools:
        prev = existing_map.get(tool["id"])
        if prev:
            if prev.get("good_for"):
                tool["good_for"] = prev["good_for"]
            if prev.get("not_for"):
                tool["not_for"] = prev["not_for"]
            if prev.get("notes"):
                tool["notes"] = prev["notes"]
            tool["best_for_tags"] = sorted(set(prev.get("best_for_tags") or []) | set(tool.get("best_for_tags") or []))
        _upsert_by_id(reg["local_tools"], tool)


def cmd_bootstrap(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    assert_outside_git_repo(home)
    home.mkdir(parents=True, exist_ok=True)
    ensure_gitignore_shield(home)
    reg_path = home / "registry.json"
    if reg_path.exists():
        reg = load_registry(home)
    else:
        reg = empty_registry()
        save_registry(home, reg)
    for fname in ("snapshots.jsonl", "spend_events.jsonl", "alerts.jsonl"):
        fpath = home / fname
        if not fpath.exists():
            _atomic_write_text(fpath, "")

    mcp_path = Path(args.mcp_config).expanduser() if args.mcp_config else None
    scan_res = scan_local_machine(
        probe_services=args.probe_local_services,
        mcp_config_path=mcp_path,
    )
    reg["host_profile"] = scan_res["host"]
    _merge_scanned_tools(reg, scan_res["tools"])

    ignored = set((reg.get("routing_rules") or {}).get("ignored_skills") or [])
    skills = scan_skills(
        workspace_paths=args.workspace or None,
        include_plugins=True,
        local_tools=reg.get("local_tools") or [],
        ignored_skills=ignored,
    )
    reg["skills"] = skills
    save_registry(home, reg)
    tool_index = _refresh_derived_files(home, reg)

    disc = discover_unregistered(reg, mcp_config_path=mcp_path, skip_env=False)
    hook_results: list[dict[str, Any]] = []
    if args.install_hook:
        hook_script = SCRIPT_DIR / "session_start_hook.py"
        plugin_dir = Path(args.plugin_dir).expanduser() if args.plugin_dir else None
        settings_path = Path(args.claude_settings).expanduser() if args.claude_settings else None
        if args.target in ("antigravity", "both"):
            hook_results.append(install_antigravity_hook(hook_script, plugin_dir=plugin_dir))
        if args.target in ("claude", "both"):
            hook_results.append(install_claude_hook(hook_script, settings_path=settings_path))

    session_map_bytes = len((home / "SESSION_MAP.md").read_text(encoding="utf-8").encode("utf-8"))
    summary = {
        "ok": True,
        "home": str(home),
        "schema_version": reg["schema_version"],
        "counts": tool_index["summary_facets"]["counts"],
        "session_map_bytes": session_map_bytes,
        "unregistered_mcps_count": len(disc["unregistered_mcps"]),
        "unregistered_env_vars": [e["var_name"] for e in disc["unregistered_env_vars"]],
        "hooks": hook_results,
    }
    if args.format == "json":
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        c = summary["counts"]
        print(
            f"Bootstrapped {home} (schema v{summary['schema_version']}): "
            f"{c.get('skills', 0)} skills, {c.get('local_tools', 0)} local tools, "
            f"SESSION_MAP.md={session_map_bytes} bytes, hooks={len(hook_results)}"
        )
    return 0


def cmd_index(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    reg = load_registry(home)
    tool_index = _refresh_derived_files(home, reg)
    if args.format == "json":
        print(json.dumps(tool_index["summary_facets"], indent=2, ensure_ascii=False))
    else:
        counts = tool_index["summary_facets"]["counts"]
        print(
            f"Indexed {counts['total']} items -> TOOL_INDEX.json, RAG_CHUNKS.jsonl, CAPABILITIES.md, SESSION_MAP.md, DASHBOARD.md"
        )
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    idx_path = home / "TOOL_INDEX.json"
    if idx_path.exists():
        tool_index = json.loads(idx_path.read_text(encoding="utf-8"))
    else:
        reg = load_registry(home)
        tool_index = _refresh_derived_files(home, reg)
    matches = search_index(
        tool_index,
        query=args.query or "",
        entity_type=args.type,
        free_only=args.free_only,
        paid_only=args.paid_only,
        has_mcp=args.has_mcp,
        has_api=args.has_api,
        local_only=args.local_only,
        tag=args.tag,
        prefer_free=not args.no_prefer_free,
        top=args.top,
    )
    if args.format == "json":
        print(json.dumps({"query": args.query, "count": len(matches), "matches": matches}, indent=2, ensure_ascii=False))
        return 0
    if not matches:
        print("No matching tools/capabilities found.")
        return 0
    lines = [f"# Tool Search Results ({len(matches)})", ""]
    for m in matches:
        bal = (
            f" | bal={m['wallet_balance']} {m.get('wallet_currency') or ''}"
            if m.get("wallet_balance") is not None
            else ""
        )
        subs = f" | matched_caps={', '.join(m['matched_sub_capabilities'])}" if m.get("matched_sub_capabilities") else ""
        lines.append(
            f"- **{m['name']}** (`{m['uid']}`, score={m['score']}, {m['cost_tier']}, "
            f"interfaces={','.join(m['access_interfaces'])}{bal}{subs})\n  {m['good_for']}"
        )
    print("\n".join(lines))
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    reg = load_registry(home)
    snapshots = load_jsonl(home / "snapshots.jsonl")
    events = load_jsonl(home / "spend_events.jsonl")
    alerts = load_jsonl(home / "alerts.jsonl")
    if args.write_dashboard:
        _refresh_derived_files(home, reg)
    attr = compute_attribution(reg, snapshots, events, days=args.days)
    dash = render_dashboard_md(reg, snapshots, alerts)
    if args.format == "json":
        print(json.dumps({"registry_counts": {k: len(reg.get(k) or []) for k in ("wallets", "apis", "consumers", "local_tools")}, "attribution": attr}, indent=2, ensure_ascii=False))
        return 0
    print(dash)
    print(f"## Attribution Summary (Last {args.days} Days)")
    if attr["by_consumer"]:
        for r in attr["by_consumer"]:
            print(f"- `{r['consumer_id']}` ({r['venture']}): {r['spend_window']:.4f}")
    else:
        print("_No attributed spend recorded in this window._")
    if attr["blind_spots"]:
        print("\n## Attribution Blind Spots")
        for b in attr["blind_spots"]:
            print(f"- {b['detail']}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    if args.entity == "alerts":
        rows = load_jsonl(home / "alerts.jsonl")
    else:
        reg = load_registry(home)
        if args.entity == "mcps":
            rows = [c for c in reg["consumers"] if c.get("kind") == "mcp_server"]
        elif args.entity == "local-tools":
            rows = reg["local_tools"]
        elif args.entity in ("directories", "accounts", "skills"):
            rows = reg[args.entity]
        else:
            rows = reg[args.entity]
    if args.format == "json":
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return 0
    for r in rows:
        if args.entity == "alerts":
            print(f"[{r.get('severity', '').upper()}] {r.get('ts')} {r.get('wallet_id')}: {r.get('message')}")
        else:
            print(f"{r.get('id'):24s} | {r.get('name')} | {r.get('good_for') or '-'}")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    home = get_home(args.home)
    errors: list[str] = []
    warnings: list[str] = []

    repo = find_enclosing_git_repo(home)
    if repo is not None:
        errors.append(f"EXTERNAL_TOOLS_HOME '{home}' is inside Git repository '{repo}'!")
    if not (home / ".gitignore").exists() or not (home / "vault" / ".gitignore").exists():
        warnings.append("Missing defensive .gitignore shield in home or vault directory (run init).")

    reg = load_registry(home)
    errors.extend(scan_for_secrets(reg, "registry.json"))

    wallet_ids = {w["id"] for w in reg["wallets"] if "id" in w}
    api_ids = {a["id"] for a in reg["apis"] if "id" in a}
    consumer_ids = {c["id"] for c in reg["consumers"] if "id" in c}
    vault_keys = set(vault_read_all(home).keys())

    for w in reg["wallets"]:
        ref = w.get("secret_ref")
        if ref and not str(ref).startswith(ALLOWED_SECRET_PREFIXES):
            errors.append(f"wallet:{w.get('id')} invalid secret_ref prefix")
        elif ref and str(ref).startswith("vault:") and str(ref)[6:].strip() not in vault_keys:
            errors.append(f"wallet:{w.get('id')} references missing vault key '{str(ref)[6:].strip()}'")
        if not w.get("good_for"):
            warnings.append(f"wallet:{w.get('id')} missing good_for summary")

    for a in reg["apis"]:
        wid = a.get("wallet_id")
        if wid and wid not in wallet_ids:
            errors.append(f"api:{a.get('id')} references missing wallet_id '{wid}'")
        ref = a.get("secret_ref")
        if ref and str(ref).startswith("vault:") and str(ref)[6:].strip() not in vault_keys:
            errors.append(f"api:{a.get('id')} references missing vault key '{str(ref)[6:].strip()}'")
        for cid in a.get("consumers") or []:
            if cid not in consumer_ids:
                errors.append(f"api:{a.get('id')} references missing consumer '{cid}'")
        if not a.get("good_for"):
            warnings.append(f"api:{a.get('id')} missing good_for summary")

    for c in reg["consumers"]:
        for aid in c.get("api_ids") or []:
            if aid not in api_ids:
                errors.append(f"consumer:{c.get('id')} references missing api_id '{aid}'")
        if not c.get("good_for"):
            warnings.append(f"consumer:{c.get('id')} missing good_for summary")

    for acc in reg.get("accounts") or []:
        wid = acc.get("wallet_id")
        if wid and wid not in wallet_ids:
            errors.append(f"account:{acc.get('id')} references missing wallet_id '{wid}'")
        for aid in acc.get("api_ids") or []:
            if aid not in api_ids:
                errors.append(f"account:{acc.get('id')} references missing api_id '{aid}'")
        ref = acc.get("secret_ref")
        if ref and str(ref).startswith("vault:") and str(ref)[6:].strip() not in vault_keys:
            errors.append(f"account:{acc.get('id')} references missing vault key '{str(ref)[6:].strip()}'")

    rr = reg.get("routing_rules") or {}
    if not isinstance(rr, dict):
        errors.append("routing_rules must be a JSON object")

    for fname in ("snapshots.jsonl", "spend_events.jsonl", "alerts.jsonl", "TOOL_INDEX.json", "RAG_CHUNKS.jsonl", "CAPABILITIES.md", "SESSION_MAP.md", "DASHBOARD.md"):
        fpath = home / fname
        if not fpath.exists():
            continue
        txt = fpath.read_text(encoding="utf-8", errors="replace")
        errors.extend(scan_for_secrets(txt, fname))
        if fname == "SESSION_MAP.md":
            sbytes = len(txt.encode("utf-8"))
            if sbytes > 12000:
                warnings.append(f"SESSION_MAP.md is {sbytes} bytes (recommended <= 12000 bytes for lean Turn-0 context).")

    out = {"ok": len(errors) == 0, "errors": errors, "warnings": warnings}
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0 if not errors else 2


# ---------------------------------------------------------------------------
# Argument Parser
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tools_ctl", description="External Tools Manager: secure vault, directories, accounts, APIs, wallets & capabilities")
    p.add_argument("--home", default=None, help="Override EXTERNAL_TOOLS_HOME directory")
    sub = p.add_subparsers(dest="command", required=True)

    sp_init = sub.add_parser("init", help="Initialize ~/.external-tools-manager state & vault shield")
    sp_init.add_argument("--force", action="store_true")
    sp_init.set_defaults(func=cmd_init)

    sp_aw = sub.add_parser("add-wallet", help="Add or update a billing wallet / credit pool")
    sp_aw.add_argument("--id", required=True)
    sp_aw.add_argument("--name", required=True)
    sp_aw.add_argument("--provider", required=True)
    sp_aw.add_argument("--kind", required=True, choices=["prepaid_credits", "postpaid_card", "free_tier", "crypto_onchain", "subscription"])
    sp_aw.add_argument("--currency", default="USD")
    sp_aw.add_argument("--adapter", default="manual", choices=sorted(ADAPTER_REGISTRY.keys()))
    sp_aw.add_argument("--secret-ref", default="manual:dashboard")
    sp_aw.add_argument("--billing-url", default=None)
    sp_aw.add_argument("--low-warn", type=float, default=None)
    sp_aw.add_argument("--low-crit", type=float, default=None)
    sp_aw.add_argument("--daily-warn", type=float, default=None)
    sp_aw.add_argument("--daily-crit", type=float, default=None)
    sp_aw.add_argument("--monthly-budget", type=float, default=None)
    sp_aw.add_argument("--stale-days", type=float, default=7.0)
    sp_aw.add_argument("--auto-reload-trigger", type=float, default=None)
    sp_aw.add_argument("--auto-reload-amount", type=float, default=None)
    sp_aw.add_argument("--venture", default="Personal")
    sp_aw.add_argument("--check-config-json", default="{}")
    sp_aw.add_argument("--good-for", default="")
    sp_aw.add_argument("--not-for", default="")
    sp_aw.add_argument("--tags", default="")
    sp_aw.add_argument("--cost-tier", default="paid_prepaid")
    sp_aw.add_argument("--interfaces", default="billing_account")
    sp_aw.add_argument("--sub-catalog-json", default="[]")
    sp_aw.add_argument("--notes", default="")
    sp_aw.set_defaults(func=cmd_add_wallet)

    sp_aa = sub.add_parser("add-api", help="Add or update an API key, aggregator, or gateway")
    sp_aa.add_argument("--id", required=True)
    sp_aa.add_argument("--name", required=True)
    sp_aa.add_argument("--provider", required=True)
    sp_aa.add_argument("--wallet-id", default=None)
    sp_aa.add_argument("--category", default="llm_aggregator")
    sp_aa.add_argument("--secret-ref", default="manual:unset")
    sp_aa.add_argument("--key-last4", default=None)
    sp_aa.add_argument("--base-url", default=None)
    sp_aa.add_argument("--adapter", default=None, choices=sorted(ADAPTER_REGISTRY.keys()))
    sp_aa.add_argument("--check-config-json", default="{}")
    sp_aa.add_argument("--key-limit", type=float, default=None)
    sp_aa.add_argument("--billing-model", default="prepaid")
    sp_aa.add_argument("--consumers", default="")
    sp_aa.add_argument("--rotation-due", default=None)
    sp_aa.add_argument("--good-for", default="")
    sp_aa.add_argument("--not-for", default="")
    sp_aa.add_argument("--tags", default="")
    sp_aa.add_argument("--cost-tier", default="paid_payg")
    sp_aa.add_argument("--interfaces", default="rest_api")
    sp_aa.add_argument("--sub-catalog-json", default="[]")
    sp_aa.add_argument("--linked-skill", default=None)
    sp_aa.add_argument("--notes", default="")
    sp_aa.add_argument("--allow-orphan", action="store_true")
    sp_aa.set_defaults(func=cmd_add_api)

    sp_ac = sub.add_parser("add-consumer", help="Add or update a consumer (MCP server, agent, app, workflow)")
    sp_ac.add_argument("--id", required=True)
    sp_ac.add_argument("--name", required=True)
    sp_ac.add_argument("--kind", required=True, choices=["mcp_server", "agent", "app", "workflow_n8n", "scheduled_task", "cli_tool", "human"])
    sp_ac.add_argument("--venture", default="Personal")
    sp_ac.add_argument("--location", default="")
    sp_ac.add_argument("--apis", default="")
    sp_ac.add_argument("--attribution-method", default="dedicated_key", choices=["dedicated_key", "provider_project", "header_tag", "local_ledger", "shared_unattributed"])
    sp_ac.add_argument("--good-for", default="")
    sp_ac.add_argument("--not-for", default="")
    sp_ac.add_argument("--tags", default="")
    sp_ac.add_argument("--cost-tier", default=None)
    sp_ac.add_argument("--interfaces", default="")
    sp_ac.add_argument("--sub-catalog-json", default="[]")
    sp_ac.add_argument("--linked-skill", default=None)
    sp_ac.add_argument("--notes", default="")
    sp_ac.set_defaults(func=cmd_add_consumer)

    sp_al = sub.add_parser("add-local-tool", help="Add or update a locally installed PC/Mac tool")
    sp_al.add_argument("--id", required=True)
    sp_al.add_argument("--name", required=True)
    sp_al.add_argument("--category", default="local_tool")
    sp_al.add_argument("--executable-path", required=True)
    sp_al.add_argument("--version", default=None)
    sp_al.add_argument("--cost-tier", default="free_local")
    sp_al.add_argument("--interfaces", default="cli")
    sp_al.add_argument("--local-api-url", default=None)
    sp_al.add_argument("--mcp-server-id", default=None)
    sp_al.add_argument("--linked-skill", default=None)
    sp_al.add_argument("--good-for", default="")
    sp_al.add_argument("--not-for", default="")
    sp_al.add_argument("--tags", default="")
    sp_al.add_argument("--sub-catalog-json", default="[]")
    sp_al.add_argument("--notes", default="")
    sp_al.set_defaults(func=cmd_add_local_tool)

    sp_cap = sub.add_parser("add-capability", help="Add a sub-capability/model entry to an aggregator, API, MCP, or local tool")
    sp_cap.add_argument("--target-type", required=True, choices=["api", "wallet", "consumer", "local"])
    sp_cap.add_argument("--id", required=True)
    sp_cap.add_argument("--name", required=True)
    sp_cap.add_argument("--modality", default="capability")
    sp_cap.add_argument("--good-for", required=True)
    sp_cap.add_argument("--cost-note", default="")
    sp_cap.add_argument("--tags", default="")
    sp_cap.set_defaults(func=cmd_add_capability)

    sp_ad = sub.add_parser("add-directory", help="Register an important data, project, or tool directory")
    sp_ad.add_argument("--id", required=True)
    sp_ad.add_argument("--name", required=True)
    sp_ad.add_argument("--path", required=True)
    sp_ad.add_argument("--purpose", required=True)
    sp_ad.add_argument("--access-mode", default="read_write", choices=["read_write", "read_only", "append_only", "hands_off_private"])
    sp_ad.add_argument("--linked-tools", default="")
    sp_ad.add_argument("--good-for", default="")
    sp_ad.add_argument("--not-for", default="")
    sp_ad.add_argument("--tags", default="")
    sp_ad.add_argument("--notes", default="")
    sp_ad.set_defaults(func=cmd_add_directory)

    sp_aacc = sub.add_parser("add-account", help="Register a service sign-in, account, or auth pointer")
    sp_aacc.add_argument("--id", required=True)
    sp_aacc.add_argument("--name", required=True)
    sp_aacc.add_argument("--service", required=True)
    sp_aacc.add_argument("--login-url", default="")
    sp_aacc.add_argument("--auth-method", default="api_key", choices=["api_key", "oauth", "browser_profile", "cli_login", "sso_google", "passkey", "service_account", "session_cookie"])
    sp_aacc.add_argument("--account-identifier", default="")
    sp_aacc.add_argument("--browser-profile", default="")
    sp_aacc.add_argument("--cli-check-cmd", default="")
    sp_aacc.add_argument("--secret-ref", default=None)
    sp_aacc.add_argument("--wallet-id", default=None)
    sp_aacc.add_argument("--apis", default="")
    sp_aacc.add_argument("--cost-tier", default="free_cloud")
    sp_aacc.add_argument("--interfaces", default="")
    sp_aacc.add_argument("--good-for", default="")
    sp_aacc.add_argument("--not-for", default="")
    sp_aacc.add_argument("--tags", default="")
    sp_aacc.add_argument("--notes", default="")
    sp_aacc.set_defaults(func=cmd_add_account)

    sp_vs = sub.add_parser("vault-set", help="Store a secret in owner-locked vault/secrets.env (outside Git)")
    sp_vs.add_argument("--name", required=True, help="Key name e.g. OPENROUTER_API_KEY")
    sp_vs.add_argument("--from-stdin", action="store_true")
    sp_vs.add_argument("--from-env", default=None)
    sp_vs.add_argument("--value-file", default=None)
    sp_vs.set_defaults(func=cmd_vault_set)

    sp_vl = sub.add_parser("vault-list", help="List vault key names & last4 (never values)")
    sp_vl.add_argument("--format", default="text", choices=["text", "json"])
    sp_vl.set_defaults(func=cmd_vault_list)

    sp_vd = sub.add_parser("vault-delete", help="Delete a key from vault/secrets.env")
    sp_vd.add_argument("--name", required=True)
    sp_vd.set_defaults(func=cmd_vault_delete)

    sp_vx = sub.add_parser("vault-exec", help="Run a command with selected vault secrets injected into env")
    sp_vx.add_argument("--keys", required=True, help="Comma-separated vault key names")
    sp_vx.add_argument("cmd", nargs=argparse.REMAINDER)
    sp_vx.set_defaults(func=cmd_vault_exec)

    sp_vp = sub.add_parser("vault-path", help="Print home/vault paths and git-exclusion safety status")
    sp_vp.set_defaults(func=cmd_vault_path)

    sp_lk = sub.add_parser("link", help="Link a consumer/MCP to an API")
    sp_lk.add_argument("--consumer", required=True)
    sp_lk.add_argument("--api", required=True)
    sp_lk.set_defaults(func=cmd_link)

    sp_rec = sub.add_parser("record", help="Record a manual balance/spend check-in or top-up")
    sp_rec.add_argument("--wallet", required=True)
    sp_rec.add_argument("--api", default=None)
    sp_rec.add_argument("--balance", type=float, default=None)
    sp_rec.add_argument("--spend-24h", type=float, default=None)
    sp_rec.add_argument("--spend-7d", type=float, default=None)
    sp_rec.add_argument("--spend-mtd", type=float, default=None)
    sp_rec.add_argument("--cost", type=float, default=None)
    sp_rec.add_argument("--currency", default=None)
    sp_rec.add_argument("--consumer", default=None)
    sp_rec.add_argument("--model", default=None)
    sp_rec.add_argument("--note", default="")
    sp_rec.set_defaults(func=cmd_record)

    sp_chk = sub.add_parser("check", help="Run balance/spend adapters and evaluate threshold alerts")
    sp_chk.add_argument("--all", action="store_true")
    sp_chk.add_argument("--wallet", default=None)
    sp_chk.add_argument("--api", default=None)
    sp_chk.add_argument("--dry-run", action="store_true")
    sp_chk.add_argument("--format", default="text", choices=["text", "json"])
    sp_chk.add_argument("--quiet", action="store_true")
    sp_chk.set_defaults(func=cmd_check)

    sp_attr = sub.add_parser("attribution", help="Show who is spending what across consumers, ventures, and MCPs")
    sp_attr.add_argument("--days", type=int, default=7)
    sp_attr.add_argument("--format", default="md", choices=["md", "json"])
    sp_attr.set_defaults(func=cmd_attribution)

    sp_disc = sub.add_parser("discover", help="Safely scan MCP config and env var NAMES for unregistered APIs/MCPs")
    sp_disc.add_argument("--mcp-config", default=None)
    sp_disc.add_argument("--env-file", default=None)
    sp_disc.add_argument("--skip-env", action="store_true")
    sp_disc.add_argument("--format", default="md", choices=["md", "json"])
    sp_disc.set_defaults(func=cmd_discover)

    sp_sl = sub.add_parser("scan-local", help="Scan PC/Mac for installed tools, local AI, skills, and MCPs")
    sp_sl.add_argument("--save", action="store_true")
    sp_sl.add_argument("--diff", action="store_true")
    sp_sl.add_argument("--probe-local-services", action="store_true")
    sp_sl.add_argument("--version-check", action="store_true")
    sp_sl.add_argument("--mcp-config", default=None)
    sp_sl.add_argument("--format", default="md", choices=["md", "json"])
    sp_sl.set_defaults(func=cmd_scan_local)

    sp_idx = sub.add_parser("index", help="Rebuild TOOL_INDEX.json, RAG_CHUNKS.jsonl, CAPABILITIES.md, SESSION_MAP.md, DASHBOARD.md")
    sp_idx.add_argument("--format", default="text", choices=["text", "json"])
    sp_idx.set_defaults(func=cmd_index)

    sp_ss = sub.add_parser("scan-skills", help="Scan installed Antigravity/Claude/workspace skills and update index")
    sp_ss.add_argument("--save", action="store_true")
    sp_ss.add_argument("--workspace", action="append", default=[])
    sp_ss.add_argument("--no-plugins", action="store_true")
    sp_ss.add_argument("--audit-overlaps", action="store_true")
    sp_ss.add_argument("--format", default="md", choices=["md", "json"])
    sp_ss.set_defaults(func=cmd_scan_skills)

    sp_rr = sub.add_parser("add-routing-rule", help="Add/update a routing principle, disambiguation, combo, or ignored skill")
    sp_rr.add_argument("--kind", required=True, choices=["principle", "disambiguation", "combo", "ignore"])
    sp_rr.add_argument("--id", default=None)
    sp_rr.add_argument("--when", default=None)
    sp_rr.add_argument("--prefer", default="")
    sp_rr.add_argument("--avoid", default="")
    sp_rr.add_argument("--sequence", default="")
    sp_rr.add_argument("--text", default=None)
    sp_rr.add_argument("--note", default="")
    sp_rr.set_defaults(func=cmd_add_routing_rule)

    sp_hk = sub.add_parser("install-hook", help="Install or uninstall the SessionStart hook for Antigravity and/or Claude Code")
    sp_hk.add_argument("--target", default="antigravity", choices=["antigravity", "claude", "both"])
    sp_hk.add_argument("--plugin-dir", default=None)
    sp_hk.add_argument("--claude-settings", default=None)
    sp_hk.add_argument("--dry-run", action="store_true")
    sp_hk.add_argument("--uninstall", action="store_true")
    sp_hk.set_defaults(func=cmd_install_hook)

    sp_boot = sub.add_parser("bootstrap", help="One-shot agent bootstrap: init + scan-local + scan-skills + discover + hook install")
    sp_boot.add_argument("--probe-local-services", action="store_true")
    sp_boot.add_argument("--install-hook", action="store_true")
    sp_boot.add_argument("--target", default="antigravity", choices=["antigravity", "claude", "both"])
    sp_boot.add_argument("--plugin-dir", default=None)
    sp_boot.add_argument("--claude-settings", default=None)
    sp_boot.add_argument("--mcp-config", default=None)
    sp_boot.add_argument("--workspace", action="append", default=[])
    sp_boot.add_argument("--format", default="json", choices=["json", "md"])
    sp_boot.set_defaults(func=cmd_bootstrap)

    sp_srch = sub.add_parser("search", help="Query the capability & tool index (agent/RAG retrieval)")
    sp_srch.add_argument("query", nargs="?", default="")
    sp_srch.add_argument("--type", default=None, choices=["local_tool", "mcp_server", "api", "wallet", "directory", "account", "skill"])
    sp_srch.add_argument("--free-only", action="store_true")
    sp_srch.add_argument("--paid-only", action="store_true")
    sp_srch.add_argument("--has-mcp", action="store_true")
    sp_srch.add_argument("--has-api", action="store_true")
    sp_srch.add_argument("--local-only", action="store_true")
    sp_srch.add_argument("--tag", default=None)
    sp_srch.add_argument("--no-prefer-free", action="store_true")
    sp_srch.add_argument("--top", type=int, default=10)
    sp_srch.add_argument("--format", default="md", choices=["md", "json"])
    sp_srch.set_defaults(func=cmd_search)

    sp_rep = sub.add_parser("report", help="Generate full status, spend, and attribution report")
    sp_rep.add_argument("--days", type=int, default=7)
    sp_rep.add_argument("--format", default="md", choices=["md", "json"])
    sp_rep.add_argument("--write-dashboard", action="store_true")
    sp_rep.set_defaults(func=cmd_report)

    sp_ls = sub.add_parser("list", help="List registered entities or alerts")
    sp_ls.add_argument("entity", choices=["wallets", "apis", "consumers", "mcps", "local-tools", "directories", "accounts", "skills", "alerts"])
    sp_ls.add_argument("--format", default="text", choices=["text", "json"])
    sp_ls.set_defaults(func=cmd_list)

    sp_val = sub.add_parser("validate", help="Validate registry schema, foreign keys, and secret hygiene")
    sp_val.set_defaults(func=cmd_validate)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
