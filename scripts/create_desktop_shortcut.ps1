#requires -Version 5.1
<#
.SYNOPSIS
    Create a Windows Desktop shortcut (.lnk) pointing to TryDeepSeekFastComputerUse.exe.
#>

[CmdletBinding()]
param(
    [string]$ExePath = "",
    [string]$ShortcutName = "TryDeepSeekFastComputerUse"
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$RepoRoot = Split-Path -Parent $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($ExePath)) {
    $ExePath = Join-Path $RepoRoot "dist\TryDeepSeekFastComputerUse\TryDeepSeekFastComputerUse.exe"
}

$ExeFull = [System.IO.Path]::GetFullPath($ExePath)
if (-not (Test-Path -LiteralPath $ExeFull)) {
    throw "Executable not found at '$ExeFull'. Run .\scripts\build_exe.ps1 first."
}

$DesktopDir = [Environment]::GetFolderPath("Desktop")
$ShortcutPath = Join-Path $DesktopDir "$ShortcutName.lnk"

$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = $ExeFull
$Shortcut.WorkingDirectory = Split-Path -Parent $ExeFull
$Shortcut.IconLocation = "$ExeFull,0"
$Shortcut.Description = "TryDeepSeekFastComputerUse - DeepSeek Voice & Vision Desktop Agent"
$Shortcut.Save()

Write-Host "Created Desktop shortcut: $ShortcutPath -> $ExeFull" -ForegroundColor Green
