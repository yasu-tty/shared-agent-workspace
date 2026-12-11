# shared-agent-workspace

Codex と Claude Code が同じ repository を参照し、計画、責務分担、handoff、検証結果を共有しながら協調コーディングするための workspace template です。

Codex と Claude Code のどちらも、案件に応じて計画、実装、レビュー、検証を担当できます。担当と実行方法は固定せず、案件ごとの PLAN、ownership、routing に記録します。

## 主な機能

- Codex / Claude Code 共通規約の一元管理
- `plans/*.md` による計画、進捗、レビュー結果、handoff の永続化
- ownership、agent availability、execution mode、file ownership の明文化
- 新規 / 既存 repository への安全なテンプレート導入・再適用
- `agent-lock` による agent 間の編集競合確認
- Claude Code `plan-required` guard による未計画編集の制御
- project-owned file、非共有設定、runtime data の分離
- bootstrap backup、rollback、root / template sync の支援
- Git履歴に依存しない公開release manifestと導入状態の追跡
- 完全適用後の読み取り専用自己チェックと、旧テストの手動移行を促す注意情報

## 正本文書

共通規約と workflow rehydration の正本は `AGENT_RULES.md` です。

作業開始時は次を入口として確認します。

- `AGENT_RULES.md`
- `AGENTS.md`
- `CLAUDE.md`
- `docs/agent/PROJECT_CONTEXT.md`
- 対象の `plans/*.md`
- `docs/agent/SETUP.md`

## 導入

### 1. 必要な skill を配置する

管理対象 repository に次の canonical skill を配置します。

```text
<target repo>/.agents/skills/bootstrap-agent-repo/
<target repo>/.agents/skills/feature-planning/
```

### 2. repository root で agent を起動する

Codex または Claude Code は、管理対象 repository の root directory から起動します。

### 3. 導入を依頼する

```text
以下を読んだうえで、このプロジェクトに協調コーディング用の構成を導入してください。

- .agents/skills/bootstrap-agent-repo/SKILL.md
- .agents/skills/feature-planning/SKILL.md
```

bootstrap script を直接使う場合:

```bash
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py \
  --target . \
  --dry-run

python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py \
  --target . \
  --yes
```

## 既存 repository への再適用

再適用では、最初に dry-run で変更対象を確認します。

```text
以下を読んだうえで、dry-run で差分を確認してください。

root README.md が作成・上書き対象に含まれず、
docs/agent/PROJECT_CONTEXT.md が preserve されることを確認してから、
協調コーディング用の構成を再適用してください。

- .agents/skills/bootstrap-agent-repo/SKILL.md
- .agents/skills/feature-planning/SKILL.md
```

template-owned file を更新する場合:

```bash
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py \
  --target . \
  --dry-run

python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py \
  --target . \
  --check-root-sync

python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py \
  --target . \
  --force \
  --backup \
  --yes
```

再適用後は `.agents/bootstrap-backups/<timestamp>/` と更新後のファイルを比較します。

bootstrap は `distribution_state` report で、候補releaseと導入状態を表示します。状態ファイルがない旧環境は `legacy-unknown` であり、最新版とはみなしません。全管理対象を正常に適用できた場合だけ `.agents/shared-agent-workspace-install.json` に `complete` を記録し、一部適用や実際に処理するrollback/recoveryは `partial` / `invalidated` として扱います。完了済みtransactionの再rollbackはinstalled stateを変更せず、解釈不能な既存stateは上書きせずfail closedを維持します。

公開releaseは `.agents/skills/bootstrap-agent-repo/distribution.json` を正本とし、Git commit ID、skill metadata version、bundle versionはworkspace更新判定に使用しません。

完全適用後は `python3 .agents/skills/bootstrap-agent-repo/scripts/self_check.py --target .` で管理対象の状態と一時ルート契約を読み取り専用で検証します。JSON の `managed_validation` が合否、`adopter_test_advisories` が旧テンプレート由来かもしれないテスト名の注意情報です。名前が一致しても自動削除・上書きはせず、内容を手動で比較してください。詳細は [利用手順](.agents/skills/bootstrap-agent-repo/references/USAGE.md) を参照してください。

## Claude Code plan-required guard

Claude Code の `plan-required` guard は opt-in です。

`enforce` で有効化して再適用する場合は、次の内容をプロンプトへ追加します。

```text
Claude Code の plan-required guard を enforce で有効化してください。

bootstrap では次を指定してください。

- --agent-lock-hooks claude-code
- --plan-required-hooks claude-code
- --plan-required-mode enforce

詳細な適用条件、保護範囲、復旧方法は以下を確認してください。

- .agents/skills/bootstrap-agent-repo/references/USAGE.md
- .agents/skills/bootstrap-agent-repo/references/POST_BOOTSTRAP_CHECKLIST.md
```

`plan-required` は Claude Code の対象 structured edit tool に対する project-local guard です。filesystem 全体の強制ではありません。詳細な境界は `.agents/skills/bootstrap-agent-repo/references/USAGE.md` を正とします。

## Bootstrap 後に整えること

1. `docs/agent/PROJECT_CONTEXT.md` に repository 固有の情報を記録する
2. `docs/agent/OWNERSHIP.md` の placeholder を実際の担当へ置き換える
3. `docs/agent/AGENT_ROLES.md` で agent / human の役割を割り当てる
4. `.codex/config.toml` と Claude Code の project settings を確認する
5. `.mcp.json.example` から必要な設定だけを採用する
6. `plans/template.md` から最初の案件 PLAN を作成する
7. multi-agent work 前に coordination gate と handoff protocol を確認する

repository 固有コンテキストやデータ取扱方針は `docs/agent/PROJECT_CONTEXT.md` に集約します。共有できない値そのものは記録しません。

## 主要構成

| Path | 役割 |
|---|---|
| `AGENT_RULES.md` | Codex / Claude Code 共通規約の正本 |
| `.agents/PLANS.md` | PLAN の形式と状態遷移 |
| `plans/` | 案件ごとの計画、進捗、レビュー、handoff |
| `docs/agent/` | setup、ownership、roles、coordination、testing |
| `.agents/skills/bootstrap-agent-repo/` | 導入・再適用の canonical skill |
| `.agents/skills/feature-planning/` | file-changing work の計画 workflow |
| `AGENTS.md`, `.codex/` | Codex adapter |
| `CLAUDE.md`, `.claude/` | Claude Code adapter |
| `scripts/hooks/` | project-local hook scripts |
| `templates/nonshared/` | user-home、project-local、admin 用の非共有例 |

詳細は `docs/agent/COMPONENT_INVENTORY.md` を参照してください。

この repository の保守では、[PLAN整合性の手動チェック](docs/agent/PLAN_CONSISTENCY_CHECKS.md)で記録漏れを確認できます。読み取り専用の補助ツールで、bootstrapの配布対象には含まれません。

## Project-owned file

次のファイルは導入先 repository が管理します。

- root `README.md`
- `docs/agent/PROJECT_CONTEXT.md`
- `.agents/runtime/.gitignore`

root `README.md` は bootstrap の配布対象外です。

`docs/agent/PROJECT_CONTEXT.md` と `.agents/runtime/.gitignore` は、未作成時だけ作成され、再適用時には上書きされません。

## 安全性と復旧

- 既存ファイルは既定では上書きしない
- template 更新時は `--force --backup` を使用する
- source tree 内の symlink はコピーしない
- user-home config や trust record は自動変更しない
- runtime lock や session record は共有対象にしない
- `.agents/shared-agent-workspace-install.json` は秘密情報やGit provenanceを含まない公開互換metadataとして導入先でtrack/shareする
- agent は他者の runtime lock を独断で削除しない
- guard の誤検知や運用障害時は、詳細文書に従って opt-in 設定を戻す

詳細な導入、復旧、制約は次を参照してください。

- `docs/agent/SETUP.md`
- `.agents/skills/bootstrap-agent-repo/references/USAGE.md`
- `.agents/skills/bootstrap-agent-repo/references/POST_BOOTSTRAP_CHECKLIST.md`
- `docs/agent/HANDOFF_PROTOCOL.md`
- `docs/agent/COORDINATION_GATE.md`
