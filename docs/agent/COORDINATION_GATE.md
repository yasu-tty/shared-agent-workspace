# Coordination Gate

## Purpose

The coordination gate is a plan-time check for Codex, Claude Code, and human maintainers. Use it before implementation starts to ask, confirm, and record which agents are available, which execution mode is selected, whether parallel execution is allowed, which files each agent may touch, and which files are locked.

This gate does not route work automatically. It does not enable hooks, create lock files, run an external orchestrator, or dispatch work to Codex or Claude Code. If only one agent is available, the plan must still work in `single-agent` or `planning-only` mode.

`multi_agent = true` means the repo may support multi-agent collaboration. It is not permission for parallel execution.

## File-changing task gate

For file-changing work, create or update `plans/*.md` before the first non-plan file edit. Updating an existing active plan is acceptable when the work is clearly within that plan's scope.

The default exceptions are read-only investigation, creating or updating the plan itself, and validation commands that do not modify files. Docs-only edits, formatter writes, generated-file updates, and tiny one-file fixes are not exceptions when they change files.

Claude Code の opt-in `plan-required` hook は、この gate の補助として `PreToolUse(Edit|Write|MultiEdit)` を確認する。`warning-only` では警告して許可し、`enforce` では実行可能 PLAN が対象 file を明示していない non-plan edit を拒否する。これは捕捉済み Claude editing tool に限定した guard であり、Bash 書き込み、OS / filesystem 全体の強制、repo root より深いディレクトリ起動で読み込まれない `.claude/settings.json` までは対象外である。

## Plan-time record

Every plan that gates file-changing work must include `## Agreement summary`, `## Agreement matrix`, `## Decision log`, `## Routing and execution`, and `## Work file activity`.

The agreement sections must record:

- Overall agreement state
- Blocking unresolved decisions
- Required approvers / reviewers
- Matrix status
- Agreement matrix rows for current proposed, agreed, rejected, blocked, or superseded decisions
- Decision log entries for explicit user / human maintainer decisions

`## Routing and execution` must record:

- Available agents:
  - Codex: `available`, `unavailable`, or `unknown`
  - Claude Code: `available`, `unavailable`, or `unknown`
- Selected execution mode:
  - `single-agent`
  - `sequential-handoff`
  - `parallel-isolated`
  - `planning-only`
- Primary executor
- Reviewer / validator
- Parallel execution allowed:
  - `no`
  - `separate-files-only`
  - `separate-worktrees-only`
  - `yes`
- File ownership claims:
  - Codex planned files
  - Claude Code planned files
- Locked files
- Handoff checkpoint
- Conflict resolution owner
- Reason for routing decision
- Work file activity rows for active, paused, handoff-ready, reviewing, validating, done, or blocked work

## Execution modes

### `single-agent`

One agent performs planning, implementation, and validation. This is the default when only one agent is available.

### `sequential-handoff`

One agent implements, then updates the plan Status, Progress log, validation notes, and handoff notes before another agent reviews or validates. Simultaneous editing is not allowed.

### `parallel-isolated`

Multiple agents may work at the same time only when planned files are clearly separated and locked files are not touched. Do not use this mode for shared policy files, matching root/template files, or files that require a single design decision.

### `planning-only`

The plan is created, but implementation ownership is not decided. Use this when agent availability is unknown or a user decision is required.

## Implementation ambiguity gate

Before editing any non-plan file, confirm that the active plan is executable. A plan is not executable when any of these are true:

- `State` is `Draft`
- selected execution mode is `planning-only`
- primary executor is `None`, blank, or undecided
- planned files are blank or do not identify the non-plan files to edit
- locked files include the target non-plan files and the plan does not record an explicit unlock decision
- `Blocking unresolved decisions` is not `None`
- Agreement matrix has an unresolved row with `Blocks implementation: yes`
- an owner decision required for implementation is still unresolved
- `Matrix status` is `needs-update`
- `Matrix status` is `not-yet-backfilled`
- `Matrix status` is `omitted-by-user` without explicit user / human maintainer evidence for omitting it

The agreement gate is intentionally minimal here. The detailed Agreement matrix, Decision log, row state, matrix status, and evidence rules live in `.agents/PLANS.md`.

If a non-executable plan receives an ambiguous instruction such as "Implement the plan", do not edit non-plan files. First confirm the exact implementation scope and update the plan with execution mode, primary executor, planned files, locked files, validation, and rollback.

If the user explicitly names a plan and asks to start implementation, record that approval in the plan before editing shared policy, templates, source files, or other non-plan files. For plans that use agreement tracking, record the approval in Status notes, Decision log or Progress log, and Work file activity as appropriate.

## Availability rules

- If agent availability is not stated, the planner must ask during plan creation.
- If the user already states "Codex only", "Claude only", "Claude review only", or equivalent, record that decision and do not ask again.
- If an agent is `unavailable` or `unknown`, do not assign implementation work to that agent.
- If both agents are `available`, do not automatically choose parallel execution. Default to `single-agent` or `sequential-handoff` unless `parallel-isolated` is explicitly safe.

## Parallel execution controls

Parallel execution is forbidden or must be limited to `separate-worktrees-only` when any of these are true:

- planned files overlap
- `AGENT_RULES.md` changes
- `.agents/PLANS.md` changes
- `plans/template.md` changes
- `README.md` changes
- both `AGENTS.md` and `CLAUDE.md` receive design changes
- `docs/agent/OWNERSHIP.md` changes
- `docs/agent/AGENT_ROLES.md` changes
- `docs/agent/HANDOFF_PROTOCOL.md` changes
- `docs/agent/COMPONENT_INVENTORY.md` changes
- `.agents/skills/bootstrap-agent-repo/**` changes
- `.agents/skills/bootstrap-agent-repo/assets/templates/**` changes
- root/template synchronized files change
- bootstrap scripts change
- hook scripts change
- the worktree has unrelated uncommitted changes
- any agent availability is `unknown`
- conflict risk is High
- Agreement matrix has unresolved blocking decisions
- rollback path is unclear

Use `parallel-isolated` only when planned files are separated, locked files are respected, worktree state is safe, and the plan records file ownership for each agent.

## Locked files and ownership claims

Locked files are files or paths that no agent may edit during the plan unless the plan is updated first. Use locked files for high-risk shared policy, root/template sync pairs, hook scripts, generated files, or any path that would create unsafe overlap.

File ownership claims must list the files each agent plans to touch. If a file is needed by both agents, do not proceed in parallel. Switch to `single-agent`, `sequential-handoff`, or ask the user for a decision.

## Runtime path claims

For fast local exclusion before editing a path, agents may use the advisory path claim CLI:

```text
scripts/agent-lock claim --path docs/agent/COORDINATION_GATE.md --actor codex --role implementer --session-id <opaque-session-label> --plan plans/example.md
scripts/agent-lock release --path docs/agent/COORDINATION_GATE.md --token <token>
scripts/agent-lock status --path docs/agent/COORDINATION_GATE.md
scripts/agent-lock list
scripts/agent-lock guard --path docs/agent/COORDINATION_GATE.md --actor codex --session-id <opaque-session-label>
scripts/agent-lock diagnose --path docs/agent/COORDINATION_GATE.md
scripts/agent-lock claim --path /tmp/example-scratch --actor codex --session-id <opaque-session-label> --plan plans/example.md
```

Path claims complement the PLAN; they do not replace Status, Work file activity, locked files, or handoff updates. Claim source, docs, test, or PLAN paths immediately before editing them. For PLAN updates, keep the claim short-lived: claim the PLAN path, reread it, update only the needed sections, then release.

Session metadata is advisory display and triage context, not authentication or authorization. Use the PLAN routing fields and handoff checkpoint to decide who may implement or review. Recommended claim metadata:

```text
AGENT_LOCK_ACTOR=codex
AGENT_LOCK_SESSION_ID=<opaque-session-label>
AGENT_LOCK_ROLE=implementer|reviewer|validator|planner
```

`--session-id` defaults from `AGENT_LOCK_SESSION_ID`, then from `CLAUDE_CODE_SESSION_ID` when available inside Claude Code Bash tool subprocesses. `--role` defaults from `AGENT_LOCK_ROLE`. Explicit CLI options override environment defaults.

Use separate opaque labels for separate sessions, for example:

```text
scripts/agent-lock claim --path scripts/example.py --actor codex --session-id codex-session-a --role implementer --plan plans/example.md
scripts/agent-lock claim --path plans/example.md --actor codex --session-id codex-session-b --role reviewer --plan plans/example.md
scripts/agent-lock claim --path .claude/settings.json.example --actor claude-code --session-id "$CLAUDE_CODE_SESSION_ID" --role implementer --plan plans/example.md
```

The managed hook bundle records minimized session-start metadata under `.agents/runtime/agent-sessions/<agent>/` using `scripts/hooks/agent_capture_session.py`. Claude Code appends `AGENT_LOCK_SESSION_ID` to `CLAUDE_ENV_FILE`; Codex uses `scripts/hooks/agent_claim_session.py` to inject the current hook session into safely parsed direct `agent-lock claim` commands. Capture records are diagnostic only and are never used to guess the current Codex identity.
Capture records keep only schema version, agent, source, session ID, hook event, cwd, and recorded time. After creating the current record, best-effort pruning removes records older than 7 days and bounds each agent directory to the newest 100 records without deleting the current record.

Managed hooks call `scripts/hooks/agent_lock_guard.py` before captured standard edit tool calls. This is an intercepted-tool hard block, not filesystem-wide mutual exclusion. The supported edit paths are Claude Code `PreToolUse` for `Edit|Write|MultiEdit` and Codex `PreToolUse` for canonical `apply_patch` tool calls using `apply_patch` or `Edit|Write` matcher alias. Codex claim-session rewriting covers only safely parsed direct claim commands; complex commands require an explicit session ID or remain outside claimed coverage. Other shell writes and uncaptured paths remain outside this boundary.

When the opt-in plan-required bundle is enabled for Claude Code, managed hooks place `scripts/hooks/plan_required_guard.py` before `scripts/hooks/agent_lock_guard.py` for `PreToolUse(Edit|Write|MultiEdit)`. A non-plan target must match exactly one executable `plans/*.md` that records usable routing, no blocking unresolved decisions, and explicit target ownership / work-file coverage. Draft, planning-only, blocking-agreement, stale matrix, locked-target, missing-target, and ambiguous multiple-plan matches warn or deny according to the configured mode. Repository-internal targets are matched as repository-relative paths. `/tmp` scratch targets are still edits; they are allowed only when the symlink-resolved absolute `/tmp/...` path is explicitly covered by the PLAN. Other repository-external structured-edit targets remain outside first-slice coverage and are denied. Cross-plan exclusion is not provided by plan-required alone: `Locked files` prevents that same PLAN from authorizing the target, while cross-plan mutual exclusion still relies on coordination plus active `agent-lock` claims.

When both Claude Code bundles are active, `Edit`, `Write`, and `MultiEdit` use both layers. A symlink-resolved `/tmp` target covered by one executable PLAN proceeds only when agent-lock also finds no conflicting claim; no claim and the same session's claim allow, while another session's active, stale, or suspicious claim denies. Passing both project guards is not permission by itself: platform / sandbox policy remains authoritative. Non-`/tmp` repository-external targets remain denied.

Start Claude Code with the repository root as its working directory. If Claude Code starts from a deeper directory such as `docs/`, it may not load the repository-root `.claude/settings.json`; in that case neither the SessionStart recorder nor the `PreToolUse(Edit|Write|MultiEdit)` guard runs. `${CLAUDE_PROJECT_DIR}` anchors commands only after the settings file has been loaded and does not discover the repository-root settings. Treat deeper-directory startup as outside the current `agent-lock` enforcement boundary and do not claim protection without direct runtime evidence.

`scripts/agent-lock guard` is read-only. It evaluates symlink-resolved targets in the `repo` or `tmp` namespace against `.agents/runtime/locks/` and returns structured JSON with `decision`, `reason_code`, `resolution`, namespace-aware `targets`, and `findings`. Parent / child overlap applies only inside one namespace; repo `tmp/foo` never collides with absolute `/tmp/foo`. In hard-block mode, active conflicts, stale candidates, suspicious / malformed locks, invalid targets, registry failures, and adapter-level parse failures must fail closed. `scripts/agent-lock diagnose` is the read-only recovery entrypoint for humans; it reports repository-local registry scope, target namespace, canonical path, owner metadata, timestamps, stale / suspicious evidence, and parse / registry details when available.

Codex patch target extraction belongs to the Codex hook bridge, not to the common guard. If a Codex `apply_patch` command cannot be parsed safely, the bridge must deny the whole tool call with `unparseable_patch` before invoking the common guard. Codex self-claim matching is parent `session_id` scoped in this first slice; same-parent subagent-to-subagent exclusion is not claimed.

For Codex CLI, project-local hooks require the project `.codex/` layer and the exact hook definition hash to be trusted. Use `/hooks` to inspect hook sources, review / trust changed hooks, and confirm the guard bridge is enabled. For non-CLI Codex surfaces, use the available equivalent inspection mechanism plus allow / deny fixtures before claiming hard-block coverage.

Codex managed hook commands resolve the managed project root without Git: each command searches upward from its execution directory for the target hook script paired with a root marker (`AGENT_RULES.md` or a `.git` / `.hg` / `.sl` entry). When no managed root is found, the SessionStart recorder reports a warning only, the pre-edit guard fails closed with `managed_root_unresolved`, and the claim-session bridge performs no rewrite. `agent_claim_session.py` applies the same managed-root criteria (a root marker paired with `scripts/agent-lock`) when matching direct claim commands, so non-Git managed roots are supported for session injection.

Claim paths are resolved before classification. Repository targets keep the legacy repository-relative identity and hash. Targets under resolved `/tmp` use an explicit `tmp` namespace, resolved absolute path, and domain-separated hash. Relative CLI paths remain repository-root-relative; every other repository-external target is rejected before acquisition. Legacy version 1 records without a namespace continue to mean `repo`; new records are version 2.

The CLI stores local runtime claim metadata under `.agents/runtime/locks/`. The registry is repository-local, so a `/tmp` claim coordinates only participants using that repository and is not machine-wide exclusion. Hook session records are stored under `.agents/runtime/agent-sessions/`. These directories are ignored and must not be treated as shared truth. Stale, missing-owner, malformed-owner, or otherwise suspicious claims should be reported for human or owner judgment; do not automatically delete another actor's claim without explicit approval. Do not store secrets or other non-shareable data in `/tmp`; platform permissions and the repository's data-handling policy remain authoritative.

Before downgrading to an agent-lock version that cannot address `tmp` namespace records, use the current CLI to list / diagnose claims and release only owned `tmp` claims. If another owner, stale evidence, or suspicious metadata remains, stop for human resolution instead of deleting the record or continuing the downgrade.

## Handoff and conflict owner

For `sequential-handoff`, the implementing agent must update the plan Status, Progress log, validation notes, and handoff checkpoint before review or validation starts.

For any conflict, the plan must name a conflict resolution owner. Do not resolve conflicts opportunistically when the design intent is unclear.

## Question template

Use this wording when availability or execution mode is not already clear:

```text
この plan の実行モードを確認してください。

Available agents:
1. Codex は使用できますか？ yes / no / unknown
2. Claude Code は使用できますか？ yes / no / unknown

Execution mode:
1. single-agent: 片方の agent のみで実装・検証
2. sequential-handoff: 一方が実装し、もう一方が review / validation
3. parallel-isolated: ファイル担当を分離できる場合のみ並行
4. planning-only: plan のみ作成し、実装担当は未決定

Parallel execution:
- no
- separate-files-only
- separate-worktrees-only
- yes

Planned file ownership:
- Codex:
- Claude Code:

Locked files:
-
```

## Safe examples

- Codex implements, then Claude Code reviews after the plan handoff checkpoint is updated.
- Claude Code updates `.claude/*` while Codex updates `.codex/*`, with no shared files and no root/template sync.
- Codex creates the plan only because Claude Code availability is unknown.
- Codex records an explicit implementation approval in the plan before editing shared policy or template files.

## Unsafe examples

- Codex and Claude Code both edit `README.md`.
- Codex edits a root file while Claude Code edits the matching `assets/templates/` copy.
- One agent validates while another continues editing the same files.
- A plan assigns work to Claude Code when Claude Code availability is unknown.
- A plan selects parallel execution for `AGENT_RULES.md` or `.agents/PLANS.md`.
- An agent infers `agreed` from existing policy or from the absence of unresolved questions.
- An agent edits non-plan files while `Matrix status` is `needs-update`.
