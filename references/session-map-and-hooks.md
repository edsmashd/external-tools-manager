# Session Map & `SessionStart` Hook Architecture

To give every new conversation instant awareness of all available skills, routing rules, free local software, MCP servers, paid APIs, wallets, directories, and accounts without loading bloated operational runbooks into every turn, **External Tools Manager** uses a two-tier memory design:

1. **Tier 0 (`SESSION_MAP.md`, ~3-6 KB):** Ultra-compact capability & routing map injected once at `SessionStart` by a lightweight hook.
2. **Tier 1 (`CAPABILITIES.md`, `TOOL_INDEX.json`, `RAG_CHUNKS.jsonl`):** Full descriptions, aggregator `sub_catalog` model lists, wallet thresholds, and search/RAG chunks read on demand.

---

## 1. Fast `SessionStart` Lifecycle (`scripts/session_start_hook.py`)

When a new session starts:
1. Reads the hook payload from `stdin` and detects the client:
   - **Antigravity:** emits `{"injectSteps": [{"systemMessage": {"systemMessage": "..."}}]}`
   - **Claude Code:** emits `{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "..."}}`
2. **Stat-only freshness check (<20ms when clean):** Compares `SESSION_MAP.md` mtime against `max(mtime)` of `registry.json` and installed skill directories (`SKILL.md` files). Re-scans skills and regenerates `SESSION_MAP.md` only when stale.
3. **Dynamic Workspace Overlay:** Checks `workspacePaths` / `cwd` from the stdin payload for workspace-local skills (`.agents/skills`, `.agent/skills`, `.claude/skills`) and renders them in memory at the top of the injected map without polluting the global `SESSION_MAP.md` on disk.
4. **Secret Guard Gate:** Runs `scan_for_secrets()` on the rendered string immediately before stdout emission. If any secret pattern ever matches, injection is blocked and a safe warning is emitted instead.

---

`install-hook` covers two harnesses: **Antigravity** and **Claude Code**. **Codex** can clone this skill into `~/.agents/skills` and run `tools_ctl.py`. There is no Codex `SessionStart` target.

## 2. How `install-hook` Wires Each Harness (`scripts/hook_installer.py`)

### Antigravity (Global Plugin)
Installs a lightweight global plugin at `~/.gemini/config/plugins/external-tools-session-map/`:
- `plugin.json`: manifest metadata.
- `hooks.json` (at plugin root, per Antigravity plugin/hooks spec):
  ```json
  {
    "external-tools-session-map": {
      "SessionStart": [
        {
          "type": "command",
          "command": "<python_exe> \"<path_to_session_start_hook.py>\"",
          "timeout": 10
        }
      ]
    }
  }
  ```
On Windows, `format_hook_command()` handles `cmd /c` quoting rules safely even when paths contain spaces.

### Claude Code (`~/.claude/settings.json`)
Non-destructively merges a `SessionStart` entry into `hooks.SessionStart`, deduplicating prior `session_start_hook.py` entries so re-running `install-hook` is idempotent and leaves all other user settings untouched.

---

## 3. Keeping `SESSION_MAP.md` Sharp

- **Audit overlapping triggers:** `python scripts/tools_ctl.py scan-skills --save --audit-overlaps` surfaces pairs of skills whose descriptions share many keywords so you can add explicit `disambiguations` rules.
- **Zero-bloat consolidation loop:** When `--audit-overlaps` detects overlapping or bloated skills, `scan-skills` recommends handing off refactoring/pruning to companion skill `consolidate-skillz` (`https://github.com/edsmashd/consolidate-skillz`). Once `consolidate-skillz` cleans up superseded skills, the Antigravity or Claude Code `SessionStart` hook detects the updated `SKILL.md` mtimes and refreshes `SESSION_MAP.md` on the next chat. Codex reads the updated file the next time the skill runs.
- **Pin routing decisions:** Use `add-routing-rule` (`--kind principle|disambiguation|combo|ignore`) so every new chat follows your exact preferences from Turn 0.
- **Job/Phase Skill Disclosure:** By default, `SESSION_MAP.md` pins a **Skill Check** principle instructing agents to briefly state which skills they are using, which relevant ones they avoided (and why), and to ask the user with a short list of candidates whenever skill selection is ambiguous.
- **Compact plugin suites:** Plugins with 8+ skills are automatically summarized on one dense line in `SESSION_MAP.md` so large multi-skill studios never blow up the 6 KB budget.
