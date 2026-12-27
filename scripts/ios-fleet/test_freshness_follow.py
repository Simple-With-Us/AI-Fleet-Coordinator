"""Offline checks for continuous promotion (the follow action and its chain).

No git, launchd, keychain, network or Apple surface is touched:  the driver's
git and writer seams are mocked, and every fixture lives in a private temp
tree.  The one real digest test binds the source constant to the approved
seed's documented values.
"""

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import freshness_publication as pub
import publish_freshness_revision as driver

ENTRY, ADAPTER, KEEP = pub.ENTRY, pub.ADAPTER, pub.KEEP

OLD_ENTRY = b"// old entry bytes\n"
NEW_ENTRY = (
    b'// new entry\nimport {x} from "./testflight_github_service.mjs";\n'
    b"      generatedAt: now.toISOString(),\n      mode: { shipBehind: true }\n"
)
OLD_AD = b"// old adapter\n"
NEW_AD = b"// new adapter\n"


def atomic_write(path, data, mode):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        os.fsync(f.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def private_write(path, data, mode=0o600):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


def fixture_lane(
    root: Path, entry=OLD_ENTRY, adapter=OLD_AD, upstream_entry=None, upstream_adapter=None
):
    """A target tree and the chain head describing exactly it."""
    home = root / "home"
    target = home / "apps/ios-fleet"
    state = home / ".fleet-deploy"
    target.mkdir(parents=True)
    state.mkdir(mode=0o700)
    (home / ".cache/ios-fleet").mkdir(parents=True)
    contents = {ENTRY: entry, ADAPTER: adapter}
    for name in KEEP:
        contents.setdefault(name, b"# " + name.encode() + b"\n")
    installed = {}
    for name, data in contents.items():
        dst = target / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        private_write(dst, data, 0o644 if name != ENTRY else 0o755)
        installed[name] = [pub.sha(data), 0o755 if name == ENTRY else 0o644]
    sibling = target / f"testflight_github_service.{pub.sha(contents[ADAPTER])}.mjs"
    private_write(sibling, contents[ADAPTER], 0o644)
    head_entry = {
        "kind": "seed",
        "source_commit": "a" * 40,
        "entry_sha256": pub.sha(contents[ENTRY]),
        "adapter_sha256": pub.sha(contents[ADAPTER]),
        "publication_revision": "0" * 64,
        "receipt_sha256": "0" * 64,
        "promoted_at": 1_000_000,
        "prior_report_mtime": None,
        "installed": installed,
        "upstream": {
            ENTRY: pub.sha(upstream_entry if upstream_entry is not None else contents[ENTRY]),
            ADAPTER: pub.sha(
                upstream_adapter if upstream_adapter is not None else contents[ADAPTER]
            ),
        },
    }
    chain = pub.chain_append([], head_entry)
    private_write(state / "ios-testflight-freshness-chain.json", chain)
    return home, target, state, head_entry, pub.chain_entries(chain)


def run_follow(home, state, entries, head="b" * 40, now=None, show=None, ancestor=True):
    cutover = {"build_window": None}
    with (
        mock.patch.object(
            driver, "CHAIN_SEED_DIGEST", pub.sha(pub.encode({"schema": 1, "entries": entries[:1]}))
        ),
        mock.patch.object(driver, "is_ancestor", return_value=ancestor),
        mock.patch.object(
            driver,
            "git",
            side_effect=lambda repo, *a: (
                show[a[-1].split("/")[-1]] if a and a[0] == "show" else b""
            ),
        ),
        mock.patch.object(driver, "load_writer", return_value=atomic_write),
        mock.patch.object(driver.time, "time", return_value=now if now is not None else 2_000_000),
    ):
        return driver.follow(home, Path("/nonexistent-repo"), head, pub, state, cutover)


class ChainTests(unittest.TestCase):
    def test_seed_digest_constant_matches_the_approved_seed_values(self):
        installed = {
            "ios_testflight_freshness.mjs": [
                "9d08d864cada95f57f0db4278d0539275915af63007384dcf630998d87dda5c2",
                0o755,
            ],
            "testflight_github_service.mjs": [
                "9608cb66afe3c9977124f8b2544f4c584fee4a4b08ba4e6d523b45fa19b43686",
                0o644,
            ],
            "testflight_infisical_key.mjs": [
                "13bb1d3326f0da0ee3d51d4042498d4303f0cfa28683d1c92e60e580361d48e5",
                0o644,
            ],
            "testflight_dispatch_reconcile.mjs": [
                "fcc024393d449c5aa4e9acd4ecdc83146528fcb1e694cd426eeeaeb9fd9fe479",
                0o644,
            ],
            "asc_scoped_creds.mjs": [
                "97d1e737acc4656eaec09ea52b4a5ae61874810cabe1702a2e933960d912946e",
                0o755,
            ],
            "testflight_asc_service.mjs": [
                "f5fc2782180db9b175dbe1bb165e558a3f8da662809243a6a8c27193b0aa8b45",
                0o644,
            ],
            "testflight-apps.json": [
                "d27ff45312c4a0440ecf622164e11563761f7f27c60c780d1b0e932738abd54e",
                0o644,
            ],
            "../service_zulip.py": [
                "ffa7198cc61215805b21b0e3016eb77b6f07ac296d3677dd9b66466984ff6f10",
                0o755,
            ],
            "../simple_tools/secretscan.py": [
                "c8111e98b1d897fe6b27ddf817814d7a72726271eec12245f9e6d165575380e9",
                0o755,
            ],
            "../fleet-apps.json": [
                "accad57a8b593b84ea35065cec3ee41f22e932c6d86f6123f20b0fc81e69164a",
                0o644,
            ],
        }
        entry = {
            "kind": "seed",
            "source_commit": "6acc58ba8896943baaad5d1b047125c1605f3f97",
            "entry_sha256": "9d08d864cada95f57f0db4278d0539275915af63007384dcf630998d87dda5c2",
            "adapter_sha256": "080c05194b324608d0cb2f54205be1cd07b2c2b2dcba9cab65bd26f92db95f26",
            "publication_revision": "8a3e5b8508b25465d7d7564180d1092c601ee61123dc0afa08ed0490525527ba",
            "receipt_sha256": "1f11db0b0bc51d0864f3e605f388cab34cc076be431aa81db5b07c75dcc7f7ae",
            "promoted_at": 1797399200,
            "prior_report_mtime": None,
            "installed": installed,
            "upstream": {
                "ios_testflight_freshness.mjs": "bbcccd5b647a49cc23bff647b720c2d13e39b61566e27257c2504904b0b80e63",
                "testflight_github_service.mjs": "080c05194b324608d0cb2f54205be1cd07b2c2b2dcba9cab65bd26f92db95f26",
            },
        }
        self.assertEqual(pub.sha(pub.chain_append([], entry)), driver.CHAIN_SEED_DIGEST)

    def test_chain_rejects_broken_history_link(self):
        with tempfile.TemporaryDirectory() as d:
            _, _, _, _, entries = fixture_lane(Path(d))
        bad = [dict(entries[0], receipt_sha256="1" * 64)]
        with self.assertRaisesRegex(pub.Refused, "history broken"):
            pub.chain_entries(
                pub.encode(
                    {
                        "schema": 1,
                        "entries": [entries[0]]
                        + bad[:0]
                        + [dict(bad[0], previous_sha256="0" * 64)],
                    }
                )
            )

    def test_chain_rejects_unknown_kind_and_bad_reason(self):
        with tempfile.TemporaryDirectory() as d:
            _, _, _, _, entries = fixture_lane(Path(d))
        e = dict(entries[0], kind="promotion", rollback_reason="startup-report-missing")
        with self.assertRaisesRegex(pub.Refused, "rollback reason"):
            pub.chain_append(entries, e)
        e = dict(entries[0], kind="rollback", rollback_reason="it seemed sad")
        with self.assertRaisesRegex(pub.Refused, "rollback reason"):
            pub.chain_append(entries, e)


class FollowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_no_change_is_a_quiet_noop(self):
        home, target, state, _, entries = fixture_lane(self.root)
        result = run_follow(home, state, entries, show={ENTRY: OLD_ENTRY, ADAPTER: OLD_AD})
        self.assertEqual(result["state"], "unchanged")
        self.assertEqual((target / ENTRY).read_bytes(), OLD_ENTRY)

    def test_promotion_swaps_entry_stages_adapter_and_extends_chain(self):
        home, target, state, _, entries = fixture_lane(self.root)
        result = run_follow(home, state, entries, show={ENTRY: NEW_ENTRY, ADAPTER: NEW_AD})
        self.assertEqual(result["state"], "verified-files")
        self.assertEqual(result["chain"], "extended")
        self.assertNotEqual((target / ENTRY).read_bytes(), OLD_ENTRY)
        data = (state / "ios-testflight-freshness-chain.json").read_bytes()
        grown = pub.chain_entries(data)
        self.assertEqual(len(grown), 2)
        self.assertEqual(grown[-1]["kind"], "promotion")
        self.assertEqual(grown[-1]["source_commit"], "b" * 40)
        self.assertEqual(
            stat.S_IMODE((state / "ios-testflight-freshness-chain.json").stat().st_mode), 0o600
        )
        # And a second follow against the extended chain is a no-op.
        result2 = run_follow(home, state, grown, show={ENTRY: NEW_ENTRY, ADAPTER: NEW_AD})
        self.assertEqual(result2["state"], "unchanged")

    def test_installed_drift_refuses_before_any_write(self):
        home, target, state, _, entries = fixture_lane(self.root)
        (target / "testflight-apps.json").write_bytes(b"tampered\n")
        before = (state / "ios-testflight-freshness-chain.json").read_bytes()
        with self.assertRaisesRegex(RuntimeError, "drifted from the promotion chain head"):
            run_follow(home, state, entries, show={ENTRY: NEW_ENTRY, ADAPTER: NEW_AD})
        self.assertEqual((state / "ios-testflight-freshness-chain.json").read_bytes(), before)
        self.assertEqual((target / ENTRY).read_bytes(), OLD_ENTRY)

    def test_rewritten_history_refuses(self):
        home, target, state, _, entries = fixture_lane(self.root)
        with self.assertRaisesRegex(RuntimeError, "reviewed reconciliation"):
            run_follow(
                home, state, entries, ancestor=False, show={ENTRY: NEW_ENTRY, ADAPTER: NEW_AD}
            )

    def test_layer2_matrix(self):
        home, target, state, head_entry, _ = fixture_lane(self.root)
        report = home / ".cache/ios-fleet/freshness-last.json"
        head = dict(head_entry, prior_report_mtime=900_000)
        # Inside the window: never fires.
        self.assertFalse(
            driver.layer2_failed_startup(
                pub, home, head, head["promoted_at"] + 2 * driver.MONITOR_INTERVAL_S
            )
        )
        # Parseable report after the promotion: no failure.
        late = (
            head["promoted_at"] + 2 * driver.MONITOR_INTERVAL_S + driver.AUTO_ROLLBACK_GRACE_S + 1
        )
        private_write(report, json.dumps({"schemaVersion": 1}).encode())
        os.utime(report, (late, head["promoted_at"] + 60))
        self.assertFalse(driver.layer2_failed_startup(pub, home, head, late))
        # Stale report (older than the promotion): failure.
        os.utime(report, (late, head["promoted_at"] - 60))
        self.assertTrue(driver.layer2_failed_startup(pub, home, head, late))
        # Unparseable report: failure.
        report.unlink()
        private_write(report, b"not json")
        self.assertTrue(driver.layer2_failed_startup(pub, home, head, late))
        # Missing report: failure.
        report.unlink()
        self.assertTrue(driver.layer2_failed_startup(pub, home, head, late))
        # No known-good prior report: layer 2 stays off.
        self.assertFalse(
            driver.layer2_failed_startup(pub, home, dict(head, prior_report_mtime=None), late)
        )

    def test_auto_rollback_restores_previous_entry_and_retracts_chain(self):
        home, target, state, head_entry, entries = fixture_lane(self.root)
        report = home / ".cache/ios-fleet/freshness-last.json"
        private_write(report, json.dumps({"schemaVersion": 1}).encode())
        promoted = run_follow(home, state, entries, show={ENTRY: NEW_ENTRY, ADAPTER: NEW_AD})
        self.assertEqual(promoted["state"], "verified-files")
        grown = pub.chain_entries((state / "ios-testflight-freshness-chain.json").read_bytes())
        # The promoted head had a known-good report before it; since then no
        # parseable report, past the two-run window: objective startup failure.
        self.assertIsNotNone(grown[-1]["prior_report_mtime"])
        report.unlink()
        head = grown[-1]
        late = (
            head["promoted_at"] + 2 * driver.MONITOR_INTERVAL_S + driver.AUTO_ROLLBACK_GRACE_S + 1
        )
        cutover = {"build_window": None}
        with (
            mock.patch.object(
                driver,
                "CHAIN_SEED_DIGEST",
                pub.sha(pub.encode({"schema": 1, "entries": grown[:1]})),
            ),
            mock.patch.object(driver, "is_ancestor", return_value=True),
            mock.patch.object(
                driver,
                "git",
                side_effect=lambda repo, *a: (
                    {ENTRY: NEW_ENTRY, ADAPTER: NEW_AD}[a[-1].split("/")[-1]]
                    if a and a[0] == "show"
                    else b""
                ),
            ),
            mock.patch.object(driver, "load_writer", return_value=atomic_write),
            mock.patch.object(driver.time, "time", return_value=late),
        ):
            result = driver.follow(home, Path("/nonexistent-repo"), "c" * 40, pub, state, cutover)
        self.assertEqual(result["state"], "verified-rollback")
        self.assertEqual(result["rollback_reason"], "startup-report-missing")
        self.assertEqual((target / ENTRY).read_bytes(), OLD_ENTRY)
        retracted = pub.chain_entries((state / "ios-testflight-freshness-chain.json").read_bytes())
        self.assertEqual(len(retracted), 3)
        self.assertEqual(retracted[-1]["kind"], "rollback")
        self.assertEqual(retracted[-1]["installed"][ENTRY][0], pub.sha(OLD_ENTRY))

    def test_seed_head_startup_failure_parks_without_rolling_back(self):
        home, target, state, head_entry, entries = fixture_lane(self.root)
        head = dict(head_entry, prior_report_mtime=900_000)
        data = pub.chain_append([], head)
        (state / "ios-testflight-freshness-chain.json").unlink()
        private_write(state / "ios-testflight-freshness-chain.json", data)
        late = (
            head["promoted_at"] + 2 * driver.MONITOR_INTERVAL_S + driver.AUTO_ROLLBACK_GRACE_S + 1
        )
        with self.assertRaisesRegex(RuntimeError, "parked for review"):
            run_follow(
                home,
                state,
                pub.chain_entries(data),
                now=late,
                show={ENTRY: NEW_ENTRY, ADAPTER: NEW_AD},
            )
        self.assertEqual((target / ENTRY).read_bytes(), OLD_ENTRY)


if __name__ == "__main__":
    unittest.main()
