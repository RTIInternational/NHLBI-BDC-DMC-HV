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

    dm-bip hands linkml-map the whole ``<cohort>-ingest/`` directory, and linkml-map reads every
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

    Mirrors ``linkml_map.utils.spec_merge.resolve_spec_paths`` on each ``<cohort>-ingest``
    directory under ``base_dir``: every ``*.yaml`` and ``*.yml``, recursively, sorted. With
    ``specs_only`` (the default) settings-only files are left out (:func:`is_spec_file`); pass
    False for checks that lint every YAML file. ``cohort`` matches the ingest directory name
    case-insensitively.
    """
    base = Path(base_dir)
    files = sorted(
        f for f in [*base.rglob("*.yaml"), *base.rglob("*.yml")]
        if f.is_file() and cohort_of_path(f, base) is not None
    )
    if str(cohort).lower() != "all":
        files = [f for f in files if cohort_of_path(f, base).lower() == str(cohort).lower()]
    return [f for f in files if is_spec_file(f)] if specs_only else files


def cohort_of_path(path: str | Path, base_dir: str | Path | None = None) -> str | None:
    """The cohort whose ingest directory holds ``path``: the name before ``-ingest`` of the
    innermost ``<cohort>-ingest`` directory, or None when there is none.

    Only ``base_dir`` itself and the part of the path below it (default: the transform directory,
    when ``path`` is inside it) are read, so a checkout that itself lives under a ``*-ingest`` directory does not
    make every file look like part of that "cohort".
    """
    p = Path(path)
    parts = p.parts
    for root in (base_dir, _transform_dir_or_none()):
        if root is None:
            continue
        try:
            rootp = Path(root).resolve()
            # the root's own name counts too: spec_files(<cohort>-ingest/) reads one cohort
            parts = (rootp.name, *p.resolve().relative_to(rootp).parts)
            break
        except ValueError:
            continue
    for part in reversed(parts[:-1]):
        if part.endswith("-ingest") and len(part) > len("-ingest"):
            return part[: -len("-ingest")]
    return None


def _transform_dir_or_none() -> Path | None:
    try:
        return find_transform_dir()
    except Exception:  # noqa: BLE001 - no HV root configured: fall back to the path's own parts
        return None
