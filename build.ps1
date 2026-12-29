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
# A --target dependency directory does not automatically process pywin32.pth.
$win32Args = @()
foreach ($dir in @('.deps\win32', '.deps\win32\lib', '.deps\pywin32_system32')) {
    if (Test-Path -LiteralPath $dir) { $win32Args += @('--paths', (Resolve-Path -LiteralPath $dir).Path) }
}
if (Test-Path -LiteralPath '.deps\pywin32_system32') {
    foreach ($dll in (Get-ChildItem -LiteralPath '.deps\pywin32_system32' -File -Filter '*.dll')) {
        $win32Args += @('--add-binary', ($dll.FullName + ';.'))
    }
}
python -m PyInstaller --noconfirm --windowed --onefile --add-data "release.properties;." --name $name --log-level WARN @versionArgs @win32Args $entry
if ($LASTEXITCODE -ne 0) { throw 'Build failed' }
if (!$Trial) {
    python -m PyInstaller --noconfirm --console --onefile --add-data "release.properties;." --version-file 'build\windows.version' --name LifeTrace-MCP --log-level WARN @win32Args mcp_bridge.py
    if ($LASTEXITCODE -ne 0) { throw 'MCP console bridge build failed' }
}
