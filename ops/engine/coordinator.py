"""Compatibility import for the single canonical coordinator implementation.

The implementation lives in ``ops/coordinator/coordinator.py``. Keeping this
shim prevents the public engine tree and the installed coordinator from
silently diverging.
"""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

_source = Path(__file__).parents[1] / "coordinator" / "coordinator.py"
_spec = spec_from_file_location("bet_canonical_coordinator", _source)
if _spec is None or _spec.loader is None:
    raise ImportError(f"canonical coordinator unavailable: {_source}")
_module = module_from_spec(_spec)
_spec.loader.exec_module(_module)
Store = _module.Store
Worker = _module.Worker
GRAPH = _module.GRAPH
SCHEMA = _module.SCHEMA
