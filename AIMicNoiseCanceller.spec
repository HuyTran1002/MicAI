# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files

certifi_datas = collect_data_files('certifi')

a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=[
        ('rnnoise.dll', '.'),
        ('venv/Lib/site-packages/_soundfile_data/libsndfile_x64.dll', '_soundfile_data'),
    ],
    datas=[('app_icon.png', '.'), ('check_icon.png', '.')] + certifi_datas,
    hiddenimports=[
        'install_vbcable', 'install_vac',
        'translator_engine', 'overlay_window', 'hotkey_watcher',
        'edge_tts',
        'aiohttp', 'soxr', 'soundfile', '_soundfile_data', 'certifi'
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'audiolab', 'matplotlib', 'jinja2', 'av',
        'faster_whisper', 'ctranslate2', 'onnxruntime', 'pyaudiowpatch',
        'speech_recognition', 'deep_translator', 'translation_memory',
        'PIL', 'Pillow', 'bs4', 'beautifulsoup4', 'soupsieve', 'yaml',
        'pydoc', 'pydoc_data', 'doctest', 'pdb',
        'tkinter', 'unittest', 'test'
    ],
    noarchive=False,
    optimize=0,
)
_DROP_PATTERNS = (
    'pocketsphinx-data',
    'flac-linux-',
    'flac-mac',
    'libportaudio.dylib',
    'libportaudioarm64',
    'libportaudio32bit',
    'opengl32sw.dll',
    'qt6pdf.dll',
    'qpdf.dll',
    'pyqt6\\qt6\\translations\\',
)
def _keep_entry(entry):
    dest = str(entry[0]).replace('/', '\\').lower()
    return not any(p in dest for p in _DROP_PATTERNS)
a.datas = [e for e in a.datas if _keep_entry(e)]
a.binaries = [e for e in a.binaries if _keep_entry(e)]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='AIMicNoiseCanceller',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['app_icon.ico'],
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='AIMicNoiseCanceller',
)
