# External Tools & Capability Manager

**One unified agent meta-skill** for **Antigravity**, **Claude Code**, and **Codex**. It indexes every skill, routing rule, local PC/Mac program, MCP server, API/aggregator, billing wallet, data directory, and sign-in pointer, and keeps raw secrets locked outside every Git repository. The `SessionStart` hook installer covers **Antigravity** and **Claude Code**. **Codex** runs the same skill from `~/.agents/skills`.

- **Zero third-party Python dependencies** (pure Python 3.8+ standard library)
- **Cross-platform** (Windows, macOS, Linux)
- **Two-Zone Security** (zero secrets in agent-readable indexes; never initializes inside a Git repo)
- **Licensed under the MIT + NO CLAUDE License (MITNC-1.0)** — see [LICENSE](./LICENSE)

---

## Quickest Install: Copy-Paste Agentic Setup Prompt

Don't run commands manually. Paste this prompt into **Antigravity**, **Claude Code**, or **Codex** and let the agent clone, bootstrap, and verify the install (also available in [INSTALL_PROMPT.md](./INSTALL_PROMPT.md)). `install-hook` wires the `SessionStart` hook for Antigravity, Claude Code, or both. Codex uses the skill after it is cloned into `~/.agents/skills`.

```text
Install and set up `external-tools-manager` from https://github.com/edsmashd/external-tools-manager on my machine:
1. Clone https://github.com/edsmashd/external-tools-manager.git into my skills folder (`~/.agents/skills/external-tools-manager` and/or `~/.claude/skills/external-tools-manager`), then read `SKILL.md`.
2. Run `python scripts/tools_ctl.py bootstrap --probe-local-services --install-hook --target <antigravity|claude|both> --format json` behind the scenes.
3. Run `python scripts/tools_ctl.py validate` and confirm `ok: true` with zero errors.
4. Run `python scripts/tools_ctl.py scan-skills --save --audit-overlaps` and summarize:
   - What free local tools, skills, and unregistered MCP/env-var names were found (never print secret values)
   - Any overlapping skill triggers worth disambiguating
   - Next optional steps (adding API keys/wallets to the vault, registering key directories/sign-ins, or reviewing Scheduled Automations -- never auto-enable automations without asking).
```

### Manual Clone (Optional)

```bash
# Antigravity and Codex load the skill from here
git clone https://github.com/edsmashd/external-tools-manager.git ~/.agents/skills/external-tools-manager

# Claude Code
git clone https://github.com/edsmashd/external-tools-manager.git ~/.claude/skills/external-tools-manager
```

`install-hook --target antigravity|claude|both` is separate from the clone. It installs the `SessionStart` hook for Antigravity and Claude Code. Codex has no hook target.

---

## What Problem This Solves

1. **Agents forget what is already installed on your machine.** They burn paid API credits when you already have free local FFmpeg, Blender, Unreal Engine 5, Ollama, LM Studio, ComfyUI, `gh`, Docker, or Pandoc ready on disk.
2. **Skill libraries silently drift and collide.** As you collect 20 to 60+ skills, agents miss capabilities, trigger the wrong overlapping skill, or pay a heavy prompt tax.
3. **API keys, wallets, directories, and sign-ins get scattered.** Secrets accidentally land in repo `.env` files, and nobody knows which MCP, agent, or venture is burning through which aggregator balance.

---

## Architecture: Two-Zone Home + Tier-0 `SessionStart` Hook

All state lives in `~/.external-tools-manager/` (`%USERPROFILE%\.external-tools-manager\` on Windows), mechanically verified to sit **outside every `.git` directory**:

| Layer | Files | Purpose |
|---|---|---|
| **Zone B (Owner-Locked Vault)** | `vault/secrets.env` (`icacls` / `0600`) | Raw API keys & tokens. Never indexed, never printed, never copied into repos; injected ephemerally via `vault-exec`. |
| **Zone A (Tier-0 Session Map)** | `SESSION_MAP.md` (~3-6 KB) | Ultra-compact routing map. On Antigravity and Claude Code the bundled hook injects it once at `SessionStart` (plus a dynamic workspace `.agents/skills/` overlay in memory). Codex reads the same files by running the skill. |
| **Zone A (Tier-1 Deep Index)** | `TOOL_INDEX.json`, `RAG_CHUNKS.jsonl`, `CAPABILITIES.md`, `registry.json` | Full Schema v4 catalog across 7 entity types (`skill`, `local_tool`, `mcp_server`, `api`, `wallet`, `directory`, `account`) + aggregator `sub_catalog` entries. |
| **Zone A (Spend & Alerts)** | `snapshots.jsonl`, `spend_events.jsonl`, `alerts.jsonl`, `DASHBOARD.md` | 7-day rolling burn rate (ignoring top-up jumps), runway days, runaway spend spike alerts (`>2.5x`), and per-consumer/venture attribution. |

---

## 10 Capabilities Built In

1. **Save Keys, Directories & Sign-Ins (`vault-set`, `vault-exec`, `add-directory`, `add-account`)** without ever putting secrets inside a repo.
2. **Wallets, APIs, Aggregators & MCPs (`add-wallet`, `add-api`, `add-consumer`, `add-capability`)** with `good_for` / `not_for` summaries and sub-model catalogs.
3. **Local PC/Mac & Env Discovery (`scan-local`, `discover`)** probing 36+ creative/AI/dev tools (Blender, UE5, FFmpeg, OBS, Ollama, LM Studio, ComfyUI `/system_stats` only, Docker, `gh`, cloud CLIs) plus `mcp_config.json` and env-var **names** (never values).
4. **Unified Search & RAG (`search`, `CAPABILITIES.md`, `TOOL_INDEX.json`, `RAG_CHUNKS.jsonl`)** with `--free-only`, `--paid-only`, `--has-mcp`, `--local-only`, `--type skill`, and `--tag`.
5. **13 read-only billing adapters (`check`)** registered in `scripts/adapters.py` `ADAPTER_REGISTRY`: OpenRouter, OpenRouter per-key, DeepSeek, ElevenLabs, OpenAI org spend, Anthropic admin spend, Moonshot, generic HTTP JSON, EVM native, EVM ERC-20, Solana, local ledger, and manual. xAI, Fal.ai, Stripe, Cloudflare, Neon, Vercel, and GitHub have no dedicated adapter. Track them with `http_json` when they expose a JSON balance or spend endpoint, or with `manual` and `record` when they do not.
6. **Spend Attribution & Blind-Spot Audits (`attribution`, `report`)** highlighting shared unattributed keys.
7. **Manual Balance & Top-Up Recording (`record`)** with stale-check alerts.
8. **Scheduled Watchdogs & Automations (`schedule_helper.py`)** generating Antigravity sidecar configs and hidden OS watchdog shims (never auto-enabled).
9. **Cross-Agent Skill Indexer & Routing Rules (`scan-skills`, `add-routing-rule`)** parsing `SKILL.md` frontmatter across workspace, global, and enabled plugin roots, clustering by domain, detecting trigger overlaps, and pinning custom disambiguation/combo rules into `SESSION_MAP.md`.
10. **One-Shot Bootstrap & `SessionStart` Hook (`bootstrap`, `install-hook`)** for Antigravity (lightweight global plugin) and Claude Code (`~/.claude/settings.json` non-destructive merge), with a stat-only freshness check and a pre-injection secret guard. Codex uses the skill; it is not a hook target.

---

## Companion Skill: Consolidate Skillz (Zero-Bloat Workflow Loop)

`external-tools-manager` handles **runtime discovery, secrets, wallets, and Turn-0 memory**, while companion skill [**Consolidate Skillz**](https://github.com/edsmashd/consolidate-skillz) handles **build-time skill & repo refactoring**. Keeping them separate avoids prompt bloat while giving you a clean automated loop:

1. **Detect bloat & overlaps:** `external-tools-manager` (`scan-skills --save --audit-overlaps`) spots trigger collisions and bloated skill stacks.
2. **Refactor & clean up:** Hand off to `consolidate-skillz` (`https://github.com/edsmashd/consolidate-skillz`) to decompile, convert enforceable rules into code/CI, prove via blinded ablation, and remove superseded skills.
3. **Auto-refresh Turn 0:** On the next Antigravity or Claude Code chat, the `SessionStart` hook detects updated `SKILL.md` timestamps and refreshes `SESSION_MAP.md`. Codex picks up that file the next time the skill reads it.

---

## Privacy & Verification Guarantees

- **Strict Secret Guard (`assert_no_secrets`):** Every write to Zone A and every `SessionStart` hook emission is scanned against common key/token/PEM patterns before output.
- **ComfyUI / Local Privacy:** Local probing inspects only executable paths and optional `/system_stats`; it never reads prompts, workflows, or generated images.
- **Verified Test Suite:** Run `python -m unittest discover -s tests -v` from the repo root (isolated temp fixtures, never touches live `~/.external-tools-manager/`).

## License

This repository is licensed under the MIT + NO CLAUDE License (MITNC-1.0) — see [LICENSE](./LICENSE).
