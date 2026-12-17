# Downloads what page translation needs into ocr\ next to this script: llama.cpp's llama-server (CUDA build for
# NVIDIA cards, or -Cpu for the plain one), the Qwen3-VL vision model with its projector, and the comic text
# detector (comic-text-detector from manga-image-translator, ONNX), plus onnxruntime for the vault's Python.
# Usage: powershell -ExecutionPolicy Bypass -File get-ocr-model.ps1 [-Size 4B|8B] [-Cpu] [-Python <python.exe>]
# 4B (about 3.3 GB) fits next to a game on an 8 GB card; 8B (about 6.2 GB) reads and translates better.
param([ValidateSet('4B', '8B')][string]$Size = '4B', [switch]$Cpu,
      [string]$Python = (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'))
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$ocr = Join-Path $PSScriptRoot 'ocr'
$models = Join-Path $ocr 'models'
$llama = Join-Path $ocr 'llama'
$detector = Join-Path $ocr 'detector'
New-Item -ItemType Directory -Force $models, $llama, $detector | Out-Null

if (-not (Test-Path (Join-Path $llama 'llama-server.exe'))) {
    $rel = Invoke-RestMethod 'https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=10'
    $kind = if ($Cpu) { 'bin-win-cpu-x64' } else { 'bin-win-cuda-13.5-x64' }
    $release = $rel | Where-Object { $_.assets.name -match "llama-.*-$kind\.zip" } | Select-Object -First 1
    $assets = $release.assets | Where-Object { $_.name -match "^llama-.*-$kind\.zip$" -or (-not $Cpu -and $_.name -match '^cudart-llama-bin-win-cuda-13\.5-x64\.zip$') }
    foreach ($a in $assets) {
        $zip = Join-Path $ocr $a.name
        Write-Host "Downloading $($a.name)"
        Invoke-WebRequest $a.browser_download_url -OutFile $zip
        Expand-Archive $zip -DestinationPath $llama -Force
        Remove-Item $zip
    }
}

$repo = "https://huggingface.co/Qwen/Qwen3-VL-$Size-Instruct-GGUF/resolve/main"
foreach ($f in "Qwen3VL-$Size-Instruct-Q4_K_M.gguf", "mmproj-Qwen3VL-$Size-Instruct-F16.gguf") {
    $dest = Join-Path $models $f
    if (Test-Path $dest) { continue }
    Write-Host "Downloading $f"
    Invoke-WebRequest "$repo/$f" -OutFile "$dest.part"
    Move-Item "$dest.part" $dest
}
$det = Join-Path $detector 'comictextdetector.pt.onnx'
if (-not (Test-Path $det)) {
    Write-Host 'Downloading the comic text detector'
    Invoke-WebRequest 'https://github.com/zyddnys/manga-image-translator/releases/download/beta-0.3/comictextdetector.pt.onnx' -OutFile "$det.part"
    $hash = (Get-FileHash "$det.part" -Algorithm SHA256).Hash
    if ($hash -ne '1A86ACE74961413CBD650002E7BB4DCEC4980FFA21B2F19B86933372071D718F') { Remove-Item "$det.part"; throw "detector download has an unexpected hash $hash" }
    Move-Item "$det.part" $det
}
& $Python -m pip install --quiet --disable-pip-version-check onnxruntime numpy
Write-Host "Done. Restart the vault; with several models in ocr\models set VAULT_OCR_MODEL to the file name to use."
