# 試験中の不具合管理

単体・結合・総合の不具合管理表は、発見工程ごとに1冊ずつ作成する。各表にはその工程での発見、原因、処置、再試験を記録する。複数工程で同じ原因を確認した場合は、各表の D-ID から代表 D-ID と確認 RUN を参照する。後工程に関わる未決の判断を人に依頼するときは[課題管理表](../workflow/issue-tracking/SKILL.md)に Q-ID を登録し、不具合から参照する。

## 発見時に記録する

1. [初回記録の手順](test-history.md)で全ケースを計画する。`test-run`、または `test-begin` の後の `test-result` で、期待結果に対する実測・阻害理由と証跡を保存する。
2. 不合格・判定不能・実施不能が記録されると、CLI が D-ID を表示して管理表を更新する。元の RUN が持つケース、工程、版、日時、前提・手順・期待結果、実測・ログを開いて照合し、試験書の「欠陥・処置」に D-ID を記入する。初回一巡中は残る独立ケースを続ける。
3. 不一致を観測した時点の分類は「未分類」。判定不能には到達点と判断できなかった理由、実施不能には満たせなかった前提・依存先を残す。アプリ起動前に環境設定の不足で止まった場合、製品の動作は未確認となる。仕様どおりの異常入力拒否は合格になる。

各非合格 RUN が観測の単位となる。再試験で異なる事象を発見した場合や、保存済みの合格 RUN が再判定で不合格になった場合も追跡できる。再試験の合格を記録した時点では、処置の有効性は確認待ちとなる。管理表に初回・最終の試験結果と処置状態を別々に残す。

## 複数ケースが同じ準備に依存するとき

[初回計画への登録例](test-history.md#共通準備のあるケース)に従い、同じデータの作成やサービスの起動を2件以上が共有するときに適用する。`--shared-preparation` は JSON 本文または既存の JSON ファイルを受け取る。複数グループではこの引数を繰り返す。`inputs` に準備スクリプトと入力ファイルを指定し、準備で生成・更新するファイルは除く。

環境を区別するときは準備と対象ケースに同じ `--environment` を指定する。準備コマンドは `RDC_PREPARATION_VERSION` と JSON 配列の `RDC_PREPARATION_ENVIRONMENTS` から指定値を取得できる。実接続・実機が必須のケースは、製品の RUN ごとに[外部観測](readiness.md)を記録する。

準備は PREP-ID の発行後にコマンドを実行し、終了状態・標準出力・標準エラーを保存する。同じ作業・工程・グループ・版・環境・入力で再度呼ぶと記録済みの結果を表示する。実行中は同じ PREP-ID を表示する。準備コマンドの終了コード1を含む非ゼロや起動エラーは「共通準備失敗」として、対象ケース一覧と元の証跡を工程の不具合管理表に1件記録する。この時点で製品操作を開始していないケースは「未着手」で、ケース初回 RUN は空欄になる。準備成功後に実行した製品検査の終了コード1は、該当ケースの不合格になる。

1. 準備が失敗したら、独立したケースを続ける。対象ケースの前提を照合して、実際にそのケースの操作を開始できないと確認した時点で `--confirm-case` を使う。最初に確認した RUN の D-ID へ原因・処置をまとめ、次のケースでも同じ証跡と D-ID を使用する。既存の `test-begin --blocked` と `test-result` を使う場合は、準備失敗時に表示された保存証跡を指定する。
2. 計画全体の初回一巡後に、原因・処置を記録し、修正版と `--reason` で準備を再確認する。起動コマンド自体を訂正するときは、その回の `--` の後に新しいコマンドと引数を指定する。同じ条件・理由の再送は同じ PREP を参照する。再度実行する場合は今回変更・確認した事実を理由に使う。
3. 実施不能を記録したケースは修正版で製品操作を行い、処置後に同じ環境で準備と製品動作を確認した各ケースの合格 RUN を `resolve --retest` で照合する。別の版や環境で後から準備を確認した場合も、その失敗・回復を PREP の履歴に残す。実施不能の確認がないまま準備を修復した事象は、元の PREP と成功した PREP を「再準備済み」として参照できる。製品の試行数は実際に行った操作から集計する。

```powershell
uv run $gate test-prepare --work-id change-42 --phase integration-testing --group stock-db --version build-17 --confirm-case IT-01
uv run $gate test-prepare --work-id change-42 --phase integration-testing --group stock-db --version build-17 --confirm-case IT-02
# 初回一巡後、原因と修正を D-ID に登録した後に実行する。
uv run $gate test-prepare --work-id change-42 --phase integration-testing --group stock-db --version build-18 --reason "DATA-12で在庫CSVの生成を修正"
```

準備プロセスが中断して実行中のままなら、中断を確かめてから同じ工程・グループ・版・環境で `--interrupted PREP-000001 --reason "中断を確認した内容" --evidence .compass/records/test-evidence/PREP-000001.in-progress.log` を追記する。起動前に中断してログが存在しない場合は、中断を確認した別の証跡を指定する。再確認は新しい PREP-ID に記録する。

## 原因と処置を更新する

プロジェクトルートから実行する。例の作業 ID・D-ID・RUN・ファイルは実際に確認したものに置き換える。

```powershell
$defect = ".compass/documents/scripts/defect_tracking.py"
uv run $defect diagnose --work-id change-42 --id D-000001 --category "試験手順・期待結果" --cause "取消後も1件残る旧期待値を使っていた" --evidence logs/expectation-review.txt
uv run $defect fix --work-id change-42 --id D-000001 --change "取消後0件を検査するようIT-01の期待値を更新、変更番号17" --version build-18 --evidence logs/change-17.diff
```

| 処置 | 指定する事実と確認 |
| --- | --- |
| `diagnose` | 分類、原因、根拠ファイル。分類は「製品設計」「製品実装」「試験手順・期待結果」「試験データ」「環境・依存先」「操作・判定」から選ぶ。調査中は未分類のまま観測を保存する。 |
| `fix` | 計画した全工程・全ケースの初回一巡後に、原因への処置、追跡可能な変更番号・ファイルなどの参照先、修正版、差分等の証跡を登録する。 |
| `duplicate` | 同一原因が複数のケース・工程に現れた場合、同じ作業の代表 D-ID を `--target` で指定する。`--reason` と `--evidence` には一致を確認できた理由・証跡を指定する。各発見 RUN とその当初判定を保持する。 |
| `resolve` | 影響する各工程・ケースについて検証済みの RUN を指定する。代表 ID に関連するケースも含める。 |
| `accept` | 例外の受容理由 `--reason`、残存影響・適用条件 `--impact`、承認者 `--approver`、実際の承認記録 `--evidence` を指定する。試験の不合格と承認に伴う残存影響を報告する。 |
| `handoff` | 次工程での確認や調査が残る場合は、未解決の理由 `--reason`、引き受ける担当者 `--owner`、次の作業 `--next`、引継ぎの証跡 `--evidence` を指定する。未解決のまま次工程に進み、同じ代表 D-ID で処置と確認を続ける。 |
| `reopen` | 解決・重複・例外受容を見直すときに、理由 `--reason` と根拠 `--evidence` を指定する。過去の処置を保持して再調査を開始する。 |

修正版で元のケースを再実行するときは `test-run` または `test-begin` に `--version` と `--reason` を指定する。`test-result` まで記録済みの新しい RUN を使って処置を確認する。次の例では同一原因の2ケースを再試験した。

```powershell
uv run $defect duplicate --work-id change-42 --id D-000003 --target D-000001 --reason "同じ取消条件の誤りを両ログで確認" --evidence logs/shared-cause.txt
uv run $defect resolve --work-id change-42 --id D-000001 --retest RUN-000004 --retest RUN-000005
```

例えば結合試験で修正版の API 応答を確認し、総合試験で利用者への通知を確かめる場合は、結合試験の完了前に担当と残作業を残す。

```powershell
uv run $defect handoff --work-id change-42 --id D-000001 --reason "通知は利用者権限を使う総合試験で確認する" --owner "通知担当の佐藤" --next "ST-02で取消通知の宛先と件数を確認" --evidence logs/notification-handoff.txt
```

条件・版・当初証跡が同一で読み違いが証明された場合は `test-rejudge` の後、`resolve --work-id change-42 --id D-000001 --rejudge RUN-000001` で「再判定で解消」とする。表には元の判定・訂正根拠・同じ RUN を残す。修正後の解決には各ケースで、処置の後に修正版を実行した新しい合格 RUN が必要。解決の根拠に使った RUN の判定が後から変わった場合は、工程の完了前にその D-ID を再調査する。

## 管理表を確認・出力する

管理表の「不具合一覧」で D-ID、作業、工程、ケース、代表 ID または状態を検索する。「観測と再試験」では、試行時の前提・手順・期待結果を試験書と同じ3列で照合し、実測・証跡を開く。「処置履歴」から原因、変更、承認、確認 RUN、未解決の引継ぎ担当と次の対応をたどる。

新しく記録した不合格・判定不能・実施不能は、完了前に D-ID ごとに「解決」「再判定で解消」「例外受容」「未解決・引継ぎ」のいずれかを確かめる。重複では代表 ID の処置と全影響ケースを照合する。単に再試験が合格した場合や、原因・修正だけを登録した場合は保留となる。引継ぎでは実測と残存影響を試験書にも残す。通過後に、その処置を再調査したり確認 RUN を再判定したりした場合や、保存証跡が変わった場合は、工程状態と後続の着手判定で再確認する。旧版で保存済みの観測には確認できなかった処置を後付けしない。

```powershell
uv run .compass/documents/scripts/export_excel.py --defects
```

| 工程 | Markdown（`.compass/records/` 配下） | Excel（`books/` 配下） | 配布書式 |
| --- | --- | --- | --- |
| 単体試験 | `unit-testing-defect-log.md` | `単体試験不具合管理表.xlsx` | [単体試験のテンプレート](templates/unit-testing-defect-log.md) |
| 結合試験 | `integration-testing-defect-log.md` | `結合試験不具合管理表.xlsx` | [結合試験のテンプレート](templates/integration-testing-defect-log.md) |
| 総合試験 | `system-testing-defect-log.md` | `総合試験不具合管理表.xlsx` | [総合試験のテンプレート](templates/system-testing-defect-log.md) |

各ブックの順序はタイトル、変更履歴、不具合一覧、観測・再試験、処置履歴。日時は日本時間で分まで表示する。Markdownだけを作成するときは `defect_tracking.py report`、1工程に絞るときは、例えば `report --phase integration-testing` を使う。

旧版の3工程共通表がある場合は、既存のSQLite試験履歴を使って工程別の表を再出力する。旧表や既存のExcelは保存する。元の試験履歴が失われている場合は、旧表の控えと証跡から復元できる記録を先に確認する。

正本は `.compass/records/phase-gates.sqlite3` の追記専用の試験履歴・処置履歴で、証跡は `.compass/records/test-evidence/` に保存する。Markdown はこの2つを参照する閲覧・Excel出力用の表。更新は各 CLI を使う。Markdown の欠落・編集や出力時の中断は `report` で再生成できる。旧版の試験履歴に非合格 RUN があれば同じ ID で復元し、未登録の原因や処置は未分類・調査中とする。試行そのものの記録がない過去分の結果は不明として扱う。
