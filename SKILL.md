---
name: external-tools-manager
description: >-
  Unified External Tools & Capability Manager: single secure machine-local home
  (~/.external-tools-manager, strictly outside all Git repos) storing every installed skill,
  custom routing rule, external tool, data directory, sign-in/account pointer, API key
  (in owner-locked vault/secrets.env), aggregator, wallet, MCP server, and local PC/Mac
  software (Blender, FFmpeg, Ollama, ComfyUI, UE5) in a unified index plus a compact
  Turn-0 SESSION_MAP.md. Antigravity and Claude Code inject that map at SessionStart;
  Codex runs this skill directly. Use whenever setting up or
  bootstrapping a machine; adding a skill, tool, directory, account/login, API key, wallet,
  aggregator, or MCP; auditing overlapping skills or editing routing rules; asking "what
  tools/skills do we have" or "which tool is free vs paid"; checking balances/runway or
  "who is spending what"; or setting up Scheduled Automations and watchdogs.
---

# External Tools & Capability Manager

Single source of truth for **every skill, routing rule, local PC/Mac program, MCP server, API/aggregator, wallet, data directory, and sign-in/account pointer** -- kept in **one secure machine-local environment that never ends up in a Git repo**. On Antigravity and Claude Code, a lightweight **`SessionStart` hook** pins `SESSION_MAP.md` into session memory. Codex runs this skill directly and has no hook target.

**Canonical Home (`$EXTERNAL_TOOLS_HOME`):** `~/.external-tools-manager/` on macOS/Linux (`%USERPROFILE%\.external-tools-manager\` on Windows). The agent auto-initializes this home behind the scenes on first use.

## Two-Zone Security Architecture (Non-Negotiable)

| Zone | Path | Purpose | Security Rule |
|---|---|---|---|
| **Zone A (Agent-Readable Index)** | `SESSION_MAP.md`, `CAPABILITIES.md`, `TOOL_INDEX.json`, `RAG_CHUNKS.jsonl`, `registry.json`, `DASHBOARD.md`, `*.jsonl` | Compact Turn-0 skill/tool map, capability metadata, directories, account pointers (`login_url`, `browser_profile`, `cli_check_cmd`), `good_for` summaries, wallet balances & attribution | **Zero raw secrets ever.** Mechanically blocked by `assert_no_secrets` before every write and re-checked before `SessionStart` injection |
| **Zone B (Owner-Locked Vault)** | `vault/secrets.env` | Raw API keys, tokens, credentials | **Never indexed, never printed, never inside a repo.** Locked with owner-only ACLs (`icacls` / `0600`), referenced via `vault:<KEY_NAME>`, injected ephemerally via `vault-exec` |

**Never-In-A-Repo Guard:** [tools_ctl.py](./scripts/tools_ctl.py) and [vault.py](./scripts/vault.py) walk all parent folders and **refuse to initialize, save, or store secrets inside any Git repository**, plus write `.gitignore` (`*`) shields in both `$EXTERNAL_TOOLS_HOME` and `vault/`.

**Agent-Native UX & Auto-Bootstrap (Mandatory):**
1. **One-Shot Auto-Bootstrap on First Use:** If `$EXTERNAL_TOOLS_HOME/registry.json` does not exist (or lacks Schema v4 `skills[]`), immediately run behind the scenes:
   `python scripts/tools_ctl.py bootstrap --probe-local-services --install-hook --target antigravity`
   (pass `--target both` if `~/.claude` exists too) before answering -- never ask the user to run terminal setup commands.
2. **Zero Terminal Homework & Zero Internal Jargon:** Always execute `tools_ctl.py` and `schedule_helper.py` yourself behind the scenes; never ask the user to type script commands manually, and refer to scheduled tasks simply as **Scheduled Automations** (never expose internal terms like `sidecar.json` to the user).

**Other Standing Rules:**
1. **Auto-Capture Everything New:** Whenever a new skill, tool, directory, sign-in, API key, wallet, aggregator, or MCP is introduced, save it immediately into `$EXTERNAL_TOOLS_HOME` so the next `SESSION_MAP.md` stays accurate.
2. **Always Capture Capability Context (`good_for` + `sub_catalog`):** Summarize what each item is good for, what it is not for, cost tier (`free_local` vs paid), and interfaces. Populate `sub_catalog` (`add-capability`) for aggregators and gateways.
3. **ComfyUI Privacy:** `scan-local` may record ComfyUI's path or `/system_stats`, but **MUST NEVER** read ComfyUI prompts, workflows, input/output folders, or images.
4. **Human Confirmation on Automations & Funding:** Never auto-enable Scheduled Automations (`user_config.json`), register OS tasks, or execute wallet top-ups without user confirmation.

---

## 10-Mode Router

| Trigger / Intent | Mode | Primary Commands |
|---|---|---|
| User gives/gets a new API key, secret, directory, or sign-in | **1. Save Keys, Directories & Sign-Ins** | `vault-set`, `add-directory`, `add-account`, `vault-exec` |
| User adds a new wallet, API, aggregator, or MCP | **2. Auto-Capture & Context Enrich** | `add-wallet` / `add-api` / `add-consumer` + `add-capability` |
| "What's installed on my PC/Mac?" / catch unregistered keys/MCPs | **3. Local & Env Discovery** | `scan-local --save --probe-local-services` + `discover` |
| "What tools/skills/dirs/logins do we have for X?" / RAG lookup | **4. Unified Capability & RAG Retrieval** | `search "<query>"` or read `SESSION_MAP.md` / `CAPABILITIES.md` / `TOOL_INDEX.json` / `RAG_CHUNKS.jsonl` |
| Check balances, burn rate, runway, or runaway spend | **5. Live Balance & Spend Check-In** | `check --all` |
| "Who's spending what?" / shared-key audit | **6. Spend Attribution & Hygiene** | `attribution --days 7` + `report` |
| Record manual dashboard balance or top-up | **7. Manual Balance Recording** | `record --wallet <id> --balance <n>` |
| Set up recurring check-ins, pulses, or watchdogs | **8. Schedule Watchdogs & Audits** | [schedule_helper.py](./scripts/schedule_helper.py) `render-sidecars` / `render-watchdog` |
| Scan skills, audit overlapping triggers, or pin routing rules | **9. Unified Skill Index & Routing Rules** | `scan-skills --save --audit-overlaps`, `add-routing-rule`, `list skills` |
| First-run setup or install/remove `SessionStart` memory hook | **10. One-Shot Bootstrap & Session Hook** | `bootstrap --probe-local-services --install-hook`, `install-hook` |

---

## Mode Playbooks

### Mode 1: Save Keys, Directories & Sign-Ins in the Single Secure Home
Never scatter secrets into workspace `.env` files inside Git repos. Keep everything in `$EXTERNAL_TOOLS_HOME`:
- **Store a secret safely in Zone B:** `python scripts/tools_ctl.py vault-set --name OPENROUTER_API_KEY --from-stdin` (or `--from-env VAR` / `--value-file PATH`). Reference it in Zone A with `--secret-ref vault:OPENROUTER_API_KEY`.
- **Run a command with vault secrets without copying them into a repo:**
  `python scripts/tools_ctl.py vault-exec --keys OPENROUTER_API_KEY,EXAMPLE_MEDIA_API_KEY -- python script.py`
- **Save an important data/project/tool directory:**
  `python scripts/tools_ctl.py add-directory --id <id> --name "<Name>" --path "<abs_path>" --purpose "<what lives here>" --access-mode read_write --linked-tools <ids> --tags <tags>`
- **Save a sign-in / account pointer (never a raw password in Zone A):**
  `python scripts/tools_ctl.py add-account --id <id> --name "<Name>" --service "<Service>" --login-url "<url>" --auth-method <api_key|oauth|browser_profile|cli_login|sso_google> --account-identifier "<email/org>" --browser-profile "<profile>" --cli-check-cmd "<cmd>" --secret-ref vault:<KEY> --good-for "<summary>"`

### Mode 2: Auto-Capture Wallets, APIs, Aggregators & MCPs
1. Ensure its billing **Wallet** exists (`add-wallet`). Use `--adapter manual --billing-url <url>` if no balance API exists.
2. Register the **API / Aggregator** (`add-api`) linked to `--wallet-id`, `--secret-ref vault:<KEY>` (or `env:<VAR>`), `--good-for`, `--not-for`, `--tags`, `--cost-tier`, and `--interfaces`.
3. Register or link the **Consumer / MCP** (`add-consumer` or `link`) with `--kind`, `--venture`, and `--attribution-method` (`dedicated_key` preferred).
4. Populate routed models/tools inside aggregators/gateways using `add-capability`, then run `check --wallet <id>` and `validate`.

### Mode 3: Discover Local PC/Mac Tools & Unregistered Keys/MCPs
1. `python scripts/tools_ctl.py scan-local --save --diff --probe-local-services`: Inventories downloaded software (`blender`, `ffmpeg`, `ollama` + downloaded models, `comfyui` stats only, `unreal-engine`, `yt-dlp`, `gh`, `docker`, cloud CLIs), GPU/OS, linked skills, and MCP servers -- marking `free_local` vs paid.
2. `python scripts/tools_ctl.py discover`: Scans `mcp_config.json` server names and env-var **names** (never reading secret values) to spot unregistered MCPs or API keys.

### Mode 4: Agent & RAG Retrieval ("What Skills / Tools / Logins Do We Have?")
- **Turn-0 awareness:** On Antigravity and Claude Code, `SESSION_MAP.md` is injected at `SessionStart` by the installed hook (with workspace `.agents/skills/` overlaid dynamically in memory). Codex runs this skill directly; `install-hook` has no Codex target.
- **CLI search:** `python scripts/tools_ctl.py search "<need>" [--type local_tool|mcp_server|api|wallet|directory|account|skill] [--free-only | --paid-only | --has-mcp | --has-api | --local-only | --tag <tag>]`
- **Deep files:** Read `$EXTERNAL_TOOLS_HOME/CAPABILITIES.md`, `$EXTERNAL_TOOLS_HOME/TOOL_INDEX.json`, or `$EXTERNAL_TOOLS_HOME/RAG_CHUNKS.jsonl`.

### Mode 5-8: Check-Ins, Attribution, Manual Records & Scheduling
- **Live check-in:** `python scripts/tools_ctl.py check --all --format json` (computes 7d rolling burn ignoring top-up jumps, runway days, auto-reload detection, runaway spikes `>2.5x`, low-balance/monthly-budget/stale-manual alerts; exits `0` OK, `1` warn, `2` crit).
- **Who's spending what:** `python scripts/tools_ctl.py attribution --days 7` / `report --days 7 --write-dashboard` (surfaces spend by consumer/MCP/venture/provider + `shared_unattributed` blind spots).
- **Manual portal update:** `python scripts/tools_ctl.py record --wallet <id> --balance <n> --spend-mtd <n> --note "..."`.
- **Schedule recurring check-ins:** `python scripts/schedule_helper.py render-watchdog --interval-hours 4` (Tier 1 zero-token hidden VBS/cron) and `render-sidecars` (Tier 2 Daily Pulse + Tier 3 Weekly Audit sidecars; point user to `[Open Automations Dashboard](sidecar://dashboard)`).

### Mode 9: Unified Skill Index, Overlap Audit & Custom Routing Rules
- **Scan & cluster all skills:** `python scripts/tools_ctl.py scan-skills --save --audit-overlaps` (parses `SKILL.md` frontmatter across workspace, `~/.agents/skills`, `~/.gemini/config/skills`, enabled plugins, and `~/.claude/skills`; skips disabled plugins; links tools; surfaces overlapping triggers).
- **Consolidation handoff (zero bloat):** When `--audit-overlaps` surfaces heavy trigger overlap or bloated skill stacks, hand off refactoring/pruning to companion skill `consolidate-skillz` (`https://github.com/edsmashd/consolidate-skillz`). Once its Step 7 cleanup finishes, the Antigravity or Claude Code `SessionStart` hook detects the changed `SKILL.md` timestamps and refreshes `SESSION_MAP.md` on the next chat. Codex reads the updated map the next time this skill runs.
- **Pin custom routing rules into `SESSION_MAP.md`:**
  - `add-routing-rule --kind principle --text "Always check local FFmpeg/ComfyUI before paid media APIs"`
  - `add-routing-rule --kind disambiguation --id media-route --when "generate product launch video" --prefer "example-video-skill,example-audio-skill" --avoid "generic-video" --note "Prefer the local edit pipeline"`
  - `add-routing-rule --kind combo --id x-launch --when "publish thread on X" --sequence "example-draft,example-publish" --note "Draft loads first"`
  - `add-routing-rule --kind ignore --text "example-deprecated-skill"`

### Mode 10: One-Shot Bootstrap & Session-Start Memory Hook
- **Full bootstrap:** `python scripts/tools_ctl.py bootstrap --probe-local-services --install-hook --target antigravity` (supports `--target antigravity|claude|both`).
- **Manage hook alone:** `python scripts/tools_ctl.py install-hook --target antigravity` (installs lightweight global plugin at `~/.gemini/config/plugins/external-tools-session-map/`) or `--target claude` (merges cleanly into `~/.claude/settings.json`), or `--target both`, or `--uninstall` to remove cleanly. Codex can use the skill from `~/.agents/skills`. The hook installer does not write a Codex hook.

---

## Verification & References

- Run `python scripts/tools_ctl.py validate` after every edit to verify: `$EXTERNAL_TOOLS_HOME` is outside all Git repos, `.gitignore` shields exist, all `vault:` pointers resolve in `vault/secrets.env`, foreign keys match, `SESSION_MAP.md` is lean, and **zero raw secrets** leaked into Zone A.
- Check vault location & repo safety anytime: `python scripts/tools_ctl.py vault-path` and `vault-list`.
- Schemas & Two-Zone layout (Schema v4): [references/schema.md](./references/schema.md)
- Session map & `SessionStart` hooks: [references/session-map-and-hooks.md](./references/session-map-and-hooks.md)
- Provider adapters, `vault-exec` & attribution hygiene: [references/provider-adapters.md](./references/provider-adapters.md)
- Scheduling & watchdog playbooks: [references/scheduling-playbooks.md](./references/scheduling-playbooks.md)
