"""The frozen linkml-map key lists must cover the installed model.

The hv-lint CI job runs without linkml-map, so validate_model_conformance.py checks spec
keys against its frozen lists there. A key the installed model accepts but a frozen list
lacks would be reported as a false CRITICAL.

Run: python -m pytest hv-lint/tests/test_model_keys.py
"""

import importlib.util
import sys
from pathlib import Path

import pytest

transformer_model = pytest.importorskip("linkml_map.datamodel.transformer_model")

_PATH = Path(__file__).resolve().parent.parent / "phase-2" / "validate_model_conformance.py"
_spec = importlib.util.spec_from_file_location("validate_model_conformance", _PATH)
vmc = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = vmc
_spec.loader.exec_module(vmc)


@pytest.mark.parametrize(
    "frozen, model",
    [
        ("_TS_FROZEN", "TransformationSpecification"),
        ("_CD_FROZEN", "ClassDerivation"),
        ("_SD_FROZEN", "SlotDerivation"),
    ],
)
def test_frozen_keys_cover_installed_model(frozen, model):
    live = set(getattr(transformer_model, model).model_fields)
    assert live - getattr(vmc, frozen) == set()
