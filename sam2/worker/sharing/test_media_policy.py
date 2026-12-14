from pathlib import Path
import importlib
import sys

import pytest


def policy():
    assert (Path(__file__).parent/'media_policy.py').is_file(), '尚未限制分享媒体读取与编码输出'
    return importlib.import_module('media_policy')


def test_playlists_cannot_reference_other_files(tmp_path):
    mod=policy()
    file=tmp_path/'uploaded.mp4'
    file.write_text('#EXTM3U\n#EXT-X-TARGETDURATION:3\n#EXTINF:3,\nfile:///C:/private/video.ts\n#EXT-X-ENDLIST\n')
    with pytest.raises(ValueError,match='播放列表'):mod.open_local_video(file)


def test_generated_mp4_still_decodes(tmp_path):
    import imageio_ffmpeg
    import subprocess
    mod=policy()
    file=tmp_path/'sample.mp4'
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), '-loglevel', 'error',
                    '-f', 'lavfi', '-i', 'color=c=white:s=32x32:d=0.25',
                    '-c:v', 'mpeg4', str(file)], check=True, timeout=15)
    with mod.open_local_video(file) as container:
        frame=next(container.decode(container.streams.video[0]))
        assert frame.width>0 and frame.height>0


def test_external_encoder_cannot_overrun_its_disk_budget(tmp_path):
    mod=policy()
    from isolation import SharedState
    workspace=tmp_path/'workspace';out=tmp_path/'results';workspace.mkdir();out.mkdir()
    folder=out/'20261025-210000-1234abcd';folder.mkdir();(folder/'.owner').write_text('a'*32)
    state=SharedState({}, {},workspace,out,user_quota_bytes=1024,min_free_bytes=0)
    with pytest.raises(ValueError,match='额度'):
        mod.encode_to_budget([sys.executable,'-c','import sys;sys.stdout.buffer.write(b"x"*8192)'],folder/'overlay.mp4',state.budget('a'*32))
    assert (folder/'overlay.mp4').stat().st_size<=1024
