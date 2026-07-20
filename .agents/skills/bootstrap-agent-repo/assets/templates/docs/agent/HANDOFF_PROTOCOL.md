# Handoff Protocol

## Purpose

This protocol defines what agents share at work start, during progress, when scope changes, and at completion. Use it to prevent silent overlap, unclear ownership, and unsafe conflict resolution.

## When to use this protocol

- More than one agent or human is working in the repository.
- A change touches multiple files, ownership areas, or shared components.
- Work is handed from planning to implementation, implementation to review, or implementation to test.
- A task affects public API, schema, auth, billing, deployment, CI, or test strategy.
- An agent finds an issue outside the assigned scope.

## Continuity checkpoint

`AGENT_RULES.md` が定義する継続対話では、work start、progress、completion、review handoff の各記録に、再開可能な continuity checkpoint を含める。継続対話でない場合はこれらの field を `Not applicable` としてよい。

checkpoint には次を記録する。

- `Continuity record path`: 会話履歴ではない、承認済みの source of truth
- `Safe-record status`: `recorded-safe-summary`、`transient-no-save`、`awaiting-record-path`、`unsafe-to-record` のいずれかと、必要なら短い理由。`transient-no-save` と `unsafe-to-record` では user content、派生要約、安全に記録できない値を含めず、必要最小限の非内容の作業状態だけを記録する
- `Content source / completeness`: user statement、agent hypothesis、external fact、unconfirmed の区別と、complete / partial / pending-confirmation
- `Last recorded input`: 機微な値を再掲しない、最後に安全に記録した入力の短い識別
- `Last updated`: checkpoint の更新日時または更新 marker
- `Unrecorded constraints`: 記録しなかった情報の種類や制約。秘密値や個人情報そのものは書かない
- `Next resume point`: 再開時に最初に行う具体的な質問、判断、実装、検証

handoff、session resume、model 変更では checkpoint を先に読み、記録済み内容を再質問せず `Next resume point` から再開する。安全な保存先がない、user が no-save を指定した、または data-handling policy 上保存できない場合は、会話履歴を durable な正本として扱わず、内容を含まない必要最小限の制約を checkpoint または handoff note に明記する。user が作業状態、metadata、または agent 管理下の一切の記録も残さないよう明示した場合は checkpoint や handoff note を作成・更新せず、確実な resume / handoff はできないものとして扱う。

## Work start declaration

```text
[Work Start]
Agent:
Task:
Goal:
Planned files:
Owned area:
Out of scope:
Dependencies:
Expected tests:
Completion criteria:
Risk level:
Continuity record path:
Safe-record status:
Content source / completeness:
Last recorded input:
Last updated:
Unrecorded constraints:
Next resume point:
```

## Progress update

```text
[Progress Update]
Agent:
Current status:
Files changed so far:
Unexpected findings:
Scope changes:
Questions for other agents:
Next step:
Continuity record path:
Safe-record status:
Content source / completeness:
Last recorded input:
Last updated:
Unrecorded constraints:
Next resume point:
```

## Scope expansion request

```text
[Scope Expansion Request]
Agent:
Original scope:
Requested additional files/areas:
Reason:
Impact:
Risk:
Owner/reviewer needed:
Can proceed without approval: yes/no
```

## Blocker report

```text
[Blocker]
Agent:
Task:
Blocked on:
Files/areas affected:
What was tried:
Risk if ignored:
Owner/reviewer needed:
Suggested next step:
```

## Completion report

```text
[Completion]
Agent:
Summary:
Files changed:
Behavior changed:
Tests run:
Tests not run:
Known issues:
Follow-up tasks:
Handoff notes:
Continuity record path:
Safe-record status:
Content source / completeness:
Last recorded input:
Last updated:
Unrecorded constraints:
Next resume point:
```

## Review handoff

```text
[Review Handoff]
Agent:
Change summary:
Files changed:
Ownership areas:
Risk level:
Specific review requests:
Tests and validation:
Known gaps:
Rollback notes:
Continuity record path:
Safe-record status:
Content source / completeness:
Last recorded input:
Last updated:
Unrecorded constraints:
Next resume point:
```

## Conflict handling

- If multiple agents may edit the same file, confirm ownership and planned files before implementation.
- If a conflict happens, state which change intent takes priority before continuing implementation.
- If one side's change is discarded, record the reason.
- Do not resolve merge conflicts opportunistically without understanding both agents' intent.
- Do not hide conflict resolution inside unrelated formatting or refactoring.
- If intent is unclear, stop and request the primary owner or review owner decision.

## Examples

```text
[Work Start]
Agent: Feature implementation agent
Task: Add input validation for Example feature
Goal: Reject invalid Example payloads before persistence
Planned files: src/example/validator.*, tests/example/validator.*
Owned area: Example feature
Out of scope: Public API shape, database schema, shared UI components
Dependencies: Ownership matrix row for Example feature
Expected tests: Focused validator tests
Completion criteria: Invalid payloads fail with documented errors; existing valid cases pass
Risk level: Medium
```

```text
[Scope Expansion Request]
Agent: Test and quality agent
Original scope: Add regression tests for Example validator
Requested additional files/areas: Shared test fixture factory
Reason: Existing fixture cannot represent the invalid state under test
Impact: Shared tests may be affected
Risk: Medium
Owner/reviewer needed: Example owner and test owner
Can proceed without approval: no
```
