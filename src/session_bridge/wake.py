"""Surface-aware peer wakeup for Antigravity CLI, App, and IDE conversations."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import ledger
from .adapters import antigravity

VALID_WAKE_MODES = ("auto", "resume", "spawn", "dispatch")
MAX_WAKE_DEPTH = 1


def _current_wake_depth() -> int:
    try:
        return int(os.environ.get("SESSION_BRIDGE_WAKE_DEPTH", "0").strip() or "0")
    except ValueError:
        return 0


def _resolve_agy_binary(agy_bin: Optional[str] = None) -> Optional[str]:
    if agy_bin:
        return agy_bin
    found = shutil.which("agy")
    if found:
        return found
    for cand in (
        Path.home() / ".local" / "bin" / "agy",
        Path.home() / ".gemini" / "antigravity" / "bin" / "agy",
    ):
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            continue
    return None


def build_spawn_prompt(
    *,
    target_id: str = "",
    reply_to: str = "claude",
    blind: bool = False,
    custom_prompt: str = "",
    task_slug: str = "",
    target_title: str = "",
    workspace: str = "",
) -> str:
    """Build a self-contained prompt for a fresh Antigravity responder turn."""
    lines: List[str] = [
        "You were woken via session-bridge to handle a cross-agent inbox request.",
        "",
        "Follow these steps:",
    ]
    if target_id:
        lines.append(
            f"1. Call `bridge_check_inbox(target=\"antigravity\", session_id=\"{target_id}\")` "
            "to read and acknowledge the waiting request(s)."
        )
        if blind:
            lines.append(
                f"2. BLIND MODE ENABLED: Do NOT call `read_antigravity_session` or inspect prior "
                f"conclusions from `{target_id}`. Analyze independently from source files and data only."
            )
        else:
            title_hint = f" ({target_title})" if target_title else ""
            lines.append(
                f"2. If you need prior context from the original Antigravity conversation{title_hint}, "
                f"call `read_antigravity_session(session=\"{target_id}\", mode=\"handoff\")`."
            )
    elif workspace.strip():
        lines.append(
            f"1. Call `bridge_check_inbox(target=\"antigravity\", workspace=\"{workspace.strip()}\")` "
            "to read waiting requests."
        )
    else:
        lines.append(
            "1. Call `bridge_check_inbox(target=\"antigravity\", include_broadcasts=True)` to read waiting requests."
        )

    step_num = 3 if target_id else 2
    if custom_prompt.strip():
        lines.append(f"{step_num}. Request focus: {custom_prompt.strip()}")
        step_num += 1
    if task_slug.strip():
        lines.append(
            f"{step_num}. Check `ledger_list_tasks(slug=\"{task_slug.strip()}\")` and update it if needed."
        )
        step_num += 1

    task_arg = f", task_slug=\"{task_slug.strip()}\"" if task_slug.strip() else ""
    lines.append(
        f"{step_num}. Send your complete findings/reply back to `{reply_to}` using "
        f"`bridge_send_message(recipient=\"{reply_to}\", sender=\"antigravity:wake\"{task_arg}, ...)`."
    )
    if target_id:
        step_num += 1
        lines.append(
            f"{step_num}. Also leave a brief `kind=\"note\"` summary addressed to "
            f"`recipient=\"{target_id}\"` so the original Antigravity App conversation sees what was done on its next turn."
        )
    return "\n".join(lines)


def _build_resume_prompt(target_id: str, reply_to: str, custom_prompt: str, task_slug: str) -> str:
    if custom_prompt.strip():
        return custom_prompt.strip()
    task_hint = f" for task `{task_slug.strip()}`" if task_slug.strip() else ""
    return (
        f"Check your session-bridge inbox (`bridge_check_inbox(target=\"antigravity\", "
        f"session_id=\"{target_id}\")`){task_hint}, handle the waiting request, and reply to `{reply_to}` "
        f"via `bridge_send_message`."
    )


def wake_peer(
    target: str = "antigravity",
    *,
    mode: str = "auto",
    reply_to: str = "claude",
    prompt: str = "",
    blind: bool = False,
    model: str = "",
    workspace: str = "",
    task_slug: str = "",
    title: str = "",
    timeout_seconds: int = 300,
    dry_run: bool = False,
    background: bool = False,
    agy_bin: Optional[str] = None,
    home: Optional[Path] = None,
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Wake an Antigravity peer using the safest mechanism for its surface."""
    clean_mode = (mode or "auto").strip().lower()
    if clean_mode not in VALID_WAKE_MODES:
        raise ValueError(f"mode must be one of {VALID_WAKE_MODES}, got {mode!r}")

    clean_target = (target or "antigravity").strip()
    target_meta: Optional[Dict[str, Any]] = None
    if clean_target.lower() not in ("antigravity", "agy") and len(clean_target) >= 6:
        target_meta = antigravity.resolve_antigravity_target(clean_target, home=home)

    target_id = str(target_meta["conversation_id"]) if target_meta else (
        "" if clean_target.lower() in ("antigravity", "agy") else clean_target
    )
    target_surface = str(target_meta["surface"]) if target_meta else ""
    target_title = str(target_meta["title"]) if target_meta else ""

    live_inbox = [
        w for w in ledger.list_watchers(data_dir=data_dir, kind="inbox")
        if ledger._recipient_matches(clean_target, w["target"], w["session_prefix"])
    ]
    live_dispatchers = ledger.list_dispatchers(data_dir=data_dir)

    if clean_mode == "auto":
        if live_inbox:
            return {
                "status": "already_live_watcher",
                "target": clean_target,
                "target_surface": target_surface,
                "watcher_pids": [int(w["pid"]) for w in live_inbox],
                "note": "An active wait-inbox watcher is already running for this target; bridge_send_message will wake it directly.",
            }
        if target_surface == "cli":
            resolved_mode = "resume"
        elif live_dispatchers:
            resolved_mode = "dispatch"
        else:
            resolved_mode = "spawn"
    else:
        resolved_mode = clean_mode

    if resolved_mode == "dispatch":
        if not live_dispatchers:
            return {
                "status": "error",
                "mode": "dispatch",
                "error": (
                    "No active in-App `agy-dispatcher` is running. Start `session-bridge agy-dispatcher` "
                    "inside an Antigravity App session, or use `mode='spawn'` for a headless `agy --print` turn."
                ),
            }
        payload = {
            "target_session": target_id,
            "target_title": target_title,
            "reply_to": reply_to,
            "blind": bool(blind),
            "model": model,
            "workspace": workspace,
            "task_slug": task_slug,
            "title": title,
            "prompt": prompt,
        }
        if dry_run:
            return {
                "status": "dry_run",
                "mode": "dispatch",
                "target_surface": target_surface,
                "dispatcher_pids": [int(w["pid"]) for w in live_dispatchers],
                "payload": payload,
            }
        sent = ledger.send_message(
            recipient="antigravity-dispatcher",
            sender=reply_to,
            kind="wake_request",
            task_slug=task_slug,
            subject=f"Wake request for {target_id[:8] if target_id else 'antigravity'}",
            body=json.dumps(payload, ensure_ascii=False),
            data_dir=data_dir,
            home=home,
        )
        return {
            "status": "dispatched",
            "mode": "dispatch",
            "target_surface": target_surface,
            **sent,
        }

    if resolved_mode == "resume":
        if target_surface in ("app", "ide"):
            return {
                "status": "error",
                "mode": "resume",
                "target_surface": target_surface,
                "error": (
                    f"Target conversation `{target_id}` lives on surface `{target_surface}` "
                    "(not `cli`). `agy --conversation` only sees ~/.gemini/antigravity-cli and fails with "
                    "'trajectory not found' on App/IDE threads. Use `mode='spawn'` or `mode='dispatch'`."
                ),
            }
        if not target_id:
            return {
                "status": "error",
                "mode": "resume",
                "error": "resume mode requires a CLI conversation ID or 6+ char prefix.",
            }

    depth = _current_wake_depth()
    if depth >= MAX_WAKE_DEPTH and not dry_run:
        return {
            "status": "blocked_by_wake_depth",
            "mode": resolved_mode,
            "wake_depth": depth,
            "max_wake_depth": MAX_WAKE_DEPTH,
            "error": "Refusing recursive headless wake (SESSION_BRIDGE_WAKE_DEPTH limit reached).",
        }

    agy_exe = _resolve_agy_binary(agy_bin)
    if not agy_exe:
        return {
            "status": "error",
            "mode": resolved_mode,
            "error": "Could not find `agy` executable on PATH or ~/.local/bin/agy.",
        }

    if resolved_mode == "resume":
        prompt_text = _build_resume_prompt(target_id, reply_to, prompt, task_slug)
        cmd = [agy_exe, "--conversation", target_id, "--print", prompt_text]
    else:
        prompt_text = build_spawn_prompt(
            target_id=target_id,
            reply_to=reply_to,
            blind=blind,
            custom_prompt=prompt,
            task_slug=task_slug,
            target_title=target_title,
            workspace=workspace,
        )
        cmd = [agy_exe, "--print", prompt_text]

    if model.strip():
        cmd.extend(["--model", model.strip()])
    if timeout_seconds > 0:
        cmd.extend(["--print-timeout", f"{int(timeout_seconds)}s"])

    dirs_to_add: List[str] = []
    if workspace.strip():
        dirs_to_add.append(workspace.strip())
    elif target_meta and target_meta.get("workspaces"):
        dirs_to_add.extend(str(w) for w in target_meta["workspaces"][:3] if w)
    for d in dirs_to_add:
        cmd.extend(["--add-dir", d])

    if dry_run:
        return {
            "status": "dry_run",
            "mode": resolved_mode,
            "target": clean_target,
            "target_id": target_id,
            "target_surface": target_surface,
            "blind": bool(blind),
            "command": cmd,
            "prompt": prompt_text,
        }

    child_env = os.environ.copy()
    child_env["SESSION_BRIDGE_WAKE_DEPTH"] = str(depth + 1)
    child_env["SESSION_BRIDGE_DISABLE_HOOK"] = "1"
    if data_dir is not None:
        child_env["SESSION_BRIDGE_DIR"] = str(data_dir)

    if background:
        proc = subprocess.Popen(
            cmd,
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return {
            "status": "spawned_background",
            "mode": resolved_mode,
            "pid": proc.pid,
            "target_id": target_id,
            "target_surface": target_surface,
            "blind": bool(blind),
        }

    proc_res = subprocess.run(
        cmd,
        env=child_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=max(30, int(timeout_seconds) + 30),
        check=False,
    )
    return {
        "status": "completed" if proc_res.returncode == 0 else "failed",
        "mode": resolved_mode,
        "returncode": proc_res.returncode,
        "target_id": target_id,
        "target_surface": target_surface,
        "blind": bool(blind),
        "stdout": proc_res.stdout[-4000:] if proc_res.stdout else "",
        "stderr": proc_res.stderr[-2000:] if proc_res.stderr else "",
    }
