#!/usr/bin/env python3
"""Advisory path claims for multi-agent workspaces."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import secrets
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, NamedTuple


EX_TEMPFAIL = 75
DEFAULT_STALE_SECONDS = 3600
TOKEN_PREFIX = "claim_"
SCRIPT_PATH = Path(__file__).resolve()
REPO_ROOT = SCRIPT_PATH.parent.parent.resolve()
# Keep the legacy /tmp namespace for compatibility while also accepting the
# canonical temporary root selected by this process at startup.
TMP_ROOT = Path("/tmp").resolve()
PROCESS_TMP_ROOT = Path(tempfile.gettempdir()).resolve()
SUPPORTED_TMP_ROOTS = tuple(dict.fromkeys((TMP_ROOT, PROCESS_TMP_ROOT)))
LOCK_ROOT = REPO_ROOT / ".agents" / "runtime" / "locks"
REQUIRED_OWNER_FIELDS = {
    "version",
    "path",
    "normalized_path",
    "hash",
    "actor",
    "operation",
    "created_at",
    "updated_at",
    "token",
    "stale_after_seconds",
}


class LockError(Exception):
    pass


class PathPolicyError(Exception):
    pass


class RegistryUnavailableError(Exception):
    pass


class CanonicalPath(NamedTuple):
    namespace: str
    normalized_path: str
    display: str

    @property
    def hash_input(self) -> str:
        if self.namespace == "repo":
            return self.normalized_path
        return f"{self.namespace}\0{self.normalized_path}"


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def format_time(value: dt.datetime) -> str:
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_time(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def emit(payload: dict[str, Any], *, pretty: bool) -> None:
    if pretty:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(json.dumps(payload, sort_keys=True, separators=(",", ":")))


def path_display(path: str) -> str:
    try:
        return Path(path).as_posix()
    except TypeError:
        return str(path)


def supported_tmp_root(path: Path) -> Path | None:
    for root in SUPPORTED_TMP_ROOTS:
        try:
            path.relative_to(root)
        except ValueError:
            continue
        return root
    return None


def canonicalize_path(path: str) -> CanonicalPath:
    raw = Path(path).expanduser()
    if not raw.is_absolute():
        raw = REPO_ROOT / raw
    try:
        absolute = raw.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise PathPolicyError(f"path_resolution_failed: {path_display(path)}: {exc}") from exc
    try:
        normalized = absolute.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        if supported_tmp_root(absolute) is None:
            raise PathPolicyError(f"path_outside_supported_namespaces: {path_display(path)}")
        normalized = absolute.as_posix()
        return CanonicalPath("tmp", normalized, normalized)
    return CanonicalPath("repo", normalized, normalized)


def normalize_path(path: str) -> tuple[str, str]:
    """Return the canonical path text and display value for compatibility."""
    identity = canonicalize_path(path)
    return identity.normalized_path, identity.display


def paths_overlap(left: str, right: str, *, namespace: str = "repo") -> bool:
    if namespace == "repo" and (left == "." or right == "."):
        return True
    return left == right or left.startswith(f"{right}/") or right.startswith(f"{left}/")


def path_hash(normalized_path: str, *, namespace: str = "repo", namespace_root: str | None = None) -> str:
    if namespace == "repo":
        hash_input = normalized_path
    elif namespace_root is None:
        hash_input = f"{namespace}\0{normalized_path}"
    else:
        hash_input = f"{namespace}\0{namespace_root}\0{normalized_path}"
    return hashlib.sha256(hash_input.encode("utf-8")).hexdigest()


def lock_dir_for(
    normalized_path: str,
    *,
    namespace: str = "repo",
    namespace_root: str | None = None,
) -> Path:
    return LOCK_ROOT / f"{path_hash(normalized_path, namespace=namespace, namespace_root=namespace_root)}.lock"


def identity_namespace_root(identity: CanonicalPath) -> str | None:
    if identity.namespace != "tmp":
        return None
    candidate = Path(identity.normalized_path)
    try:
        candidate.relative_to(TMP_ROOT)
    except ValueError:
        root = supported_tmp_root(candidate)
        if root is None:
            raise PathPolicyError(f"path_outside_supported_namespaces: {identity.display}")
        return root.as_posix()
    return None


def owner_path(lock_dir: Path) -> Path:
    return lock_dir / "owner.json"


def display_repo_path(path: Path) -> str:
    try:
        return path.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def read_owner(lock_dir: Path) -> dict[str, Any] | None:
    try:
        with owner_path(lock_dir).open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return None
    except json.JSONDecodeError:
        return {"invalid": True, "lock_dir": display_repo_path(lock_dir)}
    except OSError as exc:
        raise RegistryUnavailableError(f"owner_read_failed: {display_repo_path(lock_dir)}: {exc}") from exc
    if not isinstance(data, dict):
        return {"invalid": True, "lock_dir": display_repo_path(lock_dir)}
    return data


def lock_dir_mtime(lock_dir: Path) -> dt.datetime | None:
    try:
        return dt.datetime.fromtimestamp(lock_dir.stat().st_mtime, tz=dt.timezone.utc)
    except OSError:
        return None


def is_supported_record_version(value: Any) -> bool:
    return type(value) is int and value in {1, 2, 3}


def owner_identity_consistent(data: dict[str, Any], lock_dir: Path) -> bool:
    version = data.get("version")
    if not is_supported_record_version(version):
        return False
    declared_namespace = data.get("namespace")
    if version == 1:
        if declared_namespace is not None:
            return False
        namespace = "repo"
    elif version in {2, 3}:
        if declared_namespace not in {"repo", "tmp"}:
            return False
        namespace = declared_namespace
    else:
        return False

    normalized = data.get("normalized_path")
    if not isinstance(normalized, str) or not normalized:
        return False
    candidate = Path(normalized)
    if candidate.as_posix() != normalized or ".." in candidate.parts:
        return False
    if namespace == "repo":
        if version == 3:
            return False
        if candidate.is_absolute():
            return False
    elif version == 2:
        if not candidate.is_absolute():
            return False
        try:
            candidate.relative_to(TMP_ROOT)
        except ValueError:
            return False
    else:
        if namespace != "tmp" or not candidate.is_absolute():
            return False
        namespace_root = data.get("namespace_root")
        if not isinstance(namespace_root, str) or not namespace_root:
            return False
        declared_root = Path(namespace_root)
        if (
            not declared_root.is_absolute()
            or declared_root.as_posix() != namespace_root
            or ".." in declared_root.parts
            or declared_root.resolve(strict=False) != declared_root
        ):
            return False
        try:
            candidate.relative_to(TMP_ROOT)
        except ValueError:
            pass
        else:
            return False
        try:
            candidate.relative_to(declared_root)
        except ValueError:
            return False

    expected_hash = path_hash(
        normalized,
        namespace=namespace,
        namespace_root=data.get("namespace_root") if version == 3 else None,
    )
    lock_hash = lock_dir.name.removesuffix(".lock") if lock_dir.name.endswith(".lock") else ""
    return data.get("hash") == expected_hash and lock_hash == expected_hash


def lock_record(lock_dir: Path, *, now: dt.datetime | None = None) -> dict[str, Any]:
    owner = read_owner(lock_dir)
    missing_owner = owner is None
    data = owner or {}
    invalid_owner = bool(data.get("invalid"))
    missing_required_fields = []
    if data and not invalid_owner:
        missing_required_fields = sorted(field for field in REQUIRED_OWNER_FIELDS if field not in data)
        version = data.get("version")
        if (not is_supported_record_version(version) or version != 1) and "namespace" not in data:
            missing_required_fields.append("namespace")
        if version == 3 and "namespace_root" not in data:
            missing_required_fields.append("namespace_root")
    namespace = data.get("namespace", "repo") if data else None
    invalid_namespace = namespace not in {"repo", "tmp"} if namespace is not None else False
    identity_consistent = bool(data) and not invalid_owner and owner_identity_consistent(data, lock_dir)
    normalized = data.get("normalized_path")
    if not normalized:
        normalized = data.get("path") or ""
    display = data.get("path") or normalized
    created_at = parse_time(data.get("created_at"))
    updated_at = parse_time(data.get("updated_at")) or created_at
    stale_after_seconds = data.get("stale_after_seconds", DEFAULT_STALE_SECONDS)
    try:
        stale_after_seconds = int(stale_after_seconds)
    except (TypeError, ValueError):
        stale_after_seconds = DEFAULT_STALE_SECONDS
    reference_time = now or utc_now()
    fallback_time = None
    fallback_source = None
    if not updated_at:
        fallback_time = lock_dir_mtime(lock_dir)
        if fallback_time:
            fallback_source = "lock_dir_mtime"
    age_seconds = None
    stale_candidate = False
    age_reference = updated_at or fallback_time
    if age_reference:
        age_seconds = max(0, int((reference_time - age_reference).total_seconds()))
        stale_candidate = age_seconds > stale_after_seconds
    suspicious_reason = None
    if missing_owner:
        suspicious_reason = "missing_owner_metadata"
    elif invalid_owner:
        suspicious_reason = "invalid_owner_metadata"
    elif missing_required_fields:
        suspicious_reason = "missing_required_metadata"
    elif invalid_namespace:
        suspicious_reason = "invalid_namespace_metadata"
    elif not identity_consistent:
        suspicious_reason = "inconsistent_identity_metadata"
    elif not updated_at:
        suspicious_reason = "missing_timestamp_metadata"
    suspicious = suspicious_reason is not None
    return {
        "path": display,
        "version": data.get("version"),
        "namespace": namespace,
        "namespace_root": data.get("namespace_root"),
        "normalized_path": normalized,
        "hash": lock_dir.name.removesuffix(".lock"),
        "lock_dir": display_repo_path(lock_dir),
        "actor": data.get("actor"),
        "plan": data.get("plan"),
        "session_id": data.get("session_id"),
        "role": data.get("role"),
        "pid": data.get("pid"),
        "note": data.get("note"),
        "operation": data.get("operation"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
        "stale_after_seconds": stale_after_seconds,
        "age_seconds": age_seconds,
        "age_reference": "updated_at" if updated_at else fallback_source,
        "stale_candidate": stale_candidate,
        "suspicious": suspicious,
        "suspicious_reason": suspicious_reason,
        "missing_required_fields": missing_required_fields,
        "identity_consistent": identity_consistent,
        "initializing": missing_owner,
        "invalid": invalid_owner,
    }


def claim_one(
    path: str,
    *,
    actor: str,
    plan: str | None,
    session_id: str | None,
    role: str | None,
    note: str | None,
    operation: str,
    stale_after_seconds: int,
    token: str,
) -> dict[str, Any]:
    identity = canonicalize_path(path)
    normalized = identity.normalized_path
    display = identity.display
    namespace_root = identity_namespace_root(identity)
    lock_dir = lock_dir_for(
        normalized,
        namespace=identity.namespace,
        namespace_root=namespace_root,
    )
    LOCK_ROOT.mkdir(parents=True, exist_ok=True)
    try:
        lock_dir.mkdir()
    except FileExistsError:
        existing = lock_record(lock_dir)
        raise LockError(json.dumps(existing, sort_keys=True))

    now = format_time(utc_now())
    record_version = 2
    if namespace_root is not None:
        record_version = 3
    record = {
        "version": record_version,
        "path": display,
        "namespace": identity.namespace,
        "normalized_path": normalized,
        "hash": path_hash(normalized, namespace=identity.namespace, namespace_root=namespace_root),
        "token": token,
        "actor": actor,
        "plan": plan,
        "operation": operation,
        "created_at": now,
        "updated_at": now,
        "stale_after_seconds": stale_after_seconds,
        "pid": os.getpid(),
    }
    if namespace_root is not None:
        record["namespace_root"] = namespace_root
    if session_id:
        record["session_id"] = session_id
    if role:
        record["role"] = role
    if note:
        record["note"] = note
    try:
        with owner_path(lock_dir).open("x", encoding="utf-8") as handle:
            json.dump(record, handle, indent=2, sort_keys=True)
            handle.write("\n")
    except Exception:
        shutil.rmtree(lock_dir, ignore_errors=True)
        raise

    return {
        "ok": True,
        "path": display,
        "namespace": identity.namespace,
        "normalized_path": normalized,
        "hash": record["hash"],
        "token": token,
        "lock_dir": display_repo_path(lock_dir),
    }


def releasable_owner(lock_dir: Path, *, token: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    owner = read_owner(lock_dir)
    if not owner:
        return None, {
            "ok": False,
            "error": "missing_owner_metadata",
            "lock_dir": display_repo_path(lock_dir),
        }
    record = lock_record(lock_dir)
    if owner.get("token") != token:
        return None, {"ok": False, "error": "token_mismatch", "lock": record}
    if record.get("suspicious") or not record.get("identity_consistent"):
        return None, {
            "ok": False,
            "error": "inconsistent_identity_metadata",
            "lock": record,
        }
    return owner, None


def release_one(path: str, *, token: str) -> dict[str, Any]:
    identity = canonicalize_path(path)
    normalized = identity.normalized_path
    display = identity.display
    namespace_root = identity_namespace_root(identity)
    lock_dir = lock_dir_for(
        normalized,
        namespace=identity.namespace,
        namespace_root=namespace_root,
    )
    if not lock_dir.exists():
        return {"ok": False, "path": display, "error": "not_claimed"}
    _owner, error = releasable_owner(lock_dir, token=token)
    if error:
        return {"path": display, **error}
    shutil.rmtree(lock_dir)
    return {"ok": True, "path": display, "released": True}


def release_owned_by_token(token: str) -> dict[str, Any]:
    candidates: list[tuple[Path, dict[str, Any]]] = []
    failures: list[dict[str, Any]] = []
    for lock_dir in iter_lock_dirs():
        owner = read_owner(lock_dir)
        if not owner or owner.get("token") != token:
            continue
        validated_owner, error = releasable_owner(lock_dir, token=token)
        if error:
            failures.append(error)
        elif validated_owner is not None:
            candidates.append((lock_dir, validated_owner))
    if failures:
        return {
            "ok": False,
            "error": "release_preflight_failed",
            "released": [],
            "failures": failures,
        }
    if not candidates:
        return {"ok": False, "error": "no_claims_for_token", "released": []}

    # Re-read every owner before deleting any claim. This keeps a changed or
    # corrupted member from turning a recovery release into a partial release.
    changed: list[dict[str, Any]] = []
    for lock_dir, expected_owner in candidates:
        current_owner = read_owner(lock_dir)
        if current_owner != expected_owner:
            changed.append({"lock_dir": display_repo_path(lock_dir), "error": "owner_changed_during_preflight"})
    if changed:
        return {
            "ok": False,
            "error": "release_preflight_failed",
            "released": [],
            "failures": changed,
        }

    released = []
    for lock_dir, owner in candidates:
        shutil.rmtree(lock_dir)
        released.append(
            {
                "path": owner.get("path") or owner.get("normalized_path"),
                "namespace": owner.get("namespace", "repo"),
                "lock_dir": display_repo_path(lock_dir),
            }
        )
    return {"ok": True, "released": released}


def unique_sorted_paths(paths: list[str]) -> list[str]:
    by_normalized: dict[tuple[str, str], str] = {}
    for path in paths:
        identity = canonicalize_path(path)
        by_normalized.setdefault((identity.namespace, identity.normalized_path), path)
    return [by_normalized[key] for key in sorted(by_normalized)]


def path_policy_error_payload(exc: PathPolicyError) -> dict[str, Any]:
    return {"ok": False, "error": "invalid_path", "detail": str(exc)}


def cmd_claim(args: argparse.Namespace) -> int:
    token = f"{TOKEN_PREFIX}{secrets.token_urlsafe(24)}"
    acquired: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    try:
        paths = unique_sorted_paths(args.path)
    except PathPolicyError as exc:
        emit(path_policy_error_payload(exc), pretty=args.pretty)
        return 2
    for path in paths:
        try:
            acquired.append(
                claim_one(
                    path,
                    actor=args.actor,
                    plan=args.plan,
                    session_id=args.session_id,
                    role=args.role,
                    note=args.note,
                    operation=args.operation,
                    stale_after_seconds=args.stale_after_seconds,
                    token=token,
                )
            )
        except LockError as exc:
            conflicts.append(json.loads(str(exc)))
            for item in reversed(acquired):
                release_one(item["normalized_path"], token=token)
            payload = {
                "ok": False,
                "error": "claim_conflict",
                "conflicts": conflicts,
                "released_after_partial_claim": [item["path"] for item in acquired],
            }
            emit(payload, pretty=args.pretty)
            return EX_TEMPFAIL

    payload = {
        "ok": True,
        "token": token,
        "claims": acquired,
    }
    emit(payload, pretty=args.pretty)
    return 0


def cmd_release(args: argparse.Namespace) -> int:
    if not args.path:
        try:
            payload = release_owned_by_token(args.token)
        except RegistryUnavailableError as exc:
            emit({"ok": False, "error": "registry_unavailable", "detail": str(exc)}, pretty=args.pretty)
            return 2
        emit(payload, pretty=args.pretty)
        return 0 if payload.get("ok") else 1
    try:
        paths = unique_sorted_paths(args.path)
    except PathPolicyError as exc:
        emit(path_policy_error_payload(exc), pretty=args.pretty)
        return 2
    try:
        results = [release_one(path, token=args.token) for path in paths]
    except RegistryUnavailableError as exc:
        emit({"ok": False, "error": "registry_unavailable", "detail": str(exc)}, pretty=args.pretty)
        return 2
    ok = all(item.get("ok") for item in results)
    emit({"ok": ok, "results": results}, pretty=args.pretty)
    return 0 if ok else 1


def iter_lock_dirs() -> list[Path]:
    if not LOCK_ROOT.exists():
        return []
    try:
        return sorted(path for path in LOCK_ROOT.iterdir() if path.is_dir() and path.name.endswith(".lock"))
    except OSError as exc:
        raise RegistryUnavailableError(str(exc)) from exc


def same_owner(
    lock: dict[str, Any],
    *,
    owner: dict[str, Any] | None,
    actor: str | None,
    session_id: str | None,
    token: str | None,
) -> bool:
    if token and owner and owner.get("token") == token:
        return True
    if actor and session_id and lock.get("actor") == actor and lock.get("session_id") == session_id:
        return True
    return False


def guard_targets(
    paths: list[str],
    *,
    actor: str | None = None,
    session_id: str | None = None,
    token: str | None = None,
    fail_closed: bool = True,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    reference_time = now or utc_now()
    try:
        targets = []
        for path in unique_sorted_paths(paths):
            identity = canonicalize_path(path)
            targets.append(
                {
                    "path": identity.display,
                    "namespace": identity.namespace,
                    "normalized_path": identity.normalized_path,
                }
            )
    except PathPolicyError as exc:
        return {
            "ok": False,
            "decision": "deny" if fail_closed else "allow",
            "reason_code": "invalid_target_path",
            "resolution": "human_required",
            "detail": str(exc),
            "targets": [],
        }

    try:
        lock_items = [(path, lock_record(path, now=reference_time), read_owner(path)) for path in iter_lock_dirs()]
    except RegistryUnavailableError as exc:
        return {
            "ok": False,
            "decision": "deny" if fail_closed else "allow",
            "reason_code": "registry_unavailable",
            "resolution": "human_required",
            "detail": str(exc),
            "targets": targets,
        }

    findings: list[dict[str, Any]] = []
    for target in targets:
        target_namespace = target["namespace"]
        target_path = target["normalized_path"]
        for _lock_dir, lock, owner in lock_items:
            lock_namespace = lock.get("namespace")
            lock_path = lock.get("normalized_path") or ""
            if (
                not lock_path
                or lock_namespace not in {"repo", "tmp"}
                or lock.get("identity_consistent") is False
            ) and lock.get("suspicious"):
                findings.append(
                    {
                        "target": target,
                        "reason_code": "suspicious_lock",
                        "resolution": "human_required",
                        "lock": lock,
                    }
                )
                continue
            if lock_namespace != target_namespace:
                continue
            if not lock_path or not paths_overlap(target_path, lock_path, namespace=target_namespace):
                continue
            if same_owner(lock, owner=owner, actor=actor, session_id=session_id, token=token):
                continue
            reason_code = "active_conflict"
            if lock.get("suspicious"):
                reason_code = "suspicious_lock"
            elif lock.get("stale_candidate"):
                reason_code = "stale_candidate"
            findings.append(
                {
                    "target": target,
                    "reason_code": reason_code,
                    "resolution": "human_required",
                    "lock": lock,
                }
            )

    if findings:
        priority = {
            "suspicious_lock": 0,
            "stale_candidate": 1,
            "active_conflict": 2,
        }
        reason_code = min((item["reason_code"] for item in findings), key=lambda value: priority.get(value, 99))
        return {
            "ok": False,
            "decision": "deny" if fail_closed else "allow",
            "reason_code": reason_code,
            "resolution": "human_required",
            "targets": targets,
            "findings": findings,
        }

    return {
        "ok": True,
        "decision": "allow",
        "reason_code": "allow",
        "resolution": None,
        "targets": targets,
        "findings": [],
    }


def cmd_list(args: argparse.Namespace) -> int:
    now = utc_now()
    try:
        locks = [lock_record(path, now=now) for path in iter_lock_dirs()]
    except RegistryUnavailableError as exc:
        emit({"ok": False, "error": "registry_unavailable", "detail": str(exc)}, pretty=args.pretty)
        return 2
    else:
        emit({"ok": True, "locks": locks}, pretty=args.pretty)
        return 0


def cmd_status(args: argparse.Namespace) -> int:
    try:
        identity = canonicalize_path(args.path)
    except PathPolicyError as exc:
        emit(path_policy_error_payload(exc), pretty=args.pretty)
        return 2
    normalized = identity.normalized_path
    display = identity.display
    namespace_root = identity_namespace_root(identity)
    lock_dir = lock_dir_for(
        normalized,
        namespace=identity.namespace,
        namespace_root=namespace_root,
    )
    if not lock_dir.exists():
        emit({"ok": True, "path": display, "namespace": identity.namespace, "claimed": False}, pretty=args.pretty)
        return 0
    try:
        lock = lock_record(lock_dir)
    except RegistryUnavailableError as exc:
        emit({"ok": False, "path": display, "error": "registry_unavailable", "detail": str(exc)}, pretty=args.pretty)
        return 2
    else:
        emit(
            {"ok": True, "path": display, "namespace": identity.namespace, "claimed": True, "lock": lock},
            pretty=args.pretty,
        )
        return 0


def cmd_guard(args: argparse.Namespace) -> int:
    payload = guard_targets(
        args.path,
        actor=args.actor,
        session_id=args.session_id,
        token=args.token,
        fail_closed=not args.warning_only,
    )
    emit(payload, pretty=args.pretty)
    return 0 if payload.get("decision") == "allow" else 2


def cmd_diagnose(args: argparse.Namespace) -> int:
    payload: dict[str, Any] = {
        "ok": True,
        "registry": {
            "path": display_repo_path(LOCK_ROOT),
            "exists": LOCK_ROOT.exists(),
            "scope": "repository",
            "repository_root": REPO_ROOT.as_posix(),
        },
    }
    if args.path:
        payload["guard"] = guard_targets(
            args.path,
            actor=args.actor,
            session_id=args.session_id,
            token=args.token,
            fail_closed=True,
        )
    try:
        payload["locks"] = [lock_record(path) for path in iter_lock_dirs()]
    except RegistryUnavailableError as exc:
        payload["ok"] = False
        payload["error"] = "registry_unavailable"
        payload["detail"] = str(exc)
    emit(payload, pretty=args.pretty)
    return 0 if payload.get("ok") else 2


def add_common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--pretty", action="store_true", help="print indented JSON")


def add_claim_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--path", action="append", required=True, help="path to claim; repeat for multi-path claims")
    parser.add_argument("--actor", default=os.environ.get("AGENT_LOCK_ACTOR", "unknown"))
    parser.add_argument("--plan")
    parser.add_argument("--session-id", default=os.environ.get("AGENT_LOCK_SESSION_ID") or os.environ.get("CLAUDE_CODE_SESSION_ID"))
    parser.add_argument("--role", default=os.environ.get("AGENT_LOCK_ROLE"))
    parser.add_argument("--note")
    parser.add_argument("--operation", default="edit")
    parser.add_argument("--stale-after-seconds", type=int, default=DEFAULT_STALE_SECONDS)


def add_identity_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--actor", default=os.environ.get("AGENT_LOCK_ACTOR"))
    parser.add_argument("--session-id", default=os.environ.get("AGENT_LOCK_SESSION_ID") or os.environ.get("CLAUDE_CODE_SESSION_ID"))
    parser.add_argument("--token")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Advisory path claim CLI for agents")
    subparsers = parser.add_subparsers(dest="command_name", required=True)

    claim = subparsers.add_parser("claim", help="claim one or more paths")
    add_common_arguments(claim)
    add_claim_arguments(claim)
    claim.set_defaults(func=cmd_claim)

    release = subparsers.add_parser("release", help="release one or more claimed paths")
    add_common_arguments(release)
    release.add_argument("--path", action="append", help="path to release; omit to release all identity-consistent claims owned by the token")
    release.add_argument("--token", required=True, help="release token returned by claim")
    release.set_defaults(func=cmd_release)

    list_cmd = subparsers.add_parser("list", help="list active claims")
    add_common_arguments(list_cmd)
    list_cmd.set_defaults(func=cmd_list)

    status = subparsers.add_parser("status", help="show claim status for a path")
    add_common_arguments(status)
    status.add_argument("--path", required=True)
    status.set_defaults(func=cmd_status)

    guard = subparsers.add_parser("guard", help="read-only pre-edit claim guard")
    add_common_arguments(guard)
    guard.add_argument("--path", action="append", required=True, help="path to check; repeat for multi-path edits")
    add_identity_arguments(guard)
    guard.add_argument("--warning-only", action="store_true", help="report conflicts but exit successfully")
    guard.set_defaults(func=cmd_guard)

    diagnose = subparsers.add_parser("diagnose", help="read-only diagnostics for guard denials and lock state")
    add_common_arguments(diagnose)
    diagnose.add_argument("--path", action="append", help="optional path to evaluate; repeat for multi-path edits")
    add_identity_arguments(diagnose)
    diagnose.set_defaults(func=cmd_diagnose)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
