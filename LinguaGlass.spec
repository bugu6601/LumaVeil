# Native folder distribution; no runtime network or Python installation needed.
from pathlib import Path
import os
import re
import sysconfig
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

datas = collect_data_files('rapidocr')
datas += [('models/translate-en_zh', 'models/translate-en_zh')]
datas += [('models/m2m100', 'models/m2m100'), ('models/ocr', 'models/ocr')]
datas += [('models/directml/' + part + '.onnx', 'models/directml') for part in ('encoder', 'decoder')]
datas += [('assets', 'assets'), ('lexicons', 'lexicons')]
binaries = collect_dynamic_libs('ctranslate2')
# CTranslate2 loads cuBLAS dynamically. Keep these private to the packaged app.
cublas = Path(sysconfig.get_path('platlib')) / 'nvidia' / 'cublas' / 'bin'
for lib in ('cublas64_12.dll', 'cublasLt64_12.dll'):
    binaries.append((str(cublas / lib), 'nvidia/cublas/bin'))
a = Analysis(['main.py'], pathex=[], binaries=binaries, datas=datas,
             hiddenimports=collect_submodules('rapidocr') + ['sentencepiece', 'mss.windows'],
             hookspath=[], hooksconfig={}, runtime_hooks=[],
             excludes=['tkinter', 'matplotlib', 'torch', 'tensorflow', 'pytest', 'onnx'], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='译幕',
          debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
          console=False, disable_windowed_traceback=False, icon='assets/linguaglass.ico')
folder = os.environ.get('YIMU_BUILD_NAME', 'Yimu')
if not re.fullmatch(r'Yimu(?:-\d{8}-\d{6})?', folder):
    raise ValueError("Invalid release directory")
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name=folder)
