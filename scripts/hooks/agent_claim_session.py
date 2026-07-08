#!/usr/bin/env python3
"""Inject the current Codex session into simple agent-lock claim commands."""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path
from typing import Any


SHELL_OPERATORS = {"|", "||", "&&", ";", ">", ">>", "<", "<<", "&", "(" , ")"}
VCS_MARKERS = (".git", ".hg", ".sl")


def load_input() -> dict[str, Any]:
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError as exc:
        return {"_error": f"invalid_hook_json: {exc}"}
    if not isinstance(payload, dict):
        return {"_error": "invalid_hook_json: expected object"}
    return payload


def codex_output(*, decision: str | None = None, reason: str | None = None, updated_command: str | None = None, details: dict[str, Any] | None = None) -> int:
    specific: dict[str, Any] = {"hookEventName": "PreToolUse"}
    if decision:
        specific["permissionDecision"] = decision
    if reason:
        specific["permissionDecisionReason"] = reason
    if updated_command is not None:
        specific["updatedInput"] = {"command": updated_command}
    output: dict[str, Any] = {"hookSpecificOutput": specific}
    if details is not None:
        output["systemMessage"] = json.dumps(details, sort_keys=True)
    print(json.dumps(output, sort_keys=True))
    return 0


def deny(reason_code: str, detail: str) -> int:
    return codex_output(
        decision="deny",
        reason=f"agent-lock claim session denied: {reason_code}",
        details={"decision": "deny", "reason_code": reason_code, "resolution": "human_required", "detail": detail},
    )


def tokenize(command: str) -> tuple[list[str], bool, str | None]:
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars="|&;()<>")
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens = list(lexer)
    except ValueError as exc:
        return [], False, str(exc)
    complex_command = any(token in SHELL_OPERATORS or set(token) <= set("|&;<>") for token in tokens)
    return tokens, complex_command, None


def repo_root_from_cwd(cwd: str) -> Path | None:
    # A root marker alone is not enough: pair it with the managed CLI this
    # bridge rewrites, so unrelated parent directories are never selected.
    current = Path(cwd).expanduser().resolve()
    for candidate in (current, *current.parents):
        has_marker = (candidate / "AGENT_RULES.md").is_file() or any(
            (candidate / marker).exists() for marker in VCS_MARKERS
        )
        if has_marker and (candidate / "scripts" / "agent-lock").is_file():
            return candidate
    return None


def claim_prefix(tokens: list[str], cwd: Path, repo_root: Path) -> int | None:
    if len(tokens) < 2 or tokens[1] != "claim":
        return None
    executable = tokens[0]
    canonical = (repo_root / "scripts" / "agent-lock").as_posix()
    if executable == canonical:
        return 2
    if cwd == repo_root and executable in {"scripts/agent-lock", "./scripts/agent-lock"}:
        return 2
    return None


def session_option(tokens: list[str], start: int, stop: int) -> tuple[str, str | None]:
    positions = [index for index in range(start, stop) if tokens[index] == "--session-id"]
    if len(positions) > 1:
        return "invalid", "duplicate --session-id"
    if not positions:
        return "missing", None
    position = positions[0]
    if "--" in tokens[start:position]:
        return "invalid", "--session-id appears after --"
    if position + 1 >= stop or tokens[position + 1] in SHELL_OPERATORS or tokens[position + 1].startswith("--"):
        return "invalid", "--session-id is missing a value"
    return "present", tokens[position + 1]


def first_segment(tokens: list[str]) -> int:
    for index, token in enumerate(tokens):
        if token in SHELL_OPERATORS or set(token) <= set("|&;<>"):
            return index
    return len(tokens)


def handle(payload: dict[str, Any]) -> int:
    if payload.get("_error"):
        return deny("invalid_hook_input", str(payload["_error"]))
    if payload.get("hook_event_name") != "PreToolUse" or payload.get("tool_name") not in {"Bash", "bash", "shell"}:
        return 0
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    cwd_text = payload.get("cwd")
    if not isinstance(command, str) or not isinstance(cwd_text, str):
        return 0

    repo_root = repo_root_from_cwd(cwd_text)
    if repo_root is None:
        return 0
    cwd = Path(cwd_text).expanduser().resolve()
    tokens, complex_command, error = tokenize(command)
    if error:
        return 0
    segment_end = first_segment(tokens)
    prefix_end = claim_prefix(tokens[:segment_end], cwd, repo_root)
    if prefix_end is None:
        return 0

    option_state, option_detail = session_option(tokens, prefix_end, segment_end)
    if option_state == "invalid":
        return deny("invalid_session_option", option_detail or "invalid --session-id")
    if complex_command:
        if option_state == "present":
            return codex_output(details={"decision": "allow", "reason_code": "explicit_session_passthrough"})
        return deny("claim_session_unpropagated", "complex agent-lock claim requires an explicit --session-id")
    if option_state == "present":
        return 0

    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        return deny("claim_session_unavailable", "hook input did not provide session_id")
    updated = [*tokens, "--session-id", session_id]
    return codex_output(
        decision="allow",
        updated_command=shlex.join(updated),
        details={"decision": "allow", "reason_code": "session_injected"},
    )


def main() -> int:
    argparse.ArgumentParser(description=__doc__).parse_args()
    return handle(load_input())


if __name__ == "__main__":
    raise SystemExit(main())
