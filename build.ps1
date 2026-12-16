$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$release = 'Yimu-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
$target = Join-Path 'dist' $release
if (Test-Path -LiteralPath $target) { throw 'Release already exists.' }
$previous = $env:YIMU_BUILD_NAME
try {
    $env:YIMU_BUILD_NAME = $release
    & '.\.venv\Scripts\python.exe' -m PyInstaller --noconfirm LinguaGlass.spec
    if ($LASTEXITCODE -ne 0) { throw 'Build failed.' }
    # Public checkouts keep the standalone user guide under docs.
    $guide = if (Test-Path -LiteralPath 'docs/USAGE.md') { 'docs/USAGE.md' } else { 'README.md' }
    Copy-Item -LiteralPath $guide -Destination (Join-Path $target 'README.md')
    Copy-Item -LiteralPath 'THIRD_PARTY.md' -Destination $target
    $license = if (Test-Path -LiteralPath 'scripts/public_repo/LICENSE') { 'scripts/public_repo/LICENSE' } else { 'LICENSE' }
    Copy-Item -LiteralPath $license -Destination $target
    & '.\.venv\Scripts\python.exe' scripts\collect_licenses.py
    if ($LASTEXITCODE -ne 0) { throw 'License collection failed.' }
    & '.\.venv\Scripts\python.exe' -X utf8 scripts\prepare_transfer.py $target
    if ($LASTEXITCODE -ne 0) { throw 'Transfer preparation failed.' }
    Set-Content -LiteralPath 'dist\current.txt' -Value $release -Encoding ascii
    Get-ChildItem -LiteralPath $target -Filter '*.exe' | Select-Object FullName
} finally {
    $env:YIMU_BUILD_NAME = $previous
}
