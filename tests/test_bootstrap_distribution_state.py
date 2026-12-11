from __future__ import annotations

import io
import json
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP = REPO_ROOT / ".agents/skills/bootstrap-agent-repo/scripts/bootstrap.py"
STATE_REL = Path(".agents/shared-agent-workspace-install.json")
sys.path.insert(0, BOOTSTRAP.parent.as_posix())
import bootstrap as bootstrap_module  # noqa: E402
import agent_lock_bundle as lock_bundle  # noqa: E402

TEMPLATES = REPO_ROOT / ".agents/skills/bootstrap-agent-repo/assets/templates"
AGENT_LOCK_FILES = (
    ".codex/config.toml", ".codex/hooks.json", ".claude/settings.json",
    "scripts/agent-lock", "scripts/agent_lock.py",
    "scripts/hooks/agent_capture_session.py", "scripts/hooks/agent_lock_guard.py",
    "scripts/hooks/agent_claim_session.py",
)


class BootstrapDistributionStateTests(unittest.TestCase):
    def make_target(self) -> Path:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        target = Path(temporary.name).resolve()
        (target / ".git").mkdir()
        return target

    def run_bootstrap(self, target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["python3", "-B", BOOTSTRAP.as_posix(), "--target", target.as_posix(), "--yes", *extra],
            text=True,
            capture_output=True,
            cwd=REPO_ROOT,
        )

    def read_state(self, target: Path) -> dict[str, object]:
        return json.loads((target / STATE_REL).read_text(encoding="utf-8"))

    def write_state(self, target: Path, *, status: str, version: str = "0.1.0") -> None:
        state_path = target / STATE_REL
        state_path.parent.mkdir(parents=True, exist_ok=True)
        reasons = [] if status == "complete" else ["managed-files-skipped"]
        state_path.write_text(
            json.dumps(
                {
                    "state_schema_version": 1,
                    "distribution": "shared-agent-workspace",
                    "status": status,
                    "release_version": version,
                    "validation_contract_version": 1,
                    "reason_codes": reasons,
                }
            ),
            encoding="utf-8",
        )

    def distribution_reports(self, stdout: str) -> list[dict[str, object]]:
        return [
            json.loads(line.removeprefix("distribution_state="))
            for line in stdout.splitlines()
            if line.startswith("distribution_state=")
        ]

    def test_full_default_apply_writes_complete_state(self) -> None:
        target = self.make_target()
        result = self.run_bootstrap(target)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        installed = self.read_state(target)
        self.assertEqual("complete", installed["status"])
        self.assertEqual("0.1.1", installed["release_version"])
        self.assertEqual([], installed["reason_codes"])
        reports = self.distribution_reports(result.stdout)
        self.assertEqual("legacy-unknown", reports[0]["relation"])
        self.assertEqual("current", reports[-1]["relation"])
        self.assertEqual(STATE_REL.as_posix(), reports[-1]["state_path"])
        self.assertNotIn(target.as_posix(), json.dumps(reports))

    def tree_snapshot(self, target: Path) -> dict[str, tuple[int, bytes | None]]:
        return {
            path.relative_to(target).as_posix(): (
                stat.S_IMODE(path.stat().st_mode), path.read_bytes() if path.is_file() else None
            )
            for path in target.rglob("*")
        }

    def install_dual_v4(self, target: Path) -> bytes:
        for rel in lock_bundle.AGENT_ASSETS["codex"]:
            destination = target / rel
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(TEMPLATES / rel, destination)
        old_bridge = b"# recognized v4 bridge fixture\n"
        (target / "scripts/hooks/agent_claim_session.py").write_bytes(old_bridge)
        for agent, rel in lock_bundle.CONFIG_PATHS.items():
            path = target / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"hooks": lock_bundle.PREDECESSOR_GROUPS[agent][4]}))
        shutil.copy2(TEMPLATES / ".codex/config.toml", target / ".codex/config.toml")
        for rel in ("AGENT_RULES.md", "docs/agent/COORDINATION_GATE.md", "docs/agent/SETUP.md"):
            path = target / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# Existing v4 instructions\n")
        return old_bridge

    def run_in_process(self, target: Path, *extra: str) -> tuple[int, str]:
        output = io.StringIO()
        argv = ["bootstrap.py", "--target", target.as_posix(), "--yes", *extra]
        with redirect_stdout(output), mock.patch.object(sys, "argv", argv):
            code = bootstrap_module.main()
        return code, output.getvalue()

    def test_blocked_upgrade_preserves_docs_assets_modes_and_state(self) -> None:
        for selected in ("codex", "claude-code"):
            for force, missing_doc, backup, installed in (
                (True, False, False, None), (True, False, True, "complete"),
                (False, False, False, "partial"), (False, True, False, None),
            ):
                with self.subTest(agent=selected, force=force, missing=missing_doc, state=installed):
                    target = self.make_target()
                    old_bridge = self.install_dual_v4(target)
                    if missing_doc:
                        (target / "AGENT_RULES.md").unlink()
                    if installed:
                        self.write_state(target, status=installed)
                    before = self.tree_snapshot(target)
                    state_inode = (target / STATE_REL).stat().st_ino if installed else None
                    extra = ["--agent-lock-hooks", selected]
                    extra += ["--force"] if force else []
                    extra += ["--backup"] if backup else []
                    with mock.patch.dict(lock_bundle.PREDECESSOR_ASSET_HASHES[4], {
                        "scripts/hooks/agent_claim_session.py": lock_bundle.sha256(old_bridge),
                    }):
                        code, output = self.run_in_process(target, *extra)
                    self.assertEqual(2, code, output)
                    self.assertIn('"overall": "blocked"', output)
                    self.assertEqual(before, self.tree_snapshot(target))
                    if installed:
                        self.assertEqual(state_inode, (target / STATE_REL).stat().st_ino)

    def test_blocked_upgrade_can_retry_both_after_selection_is_corrected(self) -> None:
        target = self.make_target()
        old_bridge = self.install_dual_v4(target)
        before = self.tree_snapshot(target)
        with mock.patch.dict(lock_bundle.PREDECESSOR_ASSET_HASHES[4], {
            "scripts/hooks/agent_claim_session.py": lock_bundle.sha256(old_bridge),
        }):
            code, output = self.run_in_process(target, "--agent-lock-hooks", "claude-code", "--force")
            self.assertEqual(2, code, output)
            self.assertEqual(before, self.tree_snapshot(target))
            code, output = self.run_in_process(target, "--agent-lock-hooks", "both", "--force", "--backup")
        self.assertEqual(0, code, output)
        self.assertIn('"overall": "full_success"', output)
        self.assertEqual("complete", self.read_state(target)["status"])
        self.assertEqual((TEMPLATES / "AGENT_RULES.md").read_bytes(), (target / "AGENT_RULES.md").read_bytes())
        code, output = self.run_in_process(target, "--agent-lock-hooks", "both", "--force")
        self.assertEqual(0, code, output)
        self.assertIn('"overall": "no_change"', output)

    def test_partial_and_error_previews_stop_before_any_apply(self) -> None:
        for overall, expected in (("partial", 2), ("error", 1)):
            with self.subTest(overall=overall):
                target = self.make_target()
                self.write_state(target, status="complete")
                before = self.tree_snapshot(target)
                with mock.patch.object(bootstrap_module, "reconcile_agent_lock_bundle", return_value={
                    "overall": overall, "agents": {}, "reason": "fixture failure",
                }) as reconcile, mock.patch.object(bootstrap_module, "apply_plan") as apply, mock.patch.object(
                    bootstrap_module, "write_installed_state"
                ) as write, mock.patch.object(
                    bootstrap_module, "ensure_runtime_dirs", wraps=bootstrap_module.ensure_runtime_dirs
                ) as runtime:
                    code, output = self.run_in_process(target, "--force", "--backup")
                self.assertEqual(expected, code, output)
                self.assertIn(f'"overall": "{overall}"', output)
                reconcile.assert_called_once()
                self.assertTrue(reconcile.call_args.kwargs["dry_run"])
                apply.assert_not_called()
                write.assert_not_called()
                self.assertTrue(all(call.kwargs["dry_run"] for call in runtime.call_args_list))
                self.assertEqual(before, self.tree_snapshot(target))

    def test_blocked_dry_run_keeps_plan_visible_and_target_unchanged(self) -> None:
        target = self.make_target()
        old_bridge = self.install_dual_v4(target)
        before = self.tree_snapshot(target)
        with mock.patch.dict(lock_bundle.PREDECESSOR_ASSET_HASHES[4], {
            "scripts/hooks/agent_claim_session.py": lock_bundle.sha256(old_bridge),
        }):
            code, output = self.run_in_process(target, "--agent-lock-hooks", "codex", "--force", "--dry-run")
        self.assertEqual(2, code, output)
        self.assertIn("DRY RUN", output)
        self.assertIn("AGENT_RULES.md", output)
        self.assertIn('"planned_complete": false', output)
        self.assertEqual(before, self.tree_snapshot(target))

    def test_single_agent_and_config_only_updates_still_apply(self) -> None:
        for selected in ("codex", "claude-code"):
            with self.subTest(agent=selected):
                target = self.make_target()
                code, output = self.run_in_process(target, "--agent-lock-hooks", selected)
                self.assertEqual(0, code, output)
                code, output = self.run_in_process(target, "--agent-lock-hooks", selected)
                self.assertEqual(0, code, output)
                self.assertIn('"overall": "no_change"', output)
        target = self.make_target()
        self.assertEqual(0, self.run_in_process(target)[0])
        (target / ".claude/settings.json").write_text(json.dumps({
            "hooks": lock_bundle.PREDECESSOR_GROUPS["claude-code"][4],
        }))
        bridge = (target / "scripts/hooks/agent_claim_session.py").read_bytes()
        code, output = self.run_in_process(target, "--agent-lock-hooks", "claude-code")
        self.assertEqual(0, code, output)
        self.assertIn('"overall": "full_success"', output)
        self.assertEqual(bridge, (target / "scripts/hooks/agent_claim_session.py").read_bytes())

    def test_apply_time_bundle_failure_still_records_partial_state(self) -> None:
        target = self.make_target()
        reconcile = bootstrap_module.reconcile_agent_lock_bundle

        def fail_apply(*args: object, **kwargs: object) -> dict[str, object]:
            if kwargs.get("dry_run"):
                return reconcile(*args, **kwargs)
            return {"overall": "error", "agents": {}}

        with mock.patch.object(bootstrap_module, "reconcile_agent_lock_bundle", side_effect=fail_apply):
            code, output = self.run_in_process(target)
        self.assertEqual(1, code, output)
        self.assertTrue((target / "AGENT_RULES.md").exists())
        self.assertEqual("partial", self.read_state(target)["status"])
        self.assertIn("agent-lock-bundle-incomplete", self.read_state(target)["reason_codes"])

    def test_filtered_apply_records_partial_after_mutation(self) -> None:
        target = self.make_target()
        result = self.run_bootstrap(
            target,
            "--include",
            "AGENT_RULES.md",
            "--no-self-skill",
            "--agent-lock-hooks",
            "none",
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        installed = self.read_state(target)
        self.assertEqual("partial", installed["status"])
        self.assertIn("filtered-apply", installed["reason_codes"])
        self.assertIn("self-skill-excluded", installed["reason_codes"])
        self.assertIn("noncanonical-agent-profile", installed["reason_codes"])

    def agent_lock_snapshot(self, target: Path) -> dict[str, tuple[int, bytes] | None]:
        return {
            rel: (stat.S_IMODE((target / rel).stat().st_mode), (target / rel).read_bytes())
            if (target / rel).exists() else None
            for rel in AGENT_LOCK_FILES
        }

    def test_none_preserves_agent_lock_files_even_with_force_or_include(self) -> None:
        for fixture in ("fresh", "claude_v4", "dual_v4", "custom", "disabled"):
            for extra in ([], ["--force", "--backup"], ["--force", "--include", ".claude/settings.json"],
                          ["--force", "--dry-run"]):
                with self.subTest(fixture=fixture, extra=extra):
                    target = self.make_target()
                    if fixture != "fresh":
                        self.install_dual_v4(target)
                    if fixture == "claude_v4":
                        shutil.rmtree(target / ".codex")
                        (target / "scripts/hooks/agent_claim_session.py").unlink()
                    if fixture == "custom":
                        path = target / ".claude/settings.json"
                        config = json.loads(path.read_text())
                        config["hooks"]["PreToolUse"].append({
                            "matcher": "Read", "hooks": [{"type": "command", "command": "echo keep"}],
                        })
                        path.write_text(json.dumps(config))
                        path.chmod(0o640)
                    if fixture == "disabled":
                        (target / ".codex/config.toml").write_text("[features]\nhooks = false\n")
                    before = self.agent_lock_snapshot(target)
                    before_tree = self.tree_snapshot(target)
                    code, output = self.run_in_process(target, "--agent-lock-hooks", "none", *extra)
                    self.assertEqual(0, code, output)
                    self.assertNotIn("agent_lock_bundle=", output)
                    self.assertEqual(before, self.agent_lock_snapshot(target))
                    self.assertFalse((target / ".agents/runtime/bootstrap-transactions").exists())
                    if "--dry-run" in extra:
                        self.assertEqual(before_tree, self.tree_snapshot(target))
                    elif not extra:
                        self.assertTrue((target / "docs/agent/SETUP.md").exists())
                        self.assertEqual("partial", self.read_state(target)["status"])

    def test_none_warns_once_when_applying_hook_dependent_instructions(self) -> None:
        documents = ("AGENT_RULES.md", "docs/agent/COORDINATION_GATE.md", "docs/agent/SETUP.md")
        for selected in (*[(rel,) for rel in documents], documents):
            for existing in (False, True):
                with self.subTest(selected=selected, existing=existing):
                    target = self.make_target()
                    self.install_dual_v4(target)
                    for rel in selected:
                        path = target / rel
                        path.parent.mkdir(parents=True, exist_ok=True)
                        if existing:
                            path.write_text("old instructions\n")
                        else:
                            path.unlink(missing_ok=True)
                    before = self.agent_lock_snapshot(target)
                    includes = [value for rel in selected for value in ("--include", rel)]
                    code, output = self.run_in_process(
                        target, "--agent-lock-hooks", "none", "--force", "--no-self-skill", *includes,
                    )
                    self.assertEqual(0, code, output)
                    self.assertEqual(1, output.count("WARNING: agent-lock bundle"), output)
                    self.assertIn("not updated or compatibility-checked", output)
                    self.assertIn("effective hooks before resuming work", output)
                    self.assertEqual(before, self.agent_lock_snapshot(target))
                    self.assertEqual("partial", self.read_state(target)["status"])
                    for rel in selected:
                        self.assertEqual((TEMPLATES / rel).read_bytes(), (target / rel).read_bytes())

    def test_none_instruction_warning_excludes_nonmutating_and_unrelated_copies(self) -> None:
        for case in ("dry_run", "identical", "skip", "unrelated", "inactive_template", "bundle_selected"):
            with self.subTest(case=case):
                target = self.make_target()
                extra = ["--agent-lock-hooks", "none", "--include", "AGENT_RULES.md", "--no-self-skill"]
                if case == "dry_run":
                    extra.append("--dry-run")
                elif case in {"identical", "skip"}:
                    path = target / "AGENT_RULES.md"
                    path.write_bytes((TEMPLATES / "AGENT_RULES.md").read_bytes()
                                     if case == "identical" else b"custom instructions\n")
                elif case == "unrelated":
                    extra = ["--agent-lock-hooks", "none", "--include", "docs/agent/PROJECT_CONTEXT.md"]
                elif case == "inactive_template":
                    extra = ["--agent-lock-hooks", "none", "--include",
                             ".agents/skills/bootstrap-agent-repo/assets/templates/AGENT_RULES.md"]
                else:
                    extra = []
                before = self.tree_snapshot(target)
                code, output = self.run_in_process(target, *extra)
                self.assertEqual(0, code, output)
                self.assertNotIn("WARNING: agent-lock bundle", output)
                if case == "dry_run":
                    self.assertEqual(before, self.tree_snapshot(target))
                elif case == "skip":
                    self.assertEqual(b"custom instructions\n", (target / "AGENT_RULES.md").read_bytes())

    def test_none_retains_explicit_plan_required_opt_in(self) -> None:
        for existing in (False, True):
            with self.subTest(existing=existing):
                target = self.make_target()
                if existing:
                    self.install_dual_v4(target)
                before = self.agent_lock_snapshot(target)
                old_settings = json.loads((target / ".claude/settings.json").read_text()) if existing else {}
                code, output = self.run_in_process(
                    target, "--agent-lock-hooks", "none", "--plan-required-hooks", "claude-code",
                    "--force", "--plan-required-mode", "warning-only",
                )
                self.assertEqual(0, code, output)
                self.assertNotIn("agent_lock_bundle=", output)
                self.assertEqual(1, output.count("WARNING: agent-lock bundle"), output)
                self.assertIn("not updated or compatibility-checked", output)
                after = self.agent_lock_snapshot(target)
                self.assertEqual(
                    {k: v for k, v in before.items() if k != ".claude/settings.json"},
                    {k: v for k, v in after.items() if k != ".claude/settings.json"},
                )
                settings = json.loads((target / ".claude/settings.json").read_text())
                for event, groups in old_settings.get("hooks", {}).items():
                    for group in groups:
                        self.assertIn(group, settings["hooks"][event])
                if not existing:
                    self.assertEqual(["PreToolUse"], list(settings["hooks"]))
                    self.assertEqual(1, len(settings["hooks"]["PreToolUse"]))
                    self.assertNotIn("agent_lock_guard.py", json.dumps(settings))
                self.assertTrue((target / "scripts/hooks/plan_required_guard.py").is_file())

    def test_copied_self_skill_none_rerun_preserves_active_hook_files(self) -> None:
        target = self.make_target()
        code, output = self.run_in_process(target, "--agent-lock-hooks", "none")
        self.assertEqual(0, code, output)
        self.assertTrue((target / ".agents/skills/bootstrap-agent-repo/assets/templates/.codex/hooks.json").exists())
        self.install_dual_v4(target)
        before = self.agent_lock_snapshot(target)
        copied = target / ".agents/skills/bootstrap-agent-repo/scripts/bootstrap.py"
        result = subprocess.run(
            [sys.executable, "-B", copied.as_posix(), "--target", target.as_posix(),
             "--agent-lock-hooks", "none", "--force", "--yes"],
            text=True, capture_output=True, cwd=target,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual(before, self.agent_lock_snapshot(target))

    def test_dry_run_reports_plan_without_state_write(self) -> None:
        target = self.make_target()
        result = self.run_bootstrap(target, "--dry-run")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertFalse((target / STATE_REL).exists())
        final = self.distribution_reports(result.stdout)[-1]
        self.assertTrue(final["planned_complete"])
        self.assertEqual([], final["planned_reasons"])

    def test_skipped_different_managed_file_invalidates_complete_state(self) -> None:
        target = self.make_target()
        first = self.run_bootstrap(target)
        self.assertEqual(0, first.returncode, first.stdout + first.stderr)
        with (target / "AGENT_RULES.md").open("a", encoding="utf-8") as handle:
            handle.write("\n# adopter change\n")
        second = self.run_bootstrap(target)
        self.assertEqual(0, second.returncode, second.stdout + second.stderr)
        installed = self.read_state(target)
        self.assertEqual("partial", installed["status"])
        self.assertIn("managed-files-skipped", installed["reason_codes"])

    def test_incompatible_state_blocks_apply_without_mutation(self) -> None:
        target = self.make_target()
        state_path = target / STATE_REL
        state_path.parent.mkdir(parents=True)
        state_path.write_text(
            json.dumps(
                {
                    "state_schema_version": 999,
                    "distribution": "shared-agent-workspace",
                    "status": "complete",
                    "release_version": "0.1.0",
                    "validation_contract_version": 1,
                    "reason_codes": [],
                }
            ),
            encoding="utf-8",
        )
        result = self.run_bootstrap(target)
        self.assertEqual(2, result.returncode, result.stdout + result.stderr)
        self.assertFalse((target / "AGENT_RULES.md").exists())
        self.assertIn("installed distribution state is incompatible", result.stdout)

    def test_downgrade_requires_explicit_opt_in(self) -> None:
        target = self.make_target()
        self.write_state(target, status="complete", version="9.0.0")
        blocked = self.run_bootstrap(target)
        self.assertEqual(2, blocked.returncode, blocked.stdout + blocked.stderr)
        self.assertFalse((target / "AGENT_RULES.md").exists())

        allowed = self.run_bootstrap(target, "--allow-downgrade")
        self.assertEqual(0, allowed.returncode, allowed.stdout + allowed.stderr)
        self.assertEqual("complete", self.read_state(target)["status"])
        self.assertEqual("0.1.1", self.read_state(target)["release_version"])

    def test_partial_and_invalidated_downgrades_require_explicit_opt_in(self) -> None:
        for status in ("partial", "invalidated"):
            with self.subTest(status=status):
                target = self.make_target()
                self.write_state(target, status=status, version="9.0.0")
                blocked = self.run_bootstrap(target)
                self.assertEqual(2, blocked.returncode, blocked.stdout + blocked.stderr)
                self.assertFalse((target / "AGENT_RULES.md").exists())
                self.assertEqual(status, self.read_state(target)["status"])

    def test_filtered_no_op_preserves_complete_state_file(self) -> None:
        target = self.make_target()
        first = self.run_bootstrap(target)
        self.assertEqual(0, first.returncode, first.stdout + first.stderr)
        state_path = target / STATE_REL
        before = state_path.read_bytes()
        before_inode = state_path.stat().st_ino

        second = self.run_bootstrap(
            target,
            "--include",
            "docs/*",
            "--no-self-skill",
            "--agent-lock-hooks",
            "none",
        )
        self.assertEqual(0, second.returncode, second.stdout + second.stderr)
        self.assertEqual(before, state_path.read_bytes())
        self.assertEqual(before_inode, state_path.stat().st_ino)
        self.assertEqual("complete", self.read_state(target)["status"])

    def test_list_stdout_contains_only_file_paths(self) -> None:
        target = self.make_target()
        result = self.run_bootstrap(target, "--list")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        self.assertTrue(lines)
        self.assertFalse(any(line.startswith("distribution_state=") for line in lines))
        self.assertIn("AGENT_RULES.md", lines)

    def test_apply_failure_leaves_in_progress_partial_state(self) -> None:
        target = self.make_target()
        argv = ["bootstrap.py", "--target", target.as_posix(), "--yes"]
        with redirect_stdout(io.StringIO()), mock.patch.object(sys, "argv", argv), mock.patch.object(
            bootstrap_module, "apply_plan", side_effect=RuntimeError("simulated copy failure")
        ):
            with self.assertRaisesRegex(RuntimeError, "simulated copy failure"):
                bootstrap_module.main()
        installed = self.read_state(target)
        self.assertEqual("partial", installed["status"])
        self.assertEqual(["apply-in-progress"], installed["reason_codes"])

    def test_invalid_recovery_requests_do_not_change_state_or_create_target(self) -> None:
        target = self.make_target()
        first = self.run_bootstrap(target)
        self.assertEqual(0, first.returncode, first.stdout + first.stderr)
        state_path = target / STATE_REL
        before = state_path.read_bytes()
        before_inode = state_path.stat().st_ino

        no_active = self.run_bootstrap(target, "--recover-agent-lock-bundle")
        self.assertEqual(2, no_active.returncode, no_active.stdout + no_active.stderr)
        self.assertNotIn("Traceback", no_active.stderr)
        self.assertEqual(before, state_path.read_bytes())
        self.assertEqual(before_inode, state_path.stat().st_ino)

        unknown = self.run_bootstrap(target, "--rollback-agent-lock-transaction", "missing")
        self.assertEqual(2, unknown.returncode, unknown.stdout + unknown.stderr)
        self.assertEqual(before, state_path.read_bytes())
        self.assertEqual(before_inode, state_path.stat().st_ino)

        missing_target = target / "missing-target"
        missing = self.run_bootstrap(missing_target, "--recover-agent-lock-bundle")
        self.assertEqual(2, missing.returncode, missing.stdout + missing.stderr)
        self.assertFalse(missing_target.exists())

    def test_valid_recovery_works_without_candidate_manifest(self) -> None:
        target = self.make_target()
        active = target / ".agents/runtime/bootstrap-transactions/active.json"
        active.parent.mkdir(parents=True)
        active.write_text("{}", encoding="utf-8")
        argv = ["bootstrap.py", "--target", target.as_posix(), "--recover-agent-lock-bundle"]
        output = io.StringIO()

        def assert_preinvalidated(_target: Path) -> dict[str, object]:
            installed = self.read_state(target)
            self.assertEqual("invalidated", installed["status"])
            self.assertNotIn("release_version", installed)
            self.assertNotIn("validation_contract_version", installed)
            return {"overall": "rolled_back"}

        with redirect_stdout(output), mock.patch.object(sys, "argv", argv), mock.patch.object(
            bootstrap_module,
            "load_manifest",
            side_effect=bootstrap_module.DistributionStateError("cannot read valid JSON"),
        ), mock.patch.object(bootstrap_module, "recover_interrupted", side_effect=assert_preinvalidated):
            self.assertEqual(0, bootstrap_module.main())
        self.assertIn('"manifest_error": "cannot read valid JSON"', output.getvalue())

    def test_valid_rollback_works_without_candidate_manifest(self) -> None:
        target = self.make_target()
        transaction = target / ".agents/runtime/bootstrap-transactions/transaction-test.json"
        transaction.parent.mkdir(parents=True)
        transaction.write_text("{}", encoding="utf-8")
        argv = [
            "bootstrap.py",
            "--target",
            target.as_posix(),
            "--rollback-agent-lock-transaction",
            "transaction-test",
        ]
        output = io.StringIO()

        def assert_preinvalidated(_target: Path, _transaction: str) -> dict[str, object]:
            installed = self.read_state(target)
            self.assertEqual("invalidated", installed["status"])
            self.assertNotIn("release_version", installed)
            self.assertNotIn("validation_contract_version", installed)
            return {"overall": "rolled_back"}

        with redirect_stdout(output), mock.patch.object(sys, "argv", argv), mock.patch.object(
            bootstrap_module,
            "load_manifest",
            side_effect=bootstrap_module.DistributionStateError("cannot read valid JSON"),
        ), mock.patch.object(bootstrap_module, "rollback_transaction", side_effect=assert_preinvalidated):
            self.assertEqual(0, bootstrap_module.main())
        self.assertIn('"manifest_error": "cannot read valid JSON"', output.getvalue())

    def test_rollback_marks_state_invalidated_before_bundle_operation(self) -> None:
        target = self.make_target()
        transaction = target / ".agents/runtime/bootstrap-transactions/transaction-test.json"
        transaction.parent.mkdir(parents=True)
        transaction.write_text("{}", encoding="utf-8")
        argv = [
            "bootstrap.py",
            "--target",
            target.as_posix(),
            "--rollback-agent-lock-transaction",
            "transaction-test",
        ]

        def assert_preinvalidated(_target: Path, _transaction: str) -> dict[str, object]:
            installed = self.read_state(target)
            self.assertEqual("invalidated", installed["status"])
            self.assertEqual(["agent-lock-rollback"], installed["reason_codes"])
            return {"overall": "rolled_back"}

        with redirect_stdout(io.StringIO()), mock.patch.object(sys, "argv", argv), mock.patch.object(
            bootstrap_module, "rollback_transaction", side_effect=assert_preinvalidated
        ):
            self.assertEqual(0, bootstrap_module.main())

    def write_transaction(self, target: Path, name: str, content: str) -> Path:
        path = target / ".agents/runtime/bootstrap-transactions" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def run_rollback_with_mocked_operation(self, target: Path, *, recover: bool = False) -> dict[str, object]:
        argv = ["bootstrap.py", "--target", target.as_posix()]
        argv += ["--recover-agent-lock-bundle"] if recover else ["--rollback-agent-lock-transaction", "transaction-test"]
        observed: dict[str, object] = {}

        def capture_preinvalidated(*_args: object) -> dict[str, object]:
            observed.update(self.read_state(target))
            return {"overall": "rolled_back"}

        operation = "recover_interrupted" if recover else "rollback_transaction"
        with redirect_stdout(io.StringIO()), mock.patch.object(sys, "argv", argv), mock.patch.object(
            bootstrap_module, operation, side_effect=capture_preinvalidated
        ):
            self.assertEqual(0, bootstrap_module.main())
        return observed

    def test_repeated_real_rollback_preserves_fresh_complete_state(self) -> None:
        target = self.make_target()
        first = self.run_bootstrap(target)
        self.assertEqual(0, first.returncode, first.stdout + first.stderr)
        transactions = sorted((target / ".agents/runtime/bootstrap-transactions").glob("*.json"))
        self.assertEqual(1, len(transactions))
        transaction_id = transactions[0].stem

        rollback = self.run_bootstrap(target, "--rollback-agent-lock-transaction", transaction_id)
        self.assertEqual(0, rollback.returncode, rollback.stdout + rollback.stderr)
        self.assertEqual("invalidated", self.read_state(target)["status"])

        reapply = self.run_bootstrap(target)
        self.assertEqual(0, reapply.returncode, reapply.stdout + reapply.stderr)
        state_path = target / STATE_REL
        self.assertEqual("complete", self.read_state(target)["status"])
        before = state_path.read_bytes()
        before_inode = state_path.stat().st_ino

        repeated = self.run_bootstrap(target, "--rollback-agent-lock-transaction", transaction_id)
        self.assertEqual(0, repeated.returncode, repeated.stdout + repeated.stderr)
        self.assertEqual(before, state_path.read_bytes())
        self.assertEqual(before_inode, state_path.stat().st_ino)
        report = self.distribution_reports(repeated.stdout)[-1]
        self.assertEqual("current", report["relation"])
        self.assertEqual("skipped-rollback-already-complete", report["installed_state_write"])

    def test_completed_rollback_and_recovery_preserve_state_while_calling_owner_operation(self) -> None:
        for recover in (False, True):
            with self.subTest(recover=recover):
                target = self.make_target()
                self.write_state(target, status="complete")
                name = "active.json" if recover else "transaction-test.json"
                self.write_transaction(target, name, json.dumps({"rollback_state": "complete"}))
                state_path = target / STATE_REL
                before = state_path.read_bytes()
                before_inode = state_path.stat().st_ino
                argv = ["bootstrap.py", "--target", target.as_posix()]
                argv += ["--recover-agent-lock-bundle"] if recover else ["--rollback-agent-lock-transaction", "transaction-test"]
                with redirect_stdout(io.StringIO()), mock.patch.object(sys, "argv", argv), mock.patch.object(
                    bootstrap_module, "rollback_transaction", return_value={"rollback_state": "complete"}
                ) as rollback_operation, mock.patch.object(
                    bootstrap_module, "recover_interrupted", return_value={"rollback_state": "complete"}
                ) as recovery_operation:
                    self.assertEqual(0, bootstrap_module.main())
                if recover:
                    recovery_operation.assert_called_once_with(target)
                    rollback_operation.assert_not_called()
                else:
                    rollback_operation.assert_called_once_with(target, "transaction-test")
                    recovery_operation.assert_not_called()
                self.assertEqual(before, state_path.read_bytes())
                self.assertEqual(before_inode, state_path.stat().st_ino)

    def test_manual_required_rollback_retry_still_invalidates(self) -> None:
        target = self.make_target()
        self.write_state(target, status="complete")
        self.write_transaction(target, "transaction-test.json", json.dumps({"rollback_state": "manual_required"}))
        observed = self.run_rollback_with_mocked_operation(target)
        self.assertEqual("invalidated", observed["status"])

    def test_rollback_invalidation_carries_forward_prior_release(self) -> None:
        target = self.make_target()
        self.write_state(target, status="complete", version="0.0.9")
        self.write_transaction(target, "transaction-test.json", "{}")
        observed = self.run_rollback_with_mocked_operation(target)
        self.assertEqual("invalidated", observed["status"])
        self.assertEqual("0.0.9", observed["release_version"])
        self.assertEqual(1, observed["validation_contract_version"])
        self.assertEqual(["agent-lock-rollback"], observed["reason_codes"])

    def test_recovery_of_partial_state_keeps_prior_reasons(self) -> None:
        target = self.make_target()
        self.write_state(target, status="partial", version="0.0.9")
        self.write_transaction(target, "active.json", "{}")
        observed = self.run_rollback_with_mocked_operation(target, recover=True)
        self.assertEqual("invalidated", observed["status"])
        self.assertEqual("0.0.9", observed["release_version"])
        self.assertEqual(["agent-lock-recovery", "managed-files-skipped"], observed["reason_codes"])

    def test_rollback_with_unreadable_prior_state_preserves_fail_closed_state(self) -> None:
        target = self.make_target()
        state_path = target / STATE_REL
        state_path.parent.mkdir(parents=True)
        state_path.write_text("not json", encoding="utf-8")
        before = state_path.read_bytes()
        before_inode = state_path.stat().st_ino
        self.write_transaction(target, "transaction-test.json", "{}")
        argv = [
            "bootstrap.py",
            "--target",
            target.as_posix(),
            "--rollback-agent-lock-transaction",
            "transaction-test",
        ]
        output = io.StringIO()
        with redirect_stdout(output), mock.patch.object(sys, "argv", argv), mock.patch.object(
            bootstrap_module, "rollback_transaction", return_value={"rollback_state": "complete"}
        ):
            self.assertEqual(0, bootstrap_module.main())
        self.assertEqual(before, state_path.read_bytes())
        self.assertEqual(before_inode, state_path.stat().st_ino)
        report = self.distribution_reports(output.getvalue())[-1]
        self.assertEqual("incompatible", report["relation"])
        self.assertEqual("skipped-incompatible-existing-state", report["installed_state_write"])

        apply_result = self.run_bootstrap(target)
        self.assertEqual(2, apply_result.returncode, apply_result.stdout + apply_result.stderr)
        self.assertEqual(before, state_path.read_bytes())

    def test_missing_candidate_manifest_uses_documented_incompatible_relation_for_complete_state(self) -> None:
        target = self.make_target()
        self.write_state(target, status="complete")
        self.write_transaction(target, "transaction-test.json", json.dumps({"rollback_state": "complete"}))
        argv = [
            "bootstrap.py",
            "--target",
            target.as_posix(),
            "--rollback-agent-lock-transaction",
            "transaction-test",
        ]
        output = io.StringIO()
        with redirect_stdout(output), mock.patch.object(sys, "argv", argv), mock.patch.object(
            bootstrap_module,
            "load_manifest",
            side_effect=bootstrap_module.DistributionStateError("cannot read valid JSON"),
        ), mock.patch.object(
            bootstrap_module, "rollback_transaction", return_value={"rollback_state": "complete"}
        ):
            self.assertEqual(0, bootstrap_module.main())
        report = self.distribution_reports(output.getvalue())[-1]
        self.assertEqual("incompatible", report["relation"])
        self.assertEqual("complete", report["installed_status"])
        self.assertEqual("0.1.0", report["installed_release"])
        self.assertEqual("cannot read valid JSON", report["manifest_error"])

    def test_recovery_finalizes_completed_active_transaction_without_state_write(self) -> None:
        target = self.make_target()
        self.write_state(target, status="complete")
        active = self.write_transaction(
            target,
            "active.json",
            json.dumps({"transaction_id": "completed-active", "rollback_state": "complete"}),
        )
        state_path = target / STATE_REL
        before = state_path.read_bytes()
        before_inode = state_path.stat().st_ino

        recovered = self.run_bootstrap(target, "--recover-agent-lock-bundle")
        self.assertEqual(0, recovered.returncode, recovered.stdout + recovered.stderr)
        self.assertFalse(active.exists())
        self.assertTrue((active.parent / "completed-active.json").is_file())
        self.assertEqual(before, state_path.read_bytes())
        self.assertEqual(before_inode, state_path.stat().st_ino)
        self.assertIn('"recovery_action": "finalized-complete-transaction"', recovered.stdout)

        reapplied = self.run_bootstrap(target)
        self.assertEqual(0, reapplied.returncode, reapplied.stdout + reapplied.stderr)

    def test_unreadable_transaction_manifest_does_not_change_state(self) -> None:
        for recover, content in ((False, "not json"), (True, "[]")):
            with self.subTest(recover=recover):
                target = self.make_target()
                self.write_state(target, status="complete")
                name = "active.json" if recover else "transaction-test.json"
                self.write_transaction(target, name, content)
                state_path = target / STATE_REL
                before = state_path.read_bytes()
                before_inode = state_path.stat().st_ino
                args = ["--recover-agent-lock-bundle"] if recover else ["--rollback-agent-lock-transaction", "transaction-test"]
                result = self.run_bootstrap(target, *args)
                self.assertEqual(2, result.returncode, result.stdout + result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(before, state_path.read_bytes())
                self.assertEqual(before_inode, state_path.stat().st_ino)


if __name__ == "__main__":
    unittest.main()
