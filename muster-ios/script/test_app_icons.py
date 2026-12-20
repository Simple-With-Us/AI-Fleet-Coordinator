"""The generated iOS icon and color assets are complete, opaque and legible.

Standard library only, so this runs on any CI runner.  `generate_app_icons.py` needs
Pillow and writes the icon files;  this reads what it wrote, and the color sets and
project settings that name them.
"""

import json
import pathlib
import struct
import unittest
import zlib

MUSTER_IOS = pathlib.Path(__file__).resolve().parent.parent
CATALOG = MUSTER_IOS / "App" / "Assets.xcassets"
ICON_SIZE = 1024
APPEARANCES = {None, "dark", "tinted"}
WHITE = {"red": "0xFF", "green": "0xFF", "blue": "0xFF"}
BLACK = {"red": "0x00", "green": "0x00", "blue": "0x00"}
LAUNCH_LIGHT = {"red": "0xF2", "green": "0xF2", "blue": "0xF7"}


def read_png(path):
    """Return (width, height, color type, rows) with every scanline unfiltered."""
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("%s is not a PNG" % path)
    offset = 8
    header = None
    compressed = b""
    while offset < len(data):
        length, kind = struct.unpack(">I4s", data[offset : offset + 8])
        body = data[offset + 8 : offset + 8 + length]
        if kind == b"IHDR":
            header = struct.unpack(">IIBB", body[:10])
        elif kind == b"IDAT":
            compressed += body
        offset += length + 12
    width, height, depth, color_type = header
    if depth != 8 or color_type not in (0, 2):
        raise ValueError("%s is neither 8-bit gray nor 8-bit RGB" % path)
    channels = 1 if color_type == 0 else 3
    stride = width * channels
    raw = zlib.decompress(compressed)
    rows = []
    previous = bytearray(stride)
    for y in range(height):
        start = y * (stride + 1)
        kind = raw[start]
        line = bytearray(raw[start + 1 : start + 1 + stride])
        if kind == 1:
            for x in range(channels, stride):
                line[x] = (line[x] + line[x - channels]) & 0xFF
        elif kind == 2:
            for x in range(stride):
                line[x] = (line[x] + previous[x]) & 0xFF
        elif kind == 3:
            for x in range(stride):
                left = line[x - channels] if x >= channels else 0
                line[x] = (line[x] + ((left + previous[x]) >> 1)) & 0xFF
        elif kind == 4:
            for x in range(stride):
                left = line[x - channels] if x >= channels else 0
                up = previous[x]
                corner = previous[x - channels] if x >= channels else 0
                estimate = left + up - corner
                da, db, dc = abs(estimate - left), abs(estimate - up), abs(estimate - corner)
                nearest = left if da <= db and da <= dc else up if db <= dc else corner
                line[x] = (line[x] + nearest) & 0xFF
        elif kind != 0:
            raise ValueError("%s uses filter %d" % (path, kind))
        rows.append(line)
        previous = line
    return width, height, color_type, rows


def appearance_key(entry):
    """Return the luminosity value an asset entry is for, or None for the default."""
    for appearance in entry.get("appearances", []):
        if appearance.get("appearance") == "luminosity":
            return appearance.get("value")
    return None


def is_high_contrast(entry):
    return any(a.get("appearance") == "contrast" for a in entry.get("appearances", []))


def srgb_to_linear(channel):
    value = channel / 255
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


def luminance(components):
    red, green, blue = (int(components[name], 16) for name in ("red", "green", "blue"))
    return (
        0.2126 * srgb_to_linear(red)
        + 0.7152 * srgb_to_linear(green)
        + 0.0722 * srgb_to_linear(blue)
    )


def contrast(first, second):
    lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def color_entries(name):
    return json.loads((CATALOG / (name + ".colorset") / "Contents.json").read_text())["colors"]


def rgb_of(entry):
    return {name: entry["color"]["components"][name] for name in ("red", "green", "blue")}


class AppIconAssetTests(unittest.TestCase):
    def entries(self):
        folder = CATALOG / "AppIcon.appiconset"
        return folder, json.loads((folder / "Contents.json").read_text())["images"]

    def test_every_appearance_has_a_full_bleed_opaque_icon(self):
        folder, images = self.entries()
        self.assertEqual(len(images), len(APPEARANCES), "one icon per appearance")
        seen = set()
        for entry in images:
            self.assertEqual(entry["idiom"], "universal", entry["filename"])
            self.assertEqual(entry["platform"], "ios", entry["filename"])
            self.assertEqual(entry["size"], "%dx%d" % (ICON_SIZE, ICON_SIZE), entry["filename"])
            key = appearance_key(entry)
            self.assertIn(key, APPEARANCES, entry["filename"])
            self.assertNotIn(key, seen, "two icons for the %s appearance" % key)
            seen.add(key)
            width, height, color_type, _rows = read_png(folder / entry["filename"])
            self.assertEqual((width, height), (ICON_SIZE, ICON_SIZE), entry["filename"])
            self.assertIn(color_type, (0, 2), entry["filename"] + " must have no alpha")
        self.assertEqual(seen, APPEARANCES)
        # The catalog names exactly the files the generator writes, so a hand-edited
        # catalog cannot pass by pointing at something else.
        self.assertEqual(
            {entry["filename"] for entry in images},
            {"AppIcon-Light.png", "AppIcon-Dark.png", "AppIcon-Tinted.png"},
        )

    def test_the_three_icons_are_different_artwork(self):
        folder, images = self.entries()
        contents = {
            appearance_key(entry): (folder / entry["filename"]).read_bytes() for entry in images
        }
        self.assertEqual(len(set(contents.values())), len(contents))

    def test_the_tinted_icon_is_a_luminance_mask(self):
        folder, images = self.entries()
        tinted = next(entry for entry in images if appearance_key(entry) == "tinted")
        _width, _height, color_type, rows = read_png(folder / tinted["filename"])
        if color_type == 0:
            return
        # iOS maps luminance to shades of the chosen tint, so every pixel must be gray.
        for y in range(0, ICON_SIZE, 8):
            row = rows[y]
            self.assertEqual(row[0::3], row[1::3], "row %d is not gray" % y)
            self.assertEqual(row[1::3], row[2::3], "row %d is not gray" % y)


class ColorAssetTests(unittest.TestCase):
    def test_the_accent_covers_every_appearance_and_stays_legible(self):
        entries = color_entries("AccentColor")
        keys = {(appearance_key(entry), is_high_contrast(entry)) for entry in entries}
        self.assertEqual(keys, {(None, False), (None, True), ("dark", False), ("dark", True)})
        for entry in entries:
            self.assertEqual(entry["color"]["color-space"], "srgb")
            dark = appearance_key(entry) == "dark"
            ratio = contrast(rgb_of(entry), BLACK if dark else WHITE)
            self.assertGreaterEqual(
                ratio, 4.5, "%r accent is %.2f:1" % (entry.get("appearances"), ratio)
            )
            if is_high_contrast(entry):
                self.assertGreaterEqual(
                    ratio, 7.0, "the increased-contrast accent is not more legible"
                )

    def test_the_launch_background_matches_the_grouped_background(self):
        entries = color_entries("LaunchBackground")
        self.assertEqual({appearance_key(entry) for entry in entries}, {None, "dark"})
        for entry in entries:
            self.assertEqual(entry["color"]["color-space"], "srgb")
            expected = BLACK if appearance_key(entry) == "dark" else LAUNCH_LIGHT
            self.assertEqual(rgb_of(entry), expected, entry.get("appearances"))

    def test_the_project_points_the_app_at_the_assets(self):
        project = (MUSTER_IOS / "project.yml").read_text()
        for setting in (
            "ASSETCATALOG_COMPILER_APPICON_NAME: AppIcon",
            "ASSETCATALOG_COMPILER_GLOBAL_ACCENT_COLOR_NAME: AccentColor",
            "INFOPLIST_KEY_UILaunchScreen_UIColorName: LaunchBackground",
        ):
            self.assertIn(setting, project)


if __name__ == "__main__":
    unittest.main()
