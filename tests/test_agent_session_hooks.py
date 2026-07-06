from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[1]
CAPTURE_PATH = REPO_ROOT / "scripts/hooks/agent_capture_session.py"
BRIDGE_PATH = REPO_ROOT / "scripts/hooks/agent_claim_session.py"
GUARD_PATH = REPO_ROOT / "scripts/hooks/agent_lock_guard.py"
SPEC = importlib.util.spec_from_file_location("agent_capture_session", CAPTURE_PATH)
assert SPEC and SPEC.loader
capture = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(capture)
GUARD_SPEC = importlib.util.spec_from_file_location("agent_lock_guard", GUARD_PATH)
assert GUARD_SPEC and GUARD_SPEC.loader
guard = importlib.util.module_from_spec(GUARD_SPEC)
GUARD_SPEC.loader.exec_module(guard)


class SessionCaptureTests(unittest.TestCase):
    def test_record_is_minimized_and_claude_export_is_append_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            environment = root / "claude.env"
            environment.write_text("export EXISTING=value\n", encoding="utf-8")
            payload = {
                "session_id": "session with spaces",
                "cwd": "/tmp/project",
                "hook_event_name": "SessionStart",
                "model": "must-not-persist",
                "transcript_path": "/secret/transcript.jsonl",
            }
            record = capture.build_record("claude-code", "session-start-hook", payload, capture.utc_now())
            self.assertNotIn("model", record)
            self.assertNotIn("transcript_path", record)
            with mock.patch.dict(os.environ, {"CLAUDE_ENV_FILE": environment.as_posix()}):
                capture.append_claude_environment(payload["session_id"])
                capture.append_claude_environment("second")
            content = environment.read_text(encoding="utf-8")
            self.assertTrue(content.startswith("export EXISTING=value\n"))
            self.assertIn("export AGENT_LOCK_SESSION_ID='session with spaces'\n", content)
            self.assertTrue(content.endswith("export AGENT_LOCK_SESSION_ID=second\n"))

    def test_prune_keeps_current_and_bounds_records(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            session_root = Path(directory)
            with mock.patch.object(capture, "SESSION_ROOT", session_root), mock.patch.object(capture, "MAX_RECORDS_PER_AGENT", 3):
                now = capture.utc_now()
                records = []
                for index in range(6):
                    record = capture.build_record("codex", "test", {"session_id": str(index)}, now)
                    records.append(capture.write_record(record, now))
                current = records[-1]
                warnings = capture.prune_records("codex", current, now)
                self.assertEqual([], warnings)
                self.assertTrue(current.exists())
                self.assertLessEqual(len(list((session_root / "codex").glob("*.json"))), 3)


class ClaimSessionBridgeTests(unittest.TestCase):
    def run_bridge(self, command: str, *, cwd: Path | None = None, session_id: str = "session-a") -> dict:
        cwd = cwd or REPO_ROOT
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "session_id": session_id,
            "cwd": cwd.as_posix(),
            "tool_input": {"command": command},
        }
        result = subprocess.run(
            ["python3", BRIDGE_PATH.as_posix()],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            check=True,
            cwd=REPO_ROOT,
        )
        return json.loads(result.stdout) if result.stdout else {}

    def test_simple_claim_receives_session(self) -> None:
        output = self.run_bridge("scripts/agent-lock claim --path tmp/example")
        specific = output["hookSpecificOutput"]
        self.assertEqual("allow", specific["permissionDecision"])
        self.assertIn("--session-id session-a", specific["updatedInput"]["command"])

    def test_complex_explicit_session_passes_without_rewrite(self) -> None:
        output = self.run_bridge("scripts/agent-lock claim --path tmp/example --session-id explicit && echo done")
        self.assertNotIn("updatedInput", output["hookSpecificOutput"])
        self.assertIn("explicit_session_passthrough", output["systemMessage"])

    def test_complex_sessionless_claim_is_denied(self) -> None:
        output = self.run_bridge("scripts/agent-lock claim --path tmp/example && echo done")
        self.assertEqual("deny", output["hookSpecificOutput"]["permissionDecision"])
        self.assertIn("claim_session_unpropagated", output["systemMessage"])

    def test_duplicate_session_option_is_denied(self) -> None:
        output = self.run_bridge("scripts/agent-lock claim --session-id a --session-id b --path tmp/example")
        self.assertEqual("deny", output["hookSpecificOutput"]["permissionDecision"])
        self.assertIn("invalid_session_option", output["systemMessage"])

    def test_absolute_claim_from_nested_cwd_receives_session(self) -> None:
        executable = REPO_ROOT / "scripts/agent-lock"
        output = self.run_bridge(f"{executable} claim --path tmp/example", cwd=REPO_ROOT / "docs")
        self.assertIn("--session-id session-a", output["hookSpecificOutput"]["updatedInput"]["command"])


class CodexGuardBridgeTests(unittest.TestCase):
    def hook_input(self, target: str, *, cwd: Path) -> dict:
        return {
            "hook_event_name": "PreToolUse",
            "tool_name": "apply_patch",
            "session_id": "session-a",
            "cwd": cwd.as_posix(),
            "tool_input": {"command": f"*** Begin Patch\n*** Add File: {target}\n+fixture\n*** End Patch"},
        }

    def test_nested_cwd_parent_target_is_canonicalized_without_false_deny(self) -> None:
        payload = self.hook_input("../tmp/nested-unclaimed.md", cwd=REPO_ROOT / "docs")
        with mock.patch.object(
            guard.agent_lock,
            "guard_targets",
            return_value={"decision": "allow", "reason_code": "allow"},
        ) as guard_targets:
            self.assertEqual(0, guard.handle_codex(payload, warning_only=False))
        self.assertEqual(["tmp/nested-unclaimed.md"], guard_targets.call_args.args[0])

    def test_nested_cwd_simple_target_checks_actual_claimed_path(self) -> None:
        payload = self.hook_input("nested-conflict.md", cwd=REPO_ROOT / "docs")
        conflict = {"decision": "deny", "reason_code": "active_conflict"}
        stdout = io.StringIO()
        with mock.patch.object(guard.agent_lock, "guard_targets", return_value=conflict) as guard_targets, mock.patch(
            "sys.stdout", stdout
        ):
            self.assertEqual(0, guard.handle_codex(payload, warning_only=False))
        self.assertEqual(["docs/nested-conflict.md"], guard_targets.call_args.args[0])
        output = json.loads(stdout.getvalue())
        self.assertEqual("deny", output["hookSpecificOutput"]["permissionDecision"])

    def test_codex_guard_fails_closed_for_cwd_outside_repo(self) -> None:
        payload = self.hook_input("outside.md", cwd=Path("/tmp"))
        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout):
            self.assertEqual(0, guard.handle_codex(payload, warning_only=False))
        output = json.loads(stdout.getvalue())
        self.assertEqual("deny", output["hookSpecificOutput"]["permissionDecision"])
        self.assertIn("invalid_target_path", output["systemMessage"])

    def test_codex_guard_canonicalizes_mixed_multi_target_paths(self) -> None:
        paths = ["nested-relative.md", (REPO_ROOT / "tmp/absolute.md").as_posix()]
        canonical, error = guard.canonicalize_codex_targets(paths, {"cwd": (REPO_ROOT / "docs").as_posix()})
        self.assertIsNone(error)
        self.assertEqual(["docs/nested-relative.md", "tmp/absolute.md"], canonical)

    def test_codex_guard_fails_closed_without_hook_cwd(self) -> None:
        payload = self.hook_input("missing-cwd.md", cwd=REPO_ROOT)
        payload.pop("cwd")
        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout):
            self.assertEqual(0, guard.handle_codex(payload, warning_only=False))
        output = json.loads(stdout.getvalue())
        self.assertEqual("deny", output["hookSpecificOutput"]["permissionDecision"])
        self.assertIn("missing_hook_cwd", output["systemMessage"])


if __name__ == "__main__":
    unittest.main()
