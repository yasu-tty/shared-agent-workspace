# PLAN整合性の手動チェック

この検査は、PLANの機械的な記録漏れを見つけるための補助です。正本は
`.agents/PLANS.md` です。警告0件でも、承認済み・実装可能・作業完了を意味しません。
ファイルの修正、Git操作、ネットワーク通信、hook / CI登録は行いません。

## 実行方法

repo rootで、検査するPLANを明示します。Python 3.10以降の標準ライブラリだけを使います。
以下の例の `plans/<対象PLAN>.md` は置換用の表記です。実行前に、手元に存在する
検査対象のPLANのパスへ置き換えてください。複数指定する場合は各パスを置き換えます。

```sh
python3 -B scripts/check_plan_consistency.py 'plans/<対象PLAN>.md'
```

複数のパスも指定できます。追跡・未追跡は問いません。repo直下の `plans/*.md` の
通常ファイルだけを対象とし、symlink、repo外、`README.md`、`template.md` は受理しません。
自動的な全PLAN走査はしません。完了・中止・置換済みのPLANを明示した場合は
`INFO HISTORY` を表示します。最新仕様との比較結果であり、一括移行の指示ではありません。

`plans/*.md` をそのまま指定すると、shellが `README.md` / `template.md` も展開するため、
その2件は `ERROR INPUT` となり全体の終了コードは2になります。他のPLANの検査は続行します。
通常は今扱っているPLANだけを明示列挙してください。例:

```sh
python3 -B scripts/check_plan_consistency.py 'plans/<対象PLAN>.md' 'plans/<別の対象PLAN>.md'
```

## 出力と終了コード

```text
WARN PC-01 'plans/example.md':1 Missing required section: Review findings.
```

パスと行番号、検査コード、確認内容を表示します。対象が存在しない見出しは1行目を指します。
パスは引用符付きで、制御文字や非ASCII文字をescapeして表示します。本文や読込失敗時の
decode断片は表示しません。最後に検査済みファイル数・警告数・skip数・入力エラー数を表示します。

| 表示 | 意味 |
|---|---|
| `WARN` | 形式上の不足・矛盾、または対応構文外の可能性。正本と照合する |
| `SKIP` | 必要な情報が欠落・曖昧なため、その派生検査は実施できなかった |
| `INFO` | 歴史PLAN、matrix省略・未移行・更新待ちなど、人が判断する背景 |
| `ERROR INPUT` | 対象パスまたはUTF-8読込の問題で、ファイルを検査できなかった |
| `ERROR CHECK` | 検査処理の障害。例外本文は表示せず、検査未完了として扱う |

- **exit 0**: 入力を読み、利用可能な検査を実行した。警告や内容起因のskipがあっても0。
- **exit 2**: 引数・入力読込・検査処理の問題。複数対象の場合、他の対象の検査は続行する。
- `--help` はexit 0。OSによる強制終了など、通常の実行外の終了は成功として扱わない。

警告を解消する際は該当PLANの担当・scopeを確認してください。このコマンドは修正の承認を与えません。

## 検査範囲

| コード | 内容 |
|---|---|
| PC-01 | 正本の必須17見出しの欠落・重複、`Open questions` 見出し |
| PC-02 | Agreement matrix / Decision log / Work file activity / Review findings の必須列・重複列・行の列数 |
| PC-03 | Stateの8候補、Completedの完了情報・結果・残作業、Implementation completeの残作業 |
| PC-04 | matrixの未解決blocking行と、summaryのblocking ID集合の一致 |

追加列・列順変更・空のDecision/Review表は許容します。DraftやBlockedに未解決判断があること
自体は警告しません。`Remaining work: None` と `None.` は同じ扱いです。

`None for this local completion boundary. ...` のように補足文が続く値は完全一致でないため、
CompletedのPC-03警告になります。2026-09-20の既存55 PLAN調査では、この書式が10件ありました。
これは記録書式の確認要求であり、その10件の実作業が未完了だと断定するものではありません。
先頭が `None` でも、後続に残作業が書かれている可能性があるため、自動で完了扱いにはしません。
人が内容を確認し、新規・次回更新のPLANでは `Remaining work: None` と補足の `Notes` を分けて
記録できます。過去PLANをこの警告のためだけに一括修正する必要はありません。

matrixの `proposed` / `blocked` かつ `Blocks implementation: yes` の行をID集合にします。
`agreed`、`rejected`、`superseded` は未解決集合に含めません。

`Matrix status: omitted-by-user` ではmatrix見出し・表の不足警告を抑制し、ID照合をskipします。
省略の承認根拠は人が確認します。`needs-update` / `not-yet-backfilled` もID照合をskipし、
更新・移行を確認する案内を表示します。構造の欠落警告は残ります。

## 対応するMarkdownと限界

汎用Markdown parserではなく、`plans/template.md` の書式を対象とします。

- `##` 見出しと、行頭の `- Field:` / `* Field:`。値は同じ行または字下げした後続行。
- 表は各sectionに1つ、先頭 `|` の行、headerと `---` delimiter。セル内pipeは `\|` とescapeする。
- backtickまたはtildeのfenced code内は検査しない。物理的な行番号は保持する。
- blocking IDは `AG-01` など英数字・`_`・`.`・`-` のtoken。summaryは空白・改行・comma・読点で区切る。
- State等の既定値は大文字小文字を含め正本どおりに書く。太字装飾や自然文から値を推定しない。

HTML block、引用、indentだけのcode block、setext見出し、複雑なinline構文などの意味は解釈しません。
見出し・fieldの重複や壊れた表は警告し、それに依存する判定をskipします。
同義語や翻訳見出しを正本と自動で同一視しないため、対応外書式は人の確認が必要です。

RFの解決状況、承認の真偽、scopeと実際の変更の一致、安全上の義務の強さ、検証実施の事実、
review ageや更新日時による再レビュー要否は人のレビューに残ります。履歴を現在状態として判定しません。

## 併用する既存検証

root/template同期とGit差分は、既存コマンドで確認します。

```sh
python3 -B .agents/skills/bootstrap-agent-repo/scripts/bootstrap.py --target . --check-root-sync
git diff --check
git diff --cached --check
git diff --cached --name-only
git diff --name-only
git ls-files --others --exclude-standard
```

未追跡PLANの空白は別途検証します。ここでも置換用のパスを、実在する対象PLANのパスへ置き換えてください。

```sh
git diff --no-index --check /dev/null 'plans/<対象PLAN>.md'
```

`--no-index --check` は空白指摘なしでも差分の存在によりexit 1を返すことがあります。
実際のdiagnostic出力を確認してください。同期検査はproject-owned文書の差分許容と
README配布禁止を既存実装に委ねます。Codex skillとClaude adapter同士のbyte一致は求めません。

## 保守・検証

```sh
python3 -B -m unittest discover -s tests -p 'test_plan_consistency.py'
```

テストは構造・誤検知・CLIの終了コード・入力保護・実行前後のファイルとmtimeを確認します。
テストだけはtemp fixtureを作成・cleanupします。正本・templateとの契約テストが失敗したら、
仕様変更を確認してから検査対象を更新してください。

このtoolはrepo保守用で、bootstrapの配布templateには追加していません。
撤回時はこの説明、script、testの追加分を戻せます。既存hookやbootstrapの設定変更は不要です。
