# Provider Adapters, Vault Resolution & Attribution Hygiene

## 1. Built-In Adapters (`scripts/adapters.py`)

All adapters resolve `secret_ref` cleanly across `vault:KEY_NAME` (from `$EXTERNAL_TOOLS_HOME/vault/secrets.env`), `env:VAR_NAME`, or `file:PATH#VAR_NAME`, and sanitize any error strings before output.

| Adapter | Scope | Auth / Pointer | Endpoint / Source | Notes |
|---|---|---|---|---|
| `openrouter` | Wallet pool | `vault:OPENROUTER_API_KEY` | `GET https://openrouter.ai/api/v1/credits` | Returns `total_credits - total_usage` & `total_usage` |
| `openrouter_key` | Per-key API | `vault:OPENROUTER_KEY_<NAME>` | `GET https://openrouter.ai/api/v1/auth/key` | Exact `usage_daily`, `usage_weekly`, `usage_monthly`, `limit_remaining` |
| `deepseek` | Wallet pool | `vault:DEEPSEEK_API_KEY` | `GET https://api.deepseek.com/user/balance` | Returns `total_balance`, `granted_balance`, `topped_up_balance` |
| `elevenlabs` | Quota pool | `vault:ELEVENLABS_API_KEY` | `GET https://api.elevenlabs.io/v1/user/subscription` | Returns remaining chars (`CHARS`) & MTD character usage |
| `openai_org` | Org spend | `vault:OPENAI_ADMIN_KEY` | `GET https://api.openai.com/v1/organization/costs` | Admin key required; returns 24h/7d/MTD + `by_project` |
| `anthropic_admin` | Org spend | `vault:ANTHROPIC_ADMIN_KEY` | `GET https://api.anthropic.com/v1/organizations/cost_report` | Admin key required; returns 24h/7d/MTD + `by_workspace` |
| `moonshot` | Wallet pool | `vault:MOONSHOT_API_KEY` | `GET https://api.moonshot.ai/v1/users/me/balance` | Returns `available_balance`, `cash_balance`, `voucher_balance` |
| `http_json` | Generic REST | `vault:*` / `env:*` / `file:*` | Custom `check_config.url` | Extracts `balance_path`, `spend_path`, `limit_path` via dot notation |
| `evm_native` | On-chain gas | `public:0x...` | JSON-RPC `eth_getBalance` | ETH, POL, Base ETH (public address only, never private keys) |
| `evm_erc20` | On-chain token | `public:0x...` | JSON-RPC `eth_call` (`balanceOf`) | USDC/USDT (`decimals: 6` default); requires `token_contract` |
| `solana_native` | On-chain SOL | `public:Base58...` | JSON-RPC `getBalance` | Converts lamports to SOL |
| `local_ledger` | Local JSONL | None | `check_config.path` | Aggregates a local spend JSONL (one `cost` and `consumer_id` per line) |
| `manual` | Dashboard-only | `manual:dashboard` | User / browser check-in | Triggers `manual_stale` alert if older than `stale_days` |

These 13 names are the whole of `ADAPTER_REGISTRY`. xAI, Fal.ai, Stripe, Cloudflare, Neon, Vercel, and GitHub have no dedicated adapter. Register them with `http_json` when a JSON balance or spend URL can fill `balance_path` / `spend_path` / `limit_path`, or with `manual` and `record` for a dashboard balance.

### Running Scripts with Vault Secrets (`vault-exec`)
Instead of copying secrets into `.env` files inside project repositories, keep keys in `$EXTERNAL_TOOLS_HOME/vault/secrets.env` and inject them ephemerally into the child process:
```powershell
python "~/.agents/skills/external-tools-manager\scripts\tools_ctl.py" vault-exec --keys OPENROUTER_API_KEY,EXAMPLE_MEDIA_API_KEY -- python my_script.py
```

---

## 2. Capability Context-Gathering Protocol

Whenever a new API, aggregator (e.g., **OpenRouter**, **Fal.ai**, **Groq**, **LiteLLM**, **Portkey**), MCP server (**Rube**, **Meshy**, **Stripe**), directory, or sign-in account is added:

1. **Store secrets in Zone B first:** `tools_ctl.py vault-set --name <KEY> --from-stdin` (or `--from-env`), obtaining `vault:<KEY>`.
2. **Register metadata in Zone A:** `add-wallet` / `add-api` / `add-consumer` / `add-directory` / `add-account`.
3. **Write sharp `good_for` + `not_for` context:** 1–2 sentences stating what it excels at and what should route elsewhere (e.g., free local Ollama/Blender/FFmpeg).
4. **Populate `sub_catalog` via `add-capability`:** Index routed models/apps inside aggregators and gateways so `search` and `RAG_CHUNKS.jsonl` resolve specific capabilities directly.
5. **Validate:** Run `tools_ctl.py validate` to verify git-repo exclusion, `.gitignore` shields, `vault:` key presence, and zero secret leaks.

---

## 3. Attribution Hygiene ("Who's Spending What")

1. **`dedicated_key` (Best):** Issue one sub-key per consumer/venture (e.g., `openrouter_key`, Fal scoped keys) stored as separate `vault:` entries.
2. **`provider_project`:** Separate OpenAI Projects (`openai_org`) or Anthropic Workspaces (`anthropic_admin`).
3. **`local_ledger` / `header_tag`:** Route calls through a local spend ledger or proxy that tags `consumer_id`.
4. **`shared_unattributed` (Flagged):** Any key shared by `>1` consumer or marked `shared_unattributed` is flagged under **Attribution Blind Spots** until split.
