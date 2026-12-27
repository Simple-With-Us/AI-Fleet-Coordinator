#!/bin/bash
# simple-tools-runtime-sync.sh  --  keep the simple-tools runtime checkout on AFC origin/main.
#
# The `simple-chat` CLI runs from a dedicated managed checkout, never from the human
# integration tree ~/Code/AI-Fleet-Coordinator:
#
#   /Users/jay/apps/lanes/_managed/fleet/simple-tools-runtime     (detached worktree, locked)
#
# LaunchAgent com.jay.simple-tools-runtime-sync runs this every 120 seconds.  Each run:
#   1. fetches origin (60 second cap);
#   2. if origin/main differs from the runtime HEAD AND the worktree has no tracked changes, checks out
#      origin/main detached;
#   3. smoke-tests the new code (`simple-chat --version`); on failure it goes back to the old commit and
#      remembers the bad commit so it is not retried until origin/main moves again.  A test that does not
#      finish in time goes back too, and is tried again next run:  a starved run says nothing about the code.
#      The return to the old commit is written down before it is made, and the next run finishes it if
#      this one could not.
# The Mac listener (com.jay.operator) is retired (owner, Tue, Nov 10; AFC-836):  this sync
# never kickstarts it.  The one listener, on the server, loads new code by its own deploy.
# A dirty runtime worktree is logged and skipped.  It is never reset, cleaned or stashed.
#
# Pause:   touch ~/.simple-tools/runtime-sync.pause   (resume: rm it)
#          or  launchctl bootout gui/$(id -u)/com.jay.simple-tools-runtime-sync
# Log:     ~/apps/logs/simple-tools-runtime-sync.log   (no-op runs are silent)
# Tracked copy: scripts/simple-tools-runtime-sync.sh in AI-Fleet-Coordinator.  The live copy is a regular file
# at ~/apps/simple-tools-runtime-sync.sh, never a symlink into the checkout it updates (a checkout would
# rewrite the script while bash is reading it).
set -u

RUNTIME="${SIMPLE_TOOLS_RUNTIME:-/Users/jay/apps/lanes/_managed/fleet/simple-tools-runtime}"
STATE_DIR="$HOME/.simple-tools"
LOCK_DIR="$STATE_DIR/runtime-sync.lock"
PAUSE_FILE="$STATE_DIR/runtime-sync.pause"
BAD_FILE="$STATE_DIR/runtime-sync.bad-sha"
# "<installed commit> <commit being left>" while a return after the smoke test is still to be made.
ROLLBACK_FILE="$STATE_DIR/runtime-sync.rollback"
LOG="${SIMPLE_TOOLS_RUNTIME_SYNC_LOG:-$HOME/apps/logs/simple-tools-runtime-sync.log}"
GIT_TIMEOUT=60
PLUGIN_RE='^(plugins/simple-chat/|\.claude-plugin/)'

export PATH="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"

log() { printf '%s  %s\n' "$(date '+%Y-%m-%d %I:%M:%S%p')" "$*" >> "$LOG"; }

# git with a hard time cap:  perl's alarm survives exec and kills a hung git.
# Every prompt is closed here as well.  A launchd run has no terminal to answer a prompt
# on, and a prompt that waits holds the whole alarm on every tick.  Git's own prompt is
# only one of them:  an SSH passphrase, an SSH host key and a GCM interaction each ask on
# their own, so the guards live in the wrapper and cover every call.
#
# The credential helper is not cleared here.  A credential helper is how an origin that
# needs one authenticates, and clearing it would make that fetch fail instead of update.
# The helper is cleared in the isolated public-source path instead, where no host
# credential is wanted at all.
#
# The transport is scoped here the way the isolated path scopes it, without giving up the
# credential.  A redirect is refused, so the helper is never asked for a credential for a
# host other than the origin's own, and only the transports an origin actually uses are
# allowed.  The credential stays because the origin needs one;  the redirect guard is
# what keeps it on the origin.
rgit() {
  GIT_TERMINAL_PROMPT=0 GCM_INTERACTIVE=never \
  GIT_SSH_COMMAND='ssh -o BatchMode=yes -o StrictHostKeyChecking=yes' \
  perl -e 'alarm shift; exec @ARGV' "$GIT_TIMEOUT" git -C "$RUNTIME" \
    -c http.followRedirects=false \
    -c protocol.allow=never -c protocol.https.allow=always \
    -c protocol.ssh.allow=always -c protocol.file.allow=always \
    "$@"
}

# Echo a main commit that carries the installed commit's content, or nothing at all.
#
# The runtime checkout is a detached worktree with no local commits, so the question is never
# "is this commit still on main" but "does main carry this content".  The answer has to be about
# main's current content and not about a commit main once carried:  a commit whose content was
# later reverted sits in main's history and is not in main, and a proof that matched it would
# replace the installed state with content main does not have.
#
# So the proof is the content itself:  main must still carry what the installed commit wrote, at
# the paths that commit changed.  The changed paths are read NUL-delimited and passed as one
# quoted argument each, so a filename with a space is one pathspec and not two.
content_on_main() {
  local old="$1" new="$2" base path
  local -a path_args=()
  base="$(rgit rev-parse "${old}^" 2>/dev/null)" || base=""
  [ -n "$base" ] || return 0
  while IFS= read -r -d '' path; do
    path_args+=("$path")
  done < <(rgit diff --name-only -z "$base" "$old" 2>/dev/null)
  [ "${#path_args[@]}" -gt 0 ] || return 0
  if rgit diff --quiet "$old" "$new" -- "${path_args[@]}" 2>/dev/null; then
    printf '%s\n' "$new"
    return 0
  fi
  return 0
}

# Point a fresh bare stage at the objects this host already holds, instead of copying them.
#
# The stage is where the isolated network Git writes what it retrieves, and it needs a place
# to start from so that the retrieval carries the change since the last run and not the
# whole history.  That start used to be a local fetch into the stage, which packs and indexes
# everything reachable from the runtime's origin/main on every run (about 62,000 objects and
# 14 seconds of CPU on a Mac that holds the fleet tools).  With that Mac at a load of 220 on
# December 21, 2026, the job launchd starts received about 1% of a core, so that copy ran
# into its 60-second alarm twice on every run, the stage stayed empty, and the retrieval then
# had to carry the whole history and ran into its own alarm (AFC-1070).  An alternates entry
# costs no measurable CPU:  the stage reads the runtime's objects where they lie, and one ref
# at a commit the runtime already holds is the "have" the retrieval negotiates from.
#
# Only objects are shared this way, and read-only:  the stage keeps its own configuration, and
# the network Git still sees no host Git config, credential, agent, hook or proxy.  A host
# whose runtime offers nothing the stage can read gets no starting point and fetches the
# history once, as a fresh host always did.  1 means the stage could not be pointed at the
# runtime at all;  either way the caller goes on to the retrieval.
seed_public_stage() {
  local stage_repo="$1" stage_home="$2" objects seed sha
  stage_git() {
    env -i HOME="$stage_home" PATH=/usr/bin:/bin:/usr/sbin:/sbin \
      GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null \
      GIT_TERMINAL_PROMPT=0 GCM_INTERACTIVE=never \
      perl -e 'alarm shift; exec @ARGV' 60 /usr/bin/git \
      -c credential.helper= -c http.followRedirects=false \
      -c protocol.allow=never -c protocol.https.allow=always \
      -c core.hooksPath=/dev/null "$@"
  }
  objects="$(rgit rev-parse --path-format=absolute --git-common-dir 2>/dev/null)/objects" || return 1
  [ -d "$objects" ] || return 1
  mkdir -p "$stage_repo/objects/info" || return 1
  printf '%s\n' "$objects" > "$stage_repo/objects/info/alternates" || return 1
  for seed in refs/remotes/origin/main HEAD; do
    sha="$(rgit rev-parse --verify -q "${seed}^{commit}" 2>/dev/null)" || continue
    # A commit the stage cannot read through the alternates entry is no "have" at all.
    stage_git -C "$stage_repo" cat-file -e "${sha}^{commit}" 2>/dev/null || continue
    stage_git -C "$stage_repo" update-ref refs/heads/approved-main "$sha" 2>/dev/null && return 0
  done
  return 0
}

# Retrieve exactly one approved public repository/ref in an isolated bare repo.
# Public-source updater, approved by the owner Nov 18, 2026.  Network Git sees no host
# Git config, credentials, SSH agent, hooks or proxy.  Import is local-only;  the runtime
# origin URL and config are not rewritten or consulted.
fetch_public_runtime() (
  local stage sha
  stage="$(mktemp -d "${TMPDIR:-/tmp}/runtime-public.XXXXXX")" || exit 1
  trap 'rm -rf "$stage"' EXIT
  mkdir "$stage/home" || exit 1
  clean_git() {
    env -i HOME="$stage/home" PATH=/usr/bin:/bin:/usr/sbin:/sbin \
      GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null \
      GIT_TERMINAL_PROMPT=0 GCM_INTERACTIVE=never \
      perl -e 'alarm shift; exec @ARGV' 60 /usr/bin/git \
      -c credential.helper= -c http.followRedirects=false \
      -c protocol.allow=never -c protocol.https.allow=always \
      -c core.hooksPath=/dev/null "$@"
  }
  clean_git init --bare -q "$stage/repo" || exit 1
  # Start the stage from what this host already holds (see seed_public_stage), so the retrieval
  # below carries the change since the last run.  A fresh host has nothing to start from and
  # fetches the history once, as it did before.
  seed_public_stage "$stage/repo" "$stage/home" || true
  clean_git -C "$stage/repo" fetch --no-tags --no-recurse-submodules -q \
    https://github.com/Simple-With-Us/AI-Fleet-Coordinator.git \
    +refs/heads/main:refs/heads/approved-main || exit 1
  sha="$(clean_git -C "$stage/repo" rev-parse --verify refs/heads/approved-main^{commit})" || exit 1
  case "$sha" in *[!0-9a-f]*|'') exit 1;; esac
  [ "${#sha}" -eq 40 ] || exit 1
  # This local object import cannot contact any remote; all submodule recursion
  # is disabled. Explicit allow is scoped to the generated temporary file path.
  env -i HOME="$stage/home" PATH=/usr/bin:/bin:/usr/sbin:/sbin \
    GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_TERMINAL_PROMPT=0 \
    perl -e 'alarm shift; exec @ARGV' 60 /usr/bin/git \
    -c core.hooksPath=/dev/null -c protocol.allow=never -c protocol.file.allow=always \
    -C "$RUNTIME" fetch --no-tags --no-recurse-submodules -q "$stage/repo" \
    +refs/heads/approved-main:refs/remotes/origin/main || exit 1
  [ "$(rgit rev-parse refs/remotes/origin/main)" = "$sha" ]
)

# Copy-installed tools (recall, lane tools, fleet-mode, ...) follow main through scripts/mac-deploy.py:
# every tick it compares each unit's stamp and live files with this checkout and installs what is out
# of date (backup, smoke test, restore on failure).  It runs on every tick, including ticks where main
# did not move, so a failed or missed install is retried.  A failure never blocks the sync.
deploy_tick() {
  [ -f "$RUNTIME/scripts/mac-deploy.py" ] || return 0
  [ -e "$STATE_DIR/mac-deploy.pause" ] && return 0
  # Install only committed bytes: a dirty tracked worktree (SKIP-DIRTY) is never promoted to HEAD.
  local dirty
  dirty="$(rgit status --porcelain --untracked-files=no 2>/dev/null)" || {
    log "MAC-DEPLOY-SKIPPED  cannot read runtime worktree status; copies not checked this tick"
    return 0
  }
  [ -z "$dirty" ] || {
    log "MAC-DEPLOY-SKIPPED  runtime worktree has tracked changes; copies not checked this tick"
    return 0
  }
  if ! perl -e 'alarm 400; exec @ARGV' /opt/homebrew/bin/python3 -I \
      "$RUNTIME/scripts/mac-deploy.py" run --repo "$RUNTIME" >/dev/null 2>>"$LOG"; then
    log "MAC-DEPLOY-FAILED  see ~/.fleet-deploy/deploy.log; the next tick retries"
  fi
}

main() {
  mkdir -p "$(dirname "$LOG")" "$STATE_DIR"
  [ -e "$PAUSE_FILE" ] && exit 0

  # Explicit operator approval is required before enabling this fixed public-source mode, and
  # the mode is not a fallback when caller-authenticated simple-git refuses.  Until the approval
  # file exists the job stays on the transport it used before, so a host without the file keeps
  # updating instead of standing still behind main with nothing but a log line.
  local retrieval="public-source"
  if [ ! -f "$STATE_DIR/runtime-public-source.approved" ]; then
    retrieval="origin"
    log "PUBLIC-SOURCE-NOT-APPROVED  using the prior origin transport until the operator approves it"
  fi

  # One run at a time.  A lock older than 10 minutes belongs to a dead run.
  if ! mkdir "$LOCK_DIR" 2>/dev/null; then
    if [ -n "$(find "$LOCK_DIR" -maxdepth 0 -mmin +10 2>/dev/null)" ]; then
      log "STALE-LOCK  removing a lock older than 10 minutes"
      rmdir "$LOCK_DIR" 2>/dev/null || rm -rf "$LOCK_DIR"
      mkdir "$LOCK_DIR" 2>/dev/null || exit 0
    else
      exit 0
    fi
  fi
  trap 'rmdir "$LOCK_DIR" 2>/dev/null' EXIT

  # A revision the smoke test did not clear goes back to the installed one, and that return is
  # written down before it is attempted and struck out once it has happened (see the smoke test
  # below).  A starved run can fail to finish it, and the runtime then sits on a revision nobody
  # verified that would read as installed, because its HEAD already equals origin/main.  So the
  # return is finished here, first:  right after the lock is taken, before anything reads the
  # runtime or runs a script from it (the repair tick, the GitOps check and the Coolify sync
  # below all start files in the checkout).  A return that still cannot be made is a failure the
  # fleet doctor must see on every run.
  local pending return_to leaving installed
  pending="$(cat "$ROLLBACK_FILE" 2>/dev/null)" || pending=""
  if [ -n "$pending" ]; then
    return_to="${pending%% *}"
    leaving="${pending#* }"
    case "$return_to$leaving" in *[!0-9a-f]*) return_to="";; esac
    installed="$(rgit rev-parse HEAD 2>/dev/null)" || installed=""
    if [ "${#return_to}" = 40 ] && [ "${#leaving}" = 40 ] && [ "$installed" = "$leaving" ]; then
      if ! rgit checkout -q --detach "$return_to"; then
        log "ROLLBACK-FAILED  the runtime is still on ${leaving:0:7}, which the smoke test did not clear; could not return to ${return_to:0:7}"
        exit 1
      fi
      log "ROLLED-BACK  ${leaving:0:7} -> ${return_to:0:7}  (a return an earlier run could not finish)"
    fi
    rm -f "$ROLLBACK_FILE"
  fi

  # Unlettered-repair tick:  replay the start of this Mac's chats still showing "??: " - an app-driven
  # chat's hook never runs, so only a scheduled tick reaches it.  platform-letter's own stamp throttles the
  # pass to hourly;  a failure here never blocks the sync, and the 30s alarm keeps even a stalled tick well
  # under the sync's 120s cadence (the pass itself starts no new replay after REPAIR_PASS_SECONDS).  stdout is
  # dropped;  stderr reaches the launchd log.
  if [ -x "$HOME/.local/bin/platform-letter" ]; then
    perl -e 'alarm 30; exec @ARGV' "$HOME/.local/bin/platform-letter" repair --location mac >/dev/null || true
  fi

  # Mac GitOps G7 (AFC-375): optional check-only drift report against deploy/mac/manifest.toml.
  # Never loads or unloads LaunchAgents; apply is only via mac_gitops reconcile --apply by hand.
  if [ -e "$STATE_DIR/mac-gitops-check.enabled" ]; then
    if [ -f "$RUNTIME/deploy/mac/manifest.toml" ] && [ -f "$RUNTIME/scripts/mac-gitops-reconcile.py" ]; then
      if ! perl -e 'alarm 60; exec @ARGV' /opt/homebrew/bin/python3 -I \
          "$RUNTIME/scripts/mac-gitops-reconcile.py" \
          --manifest "$RUNTIME/deploy/mac/manifest.toml" \
          --repo-root "$RUNTIME" \
          --skip-excluded-report >/dev/null 2>&1; then
        log "MAC-GITOPS-DRIFT  deploy/mac/manifest.toml differs from this Mac; run mac_gitops reconcile (check-only) for detail"
      fi
    fi
  fi

  # Code-only Coolify CLI sync uses this same tick, lock and pause.  Run before the
  # local fetch/no-change exits so failed sends retry and a changed Mac revision
  # reaches Coolify on the next tick.  Updates never register wrappers or MCP.
  if [ -e "$STATE_DIR/coolify-cli-sync.enabled" ]; then
    if [ ! -f "$RUNTIME/scripts/fleet-cli-sync.py" ]; then
      log "COOLIFY-CLI-SYNC-MISSING  published pusher is not available yet; will retry next run"
    elif ! perl -e 'alarm 95; exec @ARGV' /opt/homebrew/bin/python3 \
        "$RUNTIME/scripts/fleet-cli-sync.py" --source-repo "$RUNTIME" >/dev/null 2>&1; then
      log "COOLIFY-CLI-SYNC-FAILED  code push did not complete; will retry next run"
    fi
  fi

  if ! git -C "$RUNTIME" rev-parse --git-dir >/dev/null 2>&1; then
    log "ERROR  $RUNTIME is not a git worktree"
    exit 1
  fi

  if [ "$retrieval" = "origin" ]; then
    # The transport this job used before:  the runtime checkout's own origin.  rgit closes
    # every interactive path git and ssh can take, because a launchd run has no terminal to
    # answer a prompt on and a stalled run holds the whole alarm on every tick.
    if ! rgit fetch -q origin; then
      log "FETCH-FAILED  git fetch origin did not finish; will retry next run"
      exit 0
    fi
  elif ! fetch_public_runtime; then
    log "FETCH-FAILED  fixed public-source retrieval failed; no credential fallback"
    exit 0
  fi

  local old new
  old="$(rgit rev-parse HEAD 2>/dev/null)" || { log "ERROR  cannot read HEAD"; exit 1; }
  new="$(rgit rev-parse origin/main 2>/dev/null)" || { log "ERROR  cannot read origin/main"; exit 1; }
  if [ "$old" = "$new" ]; then
    deploy_tick
    exit 0
  fi

  if [ "$new" = "$(cat "$BAD_FILE" 2>/dev/null)" ]; then
    deploy_tick
    exit 0   # already tried, failed the smoke test and rolled back; wait for origin/main to move
  fi

  # Tracked changes only:  __pycache__ and other untracked files are expected here.
  local tracked_status
  tracked_status="$(rgit status --porcelain --untracked-files=no 2>/dev/null)" || {
    log "STATUS-FAILED  cannot establish tracked cleanliness; left untouched"
    exit 1
  }
  if [ -n "$tracked_status" ]; then
    log "SKIP-DIRTY  runtime worktree has tracked changes; not moving ${old:0:7} -> ${new:0:7} (left untouched)"
    exit 0
  fi

  if ! rgit merge-base --is-ancestor "$old" "$new"; then
    # The ancestor test is about shas, and a branch pushed through the relay is replayed into a
    # parallel chain of commits that hold the same content and carry new shas.  The commit the
    # runtime holds can therefore be the twin of a commit main already carries and still fail
    # that test, which is what left this Mac's runtime stuck on a commit whose content was on
    # main.  The checkout is a clean detached worktree, so the only thing worth protecting is
    # content main never got:  ask that with a content proof instead of a sha test.
    local twin
    twin="$(content_on_main "$old" "$new")" || twin=""
    if [ -n "$twin" ]; then
      log "CONTENT-ON-MAIN  ${old:0:7} is already on main as ${twin:0:7}; advancing to ${new:0:7}"
    else
      log "NON-FAST-FORWARD  main is not a descendant of the installed commit and does not carry its content; left untouched"
      exit 1
    fi
  fi
  local changed
  changed="$(rgit diff --name-only "$old" "$new" 2>/dev/null)" || {
    log "DIFF-FAILED  cannot establish changed paths; left untouched"
    exit 1
  }

  # Checkout the validated object, never a mutable remote-tracking name.
  if ! rgit checkout -q --detach "$new"; then
    log "CHECKOUT-FAILED  ${old:0:7} -> ${new:0:7}; left as it was"
    exit 1
  fi

  # Smoke test the new code before any restart can take the listener down with it.  A run that
  # did not finish (its alarm, 142) says nothing about the code:  on a busy Mac the job launchd
  # starts can receive about 1% of a core, and there even `--version` can outlast the minute.
  # That revision is tried again on the next run;  only a run that finished and failed is
  # remembered as bad.
  perl -e 'alarm 60; exec @ARGV' /opt/homebrew/bin/python3 "$RUNTIME/scripts/simple-chat" --version >/dev/null 2>&1
  local smoke=$?
  if [ "$smoke" -ne 0 ]; then
    if [ "$smoke" -ne 142 ]; then
      printf '%s\n' "$new" > "$BAD_FILE"
    fi
    # The return is written down first, so the next run finishes it if this one cannot (see the
    # top of this function).  A return that fails here leaves the runtime on a revision nobody
    # verified, which is a failure of the run whatever the smoke test's own result was.
    printf '%s %s\n' "$old" "$new" > "$ROLLBACK_FILE"
    if ! rgit checkout -q --detach "$old"; then
      log "ROLLBACK-FAILED  could not return from ${new:0:7} to ${old:0:7}; the runtime is on a revision the smoke test did not clear, and the next run finishes the return"
      exit 1
    fi
    rm -f "$ROLLBACK_FILE"
    if [ "$smoke" -eq 142 ]; then
      log "SMOKE-TIMEOUT  simple-chat --version did not finish in 60 seconds at ${new:0:7}; rolled back to ${old:0:7} and will try it again next run"
      exit 0
    fi
    log "SMOKE-FAILED  simple-chat --version failed at ${new:0:7}; rolled back to ${old:0:7} and will not retry it"
    exit 1
  fi
  rm -f "$BAD_FILE"

  log "UPDATED  ${old:0:7} -> ${new:0:7}  ($(printf '%s\n' "$changed" | grep -c .) files)"

  if printf '%s\n' "$changed" | grep -Eq "$PLUGIN_RE"; then
    log "PLUGIN-CHANGED  the Claude plugin source moved; refresh with: claude plugin marketplace update afc"
  fi

  deploy_tick

}

main "$@"
exit $?
