#!/usr/bin/env python3
"""Pre-edit hook bridge for agent-lock guard."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


SCRIPT_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = SCRIPT_DIR.parent
sys.path.insert(0, SCRIPTS_DIR.as_posix())

import agent_lock  # noqa: E402


PATCH_PATH_PREFIXES = (
    "*** Add File: ",
    "*** Update File: ",
    "*** Delete File: ",
    "*** Move to: ",
)


def load_hook_input() -> dict[str, Any]:
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError as exc:
        return {"_invalid": True, "_error": f"invalid_hook_json: {exc}"}
    if not isinstance(payload, dict):
        return {"_invalid": True, "_error": "invalid_hook_json: expected object"}
    return payload


def patch_text_from_command(command: str) -> str | None:
    start = command.find("*** Begin Patch")
    end = command.rfind("*** End Patch")
    if start == -1 or end == -1 or end < start:
        return None
    return command[start : end + len("*** End Patch")]


def extract_apply_patch_targets(command: str) -> tuple[list[str], str | None]:
    patch_text = patch_text_from_command(command)
    if patch_text is None:
        return [], "patch_markers_missing"

    targets: list[str] = []
    for line in patch_text.splitlines():
        for prefix in PATCH_PATH_PREFIXES:
            if line.startswith(prefix):
                value = line.removeprefix(prefix)
                if not value:
                    return [], "empty_patch_target"
                targets.append(value)
                break

    if not targets:
        return [], "patch_targets_missing"
    return targets, None


def canonicalize_codex_targets(paths: list[str], hook_input: dict[str, Any]) -> tuple[list[str], str | None]:
    cwd_value = hook_input.get("cwd")
    if not isinstance(cwd_value, str) or not cwd_value:
        return [], "missing_hook_cwd"

    cwd = Path(cwd_value)
    if not cwd.is_absolute():
        return [], "hook_cwd_not_absolute"
    try:
        cwd = cwd.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        return [], f"hook_cwd_resolution_failed: {exc}"
    if not cwd.is_dir():
        return [], "hook_cwd_not_directory"
    try:
        cwd.relative_to(agent_lock.REPO_ROOT)
    except ValueError:
        return [], "hook_cwd_outside_repo"

    canonical: list[str] = []
    for path in paths:
        raw = Path(path)
        candidate = raw if raw.is_absolute() else cwd / raw
        try:
            normalized, _ = agent_lock.normalize_path(candidate.as_posix())
        except agent_lock.PathPolicyError as exc:
            return [], str(exc)
        canonical.append(normalized)
    return canonical, None


def codex_deny(reason: str, details: dict[str, Any]) -> int:
    output = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        },
        "systemMessage": json.dumps(details, sort_keys=True),
    }
    print(json.dumps(output, sort_keys=True))
    return 0


def codex_context(message: str, details: dict[str, Any]) -> int:
    output = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "additionalContext": message,
        },
        "systemMessage": json.dumps(details, sort_keys=True),
    }
    print(json.dumps(output, sort_keys=True))
    return 0


def claude_deny(reason: str, details: dict[str, Any]) -> int:
    sys.stderr.write(f"{reason}\n")
    sys.stderr.write(json.dumps(details, sort_keys=True))
    sys.stderr.write("\n")
    return 2


def allow() -> int:
    return 0


def deny(agent: str, reason: str, details: dict[str, Any]) -> int:
    if agent == "codex":
        return codex_deny(reason, details)
    return claude_deny(reason, details)


def warning(agent: str, reason: str, details: dict[str, Any]) -> int:
    if agent == "codex":
        return codex_context(reason, details)
    sys.stderr.write(f"{reason}\n")
    return 0


def guard_paths(paths: list[str], *, agent: str, hook_input: dict[str, Any], warning_only: bool) -> int:
    actor = "claude-code" if agent == "claude-code" else "codex"
    try:
        payload = agent_lock.guard_targets(
            paths,
            actor=actor,
            session_id=hook_input.get("session_id"),
            fail_closed=not warning_only,
        )
    except Exception as exc:
        payload = {
            "ok": False,
            "decision": "deny",
            "reason_code": "registry_unavailable",
            "resolution": "human_required",
            "detail": f"{exc.__class__.__name__}: {exc}",
            "targets": paths,
        }
        if warning_only:
            return warning(agent, "agent-lock guard warning: registry_unavailable", payload)
        return deny(agent, "agent-lock guard denied edit: registry_unavailable", payload)
    if payload.get("decision") == "allow":
        if warning_only and payload.get("reason_code") != "allow":
            reason = f"agent-lock guard warning: {payload.get('reason_code')}"
            return warning(agent, reason, payload)
        return allow()
    reason = f"agent-lock guard denied edit: {payload.get('reason_code')}"
    if warning_only:
        return warning(agent, reason, payload)
    return deny(agent, reason, payload)


def handle_codex(hook_input: dict[str, Any], *, warning_only: bool) -> int:
    if hook_input.get("_invalid"):
        details = {"reason_code": "invalid_hook_input"}
        if warning_only:
            return warning("codex", hook_input["_error"], details)
        return deny("codex", hook_input["_error"], details)
    if hook_input.get("hook_event_name") != "PreToolUse":
        return allow()
    if hook_input.get("tool_name") != "apply_patch":
        return allow()

    tool_input = hook_input.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        details = {"decision": "deny", "reason_code": "unparseable_patch", "resolution": "human_required", "detail": "missing command"}
        if warning_only:
            return warning("codex", "agent-lock guard warning: unparseable_patch", details)
        return deny("codex", "agent-lock guard denied edit: unparseable_patch", details)

    paths, error = extract_apply_patch_targets(command)
    if error:
        details = {"decision": "deny", "reason_code": "unparseable_patch", "resolution": "human_required", "detail": error}
        if warning_only:
            return warning("codex", "agent-lock guard warning: unparseable_patch", details)
        return deny("codex", "agent-lock guard denied edit: unparseable_patch", details)
    paths, error = canonicalize_codex_targets(paths, hook_input)
    if error:
        details = {"decision": "deny", "reason_code": "invalid_target_path", "resolution": "human_required", "detail": error}
        if warning_only:
            return warning("codex", "agent-lock guard warning: invalid_target_path", details)
        return deny("codex", "agent-lock guard denied edit: invalid_target_path", details)
    return guard_paths(paths, agent="codex", hook_input=hook_input, warning_only=warning_only)


def handle_claude(hook_input: dict[str, Any], *, warning_only: bool) -> int:
    if hook_input.get("_invalid"):
        details = {"reason_code": "invalid_hook_input"}
        if warning_only:
            return warning("claude-code", hook_input["_error"], details)
        return deny("claude-code", hook_input["_error"], details)
    if hook_input.get("hook_event_name") != "PreToolUse":
        return allow()
    if hook_input.get("tool_name") not in {"Edit", "Write", "MultiEdit"}:
        return allow()

    tool_input = hook_input.get("tool_input")
    path = tool_input.get("file_path") if isinstance(tool_input, dict) else None
    if not isinstance(path, str) or not path:
        details = {"decision": "deny", "reason_code": "invalid_target_path", "resolution": "human_required", "detail": "missing file_path"}
        if warning_only:
            return warning("claude-code", "agent-lock guard warning: invalid_target_path", details)
        return deny("claude-code", "agent-lock guard denied edit: invalid_target_path", details)
    return guard_paths([path], agent="claude-code", hook_input=hook_input, warning_only=warning_only)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Bridge Codex / Claude Code pre-edit hooks to agent-lock guard.")
    parser.add_argument("--agent", choices=("codex", "claude-code"), required=True)
    parser.add_argument("--warning-only", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    hook_input = load_hook_input()
    if args.agent == "codex":
        return handle_codex(hook_input, warning_only=args.warning_only)
    return handle_claude(hook_input, warning_only=args.warning_only)


if __name__ == "__main__":
    raise SystemExit(main())
