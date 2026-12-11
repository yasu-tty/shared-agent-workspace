# Setup

## 1. この文書の位置づけ

この文書は初期有効化ガイドである。作業時の core rules と workflow rehydration は `AGENT_RULES.md` の「作業時の core rules と workflow rehydration」を正とする。

## 2. 安全な初期有効化

### Codex
- `.codex/config.toml` を調整する
- `.codex/config.toml` は既定で Permission Profile `agent-runtime`（`default_permissions = "agent-runtime"`）を使う。sandbox 書き込みは `.agents/runtime/locks` と `.agents/runtime/agent-sessions` の2箇所だけに許可され、`.agents/runtime/.gitignore` を含む他の `.agents/**`、`.codex/**`、`.git/**` は read-only のまま維持される
- Permission Profile は legacy `sandbox_mode` と併用しない。公式マニュアルでは、読み込まれるいずれかの config layer（user-home `~/.codex/config.toml` を含む）に `sandbox_mode` があると、`default_permissions` ではなく legacy sandbox 設定が使われる。profile を有効にする場合は、読み込まれる全 layer から `sandbox_mode` を削除またはコメントアウトする。旧設定へ戻す場合は `default_permissions` と `[permissions.agent-runtime]` ブロックを削除し、`sandbox_mode = "workspace-write"` を復元する
- 導入後の precedence 確認は3段階で行う。(1) 有効な config source を決定的に手動 inventory する。検証済みの `codex-cli 0.144.5` では `codex doctor`（`--all` / `--json` を含む）が `$CODEX_HOME/config.toml` と汎用的な sandbox 状態しか報告せず、system / selected-profile / 各 project layer や有効な permission profile 名を列挙しない。したがって `codex doctor` を loaded-source / profile の完全な診断として扱わず、補助的なヒントに留める。手動 inventory は公式 precedence が読み込む全 source を明示的に対象にする: システム設定 `/etc/codex/config.toml`、user-home `$CODEX_HOME/config.toml`（既定 `~/.codex/config.toml`）、`--profile` 選択時の `$CODEX_HOME/<name>.config.toml`、および filesystem root から cwd までの各ディレクトリの trusted project `.codex/config.toml`（中間層を1つも飛ばさない）。project layer は cwd から root へ各階層を辿って列挙する（例: `d=$(pwd); layers=; while :; do layers="$d/.codex/config.toml $layers"; [ "$d" = / ] && break; d=$(dirname "$d"); done` で `$layers` を組み立て、`/etc/codex/config.toml`、`"${CODEX_HOME:-$HOME/.codex}/config.toml"`、`"${CODEX_HOME:-$HOME/.codex}"/*.config.toml`、`$layers` を検査対象にする）。各 source の `sandbox_mode` 有無は行頭 anchor の bare-key grep では判定しない — TOML は leading whitespace とクォート付きキーを同じ top-level key として受理し、`  sandbox_mode = "workspace-write"`、`"sandbox_mode" = "workspace-write"`、`'sandbox_mode' = "workspace-write"` はすべて `sandbox_mode` と解釈されるため、`grep -n "^sandbox_mode"` はこれらを見逃す。definitive には各 source を TOML として parse し top-level `sandbox_mode` key の有無で判定する（例: `python3 -c 'import tomllib,sys; print("sandbox_mode" in tomllib.load(open(sys.argv[1],"rb")))' <config>`、Python 3.10 以前は `tomli` を使う）。TOML parser を使えない環境では、この source を clean と結論してはならない。`grep -nE "^[[:space:]]*['\"]?sandbox_mode['\"]?[[:space:]]*="` のような行頭 regex は TOML parse と equivalent ではなく、no-match を clean の根拠に使ってはならない。TOML の basic quoted key は Unicode escape で文字を表現でき（例: `"sandbox\u005fmode" = "workspace-write"` と `"\u0073andbox_mode" = "workspace-write"` はいずれも top-level `sandbox_mode` key として parse される）、この2形式を上記 regex はどちらも見逃すため、regex 単独では legacy `sandbox_mode` の残存を確実に排除できない。したがって parser を使えない場合は、`tomli` などの TOML parser を導入して definitive check を実施するか、それもできないなら当該 source を未確定として fail closed し、`sandbox_mode` が残存し得るものとして手動 migration を要求する（clean と宣言しない）。regex は残存の疑いを早期に拾う heuristic としてのみ使い、clean の確定には使わない。definitive parser は、bare（`sandbox_mode = ...`）、leading-whitespace（`  sandbox_mode = ...`）、quoted-key（`"sandbox_mode" = ...`、`'sandbox_mode' = ...`）、および escaped basic quoted key（`"sandbox\u005fmode" = ...`、`"\u0073andbox_mode" = ...`）をすべて `sandbox_mode` として検出し、コメントアウト済み `# sandbox_mode = ...` を誤検出しないことを確認してから信頼する。あわせて CLI 側の legacy selector（`--sandbox` フラグ、`-c sandbox_mode=...` override、これらを含む shell alias / wrapper / 起動スクリプト）が使われていないことも別途確認する。(2) inventory とは別の挙動確認として、`-P` / `--permission-profile` を付けずに `codex sandbox -- sh -c 'touch .agents/runtime/locks/.probe && rm .agents/runtime/locks/.probe'` が成功することを確認する（profile 名の明示指定は precedence の検証にならない。また `codex sandbox` の default 解決は対話セッションと異なり得るため、この probe 単独も決定的ではない）。(3) 最終確認も source inventory ではなく挙動確認であり、新しい Codex セッションでの実 claim / release と SessionStart capture record の生成で行う
- profile に file-level の filesystem rule を追加しない。`codex-cli 0.144.4` では file-level rule が ruleset 全体を silent に read-only 化し、`0.144.5` では正常動作するなど、隣接 beta バージョン間で挙動が変わることが確認されている。配布テンプレートは directory-level rule だけを使う
- 書き込み許可対象の `locks/` と `agent-sessions/` は bootstrap が事前作成する。親 `.agents/runtime` が read-only のため sandbox 内からは作成できない。未作成の場合、lock / session 書き込みは `EROFS` で失敗し、runtime coordination は利用不可として扱う。手動復旧は `mkdir -p .agents/runtime/locks .agents/runtime/agent-sessions`
- config 変更後は新しい Codex セッションを起動し、変更された project `.codex/` layer を再 trust してから、claim / release と SessionStart capture record の生成を確認する
- Permission Profiles は beta 機能である。検証済みの `codex-cli 0.144.4` / `0.144.5` 以外（旧バージョン、managed 環境など）での動作は個別に検証するまで主張しない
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

### agent-lock v5 の導入・更新・受入

v5では両agentのBash claim bridgeが現在のhook identityを補完する。native環境変数の特定versionは必須としないが、全旧版への互換性を保証しない。CodexはPreToolUseのallow付きupdatedInput、ClaudeはpermissionDecisionなしのupdatedInputを返す。対象runtime/version/surfaceで入力変更、拒否通知、編集guardとの連携とplatform permission保持を実機確認する。Codexの入力変更に必要なallowをPermissionRequestの自動承認と混同しない。必要能力がなければ更新を止めて旧構成を保持し、権限設定の緩和や環境fallbackで代用しない。

1. 業務claim/編集を停止し、自所有claimを通常releaseする。他ownerが作業中なら調整完了まで更新しない。新docsの省略例を先行運用しない。
2. 原本/template/testsを揃え、隔離fixtureで両runtimeの能力・自己編集・相互deny・自律復旧を確認する。両agentの実効hook sourceとtrust/permissionを手動inventoryする。Claudeはproject-localの `.claude/settings.local.json`、userの `~/.claude/settings.json`（設定directoryを変更している場合は実際の場所）、managed settings、`--settings` 等で追加した設定、pluginを含める。Codexもuser/global/plugin等の実効sourceを確認する。BashだけでなくSessionStart/Edit等から共有CLI・hook scriptを参照していないかを確認する。別rewriterの順序に依存した動作を保証しない。
   bundleの自動判定はreportに示すproject-owned sourceに限定され、Claude local/user等の不存在・互換性を証明しない。共有scriptの参照が見つかった場合は関係agentを停止し、実効hookと更新後assetの組合せを確認してから再開する。非共有設定を自動でshared設定へ移したり、両agentを選ぶだけで全sourceが更新済みと見なしたりしない。
3. 導入先dry-runとbackupを確認する。両agentが既設なら両方を選択する。未選択の既設/不明なconsumerが使う共有assetを変更する場合は、その設定が現行templateと一致していてもmanual_requiredで適用前に停止する。設定の一致は共有プログラムの不変を意味しない。共有assetの変更を伴わない設定だけの更新・変更なしの再実行はこの保護で止めない。未知/競合するBash group（空/all/regex等を含む）やcustom/disabled等の既存保護は維持する。他hookを削除して自動適用を通さない。
   Claude-onlyでは、Codexのhooks.jsonがなく、config.tomlもTOML解析でhook参照なしと確認できればCodex一般設定を保持して進める。features.hooks=falseだけの設定も変更せず、Codex hookを新設しない。inline hook・symlink・読取/解析不能・TOML parser不在はmanual_requiredを維持する。この不存在判定にはPython 3.11以降の標準tomllibを使用し、それ以前へ必須依存を追加しない。user/global/pluginの手動inventoryは別途必要。
4. 停止中に共通規則・docsを意味統合し、bundle transactionを適用する。bundleはcustom docsや外部hookを自動統合/検証しない。v4の既知assetとgroupを更新し、Claude-onlyにもclaim bridgeを配置する。Claudeの新Bash groupは既存groupと同じpython3 + args形式を使い、script pathを1引数として渡す。
   bootstrapは選択したagent-lock bundleの事前判定がblocked/partial/errorなら、通常文書・self-skillのcopy、backup、runtime作成、installed state更新、bundle適用へ進まず停止する。forceや文書欠落の場合も同じで、無関係なtemplateの更新も保留する。blocked/partialはexit 2、errorはexit 1。既存installed stateは保持されるため、古いcomplete記録を今回の更新成功と解釈せず、終了コードとbundle reportを確認する。報告された原因を解消してdry-runから再実行する。両agent既設なら両方を選択するが、custom/disabled/未知hook等は選択変更だけで解消したと扱わない。
   dry-runは書込みなしで予定と停止理由を表示する。--agent-lock-hooks noneではagent-lock管理ファイルを通常copyから除外し、bundleの事前判定・適用を省略する。docs/agent配下の文書だけに限定する例は--agent-lock-hooks none --include 'docs/agent/*'。ルート共通規則も意味統合する場合は--agent-lock-hooks none --include AGENT_RULES.md --include 'docs/agent/*'とする。先にdry-runと差分を確認し、独自規則は手動統合する。none実適用でAGENT_RULES/COORDINATION_GATE/SETUPを新設・上書きする場合はagent-lock bundle未更新・互換未検証の注意を1回表示する。これは実不一致の検出ではなく、dry-run/変更なしでは表示しない。noneの限定配布はこの事前停止の対象外で、文書と既存hookの意味統合・業務再開前の整合確認は引き続き必要。共通規則を含む例や注意の有無だけで整合済みと判断しない。事前判定成功後のI/O失敗・環境変化まで一括rollbackする仕組みではないため、途中失敗は業務停止を維持して実ファイル・report・stateを照合する。旧bootstrapで文書だけ新版になった場合、取得済みbackupまたは既知の旧版/VCSから文書を復元するか、hookと文書の対応が確認できる更新を完了する。文書backupは--force --backupを指定した場合だけ作られ、bundle transactionのrollbackだけでは通常文書を復元しない。
5. restart/reload・変更hookのtrust確認後、次の取得しないprobeを行う。業務再開はdocs・実効hook・確認済み構成が一致してから。

**取得しないprobe:** Codexはtool workdirをrepo rootに設定する。Claude Codeはrepo rootから起動しproject hookを読み込んだsessionで行う（Bashのworkdir引数は要求しない）。両方とも確認済みのliteralなcanonical absolute CLIを使い、cdを前置せず、`<root>/scripts/agent-lock claim --actor= --session-id=` を単独実行する。`--path`は付けない。H1のhookが `claim_identity_invalid` として実行前拒否したことを確認する。単なるexit 2は合格ではない（hook不在でもCLIはpath欠落のusageエラーとなり、取得しない）。無応答・usageエラー・確認不能なら業務claim/編集を止めて設定を診断する。実ID/tokenをprobeや共有記録に含めない。

Claudeのabsolute入口は、正しいproject hookが既に起動しpayload cwdが有効な絶対pathである場合、現在のcwdがsubdir等でもbridgeが処理できる。absolute CLIを使うだけでproject hookの読込を保証するものではない。拒否後は通知のabsolute CLIで単独claimに組み替え、Codexだけroot workdirを指定する。両方ともcd前置をせず、role/path/planとCLI設置repo基準を保つ。

新session、子agent、runtime/surface切替、bundle/settings変更後にもprobeを実施する。これは拒否経路の生存確認だけで、補完・guard・将来の全callの無故障を証明しない。子の確認を親sessionの結果やenv注入testで代用しない。

実機受入では、両agentの通常取得→自己編集→release、同種別sessionと相互deny、親envを保持した両方向の子起動・handoff、複合/動的/誤identity拒否→人の手直しなしの分割復旧→元作業完了、失敗cleanup、結果不明停止、resume/compactを確認する。拒否から取得成功まで編集試行0件・diff不変を観測する。主要な復旧/handoff/lifecycleケースは構成別3回、1回でも失敗なら不合格とし、設計/通知を修正してから再検証する。unit testを実agentの行動保証と扱わない。未試験の旧版/子起動/surfaceは未検証として残す。

障害試験は、JSON/対象payload欠落・claim解析失敗・bridge内部例外による拒否と、Python不在/未trust/外側hook未起動/timeoutを分ける。後者はbridge自身が止められずruntimeが続行する可能性がある。前者は入力不明時に無関係Bashも止まり得る。通常Bashのfast pathにもPython起動費用があるためclaim/nonclaimのwall timeを現行構成と比較し、測定分布を残す。

rollbackも業務停止中に行う。所有claimのcleanup後にtransactionのbackupからbundleを復旧し、docsも対応する旧手順へ戻す。restart/reload/trustと旧構成の動作を確認してから再開する。docsだけの復元、他者lock削除、hook無効化による作業続行をrollback成功と扱わない。transactionコマンドは後述の復旧節を参照する。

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

既定では Codex と Claude Code の managed `agent-lock` bundle をreconcileする。片方だけを対象にする場合は `--agent-lock-hooks codex` または `--agent-lock-hooks claude-code`、hook bundleを扱わない限定作業では `--agent-lock-hooks none` を指定する。 noneはrootの.codex/hooks.json・.codex/config.toml・.claude/settings.jsonと、scripts/agent-lock・agent_lock.py・capture/guard/claim bridgeを新設/更新しない。forceやincludeでもこの除外は解除しない。従来noneでこれらを通常配布していた用途には影響するため、CLI/設定の標準導入・更新には対象agentを選択する。noneでも他のtemplate、self-skill内の将来配布用template、runtime directoryやpartial stateは配置され得る。別途--plan-required-hooksを明示した場合は、そのbundleがClaude共有settingsを統合する。

Claude Code の plan-required guard は既定では有効化しない。導入する場合は、まず `warning-only` で警告だけを出し、fixture と実運用確認後に必要なら `enforce` を明示する。

```bash
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --agent-lock-hooks claude-code --plan-required-hooks claude-code --plan-required-mode warning-only --yes
python3 .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --agent-lock-hooks claude-code --plan-required-hooks claude-code --plan-required-mode enforce --yes
```

`plan-required` と `agent-lock` を両方有効にした場合、Claude Code の `PreToolUse` では `plan_required_guard.py` が `agent_lock_guard.py` より先に評価される。これにより、未計画の編集は path claim conflict より前に plan-required の理由で警告または拒否される。

両方を有効にした構成では、`Edit` / `Write` / `MultiEdit` のうち、symlink解決後にlegacy `/tmp`またはprocess開始時のcanonical `tempfile.gettempdir()`配下となるtargetは、plan-requiredのPLAN coverageとagent-lockのclaim conflictの両方を通過した場合だけ後段のplatform permission判定へ進む。agent-lockにclaimがない場合と同一sessionのclaimは許可し、他sessionのactive / stale / suspicious claimは拒否する。これらのsupported temporary root外にあるrepository-external structured editは引き続き拒否する。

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

agent-lock の claim registry は repository-local であり、temporary-root claimも同じrepoの参加者だけを調整する。別repositoryや未捕捉processに対するmachine-wide exclusionではなく、実際の書き込み可否はCodex / Claude Code / OSのplatform permissionが決める。legacy `/tmp`と実行環境の通常一時領域はいずれも共有scratch領域になり得るため、秘密情報や共有不可データを置かず、避けられない場合もprojectのデータ取扱方針とrestrictive file modeに従う。

legacy version 1 recordは`repo`として読み取る。version 2 recordは`repo`またはlegacy `/tmp`の`tmp` namespaceを明示し、従来hashを維持する。legacy `/tmp`外の通常一時領域ではversion 3 recordがcanonical `namespace_root`を自己記述し、rootをhashへ含める。version 3を解釈できないCLIへdowngradeする前に`scripts/agent-lock list`と`diagnose`でclaimを確認する。作成processと現在processの一時rootが異なるowned transactionは、current CLIの`scripts/agent-lock release --token <token>`でidentity-consistentな全claimを事前検査してから回収する。tokenはPLANや共有logへ記録しない。他owner、token不明、stale、identity不整合、release失敗が残る場合は自動削除せず、human resolutionまでdowngradeを停止する。

## 8. plan-required guard の復旧

`plan-required guard` は Claude Code の標準編集 tool call に対する project-local の事前確認であり、filesystem 全体の強制ではない。Bash 書き込み、未捕捉 tool、repo root より深いディレクトリから起動して `.claude/settings.json` が読み込まれない場合は first slice の対象外である。

guard が `plan_required_missing`, `target_not_planned`, `plan_not_executable`, `ambiguous_plan_match`, `target_locked`, `invalid_target_path`, `invalid_hook_input`, `plan_scan_failed` などで警告または拒否した場合、まず該当 `plans/*.md` に実行可能な routing、blocking decision がない状態、対象 file の planned ownership を記録する。legacy `/tmp`またはprocessのcanonical通常一時領域配下のscratch fileもstructured editでは編集として扱い、無条件には許可しない。必要な場合はsymlink解決後のabsolute pathをPLANの`Planned files`または`File ownership claims`に明示する。supported temporary root外のrepository-external targetはcoverage外として拒否する。

誤検知や運用障害がある場合は、`warning-only` に戻すか、bootstrap を `--plan-required-hooks none` のまま使って active `.claude/settings.json` から plan-required の managed group を手動で外す。hard-block coverage を主張する前に、plan file 編集が許可され、未計画 non-plan 編集が拒否され、実行可能 PLAN に明示された対象だけが許可されることを確認する。
