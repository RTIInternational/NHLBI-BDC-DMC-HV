"""Per-cohort missing codes that dbGaP leaves unlabelled (``baselines/missing_codes.yaml``).

Rule 3.9 reads a listed code as a labelled missing code, on a variable whose own dbGaP codes do
not label it. The file is owner-approved: every entry carries ``code``, ``evidence`` and
``ruling``, and an absent or malformed file raises rather than loading as empty, because an
empty list would turn every listed drop back into a WARNING with no hint why.
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml

MISSING_CODES_FILE = Path(__file__).resolve().parent / "baselines" / "missing_codes.yaml"
#: Overrides the file's path (tests).
MISSING_CODES_ENV = "HVLINT_MISSING_CODES"
_REQUIRED = ("code", "evidence", "ruling")


def missing_codes_path() -> Path:
    return Path(os.environ.get(MISSING_CODES_ENV) or MISSING_CODES_FILE)


def load(path: Path | None = None) -> dict[str, frozenset[str]]:
    """``{cohort (casefolded): codes}``. An absent or malformed file raises ``ValueError``: an
    empty list would turn every listed drop back into a WARNING with no hint why."""
    p = path or missing_codes_path()
    if not p.is_file():
        raise ValueError(f"{p}: missing-codes file not found")
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"{p.name}: expected a mapping of cohort -> entries")
    out: dict[str, frozenset[str]] = {}
    for cohort, entries in raw.items():
        if not isinstance(entries, list) or not entries:
            raise ValueError(f"{p.name}: {cohort}: expected a non-empty list of entries")
        codes: set[str] = set()
        for i, entry in enumerate(entries):
            if not isinstance(entry, dict) or any(
                    not str(entry.get(k) or "").strip() for k in _REQUIRED):
                raise ValueError(f"{p.name}: {cohort} entry {i}: needs {', '.join(_REQUIRED)}")
            codes.add(str(entry["code"]))
        key = str(cohort).casefold()
        if key in out:
            raise ValueError(f"{p.name}: cohort {cohort} is listed twice")
        out[key] = frozenset(codes)
    return out


def for_cohort(table: dict[str, frozenset[str]], cohort: str | None) -> frozenset[str]:
    return table.get(str(cohort or "").casefold(), frozenset())
