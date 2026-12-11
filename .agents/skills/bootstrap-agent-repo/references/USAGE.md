# Usage

Run commands from the target repo root unless you are bootstrapping another path.

## Basic

```bash
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --yes
```

## Dry run

```bash
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --dry-run
```

Dry-run has no filesystem side effects. It also reports whether files would be created, overwritten, preserved, skipped, or left unchanged.
It additionally emits a machine-readable `agent_lock_bundle` report. The default selected agents are `codex` and `claude-code`.
It also emits `distribution_state` before and after planning. The report contains only public compatibility metadata and a repository-relative state path.

## Distribution status

The workspace release source of truth is `.agents/skills/bootstrap-agent-repo/distribution.json`. It is independent of Git history, `SKILL.md` metadata versions, agent-lock bundle versions, and report schema versions.

Bootstrap compares that candidate manifest with `.agents/shared-agent-workspace-install.json` in the target:

- `current`: a complete installed release equals the candidate
- `update-available`: the supplied candidate is newer
- `legacy-unknown`: no installed state exists; never assume current
- `partial`: a previous or current apply did not cover the complete managed profile
- `invalidated`: rollback or recovery made the last complete claim unreliable
- `downgrade`: the supplied candidate is older than any recorded installed release, including a `partial` or `invalidated` record; apply is blocked unless `--allow-downgrade` is explicit
- `incompatible`: installed state cannot be interpreted safely; apply fails closed for human repair

For `partial` and `invalidated`, `relation` preserves the state status while `release_relation` still reports `current`, `update-available`, or `downgrade` when a recorded release is available.

Only a full, unfiltered apply with no differing managed-file skips, the self-skill present or identical, the canonical required agent profile, and successful selected bundles records `complete`. A mutating filtered/subset apply records `partial`; rollback/recovery records `invalidated`. Dry-run and a filtered/subset apply with no managed mutation preserve the existing installed state. A full no-change apply may establish or repair `complete` after validating the full managed profile.

The installed-state file is safe public compatibility metadata and should be tracked/shared by the adopting repository. Run bootstrap in an execution context that may write `.agents/**`; the read-only agent runtime profile cannot complete an apply by itself.

## Reapply standards

```bash
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --force --backup --yes
```

Use `--force` only when you want the template to replace files whose content differs. Add `--backup` to save overwritten files under `.agents/bootstrap-backups/<timestamp>/`.

For a maintained repo that may still carry an older bootstrap skill version, use the full reapply flow:

```bash
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --dry-run
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --check-root-sync
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --force --backup --yes
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --dry-run
```

Review the dry-run output before applying. Confirm that the target root `README.md` is not listed for create or overwrite. After `--force --backup --yes`, compare `.agents/bootstrap-backups/<timestamp>/` with the overwritten files and confirm that `docs/agent/PROJECT_CONTEXT.md` remained preserved.

For a legacy repository, a successful command is not enough to claim completion: confirm the final `distribution_state` relation is `current` and installed status is `complete`. If it is `partial`, inspect `reason_codes`, repair skipped or blocked managed paths, and run a full reapply again.

After a full apply, run the bundled read-only self-check from the candidate skill (or its installed copy):

```bash
python3 .agents/skills/bootstrap-agent-repo/scripts/self_check.py --target .
```

It prints one JSON report. Exit `0` means `managed_validation.status` is `pass`; exit `1` means `fail` or `incomplete`; exit `2` means the target, candidate manifest, or validation contract is unsupported. A pass requires a `complete`/`current` installed state, matching contract-1 managed agent-lock files, and the canonical temporary-root fixture. The check does not apply changes, run adopter tests, touch the target lock registry, or write bytecode into the target. `adopter_test_advisories` is separate: its presence alone does not change the exit code or installed state.

An allowlisted `tests/test_*.py` name is reported as `possible-template-test-copy`, never as proof of an exact copy. Compare its content and local changes manually. Only an exact public copy may be removed in favor of the bundled self-check or replaced from the matching public `release_version`; a customized test needs a manual merge. Also review old assumptions that only legacy `/tmp` is accepted and hard-coded old bundle metadata. The self-check neither deletes nor rewrites any of these files. When state is `legacy-unknown`, `partial`, `invalidated`, or `incompatible`, repair/reapply through the normal dry-run and backup workflow before treating the managed result as current.

Do not use `--allow-downgrade` as ordinary recovery. Before an intentional downgrade, inspect current agent-lock claims with the newer CLI and follow the documented bundle downgrade procedure.

`docs/agent/PROJECT_CONTEXT.md` and `.agents/runtime/.gitignore` are project-owned create-only files. Bootstrap creates them when missing, then reports them as `preserve` on later runs and never overwrites them, even with `--force`.

The target root `README.md` is project-owned and is not distributed by bootstrap.

Keep repository-specific context in `docs/agent/PROJECT_CONTEXT.md`. Treat other unexpected differences as template maintenance work.

## Copy a subset

```bash
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --include 'docs/agent/*' --dry-run
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --exclude '.claude/*' --yes
```

Patterns are matched against repo-relative POSIX paths.
The managed hook bundle is still reconciled by default. Add `--agent-lock-hooks none` to skip agent-lock reconciliation and exclude its managed config/executable files from the normal copy, even with `--force` or an explicit `--include` matching those files. Use `--include` to limit the remaining files; `none` alone is not a docs-only operation. Runtime directories, installation state and the self skill may still be created or updated. Explicit `--plan-required-hooks` opt-in remains independent.

## Opt in to Claude plan-required guard

The plan-required guard is disabled by default. It only targets Claude Code structured edit tools and does not claim Bash or filesystem-wide enforcement.

Start with warning-only:

```bash
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --agent-lock-hooks claude-code --plan-required-hooks claude-code --plan-required-mode warning-only --yes
```

Use enforce only after local fixtures and runtime checks pass:

```bash
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --agent-lock-hooks claude-code --plan-required-hooks claude-code --plan-required-mode enforce --yes
```

Bootstrap emits a separate `plan_required_bundle` report. `disableAllHooks: true`, malformed JSON, unknown plan-required hook entries, symlinked managed paths, or adopter-modified managed assets are no-write outcomes.

## Inspect the template

```bash
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --list
```

Standard output contains only repository-relative file paths so it remains safe for list consumers.

## Check root/template sync

```bash
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --check-root-sync
```

Use this in review or CI when maintaining this template repo. It compares files in `assets/templates/` with their root counterparts and reports `MISSING`, `DIFF`, `FORBIDDEN_TEMPLATE`, `PROJECT_OWNED_DIFF`, `SYMLINK`, or `NOT_FILE`.

`DIFF` is normally a maintenance failure for this template repo. Only move a change into `assets/templates/` when it is generic, shareable, and intended for all adopting repositories. Move repository-specific context into `docs/agent/PROJECT_CONTEXT.md`. Only documented exceptions such as `PROJECT_OWNED_DIFF docs/agent/PROJECT_CONTEXT.md` should remain.

`FORBIDDEN_TEMPLATE README.md` means root `README.md` was added back to distributed templates. Remove `assets/templates/README.md`; bootstrap must not create or overwrite an adopting repository's root README.

`docs/agent/PROJECT_CONTEXT.md` and `.agents/runtime/.gitignore` are project-owned content-diff exceptions. These files must exist in both root and `assets/templates/`, but root content may diverge from the template copy. `--check-root-sync` reports this as `PROJECT_OWNED_DIFF <path>` and does not fail for those content differences. Missing files, symlinks, and directories still fail.

## What gets installed

- `AGENT_RULES.md`
- `AGENTS.md`
- `CLAUDE.md`
- `.agents/runtime/.gitignore`
- `docs/agent/PROJECT_CONTEXT.md`
- `.agents/PLANS.md`
- `.agents/skills/bootstrap-agent-repo/`
- `.agents/skills/bootstrap-agent-repo/distribution.json`
- `.agents/skills/feature-planning/`
- `.agents/shared-agent-workspace-install.json` after a complete or state-changing apply (target-owned tracked metadata, not a template copy)
- `plans/README.md`
- `plans/template.md`
- `docs/agent/*`
- `.codex/config.toml`
- `.codex/hooks.json`
- `.codex/hooks.json.example`
- `scripts/agent-lock`
- `scripts/agent_lock.py`
- `scripts/hooks/agent_lock_guard.py`
- `scripts/hooks/plan_required_guard.py` when `--plan-required-hooks claude-code` is selected
- `scripts/hooks/agent_capture_session.py`
- `scripts/hooks/agent_claim_session.py`
- `.codex/agents/*`
- `.claude/settings.json.example`
- `.claude/settings.json`
- `.claude/settings.local.json.example`
- `.claude/rules/*`
- `.claude/agents/*`
- `.claude/skills/*`
- `.mcp.json.example`
- `templates/nonshared/*`

## Safety

- Ordinary template files are never overwritten unless `--force` is passed. The repo-owned managed hook bundle follows its own structural reconciliation rules.
- The target root `README.md` is never created or overwritten by bootstrap.
- Project-owned create-only files such as `docs/agent/PROJECT_CONTEXT.md` and `.agents/runtime/.gitignore` are never overwritten and are reported as `preserve`.
- Bootstrap does not create, append, merge, or overwrite the target root `.gitignore`; adopting repositories keep that policy file under their own control.
- Identical files are reported as `identical` and are not rewritten.
- Overwritten files can be backed up with `--backup` under a UTC timestamp with microsecond precision.
- The script refuses writes outside the target path.
- Symlinks in the template source tree are rejected instead of copied.
- Local, dangerous, or user-home examples stay under `.example` files or `templates/nonshared/`.
- `--force` never overrides managed-hook `manual_required` or `disabled_by_owner` outcomes.
- Managed config and executable assets are changed in one recorded transaction. Unknown or adopter-modified managed assets are not overwritten automatically.
- A second bundle transaction is rejected before normal bootstrap mutation while an active transaction manifest exists.
- An incompatible installed-state schema blocks apply before managed files are copied.
- The installed-state report never emits Git revision, branch, authoring host, or absolute state-file path.
- Public release publication must increase `release_version` whenever public distributed content changes; equal versions are valid only for unchanged content.

## Managed agent-lock hook bundle

Bootstrap reconciles active project-local Codex and Claude Code hook bundles by default. It never changes user-home config or trust records. Select one agent with `--agent-lock-hooks codex` or `--agent-lock-hooks claude-code`; use `--agent-lock-hooks none` to skip bundle handling.

With `none`, active project `.codex/hooks.json`, `.codex/config.toml`, `.claude/settings.json`, the agent-lock CLI/core, capture, edit guard and claim bridge are neither created nor overwritten by the normal template copy. Existing files are kept, including custom hooks and disabled features. This also stops the previous `none` behavior of copying the CLI and general Codex config; select the intended agent for standard installation/upgrade. Inactive templates inside the copied self skill remain distributable. Explicit plan-required opt-in may separately merge `.claude/settings.json`.

A mutating `none` apply records partial installation state; it does not validate the existing hooks against new documents. When it creates or overwrites root `AGENT_RULES.md`, `docs/agent/COORDINATION_GATE.md` or `docs/agent/SETUP.md`, it prints one advisory that the agent-lock bundle is neither updated nor compatibility-checked. This does not detect an actual incompatibility; dry-run, unchanged files and unrelated subsets do not trigger the advisory. Explicit plan-required opt-in may still update its separate bundle. Integrate instructions with the actual installed hooks before resuming work, regardless of the advisory.

To copy only documents under `docs/agent`, combine `--agent-lock-hooks none` with `--include 'docs/agent/*'`. To include the root common rules as well, use:

```bash
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --agent-lock-hooks none --include AGENT_RULES.md --include 'docs/agent/*' --dry-run
```

Review the dry-run and existing differences before applying. Use backups for any intended overwrite and integrate custom instructions manually. Including the common rules does not validate or upgrade old hooks.

Per-agent results are `created`, `upgraded`, `merged`, `already_configured`, `disabled_by_owner`, `manual_required`, `not_selected`, or `error`. Ambiguous JSON, Codex inline hooks, explicit hook disable, competing Codex Bash rewrite hooks, and unknown managed assets are no-write outcomes for that agent.

For Codex CLI, review `.codex/hooks.json` after bootstrap.
The project `.codex/` layer and the exact hook definition hash must be trusted before non-managed hooks run.
Use `/hooks` in Codex CLI to inspect hook sources and review / trust the guard bridge.
Then verify an allow fixture and a deny fixture before treating the guard as active hard-block coverage.

For Claude Code, inspect `.claude/settings.json` and verify that external managed policy permits project hooks. The guard targets `PreToolUse` for `Edit|Write|MultiEdit`; Bash and other uncaptured write paths remain outside the hard-block boundary.

Agent-lock accepts symlink-resolved repository targets, resolved legacy `/tmp`, and the canonical temporary root selected by `tempfile.gettempdir()` when the process starts. Repository identities keep their legacy relative hashes. Legacy `/tmp` claims keep version 2 and their existing `tmp` hash, while a supported non-legacy temporary root uses a version 3 record whose canonical `namespace_root` is bound into the hash. The registry remains under the adopting repository, so temporary-root claims coordinate only that repository's participants and are not machine-wide locks. A different process can validate an existing version 3 record without gaining permission to create claims under the other process's root. No claim and a same-session claim allow agent-lock to defer to platform permissions; another session's active, stale, or suspicious overlapping claim denies. Other repository-external targets remain denied. Do not use supported temporary roots for secrets or other non-shareable data.

Start Claude Code with the repository root as its working directory. Starting from a deeper directory such as `docs/` may prevent the repository-root `.claude/settings.json` from loading, so the SessionStart recorder and edit guard may not run. `${CLAUDE_PROJECT_DIR}` does not correct missing settings discovery. This release treats deeper-directory startup as outside the managed `agent-lock` protection boundary; user-home hooks and dedicated launch tooling require a separate approved plan.

Interrupted or completed transactions can be rolled back without replacing unrelated config entries:

```bash
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --recover-agent-lock-bundle
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --rollback-agent-lock-transaction <transaction-id>
```

Recovery and rollback require an existing target and a readable matching transaction manifest, and otherwise fail without changing installed state. If the selected transaction is already rolled back (`rollback_state: complete`), the command leaves installed state untouched, so repeating a rollback never revokes a later `complete` apply. Recovery also finalizes a leftover completed `active.json` into its completed transaction record so it cannot block later apply. A `manual_required` rollback is a real retry. An actual rollback or recovery records `invalidated` and keeps the previously installed release and validation contract; a prior `partial`/`invalidated` state also keeps its reason codes. When no prior state file exists, the result is version-less `invalidated`. An existing unreadable, unsafe, or incompatible state is preserved and remains fail-closed for human repair while the safety operation proceeds. A missing or invalid candidate `distribution.json` does not block a valid safety operation; the manifest problem is reported using the existing relation vocabulary for later repair.

If a guard blocks with stale, malformed, registry-unavailable, invalid target, or unparseable patch details, use:

```bash
scripts/agent-lock diagnose --path <target-path> --pretty
scripts/agent-lock list --pretty
```

Do not have an agent delete runtime lock records on its own. A human maintainer should inspect owner, path, timestamp, parse error, registry location, and stale / malformed evidence before approving any manual repair.

Before downgrading to a bundle whose CLI cannot address version 3 records, list and diagnose current claims. If an owned transaction was created under a different process temporary root, use `scripts/agent-lock release --token <token>` with the current CLI; it preflights all identity-consistent records matching that token before deletion. Never persist the token in a PLAN or shared log. Stop for human resolution if another owner, an unknown token, stale evidence, identity inconsistency, or release failure remains; do not auto-delete it or continue the downgrade.

## Managed plan-required hook bundle

Bootstrap can opt Claude Code into a separate plan-required hook bundle with `--plan-required-hooks claude-code`. The default is `none`.

The bundle installs `scripts/hooks/plan_required_guard.py` and merges a `.claude/settings.json` `PreToolUse(Edit|Write|MultiEdit)` group before the managed `agent_lock_guard.py` group when both are present. `warning-only` exits successfully while emitting a visible warning. `enforce` exits with code 2 for non-plan edits that lack exactly one executable covering PLAN.

The guard allows edits under `plans/*.md` so agents can create or repair the required plan. For non-plan targets, the matching PLAN must not be Draft or planning-only, must name a primary executor, must have `Blocking unresolved decisions: None`, must not have a stale matrix status or unresolved blocking agreement row, and must explicitly mention the target path in planned ownership or work-file activity sections.

With both bundles active, a symlink-resolved `Edit`, `Write`, or `MultiEdit` under legacy `/tmp` or the process's canonical normal temporary root must pass both executable-PLAN coverage and agent-lock conflict checks before platform permissions decide the actual write. Repository-external structured edits outside those roots remain outside coverage and are denied.

Bash writes, uncaptured tools, user-home hooks, and Claude Code sessions started below the repository root are outside this first slice. Treat false positives by switching back to `warning-only` or removing the opt-in group from active `.claude/settings.json`; do not loosen the planning policy silently.
