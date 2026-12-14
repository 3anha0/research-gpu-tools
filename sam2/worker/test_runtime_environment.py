"""检查真实启动前导逻辑保留调度器分配的设备号。"""
import ast
import os
from pathlib import Path


def test_startup_preserves_slurm_visible_devices(monkeypatch):
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', '2,3')
    monkeypatch.setenv('OMP_NUM_THREADS', '6')
    path = Path(__file__).with_name('local_server.py')
    tree = ast.parse(path.read_text(encoding='utf-8'))
    prelude = []
    for node in tree.body:
        if isinstance(node, ast.Import) and node.names[0].name == 'cv2':
            break
        prelude.append(node)
    exec(compile(ast.Module(body=prelude, type_ignores=[]), str(path), 'exec'), {'__file__': str(path)})
    assert os.environ['CUDA_VISIBLE_DEVICES'] == '2,3'
    assert os.environ['OMP_NUM_THREADS'] == '6'
