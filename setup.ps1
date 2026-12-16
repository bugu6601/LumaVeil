$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if (-not (Test-Path -LiteralPath '.venv\Scripts\python.exe')) {
    python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.13 x64 is required.' }
}
# CPU and DirectML wheels both install the same onnxruntime package.
if (Test-Path -Path '.venv\Lib\site-packages\onnxruntime-*.dist-info') {
    & '.\.venv\Scripts\python.exe' -m pip uninstall -y onnxruntime
    if ($LASTEXITCODE -ne 0) { throw 'Please check the project virtual environment.' }
    & '.\.venv\Scripts\python.exe' -m pip install --no-deps --force-reinstall onnxruntime-directml==1.24.4 --timeout 90
    if ($LASTEXITCODE -ne 0) { throw 'DirectML migration failed.' }
}
& '.\.venv\Scripts\python.exe' -m pip install -r requirements-dev.txt --timeout 90
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed. See README for a mirror command.' }
& '.\.venv\Scripts\python.exe' scripts\download_models.py
if ($LASTEXITCODE -ne 0) { throw 'Model download failed. Rerun setup.ps1 to retry.' }
& '.\.venv\Scripts\python.exe' scripts\download_ocr.py
if ($LASTEXITCODE -ne 0) { throw 'OCR download failed. Rerun setup.ps1 to retry.' }
& '.\.venv\Scripts\python.exe' scripts\download_multilingual.py
if ($LASTEXITCODE -ne 0) { throw 'Multilingual model download failed. Rerun setup.ps1 to retry.' }
& '.\.venv\Scripts\python.exe' scripts\export_translation.py
if ($LASTEXITCODE -ne 0) { throw 'DirectML graph export failed.' }
Write-Host 'Ready. Double-click the VBS launcher or run .venv\Scripts\pythonw.exe main.py.'
