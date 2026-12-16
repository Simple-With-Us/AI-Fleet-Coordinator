"""Dormant existing-installer entry for a single approved freshness transition."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

# Both values require a separate reviewed enabling change. A caller, environment
# variable, local file or command-line flag cannot supply them.
APPROVED_BASELINE_DIGEST = None
APPROVED_CUTOVER_DIGEST = None
HERE = Path(__file__).resolve().parent


def refusal(message):
    raise RuntimeError(message)


def git(repo, *args):
    command = [
        "/usr/bin/git",
        "--no-replace-objects",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "protocol.allow=never",
        "-C",
        str(repo),
        *args,
    ]
    env = {
        "PATH": "/usr/bin:/bin",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
    }
    result = subprocess.run(command, env=env, capture_output=True, timeout=12)
    if result.returncode or len(result.stdout) > 1024 * 1024:
        refusal("managed main source could not be verified locally")
    return result.stdout


def load_writer(repo):
    spec = importlib.util.spec_from_file_location(
        "freshness_existing_writer", repo / "scripts/fleet-cli-release.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.atomic_write


def read_private(pub, path, expected):
    data, mode = pub.read_regular(path)
    if mode != 0o600 or len(data) > 64 * 1024 or pub.sha(data) != expected:
        refusal("independently approved private admission record does not match")
    return data


def main(argv):
    if APPROVED_BASELINE_DIGEST is None or APPROVED_CUTOVER_DIGEST is None:
        refusal("production freshness publication is disabled in source")
    if len(argv) != 1 or argv[0] not in ("publish", "verify", "recover", "rollback"):
        refusal("exactly one qualified action is required")
    if sys.platform != "darwin" or sys.version_info < (3, 11):
        refusal("approved Darwin Python runtime required")
    home = Path.home().resolve(strict=True)
    repo = HERE.parents[1]
    canonical_repo = home / "apps/lanes/_managed/fleet/simple-tools-runtime"
    if repo != canonical_repo or repo.resolve(strict=True) != canonical_repo:
        refusal("only the existing managed Mac runtime lane can publish")
    head = git(repo, "rev-parse", "HEAD").decode().strip()
    canonical_origins = {
        b"https://github.com/Simple-With-Us/AI-Fleet-Coordinator.git",
        b"git@github.com:Simple-With-Us/AI-Fleet-Coordinator.git",
    }
    if git(repo, "config", "--get-all", "remote.origin.url").strip() not in canonical_origins:
        refusal("managed origin is not the approved repository")
    if head != git(repo, "rev-parse", "refs/remotes/origin/main").decode().strip():
        refusal("managed checkout is not at verified origin/main")
    if git(repo, "status", "--porcelain", "--untracked-files=no"):
        refusal("managed checkout has tracked drift")
    sys.path.insert(0, str(HERE))
    import freshness_installer_wiring as wiring
    import freshness_publication as pub

    state = home / ".fleet-deploy"
    s = state.lstat()
    if (
        not stat.S_ISDIR(s.st_mode)
        or state.resolve() != state
        or s.st_uid != os.getuid()
        or stat.S_IMODE(s.st_mode) != 0o700
    ):
        refusal("unqualified existing deploy state directory")
    raw_cutover = read_private(
        pub, state / "ios-testflight-freshness-cutover.json", APPROVED_CUTOVER_DIGEST
    )
    cutover = json.loads(raw_cutover)
    if set(cutover) != {
        "schema",
        "baseline_sha256",
        "legacy_writers_retired",
        "single_publisher",
        "custodian_authority_ref",
        "writer_inventory_sha256",
        "effective_inputs_sha256",
        "build_window",
    }:
        refusal("cutover attestation schema mismatch")
    if (
        pub.encode(cutover) != raw_cutover
        or cutover["schema"] != 1
        or cutover["baseline_sha256"] != APPROVED_BASELINE_DIGEST
        or cutover["legacy_writers_retired"] is not True
        or not all(
            re.fullmatch(r"[0-9a-f]{64}", cutover[k])
            for k in ("writer_inventory_sha256", "effective_inputs_sha256")
        )
        or not isinstance(cutover["custodian_authority_ref"], str)
        or not cutover["custodian_authority_ref"]
        or cutover["single_publisher"] != "com.jay.simple-tools-runtime-sync"
    ):
        refusal("writer cutover has not been independently approved")
    target = home / "apps/ios-fleet"
    if os.environ.get("IOS_FLEET_DIR") not in (None, str(target)):
        refusal("unexpected target directory override")
    manifest = read_private(
        pub, state / "ios-testflight-freshness-before.json", APPROVED_BASELINE_DIGEST
    )
    source = json.loads(manifest)["source_commit"]
    if not re.fullmatch(r"[0-9a-f]{40}", source):
        refusal("invalid source commit")
    git(repo, "merge-base", "--is-ancestor", source, head)
    sources = {
        name: git(repo, "show", source + ":scripts/ios-fleet/" + name)
        for name in (pub.ENTRY, pub.ADAPTER)
    }
    plan = wiring.reviewed_plan(
        manifest, APPROVED_BASELINE_DIGEST, sources, bind_runtime_receipt=True
    )
    action = "recover" if argv[0] == "verify" else argv[0]

    def verify_extra_input():
        script = target / "build-window.sh"
        want = cutover["build_window"]
        if want is None:
            if os.path.lexists(script):
                refusal("build-window input appeared after qualification")
        elif pub.pin(script) != tuple(want):
            refusal("build-window input drifted after qualification")

    result = pub.publication(
        target, plan, load_writer(repo), action, validate_inputs=verify_extra_input
    )
    if argv[0] in ("publish", "verify") and result["state"] != "verified-files":
        refusal("publisher's own readback did not verify candidate bytes")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        print(
            str(exc) if type(exc) is RuntimeError else "qualified freshness publication refused",
            file=sys.stderr,
        )
        sys.exit(2)
