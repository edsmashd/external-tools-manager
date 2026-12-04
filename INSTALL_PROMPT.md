# Agentic Install Task Prompt

Copy and paste this prompt into **Antigravity**, **Claude Code**, or **Codex**. Any of those agents can clone and run the skill. The `SessionStart` hook installer covers Antigravity and Claude Code only (`--target antigravity|claude|both`). Codex keeps using the skill from `~/.agents/skills`.

```text
Install and set up `external-tools-manager` from https://github.com/edsmashd/external-tools-manager on my machine, breaking the setup into these verified steps:

1. Detect my agent environment (Antigravity `~/.agents/skills/`, Claude Code `~/.claude/skills/`, or both) and clone https://github.com/edsmashd/external-tools-manager.git into the active skills directory (create a junction/symlink if both harnesses are present).
2. Read the installed `SKILL.md` and run the one-shot bootstrap behind the scenes:
   `python scripts/tools_ctl.py bootstrap --probe-local-services --install-hook --target <antigravity|claude|both> --format json`
   Verify that `~/.external-tools-manager/` is outside every Git repository and has `.gitignore` shields plus owner-locked `vault/secrets.env`.
3. Run `python scripts/tools_ctl.py validate` and confirm `ok: true` with zero errors.
4. Run `python scripts/tools_ctl.py scan-skills --save --audit-overlaps` to check for any overlapping skill descriptions on my machine, and show me a concise summary of:
   - My generated `SESSION_MAP.md` (size in bytes, domains, and free local tools discovered)
   - Any unregistered MCP servers or API key env var names spotted (never read or print secret values)
   - Any overlapping skills worth adding a disambiguation rule for
5. Before exiting, ask me if I want to:
   - Store any existing API keys safely into Zone B (`vault/secrets.env`) and link their billing wallets
   - Register key data/project directories or service sign-in pointers
   - Add custom routing/disambiguation rules to `SESSION_MAP.md`
   - If overlapping or bloated skills were detected, offer to invoke or install companion skill `consolidate-skillz` (https://github.com/edsmashd/consolidate-skillz) to consolidate and clean them up
   - Review and optionally enable the Scheduled Automations for balance & spend check-ins (do NOT auto-enable them without my confirmation).
```
