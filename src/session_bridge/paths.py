"""Canonical filesystem paths, confinement checks, and strict file permissions."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple


def _resolve_home(home: Optional[Path] = None) -> Path:
    return Path(home) if home is not None else Path.home()


def bridge_data_dir(home: Optional[Path] = None) -> Path:
    """Return the bridge runtime data directory (`0700`).

    When ``home`` is omitted, honors ``SESSION_BRIDGE_DIR`` if set.
    """
    if home is None:
        override = os.environ.get("SESSION_BRIDGE_DIR", "").strip()
        if override:
            return Path(override).expanduser()
    return _resolve_home(home) / ".local" / "share" / "session-bridge"


def claude_roots(home: Optional[Path] = None) -> Dict[str, Path]:
    base = _resolve_home(home)
    claude_dir = base / ".claude"
    return {
        "base_dir": claude_dir,
        "sessions_dir": claude_dir / "sessions",
        "projects_dir": claude_dir / "projects",
        "history_file": claude_dir / "history.jsonl",
        "side_notes_dir": base / "Library" / "Application Support" / "Claude" / "side-session-notes",
        "mcp_config": base / ".claude.json",
        "settings_file": claude_dir / "settings.json",
        "skill_file": claude_dir / "skills" / "session-handoff" / "SKILL.md",
    }


def antigravity_app_dirs(home: Optional[Path] = None) -> List[Tuple[str, Path]]:
    gemini_dir = _resolve_home(home) / ".gemini"
    return [
        ("cli", gemini_dir / "antigravity-cli"),
        ("app", gemini_dir / "antigravity"),
        ("ide", gemini_dir / "antigravity-ide"),
    ]


def antigravity_config_roots(home: Optional[Path] = None) -> Dict[str, Path]:
    config_dir = _resolve_home(home) / ".gemini" / "config"
    return {
        "config_dir": config_dir,
        "mcp_config": config_dir / "mcp_config.json",
        "hooks_file": config_dir / "hooks.json",
        "skill_file": config_dir / "skills" / "session-handoff" / "SKILL.md",
    }


def codex_roots(home: Optional[Path] = None) -> Dict[str, Path]:
    codex_dir = _resolve_home(home) / ".codex"
    return {
        "base_dir": codex_dir,
        "sessions_dir": codex_dir / "sessions",
        "history_file": codex_dir / "history.jsonl",
        "config_file": codex_dir / "config.toml",
        "skill_file": codex_dir / "skills" / "session-handoff" / "SKILL.md",
    }


def gemini_roots(home: Optional[Path] = None) -> Dict[str, Path]:
    gemini_dir = _resolve_home(home) / ".gemini"
    return {
        "base_dir": gemini_dir,
        "tmp_dir": gemini_dir / "tmp",
        "projects_file": gemini_dir / "projects.json",
        "settings_file": gemini_dir / "settings.json",
        "skill_file": gemini_dir / "skills" / "session-handoff" / "SKILL.md",
    }


def resolve_confined_path(
    candidate: Path,
    allowed_roots: Sequence[Path],
    *,
    must_be_file: bool = False,
    must_be_dir: bool = False,
) -> Optional[Path]:
    """Resolve ``candidate`` and ensure it resides strictly inside one of ``allowed_roots``.

    Symlinks and ``..`` segments are resolved before checking containment so a symlink
    inside a canonical session directory pointing elsewhere on disk is rejected.
    """
    try:
        resolved = candidate.resolve(strict=False)
    except OSError:
        return None

    in_bounds = False
    for root in allowed_roots:
        try:
            resolved_root = root.resolve(strict=False)
        except OSError:
            continue
        if resolved == resolved_root or resolved_root in resolved.parents:
            in_bounds = True
            break

    if not in_bounds:
        return None
    try:
        if must_be_file and not resolved.is_file():
            return None
        if must_be_dir and not resolved.is_dir():
            return None
    except OSError:
        return None
    return resolved


def chmod_dir_0700(path: Path) -> None:
    try:
        path.chmod(0o700)
    except OSError:
        pass


def chmod_file_0600(path: Path) -> None:
    try:
        if path.exists():
            path.chmod(0o600)
    except OSError:
        pass


def enforce_db_permissions(data_dir: Path, db_path: Path) -> None:
    """Enforce ``0700`` on ``data_dir`` and ``0600`` on ``bridge.db`` plus ``-wal`` / ``-shm``."""
    chmod_dir_0700(data_dir)
    for target in (db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm")):
        chmod_file_0600(target)


def pid_alive(pid: Optional[int]) -> bool:
    """Return True if ``pid`` refers to a currently running process.

    Uses ``OpenProcess`` + ``GetExitCodeProcess`` on Windows because
    ``os.kill(pid, 0)`` sends ``CTRL_C_EVENT`` there instead of probing.
    """
    if pid is None or isinstance(pid, bool):
        return False
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return False
    if pid_int <= 0:
        return False

    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        process_query_limited_info = 0x1000
        error_access_denied = 5
        still_active = 259

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        handle = kernel32.OpenProcess(process_query_limited_info, False, pid_int)
        if not handle:
            return ctypes.get_last_error() == error_access_denied
        try:
            exit_code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == still_active
        finally:
            kernel32.CloseHandle(handle)

    try:
        os.kill(pid_int, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False
