# PaperBridge Local Windows exe 配布戦略（方針・確定事項）

本文書は、PaperBridge Local の Windows 向けインストーラ／実行ファイル（exe）配布に関する設計結論および確定事項を記録するものです（本文書自体は方針の記録であり、配布パッケージングの実装は別途実施します）。

---

## 1. PyMuPDF 継続利用の方針

### 1.1 結論
**PyMuPDF（および MuPDF）は外さず、AGPL 条件のまま継続利用する。**
PaperBridge Local 本体のライセンスは `AGPL-3.0-only`（`pyproject.toml`）であり、PyMuPDF の AGPL 条件と整合する。

### 1.2 根拠（使用状況と置換コスト）
バックエンドでは主に以下の4モジュールが PyMuPDF を直接 import している（設計書セクション4・grep 実測に基づく）。

| ファイル | 行数目安 | `pymupdf.` 参照数 | 主な用途 |
|---|---:|---:|---|
| `backend/pdf/adapters/native_preserving_adapter.py` | 約 6,350行 | 70 | コンテンツストリームの直接編集（`xref_object` / `update_stream` / `get_contents`）、`add_redact_annot` / `apply_redactions`、`insert_font` / `insert_text`、`show_pdf_page`（見開き対訳）、`get_drawings` / `get_text` |
| `backend/pdf/validation/layout_regression_metrics.py` | 約 1,893行 | 18 | レイアウト計測 |
| `backend/pdf/validation/visual_diff.py` | 約 237行 | 11 | 描画・視覚差分 |
| `backend/pdf/validation/preflight.py` | 約 283行 | 1 | 事前確認 |

このほか、テスト群（15ファイル）および `scripts/generate_test_pdfs.py` も PyMuPDF を利用している。

- **中核アダプタの置換が非現実的**: `preflight` と `visual_diff` の描画のみであれば `pypdfium2`（Apache-2.0 / BSD）への置換が2〜3日程度で可能だが、中核となる `native_preserving_adapter.py`（約6,350行・参照70箇所）は `pypdfium2` に高水準の redaction、コンテンツストリーム書き換え、CJK フォントの subset 埋め込み機能が無く、`pikepdf`（MPL）＋ `fontTools`＋自作組版での全面書き直しとなり、数週間以上の工数と、製品の中核である数式保持品質の劣化・リグレッションリスクを負う。
- **一部除去に利点がない**: PyMuPDF への依存が1箇所でも残ればライセンス上の前提は変わらないため、`pypdfium2` 等による部分置き換えは行わない。

---

## 2. コード署名と SignPath Foundation の条件確認

### 2.1 SignPath Foundation の規約条文と解釈
- **出典・確認日**: `https://signpath.org/terms`（`signpath.org/terms`、2026-12-14 確認）。オープンソース向け無料コード署名の条件として以下の記載がある。

> "The project must use an OSI-approved Open Source license without commercial dual-licensing for all components."

- **解釈（抵触可能性が高い点）**: 依存コンポーネントである PyMuPDF / MuPDF は AGPL と商用ライセンスのデュアルライセンス形態をとっているため、条文どおり「all components」に依存ライブラリまで含まれる解釈であれば抵触する可能性が高い。
- **解釈（未確認の点）**: PaperBridge Local 本体は `AGPL-3.0-only` のみで商用版は存在せず、依存の PyMuPDF / MuPDF も AGPL 条件で利用しており商用ライセンスの購入・利用を行わない。本体が AGPL のみのこの構成が条文の禁止対象に該当するか否かは未確認である。
- **Azure Trusted Signing について**: 日本の個人開発者は利用不可。

### 2.2 最初のアクション
1. **SignPath Foundation への照会**を最初のアクションとして実施する（外部への問い合わせ送信となるため、**実施は必ずユーザーの確認後**に行う）。
   - 照会文の要点:
     - 本体は `AGPL-3.0-only` であり、商用ライセンス版はない。
     - 依存する PyMuPDF / MuPDF は AGPL の条件で利用しており、商用ライセンスは購入も利用もしない。
     - 対応するソースコードは GitHub Release 等で提供する。
     - この構成で SignPath Foundation の条件に抵触するか。

---

## 3. 配布順序と MSIX を先行しない理由

### 3.1 確定した配布順序
1. **SignPath Foundation への照会**（ユーザー確認後に送信）。
2. **未署名の Inno Setup 版インストーラを先行配布**（バッチB完了後の次ステップとして着手）。
   - 配布ページ（README / Release ノート）にて、Windows Defender SmartScreen の警告回避手順と `SHA256SUMS` による整合性検証手順を案内する。
   - `THIRD_PARTY_NOTICES.md` に PyMuPDF / MuPDF の AGPL 表記を明記し、対応するソースコード（タグ付き sdist またはソースアーカイブ／リンク）を Release に添付する。
3. **SignPath 回答に応じた分岐**:
   - **OK の場合**: CI に SignPath によるコード署名手順を追加する。
   - **NG の場合**: MSIX（Microsoft Store 経由の署名・配布）を評価する。

### 3.2 MSIX を先行採用しない理由
MSIX パッケージ化を最初から主軸にしない理由は以下のとおり。

- **書き込み制限とファイル仮想化**: MSIX ではインストール先ディレクトリへの書き込みができず、ファイルシステム／レジストリの仮想化が介入する。
- **既存ランタイム構成の作り直しが必要**: `llama-server` 子プロセスの起動管理、ローカルポートの扱い、モデルファイルのダウンロード先・配置パスの仕組みを MSIX の制約に合わせて作り直す必要がある。
- **更新経路の二重化**: 更新が Microsoft Store 経由に一本化されるため、既存の自己アップデーター機能とは別に管理・保守する二重構成になる。
- **Inno Setup の優位性**: Inno Setup であれば既存のランチャー（`launcher.ps1` 等）およびローカル実行ディレクトリ構成をほぼそのまま流用して配布できる。

---

## 4. PLaMo モデル配布・ライセンス要件

- **同梱せず初回ダウンロード**: 翻訳モデル（PLaMo）はインストーラ／exe には同梱せず、初回起動後またはモデル管理画面からのダウンロードで取得する。
- **同意 UI の必須表示要件**:
  - 商業利用を行う場合の事前登録が必要であること
  - 商業利用に関する売上 10 億円上限の条件
  - 「Built with PLaMo」の明示義務があること
- **ダウンロード処理の必須要件**:
  - ダウンロード後の **SHA-256 検証** を必須とする
  - オフライン環境やダウンロード失敗時に備えた **手動配置フォールバック**（ローカルの GGUF ファイルを選択・登録できる導線）を維持・提供する

---

## 5. 未確認事項・残課題

以下の3点は現時点で未確定であり、今後確認・検証が必要である。

1. **SignPath 規約の解釈**: プロジェクト本体が単一 OSI ライセンス（AGPL-3.0-only）であり依存ライブラリを AGPL 条件でのみ使用する場合に、`"without commercial dual-licensing for all components"` 条項へ抵触するかどうか（SignPath への照会待ち）。
2. **Microsoft Store 個人登録費用および審査可否**: SignPath が NG となった場合の代替案として、個人開発者アカウントの登録費用と、フル trust の MSIX パッケージがローカル HTTP サーバーの待受・子プロセス（`llama-server`）起動・外部からのモデルファイルダウンロードを含む構成で Store 審査を通過できるか。
3. **AGPL ソース提供の足りる形式**: PyMuPDF wheel 等をインストーラに同梱して配布する場合に、AGPL 第6条・対応ソース提供義務として GitHub Release へのソースリンクおよび sdist 添付で要件を十分に満たせるか（法務的な最終確認は未実施）。

---

## 6. 実装状況（2026-12-16：未署名 Inno Setup ＋ ポータブル ZIP 基盤）

後段の MSIX / Microsoft Store 展開の前段階として、未署名 Inno Setup インストーラーおよび補助ポータブル ZIP をビルドできる基盤を実装した。

| 対象ファイル | 役割・実装内容 |
|---|---|
| `packaging/build_payload.ps1` | `python-build-standalone`（CPython 3.13）＋ `uv.lock` 固定依存（`--require-hashes`）、ビルド済み `frontend/dist`（Node.js / `node_modules` 非同梱）、`llama.cpp b12167`（Vulkan GPU + CPU 専用、SHA-256 検証付き）、ライセンス文書群、`compileall` 事前コンパイル済みペイロードおよびポータブル ZIP を組み立てる。GGUF モデルは一切同梱しない。 |
| `pb_launcher/launcher.pyw` / `_backend_runner.py` / `job_object.py` | `pythonw.exe` 直接起動ランチャー。`backend.api.instance_lock.SingleInstanceLock` による単一インスタンス制御、`127.0.0.1` 固定待受、`llama-server`（Vulkan 優先→CPU 自動フォールバック）および FastAPI のヘルスチェック待ち、Windows Job Object（`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`）による `llama-server` / バックエンドの道連れ終了、終了時の未完了ジョブ確認を実装。初回モデル未設定時は `scripts/model_setup.ps1`（ライセンス同意・ダウンロード／ローカル参照・保存先選択）または Web UI セットアップモードへ誘導する。 |
| `packaging/PaperBridgeLocal.iss` / `installer_notice_ja.txt` | 未署名 Inno Setup 6 スクリプト（`PrivilegesRequired=lowest` + ダイアログ切替、`AGPL-3.0-only` ライセンス表示、スタートメニュー／デスクトップショートカット作成、アンインストール時ユーザーデータ保持）。 |
| `.github/workflows/windows-installer.yml` | `windows-latest` 上でフロントエンドビルド → `build_payload.ps1` → `ISCC.exe` コンパイル → `SHA256SUMS.txt` 生成 → Artifact（`.exe` / `.zip` / `SHA256SUMS.txt`）アップロードを行うワークフロー（既存 `ci.yml` とは独立）。 |
| `backend/config.py` / `models/registry.py` / `api/app.py` / `scripts/model_setup.ps1` / `model_registry_common.ps1` | 保存先分離を実装。インストール先（`{app}`）への実行時書き込みを禁止（`PYTHONDONTWRITEBYTECODE=1` 併用）し、設定・DB・ログ・ロックを `%LOCALAPPDATA%\PaperBridgeLocal`（`PAPERBRIDGE_RUNTIME_DIR`）に集約、モデル保存先は `app_settings.json`（`models_dir`）／`PAPERBRIDGE_MODELS_DIR`／`model_setup.ps1` フォルダ選択／`PUT /api/models/managed-dir` によりユーザーが任意フォルダーへ分離可能とした。 |

---

## 7. 残課題・今後の移行手順

### 7.1 Windows Defender SmartScreen 警告案内文案（未署名配布用）

未署名インストーラー（`.exe`）を GitHub Release 等で配布する際は、リリースノートおよびダウンロード案内へ以下の文案を掲載し、必ず `SHA256SUMS.txt` と併せて案内する。

```markdown
### Windows Defender SmartScreen の警告が表示された場合（未署名プレビュー版）

本プレビュー版のインストーラー（`PaperBridgeLocal-Setup-*.exe`）には、現時点でコード署名（Authenticode）を付与していないため、初回実行時に **「Windows によって PC が保護されました」** という SmartScreen 警告が表示される場合があります。

1. 配布ファイルが改ざんされていないことを、同じリリースに添付された `SHA256SUMS.txt` で事前に確認してください（PowerShell 例）:
   ```powershell
   Get-FileHash .\PaperBridgeLocal-Setup-<version>-win-x64.exe -Algorithm SHA256
   ```
   出力されたハッシュ値が `SHA256SUMS.txt` の記載と完全一致することを確認してください。
2. 一致を確認したうえで実行する場合のみ、SmartScreen 画面の **「詳細情報」** をクリックし、表示された **「実行」** ボタンをクリックしてください。
3. インストーラーの警告を避けたい場合は、同リリースに添付のポータブル ZIP（`PaperBridgeLocal-*-win-x64-portable.zip`）を同様の SHA-256 検証後に展開し、`PaperBridgeLocal.bat` から起動することもできます（ただし展開済みフォルダーの初回起動時にもセキュリティ確認が出る場合があります）。
```

### 7.2 コード署名（SignPath Foundation / 商用証明書）の残課題

1. **SignPath Foundation 照会（未実施・ユーザー確認後に送信）**:
   - セクション 2.2 の要点に基づき、本体 `AGPL-3.0-only` ＋ 依存 `PyMuPDF`（AGPL 条件利用・商用ライセンス不使用）が SignPath 無料 OSS 署名の条件に適合するか問い合わせる。
2. **CI 署名ステップの追加（SignPath 承認後）**:
   - `.github/workflows/windows-installer.yml` の Inno Setup コンパイル後、`SHA256SUMS.txt` 生成前に SignPath 署名アクション（または証明書による `signtool.exe`）を挿入し、インストーラー `.exe`（および必要に応じて内部 Python ランチャー／バッチ補助実行ファイル）へ署名する。
   - 署名後に `SHA256SUMS.txt` を再計算すること。

### 7.3 MSIX（Microsoft Store）移行手順

今回の実装により、インストール先ディレクトリ（`{app}`）への書き込みゼロ・`%LOCALAPPDATA%` への設定／DB 集約・ユーザー選択可能なモデル保存先の 3 点は先行整備済みである。SignPath が利用不可となった場合、または正式配布チャネルとして Microsoft Store へ移行する場合は以下の手順で進める。

1. **個人開発者アカウント登録・料金確認**: Microsoft Partner Center での個人開発者登録可否・費用を確認する。
2. **`Package.appxmanifest` 作成と `runFullTrust` 宣言**:
   - ローカル HTTP サーバー（`127.0.0.1:8080` / `8000`）待受、`llama-server.exe` 子プロセス起動、ローカル PDF ファイルアクセスを行うため、`rescap:runFullTrust`（デスクトップブリッジ／フル信頼アプリ）としてマニフェストを定義する。
   - `Package.appxmanifest` のエントリポイントとして `python\pythonw.exe`（引数 `-B pb_launcher\launcher.pyw`）または薄いネイティブ／Win32 スタブ EXE を指定する。
3. **初回モデル設定 UI の PowerShell 依存解消検討**:
   - 現行は初回モデル未設定時に `powershell.exe -File scripts\model_setup.ps1` を起動している。MSIX 環境および Store 審査の安定性向上のため、初回起動時そのままバックエンド（Web UI セットアップモード）を立ち上げ、ブラウザ内 React UI（`ModelSelectionPanel` + `ModelLicenseNotice` + フォルダ選択 API）のみでモデル保存先指定・ライセンス同意・ダウンロード・`llama-server` 起動まで完結させる導線への一本化を検討する。
4. **MSIX パッケージ生成・ローカル検証**:
   - Windows SDK の `makeappx.exe pack` で `dist\payload` から `.msix` を生成し、自己署名テスト証明書（`signtool.exe`）でローカル実機インストール、Store VFS 環境下での `%LOCALAPPDATA%` 実パス解決・`SingleInstanceLock`（`Global\` / `Local\` Mutex）・`llama-server` 起動および Job Object 終了を確認する。
5. **Store 審査提出・公開**:
   - Store 提出時は Microsoft Store 側の署名が付与される。審査では外部からの GGUF モデルダウンロード導線・AGPL-3.0-only 表記・PLaMo ライセンス明示（Built with PLaMo）の審査指摘有無を確認する。

### 7.4 未検証事項（2026-12-16 時点）

- Linux 作業環境上での作成のため、GitHub Actions（`windows-latest`）上での `build_payload.ps1` 実ダウンロード・`uv export/pip install`・`ISCC.exe` コンパイル実ビルドは未実行。
- クリーン Windows 実機でのインストーラー導入、初回 `model_setup.ps1` 誘導、Edge `--app` 終了時の Job Object による `llama-server.exe` 道連れ終了、アンインストール後の `%LOCALAPPDATA%` 保持は実機未検証。
- `tests/scripts/test_model_ps_scripts.ps1` および `pytest` / `vitest` 全体スイートは GitHub Actions（`ci.yml` / `windows-installer.yml`）上で最終確認予定。
