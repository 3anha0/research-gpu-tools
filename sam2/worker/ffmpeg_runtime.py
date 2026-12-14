"""同时为本地导出和官方 backend 提供本平台的 FFmpeg。"""
import os
from pathlib import Path
import shutil


def prepare_ffmpeg(directory):
    import imageio_ffmpeg

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    executable = directory / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
    if not executable.exists():
        shutil.copy2(imageio_ffmpeg.get_ffmpeg_exe(), executable)
    if os.name != 'nt':
        executable.chmod(executable.stat().st_mode | 0o100)
    os.environ['PATH'] = str(directory) + os.pathsep + os.environ.get('PATH', '')
    return executable
