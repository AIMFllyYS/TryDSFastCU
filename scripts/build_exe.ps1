#requires -Version 5.1
<#
.SYNOPSIS
    Build TryDeepSeekFastComputerUse Windows --onedir --windowed executable via PyInstaller.

.DESCRIPTION
    Windows PowerShell 5.1 compatible packaging script:
      1. Syncs dependencies (including `build` extra) via uv.
      2. Generates multi-resolution `packaging/app.ico` headlessly (`QT_QPA_PLATFORM=offscreen`).
      3. Runs PyInstaller against `packaging/TryDeepSeekFastComputerUse.spec`.
      4. Verifies no secrets (`.env`) or `data/` were bundled into `_internal/`.
      5. Copies clean `.env.example` into `dist/TryDeepSeekFastComputerUse/`.
         Use `-CopyLocalEnv` only for private local convenience (default: $false).
#>

[CmdletBinding()]
param(
    [switch]$CopyLocalEnv = $false,
    [switch]$SkipSync = $false,
    [string]$IndexUrl = "https://mirrors.cloud.tencent.com/pypi/simple/"
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$RepoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $RepoRoot

try {
    $env:UV_LINK_MODE = "copy"

    if (-not $SkipSync) {
        Write-Host "[1/5] Syncing Python dependencies (+build extra) via uv..." -ForegroundColor Cyan
        uv sync --extra dev --extra build --default-index $IndexUrl
        if ($LASTEXITCODE -ne 0) {
            throw "uv sync failed with exit code $LASTEXITCODE"
        }
    } else {
        Write-Host "[1/5] Skipping uv sync (-SkipSync set)." -ForegroundColor Yellow
    }

    Write-Host "[2/5] Generating multi-resolution packaging/app.ico (offscreen)..." -ForegroundColor Cyan
    $prevQpa = $env:QT_QPA_PLATFORM
    $env:QT_QPA_PLATFORM = "offscreen"
    try {
        uv run python packaging/generate_icon.py
        if ($LASTEXITCODE -ne 0) {
            throw "packaging/generate_icon.py failed with exit code $LASTEXITCODE"
        }
    } finally {
        if ($null -eq $prevQpa) {
            Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue
        } else {
            $env:QT_QPA_PLATFORM = $prevQpa
        }
    }

    Write-Host "[3/5] Running PyInstaller (--onedir --windowed)..." -ForegroundColor Cyan
    $DistDir = Join-Path $RepoRoot "dist\TryDeepSeekFastComputerUse"
    $running = Get-CimInstance Win32_Process -Filter "Name = 'TryDeepSeekFastComputerUse.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($DistDir, [System.StringComparison]::OrdinalIgnoreCase) }
    if ($running) {
        foreach ($proc in $running) {
            Write-Host "  Stopping running instance from dist/ (PID $($proc.ProcessId)) before rebuild..." -ForegroundColor Yellow
            Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
        }
        Start-Sleep -Milliseconds 400
    }
    $t0 = Get-Date
    uv run pyinstaller --noconfirm --clean packaging/TryDeepSeekFastComputerUse.spec
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed with exit code $LASTEXITCODE"
    }
    $buildSecs = [math]::Round(((Get-Date) - $t0).TotalSeconds, 1)

    $ExePath = Join-Path $DistDir "TryDeepSeekFastComputerUse.exe"
    $InternalDir = Join-Path $DistDir "_internal"

    if (-not (Test-Path -LiteralPath $ExePath)) {
        throw "Expected executable not found at $ExePath"
    }

    Write-Host "[4/5] Verifying bundle hygiene, writing 使用说明.txt & copying .env.example..." -ForegroundColor Cyan
    $leakedEnv = Get-ChildItem -Path $InternalDir -Recurse -Force -Filter ".env" -ErrorAction SilentlyContinue
    if ($leakedEnv) {
        throw "SECURITY ERROR: .env leaked into $InternalDir"
    }
    if (Test-Path -LiteralPath (Join-Path $InternalDir "data")) {
        throw "SECURITY ERROR: data/ leaked into $InternalDir"
    }

    # Ensure pristine portable root (no leftover .env or data/) before zipping
    $distEnv = Join-Path $DistDir ".env"
    if (Test-Path -LiteralPath $distEnv) {
        Remove-Item -LiteralPath $distEnv -Force
    }
    $distData = Join-Path $DistDir "data"
    if (Test-Path -LiteralPath $distData) {
        Remove-Item -LiteralPath $distData -Recurse -Force
    }

    $EnvExampleSrc = Join-Path $RepoRoot ".env.example"
    if (Test-Path -LiteralPath $EnvExampleSrc) {
        Copy-Item -LiteralPath $EnvExampleSrc -Destination (Join-Path $DistDir ".env.example") -Force
    }

    $QuickstartPath = Join-Path $DistDir "使用说明.txt"
    $QuickstartText = @(
        "TryDeepSeekFastComputerUse — Windows 独立便携版使用说明"
        "========================================================"
        ""
        "1. 解压任意目录（无需安装 Python 或任何依赖库）。"
        "2. 双击 TryDeepSeekFastComputerUse.exe 打开设置面板。"
        "3. 首次使用请在「DeepSeek 引擎」填入你的 DeepSeek API Key，点击「保存到 .env」即刻生效（无需重启）。"
        "4. 点击右上角「开启流式模式」（全局热键 Ctrl+Alt+S）即可开始语音 / 文字控屏。"
        ""
        "安全急停方式（随时生效）："
        "- 全局热键：Ctrl + Shift + F12（备用：Alt + Shift + Esc）"
        "- 键盘双击：快速双击 Esc"
        "- 鼠标接管：AI 操作期间快速甩动鼠标即可立即暂停"
        ""
        "应用内常用快捷键："
        "- 主窗口：Ctrl+1/2/3 切页 · Alt+1~5 切设置分类 · Ctrl+S 保存 · Ctrl+D 体检 · Ctrl+T Trace · Ctrl+Shift+D Dry-Run"
        "- 悬浮条：Alt+M 语音/文本 · Alt+T TTS · Alt+H 思考浮窗 · Alt+P 暂停 · Alt+I Trace · 双击胶囊回中"
        "- 文本指令框：Enter 发送 · Esc 返回语音 · 上/下方向键翻阅历史指令"
        ""
        "数据与日志："
        "- 便携模式下配置与会话记录自动保存在同目录 data\ 文件夹（若所在目录只读，则自动回落至 %LOCALAPPDATA%\TryDeepSeekFastComputerUse\）。"
        "- 如需操作管理员权限窗口，可在设置面板点击「以管理员身份重启」。"
        "- 注意：请勿将你个人保存后的 .env 文件随压缩包转发给他人！"
    ) -join "`r`n"
    [System.IO.File]::WriteAllText($QuickstartPath, $QuickstartText + "`r`n", (New-Object System.Text.UTF8Encoding($false)))

    Write-Host "[5/5] Creating shareable portable archive dist\TryDeepSeekFastComputerUse-Portable-win64.zip..." -ForegroundColor Cyan
    $ZipPath = Join-Path $RepoRoot "dist\TryDeepSeekFastComputerUse-Portable-win64.zip"
    if (Test-Path -LiteralPath $ZipPath) {
        Remove-Item -LiteralPath $ZipPath -Force
    }
    Compress-Archive -Path $DistDir -DestinationPath $ZipPath -Force
    if (-not (Test-Path -LiteralPath $ZipPath)) {
        throw "Failed to create portable archive at $ZipPath"
    }
    $zipMB = [math]::Round((Get-Item -LiteralPath $ZipPath).Length / 1MB, 2)

    if ($CopyLocalEnv) {
        $LocalEnvSrc = Join-Path $RepoRoot ".env"
        if (Test-Path -LiteralPath $LocalEnvSrc) {
            Copy-Item -LiteralPath $LocalEnvSrc -Destination $distEnv -Force
            Write-Host "  [WARN] Copied local .env into dist\TryDeepSeekFastComputerUse\ (-CopyLocalEnv set; ZIP stays clean, DO NOT redistribute dist\ folder!)." -ForegroundColor Yellow
        } else {
            Write-Host "  [WARN] -CopyLocalEnv specified, but no .env exists at $LocalEnvSrc" -ForegroundColor Yellow
        }
    }

    $allFiles = Get-ChildItem -Path $DistDir -Recurse -File
    $totalBytes = ($allFiles | Measure-Object -Property Length -Sum).Sum
    $totalMB = [math]::Round($totalBytes / 1MB, 2)
    $exeMB = [math]::Round((Get-Item -LiteralPath $ExePath).Length / 1MB, 2)

    Write-Host ""
    Write-Host "=== Build Succeeded in ${buildSecs}s ===" -ForegroundColor Green
    Write-Host "  EXE Path     : $ExePath ($exeMB MB)"
    Write-Host "  Bundle Size  : $totalMB MB across $($allFiles.Count) files"
    Write-Host "  Portable ZIP : $ZipPath ($zipMB MB)"
    Write-Host ""
    Write-Host "Quick usage:" -ForegroundColor Cyan
    Write-Host "  1) Double-click $ExePath (opens Settings-First cockpit; paste DeepSeek API Key to save .env)"
    Write-Host "  2) Share clean ZIP      : $ZipPath (zero secrets, unzip & run anywhere)"
    Write-Host "  3) Headless diagnostics : & `"$ExePath`" --diagnostics-only --dry-run --diagnostics-out diag.json"
    Write-Host "  4) Desktop shortcut     : .\scripts\create_desktop_shortcut.ps1"
} finally {
    Pop-Location
}
