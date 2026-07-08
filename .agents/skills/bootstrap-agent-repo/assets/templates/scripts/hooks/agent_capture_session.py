#!/usr/bin/env python3
"""Record bounded session metadata and propagate Claude session identity."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shlex
import sys
from pathlib import Path
from typing import Any


SCRIPT_PATH = Path(__file__).resolve()
VCS_MARKERS = (".git", ".hg", ".sl")


def find_repo_root(start: Path) -> Path:
    # The nearest marker wins so a managed non-Git repo nested inside an
    # unrelated VCS worktree records under its own root, not the outer one.
    for path in (start, *start.parents):
        if (path / "AGENT_RULES.md").is_file() or any((path / marker).exists() for marker in VCS_MARKERS):
            return path
    return SCRIPT_PATH.parents[2]


REPO_ROOT = find_repo_root(SCRIPT_PATH.parent)
SESSION_ROOT = REPO_ROOT / ".agents" / "runtime" / "agent-sessions"
SAFE_FIELDS = (
    "session_id",
    "cwd",
    "hook_event_name",
)
MAX_FIELD_LENGTH = 4096
MAX_LABEL_LENGTH = 80
RETENTION_DAYS = 7
MAX_RECORDS_PER_AGENT = 100


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def format_time(value: dt.datetime) -> str:
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def read_payload() -> dict[str, Any]:
    raw = sys.stdin.read()
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return {"invalid_input": f"json_decode_error: {exc.msg}"}
    if not isinstance(data, dict):
        return {"invalid_input": "hook input was not a JSON object"}
    return data


def bounded_string(value: Any) -> str:
    if isinstance(value, str):
        text = value
    elif isinstance(value, (bool, int, float)):
        text = str(value)
    else:
        text = json.dumps(value, sort_keys=True, separators=(",", ":"))
    if len(text) <= MAX_FIELD_LENGTH:
        return text
    return text[: MAX_FIELD_LENGTH - 3] + "..."


def safe_filename_label(value: Any) -> str:
    text = bounded_string(value or "no-session")
    normalized = re.sub(r"[^A-Za-z0-9_.-]+", "-", text).strip(".-")
    if not normalized:
        normalized = "no-session"
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    return f"{normalized[:MAX_LABEL_LENGTH]}-{digest}"


def safe_directory_name(value: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip(".-")
    return normalized[:MAX_LABEL_LENGTH] or "unknown"


def build_record(agent: str, source: str, payload: dict[str, Any], recorded_at: dt.datetime) -> dict[str, Any]:
    record: dict[str, Any] = {
        "version": 2,
        "agent": agent,
        "source": source,
        "recorded_at": format_time(recorded_at),
    }
    for field in SAFE_FIELDS:
        if field in payload and payload[field] is not None:
            record[field] = bounded_string(payload[field])
    if "invalid_input" in payload:
        record["invalid_input"] = bounded_string(payload["invalid_input"])
    return record


def write_record(record: dict[str, Any], recorded_at: dt.datetime) -> Path:
    agent = safe_directory_name(str(record.get("agent", "unknown")))
    target_dir = SESSION_ROOT / agent
    target_dir.mkdir(parents=True, exist_ok=True)
    session_label = safe_filename_label(record.get("session_id"))
    timestamp = recorded_at.strftime("%Y%m%dT%H%M%S%fZ")
    target = target_dir / f"{timestamp}-{session_label}.json"
    with target.open("x", encoding="utf-8") as handle:
        json.dump(record, handle, indent=2, sort_keys=True)
        handle.write("\n")
    return target


def append_claude_environment(session_id: Any) -> str | None:
    env_path = os.environ.get("CLAUDE_ENV_FILE")
    if not env_path or not isinstance(session_id, str) or not session_id:
        return None
    target = Path(env_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(f"export AGENT_LOCK_SESSION_ID={shlex.quote(session_id)}\n")
        handle.flush()
        os.fsync(handle.fileno())
    return target.as_posix()


def prune_records(agent: str, current: Path, recorded_at: dt.datetime) -> list[str]:
    warnings: list[str] = []
    target_dir = SESSION_ROOT / safe_directory_name(agent)
    try:
        snapshot = sorted((path for path in target_dir.glob("*.json") if path.is_file()), reverse=True)
    except OSError as exc:
        return [f"session_prune_scan_failed: {exc}"]

    cutoff = recorded_at - dt.timedelta(days=RETENTION_DAYS)
    for index, path in enumerate(snapshot):
        if path == current:
            continue
        try:
            modified = dt.datetime.fromtimestamp(path.stat().st_mtime, tz=dt.timezone.utc)
            if index < MAX_RECORDS_PER_AGENT and modified >= cutoff:
                continue
            path.unlink()
        except FileNotFoundError:
            continue
        except OSError as exc:
            warnings.append(f"session_prune_failed:{path.name}: {exc}")
    return warnings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Record advisory agent session metadata from hook stdin")
    parser.add_argument("--agent", required=True, help="agent label, for example codex or claude-code")
    parser.add_argument("--source", default="session-start-hook")
    parser.add_argument("--pretty", action="store_true", help="print a JSON result")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    recorded_at = utc_now()
    payload = read_payload()
    record = build_record(args.agent, args.source, payload, recorded_at)
    target = write_record(record, recorded_at)
    environment_file = None
    warnings: list[str] = []
    if args.agent == "claude-code":
        try:
            environment_file = append_claude_environment(payload.get("session_id"))
        except OSError as exc:
            warnings.append(f"claude_env_append_failed: {exc}")
    warnings.extend(prune_records(args.agent, target, recorded_at))
    if args.pretty:
        result = {
            "ok": True,
            "path": target.relative_to(REPO_ROOT).as_posix(),
            "record": record,
            "environment_file": environment_file,
            "warnings": warnings,
        }
        print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
