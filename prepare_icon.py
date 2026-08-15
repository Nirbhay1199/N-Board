"""Build resources/icon.ico from resources/icon.png for Windows."""

from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent
PNG = ROOT / "resources" / "icon.png"
ICO = ROOT / "resources" / "icon.ico"


def main() -> None:
    if not PNG.is_file():
        raise SystemExit(f"Missing icon source: {PNG}")

    image = Image.open(PNG)
    if image.mode not in ("RGBA", "RGB"):
        image = image.convert("RGBA")

    sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]
    ICO.parent.mkdir(parents=True, exist_ok=True)
    image.save(ICO, format="ICO", sizes=sizes)
    print(f"Created {ICO}")


if __name__ == "__main__":
    main()
