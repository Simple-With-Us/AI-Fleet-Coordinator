#!/usr/bin/env python3
"""Regenerate the iOS app icon assets from the owner's artwork in muster/icon-source/.

The artwork is a full 1024 pixel square, which is exactly what iOS wants:  the system
applies its own mask, so the icon is written uncropped, without alpha, in the three
appearances iOS 18 shows.

Needs Pillow, and only this script does.  The tests read the output with the standard
library, so CI does not need it.

    python3 muster-ios/script/generate_app_icons.py
"""

import json
import pathlib

from PIL import Image, ImageOps

MUSTER_IOS = pathlib.Path(__file__).resolve().parent.parent
SOURCES = MUSTER_IOS.parent / "muster" / "icon-source"
CATALOG = MUSTER_IOS / "App" / "Assets.xcassets"

SIZE = 1024
CATALOG_INFO = {"author": "xcode", "version": 1}

# (filename, source artwork, appearance) for every slot of an iOS 18 app icon.
ICON_SLOTS = [
    ("AppIcon-Light.png", "light.webp", None),
    ("AppIcon-Dark.png", "dark.webp", "dark"),
    ("AppIcon-Tinted.png", "dark.webp", "tinted"),
]


def full_bleed(source):
    """Return the artwork as an opaque square of the icon size."""
    art = Image.open(source).convert("RGB")
    if art.size != (SIZE, SIZE):
        art = art.resize((SIZE, SIZE), Image.Resampling.LANCZOS)
    return art


def tinted(art):
    """Return the monochrome mask iOS tints:  a black field with the mark in white.

    iOS maps luminance to shades of the chosen tint, so the artwork is remapped to the
    full range.  The dark artwork is used because its mark already stands on a dark
    field;  the paper texture of the light artwork would tint the whole tile.
    """
    gray = ImageOps.grayscale(art)
    low, high = gray.getextrema()
    if high <= low:
        raise ValueError("the artwork has no contrast to tint")
    return ImageOps.autocontrast(gray, cutoff=0).convert("RGB")


def write_json(path, payload):
    path.write_text(json.dumps(payload, indent=2) + "\n")


def main():
    folder = CATALOG / "AppIcon.appiconset"
    folder.mkdir(parents=True, exist_ok=True)
    images = []
    for filename, source, appearance in ICON_SLOTS:
        art = full_bleed(SOURCES / source)
        if appearance == "tinted":
            art = tinted(art)
        art.save(folder / filename, optimize=True)
        entry = {
            "filename": filename,
            "idiom": "universal",
            "platform": "ios",
            "size": f"{SIZE}x{SIZE}",
        }
        if appearance:
            entry["appearances"] = [{"appearance": "luminosity", "value": appearance}]
        images.append(entry)
    write_json(folder / "Contents.json", {"images": images, "info": CATALOG_INFO})


if __name__ == "__main__":
    main()
