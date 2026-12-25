#!/usr/bin/env bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
temp=$(mktemp -d)
trap 'rm -rf "$temp"' EXIT
export HOME="$temp" GITHUB_WORKSPACE="$temp" GITHUB_OUTPUT="$temp/output"
export GITHUB_SHA=0123456789abcdef0123456789abcdef01234567 RELEASE_BUILD=202612210910
export ASC_API_BASE=http://127.0.0.1:1
mkdir -p "$temp/scripts/ios-fleet" "$temp/.cache/ios-fleet"
cat > "$temp/scripts/ios-fleet/ship-testflight.sh" <<'STUB'
set -eu
[[ -z "${ASC_API_BASE+x}" ]]
[[ "$IOS_TF_RELEASE_NOTES" == 0 ]]
[[ "$IOS_TF_READY_RECHECK" == "$EXPECTED_RECHECK" ]]
[[ "$1" == muster && "$5" == "$RELEASE_BUILD" && "$6" == --skip-xcodegen ]]
case "$RESULT" in
  exported) [[ "$7" == --export-only ]] ;;
  submitted) [[ $# == 6 ]]; printf '123 %s\n' "$GITHUB_SHA" > "$HOME/.cache/ios-fleet/last-ship-muster.txt" ;;
  skipped) [[ $# == 6 ]] ;;
  wrong) printf '123 bad\n' > "$HOME/.cache/ios-fleet/last-ship-muster.txt" ;;
  failed) exit 3 ;;
esac
STUB
check() {
  : > "$GITHUB_OUTPUT"
  local rc=0
  RESULT="$1" EXPORT_ONLY_INPUT="$2" CONFIRM_CLASSIFICATION="$3" EXPECTED_RECHECK="$4" \
    bash "$here/muster-ship.sh" > "$temp/log" || rc=$?
  [[ $rc == "$5" ]]
  if [[ $rc == 0 ]]; then
    [[ "$(cat "$GITHUB_OUTPUT")" == "result=$1" ]]
  else
    [[ ! -s "$GITHUB_OUTPUT" ]]
  fi
}
check exported true false 1 0
check skipped false false 1 0
check submitted false false 1 0
check skipped false true 1 0
check wrong false false 1 1
check failed false false 1 3
check invalid "" false 1 2
printf '%s\n' 'Muster ship outcome tests passed.'
