# PaperBridge Local - Windows Distributable Payload Assembler
# Assembles a relocatable, Node-free, model-free runtime payload:
#   - python-build-standalone (CPython 3.13) + locked uv.lock runtime dependencies
#   - prebuilt frontend/dist (no Node.js / node_modules bundled)
#   - llama.cpp b12167 (Vulkan GPU + CPU-only)
#   - pb_launcher/launcher.pyw + backend/ + legal notices
param(
    [string]$OutputDir = "",
    [string]$ZipOutputPath = "",
    [string]$CacheDir = "",
    [string]$PythonVersion = "3.13",
    [switch]$BuildFrontend = $false,
    [switch]$Clean = $false
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.Net.ServicePointManager]::SecurityProtocol = [System.Net.SecurityProtocolType]::Tls12

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptDir

if ([string]::IsNullOrWhiteSpace($OutputDir)) {
    $OutputDir = Join-Path $RepoRoot "dist\payload"
}
if ([string]::IsNullOrWhiteSpace($CacheDir)) {
    $CacheDir = Join-Path $RepoRoot ".packaging_cache"
}

$OutputDir = [System.IO.Path]::GetFullPath($OutputDir)
$CacheDir = [System.IO.Path]::GetFullPath($CacheDir)
$DownloadsCache = Join-Path $CacheDir "downloads"

$PINNED_ASSETS = @{
    uv = @{
        Name     = "uv 0.11.15"
        FileName = "uv-x86_64-pc-windows-msvc.zip"
        Url      = "https://github.com/astral-sh/uv/releases/download/0.11.15/uv-x86_64-pc-windows-msvc.zip"
        Size     = 22872113L
        Sha256   = "04b98d414a9000e25e5e0e7c9f53749e66b790cdaffc582829e6f58c544ee11c"
        ExeName  = "uv.exe"
    }
    llama_vulkan = @{
        Name     = "llama.cpp b12167 (Vulkan GPU x64)"
        FileName = "llama-b12167-bin-win-vulkan-x64.zip"
        Url      = "https://github.com/ggml-org/llama.cpp/releases/download/b12167/llama-b12167-bin-win-vulkan-x64.zip"
        Size     = 37685589L
        Sha256   = "f99b2fc83d93f4a36778e5966600c8a4a36e8a3a6660521601317c02f974ca9d"
        ExeName  = "llama-server.exe"
    }
    llama_cpu = @{
        Name     = "llama.cpp b12167 (CPU-only x64)"
        FileName = "llama-b12167-bin-win-cpu-x64.zip"
        Url      = "https://github.com/ggml-org/llama.cpp/releases/download/b12167/llama-b12167-bin-win-cpu-x64.zip"
        Size     = 24726767L
        Sha256   = "430d22ba7693f2135f9d3e5301f7d773cf1b8ba89fdf5ca3a5cdc5d5a7173980"
        ExeName  = "llama-server.exe"
    }
}

function Write-BuildLog {
    param([string]$Message)
    $ts = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
    Write-Host "[$ts] [build_payload] $Message"
}

function Get-FileSha256Lower {
    param([string]$Path)
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Invoke-VerifiedFetch {
    param(
        [string]$Label,
        [string]$Url,
        [string]$DestPath,
        [int64]$ExpectedSize,
        [string]$ExpectedSha256
    )
    if (Test-Path -LiteralPath $DestPath -PathType Leaf) {
        $fi = Get-Item -LiteralPath $DestPath
        if ($fi.Length -eq $ExpectedSize -and (Get-FileSha256Lower -Path $DestPath) -eq $ExpectedSha256) {
            Write-BuildLog "$Label cache hit (SHA-256 verified): $DestPath"
            return
        }
        Remove-Item -LiteralPath $DestPath -Force
    }

    $parent = Split-Path -Parent $DestPath
    if (-not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $tmp = "$DestPath.tmp"
    if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force }

    Write-BuildLog "Downloading $Label from $Url ..."
    Invoke-WebRequest -Uri $Url -OutFile $tmp -UseBasicParsing
    $dlInfo = Get-Item -LiteralPath $tmp
    if ($dlInfo.Length -ne $ExpectedSize) {
        Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
        throw "$Label size mismatch: expected $ExpectedSize, got $($dlInfo.Length)"
    }
    $actualSha = Get-FileSha256Lower -Path $tmp
    if ($actualSha -ne $ExpectedSha256) {
        Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
        throw "$Label SHA-256 mismatch: expected $ExpectedSha256, got $actualSha"
    }
    Move-Item -LiteralPath $tmp -Destination $DestPath -Force
    Write-BuildLog "$Label verified and cached."
}

function Expand-ArchiveFlattenByExe {
    param(
        [string]$ZipPath,
        [string]$ExeName,
        [string]$DestDir
    )
    $tmpDir = Join-Path $CacheDir ("extract_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
    New-Item -ItemType Directory -Path $tmpDir -Force | Out-Null
    try {
        [System.IO.Compression.ZipFile]::ExtractToDirectory($ZipPath, $tmpDir)
        $found = Get-ChildItem -LiteralPath $tmpDir -Filter $ExeName -Recurse -File | Select-Object -First 1
        if (-not $found) {
            throw "Could not find $ExeName inside $ZipPath"
        }
        $srcRoot = $found.Directory.FullName
        if (Test-Path -LiteralPath $DestDir) {
            Remove-Item -LiteralPath $DestDir -Recurse -Force
        }
        $parent = Split-Path -Parent $DestDir
        if (-not (Test-Path -LiteralPath $parent)) {
            New-Item -ItemType Directory -Path $parent -Force | Out-Null
        }
        Move-Item -LiteralPath $srcRoot -Destination $DestDir -Force
    } finally {
        if (Test-Path -LiteralPath $tmpDir) {
            Remove-Item -LiteralPath $tmpDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

function Copy-DirectoryFiltered {
    param(
        [string]$Source,
        [string]$Destination,
        [string[]]$ExcludeDirNames = @("__pycache__", ".pytest_cache", "node_modules"),
        [string[]]$ExcludeExtensions = @(".pyc", ".pyo")
    )
    if (-not (Test-Path -LiteralPath $Destination)) {
        New-Item -ItemType Directory -Path $Destination -Force | Out-Null
    }
    foreach ($item in Get-ChildItem -LiteralPath $Source -Force) {
        if ($item.PSIsContainer) {
            if ($ExcludeDirNames -contains $item.Name) { continue }
            Copy-DirectoryFiltered -Source $item.FullName -Destination (Join-Path $Destination $item.Name) -ExcludeDirNames $ExcludeDirNames -ExcludeExtensions $ExcludeExtensions
        } else {
            if ($ExcludeExtensions -contains $item.Extension.ToLowerInvariant()) { continue }
            Copy-Item -LiteralPath $item.FullName -Destination (Join-Path $Destination $item.Name) -Force
        }
    }
}

function Invoke-Checked {
    param(
        [string]$Label,
        [string]$Exe,
        [string[]]$ArgList,
        [string]$WorkingDir
    )
    Write-BuildLog "Running [$Label]: $Exe $($ArgList -join ' ')"
    Push-Location $WorkingDir
    try {
        & $Exe @ArgList
        if ($LASTEXITCODE -ne 0) {
            throw "$Label failed with exit code $LASTEXITCODE"
        }
    } finally {
        Pop-Location
    }
}

Write-BuildLog "RepoRoot  = $RepoRoot"
Write-BuildLog "OutputDir = $OutputDir"
Write-BuildLog "CacheDir  = $CacheDir"

if ($Clean -and (Test-Path -LiteralPath $OutputDir)) {
    Write-BuildLog "Cleaning OutputDir..."
    Remove-Item -LiteralPath $OutputDir -Recurse -Force
}
New-Item -ItemType Directory -Path $OutputDir -Force | Out-Null
New-Item -ItemType Directory -Path $DownloadsCache -Force | Out-Null

# 1. Resolve uv (prefer preinstalled uv on CI, else download pinned uv 0.11.15)
$uvCmd = Get-Command uv -ErrorAction SilentlyContinue
if ($uvCmd) {
    $uvExe = $uvCmd.Source
    Write-BuildLog "Using existing uv: $uvExe"
} else {
    $uvSpec = $PINNED_ASSETS.uv
    $uvZip = Join-Path $DownloadsCache $uvSpec.FileName
    $uvDir = Join-Path $CacheDir "uv"
    if (-not (Test-Path -LiteralPath (Join-Path $uvDir "uv.exe"))) {
        Invoke-VerifiedFetch -Label $uvSpec.Name -Url $uvSpec.Url -DestPath $uvZip -ExpectedSize $uvSpec.Size -ExpectedSha256 $uvSpec.Sha256
        Expand-ArchiveFlattenByExe -ZipPath $uvZip -ExeName "uv.exe" -DestDir $uvDir
    }
    $uvExe = Join-Path $uvDir "uv.exe"
}

# 2. Frontend dist (build if requested or missing; Node is NEVER copied into payload)
$frontendDir = Join-Path $RepoRoot "frontend"
$frontendDistSrc = Join-Path $frontendDir "dist"
$frontendIndex = Join-Path $frontendDistSrc "index.html"
if ($BuildFrontend -or -not (Test-Path -LiteralPath $frontendIndex)) {
    $npmCmd = Get-Command npm -ErrorAction SilentlyContinue
    if (-not $npmCmd) {
        throw "frontend/dist/index.html is missing and npm was not found on PATH."
    }
    Invoke-Checked -Label "npm ci" -Exe $npmCmd.Source -ArgList @("ci") -WorkingDir $frontendDir
    Invoke-Checked -Label "npm run build" -Exe $npmCmd.Source -ArgList @("run", "build") -WorkingDir $frontendDir
}
if (-not (Test-Path -LiteralPath $frontendIndex)) {
    throw "frontend/dist/index.html not found at $frontendIndex"
}
Write-BuildLog "Copying frontend/dist (without Node.js or node_modules)..."
Copy-DirectoryFiltered -Source $frontendDistSrc -Destination (Join-Path $OutputDir "frontend\dist")

# 3. Assemble relocatable python-build-standalone + locked uv.lock dependencies
$savedUvEnv = @{
    UV_PYTHON_INSTALL_DIR  = $env:UV_PYTHON_INSTALL_DIR
    UV_PYTHON_PREFERENCE   = $env:UV_PYTHON_PREFERENCE
    UV_CACHE_DIR           = $env:UV_CACHE_DIR
}
try {
    $pyInstallStage = Join-Path $CacheDir "python-standalone"
    $env:UV_PYTHON_INSTALL_DIR = $pyInstallStage
    $env:UV_PYTHON_PREFERENCE = "only-managed"
    $env:UV_CACHE_DIR = Join-Path $CacheDir "uv-cache"

    Invoke-Checked -Label "uv python install $PythonVersion" -Exe $uvExe -ArgList @("python", "install", $PythonVersion, "--no-bin", "--no-registry") -WorkingDir $RepoRoot

    $managedPyExe = (& $uvExe python find $PythonVersion).Trim()
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $managedPyExe)) {
        throw "Failed to locate managed python-build-standalone for Python $PythonVersion"
    }
    $managedPyDir = Split-Path -Parent $managedPyExe
    $targetPyDir = Join-Path $OutputDir "python"
    if (Test-Path -LiteralPath $targetPyDir) {
        Remove-Item -LiteralPath $targetPyDir -Recurse -Force
    }
    Write-BuildLog "Copying python-build-standalone from $managedPyDir to $targetPyDir ..."
    Copy-DirectoryFiltered -Source $managedPyDir -Destination $targetPyDir -ExcludeDirNames @("test") -ExcludeExtensions @()

    $payloadPyExe = Join-Path $targetPyDir "python.exe"
    $payloadPywExe = Join-Path $targetPyDir "pythonw.exe"
    if (-not (Test-Path -LiteralPath $payloadPyExe) -or -not (Test-Path -LiteralPath $payloadPywExe)) {
        throw "Standalone Python payload is missing python.exe or pythonw.exe in $targetPyDir"
    }

    # Remove PEP 668 EXTERNALLY-MANAGED marker from copied standalone runtime so uv pip install can populate site-packages
    Get-ChildItem -LiteralPath $targetPyDir -Filter "EXTERNALLY-MANAGED" -Recurse -File -ErrorAction SilentlyContinue | ForEach-Object {
        Write-BuildLog "Removing PEP 668 marker: $($_.FullName)"
        Remove-Item -LiteralPath $_.FullName -Force
    }

    $reqLockPath = Join-Path $CacheDir "requirements.runtime.lock.txt"
    Invoke-Checked -Label "uv export locked runtime deps" -Exe $uvExe -ArgList @("export", "--frozen", "--no-dev", "--no-emit-project", "--output-file", $reqLockPath) -WorkingDir $RepoRoot
    Invoke-Checked -Label "uv pip install into standalone python" -Exe $uvExe -ArgList @("pip", "install", "--python", $payloadPyExe, "--break-system-packages", "--compile-bytecode", "--require-hashes", "--no-cache", "-r", $reqLockPath) -WorkingDir $RepoRoot
} finally {
    foreach ($k in $savedUvEnv.Keys) {
        if ($null -eq $savedUvEnv[$k]) {
            Remove-Item -Path "Env:$k" -ErrorAction SilentlyContinue
        } else {
            Set-Item -Path "Env:$k" -Value $savedUvEnv[$k]
        }
    }
}

# 4. Download & verify llama.cpp b12167 (Vulkan GPU + CPU-only)
$llamaBaseOut = Join-Path $OutputDir "tools\llama.cpp"
foreach ($key in @("llama_vulkan", "llama_cpu")) {
    $spec = $PINNED_ASSETS[$key]
    $zipPath = Join-Path $DownloadsCache $spec.FileName
    Invoke-VerifiedFetch -Label $spec.Name -Url $spec.Url -DestPath $zipPath -ExpectedSize $spec.Size -ExpectedSha256 $spec.Sha256
    $subName = if ($key -eq "llama_vulkan") { "b12167-vulkan-x64" } else { "b12167-cpu-x64" }
    $destLlama = Join-Path $llamaBaseOut $subName
    Write-BuildLog "Extracting $($spec.Name) to $destLlama ..."
    Expand-ArchiveFlattenByExe -ZipPath $zipPath -ExeName $spec.ExeName -DestDir $destLlama
}

# 5. Copy backend, pb_launcher runtime, required scripts, docs & legal notices
Write-BuildLog "Copying backend, pb_launcher, runtime scripts, and notices..."
Copy-DirectoryFiltered -Source (Join-Path $RepoRoot "backend") -Destination (Join-Path $OutputDir "backend")

$launcherSrc = Join-Path $RepoRoot "pb_launcher"
$launcherOut = Join-Path $OutputDir "pb_launcher"
New-Item -ItemType Directory -Path $launcherOut -Force | Out-Null
foreach ($pkgFile in @("__init__.py", "_backend_runner.py", "job_object.py", "launcher_core.py", "launcher.pyw", "startup_progress.py")) {
    Copy-Item -LiteralPath (Join-Path $launcherSrc $pkgFile) -Destination (Join-Path $launcherOut $pkgFile) -Force
}

$scriptsOut = Join-Path $OutputDir "scripts"
New-Item -ItemType Directory -Path $scriptsOut -Force | Out-Null
foreach ($scFile in @("model_setup.ps1", "model_registry_common.ps1", "check_active_jobs.py")) {
    Copy-Item -LiteralPath (Join-Path $RepoRoot "scripts\$scFile") -Destination (Join-Path $scriptsOut $scFile) -Force
}

foreach ($rootDoc in @("LICENSE", "COPYRIGHT.md", "THIRD_PARTY_NOTICES.md", "README.md", "pyproject.toml")) {
    $srcDoc = Join-Path $RepoRoot $rootDoc
    if (Test-Path -LiteralPath $srcDoc) {
        Copy-Item -LiteralPath $srcDoc -Destination (Join-Path $OutputDir $rootDoc) -Force
    }
}

$docsOut = Join-Path $OutputDir "docs"
New-Item -ItemType Directory -Path $docsOut -Force | Out-Null
foreach ($docFile in @("SETUP_WINDOWS.md", "MODEL_SELECTION.md", "PUBLIC_LIMITATIONS.md", "EXE_DISTRIBUTION_STRATEGY.md")) {
    $srcDocFile = Join-Path $RepoRoot "docs\$docFile"
    if (Test-Path -LiteralPath $srcDocFile) {
        Copy-Item -LiteralPath $srcDocFile -Destination (Join-Path $docsOut $docFile) -Force
    }
}

# Portable launcher helper batch (convenient for portable ZIP extraction; ASCII-safe)
$portableBat = @"
@echo off
setlocal
start "" "%~dp0python\pythonw.exe" -B "%~dp0pb_launcher\launcher.pyw" %*
"@
[System.IO.File]::WriteAllText((Join-Path $OutputDir "PaperBridgeLocal.bat"), $portableBat, [System.Text.Encoding]::ASCII)

# Write .paperbridge_version.json for SystemUpdater / diagnostics without .git
$pkgVersion = "0.1.0"
$pyprojectRaw = Get-Content -LiteralPath (Join-Path $RepoRoot "pyproject.toml") -Raw -Encoding UTF8
if ($pyprojectRaw -match 'version\s*=\s*"([^"]+)"') {
    $pkgVersion = $Matches[1]
}
$commitSha = ""
$shortSha = ""
if (Get-Command git -ErrorAction SilentlyContinue) {
    try {
        $shaOut = (& git -C $RepoRoot rev-parse HEAD 2>$null)
        if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($shaOut)) {
            $commitSha = $shaOut.Trim()
            $shortSha = $commitSha.Substring(0, [Math]::Min(7, $commitSha.Length))
        }
    } catch {}
}
$verPayload = [ordered]@{
    version      = $pkgVersion
    commit_sha   = $commitSha
    short_sha    = $shortSha
    built_at_utc = ([DateTime]::UtcNow.ToString("o"))
    packaging    = "windows-standalone-payload"
}
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText((Join-Path $OutputDir ".paperbridge_version.json"), ($verPayload | ConvertTo-Json -Depth 4), $utf8NoBom)

# 6. Precompile Python bytecode inside payload so Program Files needs zero runtime writes
Invoke-Checked -Label "compileall backend & pb_launcher" -Exe $payloadPyExe -ArgList @("-m", "compileall", "-q", (Join-Path $OutputDir "backend"), (Join-Path $OutputDir "pb_launcher")) -WorkingDir $OutputDir

# 7. Payload integrity & boundary assertions
Write-BuildLog "Verifying payload structure & boundaries..."
$forbiddenHits = @()
$forbiddenHits += Get-ChildItem -LiteralPath $OutputDir -Filter "*.gguf" -Recurse -File -ErrorAction SilentlyContinue
$forbiddenHits += Get-ChildItem -LiteralPath $OutputDir -Filter "node.exe" -Recurse -File -ErrorAction SilentlyContinue
$forbiddenHits += Get-ChildItem -LiteralPath $OutputDir -Filter ".env" -Recurse -File -ErrorAction SilentlyContinue
$forbiddenHits += Get-ChildItem -LiteralPath $OutputDir -Filter "node_modules" -Recurse -Directory -ErrorAction SilentlyContinue
if ($forbiddenHits.Count -gt 0) {
    $hitList = ($forbiddenHits | ForEach-Object { $_.FullName }) -join "; "
    throw "Forbidden items found in payload: $hitList"
}

$requiredPaths = @(
    (Join-Path $OutputDir "python\python.exe"),
    (Join-Path $OutputDir "python\pythonw.exe"),
    (Join-Path $OutputDir "frontend\dist\index.html"),
    (Join-Path $OutputDir "tools\llama.cpp\b12167-vulkan-x64\llama-server.exe"),
    (Join-Path $OutputDir "tools\llama.cpp\b12167-cpu-x64\llama-server.exe"),
    (Join-Path $OutputDir "pb_launcher\launcher_core.py"),
    (Join-Path $OutputDir "pb_launcher\startup_progress.py"),
    (Join-Path $OutputDir "pb_launcher\launcher.pyw"),
    (Join-Path $OutputDir "scripts\model_setup.ps1"),
    (Join-Path $OutputDir "THIRD_PARTY_NOTICES.md"),
    (Join-Path $OutputDir "LICENSE")
)
foreach ($rp in $requiredPaths) {
    if (-not (Test-Path -LiteralPath $rp)) {
        throw "Required payload item missing: $rp"
    }
}

# Smoke import test against isolated temp runtime dir (leaves OutputDir untouched)
$tmpSmokeRt = Join-Path ([System.IO.Path]::GetTempPath()) ("pb_payload_smoke_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
$prevRt = $env:PAPERBRIDGE_RUNTIME_DIR
$prevPyBc = $env:PYTHONDONTWRITEBYTECODE
try {
    $env:PAPERBRIDGE_RUNTIME_DIR = $tmpSmokeRt
    $env:PYTHONDONTWRITEBYTECODE = "1"
    Invoke-Checked -Label "payload Python import smoke check" -Exe $payloadPyExe -ArgList @("-B", "-c", "import ast, pathlib, fastapi, uvicorn, fitz, backend.api.app, pb_launcher.launcher_core, pb_launcher.job_object, pb_launcher.startup_progress, pb_launcher._backend_runner; ast.parse(pathlib.Path('pb_launcher/launcher.pyw').read_text(encoding='utf-8')); print('PAYLOAD_IMPORT_OK')") -WorkingDir $OutputDir
} finally {
    if ($null -eq $prevRt) { Remove-Item Env:PAPERBRIDGE_RUNTIME_DIR -ErrorAction SilentlyContinue } else { $env:PAPERBRIDGE_RUNTIME_DIR = $prevRt }
    if ($null -eq $prevPyBc) { Remove-Item Env:PYTHONDONTWRITEBYTECODE -ErrorAction SilentlyContinue } else { $env:PYTHONDONTWRITEBYTECODE = $prevPyBc }
    if (Test-Path -LiteralPath $tmpSmokeRt) {
        Remove-Item -LiteralPath $tmpSmokeRt -Recurse -Force -ErrorAction SilentlyContinue
    }
}

# 8. Optional Portable ZIP archive
if (-not [string]::IsNullOrWhiteSpace($ZipOutputPath)) {
    $ZipOutputPath = [System.IO.Path]::GetFullPath($ZipOutputPath)
    $zipParent = Split-Path -Parent $ZipOutputPath
    if (-not (Test-Path -LiteralPath $zipParent)) {
        New-Item -ItemType Directory -Path $zipParent -Force | Out-Null
    }
    if (Test-Path -LiteralPath $ZipOutputPath) {
        Remove-Item -LiteralPath $ZipOutputPath -Force
    }
    Write-BuildLog "Creating portable ZIP: $ZipOutputPath ..."
    [System.IO.Compression.ZipFile]::CreateFromDirectory($OutputDir, $ZipOutputPath, [System.IO.Compression.CompressionLevel]::Optimal, $false)
    $zipSha = Get-FileSha256Lower -Path $ZipOutputPath
    Write-BuildLog "Portable ZIP ready: $ZipOutputPath (SHA-256: $zipSha)"
}

Write-BuildLog "Payload assembly completed successfully: $OutputDir"
