# 外部サービス・実機の準備確認

調査で必要な資源を洗い出し、要件定義で対象環境と利用時点を確定する。実装の着手前に担当者、利用できる権限、接続・実機操作の確認証跡を照合する。実装だけ、試験だけを担当するときも、既存の要件・設計・接続仕様を使って同じ確認を行う。

| 確認する資源 | 記録する内容 |
| --- | --- |
| クラウドのアカウント、テナント、契約 | 案件内で識別できる環境名、契約・プランの参照、利用を用意する担当者 |
| 権限、APIキー、認証方法 | 必要なロール・許可操作、秘密ストアや環境変数の参照名、権限を付与する担当者 |
| 接続経路、ネットワーク、試験端末 | 対象サービス、VPNや許可ネットワーク、端末・OS・版、接続または実機操作の観測 |

一覧・工程文書・台帳・ログには、パスワード、APIキー値、ログインID・メールアドレス、認証ヘッダー、秘密付きURLを記載しない。認証情報は管理先の参照名で追跡する。接続先や権限の決定待ちを後工程へ引き渡すときは、既存の[課題管理表](../workflow/issue-tracking/SKILL.md)の Q-ID を使う。

## 1. 準備一覧を登録する

案件内に UTF-8 の JSON を用意する。各行は「資源と、それが必要な作業」の組み合わせ。たとえば実装タスクと結合ケースで同じテナントを使う場合は、それぞれに別の EXT-ID を付ける。

```json
{
  "work_id": "inventory-42",
  "resources": [
    {
      "id": "EXT-1",
      "kind": "api-key",
      "target": "在庫APIの検証テナント",
      "access": "在庫参照ロール inventory.read",
      "credential_ref": "env:INVENTORY_QA_TOKEN",
      "owner": "田中（クラウド管理）",
      "phase": "implementation",
      "by": "task",
      "subject": "adapter-read",
      "required_environment": "live",
      "state": "pending"
    },
    {
      "id": "EXT-2",
      "kind": "device",
      "target": "貸出端末 QA-02 / Android 16",
      "owner": "佐藤（試験端末管理）",
      "phase": "integration-testing",
      "by": "case",
      "subject": "IT-02",
      "required_environment": "device",
      "state": "pending"
    }
  ]
}
```

| 欄 | 記入条件 |
| --- | --- |
| `id`、`kind`、`target`、`owner` | 一意の EXT-ID、資源種別、対象を識別する環境名、準備する人の名前または責任のある担当役割。種別は `cloud-account`、`tenant`、`contract`、`role`、`api-key`、`access`、`device`、`network`、`service` |
| `access`、`credential_ref`、`issue_id` | ロール・APIキーには許可操作が必要。APIキーには `env:変数名`、`vault:保管先名`、`store:項目名`、`identity:識別名` のいずれかが必要。関連する判断があれば登録済みの Q-ID を記載する |
| `phase`、`by`、`subject` | 判定工程と期限。`start` は工程全体の着手前、`finish` は完了前。`task` は指定した実装タスク、`case` は指定した試験ケースの実行前で、どちらも `subject` にその ID が必要。実接続・実機を要求する試験ではケースを指定し、全ケース共通の前提なら `start` を使う |
| `required_environment` | 要件が求める確認の種類。`configuration` は契約・設定確認、`mock` は模擬応答、`sandbox` は代替試験環境、`live` は指定のテナント・サービスへの実接続、`device` は指定の実機操作。検証用テナント自体が正式な確認対象なら `live` とする |
| `state` | 用意待ちは `pending`、有効な確認済み資料があるときは `ready`、契約・権限・端末の利用を取り消したときは `revoked` |
| `observed_environment`、`checked_on`、`evidence` | `ready` の場合に、実際に確認した環境、日本時間の確認日（YYYY/MM/DD）、機密を除いた証跡の案件内ファイル名を記録する。接続なら対象・許可操作・応答、実機なら端末・操作・観測を残す。確認できたのが模擬環境だけなら `observed_environment` にその環境を記録する |
| `valid_until` | 期限付き権限・端末貸出などでは、日本時間の有効最終日（YYYY/MM/DD）を記録する。日付入力は既存の YYYY-MM-DD も使用できる |

```powershell
$gate = ".compass/documents/scripts/check_phase_gate.py"
uv run $gate readiness-review --work-id inventory-42 --inventory deliverables/readiness.json --reviewer "開発責任者 佐藤"
uv run $gate status --work-id inventory-42
```

登録時に一覧、確認者、日時、資源ごとの証跡の SHA-256 を工程台帳に保存する。調査の「制約・依存・対応判断」、要件の「データ・権限・外部連携の要求」や受け入れ条件、実装の「設計・依存関係・設定の変更」などの表で、該当箇所に `外部準備 EXT-1` と記載する。完了時は同じ作業 ID の一覧で参照先の登録を照合する。後工程の資源は `pending` でも引き渡せる。

準備後は同じ EXT-ID の状態、実際の確認環境、日付、証跡を更新して再登録する。元の一覧を編集しただけの状態、証跡の変更・消失、期限切れ、利用取消は、対象作業で再確認となる。実装・試験の着手判定後は、資源の種別、接続先・端末、許可操作と認証の参照名、必須環境、適用先が固定される。同じ管理先で認証情報を更新した場合は、許可操作を再確認し日付・証跡を更新する。別の端末へ変更する、実機必須を模擬試験に変更するなど、確認対象が変わったときは新しい作業 ID に変更後の計画を登録する。

今回の範囲に外部の前提がないと確認できたら、実装・単独試験の着手時に `--no-external` を一度指定する。以降は同じ作業 ID の確認を再利用できる。

```powershell
uv run $gate start --work-id local-parser --mode production --scope implementation --phase implementation --no-external
```

## 2. 依存する作業だけを判定する

```powershell
uv run $gate start --work-id inventory-42 --mode production --scope implementation,integration-testing --phase implementation
uv run $gate readiness-check --work-id inventory-42 --phase implementation --task-id adapter-read
```

一覧を確認していれば、未準備の特定タスク・ケースを残したまま工程に着手できる。作業前に該当のタスク ID で確認する。台帳が用意待ちでも、準備が整った独立部分を進める。必要な実接続・実機操作が残った工程は `finish` で保留になる。旧版の判定は当時の状態で読める。外部準備が未記録の旧案件を再開するときは `start` で確認を記録する。

## 3. 実際に使った試験環境を記録する

試験ケースの「前提」に `- EXT-2 [device] 貸出端末 QA-02 が利用できる` と記載する。前提欄の EXT-ID は登録済みのケース・工程共通の資源を参照する。ID だけなら一覧の必須環境を使い、角括弧で環境を明記した場合は一覧との一致も検査する。コマンドの例は Markdown のコードスパンに記載する。計画固定、各試行、完了時にケースの参照先を照合する。

計画済みのケースで必要な環境を `test-begin` または `test-run` の `--environment` に指定する。サンドボックスと実機の両方を使う場合は指定を繰り返す。実接続・実機が必須のケースでは、実行 ID を取得して対象に操作した後、**その回の観測**を各 EXT-ID につき1行、機密を除いた UTF-8 の試行ログに含める。

```text
RDC-EXTERNAL {"run":"RUN-000002","case":"IT-02","resource":"EXT-2","environment":"device","observation":"貸出端末 QA-02 で品目42を読み取り、端末画面に在庫3件を表示。確認ログ行18"}
```

手動試験はこのログを `test-result --evidence` に指定する。自動試験は検査コマンドが子プロセスの環境変数 `RDC_RUN_ID` から当該 ID を取得し、実際の応答・実機操作を確認して上の形式を標準出力に含める。終了コード0でも必要な観測を特定できなければ「判定不能」になる。その回のログは試験台帳に保存され、`test-report` で最終判定まで追跡できる。RDCが検査するのは申告した環境・資源・実行 ID と証跡であり、接続先や端末の実態は確認担当者が観測時に照合する。

準備不足を発見した時点では、試験は未着手のまま扱う。予定したケースの実行時に前提を確認して対象操作を開始できなかったときに限り、`test-begin --blocked` で ID を取得し、`test-result --outcome 実施不能` に実際の阻害理由と証跡を登録する。独立ケースを含む初回一巡後、準備が整ったら同じケース ID で再試験する。初回と最終の内訳は[試験の初回記録](test-history.md)に従う。
