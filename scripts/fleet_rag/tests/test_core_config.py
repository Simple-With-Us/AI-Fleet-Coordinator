"""Unit tests for fleet_rag.core credential loading and its environment overrides.

    cd scripts && python3 -m unittest fleet_rag.tests.test_core_config -v

The point of these tests is portability: somebody who is not the owner of this repo must be
able to run the recall CLI with five environment variables and nothing else -- no Infisical
account, no handoff file, no edit to core.py.
"""

from __future__ import annotations

import io
import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
import uuid
from contextlib import redirect_stderr
from unittest import mock

import fleet_infisical as fi
from fleet_knobs.tests._fake import ScopedReadAPI
from fleet_rag import core

# The five variables a third party sets to run their own corpus.
BYO = {
    "QDRANT_URL": "https://qdrant.example.invalid",
    "QDRANT_API_KEY": "byo-write-key",
    "TEI_URL": "https://tei.example.invalid",
    "TEI_API_KEY": "byo-tei-key",
    "QDRANT_FLEET_COLLECTION": "my-agents",
}
SERVICE_TOKEN = "st." + "synthetic-recall-reader-token-value"


def folders_asked_for(api):
    """The folders the fake was asked to read,  in order.

    The folder is in the request's query,  so a test that says which folder a route
    names reads it from what the route actually asked for.
    """
    return [
        urllib.parse.parse_qs(urllib.parse.urlsplit(path).query).get("secretPath", [""])[0]
        for path in api.requests
        if "/v3/secrets/raw/" in path
    ]


class FleetOpsRootReaderTests(unittest.TestCase):
    """The Fleet-OPS root route is its own reader, with its own binding and its own grant.

    The public fallback and the ingest heartbeat need names that live in Fleet-OPS.
    The recall reader's own scoped token must never stand in for that route,  and a
    missing binding must name the unavailable source instead of failing quietly.
    """

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = pathlib.Path(temporary.name).resolve()
        self.project = str(uuid.uuid4())
        # This route reads the folder its own grant covers:  a token names one grant.
        self.api = ScopedReadAPI(
            {"TEI_URL": "https://tei.example.invalid"},
            project=self.project,
            path=core.FLEET_OPS_FOLDER,
        )
        self.api.__enter__()
        self.addCleanup(self.api.__exit__, None, None, None)
        self.env = {
            "HOME": str(self.home),
            "PATH": str(self.home),
            "INFISICAL_TOKEN": self.api.token,
            "INFISICAL_FLEET_OPS_PROJECT_ID": self.project,
            "INFISICAL_ENVIRONMENT": "prod",
        }
        # This route's API base stays pinned to the shared client's default and honours
        # no base name of its own,  so the test moves that default to its own fake
        # server instead of putting a base in the environment.
        self.base = mock.patch.object(fi, "API_BASE", self.api.env["FLEET_SECRETS_API"])
        self.base.start()
        self.addCleanup(self.base.stop)
        # The root reader takes its token from its own store, and the store is the
        # only source it may use:  the general ambient binding is a wider grant than
        # this one, so it never stands in for it.  The store is stubbed here so a
        # test never reads the host's own credential store.
        self.store = mock.patch.object(
            fi, "token_from_store", return_value=(self.api.token, "ok")
        )
        self.store.start()
        self.addCleanup(self.store.stop)

    def test_the_root_route_reads_the_fleet_ops_project_with_its_own_binding(self):
        with mock.patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(
                core.fleet_ops_many(["TEI_URL", "NOT_THERE"]),
                {"TEI_URL": "https://tei.example.invalid"},
            )
            self.assertEqual(
                core.fleet_ops_secret("TEI_URL"), "https://tei.example.invalid"
            )
        self.assertTrue(any("workspaceId=" + self.project in path for path in self.api.requests))
        asked = folders_asked_for(self.api)
        self.assertTrue(asked)
        self.assertEqual(set(asked), {core.FLEET_OPS_FOLDER})

    def test_the_fleet_ops_route_asks_for_its_own_folder_and_not_the_project_root(self):
        # The Fleet-OPS project root is an alias layer:  a name at the root comes back
        # as an unexpanded reference,  which the shared client refuses.  The route
        # names the folder where its literal lives,  and this pins that,  so a change
        # back to the root cannot pass quietly.
        self.assertNotEqual(core.FLEET_OPS_FOLDER, "/")
        with mock.patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(
                core.fleet_ops_many(["TEI_URL"]), {"TEI_URL": "https://tei.example.invalid"}
            )
        asked = folders_asked_for(self.api)
        self.assertTrue(asked)
        self.assertEqual(set(asked), {core.FLEET_OPS_FOLDER})
        self.assertNotIn("/", asked)

    def test_the_store_token_is_the_one_the_read_runs_under(self):
        # The store is the authority:  with no token bound in the environment at all,
        # the reader still reads, because the token comes from its own store.
        asked = []

        def fake_store(account, env=None, home=None):
            asked.append(account)
            return (self.api.token, "ok")

        env = {key: value for key, value in self.env.items() if key != "INFISICAL_TOKEN"}
        with (
            mock.patch.object(fi, "token_from_store", fake_store),
            mock.patch.dict(os.environ, env, clear=True),
        ):
            self.assertEqual(
                core.fleet_ops_many(["TEI_URL"]), {"TEI_URL": "https://tei.example.invalid"}
            )
        self.assertEqual(asked, [core.FLEET_OPS_TOKEN_ACCOUNT])

    def test_the_recall_token_is_never_a_fallback_for_the_fleet_ops_route(self):
        env = {
            key: value
            for key, value in self.env.items()
            if key != "INFISICAL_TOKEN"
        }
        env["FLEET_RECALL_INFISICAL_TOKEN"] = self.api.token
        env["FLEET_RAG_INFISICAL_PROJECT"] = self.project
        with (
            mock.patch.object(fi, "token_from_store", return_value=("", "no-token")),
            mock.patch.dict(os.environ, env, clear=True),
        ):
            self.assertEqual(core.fleet_ops_many(["TEI_URL"]), {})
        self.assertEqual([path for path in self.api.requests if "/v3/secrets/raw/" in path], [])

    def test_an_environment_base_cannot_redirect_this_route(self):
        # The route names its provider in code,  so a base under any environment name
        # never moves the read to another origin:  the read still lands on the route's
        # own provider,  and the fake answers it.
        env = {
            **self.env,
            "FLEET_RAG_INFISICAL_API": "https://ignored.example.invalid/api",
            "INFISICAL_FLEET_OPS_API": "https://ignored.example.invalid/api",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(
                core.fleet_ops_many(["TEI_URL"]), {"TEI_URL": "https://tei.example.invalid"}
            )
        self.assertTrue(any("/v3/secrets/raw/" in path for path in self.api.requests))

    def test_a_missing_binding_names_the_unavailable_source(self):
        env = {key: value for key, value in self.env.items() if key != "INFISICAL_TOKEN"}
        stderr = io.StringIO()
        with (
            mock.patch.object(fi, "token_from_store", return_value=("", "no-token")),
            mock.patch.dict(os.environ, env, clear=True),
            redirect_stderr(stderr),
        ):
            self.assertEqual(core.fleet_ops_many(["TEI_URL"]), {})
        self.assertIn(core.FLEET_OPS_TOKEN_ACCOUNT, stderr.getvalue())
        self.assertNotIn(self.api.token, stderr.getvalue())

    def test_an_invalid_name_never_reaches_the_provider(self):
        with mock.patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(core.fleet_ops_many([]), {})
            self.assertEqual(core.fleet_ops_many([""]), {})
            self.assertIsNone(core.fleet_ops_secret(""))
        self.assertEqual(self.api.requests, [])


class ExplodingHttp:
    """Stands in for core.http_json and fails the test if anything reaches the network."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, url, body=None, headers=None, method=None, timeout=None, retries=None):
        self.calls.append(url)
        raise AssertionError(f"unexpected network call to {url}")


class NamedOptionalFleetOpsTests(unittest.TestCase):
    """Optional root reads use the real scoped client without a secrets executable."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = pathlib.Path(temporary.name).resolve()
        self.project = str(uuid.uuid4())
        # Two routes,  two grants:  the recall reader's own project root,  and the
        # Fleet-OPS folder its own grant covers.  A token names one grant,  so the
        # fake holds one token per folder and answers the grant that was presented.
        self.api = ScopedReadAPI(
            {"TEI_URL": "https://tei.example.invalid"},
            project=self.project,
            grants={core.FLEET_OPS_FOLDER: {}},
        )
        self.api.__enter__()
        self.addCleanup(self.api.__exit__, None, None, None)
        # The recall reader binds its own scoped token and its own project; another
        # consumer's binding is another purpose and never a substitute for this one.
        self.env = {
            "HOME": str(self.home),
            "PATH": str(self.home),
            "FLEET_RECALL_INFISICAL_TOKEN": self.api.token,
            "FLEET_RAG_INFISICAL_PROJECT": self.project,
            "FLEET_RAG_INFISICAL_API": self.api.env["FLEET_SECRETS_API"],
            "INFISICAL_ENVIRONMENT": "prod",
        }
        # The Fleet-OPS root route is a different binding:  its own token and its own
        # project id.  The recall reader's scoped token is never a fallback for it.
        self.fleet_ops_env = {
            **self.env,
            "INFISICAL_TOKEN": self.api.token_for(core.FLEET_OPS_FOLDER),
            "INFISICAL_FLEET_OPS_PROJECT_ID": self.project,
        }
        # The Fleet-OPS root route takes its token from its own store, and the store
        # is the only source it may use;  the store is stubbed so the test never reads
        # the host's own credential store.
        self.store = mock.patch.object(
            fi,
            "token_from_store",
            return_value=(self.api.token_for(core.FLEET_OPS_FOLDER), "ok"),
        )
        self.store.start()
        self.addCleanup(self.store.stop)
        # The Fleet-OPS route's API base stays pinned to the shared client's default and
        # honours no base name of its own,  so the test moves that default to its own
        # fake server instead of putting a base in the environment.
        self.base = mock.patch.object(fi, "API_BASE", self.api.env["FLEET_SECRETS_API"])
        self.base.start()
        self.addCleanup(self.base.stop)

    def test_many_preserves_present_subset_through_real_named_reader_without_a_binary(self):
        import fleet_infisical as shared

        real_popen = subprocess.Popen
        with (
            mock.patch.dict(os.environ, self.env, clear=True),
            mock.patch.object(shutil, "which", side_effect=AssertionError("no executable discovery")),
            mock.patch.object(subprocess, "run", side_effect=AssertionError("no CLI subprocess")),
            mock.patch.object(shared.subprocess, "Popen", wraps=real_popen) as worker,
        ):
            got = core.infisical_many(["TEI_URL", "NOT_THERE"])
        self.assertEqual(got, {"TEI_URL": "https://tei.example.invalid"})
        self.assertEqual(worker.call_count, 1)
        self.assertEqual(worker.call_args.kwargs["env"], {"PATH": os.defpath})
        self.assertTrue(self.api.token not in repr(worker.call_args.args))
        self.assertEqual(len(self.api.requests), 3)
        self.assertTrue(any("/raw/TEI_URL?" in path for path in self.api.requests))
        self.assertTrue(any("/raw/NOT_THERE?" in path for path in self.api.requests))

    def test_single_get_and_many_preserve_raw_values_and_reserved_names(self):
        # The reader never rewrites a value: the single-name helper returns exactly what
        # the many-name reader returns, byte for byte.
        self.api.values["INFISICAL_EXAMPLE"] = "  fixture-value\n"
        with mock.patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(
                core.infisical_many(["INFISICAL_EXAMPLE"]),
                {"INFISICAL_EXAMPLE": "  fixture-value\n"},
            )
            self.assertEqual(core.infisical_secret_get("INFISICAL_EXAMPLE"), "  fixture-value\n")
            self.assertEqual(core.infisical_secret("INFISICAL_EXAMPLE"), "  fixture-value\n")
            self.assertIsNone(core.infisical_secret_get("NOT_THERE"))

    def test_empty_or_invalid_selection_does_no_provider_work(self):
        for names in ([], [""], ["bad-name"], ["TEI_URL\n"], [object()]):
            with self.subTest(names=names), mock.patch.dict(os.environ, self.env, clear=True):
                self.assertEqual(core.infisical_many(names), {})
        with mock.patch.dict(os.environ, self.env, clear=True):
            self.assertIsNone(core.infisical_secret_get(""))
            self.assertIsNone(core.infisical_secret_get("bad-name"))
        self.assertEqual(self.api.requests, [])

    def test_no_default_binding_never_substitutes_another_purpose(self):
        env = {
            key: value for key, value in self.env.items() if key != "FLEET_RECALL_INFISICAL_TOKEN"
        }
        for binding in (
            "INFISICAL_TOKEN",
            "INFISICAL_AI_FLEET_COORDINATOR_TOKEN",
            "INFISICAL_WRITE_TOKEN",
            "FLEET_KNOBS_INFISICAL_TOKEN",
        ):
            with self.subTest(binding=binding), mock.patch.dict(
                os.environ, {**env, binding: self.api.token}, clear=True
            ):
                self.assertEqual(core.infisical_many(["TEI_URL"]), {})
                self.assertIsNone(core.infisical_secret_get("TEI_URL"))
        with (
            mock.patch.dict(
                os.environ,
                {**env, "FLEET_RECALL_INFISICAL_TOKEN_FILE": str(self.home / "not-this-reader.env")},
                clear=True,
            ),
            mock.patch.object(core, "_read_token_file", side_effect=AssertionError("foreign file")),
        ):
            self.assertEqual(core.infisical_many(["TEI_URL"]), {})
        self.assertEqual(self.api.requests, [])

    def test_recall_project_provider_and_broad_path_declarations_do_not_change_this_route(self):
        # The reader's own project and API are its configuration; another project's
        # declaration and a broad read-path declaration do not move this route.
        env = {
            **self.env,
            "INFISICAL_FLEET_OPS_PROJECT_ID": str(uuid.uuid4()),
            "INFISICAL_READ_PATHS": "/,/another-purpose",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(
                core.infisical_many(["TEI_URL"]), {"TEI_URL": "https://tei.example.invalid"}
            )
        self.assertTrue(any("workspaceId=" + self.project in path for path in self.api.requests))

    def test_existing_default_project_id_file_is_metadata_not_another_token_source(self):
        # The retired default-project file is neither a project source nor a token
        # source: it names another project, and the read still runs on this reader's own.
        metadata = self.home / ".simple-tools" / "fleet-ops-project-id"
        metadata.parent.mkdir()
        metadata.write_text(str(uuid.uuid4()) + "\n")
        with mock.patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(
                core.infisical_many(["TEI_URL"]), {"TEI_URL": "https://tei.example.invalid"}
            )
        self.assertTrue(any("workspaceId=" + self.project in path for path in self.api.requests))

    def test_missing_or_malformed_own_project_never_reaches_a_secret_read(self):
        # The reader discovers no default project: its own project is its configuration,
        # and a project it cannot use is refused by the grant check before any read.
        env = {
            key: value for key, value in self.env.items() if key != "FLEET_RAG_INFISICAL_PROJECT"
        }
        for extra in ({}, {"FLEET_RAG_INFISICAL_PROJECT": "not-a-project-id"}):
            with self.subTest(extra=extra), mock.patch.dict(
                os.environ, {**env, **extra}, clear=True
            ):
                self.assertEqual(core.infisical_many(["TEI_URL"]), {})
            self.assertEqual(
                [path for path in self.api.requests if "/v3/secrets/raw/" in path], []
            )

    def test_explicit_null_expiry_read_only_binding_reads_named_value(self):
        self.api.metadata_override = {"expiresAt": None}
        with mock.patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(core.infisical_many(["TEI_URL"]), {"TEI_URL": "https://tei.example.invalid"})
        self.assertEqual(len(self.api.requests), 2)
        self.assertEqual(self.api.requests[0], "/api/v2/service-token")

    def test_real_verifier_refuses_other_scopes_write_permissions_and_invalid_expiry(self):
        for metadata in (
            {"workspace": str(uuid.uuid4())},
            {"scopes": [{"environment": "prod", "secretPath": "/another-purpose"}]},
            {"scopes": [{"environment": "staging", "secretPath": "/"}]},
            {"permissions": ["read", "write"]},
            {"expiresAt": None, "permissions": ["read", "write"]},
            {"expiresAt": None, "workspace": str(uuid.uuid4())},
            {"expiresAt": "invalid"},
            {"expiresAt": "2000-01-01T00:00:00Z"},
            {"expiresAt": "2099-01-01T00:00:00"},
        ):
            self.api.metadata_override = metadata
            self.api.requests.clear()
            with self.subTest(metadata=metadata), mock.patch.dict(os.environ, self.env, clear=True):
                self.assertEqual(core.infisical_many(["TEI_URL"]), {})
            self.assertEqual(self.api.requests, ["/api/v2/service-token"])

    def test_provider_failure_returns_empty_without_a_cli_fallback(self):
        self.api.status = 503
        with mock.patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(core.infisical_many(["TEI_URL"]), {})
        self.assertEqual(self.api.requests, ["/api/v2/service-token"])

    def test_public_fallback_resolves_its_missing_environment_values_through_the_real_reader(self):
        from fleet_rag import public_fallback

        expected = {
            "RECALL_API_TOKEN": "fixture-api-value",
            "CF_ACCESS_CLIENT_ID": "fixture-access-id",
            "CF_ACCESS_CLIENT_SECRET": "fixture-access-value",
        }
        self.api.set_values(
            core.FLEET_OPS_FOLDER,
            {
                public_fallback.PUBLIC_INFISICAL_NAMES[key]: value
                for key, value in expected.items()
            },
        )
        with mock.patch.dict(os.environ, self.fleet_ops_env, clear=True):
            self.assertEqual(public_fallback.public_credentials(), expected)
        self.assertEqual(len(self.api.requests), 4)

    def test_public_fallback_missing_subset_uses_one_worker_and_no_second_diagnostic_read(self):
        from fleet_rag import public_fallback
        import fleet_infisical as shared

        self.api.set_values(
            core.FLEET_OPS_FOLDER,
            {
                "RECALL_API_TOKEN": "fixture-api-value",
                public_fallback.PUBLIC_INFISICAL_NAMES["CF_ACCESS_CLIENT_ID"]: "fixture-access-id",
            },
        )
        real_popen = subprocess.Popen
        with (
            mock.patch.dict(os.environ, self.fleet_ops_env, clear=True),
            mock.patch.object(shared.subprocess, "Popen", wraps=real_popen) as worker,
            mock.patch.object(core, "http_json", side_effect=AssertionError("public request without credentials")),
        ):
            with self.assertRaisesRegex(core.FleetRagError, "needs CF_ACCESS_CLIENT_SECRET --"):
                public_fallback.call_public("recall_stats", {})
        self.assertEqual(worker.call_count, 1)
        self.assertEqual(self.api.requests.count("/api/v2/service-token"), 1)
        self.assertEqual(len(self.api.requests), 4)

    def test_ingest_heartbeat_uses_the_real_reader_and_remains_optional(self):
        from fleet_rag import ingest

        url = "https://heartbeat.example.invalid/ping"
        self.api.values_for(core.FLEET_OPS_FOLDER)[ingest.HEARTBEAT_KEY] = url
        with (
            mock.patch.dict(os.environ, self.fleet_ops_env, clear=True),
            mock.patch.object(ingest.urllib.request, "urlopen") as heartbeat,
        ):
            ingest._heartbeat()
            heartbeat.assert_called_once_with(url, timeout=10)
            heartbeat.reset_mock()
            del self.api.values_for(core.FLEET_OPS_FOLDER)[ingest.HEARTBEAT_KEY]
            ingest._heartbeat()
            heartbeat.assert_not_called()


class OptionalReaderCompatibilityTests(unittest.TestCase):
    def test_actual_import_of_partial_helpers_is_unavailable_before_any_reader_call(self):
        scripts = pathlib.Path(__file__).resolve().parents[2]
        helper = (
            "from pathlib import Path\n"
            "DEFAULT_PROJECT = 'fleet-ops'\n"
            "class SecretsError(Exception): pass\n"
            "def unavailable(*args, **kwargs):\n"
            "    Path(__file__).with_name('called').touch()\n"
            "    raise AssertionError('incompatible helper called')\n"
            "home_dir = infisical_project_id = bounded_fetch_project = unavailable\n"
        )
        variants = ["del " + name for name in (
            "DEFAULT_PROJECT", "SecretsError", "home_dir", "infisical_project_id", "bounded_fetch_project"
        )] + [
            "home_dir = None", "infisical_project_id = None", "bounded_fetch_project = None",
            "SecretsError = 3", "SecretsError = BaseException", "DEFAULT_PROJECT = None",
            "DEFAULT_PROJECT = ''",
            "DEFAULT_PROJECT = 'wrong-project'", "DEFAULT_PROJECT = 'ai-fleet-coordinator'",
        ]
        program = (
            "import json,sys;sys.path[:0]=sys.argv[1:];"
            "from fleet_rag import core;"
            "print(json.dumps(core.infisical_many(['TEI_URL'])))"
        )
        for variant in variants:
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as tmp:
                pathlib.Path(tmp, "fleet_infisical.py").write_text(helper + variant + "\n")
                result = subprocess.run(
                    [sys.executable, "-I", "-B", "-c", program, tmp, str(scripts)],
                    env={"PATH": os.defpath, "HOME": tmp, "INFISICAL_TOKEN": SERVICE_TOKEN},
                    cwd=tmp, capture_output=True, text=True, timeout=10,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {})
                self.assertFalse(pathlib.Path(tmp, "called").exists())


class CleanEnvironmentTests(unittest.TestCase):
    """A machine with only the five variables set: no Infisical, no handoff file."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # A handoff path that deliberately does not exist.
        self.absent = pathlib.Path(self.tmp.name) / "no-such-handoff"
        self.http = ExplodingHttp()
        patcher = mock.patch.object(core, "http_json", self.http)
        patcher.start()
        self.addCleanup(patcher.stop)
        no_binding = mock.patch.object(core, "read_token_binding", lambda: None)
        no_binding.start()
        self.addCleanup(no_binding.stop)

    def env(self, **extra: str) -> dict[str, str]:
        return {**BYO, "FLEET_RAG_HANDOFF_FILE": str(self.absent), **extra}

    def test_five_env_vars_are_enough_for_reads(self) -> None:
        with mock.patch.dict(os.environ, self.env(), clear=True):
            cfg = core.load_config()
        for key, value in BYO.items():
            self.assertEqual(cfg[key], value)
        self.assertEqual(self.http.calls, [], "load_config must not call Infisical")

    def test_five_env_vars_are_enough_for_writes(self) -> None:
        with mock.patch.dict(os.environ, self.env(), clear=True):
            cfg = core.load_config(need_write=True)
        self.assertEqual(cfg["QDRANT_API_KEY"], BYO["QDRANT_API_KEY"])
        self.assertEqual(self.http.calls, [])

    def test_complete_environment_ignores_unrelated_generic_service_token(self) -> None:
        with (mock.patch.dict(os.environ, self.env(INFISICAL_TOKEN="st." + "x" * 32), clear=True),
              mock.patch.object(core, "infisical_many", side_effect=AssertionError("unexpected fetch"))):
            cfg = core.load_config()
        self.assertEqual({key: cfg[key] for key in BYO}, BYO)
        self.assertEqual(self.http.calls, [])

    def test_optional_keys_are_absent_not_fatal(self) -> None:
        with mock.patch.dict(os.environ, self.env(), clear=True):
            cfg = core.load_config()
        for key in core.OPTIONAL_KEYS:
            self.assertNotIn(key, cfg)
        self.assertFalse(core.rerank_configured(cfg))
        self.assertEqual(self.http.calls, [])

    def test_extra_key_from_environment(self) -> None:
        with mock.patch.dict(os.environ, self.env(SOMETHING_ELSE="x"), clear=True):
            cfg = core.load_config(extra=("SOMETHING_ELSE",))
        self.assertEqual(cfg["SOMETHING_ELSE"], "x")
        self.assertEqual(self.http.calls, [])

    def test_missing_required_key_names_it_without_values(self) -> None:
        env = self.env()
        env.pop("TEI_URL")
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(core.FleetRagError) as ctx:
                core.load_config()
        message = str(ctx.exception)
        self.assertIn("TEI_URL", message)
        self.assertNotIn(BYO["TEI_API_KEY"], message)
        self.assertEqual(self.http.calls, [])

    def test_no_identity_without_a_handoff_file(self) -> None:
        with mock.patch.dict(os.environ, self.env(), clear=True):
            self.assertEqual(core._identity("INFISICAL_SHARED"), (None, None))
            self.assertIsNone(core.infisical_login())
        self.assertEqual(self.http.calls, [])


class ScopedReaderFallbackTests(unittest.TestCase):
    """The Mac path:  env first, then the reader's own scoped service token."""

    def test_many_returns_only_present_names(self) -> None:
        found = {"TEI_URL": "https://tei.example.invalid"}
        with mock.patch.object(core, "infisical_fetch", return_value=found):
            got = core.infisical_many(["TEI_URL", "NOT_THERE"])
        self.assertEqual(got, {"TEI_URL": "https://tei.example.invalid"})

    def test_identity_never_falls_back_to_another_reader(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(core._identity("INFISICAL_SHARED"), (None, None))
            self.assertEqual(core._identity("INFISICAL_OTHER"), (None, None))

    def test_identity_environment_beats_the_reader(self) -> None:
        env = {"INFISICAL_SHARED_CLIENT_ID": "cid-env", "INFISICAL_SHARED_CLIENT_SECRET": "sec-env"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(core._identity("INFISICAL_SHARED"), (None, None))

    def test_missing_binding_is_just_absent(self) -> None:
        with mock.patch.object(core, "infisical_fetch", side_effect=core.FleetRagError("no token")):
            self.assertEqual(core.infisical_many(["TEI_URL"]), {})
            self.assertIsNone(core.infisical_secret("TEI_URL"))

    def test_failing_read_is_just_absent(self) -> None:
        with mock.patch.object(core, "infisical_fetch", side_effect=core.FleetRagError("boom")):
            self.assertEqual(core.infisical_many(["TEI_URL"]), {})

    def test_missing_config_does_not_borrow_a_foreign_project_loader(self) -> None:
        with (mock.patch.dict(os.environ, {"QDRANT_API_KEY": "k"}, clear=True),
              mock.patch.object(core, "infisical_many", side_effect=AssertionError("foreign fallback"))):
            with self.assertRaises(core.FleetRagError):
                core.load_config()


class OverrideTests(unittest.TestCase):
    """FLEET_RAG_* overrides, with the owner's values as the fallback."""

    def test_defaults_when_unset(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(core.infisical_api(), core.INFISICAL_API)
            self.assertEqual(core.infisical_project(), core.SHARED_PROJECT)
            self.assertEqual(core.infisical_env(), core.SHARED_ENV)
            self.assertIsNone(core.handoff_file())

    def test_api_base_env_names_do_not_change_the_effective_base(self) -> None:
        # AFC-881:  an env-set base under any of the three historical names must
        # not move a bearer-token read to another origin.  The shared client's
        # built-in default is the only base, on the recall reader and in the
        # shared client itself.
        env = {
            "FLEET_SECRETS_API": "https://evil.example.invalid/api",
            "FLEET_RAG_INFISICAL_API": "https://evil.example.invalid/api",
            "INFISICAL_FLEET_OPS_API": "https://evil.example.invalid/api",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(core.infisical_api(), core.INFISICAL_API)
            self.assertEqual(fi._provider_base(env), fi.API_BASE)
            self.assertEqual(fi._provider_base(env, strict=True), fi.API_BASE)
            self.assertEqual(fi._write_provider(env), fi.API_BASE)

    def test_environment_overrides(self) -> None:
        env = {
            "FLEET_RAG_INFISICAL_API": "https://infisical.example.invalid/api/",
            "FLEET_RAG_INFISICAL_PROJECT": "proj-1234",
            "FLEET_RAG_INFISICAL_ENV": "prod",
            "FLEET_RAG_HANDOFF_FILE": "~/elsewhere/creds",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            # The API base is the one value the environment cannot override
            # (AFC-881):  it stays pinned to the shared default even when
            # FLEET_RAG_INFISICAL_API names another origin.
            self.assertEqual(core.infisical_api(), core.INFISICAL_API)
            self.assertEqual(core.infisical_project(), "proj-1234")
            self.assertEqual(core.infisical_env(), "prod")
            self.assertEqual(
                core.handoff_file(), pathlib.Path(os.path.expanduser("~/elsewhere/creds"))
            )

    def test_non_prod_env_is_refused(self) -> None:
        for slug in ("dev", "staging", "DEV", "production"):
            with mock.patch.dict(os.environ, {"FLEET_RAG_INFISICAL_ENV": slug}, clear=True):
                with self.assertRaises(core.FleetRagError, msg=slug):
                    core.infisical_env()

    def test_empty_override_falls_back_to_default(self) -> None:
        env = {
            "FLEET_RAG_INFISICAL_PROJECT": "",
            "FLEET_RAG_INFISICAL_ENV": "",
            "FLEET_RAG_INFISICAL_API": "",
            "FLEET_RAG_HANDOFF_FILE": "",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(core.infisical_project(), core.SHARED_PROJECT)
            self.assertEqual(core.infisical_env(), core.SHARED_ENV)
            self.assertEqual(core.infisical_api(), core.INFISICAL_API)
            self.assertIsNone(core.handoff_file())

    def test_identity_read_from_overridden_handoff_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "creds"
            path.write_text(
                'INFISICAL_SHARED_CLIENT_ID="cid-1"\n'
                "INFISICAL_SHARED_CLIENT_SECRET='placeholder-1'\n"
            )
            with mock.patch.dict(os.environ, {"FLEET_RAG_HANDOFF_FILE": str(path)}, clear=True):
                self.assertEqual(core._identity("INFISICAL_SHARED"), (None, None))

    def test_login_and_fetch_use_the_pinned_infisical(self) -> None:
        project = str(uuid.uuid4())
        with ScopedReadAPI({"TEI_RERANK_URL": "https://rr"}, project=project) as api:
            # The base is pinned to the shared client's default (AFC-881),  so
            # the test moves that default to its fake server in code and sets
            # the old environment name to an origin that must be ignored.
            base = mock.patch.object(fi, "API_BASE", api.env["FLEET_SECRETS_API"])
            base.start()
            self.addCleanup(base.stop)
            env = {**BYO, "FLEET_RECALL_INFISICAL_TOKEN": api.token,
                   "FLEET_RAG_INFISICAL_API": "https://ignored.example.invalid/api",
                   "FLEET_RAG_INFISICAL_PROJECT": project, "FLEET_RAG_INFISICAL_ENV": "prod"}
            with mock.patch.dict(os.environ, env, clear=True):
                cfg = core.load_config()
            self.assertEqual(cfg["TEI_RERANK_URL"], "https://rr")
            self.assertEqual(api.requests[0], "/api/v2/service-token")
            values = [url for url in api.requests if "/secrets/raw/" in url]
            self.assertEqual(len(values), len(core.OPTIONAL_KEYS))
            self.assertTrue(any("/raw/TEI_RERANK_URL?" in url for url in values))
            self.assertTrue(all("workspaceId=" + project in url for url in values))
            self.assertTrue(all("environment=prod" in url and "secretPath=%2F" in url for url in values))
            self.assertTrue(all(core.SHARED_PROJECT not in url for url in values))


@unittest.skipUnless(shutil.which("rsync"), "standalone installer requires rsync")
class StandaloneScopedReaderTests(unittest.TestCase):
    def test_installed_recall_verifies_real_scoped_reads_and_replaces_only_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp) / "home"
            home.mkdir()
            stable = home / "apps/fleet-rag"
            installer = pathlib.Path(__file__).resolve().parents[2] / "install-fleet-rag.sh"
            env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "FLEET_RAG_HOME": str(stable)}
            installed = subprocess.run(["bash", str(installer)], env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            # The installed reader ships the shared client.  The retired package and the
            # retired command are gone from it, and a host that still holds one loses it.
            client = stable / "fleet_infisical.py"
            shared = pathlib.Path(__file__).resolve().parents[2] / "fleet_infisical.py"
            self.assertEqual(client.read_bytes(), shared.read_bytes())
            self.assertFalse((stable / "fleet_secrets").exists())
            self.assertFalse((stable / "fleet-secrets").exists())
            client.write_text("# stale client must not ship\n")
            (stable / "state/keep").write_text("preserved")
            again = subprocess.run(["bash", str(installer)], env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(again.returncode, 0, again.stderr)
            self.assertEqual(client.read_bytes(), shared.read_bytes())
            self.assertEqual((stable / "state/keep").read_text(), "preserved")
            boot = (
                "import json,os,sys;sys.path.insert(0,sys.argv[1]);"
                "from fleet_rag import core;import fleet_infisical as verifier;"
                "verifier.API_BASE=os.environ['FLEET_SECRETS_API'];"
                "assert os.path.commonpath([sys.argv[1],verifier.__file__])==sys.argv[1];"
                "print(json.dumps(core.infisical_fetch({'RECALL_API_URL'})))"
            )
            with ScopedReadAPI({"RECALL_API_URL": "https://recall.invalid"}, project=core.SHARED_PROJECT) as api:
                child = {**env, "FLEET_RECALL_INFISICAL_TOKEN": api.token,
                         "FLEET_SECRETS_API": api.env["FLEET_SECRETS_API"],
                         "FLEET_RAG_INFISICAL_API": api.env["FLEET_SECRETS_API"]}
                ran = subprocess.run([sys.executable, "-I", "-B", "-c", boot, str(stable)],
                                     env=child, cwd=home, capture_output=True, text=True, timeout=15)
                self.assertEqual(ran.returncode, 0, ran.stderr)
                self.assertEqual(json.loads(ran.stdout), {"RECALL_API_URL": "https://recall.invalid"})
                self.assertEqual(len(api.requests), 2)
                self.assertEqual(api.requests[0], "/api/v2/service-token")
                self.assertTrue(api.requests[1].startswith("/api/v3/secrets/raw/RECALL_API_URL?"))
                store = home / "current-store"
                store.mkdir(mode=0o700)
                token_file = store / "recall.token"
                token_file.write_text(f"export FLEET_RECALL_INFISICAL_TOKEN='{api.token}'\n")
                token_file.chmod(0o600)
                file_child = {key: value for key, value in child.items()
                              if key != "FLEET_RECALL_INFISICAL_TOKEN"}
                file_child["FLEET_RECALL_INFISICAL_TOKEN_FILE"] = str(token_file)
                api.requests.clear()
                from_file = subprocess.run(
                    [sys.executable, "-I", "-B", "-c", boot, str(stable)],
                    env=file_child, cwd=home, capture_output=True, text=True, timeout=15,
                )
                self.assertEqual(from_file.returncode, 0, from_file.stderr)
                self.assertEqual(json.loads(from_file.stdout), {"RECALL_API_URL": "https://recall.invalid"})
                self.assertEqual(len(api.requests), 2)
                retired = home / ".secrets" / "fleet-recall-infisical.env"
                retired.parent.mkdir(mode=0o700)
                retired.write_text(api.token)
                retired.chmod(0o600)
                api.requests.clear()
                unbound = subprocess.run(
                    [sys.executable, "-I", "-B", "-c", boot, str(stable)],
                    env={key: value for key, value in file_child.items()
                         if key != "FLEET_RECALL_INFISICAL_TOKEN_FILE"},
                    cwd=home, capture_output=True, text=True, timeout=15,
                )
                self.assertNotEqual(unbound.returncode, 0)
                self.assertIn("FLEET_RECALL_INFISICAL_TOKEN", unbound.stderr)
                self.assertNotIn(api.token, unbound.stderr)
                self.assertEqual(api.requests, [])
                api.requests.clear()
                api.metadata_override["permissions"] = ["read", "write"]
                denied = subprocess.run([sys.executable, "-I", "-B", "-c", boot, str(stable)],
                                        env=child, cwd=home, capture_output=True, text=True, timeout=15)
                self.assertNotEqual(denied.returncode, 0)
                self.assertEqual(api.requests, ["/api/v2/service-token"])



class ReadTokenFileTests(unittest.TestCase):
    """Only explicit own bootstrap bindings; retired defaults never become a source."""

    TOKEN = SERVICE_TOKEN

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = pathlib.Path(self.tmp.name).resolve()
        self.store = self.home / "current-store"
        self.store.mkdir(mode=0o700)
        self.named = self.store / "recall.token"
        self.retired = self.home / ".secrets" / "fleet-recall-infisical.env"
        self.retired.parent.mkdir(mode=0o700)

    def write(self, path, text, mode=0o600):
        if path.exists():
            path.chmod(0o600)
        path.write_text(text)
        path.chmod(mode)
        return path

    def env(self, **extra):
        return {"HOME": str(self.home), **extra}

    def binding(self, **extra):
        with mock.patch.dict(os.environ, self.env(**extra), clear=True):
            return core.read_token_binding()

    def named_binding(self):
        return self.binding(FLEET_RECALL_INFISICAL_TOKEN_FILE=str(self.named))

    def test_retired_default_is_not_probed_read_or_counted_as_a_binding(self):
        self.write(self.retired, f"FLEET_RECALL_INFISICAL_TOKEN={self.TOKEN}\n")
        with mock.patch.object(core.os, "open", side_effect=AssertionError("implicit file probe")):
            self.assertIsNone(self.binding())
            self.assertFalse(core._read_token_bound(self.env()))
        with (mock.patch.dict(os.environ, {**self.env(), **BYO}, clear=True),
              mock.patch.object(core, "infisical_login", side_effect=AssertionError("offline auth"))):
            self.assertEqual(core.load_config(), BYO)

    def test_explicit_current_raw_assignment_and_read_only_files(self):
        for content in (self.TOKEN, f"FLEET_RECALL_INFISICAL_TOKEN={self.TOKEN}\n",
                        f"# own bootstrap\nexport FLEET_RECALL_INFISICAL_TOKEN='{self.TOKEN}'\n"):
            for mode in (0o600, 0o400):
                with self.subTest(mode=mode, assignment="=" in content):
                    self.write(self.named, content, mode)
                    self.assertEqual(self.named_binding(), self.TOKEN)

    def test_process_binding_wins_and_explicit_empty_never_falls_back(self):
        self.write(self.named, self.TOKEN)
        with mock.patch.object(core, "_open_read_token_file", side_effect=AssertionError("file fallback")):
            self.assertEqual(self.binding(FLEET_RECALL_INFISICAL_TOKEN=self.TOKEN,
                                         FLEET_RECALL_INFISICAL_TOKEN_FILE=str(self.retired)), self.TOKEN)
            with self.assertRaises(core.FleetRagError) as caught:
                self.binding(FLEET_RECALL_INFISICAL_TOKEN="",
                             FLEET_RECALL_INFISICAL_TOKEN_FILE=str(self.named))
            self.assertIn("FLEET_RECALL_INFISICAL_TOKEN", str(caught.exception))

    def test_explicit_retired_parent_alias_and_leaf_alias_refuse_before_content(self):
        self.write(self.retired, self.TOKEN)
        parent_alias = self.home / "alias-store"
        parent_alias.symlink_to(self.retired.parent, target_is_directory=True)
        leaf_alias = self.store / "alias.token"
        leaf_alias.symlink_to(self.retired)
        hard_alias = self.store / "hardlink.token"
        hard_alias.hardlink_to(self.retired)
        for path in (self.retired, parent_alias / self.retired.name, leaf_alias, hard_alias):
            with self.subTest(kind=path.name):
                with mock.patch.object(core.os, "read", side_effect=AssertionError("retired content read")):
                    with self.assertRaises(core.FleetRagError) as caught:
                        self.binding(FLEET_RECALL_INFISICAL_TOKEN_FILE=str(path))
                self.assertIn("FLEET_RECALL_INFISICAL_TOKEN_FILE", str(caught.exception))

    def test_empty_relative_missing_and_invalid_selectors_are_explicit_failures(self):
        for name in ("", "relative.token", str(self.store / "missing")):
            with self.subTest(kind=name.split("/")[-1]):
                with self.assertRaises(core.FleetRagError):
                    self.binding(FLEET_RECALL_INFISICAL_TOKEN_FILE=name)
        with self.assertRaises(core.FleetRagError):
            core.read_token_binding(self.env(FLEET_RECALL_INFISICAL_TOKEN_FILE="bad\x00name"))
        self.write(self.named, self.TOKEN)
        self.assertEqual(self.binding(FLEET_RECALL_INFISICAL_TOKEN_FILE="~/current-store/recall.token"), self.TOKEN)

    def test_file_and_store_custody_and_fifo_refuse_without_contents(self):
        self.write(self.named, self.TOKEN, 0o644)
        with self.assertRaises(core.FleetRagError):
            self.named_binding()
        self.named.chmod(0o600)
        self.store.chmod(0o770)
        with self.assertRaises(core.FleetRagError):
            self.named_binding()
        self.store.chmod(0o700)
        with mock.patch.object(core.os, "getuid", return_value=os.getuid() + 1):
            with self.assertRaises(core.FleetRagError):
                self.named_binding()
        self.named.unlink()
        os.mkfifo(self.named, 0o600)
        before = __import__("time").monotonic()
        with self.assertRaises(core.FleetRagError):
            self.named_binding()
        self.assertLess(__import__("time").monotonic() - before, 1)

    def test_shared_intermediate_ancestor_refuses_before_credential_content(self):
        shared = self.home / "shared-intermediate"
        shared.mkdir()
        protected = shared / "protected-store"
        protected.mkdir(mode=0o700)
        token_file = self.write(protected / "recall.token", self.TOKEN)
        for mode in (0o777, 0o1777):
            shared.chmod(mode)
            with self.subTest(mode=mode), mock.patch.object(
                core.os, "read", side_effect=AssertionError("shared ancestor allowed content read")
            ):
                with self.assertRaises(core.FleetRagError) as caught:
                    self.binding(FLEET_RECALL_INFISICAL_TOKEN_FILE=str(token_file))
                self.assertIn("protected store", str(caught.exception))

    def test_root_owned_sticky_tmp_anchor_allows_a_protected_store(self):
        anchor = pathlib.Path("/tmp")
        info = anchor.stat()
        if info.st_uid != 0 or not info.st_mode & stat.S_ISVTX:
            self.skipTest("this host has no root-owned sticky /tmp anchor")
        with tempfile.TemporaryDirectory(dir=anchor) as tmp:
            store = pathlib.Path(tmp) / "protected-store"
            store.mkdir(mode=0o700)
            token_file = self.write(store / "recall.token", self.TOKEN)
            self.assertEqual(
                self.binding(FLEET_RECALL_INFISICAL_TOKEN_FILE=str(token_file)), self.TOKEN
            )

    def test_bad_duplicate_unrelated_and_oversized_content_has_fixed_errors(self):
        for content in ("", "not-a-token", "OTHER=1\n",
                        self.TOKEN + "\n" + self.TOKEN,
                        f"FLEET_RECALL_INFISICAL_TOKEN={self.TOKEN}\nOTHER=value\n",
                        "x" * (core.READ_TOKEN_FILE_MAX + 1)):
            with self.subTest(length=len(content)):
                self.write(self.named, content)
                with self.assertRaises(core.FleetRagError) as caught:
                    self.named_binding()
                self.assertNotIn(self.TOKEN, str(caught.exception))
                self.assertIn("FLEET_RECALL_INFISICAL_TOKEN", str(caught.exception))

    def test_supplied_map_controls_presence_and_binding(self):
        self.write(self.named, self.TOKEN)
        supplied = self.env(FLEET_RECALL_INFISICAL_TOKEN_FILE=str(self.named))
        with mock.patch.dict(os.environ, {"FLEET_RECALL_INFISICAL_TOKEN": "unrelated-process-value"}, clear=True):
            self.assertTrue(core._read_token_bound(supplied))
            self.assertFalse(core._read_token_bound(self.env()))
            self.assertEqual(core.read_token_binding(supplied), self.TOKEN)

    def test_complete_environment_fills_optional_only_with_explicit_current_binding(self):
        self.write(self.named, self.TOKEN)
        env = {**self.env(), **BYO, "FLEET_RECALL_INFISICAL_TOKEN_FILE": str(self.named)}
        with (mock.patch.dict(os.environ, env, clear=True),
              mock.patch.object(core, "infisical_login", return_value=self.TOKEN) as login,
              mock.patch.object(core, "infisical_fetch", return_value={"TEI_RERANK_URL": "https://r.invalid"})):
            self.assertEqual(core.load_config()["TEI_RERANK_URL"], "https://r.invalid")
        login.assert_called_once()
        env.pop("FLEET_RECALL_INFISICAL_TOKEN_FILE")
        with (mock.patch.dict(os.environ, env, clear=True),
              mock.patch.object(core, "infisical_login", side_effect=AssertionError("offline auth"))):
            self.assertNotIn("TEI_RERANK_URL", core.load_config())


class PrimaryBindingTests(unittest.TestCase):
    def test_oversized_iterator_stops_at_shared_limit_before_provider_access(self):
        consumed = []

        def requested_names():
            for index in range(1025):
                consumed.append(index)
                yield f"KEY_{index}"
            raise AssertionError("the caller consumed beyond the shared reader's cap")

        with ScopedReadAPI({}, project=str(uuid.uuid4())) as api:
            env = {
                "FLEET_RECALL_INFISICAL_TOKEN": api.token,
                "FLEET_RAG_INFISICAL_PROJECT": api.project,
                "FLEET_RAG_INFISICAL_API": api.env["FLEET_SECRETS_API"],
            }
            with mock.patch.dict(os.environ, env, clear=True):
                with self.assertRaises(core.FleetRagError) as caught:
                    core.infisical_fetch(requested_names())
            self.assertEqual(len(consumed), 1025)
            self.assertIn("bounded-read-invalid", str(caught.exception))
            self.assertEqual(api.requests, [])

    def test_empty_iterator_remains_offline_without_an_own_binding(self):
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(
                core, "read_token_binding", side_effect=AssertionError("empty read used auth")
            ),
        ):
            self.assertEqual(core.infisical_fetch(iter(())), {})

    def test_missing_own_binding_cannot_become_a_project_env_fallback(self):
        import fleet_infisical as shared
        with tempfile.TemporaryDirectory() as tmp, ScopedReadAPI({"TEI_URL": "https://tei.invalid"}, project=str(uuid.uuid4())) as api:
            env = {"HOME": tmp, "FLEET_RAG_INFISICAL_PROJECT": api.project,
                   "FLEET_RAG_INFISICAL_API": api.env["FLEET_SECRETS_API"],
                   "INFISICAL_TOKEN": api.token, "INFISICAL_AI_FLEET_COORDINATOR_TOKEN": api.token,
                   "INFISICAL_WRITE_TOKEN": api.token, "FLEET_KNOBS_INFISICAL_TOKEN": api.token}
            with (mock.patch.dict(os.environ, env, clear=True),
                  mock.patch.object(shared, "bounded_fetch_project", wraps=shared.bounded_fetch_project) as called):
                with self.assertRaises(core.FleetRagError) as caught:
                    core.infisical_fetch(("TEI_URL",))
                self.assertIn("FLEET_RECALL_INFISICAL_TOKEN", str(caught.exception))
                called.assert_not_called()
            self.assertEqual(api.requests, [])

    def test_real_primary_worker_uses_own_project_root_named_read_and_scope_verifier(self):
        import fleet_infisical as shared
        project = str(uuid.uuid4())
        with ScopedReadAPI({"TEI_URL": "https://tei.invalid"}, project=project) as api:
            # The base is pinned to the shared client's default (AFC-881),  so
            # the test moves that default to its fake server in code instead of
            # putting a base in the environment.
            base = mock.patch.object(fi, "API_BASE", api.env["FLEET_SECRETS_API"])
            base.start()
            self.addCleanup(base.stop)
            env = {"FLEET_RECALL_INFISICAL_TOKEN": api.token, "FLEET_RAG_INFISICAL_PROJECT": project,
                   "FLEET_RAG_INFISICAL_API": "https://ignored.example.invalid/api",
                   "INFISICAL_READ_PATHS": "/,/other", "INFISICAL_TOKEN": "unrelated-ambient"}
            with (mock.patch.dict(os.environ, env, clear=True),
                  mock.patch.object(shared, "bounded_fetch_project", wraps=shared.bounded_fetch_project) as called):
                self.assertEqual(core.infisical_fetch(("TEI_URL",)), {"TEI_URL": "https://tei.invalid"})
            args, kwargs = called.call_args
            self.assertEqual(args[0:2], (project, "/"))
            self.assertEqual(args[2]["INFISICAL_READ_PATHS"], "/")
            self.assertNotIn("INFISICAL_TOKEN", args[2])
            self.assertEqual((kwargs["token"], kwargs["timeout"]), (api.token, 30.0))
            self.assertEqual(len(api.requests), 2)
            api.metadata_override = {"expiresAt": None}
            api.requests.clear()
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(core.infisical_fetch(("TEI_URL",)), {"TEI_URL": "https://tei.invalid"})
            self.assertEqual(len(api.requests), 2)
            for change in (
                {"permissions": ["read", "write"]},
                {"expiresAt": None, "permissions": ["read", "write"]},
                {"expiresAt": None, "workspace": str(uuid.uuid4())},
                {"expiresAt": "invalid"},
                {"expiresAt": "2099-01-01T00:00:00"},
                {"expiresAt": "2000-01-01T00:00:00Z"},
                {"workspace": str(uuid.uuid4())},
                {"scopes": [{"environment": "dev", "secretPath": "/"}]},
                {"scopes": [{"environment": "prod", "secretPath": "/other"}]},
            ):
                api.metadata_override = change
                api.requests.clear()
                with mock.patch.dict(os.environ, env, clear=True):
                    with self.assertRaises(core.FleetRagError):
                        core.infisical_fetch(("TEI_URL",))
                self.assertEqual(api.requests, ["/api/v2/service-token"])

            api.metadata_override = {}
            for bad_value in (None, "${UNRESOLVED}"):
                api.values["TEI_URL"] = bad_value
                api.requests.clear()
                with mock.patch.dict(os.environ, env, clear=True):
                    with self.assertRaises(core.FleetRagError):
                        core.infisical_fetch(("TEI_URL",))
                self.assertEqual(len(api.requests), 2)


if __name__ == "__main__":
    unittest.main()
