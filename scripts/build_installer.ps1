#requires -Version 5.1
<#
.SYNOPSIS
    Build the single-file native Chinese Windows installer (`TryDeepSeekFastComputerUse-Setup-<ver>-win64.exe`).

.DESCRIPTION
    Windows PowerShell 5.1 compatible installer build script shared by local builds
    and GitHub Actions (`.github/workflows/release-windows.yml`):
      1. Resolves version from `pyproject.toml` (or explicit `-Version`).
      2. Runs `scripts/build_exe.ps1` unless `-SkipPyInstaller` is set.
      3. Locates Inno Setup 6 (`ISCC.exe`) and compiles `packaging/installer.iss`.
      4. Generates `dist/SHA256SUMS.txt` for release artifacts.
#>

[CmdletBinding()]
param(
    [string]$Version = "",
    [switch]$SkipPyInstaller = $false,
    [switch]$SkipSync = $false,
    [string]$IndexUrl = "https://mirrors.cloud.tencent.com/pypi/simple/"
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$RepoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $RepoRoot

try {
    # 1. Resolve version
    if ([string]::IsNullOrWhiteSpace($Version)) {
        $pyproject = Get-Content -LiteralPath (Join-Path $RepoRoot "pyproject.toml") -Raw -Encoding UTF8
        if ($pyproject -match '(?m)^version\s*=\s*"([^"]+)"') {
            $Version = $Matches[1].Trim()
        } else {
            $Version = "0.1.0"
        }
    }
    $Version = $Version.TrimStart('v', 'V')
    Write-Host "=== Building TryDeepSeekFastComputerUse Setup v$Version ===" -ForegroundColor Cyan

    # 2. Build PyInstaller --onedir bundle first unless skipped
    if (-not $SkipPyInstaller) {
        $buildArgs = @{}
        if ($SkipSync) { $buildArgs["SkipSync"] = $true }
        if (-not [string]::IsNullOrWhiteSpace($IndexUrl)) { $buildArgs["IndexUrl"] = $IndexUrl }
        & (Join-Path $PSScriptRoot "build_exe.ps1") @buildArgs
        if ($LASTEXITCODE -ne 0) {
            throw "scripts/build_exe.ps1 failed with exit code $LASTEXITCODE"
        }
    } else {
        Write-Host "[Skip] Skipping PyInstaller build (-SkipPyInstaller set)." -ForegroundColor Yellow
    }

    $DistAppDir = Join-Path $RepoRoot "dist\TryDeepSeekFastComputerUse"
    if (-not (Test-Path -LiteralPath (Join-Path $DistAppDir "TryDeepSeekFastComputerUse.exe"))) {
        throw "PyInstaller bundle missing at $DistAppDir. Run without -SkipPyInstaller first."
    }

    # Ensure pristine dist folder (no accidental .env or data/) before compiling installer
    $distEnv = Join-Path $DistAppDir ".env"
    if (Test-Path -LiteralPath $distEnv) {
        Remove-Item -LiteralPath $distEnv -Force
    }
    $distData = Join-Path $DistAppDir "data"
    if (Test-Path -LiteralPath $distData) {
        Remove-Item -LiteralPath $distData -Recurse -Force
    }

    # 3. Locate Inno Setup 6 ISCC.exe
    $candidatePaths = @(
        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "C:\Program Files\Inno Setup 6\ISCC.exe",
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe")
    )
    $isccCmd = Get-Command "ISCC.exe" -ErrorAction SilentlyContinue
    if ($isccCmd) {
        $candidatePaths = @($isccCmd.Source) + $candidatePaths
    }
    $IsccPath = $candidatePaths | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -First 1
    if (-not $IsccPath) {
        throw "Inno Setup 6 (ISCC.exe) not found. Install it via: winget install --id JRSoftware.InnoSetup -e"
    }

    Write-Host "[Installer] Compiling packaging\installer.iss via $IsccPath..." -ForegroundColor Cyan
    $t0 = Get-Date
    & $IsccPath "/Qp" "/DMyAppVersion=$Version" (Join-Path $RepoRoot "packaging\installer.iss")
    if ($LASTEXITCODE -ne 0) {
        throw "ISCC.exe failed with exit code $LASTEXITCODE"
    }
    $secs = [math]::Round(((Get-Date) - $t0).TotalSeconds, 1)

    $SetupExe = Join-Path $RepoRoot "dist\TryDeepSeekFastComputerUse-Setup-$Version-win64.exe"
    if (-not (Test-Path -LiteralPath $SetupExe)) {
        throw "Expected installer not found at $SetupExe"
    }

    # 4. Generate SHA256SUMS.txt
    $ZipPath = Join-Path $RepoRoot "dist\TryDeepSeekFastComputerUse-Portable-win64.zip"
    $hashLines = @()
    foreach ($artifact in @($SetupExe, $ZipPath)) {
        if (Test-Path -LiteralPath $artifact) {
            $h = (Get-FileHash -LiteralPath $artifact -Algorithm SHA256).Hash.ToLowerInvariant()
            $name = Split-Path -Leaf $artifact
            $hashLines += "$h  $name"
        }
    }
    $ShaFile = Join-Path $RepoRoot "dist\SHA256SUMS.txt"
    [System.IO.File]::WriteAllText($ShaFile, ($hashLines -join "`n") + "`n", (New-Object System.Text.UTF8Encoding($false)))

    $setupMB = [math]::Round((Get-Item -LiteralPath $SetupExe).Length / 1MB, 2)
    Write-Host ""
    Write-Host "=== Native Installer Built in ${secs}s ===" -ForegroundColor Green
    Write-Host "  Setup EXE : $SetupExe ($setupMB MB)"
    Write-Host "  Checksums : $ShaFile"
    foreach ($line in $hashLines) {
        Write-Host "    $line"
    }
} finally {
    Pop-Location
}
