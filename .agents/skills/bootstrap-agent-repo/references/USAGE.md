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

`docs/agent/PROJECT_CONTEXT.md` and `.agents/runtime/.gitignore` are project-owned create-only files. Bootstrap creates them when missing, then reports them as `preserve` on later runs and never overwrites them, even with `--force`.

The target root `README.md` is project-owned and is not distributed by bootstrap.

Keep repository-specific context in `docs/agent/PROJECT_CONTEXT.md`. Treat other unexpected differences as template maintenance work.

## Copy a subset

```bash
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --include 'docs/agent/*' --dry-run
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --exclude '.claude/*' --yes
```

Patterns are matched against repo-relative POSIX paths.
The managed hook bundle is still reconciled by default. Add `--agent-lock-hooks none` for a strictly limited file-only operation.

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
- `.agents/skills/feature-planning/`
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

## Managed agent-lock hook bundle

Bootstrap reconciles active project-local Codex and Claude Code hook bundles by default. It never changes user-home config or trust records. Select one agent with `--agent-lock-hooks codex` or `--agent-lock-hooks claude-code`; use `--agent-lock-hooks none` to skip bundle handling.

Per-agent results are `created`, `upgraded`, `merged`, `already_configured`, `disabled_by_owner`, `manual_required`, `not_selected`, or `error`. Ambiguous JSON, Codex inline hooks, explicit hook disable, competing Codex Bash rewrite hooks, and unknown managed assets are no-write outcomes for that agent.

For Codex CLI, review `.codex/hooks.json` after bootstrap.
The project `.codex/` layer and the exact hook definition hash must be trusted before non-managed hooks run.
Use `/hooks` in Codex CLI to inspect hook sources and review / trust the guard bridge.
Then verify an allow fixture and a deny fixture before treating the guard as active hard-block coverage.

For Claude Code, inspect `.claude/settings.json` and verify that external managed policy permits project hooks. The guard targets `PreToolUse` for `Edit|Write|MultiEdit`; Bash and other uncaptured write paths remain outside the hard-block boundary.

Agent-lock accepts symlink-resolved repository targets and `/tmp` targets. Repository identities keep their legacy relative hashes; `/tmp` identities use a separate `tmp` namespace and domain-separated hash. The registry remains under the adopting repository, so `/tmp` claims coordinate only that repository's participants and are not machine-wide locks. No claim and a same-session claim allow agent-lock to defer to platform permissions; another session's active, stale, or suspicious overlapping claim denies. Other repository-external targets remain denied. Do not use `/tmp` for secrets or other non-shareable data.

Start Claude Code with the repository root as its working directory. Starting from a deeper directory such as `docs/` may prevent the repository-root `.claude/settings.json` from loading, so the SessionStart recorder and edit guard may not run. `${CLAUDE_PROJECT_DIR}` does not correct missing settings discovery. This release treats deeper-directory startup as outside the managed `agent-lock` protection boundary; user-home hooks and dedicated launch tooling require a separate approved plan.

Interrupted or completed transactions can be rolled back without replacing unrelated config entries:

```bash
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --recover-agent-lock-bundle
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --rollback-agent-lock-transaction <transaction-id>
```

If a guard blocks with stale, malformed, registry-unavailable, invalid target, or unparseable patch details, use:

```bash
scripts/agent-lock diagnose --path <target-path> --pretty
scripts/agent-lock list --pretty
```

Do not have an agent delete runtime lock records on its own. A human maintainer should inspect owner, path, timestamp, parse error, registry location, and stale / malformed evidence before approving any manual repair.

Before downgrading to a bundle whose CLI cannot address `tmp` namespace records, list and diagnose current claims, then release only owned `tmp` claims with the current CLI. Stop for human resolution if another owner, stale evidence, or suspicious metadata remains; do not auto-delete it or continue the downgrade.

## Managed plan-required hook bundle

Bootstrap can opt Claude Code into a separate plan-required hook bundle with `--plan-required-hooks claude-code`. The default is `none`.

The bundle installs `scripts/hooks/plan_required_guard.py` and merges a `.claude/settings.json` `PreToolUse(Edit|Write|MultiEdit)` group before the managed `agent_lock_guard.py` group when both are present. `warning-only` exits successfully while emitting a visible warning. `enforce` exits with code 2 for non-plan edits that lack exactly one executable covering PLAN.

The guard allows edits under `plans/*.md` so agents can create or repair the required plan. For non-plan targets, the matching PLAN must not be Draft or planning-only, must name a primary executor, must have `Blocking unresolved decisions: None`, must not have a stale matrix status or unresolved blocking agreement row, and must explicitly mention the target path in planned ownership or work-file activity sections.

With both bundles active, a symlink-resolved `/tmp` `Edit`, `Write`, or `MultiEdit` must pass both executable-PLAN coverage and agent-lock conflict checks before platform permissions decide the actual write. Non-`/tmp` repository-external structured edits remain outside coverage and are denied.

Bash writes, uncaptured tools, user-home hooks, and Claude Code sessions started below the repository root are outside this first slice. Treat false positives by switching back to `warning-only` or removing the opt-in group from active `.claude/settings.json`; do not loosen the planning policy silently.
