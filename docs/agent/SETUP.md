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
- `agent-lock` の pre-edit guard を有効化する場合は、`PreToolUse` の `Edit|Write|MultiEdit` hook が意図した project だけで有効になることを確認する
- `plan-required` guard は opt-in であり、`PreToolUse` の `Edit|Write|MultiEdit` に対して、non-plan file 編集前に実行可能な `plans/*.md` が対象 file を明示しているか確認する
- `plan-required` guard は Bash 経由の書き込み、OS / filesystem 全体の強制、深いディレクトリ起動で読み込まれない `.claude/settings.json` までは保護しない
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

Claude Code の plan-required guard は既定では有効化しない。導入する場合は、まず `warning-only` で警告だけを出し、fixture と実運用確認後に必要なら `enforce` を明示する。

```bash
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --agent-lock-hooks claude-code --plan-required-hooks claude-code --plan-required-mode warning-only --yes
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --agent-lock-hooks claude-code --plan-required-hooks claude-code --plan-required-mode enforce --yes
```

`plan-required` と `agent-lock` を両方有効にした場合、Claude Code の `PreToolUse` では `plan_required_guard.py` が `agent_lock_guard.py` より先に評価される。これにより、未計画の編集は path claim conflict より前に plan-required の理由で警告または拒否される。

両方を有効にした構成では、`Edit` / `Write` / `MultiEdit` の symlink-resolved `/tmp` target は plan-required の PLAN coverage と agent-lock の claim conflict の両方を通過した場合だけ後段の platform permission 判定へ進む。agent-lock に claim がない場合と同一 session の claim は許可し、他 session の active / stale / suspicious claim は拒否する。`/tmp` 以外の repository-external structured edit は引き続き拒否する。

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

agent-lock の claim registry は repository-local であり、`/tmp` claim も同じ repo の参加者だけを調整する。別 repository や未捕捉 process に対する machine-wide exclusion ではなく、実際の書き込み可否は Codex / Claude Code / OS の platform permission が決める。`/tmp` は共有 scratch 領域になり得るため、秘密情報や共有不可データを置かず、避けられない場合も project のデータ取扱方針と restrictive file mode に従う。

version 2 record は `repo` / `tmp` namespace を明示し、legacy version 1 record は `repo` として読み取る。version 2以前の CLI へ downgrade する前に `scripts/agent-lock list` と `diagnose` で `tmp` claim を確認し、自分が所有する claim を current CLI で release する。他 owner、stale、suspicious な `tmp` claim が残る場合は自動削除せず、human resolution まで downgrade を停止する。

## 8. plan-required guard の復旧

`plan-required guard` は Claude Code の標準編集 tool call に対する project-local の事前確認であり、filesystem 全体の強制ではない。Bash 書き込み、未捕捉 tool、repo root より深いディレクトリから起動して `.claude/settings.json` が読み込まれない場合は first slice の対象外である。

guard が `plan_required_missing`, `target_not_planned`, `plan_not_executable`, `ambiguous_plan_match`, `target_locked`, `invalid_target_path`, `invalid_hook_input`, `plan_scan_failed` などで警告または拒否した場合、まず該当 `plans/*.md` に実行可能な routing、blocking decision がない状態、対象 file の planned ownership を記録する。`/tmp` 配下の scratch file も structured edit では編集として扱い、無条件には許可しない。必要な場合は symlink 解決後の absolute path を PLAN の `Planned files` または `File ownership claims` に明示する。`/tmp` 以外の repository-external target は first slice の coverage 外として拒否する。

誤検知や運用障害がある場合は、`warning-only` に戻すか、bootstrap を `--plan-required-hooks none` のまま使って active `.claude/settings.json` から plan-required の managed group を手動で外す。hard-block coverage を主張する前に、plan file 編集が許可され、未計画 non-plan 編集が拒否され、実行可能 PLAN に明示された対象だけが許可されることを確認する。
