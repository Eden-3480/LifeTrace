[CmdletBinding()]
param([switch]$WithAndroid)
$ErrorActionPreference='Stop'
Set-Location $PSScriptRoot
$env:QT_QPA_PLATFORM='offscreen'
$env:QT_QPA_FONTDIR="$env:WINDIR\Fonts"
$compiler="$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (!(Test-Path -LiteralPath $compiler)) { throw "Need .NET Framework 4.x x64" }
$setup="$PSScriptRoot\dist\LifeTrace-Setup.exe"
$exe="$PSScriptRoot\dist\LifeTrace.exe"
$version = python release_info.py --windows
if ($LASTEXITCODE -or !$version) { throw "Missing release version" }
function Test-ReleaseProgram([string]$path) {
    $actual = [Diagnostics.FileVersionInfo]::GetVersionInfo($path).ProductVersion
    if ($actual -ne $version) { throw "Expected $version but found $actual in $path" }
    $proc=Start-Process -FilePath $path -ArgumentList '--self-test' -WindowStyle Hidden -PassThru -Wait
    if ($proc.ExitCode -ne 0) { throw "Package self-test failed ($($proc.ExitCode))" }
}
Test-ReleaseProgram $exe
Test-ReleaseProgram "$PSScriptRoot\dist\LifeTrace-MCP.exe"
& $compiler /nologo /target:winexe /platform:x64 /optimize+ /codepage:65001 /reference:Microsoft.CSharp.dll /reference:System.Windows.Forms.dll "/resource:$exe,LifeTrace.exe" "/out:$setup" "packaging\Setup.cs" "build\AssemblyInfo.cs"
if ($LASTEXITCODE) { throw "Installer build failed" }
Test-ReleaseProgram $setup
python packaging\bundle.py --installer
if ($LASTEXITCODE) { throw "Installer checksum failed" }
# Both archives must use this exact installer, including its PE timestamp.
python packaging\bundle.py
if ($LASTEXITCODE) { throw "Windows archive verification failed" }
if ($WithAndroid) {
    python packaging\bundle.py --android
    if ($LASTEXITCODE) { throw "Android bundle verification failed" }
}
