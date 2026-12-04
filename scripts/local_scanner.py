"""Cross-platform local PC/Mac tool, runtime, skill, and MCP scanner.

Discovers locally installed software (e.g., Blender, FFmpeg, Ollama, ComfyUI,
Unreal Engine, Git, Docker, cloud CLIs), classifies free/local vs paid tools,
cross-references installed Antigravity/Claude skills and MCP servers, and
optionally probes running local AI HTTP endpoints (Ollama, LM Studio, ComfyUI).

Privacy & Safety:
- Read-only inspection only.
- NEVER reads secret values from mcp_config.json or environment variables.
- NEVER reads ComfyUI prompts, workflows, input/output folders, or images.

Machine-specific install locations are not hardcoded. Set
`EXTERNAL_TOOLS_EXTRA_GLOBS` to a path-separator-separated list of extra
globs (`;` on Windows, `:` on POSIX). A pattern is used only when its
filename or a path segment matches that tool's id or binary name.
"""

from __future__ import annotations

import datetime as dt
import glob
import json
import os
import platform
import shutil
import subprocess
import urllib.request
from pathlib import Path
from typing import Any, Callable


TOOL_CATALOG: list[dict[str, Any]] = [
    # --- 3D, Video, Audio & Creative ---
    {
        "id": "blender",
        "name": "Blender",
        "category": "3d_creative",
        "binaries": ["blender"],
        "win_paths": [
            r"C:\Program Files\Blender Foundation\Blender*\blender.exe",
        ],
        "mac_apps": ["/Applications/Blender.app/Contents/MacOS/Blender"],
        "version_args": ["--version"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli", "python_sdk", "gui"],
        "known_skills": ["blender"],
        "default_good_for": "Free local 3D modeling, Cycles/EEVEE GPU rendering, physics, procedural shaders, and headless Python scene scripting.",
        "default_tags": ["3d", "render", "blender", "cycles", "free", "local", "video"],
    },
    {
        "id": "unreal-engine",
        "name": "Unreal Engine 5",
        "category": "3d_creative",
        "binaries": ["UnrealEditor-Cmd", "UnrealEditor"],
        "win_paths": [
            r"C:\Program Files\Epic Games\UE_*\Engine\Binaries\Win64\UnrealEditor-Cmd.exe",
        ],
        "mac_apps": ["/Users/Shared/Epic Games/UE_*/Engine/Binaries/Mac/UnrealEditor.app"],
        "version_args": [],
        "cost_tier": "free_local",
        "access_interfaces": ["cli", "python_sdk", "local_http"],
        "known_skills": ["unreal"],
        "default_good_for": "Real-time 3D worlds, Lumen/Path Tracing cinematics, Gaussian splats, and Python-scripted headless rendering.",
        "default_tags": ["3d", "ue5", "unreal", "realtime", "lumen", "free", "local"],
    },
    {
        "id": "ffmpeg",
        "name": "FFmpeg",
        "category": "3d_creative",
        "binaries": ["ffmpeg"],
        "win_paths": [r"C:\ffmpeg\bin\ffmpeg.exe", r"C:\Program Files\ffmpeg\bin\ffmpeg.exe"],
        "mac_apps": ["/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"],
        "version_args": ["-version"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli"],
        "known_skills": ["ffmpeg"],
        "default_good_for": "Deterministic video/audio transcoding, trimming, loudness mastering (ebur128), waveform slicing, and muxing at zero API cost.",
        "default_tags": ["video", "audio", "transcode", "ffmpeg", "free", "local"],
    },
    {
        "id": "ffprobe",
        "name": "FFprobe",
        "category": "3d_creative",
        "binaries": ["ffprobe"],
        "win_paths": [r"C:\ffmpeg\bin\ffprobe.exe", r"C:\Program Files\ffmpeg\bin\ffprobe.exe"],
        "mac_apps": ["/opt/homebrew/bin/ffprobe", "/usr/local/bin/ffprobe"],
        "version_args": ["-version"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli"],
        "known_skills": ["ffprobe"],
        "default_good_for": "Inspecting media duration, FPS, codecs, bitrates, and stream metadata.",
        "default_tags": ["video", "audio", "metadata", "free", "local"],
    },
    {
        "id": "imagemagick",
        "name": "ImageMagick",
        "category": "3d_creative",
        "binaries": ["magick", "convert"],
        "win_paths": [r"C:\Program Files\ImageMagick*\magick.exe"],
        "mac_apps": ["/opt/homebrew/bin/magick", "/usr/local/bin/magick"],
        "version_args": ["-version"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli"],
        "known_skills": [],
        "default_good_for": "Batch local image resizing, cropping, format conversion, and sprite/contact-sheet assembly.",
        "default_tags": ["image", "cli", "free", "local"],
    },
    {
        "id": "inkscape",
        "name": "Inkscape",
        "category": "3d_creative",
        "binaries": ["inkscape"],
        "win_paths": [r"C:\Program Files\Inkscape\bin\inkscape.exe"],
        "mac_apps": ["/Applications/Inkscape.app/Contents/MacOS/inkscape"],
        "version_args": ["--version"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli", "gui"],
        "known_skills": [],
        "default_good_for": "Vector SVG editing and headless SVG-to-PNG/PDF conversion.",
        "default_tags": ["vector", "svg", "design", "free", "local"],
    },
    {
        "id": "gimp",
        "name": "GIMP",
        "category": "3d_creative",
        "binaries": ["gimp", "gimp-2.10"],
        "win_paths": [r"C:\Program Files\GIMP*\bin\gimp-*.exe"],
        "mac_apps": ["/Applications/GIMP.app"],
        "version_args": [],
        "cost_tier": "free_local",
        "access_interfaces": ["gui", "cli"],
        "known_skills": [],
        "default_good_for": "Local raster image editing and batch Script-Fu processing.",
        "default_tags": ["image", "design", "free", "local"],
    },
    {
        "id": "davinci-resolve",
        "name": "DaVinci Resolve",
        "category": "3d_creative",
        "binaries": ["Resolve"],
        "win_paths": [r"C:\Program Files\Blackmagic Design\DaVinci Resolve\Resolve.exe"],
        "mac_apps": ["/Applications/DaVinci Resolve/DaVinci Resolve.app"],
        "version_args": [],
        "cost_tier": "freemium",
        "access_interfaces": ["gui", "python_sdk"],
        "known_skills": ["davinci-resolve"],
        "default_good_for": "Color grading, NLE timeline assembly via XML/OTIO/EDL, and Fusion finishing.",
        "default_tags": ["video", "editing", "color", "nle", "local"],
    },
    {
        "id": "obs",
        "name": "OBS Studio",
        "category": "3d_creative",
        "binaries": ["obs64", "obs"],
        "win_paths": [r"C:\Program Files\obs-studio\bin\64bit\obs64.exe"],
        "mac_apps": ["/Applications/OBS.app"],
        "version_args": [],
        "cost_tier": "free_local",
        "access_interfaces": ["gui", "local_http"],
        "known_skills": ["obs"],
        "default_good_for": "60fps lossless local screen capture and camera recording.",
        "default_tags": ["screen-record", "capture", "video", "free", "local"],
    },
    {
        "id": "audacity",
        "name": "Audacity",
        "category": "3d_creative",
        "binaries": ["audacity"],
        "win_paths": [r"C:\Program Files\Audacity\Audacity.exe"],
        "mac_apps": ["/Applications/Audacity.app"],
        "version_args": [],
        "cost_tier": "free_local",
        "access_interfaces": ["gui"],
        "known_skills": [],
        "default_good_for": "Interactive desktop waveform inspection and manual audio cleanup.",
        "default_tags": ["audio", "free", "local"],
    },
    {
        "id": "sox",
        "name": "SoX (Sound eXchange)",
        "category": "3d_creative",
        "binaries": ["sox"],
        "win_paths": [r"C:\Program Files (x86)\sox*\sox.exe"],
        "mac_apps": ["/opt/homebrew/bin/sox", "/usr/local/bin/sox"],
        "version_args": ["--version"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli"],
        "known_skills": ["sox"],
        "default_good_for": "Command-line audio synthesis, resampling, spectrograms, and foley DSP.",
        "default_tags": ["audio", "sfx", "cli", "free", "local"],
    },
    # --- Local AI & GPU ---
    {
        "id": "ollama",
        "name": "Ollama",
        "category": "local_ai",
        "binaries": ["ollama"],
        "win_paths": [r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe"],
        "mac_apps": ["/Applications/Ollama.app", "/usr/local/bin/ollama"],
        "version_args": ["--version"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli", "local_http"],
        "local_api_url": "http://127.0.0.1:11434/api/tags",
        "known_skills": [],
        "default_good_for": "Zero-cost local LLM/embedding inference via OpenAI-compatible REST API and CLI.",
        "default_tags": ["llm", "embeddings", "local-ai", "free", "local", "http"],
    },
    {
        "id": "llama-cpp",
        "name": "llama.cpp",
        "category": "local_ai",
        "binaries": ["llama-cli", "llama-server"],
        "win_paths": [r"C:\llama.cpp\llama-server.exe", r"%USERPROFILE%\llama.cpp\llama-server.exe"],
        "mac_apps": ["/opt/homebrew/bin/llama-server"],
        "version_args": ["--version"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli", "local_http"],
        "known_skills": [],
        "default_good_for": "High-throughput GGUF model serving and quantized local inference on GPU/CPU.",
        "default_tags": ["llm", "gguf", "local-ai", "free", "local"],
    },
    {
        "id": "lm-studio",
        "name": "LM Studio",
        "category": "local_ai",
        "binaries": ["lms"],
        "win_paths": [r"%LOCALAPPDATA%\LM-Studio\LM Studio.exe"],
        "mac_apps": ["/Applications/LM Studio.app"],
        "version_args": [],
        "cost_tier": "free_local",
        "access_interfaces": ["gui", "cli", "local_http"],
        "local_api_url": "http://127.0.0.1:1234/v1/models",
        "known_skills": [],
        "default_good_for": "Local GGUF/MLX model management and OpenAI-compatible localhost server.",
        "default_tags": ["llm", "local-ai", "free", "local"],
    },
    {
        "id": "comfyui",
        "name": "ComfyUI",
        "category": "local_ai",
        "binaries": [],
        "win_paths": [r"C:\ComfyUI\main.py", r"%USERPROFILE%\ComfyUI\main.py"],
        "mac_apps": ["/Applications/ComfyUI.app"],
        "version_args": [],
        "cost_tier": "free_local",
        "access_interfaces": ["local_http", "gui"],
        "local_api_url": "http://127.0.0.1:8188/system_stats",
        "known_skills": ["comfyui"],
        "default_good_for": "Hands-off local GPU image/video workflow execution via headless API (never inspect user prompts/outputs).",
        "default_tags": ["image-gen", "video-gen", "local-ai", "free", "local"],
    },
    {
        "id": "whisper",
        "name": "Whisper CLI",
        "category": "local_ai",
        "binaries": ["whisper", "whisper-cli", "faster-whisper"],
        "win_paths": [],
        "mac_apps": ["/opt/homebrew/bin/whisper-cli"],
        "version_args": [],
        "cost_tier": "free_local",
        "access_interfaces": ["cli", "python_sdk"],
        "known_skills": ["whisper"],
        "default_good_for": "Free offline speech-to-text transcription and word-level timestamps.",
        "default_tags": ["stt", "transcription", "audio", "free", "local"],
    },
    {
        "id": "nvidia-smi",
        "name": "NVIDIA GPU Driver (nvidia-smi)",
        "category": "local_ai",
        "binaries": ["nvidia-smi"],
        "win_paths": [r"C:\Windows\System32\nvidia-smi.exe"],
        "mac_apps": [],
        "version_args": ["--query-gpu=name,memory.total", "--format=csv,noheader"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli"],
        "known_skills": ["nvidia-smi"],
        "default_good_for": "CUDA VRAM probing and GPU lease monitoring before heavy local renders or inference.",
        "default_tags": ["gpu", "cuda", "hardware", "free", "local"],
    },
    # --- Dev, Data, Web & Transfer CLIs ---
    {
        "id": "python",
        "name": "Python 3",
        "category": "dev_runtime",
        "binaries": ["python", "python3"],
        "win_paths": [],
        "mac_apps": [],
        "version_args": ["--version"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli", "python_sdk"],
        "known_skills": [],
        "default_good_for": "General scripting, automation, data processing, and running local skill CLIs.",
        "default_tags": ["runtime", "python", "cli", "free", "local"],
    },
    {
        "id": "node",
        "name": "Node.js",
        "category": "dev_runtime",
        "binaries": ["node"],
        "win_paths": [r"C:\Program Files\nodejs\node.exe"],
        "mac_apps": ["/opt/homebrew/bin/node", "/usr/local/bin/node"],
        "version_args": ["--version"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli"],
        "known_skills": ["node"],
        "default_good_for": "Running JS/TS tools, Remotion motion graphics, Playwright, and MCP stdio servers.",
        "default_tags": ["runtime", "node", "mcp", "free", "local"],
    },
    {
        "id": "uv",
        "name": "uv",
        "category": "dev_runtime",
        "binaries": ["uv"],
        "win_paths": [r"%USERPROFILE%\.local\bin\uv.exe", r"%USERPROFILE%\.cargo\bin\uv.exe"],
        "mac_apps": ["/opt/homebrew/bin/uv"],
        "version_args": ["--version"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli"],
        "known_skills": [],
        "default_good_for": "Fast Python environment/package management and running MCP Python servers (`uvx`).",
        "default_tags": ["python", "package-manager", "mcp", "free", "local"],
    },
    {
        "id": "git",
        "name": "Git",
        "category": "dev_runtime",
        "binaries": ["git"],
        "win_paths": [r"C:\Program Files\Git\cmd\git.exe"],
        "mac_apps": ["/usr/bin/git", "/opt/homebrew/bin/git"],
        "version_args": ["--version"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli"],
        "known_skills": [],
        "default_good_for": "Source control, diffs, worktrees, and repository inspection.",
        "default_tags": ["git", "vcs", "cli", "free", "local"],
    },
    {
        "id": "gh",
        "name": "GitHub CLI (gh)",
        "category": "dev_runtime",
        "binaries": ["gh"],
        "win_paths": [r"C:\Program Files\GitHub CLI\gh.exe"],
        "mac_apps": ["/opt/homebrew/bin/gh"],
        "version_args": ["--version"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli"],
        "known_skills": ["github"],
        "default_good_for": "GitHub PRs, issues, releases, and authenticated `gh api` calls without raw PAT scripts.",
        "default_tags": ["github", "cli", "free", "local"],
    },
    {
        "id": "docker",
        "name": "Docker",
        "category": "dev_runtime",
        "binaries": ["docker"],
        "win_paths": [r"C:\Program Files\Docker\Docker\resources\bin\docker.exe"],
        "mac_apps": ["/Applications/Docker.app"],
        "version_args": ["--version"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli"],
        "known_skills": [],
        "default_good_for": "Containerized services, local Postgres/n8n/Redis stacks, and sandboxed builds.",
        "default_tags": ["containers", "docker", "cli", "free", "local"],
    },
    {
        "id": "sqlite3",
        "name": "SQLite CLI",
        "category": "data_cli",
        "binaries": ["sqlite3"],
        "win_paths": [],
        "mac_apps": ["/usr/bin/sqlite3"],
        "version_args": ["--version"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli"],
        "known_skills": [],
        "default_good_for": "Inspecting and querying local `.db`/`.sqlite` databases.",
        "default_tags": ["database", "sqlite", "cli", "free", "local"],
    },
    {
        "id": "psql",
        "name": "PostgreSQL CLI (psql)",
        "category": "data_cli",
        "binaries": ["psql"],
        "win_paths": [r"C:\Program Files\PostgreSQL\*\bin\psql.exe"],
        "mac_apps": ["/opt/homebrew/bin/psql"],
        "version_args": ["--version"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli"],
        "known_skills": ["postgres"],
        "default_good_for": "Connecting to local or remote Postgres/Neon databases.",
        "default_tags": ["database", "postgres", "cli", "free", "local"],
    },
    {
        "id": "yt-dlp",
        "name": "yt-dlp",
        "category": "web_media_cli",
        "binaries": ["yt-dlp"],
        "win_paths": [],
        "mac_apps": ["/opt/homebrew/bin/yt-dlp"],
        "version_args": ["--version"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli"],
        "known_skills": ["youtube"],
        "default_good_for": "Free local fetching of YouTube captions/transcripts, metadata, and reference media.",
        "default_tags": ["youtube", "transcript", "video", "free", "local"],
    },
    {
        "id": "playwright",
        "name": "Playwright",
        "category": "web_media_cli",
        "binaries": ["playwright"],
        "win_paths": [],
        "mac_apps": [],
        "version_args": ["--version"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli", "node_sdk", "python_sdk"],
        "known_skills": ["playwright"],
        "default_good_for": "Headless/headed browser automation, screenshots, and 60fps web capture.",
        "default_tags": ["browser", "automation", "capture", "free", "local"],
    },
    {
        "id": "pandoc",
        "name": "Pandoc",
        "category": "dev_runtime",
        "binaries": ["pandoc"],
        "win_paths": [r"C:\Program Files\Pandoc\pandoc.exe"],
        "mac_apps": ["/opt/homebrew/bin/pandoc"],
        "version_args": ["--version"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli"],
        "known_skills": ["pandoc"],
        "default_good_for": "Converting Markdown, DOCX, HTML, PDF, and EPUB locally.",
        "default_tags": ["docs", "epub", "markdown", "free", "local"],
    },
    {
        "id": "rclone",
        "name": "rclone",
        "category": "dev_runtime",
        "binaries": ["rclone"],
        "win_paths": [],
        "mac_apps": ["/opt/homebrew/bin/rclone"],
        "version_args": ["version"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli"],
        "known_skills": [],
        "default_good_for": "Syncing files across Google Drive, S3, R2, and local disks.",
        "default_tags": ["storage", "sync", "cli", "free", "local"],
    },
    {
        "id": "tailscale",
        "name": "Tailscale",
        "category": "network_cli",
        "binaries": ["tailscale"],
        "win_paths": [r"C:\Program Files\Tailscale\tailscale.exe"],
        "mac_apps": ["/Applications/Tailscale.app"],
        "version_args": ["version"],
        "cost_tier": "freemium",
        "access_interfaces": ["cli", "gui"],
        "known_skills": [],
        "default_good_for": "Mesh VPN client for reaching other machines on a private network.",
        "default_tags": ["network", "vpn", "ssh", "local"],
    },
    {
        "id": "cloudflared",
        "name": "cloudflared",
        "category": "network_cli",
        "binaries": ["cloudflared"],
        "win_paths": [r"C:\Program Files (x86)\cloudflared\cloudflared.exe"],
        "mac_apps": ["/opt/homebrew/bin/cloudflared"],
        "version_args": ["--version"],
        "cost_tier": "free_local",
        "access_interfaces": ["cli"],
        "known_skills": [],
        "default_good_for": "Zero-cost Cloudflare Tunnels to expose local services or webhooks securely.",
        "default_tags": ["tunnel", "webhook", "network", "free", "local"],
    },
    # --- Cloud & SaaS CLIs ---
    {
        "id": "gcloud",
        "name": "Google Cloud CLI (gcloud)",
        "category": "cloud_cli",
        "binaries": ["gcloud"],
        "win_paths": [r"%LOCALAPPDATA%\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd"],
        "mac_apps": [],
        "version_args": ["--version"],
        "cost_tier": "freemium",
        "access_interfaces": ["cli"],
        "known_skills": [],
        "default_good_for": "Managing GCP projects, Cloud Run deploys, IAM, billing exports, and Cloud Monitoring.",
        "default_tags": ["gcp", "cloud", "cli"],
    },
    {
        "id": "aws",
        "name": "AWS CLI",
        "category": "cloud_cli",
        "binaries": ["aws"],
        "win_paths": [r"C:\Program Files\Amazon\AWSCLIV2\aws.exe"],
        "mac_apps": ["/usr/local/bin/aws"],
        "version_args": ["--version"],
        "cost_tier": "freemium",
        "access_interfaces": ["cli"],
        "known_skills": [],
        "default_good_for": "Managing AWS S3, IAM, Lambda, and Cost Explorer.",
        "default_tags": ["aws", "cloud", "cli"],
    },
    {
        "id": "stripe-cli",
        "name": "Stripe CLI",
        "category": "cloud_cli",
        "binaries": ["stripe"],
        "win_paths": [],
        "mac_apps": ["/opt/homebrew/bin/stripe"],
        "version_args": ["version"],
        "cost_tier": "freemium",
        "access_interfaces": ["cli"],
        "known_skills": [],
        "default_good_for": "Testing Stripe webhooks locally and inspecting Stripe objects.",
        "default_tags": ["stripe", "payments", "cli"],
    },
    {
        "id": "vercel",
        "name": "Vercel CLI",
        "category": "cloud_cli",
        "binaries": ["vercel"],
        "win_paths": [],
        "mac_apps": [],
        "version_args": ["--version"],
        "cost_tier": "freemium",
        "access_interfaces": ["cli"],
        "known_skills": [],
        "default_good_for": "Deploying Next.js/web previews and managing Vercel env vars.",
        "default_tags": ["deploy", "web", "cli"],
    },
    {
        "id": "netlify",
        "name": "Netlify CLI",
        "category": "cloud_cli",
        "binaries": ["netlify"],
        "win_paths": [],
        "mac_apps": [],
        "version_args": ["--version"],
        "cost_tier": "freemium",
        "access_interfaces": ["cli"],
        "known_skills": [],
        "default_good_for": "Deploying static sites and Netlify functions.",
        "default_tags": ["deploy", "web", "cli"],
    },
    {
        "id": "wrangler",
        "name": "Cloudflare Wrangler",
        "category": "cloud_cli",
        "binaries": ["wrangler"],
        "win_paths": [],
        "mac_apps": [],
        "version_args": ["--version"],
        "cost_tier": "freemium",
        "access_interfaces": ["cli"],
        "known_skills": [],
        "default_good_for": "Deploying Cloudflare Workers, D1, KV, and R2 buckets.",
        "default_tags": ["cloudflare", "deploy", "cli"],
    },
]


def _default_skill_roots() -> list[Path]:
    home = Path.home()
    roots = [
        home / ".agents" / "skills",
        home / ".gemini" / "config" / "skills",
        home / ".claude" / "skills",
    ]
    plugins_dir = home / ".gemini" / "config" / "plugins"
    if plugins_dir.exists() and plugins_dir.is_dir():
        for plugin in plugins_dir.iterdir():
            sdir = plugin / "skills"
            if sdir.exists():
                roots.append(sdir)
    return roots


def scan_installed_skills(skill_roots: list[Path] | None = None) -> list[dict[str, str]]:
    """Return sorted list of installed skill names and paths."""
    roots = skill_roots if skill_roots is not None else _default_skill_roots()
    seen: dict[str, dict[str, str]] = {}
    for root in roots:
        if not root.exists() or not root.is_dir():
            continue
        try:
            for entry in root.iterdir():
                if not entry.is_dir():
                    continue
                skill_md = entry / "SKILL.md"
                if skill_md.exists():
                    seen.setdefault(entry.name, {"name": entry.name, "path": str(entry)})
        except OSError:
            continue
    return [seen[k] for k in sorted(seen)]


def scan_mcp_servers(mcp_config_path: Path | None = None) -> list[dict[str, Any]]:
    """Read server names and env-var NAMES (never values) from mcp_config.json."""
    cfg_path = mcp_config_path or (Path.home() / ".gemini" / "config" / "mcp_config.json")
    if not cfg_path.exists() or not cfg_path.is_file():
        return []
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return []
    servers = data.get("mcpServers") or {}
    if not isinstance(servers, dict):
        return []
    out: list[dict[str, Any]] = []
    for name in sorted(servers):
        entry = servers[name] if isinstance(servers[name], dict) else {}
        env_obj = entry.get("env") if isinstance(entry.get("env"), dict) else {}
        transport = "http" if (entry.get("url") or entry.get("serverUrl")) else "stdio"
        out.append(
            {
                "id": name,
                "transport": transport,
                "command": entry.get("command"),
                "env_var_names": sorted(str(k) for k in env_obj.keys()),
                "disabled": bool(entry.get("disabled", False)),
            }
        )
    return out


def _run_quick_cmd(cmd: list[str], timeout: int = 3) -> str | None:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        if not out:
            return None
        return out.splitlines()[0][:120]
    except Exception:
        return None


def detect_host_profile(run_cmd: Callable[..., str | None] = _run_quick_cmd) -> dict[str, Any]:
    """Detect OS, architecture, CPU count, and optional GPU summary."""
    sys_name = platform.system().lower()
    os_norm = "windows" if sys_name.startswith("win") else ("macos" if sys_name == "darwin" else "linux")
    profile: dict[str, Any] = {
        "os": os_norm,
        "platform": platform.platform(),
        "arch": platform.machine(),
        "cpu_count": os.cpu_count(),
        "gpu": None,
    }
    if os_norm in ("windows", "linux") and shutil.which("nvidia-smi"):
        gpu_line = run_cmd(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"], 3)
        if gpu_line:
            profile["gpu"] = gpu_line
    elif os_norm == "macos":
        chip = run_cmd(["sysctl", "-n", "machdep.cpu.brand_string"], 2)
        if chip:
            profile["gpu"] = chip
    return profile


def _expand_path_pattern(pattern: str) -> str:
    return os.path.expandvars(os.path.expanduser(pattern))


def _segment_matches(segment: str, needle: str) -> bool:
    if not needle:
        return False
    return (
        segment == needle
        or segment.startswith(needle + " ")
        or segment.startswith(needle + "-")
        or segment.startswith(needle + ".")
    )


def _extra_search_patterns(probe: dict[str, Any]) -> list[str]:
    """Return extra globs from EXTERNAL_TOOLS_EXTRA_GLOBS that belong to this tool.

    The variable is a path-separator-separated list (``;`` on Windows, ``:`` on
    POSIX). A pattern is included only when its filename or a path segment
    matches the tool id or a binary name.
    """
    raw = os.environ.get("EXTERNAL_TOOLS_EXTRA_GLOBS", "")
    if not raw.strip():
        return []
    needles = {str(probe.get("id") or "").lower()}
    needles.update(str(b).lower() for b in (probe.get("binaries") or []))
    needles.discard("")
    matched: list[str] = []
    for pat in raw.split(os.pathsep):
        pat = pat.strip().strip('"')
        if not pat:
            continue
        folded = pat.lower().replace("\\", "/")
        base = folded.replace("*", "").replace("?", "")
        name = Path(base).name
        stem = Path(base).stem
        segments = [seg for seg in folded.split("/") if seg]
        if stem in needles or name in needles or any(
            _segment_matches(seg, needle) for needle in needles for seg in segments
        ):
            matched.append(pat)
    return matched


def _resolve_tool_path(
    probe: dict[str, Any],
    os_norm: str,
    which_fn: Callable[[str], str | None],
    path_exists_fn: Callable[[str], bool],
    glob_fn: Callable[[str], list[str]],
) -> str | None:
    for b in probe.get("binaries") or []:
        found = which_fn(b)
        if found:
            return found
    candidates = list(probe.get("win_paths", []) if os_norm == "windows" else probe.get("mac_apps", []))
    candidates.extend(_extra_search_patterns(probe))
    for raw_pat in candidates:
        pat = _expand_path_pattern(raw_pat)
        if any(ch in pat for ch in "*?[]"):
            matches = sorted(glob_fn(pat), reverse=True)
            for m in matches:
                if path_exists_fn(m):
                    return m
        elif path_exists_fn(pat):
            return pat
    return None


def _probe_local_service(
    tool_id: str,
    url: str,
    http_opener: Callable[..., Any] | None = None,
    timeout: float = 1.5,
) -> dict[str, Any]:
    """Read-only localhost status probe. For ComfyUI, reads /system_stats only."""
    opener = http_opener if http_opener is not None else urllib.request.urlopen
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
        with opener(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw) if raw.strip() else {}
        sub_catalog: list[dict[str, Any]] = []
        if tool_id == "ollama":
            for m in data.get("models") or []:
                mname = m.get("name") or m.get("model")
                if mname:
                    sub_catalog.append(
                        {
                            "name": mname,
                            "modality": "llm_local",
                            "good_for": f"Local Ollama model {mname} (zero API cost).",
                            "cost_note": "$0 local inference",
                            "tags": ["local-ai", "ollama", "free"],
                        }
                    )
        elif tool_id == "lm-studio":
            for m in data.get("data") or []:
                mid = m.get("id")
                if mid:
                    sub_catalog.append(
                        {
                            "name": mid,
                            "modality": "llm_local",
                            "good_for": f"Local LM Studio model {mid} (zero API cost).",
                            "cost_note": "$0 local inference",
                            "tags": ["local-ai", "lm-studio", "free"],
                        }
                    )
        elif tool_id == "comfyui":
            # Read hardware/version metadata only; never query history/queue/images.
            sys_info = data.get("system") or {}
            v = sys_info.get("comfyui_version")
            return {"running": True, "service_version": v, "sub_catalog": []}
        return {"running": True, "sub_catalog": sub_catalog}
    except Exception:
        return {"running": False, "sub_catalog": []}


def scan_local_machine(
    *,
    probe_services: bool = False,
    mcp_config_path: Path | None = None,
    skill_roots: list[Path] | None = None,
    custom_probes: list[dict[str, Any]] | None = None,
    version_check: bool = False,
    which_fn: Callable[[str], str | None] = shutil.which,
    path_exists_fn: Callable[[str], bool] | None = None,
    glob_fn: Callable[[str], list[str]] = glob.glob,
    http_opener: Callable[..., Any] | None = None,
    host_profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Scan local machine for installed tools, skills, MCP servers, and local services."""
    exists_fn = path_exists_fn if path_exists_fn is not None else (lambda p: Path(p).exists())
    host = host_profile if host_profile is not None else detect_host_profile()
    os_norm = host.get("os", "windows")

    installed_skills = scan_installed_skills(skill_roots)
    skill_names = {s["name"] for s in installed_skills}
    mcp_servers = scan_mcp_servers(mcp_config_path)
    mcp_names = [m["id"] for m in mcp_servers]

    catalog = list(TOOL_CATALOG)
    if custom_probes:
        catalog.extend(custom_probes)

    found_tools: list[dict[str, Any]] = []
    for probe in catalog:
        exe_path = _resolve_tool_path(probe, os_norm, which_fn, exists_fn, glob_fn)
        service_info = {"running": False, "sub_catalog": []}
        if probe_services and probe.get("local_api_url"):
            service_info = _probe_local_service(
                probe["id"],
                probe["local_api_url"],
                http_opener=http_opener,
            )
        if not exe_path and not service_info.get("running"):
            continue

        version = None
        if version_check and exe_path and probe.get("version_args"):
            version = _run_quick_cmd([exe_path, *probe["version_args"]], timeout=3)

        linked_skills = [s for s in (probe.get("known_skills") or []) if s in skill_names]
        matched_mcps = [
            m for m in mcp_names if probe["id"].replace("-", "") in m.lower().replace("-", "").replace("_", "")
        ]
        interfaces = list(probe.get("access_interfaces") or ["cli"])
        if matched_mcps and "mcp" not in interfaces:
            interfaces.append("mcp")

        found_tools.append(
            {
                "id": probe["id"],
                "name": probe["name"],
                "category": probe["category"],
                "executable_path": exe_path or probe.get("local_api_url"),
                "version": version or service_info.get("service_version"),
                "cost_tier": probe.get("cost_tier", "free_local"),
                "access_interfaces": interfaces,
                "local_api_url": probe.get("local_api_url"),
                "service_running": bool(service_info.get("running")),
                "mcp_server_id": matched_mcps[0] if matched_mcps else None,
                "linked_skill": linked_skills[0] if linked_skills else None,
                "linked_skills": linked_skills,
                "good_for": probe.get("default_good_for", ""),
                "not_for": "",
                "best_for_tags": list(probe.get("default_tags") or []),
                "sub_catalog": service_info.get("sub_catalog") or [],
                "status": "installed",
            }
        )

    return {
        "scanned_at": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        "host": host,
        "tools": found_tools,
        "installed_skills": installed_skills,
        "mcp_servers": mcp_servers,
    }
