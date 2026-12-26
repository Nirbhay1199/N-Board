# Build NBoard.exe (no console window, bundled ffmpeg + PySide6).
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Host "Creating .venv..."
    python -m venv .venv
}

Write-Host "Installing dependencies into .venv..."
& $venvPython -m pip install -r requirements.txt

& $venvPython prepare_icon.py

$ffmpegExe = Join-Path $PSScriptRoot "vendor\ffmpeg\ffmpeg.exe"
if (-not (Test-Path $ffmpegExe)) {
    Write-Host "Downloading ffmpeg..."
    $zipUrl = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"
    $zipPath = Join-Path $env:TEMP "soundboard-ffmpeg.zip"
    $extractDir = Join-Path $env:TEMP "soundboard-ffmpeg-extract"

    Invoke-WebRequest -Uri $zipUrl -OutFile $zipPath -UseBasicParsing
    if (Test-Path $extractDir) {
        Remove-Item $extractDir -Recurse -Force
    }
    Expand-Archive -Path $zipPath -DestinationPath $extractDir -Force

    $found = Get-ChildItem -Path $extractDir -Recurse -Filter "ffmpeg.exe" |
        Where-Object { $_.Directory.Name -eq "bin" } |
        Select-Object -First 1
    if (-not $found) {
        throw "ffmpeg.exe not found in downloaded archive"
    }

    New-Item -ItemType Directory -Force -Path (Split-Path $ffmpegExe) | Out-Null
    Copy-Item $found.FullName $ffmpegExe -Force
    Remove-Item $zipPath -Force
    Remove-Item $extractDir -Recurse -Force
    Write-Host "Saved: vendor\ffmpeg\ffmpeg.exe"
}

$denoExe = Join-Path $PSScriptRoot "vendor\deno\deno.exe"
if (-not (Test-Path $denoExe)) {
    Write-Host "Downloading Deno (required for YouTube)..."
    $zipUrl = "https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip"
    $zipPath = Join-Path $env:TEMP "soundboard-deno.zip"
    $extractDir = Join-Path $env:TEMP "soundboard-deno-extract"

    Invoke-WebRequest -Uri $zipUrl -OutFile $zipPath -UseBasicParsing
    if (Test-Path $extractDir) {
        Remove-Item $extractDir -Recurse -Force
    }
    Expand-Archive -Path $zipPath -DestinationPath $extractDir -Force

    $found = Get-ChildItem -Path $extractDir -Recurse -Filter "deno.exe" | Select-Object -First 1
    if (-not $found) {
        throw "deno.exe not found in downloaded archive"
    }

    New-Item -ItemType Directory -Force -Path (Split-Path $denoExe) | Out-Null
    Copy-Item $found.FullName $denoExe -Force
    Remove-Item $zipPath -Force
    Remove-Item $extractDir -Recurse -Force
    Write-Host "Saved: vendor\deno\deno.exe"
}

& $venvPython -m PyInstaller --noconfirm --clean soundboard.spec

Write-Host ""
Write-Host "Built: dist\NBoard.exe"
Write-Host ""
Write-Host "To create the installer, run: .\build-installer.ps1"
Write-Host "Install VB-Cable separately from https://vb-audio.com/Cable/"
