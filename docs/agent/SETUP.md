# Setup

## 1. この文書の位置づけ

この文書は初期有効化ガイドである。作業時の core rules と workflow rehydration は `AGENT_RULES.md` の「作業時の core rules と workflow rehydration」を正とする。

## 2. 安全な初期有効化

### Codex
- `.codex/config.toml` を調整する
- `.codex/hooks.json` は project-root 基準の managed `agent-lock` bundle として既定で配置される
- hook コマンドは実行時 cwd から上方向に「対象 hook script と root marker（`AGENT_RULES.md` または `.git` / `.hg` / `.sl`）の組」を探索して project root を解決する。Git コマンドや Git worktree は不要
- root を解決できない場合、SessionStart 記録は警告のみで終了し、`Edit|Write` の pre-edit guard は `managed_root_unresolved` で fail closed し、`Bash` の claim-session bridge は書き換えを行わない
- `.codex/config.toml` の `project_root_markers` には `AGENT_RULES.md` が含まれ、VCS marker のない導入先でも project layer を認識できる
- bootstrap は既存の安全な project-local hook を保持して managed group だけを追加する。inline hook、明示 disable、競合する Bash rewrite、未知の managed entry / asset は書き換えず `manual_required` にする
- Codex CLI では project `.codex/` layer と hook definition hash を trust し、`/hooks` で guard bridge が有効であることを確認する
- claim なし fixture が allow され、claim あり fixture が deny されて対象 file が未変更であることを確認してから hard-block coverage とみなす
- `.codex/agents/*.toml` を必要に応じて有効化・編集する

### Claude Code
- `.claude/settings.json` は `${CLAUDE_PROJECT_DIR}` 基準の managed `agent-lock` bundle として既定で配置される
- bootstrap は既存の安全な project-local hook を保持し、`disableAllHooks: true` や未知の managed entry がある場合は書き換えない
- Claude Code はリポジトリ直下を作業ディレクトリとして起動する。`docs/` など、リポジトリ直下より深いディレクトリから起動すると、リポジトリ直下の `.claude/settings.json` が読み込まれず、SessionStart の記録処理とファイル編集前の競合確認処理が実行されない場合がある
- `${CLAUDE_PROJECT_DIR}` は設定ファイルが読み込まれた後のコマンド位置を安定させるための値であり、深いディレクトリから起動した際にリポジトリ直下の設定ファイルを自動発見させるものではない。この条件では `agent-lock` による保護を主張しない
- `agent-lock` の pre-edit guard を有効化する場合は、`PreToolUse` の `Edit|Write` hook が意図した project だけで有効になることを確認する
- `.claude/settings.local.json.example` は個人用として使う
- `.claude/rules/` と `.claude/agents/` を必要に応じて調整する

### MCP
- `.mcp.json.example` を必要な範囲だけ `.mcp.json` にコピーする

## 3. Project context

Bootstrap 後、multi-agent work の前に `docs/agent/PROJECT_CONTEXT.md` を repo 用に更新する。
このファイルは導入先 repo が管理する共有コンテキストであり、bootstrap は未作成時に作成するが、再適用時は上書きしない。

`PROJECT_CONTEXT.md` には、導入先 repo が必要とするデータ取扱方針や、ログ出力・外部ツール利用などの repo 固有ルールを書く。
共有すべきでない値そのものは書かない。

## 4. startup skill

repo 初期化や標準構成の展開には、共通 canonical skill である
`.agents/skills/bootstrap-agent-repo/` を使う。

Claude 側では `.claude/skills/bootstrap-agent-repo/` が薄いアダプタとして同梱されている。

### 推奨コマンド

```bash
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --dry-run
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --yes
```

既定では Codex と Claude Code の managed `agent-lock` bundle をreconcileする。片方だけを対象にする場合は `--agent-lock-hooks codex` または `--agent-lock-hooks claude-code`、hook bundleを扱わない限定作業では `--agent-lock-hooks none` を指定する。

既存ファイルをテンプレートで更新する場合だけ、差分確認後に以下を使う。

```bash
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --force --backup --yes
```

古い skill 更新を既存 repo に再適用する場合は、まず `.agents/skills/bootstrap-agent-repo/references/USAGE.md` の再適用フローを使い、`--check-root-sync` と再適用後のバックアップ比較まで実施する。

bootstrap のテンプレート本文は `.agents/skills/bootstrap-agent-repo/assets/templates/` にある。
導入先 repo の root `README.md` はこの配布テンプレートに含めない。
`SKILL.md` は短い入口に留め、詳細な使用方法や設計判断は `references/` に置く。

Bootstrap 後、multi-agent work の前に `docs/agent/PROJECT_CONTEXT.md` を更新し、`docs/agent/OWNERSHIP.md` の placeholder を repo 用に置き換え、`docs/agent/HANDOFF_PROTOCOL.md` を確認する。
このテンプレート自体を保守する場合は、root files と `.agents/skills/bootstrap-agent-repo/assets/templates/` を同期させる。

## 5. 非共有サンプル

以下は commit 前提ではなく、必要時に各自が採用する。

- `templates/nonshared/user-home/`
- `templates/nonshared/project-local/`
- `templates/nonshared/admin/`

## 6. ローカルファイルと秘密情報の保護

`.agents/runtime/.gitignore` は agent の実行時データを共有対象にしないための保護ファイルである。
bootstrap は未作成時にこのファイルを作成するが、再適用時は既存内容を上書きしない。

導入先 repo では、repo 直下の `.gitignore` が次のような共有すべきでないファイルを無視しているか確認する。
bootstrap は repo 直下の `.gitignore` を自動で追記・統合・上書きしない。

- agent の実行時データ: `.agents/runtime/locks/`, `.agents/runtime/agent-sessions/`
- Codex のローカル履歴・資格情報: `.codex/auth.json`, `.codex/history.jsonl`, `.codex/log/`, `.codex/cache/`, `.codex/sessions/`
- Claude Code のローカル設定・履歴: `.claude/settings.local.json`, `CLAUDE.local.md`, `.claude.json`, `.claude/projects/`, `.claude/debug/`
- ローカル連携設定や秘密情報: `.mcp.json`, `.env`, `.env.*`, `secrets/**`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `id_rsa`, `id_ed25519`

`.env.example` や `secrets/**/*.example` のような共有可能な例示ファイルは、必要に応じて追跡できるように例外指定する。
project-local `.codex/hooks.json` と `.claude/settings.json` は秘密情報を含まない managed hook 設定として共有可能である。導入先がこれらをローカル専用にする場合は明示的に ignore して `--agent-lock-hooks none` または手動運用へ切り替える。ignore ルールは基本的な事故防止であり、秘密情報の検出や外部の秘密情報管理の代わりにはならない。

bootstrap transaction が中断した場合は、通常実行を繰り返さず次でexact-known stateをrollbackする。

```bash
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --recover-agent-lock-bundle
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --rollback-agent-lock-transaction <transaction-id>
```

## 7. agent-lock guard の復旧

`agent-lock guard` は read-only の事前確認であり、hook が捕捉した編集 tool call に対してだけ hard block できる。
filesystem 全体の強制や shell 経由の全書き込み防止ではない。

guard が `active_conflict`, `stale_candidate`, `suspicious_lock`, `invalid_target_path`, `registry_unavailable`, `unparseable_patch` などで拒否した場合、agent は自分で runtime lock を削除しない。
まず次を確認する。

```bash
scripts/agent-lock diagnose --path <target-path> --pretty
scripts/agent-lock list --pretty
```

human maintainer は owner、path、timestamp、registry location、parse error、stale / malformed evidence を確認し、必要な場合だけ明示承認のうえで手動修復または削除する。
hook bridge / parser / registry behavior が壊れている場合は、opt-in の hook 設定を無効化または戻し、既存の advisory `claim` / `release` CLI を残したまま復旧する。
