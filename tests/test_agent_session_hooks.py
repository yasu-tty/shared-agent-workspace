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
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / "AGENT_RULES.md").write_text("# fixture\n")
        (self.root / "scripts/hooks").mkdir(parents=True)
        for name in ("agent-lock", "agent_lock.py", "hooks/agent_claim_session.py"):
            target = self.root / "scripts" / name
            target.write_bytes((REPO_ROOT / "scripts" / name).read_bytes())
            target.chmod(0o755)
        self.env = {k: v for k, v in os.environ.items()
                    if k not in {"AGENT_LOCK_ACTOR", "AGENT_LOCK_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "AGENT_LOCK_ROLE"}}
        self.env["PYTHONDONTWRITEBYTECODE"] = "1"

    def invoke(self, command: str, agent: str = "codex", **changes) -> subprocess.CompletedProcess:
        payload = {
            "hook_event_name": "PreToolUse", "tool_name": "Bash",
            "session_id": "session-a", "cwd": str(self.root),
            "tool_input": {"command": command, "timeout": 9000, "description": "keep"},
        }
        payload.update(changes)
        return subprocess.run(
            ["python3", str(self.root / "scripts/hooks/agent_claim_session.py"), "--agent", agent],
            input=json.dumps(payload), text=True, capture_output=True, env=self.env,
        )

    def run_bridge(self, command: str, **changes) -> dict:
        result = self.invoke(command, **changes)
        self.assertEqual(0, result.returncode, result.stderr)
        return json.loads(result.stdout) if result.stdout else {}

    def assert_denied(self, command: str, reason: str, **changes) -> None:
        for agent in ("codex", "claude-code"):
            with self.subTest(agent=agent, command=command):
                result = self.invoke(command, agent, **changes)
                if agent == "codex":
                    specific = json.loads(result.stdout)["hookSpecificOutput"]
                    self.assertEqual("deny", specific["permissionDecision"])
                    message = specific["permissionDecisionReason"]
                    self.assertEqual(0, result.returncode)
                else:
                    self.assertEqual(2, result.returncode)
                    self.assertEqual("", result.stdout)
                    message = result.stderr
                self.assertIn(reason, message)
                self.assertNotIn("session-a", message)
                self.assertIn("Do not edit", message)

    def test_adapters_preserve_raw_fields_with_runtime_specific_decisions(self) -> None:
        command = "  ./scripts/agent-lock  claim --path 'a b' --note 'literal $x ; | *' --path=c \n"
        for agent in ("codex", "claude-code"):
            output = self.run_bridge(command, agent=agent)["hookSpecificOutput"]
            if agent == "codex":
                self.assertEqual("allow", output["permissionDecision"])
            else:
                self.assertNotIn("permissionDecision", output)
            updated = output["updatedInput"]
            self.assertEqual(9000, updated["timeout"])
            self.assertEqual("keep", updated["description"])
            self.assertEqual(command.rstrip() + f" --actor={agent} --session-id=session-a \n", updated["command"])

    def test_recovery_message_has_an_executable_entry_for_each_adapter(self) -> None:
        import re
        import shlex
        # Exercise quoting in the actual CLI path, not just option values.
        renamed = self.root / "project with 'quotes'"
        renamed.mkdir()
        (self.root / "scripts").rename(renamed / "scripts")
        (self.root / "AGENT_RULES.md").rename(renamed / "AGENT_RULES.md")
        self.root = renamed
        (self.root / "docs").mkdir()
        for agent in ("codex", "claude-code"):
            with self.subTest(agent=agent):
                denied = self.invoke("scripts/agent-lock claim --path docs/item && echo done", agent)
                message = (json.loads(denied.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
                           if agent == "codex" else denied.stderr)
                self.assertEqual(agent == "codex", "Set the tool workdir" in message)
                self.assertIn("Do not prepend cd", message)
                self.assertIn("at most one corrected claim attempt", message)
                match = re.search(r"Run (.+) claim as one literal command\.", message)
                self.assertIsNotNone(match)
                command = match.group(1) + " claim --path docs/item --role implementer --plan plans/example.md"
                cwd = self.root if agent == "codex" else self.root / "docs"
                rewritten = self.run_bridge(command, agent=agent, cwd=str(cwd))[
                    "hookSpecificOutput"]["updatedInput"]["command"]
                claimed = subprocess.run(shlex.split(rewritten), cwd=cwd, env=self.env,
                                         text=True, capture_output=True)
                self.assertEqual(0, claimed.returncode, claimed.stderr)
                claim = json.loads(claimed.stdout)
                self.assertTrue(claim["ok"])
                try:
                    status = subprocess.run([str(self.root / "scripts/agent-lock"), "status", "--path", "docs/item"],
                                            cwd=cwd, env=self.env, text=True, capture_output=True)
                    owner = json.loads(status.stdout)["lock"]
                    self.assertEqual(agent, owner["actor"])
                    self.assertEqual("session-a", owner["session_id"])
                    self.assertEqual("docs/item", owner["path"])
                    self.assertEqual("implementer", owner["role"])
                    self.assertEqual("plans/example.md", owner["plan"])
                finally:
                    released = subprocess.run([str(self.root / "scripts/agent-lock"), "release", "--token", claim["token"]],
                                              env=self.env, capture_output=True)
                    self.assertEqual(0, released.returncode)

    def test_literal_quoting_and_identity_argument_boundaries(self) -> None:
        import shlex
        for value in ("'a b'", '"a b"', "a' b'", r"a\ b", "'$x*;|'", shlex.quote("a'b")):
            with self.subTest(value=value):
                command = "scripts/agent-lock claim --path " + value
                output = self.run_bridge(command)["hookSpecificOutput"]["updatedInput"]["command"]
                self.assertEqual(shlex.split(command)[2:], shlex.split(output)[2:-2])
        option_path = "scripts/agent-lock claim --path='--session-id'"
        rewritten = self.run_bridge(option_path)["hookSpecificOutput"]["updatedInput"]["command"]
        self.assertEqual(shlex.split(option_path)[2:], shlex.split(rewritten)[2:-2])
        self.assertEqual({}, self.run_bridge("scripts/agent-lock claim --actor codex --session-id=session-a --path x"))
        self.assertIn("--actor=codex", self.run_bridge(
            "scripts/agent-lock claim --note=--session-id --path x"
        )["hookSpecificOutput"]["updatedInput"]["command"])

    def test_nonstandard_entries_and_complex_calls_are_denied(self) -> None:
        for command in (
            "cd docs && scripts/agent-lock claim --path x",
            "bash scripts/agent-lock claim --path x",
            "sh ./scripts/agent-lock claim --path x",
            "python scripts/agent_lock.py claim --path x",
            "python3 scripts/agent_lock.py claim --path x",
            "$PWD/scripts/agent-lock claim --path x",
        ):
            self.assert_denied(command, "claim_entry_requires_replan")
        for tail in ("&& echo done", "; touch sentinel", "| cat", "> out", "&", "\necho done", "# comment"):
            self.assert_denied("scripts/agent-lock claim --path x --session-id=session-a " + tail,
                               "claim_command_requires_split")
        self.assertFalse((self.root / "sentinel").exists())

    def test_dynamic_and_malformed_arguments_are_denied(self) -> None:
        for value in ("$TARGET", '"$TARGET"', "$(touch sentinel)", "*.py", "~", "$'ansi'", "{a,b}"):
            self.assert_denied("scripts/agent-lock claim --path " + value, "claim_")
        for value in ("'unclosed", '"unclosed', "trailing\\", r'"\q"'):
            self.assert_denied("scripts/agent-lock claim --path " + value, "claim_syntax_invalid")
        self.assertFalse((self.root / "sentinel").exists())

    def test_identity_options_and_abbreviations(self) -> None:
        for options in ("--actor=", "--session-id=", "--actor wrong", "--session-id wrong",
                        "--session-id=session-a --session-id=session-a", "--actor codex --actor=codex"):
            self.assert_denied("scripts/agent-lock claim --path x " + options, "claim_identity_invalid")
        for options in ("--sess x", "--unknown x", "--session-id", "--actor --path x", "-- --path x"):
            self.assert_denied("scripts/agent-lock claim " + options, "claim_option_invalid")

    def test_payload_and_session_failures(self) -> None:
        for changes in ({"cwd": ""}, {"tool_input": {}}, {"cwd": None}, {"cwd": "."}):
            self.assert_denied("echo ordinary", "invalid_hook_input", **changes)
        for session in ("", None, 1, "bad\x00id", "\ud800"):
            self.assert_denied("scripts/agent-lock claim --path x", "claim_session_unavailable", session_id=session)
        result = subprocess.run(["python3", str(self.root / "scripts/hooks/agent_claim_session.py"),
                                 "--agent", "claude-code"], input="{broken", text=True, capture_output=True)
        self.assertEqual(2, result.returncode)
        self.assertIn("invalid_hook_input", result.stderr)
        self.assertNotIn("{broken", result.stderr)

    def test_literal_session_is_safely_quoted_even_with_shell_characters(self) -> None:
        import shlex
        session = "-fixture ' $x; touch sentinel\nnext"
        command = self.run_bridge("scripts/agent-lock claim --path x", session_id=session
                                  )["hookSpecificOutput"]["updatedInput"]["command"]
        self.assertEqual("--session-id=" + session, shlex.split(command)[-1])
        self.assertFalse((self.root / "sentinel").exists())

    def test_non_claim_text_help_foreign_repo_and_outside_cwd(self) -> None:
        for command in ("printf '%s' 'agent-lock claim'", "rg 'agent-lock claim' docs",
                        "# agent-lock claim", "echo 'unclosed", "'$PWD/scripts/agent-lock' claim",
                        "/other/scripts/agent-lock claim --path x", "scripts/agent-lock list",
                        "scripts/agent-lock claim --help"):
            self.assertEqual({}, self.run_bridge(command), command)
        absolute = str(self.root / "scripts/agent-lock")
        result = self.run_bridge(absolute + " claim --path x", cwd="/")
        self.assertIn("--session-id=session-a", result["hookSpecificOutput"]["updatedInput"]["command"])
        self.assert_denied("scripts/agent-lock claim --path x", "claim_entry_requires_replan", cwd="/")
        (self.root / "scripts/agent_lock.py").unlink()
        self.assert_denied("scripts/agent-lock claim --path x", "managed_root_unresolved")

    def test_no_acquisition_probe_with_and_without_hook(self) -> None:
        self.assert_denied("scripts/agent-lock claim --actor= --session-id=", "claim_identity_invalid")
        result = subprocess.run(["python3", str(self.root / "scripts/agent_lock.py"),
                                 "claim", "--actor=", "--session-id="], capture_output=True, env=self.env)
        self.assertEqual(2, result.returncode)
        self.assertFalse((self.root / ".agents/runtime/locks").exists())

    def test_rewrite_cli_identity_conflict_and_bidirectional_handoff(self) -> None:
        import shlex
        self.env.update(AGENT_LOCK_ACTOR="parent", AGENT_LOCK_SESSION_ID="stale-parent",
                        CLAUDE_CODE_SESSION_ID="native-parent")

        def cli(*args):
            result = subprocess.run(["python3", str(self.root / "scripts/agent_lock.py"), *args],
                                    capture_output=True, text=True, env=self.env)
            return result.returncode, json.loads(result.stdout)

        for actor in ("codex", "claude-code", "codex"):
            command = self.run_bridge("scripts/agent-lock claim --path one --path two", agent=actor
                                      )["hookSpecificOutput"]["updatedInput"]["command"]
            code, claim = cli(*shlex.split(command)[1:])
            self.assertEqual(0, code)
            self.assertTrue(claim["ok"])
            self.assertEqual({"one", "two"}, {c["path"] for c in claim["claims"]})
            _, own = cli("guard", "--path", "one", "--actor", actor, "--session-id", "session-a")
            self.assertEqual("allow", own["decision"])
            for other_actor, other_id in ((actor, "other-session"),
                                          ("claude-code" if actor == "codex" else "codex", "session-a")):
                _, other = cli("guard", "--path", "one", "--actor", other_actor, "--session-id", other_id)
                self.assertEqual("deny", other["decision"])
            self.assertEqual(0, cli("release", "--token", claim["token"])[0])
        _, listing = cli("list")
        self.assertEqual([], listing["locks"])

    def test_unexpected_exception_is_safe_deny_and_nonclaim_avoids_root(self) -> None:
        spec = importlib.util.spec_from_file_location("claim_bridge_test", BRIDGE_PATH)
        bridge = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bridge)
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "cwd": str(self.root), "tool_input": {"command": "echo ok"}}
        with mock.patch.object(bridge, "installed_root", side_effect=RuntimeError("SECRET")):
            self.assertEqual(0, bridge.handle(payload))
            payload["tool_input"]["command"] = "scripts/agent-lock claim --path x"
            output = io.StringIO()
            with mock.patch("sys.argv", ["bridge"]), mock.patch("sys.stdin", io.StringIO(json.dumps(payload))), mock.patch("sys.stdout", output):
                self.assertEqual(0, bridge.main())
            self.assertIn("claim_bridge_error", output.getvalue())
            self.assertNotIn("SECRET", output.getvalue())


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
        external_tmp = guard.agent_lock.TMP_ROOT / "agent-lock-guard-absolute.md"
        paths = ["nested-relative.md", external_tmp.as_posix()]
        canonical, error = guard.canonicalize_codex_targets(paths, {"cwd": (REPO_ROOT / "docs").as_posix()})
        self.assertIsNone(error)
        self.assertEqual(["docs/nested-relative.md", external_tmp.as_posix()], canonical)

    def test_codex_guard_denies_whole_mixed_call_for_other_external_target(self) -> None:
        paths = ["nested-relative.md", "/agent-lock-unsupported/not-supported.md"]
        canonical, error = guard.canonicalize_codex_targets(paths, {"cwd": (REPO_ROOT / "docs").as_posix()})
        self.assertEqual([], canonical)
        self.assertIn("path_outside_supported_namespaces", error)

    def test_codex_guard_accepts_controlled_nonlegacy_process_tmp_root(self) -> None:
        process_tmp_root = Path("/var/tmp").resolve() / "agent-lock-controlled-root"
        target = process_tmp_root / "planned.md"

        with mock.patch.object(
            guard.agent_lock,
            "SUPPORTED_TMP_ROOTS",
            (guard.agent_lock.TMP_ROOT, process_tmp_root),
        ):
            canonical, error = guard.canonicalize_codex_targets(
                [target.as_posix()],
                {"cwd": (REPO_ROOT / "docs").as_posix()},
            )

        self.assertIsNone(error)
        self.assertEqual([target.as_posix()], canonical)

    def test_codex_patch_move_extracts_source_and_destination(self) -> None:
        command = """*** Begin Patch
*** Update File: source.md
*** Move to: /tmp/agent-lock-moved.md
@@
-old
+new
*** End Patch"""
        paths, error = guard.extract_apply_patch_targets(command)
        self.assertIsNone(error)
        self.assertEqual(["source.md", "/tmp/agent-lock-moved.md"], paths)

    def test_codex_mixed_repo_tmp_conflict_denies_whole_tool_call(self) -> None:
        tmp_target = (guard.agent_lock.TMP_ROOT / "agent-lock-mixed-conflict.md").as_posix()
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "apply_patch",
            "session_id": "session-a",
            "cwd": REPO_ROOT.as_posix(),
            "tool_input": {
                "command": f"""*** Begin Patch
*** Add File: repo-target.md
+repo
*** Add File: {tmp_target}
+tmp
*** End Patch"""
            },
        }
        conflict = {"decision": "deny", "reason_code": "active_conflict"}
        stdout = io.StringIO()
        with mock.patch.object(guard.agent_lock, "guard_targets", return_value=conflict) as guard_targets, mock.patch(
            "sys.stdout", stdout
        ):
            self.assertEqual(0, guard.handle_codex(payload, warning_only=False))
        self.assertEqual(["repo-target.md", tmp_target], guard_targets.call_args.args[0])
        self.assertEqual("deny", json.loads(stdout.getvalue())["hookSpecificOutput"]["permissionDecision"])

    def test_codex_guard_fails_closed_without_hook_cwd(self) -> None:
        payload = self.hook_input("missing-cwd.md", cwd=REPO_ROOT)
        payload.pop("cwd")
        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout):
            self.assertEqual(0, guard.handle_codex(payload, warning_only=False))
        output = json.loads(stdout.getvalue())
        self.assertEqual("deny", output["hookSpecificOutput"]["permissionDecision"])
        self.assertIn("missing_hook_cwd", output["systemMessage"])


class ClaudeGuardBridgeTests(unittest.TestCase):
    def test_multi_edit_routes_file_path_through_common_guard(self) -> None:
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "MultiEdit",
            "session_id": "session-a",
            "tool_input": {"file_path": "/tmp/agent-lock-multi-edit.md", "edits": []},
        }
        with mock.patch.object(
            guard.agent_lock,
            "guard_targets",
            return_value={"decision": "allow", "reason_code": "allow"},
        ) as guard_targets:
            self.assertEqual(0, guard.handle_claude(payload, warning_only=False))
        self.assertEqual(["/tmp/agent-lock-multi-edit.md"], guard_targets.call_args.args[0])

    def test_multi_edit_without_file_path_fails_closed(self) -> None:
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "MultiEdit",
            "session_id": "session-a",
            "tool_input": {"edits": []},
        }
        stderr = io.StringIO()
        with mock.patch("sys.stderr", stderr):
            self.assertEqual(2, guard.handle_claude(payload, warning_only=False))
        self.assertIn("invalid_target_path", stderr.getvalue())


class RepoRootDiscoveryTests(unittest.TestCase):
    def test_nearest_managed_marker_wins_over_outer_git(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            outer = Path(directory)
            (outer / ".git").mkdir()
            inner = outer / "vendor" / "managed"
            inner.mkdir(parents=True)
            (inner / "AGENT_RULES.md").write_text("# rules\n", encoding="utf-8")
            start = inner / "scripts" / "hooks"
            start.mkdir(parents=True)
            self.assertEqual(inner, capture.find_repo_root(start))

    def test_non_git_vcs_marker_is_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".hg").mkdir()
            start = root / "scripts" / "hooks"
            start.mkdir(parents=True)
            self.assertEqual(root, capture.find_repo_root(start))


class CodexHookCommandTests(unittest.TestCase):
    """Run the literal .codex/hooks.json command strings against fixture roots."""

    def hook_command(self, event: str, matcher: str) -> str:
        config = json.loads((REPO_ROOT / ".codex/hooks.json").read_text(encoding="utf-8"))
        for group in config["hooks"][event]:
            if group["matcher"] == matcher:
                return group["hooks"][0]["command"]
        raise AssertionError(f"missing hook command: {event} {matcher}")

    def run_command(self, command: str, *, cwd: Path, payload: dict | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["sh", "-c", command],
            input=json.dumps(payload or {}),
            text=True,
            capture_output=True,
            cwd=cwd,
        )

    def managed_root(self, directory: str, *scripts: str) -> Path:
        root = Path(directory)
        (root / "AGENT_RULES.md").write_text("# rules\n", encoding="utf-8")
        (root / "scripts" / "hooks").mkdir(parents=True)
        for name in scripts:
            (root / "scripts" / name).write_bytes((REPO_ROOT / "scripts" / name).read_bytes())
        return root

    def test_capture_command_records_session_in_non_git_root_from_nested_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self.managed_root(directory, "hooks/agent_capture_session.py")
            nested = root / "docs"
            nested.mkdir()
            payload = {"session_id": "fixture", "cwd": nested.as_posix(), "hook_event_name": "SessionStart"}
            command = self.hook_command("SessionStart", "startup|resume|clear|compact")
            result = self.run_command(command, cwd=nested, payload=payload)
            self.assertEqual(0, result.returncode, result.stderr)
            records = list((root / ".agents/runtime/agent-sessions/codex").glob("*.json"))
            self.assertEqual(1, len(records))

    def test_guard_command_runs_resolved_script_in_non_git_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self.managed_root(directory, "hooks/agent_lock_guard.py", "agent_lock.py")
            command = self.hook_command("PreToolUse", "Edit|Write")
            result = self.run_command(command, cwd=root, payload={"hook_event_name": "SessionStart"})
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual("", result.stdout.strip())

    def test_guard_command_fails_closed_without_managed_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            command = self.hook_command("PreToolUse", "Edit|Write")
            result = self.run_command(command, cwd=Path(directory))
            self.assertEqual(0, result.returncode, result.stderr)
            output = json.loads(result.stdout)
            self.assertEqual("deny", output["hookSpecificOutput"]["permissionDecision"])
            self.assertIn("managed_root_unresolved", output["hookSpecificOutput"]["permissionDecisionReason"])

    def test_capture_and_claim_commands_are_quiet_no_ops_without_managed_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cwd = Path(directory)
            capture_result = self.run_command(self.hook_command("SessionStart", "startup|resume|clear|compact"), cwd=cwd)
            self.assertEqual(0, capture_result.returncode)
            self.assertIn("managed project root not found", capture_result.stderr)
            claim_result = self.run_command(self.hook_command("PreToolUse", "Bash"), cwd=cwd)
            self.assertEqual(0, claim_result.returncode)
            self.assertEqual("", claim_result.stdout.strip())


if __name__ == "__main__":
    unittest.main()
