from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = REPO_ROOT / ".agents/skills/bootstrap-agent-repo"
SELF_CHECK = SKILL_DIR / "scripts/self_check.py"
sys.path.insert(0, (SKILL_DIR / "scripts").as_posix())
import self_check  # noqa: E402


class BootstrapSelfCheckTests(unittest.TestCase):
    def make_target(self, *, state: str | None = "complete") -> Path:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        target = Path(temporary.name) / "target"
        target.mkdir()
        for relative_text in self_check.MANAGED_AGENT_LOCK_FILES:
            relative = Path(relative_text)
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(SKILL_DIR / "assets/templates" / relative, destination)
        if state is not None:
            state_path = target / ".agents/shared-agent-workspace-install.json"
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(
                json.dumps(
                    {
                        "state_schema_version": 1,
                        "distribution": "shared-agent-workspace",
                        "status": state,
                        "release_version": "0.1.1",
                        "validation_contract_version": 1,
                        "reason_codes": [] if state == "complete" else ["managed-files-skipped"],
                    }
                ),
                encoding="utf-8",
            )
        return target

    @staticmethod
    def snapshot(target: Path) -> dict[str, bytes | None]:
        return {
            path.relative_to(target).as_posix(): path.read_bytes() if path.is_file() else None
            for path in target.rglob("*")
        }

    def test_public_name_allowlist_matches_release_root_tests(self) -> None:
        self.assertEqual(
            {path.name for path in (REPO_ROOT / "tests").glob("test_*.py")},
            self_check.PUBLIC_TEST_NAMES_0_1_0,
        )

    def test_current_managed_install_passes_without_writing_target(self) -> None:
        target = self.make_target()
        before = self.snapshot(target)
        result = subprocess.run(
            [sys.executable, SELF_CHECK.as_posix(), "--target", target.as_posix()],
            text=True,
            capture_output=True,
            cwd=REPO_ROOT,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual("current", report["relation"])
        self.assertEqual("pass", report["managed_validation"]["status"])
        self.assertNotIn(target.as_posix(), result.stdout)
        self.assertEqual(before, self.snapshot(target))
        self.assertFalse(list(target.rglob("__pycache__")))

    def test_installed_copy_writes_no_bytecode_into_target(self) -> None:
        target = self.make_target()
        installed_skill = target / ".agents/skills/bootstrap-agent-repo"
        shutil.copytree(SKILL_DIR, installed_skill, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        before = self.snapshot(target)
        result = subprocess.run(
            [sys.executable, (installed_skill / "scripts/self_check.py").as_posix(), "--target", target.as_posix()],
            text=True,
            capture_output=True,
            cwd=target,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("pass", json.loads(result.stdout)["managed_validation"]["status"])
        self.assertEqual(before, self.snapshot(target))
        self.assertFalse(list(target.rglob("__pycache__")))

    def test_missing_and_partial_state_are_incomplete(self) -> None:
        for state, relation in ((None, "legacy-unknown"), ("partial", "partial")):
            with self.subTest(state=state):
                code, report = self_check.run_self_check(self.make_target(state=state))
                self.assertEqual(1, code)
                self.assertEqual(relation, report["relation"])
                self.assertEqual("incomplete", report["managed_validation"]["status"])

    def test_invalid_state_and_contract_fail_closed(self) -> None:
        target = self.make_target()
        state_path = target / ".agents/shared-agent-workspace-install.json"
        state_path.write_text('{"unexpected":"secret"}', encoding="utf-8")
        code, report = self_check.run_self_check(target)
        self.assertEqual(1, code)
        self.assertEqual("incompatible", report["relation"])
        self.assertEqual("fail", report["managed_validation"]["status"])
        self.assertNotIn("secret", json.dumps(report))

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        alternate_skill = Path(temporary.name) / "skill"
        alternate_skill.mkdir()
        manifest = json.loads((SKILL_DIR / "distribution.json").read_text(encoding="utf-8"))
        manifest["validation_contract_version"] = 2
        (alternate_skill / "distribution.json").write_text(json.dumps(manifest), encoding="utf-8")
        code, report = self_check.run_self_check(target, skill_dir=alternate_skill)
        self.assertEqual(2, code)
        self.assertEqual(["unsupported-validation-contract"], report["managed_validation"]["failed_checks"])

        (alternate_skill / "distribution.json").write_text('{"unexpected":"private"}', encoding="utf-8")
        code, report = self_check.run_self_check(target, skill_dir=alternate_skill)
        self.assertEqual(2, code)
        self.assertEqual(["candidate-manifest"], report["managed_validation"]["failed_checks"])
        self.assertNotIn("private", json.dumps(report))

    def test_installed_contract_mismatch_and_symlinked_state_parent(self) -> None:
        target = self.make_target()
        state_path = target / ".agents/shared-agent-workspace-install.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["validation_contract_version"] = 2
        state_path.write_text(json.dumps(state), encoding="utf-8")
        code, report = self_check.run_self_check(target)
        self.assertEqual(1, code)
        self.assertIn("installed-validation-contract", report["managed_validation"]["failed_checks"])

        state_path.unlink()
        state_path.parent.rmdir()
        outside = target.parent / "outside-state"
        outside.mkdir()
        (target / ".agents").symlink_to(outside, target_is_directory=True)
        code, report = self_check.run_self_check(target)
        self.assertEqual(1, code)
        self.assertEqual("incompatible", report["relation"])
        self.assertIn("installed-state-incompatible", report["managed_validation"]["failed_checks"])

    def test_missing_or_symlinked_managed_path_fails(self) -> None:
        target = self.make_target()
        script = target / "scripts/agent_lock.py"
        script.unlink()
        code, report = self_check.run_self_check(target)
        self.assertEqual(1, code)
        self.assertIn("managed-agent-lock-missing-or-unsafe", report["managed_validation"]["failed_checks"])
        script.symlink_to(SKILL_DIR / "assets/templates/scripts/agent_lock.py")
        code, report = self_check.run_self_check(target)
        self.assertEqual(1, code)
        self.assertIn("managed-agent-lock-missing-or-unsafe", report["managed_validation"]["failed_checks"])

    def test_name_only_advisory_does_not_fail_or_delete_custom_test(self) -> None:
        target = self.make_target()
        adopter_test = target / "tests/test_agent_lock_cli.py"
        adopter_test.parent.mkdir()
        adopter_test.write_text("# adopter customization\n", encoding="utf-8")
        before = self.snapshot(target)
        code, report = self_check.run_self_check(target)
        self.assertEqual(0, code)
        self.assertEqual("pass", report["managed_validation"]["status"])
        self.assertEqual(
            [{"kind": "possible-template-test-copy", "path": "tests/test_agent_lock_cli.py"}],
            report["adopter_test_advisories"],
        )
        self.assertEqual(before, self.snapshot(target))

    def test_old_canonical_temp_root_is_rejected_by_shared_fixture(self) -> None:
        source = (SKILL_DIR / "assets/templates/scripts/agent_lock.py").read_bytes()
        old = source.replace(
            b"SUPPORTED_TMP_ROOTS = tuple(dict.fromkeys((TMP_ROOT, PROCESS_TMP_ROOT)))",
            b"SUPPORTED_TMP_ROOTS = (TMP_ROOT,)",
        )
        self.assertNotEqual(source, old)
        self.assertEqual([], self_check.run_agent_lock_fixture(source, REPO_ROOT / "scripts/agent_lock.py"))
        if Path(tempfile.gettempdir()).resolve() != Path("/tmp").resolve():
            self.assertIn(
                "canonical-temporary-root",
                self_check.run_agent_lock_fixture(old, REPO_ROOT / "scripts/agent_lock.py"),
            )
        target = self.make_target()
        (target / "scripts/agent_lock.py").write_bytes(old)
        code, report = self_check.run_self_check(target)
        self.assertEqual(1, code)
        self.assertIn("managed-agent-lock-drift", report["managed_validation"]["failed_checks"])


if __name__ == "__main__":
    unittest.main()
