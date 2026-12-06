# 需要管理员运行：安装本地根证书 + 写 hosts
$ErrorActionPreference = 'Stop'
$dir = 'D:\OpenSpace_Extract\_tools\proxy'
$ca  = Join-Path $dir 'ca.crt'
$hosts = 'C:\Windows\System32\drivers\etc\hosts'
$begin = '# >>> of-ps reverse proxy >>>'
$end   = '# <<< of-ps reverse proxy <<<'

Write-Host "[1/2] install CA -> LocalMachine\Root"
certutil -addstore -f Root $ca | Out-Null
if ($LASTEXITCODE -ne 0) { Write-Host "certutil failed: $LASTEXITCODE" }

Write-Host "[2/2] patch hosts"
$lines = Get-Content $hosts
$keep = New-Object System.Collections.Generic.List[string]
$skip = $false
foreach ($l in $lines) {
  if ($l.Trim() -eq $begin) { $skip = $true; continue }
  if ($l.Trim() -eq $end)   { $skip = $false; continue }
  if (-not $skip) { $keep.Add($l) }
}
$keep.Add($begin)
$keep.Add('127.0.0.1 dsp-prod-of.inutan.com')
$keep.Add('127.0.0.1 sdkapi-of.inutan.com')
$keep.Add('127.0.0.1 sdkapi-sz.inutan.com')
$keep.Add($end)
Set-Content -Path $hosts -Value $keep -Encoding ASCII

Write-Host "=== verify ==="
Select-String -Path $hosts -Pattern 'inutan' | ForEach-Object { $_.Line }
Write-Host "=== done ==="
Start-Sleep -Seconds 2
