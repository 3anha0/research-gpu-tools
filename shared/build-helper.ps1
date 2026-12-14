param([string]$Python='')
$ErrorActionPreference='Stop'
if(-not $Python){$Python=Join-Path $PSScriptRoot '.build-env\Scripts\python.exe'}
if(-not(Test-Path -LiteralPath $Python -PathType Leaf)){throw '请先在本目录创建独立 .build-env 并安装 requirements-build.txt。'}
& $Python -m PyInstaller --noconfirm --onefile --console --noupx --name ServiceTunnel --collect-submodules paramiko --add-data ((Join-Path $PSScriptRoot 'service_host_keys.json')+';.') --distpath (Join-Path $PSScriptRoot 'dist') --workpath (Join-Path $PSScriptRoot 'build') --specpath $PSScriptRoot (Join-Path $PSScriptRoot 'tunnel_helper.py')
if($LASTEXITCODE -ne 0){throw 'SSH 连接组件构建失败。'}
Get-FileHash -LiteralPath (Join-Path $PSScriptRoot 'dist\ServiceTunnel.exe') -Algorithm SHA256
