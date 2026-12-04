# Scheduling & Check-In Playbooks

`external-tools-manager` uses a **3-tier scheduling architecture** so routine balance checks cost zero LLM tokens while deeper spend audits, unregistered-key discovery, and local tool drift scans run automatically.

## Tier 1: Zero-Token Watchdog (Every 4–6 Hours)

Runs `tools_ctl.py check --all --quiet` directly via OS scheduling with **no LLM invocation**:
- Exits `0` silently when all wallets are healthy.
- Logs alerts and exits `1` (warning/stale) or `2` (critical: low balance, <=3d runway, runaway spend spike `>2.5x` 7d avg, monthly budget exceeded).

Generate artifacts (never auto-registered):
```powershell
python "~/.agents/skills/external-tools-manager\scripts\schedule_helper.py" render-watchdog --interval-hours 4
```
Outputs in `$EXTERNAL_TOOLS_HOME\schedules\`:
- `external_tools_watchdog.vbs`: Hidden `wscript.exe` shim (`WshShell.Run ..., 0, False`) so Windows Task Scheduler never pops a console window or steals focus.
- `register_watchdog.ps1`: Explicit `schtasks /Create` command (`ExternalToolsManagerWatchdog`) for the user to inspect and run.
- Plus copy-pasteable `cron` and `hermes cron --script --no-agent` commands for macOS/Linux/Hermes.

---

## Tier 2: Daily Morning Pulse (Antigravity Scheduled Sidecar)

Runs once per morning (default `08:30` local IANA timezone) in a fresh Antigravity conversation:
1. `tools_ctl.py check --all --format json`
2. `tools_ctl.py attribution --days 1 --format md`
3. `tools_ctl.py discover --skip-env --format md` (catches newly added MCPs in `mcp_config.json`)
4. Summarizes balances, 24h spend, runway days, active alerts, and stale manual wallets with their `billing_url`.

---

## Tier 3: Weekly Spend, Attribution & Local Capability Audit (Antigravity Sidecar)

Runs once per week (default Monday `09:00` local IANA timezone):
1. `tools_ctl.py check --all --format json`
2. `tools_ctl.py report --days 7 --write-dashboard --format md`
3. `tools_ctl.py scan-local --save --diff --format md` + `tools_ctl.py discover --format md` (keeps `TOOL_INDEX.json`, `RAG_CHUNKS.jsonl`, and `CAPABILITIES.md` current)
4. `tools_ctl.py validate` (verifies git-repo exclusion, `.gitignore` shields, `vault:` key integrity, and zero raw secrets)
5. Outputs a concise **Money Rollup** summary ready to feed Chief's `Weekly Digest` (`MONEY.md`).

### Generating Sidecars Safely

```powershell
python "~/.agents/skills/external-tools-manager\scripts\schedule_helper.py" render-sidecars
```
Rules aligned with Antigravity's `automation` skill:
- Uses `CRON_TZ=<IANA zone>`, `"builtin": "schedule"`, `"restart_policy": "always"`, and `"--"` before the prompt.
- Uses **narrow, explicit `access_grants`** (exact script paths and `$EXTERNAL_TOOLS_HOME` — never `command(*)`, `read_file(*)`, or `write_file(*)`).
- **Never modifies `user_config.json`** and never auto-enables sidecars. Direct the user to `[Open Automations Dashboard](sidecar://dashboard)` and offer a one-time test run.
