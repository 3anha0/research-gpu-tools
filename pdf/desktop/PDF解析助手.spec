# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_all

root = Path(SPECPATH)
shared = root.parents[1] / 'shared'
datas = [(str(shared / 'service_host_keys.json'), '.')]
binaries = []
hiddenimports = []
tk_data, tk_binaries, tk_imports = collect_all('tkinterdnd2')
datas += tk_data
binaries += tk_binaries
hiddenimports += tk_imports

a = Analysis(
    [str(root / 'app.py')],
    pathex=[str(root), str(shared)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name='PDF解析助手',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)
