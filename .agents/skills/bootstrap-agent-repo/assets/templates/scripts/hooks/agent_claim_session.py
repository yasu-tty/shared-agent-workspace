#!/usr/bin/env python3
"""Bind literal direct claims to the current Codex or Claude hook identity.

This is a limited shell scanner, not a shell evaluator. Unknown wrappers and
script bodies are outside coverage; no command is executed here.
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
from pathlib import Path
from typing import Any, NamedTuple

VCS_MARKERS = (".git", ".hg", ".sl")
VALUE_OPTIONS = {"--path", "--actor", "--session-id", "--plan", "--role",
                 "--note", "--operation", "--stale-after-seconds"}
OPERATORS = "|&;()<>"


class Word(NamedTuple):
    value: str
    start: int
    end: int
    dynamic: bool = False
    operator: bool = False


def scan(command: str) -> tuple[list[Word], str | None]:
    """Retain raw spans and distinguish quoted literals from shell syntax."""
    words: list[Word] = []
    error = None
    i = 0
    while i < len(command):
        if command[i] in " \t":
            i += 1
            continue
        if command[i] in "\r\n":
            if command[i:].strip():
                error = "claim_command_requires_split"
            i += 1
            continue
        if command[i] == "#":
            error = "claim_command_requires_split"
            break
        if command[i] in OPERATORS:
            start = i
            i += 1
            while i < len(command) and command[i] in OPERATORS:
                i += 1
            words.append(Word(command[start:i], start, i, operator=True))
            continue
        start, value, quote, dynamic = i, [], None, False
        while i < len(command):
            char = command[i]
            if quote is None and (char in " \t\r\n" or char in OPERATORS):
                break
            if char == "\x00":
                error = "claim_syntax_invalid"
            if char == "'" and quote != '"':
                quote = None if quote == "'" else "'"
                i += 1
                continue
            if char == '"' and quote != "'":
                quote = None if quote == '"' else '"'
                i += 1
                continue
            if char == "\\" and quote != "'":
                i += 1
                if i == len(command):
                    error = "claim_syntax_invalid"
                    break
                escaped = command[i]
                allowed = '$' + chr(96) + '"\\' if quote == '"' else " \t\"'\\$*?[]{}!#;|&()<>~" + chr(96)
                if escaped not in allowed:
                    error = "claim_syntax_invalid"
                value.append(escaped)
                i += 1
                continue
            if quote != "'" and char in ("$", chr(96)):
                dynamic = True
            if quote is None and char in "*?[]{}~!":
                dynamic = True
            if char in "\r\n":
                error = "claim_syntax_invalid"
            value.append(char)
            i += 1
        if quote is not None:
            error = "claim_syntax_invalid"
        words.append(Word("".join(value), start, i, dynamic))
    return words, error


def installed_root() -> Path | None:
    script = Path(__file__).resolve()
    if script.parent.name != "hooks" or script.parent.parent.name != "scripts":
        return None
    root = script.parents[2]
    marker = (root / "AGENT_RULES.md").is_file() or any((root / x).exists() for x in VCS_MARKERS)
    if marker and all((root / "scripts" / x).is_file() for x in ("agent-lock", "agent_lock.py")):
        return root
    return None


def deny(agent: str, reason: str, root: Path | None = None) -> int:
    repairable = reason not in {"invalid_hook_input", "claim_session_unavailable", "claim_bridge_error", "managed_root_unresolved"}
    message = f"agent-lock: {reason}. This tool call has not executed. Do not edit before a successful claim. "
    if repairable and root is not None:
        if agent == "codex":
            message += f"Set the tool workdir to {shlex.quote(str(root))}. "
        message += (f"Run {shlex.quote(str(root / 'scripts/agent-lock'))} claim as one literal command. "
                    "Do not prepend cd or chain other commands. Use this absolute CLI path, "
                    "omitting --actor and --session-id. Preserve the original role, plan and repo-root-relative paths. "
                    "Resolve required values with read-only calls first; make at most one corrected claim attempt. "
                    "Check exit 0, JSON ok=true, every requested path and retain the token, then run the original work separately. ")
    else:
        message += "Stop and diagnose hook setup/identity; do not use standalone or script wrappers to bypass this denial. "
    message += "On conflict or unknown acquisition outcome, diagnose instead of reacquiring. Release only your own token."
    if agent == "claude-code":
        print(message, file=sys.stderr)
        return 2
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": message,
    }}))
    return 0


def entry(words: list[Word], root: Path) -> str | None:
    """Recognize only direct claims and the documented finite replan forms."""
    def literal(index: int, value: str) -> bool:
        return index < len(words) and not words[index].operator and not words[index].dynamic and words[index].value == value

    def managed(index: int, core: bool = False) -> bool:
        if index >= len(words) or words[index].dynamic or words[index].operator:
            return False
        suffix = "scripts/agent_lock.py" if core else "scripts/agent-lock"
        return words[index].value in {suffix, "./" + suffix, str(root / suffix)}

    if managed(0) and literal(1, "claim"):
        return "direct"
    if len(words) >= 2 and words[0].dynamic and words[0].value == "$PWD/scripts/agent-lock" and literal(1, "claim"):
        return "replan"
    if (literal(0, "cd") and len(words) >= 5 and not words[1].dynamic and not words[1].operator
            and words[2].operator and words[2].value == "&&" and managed(3) and literal(4, "claim")):
        return "replan"
    if ((literal(0, "bash") or literal(0, "sh")) and managed(1) and literal(2, "claim")):
        return "replan"
    if ((literal(0, "python") or literal(0, "python3")) and managed(1, core=True) and literal(2, "claim")):
        return "replan"
    return None


def handle(payload: dict[str, Any], agent: str = "codex") -> int:
    if payload.get("_error"):
        return deny(agent, "invalid_hook_input")
    if payload.get("hook_event_name") != "PreToolUse" or payload.get("tool_name") not in {"Bash", "bash", "shell"}:
        return 0
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    cwd = payload.get("cwd")
    if not isinstance(command, str) or not isinstance(cwd, str) or not cwd or "\x00" in cwd or not Path(cwd).is_absolute():
        return deny(agent, "invalid_hook_input")
    words, error = scan(command)
    # Pure lexical prefilter: unrelated commands never search the filesystem.
    if not words or not any("agent-lock" in w.value or "agent_lock.py" in w.value for w in words[:5]):
        return 0
    lexical_root = Path(__file__).resolve().parents[2]
    kind = entry(words, lexical_root)
    if kind is None:
        return 0
    root = installed_root()
    if root is None:
        return deny(agent, "managed_root_unresolved")
    if kind == "replan":
        return deny(agent, "claim_entry_requires_replan", root)
    if words[0].value in {"scripts/agent-lock", "./scripts/agent-lock"} and Path(cwd).resolve() != root:
        return deny(agent, "claim_entry_requires_replan", root)
    if error:
        return deny(agent, error, root)
    if any(w.operator for w in words):
        return deny(agent, "claim_command_requires_split", root)
    if any(w.dynamic for w in words):
        return deny(agent, "claim_dynamic_argument", root)
    values = [w.value for w in words[2:]]
    if values in (["--help"], ["-h"]):
        return 0
    identity: dict[str, str] = {}
    i = 0
    while i < len(values):
        option, equals, value = values[i].partition("=")
        if option == "--pretty" and not equals:
            i += 1
            continue
        if option not in VALUE_OPTIONS:
            return deny(agent, "claim_option_invalid", root)
        if not equals:
            i += 1
            if i == len(values) or (values[i].startswith("-") and not re.fullmatch(r"-\d+", values[i])):
                return deny(agent, "claim_option_invalid", root)
            value = values[i]
        if option in {"--actor", "--session-id"}:
            if option in identity or not value:
                return deny(agent, "claim_identity_invalid", root)
            identity[option] = value
        i += 1
    session = payload.get("session_id")
    if not isinstance(session, str) or not session or "\x00" in session:
        return deny(agent, "claim_session_unavailable")
    try:
        session.encode("utf-8")
    except UnicodeError:
        return deny(agent, "claim_session_unavailable")
    additions = []
    for option, expected in (("--actor", agent), ("--session-id", session)):
        if option in identity:
            if identity[option] != expected:
                return deny(agent, "claim_identity_invalid", root)
        else:
            additions.append(f"{option}={shlex.quote(expected)}")
    if not additions:
        return 0
    end = words[-1].end
    updated = {**tool_input, "command": command[:end] + " " + " ".join(additions) + command[end:]}
    specific = {"hookEventName": "PreToolUse", "updatedInput": updated}
    # Codex requires allow for input replacement. Claude supports replacement
    # without a decision; do not grant a Claude permission exception.
    if agent == "codex":
        specific["permissionDecision"] = "allow"
    print(json.dumps({"hookSpecificOutput": specific}))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", choices=("codex", "claude-code"), default="codex")
    args = parser.parse_args()
    try:
        try:
            payload = json.load(sys.stdin)
        except (ValueError, UnicodeError):
            return deny(args.agent, "invalid_hook_input")
        if not isinstance(payload, dict):
            return deny(args.agent, "invalid_hook_input")
        return handle(payload, args.agent)
    except Exception:
        # Never echo raw input, environment, session IDs or exception details.
        return deny(args.agent, "claim_bridge_error")


if __name__ == "__main__":
    raise SystemExit(main())
