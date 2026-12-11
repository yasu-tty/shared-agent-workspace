from __future__ import annotations

import importlib.util
import datetime as dt
import hashlib
import io
import json
import os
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
        clean_env = {key: value for key, value in os.environ.items() if key not in {
            "AGENT_LOCK_ACTOR", "AGENT_LOCK_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "AGENT_LOCK_ROLE",
        }}
        env_patch = mock.patch.dict(os.environ, clean_env, clear=True)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.lock_root = self.root / ".agents/runtime/locks"
        self.repo_patch = mock.patch.object(agent_lock, "REPO_ROOT", self.root)
        self.lock_patch = mock.patch.object(agent_lock, "LOCK_ROOT", self.lock_root)
        self.repo_patch.start()
        self.lock_patch.start()
        self.addCleanup(self.repo_patch.stop)
        self.addCleanup(self.lock_patch.stop)
        self.tmp_path = agent_lock.TMP_ROOT / f"agent-lock-test-{self.root.name}"
        self.dynamic_tmp_root = Path("/var/tmp").resolve() / f"agent-lock-dynamic-{self.root.name}"
        self.temp_roots_patch = mock.patch.object(
            agent_lock,
            "SUPPORTED_TMP_ROOTS",
            (agent_lock.TMP_ROOT, self.dynamic_tmp_root),
        )
        self.temp_roots_patch.start()
        self.addCleanup(self.temp_roots_patch.stop)

    def run_cli(self, *arguments: str) -> tuple[int, dict]:
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            return_code = agent_lock.main(list(arguments))
        return return_code, json.loads(stdout.getvalue())

    def test_explicit_identity_overrides_inherited_parent_environment(self) -> None:
        with mock.patch.dict(os.environ, {"AGENT_LOCK_ACTOR": "parent", "AGENT_LOCK_SESSION_ID": "parent-session",
                                         "CLAUDE_CODE_SESSION_ID": "native-parent"}):
            args = agent_lock.build_parser().parse_args([
                "claim", "--path", "one.txt", "--actor=codex", "--session-id=child-session",
            ])
            self.assertEqual("codex", args.actor)
            self.assertEqual("child-session", args.session_id)
            standalone = agent_lock.build_parser().parse_args(["claim", "--path", "one.txt"])
            self.assertEqual("parent", standalone.actor)
            self.assertEqual("parent-session", standalone.session_id)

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

    def test_dynamic_process_tmp_claim_uses_v3_self_describing_root(self) -> None:
        target = self.dynamic_tmp_root / "nested/work.txt"
        claim = agent_lock.claim_one(
            target.as_posix(),
            actor="codex",
            plan=None,
            session_id="session-a",
            role=None,
            note=None,
            operation="edit",
            stale_after_seconds=agent_lock.DEFAULT_STALE_SECONDS,
            token="claim_dynamic",
        )

        owner_path = self.lock_root / f"{claim['hash']}.lock/owner.json"
        owner = json.loads(owner_path.read_text(encoding="utf-8"))
        self.assertEqual(3, owner["version"])
        self.assertEqual("tmp", owner["namespace"])
        self.assertEqual(self.dynamic_tmp_root.as_posix(), owner["namespace_root"])

        other_process_root = Path("/var/tmp").resolve() / f"agent-lock-other-{self.root.name}"
        with mock.patch.object(agent_lock, "SUPPORTED_TMP_ROOTS", (agent_lock.TMP_ROOT, other_process_root)):
            record = agent_lock.lock_record(owner_path.parent)
            self.assertTrue(record["identity_consistent"])
            self.assertFalse(record["suspicious"])
            unrelated = agent_lock.guard_targets(
                [(other_process_root / "unrelated.txt").as_posix()],
                actor="codex",
                session_id="session-b",
            )
            self.assertEqual("allow", unrelated["decision"])
            return_code, release = self.run_cli("release", "--token", "claim_dynamic")

        self.assertEqual(0, return_code)
        self.assertTrue(release["ok"])
        self.assertEqual([target.as_posix()], [item["path"] for item in release["released"]])

    def test_process_tmp_root_nested_under_legacy_tmp_stays_v2(self) -> None:
        process_tmp_root = agent_lock.TMP_ROOT / f"agent-lock-process-{self.root.name}"
        target = process_tmp_root / "work.txt"
        with mock.patch.object(
            agent_lock,
            "SUPPORTED_TMP_ROOTS",
            (agent_lock.TMP_ROOT, process_tmp_root),
        ):
            claim = agent_lock.claim_one(
                target.as_posix(),
                actor="codex",
                plan=None,
                session_id="session-a",
                role=None,
                note=None,
                operation="edit",
                stale_after_seconds=agent_lock.DEFAULT_STALE_SECONDS,
                token="claim_nested_process_tmp",
            )

        owner_path = self.lock_root / f"{claim['hash']}.lock/owner.json"
        owner = json.loads(owner_path.read_text(encoding="utf-8"))
        expected_hash = hashlib.sha256(f"tmp\0{target.as_posix()}".encode()).hexdigest()
        self.assertEqual(2, owner["version"])
        self.assertEqual("tmp", owner["namespace"])
        self.assertNotIn("namespace_root", owner)
        self.assertEqual(expected_hash, owner["hash"])

    def test_old_reader_treats_v3_record_as_suspicious(self) -> None:
        target = self.dynamic_tmp_root / "work.txt"
        claim = agent_lock.claim_one(
            target.as_posix(),
            actor="codex",
            plan=None,
            session_id="session-a",
            role=None,
            note=None,
            operation="edit",
            stale_after_seconds=agent_lock.DEFAULT_STALE_SECONDS,
            token="claim_dynamic",
        )
        lock_dir = self.lock_root / f"{claim['hash']}.lock"

        def old_reader_supports(value: object) -> bool:
            return type(value) is int and value in {1, 2}

        with mock.patch.object(
            agent_lock,
            "is_supported_record_version",
            side_effect=old_reader_supports,
        ):
            record = agent_lock.lock_record(lock_dir)
            self.assertFalse(record["identity_consistent"])
            self.assertTrue(record["suspicious"])
            guarded = agent_lock.guard_targets(
                ["unrelated.txt"],
                actor="codex",
                session_id="session-b",
            )

        self.assertEqual("deny", guarded["decision"])
        self.assertEqual("suspicious_lock", guarded["reason_code"])

    def test_token_recovery_preflights_all_owned_claims_before_deleting(self) -> None:
        first = agent_lock.claim_one(
            "repo.txt",
            actor="codex",
            plan=None,
            session_id="session-a",
            role=None,
            note=None,
            operation="edit",
            stale_after_seconds=agent_lock.DEFAULT_STALE_SECONDS,
            token="claim_recovery",
        )
        second = agent_lock.claim_one(
            (self.dynamic_tmp_root / "work.txt").as_posix(),
            actor="codex",
            plan=None,
            session_id="session-a",
            role=None,
            note=None,
            operation="edit",
            stale_after_seconds=agent_lock.DEFAULT_STALE_SECONDS,
            token="claim_recovery",
        )
        second_owner_path = self.lock_root / f"{second['hash']}.lock/owner.json"
        second_owner = json.loads(second_owner_path.read_text(encoding="utf-8"))
        second_owner["namespace_root"] = Path("/").as_posix()
        second_owner_path.write_text(json.dumps(second_owner), encoding="utf-8")

        return_code, release = self.run_cli("release", "--token", "claim_recovery")

        self.assertEqual(1, return_code)
        self.assertEqual("release_preflight_failed", release["error"])
        self.assertEqual([], release["released"])
        self.assertTrue((self.lock_root / f"{first['hash']}.lock").is_dir())
        self.assertTrue((self.lock_root / f"{second['hash']}.lock").is_dir())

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

    def test_namespace_roots_only_overlap_their_filesystem_subtrees(self) -> None:
        self.assertTrue(agent_lock.paths_overlap(".", "nested/file.txt", namespace="repo"))
        self.assertTrue(
            agent_lock.paths_overlap(
                agent_lock.TMP_ROOT.as_posix(),
                (agent_lock.TMP_ROOT / "nested/file.txt").as_posix(),
                namespace="tmp",
            )
        )
        self.assertFalse(
            agent_lock.paths_overlap(
                agent_lock.TMP_ROOT.as_posix(),
                (self.dynamic_tmp_root / "work.txt").as_posix(),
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

        tmp_root_claim = agent_lock.claim_one(
            agent_lock.TMP_ROOT.as_posix(),
            actor="codex",
            plan=None,
            session_id="session-a",
            role=None,
            note=None,
            operation="edit",
            stale_after_seconds=agent_lock.DEFAULT_STALE_SECONDS,
            token="claim_tmp_root",
        )
        self.assertEqual(
            "active_conflict",
            agent_lock.guard_targets(
                [self.tmp_path.as_posix()], actor="codex", session_id="session-b"
            )["reason_code"],
        )
        self.assertEqual(
            "allow",
            agent_lock.guard_targets(
                [(self.dynamic_tmp_root / "work.txt").as_posix()],
                actor="codex",
                session_id="session-b",
            )["decision"],
        )
        self.assertTrue(
            agent_lock.release_one(agent_lock.TMP_ROOT.as_posix(), token=tmp_root_claim["token"])["ok"]
        )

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

    def test_v3_namespace_root_tampering_fails_closed(self) -> None:
        target = self.dynamic_tmp_root / "work.txt"
        claim = agent_lock.claim_one(
            target.as_posix(),
            actor="codex",
            plan=None,
            session_id="session-a",
            role=None,
            note=None,
            operation="edit",
            stale_after_seconds=agent_lock.DEFAULT_STALE_SECONDS,
            token="claim_dynamic",
        )
        lock_dir = self.lock_root / f"{claim['hash']}.lock"
        owner_path = lock_dir / "owner.json"
        original = json.loads(owner_path.read_text(encoding="utf-8"))
        for namespace_root in (None, "/", agent_lock.TMP_ROOT.as_posix(), "relative/root"):
            with self.subTest(namespace_root=namespace_root):
                owner = dict(original)
                if namespace_root is None:
                    owner.pop("namespace_root")
                else:
                    owner["namespace_root"] = namespace_root
                owner_path.write_text(json.dumps(owner), encoding="utf-8")
                record = agent_lock.lock_record(lock_dir)
                self.assertFalse(record["identity_consistent"])
                self.assertTrue(record["suspicious"])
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
            agent_lock.canonicalize_path("/agent-lock-unsupported/not-supported.txt")

    def test_diagnose_reports_repository_local_registry_scope(self) -> None:
        return_code, diagnose = self.run_cli("diagnose", "--path", self.tmp_path.as_posix())
        self.assertEqual(0, return_code)
        self.assertEqual("repository", diagnose["registry"]["scope"])
        self.assertEqual(self.root.as_posix(), diagnose["registry"]["repository_root"])


if __name__ == "__main__":
    unittest.main()
