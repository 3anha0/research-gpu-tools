[CmdletBinding()]
param(
    [string]$Python,
    [string]$OutputDirectory,
    [switch]$CheckOnly,
    [switch]$RunTests
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)

$sourceRoot = (Resolve-Path -LiteralPath $PSScriptRoot).ProviderPath
$sharedRoot = [IO.Path]::GetFullPath((Join-Path $sourceRoot '..\..\shared'))
if (-not $Python) { $Python = Join-Path $sourceRoot '.build-env\Scripts\python.exe' }
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw '未找到构建 Python；请按维护说明准备独立环境，或用 -Python 指定 python.exe。'
}
$Python = (Resolve-Path -LiteralPath $Python).ProviderPath
if (-not $OutputDirectory) { $OutputDirectory = Join-Path $sourceRoot 'dist' }
$OutputDirectory = [IO.Path]::GetFullPath($OutputDirectory)
$workDirectory = Join-Path $sourceRoot 'build'
$spec = Join-Path $sourceRoot 'PDF解析助手.spec'

$required = @('app.py', 'ssh_login.py', 'network.py', 'client_backend.py',
    'prepare_reading.py', 'service_control.py', 'PDF解析助手.spec', 'requirements-build.txt')
foreach ($name in $required) {
    if (-not (Test-Path -LiteralPath (Join-Path $sourceRoot $name) -PathType Leaf)) {
        throw ('缺少维护源码：' + $name)
    }
}
foreach ($name in @('service_connection.py', 'service_host_keys.json')) {
    if (-not (Test-Path -LiteralPath (Join-Path $sharedRoot $name) -PathType Leaf)) {
        throw ('仓库根目录的 shared 缺少组件：' + $name)
    }
}

$dependencyCheck = @'
import importlib, importlib.metadata as metadata, json, struct, sys
from pathlib import Path
if sys.platform != 'win32' or struct.calcsize('P') != 8 or sys.version_info[:2] != (3, 12):
    raise SystemExit('构建环境须为 Windows x64 / Python 3.12。')
versions = {}
for line in Path(sys.argv[1]).read_text(encoding='utf-8-sig').splitlines():
    line = line.strip()
    if not line or line.startswith('#'):
        continue
    name, separator, wanted = line.partition('==')
    if not separator:
        raise SystemExit('构建依赖必须固定版本。')
    try:
        actual = metadata.version(name)
    except metadata.PackageNotFoundError:
        raise SystemExit('缺少构建依赖：' + name)
    if actual != wanted:
        raise SystemExit('构建依赖版本不符：' + name + '，需要 ' + wanted + '，当前 ' + actual)
    versions[name] = actual
for name in ['PyInstaller', 'paramiko', 'cryptography', 'tkinterdnd2']:
    importlib.import_module(name)
print(json.dumps({'python':sys.version.split()[0], 'bits':64, 'packages':versions}))
'@
$dependencyOutput = & $Python -X utf8 -B -c $dependencyCheck (Join-Path $sourceRoot 'requirements-build.txt')
if ($LASTEXITCODE -ne 0) { throw '构建环境检查失败；请参照维护说明安装 requirements-build.txt。' }
$dependencies = ($dependencyOutput -join "`n") | ConvertFrom-Json
if ($CheckOnly) {
    [ordered]@{
        source_root = $sourceRoot
        shared_root = $sharedRoot
        python = $Python
        output_directory = $OutputDirectory
        work_directory = $workDirectory
        check_only = $true
        dependencies = $dependencies
    } | ConvertTo-Json -Depth 6
    return
}

Push-Location -LiteralPath $sourceRoot
try {
    if ($RunTests) {
        & $Python -X utf8 -B -m pytest -q -k 'not gui_service_switch'
        if ($LASTEXITCODE -ne 0) { throw '非 GUI 回归未全部通过，未执行构建。' }
    }
    & $Python -X utf8 -B -m PyInstaller --noconfirm --distpath $OutputDirectory --workpath $workDirectory $spec
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller 构建失败，请查看上方输出。' }
    $artifact = Join-Path $OutputDirectory 'PDF解析助手.exe'
    if (-not (Test-Path -LiteralPath $artifact -PathType Leaf)) { throw '构建未生成预期 EXE。' }
    Write-Host ('已生成：' + $artifact)
    Write-Host ('SHA256：' + (Get-FileHash -LiteralPath $artifact -Algorithm SHA256).Hash.ToLowerInvariant())
}
finally {
    Pop-Location
}
