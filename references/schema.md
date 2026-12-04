# Data Schemas & Two-Zone Security Layout (Schema v4)

All state lives in **one unified, machine-local directory** outside the skill folder and outside every Git repository: `$EXTERNAL_TOOLS_HOME` (default: `~/.external-tools-manager/` on macOS/Linux, `%USERPROFILE%\.external-tools-manager\` on Windows).

```text
~/.external-tools-manager/
├── .gitignore             # Defensive `*` shield -- never commit
├── vault/                 # ZONE B: Owner-only secret storage (never indexed or printed)
│   ├── .gitignore         # Defensive `*` shield
│   └── secrets.env        # Locked via icacls (Windows) / chmod 0600 (POSIX)
├── registry.json          # ZONE A: Schema v4 (wallets, apis, consumers, local_tools, directories, accounts, skills, routing_rules)
├── snapshots.jsonl        # ZONE A: Append-only balance & spend readings
├── spend_events.jsonl     # ZONE A: Append-only per-consumer / per-model attribution events
├── alerts.jsonl           # ZONE A: Append-only threshold & staleness alerts
├── SESSION_MAP.md         # ZONE A: Compact Tier-0 map (~3-6 KB) auto-injected at SessionStart
├── DASHBOARD.md           # ZONE A: Auto-generated balance & spend overview
├── TOOL_INDEX.json        # ZONE A: Machine-readable capability index (incl. skills[])
├── RAG_CHUNKS.jsonl       # ZONE A: Self-contained chunks for vector/BM25/RAG retrieval
└── CAPABILITIES.md        # ZONE A: Full scannable cheat sheet across skills, tools, directories & sign-ins
```

## 1. Two-Zone Firewall & `secret_ref` Grammar

- **Zone B (`vault/secrets.env`):** Stores raw API keys, tokens, and credentials under owner-only permissions. Managed strictly via `tools_ctl.py vault-set`, `vault-list`, `vault-delete`, and `vault-exec`.
- **Never-In-A-Repo Guard:** `tools_ctl.py` walks all ancestor directories of `$EXTERNAL_TOOLS_HOME` and refuses `init`, `save_registry`, `vault-set`, and `vault-exec` if any `.git` directory exists above it.
- **Zone A (`registry.json`, `SESSION_MAP.md` & indexes):** Contains **zero raw secrets**. Every `secret_ref` must start with one of seven prefixes:

| Prefix | Meaning | Automated Adapter Support |
|---|---|---|
| `vault:KEY_NAME` | Stored in `$EXTERNAL_TOOLS_HOME/vault/secrets.env` (Recommended) | Yes |
| `env:VAR_NAME` | Process environment variable name | Yes |
| `file:PATH#VAR_NAME` | Key name inside an external `.env` file | Yes |
| `public:ADDRESS` | Public blockchain wallet address (`0x...` or Solana pubkey) | Yes (read-only RPC) |
| `keychain:ITEM` | OS Keychain / Credential Manager pointer | Manual/External |
| `1password:ITEM` | 1Password reference pointer | Manual/External |
| `manual:dashboard` | Managed manually via provider billing portal | Manual check-in |

---

## 2. `registry.json` (Schema v4)

Top-level keys: `schema_version` (`4`), `updated_at`, `host_profile`, `wallets`, `apis`, `consumers`, `local_tools`, `directories`, `accounts`, `skills`, `routing_rules`.

Existing Schema v3 registries are auto-upgraded seamlessly in memory by `load_registry()` with `skills: []` and `routing_rules: {...}` without breaking existing data or vault keys.

### Common Capability Fields
- `good_for` (`str`): 1-2 sentence summary of what this tool/directory/account/wallet excels at.
- `not_for` (`str`): Optional boundary or anti-pattern.
- `best_for_tags` (`list[str]`): Normalized lowercase tags.
- `cost_tier` (`str`): `free_local` | `free_cloud` | `freemium` | `paid_prepaid` | `paid_payg` | `subscription` | `onchain`.
- `access_interfaces` (`list[str]`): `cli`, `python_sdk`, `node_sdk`, `rest_api`, `mcp`, `local_http`, `gui`, `filesystem`, `billing_account`, `skill_md`, or auth methods.
- `sub_catalog` (`list[SubCapability]`): Routed models, apps, or sub-tools (`name`, `modality`, `good_for`, `cost_note`, `tags`).

### `Skill` (`skills[]`) & `RoutingRules` (`routing_rules{}`)
- **`skills[]`:** `id`, `name`, `description`, `domain` (`video_and_audio` | `3d_and_worlds` | `engineering_and_code` | `writing_and_growth` | `research_and_thinking` | `workspace_and_google` | `automation_and_ops` | `other`), `source_root`, `source_kind` (`workspace` | `global_agents` | `global_gemini` | `plugin` | `global_claude`), `skill_path`, `plugin_name`, `linked_tools` (`list[str]`), `best_for_tags`, `disable_slash_command`, `status`, `mtime`.
- **`routing_rules{}`:**
  - `pinned_principles` (`list[str]`): High-priority routing/cost rules injected at the top of `SESSION_MAP.md`.
  - `disambiguations` (`list[dict]`): `{id, when, prefer: [skills], avoid: [skills], note}`.
  - `combos` (`list[dict]`): `{id, when, sequence: [skills], note}`.
  - `ignored_skills` (`list[str]`): Skill names excluded from scanning and `SESSION_MAP.md`.

### `Directory`, `Account`, `Wallet`, `ApiEntry`, `Consumer`, `LocalTool`
- **`directories[]`:** `id`, `name`, `path` (absolute local folder path), `purpose`, `access_mode` (`read_write` | `read_only` | `append_only` | `hands_off_private`), `linked_tools`, `good_for`, `not_for`, `best_for_tags`, `notes`, `status`.
- **`accounts[]`:** `id`, `name`, `service`, `login_url`, `auth_method`, `account_identifier`, `browser_profile`, `cli_check_cmd`, `secret_ref`, `wallet_id`, `api_ids`, `cost_tier`, `access_interfaces`, `good_for`, `not_for`, `best_for_tags`, `notes`, `status`.
- **`wallets[]`:** `id`, `name`, `provider`, `kind`, `currency`, `adapter`, `secret_ref`, `billing_url`, `venture`, thresholds (`low_balance_warn/crit`, `daily_spend_warn/crit`, `monthly_budget`, `stale_days`), `auto_reload_trigger/amount`, `check_config`.
- **`apis[]`:** `id`, `name`, `provider`, `wallet_id`, `category`, `secret_ref`, `key_last4`, `base_url`, `adapter`, `check_config`, `key_limit`, `billing_model`, `consumers`, `linked_skill`, `rotation_due`.
- **`consumers[]`:** `id`, `name`, `kind` (`mcp_server` | `agent` | `app` | `workflow_n8n` | `scheduled_task` | `cli_tool` | `human`), `venture`, `location`, `api_ids`, `attribution_method`, `linked_skill`.
- **`local_tools[]`:** `id`, `name`, `category`, `executable_path`, `version`, `local_api_url`, `mcp_server_id`, `linked_skill`, `cost_tier`, `access_interfaces`, `sub_catalog`.

---

## 3. Retrieval Artifacts (`SESSION_MAP.md`, `TOOL_INDEX.json`, `RAG_CHUNKS.jsonl`)

- **`SESSION_MAP.md`:** Tier-0 compact map (~3-6 KB target, hard-capped) injected at `SessionStart` via the hook plugin. Summarizes host GPU/OS, pinned routing rules, disambiguations, combos, domain-grouped skills (compressing large plugin suites), free local tools, MCPs, paid APIs/wallets, directories, and accounts.
- **`TOOL_INDEX.json`:** Unified `items[]` across `local_tool`, `mcp_server`, `api`, `wallet`, `directory`, `account`, and `skill` with boolean facets (`costs_money`, `has_mcp`, `has_api`, `is_local`) and `summary_facets`.
- **`RAG_CHUNKS.jsonl`:** One chunk per top-level item (`chunk:<uid>`) plus one chunk per `sub_catalog` capability (`chunk:<uid>:sub:<slug>`). Never contains raw secrets.
