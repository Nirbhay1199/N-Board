"""Extract Tcl/Tk 9 zip archives for PyInstaller (Python 3.14+ zipfs layout)."""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

VENDOR_DIR = Path(__file__).resolve().parent / "vendor" / "tcltk"
TCL_DATA_DIR = VENDOR_DIR / "_tcl_data"
TK_DATA_DIR = VENDOR_DIR / "_tk_data"


def _find_archives(tcl_root: Path) -> tuple[Path, Path]:
    tcl_zips = sorted(tcl_root.glob("libtcl*.zip"))
    tk_zips = sorted(tcl_root.glob("libtk*.zip"))
    if not tcl_zips or not tk_zips:
        raise FileNotFoundError(f"Tcl/Tk zip archives not found under {tcl_root}")
    return tcl_zips[-1], tk_zips[-1]


def _extract_prefix(archive: Path, prefix: str, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as zf:
        for name in zf.namelist():
            if not name.startswith(f"{prefix}/") or name.endswith("/"):
                continue
            rel = Path(name[len(prefix) + 1 :])
            out = target / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(zf.read(name))


def prepare_tcltk(force: bool = False) -> None:
    marker = TCL_DATA_DIR / "init.tcl"
    if marker.is_file() and not force:
        return

    tcl_root = Path(sys.base_prefix) / "tcl"
    tcl_zip, tk_zip = _find_archives(tcl_root)

    if TCL_DATA_DIR.exists():
        for path in sorted(TCL_DATA_DIR.rglob("*"), reverse=True):
            if path.is_file():
                path.unlink()
            elif path.is_dir():
                path.rmdir()
    if TK_DATA_DIR.exists():
        for path in sorted(TK_DATA_DIR.rglob("*"), reverse=True):
            if path.is_file():
                path.unlink()
            elif path.is_dir():
                path.rmdir()

    _extract_prefix(tcl_zip, "tcl_library", TCL_DATA_DIR)
    _extract_prefix(tk_zip, "tk_library", TK_DATA_DIR)

    if not marker.is_file():
        raise RuntimeError(f"Failed to extract Tcl data to {TCL_DATA_DIR}")


if __name__ == "__main__":
    prepare_tcltk()
    print(f"Prepared Tcl/Tk data in {VENDOR_DIR}")
