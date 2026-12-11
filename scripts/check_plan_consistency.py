#!/usr/bin/env python3
"""Read-only, explicit-target PLAN diagnostics; never an approval/edit gate."""
from __future__ import annotations

import argparse
import re
from dataclasses import dataclass
from pathlib import Path


# These describe .agents/PLANS.md, not a second configurable policy source.
# Contract tests make changes to the canonical spec/template visible.
REQUIRED_SECTIONS = (
    "Summary", "Status", "Agreement summary", "Agreement matrix", "Decision log",
    "Scope", "Ownership and coordination", "Routing and execution",
    "Work file activity", "Review findings", "Discovery", "Proposed changes",
    "Collaboration split", "Risks and mitigations", "Work breakdown",
    "Validation", "Progress log",
)
TABLE_COLUMNS = {
    "Agreement matrix": (
        "ID", "Topic", "Proposal", "State", "Decision owner", "Evidence",
        "Owner decision required", "Blocks implementation", "Next action",
    ),
    "Decision log": (
        "Date", "Decision", "Decided by", "Evidence", "Applies to", "Matrix ID",
        "Replaces / supersedes", "Notes",
    ),
    "Work file activity": (
        "ID", "Actor", "Role", "Task", "Files / paths", "Operation", "Status",
        "Conflict risk", "Last update", "Next action",
    ),
    "Review findings": (
        "ID", "Reviewer / source", "Finding", "Decision / status",
        "Required action or rationale", "Owner / next actor",
        "Target files / paths", "Validation / handoff result",
    ),
}
STATES = {
    "Draft", "Planned", "In progress", "Blocked", "Implementation complete",
    "Completed", "Superseded", "Cancelled",
}
MATRIX_STATUSES = {"present", "omitted-by-user", "needs-update", "not-yet-backfilled"}
ROW_STATES = {"proposed", "agreed", "rejected", "blocked", "superseded"}
DISCLAIMER = (
    "Advisory only: zero warnings do not establish approval, executable scope, "
    "or semantic completion. See .agents/PLANS.md and human review."
)


@dataclass(frozen=True)
class Diagnostic:
    level: str
    code: str
    line: int
    message: str


@dataclass
class Section:
    line: int
    lines: list[tuple[int, str]]


def split_sections(text: str) -> tuple[dict[str, list[Section]], list[Diagnostic]]:
    """Keep physical line numbers and duplicates; hide fenced examples."""
    sections: dict[str, list[Section]] = {}
    diagnostics: list[Diagnostic] = []
    current = None
    fence = ""
    fence_line = 1
    for number, line in enumerate(text.splitlines(), 1):
        if fence:
            if re.fullmatch(r" {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}\s*", line):
                fence = ""
            continue
        opening = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if opening and not (opening[1][0] == "`" and "`" in opening[2]):
            fence, fence_line = opening[1], number
            continue
        heading = re.match(r"^ {0,3}##[ \t]+(.+?)[ \t]*$", line)
        if heading:
            name = re.sub(r"[ \t]+#+$", "", heading[1]).strip()
            current = Section(number, [])
            sections.setdefault(name, []).append(current)
        elif re.match(r"^ {0,3}#[ \t]+", line):
            current = None
        elif current is not None:
            current.lines.append((number, line))
    if fence:
        diagnostics.append(Diagnostic("WARN", "PC-01", fence_line, "Unclosed code fence; check document boundaries."))
    return sections, diagnostics


def table_cells(line: str) -> list[str]:
    """Pipe-table cells; escaped pipes do not delimit cells."""
    cells, current = [], []
    escaped = False
    for char in line.strip():
        if escaped:
            current.extend([char] if char == "|" else ["\\", char])
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == "|":
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    if escaped:
        current.append("\\")
    cells.append("".join(current).strip())
    if line.strip().startswith("|"):
        cells.pop(0)
    if len(cells) > 1 and cells[-1] == "" and line.strip().endswith("|"):
        cells.pop()
    return cells


def is_none(value: str) -> bool:
    return value.strip() in {"None", "None."}


class Checker:
    def __init__(self, text: str):
        self.sections, self.diagnostics = split_sections(text)

    def report(self, code: str, line: int, message: str, level: str = "WARN") -> None:
        self.diagnostics.append(Diagnostic(level, code, line, message))

    def section(self, name: str) -> Section | None:
        matches = self.sections.get(name, [])
        return matches[0] if len(matches) == 1 else None

    def field(self, section: Section, label: str, code: str) -> tuple[int, str] | None:
        matches = []
        # Only top-level template fields count; a nested Notes/Example is not State.
        for index, (number, line) in enumerate(section.lines):
            match = re.fullmatch(r"[-*] " + re.escape(label) + r":[ \t]*(.*)", line)
            if not match:
                continue
            parts = [match[1].strip()]
            for _, following in section.lines[index + 1:]:
                if not following.strip():
                    continue
                if not following.startswith((" ", "\t")):
                    break
                parts.append(re.sub(r"^\s*[-*]\s+", "", following).strip())
            matches.append((number, "\n".join(p for p in parts if p)))
        if len(matches) != 1:
            self.report(code, matches[0][0] if matches else section.line,
                        f"Missing or duplicate field: {label}; inspect this section.")
            return None
        return matches[0]

    def table(self, name: str) -> list[tuple[int, dict[str, str]]] | None:
        section = self.section(name)
        if section is None:
            self.report("PC-02", 1, f"{name}: table check unavailable (section missing/duplicate).", "SKIP")
            return None
        blocks: list[list[tuple[int, str]]] = []
        in_block = False
        for number, line in section.lines:
            if line.lstrip().startswith("|"):
                if not in_block:
                    blocks.append([])
                blocks[-1].append((number, line))
                in_block = True
            else:
                in_block = False
        if len(blocks) != 1 or len(blocks[0]) < 2:
            self.report("PC-02", section.line, f"{name}: expected one header/delimiter pipe table.")
            return None
        block = blocks[0]
        header, delimiter = table_cells(block[0][1]), table_cells(block[1][1])
        valid = True
        if len(set(header)) != len(header) or any(not cell for cell in header):
            self.report("PC-02", block[0][0], f"{name}: duplicate or empty column name.")
            valid = False
        for column in TABLE_COLUMNS[name]:
            if column not in header:
                self.report("PC-02", block[0][0], f"{name}: missing column: {column}.")
                valid = False
        if len(delimiter) != len(header) or not all(re.fullmatch(r":?-{3,}:?", c) for c in delimiter):
            self.report("PC-02", block[1][0], f"{name}: malformed table delimiter.")
            valid = False
        rows = []
        for number, line in block[2:]:
            cells = table_cells(line)
            if len(cells) != len(header):
                self.report("PC-02", number, f"{name}: row width differs from header; check escaped pipes.")
                valid = False
            else:
                rows.append((number, dict(zip(header, cells))))
        return rows if valid else None

    def check_status(self) -> None:
        section = self.section("Status")
        if section is None:
            self.report("PC-03", 1, "State checks unavailable (Status missing/duplicate).", "SKIP")
            return
        field = self.field(section, "State", "PC-03")
        if field is None or field[1] not in STATES:
            if field is not None:
                self.report("PC-03", field[0], "Empty/unknown State; use .agents/PLANS.md State values.")
            self.report("PC-03", section.line, "State-dependent checks unavailable.", "SKIP")
            return
        state = field[1]
        if state in {"Completed", "Superseded", "Cancelled"}:
            self.report("HISTORY", section.line,
                        "Explicit historical-plan diagnostic only; no automatic backfill requirement.", "INFO")
        if state not in {"Completed", "Implementation complete"}:
            return
        labels = ("Completed", "Result", "Remaining work") if state == "Completed" else ("Remaining work",)
        for label in labels:
            value = self.field(section, label, "PC-03")
            if value is None:
                self.report("PC-03", section.line, f"{label} value check unavailable.", "SKIP")
            elif not value[1] or (label != "Remaining work" and is_none(value[1])):
                self.report("PC-03", value[0], f"{label} must contain a value for this State.")
            elif label == "Remaining work":
                if state == "Completed" and not is_none(value[1]):
                    self.report("PC-03", value[0], "Completed requires Remaining work: None; confirm closure.")
                elif state == "Implementation complete" and is_none(value[1]):
                    self.report("PC-03", value[0], "Describe remaining review/validation/commit work for Implementation complete.")

    def check_blockers(self, summary: Section | None, matrix_status: str | None,
                       rows: list[tuple[int, dict[str, str]]] | None) -> None:
        if summary is None or matrix_status != "present" or rows is None:
            self.report("PC-04", summary.line if summary else 1,
                        "Blocking-ID comparison unavailable; inspect matrix status/structure/evidence manually.", "SKIP")
            return
        value = self.field(summary, "Blocking unresolved decisions", "PC-04")
        expected, seen = set(), set()
        valid = value is not None
        for number, row in rows:
            row_id = row["ID"]
            if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", row_id) or row_id in seen
                    or row["State"] not in ROW_STATES or row["Blocks implementation"] not in {"yes", "no"}):
                self.report("PC-04", number, "Invalid/duplicate matrix ID, row State, or Blocks implementation value.")
                valid = False
            seen.add(row_id)
            if row["State"] in {"proposed", "blocked"} and row["Blocks implementation"] == "yes":
                expected.add(row_id)
        actual: set[str] = set()
        if value is not None and not is_none(value[1]):
            tokens = re.split(r"[\s,、]+", value[1].replace("`", "").strip())
            if not all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", t) for t in tokens):
                self.report("PC-04", value[0], "Use an ID list or None for Blocking unresolved decisions.")
                valid = False
            actual = set(tokens)
        if not valid:
            self.report("PC-04", summary.line, "Blocking-ID comparison unavailable (invalid fields/rows).", "SKIP")
        elif actual != expected:
            self.report("PC-04", value[0], "Blocking IDs differ between summary and unresolved blocking matrix rows; use matrix IDs or None, not prose.")

    def run(self) -> list[Diagnostic]:
        summary = self.section("Agreement summary")
        field = self.field(summary, "Matrix status", "PC-04") if summary else None
        matrix_status = field[1] if field else None
        if field and matrix_status not in MATRIX_STATUSES:
            self.report("PC-04", field[0], "Empty/unknown Matrix status; see .agents/PLANS.md.")
        elif field and matrix_status != "present":
            self.report("PC-04", field[0], "Matrix omitted/stale/not backfilled; human evidence/migration review required.", "INFO")
        for name in REQUIRED_SECTIONS:
            count = len(self.sections.get(name, []))
            if count == 0 and not (name == "Agreement matrix" and matrix_status == "omitted-by-user"):
                self.report("PC-01", 1, f"Missing required section: {name}.")
            elif count > 1:
                self.report("PC-01", self.sections[name][1].line, f"Duplicate required section: {name}.")
        for section in self.sections.get("Open questions", []):
            self.report("PC-01", section.line, "Use Agreement matrix instead of Open questions.")
        tables = {}
        for name in TABLE_COLUMNS:
            if name == "Agreement matrix" and matrix_status == "omitted-by-user":
                continue
            tables[name] = self.table(name)
        self.check_status()
        self.check_blockers(summary, matrix_status, tables.get("Agreement matrix"))
        return sorted(self.diagnostics, key=lambda d: (d.line, d.code, d.level, d.message))


def check_text(text: str) -> list[Diagnostic]:
    return Checker(text).run()


def read_target(root: Path, argument: str) -> tuple[str, str]:
    path = Path(argument)
    # Avoid resolving first: that would conceal symlink components or '..'.
    candidate = path if path.is_absolute() else root / path
    relative = candidate.relative_to(root)
    if (len(relative.parts) != 2 or relative.parts[0] != "plans"
            or relative.suffix != ".md" or relative.name in {"README.md", "template.md"}
            or (root / "plans").is_symlink() or candidate.is_symlink()
            or not candidate.is_file()):
        raise ValueError("Expected a regular, non-symlink plans/<plan>.md target.")
    return relative.as_posix(), candidate.read_text(encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, epilog=DISCLAIMER)
    parser.add_argument("plans", nargs="+", help="Explicit plans/<plan>.md paths, from repo root")
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    warnings = skipped = errors = execution_errors = checked = 0
    for argument in args.plans:
        try:
            name, text = read_target(root, argument)
        except (OSError, ValueError, RuntimeError):
            # Do not print file contents, decode fragments, or OS exception details.
            print(f"ERROR INPUT {ascii(argument)}: cannot read an allowed UTF-8 PLAN target.")
            errors += 1
            continue
        try:
            diagnostics = check_text(text)
        except Exception:
            # An unexpected checker failure is not a clean advisory result.
            # Omit exception details: they may contain input text.
            print(f"ERROR CHECK {ascii(name)}: checker failed; inspection incomplete.")
            execution_errors += 1
            continue
        checked += 1
        for diagnostic in diagnostics:
            warnings += diagnostic.level == "WARN"
            skipped += diagnostic.level == "SKIP"
            print(f"{diagnostic.level} {diagnostic.code} {ascii(name)}:{diagnostic.line} {diagnostic.message}")
    print(f"Summary: checked={checked} warnings={warnings} skipped={skipped} input_errors={errors} execution_errors={execution_errors}")
    print(DISCLAIMER)
    return 2 if errors or execution_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
