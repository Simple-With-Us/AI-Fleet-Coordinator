"""Tests for the server credential renewal job (AFC-1089).  Offline:  fakes for Infisical, Linear and docker."""

import json
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import credential_renewal as C
import refresh as R

ACTOR = "actor-1"
NOW = 1_800_000_000.0
DAY = 86400


class FakeVault:
    def __init__(self, secrets, fail_write=False):
        self.secrets = dict(secrets)
        self.fail_write = fail_write
        self.calls = []

    def __call__(self, method, url, body, headers):
        self.calls.append((method, url))
        name = urllib.parse.urlparse(url).path.rsplit("/", 1)[1]
        if method == "GET":
            if name not in self.secrets:
                return 404, {}
            return 200, {"secret": {"secretValue": self.secrets[name]}}
        if self.fail_write:
            return 403, {}
        self.secrets[name] = body["secretValue"]
        return 200, {}


class FakeLinear:
    """Mints tok-1, tok-2, ... and answers the viewer of every token it minted, plus `good` ones."""

    def __init__(self, good=(), actor=ACTOR, refuse_mint=False):
        self.good = set(good)
        self.actor = actor
        self.refuse_mint = refuse_mint
        self.scopes = []
        self.n = 0

    def __call__(self, url, data, headers):
        if url == R.TOKEN_URL:
            if self.refuse_mint:
                raise R.LinearTokenError("linear refused the request", status=401)
            self.scopes.append(urllib.parse.parse_qs(data.decode())["scope"][0])
            self.n += 1
            tok = f"tok-{self.n}"
            self.good.add(tok)
            return {
                "access_token": tok,
                "scope": "read write",
                "expires_in": 30 * DAY,
                "token_type": "Bearer",
            }
        token = headers["Authorization"].split(" ", 1)[1]
        if token not in self.good:
            raise R.LinearTokenError("linear refused the request", status=401)
        return {"data": {"viewer": {"id": self.actor, "app": True, "name": "[Operator]"}}}


def base(**over):
    s = {C.ACTOR_NAME: ACTOR, C.PAIR[0]: "cid", C.PAIR[1]: "secret", C.TOKEN_NAME: "old"}
    s.update(over)
    return s


class RenewOperator(unittest.TestCase):
    def test_keeps_a_working_token_with_time_left(self):
        vault = FakeVault(base(**{C.EXPIRES_NAME: str(int(NOW + 20 * DAY))}))
        linear = FakeLinear(good={"old"})
        row = C.renew_operator(C.Vault("st.a.b.c", vault), linear, NOW)
        self.assertEqual((row["status"], row["outcome"]), ("ok", "kept"))
        self.assertEqual(linear.n, 0)
        self.assertEqual(vault.secrets[C.TOKEN_NAME], "old")

    def test_renews_near_expiry_with_the_operator_scope_and_reads_back(self):
        vault = FakeVault(base(**{C.EXPIRES_NAME: str(int(NOW + 5 * DAY))}))
        linear = FakeLinear(good={"old"})
        row = C.renew_operator(C.Vault("st.a.b.c", vault), linear, NOW)
        self.assertEqual((row["status"], row["outcome"]), ("ok", "renewed"))
        self.assertEqual(linear.scopes, ["read,write"])
        self.assertEqual(vault.secrets[C.TOKEN_NAME], "tok-1")
        self.assertEqual(vault.secrets[C.EXPIRES_NAME], str(row["expires_at"]))

    def test_renews_a_refused_token_and_an_unknown_expiry(self):
        vault = FakeVault(base())
        row = C.renew_operator(C.Vault("st.a.b.c", vault), FakeLinear(), NOW)
        self.assertEqual(row["outcome"], "renewed")

    def test_wrong_actor_keeps_the_old_token(self):
        vault = FakeVault(base())
        row = C.renew_operator(C.Vault("st.a.b.c", vault), FakeLinear(actor="someone-else"), NOW)
        self.assertEqual(row["status"], "failed")
        self.assertEqual(vault.secrets[C.TOKEN_NAME], "old")

    def test_refused_mint_and_failed_write_keep_the_old_token(self):
        vault = FakeVault(base())
        self.assertEqual(
            C.renew_operator(C.Vault("t", vault), FakeLinear(refuse_mint=True), NOW)["status"],
            "failed",
        )
        vault = FakeVault(base(), fail_write=True)
        row = C.renew_operator(C.Vault("t", vault), FakeLinear(), NOW)
        self.assertEqual(row["status"], "failed")
        self.assertEqual(vault.secrets[C.TOKEN_NAME], "old")

    def test_no_pin_refuses_before_minting(self):
        s = base()
        del s[C.ACTOR_NAME]
        linear = FakeLinear()
        row = C.renew_operator(C.Vault("t", FakeVault(s)), linear, NOW)
        self.assertEqual(row["status"], "failed")
        self.assertEqual(linear.n, 0)

    def test_never_lists_the_folder_and_never_leaks_values(self):
        vault = FakeVault(base())
        row = C.renew_operator(C.Vault("st.a.b.c", vault), FakeLinear(), NOW)
        self.assertTrue(
            all(urllib.parse.urlparse(u).path.rsplit("/", 1)[1] for _, u in vault.calls)
        )
        text = json.dumps(row)
        for value in ("tok-1", "secret", "cid", "old"):
            self.assertNotIn('"' + value + '"', text)

    def test_the_bearer_drops_the_legacy_key_segment(self):
        self.assertEqual(C.bearer("st.a.b.c"), "st.a.b")
        self.assertEqual(C.bearer("st.a.b"), "st.a.b")

    def test_every_minter_holds_the_operator_scope(self):
        self.assertEqual(R.SEAT_SCOPES["OPERATOR"], "read,write")
        root = Path(__file__).resolve().parents[2]
        self.assertIn('"OPERATOR": "read,write"', (root / "linear-board/board").read_text())
        self.assertIn(
            '"OPERATOR": "read,write"', (root / "simple-tools-mcp/src/linear.js").read_text()
        )


class WatchServiceTokens(unittest.TestCase):
    def test_classifies_expiry(self):
        with tempfile.TemporaryDirectory() as d:

            def side(name, expires):
                (Path(d) / (name + ".json")).write_text(
                    json.dumps({"name": name, "expiresAt": expires})
                )

            side("never", None)
            side("soon", "2027-01-17T08:00:00.000Z")  # NOW is 2027-01-15 08:00 UTC
            side("month", "2027-02-01T08:00:00.000Z")
            side("later", "2027-06-01T08:00:00.000Z")
            (Path(d) / "other.json").write_text(json.dumps({"no": "name"}))
            rows = {
                r["credential"].split(":", 1)[1]: r["status"]
                for r in C.watch_service_tokens(d, NOW)
            }
        self.assertEqual(rows, {"never": "ok", "soon": "failed", "month": "warning", "later": "ok"})


class Bridge(unittest.TestCase):
    def run_for(self, state):
        calls = []

        def run(argv):
            calls.append(argv)
            if argv[:2] == ["docker", "exec"]:
                return SimpleNamespace(
                    returncode=0, stdout=json.dumps({"linear_comments": {"state": state}})
                )
            return SimpleNamespace(returncode=0, stdout="")

        return calls, run

    def test_reloads_a_stopped_mirror_once(self):
        calls, run = self.run_for("stopped")
        self.assertEqual(C.bridge_reload({"stored_works": True}, {}, NOW, run), int(NOW))
        self.assertIn(["docker", "kill", "--signal=HUP", "eavesdropper"], calls)
        calls, run = self.run_for("stopped")
        self.assertIsNone(
            C.bridge_reload({"stored_works": True}, {"last_reload_at": NOW - 60}, NOW, run)
        )
        self.assertEqual(len(calls), 1)

    def test_leaves_a_running_mirror_and_a_broken_token_alone(self):
        calls, run = self.run_for("running")
        self.assertIsNone(C.bridge_reload({"stored_works": True}, {}, NOW, run))
        calls, run = self.run_for("stopped")
        self.assertIsNone(C.bridge_reload({"stored_works": False}, {}, NOW, run))
        self.assertEqual(calls, [])


class Main(unittest.TestCase):
    def test_writes_a_private_status_and_exits_one_on_failure(self):
        with tempfile.TemporaryDirectory() as d:
            status = Path(d) / "s.json"
            code = C.main(
                ["--status", str(status), "--sidecars", d, "--no-reload"],
                token_reader=lambda: "",
                now=NOW,
            )
            self.assertEqual(code, 1)
            doc = json.loads(status.read_text())
            self.assertEqual(doc["rows"][0]["status"], "failed")
            self.assertEqual(status.stat().st_mode & 0o777, 0o600)

    def test_ok_run(self):
        with tempfile.TemporaryDirectory() as d:
            status = Path(d) / "s.json"
            vault = FakeVault(base())
            code = C.main(
                ["--status", str(status), "--sidecars", d, "--no-reload"],
                token_reader=lambda: "st.a.b.c",
                http=vault,
                post=FakeLinear(),
                now=NOW,
            )
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(status.read_text())["rows"][0]["outcome"], "renewed")


if __name__ == "__main__":
    unittest.main()
