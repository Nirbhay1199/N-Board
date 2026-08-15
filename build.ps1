# Build NBoard.exe (no console window, bundled ffmpeg + Tcl/Tk).
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Host "Creating .venv..."
    python -m venv .venv
}

Write-Host "Installing dependencies into .venv..."
& $venvPython -m pip install -r requirements.txt

& $venvPython prepare_tcltk.py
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

& $venvPython -m PyInstaller --noconfirm --clean soundboard.spec

Write-Host ""
Write-Host "Built: dist\NBoard.exe"
Write-Host ""
Write-Host "To create the full installer (N board + VB-Cable), run: .\build-installer.ps1"
