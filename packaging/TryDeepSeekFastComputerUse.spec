# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller --onedir --windowed spec for TryDeepSeekFastComputerUse (Windows x64).

Security invariant: NEVER bundles `.env` or `data/` into the distribution.
Size optimization: keeps only required PySide6-Essentials plugins + 64-bit PortAudio DLLs and
aggressively excludes unused Qt/stdlib/dev modules.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

PROJECT_ROOT = Path(SPECPATH).resolve().parent
SRC_DIR = PROJECT_ROOT / "src"
ICON_PATH = PROJECT_ROOT / "packaging" / "app.ico"
MANIFEST_PATH = PROJECT_ROOT / "packaging" / "app.manifest"

# --- Collect required runtime data files & native binaries ---
datas: list[tuple[str, str]] = []
binaries: list[tuple[str, str]] = []

# 1) TLS CA bundle for httpx[http2] -> https://api.deepseek.com
datas += collect_data_files("certifi")

# 2) sounddevice native 64-bit Windows PortAudio DLLs (_sounddevice_data/portaudio-binaries)
sd_data_spec = importlib.util.find_spec("_sounddevice_data")
if sd_data_spec and sd_data_spec.submodule_search_locations:
    sd_root = Path(list(sd_data_spec.submodule_search_locations)[0])
    pa_dir = sd_root / "portaudio-binaries"
    if pa_dir.is_dir():
        for dll in pa_dir.glob("libportaudio64bit*.dll"):
            binaries.append((str(dll), "_sounddevice_data/portaudio-binaries"))

# 3) PySide6 minimal plugin whitelist (keeps qwindows + qoffscreen for non-intrusive smoke tests)
ALLOWED_QT_PLUGINS: dict[str, set[str]] = {
    "platforms": {"qwindows.dll", "qoffscreen.dll"},
    "imageformats": {"qjpeg.dll", "qico.dll"},
    "styles": {"qmodernwindowsstyle.dll"},
}

pyside_spec = importlib.util.find_spec("PySide6")
if pyside_spec and pyside_spec.submodule_search_locations:
    qt_plugins_root = Path(list(pyside_spec.submodule_search_locations)[0]) / "plugins"
    for category, names in ALLOWED_QT_PLUGINS.items():
        cat_dir = qt_plugins_root / category
        if cat_dir.is_dir():
            for fname in sorted(names):
                fpath = cat_dir / fname
                if fpath.is_file():
                    binaries.append((str(fpath), f"PySide6/plugins/{category}"))

# --- Hidden imports ---
hiddenimports: list[str] = [
    "_webrtcvad",
    "webrtcvad",
    "sounddevice",
    "_sounddevice",
    "_sounddevice_data",
    "httpx",
    "httpcore",
    "h2",
    "hpack",
    "hyperframe",
    "certifi",
    "idna",
    "anyio",
    "sniffio",
    "pydantic",
    "pydantic_core",
    "annotated_types",
    "cv2",
    "numpy",
    "mss",
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "PySide6.QtSvg",  # ui/icons.py renders inline SVG icons via QSvgRenderer
    *collect_submodules("try_ds_fast_cu"),
]

# --- Aggressive excludes for slim ~90-130 MB --onedir footprint ---
excludes: list[str] = [
    # Unused PySide6 modules
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQuickControls2",
    "PySide6.QtQuick3D",
    "PySide6.QtQml",
    "PySide6.QtWebEngine",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebChannel",
    "PySide6.QtWebSockets",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DExtras",
    "PySide6.Qt3DAnimation",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtCharts",
    "PySide6.QtDesigner",
    "PySide6.QtSql",
    "PySide6.QtNetwork",
    "PySide6.QtTest",
    "PySide6.QtXml",
    "PySide6.QtPrintSupport",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtSvgWidgets",  # (QtSvg itself is required by ui/icons.py)
    "PySide6.QtDBus",
    "PySide6.QtPositioning",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtStateMachine",
    "PySide6.QtTextToSpeech",
    "PySide6.QtConcurrent",
    "PySide6.QtHelp",
    "PySide6.QtUiTools",
    # Unused GUI / scientific / dev packages
    "tkinter",
    "_tkinter",
    "matplotlib",
    "scipy",
    "PIL",
    "Pillow",
    "pytest",
    "_pytest",
    "ruff",
    "IPython",
    "jupyter",
    "notebook",
    "pip",
    "wheel",
    "setuptools",
    "pydoc",
    "doctest",
    "dxcam",
    "bettercam",
]

a = Analysis(
    [str(PROJECT_ROOT / "packaging" / "launcher.py")],
    pathex=[str(SRC_DIR)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=1,
)

# --- Post-Analysis binary & data pruning ---
EXCLUDED_DLL_PREFIXES = (
    "qt6quick",
    "qt6qml",
    "qt6web",
    "qt63d",
    "qt6multimedia",
    "qt6pdf",
    "qt6charts",
    "qt6designer",
    "qt6sql",
    "qt6network",
    "qt6test",
    "qt6xml",
    "qt6printsupport",
    "qt6opengl",
    "qt6dbus",
    "qt6shadertools",
    "qt6virtualkeyboard",
    "qt6spatialaudio",
    "opengl32sw.dll",
    "d3dcompiler_47.dll",
    # Unused OpenCV FFmpeg video codec backend (~39 MB); we only use image resize/draw/JPEG encode
    "opencv_videoio_ffmpeg",
)


def _keep_binary(entry: tuple[str, str, str]) -> bool:
    dest, _src, _kind = entry
    norm = dest.replace("\\", "/").lower()
    fname = norm.rsplit("/", 1)[-1]

    # Strip non-whitelisted PySide6 plugins pulled in automatically by PyInstaller hooks
    if "pyside6/plugins/" in norm:
        rel = norm.split("pyside6/plugins/", 1)[1]
        parts = rel.split("/")
        if len(parts) == 2:
            cat, plugin_name = parts
            return plugin_name in ALLOWED_QT_PLUGINS.get(cat, set())
        return False

    # Strip non-64bit PortAudio binaries if pulled indirectly
    if "portaudio-binaries/" in norm:
        return fname.startswith("libportaudio64bit") and fname.endswith(".dll")

    # Strip unused Qt/OpenCV runtime DLLs
    for prefix in EXCLUDED_DLL_PREFIXES:
        if fname.startswith(prefix):
            return False

    return True


def _keep_data(entry: tuple[str, str, str]) -> bool:
    dest, _src, _kind = entry
    norm = dest.replace("\\", "/").lower()
    fname = norm.rsplit("/", 1)[-1]

    # STRICT SECURITY: never allow .env or data/ into the bundle
    if fname == ".env" or (fname.startswith(".env.") and fname != ".env.example"):
        return False
    if norm.startswith("data/") or "/data/" in norm:
        return False

    # Strip Qt translation catalogs (large, unnecessary for Chinese/English UI strings in Python)
    if "pyside6/translations/" in norm:
        return False
    return True


a.binaries = [b for b in a.binaries if _keep_binary(b)]
a.datas = [d for d in a.datas if _keep_data(d)]

# Hard security assertion before building binary
for dest, _src, _kind in list(a.datas) + list(a.binaries):
    low = dest.replace("\\", "/").lower()
    base = low.rsplit("/", 1)[-1]
    assert base != ".env", f"SECURITY VIOLATION: .env found in bundle ({dest})"
    assert not low.startswith("data/"), f"SECURITY VIOLATION: data/ found in bundle ({dest})"

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="TryDeepSeekFastComputerUse",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,  # WINDOWS_GUI subsystem — no black console window
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ICON_PATH),
    manifest=str(MANIFEST_PATH),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="TryDeepSeekFastComputerUse",
)
