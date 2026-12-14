"""结果导出必须保留用户文件，并拒绝越界的压缩包。"""
import importlib
import importlib.util
import io
import json
from pathlib import Path
import zipfile
import pytest


def backend():
    assert importlib.util.find_spec('client_backend'), '尚未实现桌面导出'
    return importlib.import_module('client_backend')


def bundle(extra=None):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as z:
        z.writestr('markdown.md', '# example')
        z.writestr('middle_json.json', '{}')
        z.writestr('structured_content.json', json.dumps({'pages': [{'page_idx': 0, 'blocks': [{'type': 'text', 'content': 'Research text'}]}]}))
        if extra:
            z.writestr(extra, 'bad')
    return stream.getvalue()


def test_unicode_paths_do_not_overwrite(tmp_path):
    mod = backend()
    base = tmp_path / '中文 输出目录'
    existing = base / '中文 论文_解析结果'
    existing.mkdir(parents=True)
    (existing / '笔记.txt').write_text('保留', encoding='utf-8')
    result = mod.export_result(bundle(), Path('中文 论文.pdf'), base, 'job-one', 'digest')
    assert result != existing
    assert (existing / '笔记.txt').read_text(encoding='utf-8') == '保留'
    assert (result / 'translation_input.md').is_file()
    assert 'Research text' in (result / 'translation_input.md').read_text(encoding='utf-8')
    assert mod.export_result(bundle(), Path('中文 论文.pdf'), base, 'job-one', 'digest') == result


@pytest.mark.parametrize('name', ['../outside.txt', '..\\outside.txt', '/absolute.txt', 'C:/absolute.txt'])
def test_zip_paths_stay_inside_output(tmp_path, name):
    with pytest.raises(ValueError, match='路径'):
        backend().export_result(bundle(name), Path('paper.pdf'), tmp_path, 'job-one', 'digest')
    assert not (tmp_path.parent / 'outside.txt').exists()
