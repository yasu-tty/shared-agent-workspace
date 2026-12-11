from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / ".agents/skills/bootstrap-agent-repo/scripts"
sys.path.insert(0, SCRIPTS.as_posix())
import distribution_state as state  # noqa: E402


class DistributionStateTests(unittest.TestCase):
    def make_dir(self) -> Path:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        return Path(temporary.name).resolve()

    def manifest(self, version: str = "0.1.0", contract: int = 1) -> state.DistributionManifest:
        return state.DistributionManifest(1, state.DISTRIBUTION_NAME, version, contract)

    def write_json(self, path: Path, value: object) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    def test_repository_manifest_is_valid(self) -> None:
        manifest = state.load_manifest(REPO_ROOT / ".agents/skills/bootstrap-agent-repo/distribution.json")
        self.assertEqual("0.1.1", manifest.release_version)
        self.assertEqual(1, manifest.validation_contract_version)

    def test_manifest_rejects_unknown_provenance_field(self) -> None:
        root = self.make_dir()
        path = root / "distribution.json"
        self.write_json(
            path,
            {
                "manifest_schema_version": 1,
                "distribution": state.DISTRIBUTION_NAME,
                "release_version": "0.1.0",
                "validation_contract_version": 1,
                "git_commit": "private",
            },
        )
        with self.assertRaisesRegex(state.DistributionStateError, "unknown fields: git_commit"):
            state.load_manifest(path)

    def test_manifest_rejects_boolean_schema_version(self) -> None:
        root = self.make_dir()
        path = root / "distribution.json"
        self.write_json(
            path,
            {
                "manifest_schema_version": True,
                "distribution": state.DISTRIBUTION_NAME,
                "release_version": "0.1.0",
                "validation_contract_version": 1,
            },
        )
        with self.assertRaisesRegex(state.DistributionStateError, "unsupported manifest_schema_version"):
            state.load_manifest(path)

    def test_semver_precedence(self) -> None:
        ordered = ["0.1.0-alpha", "0.1.0-alpha.1", "0.1.0-beta", "0.1.0", "0.1.1", "0.2.0", "1.0.0"]
        for left, right in zip(ordered, ordered[1:]):
            self.assertLess(state.compare_semver(left, right), 0, (left, right))
            self.assertGreater(state.compare_semver(right, left), 0, (left, right))
        self.assertEqual(0, state.compare_semver("1.2.3+build.1", "1.2.3+build.2"))

    def test_missing_state_is_legacy_unknown(self) -> None:
        root = self.make_dir()
        report = state.state_relation(self.manifest(), root / state.STATE_RELATIVE_PATH)
        self.assertEqual("legacy-unknown", report["relation"])
        self.assertEqual("missing", report["installed_status"])

    def test_complete_state_relations(self) -> None:
        root = self.make_dir()
        path = root / state.STATE_RELATIVE_PATH
        state.write_installed_state(root, state.make_installed_state(self.manifest("0.1.0"), "complete"))
        self.assertEqual("current", state.state_relation(self.manifest("0.1.0"), path)["relation"])
        self.assertEqual("update-available", state.state_relation(self.manifest("0.2.0"), path)["relation"])
        self.assertEqual("downgrade", state.state_relation(self.manifest("0.0.9"), path)["relation"])

    def test_partial_and_invalidated_state_take_precedence_over_version(self) -> None:
        root = self.make_dir()
        path = root / state.STATE_RELATIVE_PATH
        for status in ("partial", "invalidated"):
            installed = state.make_installed_state(self.manifest(), status, reason_codes=["managed-files-skipped"])
            state.write_installed_state(root, installed)
            report = state.state_relation(self.manifest("9.0.0"), path)
            self.assertEqual(status, report["relation"])
            self.assertEqual("update-available", report["release_relation"])
            self.assertEqual(["managed-files-skipped"], report["reason_codes"])

            older_candidate = state.state_relation(self.manifest("0.0.9"), path)
            self.assertEqual(status, older_candidate["relation"])
            self.assertEqual("downgrade", older_candidate["release_relation"])

    def test_invalid_or_newer_state_is_incompatible(self) -> None:
        root = self.make_dir()
        path = root / state.STATE_RELATIVE_PATH
        self.write_json(
            path,
            {
                "state_schema_version": 2,
                "distribution": state.DISTRIBUTION_NAME,
                "status": "complete",
                "release_version": "0.1.0",
                "validation_contract_version": 1,
                "reason_codes": [],
            },
        )
        report = state.state_relation(self.manifest(), path)
        self.assertEqual("incompatible", report["relation"])
        self.assertIn("unsupported state_schema_version", report["state_error"])

    def test_partial_state_rejects_half_present_version_pair(self) -> None:
        root = self.make_dir()
        path = root / state.STATE_RELATIVE_PATH
        self.write_json(
            path,
            {
                "state_schema_version": 1,
                "distribution": state.DISTRIBUTION_NAME,
                "status": "partial",
                "release_version": "0.1.0",
                "reason_codes": ["filtered-apply"],
            },
        )
        with self.assertRaisesRegex(state.DistributionStateError, "must appear together"):
            state.load_installed_state(path)

    def test_atomic_state_write_rejects_symlinked_parent(self) -> None:
        root = self.make_dir()
        outside = self.make_dir()
        (root / ".agents").symlink_to(outside)
        with self.assertRaisesRegex(state.DistributionStateError, "symlinked"):
            state.write_installed_state(root, state.make_installed_state(self.manifest(), "complete"))
        self.assertEqual([], list(outside.iterdir()))

    def test_unversioned_invalidated_state_round_trips(self) -> None:
        root = self.make_dir()
        written = state.make_unversioned_invalidated_state(reason_codes=["agent-lock-recovery"])
        path = state.write_installed_state(root, written)
        loaded = state.load_installed_state(path)
        self.assertEqual("invalidated", loaded.status)
        self.assertIsNone(loaded.release_version)
        self.assertIsNone(loaded.validation_contract_version)
        self.assertEqual(("agent-lock-recovery",), loaded.reason_codes)

    def test_publication_requires_content_change_to_increase_version(self) -> None:
        previous = self.manifest("0.1.0")
        with self.assertRaisesRegex(state.DistributionStateError, "without a release increase"):
            state.publication_decision(self.manifest("0.1.0"), previous, content_changed=True)
        allowed = state.publication_decision(self.manifest("0.2.0"), previous, content_changed=True)
        self.assertEqual("allow", allowed["decision"])
        with self.assertRaisesRegex(state.DistributionStateError, "decreased"):
            state.publication_decision(self.manifest("0.0.9"), previous, content_changed=False)

    def test_initial_publication_must_start_at_contract_version(self) -> None:
        allowed = state.publication_decision(self.manifest("0.1.1"), None, content_changed=True)
        self.assertEqual("initial-release", allowed["reason"])
        for version in ("0.1.0", "0.1.2"):
            with self.subTest(version=version):
                with self.assertRaisesRegex(state.DistributionStateError, "initial publication"):
                    state.publication_decision(self.manifest(version), None, content_changed=True)

    def test_publication_delta_ignores_timestamp_only_attributes(self) -> None:
        self.assertFalse(state.publication_content_changed([]))
        self.assertFalse(state.publication_content_changed([".d..t...... path/\n"]))
        self.assertFalse(state.publication_content_changed([".f..t.... file-openrsync.txt\n"]))
        self.assertFalse(state.publication_content_changed([".f..t...... file.txt\n"]))
        self.assertTrue(state.publication_content_changed([".f...p..... executable\n"]))
        self.assertTrue(state.publication_content_changed([">fc........ changed.txt\n"]))
        self.assertTrue(state.publication_content_changed(["*deleting   removed.txt\n"]))


if __name__ == "__main__":
    unittest.main()
