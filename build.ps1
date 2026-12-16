#requires -Version 7.0
param([string]$BuildDir = (Join-Path $env:TEMP 'SimilarFilesBuild'))
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
New-Item -ItemType Directory -Force $BuildDir | Out-Null
Push-Location $BuildDir
try {
    if (!(Test-Path .venv\Scripts\python.exe)) {
        python -m venv .venv
    }
    $python = '.\.venv\Scripts\python.exe'
    & $python -m pip install --disable-pip-version-check -r "$PSScriptRoot\requirements.txt"
    $ffmpeg = (Get-Item (Get-Command ffmpeg.exe).Source).ResolveLinkTarget($true)
    if (!$ffmpeg) { $ffmpeg = Get-Item (Get-Command ffmpeg.exe).Source }
    $ffprobe = Join-Path $ffmpeg.DirectoryName 'ffprobe.exe'
    if (!(& $ffmpeg.FullName -hide_banner -muxers | Select-String 'chromaprint')) {
        throw '需要含 Chromaprint 的静态 FFmpeg 和 FFprobe'
    }
    $env:PYTHONUTF8 = '1'
    & $python -m PyInstaller --noconfirm --onefile --windowed --noupx --name SimilarFiles-v2.2 `
        --icon "$PSScriptRoot\app.ico" --paths $PSScriptRoot `
        --add-binary "$($ffmpeg.FullName);." --add-binary "$ffprobe;." `
        --add-binary ".venv\Lib\site-packages\opencc.libs\*.dll;opencc.libs" `
        --add-data ".venv\Lib\site-packages\opencc\clib\share\opencc;opencc/clib/share/opencc" `
        --collect-submodules av --hidden-import av._bundle `
        --add-binary ".venv\Lib\site-packages\av.libs\*.dll;av.libs" `
        --hidden-import opencc.clib.opencc_clib "$PSScriptRoot\main.py"
    Get-Item .\dist\SimilarFiles-v2.2.exe
} finally {
    Pop-Location
}
