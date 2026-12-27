"""Check the products that actually entered the Muster device archive."""

import argparse
import plistlib
from pathlib import Path


def check_bundle(bundle, identifier):
    with (bundle / "Info.plist").open("rb") as stream:
        info = plistlib.load(stream)
    if info.get("CFBundleIdentifier") != identifier:
        raise ValueError(f"{bundle.name} must use {identifier}")
    if bundle.suffix == ".app" and info.get("ITSAppUsesNonExemptEncryption") is not False:
        raise ValueError(f"{bundle.name} needs the reviewed system-only encryption declaration")
    if info.get("CFBundleSupportedPlatforms") != ["iPhoneOS"]:
        raise ValueError(f"{bundle.name} must be a device binary")
    if sorted(info.get("UIDeviceFamily", [])) != [1, 2]:
        raise ValueError(f"{bundle.name} must support iPhone and iPad")
    if not (bundle / info.get("CFBundleExecutable", "")).is_file():
        raise ValueError(f"Missing executable in {bundle.name}")
    version = info.get("CFBundleShortVersionString"), info.get("CFBundleVersion")
    if not all(version):
        raise ValueError(f"Missing marketing version or build in {bundle.name}")
    return version


def verify(archive):
    products = archive / "Products"
    app = products / "Applications" / "MusterIOS.app"
    widget = app / "PlugIns" / "MusterWidgets.appex"
    if list(products.rglob("*.app")) != [app]:
        raise ValueError("Expected only MusterIOS.app in the archive")
    if list(products.rglob("*.appex")) != [widget]:
        raise ValueError("Expected only the embedded MusterWidgets.appex")
    version = check_bundle(app, "com.simplewithus.muster.ios")
    if check_bundle(widget, "com.simplewithus.muster.ios.widgets") != version:
        raise ValueError("App and widget versions must match")
    return version


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    try:
        marketing, build = verify(parser.parse_args().archive)
    except (OSError, ValueError, plistlib.InvalidFileException) as error:
        parser.error(str(error))
    print(f"Verified the Muster {marketing} ({build}) device app and widget.")
