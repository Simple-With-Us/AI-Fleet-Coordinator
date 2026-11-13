"""Compatibility import for the shared direct Infisical client.

New consumers import fleet_infisical directly.  This alias retains the existing
CLI and import contract without another reader implementation.
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

_expected = (Path(__file__).resolve().parents[1] / "fleet_infisical.py").resolve()
if "fleet_infisical" in sys.modules:
    _client = sys.modules["fleet_infisical"]
    try:
        if not isinstance(_client, ModuleType):
            raise ValueError()
        # Inspect metadata without invoking a foreign module's __getattr__ hook.
        _metadata = vars(_client)
        _origin = vars(_metadata.get("__spec__")).get("origin")
        if (
            not isinstance(_metadata.get("__file__"), str)
            or not isinstance(_origin, str)
            or Path(_metadata["__file__"]).resolve() != _expected
            or Path(_origin).resolve() != _expected
        ):
            raise ValueError()
    except Exception:
        raise ImportError("shared Infisical client origin invalid") from None
else:
    _spec = importlib.util.spec_from_file_location("fleet_infisical", _expected)
    if _spec is None or _spec.loader is None:
        raise ImportError("shared Infisical client unavailable")
    _client = importlib.util.module_from_spec(_spec)
    sys.modules[_spec.name] = _client
    try:
        # Execute only the pinned source bytes, without consulting a cached bytecode file.
        exec(compile(_expected.read_bytes(), str(_expected), "exec"), vars(_client))
    except BaseException as _exc:
        if sys.modules.get(_spec.name) is _client:
            del sys.modules[_spec.name]
        if isinstance(_exc, Exception):
            raise ImportError("shared Infisical client unavailable") from None
        raise

_compat_name = __name__
globals().update(vars(_client))
sys.modules[_compat_name] = _client
