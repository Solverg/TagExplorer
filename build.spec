# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['desktop_engine.py'],
    pathex=[],
    binaries=[],
    datas=[
        ('LICENSE', '.'),
        ('THIRD_PARTY_NOTICES.md', '.'),
    ],
    hiddenimports=[
        'cv2',
        'pywinstyles',
        'sqlcipher3',
        'sqlcipher3.dbapi2',
        'PyQt6.QtCore',
        'PyQt6.QtGui',
        'PyQt6.QtWidgets',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
# Qt's unversioned ICU dependency is supplied by supported Windows versions.
# Other tools on PATH can provide an incompatible DLL with the same name.
a.binaries = [item for item in a.binaries if item[0].lower() != 'icuuc.dll']
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='TagExplorerEngine',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    # Rust redirects stdin/stdout and uses CREATE_NO_WINDOW for the private pipe.
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version='version_info.txt',
    icon='app.ico',
    onefile=True,
)
