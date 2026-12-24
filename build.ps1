$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (!(Test-Path -LiteralPath $python)) {
    throw "Create .venv with Windows CPython and install requirements-build.txt first."
}
& $python -m unittest discover
if ($LASTEXITCODE) { throw "Tests failed" }
foreach ($check in "desktop", "ai_desktop", "ask", "memory", "project", "dashboard", "navigation") {
    & $python -m "tests.${check}_smoke"
    if ($LASTEXITCODE) { throw "$check desktop smoke test failed" }
}
& $python -m PyInstaller --noconfirm --onefile --windowed --name EngramSetup --add-data "engram/web_ui:engram/web_ui" launcher.py
if ($LASTEXITCODE) { throw "Packaging failed" }
& $python -m tests.packaged_smoke
if ($LASTEXITCODE) { throw "Packaged smoke test failed" }
