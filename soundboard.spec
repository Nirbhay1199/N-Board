# PyInstaller spec: windowed N board exe (no console).
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

block_cipher = None


def collect_dir_datas(source_dir: Path, dest_name: str) -> list[tuple[str, str]]:
    if not source_dir.is_dir():
        return []
    datas: list[tuple[str, str]] = []
    for path in source_dir.rglob("*"):
        if path.is_file():
            rel_parent = path.relative_to(source_dir).parent
            dest = str(Path(dest_name) / rel_parent) if rel_parent != Path(".") else dest_name
            datas.append((str(path), dest))
    return datas


pyside_datas, pyside_binaries, pyside_hiddenimports = collect_all("PySide6")
sd_datas, sd_binaries, sd_hiddenimports = collect_all("sounddevice")
sc_datas, sc_binaries, sc_hiddenimports = collect_all("soundcard")

ffmpeg_exe = Path("vendor/ffmpeg/ffmpeg.exe")
if not ffmpeg_exe.is_file():
    raise SystemExit(
        "Missing vendor/ffmpeg/ffmpeg.exe — run .\\build.ps1 to download ffmpeg first."
    )
ffmpeg_binaries = [(str(ffmpeg_exe), "ffmpeg")]

deno_exe = Path("vendor/deno/deno.exe")
if not deno_exe.is_file():
    raise SystemExit(
        "Missing vendor/deno/deno.exe — run .\\build.ps1 to download Deno first."
    )
deno_binaries = [(str(deno_exe), "deno")]

ejs_datas, ejs_binaries, ejs_hiddenimports = collect_all("yt_dlp_ejs")

icon_png = Path("resources/icon.png")
icon_ico = Path("resources/icon.ico")
if not icon_png.is_file():
    raise SystemExit("Missing resources/icon.png")
if not icon_ico.is_file():
    raise SystemExit("Missing resources/icon.ico — run .\\build.ps1 or python prepare_icon.py")
space_grotesk = Path("Space_Grotesk/SpaceGrotesk-VariableFont_wght.ttf")
if not space_grotesk.is_file():
    raise SystemExit("Missing Space_Grotesk/SpaceGrotesk-VariableFont_wght.ttf")
resource_datas = [
    (str(icon_png), "resources"),
    (str(icon_ico), "resources"),
    (str(space_grotesk), "fonts"),
]

a = Analysis(
    ["soundboard.py"],
    pathex=[],
    binaries=pyside_binaries + sd_binaries + sc_binaries + ffmpeg_binaries + deno_binaries + ejs_binaries,
    datas=pyside_datas + sd_datas + sc_datas + resource_datas + ejs_datas,
    hiddenimports=pyside_hiddenimports + sd_hiddenimports + sc_hiddenimports + ejs_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="NBoard",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=["deno.exe", "ffmpeg.exe"],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(icon_ico),
)
