"""导出解析结果，不覆盖用户原有目录。"""
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
import zipfile

from prepare_reading import prepare


def export_result(data, source, output, job_id, digest):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', Path(source).stem).rstrip(' .')[:80] or '论文'
    name = stem + '_解析结果'
    final = output / name
    number = 1
    while final.exists():
        record = final / '.pdf_parser_result.json'
        if record.is_file():
            try:
                old = json.loads(record.read_text(encoding='utf-8'))
                if old.get('job_id') == job_id and old.get('sha256') == digest and (final / 'translation_input.md').is_file():
                    return final
            except (ValueError, OSError):
                pass
        number += 1
        final = output / (name + '（{}）'.format(number))
    temporary = Path(tempfile.mkdtemp(prefix='.pdf解析-', dir=str(output)))
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 500*1024*1024:
                raise ValueError('解析结果过大，请联系维护者')
            for item in archive.infolist():
                normalized = item.filename.replace('\\', '/')
                pure = PurePosixPath(normalized)
                target = (temporary / normalized).resolve()
                if (pure.is_absolute() or '..' in pure.parts or ':' in normalized
                        or not target.is_relative_to(temporary.resolve())
                        or stat.S_ISLNK(item.external_attr >> 16)):
                    raise ValueError('结果包包含不合法的路径')
            required = {'markdown.md', 'middle_json.json', 'structured_content.json'}
            if not required.issubset(archive.namelist()):
                raise ValueError('解析结果缺少正文文件，请重新下载')
            archive.extractall(temporary)
        prepare(temporary)
        (temporary / '.pdf_parser_result.json').write_text(json.dumps(
            {'job_id': job_id, 'sha256': digest, 'source_name': Path(source).name},
            ensure_ascii=False, indent=2), encoding='utf-8')
        # rename遇到新出现的同名目录时失败，不覆盖用户目录。
        temporary.rename(final)
        return final
    except Exception:
        shutil.rmtree(temporary)
        raise
