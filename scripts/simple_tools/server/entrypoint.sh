#!/bin/sh
# Container entry for the Operator's server instance.
#
# On first start it copies the sample config (scripts/simple_tools/server/listener.toml) onto the
# state volume as $SIMPLE_TOOLS_CONFIG; it never overwrites one that exists, because
# `simple-chat daemon init` pins the owner in that copy.  Then it execs simple-chat with the
# container's arguments (default:  daemon run --wait-lock).
#
# Service tokens:  the container's filesystem is ephemeral, so on every start it installs the
# scoped consumer tokens from $SIMPLE_TOOLS_STATE_DIR/token-store/ (seeded once, see
# docs/protocols/eavesdropper-server.md) into $HOME/.config/infisical/tokens/:
# notes-operator-ro, zulip-ro, wake-ro and zulip-operator-ro.  A missing, unreadable,
# symlinked or oversized source logs one line and does not stop startup.
#
# Credentials:  INFISICAL_TOKEN, EAVESDROPPER_WAKE_ROUTER_INFISICAL_TOKEN and INFISICAL_PROJECT_ID are
# required.  infisical_env.py loads the listener's variables from Infisical (prod /zulip and /operator
# with the primary token, /wake-router with the second) and the optional bound sources, then execs
# simple-chat with the loaded values and without any token.  Missing credentials or a failed fetch
# stop startup; the listener never uses a container copy of a name the loader supplies.
#
# `docker exec` gets the container's original environment, not the one PID 1 was started with.
# Run a command that needs the seats' credentials (daemon init, for one) through this script:
#   docker exec "$C" /app/scripts/simple_tools/server/entrypoint.sh daemon init --seat MA --yes
set -eu
here=$(dirname "$0")
: "${SIMPLE_TOOLS_STATE_DIR:=/data}"
: "${SIMPLE_TOOLS_CONFIG:=${SIMPLE_TOOLS_STATE_DIR}/listener.toml}"
export SIMPLE_TOOLS_STATE_DIR SIMPLE_TOOLS_CONFIG
umask 077
mkdir -p "$SIMPLE_TOOLS_STATE_DIR"
if [ ! -e "$SIMPLE_TOOLS_CONFIG" ]; then
    cp "$here/listener.toml" "$SIMPLE_TOOLS_CONFIG"
    echo "simple-chat: seeded $SIMPLE_TOOLS_CONFIG from the image's sample; run simple-chat daemon init to pin the owner" >&2
fi
# Restore the scoped service tokens from the persistent state volume.
# The container filesystem is ephemeral, so a Coolify recreate loses $HOME.
# Source: $SIMPLE_TOOLS_STATE_DIR/token-store/<name>.token (seeded once, never from the image).
# One file per consumer account:  notes-operator-ro, plus the accounts of
# simple_tools/zulip.py INFISICAL_TOKEN_ACCOUNTS (zulip-ro, wake-ro, zulip-operator-ro), whose
# runtime fetches read their token from this store.  A missing, unreadable, symlinked or
# oversized source logs one line and does not stop startup.
tok_dir="$HOME/.config/infisical/tokens"
mkdir -p "$HOME/.config/infisical" "$tok_dir"
chmod 0700 "$HOME/.config" "$HOME/.config/infisical" "$tok_dir"
for tok_name in notes-operator-ro.token zulip-ro.token wake-ro.token zulip-operator-ro.token; do
    tok_src="$SIMPLE_TOOLS_STATE_DIR/token-store/$tok_name"
    if [ -f "$tok_src" ] && [ ! -L "$tok_src" ] && [ -r "$tok_src" ] && [ "$(wc -c < "$tok_src")" -le 65536 ]; then
        cp "$tok_src" "$tok_dir/.$tok_name.tmp" && chmod 0600 "$tok_dir/.$tok_name.tmp" \
            && mv -f "$tok_dir/.$tok_name.tmp" "$tok_dir/$tok_name" \
            || echo "simple-chat: could not install $tok_name from $tok_src; its consumers will be unavailable" >&2
    else
        echo "simple-chat: no usable $tok_src (missing, unreadable, symlink or over 64KB); its consumers will be unavailable until the token file is restored" >&2
    fi
done

exec python3 "$here/infisical_env.py" "$here/../../simple-chat" "$@"
