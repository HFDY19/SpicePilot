"""Build script to package SpicePilot LCEDA Pro extension into an installable .eext archive."""

from __future__ import annotations

import json
import shutil
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw

EXT_DIR = Path(__file__).resolve().parents[1]
DIST_DIR = EXT_DIR / "dist"
IMAGES_DIR = EXT_DIR / "images"
EEXT_PATH = DIST_DIR / "spicepilot-lceda.eext"


def ensure_logo() -> Path:
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    logo_path = IMAGES_DIR / "logo.png"
    img = Image.new("RGBA", (128, 128), (15, 23, 42, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([6, 6, 122, 122], radius=24, fill=(15, 23, 42, 255), outline=(56, 189, 248, 255), width=5)
    # Draw crisp oscilloscope / Bode wave icon
    pts = [(18, 72), (34, 72), (46, 36), (62, 92), (76, 48), (88, 72), (110, 72)]
    draw.line(pts, fill=(52, 211, 153, 255), width=7, joint="curve")
    draw.ellipse([96, 22, 110, 36], fill=(56, 189, 248, 255))
    img.save(logo_path)
    return logo_path


def build_eext() -> Path:
    manifest_path = EXT_DIR / "extension.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    required = ["name", "uuid", "displayName", "version", "entry", "headerMenus"]
    for key in required:
        if not manifest.get(key):
            raise ValueError(f"extension.json missing required field: {key}")

    # Sync src/index.js -> dist/index.js
    src_js = EXT_DIR / "src" / "index.js"
    dist_js = DIST_DIR / "index.js"
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    if src_js.is_file():
        shutil.copy2(src_js, dist_js)

    panel_html = EXT_DIR / "iframe" / "panel.html"
    if not panel_html.is_file():
        raise FileNotFoundError(f"Missing embedded panel HTML: {panel_html}")

    logo_path = ensure_logo()

    files_to_pack = [
        (manifest_path, "extension.json"),
        (dist_js, "dist/index.js"),
        (panel_html, "iframe/panel.html"),
        (logo_path, "images/logo.png"),
    ]

    with zipfile.ZipFile(EEXT_PATH, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for src, arcname in files_to_pack:
            zf.write(src, arcname=arcname)

    print(f"Built LCEDA Pro extension package: {EEXT_PATH} ({EEXT_PATH.stat().st_size} bytes)")
    with zipfile.ZipFile(EEXT_PATH, "r") as zf:
        print("Archive entries:", zf.namelist())
    return EEXT_PATH


if __name__ == "__main__":
    build_eext()
