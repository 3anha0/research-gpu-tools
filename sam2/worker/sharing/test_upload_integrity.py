import hashlib
import pytest
from upload_integrity import validate_upload


def test_complete_file(tmp_path):
    source=tmp_path/'video.mp4';source.write_bytes(b'video-data-moov-tail')
    digest=hashlib.sha256(source.read_bytes()).hexdigest()
    assert validate_upload(source,{'source_size':str(source.stat().st_size),'source_sha256':digest}) == {'source_bytes':source.stat().st_size,'source_sha256':digest}


@pytest.mark.parametrize('content,fields',[(b'',{}),(b'head',{'source_size':'100'}),(b'head',{'source_sha256':'0'*64}),(b'head',{'source_size':'bad'})])
def test_incomplete_upload_is_rejected_before_decode(tmp_path,content,fields):
    source=tmp_path/'video.mp4';source.write_bytes(content)
    with pytest.raises(ValueError):validate_upload(source,fields)
