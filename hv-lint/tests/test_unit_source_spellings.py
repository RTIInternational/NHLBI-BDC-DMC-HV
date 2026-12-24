"""Check 3.14 accepts the dbGaP spellings a pound column is declared in (MESA wtlb2: 'lbs.')."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "phase-3"))
from validate_semantic import _units_compatible  # noqa: E402


@pytest.mark.parametrize("declared", ["lb", "lbs", "lbs.", "LBS.", "pounds", "Pound"])
def test_a_pound_spelling_matches_the_ucum_pound(declared):
    assert _units_compatible("[lb_av]", declared)


def test_a_kilogram_column_still_mismatches_a_pound_conversion():
    assert not _units_compatible("[lb_av]", "kg")
