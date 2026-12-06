# PaperBridge Local — POSIX（Linux / macOS）移植 監査指摘 修正ログ

- **対象監査レポート:** `docs/POSIX_PORT_AUDIT.md`（Blocker 3 件 / Major 12 件 / Minor 9 件 / Nit 5 件・計 29 件）
- **対応方針:** 全 29 件を修正し、Windows（`os.name == "nt"`）側の既存動作は維持。`docs/POSIX_PORT_AUDIT.md`・`docs/SETUP_POSIX.md`・`frontend/` は未改変。

---

## 1. Blocker（B-1 〜 B-3）

### B-1. `scripts/apply_update.sh` の macOS 非対応 `setsid` 再起動とパラメータ未引継ぎ
- **対象:** `scripts/apply_update.sh:415-434`
- **変更前:** `setsid nohup bash "${PROJECT_ROOT}/scripts/launcher.sh" >>"${LOG_DIR}/relaunch.log" 2>&1 < /dev/null &` で再起動し、ポートやデータディレクトリを引数・環境変数として渡していなかった。
- **問題:** macOS には `setsid` が存在せずバックグラウンド内で終了コード 127 となるが失敗が検知されず完了扱いになる。またカスタム `--backend-port` / `--llama-port` / `--user-data-dir` が引き継がれない。
- **修正内容:** 解決済みの `"${PY}"` を用いた Python `subprocess.Popen(..., start_new_session=True, close_fds=True)` 起動へ置換し、`--port "${BACKEND_PORT}" --llama-port "${LLAMA_PORT}"` および `PAPERBRIDGE_RUNTIME_DIR="${USER_DATA_DIR}"` を渡すように変更。起動自体が失敗した場合は `|| fail "アプリの再起動に失敗しました。"` で明示的に失敗記録する。
- **理由:** Linux / macOS の双方で標準動作するセッション分離起動を担保し、カスタムポート・カスタムランタイムディレクトリ構成を維持したまま確実に再起動するため。

### B-2. `scripts/paperbridge_cli.py` の `entry.is_usable()` 呼び出しクラッシュと非アクティブ未切替
- **対象:** `scripts/paperbridge_cli.py:160-174`
- **変更前:** `if entry.catalog_model_id == cat.model_id and entry.is_usable():` として `@property` をメソッド呼び出しし、アクティブ切替も行わず `already_registered` を返していた。
- **問題:** 既存登録済みモデルに対して `download-model` を実行すると `TypeError: 'bool' object is not callable` で必ずクラッシュし、非アクティブのまま返すと `launcher.sh` の復旧フローが失敗する。
- **修正内容:** `entry.is_usable` に修正し、`snapshot.active_model_id != entry.registration_id` の場合は `registry.select_active_model(entry.registration_id)` を呼んでから `already_registered` JSON を返すようにした。
- **理由:** `RegisteredModel.is_usable` の定義と整合させ、既登録モデルの再選択・自動復旧を安全に完了させるため。

### B-3. `scripts/apply_update.sh` の ZIP 自己アップデート時における実行権限（`+x`）消失
- **対象:** `scripts/apply_update.sh:164-301`
- **変更前:** `zipfile.ZipFile.extractall()` で展開後に `tar -cf - | tar -xf -` で上書きコピーし、末尾で `scripts/launcher.sh` のみに `chmod +x` を適用していた。
- **問題:** `zipfile.extractall()` は POSIX の実行ビットを復元しないため、ルート 4 本の `.sh` や `scripts/*.sh`、`paperbridge_cli.py` の実行権限がすべて失われ、更新後に `.desktop` ショートカットや `./起動する.sh` が起動不能になる。
- **修正内容:** `tar` パイプを廃止し、Python 製の ZIP 展開・上書きコピアへ全面置換。各 `ZipInfo.external_attr >> 16` から実行ビット（`& 0o111`）のみを取り出し、実行ビットがあるファイルは `0o644 | exec_bits`（上限 `0o755`）、それ以外は `0o644` として一時ファイル経由でアトミック置換するようにした（シンボリックリンクおよび zip-slip パスも拒否）。
- **理由:** ZIP に記録されていた実行権限を他パーミッションを広げずに安全に復元しつつ、保護対象ファイル判定（M-8）と 1 箇所で一貫処理するため。

---

## 2. Major（M-1 〜 M-12）

### M-1. POSIX `os.kill` および state PID 読込の `pid <= 0` / `bool` / 自プロセス保護
- **対象:** `backend/models/server_process.py:475-485, 522-530, 596-604, 1282-1290, 1456-1464`
- **変更前:** `_is_pid_running_posix`・`_terminate_pid_posix` が `pid` の値域や `bool`・自プロセス PID を検査せず `os.kill` を呼び出し、state ファイルの PID 検証も `isinstance(state.get("pid"), int)` のみだった。
- **問題:** POSIX の `kill(0, sig)` / `kill(-1, sig)` はプロセスグループ全体や全プロセスへシグナルを送出する危険があり、`isinstance(True, int)` も通過する。
- **修正内容:** `_is_pid_running_posix` と `_inspect_process_posix` で `bool` や `<= 0` を即 `False`/`None` 返却とし、`_terminate_pid_posix` 先頭で `bool`・`<= 0`・`os.getpid()` に対して `LlamaServerSafetyError` を送出。state ファイル読込 2 箇所も `isinstance(raw_state_pid, int) and not isinstance(raw_state_pid, bool) and raw_state_pid > 0` へ厳格化した。
- **理由:** 誤データや破損 state ファイルによって自プロセスやユーザー空間全体へシグナルが誤送出される事故を構造的に防ぐため。

### M-2. `_listening_pids_from_lsof` の機械可読出力化とワイルドカード待受（`*:port`）対応
- **対象:** `backend/models/server_process.py:425-473`
- **変更前:** `lsof -nP -iTCP:<port> -sTCP:LISTEN` の人間向け出力を `parts[8]` 決め打ちで解析し、`*:8000` を `allowed_addrs` と照合できず取りこぼしていた。
- **問題:** macOS の `0.0.0.0` / `::` 待受を検出できず、空白入りコマンド名や `/usr/sbin` が `PATH` 外の環境でも失敗する。
- **修正内容:** バイナリ解決を `shutil.which("lsof") or ("/usr/sbin/lsof" if Path("/usr/sbin/lsof").is_file() else "lsof")` とし、`lsof -nP -F ptn -iTCP:<port> -sTCP:LISTEN` の機械可読出力を `p`/`t`/`n` 行単位で解析。`addr == "*"` は `tIPv4` なら `"0.0.0.0"`、`tIPv6` なら `"::"` へ正規化してから `allowed_addrs` と照合する。
- **理由:** macOS 環境でのワイルドカード待受検出と列ずれ耐性・非対話環境での実行性を確立するため。

### M-3. `_inspect_process_posix` の macOS `ps` 切り詰め・空白パス・Linux `cmdline` 空白破壊・権限不足フォールバック修正
- **対象:** `backend/models/server_process.py:121-130, 522-594`
- **変更前:** Linux は `" ".join(tokens)` でクォートなし連結、macOS は `ps -p <pid> -o command=`（80 桁制限＋空白分割）、メタデータ取得不能時に `None` を返していた。`_tokenize_command_line` も常に `posix=False` だった。
- **問題:** 空白入りモデルパスや macOS 長大コマンドラインで引数抽出やプロセス名照合が壊れ、他ユーザープロセス等で `None` を返すと安全チェックが素通りする。
- **修正内容:**
  - Linux は `Path("/proc").is_dir()` で分岐し `shlex.join(tokens)` を採用。`_tokenize_command_line` は POSIX 時に `posix=True` を使用（Windows は `posix=False` を維持）。
  - macOS は `ps -ww -p <pid> -o comm=` で実行ファイルパス、`ps -ww -p <pid> -o args=` で無制限幅コマンドラインを別々に取得。
  - 生存確認済み PID で `cmd_line`・`exe_path` とも取得不能な場合は Windows 側と同様に `ProcessInfo(pid=target, name="unknown")` を返すようにした。
- **理由:** 空白入りインストールパス・モデルパスの正確な復元と、権限不足プロセスに対するフェイルセーフ保護を実現するため。

### M-4. POSIX `_can_bind_port` の `SO_REUSEADDR` 設定
- **対象:** `backend/models/server_process.py:748-767`
- **変更前:** Windows の `SO_EXCLUSIVEADDRUSE` のみ設定し、POSIX ではソケットオプション無設定で `bind()` していた。
- **問題:** `llama-server` 終了直後にソケットが `TIME_WAIT` で残ると `bind()` が `EADDRINUSE` となり、ポート解放待ちがタイムアウト失敗する。
- **修正内容:** `elif os.name != "nt": sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)` を追加（Windows 分岐は不変）。
- **理由:** POSIX では `SO_REUSEADDR` により `TIME_WAIT` のみの残存で不要な失敗を避けつつ、実 `LISTEN` 競合は引き続き検知できるため。

### M-5. POSIX 実行ファイル分類と `_command_line_is_cpu` の統一
- **対象:** `backend/models/server_process.py:154-179, 781-843`
- **変更前:** `_resolve_server_executables_posix` で `preferred_exe`/`state_exe` のみ `"cpu"` の有無で振り分けていたため、`b12167-ubuntu-x64` が `vulkan_candidates` に誤分類されていた。`_command_line_is_cpu` も `b12167-ubuntu-x64` を CPU と判定できなかった。
- **問題:** Linux CPU ビルド稼働中のモデル切替で CPU 専用バイナリが Vulkan GPU 候補として誤選択される。
- **修正内容:** 親ディレクトリ名で `"vulkan"` → GPU、`"macos"` → 両方、その他 → CPU とする共通ヘルパー `_classify_posix_llama_exe()` を導入し、`preferred_exe`/`state_exe` とディレクトリ走査の双方へ適用。`_command_line_is_cpu` も POSIX の `"vulkan"`・`"macos"` を含まない `ubuntu` / `tools/llama.cpp/` 配下ビルドを CPU と判定するようにした。
- **理由:** `setup_wizard.sh` が配置するディレクトリ命名規約とプロセス管理の分類ルールを完全に一致させるため。

### M-6. `scripts/setup_wizard.sh` の `llama.cpp b12167` SHA-256 固定検証とバージョン付きキャッシュ管理
- **対象:** `scripts/setup_wizard.sh:132-230, 250-285`
- **変更前:** `install_llama` にチェックサム検証がなく、`uv`・`SHASUMS256.txt` のキャッシュ名にバージョンが含まれず、不一致時に破損キャッシュを削除せず終了していた。Node の `SHASUMS256.txt` 解析も `grep | awk` だった。
- **問題:** 改ざん・破損した `llama.cpp` バイナリを無検証で実行するリスクがあり、破損キャッシュやバージョン更新時に再実行しても復旧できない。
- **修正内容:**
  - `llama.cpp b12167` 全 6 アセットの検証済み SHA-256 を `llama_expected_sha256()` にピン留めし、`install_llama` で検証・不一致時は tarball を削除して `die`。
  - キャッシュファイル名を `uv-${UV_VERSION}-${UV_TRIPLE}.tar.gz` および `SHASUMS256-${NODE_VERSION}.txt` にバージョン付与し、チェックサム不一致時は破損キャッシュを `rm -f` してから `die`。
  - Node のチェックサム抽出を `awk -v f="${NODE_ASSET}" '$2 == f {print $1; exit}'` へ変更。
- **理由:** サプライチェーン検証を Windows 版と同等水準へ引き上げ、キャッシュ破損やバージョン更新に対する再実行耐性を確保するため。

### M-7. `scripts/launcher.sh` のトラップ分離・`stop-llama` 連携・`llama-args` 安全取得・`PAPERBRIDGE_PORT` 連携・起動タイムアウト検知
- **対象:** `scripts/launcher.sh:140-298`, `scripts/paperbridge_cli.py:129-138`
- **変更前:** `trap cleanup EXIT INT TERM` で `cleanup` が `exit` せず、`Ctrl+C` で CPU フォールバックへ暴走。`llama-args` を `< <(...)` で読んで失敗握り潰し＆bash 3.2 空配列クラッシュの恐れがあった。また古い `LLAMA_PID` 直接 kill・`PAPERBRIDGE_PORT` 未連携・バックエンド 60 秒タイムアウト無視・GPU 失敗後ポート解放待ち欠如があった。
- **問題:** 終了操作の誤動作、macOS bash 3.2 でのクラッシュ、アプリ内モデル切替後の `llama-server` 孤立や誤 PID kill、カスタムポート時のアップデーター不整合が発生する。
- **修正内容:**
  - `CLEANED` ガード付き `cleanup()` に分離し、`INT`（130）・`TERM`（143）・`HUP`（129）・`EXIT` トラップを個別設定。
  - `scripts/paperbridge_cli.py` に `stop-llama [--port <port>]` サブコマンド（`LlamaServerProcessManager.stop_running_server()` 呼び出し）を追加し、`cleanup()` から呼ぶことでモデル切替後の新 `llama-server` も安全停止（起動直後の未待受フェーズのみ `LLAMA_BOOTING_PID` も停止）。
  - `llama-args` 出力を先に変数 `raw_args` へ受けて終了コードと非空を検証し、ヒアドキュメント経由で bash 3.2 安全に配列構築。
  - GPU タイムアウト後の CPU 再試行前に `stop-llama`＋ポート解放（`! llama_healthy` かつ旧 PID 終了）を最大 15 秒待機。
  - `uvicorn` 環境変数に `PAPERBRIDGE_PORT="${BACKEND_PORT}"` を渡し、バックエンド待機ループに `BACKEND_READY` フラグと `kill -0` チェックを導入してタイムアウト時は異常終了するようにした。
- **理由:** Linux / macOS（bash 3.2）双方での安全なライフサイクル管理とエラー可視化を徹底するため。

### M-8. `scripts/apply_update.sh` の更新安全性・完全性（`LLAMA_PORT` 待機・non-detached git・全階層 `.env` 保護・ZIP SHA 補完・`npm ci`・`TMP_DIR` 清掃）
- **対象:** `scripts/apply_update.sh:46-53, 105-157, 164-410`
- **変更前:** `LLAMA_PORT` 未待機、`git checkout "${TARGET_SHA}"` による detached HEAD、`--exclude='./.env*'` によるサブディレクトリ `.env` 保護漏れ、ZIP モードで `TARGET_SHA` 未指定時のバージョン未記録、`npm ci` 欠如、`TMP_DIR` リークがあった。
- **問題:** 更新時の競合・リポジトリ状態破損・秘密情報上書き・依存追加時のフロントエンドビルド失敗・一時領域残留を引き起こす。
- **修正内容:**
  - Python ソケット接続検査（`127.0.0.1` / `::1` 両対応）の `port_in_use` で `BACKEND_PORT` と `LLAMA_PORT` の両方を解放待機。
  - Git 更新は `git checkout -q "${BRANCH}"` → `git merge --ff-only "${TARGET_SHA:-origin/${BRANCH}}"` としブランチを維持。
  - Python 製コピアに `scripts/apply_update.ps1:259-305`（`Test-IsProtectedRelativePath`）と同一仕様の `is_protected_relative_path()` を実装（保護トップディレクトリ・`frontend/node_modules`・`frontend/dist`・全階層の `.env` / `.env.*`（`.env.example` 除外）・`*.gguf`/`*.sqlite*`/`*.db`/`*.key`/`*.pem`）。
  - ZIP モードで `TARGET_SHA` 未指定時は GitHub API（`https://api.github.com/repos/<slug>/commits/<branch>`）から最新 SHA を取得して `.paperbridge_version.json` へアトミック書込。
  - `frontend/package-lock.json` の SHA-256 を `.runtime_tools/frontend-install.stamp` と照合し、差分または `node_modules` 欠如時は `npm_config_cache=.runtime_tools/npm-cache` で `npm ci` 後に `npm run build` を実行しスタンプを更新。
  - `trap cleanup_tmp EXIT` で異常終了時も `TMP_DIR` を確実に削除。
- **理由:** Windows 版 `apply_update.ps1` と同等の保護ポリシー・更新整合性・復旧性を POSIX 版でも実現するため。

### M-9. `sanitize_no_proxy_env()` の厳格化と `backend/config.py`・`backend/api/app.py` への統合
- **対象:** `backend/config.py:19-80`, `backend/api/app.py:33, 430`, `scripts/paperbridge_cli.py:32, 278`
- **変更前:** `scripts/paperbridge_cli.py` に単純な角括弧除去のみが import 時副作用として実装されており、`backend/api/app.py` には未適用だった。
- **問題:** `[::1]:8000` や `[::1]/128` があると `httpx.InvalidURL` でクラッシュし、手動 `uvicorn` 起動時も保護されなかった。
- **修正内容:** `backend/config.py` に `sanitize_no_proxy_env()` を定義し、`[ipv6]` → `ipv6`、`[ipv6]:port` → `all://[ipv6]:port`、IPv6 CIDR（`/` を含む IPv6 ホスト）と空/`[]` を除去、通常ホスト・IPv4・IPv4 CIDR はそのまま通過させる厳格処理へ刷新。`scripts/paperbridge_cli.py` では import 時副作用を廃止して `main()` 先頭で呼び出し、`backend/api/app.py` の `create_app()` 先頭でも呼び出すようにした。
- **理由:** CLI・手動 `uvicorn` 起動・テストのいずれでも `httpx` の IPv6 `NO_PROXY` パースクラッシュを副作用なく防止するため。

### M-10. `scripts/setup_desktop_shortcut.sh` の `xdg-user-dir DESKTOP` 対応と `Exec` エスケープ
- **対象:** `scripts/setup_desktop_shortcut.sh:16-43`
- **変更前:** `DESKTOP_DIR="${XDG_DESKTOP_DIR:-${HOME}/Desktop}"` とし、`Exec="${LAUNCHER}"` を未エスケープで出力していた。
- **問題:** 日本語 Linux 環境では `~/デスクトップ` ではなく `~/Desktop` に誤作成され、パスに `$`・`"`・`\`・`` ` ``・`%` を含む場合に `.desktop` 起動が壊れる。
- **修正内容:** `xdg-user-dir DESKTOP` を優先参照し、freedesktop Desktop Entry 仕様に従って `\`・`"`・`` ` ``・`$` のバックスラッシュエスケープと `%` の `%%` 化を行う `escape_desktop_exec()` を適用した。
- **理由:** 日本語デスクトップ環境および特殊文字を含むインストールパスでのショートカット動作を保証するため。

### M-11. `backend/config.py` の Linux / macOS フォント候補名補完と `_search_font` 全面改善
- **対象:** `backend/config.py:112-246`
- **変更前:** Linux に実在しない `IPAexMincho.ttf` / `IPAexGothic.ttf` を指定し、Fedora の `NotoSerifCJKjp-Regular.otf` 等や `STIXTwoMath-Regular.otf` / `Apple Symbols.ttf` が欠落。Bold TTC が Regular より上位にあり、`_search_font` もフラット優先→候補別 `rglob` で優先度逆転と多重走査を起こしていた。
- **問題:** Linux/macOS で意図した日本語・数式フォントが検出されない、または低優先度フォントや太字が誤選択される。
- **修正内容:**
  - Linux 候補の `IPAex*.ttf` を小文字実ファイル名 `ipaexm.ttf` / `ipaexg.ttf` へ修正し、`NotoSerifCJKjp-Regular.otf` / `NotoSansCJKjp-Regular.otf`、`NotoSerifCJK-VF.otf.ttc` / `NotoSansCJK-VF.otf.ttc` を追加、Bold TTC を全 Regular 候補の末尾へ移動。
  - 数式候補に `STIXTwoMath-Regular.otf`（Linux・macOS）と `Apple Symbols.ttf`（macOS）を追加。
  - POSIX の `_search_font` をディレクトリ当たり単一 `os.walk` パス（重複ディレクトリ排除＋NFC 正規化ファイル名マップ構築）に書き換え、`candidates` の優先順位通りにルックアップするように変更。
- **理由:** 主要 Linux ディストリビューションおよび macOS（NFD ファイル名含む）でのフォント検出精度と初期化性能を両立するため。

### M-12. `scripts/paperbridge_cli.py` の `active-model` / `llama-args` / `launcher-env` での `reg.is_usable` 検証
- **対象:** `scripts/paperbridge_cli.py:51-126`
- **変更前:** `reg is None` のみを確認し、ファイル欠落・破損により `reg.is_usable == False` のモデルを有効扱いしていた。
- **問題:** 欠損モデルのまま `setup_wizard.sh` が導入を省略し、`launcher.sh` が存在しない GGUF パスで `llama-server` を起動して失敗する。
- **修正内容:** `cmd_active_model`・`cmd_llama_args` は `reg is None or not reg.is_usable` で終了コード 3 を返し、`cmd_launcher_env` は利用不可時に `MODEL_PATH=''` を出力するようにした。
- **理由:** モデルファイル移動・削除時の自動再セットアップ経路を正しく機能させるため。

---

## 3. Minor（m-1 〜 m-9）

### m-1. `/proc/net/tcp{,6}` 16 進アドレス算出のホストエンディアン対応・デュアルスタック `[::]` 検出・防御強化
- **対象:** `backend/models/server_process.py:336-403`
- **変更前:** リトルエンディアン固定リテラルで変換し、`host="127.0.0.1"` 時にデュアルスタック `[::]` を検出できず、`port_hex` 変換の `ValueError` や `inode == "0"` の除外がなかった。
- **問題:** ビッグエンディアン環境非対応、`[::]` 待受の見逃し、破損行での例外リスクがある。
- **修正内容:** `socket.inet_pton` + `struct.unpack("=I" / "=4I")` でホストエンディアン自動追従とし、`"127.0.0.1"` に対して `::ffff:127.0.0.1` と全ゼロ `::` の tcp6 16 進アドレスも追加。`rpartition(":")` の `sep` チェック、`int(port_hex, 16)` の `try/except ValueError`、`inode != "0"` ガードを追加した。
- **理由:** Linux カーネル仕様に忠実かつ堅牢な待受ソケット検出とするため。

### m-2. ゾンビプロセス（`Z` 状態）の非稼働判定とマネージドプロセス終了後の直接 `SIGKILL` 昇格
- **対象:** `backend/models/server_process.py:494-520, 596-613, 709-730`
- **変更前:** `os.kill(pid, 0)` のみでゾンビを生存扱いし、`managed.terminate()` タイムアウト後に `_terminate_pid_posix` で再度 `SIGTERM` を送っていた。
- **問題:** 未回収ゾンビによる待機遅延や、冗長な `SIGTERM` による余計な 3 秒待ちが発生する。
- **修正内容:** `_is_pid_running_posix` で Linux は `/proc/<pid>/stat` の状態文字 `'Z'`、macOS は `ps -p <pid> -o state=` の `'Z'` 始まりを `False` 判定。`_stop_llama_process` では `managed.terminate()` 実行済みの場合に `_terminate_pid_posix(..., force_kill_only=True)` で直接 `SIGKILL` へ昇格するようにした。
- **理由:** 終了済みゾンビの誤認とモデル切替時の不要な待機時間を解消するため。

### m-3. POSIX 実行ファイル解決での `os.X_OK` 必須化と macOS `PATH` バイナリの GPU/CPU 両候補登録
- **対象:** `backend/models/server_process.py:808-843`
- **変更前:** `is_file()` のみで実行権限を確認せず、`shutil.which("llama-server")` を常に `cpu_candidates` のみに追加していた。
- **問題:** `+x` 欠落ファイル選択時の `PermissionError` や、macOS Homebrew 版 `llama-server` が Metal GPU として使われない問題があった。
- **修正内容:** 候補探索・最終選択の双方で `p.is_file() and os.access(p, os.X_OK)` を必須とし、`sys.platform == "darwin"` 時は `shutil.which("llama-server")` を `vulkan_candidates`・`cpu_candidates` の双方に追加した。
- **理由:** 実行不可能なファイル選択を未然に防ぎ、macOS で外部導入 `llama-server` を使う場合も Metal 加速を活かせるようにするため。

### m-4. `scripts/setup_wizard.sh` の引数検証・`SIGPIPE` 防御・`tmpdir` 清掃・`xz` 確認・`cp -Rp`・`font-check` 警告強化
- **対象:** `scripts/setup_wizard.sh:33-72, 118-123, 267-315`
- **変更前:** `--model` の値有無・妥当性チェックが無く、`find | head -n 1` の `SIGPIPE` リスク、`tmpdir` リーク、`xz` 未確認、`cp -R`、`font-check` の空/`{}` 時警告漏れがあった。
- **問題:** 不正引数で 300MB 導入後に失敗、最小 Linux 環境での途中失敗、一時ファイル残留、警告見落としが起き得る。
- **修正内容:** 冒頭で `--model` の引数個数と `0.8b|2b|8b` 検証、および `sha256sum`/`shasum` と `.tar.xz` 時の `xz` 存在確認を実施。`LLAMA_TMPDIR` を `EXIT` トラップで自動削除、`{ find ... || true; } | head -n 1` で `SIGPIPE` 防御、`cp -Rp` 化、`FONT_JSON` が `""` や `"{}"` の場合にも警告を出すようにした。
- **理由:** `set -euo pipefail` 環境下での予期せぬ中断・ゴミ残留・サイレント失敗を防ぐため。

### m-5. `scripts/launcher.sh` の `eval` 失敗検知・引数数値検証・`curl` 確認・macOS 同一バイナリ CPU フォールバック許可
- **対象:** `scripts/launcher.sh:25-60, 125-134, 243-262`
- **変更前:** `eval "$(...)"` がコマンド失敗を握り潰し、`--port`/`--llama-port` の値有無・数値検査や `curl` 確認がなく、`[ "${CPU_EXE}" != "${CHOSEN_EXE}" ]` が macOS の `-ngl 0` 再試行を阻害していた。
- **問題:** CLI 異常終了の見逃し、不正ポート引数でのクラッシュ、macOS GPU 失敗時のフォールバック不能が発生する。
- **修正内容:** `launcher-env` 出力を `ENV_SCRIPT` 変数へ受けて失敗時 `die` してから `eval`。`--port`/`--llama-port` の引数個数・1〜65535 数値検証と `curl` 存在確認を追加。CPU フォールバック条件から `[ "${CPU_EXE}" != "${CHOSEN_EXE}" ]` を外し macOS 同一バイナリでも `-ngl 0` 再試行を許可した。
- **理由:** 起動時エラーの早期検出と macOS/Linux 間のフォールバック対称性を確保するため。

### m-6. `scripts/apply_update.sh` の失敗時進捗 JSON・引数ガード・アトミックバージョン書込・`/dev/tcp` 廃止
- **対象:** `scripts/apply_update.sh:20-39, 65-123, 333-351`
- **変更前:** `fail()` が `percent=100`・`error=""` で進捗を書き込み、引数パースに個数ガードがなく、`/dev/tcp` チェックと非アトミックな `.paperbridge_version.json` 書込を使っていた。
- **問題:** UI 側で失敗内容や失敗時の直前進捗が正しく表示されず、一部 bash ビルドでポート検査が常に空判定になる。
- **修正内容:** `write_progress` に第 5 引数 `error` と `LAST_PERCENT` 保持を追加し、`fail()` で直前パーセントとエラー本文を記録。`require_opt_arg` で全オプションに `[ $# -ge 2 ]` ガードを追加。`port_in_use` を Python ソケット確認に置換し、`.paperbridge_version.json` も `.tmp` + `os.replace` でアトミック書込にした。
- **理由:** アップデート進捗 UI との契約整合性とクラッシュ安全性を高めるため。

### m-7. `scripts/paperbridge_cli.py` のライセンス同意プロンプト `stderr` 化と `EOFError` / `KeyboardInterrupt` 処理
- **対象:** `scripts/paperbridge_cli.py:193-260`
- **変更前:** `input(...)` がプロンプトを `stdout` へ書き、`EOFError` やダウンロード中 `Ctrl+C`（`KeyboardInterrupt`）が未捕捉だった。
- **問題:** `stdout` の JSON 出力にプロンプトが混入し、中断時にトレースバックが出てバックグラウンドダウンロードもキャンセルされない。
- **修正内容:** プロンプトを `sys.stderr` へ出力して `sys.stdin.readline()` で読み込み、`EOFError`・空文字（EOF）時は終了コード 4、`KeyboardInterrupt` 時は 130 で終了。ダウンロード待機ループの `KeyboardInterrupt` では `manager.cancel_download(job.download_id)` を呼んで終了コード 130 で終了するようにした。
- **理由:** 標準出力を機械可読 JSON 専用に保ち、対話中断時のクリーンなキャンセルを実現するため。

### m-8. POSIX 移植実装に対するユニットテスト追加
- **対象:** `tests/unit/test_posix_port.py`（新規）, `tests/unit/test_system_updater.py:297-311`
- **変更前:** 新規 POSIX コードや `paperbridge_cli.py`、POSIX `_default_spawn_detached` を直接検証するテストが存在しなかった。
- **問題:** B-2・M-2・M-3・M-5・M-9 のようなプラットフォーム固有不具合が自動テストで検知できない。
- **修正内容:**
  - `tests/unit/test_posix_port.py` を新設し、`_proc_net_hex_addrs`（IPv4/IPv6/dual-stack）、`_listening_pids_from_lsof`（`-F ptn` の `*:8000`・`[::1]:8000`）、`_terminate_pid_posix` / `_is_pid_running_posix` / `_inspect_process_posix` の PID 安全ガードと macOS `ps -ww`・権限不足フォールバック、`_resolve_server_executables_posix`（`ubuntu-vulkan`/`ubuntu-x64`/`macos` 分類と `X_OK`）、`sanitize_no_proxy_env`（`httpx.Client` 実動作確認含む）、`_search_font` の優先度と NFC/NFD 正規化、`paperbridge_cli.py` の `download-model` 既登録アクティブ化・利用不可モデル時終了コード 3・`stop-llama` を網羅するハーメティックテストを追加。
  - `tests/unit/test_system_updater.py` に Windows テストの POSIX 対となる `test_default_spawn_detached_executes_bash_script_on_posix` を追加。
- **理由:** 今回の修正事項の回帰防止と POSIX 固有パスの継続的検証を可能にするため。

### m-9. `backend/config.py` の Windows `rglob` 回帰抑止と `LOCALAPPDATA` の Windows 限定化
- **対象:** `backend/config.py:83-91, 112-120`
- **変更前:** `LOCALAPPDATA` を OS 判定なしで参照し、`_search_font` も Windows 未検出時に再帰探索へ進んでいた。
- **問題:** WSL 等で `LOCALAPPDATA` が引き継がれた POSIX 環境が Windows パスを誤参照し、Windows 側でも未検出時の挙動が変わっていた。
- **修正内容:** `LOCALAPPDATA` 参照を `if os.name == "nt":` 内へ限定し、`_search_font` の Windows 分岐はフラット検索のみで即 `None` を返す従来挙動に固定した。
- **理由:** Windows 互換性を厳密に維持しつつ、WSL 等での環境変数混入による誤動作を防ぐため。

---

## 4. Nit（N-1 〜 N-5）

### N-1. POSIX 環境でのバイナリ表示名・macOS Metal GPU ラベル出し分け
- **対象:** `backend/models/server_process.py:163-164, 692, 1300, 1411-1412`, `tests/unit/test_llama_server_process_manager.py:410-412`
- **変更前:** POSIX でも `llama-server.exe` や macOS で `Vulkan GPU (-ngl 99)` と表示されていた。
- **修正内容:** `_llama_binary_label()`（Windows は `llama-server.exe`、POSIX は `llama-server`）および `gpu_label = "Metal GPU" if sys.platform == "darwin" else "Vulkan GPU"` を導入し、関連テストのアサーションも OS 別に期待値を算出するよう更新した（併せて `_setup_two_models` で POSIX 偽バイナリに `chmod(0o755)` を付与）。
- **理由:** OS に即した正確なエラー・状態メッセージを表示するため。

### N-2. ルート 4 本の `.sh` エントリーポイントの `set -euo pipefail` とシンボリックリンク解決
- **対象:** `初回セットアップ.sh`, `起動する.sh`, `CPUモードで起動.sh`, `デスクトップにショートカットを作成.sh`
- **変更前:** `set -euo pipefail` が無く、`dirname "${BASH_SOURCE[0]}"` のみでシンボリックリンクを辿らなかった。
- **修正内容:** 4 本すべてに `set -euo pipefail` と `while [ -L "${SRC}" ]` による POSIX 互換のシンボリックリンク解決ループを追加した。
- **理由:** `~/bin/` 等からのシンボリックリンク起動や異常時の早期停止に対応するため。

### N-3. `UV_CACHE_DIR` のプロジェクトローカル隔離と macOS `quarantine` 解除の一貫化
- **対象:** `scripts/setup_wizard.sh:181-189, 219-221`
- **変更前:** `UV_CACHE_DIR` が未設定でホーム配下キャッシュを使用し、macOS の `xattr -dr com.apple.quarantine` も `tools/llama.cpp/` のみだった。
- **修正内容:** `export UV_CACHE_DIR="${RUNTIME_TOOLS}/uv-cache"`（および `apply_update.sh` の `uv sync` 実行時にも同環境変数）を追加し、macOS では `${UV_DIR}`・`${NODE_DIR}` にもベストエフォートで `xattr -dr com.apple.quarantine` を実行するようにした。
- **理由:** ツールキャッシュの完全ローカル隔離と macOS Gatekeeper 警告の回避を一貫させるため。

### N-4. `scripts/launcher.sh` の `NO_PROXY` 非破壊サニタイズ＆追記
- **対象:** `scripts/launcher.sh:64-116`
- **変更前:** `export NO_PROXY="localhost,127.0.0.1,::1"` で既存環境変数を無条件上書きしていた。
- **修正内容:** bash 3.2 互換の `normalize_no_proxy()` を実装し、既存の企業プロキシ除外設定を保持しつつ角括弧 IPv6・ポート付き IPv6・IPv6 CIDR をサニタイズし、`localhost`・`127.0.0.1`・`::1` が未含なら追記するようにした。
- **理由:** 既存ネットワーク環境のプロキシ除外設定を壊さずにループバック通信と `httpx` 互換性を確保するため。

### N-5. `tests/unit/test_system_updater.py` の欠損スクリプト名アサーション厳格化
- **対象:** `tests/unit/test_system_updater.py:313-320`
- **変更前:** `match="apply_update"` に緩和されていた。
- **修正内容:** `expected = "apply_update.ps1" if os.name == "nt" else "apply_update.sh"` として `match=re.escape(expected)` で厳密検証するよう復元した。
- **理由:** OS 間で誤った拡張子のアップデータースクリプトを参照する回帰を確実に検知するため。

---

## 5. 検証結果

### 5.1 ユニットテスト（pytest）
実行コマンド:
```bash
.venv/bin/python -m pytest \
  tests/unit/test_llama_server_process_manager.py \
  tests/unit/test_system_updater.py \
  tests/unit/test_posix_port.py \
  --basetemp="$HOME/.pytest-tmp" -q
```
結果:
- **`20 passed, 1 skipped`（終了コード 0）**
  - `tests/unit/test_llama_server_process_manager.py`: 5 passed
  - `tests/unit/test_system_updater.py`: 7 passed, 1 skipped（Windows 専用 PowerShell テストのみ skip）
  - `tests/unit/test_posix_port.py`: 8 passed

### 5.2 シェルスクリプト構文検査（`bash -n`）
変更した全 8 本の `.sh` ファイルに対して実行し、すべて終了コード 0（構文エラーなし）を確認:
- `scripts/apply_update.sh` — OK
- `scripts/setup_wizard.sh` — OK
- `scripts/launcher.sh` — OK
- `scripts/setup_desktop_shortcut.sh` — OK
- `初回セットアップ.sh` — OK
- `起動する.sh` — OK
- `CPUモードで起動.sh` — OK
- `デスクトップにショートカットを作成.sh` — OK

### 5.3 Python バイトコードコンパイル検査（`py_compile`）
変更・追加した全 7 本の `.py` ファイルに対して `.venv/bin/python -m py_compile` を実行し、すべて終了コード 0 を確認:
- `backend/config.py` — OK
- `backend/api/app.py` — OK
- `backend/models/server_process.py` — OK
- `scripts/paperbridge_cli.py` — OK
- `tests/unit/test_llama_server_process_manager.py` — OK
- `tests/unit/test_system_updater.py` — OK
- `tests/unit/test_posix_port.py` — OK

### 5.4 追加スモーク検証
- `scripts/apply_update.sh` 内蔵 Python ZIP コピアの合成アーカイブ検証（`起動する.sh` `0o755`・`helper.sh` `0o700→0o744`・`wide.sh` `0o777→0o755`・`README.md` `0o644`、`.env`・`backend/.env.local`・`models/*.gguf`・`sub/*.sqlite3` の保護、`.env.example` の上書き許可）— すべて合格。
- `setup_wizard.sh` / `launcher.sh` / `apply_update.sh` の不正・欠落オプション引数ガード — すべて即時非 0 終了を確認。
