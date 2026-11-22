# Excel出力

[出力スクリプト](scripts/export_excel.py) は、UTF-8のMarkdown文書を１文書につき１ブックに変換する。**Excel成果物の保存先は導入先プロジェクト直下の `books/` に固定する。** 最初のExcel出力時にこのフォルダを作成する。

| シートの順序 | 内容 |
| --- | --- |
| １．タイトル | 文書名と、Markdownの文書管理の項目 |
| ２．変更履歴 | Markdownの変更履歴、改訂履歴または変更・レビュー履歴 |
| ３以降 | [文書別のシート構成](excel-sheets.md)に従って関連する章をまとめる。課題管理表は課題一覧 |

標準テンプレートの文書名、または「備品受取予約 要件定義書」のように案件名と標準文書名を空白で区切ったタイトルを使うと、対応するシート構成で出力する。ブック名と表紙には元のタイトルを使う。章の必須・補足区分はシート内の見出しに表示する。変更履歴は元のMarkdownに記録して再出力する。

表紙・変更履歴・工程文書・管理表の日時欄は日本時間で `YYYY/MM/DD HH:mm`、日付のみは `YYYY/MM/DD` と表示する。[日時の記入基準](document-records.md)

表の濃色の行は列見出し、淡い黄色のセルは未記入欄。章見出しは必須と補足を色と文字で区別する。

以下の例はプロジェクトのルートで実行する。案件内では、実行位置から親をたどって最初に `.compass/README.md` がある場所をルートとする。案件外から起動したときは入力文書の属するRDCプロジェクトを使い、`--templates` 単独なら導入済みスクリプトの案件を使う。入力文書にも実行位置にもRDCの目次がない場合は、実行ディレクトリをルートとする。前提は `uv`。初回は必要なPythonとライブラリを `uv` が準備する。

## 全テンプレートを出力

フェーズ用9冊、課題管理表1冊、単体・結合・総合の不具合管理表各1冊の合計13冊を `books/` に出力する。DB付表は詳細設計書のシートに収録する。同梱テンプレートのブックには `テンプレート_` を付ける。記入済みの試験票では「前提」「手順」「期待結果」のセル内改行を保持する。

```powershell
uv run .compass/documents/scripts/export_excel.py --templates
```

## 記入済みの文書を出力

### 顧客への確認と決定

```powershell
uv run .compass/documents/scripts/export_excel.py --audience customer .compass/records/issue-log.md
```

`books/顧客確認事項一覧.xlsx` は、現在の共有範囲が「顧客共有」の課題から生成する。確認待ちには、顧客判断を照会済みの行の公開用質問と回答期限を載せる。決定履歴には、共有を許可した時点の公開用決定文・決定日と、反映確認後の公開用反映先を載せる。回答直後から顧客への質問は解消し、内部では反映まで対応待ちになる。開発側の判断でも「顧客共有」の決定文は掲載できる。共有を取り消すと、その時点以前の記録は顧客向け出力の対象から外れる。

表紙、変更履歴、確認待ち、決定履歴を、公開用の項目だけから生成する。旧台帳の共有範囲は内部限定として扱う。決定責任者、内部メモ、技術的な判断根拠を含む正本は `.compass/records/issue-log.md`。既存の顧客用ブックは再出力で更新する。

### 試験工程別の不具合管理表

導入先で次のコマンドを実行すると、単体試験・結合試験・総合試験の不具合管理表を1冊ずつ `books/` に出力する。観測0件の工程も、タイトル・変更履歴・空の管理表を持つ。各表の保存先と更新方法は[不具合管理の手順](defect-tracking.md)を参照する。

```powershell
uv run .compass/documents/scripts/export_excel.py --defects
```

### 内部用ブック

課題管理表を記入した後は、次のコマンドで `books/課題管理表.xlsx` を出力する。「課題一覧」には状態列のフィルターがあり、課題 ID・発生フェーズ・状態を固定して確認できる。

```powershell
uv run .compass/documents/scripts/export_excel.py .compass/records/issue-log.md
```

基本設計書、結合試験書、課題管理表を一括出力する例。記入済みのMarkdownファイルを指定すると、`books/基本設計書.xlsx`、`books/結合試験書.xlsx`、`books/課題管理表.xlsx` ができる。

```powershell
uv run .compass/documents/scripts/export_excel.py docs/basic-design.md docs/integration-testing.md .compass/records/issue-log.md
```

更新は元のMarkdownに記録し、再出力で同名のブックを更新する。単一文書のファイル名は `-o 納品用.xlsx` または `-o books/納品用.xlsx` で指定できる。どちらも `books/納品用.xlsx` に保存する。複数文書は出力先を省略するか、`-o books` を指定する。他のディレクトリを指定するとエラーになる。

`テンプレート_` は同梱テンプレートの予約接頭辞。記入済み文書のタイトル自体がこの文字列で始まる場合、自動生成するファイル名には先頭に `文書_` を付ける。

## 図とDB設計付表

設計書で「必要」とした図の欄、Markdownの画像記法（`![説明](相対パス)`）、`mermaid` コードブロックを対応するシートに描画する。通常の参考リンクは表示名とパスを保持する。図の欄で同じ図のPNGと編集用の同名Mermaid原本を明示した場合は、レビューしたPNGを使う。

Mermaidの描画にはローカルの `mmdc`（@mermaid-js/mermaid-cli）と利用可能なChromiumを使う。PATH外の実行ファイルまたはJavaScriptエントリは `RDC_MERMAID_CLI`、既存のChromiumは `PUPPETEER_EXECUTABLE_PATH` で指定できる。PNG・JPEGだけならNode.jsは不要。描画に失敗した場合はエラーを示し、既存のブックを保持する。

ローカルにMermaid CLIを準備する場合は[公式の導入方法](https://github.com/mermaid-js/mermaid-cli#installation)を使う。Windowsのnpm環境では `mmdc.cmd` とパッケージのJavaScriptエントリのいずれも指定できる。図のソースを外部の変換サービスへ送信する操作は不要。

必要なDB付表を詳細設計書の「DB設計の適用」にリンクし、詳細設計書を変換する。「DBモデル」「テーブル定義」「制約・索引」「更新・移行」が同じブックに入る。本体とその付表を同時に指定しても1冊。付表だけを指定した場合は、取り込む詳細設計書の指定を求める。図の作成・レビューは[設計図の確認方法](design-diagrams.md)を参照する。
