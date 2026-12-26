import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy"))

from main_release_plan import Refused, inventory_digest
from steady_release_proof import checked_identity, measure_proof
from steady_release_state import ProcessIdentity

DIGEST = "a" * 64
INVOCATION = "b" * 32
BOOT = "12345678-1234-1234-1234-123456789abc"
CGROUP = "/system.slice/git-relay.service"
PID = "321"


class SteadyReleaseProofTest(unittest.TestCase):
    def test_matching_named_unit_and_kernel_process_required(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            p = root / PID
            p.mkdir()
            data = b"payload fixture\n"
            row = {
                "size": len(data),
                "mode": "100644",
                "sha256": hashlib.sha256(data).hexdigest(),
                "blob": hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest(),
            }
            manifest = {"files": {"git-relay/server.py": row}}
            inventory = inventory_digest(manifest["files"])
            payload = root / inventory
            payload.mkdir(mode=0o700)
            (payload / "git-relay").mkdir(mode=0o700)
            code = payload / "git-relay/server.py"
            code.write_bytes(data)
            code.chmod(0o644)
            (p / "cwd").symlink_to(payload / "git-relay")
            (p / "exe").symlink_to(Path(sys.executable).resolve())
            (p / "cgroup").write_text("0::" + CGROUP + "\n")
            (p / "stat").write_text(PID + " (fixture with ) in name) R " + "0 " * 18 + "331 0\n")
            boot = root / "sys/kernel/random/boot_id"
            boot.parent.mkdir(parents=True)
            boot.write_text(BOOT + "\n")
            unit = {
                "Id": "git-relay.service",
                "LoadState": "loaded",
                "ActiveState": "active",
                "SubState": "running",
                "ControlGroup": CGROUP,
                "InvocationID": INVOCATION,
                "MainPID": PID,
            }
            observed = checked_identity(unit, root, payload, manifest, python=sys.executable)
            self.assertEqual(observed.inventory, inventory)
            self.assertEqual(observed.start_ticks, 331)
            self.assertEqual(observed.pid, int(PID))
            self.assertEqual(observed.boot_id, BOOT.replace("-", ""))
            with self.assertRaisesRegex(Refused, "generation-not-running"):
                checked_identity(unit, root, root / ("f" * 64), manifest, python=sys.executable)
            with self.assertRaisesRegex(Refused, "process-unproven"):
                checked_identity(
                    {**unit, "Id": "other.service"}, root, payload, manifest, python=sys.executable
                )

            mismatch = {"files": {"git-relay/server.py": {**row, "sha256": "f" * 64}}}
            with self.assertRaisesRegex(Refused, "artifact-unproven"):
                checked_identity(unit, root, payload, mismatch, python=sys.executable)
            code.write_bytes(b"different bytes")
            with self.assertRaisesRegex(Refused, "steady-stage-inventory-mismatch"):
                checked_identity(unit, root, payload, manifest, python=sys.executable)

    def test_artifact_and_runtime_must_match_before_and_after_read(self):
        p = ProcessIdentity(
            "git-relay.service", INVOCATION, BOOT.replace("-", ""), 321, 331, DIGEST
        )
        host = {
            "identity": lambda _digest: p,
            "verify_payload": lambda digest: digest == DIGEST,
            "health": lambda peer: 200 if peer == p else 503,
            "authenticated_read": lambda peer: peer == p,
            "ledger": lambda _peer: {"inFlightWrites": 0, "unverifiedWrites": 0},
            "inventory": DIGEST,
        }
        self.assertEqual(measure_proof(**host).after, p)
        takeover = iter(
            (
                p,
                ProcessIdentity(
                    p.unit, p.invocation_id, p.boot_id, p.pid, p.start_ticks + 1, DIGEST
                ),
            )
        )
        with self.assertRaisesRegex(Refused, "proof-unqualified"):
            measure_proof(**{**host, "identity": lambda _digest: next(takeover)})
        with self.assertRaisesRegex(Refused, "ledger-unproven"):
            measure_proof(**{**host, "ledger": lambda _peer: {"unverifiedWrites": 0}})
        with self.assertRaisesRegex(Refused, "proof-unqualified"):
            measure_proof(
                **{**host, "ledger": lambda _peer: {"inFlightWrites": 1, "unverifiedWrites": 0}}
            )
