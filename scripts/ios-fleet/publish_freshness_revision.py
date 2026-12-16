"""Qualified existing-installer entry for the freshness lane.

The four original actions run one approved pinned transition.  `follow`
generalizes it:  promote only an exact verified origin/main candidate whose
history contains the chain head, only while the installed tree matches the
chain head byte-for-byte.  Approval authority for each revision is main's
branch protection; the chain of custody is rooted at the pinned cutover.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

# The pinned first transition.  A caller, environment variable, local file or
# command-line flag cannot supply these values.
APPROVED_BASELINE_DIGEST = "0a4b0a9c8bc793d9d04e005c0149c8bc2c4cec30db6c8f928ae130540f40b0b4"
APPROVED_CUTOVER_DIGEST = "35f766fb18ee4108018055524d53743a54b5fa30d4fe3792b447a33bacae01d6"
# The seed of the promotion chain, independently approved in the same review as
# the follow action.  The seed is the cutover's verified post-state.
CHAIN_SEED_DIGEST = "12fbcb5023ef669092d5a1b5f293c9c7df90bc6eb426fc033ccf92e52aa6baf2"
# The monitor's launchd interval (every even hour at :20) and the layer-2
# window: two consecutive natural runs without a parseable report.
MONITOR_INTERVAL_S = 2 * 3600
AUTO_ROLLBACK_GRACE_S = 600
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


def is_ancestor(repo, old, new):
    command = [
        "/usr/bin/git",
        "--no-replace-objects",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "protocol.allow=never",
        "-C",
        str(repo),
        "merge-base",
        "--is-ancestor",
        old,
        new,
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
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    refusal("managed main source could not be verified locally")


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


def checked_lane():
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
    return home, repo, head, pub, state


def checked_cutover(pub, state):
    raw_cutover = read_private(
        pub, state / "ios-testflight-freshness-cutover.json", APPROVED_CUTOVER_DIGEST
    )
    cutover = json.loads(raw_cutover)
    if set(cutover) != {
        "schema",
        "baseline_sha256",
        "legacy_writers_retired",
        "single_publisher",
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
        or cutover["single_publisher"] != "com.jay.simple-tools-runtime-sync"
    ):
        refusal("writer cutover has not been independently approved")
    return cutover


def build_window_guard(pub, cutover, target):
    def verify_extra_input():
        script = target / "build-window.sh"
        want = cutover["build_window"]
        if want is None:
            if os.path.lexists(script):
                refusal("build-window input appeared after qualification")
        elif pub.pin(script) != tuple(want):
            refusal("build-window input drifted after qualification")

    return verify_extra_input


def parseable_report_mtime(pub, report):
    try:
        data, _ = pub.read_regular(report)
        parsed = json.loads(data)
        if type(parsed) is not dict or parsed.get("schemaVersion") != 1:
            return None
        return int(report.lstat().st_mtime)
    except (OSError, ValueError, pub.Refused):
        return None


def layer2_failed_startup(pub, home, head, now):
    """Objective startup failure only:  the pre-promotion entry emitted a
    parseable report, the promotion is older than two natural runs plus grace,
    and no parseable report has appeared since the promotion."""
    if head["prior_report_mtime"] is None:
        return False
    if now <= head["promoted_at"] + 2 * MONITOR_INTERVAL_S + AUTO_ROLLBACK_GRACE_S:
        return False
    report = home / ".cache/ios-fleet/freshness-last.json"
    try:
        data, _ = pub.read_regular(report)
        parsed = json.loads(data)
        mtime = int(report.lstat().st_mtime)
        if (
            type(parsed) is dict
            and parsed.get("schemaVersion") == 1
            and mtime > head["promoted_at"]
        ):
            return False
    except (OSError, ValueError, pub.Refused):
        pass
    return True


def follow(home, repo, head, pub, state, cutover):
    if CHAIN_SEED_DIGEST is None:
        refusal("continuous promotion is disabled in source")
    target = home / "apps/ios-fleet"
    if os.environ.get("IOS_FLEET_DIR") not in (None, str(target)):
        refusal("unexpected target directory override")
    chain_path = state / "ios-testflight-freshness-chain.json"
    data, mode = pub.read_regular(chain_path)
    if mode != 0o600 or len(data) > 64 * 1024:
        refusal("promotion chain is not a restricted private record")
    entries = pub.chain_entries(data)
    if pub.sha(pub.encode({"schema": 1, "entries": entries[:1]})) != CHAIN_SEED_DIGEST:
        refusal("promotion chain is not rooted at the approved seed")
    chain_head = entries[-1]
    if not is_ancestor(repo, chain_head["source_commit"], head):
        refusal(
            "promotion chain head is not in the history of verified origin/main; "
            "a rewrite requires a reviewed reconciliation"
        )
    for name, expected in chain_head["installed"].items():
        if pub.pin(target / name) != tuple(expected):
            refusal("installed tree drifted from the promotion chain head")
    sibling = target / f"testflight_github_service.{chain_head['adapter_sha256']}.mjs"
    if pub.pin(sibling) != (
        chain_head["adapter_sha256"],
        chain_head["installed"]["testflight_github_service.mjs"][1],
    ):
        refusal("staged adapter for the chain head is missing or drifted")
    now = int(time.time())
    if layer2_failed_startup(pub, home, chain_head, now):
        if len(entries) < 2:
            refusal(
                "chain head failed to report after promotion and there is no earlier "
                "chain state to restore; parked for review"
            )
        return rollback_to(home, repo, head, pub, state, cutover, entries, "startup-report-missing")
    sources = {
        name: git(repo, "show", f"{head}:scripts/ios-fleet/{name}")
        for name in (pub.ENTRY, pub.ADAPTER)
    }
    upstream = {name: pub.sha(data) for name, data in sources.items()}
    if upstream == chain_head["upstream"]:
        return {"state": "unchanged", "publication_revision": chain_head["publication_revision"]}
    import freshness_installer_wiring as wiring

    before = chain_head["installed"]
    manifest = pub.encode(
        {
            "schema": 1,
            "source_commit": head,
            "installed_baseline": before,
            "source_hashes": upstream,
        }
    )
    plan = wiring.reviewed_plan(manifest, pub.sha(manifest), sources, bind_runtime_receipt=True)
    prior_report = parseable_report_mtime(pub, home / ".cache/ios-fleet/freshness-last.json")
    result = pub.publication(
        target,
        plan,
        load_writer(repo),
        "publish",
        validate_inputs=build_window_guard(pub, cutover, target),
    )
    if result["state"] != "verified-files":
        refusal("publisher's own readback did not verify candidate bytes")
    receipt = pub.encode(result)
    entry = {
        "kind": "promotion",
        "source_commit": head,
        "entry_sha256": result["entry_sha256"],
        "adapter_sha256": result["adapter_sha256"],
        "publication_revision": result["publication_revision"],
        "receipt_sha256": pub.sha(receipt),
        "promoted_at": now,
        "prior_report_mtime": prior_report,
        "installed": {
            **{k: before[k] for k in pub.KEEP},
            pub.ENTRY: [result["entry_sha256"], before[pub.ENTRY][1]],
        },
        "upstream": upstream,
    }
    write_chain(pub, load_writer(repo), chain_path, entries, entry)
    return result | {"chain": "extended"}


def rollback_to(home, repo, head, pub, state, cutover, entries, reason):
    """Roll the chain head back to the previous entry, with its own receipt.

    The publication transaction runs against the current head's plan, the one
    the intent record holds; its backup restores the previous entry's bytes.
    """
    target = home / "apps/ios-fleet"
    import freshness_installer_wiring as wiring

    current = entries[-1]
    restore = entries[-2]
    sources = {
        name: git(repo, "show", f"{current['source_commit']}:scripts/ios-fleet/{name}")
        for name in (pub.ENTRY, pub.ADAPTER)
    }
    if {name: pub.sha(data) for name, data in sources.items()} != current["upstream"]:
        refusal("chain head sources are not reproducible locally")
    # Rebuild the current head's own promotion plan:  same source and
    # upstream, and the previous entry as the baseline.  That is exactly the
    # record the intent file holds, so the transaction restores its backup.
    manifest = pub.encode(
        {
            "schema": 1,
            "source_commit": current["source_commit"],
            "installed_baseline": restore["installed"],
            "source_hashes": current["upstream"],
        }
    )
    plan = wiring.reviewed_plan(manifest, pub.sha(manifest), sources, bind_runtime_receipt=True)
    result = pub.publication(
        target,
        plan,
        load_writer(repo),
        "rollback",
        validate_inputs=build_window_guard(pub, cutover, target),
    )
    if result["state"] != "verified-rollback":
        refusal("rollback readback did not verify the restored bytes")
    if result["entry_sha256"] != restore["installed"][pub.ENTRY][0]:
        refusal("rollback restored bytes do not match the previous chain entry")
    receipt = pub.encode(result)
    entry = {
        "kind": "rollback",
        "source_commit": restore["source_commit"],
        "entry_sha256": result["entry_sha256"],
        "adapter_sha256": restore["adapter_sha256"],
        "publication_revision": restore["publication_revision"],
        "receipt_sha256": pub.sha(receipt),
        "promoted_at": int(time.time()),
        "prior_report_mtime": None,
        "installed": {
            **{k: restore["installed"][k] for k in pub.KEEP},
            pub.ENTRY: [result["entry_sha256"], restore["installed"][pub.ENTRY][1]],
        },
        "upstream": restore["upstream"],
        "rollback_reason": reason,
    }
    write_chain(
        pub, load_writer(repo), state / "ios-testflight-freshness-chain.json", entries, entry
    )
    return result | {"rollback_reason": reason, "chain": "retracted"}


def write_chain(pub, atomic_write, chain_path, entries, entry):
    data = pub.chain_append(entries, entry)
    pub.write_durable(atomic_write, chain_path, data, 0o600)
    if pub.chain_entries(data)[-1]["previous_sha256"] != pub.sha(
        pub.encode({"schema": 1, "entries": entries})
    ):
        refusal("promotion chain readback mismatch")


def main(argv):
    if APPROVED_BASELINE_DIGEST is None or APPROVED_CUTOVER_DIGEST is None:
        refusal("production freshness publication is disabled in source")
    if len(argv) != 1 or argv[0] not in ("publish", "verify", "recover", "rollback", "follow"):
        refusal("exactly one qualified action is required")
    home, repo, head, pub, state = checked_lane()
    sys.path.insert(0, str(HERE))
    import freshness_installer_wiring as wiring

    cutover = checked_cutover(pub, state)
    if argv[0] == "follow":
        result = follow(home, repo, head, pub, state, cutover)
        print(json.dumps(result, sort_keys=True))
        return
    target = home / "apps/ios-fleet"
    if os.environ.get("IOS_FLEET_DIR") not in (None, str(target)):
        refusal("unexpected target directory override")
    manifest = read_private(
        pub, state / "ios-testflight-freshness-before.json", APPROVED_BASELINE_DIGEST
    )
    source = json.loads(manifest)["source_commit"]
    if not re.fullmatch(r"[0-9a-f]{40}", source):
        refusal("invalid source commit")
    if not is_ancestor(repo, source, head):
        refusal("approved source is not in the history of verified origin/main")
    sources = {
        name: git(repo, "show", source + ":scripts/ios-fleet/" + name)
        for name in (pub.ENTRY, pub.ADAPTER)
    }
    plan = wiring.reviewed_plan(
        manifest, APPROVED_BASELINE_DIGEST, sources, bind_runtime_receipt=True
    )
    action = "recover" if argv[0] == "verify" else argv[0]
    result = pub.publication(
        target,
        plan,
        load_writer(repo),
        action,
        validate_inputs=build_window_guard(pub, cutover, target),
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
