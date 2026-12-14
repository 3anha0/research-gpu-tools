"""只编译和运行无窗口协议探针，不连接真实 SSH、不读取本人设置。"""
from pathlib import Path
import subprocess


def test_tunnel_protocol_and_settings(tmp_path):
    root = Path(__file__).parent
    assert (root / 'SshTunnel.cs').is_file(), '尚未实现安全后台登录与本机连接生命周期。'
    compiler = r'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    helper = tmp_path / 'fixture helper.exe'
    tests = tmp_path / 'TunnelChecks.exe'
    for output, sources in [
        (helper, [root / 'TunnelFixture.cs']),
        (tests, [root / 'SshTunnel.cs', root / 'SharedCore.cs', root / 'SshTunnelTests.cs']),
    ]:
        result = subprocess.run([compiler, '/nologo', '/target:exe', '/out:' + str(output),
            '/r:System.Net.Http.dll', '/r:System.Web.Extensions.dll', '/r:System.Security.dll',
            *map(str, sources)], capture_output=True, text=True, encoding='utf-8', errors='replace')
        assert result.returncode == 0, result.stdout + result.stderr
    result = subprocess.run([str(tests), str(helper)], capture_output=True, text=True,
                            encoding='utf-8', errors='replace', timeout=35)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'ALL SSH TUNNEL CHECKS PASSED' in result.stdout


def test_client_build_embeds_helper_without_running_window(tmp_path):
    root = Path(__file__).parent
    compiler = r'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    helper = tmp_path / 'ServiceTunnel.fixture.exe'
    result = subprocess.run([compiler, '/nologo', '/target:exe', '/out:' + str(helper),
        '/r:System.Web.Extensions.dll', str(root / 'TunnelFixture.cs')], capture_output=True, timeout=20)
    assert result.returncode == 0, result.stdout.decode(errors='replace')
    result = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass',
        '-File', str(root / 'build-shared.ps1'), '-TunnelExecutable', str(helper),
        '-OutputDirectory', str(tmp_path / 'client')], capture_output=True, timeout=30)
    assert result.returncode == 0, (result.stdout + result.stderr).decode(errors='replace')
    executable = tmp_path / 'client' / 'SAM2对象跟踪.exe'
    inspect = tmp_path / 'inspect.ps1'
    inspect.write_text('''param($Client,$Helper)
$ErrorActionPreference='Stop'
$assembly=[Reflection.Assembly]::ReflectionOnlyLoadFrom($Client)
$resource=$assembly.GetManifestResourceStream('ServiceTunnel.exe')
try {
  $data=[IO.MemoryStream]::new();$resource.CopyTo($data)
  $expected=[IO.File]::ReadAllBytes($Helper)
  if([Convert]::ToBase64String($data.ToArray()) -ne [Convert]::ToBase64String($expected)){throw 'embedded helper differs'}
} finally {$resource.Dispose()}
Write-Output 'EMBEDDED HELPER VERIFIED; GUI NOT STARTED'
''', encoding='utf-8-sig')
    result = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass',
        '-File', str(inspect), '-Client', str(executable), '-Helper', str(helper)],
        capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr.decode(errors='replace')
    assert b'EMBEDDED HELPER VERIFIED' in result.stdout
