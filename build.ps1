# Construit l'exécutable MetalUpdate.exe (dossier dist/)
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

if (-not (Test-Path .venv\Scripts\python.exe)) {
    Write-Host "Création de l'environnement virtuel…" -ForegroundColor Cyan
    python -m venv .venv
}

.venv\Scripts\python.exe -m pip install --quiet --upgrade pip
.venv\Scripts\python.exe -m pip install --quiet -r requirements.txt pyinstaller

Write-Host "Construction PyInstaller…" -ForegroundColor Cyan
.venv\Scripts\python.exe -m PyInstaller `
    --onefile `
    --name MetalUpdate `
    --add-data "web;web" `
    --hidden-import tkinter `
    --hidden-import tkinter.filedialog `
    --distpath dist `
    --workpath build `
    --specpath . `
    app.py

Write-Host ""
Write-Host "✓ Exécutable : dist\MetalUpdate.exe" -ForegroundColor Green
