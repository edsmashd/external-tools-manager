"""Cross-platform Antigravity / Claude Code / Codex skill scanner & domain router.

Discovers installed skills across workspace, user-global, and enabled plugin
directories, parses YAML frontmatter (pure stdlib, zero third-party deps),
clusters skills into compact routing domains, cross-links local tools, and
detects trigger-description overlaps for disambiguation rules.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "before", "by", "can", "do",
    "does", "for", "from", "given", "help", "how", "if", "in", "into", "is",
    "it", "its", "not", "of", "on", "or", "other", "should", "skill", "that",
    "the", "their", "them", "then", "this", "to", "use", "used", "user",
    "using", "via", "want", "wants", "when", "whenever", "where", "which",
    "with", "work", "workflow", "workflows", "you", "your",
}

DOMAIN_RULES: list[tuple[str, tuple[str, ...]]] = [
    (
        "video_and_audio",
        (
            "video", "film", "documentary", "youtube", "edit", "editing", "voiceover",
            "vo", "audio", "sound", "soundtrack", "sfx", "foley", "music", "lyric",
            "motion", "remotion", "vfx", "cuts", "scarlet", "studio", "relight",
            "cinema", "cinematic", "cinematography", "transcript", "faceless",
            "hype", "lufs", "waveform", "assembly", "optical flow",
        ),
    ),
    (
        "3d_and_worlds",
        (
            "3d", "blender", "unreal", "ue5", "gaussian", "splat", "mesh", "glb",
            "comfyui", "image-gen", "upscale", "media-gen", "fal.ai", "monid",
            "world", "lumen", "render", "cycles", "eevee",
        ),
    ),
    (
        "engineering_and_code",
        (
            "code", "software", "engineering", "postgres", "neon", "database",
            "sql", "migration", "mcp", "reverse engineer", "yagni", "refactor",
            "github", "repo", "adr", "domain model", "prototype", "debug",
            "ui", "web", "website", "dashboard", "design system", "html",
            "widget", "skill", "plugin", "workflow", "customization", "agy",
            "antigravity", "subagent", "swarm",
        ),
    ),
    (
        "writing_and_growth",
        (
            "write", "writing", "script", "scriptwriting", "voice", "brand",
            "social", "seo", "aeo", "geo", "distribution", "marketing",
            "proposal", "sow", "client", "kdp", "epub", "kindle", "book",
            "manuscript", "skool", "reply", "tweet", "x/twitter", "cold email",
        ),
    ),
    (
        "research_and_thinking",
        (
            "research", "verify", "fact-check", "council", "lateral", "thinking",
            "chief of staff", "standup", "review", "triage", "bookmark",
            "fieldtheory", "brainstorm", "ambitious", "blinding", "ablation",
        ),
    ),
    (
        "workspace_and_google",
        (
            "google drive", "gdrive", "google slides", "gslides", "docs",
            "sheets", "calendar", "gmail", "presentation", "deck", "folder",
        ),
    ),
    (
        "automation_and_ops",
        (
            "automation", "schedule", "scheduled", "cron", "launchd",
            "task scheduler", "n8n", "watchdog", "wallet", "api", "vault",
            "secret", "external tools", "spend", "balance", "conversation",
            "loop", "loops", "goal",
        ),
    ),
]

DOMAIN_LABELS: dict[str, str] = {
    "video_and_audio": "Video, Audio & Film Production",
    "3d_and_worlds": "3D, Worlds & Media Generation",
    "engineering_and_code": "Engineering, Web, Plugins & Platforms",
    "writing_and_growth": "Writing, Voice, Publishing & Growth",
    "research_and_thinking": "Research, Strategy & Chief of Staff",
    "workspace_and_google": "Google Workspace & Docs",
    "automation_and_ops": "Automation, Wallets, Tools & Ops",
    "other": "Other Skills",
}


def _strip_quotes(val: str) -> str:
    s = val.strip()
    if len(s) >= 2 and ((s[0] == s[-1] == '"') or (s[0] == s[-1] == "'")):
        return s[1:-1]
    return s


def parse_skill_frontmatter(skill_md_path: Path) -> dict[str, Any]:
    """Parse YAML frontmatter from SKILL.md using pure Python stdlib."""
    text = skill_md_path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    meta: dict[str, Any] = {}
    body_start = 0

    if lines and lines[0].strip() == "---":
        fm_lines: list[str] = []
        for idx in range(1, len(lines)):
            if lines[idx].strip() == "---":
                body_start = idx + 1
                break
            fm_lines.append(lines[idx])

        i = 0
        while i < len(fm_lines):
            raw = fm_lines[i]
            if not raw.strip() or raw.lstrip().startswith("#"):
                i += 1
                continue
            m = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", raw)
            if not m:
                i += 1
                continue
            key = m.group(1).strip()
            val = m.group(2).strip()
            if val in (">", ">-", "|", "|-"):
                block_style = val[0]
                i += 1
                buf: list[str] = []
                while i < len(fm_lines):
                    nxt = fm_lines[i]
                    if nxt.strip() == "":
                        buf.append("")
                        i += 1
                        continue
                    if nxt.startswith((" ", "\t")):
                        buf.append(nxt.strip())
                        i += 1
                        continue
                    break
                if block_style == ">":
                    joined = " ".join(part for part in buf if part != "").strip()
                else:
                    joined = "\n".join(buf).strip()
                meta[key] = joined
                continue
            else:
                # Handle wrapped unindented/indented plain scalars if next lines are indented
                if not val:
                    i += 1
                    buf = []
                    while i < len(fm_lines) and (fm_lines[i].startswith((" ", "\t")) or not fm_lines[i].strip()):
                        if fm_lines[i].strip():
                            buf.append(fm_lines[i].strip())
                        i += 1
                    meta[key] = " ".join(buf)
                    continue
                low = val.lower()
                if low == "true":
                    meta[key] = True
                elif low == "false":
                    meta[key] = False
                else:
                    meta[key] = _strip_quotes(val)
            i += 1

    if not meta.get("description"):
        for line in lines[body_start:]:
            s = line.strip()
            if s and not s.startswith("#") and not s.startswith("```"):
                meta["description"] = s[:260]
                break

    return meta


def _load_disabled_plugins(config_path: Path | None = None) -> set[str]:
    cfg_path = config_path or (Path.home() / ".gemini" / "config" / "config.json")
    disabled: set[str] = set()
    overrides: dict[str, bool] = {}
    if cfg_path.exists() and cfg_path.is_file():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8", errors="replace"))
            pmap = cfg.get("plugins") or {}
            if isinstance(pmap, dict):
                for name, entry in pmap.items():
                    if isinstance(entry, dict) and "enabled" in entry:
                        overrides[str(name)] = bool(entry["enabled"])
                        if not entry["enabled"]:
                            disabled.add(str(name))
        except Exception:
            pass

    plugins_dir = cfg_path.parent / "plugins"
    if plugins_dir.exists() and plugins_dir.is_dir():
        try:
            for pdir in plugins_dir.iterdir():
                if not pdir.is_dir():
                    continue
                pname = pdir.name
                if pname in overrides:
                    continue
                pjson = pdir / "plugin.json"
                if pjson.exists() and pjson.is_file():
                    try:
                        pdata = json.loads(pjson.read_text(encoding="utf-8", errors="replace"))
                        if pdata.get("disabled") is True:
                            disabled.add(pname)
                    except Exception:
                        pass
        except OSError:
            pass
    return disabled


def default_skill_roots(
    *,
    include_plugins: bool = True,
    config_path: Path | None = None,
    home_dir: Path | None = None,
) -> list[tuple[Path, str, str | None]]:
    """Return global skill roots in precedence order: (path, source_kind, plugin_name)."""
    base = home_dir or Path.home()
    roots: list[tuple[Path, str, str | None]] = [
        (base / ".agents" / "skills", "global_agents", None),
        (base / ".gemini" / "config" / "skills", "global_gemini", None),
    ]
    if include_plugins:
        cfg_path = config_path or (base / ".gemini" / "config" / "config.json")
        disabled = _load_disabled_plugins(cfg_path)
        plugins_dir = base / ".gemini" / "config" / "plugins"
        if plugins_dir.exists() and plugins_dir.is_dir():
            try:
                for plugin in sorted(plugins_dir.iterdir(), key=lambda p: p.name.lower()):
                    if not plugin.is_dir() or plugin.name in disabled:
                        continue
                    sdir = plugin / "skills"
                    if sdir.exists() and sdir.is_dir():
                        roots.append((sdir, "plugin", plugin.name))
            except OSError:
                pass
    roots.append((base / ".claude" / "skills", "global_claude", None))
    return roots


def workspace_skill_roots(workspace_paths: list[str | Path] | None) -> list[tuple[Path, str, str | None]]:
    """Return workspace-local skill roots for the provided workspace paths."""
    if not workspace_paths:
        return []
    roots: list[tuple[Path, str, str | None]] = []
    seen_paths: set[str] = set()
    rel_candidates = (
        Path(".agents") / "skills",
        Path(".agent") / "skills",
        Path("_agents") / "skills",
        Path(".claude") / "skills",
    )
    for wp in workspace_paths:
        if not wp:
            continue
        wpath = Path(wp).expanduser()
        if not wpath.exists() or not wpath.is_dir():
            continue
        for rel in rel_candidates:
            cand = wpath / rel
            if cand.exists() and cand.is_dir():
                key = str(cand.resolve()).lower()
                if key not in seen_paths:
                    seen_paths.add(key)
                    roots.append((cand, "workspace", None))
    return roots


def classify_skill_domain(name: str, description: str, plugin_name: str | None = None) -> tuple[str, list[str]]:
    """Deterministically cluster a skill into a routing domain and extract tags."""
    if plugin_name == "the-last-studio":
        if any(k in name for k in ("blender", "world", "comfy", "media-gen")):
            domain = "3d_and_worlds"
        else:
            domain = "video_and_audio"
    elif plugin_name in ("gdrive", "gslides"):
        domain = "workspace_and_google"
    elif plugin_name == "stripe":
        domain = "automation_and_ops"
    elif plugin_name == "meshy":
        domain = "3d_and_worlds"
    else:
        # Strip negative "Not for ..." clauses so excluded domains don't steal the match
        pos_desc = re.split(r"\bnot\s+for\b|\bskip\s+for\b|\bdon'?t\s+use\s+for\b", description, maxsplit=1, flags=re.IGNORECASE)[0]
        haystack = f"{name.replace('-', ' ')} {pos_desc}".lower()
        best_domain = "other"
        best_hits = 0
        for dom, keywords in DOMAIN_RULES:
            hits = 0
            for kw in keywords:
                if " " in kw:
                    if kw in haystack:
                        hits += 1
                else:
                    if re.search(rf"\b{re.escape(kw)}s?\b", haystack):
                        hits += 1
            if hits > best_hits:
                best_hits = hits
                best_domain = dom
        domain = best_domain

    tokens = re.findall(r"[a-z0-9][a-z0-9_-]{1,24}", f"{name} {description}".lower())
    tags: list[str] = []
    seen: set[str] = set()
    for part in name.lower().split("-"):
        if len(part) >= 2 and part not in STOPWORDS and part not in seen:
            seen.add(part)
            tags.append(part)
    for tok in tokens:
        if tok in STOPWORDS or len(tok) < 3 or tok in seen:
            continue
        seen.add(tok)
        tags.append(tok)
        if len(tags) >= 8:
            break
    if plugin_name and plugin_name.lower() not in seen:
        tags.append(plugin_name.lower())
    return domain, tags


def scan_skills(
    *,
    skill_roots: list[tuple[Path, str, str | None]] | None = None,
    workspace_paths: list[str | Path] | None = None,
    include_plugins: bool = True,
    local_tools: list[dict[str, Any]] | None = None,
    ignored_skills: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Scan skill directories, parse SKILL.md frontmatter, and link local tools."""
    ws_roots = workspace_skill_roots(workspace_paths)
    base_roots = skill_roots if skill_roots is not None else default_skill_roots(include_plugins=include_plugins)
    all_roots = ws_roots + list(base_roots)

    tools_by_skill: dict[str, list[str]] = {}
    for lt in local_tools or []:
        ls = lt.get("linked_skill")
        if ls:
            tools_by_skill.setdefault(str(ls), []).append(str(lt.get("id") or lt.get("name")))

    ignored = {s.strip().lower() for s in (ignored_skills or set()) if s}
    seen: dict[str, dict[str, Any]] = {}

    for root, source_kind, plugin_name in all_roots:
        if not root.exists() or not root.is_dir():
            continue
        try:
            entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir():
                continue
            skill_md = entry / "SKILL.md"
            if not skill_md.exists() or not skill_md.is_file():
                continue
            try:
                meta = parse_skill_frontmatter(skill_md)
                mtime = float(skill_md.stat().st_mtime)
            except OSError:
                continue
            name = str(meta.get("name") or entry.name).strip()
            if not name or name.lower() in ignored:
                continue
            if name in seen:
                continue
            desc = re.sub(r"\s+", " ", str(meta.get("description") or "")).strip()
            domain, tags = classify_skill_domain(name, desc, plugin_name)
            linked = sorted(set(tools_by_skill.get(name, []) + tools_by_skill.get(entry.name, [])))
            seen[name] = {
                "id": name,
                "name": name,
                "description": desc,
                "domain": domain,
                "source_root": str(root),
                "source_kind": source_kind,
                "skill_path": str(skill_md),
                "plugin_name": plugin_name,
                "linked_tools": linked,
                "best_for_tags": tags,
                "disable_slash_command": bool(meta.get("disable-slash-command", False)),
                "status": "active",
                "mtime": round(mtime, 3),
            }

    return [seen[k] for k in sorted(seen, key=lambda s: s.lower())]


def _token_set(text: str) -> set[str]:
    toks = re.findall(r"[a-z0-9][a-z0-9_-]{2,}", text.lower())
    return {t for t in toks if t not in STOPWORDS}


def detect_skill_overlaps(
    skills: list[dict[str, Any]],
    *,
    threshold: float = 0.28,
    top: int = 15,
) -> list[dict[str, Any]]:
    """Find pairs of skills with overlapping trigger descriptions for disambiguation."""
    tok_map: list[tuple[dict[str, Any], set[str]]] = []
    for sk in skills:
        toks = _token_set(f"{sk.get('name', '')} {sk.get('description', '')}")
        if toks:
            tok_map.append((sk, toks))

    overlaps: list[dict[str, Any]] = []
    for idx in range(len(tok_map)):
        a, ta = tok_map[idx]
        for jdx in range(idx + 1, len(tok_map)):
            b, tb = tok_map[jdx]
            shared = sorted(ta & tb)
            if len(shared) < 3:
                continue
            union_len = len(ta | tb)
            if union_len == 0:
                continue
            sim = len(shared) / union_len
            if sim >= threshold:
                overlaps.append(
                    {
                        "skill_a": a["id"],
                        "skill_b": b["id"],
                        "similarity": round(sim, 3),
                        "shared_terms": shared[:8],
                    }
                )
    overlaps.sort(key=lambda r: (-r["similarity"], r["skill_a"], r["skill_b"]))
    return overlaps[:top]


def compute_sources_mtime(
    home_dir: Path,
    skill_roots: list[tuple[Path, str, str | None]] | None = None,
) -> float:
    """Fast stat-only max mtime across registry.json and installed skill directories."""
    max_m = 0.0
    reg_path = home_dir / "registry.json"
    if reg_path.exists():
        try:
            max_m = max(max_m, float(reg_path.stat().st_mtime))
        except OSError:
            pass

    roots = skill_roots if skill_roots is not None else default_skill_roots(include_plugins=True)
    for root, _, _ in roots:
        if not root.exists():
            continue
        try:
            max_m = max(max_m, float(root.stat().st_mtime))
            for entry in root.iterdir():
                if not entry.is_dir():
                    continue
                sfile = entry / "SKILL.md"
                if sfile.exists():
                    max_m = max(max_m, float(sfile.stat().st_mtime))
        except OSError:
            continue
    return max_m
