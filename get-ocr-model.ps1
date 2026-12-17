# Downloads what page translation needs into ocr\ next to this script: llama.cpp's llama-server (CUDA build for
# NVIDIA cards, or -Cpu for the plain one) and the Qwen3-VL vision model with its projector.
# Usage: powershell -ExecutionPolicy Bypass -File get-ocr-model.ps1 [-Size 4B|8B] [-Cpu]
# 4B (about 3.3 GB) fits next to a game on an 8 GB card; 8B (about 6.2 GB) reads and translates better.
param([ValidateSet('4B', '8B')][string]$Size = '4B', [switch]$Cpu)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$ocr = Join-Path $PSScriptRoot 'ocr'
$models = Join-Path $ocr 'models'
$llama = Join-Path $ocr 'llama'
New-Item -ItemType Directory -Force $models, $llama | Out-Null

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
Write-Host "Done. Restart the vault; with several models in ocr\models set VAULT_OCR_MODEL to the file name to use."
