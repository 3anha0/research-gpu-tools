param([string]$OutputDirectory='',[string]$TunnelExecutable="",[string]$WebView2Sdk=$env:WEBVIEW2_SDK)
$ErrorActionPreference='Stop'
if(-not $OutputDirectory){$OutputDirectory=Join-Path $PSScriptRoot 'dist'}
if(-not $TunnelExecutable){$TunnelExecutable=Join-Path $PSScriptRoot '..\..\shared\dist\ServiceTunnel.exe'}
if(-not(Test-Path -LiteralPath $TunnelExecutable -PathType Leaf)){throw '请先构建 shared/dist/ServiceTunnel.exe，或通过 -TunnelExecutable 指定连接器。'}
if(-not $WebView2Sdk){$WebView2Sdk=Join-Path $PSScriptRoot 'packages\webview2-1.0.4314.35'}
$sdk=[IO.Path]::GetFullPath($WebView2Sdk)
if(-not (Test-Path -LiteralPath $sdk -PathType Container)){throw '请先执行 restore-webview2.ps1，或通过 -WebView2Sdk 指定解压后的 SDK 目录。'}
$compiler='C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$core=Join-Path $sdk 'lib\net462\Microsoft.Web.WebView2.Core.dll'
$forms=Join-Path $sdk 'lib\net462\Microsoft.Web.WebView2.WinForms.dll'
$loader=Join-Path $sdk 'runtimes\win-x64\native\WebView2Loader.dll'
New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null
$output=Join-Path $OutputDirectory 'SAM2对象跟踪.exe'
$arguments=@('/nologo','/target:winexe','/platform:x64','/optimize+',('/out:'+$output),
 '/r:System.Windows.Forms.dll','/r:System.Drawing.dll','/r:System.Net.Http.dll','/r:System.Web.Extensions.dll','/r:System.Security.dll',('/r:'+$core),('/r:'+$forms),
 ('/resource:'+$core+',Microsoft.Web.WebView2.Core.dll'),('/resource:'+$forms+',Microsoft.Web.WebView2.WinForms.dll'),
 ('/resource:'+$loader+',WebView2Loader.dll'),('/resource:'+(Join-Path $PSScriptRoot 'shared-bridge.js')+',shared-bridge.js'),
 ('/resource:'+[IO.Path]::GetFullPath($TunnelExecutable)+',ServiceTunnel.exe'),
 (Join-Path $PSScriptRoot 'SharedCore.cs'),(Join-Path $PSScriptRoot 'SshTunnel.cs'),(Join-Path $PSScriptRoot 'SharedUpload.cs'),(Join-Path $PSScriptRoot 'SharedProgram.cs'))
& $compiler @arguments
if($LASTEXITCODE -ne 0){throw 'SAM2 工作台编译失败'}
$algorithm=[Security.Cryptography.SHA256]::Create()
$binaryStream=[IO.File]::OpenRead($output)
try {$digest=[BitConverter]::ToString($algorithm.ComputeHash($binaryStream)).Replace('-','').ToLowerInvariant()} finally {$binaryStream.Dispose();$algorithm.Dispose()}
[pscustomobject]@{Path=$output;SHA256=$digest}
