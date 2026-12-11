"""Unit tests for fleet_rag.deploy_endpoint: the one reader that resolves the fleet-recall
endpoints from the operator environment or the local deployment inventory.

    cd scripts && python3 -m unittest fleet_rag.tests.test_deploy_endpoint -v

No network and no private address: the tests use documentation-range placeholders and never
write the mesh address this repository must not carry.
"""

from __future__ import annotations

import contextlib
import io
import ipaddress
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fleet_rag import deploy_endpoint, public_fallback

REPO_ROOT = Path(__file__).resolve().parents[3]

# Documentation-range placeholders (RFC 5737), never a real host.
PLACEHOLDER_HOST = "203.0.113.7"
PLACEHOLDER_QDRANT_URL = "http://203.0.113.7:6333"
PLACEHOLDER_TEI_URL = "http://203.0.113.7:8081"
SECOND_HOST = "198.51.100.9"

# The live-code files that carry the fleet-recall endpoints.  Each one resolves the endpoint at
# run time instead of carrying a committed address.
LIVE_CODE_FILES = (
    "scripts/fleet-recall-service/compose.example.yaml",
    "scripts/fleet-recall-service/README.md",
    "scripts/fleet-recall-service/.env.example",
    "scripts/fleet_rag/public_fallback.py",
    "scripts/recall-tunnel",
    "scripts/hetzner/fleet-qdrant-health.sh",
    "scripts/hetzner/fleet-qdrant-snapshot.sh",
)

# The historical records that describe what a past check actually observed.  They keep every
# date, seat, board id and measurement, and they name where the endpoint comes from instead
# of carrying the address itself: the address is private deployment inventory and this
# repository is public.
DOCUMENTED_RECORDS = (
    "docs/RAG-FLEET-INFRA.md",
    "docs/rollouts/2026-09-02-fleet-rag-memory-platform.md",
    "docs/reviews/2026-09-14-fleet-rag-bm25-reranker-ab.md",
    "docs/EFFORT-LOG.md",
)

# The fallback fixture: the route check only acts on a host inside Tailscale's published mesh
# range, so the fixture keeps a host in that shape.  It is not a live address.
HISTORICAL_FILES = (
    "scripts/fleet_rag/tests/test_public_fallback.py",
)

# Tailscale's mesh range, taken from the module that owns it so this file carries no address
# of its own.  A host address inside the range is private deployment inventory; the range
# itself is published and is not a host.
MESH = public_fallback.TAILSCALE_CGNAT
MESH_RANGE = str(MESH.network_address)
IPV4 = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")


def mesh_hosts(text):
    """Every mesh host address in a body, the published range excluded."""
    found = []
    for literal in IPV4.findall(text):
        try:
            address = ipaddress.ip_address(literal)
        except ValueError:
            continue
        if address in MESH and literal != MESH_RANGE:
            found.append(literal)
    return found


def write(tmpdir, name, body):
    path = Path(tmpdir) / name
    path.write_text(body, encoding="utf-8")
    return path


class ResolveFromEnvironmentTests(unittest.TestCase):
    """The operator environment is the first source."""

    def test_the_environment_resolves_the_host_and_both_urls(self):
        endpoint = deploy_endpoint.resolve_endpoint(
            env={
                deploy_endpoint.ENV_QDRANT_URL: PLACEHOLDER_QDRANT_URL,
                deploy_endpoint.ENV_TEI_URL: PLACEHOLDER_TEI_URL,
            },
            inventory_paths_arg=[],
        )
        self.assertEqual(endpoint.host, PLACEHOLDER_HOST)
        self.assertEqual(endpoint.qdrant_url, PLACEHOLDER_QDRANT_URL)
        self.assertEqual(endpoint.tei_url, PLACEHOLDER_TEI_URL)

    def test_one_url_is_enough_to_name_the_host(self):
        endpoint = deploy_endpoint.resolve_endpoint(
            env={deploy_endpoint.ENV_QDRANT_URL: PLACEHOLDER_QDRANT_URL},
            inventory_paths_arg=[],
        )
        self.assertEqual(endpoint.host, PLACEHOLDER_HOST)
        self.assertEqual(endpoint.tei_url, PLACEHOLDER_TEI_URL)

    def test_a_bare_host_gets_the_published_service_ports(self):
        endpoint = deploy_endpoint.resolve_endpoint(
            env={deploy_endpoint.ENV_QDRANT_URL: PLACEHOLDER_HOST},
            inventory_paths_arg=[],
        )
        self.assertEqual(endpoint.qdrant_url, PLACEHOLDER_QDRANT_URL)
        self.assertEqual(endpoint.tei_url, PLACEHOLDER_TEI_URL)

    def test_the_environment_wins_over_the_inventory(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = write(tmpdir, "inventory.txt", "recall_host = %s\n" % SECOND_HOST)
            endpoint = deploy_endpoint.resolve_endpoint(
                env={deploy_endpoint.ENV_QDRANT_URL: PLACEHOLDER_QDRANT_URL},
                inventory_paths_arg=[path],
            )
            self.assertEqual(endpoint.host, PLACEHOLDER_HOST)

    def test_two_service_urls_naming_different_hosts_are_refused(self):
        with self.assertRaises(deploy_endpoint.DeployEndpointError) as caught:
            deploy_endpoint.resolve_endpoint(
                env={
                    deploy_endpoint.ENV_QDRANT_URL: PLACEHOLDER_QDRANT_URL,
                    deploy_endpoint.ENV_TEI_URL: "http://%s:8081" % SECOND_HOST,
                },
                inventory_paths_arg=[],
            )
        self.assertEqual(caught.exception.value, deploy_endpoint.HOST_VALUE)


class MissingValueTests(unittest.TestCase):
    """Nothing carries the value: the error names it."""

    def test_no_environment_and_no_inventory_names_the_missing_value(self):
        with self.assertRaises(deploy_endpoint.DeployEndpointError) as caught:
            deploy_endpoint.resolve_endpoint(env={}, inventory_paths_arg=[])
        self.assertEqual(caught.exception.value, deploy_endpoint.HOST_VALUE)
        self.assertIn(deploy_endpoint.HOST_VALUE, str(caught.exception))
        self.assertIn(deploy_endpoint.ENV_QDRANT_URL, str(caught.exception))
        self.assertIn(deploy_endpoint.ENV_TEI_URL, str(caught.exception))

    def test_an_inventory_that_does_not_exist_is_not_a_value(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing = Path(tmpdir) / "not-here.txt"
            with self.assertRaises(deploy_endpoint.DeployEndpointError) as caught:
                deploy_endpoint.resolve_endpoint(env={}, inventory_paths_arg=[missing])
            self.assertEqual(caught.exception.value, deploy_endpoint.HOST_VALUE)

    def test_an_inventory_without_the_value_names_the_missing_value(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = write(tmpdir, "inventory.txt", "some_other_setting = value\n")
            with self.assertRaises(deploy_endpoint.DeployEndpointError) as caught:
                deploy_endpoint.resolve_endpoint(env={}, inventory_paths_arg=[path])
            self.assertEqual(caught.exception.value, deploy_endpoint.HOST_VALUE)


class InventoryTests(unittest.TestCase):
    """The operator's own local deployment inventory is the second source."""

    def test_a_key_value_inventory_resolves_the_host(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = write(tmpdir, "inventory.txt", "recall_host = %s\n" % SECOND_HOST)
            endpoint = deploy_endpoint.resolve_endpoint(env={}, inventory_paths_arg=[path])
            self.assertEqual(endpoint.host, SECOND_HOST)
            self.assertEqual(endpoint.qdrant_url, "http://%s:6333" % SECOND_HOST)
            self.assertEqual(endpoint.tei_url, "http://%s:8081" % SECOND_HOST)

    def test_a_json_inventory_resolves_the_host(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = write(
                tmpdir,
                "inventory.json",
                '{"recall_qdrant_url": "http://%s:6333"}' % SECOND_HOST,
            )
            endpoint = deploy_endpoint.resolve_endpoint(env={}, inventory_paths_arg=[path])
            self.assertEqual(endpoint.host, SECOND_HOST)
            self.assertEqual(endpoint.tei_url, "http://%s:8081" % SECOND_HOST)

    def test_a_labelled_row_resolves_the_host(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = write(
                tmpdir,
                "inventory.md",
                "| Tailscale IP | `%s` (MagicDNS `box.mesh.test`) |\n" % SECOND_HOST,
            )
            endpoint = deploy_endpoint.resolve_endpoint(env={}, inventory_paths_arg=[path])
            self.assertEqual(endpoint.host, SECOND_HOST)

    def test_a_row_about_another_thing_is_not_a_candidate(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = write(
                tmpdir,
                "inventory.md",
                "| Device / Node | Tailscale IP | MagicDNS | OS / Role |\n"
                "| box | %s | box.mesh.test | Ubuntu |\n" % SECOND_HOST,
            )
            with self.assertRaises(deploy_endpoint.DeployEndpointError) as caught:
                deploy_endpoint.resolve_endpoint(env={}, inventory_paths_arg=[path])
            self.assertEqual(caught.exception.value, deploy_endpoint.HOST_VALUE)

    def test_a_fleet_wide_map_of_labelled_rows_is_not_a_candidate(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = write(
                tmpdir,
                "attack-map.md",
                "| Tailscale IP | `%s` |\n| Tailscale IP | `198.51.100.10` |\n" % SECOND_HOST,
            )
            with self.assertRaises(deploy_endpoint.DeployEndpointError) as caught:
                deploy_endpoint.resolve_endpoint(env={}, inventory_paths_arg=[path])
            self.assertEqual(caught.exception.value, deploy_endpoint.HOST_VALUE)
            self.assertNotIn("candidates", str(caught.exception))

    def test_a_fleet_wide_map_does_not_block_the_recall_box_row_elsewhere(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            attack_map = write(
                tmpdir,
                "attack-map.md",
                "| Tailscale IP | `%s` |\n| Tailscale IP | `198.51.100.10` |\n" % SECOND_HOST,
            )
            dedicated = write(tmpdir, "inventory.txt", "recall_host = %s\n" % SECOND_HOST)
            endpoint = deploy_endpoint.resolve_endpoint(
                env={}, inventory_paths_arg=[attack_map, dedicated]
            )
            self.assertEqual(endpoint.host, SECOND_HOST)

    def test_labelled_rows_that_agree_with_an_explicit_key_are_kept(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = write(
                tmpdir,
                "inventory.md",
                "recall_host = %s\n"
                "| Tailscale IP | `%s` |\n| Tailscale IP | `198.51.100.10` |\n"
                % (SECOND_HOST, SECOND_HOST),
            )
            endpoint = deploy_endpoint.resolve_endpoint(env={}, inventory_paths_arg=[path])
            self.assertEqual(endpoint.host, SECOND_HOST)

    def test_two_candidates_for_one_value_are_refused(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = write(
                tmpdir,
                "inventory.txt",
                "recall_host = %s\nmesh_host = 198.51.100.10\n" % SECOND_HOST,
            )
            with self.assertRaises(deploy_endpoint.DeployEndpointError) as caught:
                deploy_endpoint.resolve_endpoint(env={}, inventory_paths_arg=[path])
            self.assertEqual(caught.exception.value, deploy_endpoint.HOST_VALUE)

    def test_the_inventory_path_comes_from_the_environment(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = write(tmpdir, "inventory.txt", "recall_host = %s\n" % SECOND_HOST)
            paths = deploy_endpoint.inventory_paths({deploy_endpoint.ENV_INVENTORY: str(path)})
            self.assertEqual(paths, [path])


class FleetWideEnvironmentTests(unittest.TestCase):
    """The names the rest of the tooling uses are read too."""

    def test_the_fleet_wide_names_resolve_the_endpoint(self):
        endpoint = deploy_endpoint.resolve_endpoint(
            env={
                deploy_endpoint.ENV_QDRANT_URL_FALLBACK: PLACEHOLDER_QDRANT_URL,
                deploy_endpoint.ENV_TEI_URL_FALLBACK: PLACEHOLDER_TEI_URL,
            },
            inventory_paths_arg=[],
        )
        self.assertEqual(endpoint.host, PLACEHOLDER_HOST)
        self.assertEqual(endpoint.qdrant_url, PLACEHOLDER_QDRANT_URL)
        self.assertEqual(endpoint.tei_url, PLACEHOLDER_TEI_URL)

    def test_the_explicit_name_wins_over_the_fleet_wide_one(self):
        endpoint = deploy_endpoint.resolve_endpoint(
            env={
                deploy_endpoint.ENV_QDRANT_URL: PLACEHOLDER_QDRANT_URL,
                deploy_endpoint.ENV_QDRANT_URL_FALLBACK: "http://%s:6333" % SECOND_HOST,
            },
            inventory_paths_arg=[],
        )
        self.assertEqual(endpoint.host, PLACEHOLDER_HOST)


class AmbiguityTests(unittest.TestCase):
    """Ambiguity is a problem inside the source that answers a value."""

    def test_a_crowded_inventory_does_not_abort_a_settled_environment(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = write(
                tmpdir,
                "inventory.txt",
                "recall_qdrant_url = http://%s:6333\nqdrant_url = http://198.51.100.10:6333\n" % SECOND_HOST,
            )
            endpoint = deploy_endpoint.resolve_endpoint(
                env={
                    deploy_endpoint.ENV_QDRANT_URL: PLACEHOLDER_QDRANT_URL,
                    deploy_endpoint.ENV_TEI_URL: PLACEHOLDER_TEI_URL,
                },
                inventory_paths_arg=[path],
            )
            self.assertEqual(endpoint.host, PLACEHOLDER_HOST)

    def test_two_inventories_are_merged(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            first = write(tmpdir, "one.txt", "recall_qdrant_url = http://%s:6333\n" % SECOND_HOST)
            second = write(tmpdir, "two.txt", "tei_url = http://%s:8081\n" % SECOND_HOST)
            endpoint = deploy_endpoint.resolve_endpoint(
                env={},
                inventory_paths_arg=[first, second],
            )
            self.assertEqual(endpoint.host, SECOND_HOST)
            self.assertEqual(endpoint.qdrant_url, "http://%s:6333" % SECOND_HOST)
            self.assertEqual(endpoint.tei_url, "http://%s:8081" % SECOND_HOST)

    def test_two_inventories_that_disagree_are_refused(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            first = write(tmpdir, "one.txt", "recall_host = %s\n" % SECOND_HOST)
            second = write(tmpdir, "two.txt", "recall_host = 198.51.100.10\n")
            with self.assertRaises(deploy_endpoint.DeployEndpointError) as caught:
                deploy_endpoint.resolve_endpoint(env={}, inventory_paths_arg=[first, second])
            self.assertEqual(caught.exception.value, deploy_endpoint.HOST_VALUE)

    def test_an_inventory_that_is_not_text_is_an_inventory_error(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "inventory.txt"
            path.write_bytes(b"\xff\xfe\x00broken\x80")
            with self.assertRaises(deploy_endpoint.DeployEndpointInventoryError):
                deploy_endpoint.resolve_endpoint(env={}, inventory_paths_arg=[path])


class MeshHostTests(unittest.TestCase):
    """The mesh host skips a loopback address."""

    def test_a_loopback_environment_is_skipped_for_the_inventory(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = write(tmpdir, "inventory.txt", "recall_host = %s\n" % SECOND_HOST)
            host = deploy_endpoint.resolve_mesh_host(
                env={deploy_endpoint.ENV_QDRANT_URL: "http://127.0.0.1:16333"},
                inventory_paths_arg=[path],
            )
            self.assertEqual(host, SECOND_HOST)

    def test_the_mesh_host_comes_from_the_environment_when_it_is_not_loopback(self):
        host = deploy_endpoint.resolve_mesh_host(
            env={deploy_endpoint.ENV_QDRANT_URL: PLACEHOLDER_QDRANT_URL},
            inventory_paths_arg=[],
        )
        self.assertEqual(host, PLACEHOLDER_HOST)

    def test_a_loopback_everywhere_names_the_missing_value(self):
        with self.assertRaises(deploy_endpoint.DeployEndpointError) as caught:
            deploy_endpoint.resolve_mesh_host(
                env={deploy_endpoint.ENV_QDRANT_URL: "http://127.0.0.1:16333"},
                inventory_paths_arg=[],
            )
        self.assertEqual(caught.exception.value, deploy_endpoint.HOST_VALUE)


class CommandLineTests(unittest.TestCase):
    """The helper prints what an operator needs, and refuses with a named error."""

    def test_the_cli_prints_the_resolved_values(self):
        env = {
            deploy_endpoint.ENV_QDRANT_URL: PLACEHOLDER_QDRANT_URL,
            deploy_endpoint.ENV_TEI_URL: PLACEHOLDER_TEI_URL,
        }
        out = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=False):
            with contextlib.redirect_stdout(out):
                code = deploy_endpoint.main([])
        self.assertEqual(code, 0)
        self.assertIn(PLACEHOLDER_HOST, out.getvalue())
        self.assertIn("recall_qdrant_url", out.getvalue())

    def test_the_cli_exits_two_when_nothing_carries_the_value(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing = Path(tmpdir) / "not-here.txt"
            err = io.StringIO()
            with mock.patch.dict(os.environ, {}, clear=True):
                with contextlib.redirect_stderr(err):
                    code = deploy_endpoint.main(["--inventory", str(missing)])
            self.assertEqual(code, 2)
            self.assertIn(deploy_endpoint.HOST_VALUE, err.getvalue())


class NoCommittedMeshAddressTests(unittest.TestCase):
    """The live code resolves the endpoint, and the records name it instead of carrying it."""

    def test_the_live_code_files_carry_no_mesh_address(self):
        offenders = []
        for relative in LIVE_CODE_FILES:
            path = REPO_ROOT / relative
            self.assertTrue(path.is_file(), relative)
            for literal in mesh_hosts(path.read_text(encoding="utf-8")):
                offenders.append("%s: %s" % (relative, literal))
        self.assertEqual(offenders, [])

    def test_the_reader_carries_no_mesh_address(self):
        path = REPO_ROOT / "scripts/fleet_rag/deploy_endpoint.py"
        self.assertEqual(mesh_hosts(path.read_text(encoding="utf-8")), [])

    def test_the_historical_records_keep_their_text(self):
        for relative in HISTORICAL_FILES:
            path = REPO_ROOT / relative
            self.assertTrue(path.is_file(), relative)
            self.assertTrue(mesh_hosts(path.read_text(encoding="utf-8")), relative)

    def test_the_documented_records_carry_no_mesh_address(self):
        offenders = []
        for relative in DOCUMENTED_RECORDS:
            path = REPO_ROOT / relative
            self.assertTrue(path.is_file(), relative)
            for literal in mesh_hosts(path.read_text(encoding="utf-8")):
                offenders.append("%s: %s" % (relative, literal))
        self.assertEqual(offenders, [])


class FleetWideMeshRowTests(unittest.TestCase):
    """A fleet-wide inventory holds a labelled row for every host it knows."""

    def test_a_service_port_host_beats_two_labelled_rows(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            body = (
                "| Tailscale IP | %s |" % PLACEHOLDER_HOST
                + "\n"
                + "| Tailscale IP | %s |" % SECOND_HOST
                + "\n"
                + "The recall backend answers on %s:6333." % PLACEHOLDER_HOST
                + "\n"
            )
            path = write(tmpdir, "inventory.md", body)
            endpoint = deploy_endpoint.resolve_endpoint(env={}, inventory_paths_arg=[path])
            self.assertEqual(endpoint.host, PLACEHOLDER_HOST)
            self.assertEqual(endpoint.qdrant_url, "http://%s:6333" % PLACEHOLDER_HOST)
            self.assertEqual(endpoint.tei_url, "http://%s:8081" % PLACEHOLDER_HOST)

    def test_two_labelled_rows_without_recall_evidence_are_refused(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            body = (
                "| Tailscale IP | %s |" % PLACEHOLDER_HOST
                + "\n"
                + "| Tailscale IP | %s |" % SECOND_HOST
                + "\n"
            )
            path = write(tmpdir, "inventory.md", body)
            with self.assertRaises(deploy_endpoint.DeployEndpointError) as caught:
                deploy_endpoint.resolve_endpoint(env={}, inventory_paths_arg=[path])
            self.assertEqual(caught.exception.value, deploy_endpoint.HOST_VALUE)

    def test_a_labelled_row_that_disagrees_with_the_host_key_is_dropped(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            body = (
                "recall_host = %s" % PLACEHOLDER_HOST
                + "\n"
                + "| Tailscale IP | %s |" % SECOND_HOST
                + "\n"
            )
            path = write(tmpdir, "inventory.md", body)
            endpoint = deploy_endpoint.resolve_endpoint(env={}, inventory_paths_arg=[path])
            self.assertEqual(endpoint.host, PLACEHOLDER_HOST)

    def test_a_host_at_another_port_is_not_a_recall_service_host(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            body = (
                "The Coolify UI answers on %s:8000." % PLACEHOLDER_HOST
                + "\n"
                + "The public recall api answers on %s:8080." % PLACEHOLDER_HOST
                + "\n"
                + "| Tailscale IP | %s |" % SECOND_HOST
                + "\n"
            )
            path = write(tmpdir, "inventory.md", body)
            endpoint = deploy_endpoint.resolve_endpoint(env={}, inventory_paths_arg=[path])
            self.assertEqual(endpoint.host, SECOND_HOST)

    def test_a_host_at_another_port_alone_names_the_missing_value(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            body = "The Coolify UI answers on %s:8000." % PLACEHOLDER_HOST + "\n"
            path = write(tmpdir, "inventory.md", body)
            with self.assertRaises(deploy_endpoint.DeployEndpointError) as caught:
                deploy_endpoint.resolve_endpoint(env={}, inventory_paths_arg=[path])
            self.assertEqual(caught.exception.value, deploy_endpoint.HOST_VALUE)


class RunbookEndpointStepTests(unittest.TestCase):
    """The deploy step names where the endpoints come from, matching the compose file."""

    def test_the_compose_file_carries_no_endpoint_default(self):
        compose = (REPO_ROOT / "scripts/fleet-recall-service/compose.example.yaml").read_text(
            encoding="utf-8"
        )
        self.assertIn("QDRANT_URL=${QDRANT_URL:-}", compose)
        self.assertIn("TEI_URL=${TEI_URL:-}", compose)

    def test_the_runbook_does_not_offer_an_empty_default_as_a_kept_default(self):
        step = self._deploy_step()
        self.assertNotIn("keep the defaults for `QDRANT_URL`", step)
        self.assertNotIn("keep the defaults for `TEI_URL`", step)

    def test_the_runbook_points_at_the_reader_and_at_the_source_it_loads_from(self):
        step = self._deploy_step()
        self.assertIn("deploy_endpoint.py", step)
        self.assertIn("loads them from Infisical at startup", step)

    def _deploy_step(self):
        readme = (REPO_ROOT / "scripts/fleet-recall-service/README.md").read_text(encoding="utf-8")
        start = readme.index("## Deploy on Coolify")
        return readme[start:]


if __name__ == "__main__":
    unittest.main()
