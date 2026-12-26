#!/usr/bin/env bash
# Report the shared client's outcome separately from Apple processing and access.
set +x
set -euo pipefail
[[ "${GITHUB_SHA:-}" =~ ^[0-9a-f]{40}$ && "${RELEASE_BUILD:-}" =~ ^[1-9][0-9]{11}$ ]] || exit 2
: "${GITHUB_WORKSPACE:?}" "${GITHUB_OUTPUT:?}"
# Offline clients can target a local fixture.  The live shipper always uses Apple.
unset ASC_API_BASE
state="$HOME/.cache/ios-fleet/last-ship-muster.txt"
previous=$(cat "$state" 2>/dev/null || true)
args=(--repo-root "$GITHUB_WORKSPACE" --build "$RELEASE_BUILD" --skip-xcodegen)
case "${EXPORT_ONLY_INPUT:-}" in
  true) args+=(--export-only) ;;
  false) ;;
  *) exit 2 ;;
esac
# Publish curated sample instructions after locating this exact build at Apple.
export IOS_TF_RELEASE_NOTES=0
# The device Info.plist supplies the reviewed answer.  Never override Apple's
# compliance record from a workflow input.
export IOS_TF_READY_RECHECK=1
bash "$GITHUB_WORKSPACE/scripts/ios-fleet/ship-testflight.sh" muster "${args[@]}"
if [[ "$EXPORT_ONLY_INPUT" == true ]]; then
  result=exported
else
  recorded=$(cat "$state" 2>/dev/null || true)
  if [[ "$previous" == "$recorded" ]]; then
    result=skipped
  elif [[ "$recorded" =~ ^[0-9]+[[:space:]][0-9a-f]{40}$ && "${recorded#* }" == "$GITHUB_SHA" ]]; then
    result=submitted
  else
    printf '%s\n' '::error::Unexpected upload receipt.  Check Apple before retrying.'
    exit 1
  fi
fi
printf 'result=%s\n' "$result" >> "$GITHUB_OUTPUT"
