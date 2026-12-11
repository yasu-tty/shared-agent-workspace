#!/usr/bin/env python3
"""Read-only validation of an installed shared-agent-workspace release."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# The installed skill may itself live below --target. Importing its sibling must
# not create a __pycache__ there during a read-only check.
_previous_bytecode_setting = sys.dont_write_bytecode
sys.dont_write_bytecode = True
try:
    from distribution_state import (
        DISTRIBUTION_NAME,
        STATE_RELATIVE_PATH,
        DistributionStateError,
        load_installed_state,
        load_manifest,
        state_relation,
    )
finally:
    sys.dont_write_bytecode = _previous_bytecode_setting


SELF_CHECK_SCHEMA_VERSION = 1
SUPPORTED_CONTRACT_VERSION = 1
MANAGED_AGENT_LOCK_FILES = (
    "scripts/agent_lock.py",
    "scripts/hooks/agent_lock_guard.py",
)

# Public root-test names shipped with release 0.1.0. A matching name is only a
# migration hint, not evidence that adopter-owned content is an exact copy.
PUBLIC_TEST_NAMES_0_1_0 = frozenset(
    {
        "test_agent_lock_bundle.py",
        "test_agent_lock_cli.py",
        "test_agent_session_hooks.py",
        "test_bootstrap_distribution_state.py",
        "test_bootstrap_runtime_dirs.py",
        "test_bootstrap_self_check.py",
        "test_distribution_state.py",
        "test_plan_consistency.py",
        "test_plan_required_bundle.py",
        "test_plan_required_guard.py",
    }
)


def _regular_file_under(root: Path, relative: Path) -> bool:
    path = root
    for part in relative.parts:
        path = path / part
        if path.is_symlink():
            return False
    return path.is_file()


def _safe_state_parent(target: Path) -> bool:
    parent = target
    for part in STATE_RELATIVE_PATH.parts[:-1]:
        parent = parent / part
        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
            return False
    return True


def run_agent_lock_fixture(source: bytes, script_path: Path) -> list[str]:
    """Exercise verified installed source in memory, without importing it."""
    namespace = {"__name__": "_managed_agent_lock_fixture", "__file__": str(script_path)}
    try:
        exec(compile(source, str(script_path), "exec"), namespace)
        canonicalize = namespace["canonicalize_path"]
        identity_root = namespace["identity_namespace_root"]
        path_hash = namespace["path_hash"]
        legacy_root = namespace["TMP_ROOT"]
        process_root = namespace["PROCESS_TMP_ROOT"]
        repo_identity = canonicalize("tmp/self-check-probe")
        legacy_identity = canonicalize(str(legacy_root / "self-check-probe"))
        process_identity = canonicalize(str(process_root / "self-check-probe"))
        if repo_identity.namespace != "repo" or legacy_identity.namespace != "tmp":
            return ["canonical-temporary-root"]
        if process_identity.namespace != "tmp":
            return ["canonical-temporary-root"]
        repo_hash = path_hash(repo_identity.normalized_path, namespace="repo")
        legacy_hash = path_hash(
            legacy_identity.normalized_path,
            namespace="tmp",
            namespace_root=identity_root(legacy_identity),
        )
        if repo_hash == legacy_hash or identity_root(legacy_identity) is not None:
            return ["temporary-namespace-isolation"]
        if process_root != legacy_root and legacy_root not in process_root.parents:
            root = identity_root(process_identity)
            if root != str(process_root):
                return ["temporary-root-identity"]
            bound_hash = path_hash(process_identity.normalized_path, namespace="tmp", namespace_root=root)
            unbound_hash = path_hash(process_identity.normalized_path, namespace="tmp")
            if bound_hash == unbound_hash:
                return ["temporary-root-identity"]
    except (Exception, SystemExit):
        return ["canonical-temporary-root"]
    return []


def _adopter_test_advisories(target: Path) -> list[dict[str, str]]:
    tests_dir = target / "tests"
    if tests_dir.is_symlink():
        return [{"kind": "tests-directory-symlink", "path": "tests"}]
    if not tests_dir.is_dir():
        return []
    try:
        names = sorted(
            path.name for path in tests_dir.iterdir()
            if path.name in PUBLIC_TEST_NAMES_0_1_0 and path.is_file()
        )
    except OSError:
        return [{"kind": "tests-scan-unavailable", "path": "tests"}]
    return [{"kind": "possible-template-test-copy", "path": f"tests/{name}"} for name in names]


def run_self_check(target: Path, *, skill_dir: Path | None = None) -> tuple[int, dict[str, object]]:
    """Return an exit code and a path-safe report; never write to target."""
    target = Path(target)
    skill_dir = Path(skill_dir) if skill_dir is not None else Path(__file__).parent.parent
    report: dict[str, object] = {
        "self_check_schema_version": SELF_CHECK_SCHEMA_VERSION,
        "distribution": DISTRIBUTION_NAME,
        "candidate_release": None,
        "validation_contract_version": None,
        "installed_release": None,
        "installed_status": "unknown",
        "relation": "incompatible",
        "managed_validation": {"status": "fail", "failed_checks": []},
        "adopter_test_advisories": [],
        "migration_guidance": [],
    }
    failed: list[str] = []
    if target.is_symlink() or not target.is_dir():
        failed.append("target-directory")
        report["managed_validation"] = {"status": "fail", "failed_checks": failed}
        return 2, report
    report["adopter_test_advisories"] = _adopter_test_advisories(target)

    manifest_path = Path("distribution.json")
    if not _regular_file_under(skill_dir, manifest_path):
        failed.append("candidate-manifest")
    else:
        try:
            manifest = load_manifest(skill_dir / manifest_path)
        except DistributionStateError:
            failed.append("candidate-manifest")
    if failed:
        report["managed_validation"] = {"status": "fail", "failed_checks": failed}
        return 2, report
    report["candidate_release"] = manifest.release_version
    report["validation_contract_version"] = manifest.validation_contract_version
    if manifest.validation_contract_version != SUPPORTED_CONTRACT_VERSION:
        report["managed_validation"] = {"status": "fail", "failed_checks": ["unsupported-validation-contract"]}
        return 2, report

    if not _safe_state_parent(target):
        relation = "incompatible"
        installed_status = "incompatible"
    else:
        relation_report = state_relation(manifest, target / STATE_RELATIVE_PATH)
        relation = relation_report["relation"]
        installed_status = relation_report["installed_status"]
        report["installed_release"] = relation_report["installed_release"]
    report["relation"] = relation
    report["installed_status"] = installed_status

    if relation == "current" and installed_status == "complete":
        try:
            installed = load_installed_state(target / STATE_RELATIVE_PATH)
        except DistributionStateError:
            failed.append("installed-state")
        else:
            if installed.validation_contract_version != manifest.validation_contract_version:
                failed.append("installed-validation-contract")

    agent_lock_source: bytes | None = None
    for relative_text in MANAGED_AGENT_LOCK_FILES:
        relative = Path(relative_text)
        check_name = relative.stem.replace("_", "-")
        installed_path = target / relative
        template_path = skill_dir / "assets" / "templates" / relative
        if not _regular_file_under(target, relative):
            failed.append(f"managed-{check_name}-missing-or-unsafe")
            continue
        if not _regular_file_under(skill_dir, Path("assets") / "templates" / relative):
            failed.append(f"candidate-{check_name}-missing-or-unsafe")
            continue
        try:
            installed_bytes = installed_path.read_bytes()
            candidate_bytes = template_path.read_bytes()
        except OSError:
            failed.append(f"managed-{check_name}-unreadable")
            continue
        if installed_bytes != candidate_bytes:
            failed.append(f"managed-{check_name}-drift")
        elif relative_text == "scripts/agent_lock.py":
            agent_lock_source = installed_bytes
    if agent_lock_source is not None:
        failed.extend(run_agent_lock_fixture(agent_lock_source, target / "scripts/agent_lock.py"))

    if relation == "incompatible":
        failed.insert(0, "installed-state-incompatible")
    elif relation != "current" or installed_status != "complete":
        failed.insert(0, "installed-state-not-current")
    status = "fail" if any(check != "installed-state-not-current" for check in failed) else "incomplete" if failed else "pass"
    report["managed_validation"] = {"status": status, "failed_checks": failed}
    guidance: list[str] = []
    if relation == "legacy-unknown":
        guidance.append("review-legacy-install-before-reapply")
    elif relation != "current":
        guidance.append("repair-or-update-managed-install")
    if report["adopter_test_advisories"]:
        guidance.extend(["manually-compare-possible-template-tests", "review-old-temp-root-and-bundle-metadata"])
    report["migration_guidance"] = guidance
    return (0 if status == "pass" else 1), report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=Path, required=True, help="installed repository root to inspect")
    args = parser.parse_args(argv)
    code, report = run_self_check(args.target)
    print(json.dumps(report, sort_keys=True, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
