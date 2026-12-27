#!/usr/bin/env bash
# onboard-new-app.sh — join a GitHub repo to the fleet.
#
# Mechanical half of docs/ONBOARDING-NEW-APP.md. Does not touch Infisical,
# Coolify, ASC, or any secret value.  Infisical's only environment is prod:  the closing
# checklist reminds the owner to delete a new project's dev and staging at creation.
#
# Usage:
#   ./scripts/onboard-new-app.sh --repo DealDex --acronym DD \
#       --code-dir DealDex --worktree-prefix dealdex
#   ./scripts/onboard-new-app.sh --provision-only --repo DealDex [--dry-run]
#
# No effort log is created:  the effort logs are archived and Linear is the tracker, so a new
# app gets a Linear team keyed by its acronym (a Jay-only step, printed at the end).
#
# Safe to re-run: skips existing clone / JSON row.  Creates no lane and no
# folder under ~/Code other than the integration tree; make a lane per task with
# ~/apps/lane new (docs/protocols/lane-map.md).

set -euo pipefail

REPO=""
ACRONYM=""
CODE_DIR=""
WORKTREE_PREFIX=""
VISIBILITY="private"
DESCRIPTION=""
OWNER="${FLEET_OWNER:-Simple-With-Us}"
CODE_ROOT="${CODE_ROOT:-$HOME/Code}"
APPS_ROOT="${APPS_ROOT:-$HOME/apps}"
DRY_RUN=0
CREATE_REPO=0
PROVISION_ONLY=0

here="$(cd "$(dirname "$0")/.." && pwd)"

usage() {
  sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
  exit "${1:-0}"
}

while [ $# -gt 0 ]; do
  case "$1" in
    --repo) REPO="${2:-}"; shift 2 ;;
    --acronym) ACRONYM="${2:-}"; shift 2 ;;
    --code-dir) CODE_DIR="${2:-}"; shift 2 ;;
    --worktree-prefix) WORKTREE_PREFIX="${2:-}"; shift 2 ;;
    --board)
      # Accepted so older command lines keep working.  The effort logs are archived, so a live
      # board file is no longer created and the registry row carries no liveBoard.
      echo "note: --board is ignored; the effort logs are archived and Linear is the tracker" >&2
      shift 2 ;;
    --slack-repo)
      # Accepted so older command lines keep working.  The registry no longer has a
      # separate chat name for an app:  status blocks write `repo:` with the GitHub
      # repo name and topics use the acronym.
      echo "note: --slack-repo is ignored; Slack is retired and the registry has no chat repo name" >&2
      shift 2 ;;
    --visibility) VISIBILITY="${2:-}"; shift 2 ;;
    --description) DESCRIPTION="${2:-}"; shift 2 ;;
    --owner) OWNER="${2:-}"; shift 2 ;;
    --create-repo) CREATE_REPO=1; shift ;;
    --provision-only) PROVISION_ONLY=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage 0 ;;
    *) echo "unknown arg: $1" >&2; usage 1 ;;
  esac
done

if [ "$PROVISION_ONLY" -eq 1 ]; then
  # Seed an existing GitHub repo only. Keep Git on PATH so the host guard still
  # owns authorization for placing an integration tree under Code.
  if [[ ! "$OWNER" =~ ^[A-Za-z0-9][A-Za-z0-9-]*$ || ! "$REPO" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]*$ || "$REPO" == *.git ]]; then
    echo 'provision-only: expected a GitHub owner and repository name' >&2
    exit 2
  fi
  if [[ "$CREATE_REPO" != 0 || -n "$ACRONYM$CODE_DIR$WORKTREE_PREFIX$DESCRIPTION" || "$VISIBILITY" != private ]]; then
    echo 'provision-only: repo creation and registration options are not allowed' >&2
    exit 2
  fi
  if ! root="$(cd -- "${FLEET_CODE_ROOT:-$CODE_ROOT}" && pwd -P)"; then
    echo 'provision-only: the Code root must already exist' >&2
    exit 2
  fi
  if ! registered="$(python3 -I -B - "$here/scripts" "$OWNER/$REPO" <<'PYREG'
import re
import sys
sys.path.insert(0, sys.argv[1])
from fleet_lanes.layout import _loose, default_registry_path, load_registry

requested = sys.argv[2].casefold()
registry_path = default_registry_path().absolute()
try:
    registry = load_registry(registry_path, include_extras=False)
except (OSError, ValueError) as exc:
    sys.exit(f"provision-only: could not read fleet app registry {registry_path}: {exc}")
matches = [app for app in registry.apps if app.owner_repo.casefold() == requested]
if len(matches) != 1:
    sys.exit(f"provision-only: expected one registered fleet app for the requested repository in {registry_path}")
app = matches[0]
code_dir = app.integration_dir_name
if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", code_dir):
    sys.exit("provision-only: registered Code directory must be a safe single folder name")
if sum(_loose(other.integration_dir_name) == _loose(code_dir) for other in registry.apps) != 1:
    sys.exit(f"provision-only: registered Code directory is shared by multiple apps in {registry_path}")
print(app.owner_repo, code_dir, sep="\t")
PYREG
  )"; then
    exit 2
  fi
  IFS=$'\t' read -r registered_repo registered_dir <<< "$registered"
  destination="$root/$registered_dir"
  origin="https://github.com/$registered_repo.git"
  lower_ascii() { LC_ALL=C tr '[:upper:]' '[:lower:]'; }
  if [[ -L "$destination" ]]; then
    printf 'provision-only: refusing symbolic link: %s\n' "$destination" >&2
    exit 2
  fi
  occupied=0
  if [[ -e "$destination" ]]; then
    if [[ ! -d "$destination" ]]; then
      occupied=1
    else
      contents="$(ls -A -- "$destination")"
      [[ -z "$contents" ]] || occupied=1
    fi
  fi
  if [ "$occupied" -eq 1 ]; then
    if [[ -d "$destination/.git" && ! -L "$destination/.git" ]] &&
       [[ "$(git -C "$destination" rev-parse --show-toplevel)" == "$destination" ]] &&
       [[ "$(git -C "$destination" config --local --get remote.origin.url | lower_ascii)" == "$(printf %s "$origin" | lower_ascii)" ]] &&
       [[ "$(git -C "$destination" symbolic-ref -q HEAD)" == refs/heads/main ]] &&
       [[ "$(git -C "$destination" config --local --get branch.main.remote)" == origin ]] &&
       [[ "$(git -C "$destination" config --local --get branch.main.merge)" == refs/heads/main ]]; then
      printf 'Integration checkout already present; left unchanged: %s\n' "$destination"
      exit 0
    fi
    printf 'provision-only: refusing to touch existing entry: %s\n' "$destination" >&2
    exit 2
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    printf 'DRY: seed %s from %s (main)\n' "$destination" "$origin"
    exit 0
  fi
  git clone --origin origin --branch main --single-branch --no-recurse-submodules -- "$origin" "$destination"
  exit 0
fi

if [ -z "$REPO" ] || [ -z "$ACRONYM" ]; then
  echo "required: --repo and --acronym" >&2
  usage 1
fi
CODE_DIR="${CODE_DIR:-$REPO}"
WORKTREE_PREFIX="${WORKTREE_PREFIX:-$(echo "$REPO" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9' | cut -c1-16)}"

CODE_PATH="$CODE_ROOT/$CODE_DIR"
TODAY="$(date '+%Y-%m-%d')"

run() {
  if [ "$DRY_RUN" -eq 1 ]; then
    printf 'DRY:'; printf ' %q' "$@"; printf '\n'
  else
    "$@"
  fi
}

echo "== fleet onboard: $OWNER/$REPO  acronym=$ACRONYM  code=$CODE_PATH"

# --- GitHub repo ---
# The relay verb is idempotent: an existing repo comes back already_exists.
# gh is the fallback only when the relay bearer is unset. A configured relay
# that fails stops here and does not fall through to gh.
if [[ "$VISIBILITY" != "private" && "$VISIBILITY" != "public" ]]; then
  echo "visibility must be private or public" >&2
  exit 1
fi
if [[ -n "${SIMPLE_TOOLS_BEARER:-}" ]]; then
  if [ "$CREATE_REPO" -eq 1 ]; then
    echo "creating GitHub repo $OWNER/$REPO ($VISIBILITY) through git-relay"
    payload="$(python3 - "$OWNER" "$REPO" "$VISIBILITY" "$DESCRIPTION" <<'PY'
import json, sys
owner, name, visibility, description = sys.argv[1:5]
body = {
    "repo": f"{owner}/{name}",
    "visibility": visibility,
    "license_template": "apache-2.0",
}
if description:
    body["description"] = description
print(json.dumps(body, separators=(",", ":")))
PY
)"
    run "$here/scripts/simple-git" call gr_create_repo --args-json "$payload"
  else
    echo "SIMPLE_TOOLS_BEARER is set; not calling gh. Pass --create-repo to create through the relay."
  fi
else
  echo "onboard-new-app: SIMPLE_TOOLS_BEARER is unset, so GitHub repo checks fall back to gh" >&2
  if ! gh repo view "$OWNER/$REPO" >/dev/null 2>&1; then
    if [ "$CREATE_REPO" -eq 1 ]; then
      echo "creating GitHub repo $OWNER/$REPO ($VISIBILITY) with default Apache-2.0 license"
      run gh repo create "$OWNER/$REPO" "--$VISIBILITY" \
        --license "apache-2.0" \
        ${DESCRIPTION:+--description "$DESCRIPTION"}
    else
      echo "GitHub repo $OWNER/$REPO not found. Pass --create-repo or create it first." >&2
      exit 1
    fi
  else
    echo "GitHub repo $OWNER/$REPO exists"
  fi
fi

# Default-branch ruleset (user accounts have no org-wide future-repo rules).
# PR + conversation resolution + no force-push.  Do not require `verify` until
# Phase 3 lands CI — a missing required check blocks every merge.
echo "applying default-main-protection ruleset"
run python3 "$here/scripts/apply-github-ruleset.py" --repo "$OWNER/$REPO" --kind product

# --- clone integration tree ---
if [ -d "$CODE_PATH/.git" ]; then
  echo "integration tree already a git repo: $CODE_PATH"
elif [ -d "$CODE_PATH" ] && [ -n "$(ls -A "$CODE_PATH" 2>/dev/null || true)" ]; then
  echo "ERROR: $CODE_PATH exists, is not a git repo, and is not empty." >&2
  echo "Move or commit that work before onboarding." >&2
  exit 1
else
  echo "cloning into $CODE_PATH"
  run mkdir -p "$CODE_ROOT"
  run git clone "https://github.com/$OWNER/$REPO.git" "$CODE_PATH"
fi

# Ensure default Apache-2.0 LICENSE exists (except Fleet-OPS)
if [ ! -f "$CODE_PATH/LICENSE" ] && [ "$REPO" != "Fleet-OPS" ]; then
  echo "copying canonical Apache-2.0 LICENSE to $CODE_PATH"
  run cp "$here/LICENSE" "$CODE_PATH/LICENSE"
fi

# --- fleet-apps.json row ---
if [ "$DRY_RUN" -eq 0 ]; then
  python3 - "$here/fleet-apps.json" "$REPO" "$ACRONYM" "$CODE_DIR" "$WORKTREE_PREFIX" <<'PY'
import json, sys
from pathlib import Path
path = Path(sys.argv[1])
repo, acronym, code_dir, prefix = sys.argv[2:6]
data = json.loads(path.read_text())
if any(a.get("repo") == repo for a in data.get("apps", [])):
    print(f"fleet-apps.json already has {repo}")
    raise SystemExit(0)
data.setdefault("apps", []).append({
    "repo": repo,
    "acronym": acronym,
    "displayName": repo,
    "codeDir": code_dir,
    "worktreePrefix": prefix,
    "badgeClass": "repo-" + acronym.lower(),
    "digestColor": "#64748b",
    "hasAppIcon": False,
    "kind": "product",
})
path.write_text(json.dumps(data, indent=2) + "\n")
print(f"appended {repo} to fleet-apps.json")
PY
else
  echo "DRY: would append $REPO to fleet-apps.json"
fi

echo
echo "Next (this script does not finish these):"
echo "  1. Make a lane for the onboarding PR (this script creates none; $CODE_PATH stays on main)."
echo "     The new registry row is only in this checkout until it merges and 'install_tools apply tools'"
echo "     refreshes ~/apps/lane-tools, so the first lane comes from here:"
echo "       cd $here/scripts && AGENT_SEAT=<TAG> FLEET_APPS_JSON=$here/fleet-apps.json \\"
echo "         python3 -m fleet_lanes.lane new $REPO fleet-onboard"
echo "     Afterwards: AGENT_SEAT=<TAG> ~/apps/lane new $REPO <slug>  (lands in ~/apps/lanes/$CODE_DIR/)."
echo "     In that lane add AGENTS.md and CI (copy from DealDex or Usage-Monitor; see"
echo "     docs/ONBOARDING-NEW-APP.md Phase 3).  There is no docs/EFFORT-LOG.md and no effort-issues-sync."
echo "     After CI job \`verify\` exists: python3 $here/scripts/apply-github-ruleset.py --repo $OWNER/$REPO --kind product --checks verify"
echo "  2. Patch registries listed in docs/ONBOARDING-NEW-APP.md Phase 4.  FLEET-PROTOCOL.md is not patched by hand:"
echo "     it is being generated from Fleet-OPS handbook/, so its app rows are a pull request there"
echo "     (handbook/appendix/reference-tables.md), and neither copy of FLEET-PROTOCOL.md is edited directly."
echo "  3. python3 $here/scripts/check-fleet-registry.py"
echo "  4. PR the app + this coordinator repo.  Claim the Linear issue (board claim) and close out in Zulip:  topic \"$ACRONYM-<n> <subject>\""
echo "     in #Work-In-Progress, posted with 'simple-chat post' (docs/protocols/zulip-fleet-guide.md)."
echo "     If the app's PR numbers should link in Zulip, ask Jay about a linkifier for it: the guide's"
echo "     Current Linkifiers table lists the acronyms that have one, and an unlisted \`$ACRONYM#n\` falls through"
echo "     to the generic repo pattern.  Never change a linkifier without Jay's OK."
echo "  5. Linear (Jay only):  create a public team with key $ACRONYM in the Simple With Us workspace, with the standard"
echo "     states and label groups (docs/protocols/linear-migration.md section 3).  Until it exists, \`board file --app $REPO\`"
echo "     files to AFC with an app:$REPO label."
echo "  6. Owner dashboards (Infisical / Coolify / ASC) stay on the checklist."
echo "     Infisical: prod is the only environment.  Right after the owner creates the app's project,"
echo "     delete its default dev and staging environments (this script calls no Infisical API and deletes nothing)."
echo "     Never set INFISICAL_ENV / INFISICAL_ENVIRONMENT to anything but prod;"
echo "     python3 $here/scripts/check-infisical-env.py checks a repo for that."
