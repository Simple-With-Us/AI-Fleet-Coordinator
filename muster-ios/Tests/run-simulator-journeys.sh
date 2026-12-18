#!/bin/bash
# Runs only the unsigned simulator app with its isolated Debug samples.
set -euo pipefail

cd "$(dirname "$0")/.."
xcodegen generate --spec project-ui-tests.yml
results=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/muster-journeys.XXXXXX")
printf 'Muster simulator results in %s\n' "$results"
xcrun simctl list devices available --json > "$results/devices.json"
python3 - "$results/devices.json" > "$results/destinations" <<'PY'
import json
import re
import sys

with open(sys.argv[1]) as source:
    runtimes = json.load(source)["devices"]
for family in ("iPhone", "iPad"):
    candidates = []
    for runtime, devices in runtimes.items():
        match = re.fullmatch(r"com\.apple\.CoreSimulator\.SimRuntime\.iOS-([0-9-]+)", runtime)
        if not match:
            continue
        version = tuple(map(int, match[1].split("-")))
        if version[0] < 18:
            continue
        for device in devices:
            if device["isAvailable"] and device["name"].startswith(family):
                candidates.append((version, device["name"], device["udid"]))
    if not candidates:
        sys.exit(f"An available {family} simulator with iOS 18 or later is required")
    print(family, max(candidates)[2])
PY

status=0
while read -r family udid; do
    echo "Testing Muster on $family"
    xcodebuild -project MusterUITests.xcodeproj -scheme MusterIOS -configuration Debug \
        -destination "platform=iOS Simulator,id=$udid" -parallel-testing-enabled NO \
        -derivedDataPath "$results/DerivedData" -resultBundlePath "$results/$family.xcresult" \
        CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO test || status=1
done < "$results/destinations"
exit "$status"
