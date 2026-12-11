#!/usr/bin/env python3
"""Reconcile the project-owned agent-lock hook bundle."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import tomllib
except ImportError:  # Older Python can still reconcile; unknown TOML stays manual.
    tomllib = None


BUNDLE_ID = "agent-lock"
BUNDLE_VERSION = 5
REPORT_VERSION = 1
AGENTS = ("codex", "claude-code")
CONFIG_PATHS = {
    "codex": Path(".codex/hooks.json"),
    "claude-code": Path(".claude/settings.json"),
}
CODEX_FEATURE_CONFIG = Path(".codex/config.toml")
COMMON_ASSETS = (
    Path("scripts/agent-lock"),
    Path("scripts/agent_lock.py"),
    Path("scripts/hooks/agent_capture_session.py"),
    Path("scripts/hooks/agent_lock_guard.py"),
)
AGENT_ASSETS = {
    "codex": (*COMMON_ASSETS, Path("scripts/hooks/agent_claim_session.py")),
    "claude-code": (*COMMON_ASSETS, Path("scripts/hooks/agent_claim_session.py")),
}
# Known content hashes of managed assets from earlier bundle generations.
# An observed asset matching any generation here is upgraded in place;
# anything else is treated as adopter-modified and becomes manual_required.
PREDECESSOR_ASSET_HASHES: dict[int, dict[str, str]] = {
    4: {
        "scripts/agent-lock": "fd2109a666d8a973abc3c56a99506b514aab58ac2c5fbb6fd6259a62a3fc410f",
        "scripts/agent_lock.py": "2f349384003df067be0a9a1e5e3e77c1d2355ea6c5f15c866ef0611055b37594",
        "scripts/hooks/agent_capture_session.py": "d019dfd9dae53694b04cb1e50150b72e694851aede2e63c07f9e71a8a4741f5a",
        "scripts/hooks/agent_lock_guard.py": "ae06b454af005a55863689b876da50c0a86d3a34e695315c4fe88a3f1adf99b6",
        "scripts/hooks/agent_claim_session.py": "1d66222a2b41f242639db0a924f552d7b339433d46c5807f922103ef49ba5e78",
    },
    0: {
        "scripts/agent-lock": "fd2109a666d8a973abc3c56a99506b514aab58ac2c5fbb6fd6259a62a3fc410f",
        "scripts/agent_lock.py": "566ee552fe186e889dd3690826eee13c96b04d6330a4eaf5529e883da892d37d",
        "scripts/hooks/agent_capture_session.py": "80ead8cd5560021d1a2d32c96f2599aa232e5d2e0ce7bb327b2e0013ec79ca95",
        "scripts/hooks/agent_lock_guard.py": "aa574c394c464ebf6250e4d9b963b52ac5af9d35271df38204b2afe2761720c2",
    },
    1: {
        "scripts/hooks/agent_capture_session.py": "8edc7198ea203c38dad95ccdef0591058799dd5378783227fb74b98b60e39082",
        "scripts/hooks/agent_claim_session.py": "71d6a17855f50abf49c9162d17acff3c419142f5106181a5674686f48466dbda",
    },
    2: {
        "scripts/agent_lock.py": "0412701ff00d1980eb7023563e4e663c9081c7c98b624e52f343484dca8d46b4",
        "scripts/hooks/agent_lock_guard.py": "00f4e4e378ff7becc4624682a7c50e385d5a5dc3a142d6c1415217c7604702ee",
    },
    3: {
        "scripts/agent_lock.py": "44f0cd3a02419c59216305373da8b7f96607487c03d00e4582ddd9677154d29f",
        "scripts/hooks/agent_lock_guard.py": "ae06b454af005a55863689b876da50c0a86d3a34e695315c4fe88a3f1adf99b6",
    },
}
MANAGED_SCRIPT_NAMES = (
    "agent_capture_session.py",
    "agent_lock_guard.py",
    "agent_claim_session.py",
)
V0_GROUPS: dict[str, dict[str, list[dict[str, Any]]]] = {
    "codex": {
        "SessionStart": [
            {
                "matcher": "startup|resume|clear|compact",
                "hooks": [
                    {
                        "type": "command",
                        "command": "python3 scripts/hooks/agent_capture_session.py --agent codex",
                        "statusMessage": "Recording Codex session metadata",
                    }
                ],
            }
        ],
        "PreToolUse": [
            {
                "matcher": "Edit|Write",
                "hooks": [
                    {
                        "type": "command",
                        "command": "python3 scripts/hooks/agent_lock_guard.py --agent codex",
                        "statusMessage": "Checking agent-lock claims",
                    }
                ],
            }
        ],
    },
    "claude-code": {
        "SessionStart": [
            {
                "matcher": "startup|resume|clear|compact",
                "hooks": [
                    {"type": "command", "command": "python3 scripts/hooks/agent_capture_session.py --agent claude-code"}
                ],
            }
        ],
        "PreToolUse": [
            {
                "matcher": "Edit|Write",
                "hooks": [
                    {"type": "command", "command": "python3 scripts/hooks/agent_lock_guard.py --agent claude-code"}
                ],
            }
        ],
    },
}
V1_CODEX_GROUPS: dict[str, list[dict[str, Any]]] = {
    "SessionStart": [
        {
            "matcher": "startup|resume|clear|compact",
            "hooks": [
                {
                    "type": "command",
                    "command": 'python3 "$(git rev-parse --show-toplevel)/scripts/hooks/agent_capture_session.py" --agent codex',
                    "statusMessage": "Recording Codex session metadata",
                }
            ],
        }
    ],
    "PreToolUse": [
        {
            "matcher": "Edit|Write",
            "hooks": [
                {
                    "type": "command",
                    "command": 'python3 "$(git rev-parse --show-toplevel)/scripts/hooks/agent_lock_guard.py" --agent codex',
                    "statusMessage": "Checking agent-lock claims",
                }
            ],
        },
        {
            "matcher": "Bash",
            "hooks": [
                {
                    "type": "command",
                    "command": 'python3 "$(git rev-parse --show-toplevel)/scripts/hooks/agent_claim_session.py"',
                    "statusMessage": "Binding agent-lock claim to Codex session",
                }
            ],
        },
    ],
}
V2_CODEX_GROUPS: dict[str, list[dict[str, Any]]] = {
    "SessionStart": [
        {
            "matcher": "startup|resume|clear|compact",
            "hooks": [
                {
                    "type": "command",
                    "command": 'd="$PWD"; while [ -n "$d" ]; do if [ -f "$d/scripts/hooks/agent_capture_session.py" ] && { [ -f "$d/AGENT_RULES.md" ] || [ -e "$d/.git" ] || [ -e "$d/.hg" ] || [ -e "$d/.sl" ]; }; then exec python3 "$d/scripts/hooks/agent_capture_session.py" --agent codex; fi; [ "$d" = / ] && break; d="${d%/*}"; [ -n "$d" ] || d=/; done; echo "agent-lock: managed project root not found from $PWD" >&2',
                    "statusMessage": "Recording Codex session metadata",
                }
            ],
        }
    ],
    "PreToolUse": [
        {
            "matcher": "Edit|Write",
            "hooks": [
                {
                    "type": "command",
                    "command": 'd="$PWD"; while [ -n "$d" ]; do if [ -f "$d/scripts/hooks/agent_lock_guard.py" ] && { [ -f "$d/AGENT_RULES.md" ] || [ -e "$d/.git" ] || [ -e "$d/.hg" ] || [ -e "$d/.sl" ]; }; then exec python3 "$d/scripts/hooks/agent_lock_guard.py" --agent codex; fi; [ "$d" = / ] && break; d="${d%/*}"; [ -n "$d" ] || d=/; done; printf \'%s\\n\' \'{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"agent-lock guard denied edit: managed_root_unresolved"}}\'',
                    "statusMessage": "Checking agent-lock claims",
                }
            ],
        },
        {
            "matcher": "Bash",
            "hooks": [
                {
                    "type": "command",
                    "command": 'd="$PWD"; while [ -n "$d" ]; do if [ -f "$d/scripts/hooks/agent_claim_session.py" ] && { [ -f "$d/AGENT_RULES.md" ] || [ -e "$d/.git" ] || [ -e "$d/.hg" ] || [ -e "$d/.sl" ]; }; then exec python3 "$d/scripts/hooks/agent_claim_session.py"; fi; [ "$d" = / ] && break; d="${d%/*}"; [ -n "$d" ] || d=/; done',
                    "statusMessage": "Binding agent-lock claim to Codex session",
                }
            ],
        },
    ],
}
V2_CLAUDE_GROUPS: dict[str, list[dict[str, Any]]] = {
    "SessionStart": [
        {
            "matcher": "startup|resume|clear|compact",
            "hooks": [
                {
                    "type": "command",
                    "command": "python3",
                    "args": [
                        "${CLAUDE_PROJECT_DIR}/scripts/hooks/agent_capture_session.py",
                        "--agent",
                        "claude-code",
                    ],
                }
            ],
        }
    ],
    "PreToolUse": [
        {
            "matcher": "Edit|Write",
            "hooks": [
                {
                    "type": "command",
                    "command": "python3",
                    "args": [
                        "${CLAUDE_PROJECT_DIR}/scripts/hooks/agent_lock_guard.py",
                        "--agent",
                        "claude-code",
                    ],
                }
            ],
        }
    ],
}
# Preserve exact v4 groups independently of future template changes.
V4_CLAUDE_GROUPS = json.loads(json.dumps(V2_CLAUDE_GROUPS))
V4_CLAUDE_GROUPS["PreToolUse"][0]["matcher"] = "Edit|Write|MultiEdit"
PREDECESSOR_GROUPS: dict[str, dict[int, dict[str, list[dict[str, Any]]]]] = {
    "codex": {0: V0_GROUPS["codex"], 1: V1_CODEX_GROUPS, 2: V2_CODEX_GROUPS, 4: V2_CODEX_GROUPS},
    "claude-code": {0: V0_GROUPS["claude-code"], 2: V2_CLAUDE_GROUPS, 4: V4_CLAUDE_GROUPS},
}


@dataclass
class PlannedChange:
    rel: str
    content: bytes
    mode: int
    kind: str
    json_operations: list[dict[str, Any]]


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def load_json_bytes(data: bytes, rel: str) -> dict[str, Any]:
    try:
        value = json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{rel}: invalid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{rel}: top-level JSON must be an object")
    hooks = value.get("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError(f"{rel}: hooks must be an object")
    for event, groups in hooks.items():
        if not isinstance(event, str) or not isinstance(groups, list) or not all(isinstance(group, dict) for group in groups):
            raise ValueError(f"{rel}: invalid hook event schema")
    return value


def json_bytes(value: dict[str, Any]) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=False) + "\n").encode("utf-8")


def group_is_managed(group: dict[str, Any]) -> bool:
    for hook in group.get("hooks", []):
        if not isinstance(hook, dict):
            continue
        text = " ".join(str(hook.get(key, "")) for key in ("command", "args"))
        if any(name in text for name in MANAGED_SCRIPT_NAMES):
            return True
    return False


def group_fingerprint(group: dict[str, Any]) -> str:
    return sha256(canonical(group).encode("utf-8"))


def managed_groups(config: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {}
    for event, groups in config.get("hooks", {}).items():
        selected = [group for group in groups if group_is_managed(group)]
        if selected:
            result[event] = selected
    return result


def same_groups(left: dict[str, list[dict[str, Any]]], right: dict[str, list[dict[str, Any]]]) -> bool:
    events = set(left) | set(right)
    return all(
        sorted(group_fingerprint(group) for group in left.get(event, []))
        == sorted(group_fingerprint(group) for group in right.get(event, []))
        for event in events
    )


def codex_owner_state(target_root: Path) -> tuple[str | None, str | None]:
    config = target_root / ".codex" / "config.toml"
    if not config.exists():
        return None, None
    try:
        text = config.read_text(encoding="utf-8")
    except OSError as exc:
        return "manual_required", f"cannot read .codex/config.toml: {exc}"
    if re.search(r"(?m)^\s*(?:\[\[?hooks(?:\.|\]\])|\[hooks\])", text):
        return "manual_required", "Codex inline hooks require manual migration"
    match = re.search(r"(?ms)^\s*\[features\]\s*(.*?)(?=^\s*\[|\Z)", text)
    if match and re.search(r"(?m)^\s*hooks\s*=\s*false\s*(?:#.*)?$", match.group(1)):
        return "disabled_by_owner", "features.hooks is explicitly false"
    return None, None


def unselected_consumer_possible(target_root: Path, agent: str) -> bool:
    """Only skip shared-asset protection when project hook references are absent."""
    def path_state(rel: Path) -> str:
        try:
            if path_safety_error(target_root, rel):
                return "unknown"
            (target_root / rel).stat()
        except FileNotFoundError:
            return "absent"
        except OSError:
            return "unknown"
        return "present"

    if path_state(CONFIG_PATHS[agent]) != "absent":
        return True
    if agent != "codex":
        return False
    features_state = path_state(CODEX_FEATURE_CONFIG)
    if features_state == "absent":
        return False
    if features_state == "unknown":
        return True
    features = target_root / CODEX_FEATURE_CONFIG
    if tomllib is None:
        return True
    try:
        config = tomllib.loads(features.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return True

    def mentions_hooks(value: Any, path: tuple[str, ...] = ()) -> bool:
        if isinstance(value, dict):
            for key, child in value.items():
                child_path = (*path, key)
                # This boolean enables/disables hooks; it is not a hook reference.
                if child_path == ("features", "hooks") and isinstance(child, bool):
                    continue
                if key == "hooks" or mentions_hooks(child, child_path):
                    return True
        elif isinstance(value, list):
            return any(mentions_hooks(child, path) for child in value)
        return False

    return mentions_hooks(config)


def has_competing_bash(agent: str, config: dict[str, Any], desired: dict[str, list[dict[str, Any]]]) -> bool:
    known = {group_fingerprint(group) for group in desired.get("PreToolUse", [])}
    for generation in PREDECESSOR_GROUPS[agent].values():
        known.update(group_fingerprint(group) for group in generation.get("PreToolUse", []))
    for group in config.get("hooks", {}).get("PreToolUse", []):
        if group_fingerprint(group) in known:
            continue
        matcher = group.get("matcher", "")
        # Matchers may be regexes: even an alphabetic fragment like "ash"
        # can overlap Bash. Only known non-shell tool names prove separation.
        non_shell_tools = {"Read", "Edit", "Write", "MultiEdit", "Glob", "Grep"}
        if isinstance(matcher, str) and set(matcher.split("|")) <= non_shell_tools:
            continue
        return True
    return False


def merge_config(agent: str, current_data: bytes | None, desired_data: bytes) -> tuple[str, bytes | None, list[dict[str, Any]], str | None, int | None]:
    desired_config = load_json_bytes(desired_data, CONFIG_PATHS[agent].as_posix())
    desired_groups = desired_config["hooks"]
    if current_data is None:
        operations = [
            {"event": event, "old": [], "new": groups}
            for event, groups in desired_groups.items()
        ]
        return "created", desired_data, operations, None, None

    try:
        current = load_json_bytes(current_data, CONFIG_PATHS[agent].as_posix())
    except ValueError as exc:
        return "manual_required", None, [], str(exc), None
    if agent == "claude-code" and current.get("disableAllHooks") is True:
        return "disabled_by_owner", None, [], "disableAllHooks is explicitly true", None
    if has_competing_bash(agent, current, desired_groups):
        return "manual_required", None, [], "existing project-local PreToolUse(Bash) hook may rewrite updatedInput", None

    current_managed = managed_groups(current)
    if same_groups(current_managed, desired_groups):
        return "already_configured", None, [], None, None
    matched_generation = None
    if current_managed:
        matched_generation = next(
            (
                generation
                for generation, groups in sorted(PREDECESSOR_GROUPS[agent].items(), reverse=True)
                if same_groups(current_managed, groups)
            ),
            None,
        )
        if matched_generation is None:
            return "manual_required", None, [], "unknown or partial agent-lock hook configuration", None

    result = "upgraded" if current_managed else "merged"
    hooks = current.setdefault("hooks", {})
    operations: list[dict[str, Any]] = []
    for event in set(current_managed) | set(desired_groups):
        groups = hooks.setdefault(event, [])
        old = current_managed.get(event, [])
        remaining = [group for group in groups if group_fingerprint(group) not in {group_fingerprint(item) for item in old}]
        new = desired_groups.get(event, [])
        hooks[event] = [*remaining, *new]
        operations.append({"event": event, "old": old, "new": new})
    return result, json_bytes(current), operations, None, matched_generation


def file_mode(path: Path, fallback: int = 0o644) -> int:
    try:
        return path.stat().st_mode & 0o777
    except FileNotFoundError:
        return fallback


def path_safety_error(target_root: Path, rel: Path) -> str | None:
    target = target_root / rel
    current = target
    while current != target_root:
        if current.is_symlink():
            return f"managed path contains symlink: {rel}"
        current = current.parent
    try:
        target.parent.resolve().relative_to(target_root)
    except ValueError:
        return f"managed path resolves outside target root: {rel}"
    return None


def atomic_write(path: Path, content: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temp_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_path, mode)
        os.replace(temp_path, path)
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temp_path.unlink(missing_ok=True)


def overall_result(results: dict[str, dict[str, Any]], selected: list[str], wrote: bool) -> str:
    states = [results[agent]["reconcile"] for agent in selected]
    success = {"created", "upgraded", "merged", "already_configured"}
    if any(state == "error" for state in states):
        return "error"
    succeeded = sum(state in success for state in states)
    if succeeded == len(states):
        return "full_success" if wrote else "no_change"
    if succeeded:
        return "partial"
    return "blocked"


def transaction_paths(target_root: Path) -> tuple[Path, Path]:
    root = target_root / ".agents" / "runtime" / "bootstrap-transactions"
    return root, root / "active.json"


def recovery_transaction_path(target_root: Path, transaction_id: str | None) -> Path:
    target_root = target_root.resolve()
    if not target_root.is_dir():
        raise RuntimeError("target must exist as a directory before recovery or rollback")
    transaction_root, active = transaction_paths(target_root)
    if transaction_id is None:
        path = active
        missing_error = "no active agent-lock bundle transaction"
    else:
        if not transaction_id or Path(transaction_id).name != transaction_id or transaction_id in {".", ".."}:
            raise RuntimeError("invalid agent-lock transaction ID")
        path = transaction_root / f"{transaction_id}.json"
        missing_error = f"transaction manifest not found: {transaction_id}"
    if not path.is_file():
        raise RuntimeError(missing_error)
    return path


def inspect_recovery_transaction(target_root: Path, transaction_id: str | None) -> dict[str, Any]:
    """Read recovery metadata without mutating the transaction or target."""
    path = recovery_transaction_path(target_root, transaction_id)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise RuntimeError(f"cannot read agent-lock transaction manifest {path.name}: {exc}") from exc
    return load_json_bytes(data, path.as_posix())


def ensure_no_active_transaction(target_root: Path) -> None:
    _, active = transaction_paths(target_root.resolve())
    if active.exists():
        raise RuntimeError(f"active or interrupted agent-lock bundle transaction exists: {active}")


def apply_transaction(target_root: Path, changes: dict[str, PlannedChange], requested_agents: list[str], results: dict[str, dict[str, Any]]) -> str:
    transaction_error = path_safety_error(target_root, Path(".agents/runtime/bootstrap-transactions/active.json"))
    if transaction_error:
        raise RuntimeError(transaction_error)
    transaction_root, active_path = transaction_paths(target_root)
    transaction_root.mkdir(parents=True, exist_ok=True)
    transaction_id = uuid.uuid4().hex
    transaction_dir = transaction_root / transaction_id
    backup_dir = transaction_dir / "backups"
    transaction_dir.mkdir(parents=True)
    records: list[dict[str, Any]] = []
    for rel, change in changes.items():
        target = target_root / rel
        before = target.read_bytes() if target.exists() else None
        backup_rel = None
        if before is not None:
            backup = backup_dir / rel
            backup.parent.mkdir(parents=True, exist_ok=True)
            backup.write_bytes(before)
            backup_rel = backup.relative_to(transaction_root).as_posix()
        records.append(
            {
                "path": rel,
                "kind": change.kind,
                "before_hash": sha256(before) if before is not None else None,
                "after_hash": sha256(change.content),
                "before_mode": file_mode(target) if before is not None else None,
                "after_mode": change.mode,
                "backup": backup_rel,
                "json_operations": change.json_operations,
                "added_fingerprints": [
                    group_fingerprint(group)
                    for operation in change.json_operations
                    for group in operation.get("new", [])
                ],
                "predecessor_fingerprints": [
                    group_fingerprint(group)
                    for operation in change.json_operations
                    for group in operation.get("old", [])
                ],
                "replaced": False,
            }
        )
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "transaction_id": transaction_id,
        "bundle_id": BUNDLE_ID,
        "bundle_version": BUNDLE_VERSION,
        "requested_agents": requested_agents,
        "target_root": target_root.as_posix(),
        "files_preflighted": sorted(changes),
        "changes": records,
        "result_per_agent": results,
        "recognized_predecessor_version": {
            agent: results[agent].get("bundle_version_before") for agent in requested_agents
        },
        "transaction_state": "prepared",
        "rollback_state": "not_started",
        "created_at": utc_timestamp(),
    }
    active_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with active_path.open("x", encoding="utf-8") as handle:
            json.dump(manifest, handle, indent=2, sort_keys=True)
            handle.write("\n")
    except FileExistsError as exc:
        shutil.rmtree(transaction_dir, ignore_errors=True)
        raise RuntimeError(f"active or interrupted agent-lock bundle transaction exists: {active_path}") from exc

    try:
        for record in records:
            change = changes[record["path"]]
            atomic_write(target_root / record["path"], change.content, change.mode)
            record["replaced"] = True
            atomic_write(active_path, json_bytes(manifest), 0o600)
        manifest["transaction_state"] = "complete"
        manifest["completed_at"] = utc_timestamp()
        completed = transaction_root / f"{transaction_id}.json"
        atomic_write(completed, json_bytes(manifest), 0o600)
        active_path.unlink()
        return transaction_id
    except Exception:
        manifest["transaction_state"] = "write_failed"
        atomic_write(active_path, json_bytes(manifest), 0o600)
        rollback_manifest(active_path)
        raise


def restore_json_change(target: Path, record: dict[str, Any]) -> None:
    current = load_json_bytes(target.read_bytes(), record["path"])
    hooks = current.setdefault("hooks", {})
    for operation in reversed(record.get("json_operations", [])):
        event = operation["event"]
        groups = hooks.setdefault(event, [])
        new_fingerprints = [group_fingerprint(group) for group in operation["new"]]
        for fingerprint in new_fingerprints:
            matches = [index for index, group in enumerate(groups) if group_fingerprint(group) == fingerprint]
            if len(matches) != 1:
                raise RuntimeError(f"{record['path']}: managed rollback group is missing, duplicated, or altered")
            groups.pop(matches[0])
        groups.extend(operation["old"])
        if not groups:
            hooks.pop(event, None)
    atomic_write(target, json_bytes(current), file_mode(target))


def rollback_manifest(manifest_path: Path) -> dict[str, Any]:
    manifest = load_json_bytes(manifest_path.read_bytes(), manifest_path.as_posix())
    if manifest.get("rollback_state") == "complete":
        if manifest_path.name == "active.json":
            transaction_id = manifest.get("transaction_id")
            if not isinstance(transaction_id, str) or not transaction_id or Path(transaction_id).name != transaction_id:
                raise RuntimeError("completed active transaction has an invalid transaction ID")
            completed = manifest_path.parent / f"{transaction_id}.json"
            if completed.exists():
                raise RuntimeError(f"cannot finalize completed active transaction; destination exists: {completed.name}")
            try:
                os.replace(manifest_path, completed)
            except OSError as exc:
                raise RuntimeError(f"cannot finalize completed active transaction: {exc}") from exc
            report = dict(manifest)
            report["recovery_action"] = "finalized-complete-transaction"
            return report
        return manifest
    target_root = Path(manifest["target_root"])
    transaction_root, active_path = transaction_paths(target_root)
    errors: list[str] = []
    for record in reversed(manifest.get("changes", [])):
        target = target_root / record["path"]
        try:
            current_hash = sha256(target.read_bytes()) if target.exists() else None
            before_hash = record.get("before_hash")
            after_hash = record.get("after_hash")
            if current_hash == before_hash:
                continue
            if current_hash != after_hash and record["kind"] == "config" and record.get("replaced"):
                restore_json_change(target, record)
                continue
            if current_hash != after_hash:
                raise RuntimeError("observed state matches neither pre-image nor post-image; refusing destructive rollback")
            backup_rel = record.get("backup")
            if backup_rel:
                backup = transaction_root / backup_rel
                atomic_write(target, backup.read_bytes(), int(record.get("before_mode") or 0o644))
            else:
                target.unlink(missing_ok=True)
        except Exception as exc:
            errors.append(f"{record['path']}: {exc}")
    manifest["rollback_state"] = "manual_required" if errors else "complete"
    manifest["rollback_errors"] = errors
    manifest["rolled_back_at"] = utc_timestamp()
    atomic_write(manifest_path, json_bytes(manifest), 0o600)
    if manifest_path == active_path and not errors:
        completed = transaction_root / f"{manifest['transaction_id']}.json"
        os.replace(manifest_path, completed)
    return manifest


def isolate_shared_asset_changes(
    selected: list[str],
    results: dict[str, dict[str, Any]],
    agent_changes: dict[str, dict[str, PlannedChange]],
) -> None:
    no_write_states = {"manual_required", "error", "disabled_by_owner"}
    if any(results[agent]["reconcile"] == "error" for agent in selected):
        for agent in selected:
            if results[agent]["reconcile"] in {"created", "upgraded", "merged", "already_configured"}:
                results[agent].update(reconcile="error", reason="another selected agent failed global preflight")
        agent_changes.clear()
        return

    changed = True
    while changed:
        changed = False
        protected_assets = {
            path.as_posix()
            for agent in selected
            if results[agent]["reconcile"] in no_write_states
            for path in AGENT_ASSETS[agent]
        }
        for agent in list(agent_changes):
            overlap = sorted(protected_assets & set(agent_changes[agent]))
            if not overlap:
                continue
            results[agent].update(
                reconcile="manual_required",
                configured=False,
                bundle_version_after=None,
                configured_components=[],
                asset_compatibility="not_applied",
                reason="shared managed assets are protected by another selected agent's no-write result: " + ", ".join(overlap),
            )
            agent_changes.pop(agent)
            changed = True


def rollback_transaction(target_root: Path, transaction_id: str) -> dict[str, Any]:
    return rollback_manifest(recovery_transaction_path(target_root, transaction_id))


def recover_interrupted(target_root: Path) -> dict[str, Any]:
    return rollback_manifest(recovery_transaction_path(target_root, None))


def reconcile_agent_lock_bundle(
    target_root: Path,
    templates_root: Path,
    requested_agents: list[str],
    *,
    dry_run: bool = False,
    platform_name: str | None = None,
) -> dict[str, Any]:
    target_root = target_root.resolve()
    templates_root = templates_root.resolve()
    selected = list(dict.fromkeys(requested_agents))
    if not selected or any(agent not in AGENTS for agent in selected):
        raise ValueError("requested_agents must contain codex, claude-code, or both")
    platform_name = platform_name or os.name
    results: dict[str, dict[str, Any]] = {
        agent: {
            "reconcile": "not_selected",
            "bundle_version_before": None,
            "bundle_version_after": None,
            "configured_components": [],
            "managed_assets": [path.as_posix() for path in AGENT_ASSETS[agent]],
            "asset_compatibility": "not_checked",
            "inspected_sources": [
                CONFIG_PATHS[agent].as_posix(),
                *([CODEX_FEATURE_CONFIG.as_posix()] if agent == "codex" else []),
            ],
            "external_sources_unchecked": True,
            "activation": "not_checked",
            "configured": False,
            "running": "not_verified",
            **(
                {
                    "project_layer_eligible": "not_checked",
                    "hook_definition_trusted": "not_checked",
                }
                if agent == "codex"
                else {"policy_status": "unknown_external_policy"}
            ),
            "enforcing": "not_verified",
            "propagating": "not_verified",
            "self_claim_verified": "not_verified",
        }
        for agent in AGENTS
    }
    if platform_name != "posix":
        for agent in selected:
            results[agent].update(reconcile="manual_required", reason="agent-lock bundle v1 supports POSIX only")
        return {"report_version": REPORT_VERSION, "requested_agents": selected, "overall": "blocked", "agents": results}

    changes: dict[str, PlannedChange] = {}
    agent_changes: dict[str, dict[str, PlannedChange]] = {}
    for agent in selected:
        managed_paths = [CONFIG_PATHS[agent], *AGENT_ASSETS[agent]]
        if agent == "codex":
            managed_paths.append(CODEX_FEATURE_CONFIG)
        safety_error = next((error for rel in managed_paths if (error := path_safety_error(target_root, rel))), None)
        if safety_error:
            results[agent].update(reconcile="manual_required", reason=safety_error)
            continue
        state, reason = codex_owner_state(target_root) if agent == "codex" else (None, None)
        if state:
            results[agent].update(reconcile=state, reason=reason)
            continue
        config_path = CONFIG_PATHS[agent]
        source_config = templates_root / config_path
        current_config = target_root / config_path
        if not source_config.is_file():
            results[agent].update(reconcile="error", reason=f"missing bundle source: {config_path}")
            continue
        current_data = current_config.read_bytes() if current_config.exists() else None
        desired_config_data = source_config.read_bytes()
        desired_groups = load_json_bytes(desired_config_data, config_path.as_posix())["hooks"]
        config_state, merged_data, operations, config_reason, config_generation = merge_config(agent, current_data, desired_config_data)
        if config_state in {"manual_required", "disabled_by_owner"}:
            results[agent].update(reconcile=config_state, reason=config_reason)
            continue

        candidate: dict[str, PlannedChange] = {}
        if agent == "codex" and not (target_root / CODEX_FEATURE_CONFIG).exists():
            source_feature_config = templates_root / CODEX_FEATURE_CONFIG
            if not source_feature_config.is_file():
                results[agent].update(reconcile="error", reason=f"missing bundle source: {CODEX_FEATURE_CONFIG}")
                continue
            candidate[CODEX_FEATURE_CONFIG.as_posix()] = PlannedChange(
                CODEX_FEATURE_CONFIG.as_posix(),
                source_feature_config.read_bytes(),
                file_mode(source_feature_config),
                "feature_config",
                [],
            )
        asset_state = "compatible"
        asset_upgraded = False
        asset_created = False
        asset_generation: int | None = None
        for asset in AGENT_ASSETS[agent]:
            source = templates_root / asset
            target = target_root / asset
            if not source.is_file():
                config_state = "error"
                config_reason = f"missing managed asset source: {asset}"
                break
            desired = source.read_bytes()
            desired_hash = sha256(desired)
            if not target.exists():
                if current_data is not None and same_groups(
                    managed_groups(load_json_bytes(current_data, config_path.as_posix())),
                    desired_groups,
                ):
                    config_state = "manual_required"
                    config_reason = f"configured bundle is missing managed asset: {asset}"
                    break
                candidate[asset.as_posix()] = PlannedChange(asset.as_posix(), desired, file_mode(source), "asset", [])
                asset_created = True
                continue
            observed = target.read_bytes()
            if sha256(observed) == desired_hash:
                continue
            observed_generations = [
                generation
                for generation, hashes in PREDECESSOR_ASSET_HASHES.items()
                if hashes.get(asset.as_posix()) == sha256(observed)
            ]
            if observed_generations:
                candidate[asset.as_posix()] = PlannedChange(asset.as_posix(), desired, file_mode(source), "asset", [])
                asset_upgraded = True
                oldest = min(observed_generations)
                asset_generation = oldest if asset_generation is None else min(asset_generation, oldest)
                continue
            config_state = "manual_required"
            config_reason = f"unknown or adopter-modified managed asset: {asset}"
            asset_state = "incompatible"
            break
        if config_state in {"error", "manual_required"}:
            results[agent].update(reconcile=config_state, reason=config_reason, asset_compatibility=asset_state)
            continue
        if merged_data is not None:
            candidate[config_path.as_posix()] = PlannedChange(config_path.as_posix(), merged_data, 0o644, "config", operations)
        if config_state == "already_configured" and candidate:
            if asset_upgraded:
                config_state = "upgraded"
            elif asset_created:
                config_state = "manual_required"
            else:
                config_state = "merged"
            if config_state == "manual_required":
                results[agent].update(reconcile=config_state, reason="configured bundle has an incomplete asset set")
                continue
        observed_generations = [generation for generation in (config_generation, asset_generation) if generation is not None]
        version_before = min(observed_generations) if observed_generations else None
        results[agent].update(
            reconcile=config_state,
            configured=config_state == "already_configured",
            bundle_version_before=version_before if config_state == "upgraded" else (BUNDLE_VERSION if config_state == "already_configured" else None),
            bundle_version_after=BUNDLE_VERSION,
            configured_components=["session_capture", "edit_guard", "claim_session_bridge"],
            asset_compatibility="compatible",
        )
        agent_changes[agent] = candidate

    # Unchanged settings do not imply unchanged code (Codex v4/v5 groups match).
    # Protect unselected consumers whenever their shared assets would change;
    # config-only updates and no-change reruns remain possible.
    for other in (agent for agent in AGENTS if agent not in selected):
        if not unselected_consumer_possible(target_root, other):
            continue
        protected = {path.as_posix() for path in AGENT_ASSETS[other]}
        for agent in list(agent_changes):
            if protected.intersection(agent_changes[agent]):
                results[agent].update(
                    reconcile="manual_required", configured=False,
                    bundle_version_after=None, configured_components=[],
                    asset_compatibility="not_applied",
                    reason=f"shared asset changes may affect unselected consumer: {other}; stop affected agents and inspect their effective hooks before selecting agents",
                )
                agent_changes.pop(agent)

    isolate_shared_asset_changes(selected, results, agent_changes)

    for agent, candidate in agent_changes.items():
        if results[agent]["reconcile"] not in {"created", "upgraded", "merged", "already_configured"}:
            continue
        for rel, change in candidate.items():
            existing = changes.get(rel)
            if existing and (existing.content != change.content or existing.mode != change.mode):
                results[agent].update(reconcile="error", reason=f"conflicting managed asset plan: {rel}")
                break
            changes[rel] = change

    wrote = bool(changes)
    transaction_id = None
    error = None
    if changes and not dry_run:
        try:
            transaction_id = apply_transaction(target_root, changes, selected, results)
        except Exception as exc:
            error = str(exc)
            for agent in selected:
                if results[agent]["reconcile"] in {"created", "upgraded", "merged", "already_configured"}:
                    results[agent].update(reconcile="error", reason=error)
    if not dry_run and not error:
        for agent in selected:
            if results[agent]["reconcile"] in {"created", "upgraded", "merged", "already_configured"}:
                results[agent]["configured"] = True
    report = {
        "report_version": REPORT_VERSION,
        "requested_agents": selected,
        "overall": overall_result(results, selected, wrote),
        "dry_run": dry_run,
        "would_change": bool(changes),
        "planned_files": sorted(changes),
        "transaction_id": transaction_id,
        "agents": results,
    }
    if error:
        report["error"] = error
    return report
