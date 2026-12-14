"""分享客户端边界测试，不启动窗口或读取真实设置。"""
from pathlib import Path
import subprocess


def test_shared_core(tmp_path):
    root = Path(__file__).parent
    assert (root / 'SharedCore.cs').is_file(), '尚未实现分享版核心'
    compiler = r'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    target = tmp_path / 'SharedChecks.exe'
    built = subprocess.run([compiler, '/nologo', '/target:exe', '/out:' + str(target),
        '/r:System.Net.Http.dll', '/r:System.Web.Extensions.dll', '/r:System.Security.dll',
        str(root / 'SharedCore.cs'), str(root / 'SharedTests.cs')], capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    ran = subprocess.run([str(target)], capture_output=True, text=True, timeout=30)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert 'ALL SHARED CHECKS PASSED' in ran.stdout
