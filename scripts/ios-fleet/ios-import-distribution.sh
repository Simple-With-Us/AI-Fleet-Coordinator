#!/usr/bin/env bash
# Import an already staged P12 into a fresh, runner-local keychain.
# Passwords travel over stdin only.  Never enable tracing or security's verbose mode.
set +o xtrace
set -euo pipefail
umask 077

[[ $# == 2 ]] || exit 2
p12=$1
keychain=$2
# Quoting keeps spaces intact, but security still parses leading dashes as options.
[[ "$p12" != -* && -s "$p12" && -n "$keychain" && "$keychain" != -* && ! -e "$keychain" ]] || exit 2
invalid_password() {
  builtin printf 'Missing or invalid %s.\n' "$1" >&2
  exit 2
}
IFS= read -r password || invalid_password 'IOS_DIST_P12_PASSWORD on stdin'
case "$password" in
  ''|*[[:cntrl:]]*|*'"'*|*"'"*|*'\'*) invalid_password 'IOS_DIST_P12_PASSWORD on stdin' ;;
esac
# Refuse additional lines, including a final line without a newline.
if IFS= read -r extra || [[ -n "$extra" ]]; then invalid_password 'IOS_DIST_P12_PASSWORD on stdin'; fi

# The interactive command parser has its own quoting rules.  Only send arguments
# that round-trip inside double quotes, and keep each invocation to one command
# so a later command cannot mask a failure.  Do not log the command on failure.
security_command() {
  local arg operation="$1" line="$1"
  shift
  for arg in "$@"; do
    case "$arg" in
      *[[:cntrl:]]*|*'"'*|*"'"*|*'\'*) return 2 ;;
    esac
    line="$line \"$arg\""
  done
  builtin printf '%s\n' "$line" | security -i >/dev/null 2>&1 || {
    builtin printf 'Signing keychain operation failed (%s).\n' "$operation" >&2
    return 1
  }
}

keychain_password=$(openssl rand -hex 32) || invalid_password keychain_password
[[ -n "$keychain_password" ]] || invalid_password keychain_password
security_command create-keychain -p "$keychain_password" "$keychain"
security set-keychain-settings -lut 21600 "$keychain"
security_command unlock-keychain -p "$keychain_password" "$keychain"
security_command import "$p12" -k "$keychain" -P "$password" \
  -T /usr/bin/codesign -T /usr/bin/security -T /usr/bin/xcodebuild
security_command set-key-partition-list -S apple-tool:,apple: -s -k "$keychain_password" "$keychain"
