"""解码前校验上传完整性，避免把传输截断误报为视频损坏。"""
import hashlib
import hmac
import re


def validate_upload(source, fields):
    size=source.stat().st_size
    if not size:
        raise ValueError('没有收到文件内容，请重新选择文件后上传。')
    expected=fields.get('source_size')
    if expected is not None:
        try:
            expected=int(expected)
        except (TypeError,ValueError):
            raise ValueError('文件大小校验信息无效，请更新客户端后重试。')
        if expected<=0 or size!=expected:
            raise ValueError('文件上传不完整：收到 {} 字节，原文件 {} 字节。请更新客户端并重新选择文件；无需转换原视频。'.format(size,expected))
    digest=fields.get('source_sha256')
    if digest:
        if not re.fullmatch('[0-9a-f]{64}',digest):
            raise ValueError('文件校验信息无效，请更新客户端后重试。')
        checksum=hashlib.sha256()
        with source.open('rb') as stream:
            for block in iter(lambda:stream.read(1024*1024),b''):
                checksum.update(block)
        if not hmac.compare_digest(checksum.hexdigest(),digest):
            raise ValueError('文件上传内容校验不一致，请重新选择文件后上传；原文件未被修改。')
    return dict(source_bytes=size,source_sha256=digest or None)
