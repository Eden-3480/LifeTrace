"""Single-image recognition through the installed Windows OCR engine."""
import base64
import os
import subprocess
from pathlib import Path

COMMAND = r"""
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$method=[System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
 $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and $_.GetGenericArguments().Count -eq 1
} | Select-Object -First 1
function Wait-Result($op,$type) {
 $task=$method.MakeGenericMethod($type).Invoke($null,@($op))
 $task.GetAwaiter().GetResult()
}
$engine=[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]::TryCreateFromUserProfileLanguages()
if (!$engine) {exit 3}
$bytes=[Convert]::FromBase64String([Console]::In.ReadToEnd())
$stream=[System.IO.MemoryStream]::new($bytes)
$access=[System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($stream)
$decoderType=[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$decoder=Wait-Result ($decoderType::CreateAsync($access)) $decoderType
$bmp=Wait-Result ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime])
$result=Wait-Result ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult,Windows.Foundation,ContentType=WindowsRuntime])
[Console]::OutputEncoding=[Text.Encoding]::UTF8
[Console]::Write(($result.Lines.Text -join [Environment]::NewLine))
"""


def recognize(png):
    exe = Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-Command", COMMAND],
                            input=base64.b64encode(png), capture_output=True, timeout=40,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise RuntimeError("请检查 Windows OCR 语言包与 PowerShell 可用性")
    return result.stdout.decode("utf-8-sig").strip()

