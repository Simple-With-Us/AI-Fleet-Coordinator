"""Tests for the server credential renewal job (AFC-1089).  Offline:  fakes for Infisical, Linear and docker."""

import json
import sys
import tempfile
import unittest
import unittest.mock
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
    def __init__(self, secrets, fail_write=False, fail_names=()):
        self.secrets = dict(secrets)
        self.fail_write = fail_write
        self.fail_names = set(fail_names)
        self.calls = []

    def __call__(self, method, url, body, headers):
        self.calls.append((method, url))
        name = urllib.parse.urlparse(url).path.rsplit("/", 1)[1]
        if method == "GET":
            if name not in self.secrets:
                return 404, {}
            return 200, {"secret": {"secretValue": self.secrets[name]}}
        if self.fail_write or name in self.fail_names:
            return 403, {}
        # Like Infisical:  creating a name that exists, or updating one that does not, is refused.
        if (method == "POST") == (name in self.secrets):
            return 400, {}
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

    def test_renews_a_refused_token_with_weeks_left(self):
        # Linear can revoke a token early (a different scope string revokes the app's tokens);
        # a stored token that no longer works is replaced whatever its expiry says.
        vault = FakeVault(base(**{C.EXPIRES_NAME: str(int(NOW + 25 * DAY))}))
        linear = FakeLinear()
        row = C.renew_operator(C.Vault("st.a.b.c", vault), linear, NOW)
        self.assertEqual((row["status"], row["outcome"]), ("ok", "renewed"))
        self.assertEqual(vault.secrets[C.TOKEN_NAME], "tok-1")

    def test_renews_a_refused_token_and_an_unknown_expiry(self):
        vault = FakeVault(base())
        row = C.renew_operator(C.Vault("st.a.b.c", vault), FakeLinear(), NOW)
        self.assertEqual(row["outcome"], "renewed")

    def test_an_unreadable_expiry_that_exists_is_updated_not_created(self):
        for junk in ("", "0", "January"):
            vault = FakeVault(base(**{C.EXPIRES_NAME: junk}))
            row = C.renew_operator(C.Vault("st.a.b.c", vault), FakeLinear(good={"old"}), NOW)
            self.assertEqual(row["outcome"], "renewed", junk)
            self.assertEqual(vault.secrets[C.EXPIRES_NAME], str(row["expires_at"]))

    def test_a_malformed_infisical_answer_is_a_failure_not_a_crash(self):
        for out in ([1], {"secret": "x"}, {"secret": {"secretValue": 5}}, None):

            def http(method, url, body, headers, out=out):
                return 200, out

            row = C.renew_operator(C.Vault("st.a.b.c", http), FakeLinear(), NOW)
            self.assertEqual((row["status"], row["outcome"]), ("failed", "kept last known good"))

    def test_a_failure_after_the_token_is_stored_says_so(self):
        vault = FakeVault(base(), fail_names={C.EXPIRES_NAME})
        row = C.renew_operator(C.Vault("st.a.b.c", vault), FakeLinear(), NOW)
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["why"], "partial_renewal")
        self.assertTrue(row["stored_works"])
        self.assertEqual(vault.secrets[C.TOKEN_NAME], "tok-1")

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
            side("garbled", "not a time")
            (Path(d) / "other.json").write_text(json.dumps({"no": "name"}))
            (Path(d) / "torn.json").write_text("{")
            rows = {
                r["credential"].split(":", 1)[1]: r["status"]
                for r in C.watch_service_tokens(d, NOW)
            }
        self.assertEqual(
            rows,
            {
                "never": "ok",
                "soon": "failed",
                "month": "warning",
                "later": "ok",
                "garbled": "failed",
                "torn": "failed",
            },
        )

    def test_parse_time_honours_the_offset(self):
        self.assertEqual(C.parse_time("2027-01-15T08:00:00Z"), NOW)
        self.assertEqual(C.parse_time("2027-01-15T08:00:00.000Z"), NOW)
        self.assertEqual(C.parse_time("2027-01-15T22:00:00+14:00"), NOW)
        self.assertEqual(C.parse_time("2027-01-15T08:00:00"), NOW)
        self.assertIsNone(C.parse_time("soon"))
        self.assertIsNone(C.parse_time(None))


class Bridge(unittest.TestCase):
    def run_for(self, state):
        calls = []

        def run(argv):
            calls.append(argv)
            if argv[:2] == ["docker", "exec"]:
                return SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps(
                        {"running": True, "status": {"linear_comments": {"state": state}}}
                    ),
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


def no_signins(argv):
    raise FileNotFoundError(argv[0])


class Signins(unittest.TestCase):
    def test_claude_expiry_and_codex_state(self):
        def run(argv):
            if argv[0] == "claude":
                body = {
                    "loggedIn": True,
                    "loginExpiresAt": "2027-01-20T08:00:00.000Z",
                    "email": "owner@example.test",
                }
                return SimpleNamespace(returncode=0, stdout=json.dumps(body), stderr="")
            return SimpleNamespace(returncode=1, stdout="Not logged in", stderr="")

        rows = {r["credential"]: r for r in C.watch_signins(NOW, run)}
        self.assertEqual(rows["signin:claude-code"]["status"], "failed")  # 5 days left
        self.assertNotIn("example.test", json.dumps(rows["signin:claude-code"]))
        self.assertEqual(rows["signin:codex"]["why"], "signed_out")

    def test_an_integer_flag_counts_and_a_timeout_is_a_failed_check(self):
        def one(argv):
            if argv[0] == "claude":
                return SimpleNamespace(returncode=0, stdout=json.dumps({"loggedIn": 1}), stderr="")
            raise FileNotFoundError(argv[0])

        self.assertEqual(C.watch_signins(NOW, one)[0]["status"], "ok")

        def stuck(argv):
            return SimpleNamespace(returncode=124, stdout="", stderr="TimeoutExpired")

        rows = {r["credential"]: r for r in C.watch_signins(NOW, stuck)}
        self.assertEqual(rows["signin:claude-code"]["why"], "check_failed")
        self.assertEqual(rows["signin:codex"]["why"], "check_failed")

    def test_missing_commands_add_no_rows(self):
        self.assertEqual(C.watch_signins(NOW, no_signins), [])

        def missing(argv):
            return C.default_run(["/nonexistent/" + argv[0]])

        self.assertEqual(C.watch_signins(NOW, missing), [])

    def test_a_missing_docker_is_an_unknown_mirror_state(self):
        self.assertIsNone(C.mirror_state(lambda argv: C.default_run(["/nonexistent/docker"])))


class Registry(unittest.TestCase):
    def test_live_rows_only_and_sidecars_win(self):
        rows = [
            ["mac-ro", "aaaaaaaa-1", "2027-01-18T08:00:00Z", "active"],
            ["gone-ro", "bbbbbbbb-2", "2027-01-16T08:00:00Z", "expired"],
            ["never-ro", "cccccccc-3", "Never", "active"],
            ["old-ro", "dddddddd-4", "2026-12-01T08:00:00Z", "active (two-hour grant)"],
            ["here-ro", "eeeeeeee-5", "2027-01-16T08:00:00Z", "active"],
            ["hour-ro", "ffffffff-6", "2027-01-15T09:00:00Z", "active (one-hour grant)"],
            ["blank-ro", "99999999-7", "", "active"],
        ]
        out = {r["credential"]: r for r in C.watch_registry(rows, {"here-ro"}, NOW)}
        self.assertEqual(
            set(out),
            {
                "registry-token:mac-ro:aaaaaaaa",
                "registry-token:old-ro:dddddddd",
                "registry-token:hour-ro:ffffffff",
                "registry-token:blank-ro:99999999",
            },
        )
        self.assertEqual(out["registry-token:blank-ro:99999999"]["why"], "unreadable_expiry")
        self.assertEqual(out["registry-token:hour-ro:ffffffff"]["status"], "warning")
        self.assertEqual(out["registry-token:mac-ro:aaaaaaaa"]["status"], "failed")
        self.assertEqual(out["registry-token:old-ro:dddddddd"]["why"], "stale_registry")

    def test_no_sidecar_means_no_registry_read(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(C.default_registry(d))

    def test_unreadable_registry_is_a_warning(self):
        self.assertEqual(C.watch_registry(None, set(), NOW)[0]["why"], "unreadable")


def accepted(_account):
    return 200


class OwnTokens(unittest.TestCase):
    def test_a_rejected_or_missing_token_fails_and_a_blip_warns(self):
        answers = {C.TOKEN_ACCOUNT: 401, C.REGISTRY_TOKEN_ACCOUNT: 0}
        rows = {r["credential"]: r for r in C.watch_own_tokens(NOW, answers.get)}
        own = rows[f"own-token:{C.TOKEN_ACCOUNT}"]
        self.assertEqual((own["status"], own["why"]), ("failed", "rejected"))
        self.assertEqual(rows[f"own-token:{C.REGISTRY_TOKEN_ACCOUNT}"]["why"], "probe_unknown")
        for status in (403, 404, -1):
            row = C.watch_own_tokens(NOW, lambda _a, s=status: s)[0]
            self.assertEqual((row["status"], row["why"]), ("failed", "rejected"), status)
        self.assertEqual({r["status"] for r in C.watch_own_tokens(NOW, accepted)}, {"ok"})

    def test_the_probe_asks_infisical_with_the_bearer_and_names_the_client(self):
        seen = []

        def http(method, url, body, headers):
            seen.append((method, url, headers))
            return 200, {}

        fake = SimpleNamespace(token_from_store=lambda account: ("st.a.b.k", "ok"))
        with unittest.mock.patch.dict(sys.modules, {"fleet_infisical": fake}):
            self.assertEqual(C.default_probe(C.TOKEN_ACCOUNT, http), 200)
            fake.token_from_store = lambda account: ("", "missing")
            self.assertEqual(C.default_probe(C.TOKEN_ACCOUNT, http), -1)
        method, url, headers = seen[0]
        self.assertEqual((method, url), ("GET", C.SERVICE_TOKEN_API))
        self.assertEqual(headers["Authorization"], "Bearer st.a.b")
        self.assertEqual(headers["User-Agent"], C.USER_AGENT)
        self.assertEqual(len(seen), 1)


class Main(unittest.TestCase):
    def test_writes_a_private_status_and_exits_one_on_failure(self):
        with tempfile.TemporaryDirectory() as d:
            status = Path(d) / "s.json"
            code = C.main(
                ["--status", str(status), "--sidecars", d, "--no-reload"],
                token_reader=lambda: "",
                run=no_signins,
                registry=list,
                probe=accepted,
                now=NOW,
            )
            self.assertEqual(code, 1)
            doc = json.loads(status.read_text())
            self.assertEqual(doc["rows"][0]["status"], "failed")
            self.assertEqual(status.stat().st_mode & 0o777, 0o600)

    def test_an_unreadable_sidecar_folder_still_writes_the_status(self):
        with tempfile.TemporaryDirectory() as d:
            status = Path(d) / "s.json"
            blocked = Path(d) / "sidecars"
            blocked.mkdir(mode=0o000)
            try:
                C.main(
                    ["--status", str(status), "--sidecars", str(blocked), "--no-reload"],
                    token_reader=lambda: "",
                    run=no_signins,
                    registry=list,
                    probe=accepted,
                    now=NOW,
                )
            finally:
                blocked.chmod(0o700)
            self.assertTrue(status.exists())

    def test_ok_run(self):
        with tempfile.TemporaryDirectory() as d:
            status = Path(d) / "s.json"
            vault = FakeVault(base())
            code = C.main(
                ["--status", str(status), "--sidecars", d, "--no-reload"],
                token_reader=lambda: "st.a.b.c",
                http=vault,
                post=FakeLinear(),
                run=no_signins,
                registry=list,
                probe=accepted,
                now=NOW,
            )
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(status.read_text())["rows"][0]["outcome"], "renewed")


if __name__ == "__main__":
    unittest.main()
