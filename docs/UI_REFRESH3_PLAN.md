# PaperBridge Local UI Refresh Round 3 — Implementation Plan

- **Planner**: Gemini 4 Neon (High)
- **Date**: 2026-12-05
- **Target**: Round 3 UI/UX Refresh (Progressive Disclosure / Copy Reduction, First-Run Mini Guide, Screen 3 Progress & ETA Hero Redesign, Editorial Serif Visual Refresh)
- **Design Direction**: **Scholarly Archival Desk** (`docs/UI_DESIGN.md`) — Warm Paper (`#F7F6F2`) + Oxford Navy (`#1E3A5F`) + Editorial Claret (`#732343`). Existing color/spacing/radius/shadow tokens and layout grid structure remain unchanged.

---

## 0. Ochiai-Style Object Brief & Hard Constraints

`ui-design/SKILL.md` の「形容詞ではなくオブジェクトで設計する（9スロット）」に基づき、本ラウンドの改修対象を定義する。

| スロット | 設計定義 |
| --- | --- |
| **主役オブジェクト** | Screen 1: 左の「論文PDF登録トレイ」と右の「最小限の翻訳設定」 / Screen 3: 「残り時間の目安」と「進捗%」が並ぶヒーロー進捗カード / Screen 4: 状態サマリーと折りたたみ可能な管理ドロワー |
| **周辺オブジェクト** | Screen 1 上部のスリムな3ステップ案内バー（閉じる可能）、各画面の `<details class="details-drawer">`（詳細メタデータ・接続メモ・検証履歴・一括インポート・凡例） |
| **空間関係** | 表面は「今すぐ判断すべき項目」だけを残し、背景説明・技術ID・トラブル対処は同一コンテナ内のネイティブ `<details>` に格納して余白を広げる |
| **状態** | 初回訪問時は3ステップ案内が表示され、PDF登録後にステップ1が完了表現に変わる。翻訳中は残り時間が滑らかに減少し、完了時は緑の完了状態へ遷移する |
| **素材・質感** | 暖かい紙（`--color-bg-canvas`）上のフラットな白カード（`--color-surface`）、見出しのみ明朝体（`--font-editorial`）で「学術書・研究ノート」の品格を出し、UI操作系は視認性の高いゴシック体（`--font-sans`）を維持 |
| **光との関係** | グラデーション・装飾影は禁止。既存の3影トークン（header / paper / modal）と 3px の Oxford Navy トップラインのみで階層を作る |
| **閲覧者との関係** | 初回ユーザーが「何をすればよいか」を 0.5 秒で把握でき、待ち時間に「あと何分で終わるか」「今どのページを処理中か」を安心して眺められる |
| **時間変化** | 1) 初回: 3ステップ案内→PDF登録→翻訳開始、2) 実行中: ETA 平滑化＋幅 600ms トランジション＋平易な活動行、3) 完了: 「完了」表示・成果物保存へ視線が自然に移る |
| **禁止要素** | 外部フォント/CDN、新規 npm 依存、`11px` 文字、グラデーション、日本語テキストへの `ch` 単位または `text-wrap: balance`、Round 2 の更新通知バー挙動の変更、テスト改変 |

### Hard Constraints（実装者厳守ルール）

1. **Vitest 44テスト無改変合格**: `cd frontend && npm run build && npm test` が **テストファイルを一切編集せず** 44/44 合格すること。
2. **文言変更前の grep 義務**: 表示文字列を変更する前に必ず `grep -rn "<対象文字列>" frontend/src/test/` を実行すること。
3. **DOM 内保持ルール**: テストが `toHaveTextContent` で検証する文字列は、必ず **同じ `data-testid` 要素の内側** に残すこと（同一 `data-testid` 内の `<details>` へ移動する、または `data-testid` 要素自体を `<details>` で包むことは DOM に残るため OK）。
4. **識別子・絵文字・Round 2 挙動の維持**:
   - すべての `data-testid`、`data-*` 属性、テスト参照クラス、絵文字プレフィックス（`🔄`, `📦`, `🔌`, `💾`, `⬇`, `[∑]`, `[🔒手動]`, `⚠Fallback`, `🔒Manual` 等）を削除・改名しない。
   - `App.tsx` の起動時サイレント更新確認・`update-notice-bar`・Screen 4 タブの `.nav-update-dot`（Round 2 実装）は変更しない。
   - `ModelLicenseNotice.tsx` は法的注記のテスト検証が集中しているため **編集しない**（すでに Screen 1 / Screen 4 とも `<details>` 内に格納済み）。
5. **ロジック変更の上限**: 新規ロジックは以下のみ許可する。
   - Screen 3 の ETA 平滑化フック（`useSmoothedEtaSeconds`）と活動行導出関数（`derivePlainActivityLine`）
   - Screen 1 の3ステップ案内を閉じるローカル `useState<boolean>(false)` のみ（`localStorage` 不使用）
6. **日本語組版禁止則**: 日本語 UI テキストに `ch` 単位および `text-wrap: balance` を使用しない（既存 `styles.css` L1004 の `.text-prose { max-width: 65ch; }` も `42em` に修正する）。

---

## A. Copy Audit Table（画面・パネル別コピー監査）

### 削減見込みサマリー（初期表示時の可視文字数）

| 画面（初期表示） | 変更前（目安） | 変更後（目安） | 削減率 |
| --- | ---: | ---: | ---: |
| **Screen 1**（PDF未登録・モデル1件登録済み時、閉じた `<details>` を除く） | 約 884 文字 | 約 468 文字（3ステップ案内 36文字含む） | **約 -47%**（目標 -30% を達成） |
| **Screen 4**（モデル1件登録済み・診断 `not_probed` 時、閉じた `<details>` を除く） | 約 1,990 文字 | 約 712 文字 | **約 -64%**（0件登録時も約 -40%） |

---

### A-1. Global Header & Navigation (`frontend/src/App.tsx`)

| 行目安 | 現在の表示テキスト（先頭〜30文字） | Action | 変更後テキスト / 移動先 | テスト影響確認 |
| --- | --- | --- | --- | --- |
| L1092–1093 | `PaperBridge Local` / `ローカル完結・数式保護` | **KEEP** | — | ブランド識別子として維持 |
| L1105–1142 | ナビタブ4件（`ホーム・設定` 等） | **KEEP** | — | ステッパー表現として簡潔 |
| L1151–1187 | `update-notice-bar`（更新通知バー） | **KEEP** | — | Round 2 維持制約 |
| L1199 | `画面2（保護領域・分割エディタ）に未確定の分割プレビュー...` | **SHORTEN** | `画面2に未確定の編集があります。破棄して移動しますか？` | `screen2_sync.test.tsx:530` が `nav-unsaved-warning` に `"画面2"` を検証 → 維持 |
| L1200 | `手動修正エディタに未保存の変更があります。破棄して画面を切り替えますか？` | **SHORTEN** | `未保存の手動修正があります。破棄して移動しますか？` | テスト検証なし |
| L1211 | `現在の画面に留まる` | **KEEP** | — | `screen2_sync.test.tsx:531` が `getByText("現在の画面に留まる")` を使用 → 厳守 |
| L1235 | `未保存の変更を破棄して移動` | **SHORTEN** | `破棄して移動` | `confirm-nav-discard-btn` の testid クリックのみ |

---

### A-2. Screen 1 (`frontend/src/components/Screen1HomePreflight.tsx`)

| 行目安 | 現在の表示テキスト（先頭〜30文字） | Action | 変更後テキスト / 移動先 | テスト影響確認 |
| --- | --- | --- | --- | --- |
| L151 | `1. 論文PDFの登録` | **KEEP** | — | 簡潔で分かりやすい |
| L154 | `ローカル環境で安全に処理します（外部送信・Word変換・無断OCR...` | **SHORTEN** | `外部送信なし・PC内だけで安全に翻訳します。` | テスト検証なし |
| L191–192 | `PDFを登録・プリフライト検査中...` / `ここに論文PDFをドラッグ＆ドロップ、またはファイルを選択` | **SHORTEN** | `PDFを確認中...` / `PDFをここにドロップ、または選択` | テスト検証なし |
| L201 | `PDFファイルを選択` | **KEEP** | — | 簡潔な主CTA |
| L247 | `プリフライト検査結果: {filename}` | **SHORTEN** | `登録済みPDF: {filename}` | テスト検証なし |
| L276 | `詳細メタデータ（ID・SHA-256・検査内訳）` | **SHORTEN** | `PDFの詳細情報（ID・SHA-256・ページ詳細）` | `<summary>` のみ変更。中の `doc-sha256` 等は維持 |
| L345–377 | `ページ別ジオメトリ・CropBox情報（1始まり表示）:` + テーブル | **MOVE** | L275 の既存 `<details className="details-drawer">` 内（検査内訳バッジ群の直下）へ移動 | テスト検証なし |
| L387 | `画面2へ：PDFプレビューと保護領域を確認・編集` | **SHORTEN** | `画面2へ：数式・図表の保護を確認` | `open-screen2-btn` は testid クリックのみ |
| L398 | `2. 翻訳ジョブ設定` | **SHORTEN** | `2. 翻訳設定` | テスト検証なし |
| L403 | `対象ページ範囲（1始まり）` | **SHORTEN** | `翻訳するページ` | テスト検証なし |
| L415 | `全ページ ({totalPages}ページ)` | **KEEP** | — | 簡潔 |
| L431 | `範囲指定（「1, 3-5」形式）` | **SHORTEN** | `ページを指定` | テストは `range-mode-custom` testid 使用 |
| L470 | `日本語文体（PFML3 form タグ）` | **SHORTEN** | `日本語の文体` | 専門用語除去・テスト検証なし |
| L484–485 | `常体（plain: だ・である調 — 学術論文推奨・初期値）` / `敬体（polite: です・ます調）` | **SHORTEN** | `だ・である調（論文向け・既定）` / `です・ます調` | テストは `value="plain"` のみ検証 |
| L491 | `出力成果物モード` | **SHORTEN** | `出力するPDF` | テスト検証なし |
| L505 | `日本語単一PDF（数式・図表をそのまま保持）` | **SHORTEN** | `日本語PDF（数式・図表を保持）` | テスト検証なし |
| L519 | `見開き対訳PDF（左：英語 ／ 右：日本語）` | **SHORTEN** | `見開き対訳PDF（英日並記）` | テスト検証なし |
| L521–534 | `非翻訳ラウンドトリップ検証（PDF再構成のみ確認）`（チェックボックス行） | **MOVE** | 出力チェックボックス直下に新規 `<details className="details-drawer details-drawer-compact"><summary>詳細オプション</summary>...</details>` を設け、その中へ移動（ラベルは `非翻訳ラウンドトリップ検証（PDF再構成のみ）`） | `roundtrip-only-checkbox` の testid 維持・DOM 残存 |
| L584–589 | `使用中の翻訳モデル:` / `未登録（画面4または下ボタンからダウンロード・参照登録してください）` | **SHORTEN** | ラベル: `翻訳モデル:` / 未登録時: `未登録（下のボタンから導入）`（`screen1-active-model-display` の登録済み表示 `${activeModel.display_name} (${activeModel.quantization})` は **KEEP**） | `model_selection.test.tsx:493` が `screen1-active-model-display` に `"PLaMo 3 Translate 0.8B (Q4_K_M)"` を検証 → 維持 |
| L598–608 | `（この登録モデルの過去の検証実績: [badge] ）` | **SHORTEN** | 表面は `[badge]` のみ `screen1-active-model-verification-badge` としてモデル名横に配置。`"過去の検証実績"` の文言と `screen1-verification-history-note` は **同一 `screen1-model-card` 内** の新規 `<details>` に格納 | `model_selection.test.tsx:851-936, 1131` がバッジ文字列と `screen1-model-card` 内の `"過去の検証実績"` を検証 → 両方維持 |
| L621–633 | `📦 モデル選択・導入 / 参照登録` / `画面4で詳細管理` | **SHORTEN** | `📦 モデルを変更・追加`（開時 `▲ 閉じる`） / `詳細管理` | `📦` 維持。testid のみ参照 |
| L638–654 | `ファイル: {file_path}` + `screen1-verification-history-note`（約103文字） | **MOVE** | `screen1-model-card` 内の新規 `<details className="details-drawer details-drawer-compact"><summary>モデル詳細・検証履歴・接続メモ</summary>...</details>` へ移動 | `screen1-model-card` 内に残るため `"過去の検証実績"` テスト合格 |
| L660–674 | `現在の接続・一致状態: [badge] {matchDisplay.detailJa}`（約108文字） | **SHORTEN + MOVE** | `screen1-current-server-status` 表面は `接続状態: [badge: {matchDisplay.summaryJa}]` のみに短縮。`{matchDisplay.detailJa}` は上の `<details>`（`モデル詳細・検証履歴・接続メモ`）へ移動 | `model_selection.test.tsx:1132, 1603` が `screen1-current-server-status` に `"未確認"` / `"接続可・一致 (matched)"` を検証 → `summaryJa` で完全一致 |
| L685 | `登録済みモデル切替:` | **SHORTEN** | `モデル切替:` | テスト検証なし |
| L761, L797–798 | `モデル不整合・起動切替が必要:` / 再起動ボタン文言 | **KEEP** | — | `model_selection.test.tsx:1325, 1353, 1596` が厳密検証 |
| L846–851 | `推論エンジン（選択中：{display_name}）` | **SHORTEN** | `翻訳エンジン` | テスト検証なし |
| L865–873 | `<option value="real">実機推論（llama.cpp + ...）</option>` | **KEEP** | — | `e2e_workflow.test.tsx:578`, `model_selection.test.tsx:1195-1241`, `system_updater.test.tsx:476` が検証 |
| L874–876 | `モック推論（UI・パイプライン検証用の決定論的疑似翻訳）` | **SHORTEN** | `テスト用モック（疑似翻訳・動作確認用）` | テスト検証なし（`value="mock"` のみ） |
| L890 | `接続要件・ローカル推論の前提条件`（`<summary>`） | **SHORTEN** | `接続の前提条件`（中の `real-inference-prerequisite-note` は **KEEP**） | `screens.test.tsx:181`, `model_selection.test.tsx:1197-1245` は内部 div を検証 → 維持 |
| L911 | `モデル利用規約・ライセンス表示`（`<summary>`） | **SHORTEN** | `ライセンス・利用規約`（中の `ModelLicenseNotice` は **KEEP**） | 内部12件検証 → 維持 |
| L926, L940 | `適用する用語集（任意）` / `用語集を使用しない` | **SHORTEN** | `用語集（任意）` / `使用しない` | テスト検証なし |
| L968–976 | `start-job-btn` ラベル | **KEEP** | — | `model_selection.test.tsx:496` が `"実機翻訳ジョブを開始 (PLaMo 3 Translate 0.8B)"` を検証 |
| L979 | `左の「1. 論文PDFの登録」完了後に開始できます。` | **SHORTEN** | `PDFを登録すると翻訳を開始できます。` | テスト検証なし |

---

### A-3. Screen 2 (`frontend/src/components/Screen2ProtectionEditor.tsx`)

| 行目安 | 現在の表示テキスト（先頭〜30文字） | Action | 変更後テキスト / 移動先 | テスト影響確認 |
| --- | --- | --- | --- | --- |
| L520–533 | `◀ 前へ` / `ページ X / Y` / `次へ ▶` | **KEEP** | — | `screens.test.tsx:280` が `"ページ 1 / 2"` を検証 |
| L568 | `+{r}° (PDF元回転: {pageMeta.rotation_deg}°)` | **SHORTEN** | `+{r}°（元: {pageMeta.rotation_deg}°）` | テスト検証なし |
| L587–613 | `screen2-sync-status` / `protection-save-status` | **KEEP** | — | `screen2_sync.test.tsx` が複数状態を厳密検証 |
| L623 | `🔄 最新状態を再取得` | **SHORTEN** | `🔄 再同期`（`🔄` 維持） | testid クリックのみ |
| L633 | `保護領域を反映してブロック再解析` | **SHORTEN** | `ブロック再解析` | テスト検証なし |
| L643 | `初期非翻訳判定を再適用` | **SHORTEN** | `自動判定を再適用` | テスト検証なし |
| L661 | `この設定で翻訳を開始 ▶` | **KEEP** | — | 主CTA |
| L760–780 | `⚠ 適用保留中（pending）の分割設定が...` + チェックボックス | **SHORTEN** | 本文: `適用保留中の分割設定が {pendingSplits.length} 件あります（P.{pages}）。このまま開始すると元のブロックのまま処理されます。` / チェックボックス: `保留中の分割を除いて翻訳を開始する` | `screens.test.tsx:507` は `pending-splits-job-warning` 存在のみ検証 |
| L797–867 | `凡例（色＋記号＋線種）:` + 8チップ群（`data-testid="block-legend"`） | **MOVE** | `<details className="details-drawer details-drawer-compact" data-testid="block-legend"><summary>凡例を表示（色・記号・線種）</summary><div className="block-legend-items">...</div></details>` に変更（内部の `[∑]`, `[🔒手動]` 等は **KEEP**） | `screens.test.tsx:281-282` が `block-legend` 内の `"[∑]"`・`"[🔒手動]"` を検証 → DOM 内保持で合格 |
| L1189 | `PDFドラッグ操作ツール` | **SHORTEN** | `保護・分割ツール` | テスト検証なし |
| L1212, L1227 | `手動保護領域を追加` / `選択範囲を分離して原文保護` | **SHORTEN** | `保護領域を追加` / `数式を分離・保護` | testid クリックのみ |
| L1234 | `左のPDFページ上をマウスでドラッグすると、指定モードの保護領域（PDF座標pt）を追加できます。` | **SHORTEN** | `PDF上をドラッグして保護範囲を追加します。` | テスト検証なし |
| L1239 | `ドラッグ追加時の保護モード` | **SHORTEN** | `保護モード` | テスト検証なし |
| L1248–1259 | `🔒 翻訳しない (do_not_translate)` 等の `<option>` 4件 | **SHORTEN** | `🔒 翻訳しない` / `∑ 数式として保護` / `▣ 図として保護` / `✎ 本文として翻訳`（絵文字維持、`value` 不変） | テストは `value` のみ使用 |
| L1281 | `混在ブロック内の独立数式と式番号をドラッグで囲むと、「選択数式（原文保護）」と前後の...` | **SHORTEN** | `数式をドラッグで囲むと、前後の本文と分離して原文保護できます。` | テスト検証なし |
| L1548, L1648 | `このページにはブロック分割指定はまだありません。` / `手動保護領域はまだ登録されていません。PDF上をドラッグして追加できます。` | **SHORTEN** | `分割指定はありません。` / `まだありません（PDF上をドラッグして追加）。` | テスト検証なし |
| L1816 | `※分割指定で分離した数式のため原文保護に固定されています。翻訳対象に戻すには上の「分割指定」を削除してください。` | **SHORTEN** | `数式保護に固定中（解除は上の「分割指定」を削除）。` | `screens.test.tsx:497` が `"「分割指定」を削除"` を検証 → 維持 |

---

### A-4. Screen 3 (`frontend/src/components/Screen3ProgressReview.tsx`)

| 行目安 | 現在の表示テキスト（先頭〜30文字） | Action | 変更後テキスト / 移動先 | テスト影響確認 |
| --- | --- | --- | --- | --- |
| L459 | `翻訳の進行状況 ({job.id})` | **SHORTEN + MOVE** | タイトルは `翻訳の進行状況` のみ。`ジョブID: {job.id}` は L681 の `<details className="details-drawer">` 内へ移動 | テスト検証なし |
| L462–514 | 各種ステータスバッジ（`job-state-badge`, `job-engine-mode-badge`, `job-stale-badge`, `cancel-*`） | **KEEP** | — | `screens.test.tsx` が複数検証 |
| L565–569 | `data-testid="job-stage-detail"`（生の `Stage 8: ...`） | **MOVE** | 表面は平易な活動行 `derivePlainActivityLine(job)`（Section C 参照）を表示し、`data-testid="job-stage-detail"` は L681 の `<details className="details-drawer">` 冒頭へ移動 | `progress_and_ui.test.tsx:270` が `job-stage-detail` を検証 → `<details>` 内 DOM 保持で合格 |
| L599–605 | `stat-strip`（`ページ: X/Y \| ブロック: ... \| 再組版rev: Z`） | **MOVE** | L681 の `<details className="details-drawer">` 内へ移動（`data-testid="job-progress-counts"` 維持） | テスト検証なし |
| L633–676 | `job-error-banner` / `job-error-recovery-guide` | **KEEP** | — | `screens.test.tsx:846-928` が厳密検証 |
| L682 | `詳細な処理ステップ（13ステージ・実行詳細）を表示`（`<summary>`） | **SHORTEN** | `処理の詳細（13ステージ・実行情報）` | テスト検証なし |
| L782 | `成果物ダウンロード ＆ PDF再組版` | **SHORTEN** | `PDFの保存・再組版` | テスト検証なし |
| L785 | `手動修正後、LLM呼び出し0回でPDFのみを高速に更新します。「保存先を選んで保存」から...` | **SHORTEN** | `手動修正をPDFへ即反映できます（AI再翻訳なし）。` | テスト検証なし |
| L812 | `警告・エラーがある場合は再組版を拒否 (422検査)` | **SHORTEN** | `警告があれば再組版を中止` | テスト検証なし |
| L823 | `🔄 LLM呼び出しなしでPDF再組版 (Retypeset)` | **SHORTEN** | `🔄 PDFを再組版`（`🔄` 維持） | `retypeset-btn` は testid クリックのみ |
| L892–895 | `📄 日本語単一PDF (mono_ja_pdf)` / `📖 見開き対訳PDF (dual_bilingual_pdf)` | **SHORTEN** | `📄 日本語PDF` / `📖 見開き対訳PDF` / `🔁 検証用ラウンドトリップPDF` / `📊 検証レポートJSON`（絵文字維持） | テスト検証なし |
| L968–971 | `SHA-256: {hash}... ({bytes} bytes)` | **SHORTEN** | `サイズ: {art.file_size_bytes.toLocaleString()} bytes`（`title={`SHA-256: ${art.sha256_hash}`}` に格納） | テスト検証なし |
| L982, L993 | `💾 保存先を選んで保存` / `⬇ 既定フォルダへダウンロード` | **KEEP** | — | `screens.test.tsx:1049-1050` が厳密検証 |
| L1014 | `要確認箇所・検証イシュー一覧 ({issues.length}件 — クリックで該当ページ・ブロックへジャンプ)` | **SHORTEN** | `要確認箇所 ({issues.length}件)` | テスト検証なし |
| L1021 | `ページ (1始まり)` | **SHORTEN** | `ページ` | テスト検証なし |
| L1086 | `左：原本ページ ＆ ブロック一覧 (Page {safeDisplayPage}/{totalPages})` | **SHORTEN** | `原本とブロック一覧 (P.{safeDisplayPage}/{totalPages})` | テスト検証なし |
| L1281 | `右：対訳検査・手動修正 ({selectedBlock.id})` | **SHORTEN** | `対訳の確認・手動修正`（ブロックIDは `selected-block-rev` の隣に小さく併記または `title` へ） | `selected-block-rev` はそのまま維持 |
| L1290 | `英語原文 (source_text)` | **SHORTEN** | `原文（英語）` | テスト検証なし |
| L1302 | `インライン保護プレースホルダ（訳文内で必ず維持）` | **SHORTEN** | `保護記号（削除しないでください）` | テスト検証なし |
| L1331 | `AIモデル訳文 (translation_text — 読み取り専用・分離保持)` | **SHORTEN** | `AI訳文（読み取り専用）` | テスト検証なし |
| L1353 | `このブロックのみ部分再翻訳` | **SHORTEN** | `このブロックを再翻訳` | `retranslate-block-btn` は disabled 検証のみ |
| L1361 | `（AI訳なし / 保護またはフォールバック）` | **SHORTEN** | `（訳文なし・原文保護）` | テスト検証なし |
| L1375 | `手動修正訳文 (manual_translation_text)` | **SHORTEN** | `手動修正（任意）` | テスト検証なし |
| L1394 | `手動修正を解除（AI訳に戻す）` | **SHORTEN** | `AI訳に戻す` | テスト検証なし |
| L1476 | `💾 手動修正を保存` | **KEEP** | — | 簡潔＋絵文字 |

---

### A-5. Screen 4 (`frontend/src/components/Screen4GlossaryDiagnostics.tsx` & `ModelSelectionPanel.tsx`)

#### `Screen4GlossaryDiagnostics.tsx`

| 行目安 | 現在の表示テキスト（先頭〜30文字） | Action | 変更後テキスト / 移動先 | テスト影響確認 |
| --- | --- | --- | --- | --- |
| L263 | `未確認 (not_probed: \`probe_llama=false\` — 「推論サーバ疎通確認」を押してください)` | **SHORTEN** | `未確認 (not_probed)` | `screens.test.tsx:1252`, `model_selection.test.tsx:1031`, `e2e_workflow.test.tsx:625` は `"未確認 (not_probed"` / `"未確認"` を検証 → 合格 |
| L270, L277 | `実機接続正常 (connected — モデル: ...)` / `接続できない (server_unreachable)` | **KEEP** | — | 複数テストが厳密検証 |
| L344, L377, L408, L440, L487, L533, L629 | ソフトウェア更新カードのタイトル・ボタン・確認モーダル・タイムアウト文言 | **KEEP** | — | `system_updater.test.tsx` が厳密検証 |
| L462 | `「🔄 更新を確認」を押すと GitHub の最新版と比較し、利用可能なアップデートがある場合は...` | **SHORTEN** | `最新版を確認し、ワンクリックで更新できます（モデルや設定は保持されます）。` | テスト検証なし |
| L666 | `0. 翻訳モデルの選択・ダウンロード・ローカル登録` | **SHORTEN** | `1. 翻訳モデル管理` | テスト検証なし（0始まり解消） |
| L700, L708, L714 | `1. 学術用語集（Glossary）管理` / `＋ 新規用語集を作成` / `登録済み用語集一覧 ({n}件)` | **SHORTEN** | `2. 用語集管理` / `＋ 新規作成` / `登録済み ({n}件)` | テスト検証なし |
| L755–756 | `💾 用語集を更新保存` / `💾 新規用語集として保存` | **SHORTEN** | `💾 更新を保存` / `💾 新規保存`（`💾` 維持） | テスト検証なし |
| L793–889 | `TSV / JSON 一括インポート（保存前プレビュー・行単位エラー検査）` パネル全体 | **MOVE** | `<details className="details-drawer" style={{ marginBottom: "var(--space-4)" }}><summary>TSV / JSON から一括インポート</summary>...</details>` へ格納（内部 testid すべて維持） | `screens.test.tsx:1183-1195` は testid で操作・検証、`toBeVisible` 不使用 → DOM 残存で合格 |
| L932 | `登録用語を検索・絞り込み (現在 N 語登録中)...`（placeholder） | **SHORTEN** | `用語を検索（{editableEntries.length}語）` | テスト検証なし |
| L951–952 | `原語 (source)` / `訳語 (target)` | **SHORTEN** | `原語` / `訳語` | テスト検証なし |
| L996 | `2. システム診断・推論サーバ接続・セキュリティ境界` | **SHORTEN** | `3. システム診断` | テスト検証なし |
| L1006, L1015 | `診断情報を再取得` / `🔌 推論サーバ疎通確認 (probe_llama=true)` | **SHORTEN** | `再取得` / `🔌 推論サーバ疎通確認`（`🔌` 維持） | testid クリックのみ |
| L1021 | `実行環境・GPU・推論サーバ（llama-server）の実接続状態を確認します。` | **SHORTEN** | `GPUと推論サーバの接続状態を確認します。` | テスト検証なし |
| L1041, L1048, L1087, L1125 | `<dt>` ラベル4件（`GPU / VRAM / ドライバ`, `UI選択中の翻訳モデル / 過去の検証実績（履歴）` 等） | **SHORTEN** | `GPU` / `選択中の翻訳モデル` / `モデル一致状態` / `推論サーバ接続` | テスト検証なし |
| L1067–1083 | `diag-verification-history-note`（103文字）+ `active_model_file_path` | **MOVE** | `<dd data-testid="diag-active-model">` **の内側** に `<details className="details-drawer details-drawer-compact"><summary>パス・検証履歴</summary>...</details>` を設けて移動（`diag-active-model-verification-badge` は表面維持） | `model_selection.test.tsx:735-799` のバッジ検証維持 |
| L1186–1205 | `diag-llama-disconnected-guide`（195文字） | **MOVE** | `{diagnostics.llama_connection_status !== "connected" && (<details className="details-drawer details-drawer-compact"><summary>接続できない場合の対処手順</summary><div data-testid="diag-llama-disconnected-guide" ...>...</div></details>)}` に格納（内部本文は **KEEP**） | `screens.test.tsx:1154, 1222-1226` の4項目検証＋接続時非存在検証の両方を完全維持 |
| L1211, L1272 | `詳細な環境情報（OS・CPU・パス・接続先 URL）を表示` / `モデルライセンス表記・セキュリティ・メンテナンス操作` | **SHORTEN** | `環境詳細（OS・CPU・URL）` / `ライセンス・メンテナンス`（内部は **KEEP**） | 内部の `plamo-model-license-panel` 等すべて維持 |

#### `ModelSelectionPanel.tsx`

| 行目安 | 現在の表示テキスト（先頭〜30文字） | Action | 変更後テキスト / 移動先 | テスト影響確認 |
| --- | --- | --- | --- | --- |
| L77–124 | `verificationStatusLabel` の `label` / `detailText` | **KEEP** | — | `model_selection.test.tsx:704-936, 1022-1026` が厳密検証 |
| L140–180 | `MATCH_STATUS_LABELS` の `labelJa` | **KEEP** | — | `model_selection.test.tsx:1029, 1077, 1430, 1603` が厳密検証 |
| L198–199 | `not_probed` の `detailJa`（84文字: `現在の推論エンドポイント接続・一致状態は未確認です...`） | **SHORTEN** | `「🔄 状態を再確認」で確認できます。` | テスト検証なし（`labelJa` / `summaryJa` のみ検証） |
| L212–213 | `server_unreachable` の `detailJa` | **SHORTEN** | `backendMsg ? backendMsg : "推論サーバーに接続できません（未起動またはURL・ポート設定を確認してください）。"` | `labelJa` のみ検証 |
| L450 | `翻訳モデル選択・取得・登録管理` | **SHORTEN** | `現在のモデル` | テスト検証なし |
| L477 | `🔄 登録状態・サーバ一致を再確認` | **SHORTEN** | `🔄 状態を再確認`（`🔄` 維持） | testid クリックのみ |
| L497 | `現在の接続・一致状態:` | **SHORTEN** | `接続状態:` | テストは `labelJa` のみ検証 |
| L551–552 | `推論サーバーを再起動・モデルをロード中...` / `このモデルで推論サーバーを再起動して切り替える` | **KEEP** | — | `model_selection.test.tsx:1386` が厳密検証 |
| L586 | `登録済みローカルモデル一覧（複数保持・即時切替可能）` | **SHORTEN** | `登録済みモデル` | テスト検証なし |
| L638–640 | `過去の検証実績:`（モデル行のバッジ前ラベル） | **SHORTEN** | バッジの `title` に残し表面ラベル省略（`"過去の検証実績"` は直下の `<details>` 内 `verification-detail-*` に残存） | `verification-badge-*` と `verification-detail-*` の検証維持 |
| L661, L670 | `使用モデルに切替` / `場所を再指定...` | **SHORTEN** | `切替` / `パス変更...` | testid クリックのみ |
| L698–709 | モデル行の `ファイル: ...` + `verification-detail-{id}`（約180文字/行） | **MOVE** | 各 `registered-model-item-*` **の内側** の `<details className="details-drawer details-drawer-compact"><summary>ファイル・検証詳細</summary>...</details>` へ移動 | `model_selection.test.tsx:317, 1022-1026` が `registered-model-item-*` と `verification-detail-*` を検証 → DOM 残存で合格 |
| L723–966 | `新しいモデルを導入・追加登録` ブロック全体（約550文字） | **MOVE** | `<details className="details-drawer" open={overview.registered.length === 0 || isDownloading || Boolean(relocateTarget)}><summary>＋ モデルをダウンロード・追加登録</summary>...</details>` へ格納（未登録時・DL中・再指定時は自動で開く） | `model_selection.test.tsx`, `system_updater.test.tsx` の全 testid 検証・操作が DOM 残存で合格 |
| L805–807 | `選択中モデル「...」の利用条件（...）およびファイルサイズを確認し、同意します。` | **SHORTEN** | `「{selectedCatalog.display_name}」の利用条件（{selectedCatalog.license.name}）に同意する` | テストはチェックボックス testid クリックのみ |
| L925 | `手元モデルを検証・登録（再DL不要）` | **SHORTEN** | `手元ファイルを登録` | testid クリックのみ |
| L948 | `管理フォルダーへコピーして配置する（OFFの既定値では元ファイルを移動・複製せず参照登録します）` | **SHORTEN** | `アプリ管理フォルダへコピー（OFFなら元ファイルを参照）` | テスト検証なし |
| L960–962 | `上で選んだカタログモデル（...）との一致を厳密チェックする（OFF時は 0.8B/2B/8B の SHA-256 から自動識別）` | **SHORTEN** | `選択カタログと厳密一致チェック（OFF時は自動識別）` | テスト検証なし |

---

## B. First-Run Friendliness（Screen 1 スリム3ステップ案内）

初回利用者が画面を開いた瞬間に全体フローを理解できるよう、**Screen 1 に 1 つだけ** スリムな案内バーを追加する（絵文字アイコン羅列や3カード並びは禁止、`ui-design/SKILL.md` §7 準拠）。

### 配置・状態
- **配置**: `Screen1HomePreflight.tsx` の `<div className="screen-container" data-testid="screen1-home">` 最上部、`<div className="grid-2col">` の直前。
- **表示制御**: `const [isGuideDismissed, setIsGuideDismissed] = useState<boolean>(false);`
  - `!isGuideDismissed` の間のみ表示。「閉じる」クリックで非表示（セッション内のみ、永続ストレージ不使用）。
  - 進行ヒント（純粋な描画時算出）: `const isPdfReady = Boolean(currentDocument && !isDocumentUnsupported);` により、PDF 登録完了後はステップ 1 に `.is-done`、ステップ 2 に `.is-current` を付与。

### 正確なマークアップと文言

```tsx
{!isGuideDismissed && (
  <aside
    className="first-run-guide"
    data-testid="first-run-guide"
    aria-label="はじめての使い方"
  >
    <div className="first-run-guide-body">
      <span className="first-run-guide-title">はじめての使い方</span>
      <ol className="first-run-steps">
        <li className={`first-run-step${isPdfReady ? " is-done" : " is-current"}`}>
          <span className="first-run-step-num" aria-hidden="true">
            {isPdfReady ? "✓" : "1"}
          </span>
          <span>PDFを登録</span>
        </li>
        <li className={`first-run-step${isPdfReady ? " is-current" : ""}`}>
          <span className="first-run-step-num" aria-hidden="true">2</span>
          <span>設定を確認して翻訳開始</span>
        </li>
        <li className="first-run-step">
          <span className="first-run-step-num" aria-hidden="true">3</span>
          <span>結果を確認して保存</span>
        </li>
      </ol>
    </div>
    <button
      type="button"
      className="btn btn-secondary btn-sm"
      data-testid="dismiss-first-run-guide-btn"
      aria-label="はじめての使い方を閉じる"
      onClick={() => setIsGuideDismissed(true)}
    >
      閉じる
    </button>
  </aside>
)}
```

### CSS 仕様（`frontend/src/styles.css`、既存トークンのみ使用）

```css
/* First-Run Slim 3-Step Guide (Screen 1) */
.first-run-guide {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
  background-color: var(--color-surface);
  border: 1px solid var(--color-border-subtle);
  border-left: 3px solid var(--color-primary);
  border-radius: var(--radius-md);
  padding: var(--space-3) var(--space-4);
  margin-bottom: var(--space-5);
}

.first-run-guide-body {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-3) var(--space-4);
}

.first-run-guide-title {
  font-size: var(--text-meta);
  font-weight: 700;
  color: var(--color-primary);
  white-space: nowrap;
}

.first-run-steps {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2) var(--space-4);
  list-style: none;
  margin: 0;
  padding: 0;
}

.first-run-step {
  display: inline-flex;
  align-items: center;
  gap: var(--space-2);
  font-size: var(--text-ui);
  color: var(--color-text-secondary);
}

.first-run-step.is-current {
  color: var(--color-text-primary);
  font-weight: 600;
}

.first-run-step.is-done {
  color: var(--color-success-text);
}

.first-run-step-num {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: var(--radius-pill);
  font-size: var(--text-badge);
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  background-color: var(--color-surface-subtle);
  color: var(--color-text-secondary);
  border: 1px solid var(--color-border-subtle);
  flex-shrink: 0;
}

.first-run-step.is-current .first-run-step-num {
  background-color: var(--color-primary);
  color: var(--color-surface);
  border-color: var(--color-primary);
}

.first-run-step.is-done .first-run-step-num {
  background-color: var(--color-success-bg);
  color: var(--color-success-text);
  border-color: var(--color-success-border);
}
```

---

## C. Progress / ETA Redesign Spec (`Screen3ProgressReview.tsx` Hero)

翻訳待ち時間（数分〜十数分）の体験を改善するため、「残り時間の目安」をパーセントと並ぶ最上位ヒーロー要素へ引き上げ、数値の暴れを防ぎ、現在の作業内容を平易な日本語1行で伝える。

### C-1. Hero レイアウト構造（`hero-progress-card`）

```text
+-----------------------------------------------------------------------------+
| [3px solid --color-primary top accent (completed時は --color-success-text)] |
| 翻訳の進行状況                          [状態バッジ] [実機/MOCK] [停止/未同期]  |
| --------------------------------------------------------------------------- |
| 残り時間の目安            |  進捗                                           |
| 残り約 1分 25秒           |  64%                         [⏹ 安全停止 / 再開] |
| [████████████████████████░░░░░░░░░░░░░░░░░░░░░]  (height: 10px, 600ms ease) |
| 6 / 10 ページ目を翻訳しています（120 / 200 ブロック完了）    経過時間: 1分 00秒 |
| [✓ 1. 準備・解析] [● 2. 翻訳] [○ 3. 組版・検証] [○ 4. 完了]                  |
| ▸ 処理の詳細（13ステージ・実行情報）  ← クリック展開で job-stage-detail /    |
|                                         job-progress-counts / provenance /  |
|                                         13ステージ一覧 / job.id を表示       |
+-----------------------------------------------------------------------------+
```

#### 正確な JSX 構成（テスト互換性確認済み）

```tsx
const isCompleted =
  job.state === "completed" || job.state === "completed_with_warnings";

<section className={`hero-progress-card${isCompleted ? " is-completed" : ""}`}>
  {/* Top Title + Badges Row */}
  <div className="hero-top-row">
    <h2 className="card-title" style={{ margin: 0, paddingBottom: 0, borderBottom: "none" }}>
      翻訳の進行状況
    </h2>
    <div className="hero-badge-group">
      {/* 既存の job-state-badge, job-engine-mode-badge, job-stale-badge, cancel-* バッジをそのまま配置 */}
    </div>
  </div>

  {/* Primary KPI Strip: Remaining Time (Hero #1) + Percent (Hero #2) + Actions */}
  <div className="hero-progress-header">
    <div className="hero-kpi-pair">
      <div className="hero-eta-block" data-testid="job-eta">
        <span className="hero-kpi-label">
          {isCompleted ? "ステータス" : "残り時間の目安"}
        </span>
        <strong className={`hero-eta-value${isCompleted ? " is-done" : ""}`}>
          {etaText}
        </strong>
      </div>

      <span className="hero-kpi-divider" aria-hidden="true" />

      <div className="hero-percent-block">
        <span className="hero-kpi-label">進捗</span>
        <div className="hero-percent" data-testid="job-progress-percent">
          {displayPercent}%
        </div>
      </div>
    </div>

    <div className="hero-action-group">
      {/* 既存の cancel-job-btn / resume-job-btn */}
    </div>
  </div>

  {/* Smooth Progress Bar */}
  <div
    className="progress-bar-track"
    role="progressbar"
    data-testid="job-progress-bar"
    aria-valuenow={displayPercent}
    aria-valuemin={0}
    aria-valuemax={100}
  >
    <div
      className={`progress-bar-fill${isCompleted ? " is-done" : ""}`}
      style={{ width: `${displayPercent}%` }}
    />
  </div>

  {/* Plain-Language Current Activity + Elapsed Time */}
  <div className="hero-eta-row">
    <div className="hero-activity-line" data-testid="job-activity-summary">
      {activityLine}
    </div>
    <span className="hero-elapsed-meta" data-testid="job-elapsed-time">
      経過時間: <strong>{formatDurationJa(elapsedSeconds)}</strong>
    </span>
  </div>

  {/* 4-Step Milestone Stepper (既存のまま) */}
  ...

  {/* Collapsible Technical Details Drawer */}
  <details className="details-drawer">
    <summary>処理の詳細（13ステージ・実行情報）</summary>
    <div className="hero-tech-meta">
      <div data-testid="job-stage-detail" className="text-meta">
        {job.stage_detail || job.current_stage}
      </div>
      <div className="text-mono text-meta">ジョブID: {job.id}</div>
    </div>
    <div className="stat-strip">
      <span className="stat-chip" data-testid="job-progress-counts">
        ページ: {job.processed_pages}/{job.total_pages} | ブロック:{" "}
        {job.processed_blocks}/{job.total_blocks} | 再試行: {job.retry_count}回 | 警告:{" "}
        {job.warning_count}件 | 再組版rev: {job.retypeset_revision}
      </span>
    </div>
    {/* 既存の job-execution-provenance および pipeline-13-stages */}
  </details>
</section>
```

> **テスト整合性チェック**:
> - `job-progress-percent` → `"64%"` / `"100%"`（合格）
> - `job-eta` → `"残り時間の目安残り約 1分 25秒"`（`"残り約 1分 25秒"` を含む）/ `"ステータス完了"`（`"完了"` を含む）（合格）
> - `job-elapsed-time` → `"経過時間: ..."` / `"4分 00秒"`（合格）
> - `job-stage-detail` → `<details>` 内 DOM に `job.stage_detail || job.current_stage` がそのまま存在（合格）

---

### C-2. 平易な活動行の導出ルール（`derivePlainActivityLine`）

既存の `Job` フィールド（`state`, `processed_pages`, `total_pages`, `current_page`, `processed_blocks`, `total_blocks`, `current_stage`）のみから純粋関数で算出する。

```ts
function derivePlainActivityLine(job: Job): string {
  const totalPages = Math.max(0, job.total_pages || 0);
  const activePage =
    typeof job.current_page === "number" && job.current_page > 0
      ? Math.min(job.current_page, totalPages || job.current_page)
      : totalPages > 0
      ? Math.min(job.processed_pages + 1, totalPages)
      : null;
  const pageLabel =
    totalPages > 0 && activePage !== null ? `${activePage} / ${totalPages} ページ目` : null;

  switch (job.state) {
    case "created":
    case "preflight":
      return "PDFファイルを確認して翻訳の準備をしています...";
    case "parsing":
      return pageLabel
        ? `${pageLabel}のレイアウトと数式を解析しています...`
        : "PDFのレイアウトと数式を解析しています...";
    case "awaiting_review":
      return "保護範囲の確認待ちです。準備ができたら再開してください。";
    case "translating":
      if (pageLabel && job.total_blocks > 0) {
        return `${pageLabel}を翻訳しています（${job.processed_blocks} / ${job.total_blocks} ブロック完了）`;
      }
      if (pageLabel) {
        return `${pageLabel}を翻訳しています...`;
      }
      return "本文を翻訳しています...";
    case "validating":
      return "訳文と数式・記号の保護状態を確認しています...";
    case "typesetting":
      return pageLabel
        ? `${pageLabel}の日本語PDFを組版・出力しています...`
        : "日本語PDFを組版・出力しています...";
    case "completed":
      return totalPages > 0
        ? `全 ${totalPages} ページの翻訳とPDF作成が完了しました。`
        : "翻訳とPDF作成が完了しました。";
    case "completed_with_warnings":
      return totalPages > 0
        ? `全 ${totalPages} ページの翻訳が完了しました（要確認箇所があります）。`
        : "翻訳が完了しました（要確認箇所があります）。";
    case "canceled":
      return "安全停止により翻訳を停止しました。続きから再開できます。";
    case "interrupted":
      return "処理が中断されました。問題を確認のうえ再開できます。";
    case "failed":
      return "エラーにより停止しました。下のエラー内容を確認してください。";
    default:
      return job.current_stage || "処理を進めています...";
  }
}
```

---

### C-3. フロントエンド ETA 平滑化フック仕様（`useSmoothedEtaSeconds`）

バックエンドのブロック単位 EWMA（`backend/jobs/manager.py`）は長文ブロック遭遇時に一時的に大きく跳ねることがある。フロントエンドで非対称 EWMA + 上昇幅上限を適用し、かつ **初回描画は生値をそのまま返す**・**1秒タイマー再描画や React StrictMode で二重更新しない**・**完了状態は変更しない** ようにする。

```ts
interface EtaSmoothState {
  jobId: string;
  jobState: JobState;
  lastRawEta: number;
  smoothed: number;
}

function useSmoothedEtaSeconds(
  jobId: string,
  jobState: JobState,
  isRunning: boolean,
  rawEta: number | null | undefined
): number | null {
  const stateRef = useRef<EtaSmoothState | null>(null);

  if (!isRunning) {
    stateRef.current = null;
    return null;
  }

  const hasValidRaw =
    rawEta !== null &&
    rawEta !== undefined &&
    Number.isFinite(rawEta) &&
    rawEta >= 0;

  if (!hasValidRaw) {
    // 同一ジョブ・同一フェーズで直前値がある場合は一時的な null 欠損で「計算中...」に点滅させない
    if (
      stateRef.current &&
      stateRef.current.jobId === jobId &&
      stateRef.current.jobState === jobState
    ) {
      return stateRef.current.smoothed;
    }
    return null;
  }

  const prev = stateRef.current;

  // 1) 初回描画・別ジョブ・別ステージ遷移時は生値をそのまま採用（初回描画の生値保証＆ステージ切替時の遅延防止）
  if (!prev || prev.jobId !== jobId || prev.jobState !== jobState) {
    stateRef.current = {
      jobId,
      jobState,
      lastRawEta: rawEta,
      smoothed: rawEta,
    };
    return rawEta;
  }

  // 2) ポーリング値が未変化（1秒経過タイマーや StrictMode 再評価）のときは前回値をそのまま返す
  if (prev.lastRawEta === rawEta) {
    return prev.smoothed;
  }

  // 3) 非対称 EWMA + 上昇幅キャップ
  let next: number;
  if (rawEta <= prev.smoothed) {
    // 減少方向: alpha = 0.40 で軽快に追従
    next = prev.smoothed * 0.6 + rawEta * 0.4;
  } else {
    // 上昇方向: alpha = 0.15 で強く減衰し、1回のポーリング更新での上昇幅を max(5秒, 直前値の10%) に制限
    const damped = prev.smoothed * 0.85 + rawEta * 0.15;
    const maxUpStep = Math.max(5, prev.smoothed * 0.1);
    next = Math.min(damped, prev.smoothed + maxUpStep);
  }

  const clamped = Math.max(0, next);
  stateRef.current = {
    jobId,
    jobState,
    lastRawEta: rawEta,
    smoothed: clamped,
  };
  return clamped;
}
```

#### `etaText` の組み立て（完了・停止・中断状態は既存と完全一致）

```ts
const smoothedEtaSeconds = useSmoothedEtaSeconds(
  job.id,
  job.state,
  isJobRunning,
  job.estimated_remaining_seconds
);

const etaText =
  job.state === "completed" || job.state === "completed_with_warnings"
    ? "完了"
    : isJobRunning
    ? smoothedEtaSeconds !== null
      ? `残り約 ${formatDurationJa(smoothedEtaSeconds)}`
      : "計算中..."
    : job.state === "canceled"
    ? "停止済み"
    : "中断中";
```

---

### C-4. Screen 3 Hero CSS 仕様（`frontend/src/styles.css`、既存トークン再利用）

```css
.hero-progress-card {
  background-color: var(--color-surface);
  border: 1px solid var(--color-border-subtle);
  border-top: 3px solid var(--color-primary);
  border-radius: var(--radius-lg);
  padding: var(--space-5) var(--space-6);
  margin-bottom: var(--space-5);
}

.hero-progress-card.is-completed {
  border-top-color: var(--color-success-text);
}

.hero-top-row {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: var(--space-2) var(--space-3);
  padding-bottom: var(--space-3);
  margin-bottom: var(--space-4);
  border-bottom: 1px solid var(--color-border-subtle);
}

.hero-badge-group {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
}

.hero-progress-header {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: flex-end;
  gap: var(--space-4);
  margin-bottom: var(--space-4);
}

.hero-kpi-pair {
  display: flex;
  flex-wrap: wrap;
  align-items: stretch;
  gap: var(--space-5);
}

.hero-eta-block,
.hero-percent-block {
  display: flex;
  flex-direction: column;
  justify-content: flex-end;
  gap: var(--space-1);
}

.hero-kpi-label {
  font-size: var(--text-meta);
  font-weight: 600;
  line-height: 1.3;
  color: var(--color-text-muted);
}

.hero-eta-value {
  font-size: var(--text-hero);
  font-weight: 800;
  line-height: 1.15;
  letter-spacing: -0.02em;
  font-variant-numeric: tabular-nums;
  color: var(--color-primary);
}

.hero-eta-value.is-done {
  color: var(--color-success-text);
}

.hero-kpi-divider {
  width: 1px;
  align-self: stretch;
  background-color: var(--color-border-subtle);
}

.hero-percent {
  font-size: var(--text-hero);
  font-weight: 800;
  color: var(--color-text-primary);
  letter-spacing: -0.02em;
  line-height: 1.15;
  font-variant-numeric: tabular-nums;
}

.hero-action-group {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  flex-wrap: wrap;
}

.progress-bar-track {
  width: 100%;
  height: 10px;
  background-color: var(--color-surface-subtle);
  border: 1px solid var(--color-border-subtle);
  border-radius: var(--radius-pill);
  overflow: hidden;
}

.progress-bar-fill {
  height: 100%;
  background-color: var(--color-primary);
  border-radius: var(--radius-pill);
  transition: width 0.6s cubic-bezier(0.22, 1, 0.36, 1);
  will-change: width;
}

.progress-bar-fill.is-done {
  background-color: var(--color-success-text);
}

.hero-eta-row {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: baseline;
  gap: var(--space-2) var(--space-4);
  margin-top: var(--space-3);
  font-size: var(--text-ui);
  color: var(--color-text-secondary);
}

.hero-activity-line {
  font-size: var(--text-ui);
  font-weight: 600;
  line-height: 1.5;
  color: var(--color-text-primary);
}

.hero-elapsed-meta {
  font-size: var(--text-meta);
  color: var(--color-text-secondary);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.hero-tech-meta {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: baseline;
  gap: var(--space-2);
  margin-bottom: var(--space-2);
}
```

#### モバイル応答（`@media (max-width: 768px)` / `480px`）
- `≤768px`: `.hero-kpi-pair { gap: var(--space-4); }`, `.hero-eta-value, .hero-percent { font-size: 26px; }`
- `≤480px`: `.hero-kpi-divider { display: none; }`（折り返し時の孤立縦線を防止）
- `@media (prefers-reduced-motion: reduce)`: 既存ブロック（L1130–1139）が `transition-duration: 0.01ms !important;` で `.progress-bar-fill` のトランジションを自動無効化するため追加不要。

---

## D. Visual Refresh（明朝体見出し＋余白・階層の整理）

既存のカラー/スペーシング/角丸/影トークンおよびグリッド構造を一切変更せず、以下を `frontend/src/styles.css` に適用する。

1. **ローカル明朝体スタックの追加（`:root`）**
   ```css
   --font-editorial: "Yu Mincho", "Hiragino Mincho ProN", "Noto Serif CJK JP", Georgia, serif;
   ```
   - 外部フォント読み込みゼロ（CSP `default-src 'self'` 維持）。
2. **見出しのみ `--font-editorial` を適用**
   - `.app-brand h1`: `font-family: var(--font-editorial); letter-spacing: 0.01em;`（サイズは既存の `var(--text-h1)` 20px / 700 維持）
   - `.card-title`: `font-family: var(--font-editorial); letter-spacing: 0.01em;`（サイズは既存の `var(--text-h2)` 18px / 700 維持、`font-variant-numeric: tabular-nums` 維持）
   - ボタン・フォームラベル・入力欄・バッジ・テーブル・本文はすべて `--font-sans` / `--font-mono` のまま維持し、操作系とタイトルの階層差を明快にする。
3. **日本語組版ルール違反の修正**
   - `styles.css` L1004 の `.text-prose { max-width: 65ch; }` を `max-width: 42em;` に修正（`ch` 単位排除、`.card-subtitle` と統一）。
4. **カード余白とヘッダー境界線の整理**
   - `.card` のデスクトップ余白を `padding: var(--space-6);`（24px）へ拡張（`≤768px` は既存どおり `var(--space-4)`）。
   - `.grid-2col` のデスクトップ gap を `gap: var(--space-6);`（24px）へ拡張（`≤768px` で `gap: var(--space-4);`）。
   - `.card-header-row` ユーティリティを追加し、Screen 3 / Screen 4 の「タイトル＋右ボタン群」のフレックス行全体に 1 本の美しい底線を通す（現状の `<h2>` だけ下線が途切れる見た目を解消）:
     ```css
     .card-header-row {
       display: flex;
       justify-content: space-between;
       align-items: center;
       flex-wrap: wrap;
       gap: var(--space-2) var(--space-3);
       padding-bottom: var(--space-3);
       margin-bottom: var(--space-4);
       border-bottom: 1px solid var(--color-border-subtle);
     }
     .card-header-row .card-title {
       margin: 0;
       padding-bottom: 0;
       border-bottom: none;
     }
     ```
5. **`.details-drawer` の質感改善とコンパクト変種**
   - `.details-drawer summary:hover { color: var(--color-text-primary); }` と `transition: color 0.15s ease;` を追加。
   - `.details-drawer[open] { padding: var(--space-3) var(--space-4); }` により、閉時はスリム・開時は読みやすい余白にする。
   - 入れ子・補助情報向けに `.details-drawer-compact { margin-top: var(--space-2); padding: var(--space-1) var(--space-3); }` を追加。
   - Screen 2 凡例展開用に `.block-legend-items { display: flex; flex-wrap: wrap; gap: var(--space-2); font-size: var(--text-badge); }` を追加。

---

## E. File-by-File Implementation Order（実装手順）

実装者は以下の順序で 1 ファイルずつ編集し、各ステップで `frontend/src/test/` への grep 確認を徹底すること。

### Step 1: `frontend/src/styles.css`
1. `:root` の Typography 節（L60–63 付近）に `--font-editorial: "Yu Mincho", "Hiragino Mincho ProN", "Noto Serif CJK JP", Georgia, serif;` を追加。
2. `.app-brand h1` と `.card-title` に `font-family: var(--font-editorial); letter-spacing: 0.01em;` を適用。
3. `.card` を `padding: var(--space-6);`、`.grid-2col` を `gap: var(--space-6);` に更新し、`.card-header-row` / `.card-header-row .card-title` を追加。
4. Section B の `.first-run-guide*` クラス群を追加。
5. Section C-4 の `.hero-progress-card*`, `.hero-top-row`, `.hero-badge-group`, `.hero-kpi-pair`, `.hero-eta-block`, `.hero-percent-block`, `.hero-kpi-label`, `.hero-eta-value`, `.hero-kpi-divider`, `.hero-action-group`, `.hero-activity-line`, `.hero-elapsed-meta`, `.hero-tech-meta`, `.progress-bar-track` (`height: 10px`), `.progress-bar-fill` (`transition: width 0.6s cubic-bezier(0.22, 1, 0.36, 1); will-change: width;` + `.is-done`) を更新・追加。
6. `.details-drawer` の hover / `[open]` 余白調整と `.details-drawer-compact`、`.block-legend-items` を追加。
7. L1004 の `.text-prose` から `max-width: 65ch;` を `max-width: 42em;` に修正。
8. `@media (max-width: 768px)` に `.grid-2col { gap: var(--space-4); }` と `.hero-kpi-pair` / `.hero-eta-value, .hero-percent` 調整、`@media (max-width: 480px)` に `.hero-kpi-divider { display: none; }` を追加。

### Step 2: `frontend/src/App.tsx`
1. **Round 2 更新通知（L264–278, L1133–1187）には一切触れない**。
2. L1196–1236 の `nav-unsaved-warning` のみ表 A-1 に従い短縮（`"画面2"` と `"現在の画面に留まる"` は厳密維持）。

### Step 3: `frontend/src/components/Screen1HomePreflight.tsx`
1. `const [isGuideDismissed, setIsGuideDismissed] = useState<boolean>(false);` を追加し、Section B の `<aside className="first-run-guide">` を `.grid-2col` 直前に配置。
2. 表 A-2 に従い、左カード（サブタイトル・ドロップゾーン・プリフライト見出し・ページ別テーブルの `<details>` 移動・画面2ボタン）を更新。
3. 表 A-2 に従い、右カード（見出し・ページ範囲・文体・出力チェックボックス＋`roundtrip-only-checkbox` の `<details>` 移動・`screen1-model-card` 内の詳細 `<details>` 移動・推論エンジンラベル/モック選択肢/summary短縮・用語集・開始ヒント短縮）を更新。
4. `screen1-active-model-display`, `screen1-active-model-verification-badge`, `screen1-current-server-status`, `real-inference-prerequisite-note`, `plamo-model-notice-screen1`, `start-job-btn`, `screen1-restart-llama-server-btn` のテスト検証文字列を維持。

### Step 4: `frontend/src/components/ModelSelectionPanel.tsx`
1. `describeServerMatchStatus` の `not_probed` / `server_unreachable` の `detailJa` のみを表 A-5 に従い短縮（`labelJa` / `summaryJa` / `verificationStatusLabel` は無変更）。
2. ヘッダー・再確認ボタン・接続状態プレフィックス・一覧見出し・切替/パス変更ボタンを表 A-5 に従い短縮。
3. 各 `registered-model-item-*` のファイルパス行＋`verification-detail-*` を同コンテナ内の `<details className="details-drawer details-drawer-compact">` へ移動。
4. 新規モデル追加セクション全体（L723–966）を `<details className="details-drawer" open={overview.registered.length === 0 || isDownloading || Boolean(relocateTarget)}>` で包み、2つのチェックボックス文言・同意文・登録ボタンを表 A-5 に従い短縮。

### Step 5: `frontend/src/components/Screen4GlossaryDiagnostics.tsx`
1. `renderConnectionBadge` の `not_probed` 表示を `未確認 (not_probed)` に短縮。
2. ソフトウェア更新カード L462 の説明文を表 A-5 に従い短縮（他の更新カード文言・モーダル・オーバーレイは無変更）。
3. カードタイトルを `1. 翻訳モデル管理` / `2. 用語集管理` / `3. システム診断` に統一し、ヘッダー行へ `.card-header-row` を適用。
4. 用語集の TSV/JSON 一括インポートパネル（L793–889）を `<details className="details-drawer">` へ移動し、表 A-5 のラベル類を短縮。
5. システム診断の `<dt>`・ボタン・サブタイトルを短縮し、`diag-active-model` 内のパス＋`diag-verification-history-note` を同 `<dd>` 内の `<details>` へ移動、`diag-llama-disconnected-guide` を `<details className="details-drawer details-drawer-compact">` で包む（内部本文は完全維持）。

### Step 6: `frontend/src/components/Screen3ProgressReview.tsx`
1. `useRef` をインポートに追加し、Section C-2 の `derivePlainActivityLine` と Section C-3 の `useSmoothedEtaSeconds` を実装。
2. `hero-progress-card` を Section C-1 のレイアウトへ刷新（残り時間＋進捗%の2柱ヒーロー、滑らかな進捗バー、平易な活動行、経過時間、`<details>` 内に `job-stage-detail`・`job.id`・`job-progress-counts`・`job-execution-provenance`・13ステージ）。
3. 表 A-4 に従い、成果物カード・再組版バー・要確認箇所・対訳レビュー/手動修正パネルのラベルを短縮（`download-artifact-*`, `quick-download-artifact-*`, `job-error-*`, `outputs-stale-*`, `unprotected-pending-notice` 等は完全維持）。

### Step 7: `frontend/src/components/Screen2ProtectionEditor.tsx`
1. `block-legend` を `<details className="details-drawer details-drawer-compact" data-testid="block-legend">` に変更（内部の全凡例チップ・`[∑]`・`[🔒手動]` を維持）。
2. 表 A-3 に従い、ツールバー補助ボタン・保護モード選択肢・右サイドバー説明文・空状態・`pending-splits-job-warning`・`split-formula-immutable-note-*`（`"「分割指定」を削除"` 維持）を短縮。

### Step 8: 変更しないファイル（明示確認）
- `frontend/src/components/ModelLicenseNotice.tsx`: 編集禁止（既に `<details>` 内・法的検証多数）
- `frontend/src/components/PdfPageCanvas.tsx`: 編集不要
- `frontend/src/test/*`: **編集禁止**

---

## F. Verification Checklist（実装後の完了確認）

実装完了後、以下をすべて実行し結果を報告すること（検証者の独立確認を前提とする）。

1. **ビルド＆テスト（無改変44件）**:
   ```bash
   cd frontend && npm run build && npm test
   ```
   - 44 tests / 全テストスイートが `git diff frontend/src/test` 空の状態でパスすること。
2. **禁止項目 grep チェック**:
   - `11px` フォントサイズが `frontend/src/` に 0 件（SVG `<text>` 属性を除く CSS/inline fontSize）
   - `ch` 単位および `text-wrap:\s*balance` が `frontend/src/styles.css` に 0 件
   - `linear-gradient`, `#7c3aed`, `#2563eb`, 外部フォント URL（`fonts.googleapis`, `@import url`）が `frontend/src/` に 0 件
   - `git diff frontend/src/test/` が空であること
3. **文字数削減の実測確認**:
   - Screen 1・Screen 4 初期表示の可視文字数（閉じた `<details>` を除く）が概ね -30% 以上削減されていること。
4. **目視・レスポンシブ確認（1440 / 768 / 390px）**:
   - Screen 1: 3ステップ案内の開閉、PDF 登録後のステップ1完了表現、明朝体見出しの視認性
   - Screen 3: 残り時間ヒーローと進捗%の並列バランス、ETA 平滑化（初回は生値、上昇スパイク抑制、完了時は「完了」）、プログレスバーの 600ms 遷移、平易な活動行
   - Screen 4: 未登録時にモデル追加 `<details>` が自動展開、登録済み時に折りたたみ表示となること
5. **ドキュメント更新**: 実装完了・検証通過後に `docs/UI_DESIGN.md` へ Round 3 の変更記録を追記する。
