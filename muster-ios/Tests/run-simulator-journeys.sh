#!/bin/bash
# Runs only the unsigned simulator app with its isolated Debug samples.
set -euo pipefail

cd "$(dirname "$0")/.."
python3 -B -m unittest discover -s Tests -p 'test_simulator_destinations.py'
xcodegen generate --spec project-ui-tests.yml
results=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/muster-journeys.XXXXXX")
printf 'Muster simulator results in %s\n' "$results"
xcrun simctl list devices available --json > "$results/devices.json"
python3 -B Tests/simulator_destinations.py "$results/devices.json" > "$results/destinations"

status=0
while read -r family udid; do
    echo "Testing Muster on $family"
    xcodebuild -project MusterUITests.xcodeproj -scheme MusterIOS -configuration Debug \
        -destination "platform=iOS Simulator,id=$udid" -parallel-testing-enabled NO \
        -derivedDataPath "$results/DerivedData" -resultBundlePath "$results/$family.xcresult" \
        CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO test || status=1
done < "$results/destinations"
exit "$status"
