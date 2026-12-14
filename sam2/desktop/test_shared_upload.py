"""真实HTTP上传回归；不打开窗口、不读取用户设置。"""
from pathlib import Path
import subprocess


def test_native_file_upload_preserves_all_bytes(tmp_path):
    root=Path(__file__).parent
    assert (root/'SharedUpload.cs').is_file(), '尚未实现原生文件流上传'
    compiler=r'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    target=tmp_path/'SharedUploadTests.exe'
    run=subprocess.run([compiler,'/nologo','/target:exe','/out:'+str(target),'/r:System.Net.Http.dll',
        '/r:System.Web.Extensions.dll','/r:System.Security.dll',str(root/'SharedCore.cs'),
        str(root/'SharedUpload.cs'),str(root/'SharedUploadTests.cs')],capture_output=True,text=True)
    assert run.returncode==0,run.stdout+run.stderr
    run=subprocess.run([str(target)],capture_output=True,text=True,timeout=30)
    assert run.returncode==0,run.stdout+run.stderr
    assert 'NATIVE UPLOAD CHECKS PASSED' in run.stdout
