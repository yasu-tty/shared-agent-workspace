# Design decisions

## Shared rules

この skill は、Codex と Claude Code の **共通コアを先に置く** 方針です。判断に迷う場合は、まず `AGENT_RULES.md`, `docs/agent/`, `plans/`, `.agents/skills/` に寄せ、agent 固有ディレクトリには薄い adapter だけを置きます。

## Canonical source

- 共通規約の正本は `AGENT_RULES.md`
- startup skill の canonical source は `.agents/skills/bootstrap-agent-repo/`
- 展開されるテンプレート本文は `.agents/skills/bootstrap-agent-repo/assets/templates/`
- Claude 側の同名 skill は、shared skill を使いやすくするための薄いアダプタ

## Adapter boundary

- Codex 固有:
  - `AGENTS.md`
  - `.codex/config.toml`
  - `.codex/agents/*.toml`
  - `.codex/hooks.json.example`
- Claude Code 固有:
  - `CLAUDE.md`
  - `.claude/settings*.json.example`
  - `.claude/rules/*.md`
  - `.claude/agents/*.md`
  - `.claude/skills/*`
- 共通:
  - `AGENT_RULES.md`
  - `.agents/PLANS.md`
  - `.agents/skills/*`
  - `plans/`
  - `docs/agent/`
  - `.mcp.json.example`
- 導入先 repo 管理:
  - `README.md`
    - repo 本体の説明として扱う
    - bootstrap は作成・上書きしない
  - `docs/agent/PROJECT_CONTEXT.md`
    - bootstrap は未作成時に作成する
    - 再適用時は `preserve` として扱い、`--force` でも上書きしない

## Safety defaults

- hooks, MCP, local settings は `.example` を優先する
- 既存ファイルはデフォルトで上書きしない
- root `README.md` は配布テンプレートに含めず、bootstrap では作成・上書きしない
- project-owned create-only files は `--force` でも上書きしない
- 強い副作用がある操作は明示実行前提
- bootstrap の再適用は `--force --backup` を使う
- template source tree に symlink がある場合は拒否する
- template 保守時は `--check-root-sync` で root と `assets/templates/` の同期漏れを検知する

## Operational model

- 新規 repo では dry-run 後に `--yes` で適用する
- 既存 repo では skip / identical / overwrite の結果を確認し、root `README.md` が対象に含まれないことを確認してから `--force` を使う
- `preserve` は project-owned file が意図通り保持されたことを示す
- 共有できる規約や plan は共通コアに戻す
- 個人差分、権限が強い設定、環境依存の設定は nonshared sample に留める

## Distribution release and installed state

- workspace release の正本は `distribution.json` とする
- `release_version` は public distributed content が変わるたびに増加させ、Git provenance から生成しない
- `validation_contract_version` は self-check の解釈または必須 fixture が変わる場合だけ増加させる
- `SKILL.md` metadata、agent-lock bundle version、report version は component/schema version であり、workspace update 判定には使わない
- installed state は `complete`, `partial`, `invalidated` を区別し、状態不明の旧環境は `legacy-unknown` とする
- adopter-owned tests は bootstrap で上書きしない
- downgrade は明示指定なしでは拒否し、解釈不能な state は fail closed とする
- installed state は公開互換metadataだけを含むため、導入先でtrack/shareする
