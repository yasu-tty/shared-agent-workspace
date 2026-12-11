from __future__ import annotations

import importlib.util
import io
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/check_plan_consistency.py"
SPEC = importlib.util.spec_from_file_location("check_plan_consistency", SCRIPT)
assert SPEC and SPEC.loader
checker = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = checker
SPEC.loader.exec_module(checker)
TEMPLATE = (ROOT / "plans/template.md").read_text(encoding="utf-8")


def plan(state: str = "Draft") -> str:
    text = TEMPLATE.replace("- State: Draft", f"- State: {state}")
    text = text.replace("- Remaining work:\n", "- Remaining work: review\n")
    text = text.replace("| AG-01 |  |  | proposed | User / human maintainer |  | yes | yes |  |",
                        "| AG-01 | 日本語 | design | proposed | User | input | yes | yes | decide |")
    if state == "Completed":
        text = text.replace("- Completed:\n", "- Completed: 2026-09-20\n")
        text = text.replace("- Result:\n", "- Result: delivered\n")
        text = text.replace("- Remaining work: review", "- Remaining work: None")
    return text


def replace_section(text: str, name: str, body: str) -> str:
    before, rest = text.split(f"## {name}\n", 1)
    _, separator, after = rest.partition("\n## ")
    return before + f"## {name}\n" + body + (separator + after if separator else "")


class ContentTests(unittest.TestCase):
    def warnings(self, text: str) -> list:
        return [d for d in checker.check_text(text) if d.level == "WARN"]

    def test_normal_states_and_empty_review_table(self) -> None:
        for state in checker.STATES:
            with self.subTest(state=state):
                self.assertEqual([], self.warnings(plan(state)))

    def test_schema_and_template_contract(self) -> None:
        import re
        specification = (ROOT / ".agents/PLANS.md").read_text(encoding="utf-8")
        names = re.findall(r"^### \d+\. (.+)$", specification, re.M)
        self.assertEqual(list(checker.REQUIRED_SECTIONS), names)
        sections, issues = checker.split_sections(TEMPLATE)
        self.assertEqual([], issues)
        self.assertTrue(set(names) <= set(sections))
        instance = checker.Checker(TEMPLATE)
        for name, columns in checker.TABLE_COLUMNS.items():
            with self.subTest(table=name):
                rows = instance.table(name)
                self.assertIsNotNone(rows)
                # The canonical spec's example table must have the same columns.
                self.assertIn("| " + " | ".join(columns) + " |", specification)
                if name == "Review findings":
                    self.assertEqual([], rows)
        self.assertFalse(instance.diagnostics)
        for heading, expected in (("State values", checker.STATES),
                                  ("Matrix status values", checker.MATRIX_STATUSES),
                                  ("Agreement row state values", checker.ROW_STATES)):
            body = specification.split(f"## {heading}\n", 1)[1].split("\n## ", 1)[0]
            table_lines = [line for line in body.splitlines() if line.startswith("|")]
            values = {line.split("|")[1].strip() for line in table_lines[2:]}
            self.assertEqual(expected, values)

    def test_every_missing_heading(self) -> None:
        for name in checker.REQUIRED_SECTIONS:
            with self.subTest(name=name):
                text = plan().replace(f"## {name}\n", "## Renamed\n")
                self.assertTrue(any(d.code == "PC-01" and name in d.message for d in self.warnings(text)))

    def test_each_missing_table_column(self) -> None:
        for name, columns in checker.TABLE_COLUMNS.items():
            for column in columns:
                with self.subTest(table=name, column=column):
                    text = plan()
                    header = "| " + " | ".join(columns) + " |"
                    altered = "| " + " | ".join("Other" if c == column else c for c in columns) + " |"
                    self.assertTrue(any(d.code == "PC-02" and column in d.message
                                        for d in self.warnings(text.replace(header, altered))))

    def test_duplicate_and_malformed_tables(self) -> None:
        text = plan()
        variants = [
            text.replace("| Topic |", "| ID |"),
            text.replace("|---|---|---|---|---|---|---|---|---|", "|--|--|"),
            text.replace("| decide |", "| decide | extra |"),
            text.replace("| Topic |", "| |"),
        ]
        for variant in variants:
            with self.subTest(variant=variant):
                diagnostics = checker.check_text(variant)
                self.assertTrue(any(d.level == "WARN" and d.code == "PC-02" for d in diagnostics))
                self.assertTrue(any(d.level == "SKIP" and d.code == "PC-04" for d in diagnostics))

    def test_added_reordered_columns_and_escaped_pipe(self) -> None:
        body = r"""
| State | Extra | ID | Topic | Proposal | Decision owner | Evidence | Owner decision required | Blocks implementation | Next action |
|---|---|---|---|---|---|---|---|---|---|
| proposed | value | AG-01 | two\|parts | proposal | User | input | yes | yes | decide |
"""
        self.assertEqual([], self.warnings(replace_section(plan(), "Agreement matrix", body)))

    def test_code_fences_history_and_nested_notes_are_not_current_fields(self) -> None:
        for marker in ("```", "~~~~"):
            example = f"\n{marker}md\n## Status\n- State: Invalid\n| broken |\n{marker}\n"
            text = plan().replace("## Status\n", example + "\n## Status\n", 1)
            text += "\n- State: Completed\n"  # Progress log, not Status.
            text = text.replace("- Notes:\n", "- Notes:\n  - State: Completed\n")
            with self.subTest(marker=marker):
                self.assertEqual([], self.warnings(text))

    def test_unclosed_fence_and_duplicate_section_skip(self) -> None:
        self.assertTrue(any(d.code == "PC-01" for d in self.warnings(plan() + "\n```\n")))
        diagnostics = checker.check_text(plan() + "\n## Status\n- State: Completed\n")
        self.assertTrue(any(d.code == "PC-01" and d.level == "WARN" for d in diagnostics))
        self.assertTrue(any(d.code == "PC-03" and d.level == "SKIP" for d in diagnostics))

    def test_state_missing_unknown_duplicate_with_correct_line(self) -> None:
        text = plan()
        line = text.splitlines().index("- State: Draft") + 1
        for replacement in ("", "- State: Unknown", "- State:", "- State: Draft\n- State: Completed"):
            diagnostics = checker.check_text(text.replace("- State: Draft", replacement))
            self.assertTrue(any(d.code == "PC-03" and d.level == "WARN" for d in diagnostics))
            self.assertTrue(any(d.code == "PC-03" and d.level == "SKIP" for d in diagnostics))
            if replacement:
                self.assertTrue(any(d.line == line for d in diagnostics))

    def test_completed_required_values_and_remaining_work(self) -> None:
        text = plan("Completed")
        for label, value in (("Completed", "2026-09-20"), ("Result", "delivered"), ("Remaining work", "None")):
            for replacement in (f"- {label}:", ""):
                with self.subTest(label=label, replacement=replacement):
                    altered = text.replace(f"- {label}: {value}", replacement)
                    self.assertTrue(any(d.code == "PC-03" for d in self.warnings(altered)))
        self.assertTrue(self.warnings(text.replace("- Remaining work: None", "- Remaining work: review")))
        self.assertTrue(self.warnings(text.replace("- Result: delivered", "- Result: None")))

    def test_implementation_complete_needs_remaining_work(self) -> None:
        for value in ("", "None", "None."):
            self.assertTrue(self.warnings(plan("Implementation complete").replace("- Remaining work: review", f"- Remaining work: {value}")))

    def test_none_prefix_with_prose_is_not_automatically_closed(self) -> None:
        for value in ("None for this local completion boundary.", "None, but review remains."):
            text = plan("Completed").replace("- Remaining work: None", f"- Remaining work: {value}")
            self.assertTrue(any(d.code == "PC-03" for d in self.warnings(text)))

    def test_nested_fields_crlf_and_none_period(self) -> None:
        text = plan("Completed").replace("- State: Completed", "- State:\n  - Completed")
        text = text.replace("- Result: delivered", "- Result:\n  - 日本語の結果")
        text = text.replace("- Completed: 2026-09-20", "- Completed:\n  - 2026-09-20")
        text = text.replace("- Remaining work: None", "- Remaining work:\n  - None.")
        text = text.replace("- Blocking unresolved decisions: AG-01", "- Blocking unresolved decisions:\n  - `AG-01`")
        self.assertEqual([], self.warnings(text.replace("\n", "\r\n")))

    def test_blocker_sets_not_presence_are_checked(self) -> None:
        self.assertEqual([], self.warnings(plan()))
        for value in ("None", "AG-02", "", "AG-01 (pending)"):
            text = plan().replace("- Blocking unresolved decisions: AG-01", f"- Blocking unresolved decisions: {value}")
            self.assertTrue(any(d.code == "PC-04" for d in self.warnings(text)))
        text = plan().replace("| proposed |", "| agreed |").replace("- Blocking unresolved decisions: AG-01", "- Blocking unresolved decisions: None.")
        self.assertEqual([], self.warnings(text))

    def test_multiple_blockers_and_duplicate_ids(self) -> None:
        row = "| AG-01 | 日本語 | design | proposed | User | input | yes | yes | decide |"
        text = plan().replace(row, row + "\n" + row.replace("AG-01", "AG-02"))
        text = text.replace("- Blocking unresolved decisions: AG-01",
                            "- Blocking unresolved decisions:\n  - AG-02\n  - AG-01")
        self.assertEqual([], self.warnings(text))
        duplicate = plan().replace(row, row + "\n" + row)
        self.assertTrue(any(d.code == "PC-04" for d in self.warnings(duplicate)))

    def test_blocker_prose_explains_expected_format_without_narrowing_ids(self) -> None:
        text = plan().replace("- Blocking unresolved decisions: AG-01",
                              "- Blocking unresolved decisions: Awaiting owner decision")
        self.assertTrue(any(d.code == "PC-04" and "use matrix IDs or None, not prose" in d.message
                            for d in self.warnings(text)))
        # The spec does not constrain every valid ID to AG-<number>.
        self.assertEqual([], self.warnings(plan().replace("AG-01", "custom_decision")))

    def test_ambiguous_fields_do_not_fall_back_to_one_value(self) -> None:
        for name in ("Matrix status", "Blocking unresolved decisions"):
            text = plan().replace(f"- {name}:", f"- {name}: invalid\n- {name}:", 1)
            diagnostics = checker.check_text(text)
            self.assertTrue(any(d.code == "PC-04" and d.level == "WARN" for d in diagnostics))
            self.assertTrue(any(d.code == "PC-04" and d.level == "SKIP" for d in diagnostics))

    def test_invalid_matrix_rows_do_not_silently_match(self) -> None:
        for old, new in (("| proposed |", "| pending |"), ("| yes | yes |", "| yes | maybe |"), ("| AG-01 |", "| |")):
            diagnostics = checker.check_text(plan().replace(old, new))
            self.assertTrue(any(d.code == "PC-04" and d.level == "WARN" for d in diagnostics))
            self.assertTrue(any(d.code == "PC-04" and d.level == "SKIP" for d in diagnostics))

    def test_matrix_status_exceptions_and_unknown(self) -> None:
        text = plan().replace("- Matrix status: present", "- Matrix status: omitted-by-user")
        text = text.replace("## Agreement matrix\n", "## Omitted matrix\n")
        self.assertEqual([], self.warnings(text))
        self.assertTrue(any(d.level == "SKIP" for d in checker.check_text(text)))
        for status in ("needs-update", "not-yet-backfilled"):
            diagnostics = checker.check_text(plan().replace("- Matrix status: present", f"- Matrix status: {status}"))
            self.assertTrue(any(d.level == "INFO" for d in diagnostics))
            self.assertTrue(any(d.level == "SKIP" and d.code == "PC-04" for d in diagnostics))
        self.assertTrue(self.warnings(plan().replace("- Matrix status: present", "- Matrix status: unknown")))

    def test_no_sensitive_body_in_diagnostics_and_open_questions(self) -> None:
        text = plan().replace("- State: Draft", "- State: PRIVATE_VALUE") + "\n## Open questions\n"
        diagnostics = checker.check_text(text)
        self.assertNotIn("PRIVATE_VALUE", repr(diagnostics))
        self.assertTrue(any("Open questions" in d.message for d in diagnostics))


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / "plans").mkdir()
        (self.root / "scripts").mkdir()
        self.script = self.root / "scripts/check_plan_consistency.py"
        shutil.copyfile(SCRIPT, self.script)
        (self.root / "plans/good.md").write_text(plan(), encoding="utf-8")
        (self.root / "plans/warn.md").write_text(plan().replace("## Review findings", "## Old review"), encoding="utf-8")
        (self.root / "plans/bad.md").write_bytes(b"\xffPRIVATE_VALUE")

    def run_cli(self, *arguments: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-B", str(self.script), *arguments], cwd=self.root,
                              capture_output=True, text=True, check=False)

    def snapshot(self) -> dict:
        return {p.relative_to(self.root).as_posix():
                (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                for p in [self.root, *self.root.rglob("*")]}

    def test_success_warning_and_error_are_read_only(self) -> None:
        for filename, code in (("good.md", 0), ("warn.md", 0), ("bad.md", 2), ("missing.md", 2)):
            with self.subTest(filename=filename):
                before = self.snapshot()
                result = self.run_cli(f"plans/{filename}")
                self.assertEqual(code, result.returncode, result.stderr)
                self.assertEqual(before, self.snapshot())
                self.assertIn("Advisory only:", result.stdout)
                self.assertNotIn("PRIVATE_VALUE", result.stdout + result.stderr)
                if filename == "warn.md":
                    self.assertIn("WARN PC-01", result.stdout)
                if filename == "good.md":
                    self.assertIn("warnings=0 skipped=0", result.stdout)

    def test_usage_multiple_targets_and_stable_output(self) -> None:
        self.assertEqual(2, self.run_cli().returncode)
        result = self.run_cli("plans/good.md", "plans/bad.md", "plans/warn.md")
        self.assertEqual(2, result.returncode)
        self.assertIn("checked=2", result.stdout)
        self.assertIn("input_errors=1", result.stdout)
        self.assertIn("WARN PC-01", result.stdout)
        self.assertEqual(result.stdout, self.run_cli("plans/good.md", "plans/bad.md", "plans/warn.md").stdout)

    def test_checker_failure_is_not_success_or_body_disclosure(self) -> None:
        output = io.StringIO()
        with mock.patch.object(checker, "read_target", return_value=("plans/good.md", plan())), \
                mock.patch.object(checker, "check_text", side_effect=RuntimeError("PRIVATE_VALUE")), \
                mock.patch("sys.stdout", output):
            code = checker.main(["plans/good.md"])
        self.assertEqual(2, code)
        self.assertIn("ERROR CHECK", output.getvalue())
        self.assertIn("checked=0", output.getvalue())
        self.assertIn("execution_errors=1", output.getvalue())
        self.assertNotIn("PRIVATE_VALUE", output.getvalue())

    def test_paths_symlinks_and_reserved_names(self) -> None:
        (self.root / "plans/link.md").symlink_to(self.root / "plans/good.md")
        (self.root / "plans/directory.md").mkdir()
        for name in ("template.md", "README.md"):
            (self.root / "plans" / name).write_text(plan(), encoding="utf-8")
        for argument in ("plans/link.md", "plans/directory.md", "plans/template.md", "plans/README.md",
                         "../outside.md", "plans/../plans/good.md", str(self.root.parent / "outside.md")):
            with self.subTest(argument=argument):
                self.assertEqual(2, self.run_cli(argument).returncode)
        self.assertEqual(0, self.run_cli(str(self.root / "plans/good.md")).returncode)
        (self.root / "plans").rename(self.root / "saved-plans")
        (self.root / "plans").symlink_to(self.root / "saved-plans", target_is_directory=True)
        self.assertEqual(2, self.run_cli("plans/good.md").returncode)


if __name__ == "__main__":
    unittest.main()
