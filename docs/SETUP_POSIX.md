# local-academic-pdf-translator-preview（内部仮称: PaperBridge Local） — Linux / macOS セットアップ・運用ガイド

本公開プレビュー版リポジトリの名称は `local-academic-pdf-translator-preview`（基本プロジェクト名: `local-academic-pdf-translator`）です。UI 表示、パッケージ名（`paperbridge-local`）、環境変数（`PAPERBRIDGE_*`）、ローカル保存先（`~/.paperbridge_local`）、認証ヘッダー（`X-PaperBridge-Token`）に残る `PaperBridge Local` / `PaperBridge` は開発中の内部仮称であり、同名の他プロジェクトとは無関係です。

本ガイドは **Linux / macOS（POSIX 環境）向けのセットアップ・運用手順** をまとめたものです（Windows 環境は [Windows セットアップガイド](SETUP_WINDOWS.md) を参照してください）。翻訳モデル（PLaMo 3 Translate GGUF）、推論サーバー（`llama.cpp`）、利用者文書（PDF）、およびローカル SQLite データベースはリポジトリに同梱していません。**実際の翻訳には、本アプリ（FastAPI + UI）と推論サーバー（`llama-server`）の両方を起動する必要があります。** 制約事項や検証状況の詳細は [公開向け制約](PUBLIC_LIMITATIONS.md) および [公開向け検証状況](VERIFICATION.md) を参照してください。公開用プレビューリポジトリ URL は `https://github.com/hann451/local-academic-pdf-translator-preview` です。

> [!NOTE]
> Linux / macOS 向け自動セットアップ・ランチャーは、プロジェクト内に独立した実行環境（`.runtime_tools/`・`.venv/`・`tools/llama.cpp/`）を構築する設計です。システムの Python・Node.js・`PATH` 等を変更せず、`sudo` 権限も不要で導入できます（日本語フォントをシステムへ追加導入する場合のみ、OS のパッケージ管理コマンドに `sudo` が必要になることがあります）。ただし、すべての Linux ディストリビューション・GPU ドライバ・macOS バージョンでの動作を保証するものではありません。

---

## 0. クイックスタート（最短手順）

細かい説明を読む前に、まずはこの手順だけで導入できます。

1. このリポジトリの ZIP をダウンロードして展開し、フォルダーを開きます。
2. 初回セットアップを実行します。
   - **macOS**: `Linux・macOS用/初回セットアップ.command` をダブルクリックします（初回のみ「開発元を確認できません」と出たら、右クリック→「開く」を選ぶか、システム設定→プライバシーとセキュリティで「このまま開く」を許可してください）。
   - **Linux / ターミナル操作**: フォルダーでターミナルを開き `./Linux・macOS用/初回セットアップ.sh` を実行します。
   - ツール一式と翻訳モデル（約 0.6 GB）が自動で入ります。途中でモデルのライセンス確認が出たら、内容を確認して `y` を入力してください（10〜20 分ほどかかります。画面が止まって見えてもダウンロード中です）。
3. 起動します。
   - **macOS**: `Linux・macOS用/起動する.command` をダブルクリックします。
   - **Linux / ターミナル操作**: `./Linux・macOS用/起動する.sh` を実行します。
   - ブラウザーで `http://127.0.0.1:8080` が自動で開きます。
4. 終了するときは、起動したターミナルの画面で `Ctrl+C` を押します。**使用中はターミナルのウィンドウを閉じないでください**（閉じるとアプリも終了します）。

うまくいかない場合や、モデルサイズの変更・CPU モードなどの詳細は、以下の各節を参照してください。

---

## 1. 対象環境と前提条件

### 1.1 対象プラットフォーム

`scripts/setup_wizard.sh` は `uname -s` / `uname -m` から以下 4 種類の環境を自動判別して対応バイナリを取得します。

| OS | アーキテクチャ（`uname -m`） | 推論バックエンド（`llama.cpp b12167`） |
|---|---|---|
| Linux (x64) | `x86_64` / `amd64` | Vulkan GPU 版 ＋ CPU 専用版（自動フォールバック対応） |
| Linux (arm64) | `arm64` / `aarch64` | Vulkan GPU 版 ＋ CPU 専用版（自動フォールバック対応） |
| macOS (Apple Silicon) | `arm64` / `aarch64` | macOS arm64 版（Metal 対応・CPU モード時は `-ngl 0` で同一バイナリを利用） |
| macOS (Intel) | `x86_64` / `amd64` | macOS x64 版（CPU モード時は `-ngl 0` で同一バイナリを利用） |

### 1.2 事前に必要なコマンド・環境

Python・uv・Node.js・llama.cpp を事前にシステムへ導入しておく必要はありません。以下が揃っていれば初回セットアップを実行できます。

- **基本コマンド:** `bash`、`curl`、`tar`（加えてチェックサム検証に `sha256sum` または macOS 標準の `shasum` を使用します。`git clone` を使う場合は `git`、ZIP を端末から展開する場合は `unzip` が必要です）
- **空きディスク容量:** **5 GB 以上を目安** にしてください
  - ツール群（`uv`・Python 3.13・Node.js・`llama.cpp`）と Python / npm 依存関係に加え、既定の `0.8b` モデル（約 0.57 GB）または `2b` モデル（約 1.81 GB）を導入する場合の目安です。
  - `8b` モデル（約 5.28 GB）を選ぶ場合や、大きな PDF・成果物を多数扱う場合は、さらに余裕のある空き容量を用意してください。
- **インターネット接続（初回セットアップおよびモデル取得・自己更新時）:**
  - `github.com`（`uv`・`llama.cpp`・更新 ZIP / GitHub API）
  - `nodejs.org`（Node.js v22.20.0）
  - `pypi.org` / `registry.npmjs.org`（Python・フロントエンド依存パッケージ）
  - `huggingface.co`（PLaMo 3 Translate GGUF モデル本体）
  - セットアップ完了後の通常翻訳は、ローカルのループバック通信（`127.0.0.1`）のみで完結します。

---

## 2. ソースの取得と初回セットアップ

### 2.1 ソースの取得（ZIP 展開 または `git clone`）

いずれかの方法でプロジェクトを任意のディレクトリへ配置します（セットアップ後のフォルダー移動は `.venv` 内のパス不整合の原因になるため避けてください）。

**方法 A: `git clone` で取得する場合**

```bash
git clone --branch main --single-branch https://github.com/hann451/local-academic-pdf-translator-preview.git PaperBridgeLocal
cd PaperBridgeLocal
git rev-parse HEAD
```

**方法 B: GitHub から ZIP をダウンロードして展開する場合**

1. リポジトリページの `<> Code` → `Download ZIP`（`https://github.com/hann451/local-academic-pdf-translator-preview/archive/refs/heads/main.zip`）から ZIP を取得します。
2. 任意の作業ディレクトリへ展開し、展開先ディレクトリへ移動します。

```bash
unzip local-academic-pdf-translator-preview-main.zip
cd local-academic-pdf-translator-preview-main
```

> [!TIP]
> ZIP の展開ツールによっては `.sh` ファイルの実行権限（`+x`）が落ちていることがあります。`./Linux・macOS用/初回セットアップ.sh` で `Permission denied` が出る場合は、実行権限を付与するか `bash` 経由で実行してください。
>
> ```bash
> chmod +x Linux・macOS用/*.sh
> ```

### 2.2 `./Linux・macOS用/初回セットアップ.sh` の実行とオプション

プロジェクトルートで `./Linux・macOS用/初回セットアップ.sh`（内部で `scripts/setup_wizard.sh` を呼び出します）を実行します。

```bash
./Linux・macOS用/初回セットアップ.sh
```

既定では、必要なツール群の取得・ビルド後に、軽量な **PLaMo 3 Translate 0.8B（約 0.57 GB）** のダウンロード確認へ進みます。高精度な `2b` モデルを最初から入れたい場合や、モデル導入を後回しにしたい場合はオプションを指定します。

```bash
# 例1: 2B モデル（約 1.81 GB）を選択して導入する
./Linux・macOS用/初回セットアップ.sh --model 2b

# 例2: ライセンス条文を確認済みで、非対話的に 2B モデルを導入する
./Linux・macOS用/初回セットアップ.sh --model 2b --accept-license

# 例3: ツールとフロントエンドのみ構築し、モデル導入はスキップする
./Linux・macOS用/初回セットアップ.sh --skip-model

# 例4: 導入済みツールやフロントエンドを強制的に再取得・再構築する
./Linux・macOS用/初回セットアップ.sh --force-tools
```

**利用可能なオプション（`./Linux・macOS用/初回セットアップ.sh` / `scripts/setup_wizard.sh`）**

| オプション | 既定値 | 意味 |
|---|---|---|
| `--model 0.8b\|2b\|8b` | `0.8b` | 初回にダウンロード・登録するモデルサイズを指定します（詳細は下表）。すでに利用可能なモデルが登録済みの場合はダウンロードを省略します。 |
| `--accept-license` | 無効（対話確認） | モデルの利用条件（PLaMo コミュニティライセンス契約）に同意済みとして、対話プロンプトを省略してダウンロードを進めます。非対話環境（CI・パイプ・リダイレクト実行など）では必須です。 |
| `--skip-model` | 無効 | ツール取得・`.venv` 構築・フロントエンドビルド・`llama.cpp` 配置・フォント検査まで実行し、モデルのダウンロードをスキップします。あとから Web UI（画面1・画面4）や手元の既存 GGUF の参照登録を行う場合に便利です。 |
| `--force-tools` | 無効 | `.runtime_tools/` や `tools/llama.cpp/` の既存配置、ダウンロードキャッシュ、フロントエンドのビルド済み判定（`frontend-install.stamp`）を無視し、ツール取得とフロントエンド再構築を強制実行します。 |

**選択できるモデル（`backend/model_catalog.json`）**

| `--model` 指定 | モデル名 | 容量目安 | 位置づけ |
|---|---|---|---|
| `0.8b`（既定） | PLaMo 3 Translate 0.8B (Q4_K_M) | 約 0.57 GB | 初回既定の軽量モデル。ダウンロード容量を抑えて初期構築を高速化できます。 |
| `2b` | PLaMo 3 Translate 2B (Q4_K_M) | 約 1.81 GB | 推奨・高精度モデル。より高品質な翻訳が必要な場合は導入時に `--model 2b` を指定するか、導入後に Web UI から追加・切替できます。 |
| `8b` | PLaMo 3 Translate 8B (Q4_K_M) | 約 5.28 GB | 上位モデル候補（実機検証未実施）。大容量メモリ／VRAM または CPU モードでの利用を想定しています。 |

モデルの検証段階や既存 GGUF ファイルの参照登録（コピーせず元のパスを登録する機能）の詳細は [モデル選択・導入機能の概要](MODEL_SELECTION.md) を参照してください。

### 2.3 ライセンス同意の流れ

モデルのダウンロード処理（`scripts/paperbridge_cli.py download-model`）では、ダウンロード開始前に以下の情報が表示されます。

1. モデル名・ライセンス名（**PLaMo コミュニティライセンス契約**）
2. ライセンスの要約と公式条文 URL（[日本語版](https://plamo.preferredai.jp/info/plamo-community-license-ja) / [英語版](https://plamo.preferredai.jp/info/plamo-community-license-en)）
3. 対話端末（TTY）で `--accept-license` を付けていない場合、次の確認プロンプトが表示されます。
   ```text
   上記の利用条件に同意しますか？ [y/N]:
   ```
   - `y` または `yes` を入力すると Hugging Face の固定リビジョンからダウンロードが始まり、完了後にファイルサイズと SHA-256 を検証して自動登録されます。
   - 同意しなかった場合、または非対話環境で `--accept-license` を省略した場合は、終了コード `4` で中止されます。

> [!IMPORTANT]
> - **Built with PLaMo（モデル非同梱とライセンスの区別）:** 本アプリ本体のライセンス（`AGPL-3.0-only`）と翻訳モデルのライセンス（PLaMo コミュニティライセンス契約）は別個です。モデルを取得・利用する時点で必ず最新の公式条文を確認・遵守してください。
> - **翻訳 PDF 公表時の注意:** Preferred Networks（PFN）の案内に基づき、書籍・論文などの独立した長文公表物の全部または実質的部分として公表する場合は、PLaMo を翻訳に利用した旨を **PDF 内に含めて明示する必要があります**（PDF 末尾の説明ページでも対応可。本ツールは説明ページを自動追加しません）。また、翻訳元の原著作物に関する著作権上の許諾は利用者の責任で確認してください。

---

## 3. 自動取得されるツールと配置場所（システム環境を変更しない設計）

`./Linux・macOS用/初回セットアップ.sh` は、次の固定バージョンツールをすべてプロジェクトディレクトリ内へ分離配置します。**システム全体の Python・Node.js・`/usr/local`・シェル設定ファイル（`~/.bashrc` / `~/.zshrc`）・`PATH` は一切変更しません。**

| ツール | 固定バージョン | 配置場所（プロジェクトルート基準） | 備考 |
|---|---|---|---|
| `uv` | `0.11.15` | `.runtime_tools/uv-0.11.15/uv-<triple>/uv` | GitHub Release の `.sha256` と照合して展開 |
| Python + 仮想環境 | `3.13`（`uv` 管理） | `.runtime_tools/python/` および `.venv/` | `uv python install 3.13 --no-bin --no-registry` と `uv sync --python 3.13 --locked --no-dev` で構築 |
| `Node.js` / `npm` | `v22.20.0` | `.runtime_tools/node22/`（キャッシュ: `.runtime_tools/npm-cache/`） | 公式 `SHASUMS256.txt` と照合して展開後、`frontend/dist/` をビルド |
| `llama.cpp` | `b12167` | `tools/llama.cpp/<プラットフォーム別ディレクトリ>/` | 下表のプラットフォーム別アーカイブを展開（macOS では展開時に `xattr -dr com.apple.quarantine` を自動実行） |

ダウンロードしたアーカイブのキャッシュは `.runtime_tools/downloads/` に保存され、2 回目以降の実行（`--force-tools` 未指定時）では再ダウンロードと構築済みステップを省略します。

**プラットフォーム別の `llama.cpp b12167` 配置ディレクトリ**

| プラットフォーム | 取得アーカイブ | 配置ディレクトリ（`tools/llama.cpp/` 配下） |
|---|---|---|
| Linux x64（GPU / Vulkan） | `llama-b12167-bin-ubuntu-vulkan-x64.tar.gz` | `b12167-ubuntu-vulkan-x64/llama-server` |
| Linux x64（CPU） | `llama-b12167-bin-ubuntu-x64.tar.gz` | `b12167-ubuntu-x64/llama-server` |
| Linux arm64（GPU / Vulkan） | `llama-b12167-bin-ubuntu-vulkan-arm64.tar.gz` | `b12167-ubuntu-vulkan-arm64/llama-server` |
| Linux arm64（CPU） | `llama-b12167-bin-ubuntu-arm64.tar.gz` | `b12167-ubuntu-arm64/llama-server` |
| macOS Apple Silicon (arm64) | `llama-b12167-bin-macos-arm64.tar.gz` | `b12167-macos-arm64/llama-server` |
| macOS Intel (x64) | `llama-b12167-bin-macos-x64.tar.gz` | `b12167-macos-x64/llama-server` |

---

## 4. アプリの起動と終了

プロジェクトルートには、用途別の 4 つのシェルスクリプトを用意しています。

| ファイル | 呼び出し先 | 用途 |
|---|---|---|
| `Linux・macOS用/初回セットアップ.sh` | `scripts/setup_wizard.sh` | 実行環境・フロントエンド・`llama.cpp`・翻訳モデルの初回導入 |
| `Linux・macOS用/起動する.sh` | `scripts/launcher.sh` | 通常起動（GPU 版優先。`llama-server` とバックエンドを起動し、ブラウザーを開く） |
| `Linux・macOS用/CPUモードで起動.sh` | `scripts/launcher.sh --cpu` | GPU を使わず CPU モード（`-ngl 0`）で起動 |
| `Linux・macOS用/デスクトップにショートカットを作成.sh` | `scripts/setup_desktop_shortcut.sh` | Linux デスクトップおよびアプリメニュー用の `.desktop` ファイルを作成（Linux 専用） |

### 4.1 起動手順とオプション

通常起動は次のコマンドを実行します。

```bash
./Linux・macOS用/起動する.sh
```

GPU が利用できない環境や GPU 起動に不具合がある場合は、CPU モードで起動します。

```bash
./Linux・macOS用/CPUモードで起動.sh
# または以下でも同等
./Linux・macOS用/起動する.sh --cpu
```

**起動時の動作と仕様**

1. **未完了セットアップの自動補完:** `.venv/bin/python` または `frontend/dist/index.html` が無い場合は自動で `scripts/setup_wizard.sh` を実行します。モデルが未登録（`--skip-model` で導入した場合など）のまま起動した場合は、`0.8b` モデルのダウンロード（ライセンス確認付き）が開始されます。
2. **`llama-server` の起動:**
   - すでに `http://127.0.0.1:8000/health`（または `--llama-port` で指定したポート）で応答する `llama-server` が稼働中の場合は、それをそのまま再利用します。
   - Linux の通常起動では Vulkan GPU 版を先に起動し、失敗した場合は CPU 専用版（`-ngl 0`）へ自動でフォールバックして再試行します。
   - macOS は GPU/Metal 対応の単一バイナリを使用するため、GPU 起動で問題が生じた場合は `./Linux・macOS用/CPUモードで起動.sh`（または `./Linux・macOS用/起動する.sh --cpu`）を明示指定して `-ngl 0` で起動してください。
3. **バックエンド起動とブラウザー表示:**
   - FastAPI（`uvicorn`）が `http://127.0.0.1:8080/` で待ち受けを開始すると、macOS では `open`、Linux では `xdg-open` を使って既定のブラウザーで **`http://127.0.0.1:8080/`** を自動で開きます。

**`./Linux・macOS用/起動する.sh` / `scripts/launcher.sh` のオプション**

| オプション | 既定値 | 説明 |
|---|---|---|
| `--cpu` | 無効 | GPU オフロードを無効化（`-ngl 0`）し、CPU モードで `llama-server` を起動します（`./Linux・macOS用/CPUモードで起動.sh` と同等）。 |
| `--no-browser` | 無効 | 起動完了後にブラウザーを自動で開きません。SSH 接続先・ヘッドレス環境や、手動で URL を開きたい場合に使います。 |
| `--port <ポート番号>` | `8080`（または `PAPERBRIDGE_PORT`） | バックエンド（UI / API）の待受ポートを指定します。**注:** ブラウザー操作は `allowed_origins` 制約により原則 `8080` のまま利用してください（第 9 節参照）。 |
| `--llama-port <ポート番号>` | `8000` | `llama-server` の待受ポートを指定します。バックエンドの `PAPERBRIDGE_LLAMA_BASE_URL` にも同じポートが自動で渡されます。 |

```bash
# 例: ブラウザーを開かずに CPU モードで起動する
./Linux・macOS用/起動する.sh --cpu --no-browser
```

### 4.2 終了方法

起動したターミナル上で **`Ctrl+C`** を押します（またはターミナルを閉じます）。`scripts/launcher.sh` の終了トラップ（`trap cleanup EXIT INT TERM`）により、ランチャーが起動したバックエンドと `llama-server` の両プロセスが停止します。

> [!WARNING]
> `pkill llama-server` や `killall python` のような名前指定での一括強制終了は、他用途で動作中のプロセスを誤って停止する恐れがあるため避けてください。また、`~/.paperbridge_local` 配下のデータベースや過去ジョブ成果物を誤って削除しないよう注意してください。

---

## 5. Linux デスクトップショートカットの作成

Linux デスクトップ環境では、ランチャーをアイコンやアプリメニューから起動できるように `.desktop` エントリを作成できます。

```bash
./Linux・macOS用/デスクトップにショートカットを作成.sh
```

このスクリプト（`scripts/setup_desktop_shortcut.sh`）は `Linux・macOS用/起動する.sh` に実行権限を付与したうえで、以下の 2 か所に `.desktop` ファイルを作成します。

- `${XDG_DESKTOP_DIR:-$HOME/Desktop}/PaperBridge Local.desktop`
- `~/.local/share/applications/paperbridge-local.desktop`

**利用上の注意**

- **Linux 専用です。** macOS で実行すると案内メッセージを表示して終了します（macOS ではターミナルから `./Linux・macOS用/起動する.sh` を実行してください）。
- 生成される `.desktop` ファイルは `Terminal=true` で起動するため、起動中は端末ウィンドウが開いたままになります。アプリを終了したいときは、その端末ウィンドウで `Ctrl+C` を押すかウィンドウを閉じてください。
- GNOME（Ubuntu 標準デスクトップなど）では、デスクトップ上の `.desktop` アイコンを初回実行する前に、アイコンを右クリックして **「起動を許可（Allow Launching）」** を選ぶ必要がある場合があります。

---

## 6. データ保存場所とモデル保存先

ユーザーデータ（SQLite DB・アップロード PDF・翻訳結果・ダウンロード済みモデル・ログ）は、プロジェクトディレクトリとは分離されたランタイムディレクトリに保存されます。

- **既定の保存先（Linux / macOS）:** `~/.paperbridge_local`
- **保存先の変更方法:** 環境変数 `PAPERBRIDGE_RUNTIME_DIR` を設定した状態でセットアップや起動を行います（例: 複数環境を分けたい場合や、容量の大きい別ディスクへ保存したい場合）。

```bash
export PAPERBRIDGE_RUNTIME_DIR="/path/to/paperbridge-data"
./Linux・macOS用/初回セットアップ.sh
./Linux・macOS用/起動する.sh
```

**`~/.paperbridge_local/` 配下の主な構成**

| パス | 内容 |
|---|---|
| `db/paperbridge.sqlite3` | 翻訳ジョブ履歴・用語集などを保持する SQLite データベース |
| `models/<モデルサブディレクトリ>/<ファイル名>.gguf` | セットアップや Web UI 経由でダウンロード（またはコピー登録）した GGUF モデルの保存先（例: `~/.paperbridge_local/models/plamo-3-translate-0.8b-GGUF/plamo-3-translate-0.8b-Q4_K_M.gguf`） |
| `models_registry.json` | 登録済みモデルの一覧・検証状態・アクティブモデルの記録（手元の既存 GGUF を参照登録した場合はコピーせず元のパスを記録します） |
| `uploads/`・`working/`・`outputs/`・`cache/` | アップロード PDF・中間作業ファイル・出力 PDF（日本語単一 / 見開き対訳 / 検証レポート）・翻訳キャッシュ |
| `logs/` | `llama-server.out.log` / `llama-server.err.log`、`backend.out.log` / `backend.err.log`、`updater.log` / `relaunch.log` |
| `llama_server_state.json`・`update_progress.json` | 稼働中サーバー情報および自己アップデートの進捗記録 |

---

## 7. 日本語フォントと数式フォントの検出

翻訳後 PDF の日本語組版には、OS に導入されている日本語フォントを自動検出して使用します。初回セットアップの最後に自動チェックが行われるほか、いつでも次のコマンドまたはアプリ画面4のシステム診断で検出状況を確認できます。

```bash
.venv/bin/python scripts/paperbridge_cli.py font-check
```

出力 JSON の `serif`（明朝）または `sans`（ゴシック）が `null` の場合、組版時に PyMuPDF 組み込みの `japan-s` へフォールバックし、文字化けやレイアウト崩れが起こる可能性があります。

### 7.1 自動検索されるディレクトリとフォント候補

[`backend/config.py`](../backend/config.py) が以下のディレクトリ（サブディレクトリを含む）から優先順に検索します。

| OS | 検索ディレクトリ | 明朝候補（`serif`） | ゴシック候補（`sans`） | 数式フォント候補（`math`） |
|---|---|---|---|---|
| **Linux** | `/usr/share/fonts`<br>`/usr/local/share/fonts`<br>`~/.fonts`<br>`~/.local/share/fonts` | `NotoSerifCJK-Regular.ttc`<br>`NotoSerifCJK-Bold.ttc`<br>`NotoSerifJP-Regular.otf`<br>`NotoSerifJP-VF.ttf`<br>`IPAexMincho.ttf` / `ipam.ttf` / `TakaoMincho.ttf` | `NotoSansCJK-Regular.ttc`<br>`NotoSansCJK-Bold.ttc`<br>`NotoSansJP-Regular.otf`<br>`NotoSansJP-VF.ttf`<br>`IPAexGothic.ttf` / `ipag.ttf` / `TakaoGothic.ttf` | `NotoSansMath-Regular.otf` / `.ttf`<br>`STIXTwoMath.otf` / `STIXGeneral.otf`<br>`DejaVuSerif.ttf` / `DejaVuSans.ttf`<br>`LiberationSerif-Regular.ttf` |
| **macOS** | `/System/Library/Fonts`<br>`/System/Library/Fonts/Supplemental`<br>`/Library/Fonts`<br>`~/Library/Fonts` | `ヒラギノ明朝 ProN.ttc`<br>`Hiragino Mincho ProN.ttc`<br>`NotoSerifCJK-Regular.ttc`<br>`NotoSerifJP-Regular.otf` | `ヒラギノ角ゴシック W3.ttc`<br>`Hiragino Sans W3.ttc`<br>`NotoSansCJK-Regular.ttc`<br>`NotoSansJP-Regular.otf` | `STIXTwoMath.otf`<br>`STIXGeneral.otf`<br>`NotoSansMath-Regular.otf`<br>`DejaVuSerif.ttf` |

### 7.2 日本語フォントが見つからない場合の対処

- **Linux:** 日本語フォントが入っていない最小構成（サーバー版・コンテナ・一部デスクトップ環境）では、Noto CJK フォントを導入します。
  - **Debian / Ubuntu 系:**
    ```bash
    sudo apt update && sudo apt install -y fonts-noto-cjk fonts-noto-cjk-extra
    ```
  - **Fedora / RHEL 系:**
    ```bash
    sudo dnf install -y google-noto-serif-cjk-jp-fonts google-noto-sans-cjk-jp-fonts
    ```
  - **Arch Linux:**
    ```bash
    sudo pacman -S noto-fonts-cjk
    ```
  - 導入後、`.venv/bin/python scripts/paperbridge_cli.py font-check` で `serif`・`sans` にパスが表示されることを確認してください。
- **macOS:** **ヒラギノ明朝 ProN / ヒラギノ角ゴシックは macOS に標準搭載されているため、通常は追加設定なしで自動検出されます。** 万一未検出になる場合は、Noto Sans JP / Noto Serif JP（`NotoSansJP-Regular.otf` / `NotoSerifJP-Regular.otf` 等）を `~/Library/Fonts` へ配置してください。
- **数式フォントの明示指定:** 数式フォントのみ環境変数 `PAPERBRIDGE_MATH_FONT_PATH` で個別パスを指定できます（日本語本文フォントのパス環境変数は現行の `AppConfig` では読み込まれません）。各フォントのライセンス・再配布条件は配布元の公式情報を確認してください。

---

## 8. 自己アップデート（画面4「ソフトウェア更新」）

アプリ画面4の「ソフトウェア更新」機能は、Windows だけでなく **Linux / macOS でも動作します**（バックエンドの `backend/updater/manager.py` が OS を判定し、POSIX 環境では `scripts/apply_update.sh` を独立セッションで起動します）。

### 8.1 更新の流れ

1. 画面4で更新を確認し「更新を適用」を実行します（翻訳ジョブまたはモデルダウンロードの実行中は安全のため拒否されます）。
2. バックエンドと `llama-server` が安全に停止し、独立起動された `scripts/apply_update.sh` がポート解放を確認します。
3. 導入方式に応じて最新版を適用します。
   - **`git clone` で導入した場合（`.git` あり）:** `git fetch` のうえ、対象コミットまたはブランチへ `git checkout` / `git pull --ff-only` を行います。
   - **ZIP 展開で導入した場合（`.git` なし）:** GitHub（`codeload.github.com`）から対象リファレンスの ZIP を取得し、保護対象パスを除いて上書き展開します。
4. `.paperbridge_version.json` に更新後バージョンを記録し、`.runtime_tools/` の `uv` / `Node.js` を使って `uv sync --locked --no-dev` およびフロントエンド再ビルド（`npm run build`）を実行します。
5. 完了後、`scripts/launcher.sh` でアプリを自動再起動します。
   - 更新ログは `~/.paperbridge_local/logs/updater.log`、再起動ログは `~/.paperbridge_local/logs/relaunch.log` に記録されます。
   - 万一、環境差（macOS で `setsid` コマンドが無い環境など）により自動再起動が開かなかった場合は、`updater.log` で完了を確認したうえで手動で `./Linux・macOS用/起動する.sh` を実行してください。

### 8.2 更新時に保護されるパス

自己アップデート（特に ZIP 上書き適用時）でも、利用者データ・モデル・ローカルツール環境は上書き・削除されません。

- **プロジェクト外のユーザーデータ全体:** `~/.paperbridge_local/`（`PAPERBRIDGE_RUNTIME_DIR` で指定したディレクトリを含む。SQLite DB・翻訳済み PDF・ダウンロード済みモデル・ログ）
- **プロジェクト内の保護対象（`scripts/apply_update.sh` で明示除外）:**
  - `.git`、`.venv`、`.runtime_tools`、`tools`、`models`
  - `uat-artifacts`、`runtime_data`、`uploads`、`outputs`、`cache`、`working`、`temp`
  - `frontend/node_modules`、`frontend/dist`
  - `.env*`、`*.gguf`、`*.sqlite`、`*.sqlite3`、`*.db`、`*.key`、`*.pem`

---

## 9. 通信境界・ポート・手動起動（開発・検証向け）

### 9.1 既定ポートと Origin 制約

| 既定アドレス・ポート | 役割 | 注意点 |
|---|---|---|
| `127.0.0.1:8080` | FastAPI API とビルド済み UI（`frontend/dist`） | `backend/config.py` の `allowed_origins` は既定で `http://127.0.0.1:8080`、`http://localhost:8080`、`http://127.0.0.1:5173`、`http://localhost:5173` のみを許可します。別ポートへ変更してブラウザーから操作すると `POST` / `PUT` / `DELETE` が `403 Invalid origin` で拒否され得るため、原則 `8080` を使用してください。 |
| `127.0.0.1:5173` | 任意の Vite 開発サーバー（開発時のみ） | 通常利用には不要です。`/api` を `127.0.0.1:8080` にプロキシします。 |
| `127.0.0.1:8000` | `llama-server` 推論 API（ブラウザー画面ではない） | ポート変更時は `./Linux・macOS用/起動する.sh --llama-port <番号>` を使うか、手動起動時に `PAPERBRIDGE_LLAMA_BASE_URL` と一致させます。 |

アプリの既定設定では、API および推論接続先をループバック（`127.0.0.1` / `localhost` / `::1`）に限定し、BabelDOC の大容量アセット自動取得（`PAPERBRIDGE_ALLOW_AUTO_ASSET_DOWNLOAD=false`）およびテレメトリ（`PAPERBRIDGE_TELEMETRY_ENABLED=false`）を無効にしています。

### 9.2 モデルなしで UI / API のみ起動する・補助 CLI を使う

セットアップ完了後、推論サーバーを起動せずに UI や診断画面のみを確認したい場合は、プロジェクトルートで以下を実行します（画面1でモック推論 `Mock Translator` を選択すれば、モデル未接続のまま画面遷移を試せます）。

```bash
.venv/bin/python -m uvicorn backend.api.app:app --host 127.0.0.1 --port 8080
```

また、POSIX スクリプト群が内部利用している補助 CLI（`scripts/paperbridge_cli.py`）は、状態確認のために直接呼び出すこともできます。

```bash
# 現在のアクティブモデル確認（未登録時は終了コード 3）
.venv/bin/python scripts/paperbridge_cli.py active-model

# 検出された llama-server 実行ファイル（GPU / CPU）の確認
.venv/bin/python scripts/paperbridge_cli.py llama-exes

# llama-server へ渡される起動引数の確認（--cpu / --port 指定可）
.venv/bin/python scripts/paperbridge_cli.py llama-args --port 8000

# 日本語・数式フォントおよびランタイム保存先の確認
.venv/bin/python scripts/paperbridge_cli.py font-check

# カタログモデルの個別ダウンロード・登録
.venv/bin/python scripts/paperbridge_cli.py download-model --size 2b
```

---

## 10. トラブルシューティング

### 10.1 ポート `8000` または `8080` が使用中

別プロセスがポートを使用している場合、バックエンドや `llama-server` の起動に失敗します。まず、どのプロセスが待受中かを確認してください（確認のみで停止はしません）。

```bash
# Linux（ss が使える場合）
ss -ltnp | grep -E ':(8000|8080|5173)\b'

# macOS および Linux（lsof を使う場合）
lsof -nP -iTCP:8000,8080,5173 -sTCP:LISTEN
```

- ポート `8000` で既に起動中の `llama-server` が応答している場合、`./Linux・macOS用/起動する.sh` はそれをそのまま利用します。無関係な別サービスが `8000` を使用している場合は、`./Linux・macOS用/起動する.sh --llama-port 8001` のように別ポートで起動できます。
- ポート `8080` が使用中の場合は、占有しているプロセスの用途を確認したうえで該当サービスを停止してください（無関係なプロセスを確認なしで強制終了しないでください）。

### 10.2 `llama-server` やバックエンドが起動しない

詳細なエラー出力は `~/.paperbridge_local/logs/`（`PAPERBRIDGE_RUNTIME_DIR` 設定時は `$PAPERBRIDGE_RUNTIME_DIR/logs/`）へ保存されます。

```bash
# 推論サーバーのエラーログを確認
tail -n 50 ~/.paperbridge_local/logs/llama-server.err.log

# バックエンドのエラーログを確認
tail -n 50 ~/.paperbridge_local/logs/backend.err.log
```

- **GPU 初期化エラーや Vulkan ドライバ未導入（Linux）:** 通常起動でも CPU 版へのフォールバックを試行しますが、最初から `./Linux・macOS用/CPUモードで起動.sh`（または `./Linux・macOS用/起動する.sh --cpu`）で起動できるか確認してください。
- **macOS で推論サーバーが落ちる場合:** `./Linux・macOS用/CPUモードで起動.sh`（`-ngl 0`）で CPU 推論に切り替えて確認してください。
- **共有ライブラリ不足（Linux）:** `llama-server.err.log` に `error while loading shared libraries`（例: `libvulkan.so.1`、`libgomp.so.1` など）が出た場合は、CPU モードを利用するか、ディストリビューションのパッケージ管理で不足ライブラリを導入してください。
- **ログを共有する際の注意:** Issue や問い合わせにログを貼る際は、ユーザー名・ローカルのファイルパス・PDF ファイル名等をマスキングし、認証トークンや個人 PDF を含めないでください。

### 10.3 macOS で初回実行時に隔離属性（`com.apple.quarantine`）が付く場合

macOS でブラウザーから ZIP をダウンロードして展開すると、ファイルに `com.apple.quarantine` 拡張属性が付き、Gatekeeper によって「開発元を確認できないため開けません」等の警告や実行ブロックが発生することがあります。

- `scripts/setup_wizard.sh` は、`llama.cpp` 展開時に `tools/llama.cpp/<プラットフォーム別ディレクトリ>` に対して自動で `xattr -dr com.apple.quarantine` を実行し、隔離属性を解除します。
- 展開直後に `./Linux・macOS用/初回セットアップ.sh` や他のダウンロード済みバイナリ（`.runtime_tools/` 内など）でブロックされる場合は、プロジェクトルートで以下を実行してから再試行してください（Gatekeeper 自体をシステム全体で無効化しないでください）。

```bash
xattr -dr com.apple.quarantine .
```

### 10.4 プロキシ環境での注意

- **外部取得時のプロキシ:** 初回セットアップ・モデルダウンロード・自己アップデートでは `github.com`・`nodejs.org`・`pypi.org`・`huggingface.co` へ HTTPS 接続します。プロキシ環境では `HTTP_PROXY` / `HTTPS_PROXY` を適切に設定してください。なお、企業プロキシや TLS インスペクションにより証明書検証エラーやドメイン遮断が発生する環境では自動導入できない場合があります（TLS 検証の無効化による回避は推奨しません）。
- **ローカルループバック通信の保護:** `./Linux・macOS用/起動する.sh`（`scripts/launcher.sh`）は、バックエンドと `llama-server` 間のローカル通信（`127.0.0.1`）がプロキシへ誤転送されないよう、起動時に自動で以下を設定します。
  ```bash
  export NO_PROXY="localhost,127.0.0.1,::1"
  export no_proxy="localhost,127.0.0.1,::1"
  ```
- **`NO_PROXY` の角括弧付き IPv6 表記（`[::1]`）:** 一部の環境で `NO_PROXY` に `[::1]` が含まれていると、モデルダウンロード等で使われる `httpx` のプロキシ解析が失敗することがあります。`scripts/paperbridge_cli.py` は起動時に自動で角括弧を取り除く補正を行います。手動で `uvicorn` 等を起動する際も、`NO_PROXY="localhost,127.0.0.1,::1"` を指定しておくと安全です。

### 10.5 画面は開くが翻訳できない（`interrupted` / モデル不一致）

- **推論サーバー未接続:** UI の表示と `llama-server` の稼働は別です。画面4「用語集管理・システム診断」の「推論サーバ疎通確認」を実行し、接続状態とモデル一致状態を確認してください。接続回復後は画面3の「中断箇所からジョブを再開 (Resume)」で翻訳を再開できます。
- **モデル不一致（`mismatch`）:** Web UI 上で使用モデルを切り替えただけでは、稼働中の `llama-server` が自動で再起動されない場合があります。画面4のモデル切替操作、または一度 `Ctrl+C` で終了してから `./Linux・macOS用/起動する.sh` で再起動し、選択モデルと稼働中サーバーを一致させてください。
