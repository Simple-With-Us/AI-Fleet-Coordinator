"""Run the rendered runtime proof against the live relay, read-only.

This is the pre-flight the package's verification record names. It reads the
live relay's own process environment, its installed image digest and three
authenticated own-App reads through the loopback relay, and prints the
outcomes. It writes nothing, sends no provider write, and never prints the
bearer it is given.

    python3 -I git-relay/deploy/commit-read-933/preflight.py \
      --build <build-output-dir> --bearer <path-to-the-own-seat-bearer>

The bearer is the operating seat's own ST-MCP bearer. It is read into memory,
stripped of surrounding whitespace, and used only as the request's
Authorization header.
"""

import argparse
import importlib.util
import json
import subprocess
from pathlib import Path

RELAY_UNIT = "git-relay.service"
LIVE_MODULE = "/opt/git-relay/git-relay/git_relay/workflow_verbs.py"
# A helper command gets a bound on how long it may hang.
COMMAND_TIMEOUT = 30
# The merge commit the relay cannot read today: 189 files, about 1.38 MB of
# diff, refused by the relay's own one-mebibyte response bound.
OVERSIZED_COMMIT = "0269cee8269dd4f10ab820cf7932d9aa37456923"


def load_proof(build):
    path = Path(build) / "runner-package" / "git_relay" / "deploy_proof.py"
    spec = importlib.util.spec_from_file_location("deploy_proof", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(command):
    """Run one read-only helper command under a bound on how long it may hang.

    A hung child must not leave the pre-flight waiting forever, so the call
    carries an explicit timeout.  A timeout exits 124 and a missing executable
    exits 127, the conventional shell codes for those two failures.  A command
    that fails on its own terms ends the pre-flight with the command and its
    stderr, so the cause is never a stray parse error further down.
    """
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, check=False, timeout=COMMAND_TIMEOUT
        )
    except subprocess.TimeoutExpired:
        raise SystemExit(124)
    except FileNotFoundError:
        raise SystemExit(127)
    if result.returncode != 0:
        raise SystemExit(
            "command failed (%d): %s: %s"
            % (result.returncode, " ".join(command), result.stderr.strip())
        )
    return result.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", required=True, type=Path)
    parser.add_argument("--bearer", required=True, type=Path)
    args = parser.parse_args()

    module = load_proof(args.build)
    bearer = args.bearer.read_text().strip()
    proof = module.RuntimeProof(bearer)
    identity = {
        "pid": int(
            run(["systemctl", "show", RELAY_UNIT, "--property=MainPID"]).split("=", 1)[1].strip()
        )
    }
    live = run(["sha256sum", LIVE_MODULE]).split()[0]

    print("relay pid:", identity["pid"])
    print("live image:", live)
    print("proof baseline:", module.RuntimeProof.BASELINE)
    print("proof candidate:", module.RuntimeProof.CANDIDATE)
    print("selector reads the measured credential:", proof.selector(identity))
    print("proof on the live image:", proof(identity, {"code/workflow_verbs.py": live}))
    print(
        "proof on the candidate image:",
        proof(identity, {"code/workflow_verbs.py": module.RuntimeProof.CANDIDATE}),
    )

    status, commit = proof.call("wf_git_commit_get", {"repo": proof.REPO, "sha": proof.COMMIT})
    print(
        "small commit:",
        proof.COMMIT,
        "status",
        status,
        "sha ok:",
        isinstance(commit, dict) and commit.get("commit", {}).get("sha") == proof.COMMIT,
    )
    status, big = proof.call("wf_git_commit_get", {"repo": proof.REPO, "sha": OVERSIZED_COMMIT})
    print("oversized merge commit:", OVERSIZED_COMMIT, "status", status)
    print("oversized answer:", json.dumps(big)[:200])


if __name__ == "__main__":
    main()
