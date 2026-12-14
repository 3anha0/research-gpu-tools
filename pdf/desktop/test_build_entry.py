"""验证维护入口可迁移且预检不会构建 EXE；不启动 GUI 或连接服务器。"""
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parent


def relocated_tree(tmp_path):
    desktop = tmp_path / '临时 路径' / 'pdf' / 'desktop'
    shared = desktop.parents[1] / 'shared'
    desktop.mkdir(parents=True)
    shared.mkdir()
    for name in ('app.py', 'ssh_login.py', 'network.py', 'client_backend.py',
                 'prepare_reading.py', 'service_control.py', 'PDF解析助手.spec',
                 'requirements-build.txt', 'build.ps1'):
        source = ROOT / name
        assert source.is_file(), '缺少永久维护构建入口或依赖清单：' + name
        shutil.copyfile(source, desktop / name)
    for name in ('service_connection.py',):
        shutil.copyfile(ROOT.parents[1] / 'shared' / name, shared / name)
    # 构建路径测试不读取部署者的服务器身份。
    (shared / 'service_host_keys.json').write_text(json.dumps({'keys': []}), encoding='utf-8')
    return desktop, shared


def test_build_preflight_resolves_relocated_tree_without_building(tmp_path):
    desktop, shared = relocated_tree(tmp_path)
    result = subprocess.run(['powershell', '-NoProfile', '-NonInteractive',
        '-ExecutionPolicy', 'Bypass', '-File', str(desktop / 'build.ps1'),
        '-Python', sys.executable, '-CheckOnly'], cwd=tmp_path,
        capture_output=True, text=True, encoding='utf-8', timeout=45,
        creationflags=subprocess.CREATE_NO_WINDOW)
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert Path(report['source_root']) == desktop
    assert Path(report['shared_root']) == shared
    assert Path(report['output_directory']) == desktop / 'dist'
    assert report['check_only'] is True
    assert not (desktop / 'dist').exists() and not (desktop / 'build').exists()


def test_spec_finds_all_project_inputs_under_relocated_source_tree(tmp_path, monkeypatch):
    desktop, shared = relocated_tree(tmp_path)
    import PyInstaller.utils.hooks
    monkeypatch.setattr(PyInstaller.utils.hooks, 'collect_all', lambda name: ([], [], []))
    captured = {}
    def analyze(scripts, **kwargs):
        captured.update(scripts=scripts, **kwargs)
        return SimpleNamespace(pure=[], scripts=[], binaries=[], datas=[])
    runpy.run_path(str(desktop / 'PDF解析助手.spec'), init_globals={
        'SPECPATH': str(desktop), 'Analysis': analyze, 'PYZ': lambda *a: None,
        'EXE': lambda *a, **kw: None})
    assert captured['scripts'] == [str(desktop / 'app.py')]
    assert captured['pathex'] == [str(desktop), str(shared)]
    assert captured['datas'] == [(str(shared / 'service_host_keys.json'), '.')]
    assert all(Path(path).is_file() for path in captured['scripts'])
