"""Install/uninstall the SessionStart hook for Antigravity and Claude Code.

- Antigravity: creates a lightweight global plugin at
  ~/.gemini/config/plugins/external-tools-session-map/ with plugin.json and
  root-level hooks.json (per Antigravity plugin/hooks spec).
- Claude Code: non-destructively merges a SessionStart hook entry into
  ~/.claude/settings.json without touching other user settings or hooks.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any


ANTIGRAVITY_PLUGIN_NAME = "external-tools-session-map"


def format_hook_command(python_exe: str | None, hook_script: Path) -> str:
    """Format a shell-safe hook command for Windows (cmd /c) and POSIX (sh -c)."""
    py = python_exe or sys.executable or "python"
    script_str = str(hook_script.resolve())
    if os.name == "nt":
        py_part = f'"{py}"' if " " in py else py
        sc_part = f'"{script_str}"' if " " in script_str else script_str
        return f"{py_part} {sc_part}"
    return f'"{py}" "{script_str}"'


def default_antigravity_plugin_dir(home_dir: Path | None = None) -> Path:
    base = home_dir or Path.home()
    return base / ".gemini" / "config" / "plugins" / ANTIGRAVITY_PLUGIN_NAME


def default_claude_settings_path(home_dir: Path | None = None) -> Path:
    base = home_dir or Path.home()
    return base / ".claude" / "settings.json"


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def install_antigravity_hook(
    hook_script: Path,
    *,
    plugin_dir: Path | None = None,
    python_exe: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    target_dir = plugin_dir or default_antigravity_plugin_dir()
    cmd = format_hook_command(python_exe, hook_script)

    plugin_manifest = {
        "name": ANTIGRAVITY_PLUGIN_NAME,
        "displayName": "External Tools & Skill Session Map",
        "version": "1.0.0",
        "description": "Auto-injects the compact Tier-0 unified capability & skill map (SESSION_MAP.md) at SessionStart with zero secrets.",
    }
    hooks_manifest = {
        ANTIGRAVITY_PLUGIN_NAME: {
            "SessionStart": [
                {
                    "type": "command",
                    "command": cmd,
                    "timeout": 10,
                }
            ]
        }
    }

    if not dry_run:
        target_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_json(target_dir / "plugin.json", plugin_manifest)
        _atomic_write_json(target_dir / "hooks.json", hooks_manifest)

    return {
        "target": "antigravity",
        "installed": not dry_run,
        "dry_run": dry_run,
        "plugin_dir": str(target_dir),
        "plugin_json": str(target_dir / "plugin.json"),
        "hooks_json": str(target_dir / "hooks.json"),
        "command": cmd,
    }


def install_claude_hook(
    hook_script: Path,
    *,
    settings_path: Path | None = None,
    python_exe: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    cfg_path = settings_path or default_claude_settings_path()
    cmd = format_hook_command(python_exe, hook_script)

    if cfg_path.exists() and cfg_path.is_file():
        data = json.loads(cfg_path.read_text(encoding="utf-8", errors="replace"))
        if not isinstance(data, dict):
            data = {}
    else:
        data = {}

    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        hooks = {}
        data["hooks"] = hooks
    session_start = hooks.setdefault("SessionStart", [])
    if not isinstance(session_start, list):
        session_start = []
        hooks["SessionStart"] = session_start

    # Remove any prior entry pointing to session_start_hook.py so re-installs are idempotent
    filtered: list[Any] = []
    for entry in session_start:
        if isinstance(entry, dict):
            sub_hooks = entry.get("hooks") or []
            if any(
                isinstance(h, dict) and "session_start_hook.py" in str(h.get("command") or "")
                for h in sub_hooks
            ):
                continue
        filtered.append(entry)

    filtered.append(
        {
            "matcher": "",
            "hooks": [
                {
                    "type": "command",
                    "command": cmd,
                    "timeout": 10,
                }
            ],
        }
    )
    hooks["SessionStart"] = filtered

    if not dry_run:
        _atomic_write_json(cfg_path, data)

    return {
        "target": "claude",
        "installed": not dry_run,
        "dry_run": dry_run,
        "settings_path": str(cfg_path),
        "command": cmd,
    }


def uninstall_hook(
    *,
    target: str = "both",
    plugin_dir: Path | None = None,
    settings_path: Path | None = None,
) -> dict[str, Any]:
    res: dict[str, Any] = {"ok": True, "removed": []}
    if target in ("antigravity", "both"):
        pdir = plugin_dir or default_antigravity_plugin_dir()
        if pdir.exists():
            shutil.rmtree(pdir)
            res["removed"].append({"target": "antigravity", "plugin_dir": str(pdir)})
    if target in ("claude", "both"):
        cfg_path = settings_path or default_claude_settings_path()
        if cfg_path.exists():
            data = json.loads(cfg_path.read_text(encoding="utf-8", errors="replace"))
            hooks = data.get("hooks") if isinstance(data, dict) else None
            if isinstance(hooks, dict) and isinstance(hooks.get("SessionStart"), list):
                before = len(hooks["SessionStart"])
                hooks["SessionStart"] = [
                    entry
                    for entry in hooks["SessionStart"]
                    if not (
                        isinstance(entry, dict)
                        and any(
                            isinstance(h, dict) and "session_start_hook.py" in str(h.get("command") or "")
                            for h in (entry.get("hooks") or [])
                        )
                    )
                ]
                if len(hooks["SessionStart"]) != before:
                    if not hooks["SessionStart"]:
                        del hooks["SessionStart"]
                    if not hooks:
                        del data["hooks"]
                    _atomic_write_json(cfg_path, data)
                    res["removed"].append({"target": "claude", "settings_path": str(cfg_path)})
    return res
