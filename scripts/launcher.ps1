# PaperBridge Local - Runtime Launcher & Process Lifecycle Manager
param(
    [switch]$UseCpuInference = $false,
    [int]$BackendPort = 8080,
    [int]$LlamaPort = 8000,
    [string]$UserDataDir = "",
    [switch]$NoBrowser = $false,
    [switch]$ConsoleDiagnostic = $false,
    [string]$ShutdownSignalFile = ""
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Net.ServicePointManager]::SecurityProtocol = [System.Net.SecurityProtocolType]::Tls12

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
. (Join-Path $ScriptDir "model_registry_common.ps1")
$ProgressCommonScript = Join-Path $ScriptDir "progress_window_common.ps1"
if (Test-Path -LiteralPath $ProgressCommonScript) {
    . $ProgressCommonScript
}
$FrontendDistIndex = Join-Path $ProjectRoot "frontend\dist\index.html"
$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$VulkanServerExe = Join-Path $ProjectRoot "tools\llama.cpp\b12167-vulkan-x64\llama-server.exe"
$CpuServerExe = Join-Path $ProjectRoot "tools\llama.cpp\b12167-cpu-x64\llama-server.exe"

$RuntimeProfilePath = Join-Path $ProjectRoot ".runtime_tools\runtime_profile.json"
$profileUserDataDir = ""
if (Test-Path -LiteralPath $RuntimeProfilePath) {
    try {
        $prof = Get-Content -LiteralPath $RuntimeProfilePath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($prof -and -not [string]::IsNullOrWhiteSpace($prof.UserDataDir)) {
            $profileUserDataDir = [string]$prof.UserDataDir
        }
    } catch {}
}

if ([string]::IsNullOrWhiteSpace($UserDataDir)) {
    if (-not [string]::IsNullOrWhiteSpace($env:PAPERBRIDGE_RUNTIME_DIR)) {
        $UserDataDir = $env:PAPERBRIDGE_RUNTIME_DIR
    } elseif (-not [string]::IsNullOrWhiteSpace($profileUserDataDir)) {
        $UserDataDir = $profileUserDataDir
    } elseif (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
        $UserDataDir = Join-Path $env:LOCALAPPDATA "PaperBridgeLocal"
    } else {
        throw "LOCALAPPDATA 環境変数が取得できませんでした。"
    }
}

$LogsDir = Join-Path $UserDataDir "logs"
$LauncherLogPath = Join-Path $LogsDir "launcher.log"
$EdgeProfileDir = Join-Path $UserDataDir "edge_profile"
$UpdateSignalPath = Join-Path $UserDataDir ".update_in_progress"
$StartupProgressPath = Join-Path $UserDataDir "startup_progress.json"
$script:ShowStartupUi = (-not $NoBrowser) -and (-not $ConsoleDiagnostic)
$script:StartupProgressHandle = $null
$script:LastStartupPercent = 0

foreach ($d in @($UserDataDir, $LogsDir, $EdgeProfileDir)) {
    if (-not (Test-Path -LiteralPath $d)) {
        New-Item -ItemType Directory -Path $d -Force | Out-Null
    }
}

function Write-LaunchLog {
    param([string]$Message, [string]$Level = "INFO")
    $ts = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
    $line = "[$ts] [$Level] $Message"
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    $sw = New-Object System.IO.StreamWriter($LauncherLogPath, $true, $utf8NoBom)
    try {
        $sw.WriteLine($line)
    } finally {
        $sw.Close()
    }
    if ($ConsoleDiagnostic -or $NoBrowser) {
        Write-Host $line
    }
}

function Start-StartupSplashIfEnabled {
    param(
        [int]$Percent = 5,
        [string]$Message = "起動環境を準備しています...",
        [string]$Detail = "しばらくお待ちください"
    )
    if (-not $script:ShowStartupUi) { return }
    if ($script:StartupProgressHandle -and $script:StartupProgressHandle.IsActive) { return }
    if (Get-Command Start-PaperBridgeProgressWindow -ErrorAction SilentlyContinue) {
        $script:StartupProgressHandle = Start-PaperBridgeProgressWindow `
            -Title "PaperBridge Local - 起動中" `
            -HeaderText "PaperBridge Local を起動しています" `
            -InitialMessage $Message `
            -InitialDetail $Detail `
            -InitialPercent $Percent `
            -LogPath $LauncherLogPath
    }
}

function Close-StartupSplashSafe {
    if ($script:StartupProgressHandle -and (Get-Command Close-PaperBridgeProgressWindow -ErrorAction SilentlyContinue)) {
        Close-PaperBridgeProgressWindow -Handle $script:StartupProgressHandle
    }
    $script:StartupProgressHandle = $null
}

function Report-StartupProgress {
    param(
        [int]$Percent,
        [string]$Stage,
        [string]$Message,
        [string]$Detail = "",
        [string]$Status = "starting",
        [string]$ErrorMessage = ""
    )
    $clamped = [Math]::Max(0, [Math]::Min(100, $Percent))
    $script:LastStartupPercent = $clamped
    if (Get-Command Write-PaperBridgeProgressFile -ErrorAction SilentlyContinue) {
        Write-PaperBridgeProgressFile `
            -FilePath $StartupProgressPath `
            -Percent $clamped `
            -Stage $Stage `
            -Status $Status `
            -Message $Message `
            -Detail $Detail `
            -ErrorMessage $ErrorMessage `
            -LogPath $LauncherLogPath
    }
    if ($script:StartupProgressHandle -and $script:StartupProgressHandle.IsActive -and (Get-Command Update-PaperBridgeProgressWindow -ErrorAction SilentlyContinue)) {
        Update-PaperBridgeProgressWindow `
            -Handle $script:StartupProgressHandle `
            -Percent $clamped `
            -Message $Message `
            -Detail $Detail `
            -Status $Status
    }
}

function Show-UserError {
    param(
        [string]$Title,
        [string]$Message,
        [switch]$SkipProgressWrite = $false
    )
    Close-StartupSplashSafe
    if (-not $SkipProgressWrite) {
        Report-StartupProgress `
            -Percent $script:LastStartupPercent `
            -Stage "failed" `
            -Message $Title `
            -Detail $Message `
            -Status "failed" `
            -ErrorMessage $Message
    }
    Write-LaunchLog "$($Title): $Message" "ERROR"
    if (-not $NoBrowser) {
        [System.Windows.Forms.MessageBox]::Show($Message, $Title, [System.Windows.Forms.MessageBoxButtons]::OK, [System.Windows.Forms.MessageBoxIcon]::Error) | Out-Null
    } else {
        Write-Error "$($Title): $Message"
    }
}

# Add Win32 Process Group & StdIO Redirection Helper for Graceful Shutdown
Add-Type -TypeDefinition @"
using System;
using System.IO;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;

public static class PaperBridgeWin32 {
    public const uint CREATE_NEW_PROCESS_GROUP = 0x00000200;
    public const uint CREATE_NO_WINDOW = 0x08000000;
    public const uint STARTF_USESHOWWINDOW = 0x00000001;
    public const uint STARTF_USESTDHANDLES = 0x00000100;
    public const short SW_HIDE = 0;
    public const int CTRL_BREAK_EVENT = 1;
    public const uint HANDLE_FLAG_INHERIT = 0x00000001;

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public struct STARTUPINFO {
        public uint cb;
        public string lpReserved;
        public string lpDesktop;
        public string lpTitle;
        public uint dwX;
        public uint dwY;
        public uint dwXSize;
        public uint dwYSize;
        public uint dwXCountChars;
        public uint dwYCountChars;
        public uint dwFillAttribute;
        public uint dwFlags;
        public short wShowWindow;
        public short cbReserved2;
        public IntPtr lpReserved2;
        public IntPtr hStdInput;
        public IntPtr hStdOutput;
        public IntPtr hStdError;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct PROCESS_INFORMATION {
        public IntPtr hProcess;
        public IntPtr hThread;
        public uint dwProcessId;
        public uint dwThreadId;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct SECURITY_ATTRIBUTES {
        public uint nLength;
        public IntPtr lpSecurityDescriptor;
        public bool bInheritHandle;
    }

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    public static extern bool CreateProcessW(
        string lpApplicationName,
        string lpCommandLine,
        IntPtr lpProcessAttributes,
        IntPtr lpThreadAttributes,
        bool bInheritHandles,
        uint dwCreationFlags,
        IntPtr lpEnvironment,
        string lpCurrentDirectory,
        ref STARTUPINFO lpStartupInfo,
        out PROCESS_INFORMATION lpProcessInformation
    );

    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool SetHandleInformation(IntPtr hObject, uint dwMask, uint dwFlags);

    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool CloseHandle(IntPtr hObject);

    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool GenerateConsoleCtrlEvent(uint dwCtrlEvent, uint dwProcessGroupId);

    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern IntPtr GetStdHandle(int nStdHandle);

    public static int StartProcessNewGroup(string exePath, string args, string workingDir, string outLogPath, string errLogPath) {
        SECURITY_ATTRIBUTES sa = new SECURITY_ATTRIBUTES();
        sa.nLength = (uint)Marshal.SizeOf(typeof(SECURITY_ATTRIBUTES));
        sa.bInheritHandle = true;
        sa.lpSecurityDescriptor = IntPtr.Zero;

        using (FileStream outFs = new FileStream(outLogPath, FileMode.Create, FileAccess.Write, FileShare.ReadWrite))
        using (FileStream errFs = new FileStream(errLogPath, FileMode.Create, FileAccess.Write, FileShare.ReadWrite)) {
            SafeFileHandle outHandle = outFs.SafeFileHandle;
            SafeFileHandle errHandle = errFs.SafeFileHandle;
            SetHandleInformation(outHandle.DangerousGetHandle(), HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT);
            SetHandleInformation(errHandle.DangerousGetHandle(), HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT);

            STARTUPINFO si = new STARTUPINFO();
            si.cb = (uint)Marshal.SizeOf(typeof(STARTUPINFO));
            si.dwFlags = STARTF_USESTDHANDLES | STARTF_USESHOWWINDOW;
            si.wShowWindow = SW_HIDE;
            si.hStdInput = GetStdHandle(-10);
            si.hStdOutput = outHandle.DangerousGetHandle();
            si.hStdError = errHandle.DangerousGetHandle();

            PROCESS_INFORMATION pi = new PROCESS_INFORMATION();
            string cmdLine = "\"" + exePath + "\"";
            if (!string.IsNullOrEmpty(args)) {
                cmdLine += " " + args;
            }

            uint flags = CREATE_NEW_PROCESS_GROUP;
            bool ok = CreateProcessW(
                exePath,
                cmdLine,
                IntPtr.Zero,
                IntPtr.Zero,
                true,
                flags,
                IntPtr.Zero,
                workingDir,
                ref si,
                out pi
            );

            if (!ok) {
                int err = Marshal.GetLastWin32Error();
                throw new System.ComponentModel.Win32Exception(err, "CreateProcessW failed for " + exePath);
            }

            CloseHandle(pi.hThread);
            CloseHandle(pi.hProcess);
            return (int)pi.dwProcessId;
        }
    }
}
"@

function Format-QuotedArgs {
    param([string[]]$ArgList)
    $parts = foreach ($a in $ArgList) {
        if ($a -match '[\s"]') {
            $esc = $a -replace '"', '\"'
            '"' + $esc + '"'
        } else {
            $a
        }
    }
    return ($parts -join " ")
}

function Start-TrackedServer {
    param(
        [string]$Label,
        [string]$ExePath,
        [string[]]$ArgList,
        [string]$WorkingDir,
        [string]$OutLog,
        [string]$ErrLog
    )
    $argStr = Format-QuotedArgs -ArgList $ArgList
    Write-LaunchLog "起動 [$Label]: `"$ExePath`" $argStr"
    $newPid = [PaperBridgeWin32]::StartProcessNewGroup($ExePath, $argStr, $WorkingDir, $OutLog, $ErrLog)
    $proc = [System.Diagnostics.Process]::GetProcessById($newPid)
    $null = $proc.Handle
    $startTime = $proc.StartTime
    $normPath = [System.IO.Path]::GetFullPath($ExePath).ToLowerInvariant()
    Write-LaunchLog "起動済 [$Label]: PID=$newPid, StartTime=$($startTime.ToString('o'))"
    return @{
        Label     = $Label
        Pid       = $newPid
        StartTime = $startTime
        ExePath   = $normPath
        Process   = $proc
        ErrLog    = $ErrLog
        OutLog    = $OutLog
    }
}

$LlamaStatePath = Join-Path $UserDataDir "llama_server_state.json"

function Write-LlamaStateFile {
    param(
        [hashtable]$ServerInfo,
        [int]$Port,
        [string]$ModelPath,
        [string]$ModelAlias,
        [string]$RegistrationId,
        [string]$ComputeMode
    )
    if (-not $ServerInfo) { return }
    $obj = [ordered]@{
        pid             = [int]$ServerInfo.Pid
        port            = [int]$Port
        executable_path = [string]$ServerInfo.ExePath
        model_path      = [string]$ModelPath
        model_alias     = [string]$ModelAlias
        registration_id = [string]$RegistrationId
        compute_mode    = [string]$ComputeMode
        updated_at      = ([DateTime]::UtcNow.ToString("o"))
    }
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    $tmp = "$LlamaStatePath." + ([guid]::NewGuid().ToString("N").Substring(0, 8)) + ".tmp"
    [System.IO.File]::WriteAllText($tmp, ($obj | ConvertTo-Json -Depth 4), $utf8NoBom)
    Move-Item -LiteralPath $tmp -Destination $LlamaStatePath -Force
}

function Sync-TrackedLlamaFromStateFile {
    param(
        [hashtable]$CurrentServer,
        [int]$Port,
        [string]$OutLog,
        [string]$ErrLog
    )
    if ($CurrentServer -and $CurrentServer.Process -and (-not $CurrentServer.Process.HasExited)) {
        return $CurrentServer
    }
    if (-not (Test-Path -LiteralPath $LlamaStatePath)) {
        return $CurrentServer
    }
    try {
        $st = [System.IO.File]::ReadAllText($LlamaStatePath, [System.Text.Encoding]::UTF8) | ConvertFrom-Json
        if (-not $st -or ([int]$st.port -ne $Port) -or (-not $st.pid)) {
            return $CurrentServer
        }
        $newPid = [int]$st.pid
        if ($CurrentServer -and ([int]$CurrentServer.Pid -eq $newPid)) {
            return $CurrentServer
        }
        $proc = [System.Diagnostics.Process]::GetProcessById($newPid)
        if ($proc.HasExited) {
            return $CurrentServer
        }
        if ($proc.ProcessName -ine "llama-server") {
            return $CurrentServer
        }
        $actualExe = ""
        try { $actualExe = $proc.MainModule.FileName } catch {}
        if ([string]::IsNullOrWhiteSpace($actualExe)) {
            $actualExe = [string]$st.executable_path
        }
        if ([string]::IsNullOrWhiteSpace($actualExe) -or ([System.IO.Path]::GetFileName($actualExe) -ine "llama-server.exe")) {
            return $CurrentServer
        }
        $normExe = [System.IO.Path]::GetFullPath($actualExe).ToLowerInvariant()
        Write-LaunchLog "推論サーバー切替を検出しました: PID=$newPid ($normExe)"
        return @{
            Label     = "llama-server (WebUI切替)"
            Pid       = $newPid
            StartTime = $proc.StartTime
            ExePath   = $normExe
            Process   = $proc
            ErrLog    = $ErrLog
            OutLog    = $OutLog
        }
    } catch {
        return $CurrentServer
    }
}

function Stop-TrackedServer {
    param(
        [hashtable]$ServerInfo,
        [int]$GracefulTimeoutMs = 5000,
        [switch]$NoProcessTreeKill = $false
    )
    if (-not $ServerInfo) { return }
    $procId = $ServerInfo.Pid
    $label = $ServerInfo.Label
    $proc = $null
    try {
        $proc = [System.Diagnostics.Process]::GetProcessById($procId)
    } catch {
        Write-LaunchLog "終了確認 [$label]: PID=$procId は既に終了しています。"
        return
    }

    if ($proc.HasExited) {
        Write-LaunchLog "終了確認 [$label]: PID=$procId は既に終了済み (ExitCode=$($proc.ExitCode))。"
        return
    }

    # Re-verify ownership strictly before sending signals
    try {
        $actualStart = $proc.StartTime
        if ([Math]::Abs(($actualStart - $ServerInfo.StartTime).TotalSeconds) -gt 2) {
            Write-LaunchLog "安全性保護 [$label]: PID=$procId の StartTime が一致しないため操作を中止します。" "WARN"
            return
        }
        $actualPath = $proc.MainModule.FileName
        if (-not [string]::IsNullOrWhiteSpace($actualPath)) {
            $normActual = [System.IO.Path]::GetFullPath($actualPath).ToLowerInvariant()
            if ($normActual -ne $ServerInfo.ExePath) {
                Write-LaunchLog "安全性保護 [$label]: PID=$procId のパス ($normActual) が一致しないため操作を中止します。" "WARN"
                return
            }
        }
    } catch {
        Write-LaunchLog "プロセス照合中にエラーが発生しました [$label]: $($_.Exception.Message)" "WARN"
        return
    }

    Write-LaunchLog "通常終了を要求中 [$label] (CTRL_BREAK_EVENT -> PID=$procId)..."
    $sent = [PaperBridgeWin32]::GenerateConsoleCtrlEvent([PaperBridgeWin32]::CTRL_BREAK_EVENT, [uint32]$procId)
    if ($sent) {
        if ($proc.WaitForExit($GracefulTimeoutMs)) {
            $proc.WaitForExit()
            Write-LaunchLog "通常終了完了 [$label]: PID=$procId (ExitCode=$($proc.ExitCode))"
            return
        }
        Write-LaunchLog "タイムアウト [$label]: CTRL_BREAK_EVENT 後 $($GracefulTimeoutMs)ms 以内に終了しませんでした。" "WARN"
    } else {
        $w32Err = [System.Runtime.InteropServices.Marshal]::GetLastWin32Error()
        Write-LaunchLog "CTRL_BREAK_EVENT 送信失敗 [$label] (Win32Error=$w32Err)。" "WARN"
    }

    # Ownership re-check right before fallback force termination
    try {
        $recheck = [System.Diagnostics.Process]::GetProcessById($procId)
        if (-not $recheck.HasExited -and ([Math]::Abs(($recheck.StartTime - $ServerInfo.StartTime).TotalSeconds) -le 2)) {
            if ($NoProcessTreeKill) {
                Write-LaunchLog "フォールバック強制終了を実行（更新子プロセス保護・単体終了） [$label]: taskkill /PID $procId /F" "WARN"
                & taskkill.exe /PID $procId /F | Out-Null
            } else {
                Write-LaunchLog "フォールバック強制終了を実行 [$label]: taskkill /PID $procId /T /F" "WARN"
                & taskkill.exe /PID $procId /T /F | Out-Null
            }
            $recheck.WaitForExit(3000) | Out-Null
        }
    } catch {
        Write-LaunchLog "フォールバック終了確認中に例外 [$label]: $($_.Exception.Message)" "WARN"
    }
}

function Test-PortInUse {
    param([int]$Port)
    $ipProps = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties()
    foreach ($ep in $ipProps.GetActiveTcpListeners()) {
        if ($ep.Port -eq $Port) {
            return $true
        }
    }
    return $false
}

function Test-HttpEndpointReady {
    param([string]$Url)
    try {
        $req = [System.Net.HttpWebRequest]::Create($Url)
        $req.Method = "GET"
        $req.Timeout = 1500
        $res = $req.GetResponse()
        $code = [int]$res.StatusCode
        $res.Close()
        return ($code -ge 200 -and $code -lt 300)
    } catch {
        return $false
    }
}

function Wait-EndpointOrCrash {
    param(
        [hashtable]$ServerInfo,
        [string]$HealthUrl,
        [int]$TimeoutSeconds = 45,
        [scriptblock]$OnTick = $null
    )
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $tickSw = [System.Diagnostics.Stopwatch]::StartNew()
    while ($sw.Elapsed.TotalSeconds -lt $TimeoutSeconds) {
        if ($ServerInfo.Process.HasExited) {
            $errTail = ""
            if (Test-Path -LiteralPath $ServerInfo.ErrLog) {
                $errTail = (Get-Content -LiteralPath $ServerInfo.ErrLog -Tail 15 -ErrorAction SilentlyContinue) -join "`n"
            }
            return @{ Ready = $false; Exited = $true; ExitCode = $ServerInfo.Process.ExitCode; ErrTail = $errTail }
        }
        if (Test-HttpEndpointReady -Url $HealthUrl) {
            return @{ Ready = $true; Exited = $false; ExitCode = $null; ErrTail = "" }
        }
        if ($OnTick -and $tickSw.ElapsedMilliseconds -ge 350) {
            try { & $OnTick $sw.Elapsed.TotalSeconds } catch {}
            $tickSw.Restart()
        }
        Start-Sleep -Milliseconds 350
    }
    $errTailTimeout = ""
    if (Test-Path -LiteralPath $ServerInfo.ErrLog) {
        $errTailTimeout = (Get-Content -LiteralPath $ServerInfo.ErrLog -Tail 15 -ErrorAction SilentlyContinue) -join "`n"
    }
    return @{ Ready = $false; Exited = $false; ExitCode = $null; ErrTail = $errTailTimeout }
}

function Find-EdgeExecutable {
    $candidates = @(
        "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
        "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe",
        "$env:LOCALAPPDATA\Microsoft\Edge\Application\msedge.exe"
    )
    foreach ($c in $candidates) {
        if (-not [string]::IsNullOrWhiteSpace($c) -and (Test-Path -LiteralPath $c)) {
            return $c
        }
    }
    try {
        $reg = Get-ItemProperty -Path "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe" -ErrorAction SilentlyContinue
        if ($reg -and $reg.'(default)' -and (Test-Path -LiteralPath $reg.'(default)')) {
            return $reg.'(default)'
        }
    } catch {}
    return $null
}

function Get-RunningProfileEdgeProcesses {
    param([string]$ProfilePath)
    try {
        $procs = Get-CimInstance -ClassName Win32_Process -Filter "Name = 'msedge.exe'" -ErrorAction SilentlyContinue
        $matched = @()
        foreach ($p in $procs) {
            if ($p.CommandLine -and ($p.CommandLine.IndexOf($ProfilePath, [System.StringComparison]::OrdinalIgnoreCase) -ge 0)) {
                $matched += $p
            }
        }
        return $matched
    } catch {
        return @()
    }
}

function Open-AppWindowAndWait {
    param(
        [string]$AppUrl,
        [hashtable]$BackendServerInfo = $null,
        [scriptblock]$OnWindowLaunched = $null
    )
    $edgeExe = Find-EdgeExecutable
    if ($edgeExe) {
        $edgeArgs = "--user-data-dir=`"$EdgeProfileDir`" --app=`"$AppUrl`" --start-maximized --no-first-run --no-default-browser-check"
        Write-LaunchLog "専用ウィンドウ起動: `"$edgeExe`" $edgeArgs"
        $edgeProc = Start-Process -FilePath $edgeExe -ArgumentList $edgeArgs -PassThru
        Start-Sleep -Milliseconds 900
        if ($OnWindowLaunched) {
            try { & $OnWindowLaunched } catch {}
        }

        while ($true) {
            if ((Test-Path -LiteralPath $UpdateSignalPath) -and ($null -ne $BackendServerInfo) -and $BackendServerInfo.Process -and $BackendServerInfo.Process.HasExited) {
                Write-LaunchLog "ソフトウェア更新によるアプリ終了シグナルを検出したため待機を終了します。"
                break
            }
            if (-not $edgeProc.HasExited) {
                Start-Sleep -Milliseconds 600
                continue
            }
            $profileProcs = Get-RunningProfileEdgeProcesses -ProfilePath $EdgeProfileDir
            if ($profileProcs.Count -gt 0) {
                Start-Sleep -Milliseconds 700
                continue
            }
            break
        }
        Write-LaunchLog "専用 Edge ウィンドウの待機を終了しました。"
    } else {
        Write-LaunchLog "Microsoft Edge が見つからないため、既定ブラウザで開きます: $AppUrl" "WARN"
        Start-Process $AppUrl
        if ($OnWindowLaunched) {
            try { & $OnWindowLaunched } catch {}
        }
        [System.Windows.Forms.MessageBox]::Show("ブラウザで PaperBridge Local を開きました ($AppUrl)。`n`n利用を終えてサーバーを停止するときは「OK」を押してください。", "PaperBridge Local 実行中", [System.Windows.Forms.MessageBoxButtons]::OK, [System.Windows.Forms.MessageBoxIcon]::Information) | Out-Null
    }
}

# --- Single Instance Guard ---
$sha = [System.Security.Cryptography.SHA256]::Create()
$dirBytes = [System.Text.Encoding]::UTF8.GetBytes($UserDataDir.ToLowerInvariant())
$hashBytes = $sha.ComputeHash($dirBytes)
$sha.Dispose()
$shortId = ([BitConverter]::ToString($hashBytes) -replace "-", "").Substring(0, 12)
$mutexName = "Local\PaperBridgeLocal_$shortId"

$createdNew = $false
$mutex = New-Object System.Threading.Mutex($true, $mutexName, [ref]$createdNew)
if (-not $createdNew) {
    Write-LaunchLog "既存インスタンスを検出しました (Mutex=$mutexName)。"
    $appUrl = "http://127.0.0.1:$($BackendPort)/"
    if (-not $NoBrowser -and (Test-HttpEndpointReady -Url "http://127.0.0.1:$($BackendPort)/api/auth/session")) {
        Write-LaunchLog "既に起動中のバックエンドへ画面を再表示します: $appUrl"
        $edgeExe = Find-EdgeExecutable
        if ($edgeExe) {
            $edgeArgs = "--user-data-dir=`"$EdgeProfileDir`" --app=`"$appUrl`" --start-maximized"
            Start-Process -FilePath $edgeExe -ArgumentList $edgeArgs | Out-Null
        } else {
            Start-Process $appUrl
        }
        $mutex.Dispose()
        exit 0
    }
    $handledStartingNotice = $false
    if (-not $NoBrowser -and (Test-Path -LiteralPath $StartupProgressPath)) {
        try {
            $sp = [System.IO.File]::ReadAllText($StartupProgressPath, [System.Text.Encoding]::UTF8) | ConvertFrom-Json
            if ($sp -and ($sp.status -eq "starting") -and $sp.updated_at) {
                $ageSec = ([DateTime]::UtcNow - [DateTime]::Parse([string]$sp.updated_at).ToUniversalTime()).TotalSeconds
                if ($ageSec -lt 90) {
                    Write-LaunchLog "起動中インスタンスへの重複クリックを検知しました ($($sp.percent)%: $($sp.message))。"
                    [System.Windows.Forms.MessageBox]::Show("PaperBridge Local は現在起動中です（$($sp.percent)%：$($sp.message)）。`n`n起動完了までそのままお待ちください。完了すると自動的にアプリ画面が開きます。", "PaperBridge Local - 起動中です", [System.Windows.Forms.MessageBoxButtons]::OK, [System.Windows.Forms.MessageBoxIcon]::Information) | Out-Null
                    $handledStartingNotice = $true
                }
            }
        } catch {}
    }
    if (-not $handledStartingNotice) {
        Show-UserError -Title "多重起動の防止" -Message "PaperBridge Local は既にこのユーザーデータ領域 ($UserDataDir) で起動中、または起動・終了処理の途中です。" -SkipProgressWrite
    }
    $mutex.Dispose()
    exit 1
}

$llamaServer = $null
$backendServer = $null
$savedEnv = @{
    PAPERBRIDGE_RUNTIME_DIR        = $env:PAPERBRIDGE_RUNTIME_DIR
    PAPERBRIDGE_HOST               = $env:PAPERBRIDGE_HOST
    PAPERBRIDGE_PORT               = $env:PAPERBRIDGE_PORT
    PAPERBRIDGE_LLAMA_BASE_URL     = $env:PAPERBRIDGE_LLAMA_BASE_URL
    PAPERBRIDGE_LLAMA_API_KEY      = $env:PAPERBRIDGE_LLAMA_API_KEY
    LLAMA_API_KEY                  = $env:LLAMA_API_KEY
    PAPERBRIDGE_LLAMA_SERVER_EXE   = $env:PAPERBRIDGE_LLAMA_SERVER_EXE
    PAPERBRIDGE_LLAMA_CPU_SERVER_EXE = $env:PAPERBRIDGE_LLAMA_CPU_SERVER_EXE
    PYTHONUTF8                     = $env:PYTHONUTF8
    PYTHONIOENCODING               = $env:PYTHONIOENCODING
}

try {
    Write-LaunchLog "=== PaperBridge Local 起動開始 (ProjectRoot=$ProjectRoot, UserDataDir=$UserDataDir, UseCpuInference=$UseCpuInference) ==="

    # Clear orphaned update marker only when no active apply_update.ps1 process is running
    if (Test-Path -LiteralPath $UpdateSignalPath) {
        $activeUpdaterCount = 0
        try {
            $psProcs = Get-CimInstance -ClassName Win32_Process -Filter "Name = 'powershell.exe'" -ErrorAction SilentlyContinue
            foreach ($up in $psProcs) {
                if ($up.CommandLine -and ($up.CommandLine.IndexOf("apply_update.ps1", [System.StringComparison]::OrdinalIgnoreCase) -ge 0)) {
                    $activeUpdaterCount++
                }
            }
        } catch {}
        if ($activeUpdaterCount -eq 0) {
            Write-LaunchLog "前回のアップデート未完了シグナル ($UpdateSignalPath) が残存していましたが、実行中のアップデーターが無いため自動解除します。" "WARN"
            Remove-Item -LiteralPath $UpdateSignalPath -Force -ErrorAction SilentlyContinue
        }
    }

    Start-StartupSplashIfEnabled -Percent 5 -Message "起動環境を準備しています..." -Detail "初期化中（完了すると自動でアプリ画面が開きます）"
    Report-StartupProgress -Percent 5 -Stage "init" -Message "起動環境を準備しています..." -Detail "実行構成を確認中"

    # 1. Verify setup completion
    Report-StartupProgress -Percent 12 -Stage "check_env" -Message "実行環境と必須ツールを確認しています..." -Detail ".venv / frontend / llama.cpp を確認中"
    $missingItems = @()
    if (-not (Test-Path -LiteralPath $VenvPython)) { $missingItems += ".venv (Python実行環境)" }
    if (-not (Test-Path -LiteralPath $FrontendDistIndex)) { $missingItems += "frontend\dist (ビルド済みUI)" }
    if (-not (Test-Path -LiteralPath $VulkanServerExe) -and -not (Test-Path -LiteralPath $CpuServerExe)) {
        $missingItems += "llama.cpp (推論サーバー)"
    }
    if ($missingItems.Count -gt 0) {
        $missingText = $missingItems -join ", "
        Write-LaunchLog "初回セットアップ未完了項目を検出: $missingText" "WARN"
        if (-not $NoBrowser) {
            Close-StartupSplashSafe
            $ans = [System.Windows.Forms.MessageBox]::Show("初回セットアップが完了していません（不足: $missingText）。`n`n初回自動セットアップを開きますか？", "PaperBridge Local - 初回セットアップが必要です", [System.Windows.Forms.MessageBoxButtons]::YesNo, [System.Windows.Forms.MessageBoxIcon]::Question)
            if ($ans -eq [System.Windows.Forms.DialogResult]::Yes) {
                $setupScript = Join-Path $ScriptDir "setup_wizard.ps1"
                $pSetup = Start-Process -FilePath "powershell.exe" -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$setupScript`"", "-UserDataDir", "`"$UserDataDir`"") -Wait -PassThru
                if ($pSetup.ExitCode -ne 0) {
                    Write-LaunchLog "呼び出した初回セットアップが終了コード $($pSetup.ExitCode) で終了したため起動を中止します。"
                    exit 1
                }
                Start-StartupSplashIfEnabled -Percent 16 -Message "環境構築が完了しました。起動を続行します..." -Detail "モデル設定を確認しています"
            } else {
                exit 1
            }
        } else {
            throw "環境が未構築です: $missingText"
        }
    }

    # 2. Verify Active Model from Registry (with automatic legacy 2B migration)
    Report-StartupProgress -Percent 18 -Stage "verify_model" -Message "翻訳モデルを確認・検証しています..." -Detail "登録済みモデルと GGUF 形式を検査中"
    $launchModel = Resolve-PaperBridgeActiveModelForLaunch -UserDataDir $UserDataDir -ProjectRoot $ProjectRoot
    if ($launchModel.Status -ne "Ready") {
        Write-LaunchLog "有効なアクティブモデルが見つかりません (Status=$($launchModel.Status), Reason=$($launchModel.Reason))" "WARN"
        if (-not $NoBrowser) {
            Close-StartupSplashSafe
            $modelSetupScript = Join-Path $ScriptDir "model_setup.ps1"
            $setupArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$modelSetupScript`"", "-UserDataDir", "`"$UserDataDir`"")
            if ($launchModel.Entry -and $launchModel.Entry.catalog_model_id) {
                $setupArgs += @("-ModelId", "`"$($launchModel.Entry.catalog_model_id)`"")
            }
            $pModel = Start-Process -FilePath "powershell.exe" -ArgumentList $setupArgs -Wait -PassThru
            $launchModel = Resolve-PaperBridgeActiveModelForLaunch -UserDataDir $UserDataDir -ProjectRoot $ProjectRoot
            if ($pModel.ExitCode -ne 0 -or $launchModel.Status -ne "Ready") {
                $detailReason = if ($launchModel.Reason) { "`n`n理由: $($launchModel.Reason)" } else { "" }
                Show-UserError -Title "翻訳モデル未設定" -Message "有効な翻訳モデルが設定・検証されなかったため起動を中止します。$detailReason"
                exit 1
            }
            Start-StartupSplashIfEnabled -Percent 34 -Message "翻訳モデルの確認が完了しました" -Detail "起動処理を続行しています"
        } else {
            throw "有効な翻訳モデルが見つかりません (Status=$($launchModel.Status)): $($launchModel.Reason)"
        }
    }
    $resolvedModelPath = [string]$launchModel.Entry.file_path
    $resolvedCatalogModel = $launchModel.CatalogModel
    $resolvedDisplayName = [string]$launchModel.Entry.display_name
    Write-LaunchLog "使用モデル確定: $resolvedDisplayName (RegId=$($launchModel.Entry.registration_id), Path=$resolvedModelPath)"
    Report-StartupProgress -Percent 34 -Stage "model_ready" -Message "翻訳モデルの確認が完了しました" -Detail $resolvedDisplayName

    # 3. Check Port Availability (Never kill external unknown processes)
    Report-StartupProgress -Percent 38 -Stage "check_ports" -Message "ローカルポートを確認しています..." -Detail "推論ポート $LlamaPort / アプリポート $BackendPort"
    if (Test-PortInUse -Port $LlamaPort) {
        Show-UserError -Title "ポート競合エラー" -Message "推論サーバー用ポート $LlamaPort は既に他のプロセスが使用中です。競合するプログラムを終了してから再試行してください。"
        exit 1
    }
    if (Test-PortInUse -Port $BackendPort) {
        Show-UserError -Title "ポート競合エラー" -Message "バックエンド用ポート $BackendPort は既に他のプロセスが使用中です。競合するプログラムを終了してから再試行してください。"
        exit 1
    }

    # 4. Launch llama-server (with automatic CPU fallback if Vulkan fails)
    # Generate a per-session API key passed via LLAMA_API_KEY env var (avoiding CLI arg exposure)
    $llamaApiKey = if (-not [string]::IsNullOrWhiteSpace($env:PAPERBRIDGE_LLAMA_API_KEY)) {
        $env:PAPERBRIDGE_LLAMA_API_KEY.Trim()
    } elseif (-not [string]::IsNullOrWhiteSpace($env:LLAMA_API_KEY)) {
        $env:LLAMA_API_KEY.Trim()
    } else {
        $keyBytes = New-Object byte[] 32
        $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
        try { $rng.GetBytes($keyBytes) } finally { $rng.Dispose() }
        [Convert]::ToBase64String($keyBytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
    }
    $env:LLAMA_API_KEY = $llamaApiKey
    $env:PAPERBRIDGE_LLAMA_API_KEY = $llamaApiKey

    $llamaOut = Join-Path $LogsDir "llama-server.out.log"
    $llamaErr = Join-Path $LogsDir "llama-server.err.log"
    $llamaHealthUrl = "http://127.0.0.1:$($LlamaPort)/health"
    $activeModeLabel = ""

    if (-not $UseCpuInference -and (Test-Path -LiteralPath $VulkanServerExe)) {
        Report-StartupProgress -Percent 42 -Stage "starting_llama" -Message "推論サーバー (Vulkan GPU) を起動しています..." -Detail "$resolvedDisplayName を読み込み中"
        $vulkanArgs = Get-PaperBridgeLlamaLaunchArgs -ModelPath $resolvedModelPath -CatalogModel $resolvedCatalogModel -LlamaPort $LlamaPort
        $llamaServer = Start-TrackedServer -Label "llama-server (Vulkan)" -ExePath $VulkanServerExe -ArgList $vulkanArgs -WorkingDir (Split-Path -Parent $VulkanServerExe) -OutLog $llamaOut -ErrLog $llamaErr
        $waitLlama = Wait-EndpointOrCrash -ServerInfo $llamaServer -HealthUrl $llamaHealthUrl -TimeoutSeconds 45 -OnTick {
            param([double]$sec)
            $pct = [Math]::Min(68, 44 + [int][Math]::Floor($sec * 2.2))
            Report-StartupProgress -Percent $pct -Stage "waiting_llama" -Message "推論サーバーの準備を待機しています..." -Detail ("$resolvedDisplayName を読み込み中... ({0:N0}秒経過)" -f $sec)
        }
        if (-not $waitLlama.Ready) {
            Write-LaunchLog "Vulkan 推論サーバーの起動に失敗しました (Exited=$($waitLlama.Exited), Code=$($waitLlama.ExitCode))。ログ末尾:`n$($waitLlama.ErrTail)" "WARN"
            Stop-TrackedServer -ServerInfo $llamaServer
            $llamaServer = $null
            if (Test-Path -LiteralPath $CpuServerExe) {
                Write-LaunchLog "CPU専用推論バイナリ (b12167-cpu-x64, -ngl 0) へ自動フォールバックします..." "WARN"
                Report-StartupProgress -Percent 48 -Stage "starting_llama_cpu" -Message "CPU モードへ切り替えて再起動しています..." -Detail "GPU 起動に非対応のため CPU 版推論サーバーを使用します"
            } else {
                Show-UserError -Title "推論サーバー起動エラー" -Message "Vulkan 推論サーバーを起動できず、CPU用バイナリも見つかりませんでした。`n`nログ: $llamaErr"
                exit 1
            }
        } else {
            $activeModeLabel = "Vulkan GPU (b12167-vulkan-x64, -ngl 99)"
        }
    }

    if (-not $llamaServer) {
        if (-not (Test-Path -LiteralPath $CpuServerExe)) {
            Show-UserError -Title "推論サーバー起動エラー" -Message "CPU推論バイナリが見つかりません: $CpuServerExe"
            exit 1
        }
        Report-StartupProgress -Percent 50 -Stage "starting_llama_cpu" -Message "推論サーバー (CPU 専用) を起動しています..." -Detail "$resolvedDisplayName を読み込み中"
        $cpuArgs = Get-PaperBridgeLlamaLaunchArgs -ModelPath $resolvedModelPath -CatalogModel $resolvedCatalogModel -LlamaPort $LlamaPort -UseCpu
        $llamaServer = Start-TrackedServer -Label "llama-server (CPU)" -ExePath $CpuServerExe -ArgList $cpuArgs -WorkingDir (Split-Path -Parent $CpuServerExe) -OutLog $llamaOut -ErrLog $llamaErr
        $waitCpu = Wait-EndpointOrCrash -ServerInfo $llamaServer -HealthUrl $llamaHealthUrl -TimeoutSeconds 60 -OnTick {
            param([double]$sec)
            $pct = [Math]::Min(68, 52 + [int][Math]::Floor($sec * 1.5))
            Report-StartupProgress -Percent $pct -Stage "waiting_llama_cpu" -Message "推論サーバー (CPU) の準備を待機しています..." -Detail ("$resolvedDisplayName を読み込み中... ({0:N0}秒経過)" -f $sec)
        }
        if (-not $waitCpu.Ready) {
            Show-UserError -Title "推論サーバー起動エラー" -Message "CPU 推論サーバーが起動しませんでした。`n`nログ末尾:`n$($waitCpu.ErrTail)`n`n詳細: $llamaErr"
            exit 1
        }
        $activeModeLabel = "CPU専用 (b12167-cpu-x64, -ngl 0)"
    }
    Write-LaunchLog "推論サーバー準備完了: $activeModeLabel"
    Report-StartupProgress -Percent 72 -Stage "llama_ready" -Message "推論サーバーの準備が完了しました" -Detail $activeModeLabel
    try {
        $aliasForState = if ($resolvedCatalogModel -and $resolvedCatalogModel.launch_settings -and $resolvedCatalogModel.launch_settings.alias) { [string]$resolvedCatalogModel.launch_settings.alias } else { "plamo-3-translate" }
        $modeForState = if ($activeModeLabel -like "CPU*") { "cpu" } else { "vulkan" }
        Write-LlamaStateFile -ServerInfo $llamaServer -Port $LlamaPort -ModelPath $resolvedModelPath -ModelAlias $aliasForState -RegistrationId ([string]$launchModel.Entry.registration_id) -ComputeMode $modeForState
    } catch {
        Write-LaunchLog "llama_server_state.json の保存に失敗しました（非致命的）: $($_.Exception.Message)" "WARN"
    }
    try {
        $null = Set-PaperBridgeModelLaunchVerified -UserDataDir $UserDataDir -RegistrationId ([string]$launchModel.Entry.registration_id)
    } catch {
        Write-LaunchLog "launch_verified 状態の保存に失敗しました（非致命的）: $($_.Exception.Message)" "WARN"
    }

    # 5. Launch Backend (uvicorn) with isolated runtime environment
    $env:PAPERBRIDGE_RUNTIME_DIR = $UserDataDir
    $env:PAPERBRIDGE_HOST = "127.0.0.1"
    $env:PAPERBRIDGE_PORT = "$BackendPort"
    $env:PAPERBRIDGE_LLAMA_BASE_URL = "http://127.0.0.1:$LlamaPort/v1"
    if (Test-Path -LiteralPath $VulkanServerExe) {
        $env:PAPERBRIDGE_LLAMA_SERVER_EXE = $VulkanServerExe
    }
    if (Test-Path -LiteralPath $CpuServerExe) {
        $env:PAPERBRIDGE_LLAMA_CPU_SERVER_EXE = $CpuServerExe
    }
    $env:PYTHONUTF8 = "1"
    $env:PYTHONIOENCODING = "utf-8"

    $backendOut = Join-Path $LogsDir "backend.out.log"
    $backendErr = Join-Path $LogsDir "backend.err.log"
    $backendArgs = @("-m", "uvicorn", "backend.api.app:app", "--host", "127.0.0.1", "--port", "$BackendPort")
    Report-StartupProgress -Percent 76 -Stage "starting_backend" -Message "バックエンドサーバーを起動しています..." -Detail "FastAPI サーバーを起動中 (ポート $BackendPort)"
    $backendServer = Start-TrackedServer -Label "backend (uvicorn)" -ExePath $VenvPython -ArgList $backendArgs -WorkingDir $ProjectRoot -OutLog $backendOut -ErrLog $backendErr

    $backendHealthUrl = "http://127.0.0.1:$($BackendPort)/api/auth/session"
    $waitBackend = Wait-EndpointOrCrash -ServerInfo $backendServer -HealthUrl $backendHealthUrl -TimeoutSeconds 45 -OnTick {
        param([double]$sec)
        $pct = [Math]::Min(92, 78 + [int][Math]::Floor($sec * 3.0))
        Report-StartupProgress -Percent $pct -Stage "waiting_backend" -Message "Web UI とデータベースを初期化しています..." -Detail ("バックエンド起動待機中... ({0:N0}秒経過)" -f $sec)
    }
    if (-not $waitBackend.Ready) {
        Show-UserError -Title "バックエンド起動エラー" -Message "バックエンドサーバーが起動しませんでした。`n`nログ末尾:`n$($waitBackend.ErrTail)`n`n詳細: $backendErr"
        exit 1
    }
    Write-LaunchLog "バックエンド準備完了: http://127.0.0.1:$BackendPort/ ($activeModeLabel)"
    Report-StartupProgress -Percent 95 -Stage "opening_window" -Message "アプリ画面を開いています..." -Detail "専用ブラウザウィンドウを起動しています"

    # 6. Interactive UI Loop with Active Job Guard
    $appUrl = "http://127.0.0.1:$($BackendPort)/"
    if ($NoBrowser) {
        Report-StartupProgress -Percent 100 -Stage "ready" -Status "ready" -Message "起動が完了しました (NoBrowser)" -Detail "$resolvedDisplayName ($activeModeLabel)"
        Write-LaunchLog "NoBrowser モードで準備完了しました。"
        Write-Output "READY_BACKEND_URL=$appUrl"
        Write-Output "READY_LLAMA_URL=http://127.0.0.1:$LlamaPort"
        if (-not [string]::IsNullOrWhiteSpace($ShutdownSignalFile)) {
            Write-LaunchLog "停止シグナルファイルを監視中: $ShutdownSignalFile"
            while (-not (Test-Path -LiteralPath $ShutdownSignalFile)) {
                if ($backendServer.Process.HasExited) {
                    Write-LaunchLog "バックエンドサーバーが予期せず終了しました。" "WARN"
                    break
                }
                if ($llamaServer.Process.HasExited) {
                    $syncedLlama = Sync-TrackedLlamaFromStateFile -CurrentServer $llamaServer -Port $LlamaPort -OutLog $llamaOut -ErrLog $llamaErr
                    if ($syncedLlama -and (-not $syncedLlama.Process.HasExited)) {
                        $llamaServer = $syncedLlama
                    } else {
                        # Give brief grace in case Web UI restart is mid-flight
                        Start-Sleep -Milliseconds 1200
                        $syncedLlama = Sync-TrackedLlamaFromStateFile -CurrentServer $llamaServer -Port $LlamaPort -OutLog $llamaOut -ErrLog $llamaErr
                        if ($syncedLlama -and (-not $syncedLlama.Process.HasExited)) {
                            $llamaServer = $syncedLlama
                        } else {
                            Write-LaunchLog "推論サーバーが予期せず終了しました。" "WARN"
                            break
                        }
                    }
                }
                Start-Sleep -Milliseconds 250
            }
        } else {
            Write-Host "`nEnter キーを押すとサーバーを通常終了します..." -ForegroundColor Cyan
            [Console]::ReadLine() | Out-Null
        }
    } else {
        $checkJobsScript = Join-Path $ScriptDir "check_active_jobs.py"
        $firstInteractiveLaunch = $true
        while ($true) {
            if ($firstInteractiveLaunch) {
                $firstInteractiveLaunch = $false
                Open-AppWindowAndWait -AppUrl $appUrl -BackendServerInfo $backendServer -OnWindowLaunched {
                    Report-StartupProgress -Percent 100 -Stage "ready" -Status "ready" -Message "起動が完了しました！" -Detail "$resolvedDisplayName ($activeModeLabel)"
                    Start-Sleep -Milliseconds 450
                    Close-StartupSplashSafe
                }
            } else {
                Open-AppWindowAndWait -AppUrl $appUrl -BackendServerInfo $backendServer
            }

            if (Test-Path -LiteralPath $UpdateSignalPath) {
                Write-LaunchLog "ソフトウェア更新中のため未完了ジョブ確認をスキップして終了します。"
                break
            }

            $env:PAPERBRIDGE_RUNTIME_DIR = $UserDataDir
            $jobOut = ""
            $jobExit = 3
            try {
                $jobOut = (& $VenvPython $checkJobsScript 2>&1) -join "`n"
                $jobExit = $LASTEXITCODE
            } catch {
                $jobOut = $_.Exception.Message
                $jobExit = 3
            }
            Write-LaunchLog "未完了ジョブ判定 (exit=$jobExit): $jobOut"

            if ($jobExit -eq 0 -or $jobExit -eq 2) {
                # 0 = active jobs none, 2 = DB not created yet
                break
            } elseif ($jobExit -eq 1) {
                $msg = "現在、未完了または確認待ちのジョブがあります:`n`n$jobOut`n`nウィンドウを再表示して作業を続けますか？`n（「いいえ」を選ぶとサーバーを停止して終了します）"
                $reopen = [System.Windows.Forms.MessageBox]::Show($msg, "進行中ジョブの確認", [System.Windows.Forms.MessageBoxButtons]::YesNo, [System.Windows.Forms.MessageBoxIcon]::Warning)
                if ($reopen -eq [System.Windows.Forms.DialogResult]::Yes) {
                    continue
                }
                break
            } else {
                $msg = "進行中ジョブのDB確認に失敗したため、状態を確定できませんでした (exit=$jobExit):`n`n$jobOut`n`n念のためウィンドウを再表示しますか？`n（「いいえ」を選ぶとサーバーを停止して終了します）"
                $reopenErr = [System.Windows.Forms.MessageBox]::Show($msg, "ジョブ確認エラー", [System.Windows.Forms.MessageBoxButtons]::YesNo, [System.Windows.Forms.MessageBoxIcon]::Warning)
                if ($reopenErr -eq [System.Windows.Forms.DialogResult]::Yes) {
                    continue
                }
                break
            }
        }
    }
    exit 0
} finally {
    Close-StartupSplashSafe
    Write-LaunchLog "終了処理を開始します..."
    $skipBackendTree = (Test-Path -LiteralPath $UpdateSignalPath)
    try { Stop-TrackedServer -ServerInfo $backendServer -GracefulTimeoutMs 6000 -NoProcessTreeKill:$skipBackendTree } catch { Write-LaunchLog "バックエンド終了中に例外: $($_.Exception.Message)" "WARN" }
    try {
        $llamaServer = Sync-TrackedLlamaFromStateFile -CurrentServer $llamaServer -Port $LlamaPort -OutLog $llamaOut -ErrLog $llamaErr
        Stop-TrackedServer -ServerInfo $llamaServer -GracefulTimeoutMs 6000
    } catch {
        Write-LaunchLog "推論サーバー終了中に例外: $($_.Exception.Message)" "WARN"
    }

    foreach ($kv in $savedEnv.GetEnumerator()) {
        if ($null -eq $kv.Value) {
            Remove-Item -Path "Env:$($kv.Key)" -ErrorAction SilentlyContinue
        } else {
            Set-Item -Path "Env:$($kv.Key)" -Value $kv.Value
        }
    }
    if ($mutex) {
        try { $mutex.ReleaseMutex() } catch {}
        $mutex.Dispose()
    }
    Write-LaunchLog "=== PaperBridge Local 終了 ==="
}
