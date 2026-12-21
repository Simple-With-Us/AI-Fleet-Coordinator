#!/bin/bash
# Use a local ad hoc signature so the simulator installs the App Group entitlement.
set -euo pipefail

cd "$(dirname "$0")/.."
python3 -B -m unittest discover -s Tests -p 'test_simulator_destinations.py'
xcodegen generate --spec project-ui-tests.yml
results=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/muster-journeys.XXXXXX")
printf 'Muster simulator results in %s\n' "$results"
xcrun simctl list devices available --json > "$results/devices.json"
python3 -B Tests/simulator_destinations.py "$results/devices.json" > "$results/destinations"

status=0
attempted_iphone=0
attempted_ipad=0
while read -r family udid; do
    case "$family" in
        iPhone) attempted_iphone=1 ;;
        iPad) attempted_ipad=1 ;;
        *) printf 'Unexpected simulator family: %s\n' "$family" >&2; exit 1 ;;
    esac
    echo "Testing Muster on $family"
    xcodebuild -project MusterUITests.xcodeproj -scheme MusterReleaseJourney -configuration Release \
        -destination "platform=iOS Simulator,id=$udid" -parallel-testing-enabled NO \
        -only-testing:MusterJourneyTests/ReleaseWelcomeTests \
        -derivedDataPath "$results/DerivedData" -resultBundlePath "$results/$family-Release.xcresult" \
        CODE_SIGNING_ALLOWED=YES CODE_SIGNING_REQUIRED=YES CODE_SIGN_IDENTITY=- test </dev/null || status=1
    xcodebuild -project MusterUITests.xcodeproj -scheme MusterIOS -configuration Debug \
        -destination "platform=iOS Simulator,id=$udid" -parallel-testing-enabled NO \
        -skip-testing:MusterJourneyTests/ReleaseWelcomeTests \
        -derivedDataPath "$results/DerivedData" -resultBundlePath "$results/$family.xcresult" \
        CODE_SIGNING_ALLOWED=YES CODE_SIGNING_REQUIRED=YES CODE_SIGN_IDENTITY=- test </dev/null || status=1
done < "$results/destinations"
if (( ! attempted_iphone || ! attempted_ipad )); then
    printf 'Muster simulator journeys must attempt both iPhone and iPad.\n' >&2
    status=1
fi
exit "$status"
