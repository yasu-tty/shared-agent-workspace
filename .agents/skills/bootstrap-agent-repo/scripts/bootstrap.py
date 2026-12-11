#!/usr/bin/env python3
from __future__ import annotations

import argparse
import fnmatch
import json
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from agent_lock_bundle import (
    AGENT_ASSETS,
    CODEX_FEATURE_CONFIG,
    CONFIG_PATHS,
    ensure_no_active_transaction,
    inspect_recovery_transaction,
    path_safety_error,
    reconcile_agent_lock_bundle,
    recover_interrupted,
    rollback_transaction,
)
from plan_required_bundle import ASSETS as PLAN_REQUIRED_ASSETS
from plan_required_bundle import reconcile_plan_required_bundle
from distribution_state import (
    DISTRIBUTION_NAME,
    STATE_RELATIVE_PATH,
    DistributionManifest,
    DistributionStateError,
    load_installed_state,
    load_manifest,
    make_carried_forward_invalidated_state,
    make_installed_state,
    state_relation,
    write_installed_state,
)


EXCLUDE_FROM_SELF_INSTALL = {
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
}

NON_DISTRIBUTED_TEMPLATE_PATHS = {
    "README.md",
}

PROJECT_OWNED_CREATE_ONLY_PATHS = {
    ".agents/runtime/.gitignore",
    "docs/agent/PROJECT_CONTEXT.md",
}

MANAGED_AGENT_LOCK_PATHS = {
    CODEX_FEATURE_CONFIG.as_posix(),
    *(path.as_posix() for path in CONFIG_PATHS.values()),
    *(path.as_posix() for paths in AGENT_ASSETS.values() for path in paths),
}

MANAGED_PLAN_REQUIRED_PATHS = {
    *(path.as_posix() for path in PLAN_REQUIRED_ASSETS),
}

# The agent-runtime permission profile grants sandbox writes only inside these
# directories, and the sandbox cannot create them because the parent
# .agents/runtime stays read-only; bootstrap must pre-create them so runtime
# coordination works in fresh repositories.
RUNTIME_DIR_PATHS = (
    ".agents/runtime/locks",
    ".agents/runtime/agent-sessions",
)

# Backups of overwritten files are written under this base before the runtime
# guard runs, so it must be validated for symlink containment like the runtime
# directories; a symlink here would copy prior files outside the target (RF-21).
BACKUP_BASE_REL = ".agents/bootstrap-backups"


@dataclass(frozen=True)
class CopyPlan:
    rel: str
    source: Path
    target: Path
    action: str
    reason: str


def as_posix(path: Path) -> str:
    return path.as_posix()


def is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def matches_any(rel: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(rel, pattern) for pattern in patterns)


def should_copy(rel: str, includes: list[str], excludes: list[str]) -> bool:
    if includes and not matches_any(rel, includes):
        return False
    return not matches_any(rel, excludes)


def iter_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            rel = as_posix(path.relative_to(root))
            raise SystemExit(f"Refusing symlink in template source: {rel}")
        if path.is_file():
            files.append(path)
    return files


def check_root_sync(repo_root: Path, templates_dir: Path) -> int:
    mismatches = 0
    for source in iter_files(templates_dir):
        rel_path = source.relative_to(templates_dir)
        rel = as_posix(rel_path)
        if rel in NON_DISTRIBUTED_TEMPLATE_PATHS:
            print(f"FORBIDDEN_TEMPLATE {rel}")
            mismatches += 1
            continue

        root_file = repo_root / rel_path

        if not root_file.exists():
            print(f"MISSING {rel}")
            mismatches += 1
            continue

        if root_file.is_symlink():
            print(f"SYMLINK {rel}")
            mismatches += 1
            continue

        if not root_file.is_file():
            print(f"NOT_FILE {rel}")
            mismatches += 1
            continue

        if root_file.read_bytes() != source.read_bytes():
            if rel in PROJECT_OWNED_CREATE_ONLY_PATHS:
                print(f"PROJECT_OWNED_DIFF {rel}")
                continue
            print(f"DIFF {rel}")
            mismatches += 1

    if mismatches:
        print(f"root_template_sync=failed mismatches={mismatches}")
        return 1

    print("root_template_sync=ok")
    return 0


def build_plan(
    source_root: Path,
    target_root: Path,
    *,
    prefix: Path = Path(),
    force: bool,
    includes: list[str],
    excludes: list[str],
) -> list[CopyPlan]:
    plans: list[CopyPlan] = []

    for source in iter_files(source_root):
        if any(part in EXCLUDE_FROM_SELF_INSTALL for part in source.parts):
            continue

        rel_path = prefix / source.relative_to(source_root)
        rel = as_posix(rel_path)
        if rel in NON_DISTRIBUTED_TEMPLATE_PATHS:
            continue

        if not should_copy(rel, includes, excludes):
            continue

        target = (target_root / rel_path).resolve()
        if not is_relative_to(target, target_root):
            raise SystemExit(f"Refusing to write outside target: {rel}")

        if not target.exists():
            plans.append(CopyPlan(rel, source, target, "create", "missing"))
            continue

        if target.is_dir():
            plans.append(CopyPlan(rel, source, target, "skip", "target is a directory"))
            continue

        if rel in PROJECT_OWNED_CREATE_ONLY_PATHS:
            plans.append(CopyPlan(rel, source, target, "preserve", "project-owned; never overwritten"))
            continue

        if target.read_bytes() == source.read_bytes():
            plans.append(CopyPlan(rel, source, target, "identical", "same content"))
            continue

        if force:
            plans.append(CopyPlan(rel, source, target, "overwrite", "different content"))
        else:
            plans.append(CopyPlan(rel, source, target, "skip", "exists; use --force to overwrite"))

    return plans


def copy_file(plan: CopyPlan, *, backup_root: Path | None, target_dir: Path) -> None:
    if plan.action == "overwrite" and backup_root is not None:
        # Re-validate the backup base at the sink so a symlink or non-directory
        # swapped in after the preflight cannot redirect the backup outside the
        # target or crash with NotADirectoryError mid-run (RF-21/RF-22).
        backup_error = write_root_error(target_dir, Path(BACKUP_BASE_REL))
        if backup_error is not None:
            raise SystemExit(f"Refusing to write backup: {backup_error}")
        backup_path = backup_root / plan.rel
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(plan.target, backup_path)

    plan.target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(plan.source, plan.target)


def apply_plan(plans: list[CopyPlan], *, dry_run: bool, backup_root: Path | None, target_dir: Path) -> None:
    if dry_run:
        return

    for plan in plans:
        if plan.action in {"create", "overwrite"}:
            copy_file(plan, backup_root=backup_root, target_dir=target_dir)


def ensure_runtime_dirs(target_dir: Path, *, dry_run: bool) -> dict[str, list[str]]:
    report: dict[str, list[str]] = {"created": [], "existing": [], "planned": [], "errors": []}
    for rel in RUNTIME_DIR_PATHS:
        # A symlinked component would let mkdir/is_dir act outside the selected
        # target, so unsafe paths are rejected before acceptance and creation.
        safety_error = path_safety_error(target_dir, Path(rel))
        if safety_error is not None:
            report["errors"].append(safety_error)
            continue
        path = target_dir / rel
        if path.is_dir():
            report["existing"].append(rel)
            continue
        if dry_run:
            report["planned"].append(rel)
            continue
        try:
            path.mkdir(parents=True, exist_ok=True)
            report["created"].append(rel)
        except OSError as error:
            report["errors"].append(f"{rel}: {error}")
    return report


def write_root_error(target_dir: Path, rel: Path) -> str | None:
    """Reject a write root that cannot be safely created into.

    Combines the symlink/containment check with a directory-type check: an
    existing component that is a regular file (not a directory) cannot be
    traversed or `mkdir`-ed into and would raise `NotADirectoryError` mid-run,
    so it must fail closed before any mutation. Missing components are allowed
    because they are created later (RF-21/RF-22).
    """
    safety_error = path_safety_error(target_dir, rel)
    if safety_error is not None:
        return safety_error
    current = target_dir / rel
    while current != target_dir:
        if current.exists() and not current.is_dir():
            bad = current.relative_to(target_dir).as_posix()
            return f"managed path component is not a directory: {bad}"
        current = current.parent
    return None


def preflight_write_roots(target_dir: Path, *, backup_root: Path | None) -> list[str]:
    """Validate every write root before any mutation.

    Bootstrap copies/overwrites managed files and writes backups before the
    runtime-directory guard runs, so an unsafe symlink or a non-directory
    component at a runtime subtree or the backup base would only be caught
    after mutation. This read-only preflight lets the command fail closed
    before writing anything (RF-21/RF-22).
    """
    roots = list(RUNTIME_DIR_PATHS)
    if backup_root is not None:
        roots.append(BACKUP_BASE_REL)
    errors: list[str] = []
    for rel in roots:
        error = write_root_error(target_dir, Path(rel))
        if error is not None:
            errors.append(error)
    return errors


def make_backup_root(target_dir: Path) -> Path:
    base = target_dir / BACKUP_BASE_REL
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    candidate = base / stamp
    suffix = 1
    while candidate.exists():
        candidate = base / f"{stamp}-{suffix:02d}"
        suffix += 1
    return candidate


def print_plan(plans: list[CopyPlan], *, mode: str, target_dir: Path, backup_root: Path | None) -> None:
    counts: dict[str, int] = {}
    for plan in plans:
        counts[plan.action] = counts.get(plan.action, 0) + 1

    print(f"[{mode}] target={target_dir}")
    if backup_root is not None:
        print(f"backup_dir={backup_root}")

    for action in ("create", "overwrite", "identical", "preserve", "skip"):
        print(f"{action}={counts.get(action, 0)}")

    for plan in plans:
        marker = {
            "create": "+",
            "overwrite": "!",
            "identical": "=",
            "preserve": "~",
            "skip": "-",
        }[plan.action]
        print(f"  {marker} {plan.rel} ({plan.reason})")


def distribution_status(manifest: DistributionManifest, target_dir: Path) -> dict[str, object]:
    return state_relation(manifest, target_dir / STATE_RELATIVE_PATH)


def managed_mutation_planned(
    plans: list[CopyPlan],
    runtime_report: dict[str, list[str]],
    bundle_report: dict[str, object] | None,
    plan_required_report: dict[str, object] | None,
) -> bool:
    return bool(
        any(plan.action in {"create", "overwrite"} for plan in plans)
        or runtime_report["planned"]
        or (bundle_report is not None and bundle_report.get("would_change"))
        or (plan_required_report is not None and plan_required_report.get("would_change"))
    )


def distribution_completeness_reasons(
    args: argparse.Namespace,
    plans: list[CopyPlan],
    runtime_report: dict[str, list[str]],
    bundle_report: dict[str, object] | None,
    plan_required_report: dict[str, object] | None,
) -> list[str]:
    reasons: list[str] = []
    if args.include or args.exclude:
        reasons.append("filtered-apply")
    if args.no_self_skill:
        reasons.append("self-skill-excluded")
    if args.agent_lock_hooks != "both":
        reasons.append("noncanonical-agent-profile")
    if any(plan.action == "skip" for plan in plans):
        reasons.append("managed-files-skipped")
    if runtime_report["errors"]:
        reasons.append("runtime-directory-error")
    if bundle_report is None or bundle_report.get("overall") not in {"full_success", "no_change"}:
        reasons.append("agent-lock-bundle-incomplete")
    if plan_required_report is not None and plan_required_report.get("overall") not in {"full_success", "no_change"}:
        reasons.append("plan-required-bundle-incomplete")
    return sorted(set(reasons))


def command_exit_code(
    runtime_report: dict[str, list[str]],
    bundle_report: dict[str, object] | None,
    plan_required_report: dict[str, object] | None,
) -> int:
    if runtime_report["errors"]:
        return 1
    if bundle_report and bundle_report["overall"] == "error":
        return 1
    if bundle_report and bundle_report["overall"] in {"partial", "blocked"}:
        return 2
    if plan_required_report and plan_required_report["overall"] == "error":
        return 1
    if plan_required_report and plan_required_report["overall"] in {"partial", "blocked"}:
        return 2
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Bootstrap a Codex + Claude Code AI agent coordination template.")
    parser.add_argument("--target", required=True, help="Target repository directory")
    parser.add_argument("--force", action="store_true", help="Overwrite files whose content differs")
    parser.add_argument("--backup", action="store_true", help="Back up overwritten files under .agents/bootstrap-backups")
    parser.add_argument("--dry-run", action="store_true", help="Show planned changes without writing anything")
    parser.add_argument("--list", action="store_true", help="List template files and exit")
    parser.add_argument("--check-root-sync", action="store_true", help="Verify root files match assets/templates and exit")
    parser.add_argument("--yes", action="store_true", help="Accepted for non-interactive startup flows; no prompts are used")
    parser.add_argument(
        "--allow-downgrade",
        action="store_true",
        help="Allow a full apply whose candidate release is older than any recorded installed release",
    )
    parser.add_argument(
        "--include",
        action="append",
        default=[],
        help="Only copy paths matching this glob. Can be repeated. Matches repo-relative POSIX paths.",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="Skip paths matching this glob. Can be repeated. Matches repo-relative POSIX paths.",
    )
    parser.add_argument(
        "--no-self-skill",
        action="store_true",
        help="Do not install this bootstrap skill into .agents/skills/bootstrap-agent-repo",
    )
    parser.add_argument(
        "--agent-lock-hooks",
        choices=("both", "codex", "claude-code", "none"),
        default="both",
        help="Reconcile the managed agent-lock hook bundle (default: both)",
    )
    parser.add_argument(
        "--plan-required-hooks",
        choices=("claude-code", "none"),
        default="none",
        help="Reconcile the opt-in Claude Code plan-required hook bundle (default: none)",
    )
    parser.add_argument(
        "--plan-required-mode",
        choices=("warning-only", "enforce"),
        default="warning-only",
        help="Mode for the opt-in plan-required hook bundle (default: warning-only)",
    )
    parser.add_argument(
        "--recover-agent-lock-bundle",
        action="store_true",
        help="Roll back an interrupted prepared agent-lock bundle transaction and exit",
    )
    parser.add_argument(
        "--rollback-agent-lock-transaction",
        metavar="TRANSACTION_ID",
        help="Selectively roll back a completed agent-lock bundle transaction and exit",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    skill_dir = Path(__file__).resolve().parent.parent
    templates_dir = skill_dir / "assets" / "templates"
    target_dir = Path(args.target).expanduser().resolve()
    manifest_path = skill_dir / "distribution.json"

    if args.recover_agent_lock_bundle or args.rollback_agent_lock_transaction:
        transaction_id = args.rollback_agent_lock_transaction
        try:
            transaction = inspect_recovery_transaction(target_dir, transaction_id)
        except (RuntimeError, ValueError) as error:
            print(f"ERROR: {error}")
            return 2
        manifest_error: str | None = None
        try:
            manifest = load_manifest(manifest_path)
        except DistributionStateError as error:
            manifest = None
            manifest_error = str(error)
        already_rolled_back = transaction.get("rollback_state") == "complete"
        state_preservation_error: str | None = None
        if not already_rolled_back:
            reason = "agent-lock-rollback" if transaction_id is not None else "agent-lock-recovery"
            try:
                state = make_carried_forward_invalidated_state(target_dir / STATE_RELATIVE_PATH, reason=reason)
            except DistributionStateError as error:
                # An existing incompatible state is already fail-closed. Keep it
                # byte-for-byte while still permitting the safety rollback.
                state = None
                state_preservation_error = str(error)
            try:
                if state is not None:
                    write_installed_state(target_dir, state)
            except DistributionStateError as error:
                print("distribution_state=" + json.dumps({"relation": "incompatible", "error": str(error)}, sort_keys=True))
                return 1
        try:
            if transaction_id is not None:
                operation_report = rollback_transaction(target_dir, transaction_id)
            else:
                operation_report = recover_interrupted(target_dir)
        except (RuntimeError, ValueError) as error:
            print(f"ERROR: {error}")
            return 2
        print(json.dumps(operation_report, indent=2, sort_keys=True))
        if manifest is not None:
            final_report = distribution_status(manifest, target_dir)
        else:
            final_report = {
                "candidate_release": None,
                "distribution": DISTRIBUTION_NAME,
                "installed_release": None,
                "installed_status": "missing",
                "manifest_error": manifest_error,
                "relation": "legacy-unknown",
                "state_path": STATE_RELATIVE_PATH.as_posix(),
            }
            installed_state_path = target_dir / STATE_RELATIVE_PATH
            if installed_state_path.exists() or installed_state_path.is_symlink():
                try:
                    if installed_state_path.is_symlink():
                        raise DistributionStateError(
                            f"refusing symlinked installed-state path: {STATE_RELATIVE_PATH.as_posix()}"
                        )
                    installed = load_installed_state(installed_state_path)
                except DistributionStateError as error:
                    final_report.update(installed_status="incompatible", relation="incompatible", state_error=str(error))
                else:
                    # Without a candidate manifest a complete claim cannot be compared.
                    final_report.update(
                        installed_release=installed.release_version,
                        installed_status=installed.status,
                        relation="incompatible" if installed.status == "complete" else installed.status,
                    )
        if already_rolled_back:
            final_report["installed_state_write"] = "skipped-rollback-already-complete"
        elif state_preservation_error is not None:
            final_report["installed_state_write"] = "skipped-incompatible-existing-state"
        print("distribution_state=" + json.dumps(final_report, sort_keys=True))
        return 0

    try:
        manifest = load_manifest(manifest_path)
    except DistributionStateError as error:
        print("distribution_state=" + json.dumps({"relation": "incompatible", "error": str(error)}, sort_keys=True))
        return 1

    if not templates_dir.is_dir():
        raise SystemExit(f"Templates directory not found: {templates_dir}")

    if args.check_root_sync:
        repo_root = skill_dir.parents[2]
        return check_root_sync(repo_root, templates_dir)

    if args.list:
        for source in iter_files(templates_dir):
            rel = as_posix(source.relative_to(templates_dir))
            if rel in NON_DISTRIBUTED_TEMPLATE_PATHS:
                continue
            print(rel)
        if not args.no_self_skill:
            for source in iter_files(skill_dir):
                if "assets/templates/.agents/skills/bootstrap-agent-repo" in as_posix(source):
                    continue
                rel = Path(".agents/skills/bootstrap-agent-repo") / source.relative_to(skill_dir)
                print(as_posix(rel))
        return 0

    initial_distribution_report = distribution_status(manifest, target_dir)
    print("distribution_state=" + json.dumps(initial_distribution_report, sort_keys=True))

    if initial_distribution_report["relation"] == "incompatible" and not args.dry_run:
        print("ERROR: installed distribution state is incompatible; inspect or repair it before applying")
        return 2
    if initial_distribution_report.get("release_relation") == "downgrade" and not args.allow_downgrade and not args.dry_run:
        print("ERROR: candidate release is older than the installed release; use --allow-downgrade to proceed")
        return 2

    if not args.dry_run:
        target_dir.mkdir(parents=True, exist_ok=True)

    if not target_dir.exists() and args.dry_run:
        print(f"[DRY RUN] target will be created: {target_dir}")

    bundle_agents = {
        "both": ["codex", "claude-code"],
        "codex": ["codex"],
        "claude-code": ["claude-code"],
        "none": [],
    }[args.agent_lock_hooks]
    if bundle_agents and not args.dry_run:
        ensure_no_active_transaction(target_dir)
    # Managed hook files must never fall back to an unprotected template copy,
    # including when the caller opts out of agent-lock bundle reconciliation.
    bundle_excludes = sorted(MANAGED_PLAN_REQUIRED_PATHS | MANAGED_AGENT_LOCK_PATHS)

    plans = build_plan(
        templates_dir,
        target_dir,
        force=args.force,
        includes=args.include,
        excludes=args.exclude + bundle_excludes,
    )

    self_target = (target_dir / ".agents" / "skills" / "bootstrap-agent-repo").resolve()
    if not args.no_self_skill and self_target != skill_dir.resolve():
        plans.extend(
            build_plan(
                skill_dir,
                target_dir,
                prefix=Path(".agents/skills/bootstrap-agent-repo"),
                force=args.force,
                includes=args.include,
                excludes=args.exclude + ["*.pyc", "*/__pycache__/*"],
            )
        )

    backup_root = None
    if args.force and args.backup:
        backup_root = make_backup_root(target_dir)

    # Fail closed before any copy/overwrite/backup when a write root is unsafe,
    # so an unsafe target cannot be partially mutated or have a backup written
    # outside the selected target (RF-21).
    preflight_errors = preflight_write_roots(target_dir, backup_root=backup_root)
    if preflight_errors:
        runtime_report = {"created": [], "existing": [], "planned": [], "errors": preflight_errors}
        print("runtime_dirs=" + json.dumps(runtime_report, sort_keys=True))
        print("done")
        return 1

    runtime_preview = ensure_runtime_dirs(target_dir, dry_run=True)
    bundle_preview = None
    if bundle_agents:
        bundle_preview = reconcile_agent_lock_bundle(
            target_dir,
            templates_dir,
            bundle_agents,
            dry_run=True,
        )
    # New instructions depend on the matching hook bundle. Keep the adopter's
    # existing files/state when that dependency already fails in the preview,
    # rather than copying docs or the self skill before discovering the block.
    if not args.dry_run and bundle_preview is not None and bundle_preview["overall"] not in {"full_success", "no_change"}:
        print("runtime_dirs=" + json.dumps(runtime_preview, sort_keys=True))
        print("agent_lock_bundle=" + json.dumps(bundle_preview, sort_keys=True))
        print("ERROR: agent-lock preflight did not complete; no files applied. "
              "Inspect the reported hook conflicts and selected agents, resolve the cause, then rerun bootstrap.")
        print("done")
        return command_exit_code(runtime_preview, bundle_preview, None)
    plan_required_preview = None
    if args.plan_required_hooks != "none":
        plan_required_preview = reconcile_plan_required_bundle(
            target_dir,
            templates_dir,
            args.plan_required_hooks,
            args.plan_required_mode,
            dry_run=True,
        )
    will_mutate = managed_mutation_planned(plans, runtime_preview, bundle_preview, plan_required_preview)

    if not args.dry_run and will_mutate:
        try:
            write_installed_state(
                target_dir,
                make_installed_state(manifest, "partial", reason_codes=["apply-in-progress"]),
            )
        except DistributionStateError as error:
            print("distribution_state=" + json.dumps({"relation": "incompatible", "error": str(error)}, sort_keys=True))
            print("done")
            return 1

    mode = "DRY RUN" if args.dry_run else "APPLY"
    print_plan(plans, mode=mode, target_dir=target_dir, backup_root=backup_root)
    # Opting out of the bundle can still replace instructions that depend on it.
    if not args.dry_run and not bundle_agents and any(
        plan.action in {"create", "overwrite"}
        and plan.rel in {"AGENT_RULES.md", "docs/agent/COORDINATION_GATE.md", "docs/agent/SETUP.md"}
        for plan in plans
    ):
        print("WARNING: agent-lock bundle is not updated or compatibility-checked (--agent-lock-hooks none). "
              "Check the applied instructions against effective hooks before resuming work.")
    apply_plan(plans, dry_run=args.dry_run, backup_root=backup_root, target_dir=target_dir)
    runtime_report = runtime_preview if args.dry_run else ensure_runtime_dirs(target_dir, dry_run=False)
    print("runtime_dirs=" + json.dumps(runtime_report, sort_keys=True))
    bundle_report = bundle_preview if args.dry_run else None
    if bundle_agents and not args.dry_run:
        bundle_report = reconcile_agent_lock_bundle(
            target_dir,
            templates_dir,
            bundle_agents,
            dry_run=args.dry_run,
        )
        print("agent_lock_bundle=" + json.dumps(bundle_report, sort_keys=True))
    elif bundle_report is not None:
        print("agent_lock_bundle=" + json.dumps(bundle_report, sort_keys=True))
    plan_required_report = plan_required_preview if args.dry_run else None
    if args.plan_required_hooks != "none" and not args.dry_run:
        plan_required_report = reconcile_plan_required_bundle(
            target_dir,
            templates_dir,
            args.plan_required_hooks,
            args.plan_required_mode,
            dry_run=args.dry_run,
        )
        print("plan_required_bundle=" + json.dumps(plan_required_report, sort_keys=True))
    elif plan_required_report is not None:
        print("plan_required_bundle=" + json.dumps(plan_required_report, sort_keys=True))
    exit_code = command_exit_code(runtime_report, bundle_report, plan_required_report)
    completeness_reasons = distribution_completeness_reasons(
        args,
        plans,
        runtime_report,
        bundle_report,
        plan_required_report,
    )
    skipped_managed_drift = any(plan.action == "skip" for plan in plans)
    should_write_final_state = will_mutate or skipped_managed_drift or (
        not completeness_reasons and initial_distribution_report["relation"] != "current"
    )
    if not args.dry_run and should_write_final_state:
        if not completeness_reasons and exit_code == 0:
            desired_state = make_installed_state(manifest, "complete")
        else:
            reasons = completeness_reasons or ["apply-did-not-complete"]
            desired_state = make_installed_state(manifest, "partial", reason_codes=reasons)
        try:
            write_installed_state(target_dir, desired_state)
        except DistributionStateError as error:
            print("distribution_state=" + json.dumps({"relation": "incompatible", "error": str(error)}, sort_keys=True))
            print("done")
            return 1
    final_distribution_report = distribution_status(manifest, target_dir)
    if args.dry_run:
        final_distribution_report["planned_complete"] = not completeness_reasons and exit_code == 0
        final_distribution_report["planned_reasons"] = completeness_reasons
    print("distribution_state=" + json.dumps(final_distribution_report, sort_keys=True))
    print("done")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
