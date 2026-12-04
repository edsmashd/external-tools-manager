#!/usr/bin/env python3
"""Generate scheduled check-in artifacts for external-tools-manager.

Supports:
1. Antigravity scheduled sidecars (`render-sidecars`): Daily Morning Pulse and
   Weekly Spend, Attribution & Local Capability Audit. Never enables sidecars or
   touches `user_config.json`, and never emits wildcard permissions.
2. Zero-token OS watchdog (`render-watchdog`): Windows hidden `wscript.exe` VBS
   shim + Task Scheduler registration script, plus macOS/Linux/Hermes cron text.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any


SCRIPT_DIR = Path(__file__).resolve().parent
TOOLS_CTL_PATH = (SCRIPT_DIR / "tools_ctl.py").resolve()
SKILL_MD_PATH = (SCRIPT_DIR.parent / "SKILL.md").resolve()

WINDOWS_TZ_TO_IANA: dict[str, str] = {
    "SE Asia Standard Time": "Asia/Jakarta",
    "Singapore Standard Time": "Asia/Singapore",
    "China Standard Time": "Asia/Shanghai",
    "Tokyo Standard Time": "Asia/Tokyo",
    "Korea Standard Time": "Asia/Seoul",
    "India Standard Time": "Asia/Kolkata",
    "GMT Standard Time": "Europe/London",
    "W. Europe Standard Time": "Europe/Berlin",
    "Central Europe Standard Time": "Europe/Budapest",
    "Romance Standard Time": "Europe/Paris",
    "Eastern Standard Time": "America/New_York",
    "Central Standard Time": "America/Chicago",
    "Mountain Standard Time": "America/Denver",
    "Pacific Standard Time": "America/Los_Angeles",
    "AUS Eastern Standard Time": "Australia/Sydney",
    "UTC": "UTC",
}


def detect_iana_timezone() -> str:
    """Best-effort detection of host IANA timezone."""
    env_tz = os.environ.get("TZ")
    if env_tz and "/" in env_tz:
        return env_tz.strip()
    if os.name == "nt":
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", "(Get-TimeZone).Id"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
                check=False,
            )
            win_id = (proc.stdout or "").strip()
            if win_id in WINDOWS_TZ_TO_IANA:
                return WINDOWS_TZ_TO_IANA[win_id]
        except Exception:
            pass
    else:
        tz_link = Path("/etc/localtime")
        if tz_link.is_symlink():
            target = str(tz_link.resolve())
            if "/zoneinfo/" in target:
                return target.split("/zoneinfo/", 1)[1]
    return "UTC"


def _posix_str(p: Path) -> str:
    return str(p).replace("\\", "/")


def _default_home_dir() -> Path:
    env_home = os.environ.get("EXTERNAL_TOOLS_HOME") or os.environ.get("API_WALLET_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".external-tools-manager").resolve()


def build_sidecar_configs(
    *,
    tz: str,
    daily_hour: int = 8,
    daily_minute: int = 30,
    weekly_day: int = 1,
    weekly_hour: int = 9,
    weekly_minute: int = 0,
    home_dir: Path | None = None,
    python_exe: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Return Antigravity sidecar.json dicts for daily pulse and weekly audit."""
    py = _posix_str(Path(python_exe or sys.executable).resolve())
    ctl = _posix_str(TOOLS_CTL_PATH)
    skill_md = _posix_str(SKILL_MD_PATH)
    state_dir = _posix_str(home_dir or _default_home_dir())

    base_grants = [
        f"read_file({skill_md})",
        f"read_file({state_dir})",
        f"write_file({state_dir})",
        f"command({py} {ctl} check)",
        f"command({py} {ctl} report)",
        f"command({py} {ctl} attribution)",
        f"command({py} {ctl} discover)",
        f"command({py} {ctl} validate)",
    ]
    weekly_grants = list(base_grants) + [
        f"command({py} {ctl} scan-local)",
        f"command({py} {ctl} index)",
    ]

    daily_prompt = (
        f"Run the external-tools-manager daily pulse: "
        f"(1) run `{py} {ctl} check --all --format json`; "
        f"(2) run `{py} {ctl} attribution --days 1 --format md`; "
        f"(3) run `{py} {ctl} discover --skip-env --format md` to spot any newly added MCPs; "
        f"(4) summarize balances, 24h spend, runway days, critical/warning alerts, and any stale manual wallets with their billing_url."
    )
    weekly_prompt = (
        f"Run the external-tools-manager weekly audit: "
        f"(1) run `{py} {ctl} check --all --format json`; "
        f"(2) run `{py} {ctl} report --days 7 --write-dashboard --format md`; "
        f"(3) run `{py} {ctl} scan-local --save --diff --format md` and `{py} {ctl} discover --format md` to update TOOL_INDEX.json and CAPABILITIES.md; "
        f"(4) run `{py} {ctl} validate`; "
        f"(5) highlight top spenders by consumer/MCP/venture, shared_unattributed blind spots, rotation/stale alerts, and a concise spend summary."
    )

    return {
        "external-tools-daily-pulse": {
            "builtin": "schedule",
            "args": [
                f"CRON_TZ={tz} {daily_minute} {daily_hour} * * *",
                "agentapi",
                "new-conversation",
                "--",
                daily_prompt,
            ],
            "restart_policy": "always",
            "display_name": "External Tools Daily Pulse",
            "description": f"Daily at {daily_hour:02d}:{daily_minute:02d} ({tz}): checks live wallet balances, 24h spend, runway alerts, and unregistered MCPs.",
            "agent_permissions": {
                "access_grants": base_grants,
            },
        },
        "external-tools-weekly-audit": {
            "builtin": "schedule",
            "args": [
                f"CRON_TZ={tz} {weekly_minute} {weekly_hour} * * {weekly_day}",
                "agentapi",
                "new-conversation",
                "--",
                weekly_prompt,
            ],
            "restart_policy": "always",
            "display_name": "External Tools & Capability Weekly Audit",
            "description": f"Weekly ({tz}): audits 7d spend attribution, key hygiene, local PC/Mac capability drift, and updates retrieval indexes.",
            "agent_permissions": {
                "access_grants": weekly_grants,
            },
        },
    }


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def cmd_render_sidecars(args: argparse.Namespace) -> int:
    tz = args.tz or detect_iana_timezone()
    out_root = Path(args.out_dir).expanduser().resolve() if args.out_dir else (Path.home() / ".gemini" / "config" / "sidecars")
    home_dir = Path(args.home).expanduser().resolve() if args.home else _default_home_dir()
    configs = build_sidecar_configs(
        tz=tz,
        daily_hour=args.daily_hour,
        daily_minute=args.daily_minute,
        weekly_day=args.weekly_day,
        weekly_hour=args.weekly_hour,
        weekly_minute=args.weekly_minute,
        home_dir=home_dir,
    )
    written: list[str] = []
    for sidecar_id, payload in configs.items():
        dest = out_root / sidecar_id / "sidecar.json"
        _write_text(dest, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
        written.append(str(dest))

    print(
        json.dumps(
            {
                "ok": True,
                "timezone": tz,
                "written": written,
                "display_names": [v["display_name"] for v in configs.values()],
                "note": "Sidecars are NOT auto-enabled. Enable them manually in the Antigravity Automations dashboard (sidecar://dashboard).",
            },
            indent=2,
        )
    )
    return 0


def cmd_render_watchdog(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else (_default_home_dir() / "schedules")
    out_dir.mkdir(parents=True, exist_ok=True)
    py_exe = str(Path(sys.executable).resolve())
    ctl_path = str(TOOLS_CTL_PATH)
    log_path = str((_default_home_dir() / "watchdog.log").resolve())

    # Windows hidden VBS shim: window style 0 = hidden, False = don't wait
    vbs_path = out_dir / "external_tools_watchdog.vbs"
    vbs_cmd = f'cmd /c ""{py_exe}" "{ctl_path}" check --all --quiet >> "{log_path}" 2>&1"'
    vbs_escaped = vbs_cmd.replace('"', '""')
    vbs_body = (
        'Set WshShell = CreateObject("WScript.Shell")\n'
        f'WshShell.Run "{vbs_escaped}", 0, False\n'
    )
    _write_text(vbs_path, vbs_body)

    ps1_path = out_dir / "register_watchdog.ps1"
    interval_mins = max(15, int(args.interval_hours) * 60)
    ps1_body = (
        "# Review and run this script in PowerShell to register the zero-token External Tools watchdog.\n"
        f'$taskName = "ExternalToolsManagerWatchdog"\n'
        f'$vbsPath = "{vbs_path}"\n'
        f'schtasks /Create /TN $taskName /TR "wscript.exe `"$vbsPath`"" /SC MINUTE /MO {interval_mins} /F\n'
    )
    _write_text(ps1_path, ps1_body)

    cron_line = f"0 */{args.interval_hours} * * * \"{py_exe}\" \"{ctl_path}\" check --all --quiet >> \"{log_path}\" 2>&1"
    hermes_cmd = f'hermes cron add "0 */{args.interval_hours} * * *" --script --no-agent "{py_exe} {ctl_path} check --all --quiet"'

    print(
        json.dumps(
            {
                "ok": True,
                "vbs_shim": str(vbs_path),
                "register_ps1": str(ps1_path),
                "posix_cron": cron_line,
                "hermes_cron": hermes_cmd,
                "note": "Watchdog files generated only (not registered in Task Scheduler).",
            },
            indent=2,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="schedule_helper", description="Generate sidecar & OS watchdog schedules for external-tools-manager")
    sub = p.add_subparsers(dest="command", required=True)

    sp_sc = sub.add_parser("render-sidecars", help="Write Antigravity daily & weekly sidecar.json files")
    sp_sc.add_argument("--tz", default=None, help="IANA timezone (e.g. UTC). Defaults to the host zone, or UTC if it cannot be detected.")
    sp_sc.add_argument("--daily-hour", type=int, default=8)
    sp_sc.add_argument("--daily-minute", type=int, default=30)
    sp_sc.add_argument("--weekly-day", type=int, default=1)
    sp_sc.add_argument("--weekly-hour", type=int, default=9)
    sp_sc.add_argument("--weekly-minute", type=int, default=0)
    sp_sc.add_argument("--home", default=None, help="Override EXTERNAL_TOOLS_HOME used in permission grants")
    sp_sc.add_argument("--out-dir", default=None, help="Directory to write <sidecar-id>/sidecar.json")
    sp_sc.set_defaults(func=cmd_render_sidecars)

    sp_wd = sub.add_parser("render-watchdog", help="Generate zero-token VBS shim + cron snippets")
    sp_wd.add_argument("--interval-hours", type=int, default=4)
    sp_wd.add_argument("--out-dir", default=None)
    sp_wd.set_defaults(func=cmd_render_watchdog)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
