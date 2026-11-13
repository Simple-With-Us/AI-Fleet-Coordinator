"""The compatibility import must resolve its packaged sibling without reading any credentials."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2]


class AliasImportTests(unittest.TestCase):
    def run_probe(self, code, *, scripts=SCRIPTS):
        with tempfile.TemporaryDirectory() as temporary:
            hostile = Path(temporary)
            (hostile / "fleet_infisical.py").write_text(
                "raise AssertionError('foreign path executed')\n"
            )
            boot = (
                "import sys\nfrom pathlib import Path\n"
                "sys.path.insert(0,sys.argv[1])\nsys.path.insert(0,sys.argv[2])\n"
                + code
            )
            return subprocess.run(
                [sys.executable, "-I", "-B", "-c", boot, str(scripts), str(hostile)],
                cwd=hostile,
                env={"HOME": temporary, "PATH": os.defpath, "PYTHONPATH": str(hostile)},
                capture_output=True,
                text=True,
                timeout=10,
            )

    def test_absent_client_loads_only_pinned_sibling_despite_hostile_paths(self):
        result = self.run_probe("""
from fleet_secrets import core
import fleet_infisical
assert core is fleet_infisical
assert Path(core.__file__).resolve() == Path(sys.argv[1]) / 'fleet_infisical.py'
print('pinned-client')
""")
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "pinned-client"), result.stderr)

    def test_legitimate_preload_preserves_identity_and_intentional_monkeypatch(self):
        result = self.run_probe("""
import importlib
from unittest.mock import Mock
sys.path.remove(sys.argv[2])
import fleet_infisical
sys.path.insert(0,sys.argv[2])
marker = Mock()
fleet_infisical._api_json = marker
from fleet_secrets import core
assert core is fleet_infisical and core._api_json is marker
del sys.modules['fleet_secrets.core']
assert importlib.import_module('fleet_secrets.core') is fleet_infisical
assert fleet_infisical._api_json is marker
print('identity-preserved')
""")
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "identity-preserved"), result.stderr)

    def test_preloaded_foreign_missing_or_forged_file_only_origin_fails_fixed(self):
        result = self.run_probe("""
import importlib, importlib.util, types
for kind in ('foreign','missing','file-only','foreign-spec','lazy-marker','blocked'):
    fake = types.ModuleType('fleet_infisical')
    if kind == 'foreign':
        fake.__file__ = '/synthetic-foreign/fleet_infisical.py'
    if kind in ('file-only','foreign-spec'):
        fake.__file__ = str(Path(sys.argv[1]) / 'fleet_infisical.py')
    if kind == 'foreign-spec':
        fake.__spec__ = importlib.util.spec_from_file_location('fleet_infisical','/synthetic-foreign/fleet_infisical.py')
    if kind == 'lazy-marker':
        def forbidden(name):
            raise AssertionError('foreign metadata hook executed')
        fake.__getattr__ = forbidden
    sys.modules['fleet_infisical'] = None if kind == 'blocked' else fake
    try:
        importlib.import_module('fleet_secrets.core')
    except ImportError as exc:
        assert str(exc) == 'shared Infisical client origin invalid'
    else:
        raise AssertionError('foreign module accepted')
    assert 'fleet_secrets.core' not in sys.modules
print('foreign-refused')
""")
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "foreign-refused"), result.stderr)

    def test_missing_pinned_source_never_uses_another_path_candidate(self):
        with tempfile.TemporaryDirectory() as temporary:
            payload = Path(temporary)
            package = payload / "fleet_secrets"
            package.mkdir()
            for name in ("__init__.py", "core.py"):
                shutil.copyfile(SCRIPTS / "fleet_secrets" / name, package / name)
            result = self.run_probe("""
import importlib
try:
    importlib.import_module('fleet_secrets.core')
except ImportError as exc:
    assert str(exc) == 'shared Infisical client unavailable'
else:
    raise AssertionError('missing source accepted')
assert 'fleet_infisical' not in sys.modules
print('missing-refused')
""", scripts=payload)
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "missing-refused"), result.stderr)


if __name__ == "__main__":
    unittest.main()
