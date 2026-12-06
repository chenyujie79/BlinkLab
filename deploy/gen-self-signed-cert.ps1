param(
    [string]$Domain = "localhost",
    [string[]]$Ip = @()
)
# 生成自签名证书到 deploy/certs（内网/测试用；公网请换受信任证书）
# 优先用项目 venv 的 Python（cryptography），没有则回退到 openssl
$ErrorActionPreference = "Stop"

$dir = Join-Path $PSScriptRoot "certs"
New-Item -ItemType Directory -Force -Path $dir | Out-Null

$py = Join-Path (Split-Path $PSScriptRoot -Parent) "backend\.venv\Scripts\python.exe"
$pyScript = Join-Path $PSScriptRoot "gen-self-signed-cert.py"

$ipList = @()
foreach ($item in $Ip) {
    $ipList += ($item -split ',' | Where-Object { $_ -ne '' })
}

if (Test-Path $py) {
    $pyArgs = @($pyScript, "--domain", $Domain)
    foreach ($ip in $ipList) { $pyArgs += @("--ip", $ip) }
    & $py @pyArgs
    if ($LASTEXITCODE -eq 0) { exit 0 }
    Write-Error "Python 证书生成失败"
    exit $LASTEXITCODE
}

$openssl = Get-Command openssl -ErrorAction SilentlyContinue
if (-not $openssl) {
    Write-Error "未找到 Python venv 和 openssl，无法生成证书。请先安装依赖或 OpenSSL。"
    exit 1
}

$san = "DNS:$Domain"
foreach ($ip in $ipList) { $san += ",IP:$ip" }

$key  = Join-Path $dir "privkey.pem"
$cert = Join-Path $dir "fullchain.pem"

& $openssl.Source req -x509 -nodes -newkey rsa:2048 -days 365 `
    -keyout $key -out $cert `
    -subj "/CN=$Domain" `
    -addext "subjectAltName=$san"

if ($LASTEXITCODE -ne 0) {
    Write-Error "证书生成失败（openssl 退出码 $LASTEXITCODE）"
    exit $LASTEXITCODE
}

Write-Host "已生成:"
Write-Host "  $cert"
Write-Host "  $key"
Write-Host "自签名证书需要浏览器手动信任；正式环境请替换为受信任证书。"
