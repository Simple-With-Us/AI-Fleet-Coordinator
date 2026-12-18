"""Choose one available iPhone and iPad from a validated simctl response."""

import json
from pathlib import Path
import re
import sys


_IOS = "com.apple.CoreSimulator.SimRuntime.iOS-"
_VERSION = re.compile(r"[0-9]{1,3}(?:-[0-9]{1,3}){0,2}")
_UDID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def destinations(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("devices"), dict):
        raise ValueError("simctl must return a devices object")
    candidates = {"iPhone": [], "iPad": []}
    for runtime, devices in payload["devices"].items():
        if not isinstance(runtime, str) or not runtime.strip() or not isinstance(devices, list):
            raise ValueError("each simulator runtime must have a name and a device list")
        if not runtime.startswith(_IOS):
            continue
        version_text = runtime[len(_IOS):]
        if _VERSION.fullmatch(version_text) is None:
            raise ValueError("malformed iOS simulator runtime version")
        version = tuple(map(int, version_text.split("-")))
        for index, device in enumerate(devices):
            if not isinstance(device, dict):
                raise ValueError(f"{runtime} device {index} must be an object")
            name, udid, available = device.get("name"), device.get("udid"), device.get("isAvailable")
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f"{runtime} device {index} needs a name")
            if not isinstance(udid, str) or _UDID.fullmatch(udid) is None:
                raise ValueError(f"{runtime} device {index} needs a valid UDID")
            if type(available) is not bool:
                raise ValueError(f"{runtime} device {index} needs a boolean isAvailable")
            if available and version[0] >= 18:
                for family, options in candidates.items():
                    if name.startswith(family):
                        options.append((version, name, udid))

    selected = {}
    for family, options in candidates.items():
        if not options:
            raise ValueError(f"an available {family} simulator with iOS 18 or later is required")
        selected[family] = max(options)[2]
    return selected


def main(path):
    try:
        selected = destinations(json.loads(Path(path).read_text(encoding="utf-8")))
    except (OSError, ValueError, RecursionError) as error:
        raise SystemExit(f"Cannot select Muster simulators — {error}") from None
    # Print only when both families and all candidate records have passed validation.
    for family, udid in selected.items():
        print(family, udid)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Expected the path to the simctl device list")
    main(sys.argv[1])
