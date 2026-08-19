# Build NBoard.exe and create NBoard-Setup.exe (includes VB-Cable driver).
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$driverDir = Join-Path $PSScriptRoot "driver"
$driverExe = Join-Path $driverDir "VBCABLE_Setup_x64.exe"
$driverInf = Join-Path $driverDir "vbMmeCable64_win10.inf"
if (-not (Test-Path $driverExe) -or -not (Test-Path $driverInf)) {
    throw "VB-Cable package is incomplete. Extract the full VB-Cable ZIP into the driver folder (EXE, INF, SYS, and CAT files)."
}

Write-Host "Building NBoard.exe..."
& (Join-Path $PSScriptRoot "build.ps1")

$appExe = Join-Path $PSScriptRoot "dist\NBoard.exe"
if (-not (Test-Path $appExe)) {
    throw "Build failed: dist\NBoard.exe was not created."
}

$isccCandidates = @(
    "C:\Inno Setup 6\ISCC.exe",
    (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
    (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe")
)
$iscc = $isccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) {
    Write-Host ""
    Write-Host "Inno Setup 6 is required to create the installer."
    Write-Host "Download: https://jrsoftware.org/isdl.php"
    Write-Host ""
    Write-Host "After installing Inno Setup, run this script again."
    Write-Host "NBoard.exe is ready at: dist\NBoard.exe"
    exit 1
}

$issFile = Join-Path $PSScriptRoot "installer\NBoard.iss"
Write-Host ""
Write-Host "Creating installer with Inno Setup..."
& $iscc $issFile

$setupExe = Join-Path $PSScriptRoot "dist\NBoard-Setup.exe"
if (-not (Test-Path $setupExe)) {
    throw "Installer build failed: dist\NBoard-Setup.exe was not created."
}

Write-Host ""
Write-Host "Built: dist\NBoard-Setup.exe"
Write-Host "  - Installs N board to Program Files"
Write-Host "  - Installs VB-Audio Virtual Cable driver"
Write-Host "  - Creates Start Menu shortcut"
