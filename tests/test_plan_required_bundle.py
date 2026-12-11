from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, (REPO_ROOT / ".agents/skills/bootstrap-agent-repo/scripts").as_posix())
import plan_required_bundle as bundle  # noqa: E402


TEMPLATES = REPO_ROOT / ".agents/skills/bootstrap-agent-repo/assets/templates"
BOOTSTRAP = REPO_ROOT / ".agents/skills/bootstrap-agent-repo/scripts/bootstrap.py"


class PlanRequiredBundleTests(unittest.TestCase):
    def make_target(self) -> Path:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        target = Path(temporary.name).resolve()
        target.mkdir(exist_ok=True)
        return target

    def test_none_is_no_change_and_does_not_write(self) -> None:
        target = self.make_target()
        report = bundle.reconcile_plan_required_bundle(target, TEMPLATES, "none", "warning-only")
        self.assertEqual("no_change", report["overall"])
        self.assertFalse((target / ".claude/settings.json").exists())
        self.assertFalse((target / "scripts/hooks/plan_required_guard.py").exists())

    def test_fresh_create_and_idempotent_rerun(self) -> None:
        target = self.make_target()
        first = bundle.reconcile_plan_required_bundle(target, TEMPLATES, "claude-code", "warning-only")
        self.assertEqual("full_success", first["overall"])
        self.assertEqual("created", first["agents"]["claude-code"]["reconcile"])
        self.assertTrue(first["agents"]["claude-code"]["configured"])
        self.assertTrue((target / "scripts/hooks/plan_required_guard.py").is_file())
        config = json.loads((target / ".claude/settings.json").read_text(encoding="utf-8"))
        command = config["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIn("plan_required_guard.py", command)
        self.assertIn("--mode warning-only", command)

        second = bundle.reconcile_plan_required_bundle(target, TEMPLATES, "claude-code", "warning-only")
        self.assertEqual("no_change", second["overall"])
        self.assertEqual("already_configured", second["agents"]["claude-code"]["reconcile"])
        self.assertTrue(second["agents"]["claude-code"]["configured"])

    def test_known_mode_can_be_promoted_without_manual_repair(self) -> None:
        target = self.make_target()
        first = bundle.reconcile_plan_required_bundle(target, TEMPLATES, "claude-code", "warning-only")
        self.assertEqual("full_success", first["overall"])

        second = bundle.reconcile_plan_required_bundle(target, TEMPLATES, "claude-code", "enforce")
        self.assertEqual("full_success", second["overall"])
        self.assertEqual("merged", second["agents"]["claude-code"]["reconcile"])
        config = json.loads((target / ".claude/settings.json").read_text(encoding="utf-8"))
        command = config["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIn("plan_required_guard.py", command)
        self.assertIn("--mode enforce", command)

    def test_known_predecessor_guard_asset_is_upgraded(self) -> None:
        target = self.make_target()
        first = bundle.reconcile_plan_required_bundle(target, TEMPLATES, "claude-code", "warning-only")
        self.assertEqual("full_success", first["overall"])
        asset = target / "scripts/hooks/plan_required_guard.py"
        predecessor = b"# known plan-required predecessor\n"
        asset.write_bytes(predecessor)

        with mock.patch.dict(
            bundle.PREDECESSOR_ASSET_HASHES,
            {"scripts/hooks/plan_required_guard.py": {bundle.hashlib.sha256(predecessor).hexdigest()}},
            clear=True,
        ):
            report = bundle.reconcile_plan_required_bundle(target, TEMPLATES, "claude-code", "warning-only")

        self.assertEqual("full_success", report["overall"])
        self.assertEqual("upgraded", report["agents"]["claude-code"]["reconcile"])
        self.assertEqual((TEMPLATES / "scripts/hooks/plan_required_guard.py").read_bytes(), asset.read_bytes())

    def test_adopter_modified_guard_asset_is_preserved(self) -> None:
        target = self.make_target()
        first = bundle.reconcile_plan_required_bundle(target, TEMPLATES, "claude-code", "warning-only")
        self.assertEqual("full_success", first["overall"])
        asset = target / "scripts/hooks/plan_required_guard.py"
        adopter_content = b"# adopter-modified plan-required guard\n"
        asset.write_bytes(adopter_content)

        report = bundle.reconcile_plan_required_bundle(target, TEMPLATES, "claude-code", "warning-only")

        self.assertEqual("blocked", report["overall"])
        self.assertEqual("manual_required", report["agents"]["claude-code"]["reconcile"])
        self.assertEqual(adopter_content, asset.read_bytes())

    def test_dry_run_reports_planned_changes_without_configured_state(self) -> None:
        target = self.make_target()
        report = bundle.reconcile_plan_required_bundle(target, TEMPLATES, "claude-code", "warning-only", dry_run=True)
        agent = report["agents"]["claude-code"]
        self.assertEqual("full_success", report["overall"])
        self.assertTrue(report["dry_run"])
        self.assertTrue(report["would_change"])
        self.assertEqual(
            [".claude/settings.json", "scripts/hooks/plan_required_guard.py"],
            report["planned_files"],
        )
        self.assertEqual("created", agent["reconcile"])
        self.assertFalse(agent["configured"])
        self.assertFalse((target / ".claude/settings.json").exists())
        self.assertFalse((target / "scripts/hooks/plan_required_guard.py").exists())

    def test_dry_run_existing_config_missing_asset_is_not_configured(self) -> None:
        target = self.make_target()
        path = target / ".claude/settings.json"
        path.parent.mkdir()
        path.write_text(json.dumps(bundle.desired_config("warning-only")), encoding="utf-8")

        report = bundle.reconcile_plan_required_bundle(target, TEMPLATES, "claude-code", "warning-only", dry_run=True)
        agent = report["agents"]["claude-code"]
        self.assertEqual("full_success", report["overall"])
        self.assertEqual("created", agent["reconcile"])
        self.assertFalse(agent["configured"])
        self.assertTrue(report["would_change"])
        self.assertEqual(["scripts/hooks/plan_required_guard.py"], report["planned_files"])
        self.assertFalse((target / "scripts/hooks/plan_required_guard.py").exists())

    def test_plan_required_group_is_inserted_before_agent_lock(self) -> None:
        target = self.make_target()
        asset = target / "scripts/hooks/plan_required_guard.py"
        asset.parent.mkdir(parents=True)
        asset.write_bytes((TEMPLATES / "scripts/hooks/plan_required_guard.py").read_bytes())
        agent_lock = {
            "matcher": "Edit|Write",
            "hooks": [{"type": "command", "command": "python3 scripts/hooks/agent_lock_guard.py --agent claude-code"}],
        }
        unrelated = {"matcher": "Read", "hooks": [{"type": "command", "command": "echo keep"}]}
        path = target / ".claude/settings.json"
        path.parent.mkdir()
        path.write_text(json.dumps({"hooks": {"PreToolUse": [unrelated, agent_lock]}}), encoding="utf-8")

        report = bundle.reconcile_plan_required_bundle(target, TEMPLATES, "claude-code", "enforce")
        self.assertEqual("full_success", report["overall"])
        merged = json.loads(path.read_text(encoding="utf-8"))
        groups = merged["hooks"]["PreToolUse"]
        commands = [group["hooks"][0]["command"] for group in groups]
        self.assertEqual("echo keep", commands[0])
        self.assertIn("plan_required_guard.py", commands[1])
        self.assertIn("--mode enforce", commands[1])
        self.assertIn("agent_lock_guard.py", commands[2])

    def test_disable_all_hooks_is_no_write_block(self) -> None:
        target = self.make_target()
        path = target / ".claude/settings.json"
        path.parent.mkdir()
        path.write_text(json.dumps({"disableAllHooks": True}), encoding="utf-8")
        report = bundle.reconcile_plan_required_bundle(target, TEMPLATES, "claude-code", "warning-only")
        self.assertEqual("blocked", report["overall"])
        self.assertEqual("disabled_by_owner", report["agents"]["claude-code"]["reconcile"])
        self.assertFalse((target / "scripts/hooks/plan_required_guard.py").exists())

    def test_unknown_existing_plan_required_group_is_manual_required(self) -> None:
        target = self.make_target()
        asset = target / "scripts/hooks/plan_required_guard.py"
        asset.parent.mkdir(parents=True)
        asset.write_bytes((TEMPLATES / "scripts/hooks/plan_required_guard.py").read_bytes())
        path = target / ".claude/settings.json"
        path.parent.mkdir()
        path.write_text(
            json.dumps(
                {
                    "hooks": {
                        "PreToolUse": [
                            {
                                "matcher": "Edit|Write",
                                "hooks": [{"type": "command", "command": "python3 scripts/hooks/plan_required_guard.py --custom"}],
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        report = bundle.reconcile_plan_required_bundle(target, TEMPLATES, "claude-code", "warning-only")
        self.assertEqual("blocked", report["overall"])
        self.assertEqual("manual_required", report["agents"]["claude-code"]["reconcile"])

    def test_bootstrap_default_does_not_install_plan_required_asset(self) -> None:
        target = self.make_target()
        result = subprocess.run(
            [
                "python3",
                BOOTSTRAP.as_posix(),
                "--target",
                target.as_posix(),
                "--yes",
                "--no-self-skill",
                "--agent-lock-hooks",
                "none",
            ],
            text=True,
            capture_output=True,
            cwd=REPO_ROOT,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotIn("plan_required_bundle=", result.stdout)
        self.assertFalse((target / "scripts/hooks/plan_required_guard.py").exists())

    def test_bootstrap_opt_in_reports_plan_required_bundle(self) -> None:
        target = self.make_target()
        result = subprocess.run(
            [
                "python3",
                BOOTSTRAP.as_posix(),
                "--target",
                target.as_posix(),
                "--yes",
                "--no-self-skill",
                "--agent-lock-hooks",
                "none",
                "--plan-required-hooks",
                "claude-code",
                "--plan-required-mode",
                "warning-only",
            ],
            text=True,
            capture_output=True,
            cwd=REPO_ROOT,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("plan_required_bundle=", result.stdout)
        self.assertTrue((target / "scripts/hooks/plan_required_guard.py").is_file())
        config = json.loads((target / ".claude/settings.json").read_text(encoding="utf-8"))
        self.assertIn("plan_required_guard.py", json.dumps(config))


if __name__ == "__main__":
    unittest.main()
