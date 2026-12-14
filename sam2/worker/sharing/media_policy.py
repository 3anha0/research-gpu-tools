"""仅处理上传的本地媒体；外部编码输出必须经过磁盘预算。"""
from collections import deque
from pathlib import Path
import subprocess
import threading


class MediaPolicyError(ValueError):pass


def validate_dimensions(width,height,max_pixels=32_000_000):
    if width<=0 or height<=0 or width*height>max_pixels or max(width,height)>16384:
        raise MediaPolicyError('图片或视频尺寸过大，请先缩小后上传；图片最多3200万像素，视频最多6400万像素。')


def open_local_video(source):
    import av
    source=Path(source).resolve()
    with source.open('rb') as stream:head=stream.read(256).lstrip(b'\xef\xbb\xbf \t\r\n')
    if head.startswith((b'#EXTM3U',b'ffconcat version',b'v=0',b'<?xml',b'<MPD')):
        raise MediaPolicyError('不接受播放列表或媒体引用脚本，请上传完整本地视频。')
    return av.open(str(source),options={'format_whitelist':'mov,matroska,webm,avi,mpegts,mpeg,flv,ogg,asf',
        'protocol_whitelist':'file','enable_drefs':'0','use_absolute_path':'0','max_streams':'8'})


def encode_to_budget(command,destination,budget,timeout=1800):
    errors=deque(maxlen=64)
    proc=subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    def read_errors():
        for block in iter(lambda:proc.stderr.read(1024),b''):errors.append(block)
    reader=threading.Thread(target=read_errors,daemon=True);reader.start()
    timer=threading.Timer(timeout,lambda:proc.kill() if proc.poll() is None else None);timer.daemon=True;timer.start()
    try:
        with budget.open(destination) as output:
            for block in iter(lambda:proc.stdout.read(256*1024),b''):output.write(block)
        if proc.wait()!=0:raise RuntimeError('叠加视频编码未完成，请降低帧率或缩短时段后重试。')
    finally:
        timer.cancel()
        if proc.poll() is None:proc.kill()
        proc.wait();proc.stdout.close();reader.join(5);proc.stderr.close()
