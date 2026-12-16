#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_NAME="Muster"
INSTALL_DIR="$HOME/Applications"
# The developer route owns only this development copy.  The delivered Muster copy in the
# same folder belongs to the Sparkle feed (or a signed-ZIP recovery by hand);  nothing
# here ever writes it.
INSTALLED_APP="$INSTALL_DIR/MusterDev.app"
INSTALLED_BINARY="$INSTALLED_APP/Contents/MacOS/$APP_NAME"
BUILD_DIR="$ROOT_DIR/.build"
DIST_DIR="$ROOT_DIR/dist"
STAGED_APP="$DIST_DIR/$APP_NAME.app"
LOCK_DIR="$BUILD_DIR/run.lock"
MODE="run"
CONFIGURATION="Release"
RELAUNCH=0
ALLOW_OLDER=0

# The developer route, for testing a lane on this Mac.  Merged changes reach the owner's
# Mac through Sparkle from the release workflow (muster/docs/AUTO-UPDATE.md), never through
# this script.  Everything this script installs or relaunches is its own MusterDev copy;
# the delivered copy in the same folder is never touched.
usage() {
    echo "Usage: $0 [--verify|--logs|--telemetry|--debug] [--development] [--relaunch] [--allow-older]"
    echo "Set MUSTER_SIGNING_IDENTITY to an exact Developer ID Application name or SHA-1 to select it."
    echo "The build number is the commit's time in UTC (YYYYMMDDHHMM);  MUSTER_BUILD_NUMBER overrides it."
}

for argument in "$@"; do
    case "$argument" in
        --verify|--logs|--telemetry|--debug) MODE="$argument" ;;
        --development) CONFIGURATION="Debug" ;;
        --relaunch) RELAUNCH=1 ;;
        --allow-older) ALLOW_OLDER=1 ;;
        --help|-h) usage; exit 0 ;;
        *) usage >&2; exit 2 ;;
    esac
done

# An override is checked before anything runs, so a typo never reaches a build.
if [ -n "${MUSTER_BUILD_NUMBER+set}" ] && [[ ! "$MUSTER_BUILD_NUMBER" =~ ^[0-9]{12}$ ]]; then
    echo "MUSTER_BUILD_NUMBER must be the 12-digit merge-time build number (YYYYMMDDHHMM); unset it to use the commit's own time." >&2
    exit 2
fi

for command in xcodebuild xcodegen python3 git; do
    if ! command -v "$command" >/dev/null 2>&1; then
        echo "Required command is unavailable: $command" >&2
        exit 1
    fi
done

# The commit, its time, the build number and the channel (main, lane or development), all
# from git.  A build numbered below the installed copy is refused unless --allow-older.
IDENTITY="$(python3 "$ROOT_DIR/script/build_support.py" build-identity "$CONFIGURATION" "$INSTALLED_APP" "$ALLOW_OLDER")" || exit $?
BUILD_NUMBER=""
COMMIT=""
COMMIT_TIME=""
CHANNEL=""
while IFS='=' read -r key value; do
    case "$key" in
        BUILD_NUMBER) BUILD_NUMBER="$value" ;;
        COMMIT) COMMIT="$value" ;;
        COMMIT_TIME) COMMIT_TIME="$value" ;;
        CHANNEL) CHANNEL="$value" ;;
    esac
done <<< "$IDENTITY"
if [[ ! "$BUILD_NUMBER" =~ ^[0-9]{12}$ ]] || [[ ! "$COMMIT" =~ ^[0-9a-f]{40}$ ]]; then
    echo "The build identity could not be read; refusing to build." >&2
    exit 2
fi
echo "Muster build $BUILD_NUMBER from commit ${COMMIT:0:7} ($CHANNEL)."

installed_pids() {
    python3 - "$INSTALLED_BINARY" "$ROOT_DIR/script" <<'PYPROCESSES'
import sys
sys.path.insert(0, sys.argv[2])
from build_support import installed_pids
try:
    print("\n".join(installed_pids(sys.argv[1])))
except Exception:
    sys.exit("Cannot safely inspect active Muster processes; refusing to continue.")
PYPROCESSES
}

refuse_running_replacement() {
    local pids
    pids="$(installed_pids)" || exit $?
    if [ -n "$pids" ] && [ "$RELAUNCH" -ne 1 ]; then
        echo "Muster is running at $INSTALLED_APP." >&2
        echo "Quit it first, or use --relaunch to explicitly stop that installed copy."
        exit 1
    fi
}

refuse_running_replacement
mkdir -p "$BUILD_DIR"
python3 - "$LOCK_DIR" "$ROOT_DIR/script" <<'PYLOCK'
import sys
sys.path.insert(0, sys.argv[2])
from build_support import acquire_lock
try:
    acquire_lock(sys.argv[1])
except RuntimeError as exc:
    print(str(exc), file=sys.stderr)
    sys.exit(75)
except OSError as exc:
    print("Cannot acquire the Muster build lock: " + str(exc), file=sys.stderr)
    sys.exit(exc.errno or 1)
PYLOCK
LOCK_HELD=1
cleanup() {
    if [ "$LOCK_HELD" -eq 1 ]; then
        rm -rf "$DIST_DIR"
        rmdir "$LOCK_DIR"
        LOCK_HELD=0
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Selection uses public certificate metadata; no private key material is exported.
SIGNING_SELECTION="$(python3 "$ROOT_DIR/script/build_support.py" signing-identity)"
read -r SIGNING_IDENTITY TEAM_ID <<< "$SIGNING_SELECTION"

# The certificate is public and can be read by path,  but codesign needs the private
# key,  and the key is reachable only through the keychain search list.  When the
# login keychain is locked or is not on that list,  the build fails deep inside
# xcodebuild with a message about certificates that does not name the cause.  So the
# cause is checked here,  where it can be named.
python3 "$ROOT_DIR/script/build_support.py" keychain-preflight
cd "$ROOT_DIR"
xcodegen generate --spec project.yml
mkdir -p "$DIST_DIR"
xcodebuild \
    -project Muster.xcodeproj \
    -scheme Muster \
    -configuration "$CONFIGURATION" \
    -destination 'platform=macOS' \
    -derivedDataPath "$BUILD_DIR/DerivedData" \
    "CONFIGURATION_BUILD_DIR=$DIST_DIR" \
    "CODE_SIGN_IDENTITY=$SIGNING_IDENTITY" \
    "DEVELOPMENT_TEAM=$TEAM_ID" \
    "CURRENT_PROJECT_VERSION=$BUILD_NUMBER" \
    "MUSTER_COMMIT=$COMMIT" \
    "MUSTER_COMMIT_TIME=$COMMIT_TIME" \
    "MUSTER_BUILD_CHANNEL=$CHANNEL" \
    build

/usr/bin/codesign --verify --strict --deep "$STAGED_APP"
# The stamp is what Settings and the menu show, so a build without it is not installed.
if [ "$(/usr/libexec/PlistBuddy -c 'Print :MusterCommit' "$STAGED_APP/Contents/Info.plist" 2>/dev/null)" != "$COMMIT" ]; then
    echo "The built app does not carry commit $COMMIT in its Info.plist." >&2
    exit 1
fi
SIGNATURE_DETAILS="$(/usr/bin/codesign -d --verbose=4 "$STAGED_APP" 2>&1)"
if ! /usr/bin/grep -q 'Authority=Developer ID Application:' <<< "$SIGNATURE_DETAILS"; then
    echo "The app does not have the required Developer ID Application signature." >&2
    exit 1
fi
if ! /usr/bin/grep -q 'flags=.*runtime' <<< "$SIGNATURE_DETAILS"; then
    echo "The app does not have hardened runtime enabled." >&2
    exit 1
fi

mkdir -p "$INSTALL_DIR"
if [ -L "$INSTALLED_APP" ]; then
    echo "Refusing to replace a symlink at $INSTALLED_APP." >&2
    exit 1
fi
python3 - "$STAGED_APP" "$INSTALLED_APP" "$CONFIGURATION" <<'PY'
import os
from pathlib import Path
import plistlib
import subprocess
import sys

staged, installed = map(Path, sys.argv[1:3])
expected_id = {
    "Release": "services.jays.Muster",
    "Debug": "services.jays.Muster.dev",
}[sys.argv[3]]
allowed_ids = {"services.jays.Muster", "services.jays.Muster.dev"}

def bundle_id(path):
    if path.is_symlink() or not path.is_dir():
        sys.exit(f"Refusing a non-app directory or symlink at {path}.")
    try:
        with (path / "Contents/Info.plist").open("rb") as stream:
            info = plistlib.load(stream)
    except (OSError, plistlib.InvalidFileException, ValueError):
        sys.exit(f"Refusing a bundle without valid app metadata at {path}.")
    if (not isinstance(info, dict)
            or info.get("CFBundlePackageType") != "APPL"
            or info.get("CFBundleExecutable") != "Muster"
            or not (path / "Contents/MacOS/Muster").is_file()):
        sys.exit(f"Refusing a non-Muster app bundle at {path}.")
    return info.get("CFBundleIdentifier")

if bundle_id(staged) != expected_id:
    sys.exit("The staged app bundle identifier does not match the selected configuration.")
try:
    entitlements = subprocess.run(
        ["/usr/bin/codesign", "-d", "--entitlements", ":-", "--xml", str(staged)],
        check=True, capture_output=True, timeout=30,
    ).stdout
except subprocess.TimeoutExpired:
    sys.exit(124)
except FileNotFoundError:
    sys.exit(127)
try:
    signed = plistlib.loads(entitlements) if entitlements.strip() else {}
except (plistlib.InvalidFileException, ValueError):
    sys.exit("Cannot read the staged app's signed entitlements.")
if not isinstance(signed, dict):
    sys.exit("The staged app's signed entitlements are invalid.")
sandbox = signed.get("com.apple.security.app-sandbox")
if sandbox is not None and sandbox is not False:
    sys.exit("The staged app must have App Sandbox absent or false.")
if os.path.lexists(installed) and bundle_id(installed) not in allowed_ids:
    sys.exit("Refusing to replace an existing app with a different bundle identifier.")
PY
refuse_running_replacement
if [ "$RELAUNCH" -eq 1 ]; then
    PIDS="$(installed_pids)" || exit $?
    if [ -n "$PIDS" ]; then
        while IFS= read -r pid; do
            /bin/kill -TERM "$pid" 2>/dev/null || true
        done <<< "$PIDS"
        for attempt in 1 2 3 4 5 6 7 8 9 10; do
            PIDS="$(installed_pids)" || exit $?
            [ -z "$PIDS" ] && break
            sleep 0.5
        done
        PIDS="$(installed_pids)" || exit $?
        if [ -n "$PIDS" ]; then
            echo "Muster has not exited; refusing to replace the running app." >&2
            exit 1
        fi
    fi
fi

python3 - "$STAGED_APP" "$INSTALLED_APP" "$ROOT_DIR/script" <<'PYINSTALL'
import subprocess
import sys
sys.path.insert(0, sys.argv[3])
from build_support import install_bundle

def verify(path):
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "--deep", str(path)],
                   check=True, timeout=30)
try:
    install_bundle(sys.argv[1], sys.argv[2], verify)
except subprocess.TimeoutExpired:
    sys.exit(124)
except FileNotFoundError:
    sys.exit(127)
PYINSTALL
/usr/bin/open "$INSTALLED_APP"

case "$MODE" in
    --verify|--debug)
        for attempt in 1 2 3 4 5 6 7 8 9 10; do
            PIDS="$(installed_pids)" || exit $?
            [ -n "$PIDS" ] && break
            sleep 0.5
        done
        PIDS="$(installed_pids)" || exit $?
        if [ -z "$PIDS" ]; then
            echo "Muster did not remain running after launch." >&2
            exit 1
        fi
        echo "Verified Muster is running from $INSTALLED_APP."
        if [ "$MODE" = "--debug" ]; then
            cleanup
            xcrun lldb -p "${PIDS%%$'\n'*}"
        fi
        ;;
    --logs)
        cleanup
        /usr/bin/log stream --info --style compact --predicate 'process == "Muster"'
        ;;
    --telemetry)
        if [ "$CONFIGURATION" = "Debug" ]; then
            BUNDLE_ID="services.jays.Muster.dev"
        else
            BUNDLE_ID="services.jays.Muster"
        fi
        cleanup
        /usr/bin/log stream --info --style compact --predicate "subsystem == \"$BUNDLE_ID\""
        ;;
esac
