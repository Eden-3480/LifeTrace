param([switch]$Trial)

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$env:PYTHONPATH = "$PSScriptRoot\.deps"
$env:PYINSTALLER_CONFIG_DIR = "$PSScriptRoot\build\cache"
$name = if ($Trial) { 'LifeTrace-1.6.1-Trial' } else { 'LifeTrace' }
$entry = if ($Trial) { 'trial.py' } else { 'main.py' }
python release_info.py --windows
if ($LASTEXITCODE) { throw 'Invalid release properties' }
$versionArgs = @()
if (!$Trial) { $versionArgs = @('--version-file', 'build\windows.version') }
python -m PyInstaller --noconfirm --windowed --onefile --add-data "release.properties;." --name $name --log-level WARN @versionArgs $entry
if ($LASTEXITCODE -ne 0) { throw 'Build failed' }
