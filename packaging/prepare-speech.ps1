# Optional, interactive dependency setup. Never starts LifeTrace or reads personal recordings.
[CmdletBinding()]
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
$root = Join-Path $env:LOCALAPPDATA 'LifeTraceSpeech'
$python = Join-Path $root 'venv\Scripts\python.exe'
$model = Join-Path $root 'tiny.pt'
$digest = "65147644a518d12f04e32d6f3b26facc3f8dd46e5390956a9424a650c0ce22b9"
if (-not $CheckOnly) {
    Write-Output "Optional local transcription setup for LifeTrace. Requires Python 3.12 x64."
    Write-Output "Downloads OpenAI Whisper, PyAV, PyTorch and a 75 MB model. Allow several GB of disk space."
    Write-Output "Destination: $root"
    if ((Read-Host 'Type INSTALL to continue') -cne 'INSTALL') { return }
    if (-not (Test-Path -LiteralPath $python)) {
        python -I -c "import sys; assert sys.version_info[:2]==(3,12) and sys.maxsize>2**32"
        if ($LASTEXITCODE) { throw "Install Python 3.12 x64 first." }
        python -I -m venv "$root\venv"
        if ($LASTEXITCODE) { throw "Could not create speech environment." }
    }
    & $python -I -m pip install openai-whisper==20250625 av==19.0.2
    if ($LASTEXITCODE) { throw "Dependency installation failed." }
    if (-not (Test-Path -LiteralPath $model)) {
        $temp = Join-Path $root ("tiny-"+[guid]::NewGuid().ToString('N')+".tmp")
        Invoke-WebRequest -UseBasicParsing -Uri "https://openaipublic.blob.core.windows.net/main/whisper/models/$digest/tiny.pt" -OutFile $temp
        if ((Get-FileHash -LiteralPath $temp).Hash -ne $digest) { throw "Invalid model download." }
        Move-Item -LiteralPath $temp -Destination $model
    }
}
if (-not (Test-Path -LiteralPath $python)) { throw "Speech environment missing." }
if ((Get-FileHash -LiteralPath $model).Hash -ne $digest) { throw "Model missing or invalid." }
& $python -I -c "import av, whisper, torch"
if ($LASTEXITCODE) { throw "Speech environment failed validation." }
Write-Output "Ready for local transcription."
