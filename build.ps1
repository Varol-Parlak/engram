$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (!(Test-Path -LiteralPath $python)) {
    throw "Create .venv with Windows CPython and install requirements-build.txt first."
}
& $python -m unittest discover
if ($LASTEXITCODE) { throw "Tests failed" }
& $python -m tests.desktop_smoke
if ($LASTEXITCODE) { throw "Desktop smoke test failed" }
& $python -m tests.ai_desktop_smoke
if ($LASTEXITCODE) { throw "AI desktop smoke test failed" }
& $python -m PyInstaller --noconfirm --onefile --windowed --name EngramSetup launcher.py
if ($LASTEXITCODE) { throw "Packaging failed" }
& $python -m tests.packaged_smoke
if ($LASTEXITCODE) { throw "Packaged smoke test failed" }
