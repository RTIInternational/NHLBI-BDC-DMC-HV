"""Shared path resolution for HV-Lint scripts.

Works in both deployment locations:
  1. Control center:  hv-lint/phase-{1,2,3}/  (develop & test)
  2. HV repo:         hv-lint/phase-{1,2,3}/     (CI & production)

Override the auto-detected HV repo root in two ways (checked in order):
  - ``set_hv_root(path)`` -- programmatic override (same process)
  - ``HV_ROOT`` environment variable -- for CLI / subprocess use

Detection logic (fallback): check two fixed candidate locations:
  - One level up from ``hv-lint/`` (HV repo layout)
  - Sibling ``NHLBI-BDC-DMC-HV`` directory (control center layout)
Does NOT walk up the directory tree.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

# Root of the hv-lint directory tree (one level above phase-1/2/3)
HVLINT_ROOT = Path(__file__).resolve().parent

# .yamllint config lives alongside this module
YAMLLINT_CONFIG = HVLINT_ROOT / ".yamllint"

# Programmatic override -- set via set_hv_root()
_hv_root_override: Path | None = None


def set_hv_root(path: str | Path) -> None:
    """Programmatically override the HV repo root for this process.

    The path must contain a ``priority_variables_transform/`` directory.
    """
    global _hv_root_override
    p = Path(path).resolve()
    if not (p / "priority_variables_transform").is_dir():
        raise ValueError(
            f"Not a valid HV repo root (no priority_variables_transform/): {p}"
        )
    _hv_root_override = p


def find_hv_root(script_path: str | Path | None = None) -> Path:
    """Return the HV repo root that contains ``priority_variables_transform/``.

    Resolution order:
      1. ``set_hv_root()`` programmatic override
      2. ``HV_ROOT`` environment variable
      3. Auto-detection from file-system layout

    Parameters
    ----------
    script_path : optional
        The ``__file__`` of the calling script.  Not needed if the caller
        is inside the ``hv-lint/`` tree (the default resolution is from
        this module's own ``__file__``).

    Raises
    ------
    RuntimeError
        If no valid HV repo root can be found.
    """
    # 1. Programmatic override
    if _hv_root_override is not None:
        return _hv_root_override

    # 2. HV_ROOT environment variable
    env_root = os.environ.get("HV_ROOT")
    if env_root:
        p = Path(env_root).resolve()
        if (p / "priority_variables_transform").is_dir():
            return p
        raise RuntimeError(
            f"HV_ROOT environment variable points to {p} "
            f"but it has no priority_variables_transform/ directory."
        )

    # 3. Auto-detection
    anchor = Path(script_path).resolve().parent if script_path else HVLINT_ROOT

    # Case A -- running inside the HV repo:
    #   anchor = hv-lint/  ->  anchor.parent = HV root
    candidate = anchor.parent
    if (candidate / "priority_variables_transform").is_dir():
        return candidate

    # Case B -- running from the control center repo:
    #   anchor = .../hv-lint  ->  ...parent...parent = control-center root
    #   sibling NHLBI-BDC-DMC-HV should be next to the control-center dir
    control_center = anchor.parent.parent  # QC -> control-center
    sibling = control_center.parent / "NHLBI-BDC-DMC-HV"
    if (sibling / "priority_variables_transform").is_dir():
        return sibling

    raise RuntimeError(
        f"Cannot locate HV repo root (priority_variables_transform/) "
        f"from {anchor}.  Set HV_ROOT env var or pass --hv-root to the "
        f"phase runner."
    )


def find_transform_dir(script_path: str | Path | None = None) -> Path:
    """Return the ``priority_variables_transform/`` directory in the HV repo."""
    return find_hv_root(script_path) / "priority_variables_transform"


# -- study folders ---------------------------------------------------------------------------
#
# A study's specs live in one directory under ``priority_variables_transform/``, named in one of
# two forms:
#
# * ``<COHORT>-ingest``  -- named by cohort (``ARIC-ingest``); its token is ``ARIC``;
# * ``phs######.v#``     -- named by the dbGaP release it is harmonized against
#   (``phs001119.v1``); its token is the name itself, and the name IS the release declaration.
#
# Every caller that discovers a study folder, finds the folder of a path, or turns a token back
# into a folder goes through :func:`study_token` / :func:`study_dir_name`. A second recogniser
# anywhere is how a folder of one form gets discovered by one phase and silently skipped by
# another -- and a folder no phase discovers passes lint having checked nothing.

INGEST_SUFFIX = "-ingest"
TRANSFORM_DIR_NAME = "priority_variables_transform"

#: A bare dbGaP study release: accession and study version, nothing else. Participant-set
#: suffixes (``.p1``) and any other decoration make the name unrecognised, which
#: :func:`unrecognised_study_dirs` reports.
_ACCESSION_DIR_RE = re.compile(r"phs\d{6}\.v\d+")


def is_accession_token(token: str | None) -> bool:
    """True for a ``phs######.v#`` study token (``phs001119.v1``)."""
    return bool(token) and _ACCESSION_DIR_RE.fullmatch(str(token)) is not None


def study_token(dir_name: str) -> str | None:
    """The study token a directory NAME denotes, or None when it is not a study folder.

    ``ARIC-ingest`` -> ``ARIC``; ``phs001119.v1`` -> ``phs001119.v1``. ``phs001119.v1-ingest``
    is not a study folder: an accession token has exactly one folder name, so
    :func:`study_dir_name` can always invert this.
    """
    name = str(dir_name)
    if is_accession_token(name):
        return name
    if name.endswith(INGEST_SUFFIX) and len(name) > len(INGEST_SUFFIX):
        stem = name[: -len(INGEST_SUFFIX)]
        return None if is_accession_token(stem) else stem
    return None


def study_dir_name(token: str) -> str:
    """The folder name of a study token: the inverse of :func:`study_token`."""
    return token if is_accession_token(token) else f"{token}{INGEST_SUFFIX}"


def study_dirs(transform_dir: str | Path) -> dict[str, Path]:
    """``{token: directory}`` for every study folder directly under ``transform_dir``."""
    base = Path(transform_dir)
    if not base.is_dir():
        return {}
    found: dict[str, Path] = {}
    for d in sorted(base.iterdir()):
        token = study_token(d.name) if d.is_dir() else None
        if token:
            found[token] = d
    return found


def unrecognised_study_dirs(transform_dir: str | Path) -> list[str]:
    """Directories directly under ``transform_dir`` that hold YAML but are not study folders.

    No phase scans such a directory, so its specs would pass lint unread. ``_``- and
    ``.``-prefixed directories are exempt: they are never translated.
    """
    base = Path(transform_dir)
    if not base.is_dir():
        return []
    return sorted(
        d.name for d in base.iterdir()
        if d.is_dir() and not d.name.startswith(("_", "."))
        and study_token(d.name) is None
        and any(f.is_file() for pat in ("*.yaml", "*.yml") for f in d.rglob(pat))
    )



def _has_derivations(path: Path) -> bool:
    """Whether a YAML file carries any ``class_derivations``, at its top level or in any list
    item. An unparseable ``_`` file counts as settings: rule 1.0 (which reads every YAML file)
    and rule 2.15 (which reads every settings file) report the parse failure, once each."""
    import yaml

    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 1.0 and 2.15 report the parse failure
        return False
    items = data if isinstance(data, list) else [data]
    return any(isinstance(d, dict) and "class_derivations" in d for d in items)


def is_spec_file(path: str | Path) -> bool:
    """True for a transform spec, False for a cohort's settings-only file.

    dm-bip hands linkml-map a whole study folder, and linkml-map reads every
    ``*.yaml`` and ``*.yml`` file under it, recursively, ``_``-prefixed ones included
    (``spec_merge.resolve_spec_paths``). A file is a settings-only file when its name starts with
    ``_`` and it carries no ``class_derivations`` (``_ids.yaml``: ``mint_ids`` and
    ``class_defaults``, which linkml-map merges into every spec of the cohort). Rules that read
    blocks skip only those; rule 2.15 reads them, and the text-format checks (yamllint, quoting)
    lint every YAML file. A ``_`` file that does carry derivations is translated, so it is linted
    as a spec.
    """
    p = Path(path)
    return not p.name.startswith("_") or _has_derivations(p)


def spec_files(base_dir: str | Path, cohort: str = "all", *, specs_only: bool = True) -> list[Path]:
    """The YAML files linkml-map reads for one cohort, or for every cohort with ``"all"``.

    Mirrors ``linkml_map.utils.spec_merge.resolve_spec_paths`` on each study folder
    (:func:`study_token`) under ``base_dir``: every ``*.yaml`` and ``*.yml``, recursively, sorted.
    A study folder inside a ``_``- or ``.``-prefixed directory (``_archive/ARIC-ingest/``) is not
    read: dm-bip never hands it to linkml-map, and CI's Detect step skips it too.
    With ``specs_only`` (the default) settings-only files are left out (:func:`is_spec_file`);
    pass False for checks that lint every YAML file. ``cohort`` is a study token and matches
    case-insensitively.
    """
    base = Path(base_dir)
    files = sorted(
        f for f in [*base.rglob("*.yaml"), *base.rglob("*.yml")]
        if f.is_file() and not _set_aside(f, base) and cohort_of_path(f, base) is not None
    )
    if str(cohort).lower() != "all":
        files = [f for f in files if cohort_of_path(f, base).lower() == str(cohort).lower()]
    return [f for f in files if is_spec_file(f)] if specs_only else files


def _set_aside(path: Path, base: Path) -> bool:
    """Whether a ``_``- or ``.``-prefixed directory below ``base`` encloses ``path``'s study
    folder. Such a directory is never translated (:func:`unrecognised_study_dirs` exempts it);
    one INSIDE a study folder is read, as linkml-map reads the study folder recursively."""
    if study_token(base.resolve().name):
        return False
    for part in path.relative_to(base).parts[:-1]:
        if study_token(part):
            return False
        if part.startswith(("_", ".")):
            return True
    return False


def cohort_of_path(path: str | Path, base_dir: str | Path | None = None) -> str | None:
    """The study token of the study folder holding ``path`` (:func:`study_token`:
    ``ARIC-ingest`` -> ``ARIC``, ``phs001119.v1`` -> ``phs001119.v1``), or None when there is none.

    The study is the OUTERMOST study folder below the root: dm-bip hands linkml-map the folder
    directly under ``priority_variables_transform/`` and linkml-map reads it recursively, and CI's
    Detect step (``changed_cohorts.py``) selects by that same folder. So
    ``ARIC-ingest/phs001119.v1/bmi.yaml`` is an ARIC file; reading it as ``phs001119.v1`` left
    ``--cohort ARIC`` selecting none of it while CI narrowed the run to ARIC.

    Only ``base_dir`` itself and the part of the path below it (default: the transform directory,
    when ``path`` is inside it) are read, so a checkout that itself lives under a directory named
    like a study folder does not make every file look like part of that study; nor is anything
    above the last ``priority_variables_transform`` component read. With neither a root nor that
    component, the tree's top is unknown and the innermost study folder is the only safe reading.
    """
    p = Path(path)
    parts: tuple[str, ...] = p.parts
    anchored = False
    for root in (base_dir, _transform_dir_or_none()):
        if root is None:
            continue
        try:
            rootp = Path(root).resolve()
            # the root's own name counts too: spec_files(<study folder>/) reads one study
            parts = (rootp.name, *p.resolve().relative_to(rootp).parts)
            anchored = True
            break
        except ValueError:
            continue
    if TRANSFORM_DIR_NAME in parts:
        last = len(parts) - 1 - parts[::-1].index(TRANSFORM_DIR_NAME)
        parts = parts[last:]
        anchored = True
    dirs = parts[:-1]
    for part in (dirs if anchored else reversed(dirs)):
        token = study_token(part)
        if token:
            return token
    return None


def _transform_dir_or_none() -> Path | None:
    try:
        return find_transform_dir()
    except Exception:  # noqa: BLE001 - no HV root configured: fall back to the path's own parts
        return None
