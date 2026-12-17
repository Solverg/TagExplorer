$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $repoRoot
$oldPlatform = $env:QT_QPA_PLATFORM
try {
    $python = @(".venv\Scripts\python.exe", ".codex-python\release-venv\Scripts\python.exe",
                ".codex-python\python.exe") |
        ForEach-Object { Join-Path $repoRoot $_ } |
        Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    if (-not $python) { throw "Set up the project Python environment first." }

    $env:QT_QPA_PLATFORM = "offscreen"
    & $python -m compileall -q core ui desktop_engine.py
    if ($LASTEXITCODE -ne 0) { throw 'Python compilation failed.' }
    & $python -m unittest discover -s tests -v
    if ($LASTEXITCODE -ne 0) { throw 'Python tests failed.' }
    & cargo test --locked --manifest-path src-tauri/Cargo.toml
    if ($LASTEXITCODE -ne 0) { throw 'Rust tests failed.' }
}
finally {
    $env:QT_QPA_PLATFORM = $oldPlatform
    Pop-Location
}
