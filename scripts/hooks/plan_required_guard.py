#!/usr/bin/env python3
"""Claude Code pre-edit guard for the repo plan-required workflow."""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any


EDIT_TOOLS = {"Edit", "Write", "MultiEdit"}
ALLOWED_STATES = {"Planned", "In progress"}
TMP_ROOT = Path("/tmp").resolve()
PROCESS_TMP_ROOT = Path(tempfile.gettempdir()).resolve()
SUPPORTED_TMP_ROOTS = tuple(dict.fromkeys((TMP_ROOT, PROCESS_TMP_ROOT)))
PLAN_SECTION_NAMES = {
    "Status",
    "Agreement summary",
    "Agreement matrix",
    "Ownership and coordination",
    "Routing and execution",
    "Work file activity",
}
POSITIVE_TARGET_FIELDS = {
    "Ownership and coordination": {"Planned files"},
    "Routing and execution": {"File ownership claims"},
}
WORK_ACTIVITY_ACTIVE_STATUSES = {"active", "in progress"}
WORK_ACTIVITY_EDIT_OPERATIONS = {"edit", "write", "implement"}
NEXT_ACTION = "create or update plans/*.md with executable routing and target file ownership before editing this file"
EXTERNAL_NEXT_ACTION = (
    "move the target under the repository, or use an explicitly planned path under the legacy /tmp "
    "or this process's canonical temporary root; other repository-external structured edits are not covered"
)


@dataclass(frozen=True)
class PlanEvaluation:
    rel: str
    covers_target: bool
    executable: bool
    reason_code: str | None
    details: dict[str, Any]


def load_hook_input() -> dict[str, Any]:
    raw = sys.stdin.read()
    if not raw.strip():
        return {}
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        return {"_parse_error": str(exc)}
    return payload if isinstance(payload, dict) else {"_parse_error": "hook input must be a JSON object"}


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def emit(kind: str, reason_code: str, details: dict[str, Any]) -> int:
    prefix = "plan-required guard denied edit" if kind == "deny" else "plan-required guard warning"
    print(f"{prefix}: {reason_code}", file=sys.stderr)
    print(json.dumps({"reason_code": reason_code, **details}, sort_keys=True), file=sys.stderr)
    return 2 if kind == "deny" else 0


def resolve_target(root: Path, file_path: str) -> tuple[str | None, str | None]:
    raw = Path(file_path).expanduser()
    candidate = raw if raw.is_absolute() else root / raw
    try:
        resolved = candidate.resolve()
        rel = resolved.relative_to(root)
    except OSError:
        return None, "invalid_target_path"
    except ValueError:
        if not any(_is_relative_to(resolved, temp_root) for temp_root in SUPPORTED_TMP_ROOTS):
            return None, "invalid_target_path"
        return resolved.as_posix(), None
    if rel.as_posix() in {"", "."}:
        return None, "invalid_target_path"
    return rel.as_posix(), None


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def is_plan_path(rel: str) -> bool:
    path = Path(rel)
    return (
        len(path.parts) == 2
        and path.parts[0] == "plans"
        and path.suffix == ".md"
        and path.name not in {"README.md", "template.md"}
    )


def extract_targets(payload: dict[str, Any]) -> tuple[list[str], str | None]:
    if payload.get("_parse_error"):
        return [], "invalid_hook_input"
    if payload.get("hook_event_name") != "PreToolUse":
        return [], None
    if payload.get("tool_name") not in EDIT_TOOLS:
        return [], None
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return [], "invalid_hook_input"
    file_path = tool_input.get("file_path")
    if isinstance(file_path, str) and file_path.strip():
        return [file_path], None
    return [], "invalid_hook_input"


def split_sections(text: str) -> dict[str, str]:
    sections: dict[str, list[str]] = {}
    current = ""
    sections[current] = []
    for line in text.splitlines():
        match = re.match(r"^##\s+(.+?)\s*$", line)
        if match:
            current = match.group(1).strip()
            sections.setdefault(current, [])
            continue
        sections.setdefault(current, []).append(line)
    return {name: "\n".join(lines) for name, lines in sections.items()}


def field_value(sections: dict[str, str], section: str, label: str) -> str | None:
    pattern = re.compile(rf"(?im)^\s*[-*]?\s*{re.escape(label)}\s*:\s*(.*?)\s*$")
    match = pattern.search(sections.get(section, ""))
    return match.group(1).strip() if match else None


def target_is_referenced(sections: dict[str, str], target_rel: str) -> bool:
    needle = f"`{target_rel}`"
    for section_name, labels in POSITIVE_TARGET_FIELDS.items():
        for label in labels:
            if field_block_contains(sections.get(section_name, ""), label, needle):
                return True
    return target_is_active_work_file(sections.get("Work file activity", ""), needle)


def field_block_contains(body: str, label: str, needle: str) -> bool:
    pattern = re.compile(
        rf"(?ims)^-\s*{re.escape(label)}\s*:\s*(.*?)(?=^-\s*[^:\n]{{1,100}}\s*:|\Z)"
    )
    match = pattern.search(body)
    return bool(match and needle in match.group(1))


def target_is_active_work_file(body: str, needle: str) -> bool:
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip().lower() for cell in split_markdown_table_row(stripped)]
        if cells and cells[0] in {"id", "---"}:
            continue
        if cells and all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells):
            continue
        if len(cells) < 8:
            continue
        operation = cells[5]
        status = cells[6]
        if needle.lower() in cells[4] and status in WORK_ACTIVITY_ACTIVE_STATUSES:
            if any(token in operation for token in WORK_ACTIVITY_EDIT_OPERATIONS):
                return True
    return False


def split_markdown_table_row(row: str) -> list[str]:
    stripped = row.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]

    cells: list[str] = []
    current: list[str] = []
    escaped = False
    for char in stripped:
        if escaped:
            if char == "|":
                current.append("|")
            else:
                current.append("\\")
                current.append(char)
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if char == "|":
            cells.append("".join(current).strip())
            current = []
            continue
        current.append(char)
    if escaped:
        current.append("\\")
    cells.append("".join(current).strip())
    return cells


def target_is_locked(sections: dict[str, str], target_rel: str) -> bool:
    routing = sections.get("Routing and execution", "")
    ownership = sections.get("Ownership and coordination", "")
    for body in (routing, ownership):
        match = re.search(r"(?ims)^\s*-\s*Locked files\s*:\s*(.*?)(?=^\s*-\s*[A-Z][^:\n]{1,80}\s*:|\Z)", body)
        if match and f"`{target_rel}`" in match.group(1):
            return True
    return False


def unresolved_agreement_issue(matrix: str) -> str | None:
    for line in matrix.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip().lower() for cell in split_markdown_table_row(stripped)]
        if cells and cells[0] == "id":
            continue
        if cells and all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells):
            continue
        if len(cells) != 9:
            return "malformed_agreement_matrix_row"
        state = cells[3]
        owner_decision_required = cells[6]
        blocks = cells[7]
        if blocks == "yes" and state not in {"agreed", "rejected", "superseded"}:
            return "unresolved_blocking_row"
        if owner_decision_required == "yes" and state not in {"agreed", "rejected", "superseded"}:
            return "unresolved_owner_decision_required_row"
    return None


def evaluate_plan(plan: Path, root: Path, target_rel: str) -> PlanEvaluation:
    rel = plan.relative_to(root).as_posix()
    try:
        text = plan.read_text(encoding="utf-8")
    except OSError as exc:
        return PlanEvaluation(rel, False, False, "plan_scan_failed", {"error": str(exc)})

    sections = split_sections(text)
    relevant_sections = {name: sections.get(name, "") for name in PLAN_SECTION_NAMES}
    covers = target_is_referenced(relevant_sections, target_rel)
    if not covers:
        return PlanEvaluation(rel, False, False, None, {})

    state = field_value(relevant_sections, "Status", "State")
    if state not in ALLOWED_STATES:
        return PlanEvaluation(rel, True, False, "plan_not_executable", {"state": state})

    mode = field_value(relevant_sections, "Routing and execution", "Selected mode")
    if not mode or mode == "planning-only":
        return PlanEvaluation(rel, True, False, "plan_not_executable", {"selected_mode": mode})

    primary_executor = field_value(relevant_sections, "Routing and execution", "Primary executor")
    if not primary_executor or primary_executor.lower() in {"none", "blank", "undecided", "unknown"}:
        return PlanEvaluation(rel, True, False, "plan_not_executable", {"primary_executor": primary_executor})

    blocking = field_value(relevant_sections, "Agreement summary", "Blocking unresolved decisions")
    if blocking != "None":
        return PlanEvaluation(rel, True, False, "plan_not_executable", {"blocking_unresolved_decisions": blocking})

    matrix_status = field_value(relevant_sections, "Agreement summary", "Matrix status")
    if matrix_status in {"needs-update", "not-yet-backfilled", "omitted-by-user"}:
        return PlanEvaluation(rel, True, False, "plan_not_executable", {"matrix_status": matrix_status})

    agreement_issue = unresolved_agreement_issue(relevant_sections.get("Agreement matrix", ""))
    if agreement_issue:
        return PlanEvaluation(rel, True, False, "plan_not_executable", {"agreement_matrix": agreement_issue})

    if target_is_locked(relevant_sections, target_rel):
        return PlanEvaluation(rel, True, False, "target_locked", {"target": target_rel})

    return PlanEvaluation(rel, True, True, None, {})


def scan_plans(root: Path, target_rel: str) -> tuple[list[PlanEvaluation], str | None, str | None]:
    plans_dir = root / "plans"
    if not plans_dir.is_dir():
        return [], "plan_required_missing", None
    evaluations: list[PlanEvaluation] = []
    for plan in sorted(plans_dir.glob("*.md")):
        if plan.name in {"README.md", "template.md"}:
            continue
        evaluation = evaluate_plan(plan, root, target_rel)
        if evaluation.covers_target:
            evaluations.append(evaluation)
    if not evaluations:
        return [], "target_not_planned", None
    executable = [evaluation for evaluation in evaluations if evaluation.executable]
    if len(executable) > 1:
        return evaluations, "ambiguous_plan_match", None
    if not executable:
        reason = evaluations[0].reason_code or "plan_not_executable"
        return evaluations, reason, None
    return evaluations, None, executable[0].rel


def handle_claude(payload: dict[str, Any], *, mode: str) -> int:
    targets, input_error = extract_targets(payload)
    if input_error:
        return emit("deny" if mode == "enforce" else "warn", input_error, {"next_action": NEXT_ACTION})
    if not targets:
        return 0

    root = repo_root()
    for raw_target in targets:
        target_rel, target_error = resolve_target(root, raw_target)
        if target_error or target_rel is None:
            next_action = EXTERNAL_NEXT_ACTION if target_error == "invalid_target_path" else NEXT_ACTION
            return emit(
                "deny" if mode == "enforce" else "warn",
                target_error or "invalid_target_path",
                {"target": raw_target, "next_action": next_action},
            )
        if is_plan_path(target_rel):
            continue
        evaluations, reason, selected_plan = scan_plans(root, target_rel)
        if reason:
            return emit(
                "deny" if mode == "enforce" else "warn",
                reason,
                {
                    "target": target_rel,
                    "matched_plans": [evaluation.rel for evaluation in evaluations],
                    "plan_details": {evaluation.rel: evaluation.details for evaluation in evaluations if evaluation.details},
                    "next_action": NEXT_ACTION,
                },
            )
        if not selected_plan:
            return emit(
                "deny" if mode == "enforce" else "warn",
                "plan_required_missing",
                {"target": target_rel, "next_action": NEXT_ACTION},
            )
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Require executable plans before Claude Code file edits.")
    parser.add_argument("--mode", choices=("warning-only", "enforce"), default="warning-only")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    return handle_claude(load_hook_input(), mode=args.mode)


if __name__ == "__main__":
    raise SystemExit(main())
