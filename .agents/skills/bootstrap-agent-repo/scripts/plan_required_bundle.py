#!/usr/bin/env python3
"""Reconcile the opt-in Claude Code plan-required hook bundle."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from agent_lock_bundle import atomic_write, file_mode, group_fingerprint, json_bytes, load_json_bytes, path_safety_error


REPORT_VERSION = 1
BUNDLE_ID = "plan-required"
CONFIG_PATH = Path(".claude/settings.json")
ASSETS = (Path("scripts/hooks/plan_required_guard.py"),)
MODES = ("warning-only", "enforce")
SUCCESS_STATES = {"created", "upgraded", "merged", "already_configured"}
PREDECESSOR_ASSET_HASHES = {
    "scripts/hooks/plan_required_guard.py": {
        "682a6b2388586a26186256f47dea1fe5c02053fbbeb03cf552f77dd144f7bb25",
    }
}


def desired_group(mode: str) -> dict[str, Any]:
    return {
        "matcher": "Edit|Write|MultiEdit",
        "hooks": [
            {
                "type": "command",
                "command": f'python3 "${{CLAUDE_PROJECT_DIR}}/scripts/hooks/plan_required_guard.py" --mode {mode}',
                "statusMessage": "Checking required plan coverage",
            }
        ],
    }


def desired_config(mode: str) -> dict[str, Any]:
    return {"hooks": {"PreToolUse": [desired_group(mode)]}}


def hook_text(group: dict[str, Any]) -> str:
    return " ".join(str(hook.get(key, "")) for hook in group.get("hooks", []) for key in ("command", "args"))


def is_plan_required_group(group: dict[str, Any]) -> bool:
    return "plan_required_guard.py" in hook_text(group)


def is_agent_lock_group(group: dict[str, Any]) -> bool:
    return "agent_lock_guard.py" in hook_text(group)


def same_group(left: dict[str, Any], right: dict[str, Any]) -> bool:
    return group_fingerprint(left) == group_fingerprint(right)


def is_known_plan_required_group(group: dict[str, Any]) -> bool:
    return any(same_group(group, desired_group(mode)) for mode in MODES)


def merge_claude_config(current_data: bytes | None, mode: str) -> tuple[str, bytes | None, list[dict[str, Any]], str | None]:
    desired = desired_group(mode)
    if current_data is None:
        config = desired_config(mode)
        return "created", json_bytes(config), [{"event": "PreToolUse", "old": [], "new": [desired]}], None

    try:
        current = load_json_bytes(current_data, CONFIG_PATH.as_posix())
    except ValueError as exc:
        return "manual_required", None, [], str(exc)
    if current.get("disableAllHooks") is True:
        return "disabled_by_owner", None, [], "disableAllHooks is explicitly true"

    hooks = current.setdefault("hooks", {})
    groups = hooks.setdefault("PreToolUse", [])
    existing = [group for group in groups if is_plan_required_group(group)]
    if len(existing) > 1:
        return "manual_required", None, [], "multiple plan-required hook groups exist"
    if existing and not is_known_plan_required_group(existing[0]):
        return "manual_required", None, [], "unknown or partial plan-required hook configuration"
    if existing and same_group(existing[0], desired):
        before_lock = True
        for group in groups:
            if is_agent_lock_group(group):
                before_lock = False
                break
            if is_plan_required_group(group):
                break
        if before_lock:
            return "already_configured", None, [], None

    old = existing
    remaining = [group for group in groups if not is_plan_required_group(group)]
    insert_at = next((index for index, group in enumerate(remaining) if is_agent_lock_group(group)), len(remaining))
    hooks["PreToolUse"] = [*remaining[:insert_at], desired, *remaining[insert_at:]]
    operation = {"event": "PreToolUse", "old": old, "new": [desired]}
    return "merged", json_bytes(current), [operation], None


def source_asset_error(templates_root: Path, rel: Path) -> str | None:
    source = templates_root / rel
    if not source.is_file():
        return f"missing managed asset template: {rel.as_posix()}"
    if source.is_symlink():
        return f"managed asset template is symlink: {rel.as_posix()}"
    return None


def plan_asset_change(target_root: Path, templates_root: Path, rel: Path) -> tuple[bytes | None, str | None, str]:
    source = templates_root / rel
    target = target_root / rel
    safety = path_safety_error(target_root, rel)
    if safety:
        return None, safety, "manual_required"
    if target.exists() and target.is_symlink():
        return None, f"managed path is symlink: {rel.as_posix()}", "manual_required"
    desired = source.read_bytes()
    if not target.exists():
        return desired, None, "created"
    if target.is_dir():
        return None, f"managed path is directory: {rel.as_posix()}", "manual_required"
    observed = target.read_bytes()
    if observed == desired:
        return None, None, "already_configured"
    if hashlib.sha256(observed).hexdigest() in PREDECESSOR_ASSET_HASHES.get(rel.as_posix(), set()):
        return desired, None, "upgraded"
    return None, f"unknown or adopter-modified managed asset: {rel.as_posix()}", "manual_required"


def no_change_report(hooks: str, mode: str, *, dry_run: bool = False) -> dict[str, Any]:
    return {
        "report_version": REPORT_VERSION,
        "bundle_id": BUNDLE_ID,
        "requested": hooks,
        "mode": mode,
        "dry_run": dry_run,
        "overall": "no_change",
        "would_change": False,
        "planned_files": [],
        "agents": {"claude-code": {"reconcile": "not_selected", "configured": False, "reason": None}},
    }


def reconcile_plan_required_bundle(
    target_root: Path,
    templates_root: Path,
    hooks: str,
    mode: str,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    target_root = target_root.resolve()
    if hooks == "none":
        return no_change_report(hooks, mode, dry_run=dry_run)
    if hooks != "claude-code":
        raise ValueError(f"unsupported plan-required hook target: {hooks}")
    if mode not in MODES:
        raise ValueError(f"unsupported plan-required mode: {mode}")

    result: dict[str, Any] = {
        "report_version": REPORT_VERSION,
        "bundle_id": BUNDLE_ID,
        "requested": hooks,
        "mode": mode,
        "dry_run": dry_run,
        "overall": "blocked",
        "agents": {
            "claude-code": {
                "reconcile": "error",
                "configured": False,
                "configured_components": [],
                "managed_assets": [rel.as_posix() for rel in ASSETS],
                "reason": None,
            }
        },
    }
    agent = result["agents"]["claude-code"]

    for rel in ASSETS:
        error = source_asset_error(templates_root, rel)
        if error:
            agent["reconcile"] = "error"
            agent["reason"] = error
            result["overall"] = "error"
            return result

    pending: dict[Path, tuple[bytes, int]] = {}
    asset_states: list[str] = []
    for rel in ASSETS:
        content, reason, state = plan_asset_change(target_root, templates_root, rel)
        asset_states.append(state)
        if reason:
            agent["reconcile"] = state
            agent["reason"] = reason
            result["overall"] = "blocked"
            return result
        if content is not None:
            pending[rel] = (content, file_mode(templates_root / rel))

    config_target = target_root / CONFIG_PATH
    safety = path_safety_error(target_root, CONFIG_PATH)
    if safety:
        agent["reconcile"] = "manual_required"
        agent["reason"] = safety
        result["overall"] = "blocked"
        return result
    if config_target.exists() and config_target.is_symlink():
        agent["reconcile"] = "manual_required"
        agent["reason"] = f"managed config path is symlink: {CONFIG_PATH.as_posix()}"
        result["overall"] = "blocked"
        return result
    current_data = config_target.read_bytes() if config_target.exists() else None
    config_state, config_bytes, operations, reason = merge_claude_config(current_data, mode)
    if reason:
        agent["reconcile"] = config_state
        agent["reason"] = reason
        result["overall"] = "blocked"
        return result
    if config_bytes is not None:
        pending[CONFIG_PATH] = (config_bytes, file_mode(config_target))

    if not dry_run:
        for rel, (content, mode_bits) in pending.items():
            atomic_write(target_root / rel, content, mode_bits)

    would_change = bool(pending)
    wrote = would_change and not dry_run
    assets_configured = all(state == "already_configured" or (state in SUCCESS_STATES and not dry_run) for state in asset_states)
    config_configured = config_state == "already_configured" or (config_state in SUCCESS_STATES and not dry_run)
    configured = assets_configured and config_configured
    if all(state == "already_configured" for state in asset_states) and config_state == "already_configured":
        reconcile = "already_configured"
    elif config_state == "created" or "created" in asset_states:
        reconcile = "created"
    elif "upgraded" in asset_states:
        reconcile = "upgraded"
    else:
        reconcile = "merged"
    agent.update(
        {
            "reconcile": reconcile,
            "configured": configured,
            "configured_components": ["claude_pretooluse_plan_required"],
            "reason": None,
            "json_operations": operations,
        }
    )
    result["overall"] = "full_success" if wrote else "no_change"
    result["would_change"] = would_change
    result["planned_files"] = sorted(rel.as_posix() for rel in pending)
    if dry_run and config_state in SUCCESS_STATES and would_change:
        result["overall"] = "full_success"
    return result
