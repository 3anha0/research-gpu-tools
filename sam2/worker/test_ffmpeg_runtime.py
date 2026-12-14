"""验证本服务的真实 FFmpeg 可执行文件和官方 backend 的 PATH 查找。"""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess


def test_ffmpeg_is_executable_by_export_path_and_official_backend(tmp_path, monkeypatch):
    assert importlib.util.find_spec('ffmpeg_runtime'), '缺少跨平台 FFmpeg 准备逻辑。'
    from ffmpeg_runtime import prepare_ffmpeg
    monkeypatch.setenv('PATH', os.environ.get('PATH', ''))
    executable = prepare_ffmpeg(tmp_path / '带空格 bin')
    assert Path(shutil.which('ffmpeg')).resolve() == executable.resolve()
    result = subprocess.run([str(executable), '-version'], capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr.decode(errors='replace')
    output = tmp_path / 'frame.png'
    subprocess.run([str(executable), '-hide_banner', '-loglevel', 'error', '-y',
                    '-f', 'lavfi', '-i', 'color=c=white:s=16x16', '-frames:v', '1',
                    '-update', '1', str(output)], check=True, timeout=10)
    assert output.read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
