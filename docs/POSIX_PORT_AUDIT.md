# PaperBridge Local — Linux / macOS（POSIX）移植 独立コード監査レポート

- **監査対象ブランチ / 状態:** `feat/ui-ux-refresh-20261204`（作業ツリー上の POSIX 移植変更）
- **監査ロール:** 独立コード監査者（Verifier / 読み取り専用・ソースコード無改変）
- **監査実施環境:** Linux x86_64 / Python 3.13.13 / `httpx` 0.28.1 / `pytest` 9.2.0
- **結論サマリー:** **Blocker 3 件・Major 12 件・Minor 9 件・Nit 5 件（計 29 件）** を検出した。**ブロッカーが存在するため、現状のまま macOS 対応・自己アップデート・モデル管理を含めてリリースすることは推奨できない。** Windows 側の既存動作に対する破壊的回帰は確認されなかった。

---

## 1. 領域別総合スコア（10 点満点）

| 領域 | スコア | 評価サマリー |
|---|---:|---|
| **プロセス管理**（`backend/models/server_process.py`） | **5.5 / 10** | `/proc/net/tcp{,6}` のリトルエンディアン 16 進変換や単一 PID 終了方針は的確だが、`TIME_WAIT` 時の `SO_REUSEADDR` 欠如、Linux CPU 版（`b12167-ubuntu-x64`）の GPU 誤分類、macOS `lsof` の `*:port` 未検出、macOS `ps` の 80 桁切り詰め＆空白パス誤判定、Linux `cmdline` 空白破壊、`pid <= 0` ガード欠如、および POSIX テスト不在が大きく減点。 |
| **設定・フォント検出**（`backend/config.py`） | **6.5 / 10** | Windows 互換を維持しつつ OS 別の検索ディレクトリと候補を整理しており、Ubuntu 標準の Noto CJK / Noto Sans Math は実機検出に成功。一方、Linux の `IPAexMincho.ttf`（正: `ipaexm.ttf`）・Fedora の `NotoSerifCJKjp-Regular.otf` 未対応、Bold の優先度逆転、macOS 数式フォント候補漏れ、フラット探索と `rglob` 間の優先度逆転・多重走査が残る。 |
| **アップデーター**（`backend/updater/manager.py`, `scripts/apply_update.sh`） | **4.0 / 10** | `manager.py` の POSIX 分岐自体は簡潔で Windows 回帰なし。しかし `apply_update.sh` に **Blocker 2 件**（macOS に存在しない `setsid`、ZIP 展開による全 `.sh` 実行権限消失）に加え、`LLAMA_PORT` 未待機・再起動時パラメータ未引継ぎ、`git checkout TARGET_SHA` による detached HEAD、サブディレクトリ `.env` 保護漏れ、`npm ci` 欠如がある。 |
| **シェルスクリプト・CLI**（`scripts/*.sh`, `scripts/paperbridge_cli.py`, ルート 4 本） | **5.0 / 10** | アプリロジックを `paperbridge_cli.py` に集約しツールをプロジェクト内に隔離する設計は良好。しかし `paperbridge_cli.py:173` に **Blocker 1 件**（`entry.is_usable()` で `TypeError`）、`setup_wizard.sh` の `llama.cpp` チェックサム完全欠如、`launcher.sh` の `Ctrl+C` 時フォールバック暴走・bash 3.2 空配列クラッシュ・`eval` エラー握り潰し・`PAPERBRIDGE_PORT` 未連携、`setup_desktop_shortcut.sh` の日本語環境未対応が残る。 |
| **macOS レディネス**（総合） | **3.5 / 10** | bash 3.2 制約（`mapfile`・連想配列・`${var,,}` 不使用）、`shasum`、`open`、`xattr`、`bsdtar` 互換オプション、公式リリースアセット名選定は配慮されている。しかし実機未検証に起因する macOS 固有の致命的・重大不具合（`setsid` 不在、`ps` 80 桁切り詰め＆空白パス誤認、`lsof` `*:port` 未対応、bash 3.2 空配列 `set -u` クラッシュ、ZIP 更新後の `+x` 消失）が複数あり、macOS では自己アップデートとモデル切替が破綻する。 |

### 監査で実施した実機検証（読み取り専用）

- 全 8 本のシェルスクリプトに対する `bash -n` 構文検査・改行コード検査（すべて LF・`+x` 付与済み・構文エラーなし）。
- `pytest tests/unit/test_llama_server_process_manager.py tests/unit/test_system_updater.py`（11 passed, 1 skipped）。
- Linux 実環境での `/proc/net/tcp`・`/proc/net/tcp6` 16 進アドレス確認（`127.0.0.1`, `::1`, `::`, `::ffff:127.0.0.1`）、`TIME_WAIT` 中の `bind()` と `SO_REUSEADDR` 挙動確認、デュアルスタック `[::]` の `127.0.0.1` 競合確認、`lsof -nP -iTCP:<port> -sTCP:LISTEN` の `*:port` 出力確認。
- Python 3.13 `zipfile.ZipFile.extractall()` による POSIX 実行ビット消失確認（`0o755` → `0o660`）。
- `.venv` 内 `httpx 0.28.1` に対する各種 `NO_PROXY` 形式（`[::1]`, `::1`, `[::1]:8000`, `[::1]/128`, `all://[::1]:8000`）の挙動検証。
- `bash` での `eval "$(false)"` エラー握り潰し、`find | head -n 1` + `set -euo pipefail` 終了コード 141、`if ! func` 内の `SIGINT` トラップ動作の再現検証。
- GitHub Releases API による `uv 0.11.15`・`llama.cpp b12167`・`Node.js v22.20.0` 全プラットフォームアセット名の実在確認（すべて実在）。

---

## 2. 検出事項一覧

### Blocker（リリース前に修正必須）

#### B-1. macOS に存在しない `setsid` コマンドにより自己アップデート後の再起動が必ず失敗し、失敗も検知されない
- **重要度:** `blocker`
- **箇所:** `scripts/apply_update.sh:186-188`
- **問題:**
  ```bash
  setsid nohup bash "${PROJECT_ROOT}/scripts/launcher.sh" \
    >>"${LOG_DIR}/relaunch.log" 2>&1 < /dev/null &
  write_progress 100 "completed" "completed" "アップデートが完了しました。"
  ```
  1. `setsid` は Linux (`util-linux`) 固有のコマンドであり、macOS には標準搭載されていない。macOS で実行するとバックグラウンドサブシェル内で `setsid: command not found`（終了コード 127）となって失敗するが、`&` 起動かつ `set -e` 無効のためエラーが捕捉されず、直後に `status="completed"` / `percent=100` が書き込まれる。
  2. Linux であっても、`apply_update.sh` 起動時に受け取った `--backend-port`、`--llama-port`、`--user-data-dir` を再起動先の `launcher.sh` に一切渡していない（Windows 版 `scripts/apply_update.ps1:621-624` はすべて引き継いでいる）。カスタムポートやカスタム `PAPERBRIDGE_RUNTIME_DIR` で運用している場合、再起動後に既定ポート・既定データディレクトリで起動してしまう。
- **修正案:**
  44–47 行目で解決済みの `"${PY}"` を用い、Linux / macOS 共通で `start_new_session=True` による独立起動を行い、ポートと `PAPERBRIDGE_RUNTIME_DIR` も引き継ぐ。
  ```bash
  "${PY}" - "${PROJECT_ROOT}/scripts/launcher.sh" "${BACKEND_PORT}" "${LLAMA_PORT}" "${USER_DATA_DIR}" "${LOG_DIR}/relaunch.log" <<'PYEOF' || fail "アプリの再起動に失敗しました。"
  import os, subprocess, sys
  launcher, bport, lport, user_data, log_file = sys.argv[1:6]
  env = os.environ.copy()
  env["PAPERBRIDGE_RUNTIME_DIR"] = user_data
  with open(log_file, "ab") as logf:
      subprocess.Popen(
          ["bash", launcher, "--port", bport, "--llama-port", lport],
          cwd=os.path.dirname(os.path.dirname(launcher)),
          stdin=subprocess.DEVNULL,
          stdout=logf,
          stderr=logf,
          start_new_session=True,
          close_fds=True,
          env=env,
      )
  PYEOF
  ```

---

#### B-2. `scripts/paperbridge_cli.py` がプロパティ `entry.is_usable` をメソッド呼び出ししており `TypeError` でクラッシュする
- **重要度:** `blocker`
- **箇所:** `scripts/paperbridge_cli.py:173-184`（参照: `backend/models/registry.py:113-121`）
- **問題:**
  `RegisteredModel.is_usable` は `@property` として `bool` を返す定義（`backend/models/registry.py:113-114`）だが、`scripts/paperbridge_cli.py:173` で関数呼び出ししている。
  ```python
  for entry in snapshot.models:
      if entry.catalog_model_id == cat.model_id and entry.is_usable():
  ```
  対象カタログモデルが既に `models_registry.json` に 1 件でも登録されている状態で `paperbridge_cli.py download-model --size <size>` を実行すると（例: 手動でのモデル追加・再実行、またはアクティブモデル解除後の `scripts/launcher.sh:52` 自動復旧）、必ず `TypeError: 'bool' object is not callable` でクラッシュする。
  さらに、仮に `entry.is_usable` に修正しても、既存モデルが登録済みかつ非アクティブ（`snapshot.active_model_id != entry.registration_id`）の場合にアクティブ化せず `already_registered` を返すため、`launcher.sh:50-55` の `MODEL_PATH` 修復フローが `MODEL_PATH` 空のまま異常終了する。
- **修正案:**
  `entry.is_usable()` を `entry.is_usable` に改め、非アクティブであればアクティブ選択も行う。
  ```python
  for entry in snapshot.models:
      if entry.catalog_model_id == cat.model_id and entry.is_usable:
          if snapshot.active_model_id != entry.registration_id:
              registry.select_active_model(entry.registration_id)
          print(json.dumps({
              "status": "already_registered",
              "catalog_model_id": cat.model_id,
              "model_path": entry.file_path,
          }, ensure_ascii=False))
          return 0
  ```

---

#### B-3. ZIP 自己アップデートで `zipfile.extractall()` が全 `.sh` スクリプトの実行権限（`+x`）を消失させ、更新後に起動不能にする
- **重要度:** `blocker`
- **箇所:** `scripts/apply_update.sh:119-143, 185`
- **問題:**
  Python 標準ライブラリの `zipfile.ZipFile.extractall()` は ZIP エントリの UNIX パーミッション（`external_attr` の実行ビット）を復元しない（本環境の Python 3.13.13 にて `0o100755` エントリが `0o660` / `executable=False` で展開されることを検証済み）。
  `apply_update.sh:124-143` はこの `+x` が落ちた展開ツリーをそのまま `tar -cf - . | tar -xf -` で `PROJECT_ROOT` へ上書きし、185 行目で `chmod +x` を復元するのは `scripts/launcher.sh` のみである。
  その結果、ZIP 導入環境で 1 回でも自己アップデートを行うと、以下の全ファイルから実行権限が消滅する:
  - `起動する.sh`・`初回セットアップ.sh`・`CPUモードで起動.sh`・`デスクトップにショートカットを作成.sh`
  - `scripts/setup_wizard.sh`・`scripts/apply_update.sh`・`scripts/setup_desktop_shortcut.sh`・`scripts/paperbridge_cli.py`

  特に Linux の `.desktop` ショートカットは `Exec="${PROJECT_ROOT}/起動する.sh"` を直接起動するため、更新後はアイコンクリックも `./起動する.sh` も `Permission denied` で起動不能になる。
- **修正案:**
  ZIP 展開時に `ZipInfo.external_attr >> 16` から安全に実行ビットを復元する（または `chmod +x` をルート 4 スクリプトと `scripts/*.sh`・`scripts/paperbridge_cli.py` 全体へ適用する）。なお M-8 の通り保護パス判定込みの上書きコピーを Python で直接実装すれば、パーミッション復元と保護判定の両方を 1 箇所で確実に担保できる。

---

### Major（早急に修正すべき重大不具合・安全性欠陥）

#### M-1. POSIX の `os.kill` に `pid <= 0` および自プロセス PID の安全ガードが無い
- **重要度:** `major`（安全性）
- **箇所:** `backend/models/server_process.py:408-417, 471-480, 1132, 1298`
- **問題:**
  `_is_pid_running_posix(pid)`（410 行）および `_terminate_pid_posix(pid)`（476 行）は `pid` の値域を検証せずに `os.kill(int(pid), sig)` を呼び出している。POSIX の `kill(2)` は:
  - `pid == 0` で **カレントプロセスグループ全体**（uvicorn やランチャーを含む）へシグナル送出
  - `pid == -1` で **現在ユーザーが権限を持つ全プロセス** へシグナル送出
  - `pid < -1` で **プロセスグループ `-pid` 全体** へシグナル送出

  という極めて危険な仕様を持つ。さらに 1132 行目・1298 行目の `isinstance(state.get("pid"), int)` は `0`・負数・`bool`（`isinstance(True, int)` は `True`）をすべて通してしまう。現状の公開メソッドでは `_assert_safe_llama_target` が直前に挟まるため直接悪用されにくいものの、kill 実行関数自身と state 読込部に防御壁が無いのは安全設計として不十分である。
- **修正案:**
  - `_is_pid_running_posix`・`_inspect_process_posix` で `if isinstance(pid, bool) or int(pid) <= 0: return False / None` を強制する。
  - `_terminate_pid_posix` 先頭で `target = int(pid)` に対し `if isinstance(pid, bool) or target <= 0 or target == os.getpid(): raise LlamaServerSafetyError(...)` を必ず検証する。
  - 1132・1298 行目を `raw_pid = state.get("pid"); if isinstance(raw_pid, int) and not isinstance(raw_pid, bool) and raw_pid > 0:` とする。

---

#### M-2. macOS の `_listening_pids_from_lsof` がワイルドカード待受（`*:port`）を検出できず、列インデックス固定も脆弱
- **重要度:** `major`（macOS 互換・プロセス検出）
- **箇所:** `backend/models/server_process.py:380-406`
- **問題:**
  1. `lsof -nP -iTCP:<port> -sTCP:LISTEN` は `0.0.0.0:<port>` および `[::]:<port>` 待受を `NAME` 列に `*:8000 (LISTEN)` と出力する（実機確認済み: `python3 13576 root 4u IPv4 ... TCP *:41907 (LISTEN)`）。`_split_netstat_endpoint("*:8000")` は `("*", 8000)` を返すが、`allowed_addrs`（`backend/diagnostics.py:132-141`）には `"*"` が含まれないため、`0.0.0.0` / `::` 待受の外部プロセスも `llama-server` も完全に検出漏れする。
  2. `parts = line.split()` で `parts[8]` を決め打ちしているため、`SIZE/OFF` が空欄のソケットや空白を含むコマンド名で列がずれる。
  3. macOS の非対話起動環境（LaunchAgents 等）では `/usr/sbin` が `PATH` に含まれず `lsof` が見つからない場合がある。
- **修正案:**
  人間向け表形式ではなく `lsof` の機械可読出力 `-F ptn` を使用する。
  ```python
  lsof_bin = shutil.which("lsof") or ("/usr/sbin/lsof" if Path("/usr/sbin/lsof").is_file() else "lsof")
  proc = subprocess.run(
      [lsof_bin, "-nP", "-F", "ptn", f"-iTCP:{port}", "-sTCP:LISTEN"],
      capture_output=True, text=True, timeout=5.0, check=False,
  )
  ```
  `p<pid>`・`t<IPv4|IPv6>`・`n<endpoint>` を順に読み、`_split_netstat_endpoint` で得た `addr == "*"` の場合は `t == "IPv4"` なら `"0.0.0.0"`、`t == "IPv6"` なら `"::"` に正規化して `allowed_addrs` と照合する。

---

#### M-3. `_inspect_process_posix` が macOS で 80 桁切り詰め・空白パス誤判定を起こし、Linux でも空白入りモデルパスを破壊する
- **重要度:** `major`（macOS 互換・プロセス管理）
- **箇所:** `backend/models/server_process.py:419-469`
- **問題:**
  1. **macOS `ps` の 80 桁切り詰め（443–449 行）:** `ps -p <pid> -o command=` に `-ww` が無いため、macOS（BSD `ps`）では非 TTY 実行時に出力が 80 桁で切り詰められる。`llama-server` の起動コマンドは通常 200 文字を超えるため、`--model`・`--port`・`-ngl` がすべて欠落し、ロールバック（`_capture_previous_server`）・CPU モード判定（`_command_line_is_cpu`）・ポート照合（`_assert_safe_llama_target`）が軒並み機能不全になる。
  2. **macOS 空白入りインストールパスでのプロセス名誤判定（453–463 行）:** `ps -o command=` は引数をクォートなしで空白結合して出力するため、プロジェクトパスに空白を含む場合（例: `/Users/alice/My Drive/PaperBridgeLocal/.../llama-server`）に `shlex.split(out)[0]` が `"/Users/alice/My"` となり、`name = "My"` → `_is_llama_server_process` が `False` になって `LlamaServerSafetyError` でモデル切替不能になる。
  3. **Linux `/proc/<pid>/cmdline` の空白引数破壊（430 行）:** NUL 区切りトークンを `" ".join(tokens)` でクォート無し連結しているため、モデルパスに空白（例: `外部 フォルダ/model.gguf`）が含まれると `_extract_model_path_from_command_line` が途中までしか取得できずロールバックに失敗する。
  4. **権限不足時の安全チェック素通り（461–462 行）:** `_is_pid_running_posix(pid)` が `True`（他ユーザープロセスで `PermissionError` の場合を含む）であっても、`cmdline`・`exe` ともに読み取れないと `None` を返す。呼び出し側（1117 行目 `if info is None: continue`）はこれを「終了済み」と見なして安全保護（`LlamaServerSafetyError`）をスキップする（Windows 側 517–522 行目は `ProcessInfo(pid, name="unknown")` を返して安全側で拒否している）。
- **修正案:**
  - Linux: `Path("/proc").is_dir()` で分岐し（PID 消滅レース時に不要な `ps` を呼ばない）、`cmd_line = shlex.join(tokens)` とする。`_tokenize_command_line`（123 行）も POSIX 時は `posix=True` でパースする。
  - macOS: `ps -ww -p <pid> -o comm=`（実行ファイルパスのみ）で `exe_path` / `name` を取得し、`ps -ww -p <pid> -o args=` で無制限幅のコマンドラインを取得する（さらに正確にする場合は `ctypes` で `libproc.dylib` の `proc_pidpath` を利用）。
  - 生存確認済み PID でメタデータが取得できない場合は `None` ではなく `ProcessInfo(pid=int(pid), name="unknown")` を返す。

---

#### M-4. POSIX の `_can_bind_port` が `SO_REUSEADDR` 未設定のため、`TIME_WAIT` 残存時にモデル切替がタイムアウト失敗する
- **重要度:** `major`（プロセス管理）
- **箇所:** `backend/models/server_process.py:613-630`
- **問題:**
  ```python
  if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
      sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
  sock.bind((bind_host, port))
  ```
  `llama-server` 側が接続を先に閉じた直後や Keep-Alive 接続維持中に `SIGTERM` で終了すると、カーネルは `127.0.0.1:<port>` を `TIME_WAIT` 状態（Linux で最大 60 秒）に保持する。POSIX で `SO_REUSEADDR` を付けずに `bind()` すると `TIME_WAIT` のみでも `Errno 98: Address already in use` で失敗する（実機再現済み）。その結果、待受プロセスが存在しないにもかかわらず `_wait_for_port_release` が 10 秒間リトライして `LlamaServerLaunchError` でモデル切替を中断してしまう。
  なお POSIX における `SO_REUSEADDR` は Windows と異なり、実際に `LISTEN` 中のソケットが存在すれば引き続き `EADDRINUSE` で失敗することも実機検証済みである（かつ 614 行目で待受 PID の有無も事前チェック済み）。
- **修正案:**
  ```python
  if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
      sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
  elif os.name != "nt":
      sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
  ```

---

#### M-5. `_resolve_server_executables_posix` が Linux CPU バイナリ（`b12167-ubuntu-x64`）を GPU（Vulkan）候補に誤分類する
- **重要度:** `major`（プロセス管理）
- **箇所:** `backend/models/server_process.py:658-663, 150`（参照: `scripts/setup_wizard.sh:68, 75`）
- **問題:**
  `scripts/setup_wizard.sh:68, 75` が配置する Linux CPU 専用ビルドのディレクトリ名は `b12167-ubuntu-x64` / `b12167-ubuntu-arm64` であり、`"cpu"` という文字列を含まない。684–690 行目のディレクトリ走査では「`"vulkan"` → GPU、`"macos"` → 兼用、その他 → CPU」と正しく分類しているが、直前の 658–663 行目では:
  ```python
  for cand in (preferred_exe, state_exe):
      if cand is not None:
          if "cpu" in cand.parent.name.lower():
              cpu_candidates.append(cand)
          else:
              vulkan_candidates.append(cand)
  ```
  と `"cpu"` の有無だけで振り分けている。このため、CPU 版 `b12167-ubuntu-x64/llama-server` が稼働中または `llama_server_state.json` に記録されている状態で（かつ `PAPERBRIDGE_LLAMA_SERVER_EXE` 未設定時に）モデル切替を行うと、CPU 専用バイナリが `vulkan_candidates` に混入し、`compute_mode="vulkan"`（`-ngl 99`）として誤選択される。また 150 行目の `_command_line_is_cpu` も `b12167-ubuntu-x64` をパス名から CPU と判定できない。
- **修正案:**
  658–663 行目と 684–690 行目で分類ロジックを共通化し、`parent.name.lower()` に `"vulkan"` を含む場合のみ GPU、`"macos"` を含む場合は GPU/CPU 兼用、それ以外は CPU 候補に分類する（`_command_line_is_cpu` も POSIX では `"vulkan"`・`"macos"` を含まない `tools/llama.cpp/` 配下ビルドを CPU とみなす）。

---

#### M-6. `scripts/setup_wizard.sh` に `llama.cpp` バイナリの SHA-256 検証が無く、キャッシュ破損・バージョン更新時の再実行耐性にも欠陥がある
- **重要度:** `major`（安全性・堅牢性）
- **箇所:** `scripts/setup_wizard.sh:100-109, 117-125, 144-156, 181-205`
- **問題:**
  1. **チェックサム検証の完全欠如（188–192 行）:** Windows 版 `scripts/setup_wizard.ps1:87-124` は `uv`・`node`・`llama_vulkan`・`llama_cpu` の全 4 バイナリを固定 SHA-256 とバイト長で検証しているが、`setup_wizard.sh` の `install_llama()` は `llama.cpp` アーカイブのチェックサムを一切検証せずに展開・実行する。`b12167` は固定タグであるにもかかわらず検証を省いている。
  2. **キャッシュファイル名にバージョンが無く再実行時に破損・旧版が居座る（117, 146, 122, 149 行）:** `uv-${UV_TRIPLE}.tar.gz` と `SHASUMS256.txt` にバージョン番号が無いため、将来のバージョン更新時に旧キャッシュがそのまま再利用される。また 122・149 行目でチェックサム不一致時に破損キャッシュを削除せず `die` するため、`--force-tools` なしでは再実行しても同じ破損ファイルで永遠に失敗する。
  3. **`grep` の `pipefail` 早期中断と正規表現ドット（147 行）:** `grep " ${NODE_ASSET}\$" "${DOWNLOADS}/SHASUMS256.txt" | awk '{print $1}'` は `set -euo pipefail` 下で該当行が無いと 149 行目のエラーメッセージを表示せず終了する（またファイル名中の `.` が任意文字にマッチする）。
- **修正案:**
  - `llama.cpp b12167` 各 6 アセット（および可能なら `uv`・`node` も）の既知 SHA-256 をスクリプト内にピン留めし、`install_llama` で検証する。
  - キャッシュ名に `${UV_VERSION}`・`${NODE_VERSION}` を含め（例: `uv-${UV_VERSION}-${UV_TRIPLE}.tar.gz`、`SHASUMS256-${NODE_VERSION}.txt`）、検証不一致時は破損ファイルを `rm -f` してから `die` する。
  - 147 行目は `EXPECTED="$(awk -v f="${NODE_ASSET}" '$2 == f {print $1; exit}' "${DOWNLOADS}/SHASUMS256.txt")"` に変更する。

---

#### M-7. `scripts/launcher.sh` のトラップ・子プロセス管理・macOS bash 3.2 空配列展開に複数の重大な不具合がある
- **重要度:** `major`（シェルスクリプト堅牢性・macOS 互換・安全性）
- **箇所:** `scripts/launcher.sh:60-66, 74-88, 123-132, 136-162`
- **問題:**
  1. **`Ctrl+C` で終了せず CPU フォールバック起動へ暴走する（62–66, 123–128 行）:** `cleanup()` が `exit` せず、`trap cleanup EXIT INT TERM` としているため、`if ! start_llama ...`（`if` 条件内は `set -e` 無効）の待機中に `Ctrl+C`（`SIGINT`）を押すと、`cleanup` が GPU 版を kill した直後に `start_llama` が return 1 して後続の CPU フォールバックと `uvicorn` 起動へ進んでしまう（実機再現済み）。通常終了時も `INT`/`TERM` と `EXIT` で `cleanup` が 2 回実行される。
  2. **macOS bash 3.2 空配列クラッシュ & プロセス置換のエラー握り潰し（74–86 行）:** `while ... done < <(... llama-args ...)` は `<(...)` 側の終了コードを `set -euo pipefail` でも完全に無視する。`paperbridge_cli.py llama-args` が失敗（終了コード 3 等）して `args` が空配列になると、macOS 標準の bash 3.2（+ `set -u`）では 86 行目の `"${args[@]}"` が **`args[@]: unbound variable`** でクラッシュし、Linux bash 5 では引数なしで `llama-server` を起動してしまう。
  3. **モデル切替後の `LLAMA_PID` 孤立および PID 再利用リスク（60–66 行）:** Web UI からモデルを切り替えると `LlamaServerProcessManager` が元の `LLAMA_PID` を停止し、独立セッション（`start_new_session=True`）で新 `llama-server` を起動する。その後ターミナルで `Ctrl+C` を押しても、`cleanup()` は古い `LLAMA_PID`（最悪の場合別プロセスに再利用された PID）へ `kill` を送るだけで、新 `llama-server` は終了せず孤立する。
  4. **バックエンド起動タイムアウト未検出・`PAPERBRIDGE_PORT` 未連携・ポート競合誤認（137–161 行）:**
     - 147–158 行目の 60 秒待機ループはタイムアウトしても `break` せずに正常起動扱いとなりブラウザを開く。
     - `BACKEND_PORT` が別サービスに占有されていると `uvicorn` 終了前に別サービスへ `curl` が成功して誤認する。
     - 137–142 行目で `PAPERBRIDGE_PORT="${BACKEND_PORT}"` を `uvicorn` に渡していないため、`--port 8081` 指定時に `AppConfig.port` が既定の `8080` のままになり、自己アップデート時に誤ったポートを待機する。
  5. **GPU タイムアウト後のポート解放待ち欠如（126–128 行）:** GPU 版がタイムアウトして `kill "${LLAMA_PID}"` した直後に終了・ポート解放を待たず CPU 版を起動するため `Address already in use` で失敗し得る。
- **修正案:**
  - トラップを分離して二重実行防止フラグと明示的終了を入れる:
    ```bash
    CLEANED=0
    cleanup() {
      [ "${CLEANED}" -eq 1 ] && return 0
      CLEANED=1
      [ -n "${BACKEND_PID}" ] && kill "${BACKEND_PID}" 2>/dev/null || true
      # 自身が起動し生存確認済みの LLAMA_PID（または state ファイル照合経由の安全停止）を停止
      [ -n "${LLAMA_PID}" ] && kill "${LLAMA_PID}" 2>/dev/null || true
    }
    trap 'cleanup; exit 130' INT
    trap 'cleanup; exit 143' TERM
    trap 'cleanup; exit 129' HUP
    trap cleanup EXIT
    ```
    さらに `paperbridge_cli.py` に安全な `stop-llama` サブコマンド（`LlamaServerProcessManager.stop_running_server()` 呼び出し）を追加して `cleanup()` から呼べば、モデル切替後の新 `llama-server` も安全に停止でき、PID 再利用リスクも排除できる。
  - `llama-args` は先に変数へ格納して終了コードを検証し（`RAW_ARGS="$("${VENV_PY}" ...)" || return 1`）、`[ "${#args[@]}" -gt 0 ] || return 1` を確認する。
  - `PAPERBRIDGE_PORT="${BACKEND_PORT}"` を `uvicorn` の環境変数に追加し、起動確認ループでは `kill -0 "${BACKEND_PID}"` 確認と `ready=1` フラグによるタイムアウト時 `die` を実装する。

---

#### M-8. `scripts/apply_update.sh` の更新安全性・完全性の欠陥（`LLAMA_PORT` 未待機・detached HEAD・`.env` 保護漏れ・`npm ci` 欠如）
- **重要度:** `major`（アップデーター・安全性）
- **箇所:** `scripts/apply_update.sh:80-146, 169-180`
- **問題:**
  1. **`--llama-port` を受け取るだけで解放待機していない（13, 24, 94–99 行）:** Windows 版 `scripts/apply_update.ps1:657` は `BackendPort`・`LlamaPort` の両方を待機するが、`apply_update.sh` は `LLAMA_PORT` を一切参照しない。`llama-server` の停止完了前に再起動へ進む競合が起こり得る。
  2. **`git checkout -q "${TARGET_SHA}"` がリポジトリを detached HEAD 状態にする（106–107 行）:** `backend/updater/manager.py:443, 507-508` は更新確認後に毎回 40 桁 SHA を `--target-commit-sha` で渡すため、Git 導入環境で自己アップデートすると常に `HEAD detached` になり、ローカル `main` ブランチが進まず以後の手動 `git pull` が破綻する。
  3. **保護対象 `.env` の除外範囲が Windows 版より狭い（139 行）:** `--exclude='./.env*'` はプロジェクトルート直下しか除外しないため、`backend/.env` や `frontend/.env.local` 等のサブディレクトリ `.env` を保護できない（一方、保護不要な `.env.example` は除外される。`scripts/apply_update.ps1:295-300` は全階層の `.env` / `.env.*`（`.env.example` を除く）を保護）。
  4. **ZIP 更新で `TARGET_SHA` 未指定時に `.paperbridge_version.json` が更新されない（144, 150 行）:** `apply_update.ps1:535` にある GitHub API からのフォールバック SHA 取得が無いため、確認を経ず適用すると更新後もバージョンが古いまま残る。
  5. **`package-lock.json` 更新時の `npm ci` 欠如と `TMP_DIR` リーク（115–145, 175–180 行）:** `npm run build` のみ実行し依存追加時の `npm ci` や `npm_config_cache` 設定を行わない。また ZIP 展開・コピー途中で `fail()` した際に `TMP_DIR` が削除されず `/tmp` に残留する。
- **修正案:**
  - `port_in_use` を Python ソケットチェック（`127.0.0.1` / `::1` 両対応）に置換し、`BACKEND_PORT` と `LLAMA_PORT` の両方を待機する。
  - Git 更新は `git -C "${PROJECT_ROOT}" checkout -q "${BRANCH}" && git -C "${PROJECT_ROOT}" merge --ff-only "${TARGET_SHA:-origin/${BRANCH}}"` とし、ブランチを保ったまま fast-forward する。
  - ZIP 展開・保護除外上書き・実行権限復元は `tar` パイプではなく Python で `apply_update.ps1:259-305` と完全同一の `is_protected_relative_path()` を用いて実装し、`trap 'rm -rf "${TMP_DIR:-}"' EXIT` で一時領域を必ず清掃する。
  - `frontend/package-lock.json` のハッシュが `.runtime_tools/frontend-install.stamp` と異なる場合は `npm_config_cache="${PROJECT_ROOT}/.runtime_tools/npm-cache"` を付けて `npm ci` 後に `npm run build` を実行する。

---

#### M-9. `scripts/paperbridge_cli.py` の `NO_PROXY` サニタイズがポート付き・CIDR 付き IPv6 を見逃し、バックエンド本体にも未適用
- **重要度:** `major`（安全性・ネットワーク互換性）
- **箇所:** `scripts/paperbridge_cli.py:39-62`
- **問題:**
  ```python
  fixed = [
      e[1:-1] if e.startswith("[") and e.endswith("]") else e
      for e in entries
  ]
  ```
  本環境の `httpx 0.28.1` で実測した結果、以下が判明した:
  - `NO_PROXY="[::1]"` → `"::1"` は正常動作（`URLPattern('all://[::1]')`）。
  - **`NO_PROXY="[::1]:8000"`**（ポート付き角括弧 IPv6）は `endswith("]")` が `False` となり素通りし、**`httpx.InvalidURL: Invalid port: ':1]:8000'`** でクラッシュする。
  - **`NO_PROXY="[::1]/128"`**（CIDR 付き角括弧 IPv6）も素通りし、**`httpx.InvalidURL: Invalid port: ':1]'`** でクラッシュする（なお `::1/128` 自体も `httpx 0.28.1` ではエラー）。
  - `NO_PROXY="[]"` が空文字 `""` に変換されて残る。
  - さらに 62 行目で **モジュール import 時に無条件で `os.environ` を書き換える** 副作用がある一方、バックエンド本体（`backend/api/app.py` 等）には同じサニタイズが無いため、`docs/SETUP_POSIX.md:354` の手動 `uvicorn` 起動時に `NO_PROXY=[::1]` があると `httpx` がクラッシュする。
- **修正案:**
  `ipaddress.ip_address` と正規表現で厳密にパースする共通関数を `backend/` 側（例: `backend/config.py` または専用ユーティリティ）に置き、`paperbridge_cli.py` では `main()` 先頭、バックエンドでは起動時に呼び出す:
  - `[<ipv6>]` → `<ipv6>`（`ip_address` で IPv6 検証済みのみ）
  - `[<ipv6>]:<port>` → `all://[<ipv6>]:<port>`（`httpx 0.28.1` で `('all://[::1]:8000', '::1', 8000)` として正常受理されることを検証済み）
  - `httpx` が解釈不能な IPv6 CIDR エントリ（`[::1]/128` 等）はクラッシュ回避のため除外またはホスト部へフォールバックしログ警告する。

---

#### M-10. `scripts/setup_desktop_shortcut.sh` が日本語 Linux 環境の `xdg-user-dir DESKTOP` を参照せず `~/Desktop` に誤作成する
- **重要度:** `major`（Linux 実用性・シェルスクリプト堅牢性）
- **箇所:** `scripts/setup_desktop_shortcut.sh:16, 27-28`
- **問題:**
  1. 16 行目の `DESKTOP_DIR="${XDG_DESKTOP_DIR:-${HOME}/Desktop}"` はシェル環境変数 `XDG_DESKTOP_DIR` のみを参照する。しかし Ubuntu / Fedora 等の日本語デスクトップ環境（`LANG=ja_JP.UTF-8`）では `XDG_DESKTOP_DIR` は環境変数にエクスポートされておらず、`~/.config/user-dirs.dirs` に `XDG_DESKTOP_DIR="$HOME/デスクトップ"` と保存されており `xdg-user-dir DESKTOP` で取得するのが標準である。現状では日本語環境のユーザーに対し存在しない `~/Desktop` を新規作成してしまい、実際のデスクトップ画面にアイコンが表示されない。
  2. 27 行目の `Exec="${LAUNCHER}"` は freedesktop.org Desktop Entry Specification が要求するダブルクォート内エスケープ（`"`, `` ` ``, `$`, `\` のバックスラッシュ前置、および `%` の `%%` 化）を行っていない。
- **修正案:**
  ```bash
  if command -v xdg-user-dir >/dev/null 2>&1; then
    DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
  fi
  DESKTOP_DIR="${DESKTOP_DIR:-${XDG_DESKTOP_DIR:-${HOME}/Desktop}}"
  ```
  また `Exec=` のパスに対して予約文字（`\`, `"`, `` ` ``, `$`, `%`）をエスケープする。

---

#### M-11. `backend/config.py` の Linux / macOS フォント候補名漏れ・大文字小文字不一致と `_search_font` の優先度逆転・多重走査
- **重要度:** `major`（設定・フォント検出・macOS 互換）
- **箇所:** `backend/config.py:44-149`
- **問題:**
  1. **Linux フォント名不一致（101–120, 140–148 行）:**
     - 106・116 行目の `IPAexMincho.ttf` / `IPAexGothic.ttf` は、Debian/Ubuntu（`fonts-ipaexfont-*`）・Fedora・Arch の実ファイル名 **`ipaexm.ttf` / `ipaexg.ttf`** と不一致であり、大文字小文字を区別する Linux ファイルシステムでは一切ヒットしない。
     - `docs/SETUP_POSIX.md:296` が Fedora 向けに推奨している `google-noto-serif-cjk-jp-fonts` / `google-noto-sans-cjk-jp-fonts` の実ファイル名 **`NotoSerifCJKjp-Regular.otf` / `NotoSansCJKjp-Regular.otf`**（および可変版 `NotoSerifCJK-VF.otf.ttc` / `NotoSansCJK-VF.otf.ttc`）が候補に含まれていない。
     - 103・113 行目の `NotoSerifCJK-Bold.ttc` / `NotoSansCJK-Bold.ttc` が `NotoSerifJP-Regular.otf` / `NotoSansJP-Regular.otf` より上位にあり、本文に太字が誤選択され得る。
  2. **macOS 数式フォント候補漏れと NFD 考慮不足（86–97, 133–138 行）:**
     - macOS Monterey 以降 `/System/Library/Fonts/Supplemental/` に同梱される STIX Two Math は環境により **`STIXTwoMath-Regular.otf`** となる場合がある（Linux の `fonts-stix` も同様）が、`STIXTwoMath.otf` のみでは漏れる。また macOS 標準搭載の **`Apple Symbols.ttf`** も候補に無い。
     - `ヒラギノ明朝 ProN.ttc`・`ヒラギノ角ゴシック W3.ttc` は APFS の直接 `stat()`（`d / name`）では NFC/NFD 正規化が効くものの、HFS+ ボリュームや `rglob()` の Python 文字列比較では濁点（`ギ`/`ゴ`）の NFD 差異で一致しない。
  3. **`_search_font` の優先度逆転と過剰な再帰走査（44–60 行）:**
     - 全候補のフラット検索（46–50 行）を全候補の `rglob`（52–59 行）より先に行うため、例えば低優先度の `TakaoMincho.ttf` が `~/.fonts/` 直下にあると、最優先の `/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc` より先に返されてしまう。
     - `AppConfig()` 初期化ごとに 3 回 `_search_font()` が呼ばれ、1 回あたり最大 `候補数 × ディレクトリ数` 回の全ツリー再帰走査を行う。さらに macOS では `/System/Library/Fonts/Supplemental` が `/System/Library/Fonts` のサブディレクトリであるため `rglob` で二重走査される。
- **修正案:**
  - Linux 候補に `NotoSerifCJKjp-Regular.otf` / `NotoSansCJKjp-Regular.otf`・`NotoSerifCJK-VF.otf.ttc` / `NotoSansCJK-VF.otf.ttc`・`ipaexm.ttf` / `ipaexg.ttf` を追加し、Bold 候補を Regular 候補の末尾へ移動する。
  - macOS・Linux の数式候補に `STIXTwoMath-Regular.otf`、macOS に `Apple Symbols.ttf` を追加する。
  - `_search_font` はディレクトリを 1 パス走査（`os.walk` 等）して `{unicodedata.normalize("NFC", p.name): p}` マップを構築してから `candidates` 順に参照する方式に改め、優先度逆転と多重走査を同時に解消する（Windows `os.name == "nt"` は従来通りフラット検索のみ維持）。

---

#### M-12. `scripts/paperbridge_cli.py` の `active-model` / `launcher-env` / `llama-args` が `reg.is_usable` を検証していない
- **重要度:** `major`（CLI・起動堅牢性）
- **箇所:** `scripts/paperbridge_cli.py:76-93, 114-150`（参照: `backend/models/registry.py:468-475`）
- **問題:**
  `ModelRegistryManager.get_active_model()` は GGUF ファイルが移動・削除・破損して `reg.is_usable == False` になっているモデルでも `(reg, cat)` をそのまま返す。しかし `cmd_active_model`（79 行）、`cmd_llama_args`（119 行）、`cmd_launcher_env`（147 行）はいずれも `reg is None` のみを確認しており、`reg.is_usable` を確認していない。
  その結果、モデルファイルが欠損している状態でも:
  - `setup_wizard.sh:214` は「利用可能なモデルが既に登録されている」と誤判断してモデル導入をスキップする。
  - `launcher.sh:50` は存在しないファイルパスが入った `MODEL_PATH` を有効とみなし、そのまま `llama-server` を起動して失敗する。
- **修正案:**
  `cmd_active_model`・`cmd_llama_args` では `if reg is None or not reg.is_usable:` で終了コード 3 を返し、`cmd_launcher_env` では `MODEL_PATH={q(reg.file_path if (reg and reg.is_usable) else None)}` とする。

---

### Minor（改善が望ましい問題・エッジケース）

#### m-1. `/proc/net/tcp{,6}` 解析のデュアルスタック `[::]` 未検出・エッジケース未防御
- **重要度:** `minor`（プロセス管理）
- **箇所:** `backend/models/server_process.py:311-355`
- **問題:**
  リトルエンディアン Linux の 16 進アドレス変換自体は実機検証で正確（`127.0.0.1`=`0100007F`, `::1`=`00000000000000000000000001000000`, `::ffff:127.0.0.1`=`0000000000000000FFFF00000100007F`, `::`=`00000000000000000000000000000000`）だが、以下の抜けがある:
  1. Linux 既定（`net.ipv6.bindv6only=0`）では `[::]:8000` のデュアルスタック待受が IPv4 `127.0.0.1:8000` への接続を受け付け `bind()` もブロックする（実機確認済み）が、`host="127.0.0.1"` 時に `::` が `allowed_addrs` に含まれないため検出できない。
  2. `_allowed_listen_addresses_for_host` が含む `"0:0:0:0:0:0:0:1"` が `_proc_net_hex_addrs` の `elif addr == "::1"` に書かれていない（現状 `::1` も同時に入るため実害は無いが非対称）。
  3. 350–355 行目で `local.rpartition(":")` の `sep` 確認や `int(port_hex, 16)` の `ValueError` 捕捉、および `parts[9] != "0"` の確認が無い。
  4. ビッグエンディアン環境（稀だが s390x 等）では固定 16 進リテラルが一致しない。
- **修正案:**
  `socket.inet_pton` + `struct.unpack("=I" / "=4I")` でホストエンディアンに自動追従させ、`port_hex` 変換を `try/except ValueError` で囲み `inode != "0"` を条件に加える。デュアルスタック `[::]` についても `host == "127.0.0.1"` 時の検出要否（`bindv6only=0` 確認）を検討する。

---

#### m-2. ゾンビプロセス（`Z` 状態）に対する `_is_pid_running_posix` の生存誤判定と冗長な `SIGTERM`
- **重要度:** `minor`（プロセス管理）
- **箇所:** `backend/models/server_process.py:408-417, 578-599`
- **問題:**
  1. `os.kill(pid, 0)` は既に終了して親に未回収（`<defunct>` / `Z` 状態）のゾンビプロセスに対してもエラーを出さず `True` を返す（`launcher.sh` の `bash` 親は `wait` 中に `SIGCHLD` で自動回収することを実機確認済みだが、非回収親から起動されたサーバーや `_attempt_rollback` タイムアウト後の子プロセス等ではゾンビ化し得る）。
  2. `_stop_llama_process`（578–599 行）でマネージドプロセスに `managed.terminate()`（`SIGTERM`）を送って 3 秒待っても終了しなかった場合、593 行目の `_terminate_pid_posix` が再度 `SIGTERM` を送ってさらに 3 秒待ってから `SIGKILL` するため冗長（計 9 秒待機）。
- **修正案:**
  `_is_pid_running_posix` で Linux は `/proc/<pid>/stat`（最後の `)` の後ろの状態文字が `'Z'` なら `False`）、macOS は `ps -p <pid> -o state=` が `'Z'` 始まりなら `False` を返す。マネージドプロセス終了タイムアウト後は直接 `SIGKILL` へ昇格する。

---

#### m-3. `_resolve_server_executables_posix` が実行権限（`os.X_OK`）を確認せず、`PATH` 上の `llama-server` を常に CPU 扱いする
- **重要度:** `minor`（プロセス管理・macOS 互換）
- **箇所:** `backend/models/server_process.py:676-701`
- **問題:**
  1. 681・697・700 行目が `is_file()` のみで `os.access(p, os.X_OK)` を確認しないため、実行権限の落ちたファイルが選ばれると起動時に `PermissionError` となる。
  2. 692–694 行目で `shutil.which("llama-server")` を `cpu_candidates` のみに追加しているため、macOS で Homebrew（`brew install llama.cpp`、Metal 対応）から導入したバイナリをフォールバック利用しても GPU モード（`-ngl 99`）にならない。
  3. 676 行目の `sorted(...)` は単純な辞書順のため、将来ビルド番号の桁数が変わると新旧順が逆転し得る。
- **修正案:**
  `p.is_file() and os.access(p, os.X_OK)` で判定し、`sys.platform == "darwin"` 時は `shutil.which("llama-server")` を `vulkan_candidates`・`cpu_candidates` の双方に追加する。

---

#### m-4. `scripts/setup_wizard.sh` の `set -euo pipefail` 落とし穴・一時ディレクトリリーク・前提コマンド確認漏れ
- **重要度:** `minor`（シェルスクリプト堅牢性）
- **箇所:** `scripts/setup_wizard.sh:34, 45-46, 153, 190-203, 227-238`
- **問題:**
  1. **194 行目 `find "${tmpdir}" -name "llama-server" -type f | head -n 1`:** `set -euo pipefail` 下で `head -n 1` が先にパイプを閉じると `find` が `SIGPIPE`（終了コード 141）で異常終了し、スクリプト全体が中断するリスクがある（実機検証済み）。
  2. **191–203 行目 `tmpdir` リーク:** `tar`・`find`・`cp` 失敗時に `tmpdir`（数十〜百 MB）が `/tmp` に残留する。
  3. **34 行目 `--model` 引数ガード欠如:** 値なしで `--model` を渡すと `set -u` で `$2: unbound variable` となる。また不正なサイズ名（例: `--model 7b`）を冒頭で検証しないため、ツール 300MB 導入後に 222 行目で初めて失敗する。
  4. **45–46, 153 行目 `xz` 未確認:** Linux では `node-*.tar.xz` 展開に `xz` が必要だが事前確認が無い（最小 Linux 環境で展開時に失敗。`.tar.gz` を使えば `xz` 不要）。
  5. **198 行目 `cp -R`:** macOS BSD `cp` / GNU `cp` の双方で権限・タイムスタンプも保持する POSIX 準拠の `cp -Rp` のほうが安全。
  6. **227–238 行目 `font-check` 失敗時の警告抑止:** `paperbridge_cli.py font-check` が失敗して `'{}'` へフォールバックすると `case` が一致せず警告が出ない。
- **修正案:**
  `find` 結果はループまたは `{ find ... || true; } | head -n 1` で受け、`tmpdir` は関数内/グローバルの `EXIT` トラップで削除する。冒頭で `--model` の `[ $# -ge 2 ]` と `0.8b|2b|8b` バリデーション、`xz`（または Node `.tar.gz` 化）と `sha256sum`/`shasum` 存在確認を追加する。

---

#### m-5. `scripts/launcher.sh` の `eval "$(...)"` 失敗握り潰し・引数チェック不足・macOS フォールバック非対称
- **重要度:** `minor`（シェルスクリプト堅牢性・macOS 互換）
- **箇所:** `scripts/launcher.sh:26-27, 47, 53, 69, 124`
- **問題:**
  1. `eval "$("${VENV_PY}" "${SCRIPT_DIR}/paperbridge_cli.py" launcher-env)"`（47, 53 行）は `paperbridge_cli.py` が非 0 終了しても `eval ""` が終了コード 0 を返すため `set -e` が発火しない（実機検証済み）。特に 53 行目は `RUNTIME_DIR` が 47 行目で設定済みのためエラーが隠蔽される。
  2. 26–27 行目の `--port` / `--llama-port` に `[ $# -ge 2 ]` ガードと数値チェックが無い。また 69・148 行目で使う `curl` の存在確認が無い。
  3. 124 行目の `[ "${CPU_EXE}" != "${CHOSEN_EXE}" ]` により、macOS（Metal/CPU 同一バイナリ）では GPU 起動失敗時に `-ngl 0` で自動リトライしない（一方 `backend/models/server_process.py:1203` は同一バイナリでも `use_cpu=True` でリトライする）。
- **修正案:**
  `ENV_SCRIPT="$("${VENV_PY}" "${SCRIPT_DIR}/paperbridge_cli.py" launcher-env)"` と一時変数に受けてから `eval "${ENV_SCRIPT}"` する。`[ "${CPU_EXE}" != "${CHOSEN_EXE}" ]` 条件を外し、`[ "${USE_CPU}" -eq 0 ] && [ -n "${CPU_EXE}" ]` で macOS でも `-ngl 0` フォールバックを許可する。

---

#### m-6. `scripts/apply_update.sh` のエラー進捗 JSON 不整合・引数ガード欠如・非アトミック書込・`/dev/tcp` の冗長記述
- **重要度:** `minor`（アップデーター・シェルスクリプト堅牢性）
- **箇所:** `scripts/apply_update.sh:21-29, 49-78, 80-83, 151-164`
- **問題:**
  1. `fail()`（73–78 行）が `write_progress 100 "failed" "failed" ...` を呼ぶが、`write_progress` 内の `"error"` フィールドが常に `""`（61 行）固定であり、失敗にもかかわらず `"percent": 100` が書き込まれる（Windows 版 `apply_update.ps1:713` は直前パーセントと `ErrorMessage` を保持）。
  2. 21–28 行目の引数パースに `[ $# -ge 2 ]` ガードが無い（`set -u` でクラッシュ）。
  3. 81 行目 `(exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null && { exec 3>&- 3<&-; return 0; }` はサブシェル終了で既に閉じている FD 3 を親シェルで閉じようとしており無意味。また `--disable-net-redirections` でビルドされた bash では `/dev/tcp` が常に失敗し「ポート空き」と誤判定する。
  4. 162 行目の `.paperbridge_version.json` 書き込みが `tmp + os.replace` のアトミック書込になっていない。
- **修正案:**
  `write_progress` に `error` 引数（第 5 引数）と直前進捗保持を追加し、`port_in_use` を Python ソケット確認へ置換し、`.paperbridge_version.json` も一時ファイル＋`os.replace` で書き込む。

---

#### m-7. `scripts/paperbridge_cli.py` のライセンス同意プロンプトが `stdout` へ出力され `EOFError` / `KeyboardInterrupt` が未処理
- **重要度:** `minor`（CLI 堅牢性）
- **箇所:** `scripts/paperbridge_cli.py:204-243`
- **問題:**
  187–195 行目はライセンス情報を `stderr` へ出力しているが、204 行目の `input("上記の利用条件に同意しますか？ [y/N]: ")` はプロンプトを `stdout` へ書くため、結果 JSON（231 行目）を標準出力から機械処理する場合に文字列が混ざる。また Ctrl+D（`EOFError`）やダウンロード中の Ctrl+C（`KeyboardInterrupt`）を捕捉しておらず、トレースバックが出てダウンロードジョブのキャンセル（`manager.cancel_download`）も呼ばれない。
- **修正案:**
  プロンプトを `stderr` へ出力して `sys.stdin.readline()` を読み、`EOFError` は同意拒否（終了コード 4）、ダウンロード中の `KeyboardInterrupt` は `manager.cancel_download(job.download_id)` を呼んで終了コード 130 で終了する。

---

#### m-8. 新規 POSIX 実装に対するユニットテストカバレッジがほぼ皆無
- **重要度:** `minor`（テスト品質）
- **箇所:** `tests/unit/test_llama_server_process_manager.py:360-404`, `tests/unit/test_system_updater.py:158-165, 261-304`
- **問題:**
  テスト変更は既存テストが POSIX 環境で失敗しないよう条件分岐・緩和したのみであり、新規追加された POSIX 実装本体を直接検証するテストが 1 件も存在しない:
  - `_proc_net_hex_addrs` / `_listening_pids_from_proc_net`（IPv4/IPv6 `/proc/net/tcp{,6}` モック）
  - `_listening_pids_from_lsof`（macOS `lsof` の `127.0.0.1:8000`・`*:8000`・`[::1]:8000`）
  - `_inspect_process_posix`（Linux 空白パス、macOS `ps` 出力）
  - `_resolve_server_executables_posix`（`b12167-ubuntu-vulkan-x64`・`b12167-ubuntu-x64`・`b12167-macos-arm64`）
  - `_terminate_pid_posix`（`SIGTERM` → `SIGKILL` 昇格、`pid <= 0` 拒否）
  - `_default_spawn_detached` の POSIX 実プロセス起動確認（Windows 専用テスト `test_default_spawn_detached_executes_powershell_script_on_windows` に対応する POSIX テストが無い）
  - `backend/config.py` の POSIX / macOS フォント検出
  - `scripts/paperbridge_cli.py` の全サブコマンドおよび `_sanitize_no_proxy_env`

  実際に今回検出した B-2・M-2・M-3・M-5・M-9 はいずれも単体テストがあれば即座に発見できた不具合である。
- **修正案:**
  上記のモック・単体テスト（特に `lsof`・`/proc/net/tcp6`・`paperbridge_cli.py`・POSIX `_default_spawn_detached`）を追加する。

---

#### m-9. `backend/config.py` の Windows フォント未検出時 `rglob` 変化および POSIX での `LOCALAPPDATA` 参照
- **重要度:** `minor`（Windows 互換・設定）
- **箇所:** `backend/config.py:20-23, 44-60`
- **問題:**
  1. Windows 側で候補フォントが 1 件も見つからない場合、変更前はフラット検索のみで即 `None` を返していたが、変更後は 52–59 行目の `rglob` ループへ入り `C:\Windows\Fonts` を候補数回再帰走査する。通常は候補が見つかるため実害はほぼ無いが、不要な挙動差である。
  2. 20 行目の `local_app_data = os.environ.get("LOCALAPPDATA", "")` が `os.name == "nt"` で限定されていないため、WSL（`WSLENV` 経由）等で `LOCALAPPDATA` が環境変数に引き継がれた POSIX 環境では、意図せず Windows 側ディレクトリを参照し得る。
- **修正案:**
  `LOCALAPPDATA` 参照を `if os.name == "nt":` 内に限定し、`_search_font` の再帰探索も `os.name != "nt"` に限定する。

---

### Nit（軽微な改善・仕上げ）

#### N-1. POSIX 環境でのエラー・状態文言に `llama-server.exe`・`Vulkan GPU` が残存
- **重要度:** `nit`
- **箇所:** `backend/models/server_process.py:560, 1148, 1253`
- **問題:**
  Linux / macOS 上でも `llama-server.exe ではないため自動終了できません。`（560 行、注: `tests/unit/test_llama_server_process_manager.py:407` のアサーションも同時更新要）、`llama-server.exe が見つかりませんでした。`（1148 行）、macOS の Metal 実行時にも `Vulkan GPU (-ngl 99)`（1253 行）と表示される。
- **修正案:**
  OS に応じてバイナリ表示名（`llama-server.exe` / `llama-server`）および macOS 時の GPU ラベル（`Metal GPU`）を出し分ける。

#### N-2. ルート 4 スクリプトのシンボリックリンク起動・`cd` 失敗ガード・macOS Finder 起動体験
- **重要度:** `nit`
- **箇所:** `初回セットアップ.sh:3`, `起動する.sh:3`, `CPUモードで起動.sh:3`, `デスクトップにショートカットを作成.sh:3`
- **問題:**
  4 ファイルともクォート・`exec bash`・`"$@"` 転送は適切だが、`dirname "${BASH_SOURCE[0]}"` はシンボリックリンクを辿らないため `~/bin/` 等へリンクを張ると動作しない。また `set -euo pipefail` が無く `cd` 失敗時に `/scripts/...` を実行しようとする。加えて macOS では `.sh` を Finder からダブルクリックするとエディタが開く（ターミナル実行させるには `.command` 拡張子が一般的）。
- **修正案:**
  先頭に `set -euo pipefail` を追加し、必要であれば POSIX 互換の `while [ -L "$SRC" ]` ループでシンボリックリンク解決を行う。

#### N-3. `UV_CACHE_DIR` のプロジェクトローカル化と macOS quarantine 解除対象の一貫性
- **重要度:** `nit`
- **箇所:** `scripts/setup_wizard.sh:130-135, 200-202`
- **問題:**
  `npm_config_cache` は `.runtime_tools/npm-cache` に分離しているが `UV_CACHE_DIR` は未設定のため `~/.cache/uv`（macOS は `~/Library/Caches/uv`）へキャッシュが作られる。また macOS の `xattr -dr com.apple.quarantine` は `tools/llama.cpp/` のみで `uv`・`node` には実行していない。
- **修正案:**
  `export UV_CACHE_DIR="${RUNTIME_TOOLS}/uv-cache"` を追加し、macOS では `${UV_DIR}`・`${NODE_DIR}` に対してもベストエフォートで `xattr -dr com.apple.quarantine` を実行する。

#### N-4. `scripts/launcher.sh` による `NO_PROXY` の無条件上書き
- **重要度:** `nit`
- **箇所:** `scripts/launcher.sh:38-39`
- **問題:**
  `export NO_PROXY="localhost,127.0.0.1,::1"` が既存の企業プロキシ除外設定を完全に上書きする。
- **修正案:**
  既存の `NO_PROXY` を角括弧サニタイズしたうえで `localhost,127.0.0.1,::1` が未含なら追記する方式にすると既存ネットワーク環境を壊さない。

#### N-5. `tests/unit/test_system_updater.py` の欠損スクリプト名アサーション緩和
- **重要度:** `nit`
- **箇所:** `tests/unit/test_system_updater.py:302`
- **問題:**
  `match="apply_update.ps1"` から `match="apply_update"` へ緩和されたため、Windows で誤って `.sh` を探すバグ（または逆）を検知できない。
- **修正案:**
  `expected = "apply_update.ps1" if os.name == "nt" else "apply_update.sh"` として `match=re.escape(expected)` で厳密検証する。

---

## 3. Windows 回帰チェック結果

以下の全変更ファイルの差分を精査し、Windows（`os.name == "nt"`）での挙動を検証した。

| ファイル | Windows 回帰の有無 | 根拠 |
|---|---|---|
| `backend/models/server_process.py` | **回帰なし** | 新規 POSIX 処理はすべて `if os.name != "nt":` で分離。`_spawn_llama_process` の `creationflags`（`CREATE_NEW_PROCESS_GROUP \| CREATE_NO_WINDOW`）、`netstat -ano`、`tasklist`、PowerShell `Win32_Process`、`taskkill.exe /PID ... /T /F`、実行ファイル解決パスはすべて不変。`_is_llama_server_process` が `llama-server` も受理する点も Windows で実害なし。 |
| `backend/updater/manager.py` | **回帰なし** | `_default_spawn_detached` の `creationflags`、`apply_update` の `apply_update.ps1` 選択および `powershell.exe` 引数配列は変更前と完全一致。 |
| `backend/config.py` | **実質回帰なし**（軽微差 1 件: m-9） | Windows フォントディレクトリ（`%SystemRoot%\Fonts`）と日本語・数式フォント候補リストは完全一致。全候補欠損時のみ `rglob` が追加実行される点のみ軽微差（m-9）。 |
| `tests/unit/test_llama_server_process_manager.py` | **回帰なし** | `if os.name == "nt":` 分岐で既存の `taskkill.exe` 検証を完全維持。 |
| `tests/unit/test_system_updater.py` | **回帰なし**（軽微差 1 件: N-5） | `_write_apply_script` が Windows では `apply_update.ps1` を生成し、Windows 専用 `test_default_spawn_detached_executes_powershell_script_on_windows` もそのまま維持。 |

---

## 4. 修正優先度ロードマップ

1. **最優先（Blocker 解消 — マージ前必須）:**
   - **B-1:** `scripts/apply_update.sh:186` の `setsid` を Python `start_new_session=True` 起動へ置換し、`--port`・`--llama-port`・`PAPERBRIDGE_RUNTIME_DIR` を引き継ぐ。
   - **B-2:** `scripts/paperbridge_cli.py:173` の `entry.is_usable()` を `entry.is_usable` に修正し、必要時アクティブ化を行う。
   - **B-3:** `scripts/apply_update.sh:119-143, 185` の ZIP 展開・上書きで全 `.sh` スクリプトの実行権限を復元する。
2. **高優先（Major 解消 — Linux / macOS 実用化のため）:**
   - **M-1〜M-5:** `backend/models/server_process.py` の `pid <= 0` ガード、`lsof -F ptn` と `*:port` 対応、macOS `ps -ww`＋`comm=` と Linux `shlex.join`、POSIX `SO_REUSEADDR`、`b12167-ubuntu-x64` の CPU 分類統一。
   - **M-6:** `scripts/setup_wizard.sh` への `llama.cpp b12167` SHA-256 固定検証とバージョン付きキャッシュ管理。
   - **M-7, M-8, M-9, M-12:** `launcher.sh` のトラップ・bash 3.2 空配列・`PAPERBRIDGE_PORT` 修正、`apply_update.sh` の `LLAMA_PORT` 待機・non-detached git pull・全階層 `.env` 保護、`paperbridge_cli.py` の `NO_PROXY` と `is_usable` 修正。
   - **M-10, M-11:** `setup_desktop_shortcut.sh` の `xdg-user-dir DESKTOP` 対応と `backend/config.py` の Linux/macOS フォント候補・探索ロジック改善。
3. **中優先（テスト補強と仕上げ）:**
   - **m-1〜m-9, N-1〜N-5:** 新規 POSIX コード・`paperbridge_cli.py` のユニットテスト群追加と各種堅牢性・文言の仕上げ。
