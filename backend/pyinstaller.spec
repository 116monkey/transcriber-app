# -*- mode: python ; coding: utf-8 -*-
#
# PyInstaller spec for TranscriberApp backend.
#
# Mode: onedir (NOT onefile). Onefile re-extracts into /tmp on every
# launch — for an AI app that holds large native libs (MLX, torch, numba)
# the startup cost is brutal and the temp dir survives crashes, so /tmp
# fills up. CLAUDE.md mandates onedir; do not change without explicit
# instruction.
#
# Apple Silicon only. target_arch='arm64' makes PyInstaller refuse to
# build under x86_64 Rosetta — fail loud instead of producing a binary
# that silently won't load MLX.
#
# Ad-hoc codesign is applied AFTER this spec runs, in build-backend.sh
# (codesign --force --deep --sign - dist/TranscriberBackend). Doing it
# inline via codesign_identity='-' historically conflicts with onedir
# COLLECT — explicit step is safer.
#
# Whisper models and the LGPL ffmpeg binary are explicitly excluded:
# models live in ~/.cache/huggingface (user-managed via ModelManagerPanel),
# ffmpeg ships via electron-builder extraResources.

import os
from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
)

block_cipher = None

# --- hidden imports ---
# Each block is one library family. Comments explain why explicit hidden
# imports are required (i.e. why PyInstaller's static analysis misses them).

hiddenimports = []

# MLX Whisper: dynamic imports of decoder, tokenizer, audio submodules
# happen via importlib at first transcribe(). PyInstaller misses them all.
hiddenimports += collect_submodules('mlx_whisper')

# MLX: Metal backend registers ops lazily.
hiddenimports += collect_submodules('mlx')

# Silero VAD: pip package loads ONNX model + submodules through importlib.
hiddenimports += collect_submodules('silero_vad')

# tiktoken_ext: Whisper tokenizer uses tiktoken which discovers token
# encodings via tiktoken_ext.* — known PyInstaller pitfall.
hiddenimports += collect_submodules('tiktoken_ext')
hiddenimports += ['tiktoken_ext.openai_public']

# pyobjc bridges: ObjC class lookup is name-based at runtime; static
# analysis cannot follow it. Every framework we touch must be listed.
hiddenimports += collect_submodules('pyobjc_framework_CoreAudio')
hiddenimports += collect_submodules('pyobjc_framework_Cocoa')
hiddenimports += collect_submodules('pyobjc_framework_AVFoundation')
hiddenimports += collect_submodules('pyobjc_framework_CoreMedia')
hiddenimports += collect_submodules('pyobjc_framework_Quartz')

# uvicorn: loops + http/ws protocols are picked by name at startup.
# Without the explicit list a frozen build raises
# ModuleNotFoundError: uvicorn.loops.asyncio on first request.
hiddenimports += [
    'uvicorn.logging',
    'uvicorn.loops.auto',
    'uvicorn.loops.asyncio',
    'uvicorn.protocols.http.auto',
    'uvicorn.protocols.http.h11_impl',
    'uvicorn.protocols.websockets.auto',
    'uvicorn.lifespan.on',
]

# FastAPI + pydantic_core (Rust extension): usually picked up but pin
# explicitly so a future PyInstaller upgrade can't quietly drop them.
hiddenimports += ['fastapi', 'pydantic', 'pydantic_core']

# Diarization stack (Phase 7). Resemblyzer ships its encoder weights
# inside the package — collect_data_files below brings them in. sklearn
# subimports are lazy.
hiddenimports += collect_submodules('resemblyzer')
hiddenimports += collect_submodules('sklearn')

# scipy: required by MLX-Whisper's transcribe (mel filterbank / FFT)
# and by sklearn AgglomerativeClustering for diarization. Without
# collect_submodules + collect_dynamic_libs, the bundle drops most of
# scipy's extension .so files and the first transcribe() call dies
# with "The `scipy` install you are using seems to be broken,
# (extension modules cannot be imported), please try reinstalling."
hiddenimports += collect_submodules('scipy')

# Audio I/O native extensions.
hiddenimports += ['soundfile', 'sounddevice', 'webrtcvad']

# pkg_resources runtime hook (pyi_rth_pkgres) imports pkg_resources, which
# pulls in setuptools-vendored jaraco.context, which lazy-imports
# backports.tarfile. PyInstaller's static analysis doesn't see the lazy
# import and the bundle launches with
#   ModuleNotFoundError: No module named 'backports'.
# Two explicit names are enough; if more jaraco/backports children
# surface later, escalate to collect_submodules('jaraco')+('backports').
hiddenimports += ['backports', 'backports.tarfile']

# --- bundled data files ---
# Models / weights / lookup tables that are referenced by relative paths
# inside their packages and must travel with the binary.

datas = []
datas += collect_data_files('silero_vad')           # silero_vad.onnx
datas += collect_data_files('resemblyzer')          # encoder weights
datas += collect_data_files('tiktoken_ext', include_py_files=True)
datas += collect_data_files('librosa')              # filterbank lookups
datas += collect_data_files('mlx_whisper',          # mel_filters.npz + assets
                            includes=['assets/*'])
# MLX Metal backend dlopen()s mlx.metallib — a precompiled Metal shader
# library — from mlx/lib/. PyInstaller's static analysis treats it as
# inert (non-.py, non-DLL), so without this line transcribe() dies with
#   library not found
#   Failed to load device library from <...>/mlx/lib/mlx.metallib
# at the first Metal kernel dispatch. collect_data_files default copies
# .py only; includes=['lib/*'] is what scoops the .metallib in.
datas += collect_data_files('mlx', includes=['lib/*'])

# scipy native binaries: companion to collect_submodules('scipy') above.
# collect_dynamic_libs walks the package and finds .so/.dylib files that
# collect_submodules itself misses (it only enumerates importable
# modules, not standalone shared libraries).
binaries_extra = []
binaries_extra += collect_dynamic_libs('scipy')

# --- excludes ---
# Transitive deps we never call. Trims the bundle and avoids dragging in
# heavy native libs (tkinter, matplotlib backends). pandas is NOT a
# direct dep; if a transitive import surfaces a ModuleNotFoundError at
# packaged startup, remove pandas from this list and rebuild.
excludes = [
    'tkinter',
    'matplotlib',
    'IPython',
    'jupyter',
    'notebook',
    'pytest',
    'pandas',
]

a = Analysis(
    ['main.py'],          # relative to this spec, which lives in backend/
    pathex=[os.path.abspath('..')],
    binaries=binaries_extra,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=excludes,
    cipher=block_cipher,
    noarchive=False,
    optimize=1,           # basic optimization (≈ python -O)
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='TranscriberBackend',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,          # keep debug symbols — diagnostic bundle relies on them
    upx=False,            # UPX is unreliable on M-series; CLAUDE.md forbids
    console=True,         # supervisor pipes stdout/stderr to electron-backend.log
    target_arch='arm64',
    codesign_identity=None,  # ad-hoc applied externally in build-backend.sh
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='TranscriberBackend',  # → dist/TranscriberBackend/ (onedir layout)
)
