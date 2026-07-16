from __future__ import annotations

import importlib.util
import datetime as dt
import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[1]
AGENT_LOCK_PATH = REPO_ROOT / "scripts/agent_lock.py"
SPEC = importlib.util.spec_from_file_location("agent_lock_cli", AGENT_LOCK_PATH)
assert SPEC and SPEC.loader
agent_lock = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(agent_lock)


class AgentLockCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.lock_root = self.root / ".agents/runtime/locks"
        self.repo_patch = mock.patch.object(agent_lock, "REPO_ROOT", self.root)
        self.lock_patch = mock.patch.object(agent_lock, "LOCK_ROOT", self.lock_root)
        self.repo_patch.start()
        self.lock_patch.start()
        self.addCleanup(self.repo_patch.stop)
        self.addCleanup(self.lock_patch.stop)
        self.tmp_path = agent_lock.TMP_ROOT / f"agent-lock-test-{self.root.name}"

    def run_cli(self, *arguments: str) -> tuple[int, dict]:
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            return_code = agent_lock.main(list(arguments))
        return return_code, json.loads(stdout.getvalue())

    def test_generated_token_is_safe_for_separate_release_argument(self) -> None:
        with mock.patch.object(agent_lock.secrets, "token_urlsafe", return_value="-leading-dash"):
            return_code, claim = self.run_cli("claim", "--path", "one.txt", "--actor", "codex")

        self.assertEqual(0, return_code)
        self.assertEqual("claim_-leading-dash", claim["token"])
        self.assertFalse(claim["token"].startswith("-"))

        return_code, release = self.run_cli(
            "release",
            "--path",
            "one.txt",
            "--token",
            claim["token"],
        )
        self.assertEqual(0, return_code)
        self.assertTrue(release["ok"])

    def test_multi_path_claim_and_release_share_one_safe_token(self) -> None:
        with mock.patch.object(agent_lock.secrets, "token_urlsafe", return_value="payload"):
            return_code, claim = self.run_cli(
                "claim",
                "--path",
                "two.txt",
                "--path",
                "one.txt",
                "--actor",
                "codex",
            )

        self.assertEqual(0, return_code)
        self.assertEqual("claim_payload", claim["token"])
        self.assertEqual(["one.txt", "two.txt"], [item["path"] for item in claim["claims"]])

        return_code, release = self.run_cli(
            "release",
            "--path",
            "two.txt",
            "--path",
            "one.txt",
            "--token",
            claim["token"],
        )
        self.assertEqual(0, return_code)
        self.assertTrue(release["ok"])
        self.assertEqual(["one.txt", "two.txt"], [item["path"] for item in release["results"]])

    def test_existing_leading_dash_token_remains_accepted_with_equals_form(self) -> None:
        agent_lock.claim_one(
            "legacy.txt",
            actor="codex",
            plan=None,
            session_id=None,
            role=None,
            note=None,
            operation="edit",
            stale_after_seconds=agent_lock.DEFAULT_STALE_SECONDS,
            token="-legacy-token",
        )

        return_code, release = self.run_cli(
            "release",
            "--path",
            "legacy.txt",
            "--token=-legacy-token",
        )
        self.assertEqual(0, return_code)
        self.assertTrue(release["ok"])

    def test_repo_claim_uses_v2_record_without_changing_legacy_hash(self) -> None:
        claim = agent_lock.claim_one(
            "repo.txt",
            actor="codex",
            plan=None,
            session_id="session-a",
            role="implementer",
            note=None,
            operation="edit",
            stale_after_seconds=agent_lock.DEFAULT_STALE_SECONDS,
            token="claim_repo",
        )

        expected_hash = hashlib.sha256(b"repo.txt").hexdigest()
        self.assertEqual("repo", claim["namespace"])
        self.assertEqual(expected_hash, claim["hash"])
        owner = json.loads((self.lock_root / f"{expected_hash}.lock/owner.json").read_text(encoding="utf-8"))
        self.assertEqual(2, owner["version"])
        self.assertEqual("repo", owner["namespace"])

    def test_tmp_claim_round_trip_uses_domain_separated_hash(self) -> None:
        return_code, claim = self.run_cli(
            "claim",
            "--path",
            self.tmp_path.as_posix(),
            "--actor",
            "codex",
            "--session-id",
            "session-a",
        )

        self.assertEqual(0, return_code)
        item = claim["claims"][0]
        expected_hash = hashlib.sha256(f"tmp\0{self.tmp_path.as_posix()}".encode()).hexdigest()
        self.assertEqual("tmp", item["namespace"])
        self.assertEqual(expected_hash, item["hash"])
        return_code, status = self.run_cli("status", "--path", self.tmp_path.as_posix())
        self.assertEqual(0, return_code)
        self.assertTrue(status["claimed"])
        self.assertEqual("tmp", status["lock"]["namespace"])
        return_code, release = self.run_cli(
            "release", "--path", self.tmp_path.as_posix(), "--token", claim["token"]
        )
        self.assertEqual(0, return_code)
        self.assertTrue(release["ok"])

    def test_legacy_v1_record_without_namespace_remains_valid_repo_claim(self) -> None:
        normalized = "legacy-v1.txt"
        lock_dir = agent_lock.lock_dir_for(normalized)
        lock_dir.mkdir(parents=True)
        now = agent_lock.format_time(agent_lock.utc_now())
        owner = {
            "version": 1,
            "path": normalized,
            "normalized_path": normalized,
            "hash": agent_lock.path_hash(normalized),
            "actor": "codex",
            "operation": "edit",
            "created_at": now,
            "updated_at": now,
            "token": "claim_legacy",
            "stale_after_seconds": agent_lock.DEFAULT_STALE_SECONDS,
        }
        (lock_dir / "owner.json").write_text(json.dumps(owner), encoding="utf-8")

        record = agent_lock.lock_record(lock_dir)
        self.assertEqual("repo", record["namespace"])
        self.assertFalse(record["suspicious"])
        own = agent_lock.guard_targets([normalized], actor="codex", token="claim_legacy")
        self.assertEqual("allow", own["decision"])
        other = agent_lock.guard_targets([normalized], actor="claude-code", session_id="session-b")
        self.assertEqual("active_conflict", other["reason_code"])

        for version_alias in (True, 1.0, 2.0):
            with self.subTest(version_alias=version_alias):
                mutated = dict(owner)
                mutated["version"] = version_alias
                (lock_dir / "owner.json").write_text(json.dumps(mutated), encoding="utf-8")
                record = agent_lock.lock_record(lock_dir)
                self.assertFalse(record["identity_consistent"])
                self.assertTrue(record["suspicious"])
                self.assertIn("namespace", record["missing_required_fields"])
                guarded = agent_lock.guard_targets(
                    [normalized], actor="claude-code", session_id="session-b"
                )
                self.assertEqual("deny", guarded["decision"])
                self.assertEqual("suspicious_lock", guarded["reason_code"])

    def test_tmp_overlap_same_owner_conflict_stale_and_namespace_isolation(self) -> None:
        parent = self.tmp_path / "parent"
        claim = agent_lock.claim_one(
            parent.as_posix(),
            actor="codex",
            plan=None,
            session_id="session-a",
            role=None,
            note=None,
            operation="edit",
            stale_after_seconds=1,
            token="claim_tmp",
        )
        child = parent / "child.txt"

        own = agent_lock.guard_targets([child.as_posix()], actor="codex", session_id="session-a")
        self.assertEqual("allow", own["decision"])
        other = agent_lock.guard_targets([child.as_posix()], actor="codex", session_id="session-b")
        self.assertEqual("active_conflict", other["reason_code"])
        stale = agent_lock.guard_targets(
            [child.as_posix()],
            actor="codex",
            session_id="session-b",
            now=agent_lock.utc_now() + dt.timedelta(seconds=2),
        )
        self.assertEqual("stale_candidate", stale["reason_code"])
        isolated = agent_lock.guard_targets(["tmp/parent/child.txt"], actor="codex", session_id="session-b")
        self.assertEqual("allow", isolated["decision"])
        self.assertTrue(agent_lock.release_one(parent.as_posix(), token=claim["token"])["ok"])

    def test_namespace_root_claims_overlap_all_descendants_only_in_their_namespace(self) -> None:
        self.assertTrue(agent_lock.paths_overlap(".", "nested/file.txt", namespace="repo"))
        self.assertTrue(
            agent_lock.paths_overlap(
                agent_lock.TMP_ROOT.as_posix(),
                (agent_lock.TMP_ROOT / "nested/file.txt").as_posix(),
                namespace="tmp",
            )
        )
        repo_root_claim = agent_lock.claim_one(
            ".",
            actor="codex",
            plan=None,
            session_id="session-a",
            role=None,
            note=None,
            operation="edit",
            stale_after_seconds=agent_lock.DEFAULT_STALE_SECONDS,
            token="claim_repo_root",
        )
        self.assertEqual(
            "active_conflict",
            agent_lock.guard_targets(["nested/file.txt"], actor="codex", session_id="session-b")["reason_code"],
        )
        self.assertEqual(
            "allow",
            agent_lock.guard_targets([self.tmp_path.as_posix()], actor="codex", session_id="session-b")["decision"],
        )
        self.assertTrue(agent_lock.release_one(".", token=repo_root_claim["token"])["ok"])

    def test_invalid_namespace_record_fails_closed_as_suspicious(self) -> None:
        claim = agent_lock.claim_one(
            self.tmp_path.as_posix(),
            actor="codex",
            plan=None,
            session_id="session-a",
            role=None,
            note=None,
            operation="edit",
            stale_after_seconds=agent_lock.DEFAULT_STALE_SECONDS,
            token="claim_tmp",
        )
        owner_path = self.lock_root / f"{claim['hash']}.lock/owner.json"
        owner = json.loads(owner_path.read_text(encoding="utf-8"))
        owner["namespace"] = "external"
        owner_path.write_text(json.dumps(owner), encoding="utf-8")

        result = agent_lock.guard_targets(["unrelated.txt"], actor="codex", session_id="session-a")
        self.assertEqual("deny", result["decision"])
        self.assertEqual("suspicious_lock", result["reason_code"])

    def test_v2_identity_metadata_tampering_fails_closed_globally(self) -> None:
        claim = agent_lock.claim_one(
            self.tmp_path.as_posix(),
            actor="codex",
            plan=None,
            session_id="session-a",
            role=None,
            note=None,
            operation="edit",
            stale_after_seconds=agent_lock.DEFAULT_STALE_SECONDS,
            token="claim_tmp",
        )
        lock_dir = self.lock_root / f"{claim['hash']}.lock"
        owner_path = lock_dir / "owner.json"
        original = json.loads(owner_path.read_text(encoding="utf-8"))
        mutations = [
            ("namespace", "repo"),
            ("version", 3),
            ("version", True),
            ("version", 1.0),
            ("version", 2.0),
            ("normalized_path", (agent_lock.TMP_ROOT / "different-target").as_posix()),
            ("hash", "0" * 64),
        ]

        for field, value in mutations:
            with self.subTest(field=field, value=value):
                owner = dict(original)
                owner[field] = value
                owner_path.write_text(json.dumps(owner), encoding="utf-8")
                record = agent_lock.lock_record(lock_dir)
                self.assertFalse(record["identity_consistent"])
                self.assertTrue(record["suspicious"])
                self.assertEqual("inconsistent_identity_metadata", record["suspicious_reason"])
                guarded = agent_lock.guard_targets(
                    [self.tmp_path.as_posix()], actor="codex", session_id="session-b"
                )
                self.assertEqual("deny", guarded["decision"])
                self.assertEqual("suspicious_lock", guarded["reason_code"])

        owner_path.write_text(json.dumps(original), encoding="utf-8")
        mismatched_dir = self.lock_root / f"{'1' * 64}.lock"
        lock_dir.rename(mismatched_dir)
        record = agent_lock.lock_record(mismatched_dir)
        self.assertFalse(record["identity_consistent"])
        self.assertEqual("inconsistent_identity_metadata", record["suspicious_reason"])
        guarded = agent_lock.guard_targets(["unrelated.txt"], actor="codex", session_id="session-b")
        self.assertEqual("deny", guarded["decision"])
        self.assertEqual("suspicious_lock", guarded["reason_code"])

    def test_symlinks_are_classified_by_resolved_target_and_other_external_is_rejected(self) -> None:
        repo_link = self.root / "link-to-tmp"
        repo_link.symlink_to(self.tmp_path)
        self.assertEqual("tmp", agent_lock.canonicalize_path(repo_link.as_posix()).namespace)

        external_link = agent_lock.TMP_ROOT / f"agent-lock-link-{self.root.name}"
        external_link.symlink_to(self.root / "repo-target.txt")
        self.addCleanup(external_link.unlink, missing_ok=True)
        identity = agent_lock.canonicalize_path(external_link.as_posix())
        self.assertEqual("repo", identity.namespace)
        self.assertEqual("repo-target.txt", identity.normalized_path)

        with self.assertRaises(agent_lock.PathPolicyError):
            agent_lock.canonicalize_path("/tmpfoo/not-supported.txt")
        with self.assertRaises(agent_lock.PathPolicyError):
            agent_lock.canonicalize_path("/var/tmp/not-supported.txt")

    def test_diagnose_reports_repository_local_registry_scope(self) -> None:
        return_code, diagnose = self.run_cli("diagnose", "--path", self.tmp_path.as_posix())
        self.assertEqual(0, return_code)
        self.assertEqual("repository", diagnose["registry"]["scope"])
        self.assertEqual(self.root.as_posix(), diagnose["registry"]["repository_root"])


if __name__ == "__main__":
    unittest.main()
