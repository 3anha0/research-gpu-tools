[CmdletBinding()]
param([string]$PackageFile='', [string]$OutputDirectory='')
$ErrorActionPreference='Stop'
$version='1.0.4314.35'
$expected='90778DEB1B77E36292828B4B5833C9255C27533F40E0DDD55891AE718944EDC4'
if(-not $OutputDirectory){$OutputDirectory=Join-Path $PSScriptRoot "packages\webview2-$version"}
$destination=[IO.Path]::GetFullPath($OutputDirectory)
if(Test-Path -LiteralPath $destination){throw '输出目录已存在。可直接指定 -WebView2Sdk 进行构建，或改用新的 -OutputDirectory。'}
$temporary=$null
try {
    if(-not $PackageFile){
        $temporary=[IO.Path]::GetTempFileName()
        $url="https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$version/microsoft.web.webview2.$version.nupkg"
        Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $temporary
        $PackageFile=$temporary
    }
    if((Get-FileHash -LiteralPath $PackageFile -Algorithm SHA256).Hash -ne $expected){
        throw 'WebView2 SDK 的 SHA256 与固定版本不符。'
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory([IO.Path]::GetFullPath($PackageFile),$destination)
    Write-Output $destination
} finally {
    if($temporary){Remove-Item -LiteralPath $temporary -Force}
}
