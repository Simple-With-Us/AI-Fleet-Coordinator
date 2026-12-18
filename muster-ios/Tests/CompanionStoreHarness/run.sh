#!/usr/bin/env bash
set -euo pipefail
ulimit -c 0

muster_ios_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
mkdir -p "$muster_ios_root/.build"
harness_build="$(mktemp -d "$muster_ios_root/.build/store-harness.XXXXXXXX")"
trap 'rm -rf -- "$harness_build"' EXIT
harness_suite="services.muster.store-harness.${harness_build##*.}"

case "$(uname -s)" in
  Darwin) library_suffix=dylib ;;
  Linux) library_suffix=so ;;
  *) echo "This harness requires Swift on Mac or Linux." >&2; exit 1 ;;
esac

swiftc -D DEBUG -emit-library -emit-module -module-name MusterKit \
  -emit-module-path "$harness_build/MusterKit.swiftmodule" \
  "$muster_ios_root"/Sources/MusterKit/*.swift \
  -o "$harness_build/libMusterKit.$library_suffix"

swiftc -D DEBUG -I "$harness_build" -L "$harness_build" -lMusterKit \
  -Xlinker -rpath -Xlinker "$harness_build" \
  "$muster_ios_root/App/CompanionStore.swift" \
  "$muster_ios_root/Tests/CompanionStoreHarness/StoreHarness.swift" \
  -o "$harness_build/store-harness"

for phase in prepare recover verify archive-prepare archive-recover retention-prepare retention-recover; do
  "$harness_build/store-harness" "$phase" "$harness_suite" "$harness_build/receipts.json"
done

# Deliberately pass the populated archive to the Release store to exercise the source filter.
swiftc -I "$harness_build" -L "$harness_build" -lMusterKit \
  -Xlinker -rpath -Xlinker "$harness_build" \
  "$muster_ios_root/App/CompanionStore.swift" \
  "$muster_ios_root/Tests/CompanionStoreHarness/ReleaseHarness.swift" \
  -o "$harness_build/release-harness"
"$harness_build/release-harness" "$harness_build/receipts.json"
