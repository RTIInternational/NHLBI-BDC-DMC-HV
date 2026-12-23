#!/usr/bin/env python3
"""The study tokens a list of changed paths touches -- the CI Detect step's spec half.

Reads repo-relative paths, one per line, on stdin (``git diff --name-only`` output) and prints
one study token per line, sorted and unique:

* ``priority_variables_transform/ARIC-ingest/bmi.yaml``  -> ``ARIC``
* ``priority_variables_transform/phs001119.v1/bmi.yaml`` -> ``phs001119.v1``
* a path in any other directory directly under ``priority_variables_transform/`` (except a
  ``_``- or ``.``-prefixed one) -> ``all``: it is in no study, so a narrowed run could not reach
  it, and Phase 1 reports the folder;
* a file directly in ``priority_variables_transform/`` and every path outside it -> nothing.

The folder forms are ``_paths.study_token``'s, the one recogniser every phase uses, so the
cohorts CI selects are the cohorts the phases find.

Usage:
    git diff --no-renames --name-only BASE HEAD -- priority_variables_transform/ \\
        | python hv-lint/changed_cohorts.py
"""

from __future__ import annotations

import sys
from collections.abc import Iterable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _paths import study_token  # noqa: E402

TRANSFORM = "priority_variables_transform"


def changed_cohorts(paths: Iterable[str]) -> list[str]:
    """The study tokens ``paths`` touch; ``all`` for a path in an unrecognised folder."""
    tokens: set[str] = set()
    for raw in paths:
        parts = raw.strip().replace("\\", "/").split("/")
        if len(parts) < 3 or parts[0] != TRANSFORM:
            continue
        folder = parts[1]
        if folder.startswith(("_", ".")):
            continue
        tokens.add(study_token(folder) or "all")
    return sorted(tokens)


def main() -> int:
    for token in changed_cohorts(sys.stdin):
        print(token)
    return 0


if __name__ == "__main__":
    sys.exit(main())
