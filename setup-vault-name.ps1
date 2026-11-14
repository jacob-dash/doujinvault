# One-time setup on a PC: makes https://vault/ open the library.
#   1. adds "127.0.0.2 vault" to the hosts file (asks for administrator approval once)
#   2. creates the HTTPS certificate in tls\ if there is none (needs openssl, which comes with Git for Windows)
# Safe to run again: it only does what is still missing.
# Run:  powershell -ExecutionPolicy Bypass -File setup-vault-name.ps1

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$tls = Join-Path $root 'tls'
$hosts = Join-Path $env:windir 'System32\drivers\etc\hosts'
$line = '127.0.0.2 vault'

# --- 1. the name ---------------------------------------------------------------------------------
if (Select-String -Path $hosts -Pattern '^\s*127\.0\.0\.2\s+vault\s*$' -Quiet) {
  Write-Host 'Name "vault": already set.'
} else {
  Write-Host 'Name "vault": adding it to the hosts file (approve the administrator prompt)...'
  $cmd = "Add-Content -Path '$hosts' -Value ([Environment]::NewLine + '$line') -Encoding ascii"
  try { Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList '-NoProfile', '-Command', $cmd }
  catch { Write-Host "  Not added ($($_.Exception.Message)). Add this line to $hosts yourself: $line" }
  ipconfig /flushdns | Out-Null
}

# --- 2. the certificate --------------------------------------------------------------------------
if ((Test-Path (Join-Path $tls 'cert.pem')) -and (Test-Path (Join-Path $tls 'key.pem'))) {
  Write-Host 'Certificate: already there.'
} else {
  $openssl = (Get-Command openssl -ErrorAction SilentlyContinue).Source
  if (-not $openssl) {
    $openssl = @("$env:ProgramFiles\Git\usr\bin\openssl.exe", "$env:ProgramFiles\Git\mingw64\bin\openssl.exe",
                 "$env:LOCALAPPDATA\Programs\Git\usr\bin\openssl.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
  }
  if (-not $openssl) {
    Write-Host 'Certificate: openssl not found. Install Git for Windows and run this again. Until then http://vault/ works without HTTPS.'
  } else {
    New-Item -ItemType Directory -Force $tls | Out-Null
    Push-Location $tls
    try {
      # A private authority that may only vouch for the name "vault"; its key is deleted once the certificate is signed.
      @"
[req]
distinguished_name=dn
x509_extensions=v3
prompt=no
[dn]
CN=DoujinVault local (this PC only)
[v3]
basicConstraints=critical,CA:TRUE,pathlen:0
keyUsage=critical,keyCertSign
nameConstraints=critical,permitted;DNS:vault
subjectKeyIdentifier=hash
"@ | Set-Content -Encoding ascii ca.cnf
      @"
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth
subjectAltName=DNS:vault
authorityKeyIdentifier=keyid
"@ | Set-Content -Encoding ascii leaf.ext
      @"
[req]
distinguished_name=dn
prompt=no
[dn]
CN=vault
"@ | Set-Content -Encoding ascii leaf.cnf
      $env:MSYS_NO_PATHCONV = '1'
      $ErrorActionPreference = 'Continue'   # openssl writes progress to stderr
      & $openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -keyout ca.key -out vault-ca.crt -days 3650 -config ca.cnf 2>$null
      & $openssl req -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -keyout key.pem -out leaf.csr -config leaf.cnf 2>$null
      & $openssl x509 -req -in leaf.csr -CA vault-ca.crt -CAkey ca.key -CAcreateserial -out cert.pem -days 3650 -extfile leaf.ext 2>$null
      $ErrorActionPreference = 'Stop'
      Remove-Item ca.key, ca.cnf, leaf.ext, leaf.cnf, leaf.csr, vault-ca.srl -ErrorAction SilentlyContinue
      if (Test-Path cert.pem) { Write-Host 'Certificate: created.' } else { Write-Host 'Certificate: openssl failed; http://vault/ still works without HTTPS.' }
    } finally { Pop-Location }
  }
}

Write-Host ''
Write-Host 'Last step, once per browser: import the certificate so https://vault/ is trusted.'
Write-Host '  Settings > Privacy & Security > Certificates > View Certificates > Authorities > Import'
Write-Host "  File: $(Join-Path $tls 'vault-ca.crt')   and tick ""Trust this CA to identify websites""."
Write-Host 'Then restart the vault (start.bat) and open https://vault/'
