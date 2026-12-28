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

**Fails closed (exit 1, nothing on stdout) when the selection would miss a change:** a changed
study folder that exists on disk but selects no YAML file for its token, or a changed YAML file
that exists but is not among the files its token selects (``_paths.spec_files``). Either way the
narrowed run would check nothing of the change and report clean. A study folder the diff deleted
outright is not this check's: a phase given a token with no folder fails on its own.

Usage:
    git diff --no-renames --name-only BASE HEAD -- priority_variables_transform/ \\
        | python hv-lint/changed_cohorts.py
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _paths  # noqa: E402
from _paths import study_token  # noqa: E402

TRANSFORM = _paths.TRANSFORM_DIR_NAME


def _study_paths(paths: Iterable[str]) -> list[tuple[str, str]]:
    """``(folder, path)`` for each path inside a folder directly under the transform directory,
    ``_``- and ``.``-prefixed folders left out."""
    out = []
    for raw in paths:
        path = raw.strip().replace("\\", "/")
        parts = path.split("/")
        if len(parts) < 3 or parts[0] != TRANSFORM:
            continue
        if parts[1].startswith(("_", ".")):
            continue
        out.append((parts[1], path))
    return out


def changed_cohorts(paths: Iterable[str]) -> list[str]:
    """The study tokens ``paths`` touch; ``all`` for a path in an unrecognised folder."""
    return sorted({study_token(folder) or "all" for folder, _ in _study_paths(paths)})


def _key(p: Path) -> str:
    return os.path.normcase(str(p.resolve()))


def unselected(paths: Iterable[str], transform_dir: str | Path) -> list[str]:
    """Why the run :func:`changed_cohorts` selects would miss part of ``paths``; empty when it
    would not. ``transform_dir`` is the checked-out ``priority_variables_transform/``."""
    base = Path(transform_dir)
    changed: dict[str, list[str]] = {}
    for folder, path in _study_paths(paths):
        if study_token(folder):
            changed.setdefault(folder, []).append(path)
    errors = []
    for folder, files in sorted(changed.items()):
        token = study_token(folder)
        if not (base / folder).is_dir():
            continue
        selected = {_key(f) for f in _paths.spec_files(base, token, specs_only=False)}
        if not selected:
            errors.append(f"{TRANSFORM}/{folder}/ changed, but --cohort {token} selects no YAML "
                          f"file in it, so HV-Lint would check nothing of the change")
            continue
        for path in files:
            f = base.parent / path
            if f.suffix in (".yaml", ".yml") and f.is_file() and _key(f) not in selected:
                errors.append(f"{path} changed, but --cohort {token} does not select it, so "
                              f"HV-Lint would not read it")
    return errors


def main() -> int:
    paths = sys.stdin.read().splitlines()
    try:
        transform_dir = _paths.find_transform_dir()
    except RuntimeError as exc:
        print(f"ERROR: cannot check the selection against the checkout: {exc}", file=sys.stderr)
        return 1
    errors = unselected(paths, transform_dir)
    if errors:
        prefix = "::error::" if os.environ.get("GITHUB_ACTIONS") == "true" else "ERROR: "
        for e in errors:
            print(prefix + e, file=sys.stderr)
        return 1
    for token in changed_cohorts(paths):
        print(token)
    return 0


if __name__ == "__main__":
    sys.exit(main())
