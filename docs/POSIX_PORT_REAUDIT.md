# PaperBridge Local — Linux / macOS（POSIX）移植 独立再監査レポート

- **監査ロール:** 独立再監査者（Verifier / 実装者・修正者のいずれとも異なる別モデル、ソースコード無改変）
- **監査対象ブランチ:** `feat/ui-ux-refresh-20261204`（作業ツリー実コード）
- **比較基準文書:** 初回監査レポート `docs/POSIX_PORT_AUDIT.md`（全 29 件）および修正ログ `docs/POSIX_PORT_FIXLOG.md`（＋監督者による事後マイクロ修正 3 件）
- **監査実施環境:** Linux x86_64 / Python 3.13.13 / `httpx` 0.28.1 / `pytest` 9.2.0 / `lsof` 4.95.0 / GNU `bash`
- **最終判定:** **`CONDITIONAL PASS`（条件付き合格）**
  - 初回監査の Blocker 3 件はすべて解消され、全 29 件中 **25 件が完全修正・4 件が一部修正** であることを実コード上で確認した。
  - 一方、修正コード自体に対する敵対的検証と実機再現テストの結果、**`scripts/launcher.sh` に新規 Major 回帰 2 件（`NEW-M1`, `NEW-M2`）**、および **Minor 7 件（`NEW-m1`〜`NEW-m7`）・Nit 4 件（`NEW-N1`〜`NEW-N4`）** を検出した。下記「最終判定とリリース条件」に示す条件 1〜3（いずれも `scripts/launcher.sh`・`.gitattributes`・`scripts/apply_update.sh` の局所修正）を満たせば **Linux はリリース可能、macOS は実機検証待ちのコード完了状態（code-ready）** となる。

---

## 1. 最終判定とリリース条件（`CONDITIONAL PASS`）

### 判定: **`CONDITIONAL PASS`**

リリース前に必須とする条件は以下の通りである。

1. **条件 1（必須・`NEW-M1` 解消）:** `scripts/launcher.sh` で `uvicorn` 起動および終了トラップ有効化の前に `BACKEND_PORT` の使用中チェックを行い、別インスタンス稼働中の二重起動時は `stop-llama` を呼ばずに終了（またはブラウザ再表示）させること。さらに `launcher.sh` 自身が `start_llama` で起動した場合のみ所有フラグ（例: `LLAMA_OWNED=1`）を立て、`cleanup()` からの `stop-llama` 呼び出しを `[ "${LLAMA_OWNED}" -eq 1 ] && [ ! -f "${RUNTIME_DIR}/.update_in_progress" ]` のみに限定すること。
2. **条件 2（必須・`NEW-M2` 解消）:** `scripts/launcher.sh:71-118` の `normalize_no_proxy()` 内でパス名展開（グロブ展開）を無効化（`set -f` または `IFS= read -r -d ','` 分割）し、`NO_PROXY="*"` や角括弧パターンがプロジェクト直下の日本語ファイル名（`CPUモードで起動.bat` 等）へ展開されて `httpx.InvalidURL` クラッシュを起こす回帰を解消すること。
3. **条件 3（強く推奨する最小防御・`NEW-m4`, `NEW-m7`）:**
   - `.gitattributes` に `*.sh text eol=lf` と `*.command text eol=lf` を追記し、Windows 環境経由での CRLF 混入を防止すること（併せて `scripts/apply_update.sh` でも `*.sh` / `*.command` の実行ビットを拡張子フォールバックで保証すると盤石）。
   - `scripts/launcher.sh:14` の `ulimit -n 4096` を、現在ソフト上限が `4096` 未満のときのみ `ulimit -Sn`（ソフト上限のみ）を引き上げる処理へ改め、高上限 Linux 環境での上限引き下げを防ぐこと。
4. **条件 4（macOS 実機ゲート）:** 上記 1〜3 適用後、Linux はリリース可能。macOS は実機（Apple Silicon / Intel）にて Finder からの `.command` 初回起動、Metal（`-ngl 99`）推論、および自己アップデート後の再起動スモーク確認を実施すること。

---

## 2. 更新後の領域別スコア（10 点満点）

| 領域 | 初回スコア | 再監査スコア | 評価サマリー |
|---|---:|---:|---|
| **プロセス管理**（`backend/models/server_process.py`） | 5.5 / 10 | **8.5 / 10** | PID 値域・`bool`・自プロセス保護、POSIX `SO_REUSEADDR`、`b12167-ubuntu-x64` の CPU 分類統一、`lsof -F ptn`、Linux `shlex.join`、ゾンビ除外、`os.X_OK` 検証がいずれも的確に実装された。残課題は macOS `host="127.0.0.1"` 時のデュアルスタック `tIPv6 *:port` 未検出（`NEW-m1`）、macOS `ps -o args=` 非クォート出力による空白モデルパス時のロールバック短絡（`NEW-m2`）、`sorted()` 昇順による旧ビルド優先（`NEW-m5`）。 |
| **設定・フォント検出**（`backend/config.py`, `backend/api/app.py`） | 6.5 / 10 | **9.0 / 10** | Linux 実ファイル名（`ipaexm.ttf`、Fedora `Noto*CJKjp-Regular.otf`）、数式フォント候補、単一パス NFC 正規化 `os.walk`（重複ディレクトリ排除付き）、`sanitize_no_proxy_env()` の CLI・`create_app()` 双方への適用、Windows 分岐隔離が完了。残課題は `AppConfig()` 生成ごとの未キャッシュ 3 回走査（約 528 ms、`NEW-N1`）と不正角括弧表記の端ケース（`NEW-N2`）。 |
| **アップデーター**（`backend/updater/manager.py`, `scripts/apply_update.sh`） | 4.0 / 10 | **8.5 / 10** | Blocker 2 件（macOS 非対応 `setsid` と引数未引継ぎ、ZIP 更新時の `+x` 消失）に加え、`LLAMA_PORT` 解放待機、non-detached な `git merge --ff-only`、`apply_update.ps1` と完全一致する保護パス判定、`package-lock.json` スタンプ＋`npm ci`、アトミック書込、`TMP_DIR` 清掃を実装。残課題はプロジェクト内既存シンボリックリンク解決順による保護バイパス余地（`NEW-m3`）と `external_attr` 欠落時の `.sh`/`.command` 権限フォールバック（`NEW-m4`）。 |
| **シェルスクリプト・CLI**（`scripts/*.sh`, `scripts/paperbridge_cli.py`, ルート `.sh`/`.command`） | 5.0 / 10 | **7.0 / 10** | `paperbridge_cli.py` の `is_usable` 修正・既登録モデル自動アクティブ化・`stderr` プロンプト化と、`setup_wizard.sh` の `llama.cpp b12167` 全 6 アセット SHA-256 固定検証（GitHub 公式ダイジェストと全件一致確認済み）は高品質。一方、`launcher.sh` の修正で **新規 Major 回帰 2 件**（二重起動・外部サーバー利用時に稼働中 `llama-server` を殺す `NEW-M1`、`NO_PROXY="*"` グロブ展開で `httpx` をクラッシュさせる `NEW-M2`）と `ulimit -n` の無条件ハード上限変更（`NEW-m7`）が混入したため減点。 |
| **macOS レディネス**（総合） | 3.5 / 10 | **8.0 / 10** | `setsid` 撤廃、bash 3.2 空配列安全性、`lsof -F ptn`、`ps -ww`＋`comm=`、ZIP 実行権限復元、Rosetta 2 検出による arm64 自動選択、Mach-O アドホック `codesign`、Finder 用 `.command` 追加により致命的障壁は解消。`NEW-M1`（`起動する.command` の重複ダブルクリック時にも直撃）・`NEW-M2`・`起動する.command` の隔離属性未解除（`NEW-m6`）・`NEW-m1`・`NEW-m2` の手当てと実機スモーク確認が残る。 |

---

## 3. 初回監査 29 項目 ＋ 事後マイクロ修正 3 件の検証結果一覧

凡例:
- **修正済み:** 指摘された問題が実コード上で完全に解消されている。
- **一部修正:** 主要部分は修正されたが、指摘内のサブ項目または特定条件の抜け・回帰が残っている。
- **未修正:** 実コード上で対処されていない（該当 0 件）。

### 3.1 初回監査指摘（B-1〜B-3, M-1〜M-12, m-1〜m-9, N-1〜N-5）

| ID | 初回重要度 | 判定 | 実コード根拠（`file:line`）と検証コメント |
|---|---|---|---|
| **B-1** | blocker | **修正済み** | `scripts/apply_update.sh:415-434` — `setsid` を廃止し、`"${PY}"` の `subprocess.Popen(["bash", launcher, "--port", bport, "--llama-port", lport], ..., start_new_session=True, close_fds=True, env=env)` で起動。`env["PAPERBRIDGE_RUNTIME_DIR"] = user_data` と `|| fail` も実装済み。 |
| **B-2** | blocker | **修正済み** | `scripts/paperbridge_cli.py:160-174`, `tests/unit/test_posix_port.py:335-343` — `entry.is_usable` プロパティ参照に修正し、`snapshot.active_model_id != entry.registration_id` 時の `registry.select_active_model(entry.registration_id)` を確認。 |
| **B-3** | blocker | **修正済み** | `scripts/apply_update.sh:167-301`（特に `269, 282-290`） — Python 製コピアで `ZipInfo.external_attr >> 16` から `exec_bits = unix_full_mode & 0o111` を抽出し、`0o644 \| exec_bits` を `os.chmod` 後に `os.replace` で適用（UNIX 属性欠落 ZIP への追加防御は `NEW-m4` 参照）。 |
| **M-1** | major | **修正済み** | `backend/models/server_process.py:475-484, 522-530, 596-603, 1283-1290, 1457-1464` — `isinstance(pid, bool)`・`<= 0`・`os.getpid()` の拒否と `LlamaServerSafetyError` 送出、state ファイル PID 読込 2 箇所の厳格化を確認。 |
| **M-2** | major | **修正済み** | `backend/models/server_process.py:425-473` — `/usr/sbin/lsof` フォールバック付きで `lsof -nP -F ptn -iTCP:<port> -sTCP:LISTEN` を解析し、`*` を `IPV4`→`"0.0.0.0"`、`IPV6`→`"::"` に正規化（`host="127.0.0.1"` 時のデュアルスタック IPv6 非対称は `NEW-m1` 参照）。 |
| **M-3** | major | **一部修正** | `backend/models/server_process.py:121-131, 522-594` — Linux の `shlex.join`＋`posix=True`、macOS の `ps -ww -o comm=` / `args=` 分離、権限不足時の `ProcessInfo(pid, name="unknown")` 返却は修正済み。ただし macOS 実機の `ps -ww -o args=` はクォート無しで出力するため、モデルパスに空白があると `_capture_previous_server`（`1105-1131`）のフォールバックが短絡してロールバック不能になる（`NEW-m2` 参照）。 |
| **M-4** | major | **修正済み** | `backend/models/server_process.py:749-759` — 待受 PID 不在確認後に POSIX のみ `sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)` を設定（Windows `SO_EXCLUSIVEADDRUSE` は不変）。 |
| **M-5** | major | **修正済み** | `backend/models/server_process.py:154-179, 796-809` — `_classify_posix_llama_exe()` を新設して `preferred_exe` / `state_exe` / ディレクトリ走査の分類を統一し、`_command_line_is_cpu()` も `ubuntu` / `tools/llama.cpp` 配下の非 `vulkan`・非 `macos` ビルドを CPU と判定。 |
| **M-6** | major | **修正済み** | `scripts/setup_wizard.sh:141-158, 177-185, 212-220, 265-272` — `llama.cpp b12167` 全 6 アセットの固定 SHA-256 を GitHub Releases API の公式 `digest` と照合し **6 件すべて完全一致** を確認。キャッシュ名のバージョン付与、不一致時 `rm -f`、`awk` 完全一致抽出も実装済み。 |
| **M-7** | major | **一部修正** | `scripts/launcher.sh:144-228, 246-306`, `scripts/paperbridge_cli.py:129-138` — トラップ分離（`INT`/`TERM`/`HUP`/`EXIT`＋`CLEANED`）、`raw_args` 事前検証、`PAPERBRIDGE_PORT` 連携、60 秒タイムアウト検知、GPU→CPU 切替待機は修正済み。しかし **サブ項目 4b（`BACKEND_PORT` 競合時の `curl` 誤認）は未解消**（`import backend.api.app` に 5.5 秒かかるため `kill -0` が素通りする）であり、追加された無条件 `stop-llama` と組み合わさって既存 `llama-server` を強制終了する重大回帰を生んでいる（`NEW-M1` 参照）。 |
| **M-8** | major | **修正済み** | `scripts/apply_update.sh:46-52, 105-156, 180-239, 304-324, 365-408` — Python ソケットによる `BACKEND_PORT`・`LLAMA_PORT` 双方の解放待機、`git checkout "${BRANCH}"`＋`git merge --ff-only`、`apply_update.ps1:259-305` と完全一致する `is_protected_relative_path()`、GitHub API からの SHA 補完、`package-lock.json` ハッシュ比較による `npm ci`、`TMP_DIR` の `EXIT` トラップ削除を確認（既存シンボリックリンク解決順は `NEW-m3` 参照）。 |
| **M-9** | major | **修正済み** | `backend/config.py:30-80`, `backend/api/app.py:33, 430`, `scripts/paperbridge_cli.py:33, 278` — `ipaddress.IPv6Address` 検証付きの `sanitize_no_proxy_env()` を定義し、import 時副作用を排して `paperbridge_cli.py:main()` と `create_app()` 先頭に適用（不正ポート等の軽微端ケースは `NEW-N2` 参照）。 |
| **M-10** | major | **修正済み** | `scripts/setup_desktop_shortcut.sh:16-36, 44` — `xdg-user-dir DESKTOP` を最優先参照し、`escape_desktop_exec()` でエスケープを実装（INI 二重解釈の細部は `NEW-N3` 参照）。 |
| **M-11** | major | **修正済み** | `backend/config.py:112-246` — `ipaexm.ttf` / `ipaexg.ttf`、Fedora 向け `Noto*CJKjp-Regular.otf`、可変版 `-VF.otf.ttc`、`STIXTwoMath-Regular.otf`、`Apple Symbols.ttf` を追加し Bold を末尾へ移動。`_search_font()` も単一パス `os.walk`＋NFC 正規化＋`visited_dirs` 重複排除で優先度通りに解決。 |
| **M-12** | major | **修正済み** | `scripts/paperbridge_cli.py:54, 94, 121` — `cmd_active_model`・`cmd_llama_args` で `not reg.is_usable` 時に終了コード 3 を返し、`cmd_launcher_env` で `MODEL_PATH=''` を出力。 |
| **m-1** | minor | **修正済み** | `backend/models/server_process.py:336-401` — `socket.inet_pton`＋`struct.unpack("=I" / "=4I")` でホストエンディアン対応し、`"127.0.0.1"` 時に `::ffff:127.0.0.1` と `::` を追加、`sep`・`ValueError`・`inode != "0"` ガードを実装。 |
| **m-2** | minor | **修正済み** | `backend/models/server_process.py:493-519, 596-613, 710-728` — Linux `/proc/<pid>/stat` および macOS `ps -o state=` で `'Z'`（ゾンビ）を非稼働判定し、`managed.terminate()` タイムアウト後は `force_kill_only=True` で直接 `SIGKILL` へ昇格。 |
| **m-3** | minor | **一部修正** | `backend/models/server_process.py:820-853` — `os.access(..., os.X_OK)` 必須化（`826, 841, 849`）と `darwin` での `shutil.which("llama-server")` 両候補追加（`833-835`）は修正済み。ただしサブ項目 3 の `subdirs = sorted(...)`（`821`）は辞書順昇順のまま未修正であり、更新後に旧ビルドが優先される（`NEW-m5` 参照）。 |
| **m-4** | minor | **修正済み** | `scripts/setup_wizard.sh:35-72, 126-130, 274-296, 320-331` — `--model` 引数個数・サイズ検証、`xz` / `sha256sum` / `shasum` 事前確認、`LLAMA_TMPDIR` トラップ削除、`{ find ... \|\| true; } \| head -n 1`、`cp -Rp`、`font-check` 空/`{}` 警告をすべて確認。 |
| **m-5** | minor | **修正済み** | `scripts/launcher.sh:33-66, 129-138, 247` — `ENV_SCRIPT` 一時変数受けによる失敗検知、ポート引数の個数・1〜65535 数値検証、`curl` 確認、macOS 同一バイナリでの `-ngl 0` フォールバック許可を確認。 |
| **m-6** | minor | **修正済み** | `scripts/apply_update.sh:20-36, 65-122, 332-350` — `require_opt_arg`、`LAST_PERCENT` と `error` 引数の進捗 JSON 反映、Python ソケット版 `port_in_use`、`.paperbridge_version.json` の一時ファイル＋`os.replace` アトミック書込を確認。 |
| **m-7** | minor | **修正済み** | `scripts/paperbridge_cli.py:194-215, 252-258` — 同意プロンプトを `sys.stderr` へ出力し、`EOFError`/空読込は終了コード 4、`KeyboardInterrupt` は `manager.cancel_download(job.download_id)` 呼び出しのうえ終了コード 130 で終了。 |
| **m-8** | minor | **修正済み** | `tests/unit/test_posix_port.py:1-362`, `tests/unit/test_system_updater.py:298-313` — POSIX プロセス管理・`NO_PROXY`・フォント優先度/NFD・`paperbridge_cli.py`・POSIX 分離起動の単体テスト計 9 件が追加され全件通過（macOS `ps` モックのクォート乖離のみ `NEW-m2` 参照）。 |
| **m-9** | minor | **修正済み** | `backend/config.py:87-90, 114-120` — `LOCALAPPDATA` 参照を `if os.name == "nt":` 内に限定し、Windows `_search_font` はフラット検索のみで `None` を返す旧挙動を維持。 |
| **N-1** | nit | **修正済み** | `backend/models/server_process.py:163-164, 693, 1306, 1411-1412`, `tests/unit/test_llama_server_process_manager.py:410-411` — `_llama_binary_label()` と `Metal GPU` / `Vulkan GPU` 出し分けを確認（1355 行目の内部エラー文字列 1 箇所のみ `NEW-N4` 参照）。 |
| **N-2** | nit | **修正済み** | `初回セットアップ.sh:1-11`, `起動する.sh:1-11`, `CPUモードで起動.sh:1-11`, `デスクトップにショートカットを作成.sh:1-11`, `初回セットアップ.command:1-3`, `起動する.command:1-3` — ルート 4 `.sh` の `set -euo pipefail`・シンボリックリンク解決ループ、および macOS Finder 用 `.command` 2 本を確認。 |
| **N-3** | nit | **修正済み** | `scripts/setup_wizard.sh:189-191, 196, 227-229`, `scripts/apply_update.sh:356` — `UV_CACHE_DIR` の `.runtime_tools/uv-cache` 隔離と `${UV_DIR}`・`${NODE_DIR}` への `xattr -dr com.apple.quarantine` 追加を確認。 |
| **N-4** | nit | **一部修正** | `scripts/launcher.sh:71-121` — 既存 `NO_PROXY` 保持とループバック追記は実装されたが、78 行目の未クォート展開により `NO_PROXY="*"` でグロブ展開→`httpx.InvalidURL` クラッシュを起こす重大回帰が発生（`NEW-M2` 参照）。 |
| **N-5** | nit | **修正済み** | `tests/unit/test_system_updater.py:320-321` — `expected = "apply_update.ps1" if os.name == "nt" else "apply_update.sh"` を `re.escape` で厳密検証。 |

### 3.2 監督者による事後マイクロ修正 3 件の検証

| # | 項目 | 判定 | 実コード根拠（`file:line`）と検証コメント |
|---|---|---|---|
| **S-1** | Apple Silicon 上の Rosetta 2 ターミナル検出と arm64 ビルド選択 | **適切** | `scripts/setup_wizard.sh:89-94` — `PLATFORM="darwin"` かつ `ARCH="x64"` 時に `sysctl -n sysctl.proc_translated 2>/dev/null \|\| echo 0` が `"1"` なら `ARCH="arm64"` へ切り替える。取得される `uv`・Python・Node・`llama-server` はいずれも単一アーキテクチャの arm64 Mach-O バイナリであるため、親シェルが Rosetta (`x86_64`) でも `execve` 時に XNU カーネルがネイティブ arm64 プロセスとして起動し Metal が有効になる（最小 `PATH` 環境向けに `/usr/sbin/sysctl` フォールバックを添えればなお良い）。 |
| **S-2** | macOS での `llama.cpp` Mach-O ファイルに対するアドホック `codesign` | **適切** | `scripts/setup_wizard.sh:284-293` — `xattr -dr com.apple.quarantine` の直後に `find "${dest}" -type f \( -name "*.dylib" -o -name "llama-*" \) -print0` を `while IFS= read -r -d ''` で最後まで読み切って `codesign --force --sign -` を実行。`-type f` により `cp -Rp` で保持された `.dylib` シンボリックリンクを壊さず、`pipefail` 下での `SIGPIPE` や空白パス破綻も起きない。 |
| **S-3** | `scripts/launcher.sh` 冒頭での `ulimit -n 4096` 引き上げ | **要改善（軽微）** | `scripts/launcher.sh:14` — macOS GUI 起動シェルの `256` 制限対策として有効だが、`-S` 無し・現在値未確認で `ulimit -n 4096` を呼ぶため、上限が `65536` / `1048576` の Linux 環境ではソフト・ハード両上限を不可逆に `4096` へ引き下げ、ハード上限 `< 4096` の環境では失敗して `256` のまま残る（詳細は `NEW-m7` 参照）。 |

---

## 4. 新規検出事項・回帰不具合一覧（敵対的監査）

集計: **Blocker 0 件 / Major 2 件 / Minor 7 件 / Nit 4 件（計 13 件）**

---

### Major（リリース前に修正必須の重大回帰）

#### NEW-M1. `scripts/launcher.sh` の無条件 `stop-llama` と起動前ポート未確認により、二重起動・ポート競合・外部 `llama-server` 再利用時に稼働中の `llama-server` を強制終了する
- **重要度:** `major`（回帰・プロセス安全性・データ保護）
- **箇所:** `scripts/launcher.sh:149-162, 231-233, 272-299`（関連: `scripts/paperbridge_cli.py:129-138`, `backend/models/server_process.py:1435-1486`）
- **問題:**
  M-7 修正で `cleanup()` に `paperbridge_cli.py stop-llama --port "${LLAMA_PORT}"` が無条件追加された一方、起動前の `BACKEND_PORT` 占有チェックと `llama-server` 所有権管理が無い。これにより以下 2 つの破壊的シナリオが確実に発生する:
  1. **二重起動（アイコン再クリック等）による稼働中サーバーの道連れ強制終了:**
     既にインスタンス 1 が起動中（翻訳ジョブ実行中を含む）の状態で、ユーザーが誤って `起動する.sh` / `.desktop` / `起動する.command` をもう一度実行したとする:
     - インスタンス 2 は 231 行目 `if llama_healthy; then` でインスタンス 1 の `llama-server` を「再利用」と判定し、278 行目で `uvicorn` をバックグラウンド起動する。
     - 本環境での実測上、`import backend.api.app` だけで **約 5.5 秒（5483.5 ms）** を要するため、`uvicorn` が `bind(127.0.0.1, 8080)` に到達するより遥かに前の **起動 0.01 秒時点** で 291–295 行目の `curl "http://127.0.0.1:8080/"`（インスタンス 1 が 200 応答）と `kill -0 "${BACKEND_PID}"`（まだ import 中で生存）が両方真となり、`BACKEND_READY=1` と誤判定してブラウザを開き `wait "${BACKEND_PID}"` に入る（初回監査 M-7 サブ項目 4b も未解消）。
     - 約 5.5 秒後にインスタンス 2 の `uvicorn` が `Address already in use` で異常終了（exit 1）すると、`trap cleanup EXIT` が発火して `stop-llama --port 8000` を実行する。`LlamaServerProcessManager.stop_running_server()` は翻訳ジョブ実行中か否かを検査しないため、**インスタンス 1 で翻訳実行中の `llama-server` を `SIGTERM`/`SIGKILL` で強制終了してしまう**。
  2. **外部起動済み `llama-server` の誤停止:**
     231 行目でユーザーが別ターミナルから手動起動していた `llama-server` を再利用した場合も、`launcher.sh` 終了時に `stop-llama` がその外部プロセスを停止してしまう（`docs/SETUP_POSIX.md:233` の仕様記述とも矛盾）。また自己アップデート開始直後（`.update_in_progress` 存在時）にも旧 `launcher.sh` の `cleanup()` が並行して `stop-llama` を走らせる。
- **修正案:**
  1. `trap` 設定および `llama-server` 起動より前に `BACKEND_PORT` が既に待受中かを検査し、待受中であれば（必要ならブラウザを開くのみで）`stop-llama` を一切呼ばずに終了する。
  2. `LLAMA_OWNED=0` を導入し、`launcher.sh` 自身が `start_llama` を呼ぶ経路でのみ `LLAMA_OWNED=1` に設定する。`cleanup()` 内の `stop-llama` 実行条件を `[ "${LLAMA_OWNED}" -eq 1 ] && [ ! -f "${RUNTIME_DIR}/.update_in_progress" ]` に限定する。

---

#### NEW-M2. `scripts/launcher.sh` の `normalize_no_proxy()` が未クォート展開により `NO_PROXY="*"` 等のグロブ文字をファイル名へ展開し、`httpx.InvalidURL` クラッシュを引き起こす
- **重要度:** `major`（回帰・起動および通信不能）
- **箇所:** `scripts/launcher.sh:77-78, 120-121`
- **問題:**
  N-4 修正で追加された `normalize_no_proxy()` は、18 行目で `cd "${PROJECT_ROOT}"` した状態かつ `set -f`（`noglob`）無効のまま、78 行目で `IFS=','; for item in ${raw}; do` と未クォート展開を行っている。
  - ローカル・閉域・コンテナ環境で広く使われる `NO_PROXY="*"`（または `no_proxy="*"`）が設定されていると、`*` がプロジェクトルート直下の全ファイル名（`CONTRIBUTING.md,COPYRIGHT.md,CPUモードで起動.bat,CPUモードで起動.sh,...`）へパス名展開されて `NO_PROXY` に設定される。
  - 実機検証の結果、`backend/config.py:sanitize_no_proxy_env()` は `CPUモードで起動.bat` を通常ホスト名として通過させ、直後の `httpx.Client()` 初期化時に **`httpx.InvalidURL: Invalid IDNA hostname: '*CPUモードで起動.bat'`** が送出されてクラッシュすることを確認した（推論ヘルスチェック・モデル切替・モデルダウンロード・更新確認がすべて失敗する）。また `[::1]` もシェルの文字クラスパターン `[...]` であるため、カレントディレクトリに `1` や `:` という名前の 1 文字ファイルが存在するとファイル名へ化ける。
- **修正案:**
  `normalize_no_proxy()` 内でパス名展開を抑止する（bash 3.2 互換）:
  ```bash
  local restore_noglob=0
  case "$-" in *f*) ;; *) set -f; restore_noglob=1 ;; esac
  IFS=','
  for item in ${raw}; do
    ...
  done
  IFS="${old_ifs}"
  [ "${restore_noglob}" -eq 1 ] && set +f
  ```
  （またはシェル側の独自パースをやめ、`.venv` 確認後に Python の `sanitize_no_proxy_env()`＋ループバック追記で一括正規化する。）

---

### Minor（改善が望ましい問題・一部修正の残件）

#### NEW-m1. macOS の `_listening_pids_from_lsof` が `host="127.0.0.1"` 時にデュアルスタック IPv6 ワイルドカード待受（`tIPv6` + `n*:port`）を検出できない
- **重要度:** `minor`（macOS プロセス検出・Linux との非対称）
- **箇所:** `backend/models/server_process.py:460-472`（対比: `360-363`, `backend/diagnostics.py:132-141`）
- **問題:**
  実機 `lsof -nP -F ptn` で確認した通り、`AF_INET6` デュアルスタック待受（`[::]:8000`、macOS 既定の `net.inet6.ip6.v6only=0`）は `tIPv6` と `n*:8000` を出力し、461–462 行目で `addr = "::"` に変換される。しかし既定 `host="127.0.0.1"` に対する `_allowed_listen_addresses_for_host("127.0.0.1")` は `{"127.0.0.1", "0.0.0.0", "::ffff:127.0.0.1"}` のみで `"::"` を含まない（Linux 側 `_proc_net_hex_addrs` の 360–363 行目は `"127.0.0.1"` 時に明示的に `"::"` を追加しているが、`_listening_pids_from_lsof` には同等の処理が無い）。結果として macOS では Node.js / Go / Python 等が既定で張る `[::]:8000` 外部プロセスや `--host ::` 指定の `llama-server` を見落とす。
- **修正案:**
  `_listening_pids_from_lsof` で `effective_addrs = set(allowed_addrs)` とし、`"127.0.0.1" in effective_addrs` の場合は `effective_addrs.add("::")` を追加してから照合する。

---

#### NEW-m2.（M-3 残件）macOS BSD `ps -ww -o args=` の非クォート出力により、空白入りモデルパスで `_capture_previous_server` がフォールバックせずロールバック不能になる
- **重要度:** `minor`（macOS モデル切替ロールバック・テストモック乖離）
- **箇所:** `backend/models/server_process.py:567-576, 1105-1131`, `tests/unit/test_posix_port.py:223-225`
- **問題:**
  `tests/unit/test_posix_port.py:223-224` のモックは `--model '/Users/alice/My Models/plamo.gguf'` とシングルクォート付き文字列を返しているが、実際の macOS（BSD `ps`）の `ps -ww -o args=` はクォートを付与せず `--model /Users/alice/My Models/plamo.gguf --port 8000` と空白連結で出力する。
  この出力に対し `_extract_model_path_from_command_line` は非空の断片 `"/Users/alice/My"` を返すため、`_capture_previous_server` の 1107 行目・1120 行目（`if not prev_model_str:`）が偽となり、せっかく用意されている `check_health()`（HTTP API 経由の完全パス）および `llama_server_state.json` へのフォールバックが両方スキップされ、1130 行目の `if not prev_path.is_file(): return None` でロールバック仕様が失われる。
- **修正案:**
  `backend/models/server_process.py:1105` 直後に `if prev_model_str and not Path(prev_model_str).is_file(): prev_model_str = None` を挿入し、実在しない断片パスの場合は `check_health()` / `state` フォールバックへ進むようにする。併せて `test_posix_port.py:223-224` のモックから実機に存在しないシングルクォートを除去する。

---

#### NEW-m3. `scripts/apply_update.sh` の Python ZIP コピアが既存シンボリックリンクを `.resolve()` してから置換するため、保護対象ファイルを間接上書きし得る
- **重要度:** `minor`（アップデーター安全性）
- **箇所:** `scripts/apply_update.sh:272-290`
- **問題:**
  ZIP アーカイブ内のシンボリックリンクエントリは 270 行目でスキップしているが、`project_root` 側に既存のシンボリックリンク（例: 非保護パス `config_link` → `project_root/.env`）が存在する場合、272 行目の `is_protected_relative_path(rel)` はリンク名 `"config_link"` に対して `False` を返し、続く 275 行目の `dest = (project_root / rel).resolve()` がリンク先の `project_root/.env` へ解決する。リンク先も `project_root` 配下であるため 277 行目の `dest.relative_to(project_root)` を通過し、290 行目の `os.replace(tmp_name, dest)` が保護対象である `.env` 本体を上書きしてしまう。また `dest` に同名ディレクトリが存在する場合は `IsADirectoryError` で中断する。
- **修正案:**
  親ディレクトリのみ `parent_resolved = (project_root / rel).parent.resolve()` で `parent_resolved.relative_to(project_root)` を検証し、書き込み先は最終要素を `resolve()` しない `dest = parent_resolved / Path(rel).name` とする（既存がシンボリックリンクならリンク自体が通常ファイルへアトミック置換され、リンク先は保護される）。さらに `dest.is_dir() and not dest.is_symlink()` のガードも入れる。

---

#### NEW-m4. `.gitattributes` に `*.sh` / `*.command` の `eol=lf` 指定が無く、`apply_update.sh` も ZIP の UNIX 属性欠落時に `launcher.sh` 以外の実行権限を補完しない
- **重要度:** `minor`（クロスプラットフォーム配布・更新耐性）
- **箇所:** `.gitattributes:1-4`, `scripts/apply_update.sh:282-283, 413`
- **問題:**
  1. `.gitattributes` は `*.bat` / `*.cmd` / `*.ps1` / `*.vbs` の `eol=crlf` のみを定義しており、`*.sh` と `*.command` の `eol=lf` 指定が無い。Windows 上（`core.autocrlf=true`）でのチェックアウト物を WSL 共有領域や再圧縮 ZIP 経由で Linux / macOS へ持ち込むと CRLF が混入し、`#!/usr/bin/env bash\r` で全スクリプトが起動不能になる。
  2. Windows 開発環境から将来 `.sh` や `.command` が `100644` モードでコミットされた場合（または UNIX `external_attr` を持たない ZIP の場合）、`apply_update.sh:282` の `unix_full_mode & 0o111` が `0` となり、413 行目で個別に `chmod +x` している `scripts/launcher.sh` 以外の全スクリプト（`起動する.sh`, `起動する.command`, `初回セットアップ.sh`, `scripts/apply_update.sh`, `scripts/setup_wizard.sh` 等）から実行権限が落ちる。
- **修正案:**
  - `.gitattributes` に `*.sh text eol=lf` と `*.command text eol=lf` を追加する。
  - `apply_update.sh` の ZIP コピアで `if rel.endswith((".sh", ".command")): exec_bits |= 0o111` とし、413 行目の `chmod +x` もルート `*.sh`・`*.command` および `scripts/*.sh` 全体へ適用する（git 更新モードで `100644` コミットが混入した場合も救済できる）。

---

#### NEW-m5.（m-3 残件）`_resolve_server_executables_posix` がサブディレクトリを辞書順昇順で先頭選択するため、将来の `llama.cpp` 更新後も古いビルドを使い続ける
- **重要度:** `minor`（プロセス管理・更新後互換性）
- **箇所:** `backend/models/server_process.py:821, 837-852`
- **問題:**
  `tools/` は自己アップデート時の保護ディレクトリであるため、将来 `LLAMA_BUILD` が `b12167` から `b12500` 等に更新されて新しいディレクトリが展開されても、既存の `b12167-*` ディレクトリは残存する。821 行目 `subdirs = sorted(d for d in base.iterdir() if d.is_dir())` は昇順ソートであり、837・845 行目の `next(...)` は先頭要素を選ぶため、`'b12167-...' < 'b12500-...'` となって常に古いビルドが選択され続ける（また Rosetta 切替前後で `b12167-macos-arm64` と `b12167-macos-x64` が共存し得る環境でのアーキテクチャ優先付けも無い）。
- **修正案:**
  ディレクトリ名中の数値トークンによる自然順**降順**（新しいビルド番号優先）かつ現在の `platform.machine()` に合致するアーキテクチャ優先のキー関数でソートする。

---

#### NEW-m6. macOS で ZIP 導入後に `初回セットアップ.command` を実行しても `起動する.command` の `com.apple.quarantine` が残存し、起動時に再度 Gatekeeper でブロックされる
- **重要度:** `minor`（macOS UX・初回起動導線）
- **箇所:** `scripts/setup_wizard.sh:189-191, 227-229, 284`, `起動する.command:1-3`（参照: `docs/SETUP_POSIX.md:18-23`）
- **問題:**
  ブラウザでリポジトリ ZIP を取得した macOS ユーザーは、手順 2 で `初回セットアップ.command` に対して一度 Gatekeeper 許可操作を行う。しかし `setup_wizard.sh` が `xattr -dr com.apple.quarantine` を実行するのは `.runtime_tools/` と `tools/llama.cpp/` のみであるため、手順 3 で `起動する.command` をダブルクリックした際に再度 Gatekeeper ブロックが発生する（特に macOS Sequoia 15 以降では右クリック「開く」だけでは開けず、システム設定画面での許可操作がもう一度必要になる）。
- **修正案:**
  `setup_wizard.sh` の `darwin` 分岐（または完了直前）で、プロジェクトルートの `*.command`・`*.sh` および `scripts/*.sh` に対しても `xattr -d com.apple.quarantine ... 2>/dev/null || true` を実行する。

---

#### NEW-m7.（事後マイクロ修正 S-3）`scripts/launcher.sh:14` の `ulimit -n 4096` が高上限 Linux 環境でソフト・ハード両上限を 4096 に引き下げ、低ハード上限環境では機能しない
- **重要度:** `minor`（シェルスクリプト堅牢性）
- **箇所:** `scripts/launcher.sh:14`
- **問題:**
  bash の `ulimit -n 4096` は `-S` を省略するとソフトリミットとハードリミットの**両方**を設定する（実機サブシェル検証済み）。そのため、既定で `nofile` が `65536` や `1048576` に設定されている一般的な Linux 環境では上限を `4096` へ不可逆に引き下げてしまい、逆にハードリミットが `2048` 等の制約環境ではコマンド自体がエラーとなってソフトリミット `256` が一切引き上がらない。
- **修正案:**
  現在ソフト上限が数値かつ `4096` 未満のときのみ、ハード上限を上限としてソフト上限（`-Sn`）のみを引き上げる:
  ```bash
  _cur_fd="$(ulimit -Sn 2>/dev/null || echo 4096)"
  case "${_cur_fd}" in
    ""|*[!0-9]*) ;;
    *)
      if [ "${_cur_fd}" -lt 4096 ]; then
        ulimit -Sn 4096 2>/dev/null || ulimit -Sn "$(ulimit -Hn 2>/dev/null)" 2>/dev/null || true
      fi
      ;;
  esac
  ```

---

### Nit（軽微な改善・仕上げ）

#### NEW-N1. `AppConfig()` 初期化ごとに `_search_font()` がフォントツリー全体を未キャッシュで 3 回走査する
- **重要度:** `nit`（初期化性能）
- **箇所:** `backend/config.py:125-145, 321-327`
- **問題:**
  `AppConfig()` 生成のたびに `serif`・`sans`・`math` で 3 回 `os.walk` が走るため、本環境実測で `AppConfig()` 1 回の生成に **527.9 ms** を要している。
- **修正案:**
  対象ディレクトリ群を引数とする `@functools.lru_cache(maxsize=4)` 関数で `{nfc_name: Path}` マップ構築をキャッシュする（初回約 175 ms、2 回目以降 < 0.1 ms に短縮可能）。

#### NEW-N2. `sanitize_no_proxy_env()` で不正ポート・ポート＋CIDR 付き角括弧 IPv6（`[::1]:abc`, `[::1]:8000/128`）が除去されず `httpx.InvalidURL` となる
- **重要度:** `nit`（境界入力防御）
- **箇所:** `backend/config.py:52-76`
- **問題:**
  実機検証で `NO_PROXY="[::1]:abc"` および `NO_PROXY="[::1]:8000/128"` が `sanitize_no_proxy_env()` を素通りし、`httpx.Client()` で `InvalidURL` となることを確認した。
- **修正案:**
  76 行目の `cleaned.append(entry)` の直前に `if entry.startswith("["): continue` を置き、正規の `[ipv6]` / `[ipv6]:port` 以外の角括弧始まりエントリをすべて安全側で除外する。

#### NEW-N3. `scripts/setup_desktop_shortcut.sh` の `Exec` エスケープが freedesktop 仕様の 2 段階アンエスケープに対して 1 段階分のみ
- **重要度:** `nit`
- **箇所:** `scripts/setup_desktop_shortcut.sh:25-33, 44`
- **問題:**
  Desktop Entry 仕様では INI `string` 層のバックスラッシュ展開後に `Exec` の引用符展開が行われるため、パス自体に `$`・`` ` ``・`"`・`\` を含む極端なケースではバックスラッシュが 1 段階消費される（通常の日本語・空白・`%` を含むパスは現状で正常動作）。
- **修正案:**
  `Exec` ダブルクォート内向けにエスケープ後の `\` をもう 1 段階二重化するか、シングルクォート不要な引数構成を維持する。

#### NEW-N4. macOS での内部エラー文字列 `"Vulkan起動失敗:"` の残存と `docs/SETUP_POSIX.md` の旧仕様記述
- **重要度:** `nit`（文言・ドキュメント同期）
- **箇所:** `backend/models/server_process.py:1355`, `docs/SETUP_POSIX.md:213, 303-304, 341, 446-450`
- **問題:**
  1. `server_process.py:1355` の GPU 起動失敗ログ連結部のみ `f"Vulkan起動失敗: {exc}"` がハードコードされている（macOS では Metal）。
  2. `docs/SETUP_POSIX.md`（修正ログ上は意図的に未改変）に、修正前の仕様記述（213 行: macOS は自動 `-ngl 0` フォールバックしない旨、303–304 行: `IPAexMincho.ttf` 等の旧フォント表、341 行: macOS `setsid` 不在の注意書き、446–450 行: `NO_PROXY` 上書き記述）が残っている。
- **修正案:**
  `gpu_label` を 1340 行目より前に定義して `f"{gpu_label}起動失敗: {exc}"` とし、リリース前に `docs/SETUP_POSIX.md` の該当 4 箇所を現行実装へ同期する。

---

## 5. テストおよび構文検査の再実行結果

### 5.1 ユニットテスト（`pytest`）

実行コマンド:
```bash
.venv/bin/python -m pytest \
  tests/unit/test_llama_server_process_manager.py \
  tests/unit/test_system_updater.py \
  tests/unit/test_posix_port.py \
  -q --basetemp="$HOME/.pytest-tmp"
```

実行結果:
- **終了コード:** `0`
- **サマリー:** **`20 passed, 1 skipped, 1 warning in 13.10s`**
  - `tests/unit/test_llama_server_process_manager.py`: 5 passed
  - `tests/unit/test_system_updater.py`: 7 passed, 1 skipped（`test_default_spawn_detached_executes_powershell_script_on_windows` のみ Windows 専用 skip）
  - `tests/unit/test_posix_port.py`: 8 passed
  - 警告 1 件は外部ライブラリ `fastapi/testclient.py` の `StarletteDeprecationWarning` のみ。

### 5.2 シェルスクリプト構文検査（`bash -n`）

`scripts/*.sh` 4 本、プロジェクトルート `*.sh` 4 本、および `*.command` 2 本の計 10 本すべてに対して `bash -n` を実行し、**全件終了コード `0`（構文エラーなし）** を確認した:

- `scripts/apply_update.sh` — OK
- `scripts/launcher.sh` — OK
- `scripts/setup_desktop_shortcut.sh` — OK
- `scripts/setup_wizard.sh` — OK
- `CPUモードで起動.sh` — OK
- `デスクトップにショートカットを作成.sh` — OK
- `初回セットアップ.sh` — OK
- `起動する.sh` — OK
- `初回セットアップ.command` — OK
- `起動する.command` — OK

### 5.3 再監査で追加実施した読み取り専用の実証検証

1. **GitHub Releases API ダイジェスト照合:** `ggml-org/llama.cpp` タグ `b12167` の全 6 アセットの公式 `sha256` ダイジェストを取得し、`scripts/setup_wizard.sh:141-158` のピン留め値と **6 / 6 件完全一致** することを確認。
2. **`normalize_no_proxy '*'` 実機再現:** `scripts/launcher.sh:71-118` に `'*'` を渡すと `CPUモードで起動.bat` 等へグロブ展開され、`sanitize_no_proxy_env()` 通過後の `httpx.Client()` が `httpx.InvalidURL: Invalid IDNA hostname: '*CPUモードで起動.bat'` でクラッシュすることを実証（`NEW-M2`）。
3. **バックエンド import 所要時間と `lsof -F ptn` 出力の実機計測:** `import backend.api.app` が 5483.5 ms（うち `AppConfig()` が 527.9 ms）を要するため、`launcher.sh:291-295` の `curl`＋`kill -0` が別プロセス待受ポートに対して確実に誤陽性となること、およびデュアルスタック `[::]` ソケットに対する `lsof -nP -F ptn` 出力が `tIPv6` + `n*:<port>` となることを実機で確認（`NEW-M1`, `NEW-m1`）。
4. **`ulimit -n` 挙動確認:** bash サブシェルにて `-S` 無しの `ulimit -n` がソフト・ハード両上限を不可逆に引き下げることを確認（`NEW-m7`）。
