from __future__ import annotations

import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[1]
GUARD_PATH = REPO_ROOT / "scripts/hooks/plan_required_guard.py"
SPEC = importlib.util.spec_from_file_location("plan_required_guard", GUARD_PATH)
assert SPEC and SPEC.loader
guard = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = guard
SPEC.loader.exec_module(guard)


class PlanRequiredGuardTests(unittest.TestCase):
    def make_root(self) -> Path:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        (root / "plans").mkdir()
        return root

    def payload(self, target: str) -> dict:
        return {
            "hook_event_name": "PreToolUse",
            "tool_name": "Edit",
            "tool_input": {"file_path": target},
        }

    def write_plan(
        self,
        root: Path,
        name: str,
        target: str,
        *,
        state: str = "In progress",
        selected_mode: str = "sequential-handoff",
        primary_executor: str = "Codex for implementation",
        blocking: str = "None",
        matrix_status: str = "present",
        matrix_row_state: str = "agreed",
        owner_decision_required: str = "no",
        matrix_blocks: str = "no",
    ) -> None:
        (root / "plans" / name).write_text(
            f"""# Plan: fixture

## Status

- State: {state}

## Agreement summary

- Blocking unresolved decisions: {blocking}
- Matrix status: {matrix_status}

## Agreement matrix

| ID | Topic | Proposal | State | Decision owner | Evidence | Owner decision required | Blocks implementation | Next action |
|---|---|---|---|---|---|---|---|---|
| AG-01 | fixture | fixture | {matrix_row_state} | User | fixture | {owner_decision_required} | {matrix_blocks} | Done. |

## Ownership and coordination

- Planned files:
  - `{target}`
- Out of scope:
  - `other.py`

## Routing and execution

- Selected mode: {selected_mode}
- Primary executor: {primary_executor}
- Locked files:
  - All files not listed in planned files.

## Work file activity

| ID | Actor | Role | Task | Files / paths | Operation | Status | Conflict risk | Last update | Next action |
|---|---|---|---|---|---|---|---|---|---|
| WF-01 | Codex | Implementer | fixture | `{target}` | edit | active | low | 2026-07-09 JST | Continue. |
""",
            encoding="utf-8",
        )

    def write_work_activity_only_plan(
        self,
        root: Path,
        name: str,
        target: str,
        *,
        operation: str,
        status: str,
    ) -> None:
        (root / "plans" / name).write_text(
            f"""# Plan: fixture

## Status

- State: In progress

## Agreement summary

- Blocking unresolved decisions: None
- Matrix status: present

## Agreement matrix

| ID | Topic | Proposal | State | Decision owner | Evidence | Owner decision required | Blocks implementation | Next action |
|---|---|---|---|---|---|---|---|---|
| AG-01 | fixture | fixture | agreed | User | fixture | no | no | Done. |

## Ownership and coordination

- Planned files:
  - `src/actual.py`

## Routing and execution

- Selected mode: sequential-handoff
- Primary executor: Codex for implementation

## Work file activity

| ID | Actor | Role | Task | Files / paths | Operation | Status | Conflict risk | Last update | Next action |
|---|---|---|---|---|---|---|---|---|---|
| WF-01 | Codex | Implementer | fixture | `{target}` | {operation} | {status} | low | 2026-07-09 JST | Continue. |
""",
            encoding="utf-8",
        )

    def write_out_of_scope_only_plan(self, root: Path, name: str, target: str) -> None:
        (root / "plans" / name).write_text(
            f"""# Plan: fixture

## Status

- State: In progress

## Agreement summary

- Blocking unresolved decisions: None
- Matrix status: present

## Agreement matrix

| ID | Topic | Proposal | State | Decision owner | Evidence | Owner decision required | Blocks implementation | Next action |
|---|---|---|---|---|---|---|---|---|
| AG-01 | fixture | fixture | agreed | User | fixture | no | no | Done. |

## Ownership and coordination

- Planned files:
  - `src/actual.py`
- Out of scope:
  - `{target}`

## Routing and execution

- Selected mode: sequential-handoff
- Primary executor: Codex for implementation
- File ownership claims:
  - Codex:
    - `src/actual.py`
- Locked files:
  - All files not listed in planned files.

## Work file activity

| ID | Actor | Role | Task | Files / paths | Operation | Status | Conflict risk | Last update | Next action |
|---|---|---|---|---|---|---|---|---|---|
| WF-01 | Codex | Implementer | fixture | `src/actual.py` | edit | active | low | 2026-07-09 JST | Continue. |
""",
            encoding="utf-8",
        )

    def write_routing_claim_only_plan(self, root: Path, name: str, target: str) -> None:
        (root / "plans" / name).write_text(
            f"""# Plan: fixture

## Status

- State: In progress

## Agreement summary

- Blocking unresolved decisions: None
- Matrix status: present

## Agreement matrix

| ID | Topic | Proposal | State | Decision owner | Evidence | Owner decision required | Blocks implementation | Next action |
|---|---|---|---|---|---|---|---|---|
| AG-01 | fixture | fixture | agreed | User | fixture | no | no | Done. |

## Ownership and coordination

- Planned files:
  - `src/actual.py`
- Out of scope:
  - `src/out-of-scope.py`

## Routing and execution

- Selected mode: sequential-handoff
- Primary executor: Codex for implementation
- File ownership claims:
  - Codex:
    - `{target}`
- Locked files:
  - All files not listed in planned files.

## Work file activity

| ID | Actor | Role | Task | Files / paths | Operation | Status | Conflict risk | Last update | Next action |
|---|---|---|---|---|---|---|---|---|---|
| WF-01 | Codex | Implementer | fixture | `src/actual.py` | edit | active | low | 2026-07-09 JST | Continue. |
""",
            encoding="utf-8",
        )

    def run_guard(self, root: Path, payload: dict, *, mode: str = "enforce") -> tuple[int, str]:
        stderr = io.StringIO()
        with mock.patch.object(guard, "repo_root", return_value=root), mock.patch("sys.stderr", stderr):
            code = guard.handle_claude(payload, mode=mode)
        return code, stderr.getvalue()

    def test_plan_edits_are_allowed_without_covering_plan(self) -> None:
        root = self.make_root()
        code, stderr = self.run_guard(root, self.payload("plans/new-plan.md"))
        self.assertEqual(0, code)
        self.assertEqual("", stderr)

    def test_template_and_readme_plan_docs_require_covering_plan(self) -> None:
        root = self.make_root()
        for target in ("plans/template.md", "plans/README.md"):
            code, stderr = self.run_guard(root, self.payload(target))
            self.assertEqual(2, code)
            self.assertIn("target_not_planned", stderr)

    def test_template_plan_doc_with_executable_covering_plan_allows_edit(self) -> None:
        root = self.make_root()
        self.write_plan(root, "fixture.md", "plans/template.md")
        code, stderr = self.run_guard(root, self.payload("plans/template.md"))
        self.assertEqual(0, code)
        self.assertEqual("", stderr)

    def test_missing_plan_warns_in_warning_only_mode(self) -> None:
        root = self.make_root()
        code, stderr = self.run_guard(root, self.payload("src/example.py"), mode="warning-only")
        self.assertEqual(0, code)
        self.assertIn("target_not_planned", stderr)

    def test_missing_plan_denies_in_enforce_mode(self) -> None:
        root = self.make_root()
        code, stderr = self.run_guard(root, self.payload("src/example.py"))
        self.assertEqual(2, code)
        self.assertIn("target_not_planned", stderr)

    def test_executable_plan_with_explicit_target_allows_edit(self) -> None:
        root = self.make_root()
        self.write_plan(root, "fixture.md", "src/example.py")
        code, stderr = self.run_guard(root, self.payload("src/example.py"))
        self.assertEqual(0, code)
        self.assertEqual("", stderr)

    def test_routing_file_ownership_claim_allows_edit(self) -> None:
        root = self.make_root()
        self.write_routing_claim_only_plan(root, "fixture.md", "src/routing-claim.py")
        code, stderr = self.run_guard(root, self.payload("src/routing-claim.py"))
        self.assertEqual(0, code)
        self.assertEqual("", stderr)

    def test_out_of_scope_target_mention_does_not_allow_edit(self) -> None:
        root = self.make_root()
        self.write_out_of_scope_only_plan(root, "fixture.md", "src/out_of_scope.py")
        code, stderr = self.run_guard(root, self.payload("src/out_of_scope.py"))
        self.assertEqual(2, code)
        self.assertIn("target_not_planned", stderr)

    def test_planned_tmp_absolute_path_allows_edit(self) -> None:
        root = self.make_root()
        scratch = (Path(tempfile.gettempdir()) / "plan-required-planned-scratch.txt").resolve().as_posix()
        self.write_plan(root, "fixture.md", scratch)
        code, stderr = self.run_guard(root, self.payload(scratch))
        self.assertEqual(0, code)
        self.assertEqual("", stderr)

    def test_unplanned_tmp_absolute_path_denies_edit(self) -> None:
        root = self.make_root()
        scratch = (Path(tempfile.gettempdir()) / "plan-required-unplanned-scratch.txt").resolve().as_posix()
        code, stderr = self.run_guard(root, self.payload(scratch))
        self.assertEqual(2, code)
        self.assertIn("target_not_planned", stderr)

    def test_controlled_nonlegacy_process_tmp_root_is_supported(self) -> None:
        root = self.make_root()
        process_tmp_root = Path("/var/tmp").resolve() / f"plan-required-{root.name}"
        target = (process_tmp_root / "planned.txt").as_posix()
        self.write_plan(root, "fixture.md", target)

        with mock.patch.object(guard, "SUPPORTED_TMP_ROOTS", (guard.TMP_ROOT, process_tmp_root)):
            code, stderr = self.run_guard(root, self.payload(target))

        self.assertEqual(0, code)
        self.assertEqual("", stderr)

    def test_non_tmp_external_path_denies_before_plan_scan(self) -> None:
        root = self.make_root()
        target = "/plan-required-unsupported/external-scratch.txt"
        self.write_plan(root, "fixture.md", target)
        code, stderr = self.run_guard(root, self.payload(target))
        self.assertEqual(2, code)
        self.assertIn("invalid_target_path", stderr)
        self.assertIn("other repository-external structured edits are not covered", stderr)

    def test_active_edit_work_file_activity_row_allows_edit(self) -> None:
        root = self.make_root()
        self.write_work_activity_only_plan(root, "fixture.md", "src/work-row.py", operation="edit", status="active")
        code, stderr = self.run_guard(root, self.payload("src/work-row.py"))
        self.assertEqual(0, code)
        self.assertEqual("", stderr)

    def test_done_inspect_work_file_activity_row_does_not_allow_edit(self) -> None:
        root = self.make_root()
        self.write_work_activity_only_plan(root, "fixture.md", "src/inspected_only.py", operation="inspect", status="done")
        code, stderr = self.run_guard(root, self.payload("src/inspected_only.py"))
        self.assertEqual(2, code)
        self.assertIn("target_not_planned", stderr)

    def test_draft_plan_is_not_executable(self) -> None:
        root = self.make_root()
        self.write_plan(root, "fixture.md", "src/example.py", state="Draft")
        code, stderr = self.run_guard(root, self.payload("src/example.py"))
        self.assertEqual(2, code)
        self.assertIn("plan_not_executable", stderr)

    def test_planning_only_plan_is_not_executable(self) -> None:
        root = self.make_root()
        self.write_plan(root, "fixture.md", "src/example.py", selected_mode="planning-only")
        code, stderr = self.run_guard(root, self.payload("src/example.py"))
        self.assertEqual(2, code)
        self.assertIn("plan_not_executable", stderr)

    def test_unresolved_blocking_agreement_is_not_executable(self) -> None:
        root = self.make_root()
        self.write_plan(
            root,
            "fixture.md",
            "src/example.py",
            matrix_row_state="proposed",
            matrix_blocks="yes",
        )
        code, stderr = self.run_guard(root, self.payload("src/example.py"))
        self.assertEqual(2, code)
        self.assertIn("unresolved_blocking_row", stderr)

    def test_unresolved_owner_decision_required_row_is_not_executable(self) -> None:
        root = self.make_root()
        self.write_plan(
            root,
            "fixture.md",
            "src/example.py",
            matrix_row_state="proposed",
            owner_decision_required="yes",
            matrix_blocks="no",
        )
        code, stderr = self.run_guard(root, self.payload("src/example.py"))
        self.assertEqual(2, code)
        self.assertIn("unresolved_owner_decision_required_row", stderr)

    def test_omitted_by_user_matrix_status_is_not_executable(self) -> None:
        root = self.make_root()
        self.write_plan(root, "fixture.md", "src/example.py", matrix_status="omitted-by-user")
        code, stderr = self.run_guard(root, self.payload("src/example.py"))
        self.assertEqual(2, code)
        self.assertIn("omitted-by-user", stderr)

    def test_malformed_agreement_matrix_row_is_not_executable(self) -> None:
        root = self.make_root()
        self.write_plan(root, "fixture.md", "src/example.py")
        plan = root / "plans" / "fixture.md"
        text = plan.read_text(encoding="utf-8")
        plan.write_text(
            text.replace(
                "| AG-01 | fixture | fixture | agreed | User | fixture | no | no | Done. |",
                "| AG-01 | fixture | fixture | proposed |",
            ),
            encoding="utf-8",
        )
        code, stderr = self.run_guard(root, self.payload("src/example.py"))
        self.assertEqual(2, code)
        self.assertIn("malformed_agreement_matrix_row", stderr)

    def test_escaped_pipe_in_agreement_matrix_cell_does_not_shift_columns(self) -> None:
        root = self.make_root()
        self.write_plan(root, "fixture.md", "src/example.py")
        plan = root / "plans" / "fixture.md"
        text = plan.read_text(encoding="utf-8")
        plan.write_text(
            text.replace(
                "| AG-01 | fixture | fixture | agreed | User | fixture | no | no | Done. |",
                "| AG-01 | fixture \\| variant | fixture | proposed | User | fixture | no | yes | Decide. |",
            ),
            encoding="utf-8",
        )
        code, stderr = self.run_guard(root, self.payload("src/example.py"))
        self.assertEqual(2, code)
        self.assertIn("unresolved_blocking_row", stderr)

    def test_extra_agreement_matrix_column_is_malformed(self) -> None:
        root = self.make_root()
        self.write_plan(root, "fixture.md", "src/example.py")
        plan = root / "plans" / "fixture.md"
        text = plan.read_text(encoding="utf-8")
        plan.write_text(
            text.replace(
                "| AG-01 | fixture | fixture | agreed | User | fixture | no | no | Done. |",
                "| AG-01 | fixture | extra | fixture | agreed | User | fixture | no | no | Done. |",
            ),
            encoding="utf-8",
        )
        code, stderr = self.run_guard(root, self.payload("src/example.py"))
        self.assertEqual(2, code)
        self.assertIn("malformed_agreement_matrix_row", stderr)

    def test_ambiguous_executable_plans_are_denied(self) -> None:
        root = self.make_root()
        self.write_plan(root, "one.md", "src/example.py")
        self.write_plan(root, "two.md", "src/example.py")
        code, stderr = self.run_guard(root, self.payload("src/example.py"))
        self.assertEqual(2, code)
        self.assertIn("ambiguous_plan_match", stderr)

    def test_cli_load_hook_input_reports_invalid_json(self) -> None:
        with mock.patch("sys.stdin", io.StringIO("{not-json")):
            payload = guard.load_hook_input()
        self.assertIn("_parse_error", payload)


if __name__ == "__main__":
    unittest.main()
