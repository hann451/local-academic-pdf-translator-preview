# PaperBridge Local — README デモ動画 2本 制作計画書

- **対象リポジトリ:** `hann451/local-academic-pdf-translator-preview`
- **基準ブランチ / UI世代:** `feat/ui-ux-refresh-20261204`（Round 3 刷新後 / Scholarly Archival Desk）
- **担当ロール:** 計画（Neon）
- **作成日:** 2026-12-05
- **関連ドキュメント:** [`README.md`](../README.md) / [`docs/UI_DESIGN.md`](UI_DESIGN.md) / [`docs/UI_REFRESH3_PLAN.md`](UI_REFRESH3_PLAN.md) / [`scripts/setup_wizard.ps1`](../scripts/setup_wizard.ps1)

---

## 1. 背景・目的と成果物サマリ

現在の `README.md` にはブランチ `docs/qiita-v03-assets` 上の図解スライド式 GIF（`08_zip_setup_walkthrough.gif` / `09_app_full_workflow_demo.gif` 等）が掲載されているが、いずれも **旧 UI ベースの静止図解** であり、Round 3 で刷新された実画面（はじめての使い方ガイド、進捗％＋「残り時間の目安」の 2 柱ヒーロー、わかりやすい活動行、モデル切替・ソフトウェア更新導線）を反映していない。

本計画では、初見の Windows ユーザーが **「迷わず導入でき、翻訳からレビュー・更新まで現行 UI の動きを直感的に把握できる」** 状態を目指し、以下の 2 本のデモ動画を実録画ベースで刷新する。

| No. | 動画名 | 役割・対象読者 | 収録方針 | 目標尺 | 目標 GIF 容量 | 必須上限 |
| --- | --- | --- | --- | --- | --- | --- |
| **動画1** | **導入動画** | 初見ユーザー向け。GitHub ZIP 取得〜展開〜`初回セットアップ.bat`〜起動までを迷わず追える | GitHub 取得は **実録画**、Windows 操作部は **Windows 風ステップ図解**、最終到達は **現行 UI 画面1** | 約 **18.0 秒** | **500〜750 KB** | **< 1 MB**（1,048,576 B 未満） |
| **動画2** | **アプリ紹介動画** | 導入検討・利用開始ユーザー向け。画面1→翻訳開始→画面3進捗ヒーロー→完了・対訳レビュー→画面4モデル切替・更新を一貫紹介 | 全編 **現行 UI（Round 3）の実録画** | 約 **19.5 秒** | **700〜900 KB** | **< 1 MB**（1,048,576 B 未満） |

### 1.1 技術制約・配信要件

- **解像度:** `1160 × 720`（既存 README GIF 群 `01_` / `08_` / `09_` / `10_` と完全統一）
- **ファイル容量（厳守）:**
  - GitHub Contents API で `docs/qiita-v03-assets` ブランチへ push するため、**GIF は各 1 MB 未満が必須**（安全マージン込みで **900 KB 以下** を実運用目標とする）。
  - MP4（H.264 / `yuv420p` / `+faststart`）も各 **1 MB 未満** を目標として生成を試みるが、1 MB を超える場合または README 運用上不要な場合は **GIF のみ** を納品する。
- **フレームレート方針:**
  - 実録画パート: 動作区間 **10 fps** 前後（静止閲覧区間は可変フレーム遅延で 1 フレームに統合し容量を節約）。
  - 図解スライドパート: **静止カット割り**（1 カット 1〜2 フレーム、1.5〜2.4 秒保持）。
- **再生互換性:** README には軽量 GIF を Markdown 画像記法でインライン配置し、**スマートフォン版 GitHub（iOS / Android）および PC ブラウザーの双方で自動再生**できること。
- **権利・プライバシー方針:**
  - 動画2 で使用する論文 PDF は、`scripts/generate_test_pdfs.py` が生成する **著作権フリーの合成学術 PDF**（`two_col_figures_tables_2p.pdf` または `single_col_math.pdf`）のみを使用する。外部の市販論文・実在著者論文は映さない。
  - ローカルユーザー名・実ファイルパス（`C:\Users\<実名>`）・認証トークン（`X-PaperBridge-Token`）・API キー等は一切画面に映さない。
  - 動画2 の実録画では、Linux 収録環境で `llama-server` 実機を動かさずに Round 3 の現行 React UI＋PDF.js キャンバスを再現するため、Playwright の API ルート制御（決定論的デモデータ）を用いて実 UI を駆動する。虚偽のベンチマーク数値は一切表示しない。

---

## 2. デザイン仕様（Scholarly Archival Desk 準拠）

動画のキャプション帯・ステップチップ・図解スライド・操作ハイライトは、すべて [`docs/UI_DESIGN.md`](UI_DESIGN.md) および [`frontend/src/styles.css`](../frontend/src/styles.css) の **Scholarly Archival Desk** トークンに完全準拠する。

### 2.1 使用カラーパレット

| 用途 | トークン対応 | Hex 値 | 使用箇所 |
| --- | --- | --- | --- |
| 紙地背景 | `--color-bg-canvas` | `#F7F6F2` | キャプション帯背景、図解スライド外枠ボード |
| サーフェス | `--color-surface` | `#FFFFFF` | 図解内カード、モーダル・ダイアログ本体 |
| サブサーフェス | `--color-surface-subtle` | `#EFEDE6` | ツールバー、チップ背景、選択メニュー補助面 |
| 境界線（弱 / 強） | `--color-border-subtle` / `strong` | `#DDD9CE` / `#78756C` | カード枠、区切り線、ウィンドウ枠 |
| 本文インク（主 / 副 / 補助） | `--color-text-primary` / `secondary` / `muted` | `#1A1D21` / `#3F4650` / `#555D68` | キャプション本文、補足テキスト、未到達ドット |
| **Oxford Navy（主アクセント）** | `--color-primary` | `#1E3A5F` | キャプション帯上端ルール、ステップチップ塗り、進捗ドット、主注目枠 |
| Oxford Navy 補助 | `--color-primary-soft` / `border` | `#EBF1F8` / `#9CB6D4` | 図解内選択行ハイライト、情報パネル |
| **Editorial Claret（強調・注意）** | `--color-formula-text` | `#732343` | クリック強調リング、重要操作（`すべて展開`・`初回セットアップ.bat`・数式保護）の強調枠 |
| Editorial Claret 補助 | `--color-formula-bg` / `border` | `#F8ECF1` / `#CFA0B3` | 要点バッジ（「ZIPのまま実行しない」「数式保護」等） |
| 完了・OK | `--color-success-text` / `bg` / `border` | `#155734` / `#EAF6EE` / `#8CC7A3` | プリフライト OK、セットアップ完了、翻訳 100% 状態 |
| 更新通知 | `--color-launch-text` / `bg` / `border` | `#11535E` / `#E6F4F6` / `#8CC4CE` | ソフトウェア更新タグ |

### 2.2 厳守する禁止事項（Anti-Slop チェック基準）

- **グラデーション禁止:** `linear-gradient` / `radial-gradient` / `conic-gradient` はキャプション帯・スライド背景・ボタン・強調枠を含め一切使用しない。
- **汎用青 `#2563eb` および紫 `#7c3aed` の使用禁止:** Windows 風図解の選択ハイライトであっても `#2563eb` は使わず、必ず Oxford Navy `#1E3A5F`（面は `#EBF1F8`）で統一する。
- **最小文字サイズ:** 画面内補助ラベル含め `12px` 未満（`11px` 等）は禁止。スマホ GitHub（実表示幅 360〜390px、縮小率約 1/3）でも判読できるよう、**キャプション帯の本文は 20〜22px Bold**、**ステップチップは 14px Bold** を基準とする。
- **過度な装飾禁止:** ドロップシャドウ乱用、点滅アニメーション、過剰な絵文字装飾は行わない。

### 2.3 共通フレームレイアウト（`1160 × 720`）

アプリ本体のスティッキーヘッダーや下端 CTA ボタンをキャプションで覆い隠さないため、**録画／図解ステージとキャプション帯を上下に明確分離**する。

```text
+-------------------------------------------------------------------+  y = 0
|                                                                   |
|                  メイン表示ステージ（1160 × 640）                  |
|      実録画ビューポート（1160×640）または Windows風図解スライド      |
|      ※ 幅1160px > 1024px のためアプリの2カラムデスクトップ表示を維持 |
|                                                                   |
+===================================================================+  y = 640 (3px solid #1E3A5F)
| [STEP 1/6]  キャプション本文（20px Bold #1A1D21・1行28文字以内）  ●○○○○○ |  キャプション帯（1160 × 80, bg #F7F6F2）
|             サブ補足が必要な場合のみ右側または2行目（13px #3F4650） [要点チップ] |
+-------------------------------------------------------------------+  y = 720
```

- **キャプション帯仕様（`1160 × 80`）:**
  - 背景色: `#F7F6F2`（フラット塗り・GIF パレット消費を極小化）
  - 上端境界線: `3px solid #1E3A5F`（画面1 `.card-primary-stage` の意匠を踏襲）
  - 左: **ステップチップ**（背景 `#1E3A5F`、文字 `#FFFFFF`、`14px Bold`、左右パディング `12px`、高さ `30px`、`border-radius: 4px`、例: `STEP 1 / 6`）
  - 中央: **メインキャプション**（`#1A1D21`、`21px Bold`、`Noto Sans CJK JP`、1 行 **最大 28 文字目安** でスマホ縮小時も潰れない長さに抑える）
  - 右上: **プログレスドット**（完了・現在 `#1E3A5F`、未到達 `#DDD9CE`、直径 `8px`、間隔 `6px`）
  - 右下（該当時のみ）: **要点チップ**（背景 `#F8ECF1`、枠 `1px solid #CFA0B3`、文字 `#732343`、`13px Bold`、例: `コマンド入力不要` / `ZIP展開が必須` / `数式自動保護` / `モデル・設定保持`）
- **操作ハイライト仕様:**
  - クリック対象・注目箇所の強調枠: `2.5px solid #732343`（Editorial Claret）の角丸矩形（`radius: 6px`）、背景塗りなしまたは `rgba(115, 35, 67, 0.08)`。
  - 実録画内のカーソル演出: 録画用オーバーレイまたは SVG カーソル（白縁＋`#1A1D21` 塗り、クリック瞬間のみ `#732343` のフラットな `2px` 静止リングを 2 フレーム表示）。

---

## 3. ファイル命名規則・ブランチ戦略・README 配置

### 3.1 既存アセット棚卸し（`origin/docs/qiita-v03-assets`）

実測値（2026-12-05 時点）：

| 既存ファイル名 | サイズ | 解像度 | フレーム数 / 尺 | README 参照行 | 現行状態 |
| --- | ---: | --- | --- | --- | --- |
| `01_hero_new_ui_progress.gif` | 652.6 KB | 1160×720 | 11f / 8.35s | `README.md` L83 | 旧 UI 図解 |
| `03_startup_progress_window.gif` | 423.1 KB | 780×440 | 7f / 6.05s | `README.md` L33 | Windows 起動進捗 |
| `08_zip_setup_walkthrough.gif` | 331.2 KB | 1160×720 | 7f / 15.80s | `README.md` L19 | 旧 UI 図解（**今回置換対象**） |
| `09_app_full_workflow_demo.gif` | 662.2 KB | 1160×720 | 6f / 13.60s | `README.md` L62 | 旧 UI 図解（**今回置換対象**） |
| `10_model_switch_and_update.gif` | 431.9 KB | 1160×720 | 5f / 11.70s | `README.md` L115 | 旧 UI 図解 |

### 3.2 ファイル命名・ブランチ決定：**新番 `11_` / `12_` を採用**

既存の `08_` / `09_` を上書きせず、連番規則（`NN_<slug>.gif`）を踏襲した **新番 `11_` / `12_`** を `docs/qiita-v03-assets` ブランチへ追加する。

- **採用ファイル名:**
  - 動画1（導入動画）: **`11_setup_walkthrough_demo.gif`**（MP4 併設時: `11_setup_walkthrough_demo.mp4`）
  - 動画2（アプリ紹介動画）: **`12_app_showcase_demo.gif`**（MP4 併設時: `12_app_showcase_demo.mp4`）
- **配置ブランチ:** `docs/qiita-v03-assets`
- **公開 Raw URL:**
  - `https://raw.githubusercontent.com/hann451/local-academic-pdf-translator-preview/docs/qiita-v03-assets/11_setup_walkthrough_demo.gif`
  - `https://raw.githubusercontent.com/hann451/local-academic-pdf-translator-preview/docs/qiita-v03-assets/12_app_showcase_demo.gif`
- **新番（`11_` / `12_`）を選ぶ理由:**
  1. **CDN / Camo キャッシュ汚染の回避:** GitHub の画像プロキシ（`camo.githubusercontent.com`）は同一 URL を長時間キャッシュするため、同名上書きでは閲覧者に旧 GIF が残り続けるリスクがある。
  2. **外部記事リンクの保護:** ブランチ名 `docs/qiita-v03-assets` が示す通り、過去の Qiita 記事や旧コミットから `08_` / `09_` が直接参照されている可能性があり、既存ファイルを破壊しない方が安全。
  3. **ロールバックと差分比較の容易性:** 問題発生時に README の 2 行を戻すだけで即時復元できる。

### 3.3 README.md 内の配置と差し替えマッピング

| 対象箇所（`README.md`） | 節名 | 現行参照 | 差し替え後 / 扱い | 併せて行う本文調整 |
| --- | --- | --- | --- | --- |
| **L19**（必須置換） | `### ZIP ダウンロード 〜 初回自動セットアップ手順` | `08_zip_setup_walkthrough.gif` | **`11_setup_walkthrough_demo.gif`** | alt を `![GitHub ZIP取得から初回セットアップ・起動までの導入デモ](...)` へ更新 |
| **L62**（必須置換） | `## アプリの使い方・全体ワークフロー` | `09_app_full_workflow_demo.gif` | **`12_app_showcase_demo.gif`** | alt を `![現行UIデモ：PDF登録・進捗と残り時間・対訳レビュー・モデル切替と更新](...)` へ更新。L58〜L60 の直後に **4. 画面4（用語集・診断）** の 1 行説明を追加し、動画2の構成と本文を一致させる |
| L33（据え置き） | `### ショートカットからの起動と進捗ウィンドウ` | `03_startup_progress_window.gif` | 据え置き | Windows ネイティブ進捗ウィンドウの補足として有効 |
| L83（整理推奨） | `### ① 画面デザインの刷新 ＆ 進捗（％）・予測残り時間（ETA）表示` | `01_hero_new_ui_progress.gif` | **推奨:** L85 の `<details>`（刷新前後の画面比較）内へ移動し「旧 UI 刷新時の参考図解」として退避、または削除して上の動画2へ案内 | 現行 Round 3 実録画の動画2と旧 UI 図解が同ページに混在する混乱を防ぐ。最小変更で進める場合は今回スコープでは L19・L62 の 2 箇所のみ差し替え、L83/L115 整理を後続 PR とする |
| L115（整理推奨） | `### ③ モデル選択・推論サーバー自動切替 ＆ ワンクリック自己アップデート` | `10_model_switch_and_update.gif` | **推奨:** 動画2の Cut 2-5〜2-6 が現行 UI 実録画で完全カバーしているため削除または `<details>` へ退避し、動画2への案内文へ統合 | 同上（最小変更時は L19・L62 のみ先行差し替え可） |

> **MP4 リンクの扱い（任意）:** MP4 が各 1 MB 未満で生成・push できた場合のみ、GIF 直下に小さな 1 行テキストリンク（例: `<p><sub>高画質版（MP4）は<a href="...">こちら</a></sub></p>`）を置く選択肢がある。ただしスマホ GitHub での直接再生体験を損なわないよう、インライン表示の主役は常に **GIF** とする。MP4 が 1 MB を超える場合は無理に置かず GIF 単独とする。

---

## 4. 動画1「導入動画」カット表（`11_setup_walkthrough_demo.gif`）

- **目的:** Windows に不慣れな初見ユーザーが、コマンドを一切打たずに GitHub から導入し、デスクトップのショートカットから現行アプリを開くまでを迷わず完走できるようにする。
- **構成:** 全 6 カット / 総尺 **18.0 秒**（実録画 1 カット＋Windows 風図解 4 カット＋現行 UI 到達 1 カット）
- **実在スクリプト準拠:** カット 1-4〜1-5 のダイアログタイトル・ボタン文言・モデル表記は [`scripts/setup_wizard.ps1`](../scripts/setup_wizard.ps1)（L501, L512, L543, L699, L734–735, L804, L1139）と完全一致させる。

| Cut | ステップチップ | 尺（累計） | 収録方式 / fps | 画面内容・再現する実要素 | 操作・強調演出 | キャプション文言（そのまま使用） | 右下要点チップ |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **1-1** | `STEP 1 / 6` | **4.2s** (0.0–4.2s) | **実録画** (10 fps / 静止統合) | GitHub 実画面 `hann451/local-academic-pdf-translator-preview`。リポジトリ上部で緑の **`<> Code`** ボタンをクリック → ドロップダウン内の **`Download ZIP`** をクリック。 | `<> Code` と `Download ZIP` に Claret (`#732343`) 注目枠＋クリックリング。クリック後、右上に「`main.zip` をダウンロード」完了トースト風の小バッジを添えてもよい（または実ブラウザーのダウンロード完了表示）。 | **`<> Code` → `Download ZIP` から最新版を取得** | `アカウント不要` |
| **1-2** | `STEP 2 / 6` | **2.6s** (4.2–6.8s) | **Windows 風図解** (静止 2 枚: 1.1s + 1.5s) | Windows エクスプローラーのダウンロードフォルダー。`local-academic-pdf-translator-preview-main.zip` を選択 → 右クリックメニューで **「すべて展開...」** を強調表示。フレーム2で「圧縮 (ZIP 形式) フォルダーの展開」ダイアログの **「展開」** ボタンを強調。 | コンテキストメニューの「すべて展開...」を Oxford Navy 選択行 (`#EBF1F8` + `#1E3A5F` 枠)＋Claret 枠で強調。画面右上に小さく `ZIP内のまま実行せず必ず展開` 注意カードを配置。 | **ZIP を右クリック →「すべて展開」で必ず解凍** | `ZIP展開が必須` |
| **1-3** | `STEP 3 / 6` | **2.4s** (6.8–9.2s) | **Windows 風図解** (静止 2 枚: 1.0s + 1.4s) | 展開後のフォルダー内ファイル一覧（`初回セットアップ.bat`、`起動する.bat`、`CPUモードで起動.bat`、`README.md` 等、実リポジトリ直下の構成を再現）。 | **`初回セットアップ.bat`** の行を選択状態にし、Claret 枠＋ダブルクリック演出（`×2` 小バッジ）で明確に指し示す。 | **展開先の「初回セットアップ.bat」をダブルクリック** | `コマンド入力不要` |
| **1-4** | `STEP 4 / 6` | **3.2s** (9.2–12.4s) | **Windows 風図解** (静止 2 枚: 1.5s + 1.7s) | 実在ウィザード **`PaperBridge Local - 初回自動セットアップ`**（`scripts/setup_wizard.ps1` 準拠）。<br>・モデル選択欄: 既定 **`PLaMo 3 Translate 0.8B (Q4_K_M)`（約 0.57 GB）**＋「公式 Hugging Face からダウンロードする」選択済み<br>・利用条件欄: `PLaMoコミュニティライセンス契約` の同意チェックボックス ON<br>・下部ボタン: **「同意して開始」** | フレーム1でモデル既定 `0.8B` と同意チェック ON を Oxford Navy 枠で強調 → フレーム2で **「同意して開始」** ボタンを Claret 枠＋クリックリングで押下。 | **既定の 0.8B モデル・利用条件に同意して開始** | `既定 0.8B (約0.57GB)` |
| **1-5** | `STEP 5 / 6` | **3.0s** (12.4–15.4s) | **Windows 風図解** (静止 2 枚: 1.4s + 1.6s) | フレーム1: **`PaperBridge Local - 環境構築中...`** 進捗ウィンドウ（Python / uv / Node.js / llama.cpp / 0.8B モデルを自動構築中のバー＋「既存 Python 環境・PATH は変更しません」の安心メモ）。<br>フレーム2: 完了後、Windows デスクトップ上の **`PaperBridge Local`** ショートカットアイコンをダブルクリック。 | フレーム1はプログレスバー（`#1E3A5F`）と 5 項目の自動チェック表示。フレーム2はデスクトップの **`PaperBridge Local`** アイコンに Claret 枠＋ダブルクリック演出。 | **自動構築が完了したらデスクトップから起動** | `既存環境は変更なし` |
| **1-6** | `STEP 6 / 6` | **2.6s** (15.4–18.0s) | **現行 UI 実画面** (静止 1〜2 枚) | ブラウザーで `http://127.0.0.1:8080/` の **現行 Round 3 UI・画面1「ホーム・設定」** が開いた状態（ヘッダー `PaperBridge Local`＋`ローカル完結・数式保護` バッジ＋「はじめての使い方」ガイド表示）。 | 画面1の「はじめての使い方」バーとドロップゾーンがくっきり見える静止ホールド（ループ終端の余韻）。 | **ブラウザーが開けば準備完了！すぐ翻訳できます** | `初回から迷わず開始` |

### 4.1 初見ユーザーのつまずき防止チェック（動画1 固有）

- **つまずき①「ZIP の中をダブルクリックしてしまう」:** Cut 1-2 に `ZIP展開が必須` チップと右クリック「すべて展開」の明確な視覚強調を入れる。
- **つまずき②「どの .bat を押すかわからない」:** Cut 1-3 で実在する 5 本の `.bat` の中から **`初回セットアップ.bat`** だけをハイライトする。
- **つまずき③「どのモデルを選べばいいか迷う」:** Cut 1-4 で **既定 `0.8B`（約 0.57 GB）のまま** 同意チェック→「同意して開始」を押すだけでよいことを明示する（高精度な 2B への切替は動画2 画面4 で見せる）。

---

## 5. 動画2「アプリ紹介動画」カット表（`12_app_showcase_demo.gif`）

- **目的:** Round 3 刷新後の現行 UI が実際にどう動くかを、**画面1 → 翻訳開始 → 画面3 進捗ヒーロー → 完了・対訳レビュー → 画面4 モデル切替・更新** の一貫したストーリーで見せる。
- **構成:** 全 6 カット / 総尺 **19.5 秒**（すべて現行 Round 3 React UI の実録画）
- **使用 PDF:** `scripts/generate_test_pdfs.py` で生成する著作権フリー学術 PDF（推奨: `single_col_math.pdf` または `two_col_figures_tables_2p.pdf` — タイトル・アブストラクト・インライン数式 $\alpha_i, \beta_i, \theta_t$・独立数式 `(1)` `(2)`・図キャプション・参考文献を含むため、学術論文らしさと数式保護が一目で伝わる）。

| Cut | ステップチップ | 尺（累計） | 収録方式 / fps | 画面・主要 `data-testid` | 実録画する操作と画面変化 | キャプション文言（そのまま使用） | 右下要点チップ |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **2-1** | `画面1 · 登録` | **3.5s** (0.0–3.5s) | **実録画** (10 fps 動作＋1.5s 静止) | **画面1「ホーム・設定」**<br>`first-run-guide`<br>`pdf-dropzone`<br>`preflight-result-card`<br>`preflight-status-badge` | 初期表示で「はじめての使い方」（`1 PDFを登録 → 2 設定を確認して翻訳開始 → 3 結果を確認して保存`）が表示された状態から、テスト論文 PDF を登録 → ステップ 1 が **`✓ PDFを登録`** へ切り替わり、下部に **`テキスト抽出可能 (OK)`** 緑バッジと総ページ数・ファイルサイズが表示される。 | **PDF を登録すると自動でテキスト・安全性を検査** | `はじめてガイド付き` |
| **2-2** | `画面1 · 開始` | **2.3s** (3.5–5.8s) | **実録画** (10 fps 動作＋1.0s 静止) | **画面1 右カラム「2. 翻訳設定」**<br>`inference-mode-select`<br>`start-job-btn` | 翻訳エンジン欄に **`実機推論（llama.cpp + PLaMo 3 Translate 0.8B Q4_K_M @ 127.0.0.1:8000）`** が選ばれた状態を確認し、活性化した Oxford Navy の **`実機翻訳ジョブを開始 (PLaMo 3 Translate 0.8B)`** ボタンをクリック → 画面3 へ遷移。 | **設定を確認してワンクリックでローカル翻訳を開始** | `外部送信なし` |
| **2-3** | `画面3 · 進捗` | **4.7s** (5.8–10.5s) | **実録画** (10 fps 連続) | **画面3「進行・対訳レビュー」**<br>`job-eta`<br>`job-progress-percent`<br>`job-progress-bar`<br>`job-activity-summary`<br>`job-elapsed-time` | Round 3 の **進捗ヒーロー** がリアルタイムに進行。<br>・左 KPI **`残り時間の目安`**（`約 42 秒` → `約 24 秒` → `約 8 秒`）<br>・右 KPI **`進捗`**（`18%` → `46%` → `78%` → `94%`）<br>・10px プログレスバー（`#1E3A5F`）がスムーズに伸長<br>・活動行が段階遷移（`1 / 2 ページ目のレイアウトと数式を解析しています...` → `2 / 2 ページ目を翻訳しています（18 / 24 ブロック完了）` → `日本語PDFを組版・出力しています...`）<br>・4 段階マイルストーンが `1. 準備・解析` → `2. 翻訳` → `3. 組版・検証` へ進行 | **進捗％・残り時間の目安・現在作業をひと目で把握** | `ETA 平滑化表示` |
| **2-4** | `画面3 · 確認` | **4.0s** (10.5–14.5s) | **実録画** (10 fps 動作＋2.2s 静止) | **画面3 完了・レビュー領域**<br>`job-progress-bar` (`.is-done`)<br>`artifact-list`<br>`review-block-list`<br>`manual-editor-panel`<br>`inspector-protected-items` | 進捗 **`100%`**・バーが **Success Green (`#155734`)**・`ステータス: 完了` に変化した直後、画面下部の **見開きレビュー領域**（左: `英語原本 PDF`＋ブロック枠 / 右: `日本語組版 PDF`）と右ペイン **「対訳の確認・手動修正」**（原文・保護記号 `{v1}` バッジ・手動修正テキスト欄・`🔄 PDFを再組版`・`💾 保存先を選んで保存` ボタン）を表示し、ブロック 1 件を選択して確認できる様子を見せる。 | **完了後は見開き対訳の確認・手動修正・保存まで完結** | `AI再翻訳なしで再組版` |
| **2-5** | `画面4 · モデル` | **2.5s** (14.5–17.0s) | **実録画** (10 fps 動作＋1.2s 静止) | **画面4「用語集・診断」**<br>`nav-screen4-btn`<br>`model-selection-panel`<br>`registered-models-list`<br>`select-model-btn-*` | 上部ナビの **`4 用語集・診断`** タブをクリック → モデル管理パネルを表示。登録済みモデルの `PLaMo 3 Translate 0.8B`（使用中）から高精度な **`PLaMo 3 Translate 2B`** の **`切替`** ボタンをクリックし、使用中バッジ更新＋推論サーバー再起動導線が表示される流れを見せる。 | **高精度な 2B モデルへの切替も画面4からワンクリック** | `0.8B / 2B / 8B 対応` |
| **2-6** | `画面4 · 更新` | **2.5s** (17.0–19.5s) | **実録画** (10 fps 動作＋1.4s 静止) | **画面4 最上部カード**<br>`software-update-card`<br>`check-update-btn`<br>`update-available-banner`<br>`apply-update-btn` | 最上部「ソフトウェア更新」カードで **`🔄 更新を確認`** をクリック → `新しいバージョンが利用可能です` バナーと **`今すぐアップデートして再起動`** ボタンが表示される（モデルやユーザー設定を保持したまま更新可能）。 | **ソフトウェア更新もモデル・設定を保持したまま実行** | `モデル・設定保持` |

### 5.1 動画2 収録時の見せ方ポイント

- **スクロールは「1 回ジャンプ」で固定:** なめらかスクロール（`smooth`）は毎フレーム全画面ピクセルが変化して GIF 容量が激増するため禁止。Cut 2-3（進捗ヒーロー）→ Cut 2-4（完了・見開きレビュー）や Cut 2-5（モデル管理）→ Cut 2-6（ソフトウェア更新）の視点移動は、**`window.scrollTo({ top, behavior: "instant" })`** によるスパッとしたカット切り替えにする。
- **「処理の詳細（13ステージ）」等の `<details>` ドロワーは閉じたまま:** Round 3 で整理した軽快なファーストビューを見せるため、詳細ドロワーは展開しない。
- **完了バーの色変化を必ず見せる:** Cut 2-3 終端（94% Oxford Navy）→ Cut 2-4 冒頭（100% Success Green `.is-done`）の変化が視覚的な気持ちよさのハイライトになる。

---

## 6. 容量バジェット & エンコード設計（1 MB 未満必達）

### 6.1 容量バジェット見積り（`1160 × 720`）

| 項目 | 動画1（導入動画） | 動画2（アプリ紹介動画） |
| --- | --- | --- |
| 総尺 | 18.0 秒 | 19.5 秒 |
| 実効フレーム数（`mpdecimate` 後） | 約 **25〜38 フレーム**（Cut 1-1 実録画 15〜25f ＋ 図解・静止 10〜13f） | 約 **45〜65 フレーム**（動作バースト 35〜55f ＋ 静止ホールド 10f） |
| 推奨パレット色数 | **64〜96 色** | **96 色**（超過時は 64 色へ段階削減） |
| ディザ設定 | `dither=none`（フラット UI の文字エッジを鮮明化＋エントロピー最小化） | `dither=none`（PDF キャンバス含む場合は `bayer:bayer_scale=5` と比較し軽量・鮮明な方を採用） |
| 予想 GIF サイズ | **500〜750 KB** | **700〜900 KB** |
| 厳守上限（Contents API） | **< 1,048,576 B（1.00 MB）** | **< 1,048,576 B（1.00 MB）** |
| MP4 目標サイズ | **< 500 KB**（目標 < 1 MB） | **< 700 KB**（目標 < 1 MB） |

### 6.2 `ffmpeg` 推奨エンコードパイプライン

**① 中間フレーム列（PNG）または無圧縮動画から軽量 GIF を生成（2 パス・可変ディレイ対応）**

```bash
# 1) 重複静止フレームを統合しつつ最大 10fps に正規化（可変フレームレート維持）
#    動画1の図解パートと実録画パートは concat demuxer（duration 指定）で合成した中間 MP4 (crf=14) を入力とする
ffmpeg -y -i build/video2_master_1160x720.mp4 \
  -vf "mpdecimate=hi=64*8:lo=64*4:frac=0.33,palettegen=max_colors=96:stats_mode=diff:reserve_transparent=0" \
  build/video2_palette.png

ffmpeg -y -i build/video2_master_1160x720.mp4 -i build/video2_palette.png \
  -lavfi "mpdecimate=hi=64*8:lo=64*4:frac=0.33[v];[v][1:v]paletteuse=dither=none:diff_mode=rectangle" \
  -vsync vfr -loop 0 \
  build/12_app_showcase_demo.gif
```

> **補足（可変ディレイの注意点）:** `ffmpeg` の `-vsync vfr`＋`mpdecimate` 出力では、一部プレイヤーで極端に長いフレーム遅延（> 655 秒等）や先頭フレーム欠けが出ることがあるため、**各カットのフレーム列を明示的なミリ秒遅延（例: 動作区間 `100ms`、静止保持 `1500〜2200ms`）で `PIL.Image.save(..., save_all=True, optimize=True, duration=durations_ms, loop=0)` または `ffmpeg` concat demuxer 経由で組み立てる方式**を併用すると、尺とフレーム数を 100% 決定論的に制御できる。実測で **Pillow 最適化 vs ffmpeg `diff_mode=rectangle`** の両方を試して、画質同等かつバイト数が小さい方を採用する。

**② MP4 生成（1 MB 未満目標・任意併設）**

```bash
ffmpeg -y -i build/video2_master_1160x720.mp4 \
  -c:v libx264 -profile:v main -level 3.1 -pix_fmt yuv420p \
  -crf 26 -preset slow -movflags +faststart -an \
  build/12_app_showcase_demo.mp4
```

### 6.3 1 MB 超過時の段階的フォールバック手順

生成 GIF が `950 KB`（または厳守上限 `1,048,576 B`）を超えた場合、以下の順序で品質劣化を最小限に抑えながら圧縮する。

1. **Lever 1（パレット削減）:** `max_colors=96` → `64`（フラット UI のため 64 色でも視認性はほぼ維持される）。
2. **Lever 2（ディザ停止＋静止統合強化）:** `dither=none` 確定、`mpdecimate=hi=64*12:lo=64*5:frac=0.33`。
3. **Lever 3（動作区間の間引き）:** 実録画動作区間の fps を `10 fps` → `8 fps`（`125ms/frame`）へ調整。
4. **Lever 4（静止保持への集約）:** Cut 2-3 のプログレス変化ステップ数を 25 刻み → 12〜15 刻みへ整理（数値の読みやすさはむしろ向上する）。
5. **厳禁事項:** 解像度 `1160 × 720` の縮小、およびキャプション文字が読めなくなる過度な劣化は行わない。MP4 が `crf=30` でも 1 MB を超える場合は **GIF のみ** を採用する。

---

## 7. 制作手順（実装担当向け End-to-End ワークフロー）

### 7.1 確認済みローカル収録環境

本ワークスペース環境（Linux）では以下が利用可能であることを事前確認済み：
- `ffmpeg` / `ffprobe`（`/usr/bin/ffmpeg`）
- `python3`＋`Pillow (PIL)`
- `node` / `npm` / `npx`
- Playwright キャッシュ済み Chromium（`/home/hatch/.cache/ms-playwright/chromium-1255`）
- 日本語フォント：`Noto Sans CJK JP` / `Noto Serif CJK JP` / `Noto Sans Mono CJK JP`
- ビルド済み現行フロントエンド：`frontend/dist/`
- GitHub CLI：`gh`

> **リポジトリ保護ルール:** 収録用の一時スクリプト・Playwright インストール先・中間 PNG/MP4 ファイルは、**リポジトリ外の作業ディレクトリ**（例: `/tmp/pb-video-build`）に配置し、リポジトリの `package.json` / `package-lock.json` / `pyproject.toml` 等を一切変更しないこと。

### 7.2 ステップ別手順

#### Step 1: 著作権フリーのテスト PDF 準備

`scripts/generate_test_pdfs.py` を用いて、作業ディレクトリにテスト論文 PDF（`single_col_math.pdf` / `two_col_figures_tables_2p.pdf`）と、その日本語組版版サンプル PDF（画面3の見開きレビュー用）を生成する。

- 原本 PDF のテキスト・数式・レイアウトと整合する自然な日本語対訳（数式 `∫_0^∞ ... (1)`・変数 `E(x_i) = α_i + β_i`・引用 `[1, 2]` を保護した状態）をデモデータとして用意する。

#### Step 2: 動画1「導入動画」の素材制作

1. **Cut 1-1（GitHub ZIP 取得・実録画）:**
   - Playwright（`viewport: { width: 1160, height: 640 }`, `deviceScaleFactor: 1`, `locale: "ja-JP"`）で `https://github.com/hann451/local-academic-pdf-translator-preview` を開く（ネットワーク到達不可時は同等のローカル保存済み実ページ HTML を使用しないこと、必ず公開ページ実画面を録画する）。
   - カスタム高視認カーソルを注入し、`<> Code` ボタン移動→クリック→ドロップダウン表示→`Download ZIP` 移動→クリックまでを 10 fps 連番 PNG（約 42 枚、うち静止フレームは後段で統合）として収録する。
2. **Cut 1-2〜1-5（Windows 風ステップ図解・HTML/CSS レンダリング）:**
   - `1160 × 640` の自己完結 HTML テンプレートを作成し、Chromium ヘッドレスで PNG スクリーンショットを出力する（PIL 手描きより日本語フォント組版・アンチエイリアス・余白精度が格段に高い）。
   - すべての図解で **Scholarly Archival Desk パレット**（外枠 `#F7F6F2`、選択 `#EBF1F8`＋`#1E3A5F`、重要注目 `#732343`、グラデ禁止・`#2563eb` 禁止）を適用し、Cut 1-4〜1-5 の文言は `scripts/setup_wizard.ps1` の実テキストと完全一致させる。
3. **Cut 1-6（現行 UI 画面1 到達）:**
   - Step 3 で起動する現行 Round 3 フロントエンドの画面1 初期状態（`1160 × 640`）をキャプチャして接続する。

#### Step 3: 動画2「アプリ紹介動画」の実録画

1. **現行 UI の配信:**
   - `frontend/` で `npm run build`（必要時）後、`npm run preview -- --host 127.0.0.1 --port 4173` でビルド済み現行 Round 3 UI を起動する。
2. **Playwright 決定論的デモハーネス構築:**
   - `viewport: { width: 1160, height: 640 }`、`deviceScaleFactor: 1`、`locale: "ja-JP"` で Chromium を起動し、`page.route("**/api/**", ...)` で以下の API 応答を現行バックエンド契約（[`docs/API_CONTRACT.md`](API_CONTRACT.md)）通りに返す：
     - `GET /api/auth/session` / `GET /api/glossaries` / `GET /api/diagnostics`
     - `GET /api/models`（`PLaMo 3 Translate 0.8B` 使用中・`実翻訳確認済み`、`PLaMo 3 Translate 2B` 登録済み・`実翻訳確認済み`、`match_status: "matched"`）
     - `POST /api/documents/upload` & `GET /api/documents/{id}/pdf`（Step 1 で生成した著作権フリー PDF バイト列を返す）
     - `POST /api/jobs` & `GET /api/jobs/{id}`（ポーリングごとに `parsing` → `translating` 18%→46%→78% → `typesetting` 94% → `completed` 100% へと滑らかに進捗・ETA・ブロック数を更新。`is_mock_run: false` の実機表現として UI 挙動を録画）
     - `GET /api/jobs/{id}/blocks` / `GET /api/jobs/{id}/artifacts` / `GET /api/jobs/{id}/artifacts/mono_ja_pdf`（日本語組版 PDF バイト列を返すことで、画面3の PDF.js キャンバスに本物の英語原本 vs 日本語組版プレビューを描画する）
     - `POST /api/models/{id}/select`（0.8B → 2B 切替＋`mismatch` 応答で再起動ボタン表示）
     - `GET /api/system/update/check`（初回起動時は通知オフにして画面1をすっきり保ち、画面4で `🔄 更新を確認` を押した時に `update_available: true` を返す）
3. **10 fps キャプチャ:**
   - 各カットのシナリオ（Cut 2-1〜2-6）を実行しながら、`page.screenshot()` 間隔 100ms（10 fps）または CDP `Page.startScreencast` で連番 PNG を取得する。
   - 動作のない閲覧区間は静止 PNG 1 枚＋明示ディレイ（1200〜2200ms）として記録する。

#### Step 4: キャプション帯合成 & エンコード

1. Python（Pillow）または HTML 合成スクリプトで、各フレーム（`1160 × 640`）の下部に共通キャプション帯（`1160 × 80`）を結合し、`1160 × 720` の完成フレーム列を生成する。
   - キャプション帯は全カット共通のピクセル座標・色・フォントで生成し、カット切替時のチラつきをゼロにする。
2. Section 6.2 の `ffmpeg` 2 パス手順（および Pillow 最適化とのサイズ比較）で以下を出力する：
   - `11_setup_walkthrough_demo.gif`（必須 < 1 MB）
   - `12_app_showcase_demo.gif`（必須 < 1 MB）
   - （目標達成時のみ）`11_setup_walkthrough_demo.mp4` / `12_app_showcase_demo.mp4`（各 < 1 MB）

#### Step 5: 自動検査・目視確認

- `ffprobe` / Python スクリプトでサイズ・解像度・フレーム数・総尺・無限ループ設定・パレット禁止色（`#2563eb` 混入なし）を自動検証する。
- 各カットの代表フレーム（計 12 枚以上）を PNG 抽出し、さらに **幅 375px に縮小したモバイルプレビュー画像** を作って、スマホ GitHub 上でキャプション文字と進捗％・残り時間が明瞭に読めることを目視確認する。

#### Step 6: GitHub Contents API で `docs/qiita-v03-assets` ブランチへ push

GitHub Contents API（`PUT /repos/{owner}/{repo}/contents/{path}`）で各ファイルを 1 本ずつ登録する（既存ファイル更新時は `sha` を取得して付与）。

```bash
# 例: 11_setup_walkthrough_demo.gif を docs/qiita-v03-assets ブランチへ登録
FILE_PATH="build/11_setup_walkthrough_demo.gif"
REMOTE_NAME="11_setup_walkthrough_demo.gif"
BRANCH="docs/qiita-v03-assets"

# 1) 1MB未満の事前ゲート（厳守）
SIZE=$(stat -c%s "$FILE_PATH")
test "$SIZE" -lt 1048576 || { echo "ERROR: exceeds 1MB ($SIZE bytes)"; exit 1; }

# 2) 既存ファイルの SHA 取得（新規なら空）
EXISTING_SHA=$(gh api "repos/hann451/local-academic-pdf-translator-preview/contents/${REMOTE_NAME}?ref=${BRANCH}" --jq '.sha' 2>/dev/null || true)

# 3) base64 JSON ペイロード生成 & PUT（トークンは標準認証を使用、標準出力に秘密情報を出さない）
python3 - <<PY | gh api --method PUT "repos/hann451/local-academic-pdf-translator-preview/contents/${REMOTE_NAME}" --input -
import base64, json
with open("${FILE_PATH}", "rb") as f:
    b64 = base64.b64encode(f.read()).decode("ascii")
payload = {
    "message": "docs(assets): add Round 3 live-recorded README demo ${REMOTE_NAME}",
    "content": b64,
    "branch": "${BRANCH}",
}
if "${EXISTING_SHA}":
    payload["sha"] = "${EXISTING_SHA}"
print(json.dumps(payload))
PY
```

- 同様に `12_app_showcase_demo.gif`（および 1 MB 未満で採用する場合の MP4 2 本）を登録し、`curl -I` で `https://raw.githubusercontent.com/hann451/local-academic-pdf-translator-preview/docs/qiita-v03-assets/11_setup_walkthrough_demo.gif` 等が HTTP 200 かつ `content-type: image/gif` で返ることを確認する。

#### Step 7: `README.md` 更新

- Section 3.3 のマッピング表に従い、`README.md` の L19（動画1）と L62（動画2）の GIF URL・alt テキストおよび画面4の 1 行補足を更新する（推奨案採用時は L83 / L115 の旧 UI 図解も併せて整理）。

---

## 8. 検証チェックリスト（リリース前サインオフ用）

実装完了後、検証担当（Verifier）は以下の全項目をファイルパス・コマンド実測値・フレーム確認でサインオフすること。

### 8.1 技術・容量・互換性

- [ ] `11_setup_walkthrough_demo.gif` が **1,048,576 bytes（1 MB）未満** である（目標 ≤ 750 KB）
- [ ] `12_app_showcase_demo.gif` が **1,048,576 bytes（1 MB）未満** である（目標 ≤ 900 KB）
- [ ] 両 GIF の解像度が正確に **`1160 × 720`** である
- [ ] 両 GIF が無限ループ（`loop=0`）設定になっている
- [ ] 実録画区間が **8〜10 fps** でなめらかに動き、図解・静止保持区間は読み取れる十分な表示時間（1.5〜2.5 秒）が確保されている
- [ ] MP4 を併設する場合、各 **1 MB 未満**・`libx264`・`yuv420p`・`+faststart` を満たしている（満たせない場合は GIF のみにしている）
- [ ] `raw.githubusercontent.com/.../docs/qiita-v03-assets/11_setup_walkthrough_demo.gif` および `12_app_showcase_demo.gif` が HTTP 200 で取得できる

### 8.2 コンテンツ・UI 整合性

- [ ] **動画1:** GitHub `<> Code` → `Download ZIP` が **実録画** になっている
- [ ] **動画1:** 「右クリック『すべて展開』」「展開先の『初回セットアップ.bat』ダブルクリック」「モデル選択（既定 `0.8B`）・`PLaMoコミュニティライセンス契約` 同意」「デスクトップの『PaperBridge Local』から起動」の全 5 要素が欠落なく追える
- [ ] **動画1:** ウィザード図解のタイトル・ボタン文言が `scripts/setup_wizard.ps1` の実文言と一致している
- [ ] **動画2:** 全編が **Round 3 刷新後の現行 UI 実録画** である（旧 UI が一切混入していない）
- [ ] **動画2:** 画面1（はじめての使い方ガイド・PDF 登録・プリフライト OK）→ 翻訳開始 → 画面3 進捗ヒーロー（進捗％＋「残り時間の目安」＋わかりやすい活動行）→ 完了（緑バー）・見開き対訳レビュー → 画面4（0.8B→2B モデル切替・ソフトウェア更新）の全 5 フローが連続して映っている
- [ ] `README.md` の L19 / L62 の GIF 参照が新番 `11_` / `12_` へ差し替わっており、本文の説明（4 画面構成・手順）と矛盾がない

### 8.3 デザインシステム（Scholarly Archival Desk）

- [ ] キャプション帯・図解スライドが `#F7F6F2` / `#1E3A5F` / `#732343` / `#1A1D21` のパレットに統一されている
- [ ] **グラデーションが 0 箇所** である
- [ ] **禁止色 `#2563eb` / `#7c3aed` が 0 箇所** である
- [ ] 375px 幅（スマホ GitHub 相当）へ縮小した確認画像で、キャプション文字・ステップチップ・進捗％・残り時間が潰れず判読できる
- [ ] キャプション帯がアプリのヘッダーや主要ボタンを覆い隠していない

### 8.4 権利・プライバシー・リポジトリ衛生

- [ ] 動画2 に映る論文 PDF は `scripts/generate_test_pdfs.py` 由来の著作権フリー合成 PDF であり、第三者の著作物が含まれない
- [ ] 実ユーザー名・個人フォルダパス・認証トークン・API キー・`.env` 内容が 1 フレームも映り込んでいない
- [ ] 収録用の一時ファイルや `node_modules` 変更がリポジトリの作業ツリーに残っていない（`git status` がクリーン、変更は計画通りのファイルのみ）

---

## Round 2 制作メモ（2026-12-05、独立監査 VIDEO_AUDIT 65/100 を受けて再制作）

監査ブロッカー（GIF末尾フレーム消失・MP4時系列逆行・画面4欠落）への対応として全4ファイルを再制作した。計画からの意図的な変更と理由をここに明記する。

1. **動画1 Cut 1-1（GitHubページ）は静的レプリカのまま**: 制作環境（VM）のブラウザから github.com へ到達できない（トンネル接続失敗）ため実録画が不可能だった。レプリカの精度を上げ（カーソル位置・ファイル名表記・Publicチップ12.5px）、実操作の流れと同一に保った。
2. **動画2の使用PDFは `scripts/generate_test_pdfs.py` 生成の `single_col_math.pdf`** に統一した。ブロック座標・種別（独立数式・図・参考文献）は PyMuPDF で実PDFから抽出した実測値。日本語組版PDFは同レイアウトの翻訳版を合成し、レビュー画面右ペインに実描画されるようにした（組版結果の見本であり、実翻訳出力そのものではない）。
3. **画面2の SVG ラベル（10–11px）はアプリ本体の実UI** であり、動画側で改変すると実物と異なる表示になるため、そのまま収録した。§2.2 の「12px未満禁止」は制作側グラフィック（スライド・帯）に適用し、実UIの文字サイズは対象外とする。
4. **動画2 GIF は 9 フレーム構成**（進捗は 65%→88% の2点＋完了）: 1MB未満・ブランド色保持・900KB以下を同時に満たすための削減。滑らかな進捗表現は MP4 が担う。
5. **README の主表示は MP4 とした**: GitHub の README では `<video>` タグが除去されるため、ポスター画像（再生ボタン付き）→ MP4 へのリンクを主表示とし、GIF は `<details>` トグル内（スマホ向け案内付き）に置く。


## Round 3 修正メモ（2026-12-05、再監査 VIDEO_AUDIT2 79/100・条件付合格を受けて）

解除条件2件と推奨事項に対応し、全6ファイルを再出力した。

1. **動画1 F02 の帯誤割当（必須）**: `slide_gh2` の帯を `b12`（STEP 2/6）→ `b11`（STEP 1/6）へ修正（GIF・MP4 両方）。
2. **動画2 MP4 の境界ずれ2件（必須）**: 再録画の実測遷移に合わせ、完了セグメント開始を実測の完了確定時点（生 30.6s）へ、画面4セグメント開始を画面4描画完了時点（生 41.2s）へ後ろ倒し。0.5s刻みの目視で先行切替・画面3への一瞬の戻りが消えたことを確認。
3. **推奨対応**: モックの登録モデル `source_type` を `managed_download` へ変更し、画面4の 0.8B 行から「既存2B自動移行」バッジが消えた。再録画に伴い GIF の進捗フレームは 65%→88%（実測）。スライドの Clone URL は全文表示に、フォルダー絵文字は単色記号化。12 ポスターの再生ボタンはマイルストーン行を避けて上方へ移動。README 冒頭のデモ案内文も MP4 主表示形式に合わせて更新。
