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


ctk_datas, ctk_binaries, ctk_hiddenimports = collect_all("customtkinter")
sd_datas, sd_binaries, sd_hiddenimports = collect_all("sounddevice")
sc_datas, sc_binaries, sc_hiddenimports = collect_all("soundcard")

ffmpeg_exe = Path("vendor/ffmpeg/ffmpeg.exe")
if not ffmpeg_exe.is_file():
    raise SystemExit(
        "Missing vendor/ffmpeg/ffmpeg.exe — run .\\build.ps1 to download ffmpeg first."
    )
ffmpeg_binaries = [(str(ffmpeg_exe), "ffmpeg")]

tcl_data_dir = Path("vendor/tcltk/_tcl_data")
tk_data_dir = Path("vendor/tcltk/_tk_data")
if not (tcl_data_dir / "init.tcl").is_file() or not (tk_data_dir / "tk.tcl").is_file():
    raise SystemExit(
        "Missing vendor/tcltk data — run .\\build.ps1 to prepare Tcl/Tk first."
    )
tcltk_datas = collect_dir_datas(tcl_data_dir, "_tcl_data") + collect_dir_datas(
    tk_data_dir, "_tk_data"
)

icon_png = Path("resources/icon.png")
icon_ico = Path("resources/icon.ico")
if not icon_png.is_file():
    raise SystemExit("Missing resources/icon.png")
if not icon_ico.is_file():
    raise SystemExit("Missing resources/icon.ico — run .\\build.ps1 or python prepare_icon.py")
resource_datas = [
    (str(icon_png), "resources"),
    (str(icon_ico), "resources"),
]

a = Analysis(
    ["soundboard.py"],
    pathex=[],
    binaries=ctk_binaries + sd_binaries + sc_binaries + ffmpeg_binaries,
    datas=ctk_datas + sd_datas + sc_datas + tcltk_datas + resource_datas,
    hiddenimports=ctk_hiddenimports + sd_hiddenimports + sc_hiddenimports,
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
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(icon_ico),
)
