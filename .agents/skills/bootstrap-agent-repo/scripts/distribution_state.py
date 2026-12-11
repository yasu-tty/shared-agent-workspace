#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


DISTRIBUTION_NAME = "shared-agent-workspace"
MANIFEST_SCHEMA_VERSION = 1
STATE_SCHEMA_VERSION = 1
INITIAL_RELEASE_VERSION = "0.1.1"
STATE_RELATIVE_PATH = Path(".agents/shared-agent-workspace-install.json")

MANIFEST_FIELDS = {
    "manifest_schema_version",
    "distribution",
    "release_version",
    "validation_contract_version",
}
STATE_FIELDS = {
    "state_schema_version",
    "distribution",
    "status",
    "release_version",
    "validation_contract_version",
    "reason_codes",
}
STATE_STATUSES = {"complete", "partial", "invalidated"}
REASON_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
SEMVER_RE = re.compile(
    r"^(0|[1-9][0-9]*)\."
    r"(0|[1-9][0-9]*)\."
    r"(0|[1-9][0-9]*)"
    r"(?:-((?:0|[1-9][0-9]*|[0-9A-Za-z-]*[A-Za-z-][0-9A-Za-z-]*)"
    r"(?:\.(?:0|[1-9][0-9]*|[0-9A-Za-z-]*[A-Za-z-][0-9A-Za-z-]*))*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)


class DistributionStateError(ValueError):
    pass


@dataclass(frozen=True)
class SemVer:
    major: int
    minor: int
    patch: int
    prerelease: tuple[str, ...] | None


@dataclass(frozen=True)
class DistributionManifest:
    manifest_schema_version: int
    distribution: str
    release_version: str
    validation_contract_version: int


@dataclass(frozen=True)
class InstalledState:
    state_schema_version: int
    distribution: str
    status: str
    release_version: str | None = None
    validation_contract_version: int | None = None
    reason_codes: tuple[str, ...] = ()


def _strict_json_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        detail = error.strerror or type(error).__name__
        raise DistributionStateError(f"cannot read JSON: {detail}") from error
    except (UnicodeError, json.JSONDecodeError) as error:
        raise DistributionStateError(f"cannot read valid JSON: {error}") from error
    if not isinstance(value, dict):
        raise DistributionStateError("JSON root must be an object")
    return value


def _require_exact_fields(value: dict[str, Any], expected: set[str], *, label: str) -> None:
    unknown = sorted(set(value) - expected)
    missing = sorted(expected - set(value))
    if unknown:
        raise DistributionStateError(f"{label} has unknown fields: {', '.join(unknown)}")
    if missing:
        raise DistributionStateError(f"{label} is missing fields: {', '.join(missing)}")


def _is_plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def parse_semver(value: str) -> SemVer:
    match = SEMVER_RE.fullmatch(value)
    if match is None:
        raise DistributionStateError(f"invalid SemVer: {value!r}")
    prerelease = tuple(match.group(4).split(".")) if match.group(4) else None
    return SemVer(int(match.group(1)), int(match.group(2)), int(match.group(3)), prerelease)


def compare_semver(left: str, right: str) -> int:
    left_version = parse_semver(left)
    right_version = parse_semver(right)
    left_core = (left_version.major, left_version.minor, left_version.patch)
    right_core = (right_version.major, right_version.minor, right_version.patch)
    if left_core != right_core:
        return -1 if left_core < right_core else 1
    if left_version.prerelease is None or right_version.prerelease is None:
        if left_version.prerelease is right_version.prerelease:
            return 0
        return 1 if left_version.prerelease is None else -1
    for left_part, right_part in zip(left_version.prerelease, right_version.prerelease):
        if left_part == right_part:
            continue
        left_numeric = left_part.isdigit()
        right_numeric = right_part.isdigit()
        if left_numeric and right_numeric:
            return -1 if int(left_part) < int(right_part) else 1
        if left_numeric != right_numeric:
            return -1 if left_numeric else 1
        return -1 if left_part < right_part else 1
    if len(left_version.prerelease) == len(right_version.prerelease):
        return 0
    return -1 if len(left_version.prerelease) < len(right_version.prerelease) else 1


def load_manifest(path: Path) -> DistributionManifest:
    value = _strict_json_object(path)
    _require_exact_fields(value, MANIFEST_FIELDS, label="distribution manifest")
    if not _is_plain_int(value["manifest_schema_version"]) or value["manifest_schema_version"] != MANIFEST_SCHEMA_VERSION:
        raise DistributionStateError(
            f"unsupported manifest_schema_version: {value['manifest_schema_version']!r}"
        )
    if value["distribution"] != DISTRIBUTION_NAME:
        raise DistributionStateError(f"unexpected distribution: {value['distribution']!r}")
    if not isinstance(value["release_version"], str):
        raise DistributionStateError("release_version must be a string")
    parse_semver(value["release_version"])
    contract = value["validation_contract_version"]
    if not _is_plain_int(contract) or contract < 1:
        raise DistributionStateError("validation_contract_version must be a positive integer")
    return DistributionManifest(
        manifest_schema_version=MANIFEST_SCHEMA_VERSION,
        distribution=DISTRIBUTION_NAME,
        release_version=value["release_version"],
        validation_contract_version=contract,
    )


def load_installed_state(path: Path) -> InstalledState:
    value = _strict_json_object(path)
    unknown = sorted(set(value) - STATE_FIELDS)
    if unknown:
        raise DistributionStateError(f"installed state has unknown fields: {', '.join(unknown)}")
    required = {"state_schema_version", "distribution", "status", "reason_codes"}
    missing = sorted(required - set(value))
    if missing:
        raise DistributionStateError(f"installed state is missing fields: {', '.join(missing)}")
    if not _is_plain_int(value["state_schema_version"]) or value["state_schema_version"] != STATE_SCHEMA_VERSION:
        raise DistributionStateError(f"unsupported state_schema_version: {value['state_schema_version']!r}")
    if value["distribution"] != DISTRIBUTION_NAME:
        raise DistributionStateError(f"unexpected installed distribution: {value['distribution']!r}")
    status = value["status"]
    if status not in STATE_STATUSES:
        raise DistributionStateError(f"unsupported installed status: {status!r}")
    reasons = value["reason_codes"]
    if not isinstance(reasons, list) or any(not isinstance(item, str) or not REASON_RE.fullmatch(item) for item in reasons):
        raise DistributionStateError("reason_codes must be a list of kebab-case strings")
    release_version = value.get("release_version")
    contract = value.get("validation_contract_version")
    if status == "complete" and (release_version is None or contract is None):
        raise DistributionStateError("complete installed state requires release and validation contract versions")
    if status == "complete" and reasons:
        raise DistributionStateError("complete installed state must not contain reason codes")
    if (release_version is None) != (contract is None):
        raise DistributionStateError("installed release and validation contract versions must appear together")
    if release_version is not None:
        if not isinstance(release_version, str):
            raise DistributionStateError("installed release_version must be a string")
        parse_semver(release_version)
    if contract is not None and (not _is_plain_int(contract) or contract < 1):
        raise DistributionStateError("installed validation_contract_version must be a positive integer")
    return InstalledState(
        state_schema_version=STATE_SCHEMA_VERSION,
        distribution=DISTRIBUTION_NAME,
        status=status,
        release_version=release_version,
        validation_contract_version=contract,
        reason_codes=tuple(reasons),
    )


def make_installed_state(
    manifest: DistributionManifest,
    status: str,
    *,
    reason_codes: list[str] | tuple[str, ...] = (),
) -> InstalledState:
    if status not in STATE_STATUSES:
        raise DistributionStateError(f"unsupported installed status: {status!r}")
    for reason in reason_codes:
        if not REASON_RE.fullmatch(reason):
            raise DistributionStateError(f"invalid reason code: {reason!r}")
    return InstalledState(
        state_schema_version=STATE_SCHEMA_VERSION,
        distribution=manifest.distribution,
        status=status,
        release_version=manifest.release_version,
        validation_contract_version=manifest.validation_contract_version,
        reason_codes=tuple(sorted(set(reason_codes))),
    )


def make_unversioned_invalidated_state(*, reason_codes: list[str] | tuple[str, ...]) -> InstalledState:
    for reason in reason_codes:
        if not REASON_RE.fullmatch(reason):
            raise DistributionStateError(f"invalid reason code: {reason!r}")
    return InstalledState(
        state_schema_version=STATE_SCHEMA_VERSION,
        distribution=DISTRIBUTION_NAME,
        status="invalidated",
        reason_codes=tuple(sorted(set(reason_codes))),
    )


def make_carried_forward_invalidated_state(state_path: Path, *, reason: str) -> InstalledState:
    # Invalidation revokes what is actually installed, so it keeps the prior
    # release/contract rather than labeling the target with the candidate
    # artifact. Prior partial/invalidated reasons stay because their skips are
    # still unresolved. A missing prior state yields a version-less record so
    # the rollback itself remains visible. An existing state that cannot be
    # interpreted stays untouched: replacing it would bypass fail-closed
    # handling and could let an older bootstrap apply over a newer schema.
    if not REASON_RE.fullmatch(reason):
        raise DistributionStateError(f"invalid reason code: {reason!r}")
    if state_path.is_symlink():
        raise DistributionStateError(f"refusing symlinked installed-state path: {STATE_RELATIVE_PATH.as_posix()}")
    if not state_path.exists():
        return make_unversioned_invalidated_state(reason_codes=[reason])
    prior = load_installed_state(state_path)
    return InstalledState(
        state_schema_version=STATE_SCHEMA_VERSION,
        distribution=DISTRIBUTION_NAME,
        status="invalidated",
        release_version=prior.release_version,
        validation_contract_version=prior.validation_contract_version,
        reason_codes=tuple(sorted({*prior.reason_codes, reason})),
    )


def state_relation(manifest: DistributionManifest, state_path: Path) -> dict[str, Any]:
    report: dict[str, Any] = {
        "candidate_release": manifest.release_version,
        "distribution": manifest.distribution,
        "installed_release": None,
        "installed_status": "missing",
        "relation": "legacy-unknown",
        "state_path": STATE_RELATIVE_PATH.as_posix(),
        "validation_contract_version": manifest.validation_contract_version,
    }
    if state_path.is_symlink():
        report["installed_status"] = "incompatible"
        report["relation"] = "incompatible"
        report["state_error"] = f"refusing symlinked installed-state path: {STATE_RELATIVE_PATH.as_posix()}"
        return report
    if not state_path.exists():
        return report
    try:
        state = load_installed_state(state_path)
    except DistributionStateError as error:
        report["installed_status"] = "incompatible"
        report["relation"] = "incompatible"
        report["state_error"] = str(error)
        return report
    report["installed_status"] = state.status
    report["installed_release"] = state.release_version
    if state.release_version is not None:
        comparison = compare_semver(state.release_version, manifest.release_version)
        report["release_relation"] = (
            "current" if comparison == 0 else ("update-available" if comparison < 0 else "downgrade")
        )
    if state.status != "complete":
        report["relation"] = state.status
        report["reason_codes"] = list(state.reason_codes)
        return report
    report["relation"] = report["release_relation"]
    return report


def _state_payload(state: InstalledState) -> dict[str, Any]:
    payload = asdict(state)
    payload["reason_codes"] = list(state.reason_codes)
    return {key: value for key, value in payload.items() if value is not None}


def write_installed_state(target_root: Path, state: InstalledState) -> Path:
    target_root = target_root.resolve()
    state_path = target_root / STATE_RELATIVE_PATH
    current = target_root
    relative_parts: list[str] = []
    for part in STATE_RELATIVE_PATH.parts[:-1]:
        current = current / part
        relative_parts.append(part)
        relative = Path(*relative_parts).as_posix()
        if current.is_symlink():
            raise DistributionStateError(f"refusing symlinked installed-state parent: {relative}")
        if current.exists() and not current.is_dir():
            raise DistributionStateError(f"installed-state parent is not a directory: {relative}")
    if state_path.is_symlink() or (state_path.exists() and not state_path.is_file()):
        raise DistributionStateError(f"refusing unsafe installed-state path: {STATE_RELATIVE_PATH.as_posix()}")
    state_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=state_path.parent,
            prefix=f".{state_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary_name = handle.name
            json.dump(_state_payload(state), handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary_name, 0o644)
        os.replace(temporary_name, state_path)
        temporary_name = None
    finally:
        if temporary_name is not None:
            Path(temporary_name).unlink(missing_ok=True)
    return state_path


def publication_decision(
    candidate: DistributionManifest,
    previous: DistributionManifest | None,
    *,
    content_changed: bool,
) -> dict[str, Any]:
    if previous is None:
        if candidate.release_version != INITIAL_RELEASE_VERSION:
            raise DistributionStateError(
                f"initial publication must establish release {INITIAL_RELEASE_VERSION}, got {candidate.release_version}"
            )
        return {"decision": "allow", "reason": "initial-release", "candidate_release": candidate.release_version}
    comparison = compare_semver(candidate.release_version, previous.release_version)
    if comparison < 0:
        raise DistributionStateError(
            f"release version decreased: {previous.release_version} -> {candidate.release_version}"
        )
    if content_changed and comparison <= 0:
        raise DistributionStateError(
            f"distributed content changed without a release increase: {candidate.release_version}"
        )
    if not content_changed and comparison == 0:
        reason = "unchanged-content-and-release"
    elif comparison > 0:
        reason = "release-increased"
    else:
        raise DistributionStateError("release/content relationship is inconsistent")
    return {
        "candidate_release": candidate.release_version,
        "content_changed": content_changed,
        "decision": "allow",
        "previous_release": previous.release_version,
        "reason": reason,
    }


def publication_content_changed(itemized_lines: list[str]) -> bool:
    for line in itemized_lines:
        stripped = line.rstrip("\n")
        if not stripped:
            continue
        itemized = stripped.split(maxsplit=1)[0]
        if itemized.startswith(".d"):
            continue
        if re.fullmatch(r"\.f\.\.t\.+", itemized):
            continue
        return True
    return False


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Validate shared-agent-workspace distribution metadata.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    validate = subparsers.add_parser("validate-manifest")
    validate.add_argument("--path", type=Path, required=True)
    publication = subparsers.add_parser("publication-check")
    publication.add_argument("--candidate", type=Path, required=True)
    publication.add_argument("--previous", type=Path)
    publication.add_argument("--content-changed", choices=("yes", "no"), required=True)
    subparsers.add_parser("publication-content-changed")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    try:
        if args.command == "validate-manifest":
            manifest = load_manifest(args.path)
            print(json.dumps(asdict(manifest), sort_keys=True))
            return 0
        if args.command == "publication-content-changed":
            print("yes" if publication_content_changed(list(sys.stdin)) else "no")
            return 0
        candidate = load_manifest(args.candidate)
        previous = load_manifest(args.previous) if args.previous is not None else None
        report = publication_decision(candidate, previous, content_changed=args.content_changed == "yes")
        print(json.dumps(report, sort_keys=True))
        return 0
    except DistributionStateError as error:
        print(json.dumps({"decision": "deny", "error": str(error)}, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
