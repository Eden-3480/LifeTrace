$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$env:PYTHONPATH = "$PSScriptRoot\.deps"
$env:PYINSTALLER_CONFIG_DIR = "$PSScriptRoot\build\cache"
python -m PyInstaller --noconfirm --windowed --onefile --name LifeTrace --log-level WARN main.py
if ($LASTEXITCODE -ne 0) { throw 'Build failed' }
