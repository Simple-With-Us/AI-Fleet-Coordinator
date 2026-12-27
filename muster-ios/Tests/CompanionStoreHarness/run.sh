#!/usr/bin/env bash
set -euo pipefail
ulimit -c 0

muster_ios_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
mkdir -p "$muster_ios_root/.build"
harness_build="$(mktemp -d "$muster_ios_root/.build/store-harness.XXXXXXXX")"
trap 'rm -rf -- "$harness_build"' EXIT
harness_suite="services.muster.store-harness.${harness_build##*.}"
debug_build="$harness_build/debug"
release_build="$harness_build/release"
mkdir -- "$debug_build" "$release_build"

case "$(uname -s)" in
  Darwin) library_suffix=dylib ;;
  Linux) library_suffix=so ;;
  *) echo "This harness requires Swift on Mac or Linux." >&2; exit 1 ;;
esac

swiftc -D DEBUG -emit-library -emit-module -module-name MusterKit \
  -emit-module-path "$debug_build/MusterKit.swiftmodule" \
  "$muster_ios_root"/Sources/MusterKit/*.swift \
  -o "$debug_build/libMusterKit.$library_suffix"

swiftc -D DEBUG -I "$debug_build" -L "$debug_build" -lMusterKit \
  -Xlinker -rpath -Xlinker "$debug_build" \
  "$muster_ios_root/App/CompanionStore.swift" \
  "$muster_ios_root/Tests/CompanionStoreHarness/StoreHarness.swift" \
  -o "$debug_build/store-harness"

for phase in prepare recover verify archive-prepare archive-recover archive-unlock retention-prepare retention-recover; do
  "$debug_build/store-harness" "$phase" "$harness_suite" "$harness_build/receipts.json"
done

# Build both the module and its library without DEBUG before compiling the Release store.
swiftc -emit-library -emit-module -module-name MusterKit \
  -emit-module-path "$release_build/MusterKit.swiftmodule" \
  "$muster_ios_root"/Sources/MusterKit/*.swift \
  -o "$release_build/libMusterKit.$library_suffix"

# Deliberately pass the populated archive to the Release store to exercise the source filter.
swiftc -I "$release_build" -L "$release_build" -lMusterKit \
  -Xlinker -rpath -Xlinker "$release_build" \
  "$muster_ios_root/App/CompanionStore.swift" \
  "$muster_ios_root/Tests/CompanionStoreHarness/ReleaseHarness.swift" \
  -o "$release_build/release-harness"

# The labeled sample belongs to MusterKit in every configuration.  A Release build still
# starts disconnected and reaches it only through the Settings preview, which the Release
# sample-preview phase proves.
printf 'import MusterKit\n_ = CompanionSnapshot.fixture\n' > "$harness_build/fixture-probe.swift"
swiftc -typecheck -I "$debug_build" "$harness_build/fixture-probe.swift"
swiftc -typecheck -I "$release_build" "$harness_build/fixture-probe.swift"

"$release_build/release-harness" "$harness_build/receipts.json" "$harness_build/retention-receipts.json"
