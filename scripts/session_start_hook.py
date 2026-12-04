#!/usr/bin/env python3
"""SessionStart hook entrypoint for Antigravity and Claude Code.

Reads hook JSON payload from stdin, ensures SESSION_MAP.md is fresh using a
fast stat()-only mtime check (<20ms when warm), overlays any workspace-local
skills from workspacePaths/cwd in memory, verifies zero raw secrets, and emits
the client-appropriate SessionStart injection JSON on stdout.

Never throws or exits non-zero so a chat session is never blocked on startup.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from indexing import render_session_map_md, write_indexes
from skill_scanner import compute_sources_mtime, scan_skills, workspace_skill_roots
from tools_ctl import _latest_snapshots_map, get_home, load_jsonl, load_registry, save_registry, scan_for_secrets


def _read_stdin_payload() -> dict[str, Any]:
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return {}
        raw = sys.stdin.read()
        if not raw or not raw.strip():
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _detect_client(payload: dict[str, Any]) -> str:
    # Antigravity sends camelCase keys like hookEventName, conversationId, workspacePaths
    if "hookEventName" in payload or "conversationId" in payload or "workspacePaths" in payload:
        return "antigravity"
    # Claude Code sends snake_case keys like hook_event_name, session_id
    if "hook_event_name" in payload or "session_id" in payload:
        return "claude"
    return "antigravity"


def _format_output(client: str, text: str) -> dict[str, Any]:
    if not text:
        return {}
    if client == "claude":
        return {
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": text,
            }
        }
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": text,
                }
            }
        ]
    }


def _collect_workspace_paths(payload: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    for wp in payload.get("workspacePaths") or []:
        if wp and str(wp) not in paths:
            paths.append(str(wp))
    cwd = payload.get("cwd")
    if cwd and str(cwd) not in paths:
        paths.append(str(cwd))
    return paths


def _build_session_context(payload: dict[str, Any], home_dir: Path | None = None) -> str:
    home = home_dir or get_home(None)
    reg_path = home / "registry.json"
    session_map_path = home / "SESSION_MAP.md"

    if not reg_path.exists():
        return (
            "# External Tools & Skills Index (Not Yet Bootstrapped)\n"
            "Use the `external-tools-manager` skill (`bootstrap`) to initialize `~/.external-tools-manager/` "
            "and index your skills, local tools, MCPs, APIs, and wallets."
        )

    reg = load_registry(home)
    ignored = set((reg.get("routing_rules") or {}).get("ignored_skills") or [])

    needs_refresh = not session_map_path.exists()
    if not needs_refresh:
        try:
            sm_mtime = float(session_map_path.stat().st_mtime)
            src_mtime = compute_sources_mtime(home)
            if src_mtime > sm_mtime + 0.05:
                needs_refresh = True
        except OSError:
            needs_refresh = True

    tool_index: dict[str, Any] | None = None
    if needs_refresh:
        reg["skills"] = scan_skills(
            include_plugins=True,
            local_tools=reg.get("local_tools") or [],
            ignored_skills=ignored,
        )
        save_registry(home, reg)
        snapshots = load_jsonl(home / "snapshots.jsonl")
        tool_index = write_indexes(home, reg, _latest_snapshots_map(snapshots))

    ws_paths = _collect_workspace_paths(payload)
    ws_roots = workspace_skill_roots(ws_paths)
    ws_skills: list[dict[str, Any]] = []
    if ws_roots:
        ws_skills = scan_skills(
            skill_roots=ws_roots,
            include_plugins=False,
            local_tools=reg.get("local_tools") or [],
            ignored_skills=ignored,
        )

    if ws_skills:
        if tool_index is None:
            idx_path = home / "TOOL_INDEX.json"
            if idx_path.exists():
                tool_index = json.loads(idx_path.read_text(encoding="utf-8", errors="replace"))
            else:
                snapshots = load_jsonl(home / "snapshots.jsonl")
                tool_index = write_indexes(home, reg, _latest_snapshots_map(snapshots))
        text = render_session_map_md(tool_index, workspace_skills=ws_skills)
    else:
        text = session_map_path.read_text(encoding="utf-8", errors="replace")

    violations = scan_for_secrets(text, "SESSION_MAP.md")
    if violations:
        return (
            "# Session Map Blocked by Secret Guard\n"
            "Refused to inject `SESSION_MAP.md` because a secret-like pattern was detected. "
            "Run `external-tools-manager` `validate` to inspect and clean Zone A."
        )
    return text


def main() -> int:
    try:
        payload = _read_stdin_payload()
        client = _detect_client(payload)
        text = _build_session_context(payload)
        out = _format_output(client, text)
        sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    except Exception as exc:
        print(f"[external-tools-session-map] hook error: {exc}", file=sys.stderr)
        sys.stdout.write("{}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
