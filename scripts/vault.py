"""Owner-locked local secret vault and git-repo exclusion guardrails.

Zone B storage (`<EXTERNAL_TOOLS_HOME>/vault/secrets.env`) keeps API keys,
tokens, and account credentials in one secure machine-local environment that:
1. Must NEVER live inside any Git repository (`assert_outside_git_repo`).
2. Carries defensive `.gitignore` (`*`) shields in both home and vault dirs.
3. Locks filesystem permissions to owner-only (`icacls` on Windows, `0700`/`0600` on POSIX).
4. Never returns raw secret values from `vault_set` or `vault_list`.
"""

from __future__ import annotations

import getpass
import os
import re
import subprocess
from pathlib import Path
from typing import Any


KEY_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,95}$")


def find_enclosing_git_repo(path: Path) -> Path | None:
    """Return the nearest ancestor (or self) containing `.git`, or None."""
    cur = path.expanduser().resolve()
    for candidate in (cur, *cur.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def assert_outside_git_repo(home_dir: Path) -> None:
    """Refuse operation if `home_dir` is inside any Git repository."""
    repo = find_enclosing_git_repo(home_dir)
    if repo is not None:
        raise ValueError(
            f"Refusing to place External Tools Manager home '{home_dir}' inside Git repository '{repo}'. "
            "Set EXTERNAL_TOOLS_HOME outside all repositories (default: ~/.external-tools-manager)."
        )


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def ensure_gitignore_shield(home_dir: Path) -> None:
    """Ensure defensive `.gitignore` (`*`) files exist in home and vault dirs."""
    home_dir.mkdir(parents=True, exist_ok=True)
    vdir = home_dir / "vault"
    vdir.mkdir(parents=True, exist_ok=True)
    shield = "# External Tools Manager: never commit local state or secrets\n*\n"
    for target in (home_dir / ".gitignore", vdir / ".gitignore"):
        if not target.exists() or target.read_text(encoding="utf-8", errors="replace") != shield:
            _atomic_write_text(target, shield)


def _windows_current_principal() -> str:
    domain = os.environ.get("USERDOMAIN")
    user = os.environ.get("USERNAME") or getpass.getuser()
    if domain and user:
        return f"{domain}\\{user}"
    return user


def lock_owner_permissions(path: Path, is_dir: bool = False) -> dict[str, Any]:
    """Restrict filesystem ACLs/permissions to the current user only."""
    if os.name == "nt":
        principal = _windows_current_principal()
        grant = f"{principal}:(OI)(CI)F" if is_dir else f"{principal}:(F)"
        cmd = ["icacls", str(path), "/inheritance:r", "/grant:r", grant]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                check=False,
            )
            ok = proc.returncode == 0
            detail = (proc.stdout or proc.stderr or "").strip().splitlines()[0] if (proc.stdout or proc.stderr) else ""
            return {"ok": ok, "method": "icacls", "detail": detail[:160]}
        except Exception as exc:
            return {"ok": False, "method": "icacls", "detail": str(exc)[:160]}
    else:
        mode = 0o700 if is_dir else 0o600
        try:
            os.chmod(path, mode)
            return {"ok": True, "method": "chmod", "detail": oct(mode)}
        except OSError as exc:
            return {"ok": False, "method": "chmod", "detail": str(exc)[:160]}


def vault_dir(home_dir: Path) -> Path:
    return home_dir / "vault"


def vault_file(home_dir: Path) -> Path:
    return home_dir / "vault" / "secrets.env"


def validate_key_name(name: str) -> str:
    clean = str(name or "").strip()
    if not KEY_NAME_RE.match(clean):
        raise ValueError(
            f"Invalid vault key name '{name}'. Must match ^[A-Z][A-Z0-9_]{{1,95}}$ (e.g. OPENROUTER_API_KEY)."
        )
    return clean


def _format_env_value(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _unquote_env_value(raw: str) -> str:
    val = raw.strip()
    if len(val) >= 2 and val[0] == val[-1] == '"':
        inner = val[1:-1]
        return inner.replace('\\"', '"').replace("\\\\", "\\")
    if len(val) >= 2 and val[0] == val[-1] == "'":
        return val[1:-1]
    return val


def vault_read_all(home_dir: Path) -> dict[str, str]:
    """Read all KEY=VALUE pairs from vault/secrets.env into memory only."""
    vf = vault_file(home_dir)
    if not vf.exists() or not vf.is_file():
        return {}
    out: dict[str, str] = {}
    for raw_line in vf.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k_clean = k.strip()
        if KEY_NAME_RE.match(k_clean):
            out[k_clean] = _unquote_env_value(v)
    return out


def vault_get(home_dir: Path, name: str) -> str | None:
    """In-memory lookup of a single secret by name."""
    clean = str(name or "").strip()
    if not clean:
        return None
    return vault_read_all(home_dir).get(clean)


def _write_vault_map(home_dir: Path, mapping: dict[str, str]) -> dict[str, Any]:
    vdir = vault_dir(home_dir)
    vf = vault_file(home_dir)
    vdir.mkdir(parents=True, exist_ok=True)
    ensure_gitignore_shield(home_dir)
    lines = ["# External Tools Manager Vault (owner-only; never commit or index)"]
    for k in sorted(mapping):
        lines.append(f"{k}={_format_env_value(mapping[k])}")
    _atomic_write_text(vf, "\n".join(lines) + "\n")
    dir_acl = lock_owner_permissions(vdir, is_dir=True)
    file_acl = lock_owner_permissions(vf, is_dir=False)
    return {"dir_acl": dir_acl, "file_acl": file_acl}


def _last4(value: str) -> str:
    return value[-4:] if len(value) >= 4 else "****"


def vault_set(home_dir: Path, name: str, value: str) -> dict[str, Any]:
    """Store or update a secret in vault/secrets.env; never returns raw value."""
    assert_outside_git_repo(home_dir)
    clean_name = validate_key_name(name)
    if value is None or not str(value):
        raise ValueError("Secret value cannot be empty.")
    val_str = str(value).rstrip("\r\n")
    if "\n" in val_str or "\r" in val_str:
        raise ValueError("Secret value must be a single line (no embedded newlines).")
    data = vault_read_all(home_dir)
    data[clean_name] = val_str
    acl_info = _write_vault_map(home_dir, data)
    return {
        "ok": True,
        "name": clean_name,
        "secret_ref": f"vault:{clean_name}",
        "key_last4": _last4(val_str),
        "acl": acl_info,
    }


def vault_delete(home_dir: Path, name: str) -> bool:
    """Remove a key from vault/secrets.env atomically."""
    assert_outside_git_repo(home_dir)
    clean_name = validate_key_name(name)
    data = vault_read_all(home_dir)
    if clean_name not in data:
        return False
    del data[clean_name]
    _write_vault_map(home_dir, data)
    return True


def vault_list(home_dir: Path) -> list[dict[str, str]]:
    """List stored vault key names and last4 metadata (never secret values)."""
    data = vault_read_all(home_dir)
    return [
        {
            "name": k,
            "secret_ref": f"vault:{k}",
            "key_last4": _last4(data[k]),
        }
        for k in sorted(data)
    ]
