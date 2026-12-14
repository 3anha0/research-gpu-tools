param(
    [string]$ClientExecutable='',
    [string]$TunnelExecutable='',
    [string]$ExpectedHelperSHA256=''
)
$ErrorActionPreference='Stop'
if(-not $TunnelExecutable){$TunnelExecutable=Join-Path $PSScriptRoot '..\..\shared\dist\ServiceTunnel.exe'}
if(-not $ClientExecutable){$ClientExecutable=Join-Path $PSScriptRoot 'dist\SAM2对象跟踪.exe'}
# 在 Windows PowerShell 的反射专用上下文读取资源，绝不执行客户端入口。
$assembly=[Reflection.Assembly]::ReflectionOnlyLoadFrom([IO.Path]::GetFullPath($ClientExecutable))
$resource=$assembly.GetManifestResourceStream('ServiceTunnel.exe')
if($null -eq $resource){throw '客户端没有嵌入 ServiceTunnel.exe。'}
$memory=[IO.MemoryStream]::new()
try {$resource.CopyTo($memory);$embedded=$memory.ToArray()} finally {$resource.Dispose();$memory.Dispose()}
$original=[IO.File]::ReadAllBytes($TunnelExecutable)
if([Convert]::ToBase64String($embedded) -cne [Convert]::ToBase64String($original)){throw '嵌入 helper 与指定正式文件不同。'}
$algorithm=[Security.Cryptography.SHA256]::Create()
$stream=[IO.File]::OpenRead($ClientExecutable)
try {
    $helperHash=[BitConverter]::ToString($algorithm.ComputeHash($embedded)).Replace('-','').ToLowerInvariant()
    $clientHash=[BitConverter]::ToString($algorithm.ComputeHash($stream)).Replace('-','').ToLowerInvariant()
} finally {$stream.Dispose();$algorithm.Dispose()}
if($ExpectedHelperSHA256 -and $helperHash -ne $ExpectedHelperSHA256){throw '连接器哈希与指定值不一致。'}
$result=[ordered]@{time=(Get-Date -Format o);client=[IO.Path]::GetFullPath($ClientExecutable);client_bytes=(Get-Item -LiteralPath $ClientExecutable).Length;client_sha256=$clientHash;embedded_resource='ServiceTunnel.exe';embedded_helper_bytes=$embedded.Length;embedded_helper_sha256=$helperHash;helper_byte_equal=$true;gui_started=$false}
$json=$result|ConvertTo-Json -Depth 4
[IO.File]::WriteAllText((Join-Path (Split-Path -Parent $ClientExecutable) 'package-verification.json'),$json,[Text.UTF8Encoding]::new($false))
$json
