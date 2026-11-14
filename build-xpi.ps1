# Packs extension\ into dist\doujinvault.xpi (an .xpi is a zip with forward-slash paths).
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
$src = Join-Path $PSScriptRoot 'extension'
$dist = Join-Path $PSScriptRoot 'dist'
$out = Join-Path $dist 'doujinvault.xpi'
New-Item -ItemType Directory -Force $dist | Out-Null
if (Test-Path $out) { Remove-Item $out }
$zip = [System.IO.Compression.ZipFile]::Open($out, 'Create')
try {
    Get-ChildItem $src -File -Recurse | ForEach-Object {
        $name = $_.FullName.Substring($src.Length + 1).Replace('\', '/')
        [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $_.FullName, $name) | Out-Null
    }
} finally { $zip.Dispose() }
Write-Host "Built $out"
