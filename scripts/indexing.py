"""Machine-readable, RAG-ready, and human-scannable tool & capability indexing.

Generates three artifacts in ``$EXTERNAL_TOOLS_HOME``:
- TOOL_INDEX.json: normalized capability catalog across local tools, MCP servers,
  APIs/aggregators, and wallets with cost/interface facets.
- RAG_CHUNKS.jsonl: self-contained chunk documents (1 per tool + 1 per aggregator
  sub-capability) optimized for vector/BM25/keyword retrieval.
- CAPABILITIES.md: ultra-scannable cheat sheet separating free/local tools,
  MCPs, and paid APIs/wallets.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from pathlib import Path
from typing import Any

try:
    from skill_scanner import DOMAIN_LABELS
except ImportError:
    DOMAIN_LABELS = {
        "video_and_audio": "Video, Audio & Film Production",
        "3d_and_worlds": "3D, Worlds & Media Generation",
        "engineering_and_code": "Engineering, Web, Plugins & Platforms",
        "writing_and_growth": "Writing, Voice, Publishing & Growth",
        "research_and_thinking": "Research, Strategy & Review",
        "workspace_and_google": "Google Workspace & Docs",
        "automation_and_ops": "Automation, Wallets, Tools & Ops",
        "other": "Other Skills",
    }


FREE_COST_TIERS = {"free_local", "free_cloud", "free"}


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _norm_tags(tags: Any) -> list[str]:
    if not tags:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for t in tags:
        s = str(t).strip().lower()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _infer_wallet_status(wallet: dict[str, Any], snap: dict[str, Any] | None) -> str:
    if wallet.get("status") in ("paused", "closed", "depleted"):
        return str(wallet["status"])
    if not snap:
        return "unchecked"
    bal = snap.get("balance")
    crit = wallet.get("low_balance_crit")
    if bal is not None and crit is not None and float(bal) <= float(crit):
        return "critical"
    if bal is not None and float(bal) <= 0:
        return "depleted"
    return "active"


def build_tool_index(
    registry: dict[str, Any],
    latest_snapshots: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build normalized TOOL_INDEX.json payload from registry and latest snapshots."""
    snaps = latest_snapshots or {}
    wallets_by_id = {w["id"]: w for w in (registry.get("wallets") or []) if "id" in w}
    apis_by_id = {a["id"]: a for a in (registry.get("apis") or []) if "id" in a}
    consumers = registry.get("consumers") or []
    mcps_by_api: dict[str, list[str]] = {}
    for c in consumers:
        if c.get("kind") == "mcp_server":
            for aid in c.get("api_ids") or []:
                mcps_by_api.setdefault(aid, []).append(c["id"])

    items: list[dict[str, Any]] = []

    # 1. Local Tools
    for lt in registry.get("local_tools") or []:
        tid = lt["id"]
        interfaces = list(lt.get("access_interfaces") or ["cli"])
        cost_tier = lt.get("cost_tier") or "free_local"
        has_mcp = bool(lt.get("mcp_server_id")) or ("mcp" in interfaces)
        has_api = bool(lt.get("local_api_url")) or ("local_http" in interfaces) or ("rest_api" in interfaces)
        tags = _norm_tags(lt.get("best_for_tags"))
        if "local" not in tags:
            tags.append("local")
        if cost_tier in FREE_COST_TIERS and "free" not in tags:
            tags.append("free")
        items.append(
            {
                "uid": f"local:{tid}",
                "id": tid,
                "entity_type": "local_tool",
                "name": lt.get("name") or tid,
                "provider_or_host": "localhost",
                "category": lt.get("category") or "local_tool",
                "cost_tier": cost_tier,
                "costs_money": cost_tier not in FREE_COST_TIERS,
                "access_interfaces": interfaces,
                "has_mcp": has_mcp,
                "has_api": has_api,
                "is_local": True,
                "executable_path": lt.get("executable_path"),
                "local_api_url": lt.get("local_api_url"),
                "mcp_server_id": lt.get("mcp_server_id"),
                "good_for": lt.get("good_for") or "",
                "not_for": lt.get("not_for") or "",
                "best_for_tags": tags,
                "sub_catalog": list(lt.get("sub_catalog") or []),
                "wallet_id": None,
                "wallet_balance": None,
                "wallet_currency": None,
                "wallet_status": "free_local" if cost_tier in FREE_COST_TIERS else "local",
                "linked_skill": lt.get("linked_skill"),
                "secret_ref": None,
                "status": lt.get("status") or "installed",
            }
        )

    # 2. MCP Servers (from consumers with kind == mcp_server)
    for c in consumers:
        if c.get("kind") != "mcp_server":
            continue
        cid = c["id"]
        api_ids = list(c.get("api_ids") or [])
        linked_wallet = None
        wallet_snap = None
        inferred_tier = c.get("cost_tier")
        for aid in api_ids:
            api = apis_by_id.get(aid)
            if api and api.get("wallet_id"):
                linked_wallet = wallets_by_id.get(api["wallet_id"])
                if linked_wallet:
                    wallet_snap = snaps.get(f"wallet:{linked_wallet['id']}")
                    if not inferred_tier:
                        inferred_tier = "paid_payg"
                    break
        cost_tier = inferred_tier or "free_cloud"
        interfaces = list(c.get("access_interfaces") or ["mcp"])
        if "mcp" not in interfaces:
            interfaces.insert(0, "mcp")
        tags = _norm_tags(c.get("best_for_tags"))
        if "mcp" not in tags:
            tags.append("mcp")
        items.append(
            {
                "uid": f"mcp:{cid}",
                "id": cid,
                "entity_type": "mcp_server",
                "name": c.get("name") or cid,
                "provider_or_host": c.get("location") or "mcp_config.json",
                "category": "mcp_server",
                "cost_tier": cost_tier,
                "costs_money": cost_tier not in FREE_COST_TIERS,
                "access_interfaces": interfaces,
                "has_mcp": True,
                "has_api": bool(api_ids),
                "is_local": cost_tier == "free_local",
                "api_ids": api_ids,
                "good_for": c.get("good_for") or c.get("notes") or "",
                "not_for": c.get("not_for") or "",
                "best_for_tags": tags,
                "sub_catalog": list(c.get("sub_catalog") or []),
                "wallet_id": linked_wallet["id"] if linked_wallet else None,
                "wallet_balance": wallet_snap.get("balance") if wallet_snap else None,
                "wallet_currency": (
                    (wallet_snap or {}).get("currency")
                    or (linked_wallet or {}).get("currency")
                ),
                "wallet_status": (
                    _infer_wallet_status(linked_wallet, wallet_snap)
                    if linked_wallet
                    else ("free" if cost_tier in FREE_COST_TIERS else "unlinked")
                ),
                "linked_skill": c.get("linked_skill"),
                "secret_ref": None,
                "status": c.get("status") or "active",
            }
        )

    # 3. APIs & Aggregators
    for api in registry.get("apis") or []:
        aid = api["id"]
        wid = api.get("wallet_id")
        wallet = wallets_by_id.get(wid) if wid else None
        wallet_snap = snaps.get(f"wallet:{wid}") if wid else None
        api_snap = snaps.get(f"api:{aid}")
        cost_tier = api.get("cost_tier") or (
            "free_cloud" if api.get("billing_model") == "free_tier" else "paid_payg"
        )
        interfaces = list(api.get("access_interfaces") or ["rest_api"])
        if "rest_api" not in interfaces and "sdk" not in interfaces:
            interfaces.append("rest_api")
        linked_mcps = mcps_by_api.get(aid, [])
        has_mcp = bool(linked_mcps) or ("mcp" in interfaces)
        tags = _norm_tags(api.get("best_for_tags"))
        if api.get("category") and api["category"].lower() not in tags:
            tags.append(api["category"].lower())
        w_status = _infer_wallet_status(wallet, wallet_snap) if wallet else "unlinked"
        bal = (api_snap or {}).get("balance")
        if bal is None and wallet_snap:
            bal = wallet_snap.get("balance")
        cur = (api_snap or {}).get("currency") or (wallet_snap or {}).get("currency") or (wallet or {}).get("currency")
        items.append(
            {
                "uid": f"api:{aid}",
                "id": aid,
                "entity_type": "api",
                "name": api.get("name") or aid,
                "provider_or_host": api.get("provider") or "",
                "category": api.get("category") or "other",
                "cost_tier": cost_tier,
                "costs_money": cost_tier not in FREE_COST_TIERS,
                "access_interfaces": interfaces,
                "has_mcp": has_mcp,
                "has_api": True,
                "is_local": False,
                "linked_mcps": linked_mcps,
                "base_url": api.get("base_url"),
                "good_for": api.get("good_for") or api.get("notes") or "",
                "not_for": api.get("not_for") or "",
                "best_for_tags": tags,
                "sub_catalog": list(api.get("sub_catalog") or []),
                "wallet_id": wid,
                "wallet_balance": bal,
                "wallet_currency": cur,
                "wallet_status": w_status,
                "linked_skill": api.get("linked_skill"),
                "secret_ref": api.get("secret_ref"),
                "status": api.get("status") or "active",
            }
        )

    # 4. Wallets
    for w in registry.get("wallets") or []:
        wid = w["id"]
        wsnap = snaps.get(f"wallet:{wid}")
        cost_tier = w.get("cost_tier") or (
            "free_cloud" if w.get("kind") == "free_tier" else "paid_prepaid"
        )
        interfaces = list(w.get("access_interfaces") or ["billing_account"])
        tags = _norm_tags(w.get("best_for_tags"))
        items.append(
            {
                "uid": f"wallet:{wid}",
                "id": wid,
                "entity_type": "wallet",
                "name": w.get("name") or wid,
                "provider_or_host": w.get("provider") or "",
                "category": w.get("kind") or "wallet",
                "cost_tier": cost_tier,
                "costs_money": cost_tier not in FREE_COST_TIERS,
                "access_interfaces": interfaces,
                "has_mcp": "mcp" in interfaces,
                "has_api": w.get("adapter") not in (None, "manual"),
                "is_local": False,
                "good_for": w.get("good_for") or w.get("notes") or "",
                "not_for": w.get("not_for") or "",
                "best_for_tags": tags,
                "sub_catalog": list(w.get("sub_catalog") or []),
                "wallet_id": wid,
                "wallet_balance": wsnap.get("balance") if wsnap else None,
                "wallet_currency": (wsnap or {}).get("currency") or w.get("currency"),
                "wallet_status": _infer_wallet_status(w, wsnap),
                "linked_skill": None,
                "secret_ref": w.get("secret_ref"),
                "status": w.get("status") or "active",
            }
        )

    # 5. Directories (data folders, project roots, local model/tool homes)
    for d in registry.get("directories") or []:
        did = d["id"]
        tags = _norm_tags(d.get("best_for_tags"))
        if "directory" not in tags:
            tags.append("directory")
        if "local" not in tags:
            tags.append("local")
        items.append(
            {
                "uid": f"dir:{did}",
                "id": did,
                "entity_type": "directory",
                "name": d.get("name") or did,
                "provider_or_host": d.get("path") or "",
                "category": "directory",
                "path": d.get("path") or "",
                "purpose": d.get("purpose") or "",
                "access_mode": d.get("access_mode") or "read_write",
                "linked_tools": list(d.get("linked_tools") or []),
                "cost_tier": "free_local",
                "costs_money": False,
                "access_interfaces": ["filesystem"],
                "has_mcp": False,
                "has_api": False,
                "is_local": True,
                "good_for": d.get("good_for") or d.get("purpose") or "",
                "not_for": d.get("not_for") or "",
                "best_for_tags": tags,
                "sub_catalog": [],
                "wallet_id": None,
                "wallet_balance": None,
                "wallet_currency": None,
                "wallet_status": d.get("access_mode") or "read_write",
                "linked_skill": None,
                "secret_ref": None,
                "status": d.get("status") or "active",
            }
        )

    # 6. Accounts & Sign-In Pointers
    for acc in registry.get("accounts") or []:
        aid = acc["id"]
        wid = acc.get("wallet_id")
        wallet = wallets_by_id.get(wid) if wid else None
        wallet_snap = snaps.get(f"wallet:{wid}") if wid else None
        cost_tier = acc.get("cost_tier") or "free_cloud"
        auth_method = acc.get("auth_method") or "api_key"
        interfaces = list(acc.get("access_interfaces") or [auth_method])
        tags = _norm_tags(acc.get("best_for_tags"))
        if "account" not in tags:
            tags.append("account")
        if acc.get("service") and acc["service"].lower() not in tags:
            tags.append(acc["service"].lower())
        items.append(
            {
                "uid": f"account:{aid}",
                "id": aid,
                "entity_type": "account",
                "name": acc.get("name") or aid,
                "provider_or_host": acc.get("service") or "",
                "category": "account_signin",
                "service": acc.get("service") or "",
                "login_url": acc.get("login_url") or "",
                "auth_method": auth_method,
                "account_identifier": acc.get("account_identifier") or "",
                "browser_profile": acc.get("browser_profile") or "",
                "cli_check_cmd": acc.get("cli_check_cmd") or "",
                "linked_apis": list(acc.get("api_ids") or []),
                "cost_tier": cost_tier,
                "costs_money": cost_tier not in FREE_COST_TIERS,
                "access_interfaces": interfaces,
                "has_mcp": "mcp" in interfaces,
                "has_api": bool(acc.get("api_ids")),
                "is_local": False,
                "good_for": acc.get("good_for") or acc.get("notes") or "",
                "not_for": acc.get("not_for") or "",
                "best_for_tags": tags,
                "sub_catalog": [],
                "wallet_id": wid,
                "wallet_balance": wallet_snap.get("balance") if wallet_snap else None,
                "wallet_currency": (wallet_snap or {}).get("currency") or (wallet or {}).get("currency"),
                "wallet_status": _infer_wallet_status(wallet, wallet_snap) if wallet else auth_method,
                "linked_skill": None,
                "secret_ref": acc.get("secret_ref"),
                "status": acc.get("status") or "active",
            }
        )

    # 7. Installed Skills
    for sk in registry.get("skills") or []:
        sid = sk.get("id") or sk.get("name")
        if not sid:
            continue
        tags = _norm_tags(sk.get("best_for_tags"))
        if "skill" not in tags:
            tags.append("skill")
        domain = sk.get("domain") or "other"
        if domain not in tags:
            tags.append(domain)
        plugin_name = sk.get("plugin_name")
        source_kind = sk.get("source_kind") or "global_agents"
        items.append(
            {
                "uid": f"skill:{sid}",
                "id": sid,
                "entity_type": "skill",
                "name": sk.get("name") or sid,
                "provider_or_host": plugin_name or source_kind,
                "category": domain,
                "cost_tier": "free_local",
                "costs_money": False,
                "access_interfaces": ["skill_md"],
                "has_mcp": False,
                "has_api": False,
                "is_local": False,
                "good_for": sk.get("description") or "",
                "not_for": "",
                "best_for_tags": tags,
                "sub_catalog": [],
                "linked_tools": list(sk.get("linked_tools") or []),
                "source_kind": source_kind,
                "plugin_name": plugin_name,
                "skill_path": sk.get("skill_path") or "",
                "disable_slash_command": bool(sk.get("disable_slash_command", False)),
                "wallet_id": None,
                "wallet_balance": None,
                "wallet_currency": None,
                "wallet_status": "skill",
                "linked_skill": None,
                "secret_ref": None,
                "status": sk.get("status") or "active",
            }
        )

    by_tag: dict[str, list[str]] = {}
    by_category: dict[str, list[str]] = {}
    free_local_uids: list[str] = []
    has_mcp_uids: list[str] = []
    has_api_uids: list[str] = []
    paid_uids: list[str] = []

    for it in items:
        uid = it["uid"]
        if it["is_local"] and not it["costs_money"]:
            free_local_uids.append(uid)
        if it["has_mcp"]:
            has_mcp_uids.append(uid)
        if it["has_api"]:
            has_api_uids.append(uid)
        if it["costs_money"]:
            paid_uids.append(uid)
        by_category.setdefault(it["category"], []).append(uid)
        for tag in it["best_for_tags"]:
            by_tag.setdefault(tag, []).append(uid)
        for sub in it["sub_catalog"]:
            for stag in _norm_tags(sub.get("tags")):
                by_tag.setdefault(stag, [])
                if uid not in by_tag[stag]:
                    by_tag[stag].append(uid)

    return {
        "schema_version": 1,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        "host_profile": registry.get("host_profile") or {},
        "summary_facets": {
            "counts": {
                "total": len(items),
                "local_tools": sum(1 for i in items if i["entity_type"] == "local_tool"),
                "mcp_servers": sum(1 for i in items if i["entity_type"] == "mcp_server"),
                "apis": sum(1 for i in items if i["entity_type"] == "api"),
                "wallets": sum(1 for i in items if i["entity_type"] == "wallet"),
                "directories": sum(1 for i in items if i["entity_type"] == "directory"),
                "accounts": sum(1 for i in items if i["entity_type"] == "account"),
                "skills": sum(1 for i in items if i["entity_type"] == "skill"),
                "free_local": len(free_local_uids),
                "has_mcp": len(has_mcp_uids),
                "has_api": len(has_api_uids),
                "paid": len(paid_uids),
            },
            "free_local_uids": free_local_uids,
            "has_mcp_uids": has_mcp_uids,
            "has_api_uids": has_api_uids,
            "paid_uids": paid_uids,
            "by_tag": dict(sorted(by_tag.items())),
            "by_category": dict(sorted(by_category.items())),
        },
        "routing_rules": registry.get("routing_rules") or {},
        "items": items,
    }


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "-", str(s).lower()).strip("-") or "item"


def build_rag_chunks(tool_index: dict[str, Any]) -> list[dict[str, Any]]:
    """Generate self-contained RAG chunks (1 per tool + 1 per sub_catalog item)."""
    chunks: list[dict[str, Any]] = []
    for item in tool_index.get("items") or []:
        uid = item["uid"]
        cost_label = "FREE (local)" if (item["is_local"] and not item["costs_money"]) else (
            "FREE" if not item["costs_money"] else f"PAID ({item['cost_tier']})"
        )
        iface_str = ", ".join(item.get("access_interfaces") or [])
        bal_part = ""
        if item.get("wallet_balance") is not None:
            bal_part = f" Wallet balance: {item['wallet_balance']} {item.get('wallet_currency') or ''} ({item.get('wallet_status')})."
        elif item.get("wallet_status") and item["entity_type"] in ("api", "wallet"):
            bal_part = f" Wallet status: {item['wallet_status']}."

        sub_names = [s.get("name", "") for s in (item.get("sub_catalog") or []) if s.get("name")]
        sub_part = f" Includes sub-tools/models: {', '.join(sub_names)}." if sub_names else ""
        skill_part = f" Linked skill: {item['linked_skill']}." if item.get("linked_skill") else ""
        if item["entity_type"] == "skill":
            ltools = ", ".join(item.get("linked_tools") or [])
            if ltools:
                skill_part += f" Linked tools: {ltools}."
            if item.get("skill_path"):
                skill_part += f" Path: {item['skill_path']}."
        not_for_part = f" Not for: {item['not_for']}." if item.get("not_for") else ""
        dir_part = f" Path: {item['path']} (access: {item.get('access_mode', 'read_write')})." if item["entity_type"] == "directory" else ""
        acc_part = ""
        if item["entity_type"] == "account":
            acc_bits = [f"Service: {item.get('service') or item.get('provider_or_host')}"]
            if item.get("auth_method"):
                acc_bits.append(f"auth={item['auth_method']}")
            if item.get("account_identifier"):
                acc_bits.append(f"id={item['account_identifier']}")
            if item.get("login_url"):
                acc_bits.append(f"url={item['login_url']}")
            if item.get("browser_profile"):
                acc_bits.append(f"profile={item['browser_profile']}")
            if item.get("cli_check_cmd"):
                acc_bits.append(f"check={item['cli_check_cmd']}")
            if item.get("secret_ref"):
                acc_bits.append(f"secret_ref={item['secret_ref']}")
            acc_part = " " + ", ".join(acc_bits) + "."
        mcp_flag = "yes" if item["has_mcp"] else "no"
        api_flag = "yes" if item["has_api"] else "no"

        text = (
            f"{item['name']} ({uid}) | Type: {item['entity_type']} | Category: {item['category']} | "
            f"Cost: {cost_label} | Interfaces: {iface_str} | MCP: {mcp_flag} | API: {api_flag}. "
            f"Good for: {item.get('good_for') or 'Not yet summarized.'}"
            f"{not_for_part}{dir_part}{acc_part}{sub_part}{skill_part}{bal_part}"
        ).strip()

        chunks.append(
            {
                "id": f"chunk:{uid}",
                "parent_uid": uid,
                "entity_type": item["entity_type"],
                "title": item["name"],
                "cost_tier": item["cost_tier"],
                "costs_money": item["costs_money"],
                "has_mcp": item["has_mcp"],
                "has_api": item["has_api"],
                "is_local": item["is_local"],
                "tags": list(item.get("best_for_tags") or []),
                "text": text,
                "metadata": {
                    "uid": uid,
                    "provider_or_host": item.get("provider_or_host"),
                    "wallet_id": item.get("wallet_id"),
                    "wallet_status": item.get("wallet_status"),
                    "linked_skill": item.get("linked_skill"),
                    "linked_tools": item.get("linked_tools"),
                    "skill_path": item.get("skill_path"),
                    "plugin_name": item.get("plugin_name"),
                    "access_interfaces": item.get("access_interfaces"),
                },
            }
        )

        # Sub-catalog capability chunks for aggregators/gateways/local model runners
        for sub in item.get("sub_catalog") or []:
            sname = sub.get("name")
            if not sname:
                continue
            stags = _norm_tags(list(item.get("best_for_tags") or []) + list(sub.get("tags") or []))
            scost = sub.get("cost_note") or cost_label
            smod = sub.get("modality") or "capability"
            sgood = sub.get("good_for") or item.get("good_for") or ""
            stext = (
                f"{sname} via {item['name']} ({uid}) | Modality: {smod} | Cost: {scost} | "
                f"Interfaces: {iface_str}. Good for: {sgood}{bal_part}"
            ).strip()
            chunks.append(
                {
                    "id": f"chunk:{uid}:sub:{_slug(sname)}",
                    "parent_uid": uid,
                    "entity_type": f"{item['entity_type']}_capability",
                    "title": f"{sname} ({item['name']})",
                    "cost_tier": item["cost_tier"],
                    "costs_money": item["costs_money"],
                    "has_mcp": item["has_mcp"],
                    "has_api": item["has_api"],
                    "is_local": item["is_local"],
                    "tags": stags,
                    "text": stext,
                    "metadata": {
                        "uid": uid,
                        "sub_name": sname,
                        "modality": smod,
                        "wallet_id": item.get("wallet_id"),
                        "wallet_status": item.get("wallet_status"),
                    },
                }
            )
    return chunks


def render_capabilities_md(tool_index: dict[str, Any]) -> str:
    """Render an ultra-scannable CAPABILITIES.md cheat sheet for agents and humans."""
    facets = tool_index.get("summary_facets") or {}
    counts = facets.get("counts") or {}
    host = tool_index.get("host_profile") or {}
    items = tool_index.get("items") or []

    lines: list[str] = [
        "# External Tools & Capabilities Index",
        "",
        f"Generated: `{tool_index.get('generated_at', '')}` | "
        f"Host: `{host.get('os', 'unknown')}` (`{host.get('arch', '')}`)"
        + (f" | GPU: `{host['gpu']}`" if host.get("gpu") else ""),
        "",
        "## At-a-Glance Facets",
        f"- **Total Indexed:** {counts.get('total', 0)} "
        f"({counts.get('local_tools', 0)} local tools, {counts.get('mcp_servers', 0)} MCPs, "
        f"{counts.get('apis', 0)} APIs/aggregators, {counts.get('wallets', 0)} wallets, "
        f"{counts.get('directories', 0)} directories, {counts.get('accounts', 0)} accounts, "
        f"{counts.get('skills', 0)} skills)",
        f"- **Zero-Cost Local Tools:** {counts.get('free_local', 0)} | "
        f"**Paid Cloud/API:** {counts.get('paid', 0)} | "
        f"**MCP-Enabled:** {counts.get('has_mcp', 0)} | "
        f"**API-Enabled:** {counts.get('has_api', 0)}",
        "",
    ]

    local_items = [i for i in items if i["entity_type"] == "local_tool"]
    lines.append("## Free & Local Tools on This Machine")
    if local_items:
        lines.append("| Tool | Category | Cost | Interfaces | Skill / MCP | Good For |")
        lines.append("|---|---|---|---|---|---|")
        for it in local_items:
            ifaces = ", ".join(it.get("access_interfaces") or [])
            links = ", ".join(
                x for x in [it.get("linked_skill"), it.get("mcp_server_id")] if x
            ) or "-"
            subs = [s.get("name", "") for s in (it.get("sub_catalog") or []) if s.get("name")]
            gf = it.get("good_for") or "-"
            if subs:
                gf = f"{gf} [Models/tools: {', '.join(subs[:6])}]"
            lines.append(
                f"| `{it['id']}` ({it['name']}) | {it['category']} | {it['cost_tier']} | {ifaces} | {links} | {gf} |"
            )
    else:
        lines.append("_No local tools scanned yet. Run `tools_ctl.py scan-local --save`._")
    lines.append("")

    mcp_items = [i for i in items if i["entity_type"] == "mcp_server"]
    lines.append("## MCP Servers & Gateways")
    if mcp_items:
        lines.append("| MCP Server | Cost Tier | Backed By API/Wallet | Status | Good For |")
        lines.append("|---|---|---|---|---|")
        for it in mcp_items:
            backed = ", ".join(it.get("api_ids") or []) or "none"
            if it.get("wallet_id"):
                backed += f" (wallet: `{it['wallet_id']}`)"
            lines.append(
                f"| `{it['id']}` ({it['name']}) | {it['cost_tier']} | {backed} | {it['wallet_status']} | {it.get('good_for') or '-'} |"
            )
    else:
        lines.append("_No MCP servers registered yet._")
    lines.append("")

    api_items = [i for i in items if i["entity_type"] == "api"]
    lines.append("## APIs & Aggregators")
    if api_items:
        lines.append("| API / Aggregator | Provider | Cost | Balance / Status | Interfaces | Good For & Sub-Capabilities |")
        lines.append("|---|---|---|---|---|---|")
        for it in api_items:
            bal = (
                f"{it['wallet_balance']} {it.get('wallet_currency') or ''} ({it['wallet_status']})"
                if it.get("wallet_balance") is not None
                else it.get("wallet_status", "-")
            )
            ifaces = ", ".join(it.get("access_interfaces") or [])
            subs = [f"{s.get('name')} ({s.get('modality', 'cap')})" for s in (it.get("sub_catalog") or []) if s.get("name")]
            gf = it.get("good_for") or "-"
            if subs:
                gf = f"{gf} **Catalog:** {', '.join(subs)}"
            lines.append(
                f"| `{it['id']}` ({it['name']}) | {it['provider_or_host']} | {it['cost_tier']} | {bal} | {ifaces} | {gf} |"
            )
    else:
        lines.append("_No APIs registered yet._")
    lines.append("")

    wallet_items = [i for i in items if i["entity_type"] == "wallet"]
    lines.append("## Wallets & Billing Pools")
    if wallet_items:
        lines.append("| Wallet | Provider | Cost Tier | Balance | Status | Good For |")
        lines.append("|---|---|---|---|---|---|")
        for it in wallet_items:
            bal = (
                f"{it['wallet_balance']} {it.get('wallet_currency') or ''}"
                if it.get("wallet_balance") is not None
                else "-"
            )
            lines.append(
                f"| `{it['id']}` ({it['name']}) | {it['provider_or_host']} | {it['cost_tier']} | {bal} | {it['wallet_status']} | {it.get('good_for') or '-'} |"
            )
    else:
        lines.append("_No wallets registered yet._")
    lines.append("")

    dir_items = [i for i in items if i["entity_type"] == "directory"]
    lines.append("## Data, Project & Tool Directories")
    if dir_items:
        lines.append("| ID | Path | Access Mode | Linked Tools | Purpose / Good For |")
        lines.append("|---|---|---|---|---|")
        for it in dir_items:
            ltools = ", ".join(it.get("linked_tools") or []) or "-"
            lines.append(
                f"| `{it['id']}` ({it['name']}) | `{it.get('path') or '-'}` | {it.get('access_mode', 'read_write')} | {ltools} | {it.get('good_for') or '-'} |"
            )
    else:
        lines.append("_No directories registered yet._")
    lines.append("")

    acc_items = [i for i in items if i["entity_type"] == "account"]
    lines.append("## Sign-Ins, Accounts & Auth Pointers")
    if acc_items:
        lines.append("| Account | Service | Auth Method | Identifier / Profile / Check | Secret Ref | Good For |")
        lines.append("|---|---|---|---|---|---|")
        for it in acc_items:
            ident_bits = [x for x in [it.get("account_identifier"), it.get("browser_profile"), it.get("cli_check_cmd")] if x]
            ident = " / ".join(ident_bits) or "-"
            sref = it.get("secret_ref") or "-"
            lines.append(
                f"| `{it['id']}` ({it['name']}) | {it.get('service') or '-'} | {it.get('auth_method') or '-'} | {ident} | `{sref}` | {it.get('good_for') or '-'} |"
            )
    else:
        lines.append("_No accounts/sign-ins registered yet._")
    lines.append("")

    skill_items = [i for i in items if i["entity_type"] == "skill"]
    lines.append("## Installed Skills (Grouped by Domain)")
    if skill_items:
        by_dom: dict[str, list[dict[str, Any]]] = {}
        for sk in skill_items:
            by_dom.setdefault(sk.get("category") or "other", []).append(sk)
        for dom in sorted(by_dom):
            label = DOMAIN_LABELS.get(dom, dom)
            lines.append(f"### {label} ({len(by_dom[dom])})")
            for sk in sorted(by_dom[dom], key=lambda x: x["id"].lower()):
                src = sk.get("plugin_name") or sk.get("source_kind") or "local"
                lt_list = sk.get("linked_tools") or []
                lt_txt = f" [tools: {', '.join(lt_list)}]" if lt_list else ""
                desc = (sk.get("good_for") or "-").strip()
                if len(desc) > 180:
                    desc = desc[:177] + "..."
                lines.append(f"- `{sk['id']}` ({src}){lt_txt}: {desc}")
            lines.append("")
    else:
        lines.append("_No skills scanned yet. Run `tools_ctl.py scan-skills --save`._")
        lines.append("")

    by_tag = facets.get("by_tag") or {}
    lines.append("## Capability Tag Directory")
    if by_tag:
        for tag, uids in by_tag.items():
            lines.append(f"- `{tag}`: {', '.join(f'`{u}`' for u in uids)}")
    else:
        lines.append("_No tags indexed yet._")
    lines.append("")
    return "\n".join(lines)


def search_index(
    tool_index: dict[str, Any],
    *,
    query: str = "",
    entity_type: str | None = None,
    free_only: bool = False,
    paid_only: bool = False,
    has_mcp: bool = False,
    has_api: bool = False,
    local_only: bool = False,
    tag: str | None = None,
    prefer_free: bool = True,
    top: int = 10,
) -> list[dict[str, Any]]:
    """Deterministic weighted search over TOOL_INDEX.json items and sub_catalogs."""
    terms = [t for t in re.split(r"[\s,;/]+", query.strip().lower()) if t]
    req_tag = tag.strip().lower() if tag else None
    req_type = entity_type.strip().lower() if entity_type else None

    results: list[dict[str, Any]] = []
    for item in tool_index.get("items") or []:
        if req_type and item.get("entity_type") != req_type:
            continue
        if free_only and item.get("costs_money"):
            continue
        if paid_only and not item.get("costs_money"):
            continue
        if has_mcp and not item.get("has_mcp"):
            continue
        if has_api and not item.get("has_api"):
            continue
        if local_only and not item.get("is_local"):
            continue

        item_tags = set(item.get("best_for_tags") or [])
        sub_tags: set[str] = set()
        sub_texts: list[str] = []
        matched_subs: list[str] = []
        for sub in item.get("sub_catalog") or []:
            stags = _norm_tags(sub.get("tags"))
            sub_tags.update(stags)
            stext = f"{sub.get('name', '')} {sub.get('modality', '')} {sub.get('good_for', '')}".lower()
            sub_texts.append(stext)

        all_tags = item_tags | sub_tags
        if req_tag and req_tag not in all_tags:
            continue

        score = 0.0
        matched_terms: list[str] = []
        name_l = str(item.get("name", "")).lower()
        id_l = str(item.get("id", "")).lower()
        cat_l = str(item.get("category", "")).lower()
        good_l = f"{item.get('good_for', '')} {item.get('purpose', '')}".lower()
        prov_l = f"{item.get('provider_or_host', '')} {item.get('path', '')} {item.get('service', '')} {item.get('account_identifier', '')} {item.get('login_url', '')}".lower()

        if terms:
            for term in terms:
                term_hit = False
                if term == id_l or term in name_l:
                    score += 6.0
                    term_hit = True
                if term in all_tags:
                    score += 5.0
                    term_hit = True
                for sub, stext in zip(item.get("sub_catalog") or [], sub_texts):
                    if term in stext:
                        score += 4.5
                        sname = sub.get("name")
                        if sname and sname not in matched_subs:
                            matched_subs.append(sname)
                        term_hit = True
                if term in good_l:
                    score += 3.0
                    term_hit = True
                if term in cat_l or term in prov_l:
                    score += 2.0
                    term_hit = True
                if term_hit:
                    matched_terms.append(term)
            if score == 0.0:
                continue
        else:
            score = 1.0

        if prefer_free and not item.get("costs_money"):
            score += 0.75
        if item.get("wallet_status") in ("depleted", "critical", "paused"):
            score -= 0.5

        results.append(
            {
                "uid": item["uid"],
                "name": item["name"],
                "entity_type": item["entity_type"],
                "category": item["category"],
                "cost_tier": item["cost_tier"],
                "costs_money": item["costs_money"],
                "has_mcp": item["has_mcp"],
                "has_api": item["has_api"],
                "is_local": item["is_local"],
                "access_interfaces": item["access_interfaces"],
                "good_for": item["good_for"],
                "matched_sub_capabilities": matched_subs,
                "wallet_balance": item.get("wallet_balance"),
                "wallet_currency": item.get("wallet_currency"),
                "wallet_status": item.get("wallet_status"),
                "linked_skill": item.get("linked_skill"),
                "path": item.get("path"),
                "access_mode": item.get("access_mode"),
                "login_url": item.get("login_url"),
                "auth_method": item.get("auth_method"),
                "account_identifier": item.get("account_identifier"),
                "cli_check_cmd": item.get("cli_check_cmd"),
                "secret_ref": item.get("secret_ref"),
                "matched_terms": matched_terms,
                "score": round(score, 2),
            }
        )

    results.sort(key=lambda r: (-r["score"], r["costs_money"], r["uid"]))
    return results[:top]


def _short_gloss(text: str, max_words: int = 8, max_chars: int = 58) -> str:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if not clean:
        return ""
    first = re.split(r"[.;:](?:\s|$)", clean, maxsplit=1)[0].strip()
    words = first.split()
    if len(words) > max_words:
        first = " ".join(words[:max_words])
    if len(first) > max_chars:
        first = first[: max_chars - 3].rstrip() + "..."
    return first


def render_session_map_md(
    tool_index: dict[str, Any],
    *,
    max_bytes: int = 6000,
    workspace_skills: list[dict[str, Any]] | None = None,
) -> str:
    """Render compact Tier-0 SESSION_MAP.md injected at SessionStart (zero secrets)."""
    facets = tool_index.get("summary_facets") or {}
    counts = facets.get("counts") or {}
    host = tool_index.get("host_profile") or {}
    items = tool_index.get("items") or []
    routing = tool_index.get("routing_rules") or {}

    def _build(gloss_words: int, gloss_chars: int, compact_skills: bool) -> str:
        lines: list[str] = [
            "# Unified Capability & Skill Session Map (Tier 0)",
            (
                f"Host: `{host.get('os', 'unknown')}` (`{host.get('arch', '')}`)"
                + (f" | GPU: `{host['gpu']}`" if host.get("gpu") else "")
                + f" | Skills: **{counts.get('skills', 0)}** | Free Local: **{counts.get('free_local', 0)}**"
                + f" | MCPs: **{counts.get('mcp_servers', 0)}** | APIs: **{counts.get('apis', 0)}**"
                + f" | Wallets: **{counts.get('wallets', 0)}** | Dirs: **{counts.get('directories', 0)}**"
                + f" | Accounts: **{counts.get('accounts', 0)}**"
            ),
            "",
            "## Routing & Cost Rules",
        ]
        principles = list(routing.get("pinned_principles") or [])
        if not principles:
            principles = [
                "Prefer zero-cost local tools/runtimes when quality fits before spending paid API credits.",
                "Never store raw keys in repos; use `external-tools-manager` (`vault-exec`, `registry.json`, `TOOL_INDEX.json`).",
                "**Skill Check (Job/Phase Start):** Briefly state which skills you are **using**, which relevant ones you **avoided** (and why), and if unsure about any borderline skills, list them and ask the user whether to include them or others.",
            ]
        for p in principles[:6]:
            lines.append(f"- {p}")
        for d in (routing.get("disambiguations") or [])[:8]:
            prefer = ", ".join(d.get("prefer") or [])
            avoid = ", ".join(d.get("avoid") or [])
            note = f" ({d['note']})" if d.get("note") else ""
            lines.append(
                f"- **Disambiguate** [{d.get('when', '')}]: prefer `{prefer}`"
                + (f" over `{avoid}`" if avoid else "")
                + note
            )
        for c in (routing.get("combos") or [])[:6]:
            seq = " -> ".join(c.get("sequence") or [])
            note = f" ({c['note']})" if c.get("note") else ""
            lines.append(f"- **Combo** [{c.get('when', '')}]: `{seq}`{note}")
        lines.append("")

        if workspace_skills:
            lines.append("## Active Workspace Skills (Highest Priority)")
            for ws in workspace_skills[:12]:
                gloss = _short_gloss(ws.get("description") or "", max_words=gloss_words, max_chars=gloss_chars)
                lines.append(f"- `{ws.get('id') or ws.get('name')}`: {gloss or 'workspace skill'}")
            lines.append("")

        skill_items = [i for i in items if i["entity_type"] == "skill"]
        lines.append("## Skills by Domain")
        if skill_items:
            # Summarize large plugin suites (>= 8 skills) into one dense line so total map stays compact
            plugin_counts: dict[str, int] = {}
            for sk in skill_items:
                pn = sk.get("plugin_name")
                if pn:
                    plugin_counts[pn] = plugin_counts.get(pn, 0) + 1
            large_plugins = {pn for pn, cnt in plugin_counts.items() if cnt >= 8}

            by_dom: dict[str, list[dict[str, Any]]] = {}
            for sk in skill_items:
                if sk.get("plugin_name") in large_plugins:
                    continue
                by_dom.setdefault(sk.get("category") or "other", []).append(sk)

            for pn in sorted(large_plugins):
                pskills = sorted([s["id"] for s in skill_items if s.get("plugin_name") == pn], key=str.lower)
                lines.append(
                    f"- **Plugin `{pn}` ({len(pskills)} skills):** "
                    + ", ".join(f"`{s}`" for s in pskills)
                )

            for dom in sorted(by_dom):
                label = DOMAIN_LABELS.get(dom, dom)
                entries: list[str] = []
                for sk in sorted(by_dom[dom], key=lambda x: x["id"].lower()):
                    lt = sk.get("linked_tools") or []
                    lt_str = f"[{','.join(lt)}]" if lt else ""
                    if compact_skills:
                        entries.append(f"`{sk['id']}`{lt_str}")
                    else:
                        gloss = _short_gloss(sk.get("good_for") or "", max_words=gloss_words, max_chars=gloss_chars)
                        entries.append(f"`{sk['id']}`{lt_str} ({gloss})" if gloss else f"`{sk['id']}`{lt_str}")
                lines.append(f"- **{label}:** " + "; ".join(entries))
        else:
            lines.append("- _No skills indexed yet._")
        lines.append("")

        local_items = [i for i in items if i["entity_type"] == "local_tool"]
        lines.append("## Free & Local Tools on Machine")
        if local_items:
            by_cat: dict[str, list[str]] = {}
            for it in local_items:
                ls = f"[{it['linked_skill']}]" if it.get("linked_skill") else ""
                by_cat.setdefault(it.get("category") or "local_tool", []).append(f"`{it['id']}`{ls}")
            for cat in sorted(by_cat):
                lines.append(f"- **{cat}:** " + ", ".join(by_cat[cat]))
        else:
            lines.append("- _None scanned yet._")
        lines.append("")

        mcp_items = [i for i in items if i["entity_type"] == "mcp_server"]
        api_items = [i for i in items if i["entity_type"] == "api"]
        wallet_items = [i for i in items if i["entity_type"] == "wallet"]
        if mcp_items or api_items or wallet_items:
            lines.append("## MCPs, Paid APIs & Wallets")
            for it in mcp_items:
                apis = ", ".join(it.get("api_ids") or []) or "no-api"
                lines.append(f"- **MCP `{it['id']}`** ({it['cost_tier']}, {apis}): {_short_gloss(it.get('good_for') or '', gloss_words, gloss_chars)}")
            for it in api_items:
                bal = f"{it['wallet_balance']} {it.get('wallet_currency') or ''}".strip() if it.get("wallet_balance") is not None else it.get("wallet_status", "")
                subs = [s.get("name", "") for s in (it.get("sub_catalog") or []) if s.get("name")][:4]
                sub_txt = f" [{', '.join(subs)}]" if subs else ""
                lines.append(f"- **API `{it['id']}`** ({it['provider_or_host']}, {it['cost_tier']}, {bal}){sub_txt}: {_short_gloss(it.get('good_for') or '', gloss_words, gloss_chars)}")
            for it in wallet_items:
                bal = f"{it['wallet_balance']} {it.get('wallet_currency') or ''}".strip() if it.get("wallet_balance") is not None else "unchecked"
                lines.append(f"- **Wallet `{it['id']}`** ({it['provider_or_host']}, {bal}, {it['wallet_status']})")
            lines.append("")

        dir_items = [i for i in items if i["entity_type"] == "directory"]
        acc_items = [i for i in items if i["entity_type"] == "account"]
        if dir_items or acc_items:
            lines.append("## Registered Directories & Accounts")
            for it in dir_items:
                lines.append(f"- **Dir `{it['id']}`** (`{it.get('path')}`, {it.get('access_mode', 'read_write')}): {_short_gloss(it.get('good_for') or '', gloss_words, gloss_chars)}")
            for it in acc_items:
                lines.append(f"- **Account `{it['id']}`** ({it.get('service')}, {it.get('auth_method')}, `{it.get('secret_ref') or '-'}`)")
            lines.append("")

        lines.append("## Deep Lookup (Tier 1)")
        lines.append(
            "- Full index, RAG chunks, vault execution, balance checks, and routing edits: "
            "use skill `external-tools-manager` or read `~/.external-tools-manager/CAPABILITIES.md` & `TOOL_INDEX.json`."
        )
        return "\n".join(lines).rstrip() + "\n"

    for words, chars, compact in ((7, 52, False), (4, 32, False), (3, 24, True)):
        rendered = _build(words, chars, compact)
        if len(rendered.encode("utf-8")) <= max_bytes:
            return rendered

    # Hard-cap safety truncation on line boundary
    rendered = _build(3, 24, True)
    footer = "\n... _(truncated for context budget; see `~/.external-tools-manager/CAPABILITIES.md`)_\n"
    budget = max(256, max_bytes - len(footer.encode("utf-8")))
    kept: list[str] = []
    used = 0
    for line in rendered.splitlines():
        line_b = len((line + "\n").encode("utf-8"))
        if used + line_b > budget:
            break
        kept.append(line)
        used += line_b
    return "\n".join(kept).rstrip() + footer


def write_indexes(
    home_dir: Path,
    registry: dict[str, Any],
    latest_snapshots: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Generate and atomically write TOOL_INDEX.json, RAG_CHUNKS.jsonl, CAPABILITIES.md, and SESSION_MAP.md."""
    tool_index = build_tool_index(registry, latest_snapshots)
    chunks = build_rag_chunks(tool_index)
    cap_md = render_capabilities_md(tool_index)
    session_md = render_session_map_md(tool_index)

    _atomic_write_text(home_dir / "TOOL_INDEX.json", json.dumps(tool_index, indent=2, ensure_ascii=False) + "\n")
    chunks_body = "\n".join(json.dumps(c, ensure_ascii=False) for c in chunks)
    _atomic_write_text(home_dir / "RAG_CHUNKS.jsonl", (chunks_body + "\n") if chunks_body else "")
    _atomic_write_text(home_dir / "CAPABILITIES.md", cap_md)
    _atomic_write_text(home_dir / "SESSION_MAP.md", session_md)
    return tool_index
