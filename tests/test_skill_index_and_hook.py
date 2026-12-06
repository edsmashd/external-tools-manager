"""Unit & integration tests for unified skill indexing, SESSION_MAP.md, and SessionStart hooks.

All tests run inside isolated TemporaryDirectory fixtures and never modify live
~/.external-tools-manager, ~/.gemini, or ~/.claude state.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import hook_installer  # noqa: E402
import indexing  # noqa: E402
import skill_scanner  # noqa: E402
import tools_ctl  # noqa: E402


def _write_skill(root: Path, folder: str, frontmatter: str, body: str = "# Body\n") -> Path:
    sdir = root / folder
    sdir.mkdir(parents=True, exist_ok=True)
    sfile = sdir / "SKILL.md"
    sfile.write_text(f"---\n{frontmatter.strip()}\n---\n\n{body}", encoding="utf-8")
    return sfile


class SkillIndexAndHookTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "ext_home"
        self.home.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _run_cli(self, *argv: str, home: Path | None = None) -> tuple[int, str, str]:
        env = dict(os.environ)
        env["EXTERNAL_TOOLS_HOME"] = str(home or self.home)
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "tools_ctl.py"), *argv],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr

    # 1. Pure-stdlib YAML frontmatter parser (single, quoted, folded >-, literal |)
    def test_parse_skill_frontmatter_variants(self) -> None:
        skills_dir = self.root / "skills"
        p1 = _write_skill(
            skills_dir,
            "single-line",
            'name: single-line\ndescription: "Quick single line skill"\ndisable-slash-command: true',
        )
        p2 = _write_skill(
            skills_dir,
            "folded-desc",
            "name: folded-desc\ndescription: >-\n  Build and verify video\n  workflows cleanly.",
        )
        p3 = _write_skill(
            skills_dir,
            "literal-desc",
            "name: literal-desc\ndescription: |\n  Line one.\n  Line two.",
        )

        m1 = skill_scanner.parse_skill_frontmatter(p1)
        m2 = skill_scanner.parse_skill_frontmatter(p2)
        m3 = skill_scanner.parse_skill_frontmatter(p3)

        self.assertEqual(m1["name"], "single-line")
        self.assertEqual(m1["description"], "Quick single line skill")
        self.assertTrue(m1["disable-slash-command"])
        self.assertEqual(m2["description"], "Build and verify video workflows cleanly.")
        self.assertIn("Line one.", m3["description"])
        self.assertIn("Line two.", m3["description"])

    # 2. Precedence deduplication, disabled plugins, tool linking & overlap detection
    def test_scan_skills_precedence_disabled_plugins_and_overlaps(self) -> None:
        fake_user = self.root / "fake_user"
        ag_skills = fake_user / ".agents" / "skills"
        plug_dir = fake_user / ".gemini" / "config" / "plugins"
        cfg_file = fake_user / ".gemini" / "config" / "config.json"
        cfg_file.parent.mkdir(parents=True, exist_ok=True)
        cfg_file.write_text(
            json.dumps({"plugins": {"off-plugin": {"enabled": False}}}),
            encoding="utf-8",
        )

        _write_skill(
            ag_skills,
            "shared-skill",
            "name: shared-skill\ndescription: Global shared skill for video editing with ffmpeg",
        )
        _write_skill(
            plug_dir / "on-plugin" / "skills",
            "blender-helper",
            "name: blender-helper\ndescription: Render 3D Blender Cycles scenes locally.",
        )
        _write_skill(
            plug_dir / "on-plugin" / "skills",
            "video-helper-a",
            "name: video-helper-a\ndescription: Edit YouTube documentary video timeline with waveform voiceover cuts.",
        )
        _write_skill(
            plug_dir / "on-plugin" / "skills",
            "video-helper-b",
            "name: video-helper-b\ndescription: Edit YouTube documentary video timeline with waveform voiceover cuts and b-roll.",
        )
        _write_skill(
            plug_dir / "off-plugin" / "skills",
            "hidden-skill",
            "name: hidden-skill\ndescription: Should never load because plugin is disabled.",
        )

        ws = self.root / "workspace"
        _write_skill(
            ws / ".agents" / "skills",
            "shared-skill",
            "name: shared-skill\ndescription: Workspace override wins over global skill.",
        )

        roots = skill_scanner.default_skill_roots(
            include_plugins=True,
            config_path=cfg_file,
            home_dir=fake_user,
        )
        local_tools = [{"id": "blender", "linked_skill": "blender-helper"}]
        skills = skill_scanner.scan_skills(
            skill_roots=roots,
            workspace_paths=[ws],
            local_tools=local_tools,
        )

        by_id = {s["id"]: s for s in skills}
        self.assertIn("shared-skill", by_id)
        self.assertEqual(by_id["shared-skill"]["source_kind"], "workspace")
        self.assertIn("Workspace override", by_id["shared-skill"]["description"])
        self.assertNotIn("hidden-skill", by_id)
        self.assertEqual(by_id["blender-helper"]["linked_tools"], ["blender"])
        self.assertEqual(by_id["blender-helper"]["domain"], "3d_and_worlds")

        overlaps = skill_scanner.detect_skill_overlaps(skills, threshold=0.3)
        pairs = {(o["skill_a"], o["skill_b"]) for o in overlaps}
        self.assertIn(("video-helper-a", "video-helper-b"), pairs)

    # 3. Schema v3 -> v4 upgrade, SESSION_MAP.md cap, routing rules & secret validation
    def test_v3_to_v4_upgrade_session_map_and_routing_rules(self) -> None:
        # Write a legacy Schema v3 registry
        v3 = {
            "schema_version": 3,
            "updated_at": "2026-01-01T00:00:00Z",
            "host_profile": {"os": "windows", "arch": "AMD64"},
            "wallets": [],
            "apis": [],
            "consumers": [],
            "local_tools": [
                {
                    "id": "ffmpeg",
                    "name": "FFmpeg",
                    "category": "3d_creative",
                    "executable_path": "/usr/bin/ffmpeg",
                    "cost_tier": "free_local",
                    "access_interfaces": ["cli"],
                    "linked_skill": "example-video-skill",
                    "good_for": "Local audio/video transcoding.",
                    "best_for_tags": ["video", "ffmpeg"],
                    "sub_catalog": [],
                    "status": "installed",
                }
            ],
            "directories": [],
            "accounts": [],
        }
        (self.home / "registry.json").write_text(json.dumps(v3), encoding="utf-8")
        reg = tools_ctl.load_registry(self.home)
        self.assertEqual(reg["skills"], [])
        self.assertIn("disambiguations", reg["routing_rules"])

        rc, out, err = self._run_cli(
            "add-routing-rule",
            "--kind", "disambiguation",
            "--id", "cut-vs-edit",
            "--when", "trimming talking head silence",
            "--prefer", "example-video-skill",
            "--avoid", "manual-ffmpeg",
            "--note", "Waveform edge cuts first",
        )
        self.assertEqual(rc, 0, err)
        rc, out, err = self._run_cli(
            "add-routing-rule",
            "--kind", "combo",
            "--id", "x-post",
            "--when", "publishing to X",
            "--sequence", "example-draft,example-publish",
        )
        self.assertEqual(rc, 0, err)

        session_map = (self.home / "SESSION_MAP.md").read_text(encoding="utf-8")
        self.assertIn("Unified Capability & Skill Session Map", session_map)
        self.assertIn("example-video-skill", session_map)
        self.assertIn("example-draft -> example-publish", session_map)
        self.assertIn("ffmpeg", session_map)

        # Enforce hard byte-cap even with 80 synthetic skills
        many_skills = [
            {
                "id": f"skill-{i:02d}",
                "name": f"skill-{i:02d}",
                "description": f"Automated workflow number {i} for testing compact byte budget enforcement across many domains.",
                "domain": "engineering_and_code" if i % 2 == 0 else "automation_and_ops",
                "source_kind": "global_agents",
                "plugin_name": None,
                "linked_tools": [],
                "best_for_tags": ["test"],
            }
            for i in range(80)
        ]
        reg2 = tools_ctl.load_registry(self.home)
        reg2["skills"] = many_skills
        idx = indexing.build_tool_index(reg2)
        capped = indexing.render_session_map_md(idx, max_bytes=3200)
        self.assertLessEqual(len(capped.encode("utf-8")), 3200)

        rc_val, out_val, _ = self._run_cli("validate")
        self.assertEqual(rc_val, 0, out_val)
        self.assertTrue(json.loads(out_val)["ok"])

    # 4. search --type skill and list skills
    def test_search_and_list_skills(self) -> None:
        rc, _, err = self._run_cli("init")
        self.assertEqual(rc, 0, err)
        reg = tools_ctl.load_registry(self.home)
        reg["skills"] = [
            {
                "id": "neon-db-helper",
                "name": "neon-db-helper",
                "description": "Postgres SQL migrations and Neon serverless branching.",
                "domain": "engineering_and_code",
                "source_kind": "global_agents",
                "source_root": "/tmp/skills",
                "skill_path": "/tmp/skills/neon-db-helper/SKILL.md",
                "plugin_name": None,
                "linked_tools": [],
                "best_for_tags": ["postgres", "neon", "sql"],
                "disable_slash_command": False,
                "status": "active",
                "mtime": 1.0,
            }
        ]
        tools_ctl.save_registry(self.home, reg)
        tools_ctl._refresh_derived_files(self.home, reg)

        rc, out, err = self._run_cli("search", "postgres", "--type", "skill", "--format", "json")
        self.assertEqual(rc, 0, err)
        data = json.loads(out)
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["matches"][0]["uid"], "skill:neon-db-helper")

        rc, out, err = self._run_cli("list", "skills", "--format", "json")
        self.assertEqual(rc, 0, err)
        rows = json.loads(out)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "neon-db-helper")

    # 5. session_start_hook.py (Antigravity + workspace overlay, Claude Code, Secret Guard)
    def test_session_start_hook_antigravity_claude_and_secret_guard(self) -> None:
        rc, _, err = self._run_cli("init")
        self.assertEqual(rc, 0, err)

        ws = self.root / "my_project"
        _write_skill(
            ws / ".agents" / "skills",
            "repo-deploy-skill",
            "name: repo-deploy-skill\ndescription: Deploy this specific repo cleanly to staging.",
        )

        env = dict(os.environ)
        env["EXTERNAL_TOOLS_HOME"] = str(self.home)

        ag_stdin = json.dumps(
            {
                "hookEventName": "SessionStart",
                "conversationId": "conv-123",
                "workspacePaths": [str(ws)],
            }
        )
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "session_start_hook.py")],
            input=ag_stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        ag_out = json.loads(proc.stdout)
        msg = ag_out["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Active Workspace Skills", msg)
        self.assertIn("repo-deploy-skill", msg)
        # Global SESSION_MAP.md on disk must remain clean (not polluted by transient workspace skill)
        disk_map = (self.home / "SESSION_MAP.md").read_text(encoding="utf-8")
        self.assertNotIn("repo-deploy-skill", disk_map)

        # Claude Code payload
        cl_stdin = json.dumps({"hook_event_name": "SessionStart", "session_id": "sess-1"})
        proc_cl = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "session_start_hook.py")],
            input=cl_stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        self.assertEqual(proc_cl.returncode, 0, proc_cl.stderr)
        cl_out = json.loads(proc_cl.stdout)
        self.assertEqual(cl_out["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertIn("Unified Capability & Skill Session Map", cl_out["hookSpecificOutput"]["additionalContext"])

        # Secret guard: tamper SESSION_MAP.md with a fake sk- key and verify hook refuses injection
        (self.home / "SESSION_MAP.md").write_text(
            "oops sk-proj-1234567890abcdef1234567890abcdef\n",
            encoding="utf-8",
        )
        # Touch SESSION_MAP.md newer than registry/skills so hook reads it directly
        os.utime(self.home / "SESSION_MAP.md", (4102444800, 4102444800))
        proc_sec = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "session_start_hook.py")],
            input=json.dumps({"hookEventName": "SessionStart", "conversationId": "conv-sec"}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        self.assertEqual(proc_sec.returncode, 0)
        sec_msg = json.loads(proc_sec.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Blocked by Secret Guard", sec_msg)
        self.assertNotIn("sk-proj-", sec_msg)

    # 6. hook_installer.py + cmd /c execution + full bootstrap
    def test_hook_installer_and_bootstrap_end_to_end(self) -> None:
        plugin_dir = self.root / "ag_plugins" / "external-tools-session-map"
        claude_cfg = self.root / "claude" / "settings.json"
        claude_cfg.parent.mkdir(parents=True, exist_ok=True)
        claude_cfg.write_text(
            json.dumps(
                {
                    "theme": "dark",
                    "hooks": {
                        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo ok"}]}]
                    },
                }
            ),
            encoding="utf-8",
        )

        rc, out, err = self._run_cli(
            "bootstrap",
            "--install-hook",
            "--target", "both",
            "--plugin-dir", str(plugin_dir),
            "--claude-settings", str(claude_cfg),
            "--format", "json",
        )
        self.assertEqual(rc, 0, err)
        boot = json.loads(out)
        self.assertTrue(boot["ok"])
        self.assertEqual(boot["schema_version"], 4)
        self.assertGreater(boot["session_map_bytes"], 100)
        self.assertTrue((plugin_dir / "plugin.json").exists())
        self.assertTrue((plugin_dir / "hooks.json").exists())

        hooks_data = json.loads((plugin_dir / "hooks.json").read_text(encoding="utf-8"))
        hook_cmd = hooks_data["external-tools-session-map"]["SessionStart"][0]["command"]

        # Execute the exact generated command via the OS shell (cmd /c on Windows, sh -c on POSIX)
        env = dict(os.environ)
        env["EXTERNAL_TOOLS_HOME"] = str(self.home)
        proc = subprocess.run(
            hook_cmd,
            shell=True,
            input=json.dumps({"hookEventName": "SessionStart", "conversationId": "cmd-c-test"}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        parsed = json.loads(proc.stdout)
        self.assertIn("Unified Capability & Skill Session Map", parsed["injectSteps"][0]["systemMessage"]["systemMessage"])

        # Double-install Claude hook is idempotent and preserves PreToolUse + theme
        hook_installer.install_claude_hook(SCRIPTS_DIR / "session_start_hook.py", settings_path=claude_cfg)
        c_data = json.loads(claude_cfg.read_text(encoding="utf-8"))
        self.assertEqual(c_data["theme"], "dark")
        self.assertEqual(len(c_data["hooks"]["PreToolUse"]), 1)
        self.assertEqual(len(c_data["hooks"]["SessionStart"]), 1)

        # Uninstall cleans up both without damaging other settings
        rc_u, _, err_u = self._run_cli(
            "install-hook",
            "--uninstall",
            "--target", "both",
            "--plugin-dir", str(plugin_dir),
            "--claude-settings", str(claude_cfg),
        )
        self.assertEqual(rc_u, 0, err_u)
        self.assertFalse(plugin_dir.exists())
        c_after = json.loads(claude_cfg.read_text(encoding="utf-8"))
        self.assertNotIn("SessionStart", c_after.get("hooks", {}))
        self.assertEqual(len(c_after["hooks"]["PreToolUse"]), 1)

    # 7. scan-skills --audit-overlaps recommends consolidate-skillz handoff when overlaps exist
    def test_scan_skills_overlap_recommends_consolidate_skillz(self) -> None:
        ws = self.root / "overlap_ws"
        _write_skill(
            ws / ".agents" / "skills",
            "alpha-overlap-test",
            "name: alpha-overlap-test\ndescription: Edit YouTube documentary timeline with waveform voiceover cuts and b-roll assembly.",
        )
        _write_skill(
            ws / ".agents" / "skills",
            "beta-overlap-test",
            "name: beta-overlap-test\ndescription: Edit YouTube documentary timeline with waveform voiceover cuts and b-roll polish.",
        )
        rc, out, err = self._run_cli(
            "scan-skills",
            "--workspace", str(ws),
            "--no-plugins",
            "--audit-overlaps",
            "--format", "json",
        )
        self.assertEqual(rc, 0, err)
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertGreaterEqual(len(data["overlaps"]), 1)
        self.assertEqual(data["recommended_handoff"]["skill"], "consolidate-skillz")
        self.assertEqual(data["recommended_handoff"]["repo"], "https://github.com/edsmashd/consolidate-skillz")

    # 8. default SESSION_MAP.md pins the Skill Check disclosure principle
    def test_default_session_map_includes_skill_check_principle(self) -> None:
        rc, _, err = self._run_cli("init")
        self.assertEqual(rc, 0, err)
        session_map = (self.home / "SESSION_MAP.md").read_text(encoding="utf-8")
        self.assertIn("Skill Check (Job/Phase Start)", session_map)
        self.assertIn("avoided", session_map.lower())


if __name__ == "__main__":
    unittest.main()
