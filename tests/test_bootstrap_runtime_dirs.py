from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP = REPO_ROOT / ".agents/skills/bootstrap-agent-repo/scripts/bootstrap.py"
RUNTIME_DIRS = (".agents/runtime/locks", ".agents/runtime/agent-sessions")


class BootstrapRuntimeDirsTests(unittest.TestCase):
    def make_target(self) -> Path:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        target = Path(temporary.name)
        (target / ".git").mkdir()
        return target

    def run_bootstrap(self, target: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "python3",
                BOOTSTRAP.as_posix(),
                "--target",
                target.as_posix(),
                "--yes",
                "--no-self-skill",
                "--agent-lock-hooks",
                "none",
                *extra,
            ],
            text=True,
            capture_output=True,
            cwd=REPO_ROOT,
        )

    def runtime_report(self, stdout: str) -> dict[str, list[str]]:
        for line in stdout.splitlines():
            if line.startswith("runtime_dirs="):
                return json.loads(line.removeprefix("runtime_dirs="))
        raise AssertionError(f"runtime_dirs line missing in output:\n{stdout}")

    MARKER = "# local change for overwrite test\n"

    def seed_overwrite_candidate(self, target: Path) -> Path:
        """Bootstrap once and modify a managed file so a later --force overwrites it."""
        first = self.run_bootstrap(target)
        self.assertEqual(0, first.returncode, first.stdout + first.stderr)
        agent_rules = target / "AGENT_RULES.md"
        self.assertTrue(agent_rules.is_file(), first.stdout)
        with agent_rules.open("a", encoding="utf-8") as handle:
            handle.write(self.MARKER)
        return agent_rules

    def test_apply_pre_creates_runtime_dirs(self) -> None:
        target = self.make_target()
        result = self.run_bootstrap(target)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        report = self.runtime_report(result.stdout)
        self.assertEqual(sorted(RUNTIME_DIRS), sorted(report["created"]))
        self.assertEqual([], report["errors"])
        for rel in RUNTIME_DIRS:
            self.assertTrue((target / rel).is_dir(), rel)

    def test_rerun_reports_existing_dirs(self) -> None:
        target = self.make_target()
        self.run_bootstrap(target)
        result = self.run_bootstrap(target)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        report = self.runtime_report(result.stdout)
        self.assertEqual([], report["created"])
        self.assertEqual(sorted(RUNTIME_DIRS), sorted(report["existing"]))

    def test_dry_run_plans_without_creating(self) -> None:
        target = self.make_target()
        result = self.run_bootstrap(target, "--dry-run")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        report = self.runtime_report(result.stdout)
        self.assertEqual(sorted(RUNTIME_DIRS), sorted(report["planned"]))
        self.assertEqual([], report["created"])
        for rel in RUNTIME_DIRS:
            self.assertFalse((target / rel).exists(), rel)

    def test_symlinked_agents_dir_is_rejected_before_mutation(self) -> None:
        target = self.make_target()
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", outside.as_posix()]))
        (target / ".agents").symlink_to(outside)
        result = self.run_bootstrap(target, "--include", "AGENT_RULES.md")
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        report = self.runtime_report(result.stdout)
        self.assertEqual(2, len(report["errors"]), report)
        for message in report["errors"]:
            self.assertIn("symlink", message)
        self.assertEqual([], report["created"])
        self.assertEqual([], report["existing"])
        # The preflight fails closed before any copy, so no managed file is
        # created and nothing is written through the symlink (RF-21).
        self.assertFalse((target / "AGENT_RULES.md").exists())
        self.assertEqual([], list(outside.iterdir()))

    def test_symlinked_leaf_fails_closed_before_creating_sibling(self) -> None:
        target = self.make_target()
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", outside.as_posix()]))
        runtime = target / ".agents/runtime"
        runtime.mkdir(parents=True)
        (runtime / "locks").symlink_to(outside)
        result = self.run_bootstrap(target, "--include", "AGENT_RULES.md")
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        report = self.runtime_report(result.stdout)
        self.assertEqual(1, len(report["errors"]), report)
        self.assertIn("symlink", report["errors"][0])
        self.assertIn("locks", report["errors"][0])
        # An unsafe peer makes the whole command fail before mutation, so the
        # safe sibling directory and managed files are not created either.
        self.assertEqual([], report["created"])
        self.assertFalse((target / ".agents/runtime/agent-sessions").exists())
        self.assertFalse((target / "AGENT_RULES.md").exists())
        self.assertEqual([], list(outside.iterdir()))

    def test_backup_root_symlink_leaf_is_rejected_before_overwrite(self) -> None:
        target = self.make_target()
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", outside.as_posix()]))
        agent_rules = self.seed_overwrite_candidate(target)
        (target / ".agents/bootstrap-backups").symlink_to(outside)
        result = self.run_bootstrap(target, "--force", "--backup")
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        report = self.runtime_report(result.stdout)
        self.assertEqual(1, len(report["errors"]), report)
        self.assertIn("symlink", report["errors"][0])
        self.assertIn("bootstrap-backups", report["errors"][0])
        # The backup base is validated in the preflight, so the overwrite never
        # runs: no backup is copied outside the target and the local edit stands.
        self.assertEqual([], list(outside.iterdir()))
        self.assertIn(self.MARKER, agent_rules.read_text(encoding="utf-8"))

    def test_backup_root_regular_file_is_rejected_before_overwrite(self) -> None:
        target = self.make_target()
        agent_rules = self.seed_overwrite_candidate(target)
        (target / ".agents/bootstrap-backups").write_text("not a directory\n", encoding="utf-8")
        result = self.run_bootstrap(target, "--force", "--backup")
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        report = self.runtime_report(result.stdout)
        self.assertEqual(1, len(report["errors"]), report)
        self.assertIn("not a directory", report["errors"][0])
        self.assertIn("bootstrap-backups", report["errors"][0])
        # Fail closed before the overwrite, with a structured error rather than
        # an uncaught NotADirectoryError, and the local edit is preserved (RF-22).
        self.assertNotIn("NotADirectoryError", result.stderr)
        self.assertIn(self.MARKER, agent_rules.read_text(encoding="utf-8"))

    def test_regular_file_runtime_root_fails_before_mutation(self) -> None:
        target = self.make_target()
        blocker = target / ".agents/runtime/locks"
        blocker.parent.mkdir(parents=True)
        blocker.write_text("not a directory\n", encoding="utf-8")
        result = self.run_bootstrap(target)
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        report = self.runtime_report(result.stdout)
        self.assertEqual(1, len(report["errors"]))
        self.assertIn("not a directory", report["errors"][0])
        self.assertIn(".agents/runtime/locks", report["errors"][0])
        # The whole command fails before mutation: no managed file and no safe
        # sibling runtime directory are created (RF-22).
        self.assertEqual([], report["created"])
        self.assertFalse((target / "AGENT_RULES.md").exists())
        self.assertFalse((target / ".agents/runtime/agent-sessions").exists())


if __name__ == "__main__":
    unittest.main()
